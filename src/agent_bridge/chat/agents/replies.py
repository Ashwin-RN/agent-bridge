"""The words `abc agent` answers with, and the same as data for `--json`."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from agent_bridge.chat.agents.job import ENDED, QUEUED, WAITING, Job, one_line
from agent_bridge.chat.agents.scope import listed

SHORT_ANSWER = 8000  # characters of an answer `read` gives without --full: more than most answers have
PAGE = 20_000  # characters of an answer one `read --offset` gives
FULL_MOST = 60_000  # characters `read --full` gives at once


def elapsed(seconds: float) -> str:
    seconds = int(max(0, seconds))
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m {seconds % 60:02d}s"
    return f"{seconds // 3600}h {seconds % 3600 // 60:02d}m"


def token_words(tokens: dict[str, int]) -> str:
    return ", ".join(f"{key} {value:,}" for key, value in list(tokens.items())[:4])


# Where each route's usage keeps the cache's part. Codex's `inputTokens` holds `cachedInputTokens` and its
# `totalTokens` is input and output; agy's `totalTokens` holds `cachedReadTokens` beside `inputTokens`; Claude Code's
# `input_tokens` leaves out the cache's reads and writes, and it gives no total.
CACHED_KEYS = ("cachedInputTokens", "cachedReadTokens", "cache_read_input_tokens")
CLAUDE_KEYS = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")


def token_sums(tokens: dict[str, int]) -> tuple[int, int] | None:
    """All the tokens of a job, and those of them that came from the cache; None for a shape abc does not know."""
    if "totalTokens" in tokens:
        total = tokens["totalTokens"]
    elif "input_tokens" in tokens or "output_tokens" in tokens:
        total = sum(tokens.get(key, 0) for key in CLAUDE_KEYS)
    else:
        return None
    return total, next((tokens[key] for key in CACHED_KEYS if key in tokens), 0)


def token_count(tokens: dict[str, int]) -> str:
    """One figure for the tokens of a job, and how many of them came from the cache when the route says so."""
    if (sums := token_sums(tokens)) is None:
        return token_words(tokens)  # as the route gave it
    total, cached = sums
    return f"{total:,}" + (f", {cached:,} of them from the cache" if 0 < cached <= total else "")


def model_words(job: Job) -> str:
    chosen = job.chosen
    return " ".join(part for part in (job.route_name(), chosen.label, chosen.effort) if part) + f" ({chosen.why})"


def state_words(job: Job) -> str:
    if job.state != ENDED:
        return job.state
    words = f"ended ({job.outcome}{': ' + one_line(job.error, 120) if job.error else ''})"
    if not job.session_over:
        return words + ", takes follow-ups"
    if job.rested and job.can_resume:
        return words + ", its session closed while idle and reopens on a message"
    return words


def view(job: Job) -> dict[str, Any]:
    return {"id": job.id, "name": job.name, "kind": job.kind, "size": job.size, "mode": job.mode,
            "state": job.state, "outcome": job.outcome, "error": job.error, "seconds": round(job.seconds(), 1),
            "run": job.run, "route": job.chosen.route, "model": job.chosen.model, "model_label": job.chosen.label,
            "effort": job.chosen.effort, "why": job.chosen.why, "step": job.detail, "tokens": job.tokens(),
            "answer_path": job.answer_path, "refused": list(job.refused), "notes": list(job.notes),
            "waiting_messages": len(job.next_messages), "session_open": not job.session_over,
            "given": job.scope.words() if job.scope.files else None}


def queued(max_running: int) -> str:
    return f"when another job ends ({max_running} run at a time, and one that edits the same folder)"


def some(names: list[str], most: int = 20) -> str:
    return ", ".join(names[:most]) + (f" and {len(names) - most} more" if len(names) > most else "")


def started(job: Job, max_running: int) -> tuple[str, dict[str, Any]]:
    lines = [f"Started {job.id} ({job.name}) on {model_words(job)}."]
    if job.scope.files:
        lines.append(f"Given: {job.scope.words()}.")
    if job.state == QUEUED:
        lines.append(f"Queued: it starts {queued(max_running)}.")
    lines.append(f"Its answer: abc agent read {job.id} --wait 300")
    data = view(job)
    if job.copy:
        data.update(worktree=str(job.copy.path), omitted=job.copy.omitted)
        lines.append(f"Worktree: {job.copy.path}")
        if job.copy.omitted:
            lines.append("Left out, as they may hold secrets or lie outside the project: " + some(job.copy.omitted))
    return "\n".join(lines), data


def listing(jobs: Iterable[Job]) -> tuple[str, dict[str, Any]]:
    jobs = list(jobs)
    if not jobs:
        return "No jobs in this window yet.", {"jobs": []}
    lines = []
    for job in jobs:
        line = f"{job.id}  {job.name}  {state_words(job)}  {elapsed(job.seconds())}  {model_words(job)}"
        if job.state != ENDED and job.detail:
            line += f"  step: {job.detail}"
        if tokens := job.tokens():
            line += f"  tokens: {token_words(tokens)}"
        lines.append(line)
    return "\n".join(lines), {"jobs": [view(job) for job in jobs]}


def read(job: Job, *, full: bool = False, offset: int | None = None) -> tuple[str, dict[str, Any]]:
    lines = [f"{job.id} {job.name}: {state_words(job)} after {elapsed(job.seconds())}, run {job.run}. "
             f"{model_words(job)}."]
    if job.state != ENDED and job.detail:
        lines.append(f"Step: {job.detail}")
    if tokens := job.tokens():
        lines.append(f"Tokens: {token_count(tokens)}.")
    if job.state == WAITING:
        lines.append(f"Waiting for the owner to answer: {', '.join(e.title or e.kind for e in job.approvals.values())}.")
    if job.refused:
        lines.append(f"Refused for the job: {listed(job.refused, 4)}.")
    lines += [f"Note: {note}" for note in job.notes[-3:] if not note.startswith("refused:")]
    if job.next_messages:
        lines.append(f"Messages waiting to go: {len(job.next_messages)}.")
    lines.append(("What it read: " if job.state == ENDED else "What it has read so far: ") + job.reads.summary())
    data = view(job) | {"reads": job.reads.data()}
    answer = job.answer or ""
    if not answer:
        lines.append("No answer yet." + ("" if job.state == ENDED else f" abc agent read {job.id} --wait 300 waits for it."))
        return "\n".join(lines), data | {"answer": "", "next_offset": None}
    if job.state != ENDED:  # a run is under way: the answer is the one before's
        lines.append(f"The answer of run {job.run - 1}, the last to end:")
    if full or offset is not None:
        start = max(0, offset or 0)
        part = answer[start:start + (FULL_MOST if full and offset is None else PAGE)]
        after = start + len(part)
        lines += ["", part]
        if after < len(answer):
            lines.append(f"[{len(answer) - after:,} more characters: abc agent read {job.id} --offset {after}]")
        return "\n".join(lines), data | {"answer": part, "next_offset": after if after < len(answer) else None}
    short = answer if len(answer) <= SHORT_ANSWER else answer[:SHORT_ANSWER].rsplit("\n", 1)[0]
    lines += ["", short]
    if len(short) < len(answer):
        where = f"in {job.answer_path}, or " if job.answer_path else ""
        lines.append(f"[{len(answer) - len(short):,} more characters: the whole answer is {where}abc agent read "
                     f"{job.id} --full]")
    return "\n".join(lines), data | {"answer": short, "next_offset": len(short) if len(short) < len(answer) else None}


def ended(jobs: list[Job]) -> str:
    """The line that tells the lead that jobs' runs ended, one line for any number of them."""
    if len(jobs) == 1:
        job = jobs[0]
        return f"abc agent: job {job.id} ({job.name}) {job.outcome}. Its answer: abc agent read {job.id}"
    each = "; ".join(f"{job.id} ({job.name}) {job.outcome}" for job in jobs)
    return f"abc agent: jobs ended: {each}. Their answers: abc agent read ID"

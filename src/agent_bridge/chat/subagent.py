"""A sub-agent's transcript for the chat screen, read from the bridge's stream log.

Every bridge job writes `<state_dir>/streams/<job_id>.jsonl` while it runs (see `stream_log.py`).
`JobLog` reads that file a poll at a time and gives back what to draw. It only reads: nothing here
writes under the state folder or talks to the bridge, so any route that knows a job id can use it.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from agent_bridge.stream_events import StreamEvent, StreamLogReader, StreamParser, stream_path

PROMPT_LINES = 12  # a longer prompt is cut to this many lines in the view
LINE_CHARS = 400


@dataclass(frozen=True)
class JobPrompt:
    """What the sub-agent was asked: the first row of its transcript."""

    text: str


@dataclass(frozen=True)
class JobNote:
    """A line about the job itself that is not one of the agent's own events."""

    text: str
    error: bool = False


@dataclass
class JobFacts:
    job_id: str
    backend: str | None = None
    model: str | None = None
    effort: str | None = None
    label: str | None = None
    status: str | None = None  # set when the log's end record is read
    exit_code: int | None = None
    seconds: float | None = None


JobItem = StreamEvent | JobPrompt | JobNote


def valid_job_id(job_id: str) -> bool:
    return bool(job_id) and all(c.isalnum() or c in "-_." for c in job_id) and not job_id.startswith(".")


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _one_line(value: str) -> str:
    line = " ".join(value.split())
    return line if len(line) <= LINE_CHARS else line[: LINE_CHARS - 1] + "…"


class JobLog:
    """One job's stream log. `poll()` returns what is new since the last poll.

    `poll()` raises FileNotFoundError while the file does not exist yet, and `StreamGone` when it
    is removed or replaced after something was read.
    """

    def __init__(self, state_dir: Path, job_id: str) -> None:
        if not valid_job_id(job_id):
            raise ValueError(f"not a job id: {job_id!r}")
        self.path = stream_path(Path(state_dir), job_id)
        self.facts = JobFacts(job_id=job_id)
        self.ended = False
        self._reader = StreamLogReader(self.path)
        self._parser: StreamParser | None = None
        self._codex_asks = False  # in the notice of `_CODEX_ASKS`

    def poll(self) -> list[JobItem]:
        items: list[JobItem] = []
        for record in self._reader.poll():
            items.extend(self._record(record))
        return items

    def _record(self, rec: dict[str, Any]) -> list[JobItem]:
        k = rec.get("k")
        if k == "header":
            facts = self.facts
            facts.backend = _text(rec.get("backend")) or facts.backend
            facts.model = _text(rec.get("model")) or facts.model
            facts.effort = _text(rec.get("effort")) or facts.effort
            facts.label = _text(rec.get("label")) or facts.label
            self._parser = StreamParser(_text(rec.get("cli")))
            out: list[JobItem] = []
            prompt = _text(rec.get("prompt"))
            if prompt:
                lines = prompt.splitlines()
                if len(lines) > PROMPT_LINES:
                    rest = len(lines) - PROMPT_LINES
                    lines = lines[:PROMPT_LINES] + [f"… {rest} more line{'s' if rest != 1 else ''}"]
                out.append(JobPrompt("\n".join(lines)))
            if not self._parser.known:
                out.append(JobNote("This job's output format is not known here: its lines are shown as they are."))
            return out
        if k == "out":
            line = rec.get("line")
            if not isinstance(line, str):
                return []
            parser = self._parser or StreamParser(None)
            if not parser.known:
                return [JobNote(_one_line(line))] if line.strip() else []
            return list(parser.feed(line))
        if k == "err":
            line = rec.get("line")
            if isinstance(line, str) and line.startswith(_CODEX_ASKS):
                self._codex_asks = True
                return []
            if self._codex_asks and isinstance(line, str) and (not line.strip() or line.startswith("- ")):
                return []  # the rest of that notice: its advice for a terminal
            self._codex_asks = False
            return [JobNote(f"stderr: {_one_line(line)}")] if isinstance(line, str) and line.strip() else []
        if k == "truncated":
            return [JobNote("The stream log reached its size cap: the rest of this job was not logged.")]
        if k == "end":
            self.ended = True
            facts = self.facts
            facts.status = _text(rec.get("status")) or "ended"
            code = rec.get("exit_code")
            facts.exit_code = code if isinstance(code, int) and not isinstance(code, bool) else None
            t = rec.get("t")
            facts.seconds = float(t) if isinstance(t, (int, float)) and not isinstance(t, bool) else None
            text = f"Job ended: {facts.status}"
            if facts.exit_code is not None:
                text += f", exit code {facts.exit_code}"
            if facts.seconds is not None:
                text += f", after {facts.seconds:.0f}s"
            return [JobNote(text, error=facts.status not in ("completed", "cancelled"))]
        return []  # a record kind from a newer writer


@dataclass(frozen=True)
class RunEnded:
    """In a task's transcript: one run of it ended (contract rule 14). What its run left open is closed here."""

    text: str


FeedItem = StreamEvent | JobNote | RunEnded
# Codex's notice, in every job of a user whose own Codex asks for approval, on how to run it from a terminal. The job
# is the bridge's, which answers for it: it says nothing of the job, so it is not shown (the log keeps it).
_CODEX_ASKS = "WARNING: This thread is configured to ask a human for approval."
FEED_KEEP = 2000  # a task's kept events, joined, beyond which the oldest are let go


class TaskFeed:
    """The work of a task whose route sends it as events (contract rule 14), kept for its transcript while its row
    lives, so a transcript opened late shows what came before and then follows. It is bounded: once it holds twice
    `keep` items the pieces of each text are joined (`collapse`), and if that is still more than `keep` the oldest
    are let go and counted in `left_out`."""

    def __init__(self, keep: int = FEED_KEEP) -> None:
        self.keep = keep
        self.items: list[FeedItem] = []
        self.left_out = 0

    def add(self, item: FeedItem) -> None:
        self.items.append(item)
        if len(self.items) > 2 * self.keep:
            joined = collapse(self.items)  # type: ignore[arg-type]
            cut = max(0, len(joined) - self.keep)
            self.left_out += cut
            self.items = joined[cut:]  # type: ignore[assignment]

    def snapshot(self) -> list[FeedItem]:
        """What is kept, its texts joined: drawn as each event in turn would be."""
        return collapse(list(self.items))  # type: ignore[arg-type,return-value]


_PIECES = {"message_delta": "message", "thinking_delta": "thinking"}


def collapse(items: list[JobItem]) -> list[JobItem]:
    """The same transcript in fewer events, for a first read of a log that already holds a lot.

    The pieces of one text become a single piece, and a whole text that follows its pieces takes
    their place. What is drawn in the end is the same as drawing every event in turn.
    """
    out: list[JobItem] = []
    open_at: dict[tuple[str, str | None], int] = {}
    for item in items:
        if not isinstance(item, StreamEvent):
            out.append(item)
            continue
        whole_kind = _PIECES.get(item.kind)
        if whole_kind is not None:  # a piece
            key = (whole_kind, item.item_id)
            at = open_at.get(key)
            if at is not None and (item.item_id is not None or at == len(out) - 1):
                before = out[at]
                assert isinstance(before, StreamEvent)
                out[at] = replace(before, text=(before.text or "") + (item.text or ""))
            else:
                open_at[key] = len(out)
                out.append(item)
            continue
        if item.kind in ("message", "thinking"):
            key = (item.kind, item.item_id)
            at = open_at.pop(key, None)
            if at is not None and (item.item_id is not None or at == len(out) - 1):
                out[at] = item
                continue
        out.append(item)
    return out

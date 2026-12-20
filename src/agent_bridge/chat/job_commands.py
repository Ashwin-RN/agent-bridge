"""`/jobs` and `/update` in abc's window: where each kind of sub-agent job goes and which model the owner gave a kind
(`pick.py`, whose `find` knows a checked provider's names: "super", "qwen"), and the newer CLIs the refresher found
(`fresh.py`), installed once the window has closed. Each gives the one line the window shows. A model whose provider's
record says, not long ago, it is down or not on the API, and an OpenRouter id that is not a free one, is not given to
a kind (`keyed.named_refusal`)."""

from __future__ import annotations

from typing import Any

from agent_bridge.backends import keyed
from agent_bridge.chat.fresh import TOOLS
from agent_bridge.chat.settings import UPDATES

UPDATE_QUEUED = "{names}: installed when you close this window."
UPDATE_NONE = "Claude Code and Codex are up to date, as far as abc has seen. Antigravity updates itself."
UPDATE_OFF = "abc is not looking for newer versions. /update ask turns that on again."
UPDATE_WORDS = ("/update installs what is new. /update always does it unasked, /update ask says so first, "
                "/update off never looks.")
UPDATE_SAVED = {"ask": "Saved: abc says when Claude Code or Codex has a newer version.",
                "always": "Saved: newer versions of Claude Code and Codex are installed when a window closes.",
                "off": "Saved: abc does not look for newer versions."}
JOBS_HEAD = "Sub-agent jobs go to the cheapest model good enough. A plan that is running low passes its jobs on."
JOBS_FOOT = "/jobs edit terra gives a kind another model, /jobs edit auto gives it back. Scores: LMArena, CC BY 4.0."
JOBS_WORDS = "/jobs KIND MODEL, or /jobs KIND auto. The kinds: {kinds}."
JOBS_AUTO, JOBS_FIXED = "Saved: abc picks the model for {kind} jobs again.", "Saved: {kind} jobs go to {model}."
JOBS_UNKNOWN = "None of your plans lists a model {model} at that level. Nothing is changed."
JOBS_KEPT = "Nothing is changed."
JOBS_NONE = "abc has no model to pick from yet: it reads your plans a few seconds after a window opens."


def update(refresher: Any, settings: Any, word: str) -> tuple[str, tuple[Any, ...] | None]:
    """`/update`: the newer versions found are to be installed (given back, or None for no change); with a word, the
    setting from now on."""
    if word:
        if word not in UPDATES:
            return UPDATE_WORDS, None
        problem = settings.save(("updates",), word)
        refresher.check_versions = word != "off"
        return UPDATE_SAVED[word] + (f" {problem}" if problem else ""), None
    if not refresher.outdated:
        return (UPDATE_OFF if settings.updates == "off" else UPDATE_NONE), None
    wanted = tuple(refresher.outdated)
    return UPDATE_QUEUED.format(names=" and ".join(f"{TOOLS[o.agent]} {o.latest}" for o in wanted)), wanted


def jobs(refresher: Any, settings: Any, words: str) -> str:
    """`/jobs`: where each kind goes; `/jobs KIND MODEL` gives a kind a model, `/jobs KIND auto` gives it back."""
    from agent_bridge import pick
    from agent_bridge.config import classify_quota_pool

    state_dir = refresher.state_dir
    if words:
        kind, _, model = words.partition(" ")
        if kind not in pick.KINDS or not model.strip():
            return JOBS_WORDS.format(kinds=", ".join(pick.KINDS))
        if model.strip() == "auto":
            value, said = None, JOBS_AUTO.format(kind=kind)
        else:
            found = pick.find(state_dir, model)
            if found is None:
                return JOBS_UNKNOWN.format(model=model.strip())
            backend, model_id, label, level = found
            agent = next((a for a, b in pick.AGENTS.items() if b == backend), backend)
            refused = keyed.named_refusal(state_dir, keyed.PROVIDERS[agent], model_id) if (
                agent in keyed.PROVIDERS) else None
            if refused:
                return f"{refused} {JOBS_KEPT}"
            value = " ".join(part for part in (backend, model_id, level) if part)
            said = JOBS_FIXED.format(kind=kind, model=pick.spoken(label, level))
        problem = settings.save(("jobs", kind), value)
        return f"{said} {problem}" if problem else said
    leaders, rows = pick.leaders(state_dir, classify_quota_pool, refresher.agents), []
    for kind in pick.KINDS:
        if (own := pick.fixed(state_dir, kind)) is not None:
            rows.append(f"{kind:<9} {' '.join(part for part in own[1:] if part)} · your choice")
        elif kind in leaders:
            rows.append(f"{kind:<9} {pick.spoken(leaders[kind].label, leaders[kind].effort)}")
    return "\n".join([JOBS_HEAD, *rows, JOBS_FOOT]) if rows else JOBS_NONE

"""What each agent last listed, kept in `<state_dir>/chat/models.json` (names only), for the model picker's columns of
the agents a window is not on, and the modes that ask, by every agent's names. The models of a provider whose models
are checked (`model_health`) are put in order and described by what its record knows of them (`by_health`), each time
they are shown."""

from __future__ import annotations

import os  # noqa: F401
import time
from collections.abc import Sequence
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

from agent_bridge.backends import model_health
from agent_bridge.chat.contract import ModelChoice
from agent_bridge.model_names import load
from agent_bridge.plan_lists import entry_of, keep, listed_at, read_at, refreshed  # noqa: F401 - with what is kept here
from agent_bridge.state_files import write_json  # noqa: F401

# The modes that ask before an agent acts (or plan), by every agent's names, and the one an agent starts in when the
# window before it asked. Codex's, NVIDIA's and OpenRouter's `ask` lets work inside the project go unasked: they have
# none stricter.
ASKING = frozenset({"default", "acceptEdits", "accept-edits", "auto", "plan", "ask"})
ASK_MODE = {"claude": "default", "agy": "default", "codex": "ask", "nvidia": "ask", "openrouter": "ask"}




def remember(state_dir: Path, agent: str, models: Sequence[ModelChoice], efforts: Sequence[str],
             model: str | None, effort: str | None, plan: str = "") -> None:
    """Keeps what `agent` listed and the model and level its session is on, and the plan when one was read."""
    if not models:
        return
    fields = {"models": [asdict(m) for m in models], "efforts": list(efforts), "model": model, "effort": effort}
    if plan:
        fields.update(plan=plan, plan_at=time.time())
    keep(state_dir, agent, fields)


def seen(state_dir: Path, agent: str, now: float | None = None) -> dict[str, Any]:
    """What is kept of an agent the window is not on: its models (`by_health`), efforts, the model and level last
    used, and the plan as last read (with its age once that is an hour; none older than a day)."""
    entry = entry_of(load(state_dir), agent)
    models = by_health(state_dir, agent, [
        ModelChoice(raw["id"], raw["label"], str(raw.get("description") or ""),
                    tuple(str(e) for e in raw.get("efforts") or ()), raw.get("default_effort"))
        for raw in entry.get("models") or ()
        if isinstance(raw, dict) and isinstance(raw.get("id"), str) and isinstance(raw.get("label"), str)])
    plan, at, now = entry.get("plan"), entry.get("plan_at"), time.time() if now is None else now
    if not plan or not isinstance(at, (int, float)) or not 0 <= now - at < 86_400:
        plan = ""
    elif hours := int((now - at) // 3600):
        plan = f"{plan} · {hours}h ago"
    return {"models": models, "efforts": tuple(str(e) for e in entry.get("efforts") or ()),
            "model": entry.get("model"), "effort": entry.get("effort"), "plan": str(plan)}


def by_health(state_dir: Path, agent: str, models: Sequence[ModelChoice]) -> tuple[ModelChoice, ...]:
    """The models of an agent whose models are checked (`model_health.PROVIDERS`) as its record has them: those known
    to work first, those refused last, the list's order within each; each model the record knows of is described by
    what it knows (`health_words`), whatever it said before, so a list kept before a check reads as the record does
    now. Unchanged for any other agent, and when the record knows none of them (no check made yet)."""
    facts = model_health.states(state_dir, agent) if agent in model_health.PROVIDERS else {}
    if not any(m.id in facts for m in models):
        return tuple(models)
    rank = {model_health.WORKS: 0, model_health.DOWN: 2, model_health.NOT_ON_API: 2}
    described = [replace(m, description=health_words(agent, facts[m.id])) if m.id in facts else m for m in models]
    return tuple(sorted(described, key=lambda m: rank.get((facts.get(m.id) or {}).get("state", ""), 1)))


def health_words(agent: str, fact: dict[str, Any]) -> str:
    """What the record knows of one model (`model_health.states`), in the few words the picker shows below it."""
    state, when = fact["state"], time.strftime("%Y-%m-%d", time.localtime(fact["at"]))
    if state == model_health.WORKS:
        return f"Known to work ({fact['why']}, {when})"
    if state in (model_health.DOWN, model_health.NOT_ON_API):
        words = model_health.refused_words(agent, state).removeprefix("is ")
        return f"{words[:1].upper()}{words[1:]}, found {when}"
    return f"Not known to work: {fact['why']}, {when}"

"""What each agent last listed, kept in `<state_dir>/chat/models.json` (names only), for the model picker's columns of
the agents a window is not on, and the modes that ask, by every agent's names.

Copied from `model_grid.py`'s file part, which imports Textual: the new window (`session.py`) and `fresh.py` read and
write the same file through this module. `model_grid.py` keeps its own copy until the old window goes."""

from __future__ import annotations

import json
import os
import tempfile
import time
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Any

from agent_bridge.chat.contract import ModelChoice
from agent_bridge.model_names import load, models_path

# The modes that ask before an agent acts (or plan), by every agent's names, and the one an agent starts in when the
# window before it asked. Codex's and NVIDIA's `ask` lets work inside the project go unasked: they have none stricter.
ASKING = frozenset({"default", "acceptEdits", "accept-edits", "auto", "plan", "ask"})
ASK_MODE = {"claude": "default", "agy": "default", "codex": "ask", "nvidia": "ask"}


def write_json(path: Path, value: Any) -> None:
    """Puts the file in place whole. One that cannot be written is let go."""
    temp = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, suffix=".tmp", delete=False) as out:
            temp = out.name
            json.dump(value, out, ensure_ascii=False)
        os.replace(temp, path)
    except OSError:
        if temp is not None:
            Path(temp).unlink(missing_ok=True)


def _entry(saved: dict[str, Any], agent: str) -> dict[str, Any]:
    return saved[agent] if isinstance(saved.get(agent), dict) else {}


def remember(state_dir: Path, agent: str, models: Sequence[ModelChoice], efforts: Sequence[str],
             model: str | None, effort: str | None, plan: str = "") -> None:
    """Keeps what `agent` listed and the model and level its session is on, and the plan when one was read."""
    if not models:
        return
    saved = load(state_dir)
    entry = {**_entry(saved, agent), "models": [asdict(m) for m in models], "efforts": list(efforts), "model": model,
             "effort": effort}
    if plan:
        entry.update(plan=plan, plan_at=time.time())
    write_json(models_path(state_dir), {**saved, agent: entry})


def listed_at(state_dir: Path, agent: str) -> float:
    """When `agent` was last asked for its list beside a session (`fresh.py`); 0 for never."""
    at = _entry(load(state_dir), agent).get("listed_at")
    return float(at) if isinstance(at, (int, float)) else 0.0


def refreshed(state_dir: Path, agent: str, models: Sequence[ModelChoice], efforts: Sequence[str] = (), *,
              plan: str = "", now: float | None = None) -> tuple[list[str], list[str]]:
    """Keeps a list read beside the sessions: the model and level last used stay. Gives the names that are new and
    those that went since the last such list; none at the first."""
    now = time.time() if now is None else now
    saved = load(state_dir)
    entry = dict(_entry(saved, agent))
    labels = list(dict.fromkeys(m.label for m in models))
    before = entry.get("listed")
    entry.update(models=[asdict(m) for m in models], listed=labels, listed_at=now)
    if efforts:
        entry["efforts"] = list(efforts)
    if plan:
        entry.update(plan=plan, plan_at=now)
    write_json(models_path(state_dir), {**saved, agent: entry})
    if not isinstance(before, list):
        return [], []
    return [label for label in labels if label not in before], [str(old) for old in before if old not in labels]


def seen(state_dir: Path, agent: str, now: float | None = None) -> dict[str, Any]:
    """What is kept of an agent the window is not on: its models, efforts, the model and level last used, and the plan
    as last read (with its age once that is an hour; none older than a day)."""
    entry = _entry(load(state_dir), agent)
    models = tuple(ModelChoice(raw["id"], raw["label"], str(raw.get("description") or ""),
                               tuple(str(e) for e in raw.get("efforts") or ()), raw.get("default_effort"))
                   for raw in entry.get("models") or ()
                   if isinstance(raw, dict) and isinstance(raw.get("id"), str) and isinstance(raw.get("label"), str))
    plan, at, now = entry.get("plan"), entry.get("plan_at"), time.time() if now is None else now
    if not plan or not isinstance(at, (int, float)) or not 0 <= now - at < 86_400:
        plan = ""
    elif hours := int((now - at) // 3600):
        plan = f"{plan} · {hours}h ago"
    return {"models": models, "efforts": tuple(str(e) for e in entry.get("efforts") or ()),
            "model": entry.get("model"), "effort": entry.get("effort"), "plan": str(plan)}

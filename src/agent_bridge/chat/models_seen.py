"""What each agent last listed, kept in `<state_dir>/chat/models.json` (names only), for the model picker's columns of
the agents a window is not on, and the modes that ask, by every agent's names."""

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
from agent_bridge.chat.settings import locked
from agent_bridge.model_names import load, models_path

# The modes that ask before an agent acts (or plan), by every agent's names, and the one an agent starts in when the
# window before it asked. Codex's and NVIDIA's `ask` lets work inside the project go unasked: they have none stricter.
ASKING = frozenset({"default", "acceptEdits", "accept-edits", "auto", "plan", "ask"})
ASK_MODE = {"claude": "default", "agy": "default", "codex": "ask", "nvidia": "ask"}


REPLACE_TRIES = 10  # times a file is put in place before it is let go
REPLACE_PAUSE = 0.02  # seconds between them


def write_json(path: Path, value: Any) -> None:
    """Puts the file in place whole. Windows refuses the replace while another window has the file open: it is tried
    again a few times, and `value`, when it is a function, is made again at each try, so what another window wrote
    meanwhile is kept. One that cannot be written is let go."""
    for attempt in range(REPLACE_TRIES):
        temp = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, suffix=".tmp",
                                             delete=False) as out:
                temp = out.name
                json.dump(value() if callable(value) else value, out, ensure_ascii=False)
            os.replace(temp, path)
            return
        except OSError as exc:
            if temp is not None:
                Path(temp).unlink(missing_ok=True)
            if not isinstance(exc, PermissionError) or attempt == REPLACE_TRIES - 1:
                return
        time.sleep(REPLACE_PAUSE)


def _entry(saved: dict[str, Any], agent: str) -> dict[str, Any]:
    return saved[agent] if isinstance(saved.get(agent), dict) else {}


def _keep(state_dir: Path, agent: str, fields: dict[str, Any]) -> None:
    """Puts `fields` in `agent`'s entry, the file read again just before each write, so another agent's entry, or
    another window's, stays as it is there. A file that is there and cannot be read now is not written over."""
    def merged() -> dict[str, Any]:
        try:
            saved = json.loads(models_path(state_dir).read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):  # none yet, or not JSON: as `load` reads it
            saved = {}
        saved = saved if isinstance(saved, dict) else {}
        return {**saved, agent: {**_entry(saved, agent), **fields}}

    with locked(models_path(state_dir)):  # read and written under one lock: two windows' entries both stay
        write_json(models_path(state_dir), merged)


def remember(state_dir: Path, agent: str, models: Sequence[ModelChoice], efforts: Sequence[str],
             model: str | None, effort: str | None, plan: str = "") -> None:
    """Keeps what `agent` listed and the model and level its session is on, and the plan when one was read."""
    if not models:
        return
    fields = {"models": [asdict(m) for m in models], "efforts": list(efforts), "model": model, "effort": effort}
    if plan:
        fields.update(plan=plan, plan_at=time.time())
    _keep(state_dir, agent, fields)


def listed_at(state_dir: Path, agent: str) -> float:
    """When `agent` was last asked for its list beside a session (`fresh.py`); 0 for never."""
    at = _entry(load(state_dir), agent).get("listed_at")
    return float(at) if isinstance(at, (int, float)) else 0.0


def refreshed(state_dir: Path, agent: str, models: Sequence[ModelChoice], efforts: Sequence[str] = (), *,
              plan: str = "", now: float | None = None) -> tuple[list[str], list[str]]:
    """Keeps a list read beside the sessions: the model and level last used stay. Gives the names that are new and
    those that went since the last such list; none at the first."""
    now = time.time() if now is None else now
    labels = list(dict.fromkeys(m.label for m in models))
    before = _entry(load(state_dir), agent).get("listed")
    fields: dict[str, Any] = {"models": [asdict(m) for m in models], "listed": labels, "listed_at": now}
    if efforts:
        fields["efforts"] = list(efforts)
    if plan:
        fields.update(plan=plan, plan_at=now)
    _keep(state_dir, agent, fields)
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

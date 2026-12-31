"""What each plan offers now: the models its CLI lists and how much of its limits is used, asked for beside the sessions
and kept in `<state_dir>/chat/models.json` (`model_names.load`). The bridge's server reads it for its picks (`facts.py`)
and abc for its window (`chat/fresh.py`, `chat/models_seen.py`)."""

from __future__ import annotations

import json
import math
import re
import time
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from agent_bridge.model_names import load, models_path
from agent_bridge.state_files import locked, write_json
from agent_bridge.stream_events import text_of as _str

# The levels `apply_flag_settings {"effortLevel"}` accepts (Claude Code's settings schema).
EFFORT_SETTING_LEVELS = ("low", "medium", "high", "xhigh")
LIMIT_NAMES = {"session": ("five_hour", "5-hour session"), "weekly_all": ("seven_day", "Week, all models")}
SCOPED_WEEK = "weekly_scoped"
SCOPED_LABEL = "Week, {model}"
LIMIT_LABELS = {300: "5-hour window", 10080: "Week"}  # by the minutes Codex reports for the window
# agy's Orchestrators (`gemini-pro-orchestrator`, `-neon`, `-argon`) are two models in one: by agy's docs a larger
# planner model plans and reviews the work, and a faster executor model does the searches, edits, builds and tests.
# The planner is the one their label names; the executor is set in agy, not here.
ORCHESTRATOR_WORD = "orchestrator"
ORCHESTRATOR_DESCRIPTION = "agy's own pair: {planner} plans and reviews, a faster model does the edits and commands"
_LEVEL_LABEL = re.compile(r"^(.*\S) \((Minimal|Low|Medium|High|XHigh|Max)\)$")


@dataclass(frozen=True)
class ModelChoice:
    id: str
    label: str
    description: str = ""
    efforts: tuple[str, ...] = ()
    default_effort: str | None = None


@dataclass(frozen=True)
class RateLimit:
    name: str  # the route's own name for the window: "five_hour", "weekly", ...
    used_percent: float | None = None
    resets_at: str | None = None  # ISO 8601, UTC
    status: str | None = None
    label: str | None = None  # the window's name for people, as the route words it


@dataclass(frozen=True)
class Listed:
    """What one agent offers now."""

    models: tuple[ModelChoice, ...]
    efforts: tuple[str, ...] = ()
    plan: str = ""


def plan_words(limits: Sequence[RateLimit]) -> str:
    """The plan window with the least left, in the few words a column has."""
    known = [limit for limit in limits if limit.used_percent is not None]
    if not known:
        return ""
    least = max(known, key=lambda limit: limit.used_percent or 0)
    return f"{(least.label or least.name).replace('_', ' ')} {max(0, 100 - (least.used_percent or 0)):.0f}% left"


def claude_models(raw: Iterable[dict[str, Any]]) -> tuple[ModelChoice, ...]:
    """The models of an `initialize` reply's list."""
    return tuple(
        ModelChoice(
            id=str(m["value"]),
            label=str(m.get("displayName") or m["value"]),
            description=str(m.get("description") or ""),
            efforts=tuple(str(e) for e in m.get("supportedEffortLevels") or () if str(e) in EFFORT_SETTING_LEVELS)
            if m.get("supportsEffort") else (),
        )
        for m in raw if m.get("value")
    )


def claude_limits(body: Any) -> tuple[RateLimit, ...]:
    """The windows of a `get_usage` reply (rule 15 of `chat/claude.py`): one per row of `rate_limits.limits` with a percent,
    `percent_precise` before `percent`, the severity as the status when it is not `normal`. No window when Claude Code
    says the limits are not available."""
    rate = body.get("rate_limits") if isinstance(body, dict) else None
    if not isinstance(rate, dict) or body.get("rate_limits_available") is False:
        return ()
    from agent_bridge.quota import _parse_iso_utc

    limits: list[RateLimit] = []
    for row in rate.get("limits") if isinstance(rate.get("limits"), list) else ():
        if not isinstance(row, dict) or not _str(row.get("kind")):
            continue
        used = next((value for value in (row.get("percent_precise"), row.get("percent"))
                     if isinstance(value, (int, float)) and not isinstance(value, bool)), None)
        try:
            used = float(used) if used is not None else None
        except OverflowError:  # a number no percent can be
            used = None
        if used is None or not math.isfinite(used):
            continue
        name, label = _limit_name(str(row["kind"]), row.get("scope"))
        severity = _str(row.get("severity"))
        try:
            resets = _parse_iso_utc(_str(row.get("resets_at")))
        except (OverflowError, ValueError):  # a time at the edge of what a date can hold
            resets = None
        limits.append(RateLimit(name=name, used_percent=float(used),
                                resets_at=resets.isoformat(timespec="seconds") if resets else None,
                                status=severity if severity and severity != "normal" else None, label=label))
    return tuple(limits)


def _limit_name(kind: str, scope: Any) -> tuple[str, str]:
    """A `get_usage` row's window name and label (`LIMIT_NAMES`); any kind abc does not know keeps its own word."""
    if kind in LIMIT_NAMES:
        return LIMIT_NAMES[kind]
    model = scope.get("model") if isinstance(scope, dict) else None
    shown = _str(model.get("display_name")) if isinstance(model, dict) else None
    if kind == SCOPED_WEEK and shown:
        return "seven_day_" + re.sub(r"[^a-z0-9]", "_", shown.lower()), SCOPED_LABEL.format(model=shown)
    return kind, kind.replace("_", " ")


def codex_models(model_list: Any) -> tuple[ModelChoice, ...]:
    """The models of a `model/list` reply that are not hidden."""
    data = model_list.get("data") if isinstance(model_list, dict) else None
    return tuple(_model_choice(m) for m in data if isinstance(m, dict) and m.get("id") and not m.get(
        "hidden")) if isinstance(data, list) else ()


def _model_choice(raw: dict[str, Any]) -> ModelChoice:
    efforts = tuple(
        str(e["reasoningEffort"]) for e in raw.get("supportedReasoningEfforts") or ()
        if isinstance(e, dict) and e.get("reasoningEffort")
    )
    return ModelChoice(
        id=str(raw["id"]),
        label=str(raw.get("displayName") or raw["id"]),
        description=str(raw.get("description") or ""),
        efforts=efforts,
        default_effort=_str(raw.get("defaultReasoningEffort")),
    )


def codex_limits(result: Any) -> tuple[RateLimit, ...]:
    """The windows of an `account/rateLimits/read` reply for `/usage`, each labelled by the length Codex reports for
    it (`windowDurationMins`: "5-hour window", "Week", else that length in its own unit), never by the nearest
    window abc knows. The reply's other limits (`rateLimitsByLimitId`, any id but the main one's) follow, named and
    labelled with the limit's own name."""
    if not isinstance(result, dict):
        return ()
    main = result.get("rateLimits") if isinstance(result.get("rateLimits"), dict) else {}
    parts: list[tuple[str | None, dict[str, Any]]] = [(None, main)]
    others = result.get("rateLimitsByLimitId")
    for key, bucket in others.items() if isinstance(others, dict) else ():
        if isinstance(bucket, dict) and bucket != main and (_str(bucket.get("limitId")) or key) != main.get("limitId"):
            parts.append((_str(bucket.get("limitName")) or _str(bucket.get("limitId")) or str(key), bucket))
    from agent_bridge.backends.codex import parse_codex_rate_limits

    out: list[RateLimit] = []
    for owner, bucket in parts:
        reading = parse_codex_rate_limits({"rateLimits": bucket})
        for window in reading.get("windows") or () if reading.get("status") == "ok" else ():
            slot = bucket.get(window.get("slot"))
            label = _length_label(slot.get("windowDurationMins") if isinstance(slot, dict) else None)
            name = str(window.get("window"))
            if owner is not None:
                name, label = f"{owner}:{name}", f"{owner}: {label}" if label else owner
            out.append(RateLimit(name=name, used_percent=window.get("used_percent"),
                                 resets_at=_str(window.get("reset_time")), label=label))
    return tuple(out)


def _length_label(mins: Any) -> str | None:
    """A window's label from its length in minutes as Codex reports it; None when it reports none."""
    if isinstance(mins, bool) or not isinstance(mins, (int, float)) or not math.isfinite(mins) or mins <= 0:
        return None
    whole = int(mins)
    if whole in LIMIT_LABELS:
        return LIMIT_LABELS[whole]
    for unit, word in ((1440, "day"), (60, "hour")):
        if whole % unit == 0:
            return f"{whole // unit}-{word} window"
    return f"{whole}-minute window"


def is_orchestrator(value: str) -> bool:
    return ORCHESTRATOR_WORD in value.lower().split("-")


def orchestrator_description(label: str) -> str:
    """The line for an Orchestrator: the planner is the name in its label's brackets, "Orchestrator (Neon)"."""
    inner = label[label.find("(") + 1: label.rfind(")")].strip() if "(" in label and label.endswith(")") else ""
    return ORCHESTRATOR_DESCRIPTION.format(planner=inner or "a larger model")


def listed_models(entries: Sequence[dict[str, str]]) -> tuple[ModelChoice, ...]:
    """The models of `agy models`, which lists one line a level, as the session lists them: one a model, with its
    levels."""
    found: dict[str, tuple[str, list[str]]] = {}
    for entry in entries:
        value, label = entry["id"], entry["label"]
        match = _LEVEL_LABEL.match(label)
        if match and value.endswith("-" + match[2].lower()):
            value, label = value[: -len(match[2]) - 1], match[1]
            found.setdefault(value, (label, []))[1].append(match[2].lower())
        else:
            found.setdefault(value, (label, []))
    order = ("minimal", "low", "medium", "high", "xhigh", "max")
    return tuple(ModelChoice(value, label, orchestrator_description(label) if is_orchestrator(value) else "",
                             efforts=tuple(sorted(levels, key=order.index)))
                 for value, (label, levels) in found.items())


async def read(agent: str, settings: Any) -> Listed | None:
    """What `agent` offers now, or None when it is not on this PC or did not say. Raises nothing."""
    try:
        return await READERS[agent](settings)
    except Exception:  # noqa: BLE001 - not installed, not signed in, changed: the list kept stays
        return None


async def _claude(settings: Any) -> Listed | None:
    from agent_bridge.backends.claude import read_claude_plan, resolve_claude_command
    from agent_bridge.runners import probe_env

    said = await read_claude_plan(resolve_claude_command(settings.claude_bin), env=probe_env(settings))
    models = claude_models(said.get("models") or [])
    return Listed(models, plan=plan_words(claude_limits(said.get("usage")))) if models else None


async def _codex(settings: Any) -> Listed | None:
    from agent_bridge.backends.codex import resolve_codex_command
    from agent_bridge.one_shot import ask
    from agent_bridge.runners import probe_env

    said = await ask(
        [*resolve_codex_command(settings.codex_bin), "app-server"],
        [{"jsonrpc": "2.0", "id": 1, "method": "initialize",
          "params": {"clientInfo": {"name": "agent-bridge", "version": "1"}, "capabilities": {}}},
         {"jsonrpc": "2.0", "method": "initialized", "params": {}},
         {"jsonrpc": "2.0", "id": 2, "method": "model/list", "params": {}},
         {"jsonrpc": "2.0", "id": 3, "method": "account/rateLimits/read", "params": {}}],
        lambda obj: str(obj["id"]) if obj.get("id") in (2, 3) and "method" not in obj else None, 2,
        env=probe_env(settings))
    models = codex_models(said.get("2", {}).get("result"))
    return Listed(models, plan=plan_words(codex_limits(said.get("3", {}).get("result")))) if models else None


async def _agy(settings: Any) -> Listed | None:
    from agent_bridge.backends.agy import NeonRunner

    models = listed_models(await NeonRunner(settings)._fetch_live_models())
    return Listed(models) if models else None


READERS: dict[str, Callable[[Any], Awaitable[Listed | None]]] = {"claude": _claude, "codex": _codex, "agy": _agy}


def entry_of(saved: dict[str, Any], agent: str) -> dict[str, Any]:
    return saved[agent] if isinstance(saved.get(agent), dict) else {}


def keep(state_dir: Path, agent: str, fields: dict[str, Any]) -> None:
    """Puts `fields` in `agent`'s entry, the file read again just before each write, so another agent's entry, or
    another window's, stays as it is there. A file that is there and cannot be read now is not written over."""
    def merged() -> dict[str, Any]:
        try:
            saved = json.loads(models_path(state_dir).read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):  # none yet, or not JSON: as `load` reads it
            saved = {}
        saved = saved if isinstance(saved, dict) else {}
        return {**saved, agent: {**entry_of(saved, agent), **fields}}

    with locked(models_path(state_dir)):  # read and written under one lock: two windows' entries both stay
        write_json(models_path(state_dir), merged)


def listed_at(state_dir: Path, agent: str) -> float:
    """When `agent` was last asked for its list beside a session (`fresh.py`); 0 for never."""
    at = entry_of(load(state_dir), agent).get("listed_at")
    return float(at) if isinstance(at, (int, float)) else 0.0


def read_at(state_dir: Path, agent: str) -> float:
    """When the list kept of `agent` was read, by a window or by the bridge; 0 for never."""
    at = entry_of(load(state_dir), agent).get("read_at")
    return max(listed_at(state_dir, agent), float(at) if isinstance(at, (int, float)) else 0.0)


def refreshed(state_dir: Path, agent: str, models: Sequence[ModelChoice], efforts: Sequence[str] = (), *,
              plan: str = "", now: float | None = None, told: bool = True) -> tuple[list[str], list[str]]:
    """Keeps a list read beside the sessions: the model and level last used stay. Gives the names that are new and
    those that went since the last such list; none at the first. With `told` off nobody is there to read them (the
    bridge, `facts.py`): a window asks for its list as if this one had not been read, and gives them then."""
    now = time.time() if now is None else now
    labels = list(dict.fromkeys(m.label for m in models))
    before = entry_of(load(state_dir), agent).get("listed")
    fields: dict[str, Any] = {"models": [asdict(m) for m in models], "read_at": now}
    if told:
        fields.update(listed=labels, listed_at=now)
    if efforts:
        fields["efforts"] = list(efforts)
    if plan:
        fields.update(plan=plan, plan_at=now)
    keep(state_dir, agent, fields)
    if not isinstance(before, list):
        return [], []
    return [label for label in labels if label not in before], [str(old) for old in before if old not in labels]

"""Which model takes a job whose caller named none: the cheapest one good enough, its cost weighed by how much of its
plan is left. Code only: no model is asked, nothing is fetched, and a missing reading never holds a job up.

The caller says the kind of job and its size (`KINDS`, `SIZES`). What there is to pick from is what each plan listed
last (`model_names`); how good and how dear each is comes from a public table kept beside this file
(`agent_scores.json`, LMArena, CC BY 4.0), by family, so a new version starts in the place of the one before it. A model
the table does not know is not picked by itself. The plans' state is the last quota reading kept, whatever its age:
a window whose reset has passed counts for nothing.

A model the caller named always wins and never comes here. Nothing here can reach a paid service: the candidates are
the agents' own plans, and `paid.py` stands in front of every job."""

from __future__ import annotations

import json
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import cache
from pathlib import Path
from typing import Any

from agent_bridge import model_names

# The least score a job of normal size asks for, on the table's scale (2026-12-12: 0.33 the best, 0 the middle).
KINDS = {"look-up": -0.10, "read": -0.05, "edit": 0.05, "writing": 0.09, "build": 0.12, "review": 0.16, "hard": 0.20}
SIZES = {"small": -0.04, "normal": 0.0, "large": 0.05}
AGENTS = {"codex": "codex", "agy": "neon", "claude": "claude", "nvidia": "nvidia"}  # the lists' names, and backends
WEEK_HOURS = 168.0
CHEAPER_MOST, DEARER_MOST = 0.5, 4.0  # how far a plan's pace can move a cost
# A plan drained fast by few jobs, and the owner's own one, which their sessions live on: dearer than they look.
KEPT_BACK = {"agy_claude_gpt": 3.0, "claude": 1.5}
NAMED_ONLY = frozenset({"fable"})  # the dearest, with a week of its own on the plan: only when it is asked for
NEARLY_OUT = 10.0  # percent left under which a plan is kept for jobs that name it
KNOWN_IDS = {"codex": ("Astra", "Sol", "Terra", "Luna"), "agy": ("Neon", "Carbon", "Hydrogen")}  # with no list kept


@dataclass(frozen=True)
class Candidate:
    backend: str
    model: str  # what the backend is given
    label: str
    effort: str
    score: float
    cost: float


@dataclass(frozen=True)
class Picked:
    backend: str
    model: str
    effort: str
    why: str


@cache
def _table() -> tuple[tuple[str, tuple[int, ...], str, float, float], ...]:
    raw = json.loads(Path(__file__).with_name("agent_scores.json").read_text(encoding="utf-8"))
    return tuple((*_key(row["model"]), row["level"], float(row["score"]), float(row["cost"])) for row in raw["models"])


def _key(label: str) -> tuple[str, tuple[int, ...]]:
    words, version = model_names.family(label.rsplit("/", 1)[-1])
    return " ".join(w for w in words.split() if w not in model_names.BRANDS), version


def scored(label: str) -> list[tuple[str, float, float]]:
    """The table's (level, score, cost) rows for a model: its own version's, else the nearest version's before it,
    else the oldest after it."""
    words, version = _key(label)
    rows = [row for row in _table() if row[0] == words]
    if not rows:
        return []
    versions = sorted({row[1] for row in rows})
    nearest = max((v for v in versions if not version or v <= version), default=versions[0])
    return [(level, score, cost) for _, v, level, score, cost in rows if v == nearest]


def candidates(state_dir: Path) -> list[Candidate]:
    """Every scored model and level the plans list, the newest of each family only."""
    saved, found = model_names.load(state_dir), []
    for agent, backend in AGENTS.items():
        entry = saved.get(agent)
        raw = entry.get("models") if isinstance(entry, dict) else None
        listed = [(m["id"], m["label"], m.get("efforts") or ()) for m in raw or () if isinstance(m, dict)
                  and isinstance(m.get("id"), str) and isinstance(m.get("label"), str)]
        if not listed:  # the CLI resolves a family's bare name to its newest model
            listed = [(name.lower(), name, ()) for name in KNOWN_IDS.get(agent, ())]
        newest = set(model_names.current(label for _, label, _ in listed))
        for model, label, levels in listed:
            if label not in newest or NAMED_ONLY & set(_key(label)[0].split()):
                continue
            for level, score, cost in scored(label):
                effort = "xhigh" if level == "max" else level
                if levels and effort not in levels and level not in levels:
                    continue
                found.append(Candidate(backend, model, label, effort, score, cost))
    return found


def weight(pool: str, view: Mapping[str, Any] | None, now: datetime) -> float | None:
    """What a plan's state makes of a cost: under 1 with plenty left for the time to its reset, over 1 when it is
    going fast; None when the plan is all but used up. 1 with no reading."""
    kept_back = KEPT_BACK.get(pool, 1.0)
    for name in ("five_hour", "weekly"):
        window = (view or {}).get(name)
        left, reset = _left(window, now)
        if left is None:
            continue
        if left < (NEARLY_OUT if name == "weekly" else 3.0):
            return None
        if name == "weekly" and reset is not None:
            hours = min(WEEK_HOURS, max(1.0, (reset - now).total_seconds() / 3600))
            pace = (left / 100) / (hours / WEEK_HOURS)
            return kept_back * min(DEARER_MOST, max(CHEAPER_MOST, 1 / pace))
    return kept_back


def _left(window: Any, now: datetime) -> tuple[float | None, datetime | None]:
    """The percent left and the reset of a window; None for one with no reading or whose reset has passed."""
    if not isinstance(window, Mapping) or not isinstance(window.get("left_percent"), (int, float)):
        return None, None
    try:
        reset = datetime.fromisoformat(str(window.get("reset_time")).replace("Z", "+00:00"))
    except ValueError:
        return float(window["left_percent"]), None
    reset = reset if reset.tzinfo else reset.replace(tzinfo=timezone.utc)
    return (None, None) if reset <= now else (float(window["left_percent"]), reset)


def pick(found: Iterable[Candidate], kind: str, size: str, pools: Mapping[str, Mapping[str, Any]], *,
         pool_of: Any, resting: Collection[str] = (), now: datetime | None = None) -> Picked | None:
    """The model for a job, or None when there is none to pick from. `pools` is the quota view's entries by pool,
    `pool_of(backend, model)` a model's pool, `resting` the pools that just refused a job."""
    now = now or datetime.now(timezone.utc)
    bar = KINDS[kind] + SIZES[size]
    weighed = []
    for one in found:
        pool = pool_of(one.backend, one.model)
        by = None if pool in resting else weight(pool, pools.get(pool), now)
        if by is not None:
            weighed.append((one, pool, one.cost * by))
    if not weighed:
        return None
    enough = [w for w in weighed if w[0].score >= bar]
    best = min(enough, key=lambda w: (w[2], -w[0].score)) if enough else max(weighed, key=lambda w: (w[0].score, -w[2]))
    one, pool, _ = best
    left, _ = _left((pools.get(pool) or {}).get("weekly"), now)
    job = " ".join([*([size] if size != "normal" else []), "hard job" if kind == "hard" else kind])
    why = f"{job}: " + ("cheapest that is good enough" if enough else "the best there is now")
    return Picked(one.backend, one.model, one.effort, why + (f", {left:.0f}% of its week left" if left is not None else ""))

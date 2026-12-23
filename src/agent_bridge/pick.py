"""Which model takes a job whose caller named none: the cheapest one good enough, its cost weighed by how much of its
plan is left. Code only: no model is asked, nothing is fetched, and a missing reading never holds a job up.

The caller says the kind of job and its size (`KINDS`, `SIZES`). What there is to pick from is what each plan listed
last (`model_names`); how good and how dear each is comes from a public table (`scores.py`: LMArena, CC BY 4.0), by
family, so a new version starts in the place of the one before it. A model the table does not know is not picked by
itself. A kind of job the owner gave a model of their own choice (`/jobs`, `jobs` in abc's settings file) goes there. The plans' state is the last quota reading kept, whatever its age:
a window whose reset has passed counts for nothing.

A model the caller named always wins and never comes here. Nothing here can reach a paid service: the candidates are
the agents' own plans, and `paid.py` stands in front of every job."""

from __future__ import annotations

import json
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agent_bridge import model_names, scores

# The least score a job of normal size asks for, on the table's scale (2026-12-12: 0.33 the best, 0 the middle).
KINDS = {"look-up": -0.10, "read": -0.05, "edit": 0.05, "writing": 0.09, "build": 0.12, "review": 0.16, "hard": 0.20}
CODE_KINDS = frozenset({"edit", "build", "review"})  # judged by the score for code, where there is one
SIZES = {"small": -0.04, "normal": 0.0, "large": 0.05}
AGENTS = {"codex": "codex", "agy": "neon", "claude": "claude", "nvidia": "nvidia",  # the lists' names, and backends
          "openrouter": "openrouter"}
WEEK_HOURS = 168.0
CHEAPER_MOST, DEARER_MOST = 0.5, 4.0  # how far a plan's pace can move a cost
# A plan drained fast by few jobs, and the owner's own one, which their sessions live on: dearer than they look.
KEPT_BACK = {"agy_claude_gpt": 3.0, "claude": 1.5}
NAMED_ONLY = frozenset({"fable"})  # the dearest, with a week of its own on the plan: only when it is asked for
NEARLY_OUT = 10.0  # percent left under which a plan is kept for jobs that name it
REST_SECONDS = 3600.0  # how long no job is given unasked to a plan that just refused one for its limits
KNOWN_IDS = {"codex": ("Astra", "Sol", "Terra", "Luna"), "agy": ("Neon", "Carbon", "Hydrogen")}  # with no list kept


@dataclass(frozen=True)
class Candidate:
    backend: str
    model: str  # what the backend is given
    label: str
    effort: str
    score: float
    cost: float
    code: float | None = None

    def good(self, kind: str) -> float:
        return self.code if self.code is not None and kind in CODE_KINDS else self.score


@dataclass(frozen=True)
class Picked:
    backend: str
    model: str
    effort: str
    why: str


def _key(label: str) -> tuple[str, tuple[int, ...]]:
    words, version = model_names.family(label.rsplit("/", 1)[-1])
    return " ".join(w for w in words.split() if w not in model_names.BRANDS), version


def scored(label: str, table: Iterable[scores.Row]) -> list[scores.Row]:
    """The table's rows for a model: its own version's, else the nearest version's before it,
    else the oldest after it."""
    words, version = _key(label)
    rows = [(found[1], row) for row in table if (found := _key(row.model))[0] == words]
    if not rows:
        return []
    versions = sorted({v for v, _ in rows})
    nearest = max((v for v in versions if not version or v <= version), default=versions[0])
    own = [row for v, row in rows if v == nearest]
    exact = any(row.level == "xhigh" for row in own)  # `max` stands in for it only where it is not there
    return [row for row in own if not (exact and row.level == "max")]


def candidates(state_dir: Path) -> list[Candidate]:
    """Every scored model and level the plans list, the newest of each family only. Of a provider whose models are
    checked (`model_health.PROVIDERS`), only those its record says work."""
    from agent_bridge.backends import model_health

    saved, found = model_names.load(state_dir), []
    table = scores.table(state_dir)[1]
    for agent, backend in AGENTS.items():
        entry = saved.get(agent)
        raw = entry.get("models") if isinstance(entry, dict) else None
        listed = [(m["id"], m["label"], m.get("efforts") or ()) for m in raw or () if isinstance(m, dict)
                  and isinstance(m.get("id"), str) and isinstance(m.get("label"), str)]
        if agent in model_health.PROVIDERS:
            works = set(model_health.working(state_dir, agent))
            listed = [one for one in listed if one[0] in works]
        if not listed:  # the CLI resolves a family's bare name to its newest model
            listed = [(name.lower(), name, ()) for name in KNOWN_IDS.get(agent, ())]
        newest = set(model_names.current(label for _, label, _ in listed))
        for model, label, levels in listed:
            if label not in newest or NAMED_ONLY & set(_key(label)[0].split()):
                continue
            for row in scored(label, table):
                effort = "xhigh" if row.level == "max" else row.level
                if levels and effort not in levels and row.level not in levels:
                    continue
                found.append(Candidate(backend, model, label, effort, row.score, row.cost, row.code))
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
    enough = [w for w in weighed if w[0].good(kind) >= bar]
    best = min(enough, key=lambda w: (w[2], -w[0].good(kind))) if enough else max(
        weighed, key=lambda w: (w[0].good(kind), -w[2]))
    one, pool, _ = best
    left, _ = _left((pools.get(pool) or {}).get("weekly"), now)
    job = " ".join([*([size] if size != "normal" else []), "hard job" if kind == "hard" else kind])
    why = f"{job}: " + ("cheapest that is good enough" if enough else "the best there is now")
    return Picked(one.backend, one.model, one.effort, why + (f", {left:.0f}% of its week left" if left is not None else ""))


def leaders(state_dir: Path, pool_of: Any, agents: Collection[str]) -> dict[str, Candidate]:
    """What each kind of job of normal size goes to with every plan even: the choice itself, without today's quota."""
    if not model_names.load(state_dir):  # no plan read yet: nothing to say of it
        return {}
    names = {AGENTS[agent] for agent in agents if agent in AGENTS}
    found = [c for c in candidates(state_dir) if c.backend in names]
    out = {}
    for kind in KINDS:
        chosen = pick(found, kind, "normal", {}, pool_of=pool_of)
        if chosen is not None:
            out[kind] = next(c for c in found if (c.backend, c.model, c.effort) == (chosen.backend, chosen.model,
                                                                                    chosen.effort))
    return out


def ranked(found: Iterable[Candidate], agents: Iterable[str], pools: Mapping[str, Mapping[str, Any]], *,
           pool_of: Any, kind: str = "build", size: str = "normal",
           now: datetime | None = None) -> list[tuple[str, Picked | None]]:
    """The agents (abc's names, `AGENTS`) in the order `pick` would give them a job of this kind: the one whose model
    it picks first, then the one it picks with that one gone, and so on. Those it picks none of (no model listed and
    scored, or every plan all but used up) come after, in the order given, with None."""
    found, left, out = list(found), list(agents), []
    while left:
        backends = {AGENTS.get(agent, agent) for agent in left}
        chosen = pick([c for c in found if c.backend in backends], kind, size, pools, pool_of=pool_of, now=now)
        if chosen is None:
            break
        agent = next(agent for agent in left if AGENTS.get(agent, agent) == chosen.backend)
        out.append((agent, chosen))
        left.remove(agent)
    return out + [(agent, None) for agent in left]


def spoken(label: str, effort: str | None) -> str:
    return " ".join(part for part in (model_names.short_name(label), effort) if part)


def find(state_dir: Path, words: str) -> tuple[str, str, str, str | None] | None:
    """(backend, id, label, level) of a model the owner types for a kind of job ("terra", "Astra 6.3 high"): the newest
    of the family when no version is given; of a provider whose models are checked, as its one matcher finds it
    (`model_health.match`: a working one first), else as for the others. None when no plan lists it."""
    from agent_bridge.backends import model_health

    parts = words.lower().split()
    level = parts.pop() if len(parts) > 1 and parts[-1] in scores.LEVELS else None
    want, saved = " ".join(parts), model_names.load(state_dir)
    for agent, backend in AGENTS.items():
        entry = saved.get(agent)
        raw = entry.get("models") if isinstance(entry, dict) else None
        listed = [m for m in raw or () if isinstance(m, dict) and isinstance(m.get("id"), str)
                  and isinstance(m.get("label"), str)]
        hits: list[dict[str, Any]] = []
        if agent in model_health.PROVIDERS:  # "super", "qwen", "nemotron": the provider's one matcher of names
            found = model_health.match(state_dir, agent, want)
            hits = [m for m in listed if m["id"] == found] or (
                [{"id": found, "label": found}] if found in model_health.states(state_dir, agent) else [])
        if not hits:
            hits = [m for m in listed if want in (m["id"].lower(), m["label"].lower(),
                                                  model_names.short_name(m["label"]).lower(), _key(m["label"])[0])]
        if hits:
            best = max(hits, key=lambda m: _key(m["label"])[1])
            levels = best.get("efforts") or ()
            if level and levels and level not in levels:
                return None
            return backend, best["id"], best["label"], "xhigh" if level == "max" else level
    return None


def fixed(state_dir: Path, kind: str) -> tuple[str, str, str | None] | None:
    """(backend, model, level) the owner gave this kind of job, from abc's settings file."""
    try:
        raw = json.loads((Path(state_dir) / "chat" / "config.json").read_text(encoding="utf-8"))["jobs"][kind]
        backend, model, *level = raw.split()
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    return (backend, model, level[0] if level else None) if backend in AGENTS.values() else None

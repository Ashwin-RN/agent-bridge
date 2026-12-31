"""Which model takes a job whose caller named none: the cheapest one good enough, or a better one about as cheap, the
cost weighed by how much of its plan is left. Code only: no model is asked, nothing is fetched, and a missing reading never holds a job up.

The caller says the kind of job and its size (`KINDS`, `SIZES`). What there is to pick from is what each plan listed
last (`model_names`); how good and how dear each is comes from a public table (`scores.py`: LMArena, CC BY 4.0), by
family, so a new version starts in the place of the one before it, and for the levels the table has not measured is
worked out from those it has (`rated`). A model the table does not know is not picked by itself, nor is a family the
owner avoids (`/jobs avoid luna`, `avoid` in abc's settings file). A kind of job the owner gave a model of their own
choice (`/jobs edit terra`, `jobs` there) goes to it. The plans' state is the last quota reading kept, whatever its
age: a window whose reset has passed counts for nothing.

A model the caller named always wins and never comes here. Nothing here can reach a paid service: the candidates are
the agents' own plans, and `paid.py` stands in front of every job."""

from __future__ import annotations

import json
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agent_bridge import model_names, model_notes, scores

# The least score a job of normal size asks for, on the table's scale (2026-12-12: 0.33 the best, 0 the middle).
KINDS = {"look-up": -0.10, "read": -0.05, "edit": 0.05, "writing": 0.09, "build": 0.12, "review": 0.16, "hard": 0.20}
CODE_KINDS = frozenset({"edit", "build", "review"})  # judged by the score for code, where there is one
SIZES = {"small": -0.04, "normal": 0.0, "large": 0.05}
EFFORTS = ("low", "medium", "high", "xhigh")
LIGHT = frozenset({"look-up", "read"})  # what a model at `low` is good enough for, whatever its score
# A level under the lowest one measured: its score and cost are the measured level's, less this for each step between.
# Models the table has at two levels lose about 0.035 a step, and cost 0.43 times as much (2026-12-17); the score is
# taken twice as far down, so that a guess has to clear a bar by what it may be off.
STEP_SCORE, STEP_COST = 0.07, 0.43
AGENTS = {"codex": "codex", "agy": "neon", "claude": "claude", "nvidia": "nvidia",  # the lists' names, and backends
          "openrouter": "openrouter"}
WINDOWS = {"five_hour": 5.0, "weekly": 168.0}  # a plan's windows, in hours
CHEAPER_MOST, DEARER_MOST = 0.5, 4.0  # how far a plan's pace can move a cost
CLOSE = 1.5  # costs are rough: of those within this much of the least, the best model has the job
# A plan drained fast by few jobs, and the owner's own one, which their sessions live on: dearer than they look.
KEPT_BACK = {"agy_claude_gpt": 3.0, "claude": 1.5}
LAPSING = 0.1  # a week about to end with much of it unused: a job on that plan costs next to nothing
NAMED_ONLY = frozenset({"fable"})  # the dearest, with a week of its own on the plan: only when it is asked for
NEARLY_OUT = {"five_hour": 3.0, "weekly": 10.0}  # percent left under which a plan is kept for jobs that name it
SAID_UNDER = 10.0  # percent left of a window under which a job that starts on the plan says so
REST_SECONDS = 3600.0  # how long no job is given unasked to a plan that just refused one for its limits
KNOWN_IDS = {"codex": ("Astra", "Sol", "Terra", "Luna"), "agy": ("Neon", "Carbon", "Hydrogen"),  # with no list kept
             "claude": ("Haiku", "Sonnet", "Opus")}


@dataclass(frozen=True)
class Candidate:
    backend: str
    model: str  # what the backend is given
    label: str
    effort: str
    score: float
    cost: float
    code: float | None = None
    measured: bool = True  # whether the table has this level, or its figures are worked out

    def good(self, kind: str) -> float:
        return self.code if self.code is not None and kind in CODE_KINDS else self.score

    def fits(self, kind: str, bar: float) -> bool:
        return self.good(kind) >= bar and (self.effort != "low" or kind in LIGHT)


@dataclass(frozen=True)
class Listed:
    """A model a plan lists."""

    agent: str  # abc's name of whose plan it is on (`AGENTS`)
    model: str
    label: str
    levels: tuple[str, ...]  # none when the plan does not say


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


def family(label: str) -> str:
    """The words a model shares with its other versions: "astra", "nemotron super vl"."""
    return _key(label)[0]


def listed(state_dir: Path) -> list[Listed]:
    """The models the plans list, the newest of each family only. Of a provider whose models are checked
    (`model_health.PROVIDERS`), only those its record says work."""
    from agent_bridge.backends import model_health

    saved, found = model_names.load(state_dir), []
    for agent in AGENTS:
        entry = saved.get(agent)
        raw = entry.get("models") if isinstance(entry, dict) else None
        here = [Listed(agent, m["id"], m["label"], tuple(m.get("efforts") or ())) for m in raw or ()
                if isinstance(m, dict) and isinstance(m.get("id"), str) and isinstance(m.get("label"), str)]
        if agent in model_health.PROVIDERS:
            works = set(model_health.working(state_dir, agent))
            here = [one for one in here if one.model in works]
        if not here:  # the CLI resolves a family's bare name to its newest model
            here = [Listed(agent, name.lower(), name, ()) for name in KNOWN_IDS.get(agent, ())]
        newest = set(model_names.current(one.label for one in here))
        found += [one for one in here if one.label in newest]
    return found


def rated(one: Listed, table: Iterable[scores.Row]) -> list[Candidate]:
    """A listed model at each level it is offered at, as good and as dear as the table says. A level between two
    measured ones lies between them; one under the lowest is guessed low (`STEP_SCORE`); of one over the highest
    nothing is known, and it is left out."""
    rows = {EFFORTS.index("xhigh" if row.level == "max" else row.level): row for row in scored(one.label, table)}
    note, out = model_notes.find(one.label), []
    share = note.share if note is not None and _key(one.label)[1] in (note.version, ()) else 1.0
    for n, effort in enumerate(EFFORTS):
        if not (effort in one.levels or (n in rows and (not one.levels or rows[n].level in one.levels))):
            continue
        under, over = max((m for m in rows if m <= n), default=None), min((m for m in rows if m >= n), default=None)
        if over is None:
            continue
        high = rows[over]
        if under is None:
            steps = over - n
            score, cost = high.score - steps * STEP_SCORE, high.cost * STEP_COST**steps
            code = None if high.code is None else high.code - steps * STEP_SCORE
        else:
            low, part = rows[under], (n - under) / (over - under) if over > under else 0.0
            score = low.score + part * (high.score - low.score)
            cost = low.cost ** (1 - part) * high.cost**part
            code = None
            if low.code is not None or high.code is not None:
                ends = [row.score if row.code is None else row.code for row in (low, high)]
                code = ends[0] + part * (ends[1] - ends[0])
        out.append(Candidate(AGENTS[one.agent], one.model, one.label, effort, score, cost / share, code, n in rows))
    return out


def candidates(state_dir: Path) -> list[Candidate]:
    """What there is to pick from: every scored model the plans list, at each of its levels, but those kept for jobs
    that name them and those the owner avoids."""
    table, avoids = scores.table(state_dir)[1], avoided(state_dir)
    return [found for one in listed(state_dir) if not NAMED_ONLY & set(family(one.label).split())
            and family(one.label) not in avoids for found in rated(one, table)]


def weight(pool: str, view: Mapping[str, Any] | None, now: datetime) -> float | None:
    """What a plan's state makes of a cost: under 1 with plenty of its week left for the time to the reset, over 1 when
    that is going fast; its five hours make it dearer when they go fast, and never cheaper. None when either is all but
    used up. 1 with no reading. Any plan, one kept back too, is spent while its week is about to lapse with much of it
    unused (the quota view's `use_before_reset`, which it never says of the owner's own Claude plan)."""
    paces = {}
    for name, whole in WINDOWS.items():
        left, reset = _left((view or {}).get(name), now)
        if left is None:
            continue
        if left < NEARLY_OUT[name]:
            return None
        if reset is not None:
            hours = min(whole, max(whole / WINDOWS["weekly"], (reset - now).total_seconds() / 3600))
            paces[name] = (hours / whole) / (left / 100)
    hurry = max(1.0, paces.get("five_hour", 1.0))
    if (view or {}).get("priority") == "use_before_reset":
        return LAPSING * min(DEARER_MOST, hurry)
    pace = max(CHEAPER_MOST, paces.get("weekly", 1.0)) * hurry
    return KEPT_BACK.get(pool, 1.0) * min(DEARER_MOST, pace)


def running_out(view: Mapping[str, Any] | None) -> list[str]:
    """What a plan has nearly used up, in words: "4% of its 5-hour limit (resets in 1h 5m)"."""
    said = []
    for name, words in (("five_hour", "5-hour"), ("weekly", "weekly")):
        window = (view or {}).get(name)
        left, reset = _left(window, datetime.now(timezone.utc))
        if left is not None and left < SAID_UNDER:
            back = f" (resets in {window['resets_in']})" if reset and window.get("resets_in") else ""
            said.append(f"{left:g}% of its {words} limit{back}")
    return said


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
         pool_of: Any, resting: Collection[str] = (), now: datetime | None = None,
         effort: str | None = None) -> Picked | None:
    """The model for a job, or None when there is none to pick from. `pools` is the quota view's entries by pool,
    `pool_of(backend, model)` a model's pool, `resting` the pools that just refused a job. With an `effort` the job is
    to run at, the models are compared at that one."""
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
    at = [w for w in weighed if w[0].effort == effort]
    weighed = at or weighed  # with no score at that level, what there is of others is the nearest thing to go by
    enough = [w for w in weighed if w[0].fits(kind, bar)]

    def of(some: list[Any]) -> Any:
        """The best of those that cost about as little as the cheapest of them."""
        most = min(w[2] for w in some) * CLOSE
        return max((w for w in some if w[2] <= most), key=lambda w: (w[0].good(kind), -w[2]))

    if enough:  # first against every plan, then against the rest of the plan it is on
        plan = of(enough)[1]
        best = of([w for w in enough if w[1] == plan])
    else:
        best = max(weighed, key=lambda w: (w[0].good(kind), -w[2]))
    one, pool, _ = best
    left, _ = _left((pools.get(pool) or {}).get("weekly"), now)
    job = " ".join([*([size] if size != "normal" else []), "hard job" if kind == "hard" else kind])
    if effort and not at:
        why = f"{job}: no score at {effort}, judged at {one.effort or 'its own level'}"
    elif enough:
        why = f"{job}: cheapest that is good enough"
    else:
        why = f"{job}: the best there is now" + (f", none is good enough at {effort}" if effort else "")
    return Picked(one.backend, one.model, effort or one.effort, why + (f", {left:.0f}% of its week left" if left is not None else ""))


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
    (`model_health.match`: a working one first), else as for the others. A route in front ("claude:opus") looks on that
    plan alone. None when no plan lists it."""
    from agent_bridge.backends import model_health

    route, sep, rest = words.strip().lower().partition(":")
    only, words = (route, rest) if sep and route in AGENTS else (None, words)
    parts = words.lower().split()
    level = parts.pop() if len(parts) > 1 and parts[-1] in scores.LEVELS else None
    want, saved = " ".join(parts), model_names.load(state_dir)
    for agent, backend in AGENTS.items():
        if only not in (None, agent):
            continue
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


def _config(state_dir: Path) -> dict[str, Any]:
    """abc's settings file, read as a job starts."""
    try:
        raw = json.loads((Path(state_dir) / "chat" / "config.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def fixed(state_dir: Path, kind: str) -> tuple[str, str, str | None] | None:
    """(backend, model, level) the owner gave this kind of job, from abc's settings file."""
    try:
        backend, model, *level = _config(state_dir)["jobs"][kind].split()
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
    return (backend, model, level[0] if level else None) if backend in AGENTS.values() else None


def avoided(state_dir: Path) -> frozenset[str]:
    """The families (`family`) the owner wants no job given to unless they name it."""
    raw = _config(state_dir).get("avoid")
    return frozenset(one.strip().lower() for one in raw if isinstance(one, str) and one.strip()
                     ) if isinstance(raw, list) else frozenset()

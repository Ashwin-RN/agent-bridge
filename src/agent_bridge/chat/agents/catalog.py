"""What `abc agent models` answers: the models a job can run on now, a line each, for the lead to choose from. What each
is good for and weak at comes from a dated file (`model_notes.json`), how good and how dear each of its levels is from
the public table the picker goes by (`pick.rated`), what is left of its plan from the last reading kept. A route that
bills by use is left out, and so are models of a provider that its record does not say work."""

from __future__ import annotations

from collections.abc import Collection
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agent_bridge import model_names, model_notes, paid, pick, scores
from agent_bridge.backends import model_health
from agent_bridge.config import Settings, classify_quota_pool

HOW = ('Leave --model out and abc picks one. To choose yourself: --model "NAME LEVEL" --why "REASON", a few words with no '
       "% or $ (they make abc ask the owner first); with no level abc sets it. Try a higher level before a dearer model.")
FIGURES = ("After each level: how good (the public agent score, times 100) / what a usual task takes of the plan (list "
           "price in cents); ~ is a guess.")
AVOIDED = "the owner wants no job on it unless they name it."
NAMES = {"codex": "Codex", "agy_gemini": "Antigravity, Gemini", "agy_claude_gpt": "Antigravity, Claude and GPT",
         "claude": "Claude", "nvidia": "NVIDIA", "openrouter": "OpenRouter"}
WINDOWS = {"weekly": "its week", "five_hour": "its five hours"}


def _plan(pool: str, view: dict[str, Any], resting: bool, now: datetime) -> str:
    left = [f"{percent:.0f}% of {words} left" for name, words in WINDOWS.items()
            if (percent := pick._left(view.get(name), now)[0]) is not None]
    kept = ("refused a job for its limits within the last hour, so not to be chosen" if resting else
            "all but used up, so not to be chosen" if pick.weight(pool, view, now) is None else None)
    said = "; ".join(part for part in (", ".join(left), kept, model_notes.plan(pool)) if part)
    return NAMES.get(pool, pool) + (f" ({said})" if said else "")


def _spoken(state_dir: Path, one: pick.Listed) -> str:
    """The name `--model` finds it by: with its route in front where another plan has one of that name."""
    name = model_health.spoken(one.model) if one.agent in model_health.PROVIDERS else model_names.short_name(one.label)
    found = pick.find(state_dir, name)
    return name if found is not None and found[:2] == (pick.AGENTS[one.agent], one.model) else f"{one.agent}:{name}"


def models(state_dir: Path, settings: Settings, routes: Collection[str], resting: Collection[str] = ()
           ) -> tuple[str, dict[str, Any]]:
    """The list as text, and the same as data. Reads files: run it off the event loop."""
    from agent_bridge.chat.cli import plan_pools

    now, pools = datetime.now(timezone.utc), plan_pools(state_dir)
    table, avoids = scores.table(state_dir)[1], pick.avoided(state_dir)
    known = model_names.load(state_dir)  # of a plan not read yet nothing can be chosen by name
    free = [route for route in routes if route in pick.AGENTS and known.get(route)
            and paid.refusal(pick.AGENTS[route], settings) is None]
    rows: dict[str, list[dict[str, Any]]] = {}
    for one in pick.listed(state_dir):
        if one.agent not in free or one.model == "default":  # Claude Code's `default` is one of the others
            continue
        note = model_notes.find(one.label)
        rows.setdefault(classify_quota_pool(pick.AGENTS[one.agent], one.model), []).append({
            "name": _spoken(state_dir, one), "route": one.agent, "model": one.model,
            "avoid": pick.family(one.label) in avoids,
            "good": note.good if note is not None else None, "weak": note.weak if note is not None else None,
            "levels": [{"level": c.effort, "score": round(c.score * 100), "use": round(c.cost * 100),
                        "guess": not c.measured} for c in pick.rated(one, table)]})
    if not rows:
        return "abc knows no model yet: it reads your plans a few seconds after a window opens.", {"plans": []}
    lines, plans = [HOW, FIGURES], []
    for pool, found in rows.items():
        head = _plan(pool, pools.get(pool) or {}, pool in resting, now)
        plans.append({"plan": pool, "state": head, "models": found})
        lines += ["", f"{head}:", *(_line(row) for row in found)]
    found = [c for c in pick.candidates(state_dir) if c.backend in {pick.AGENTS[route] for route in free}]
    by_model: dict[str, list[str]] = {}
    for kind in pick.KINDS:
        own = pick.fixed(state_dir, kind)
        picked = pick.pick(found, kind, "normal", pools, pool_of=classify_quota_pool, resting=resting)
        if own is not None and own[0] in {pick.AGENTS[route] for route in free}:
            by_model.setdefault(" ".join(part for part in own[1:] if part) + " (the owner's choice)", []).append(kind)
        elif picked is not None:
            label = next(c.label for c in found if (c.backend, c.model) == (picked.backend, picked.model))
            by_model.setdefault(pick.spoken(label, picked.effort), []).append(kind)
    if by_model:
        lines += ["", "abc picks now, for a job of normal size: "
                  + "; ".join(f"{', '.join(kinds)}: {name}" for name, kinds in by_model.items()) + "."]
    lines.append(f"What each is good for was last checked on {model_notes.checked()}.")
    return "\n".join(lines), {"plans": plans, "picks": {kind: name for name, kinds in by_model.items() for kind in kinds}}


def _line(row: dict[str, Any]) -> str:
    if row["avoid"]:
        return f"- {row['name']}: {AVOIDED}"
    said = f"{row['good']}. Weak: {row['weak']}." if row["good"] else "nothing noted of it yet."
    levels = ", ".join(f"{one['level']} {'~' if one['guess'] else ''}{one['score']}/{one['use']}" for one in row["levels"])
    return f"- {row['name']}: {said}" + (f" {levels}" if levels else "")

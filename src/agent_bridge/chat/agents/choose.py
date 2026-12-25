"""Which model takes a job: the one the owner named, the one the owner gave this kind of job (`/jobs`), the lead's own
choice when it gives a reason, else the picker's (`pick.py`: the cheapest good enough for the kind and size, weighed by
what is left of each plan, from the plans' last readings kept in the bridge's database, read only). Nothing that bills
by use is ever chosen unasked: `paid.refusal` stands in front of every choice, a named model included, as it does for
the bridge's jobs. A lead's choice is held to more: no model the owner avoids, and none on a plan that is all but used
up or has just refused a job for its limits. What the lead chooses from is `catalog.py`'s list.

A provider whose models are checked (`model_health`) has its names found by its one matcher ("super", "qwen"), and a
model of it named that its record says, not long ago, is down or not on the API is refused with the line that says
why and which models work (`model_health.refusal`); the picker takes only its models known to work. Of OpenRouter
("glm", "intellect", `openrouter:glm`) the names find only free ids, and an id that is not one (a paid model) is refused
with the line that says so; its key and the model's price are checked as the job's session starts
(`chat/nvidia.py`'s `OpenRouterOrchestrator`, the bridge's locks 2 and 3), before anything is sent.

Read the files here off the event loop (`asyncio.to_thread`): the plans' lists and the quota readings are files.
"""

from __future__ import annotations

from collections.abc import Collection
import dataclasses
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from agent_bridge import paid, pick, scores
from agent_bridge.backends import keyed, model_health
from agent_bridge.config import Settings

ROUTE_OF = {backend: route for route, backend in pick.AGENTS.items()}  # the bridge's backend names to abc's routes
NAMED = "named by the owner"
OWN_CHOICE = "{kind} jobs go there by the owner's own choice (/jobs)"
NO_PICK = ("abc agent: no model to pick for a {job}: no agent this window runs jobs on lists a model the public scores "
           "know, or every plan is all but used up. Name a model the owner chose with --model.")
NOT_LISTED = ("abc agent: no plan lists a model called {model!r}. Give it as the model picker names it (\"terra\", "
              "\"Astra 6.3 high\"), or as ROUTE:MODEL ({routes}).")
NOT_HERE = "abc agent: {model} runs on {route}, which this window does not run jobs on."
LEADS = "the lead's choice: {reason}"
NOT_OFFERED = ("abc agent: {model} is not one of the models to choose from. Take one from `abc agent models`, or leave "
               "--model out.")
AVOIDED = ("abc agent: the owner wants no job on {model} unless they name it. If they did, leave --why out. Else leave "
           "--model out, or take another from `abc agent models`.")
SPENT = ("abc agent: the plan {model} is on {why}, so it is kept for jobs the owner names. Leave --model out, or take "
         "another from `abc agent models`.")
USED_UP, REFUSED = "is all but used up", "refused a job for its limits within the last hour"


class ChooseError(Exception):
    """No model can take the job. The message is fit to show."""


@dataclass(frozen=True)
class Chosen:
    route: str  # abc's route: claude, codex, agy, nvidia, openrouter
    model: str | None  # what the route is given
    label: str  # the model's name for people
    effort: str | None
    why: str
    named: bool = False
    reason: str = ""  # the lead's own, when the model is its choice
    listed: str | None = None  # its name in its plan's list, for the counts (`tally.py`); None for one not listed


def _paid(route: str, settings: Settings) -> str | None:
    return paid.refusal(pick.AGENTS.get(route, route), settings)


def _named(model: str, state_dir: Path, settings: Settings, routes: Collection[str]) -> Chosen:
    found = pick.find(state_dir, model)
    if found is not None:
        backend, model_id, label, level = found
        route = ROUTE_OF.get(backend, backend)
    else:
        route, sep, raw = model.partition(":")
        if not sep or route not in pick.AGENTS or not raw.strip():
            raise ChooseError(NOT_LISTED.format(model=model, routes=", ".join(sorted(routes))))
        model_id = model_health.match(state_dir, route, raw.strip()) if route in model_health.PROVIDERS else raw.strip()
        label, level = model_id, None
    if route not in routes:
        raise ChooseError(NOT_HERE.format(model=label, route=route))
    refused = _paid(route, settings) or (keyed.named_refusal(state_dir, keyed.PROVIDERS[route], model_id)
                                         if route in keyed.PROVIDERS else None)
    if refused:
        raise ChooseError(f"abc agent: {refused}")
    return Chosen(route, model_id, label, level, NAMED, named=True)


def choose(kind: str, size: str, *, model: str | None, state_dir: Path, settings: Settings, routes: Collection[str],
           reason: str | None = None, exclude: Collection[str] = (), resting: Collection[str] = ()) -> Chosen:
    """The model for a job. Raises `ChooseError` with a line fit to show. A `reason` makes `model` the lead's choice, not
    one the owner named. `resting` are the pools that just refused a job for their limits: none is picked while another
    can take it. Codex on a ChatGPT plan takes no family's bare name ("luna", as the picker has it before the plans' lists are read): it gets the id Codex lists for it, as
    the bridge's Codex jobs do (`codex_family_model`)."""
    chosen = _choose(kind, size, model=model, reason=reason, state_dir=state_dir, settings=settings, routes=routes,
                     exclude=exclude, resting=resting)
    chosen = dataclasses.replace(chosen, listed=next((one.label for one in pick.listed(state_dir) if (
        one.agent, one.model) == (chosen.route, chosen.model)), None))
    if chosen.route != "codex" or not chosen.model:
        return chosen
    from agent_bridge.backends.codex import codex_family_model

    return dataclasses.replace(chosen, model=codex_family_model(chosen.model))


def _leads(chosen: Chosen, kind: str, size: str, reason: str, *, state_dir: Path, resting: Collection[str]) -> Chosen:
    """The lead's choice, one of those `abc agent models` lists, held to the owner's limits; at the level it named, else
    the one that fits the job."""
    from agent_bridge.chat.cli import plan_pools
    from agent_bridge.config import classify_quota_pool

    one = next((one for one in pick.listed(state_dir) if (one.agent, one.model) == (chosen.route, chosen.model)
                and one.model != "default"), None)
    if one is None:
        raise ChooseError(NOT_OFFERED.format(model=chosen.label))
    if pick.family(chosen.label) in pick.avoided(state_dir):
        raise ChooseError(AVOIDED.format(model=chosen.label))
    pool = classify_quota_pool(pick.AGENTS[chosen.route], chosen.model)
    if pool in resting or pick.weight(pool, plan_pools(state_dir).get(pool), datetime.now(timezone.utc)) is None:
        raise ChooseError(SPENT.format(model=chosen.label, why=REFUSED if pool in resting else USED_UP))
    effort = chosen.effort
    if effort is None:
        picked = pick.pick(pick.rated(one, scores.table(state_dir)[1]), kind, size, {}, pool_of=classify_quota_pool)
        effort = picked.effort if picked is not None else None
    return dataclasses.replace(chosen, effort=effort, why=LEADS.format(reason=reason), named=False, reason=reason)


def _choose(kind: str, size: str, *, model: str | None, reason: str | None, state_dir: Path, settings: Settings,
            routes: Collection[str], exclude: Collection[str], resting: Collection[str]) -> Chosen:
    if kind not in pick.KINDS:
        raise ChooseError(f"abc agent: --kind is one of {', '.join(pick.KINDS)}, not {kind!r}.")
    if size not in pick.SIZES:
        raise ChooseError(f"abc agent: --size is one of {', '.join(pick.SIZES)}, not {size!r}.")
    model = model.strip() if model else None
    if model and not reason:
        return _named(model, state_dir, settings, routes)
    usable = {route for route in routes if route not in exclude and route in pick.AGENTS and not _paid(route, settings)}
    own = pick.fixed(state_dir, kind)
    if own is not None and ROUTE_OF.get(own[0]) in usable:
        backend, model_id, level = own
        return Chosen(ROUTE_OF[backend], model_id, model_id, level, OWN_CHOICE.format(kind=kind))
    if model:
        return _leads(_named(model, state_dir, settings, routes), kind, size, reason, state_dir=state_dir, resting=resting)
    from agent_bridge.chat.cli import plan_pools
    from agent_bridge.config import classify_quota_pool

    backends = {pick.AGENTS[route] for route in usable}
    found = [one for one in pick.candidates(state_dir) if one.backend in backends]
    pools = plan_pools(state_dir)
    # with every plan resting the job is tried all the same: a limit may have been lifted since
    picked = (pick.pick(found, kind, size, pools, pool_of=classify_quota_pool, resting=resting)
              or pick.pick(found, kind, size, pools, pool_of=classify_quota_pool))
    if picked is None:
        job = " ".join([*([size] if size != "normal" else []), kind, "job"])
        raise ChooseError(NO_PICK.format(job=job))
    label = next((one.label for one in found if (one.backend, one.model) == (picked.backend, picked.model)),
                 picked.model)
    return Chosen(ROUTE_OF[picked.backend], picked.model, label, picked.effort or None, picked.why)

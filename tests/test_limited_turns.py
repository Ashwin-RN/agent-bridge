"""Which turns are said to have been refused by the plan's limit (`TurnEnded.limited`), on each route, from what its CLI
says; and what `abc agent` does with it: the next job goes to a plan that has not just refused one."""

import copy
import time

import pytest

import test_chat_agy as agy
import test_chat_claude as claude
import test_chat_codex as codex
from agent_bridge import pick
from agent_bridge.chat.contract import TurnEnded, TurnStarted
from agent_bridge.chat.scripted import ScriptedOrchestrator
from test_abc_agent_choose import plans  # noqa: F401 - a fixture
from test_abc_agent_manager import Routes, make_manager, ready, request as job_request, settle, turn

HIT = "You've hit your session limit · resets 2:30pm (Asia/Kolkata)"


def claude_turn(*, parent=None, is_error=True, **result):
    """A turn as Claude Code 2.1 prints one its plan refused: its own words as a message marked `rate_limit`."""
    steps = claude._steps("stream")
    end = next(i for i, step in enumerate(steps) if step["dir"] == "in" and step["msg"].get("type") == "result")
    said = {"dir": "in", "msg": {
        "type": "assistant", "error": "rate_limit", "parent_tool_use_id": parent, "session_id": "s",
        "message": {"id": "m-limit", "role": "assistant", "model": "<synthetic>",
                    "content": [{"type": "text", "text": HIT}]}}}
    done = copy.deepcopy(steps[end])
    done["msg"].update({"is_error": is_error, "result": HIT if is_error else "done", **result})
    return [*steps[:end], said, done]


WENT_ON = {"dir": "in", "msg": {
    "type": "assistant", "parent_tool_use_id": None, "session_id": "s",
    "message": {"id": "m-on", "role": "assistant", "model": "m", "content": [{"type": "text", "text": "Going on."}]}}}


@pytest.mark.parametrize("steps, limited", [
    (claude_turn(), True),
    (claude_turn(is_error=False), True),  # whatever the result calls it
    ([*claude_turn()[:-1], WENT_ON, claude_turn(is_error=False)[-1]], False),
    (claude_turn(parent="toolu_1", is_error=False), False),  # only a sub-agent of it was refused
    (claude_turn(parent="toolu_1"), False),  # it failed, for something else
    (claude_turn(parent="toolu_1", api_error_status=429), True),
], ids=["refused", "refused, no error", "went on", "a sub-agent's", "another failure", "by its status"])
async def test_a_turn_claude_codes_plan_refused(tmp_path, steps, limited):
    s = claude.Session(tmp_path, steps)
    await claude._ready(s)
    end = (await s.turn("one paragraph"))[-1]
    assert isinstance(end, TurnEnded) and end.limited is limited and (end.status == "failed" or not limited)
    await s.close()


@pytest.mark.parametrize("error, limited", [
    ({"message": "You’ve hit your usage limit. Try again at 2:46 PM.", "codexErrorInfo": "usageLimitExceeded"}, True),
    ({"message": "Your workspace is out of credits.", "codexErrorInfo": "usageLimitExceeded"}, True),
    ({"message": "exceeded retry limit, last status: 429 Too Many Requests"}, True),  # a provider with a key
    ({"message": "Provider returned error: this model is temporarily rate-limited upstream."}, True),  # OpenRouter's
    ({"message": "The 'x' model is not supported.", "codexErrorInfo": "badRequest"}, False),
], ids=["usage", "credits", "429", "upstream", "another failure"])
async def test_a_turn_codexs_plan_refused(tmp_path, error, limited):
    steps = codex._steps("failed_turn")
    steps[codex._at(steps, codex._method("turn/completed"))]["msg"]["params"]["turn"]["error"] = error
    s = codex.Session(tmp_path, steps)
    await s.ready()
    end = (await s.turn("Say ok."))[-1]
    assert (end.status, end.error, end.limited) == ("failed", error["message"], limited)
    await s.close()


@pytest.mark.parametrize("message, limited", [
    ("5-hour third-party usage limit reached. Resets in 4h56m3s.", True),
    ("RESOURCE_EXHAUSTED (code 429): quota", True),
    ("not logged in", False),
])
async def test_a_turn_agys_plan_refused(tmp_path, message, limited):
    steps = agy._steps("prompt_error")
    refusal = next(step["msg"]["error"] for step in steps if step["dir"] == "in" and step["msg"].get("error"))
    refusal["message"] = message
    s = agy.AgySession(tmp_path, steps)
    await s.ready()
    end = (await s.turn("hi"))[-1]
    assert (end.status, end.limited) == ("failed", limited)
    await s.close()


# --- abc agent ---


def refused():
    return [TurnStarted("t"), TurnEnded("t", "failed", HIT, limited=True)]


def routes():
    """Codex refuses its first job; every other job, on any route, answers."""
    modes = {"codex": "read-only", "claude": "dontAsk", "agy": "default"}
    return Routes(**{route: [ScriptedOrchestrator(ready(modes[route]), [first]),
                             *(ScriptedOrchestrator(ready(modes[route]), [turn("t", "ok")]) for _ in range(3))]
                     for route, first in {"codex": refused(), "claude": turn("t", "ok"), "agy": turn("t", "ok")}.items()})


async def pick_one(manager, where):
    job = await manager.start(job_request(where, kind="look-up", size="small", model=None))
    await settle(manager, job.id)
    return job


async def test_the_next_job_goes_to_another_plan_until_the_rest_is_over(plans, monkeypatch):  # noqa: F811
    manager = make_manager(plans, routes(), [])
    first = await pick_one(manager, plans)
    assert (first.chosen.route, first.outcome, first.error) == ("codex", "failed", HIT)
    second = await pick_one(manager, plans)
    assert second.chosen.route != "codex" and second.outcome == "finished"
    now = time.monotonic
    monkeypatch.setattr(time, "monotonic", lambda: now() + pick.REST_SECONDS)
    assert (await pick_one(manager, plans)).chosen.route == "codex"
    await manager.close()


async def test_a_job_that_failed_for_something_else_rests_no_plan(plans):  # noqa: F811
    made = routes()
    made.scripts["codex"][0] = ScriptedOrchestrator(ready("read-only"), [[TurnStarted("t"), TurnEnded("t", "failed", "no")]])
    manager = make_manager(plans, made, [])
    assert (await pick_one(manager, plans)).error == "no"
    assert (await pick_one(manager, plans)).chosen.route == "codex"
    await manager.close()


async def test_with_every_plan_resting_a_job_is_tried_all_the_same_and_a_named_model_always_is(plans):  # noqa: F811
    manager = make_manager(plans, routes(), [])
    manager.routes = ("codex",)
    assert (await pick_one(manager, plans)).error == HIT
    again = await pick_one(manager, plans)
    assert (again.chosen.route, again.outcome, again.error) == ("codex", "finished", None)
    named = await manager.start(job_request(plans, kind="look-up", size="small", model="luna"))
    await settle(manager, named.id)
    assert named.chosen.route == "codex"
    await manager.close()

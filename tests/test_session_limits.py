"""The main conversation when its plan runs out (`chat/limit_wait.py`, `chat/session.py`): what goes to the agent, when,
and what the window is told. The plan is played by its reading; no CLI is started and nothing waits for a real reset."""

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from agent_bridge import quota
from agent_bridge.chat import limit_wait
from agent_bridge.chat.contract import (
    ApprovalClosed, ApprovalRequested, GivenBack, Notice, OrchestratorError, Resuming, SessionReady, TurnEnded,
    TurnStarted, UserMessage, Working,
)
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.chat.session import Session
from test_session import CAPS, READY, Starter, make, sent, turn  # noqa: F401 - `make` is a fixture


def refused(name="t"):
    return [TurnStarted(name), TurnEnded(name, "failed", "You've hit your session limit", limited=True)]


def at(seconds):
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat()


def reading(*, five_hour=20.0, week=40.0, resets=1.3, week_resets=3 * 86400.0, **more):
    """A reading of the Claude plan: how much of each allowance is used, and the seconds to each reset."""
    windows = [("five_hour", five_hour, resets), ("seven_day", week, week_resets)]
    return {"backend": "claude", "pool": "claude", "status": "ok", "fetched_at": at(0), **more,
            "windows": [{"id": name, "window": {"five_hour": "5h", "seven_day": "weekly"}[name], "used_percent": used,
                         "remaining_percent": 100.0 - used, "reset_time": at(ends)} for name, used, ends in windows]}


@pytest.fixture
def plan(monkeypatch):
    """What the plan says each time it is asked, the last again and again; and how often it was."""
    class Plan:
        says, asked = [], 0

    async def read(backends, **_):
        Plan.asked += 1
        said = Plan.says.pop(0) if len(Plan.says) > 1 else Plan.says[0]
        return {"claude": said() if callable(said) else said}

    monkeypatch.setattr(quota, "read_plans", read)
    monkeypatch.setattr(limit_wait, "AFTER", 0.0)
    monkeypatch.setattr(limit_wait, "LOOK", 0.05)
    monkeypatch.setattr(limit_wait, "BUSY_LOOK", 0.02)
    monkeypatch.setattr(limit_wait, "TRY_AGAIN", 0.01)
    monkeypatch.setattr(limit_wait, "TRY_AGAIN_AFTER", 0.01)
    return Plan


OUT = lambda: reading(five_hour=100.0)  # noqa: E731 - the reset is counted from when it is asked
BACK = lambda: reading(five_hour=0.0, resets=5 * 3600.0)  # noqa: E731
WEEK_OUT = lambda: reading(five_hour=100.0, week=100.0)  # noqa: E731


async def started(make, tmp_path, *turns):
    agent = ScriptedOrchestrator(READY, turns)
    session, window = await make(Starter(tmp_path, claude=[agent]))
    await window.until(SessionReady)
    return session, window, agent


async def test_the_5_hour_limit_is_waited_out_and_continue_goes_once(make, tmp_path, plan):
    plan.says = [OUT, BACK]
    session, window, agent = await started(make, tmp_path, refused(), turn("t2"))
    await session.submit("build it")
    told = await window.until(lambda e: isinstance(e, Resuming) and e.at)
    assert 0 < (datetime.fromisoformat(told.at) - datetime.now(timezone.utc)).total_seconds() < 2
    assert sent(agent) == ["build it"] and not session.busy
    await window.until(UserMessage("continue"))
    assert window.of(Resuming)[-1].at is None
    assert any("5-hour limit has reset" in e.text for e in window.of(Notice))
    await window.until(TurnEnded, 2)
    await asyncio.sleep(1.5)
    assert sent(agent) == ["build it", "continue"]
    await session.close()


async def test_stopped_again_after_its_own_continue_abc_asks_and_a_message_of_the_owners_starts_anew(
        make, tmp_path, plan):
    plan.says = [OUT, BACK, OUT, OUT, BACK]
    session, window, agent = await started(make, tmp_path, refused("1"), refused("2"), refused("3"), turn("4"))
    await session.submit("build it")
    asked = await window.until(ApprovalRequested)
    assert "again" in asked.detail and sent(agent) == ["build it", "continue"]
    await session.submit("go on with the tests")  # typed in place of an answer: it goes, and the question with it
    assert ApprovalClosed(asked.request_id, "cancelled") in window.told or await window.until(ApprovalClosed)
    await window.until(TurnEnded, 4)
    assert sent(agent) == ["build it", "continue", "go on with the tests", "continue"]
    await session.close()


async def test_the_weekly_limit_is_asked_about_and_waited_out_only_on_a_yes(make, tmp_path, plan):
    week_out = lambda: reading(week=100.0, week_resets=1.3)  # noqa: E731
    plan.says = [week_out, week_out, BACK]
    session, window, agent = await started(make, tmp_path, refused(), turn("t2"))
    await session.submit("build it")
    asked = await window.until(ApprovalRequested)
    assert "weekly limit" in asked.title and not window.of(Resuming)
    await asyncio.sleep(1.5)
    assert sent(agent) == ["build it"]  # the reset has passed, and nobody said yes
    await session.answer(asked.request_id, "wait")
    await window.until(UserMessage("continue"))
    assert sent(agent) == ["build it", "continue"]
    await session.close()


async def test_a_no_leaves_it_stopped_and_gives_back_what_waited(make, tmp_path, plan):
    plan.says = [WEEK_OUT]
    agent = ScriptedOrchestrator(READY, [refused(), turn("t2")], delay=0.05)
    session, window = await make(Starter(tmp_path, claude=[agent]))
    await window.until(SessionReady)
    await session.submit("build it")
    await session.submit("then the docs")
    asked = await window.until(ApprovalRequested)
    assert sent(agent) == ["build it"]  # what was queued is not spent on a plan that is out
    await session.answer(asked.request_id, next(o.id for o in asked.options if o.kind == "deny"))
    await window.until(GivenBack("then the docs"))
    assert sent(agent) == ["build it"]
    await session.submit("then the docs")  # the owner's own message always goes
    await window.until(TurnEnded, 2)
    assert sent(agent) == ["build it", "then the docs"]
    await session.close()


async def test_esc_cancels_the_wait_and_nothing_goes_at_the_reset(make, tmp_path, plan):
    plan.says = [OUT, BACK]
    session, window, agent = await started(make, tmp_path, refused(), turn("t2"))
    await session.submit("build it")
    await window.until(lambda e: isinstance(e, Resuming) and e.at)
    await session.interrupt()
    assert (await window.until(Resuming, 2)).at is None
    await asyncio.sleep(1.5)
    assert sent(agent) == ["build it"] and not [c for c in agent.calls if c.name == "interrupt"]
    await session.close()


async def test_what_was_queued_goes_after_continue(make, tmp_path, plan):
    plan.says = [OUT, BACK]
    agent = ScriptedOrchestrator(READY, [refused(), turn("t2"), turn("t3")], delay=0.05)
    session, window = await make(Starter(tmp_path, claude=[agent]))
    await window.until(SessionReady)
    await session.submit("build it")
    await session.submit("then the docs")
    await window.until(TurnEnded, 3)
    assert sent(agent) == ["build it", "continue", "then the docs"]
    await session.close()


async def test_a_reset_that_moved_is_waited_for_before_the_one_try_is_spent(make, tmp_path, plan):
    plan.says = [OUT, OUT, BACK]
    session, window, agent = await started(make, tmp_path, refused(), turn("t2"))
    await session.submit("build it")
    await window.until(UserMessage("continue"))
    assert len([e for e in window.of(Resuming) if e.at]) == 2 and plan.asked == 3
    assert sent(agent) == ["build it", "continue"]
    await session.close()


async def test_a_refusal_with_nothing_used_up_changes_nothing(make, tmp_path, plan):
    """A 429 of a busy service: what was queued goes on, as after any turn that failed."""
    plan.says = [lambda: reading()]
    agent = ScriptedOrchestrator(READY, [refused(), turn("t2")], delay=0.05)
    session, window = await make(Starter(tmp_path, claude=[agent]))
    await window.until(SessionReady)
    await session.submit("build it")
    await session.submit("then the docs")
    await window.until(TurnEnded, 2)
    assert sent(agent) == ["build it", "then the docs"]
    assert not window.of(Resuming) and not window.of(ApprovalRequested)
    await session.close()


async def test_a_plan_that_does_not_say_is_asked_again_then_the_owner_is_told(make, tmp_path, plan):
    old = lambda: reading(five_hour=100.0, cached=True)  # noqa: E731 - kept from before: not what it says now
    plan.says = [old]
    session, window, agent = await started(make, tmp_path, refused())
    await session.submit("build it")
    await window.until(lambda e: isinstance(e, Notice) and "did not say" in e.text)
    assert plan.asked == limit_wait.TRIES and sent(agent) == ["build it"] and not window.of(Resuming)
    assert [e.text for e in window.of(Notice)].count(limit_wait.ASKING) == 1  # nor is the window silent meanwhile
    await session.close()


async def test_another_agent_takes_what_waited_and_the_wait_ends(make, tmp_path, plan, monkeypatch):
    monkeypatch.setattr("agent_bridge.chat.carry.resolve", lambda *args, **facts: None)
    plan.says = [OUT, BACK]
    here = ScriptedOrchestrator(READY, [refused(), turn("t2")], delay=0.05)
    there = ScriptedOrchestrator(SessionReady("s2", "m", "high", "default", "C:/work", CAPS, orchestrator="codex"),
                                 [turn("c1")])
    session, window = await make(Starter(tmp_path, claude=[here], codex=[there]))
    await window.until(SessionReady)
    await session.submit("build it")
    await session.submit("then the docs")
    await window.until(lambda e: isinstance(e, Resuming) and e.at)
    await session.move("codex")
    await window.until(UserMessage("then the docs"))
    await asyncio.sleep(1.5)
    assert sent(here) == ["build it"] and sent(there) == ["then the docs"]
    assert window.of(Resuming)[-1].at is None
    await session.close()


async def test_a_job_that_ends_during_the_wait_is_told_to_the_lead_after_it(make, tmp_path, plan):
    from agent_bridge.chat.agents.job import StartRequest

    plan.says = [lambda: reading(five_hour=100.0, resets=2.0), BACK]
    agent = ScriptedOrchestrator(READY, [refused(), turn("t2"), turn("t3")])
    session, window = await make(Starter(tmp_path, claude=[agent]))
    await window.until(SessionReady)
    job_ready = SessionReady("j1", "m", None, "dontAsk", "C:/work", CAPS, orchestrator="claude")
    session.jobs.make = lambda route: ScriptedOrchestrator(job_ready, [turn("j")])
    await session.submit("build it")
    await window.until(lambda e: isinstance(e, Resuming) and e.at)
    await session.jobs.start(StartRequest("look-up", "small", "look", brief="look", model="claude:opus", cwd=str(tmp_path)))
    await asyncio.sleep(1.5)
    assert session.jobs.jobs["a1"].outcome == "finished"
    assert sent(agent) == ["build it"]  # its line would only be refused too
    assert window.of(Working)[-1] == Working(False) and len(window.of(Working)) == 2  # nor does the window seem at work
    await window.until(TurnEnded, 3)
    assert sent(agent)[1] == "continue" and "a1" in sent(agent)[2]
    await session.close()


async def test_another_model_in_place_is_judged_by_its_own_plan(make, tmp_path, plan):
    plan.says = [lambda: reading(five_hour=100.0, resets=3600.0)]
    agent = ScriptedOrchestrator(READY, [refused(), turn("t2")], delay=0.05)
    session, window = await make(Starter(tmp_path, claude=[agent]))
    await window.until(SessionReady)
    await session.submit("build it")
    await session.submit("then the docs")
    await window.until(lambda e: isinstance(e, Resuming) and e.at)
    asked, plan.says = plan.asked, [BACK]
    await session.set_model("small")
    await window.until(lambda e: e == UserMessage("then the docs"))  # nothing is waited for, so what was queued goes
    assert plan.asked > asked and window.of(Resuming)[-1].at is None
    assert sent(agent) == ["build it", "then the docs"]  # and no "continue" to a model that was not stopped
    await session.close()


async def held(make, tmp_path, plan):
    """A conversation stopped for an hour, with a message queued behind the one refused."""
    plan.says = [lambda: reading(five_hour=100.0, resets=3600.0)]
    agent = ScriptedOrchestrator(READY, [refused(), *(turn(f"t{n}") for n in range(2, 5))], delay=0.05)
    session, window = await make(Starter(tmp_path, claude=[agent]))
    await window.until(SessionReady)
    await session.submit("build it")
    await session.submit("then the docs")
    await window.until(lambda e: isinstance(e, Resuming) and e.at)
    return session, window, agent


async def test_a_message_during_the_wait_goes_behind_what_was_queued_before_it(make, tmp_path, plan):
    session, window, agent = await held(make, tmp_path, plan)
    await session.submit("and the tests")
    await window.until(TurnEnded, 3)
    assert sent(agent) == ["build it", "then the docs", "and the tests"] and not session.limit.holds
    await session.close()


async def test_ctrl_enter_during_the_wait_sends_what_is_queued(make, tmp_path, plan):
    session, window, agent = await held(make, tmp_path, plan)
    await session.send_now("")  # as the window says under the prompt
    await window.until(TurnEnded, 2)
    assert sent(agent) == ["build it", "then the docs"] and not session.limit.holds
    await session.close()


async def test_a_message_into_the_turn_abc_went_on_with_lets_it_carry_on_once_more(make, tmp_path, plan):
    plan.says = [OUT, BACK, OUT, BACK]
    agent = ScriptedOrchestrator(READY, [refused(), refused("t2"), turn("t3"), turn("t4")], delay=0.3)
    session, window = await make(Starter(tmp_path, claude=[agent]))
    await window.until(SessionReady)
    await session.submit("build it")
    await window.until(lambda e: isinstance(e, TurnStarted) and e.turn_id == "t2", seconds=6)
    await session.submit("mind the tests")  # while it works
    await window.until(TurnEnded, 3, seconds=6)
    assert sent(agent)[:3] == ["build it", "continue", "continue"] and not window.of(ApprovalRequested)
    await session.close()


async def test_a_reset_while_the_conversation_is_being_left_sends_nothing_to_it(make, tmp_path, plan):
    plan.says = [OUT, BACK]
    session, window, agent = await started(make, tmp_path, refused(), turn("t2"))
    await session.submit("build it")
    await window.until(lambda e: isinstance(e, Resuming) and e.at)
    session.switching = "new_session"  # /clear, before the new session is there
    await asyncio.sleep(1.8)
    assert sent(agent) == ["build it"]
    session.switching = None  # it did not come about: the conversation is here still
    await window.until(TurnEnded, 2)
    assert sent(agent) == ["build it", "continue"]
    await session.close()


async def test_continue_goes_into_the_conversation_as_it_is_however_long_the_wait_was(make, tmp_path, plan, monkeypatch):
    """A message after more than an hour may start Claude Code's session again with a short handover: the turn that was
    cut off is not in it."""
    cleared = []

    async def fresh_start(agent, text, *_):
        cleared.append(text)
        return text

    monkeypatch.setattr("agent_bridge.chat.handing.fresh_start", fresh_start)
    monkeypatch.setattr(Session, "_fresh_due", lambda *_: True)
    plan.says = [OUT, BACK]
    session, window, agent = await started(make, tmp_path, refused(), turn("t2"))
    await session.submit("build it")
    await window.until(TurnEnded, 2)
    assert sent(agent) == ["build it", "continue"] and cleared == ["build it"]
    await session.close()


@pytest.mark.parametrize("says", [OUT, WEEK_OUT], ids=["esc", "no to the week"])
async def test_a_no_stands_when_the_plan_refuses_a_turn_the_agent_started_by_itself(make, tmp_path, plan, says):
    plan.says = [says]
    session, window, agent = await started(make, tmp_path, refused())
    await session.submit("build it")
    if says is OUT:
        await window.until(lambda e: isinstance(e, Resuming) and e.at)
        await session.interrupt()
    else:
        await session.answer((await window.until(ApprovalRequested)).request_id, "stay")
    await asyncio.sleep(0.05)
    before = len(window.of(Resuming)), len(window.of(ApprovalRequested)), plan.asked
    agent.push(TurnStarted("own", origin="agent"), TurnEnded("own", "failed", "limit", limited=True))
    await window.until(TurnEnded, 2)
    await asyncio.sleep(0.2)
    assert (len(window.of(Resuming)), len(window.of(ApprovalRequested)), plan.asked) == before
    await session.close()


@pytest.mark.parametrize("ends", [0.3, 1.7], ids=["before the reset", "after it"])
async def test_a_turn_the_agent_starts_by_itself_during_the_wait_does_not_take_its_place(make, tmp_path, plan, ends):
    plan.says = [OUT, BACK]
    session, window, agent = await started(make, tmp_path, refused(), turn("t2"))
    await session.submit("build it")
    await window.until(lambda e: isinstance(e, Resuming) and e.at)
    agent.push(TurnStarted("own", origin="agent"))
    await asyncio.sleep(ends)
    assert sent(agent) == ["build it"]
    agent.push(TurnEnded("own"))
    await window.until(lambda e: isinstance(e, TurnEnded) and e.turn_id == "t2")
    assert sent(agent) == ["build it", "continue"]
    await session.close()


async def test_a_message_that_could_not_go_leaves_the_wait_as_it_was(make, tmp_path, plan, monkeypatch):
    plan.says = [OUT, OUT, BACK]  # it is asked again once the message is back
    session, window, agent = await started(make, tmp_path, refused(), turn("t2"))
    await session.submit("build it")
    await window.until(lambda e: isinstance(e, Resuming) and e.at)
    with monkeypatch.context() as without:
        without.setattr("agent_bridge.chat.images.for_message",
                        lambda *_: SimpleNamespace(refused=True, line="The image is gone.", attachments=()))
        with pytest.raises(OrchestratorError):
            await session.submit("look at this image")
    await window.until(TurnEnded, 2)
    assert sent(agent) == ["build it", "continue"]
    await session.close()

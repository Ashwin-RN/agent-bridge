"""The waits of Claude Code's fresh start in abc's window (`handing.fresh_start`, `session.py`): the clear that never
ends is given up after a bound or at Esc, and a message to a session whose cache this window keeps warm reads no
record. Against `ScriptedOrchestrator`, with abc's real trace and work record in a temp state folder."""

import asyncio

from agent_bridge.chat import handover
from agent_bridge.chat.contract import SessionReady, TurnStarted, UsageUpdated, UserMessage
from agent_bridge.chat.scripted import ScriptedOrchestrator
from test_session import until_true
from test_session_fresh_start import (  # noqa: F401 - `state` and `project` are fixtures
    ASK, S1, S2, Recorded, claude_ready, cold, idle, notices, opened, project, said, seed_record, sends, state)


class Stuck(ScriptedOrchestrator):
    """A turn that has not ended when its events are played waits until it is stopped: a `/clear` that never ends."""

    async def _play(self, turn):
        await super()._play(turn)
        if self._turn_id is not None:
            await asyncio.Event().wait()


async def test_a_clear_that_never_ends_is_stopped_after_the_bound_and_the_message_goes_as_typed(
        state, project, tmp_path, monkeypatch):
    seed_record(state, project)
    cold(state)
    monkeypatch.setattr(handover, "CLEAR_WAIT_SECONDS", 0.1)
    monkeypatch.setattr(handover, "CLEAR_LATE_SECONDS", 0.2)
    agent = Stuck(claude_ready(S1, project), [[TurnStarted("c")], said("done", "t1")])
    one, window = await opened(tmp_path, Recorded(state, project, agent))
    await asyncio.wait_for(one.submit(ASK), 5)
    await idle(one, agent, 2)
    assert sends(agent) == [handover.CLEAR, ASK]
    assert "interrupt" in [call.name for call in agent.calls]
    assert handover.NO_CLEAR.format(why=handover.CLEAR_GIVEN_UP) in notices(window)
    assert window.of(UserMessage) == [UserMessage(ASK)] and one.fresh is None
    await one.close()


async def test_esc_while_the_clear_is_waited_for_stops_it_and_the_message_goes_with_its_handover(
        state, project, tmp_path):
    seed_record(state, project)
    cold(state)
    agent = Stuck(claude_ready(S1, project), [[TurnStarted("c"), claude_ready(S2, project)], said("done", "t1")])
    one, window = await opened(tmp_path, Recorded(state, project, agent))
    going = asyncio.create_task(one.submit(ASK))
    await until_true(lambda: one.fresh is not None and one.fresh.new_session == S2)
    await one.interrupt()
    await asyncio.wait_for(going, 5)
    await idle(one, agent, 2)
    clear, message = sends(agent)
    assert clear == handover.CLEAR and message.startswith(handover.HEAD) and message.endswith(ASK)
    assert window.of(UserMessage) == [UserMessage(ASK)]
    await one.close()


async def test_a_message_to_a_session_this_window_kept_warm_reads_no_record(state, project, tmp_path, monkeypatch):
    seed_record(state, project)
    plans = []
    real = handover.plan
    monkeypatch.setattr(handover, "plan", lambda *args, **kwargs: plans.append(args) or real(*args, **kwargs))
    first = [*said("zero", "t0"), UsageUpdated(tokens={"input_tokens": 12, "output_tokens": 3})]
    agent = ScriptedOrchestrator(claude_ready(S1, project), [first, said("done", "t1")])
    one, window = await opened(tmp_path, Recorded(state, project, agent))
    await one.submit("first message")
    await idle(one, agent, 1)
    await window.until(lambda event: isinstance(event, UsageUpdated) and event.tokens)
    asked = len(plans)
    cold(state)  # the record alone would start the session again
    await one.submit(ASK)
    await idle(one, agent, 2)
    assert sends(agent) == ["first message", ASK] and len(plans) == asked
    assert window.of(SessionReady)[-1].session_id == S1
    await one.close()

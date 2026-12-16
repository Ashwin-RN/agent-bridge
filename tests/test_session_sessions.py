"""Sessions, steering, commands and the session's end in the conversation behind abc's window (`session.py`):
`/clear` and `/resume` on a route that switches sessions, messages steered into a turn and given back, the route's own
commands, send-now, and which session the exit line offers. Against `ScriptedOrchestrator`. These carry over what the
old window's tests of these checked of this side."""

import asyncio
import dataclasses
import re

import pytest

from agent_bridge.chat import scripted
from agent_bridge.chat.contract import (
    ApprovalOption, ApprovalRequested, Busy, CallFailed, Cleared, GivenBack, Notice, OrchestratorError, PastTurn, RateLimit, SessionEnded,
    SessionHistory, SessionInfo, SessionList, SessionOptions, SessionReady, SlashCommand, StateChanged,
    SteerDelivered, SteerReturned, TaskUpdated, TurnEnded, TurnStarted, Unsupported, UsageUpdated, UserMessage,
    Waiting, Working)
from agent_bridge.chat.scripted import NEW, ScriptedOrchestrator
from test_session import READY, Starter, make, ready, sent, turn, until_true  # noqa: F401 - `make` is a fixture

PAST = SessionHistory((PastTurn((UserMessage("an earlier question"),)),))
PAGE = (SessionInfo("s1", "this one"), SessionInfo("s2", "parser work"))
LIMIT = RateLimit("five_hour", used_percent=12)
OPTIONS = (ApprovalOption("yes", "Yes", "allow_once"), ApprovalOption("no", "No", "reject_once"))
ASK = ApprovalRequested("r1", "tool", "Run", OPTIONS, tool="Bash", input={"command": "ls"})
HELD = [TurnStarted("t1"), ASK, TurnEnded("t1")]  # the turn runs until `r1` is answered


def calls(agent, name):
    return [call.args for call in agent.calls if call.name == name]


async def quiet(seconds=0.1):
    await asyncio.sleep(seconds)


async def started(make, tmp_path, agent, **asked):
    one, window = await make(Starter(tmp_path, claude=[agent]), **asked)
    await window.until(SessionReady)
    return one, window


# --- /clear and /resume ---


async def test_clear_starts_a_fresh_session_and_clears_the_window_once_it_is_ready_keeping_the_limits(make, tmp_path):
    answered = [TurnStarted("t1"), UsageUpdated(context_used=400, context_size=1000, limits=(LIMIT,)), TurnEnded("t1")]
    agent = ScriptedOrchestrator(ready(sessions=True, background_tasks=True), [answered])
    one, window = await started(make, tmp_path, agent)
    await one.submit("hi")
    await window.until(TurnEnded)
    agent.push(TaskUpdated("j1", "finished", kind="bridge", label="scout"))
    await window.until(TaskUpdated)
    await one.submit("/clear")
    ready_ = await window.until(lambda e: isinstance(e, SessionReady) and e.session_id == "new-1")
    told = window.told
    assert told.index(window.of(Cleared)[0]) < told.index(ready_)
    assert calls(agent, "new_session") == [()] and sent(agent) == ["hi"]
    assert one.limits == {"five_hour": LIMIT} and not one.tasks.known
    await one.close()


async def test_clear_while_a_turn_runs_is_refused_and_nothing_is_cleared(make, tmp_path):
    agent = ScriptedOrchestrator(ready(sessions=True), [turn()], delay=0.5)
    one, window = await started(make, tmp_path, agent)
    await one.submit("again")
    await window.until(TurnStarted)
    with pytest.raises(OrchestratorError, match="A turn is running"):
        await one.submit("/clear")
    assert not calls(agent, "new_session") and not window.of(Cleared) and one.agent.ready.session_id == "s1"
    await one.close()


async def test_clear_refused_by_the_route_at_the_call_or_by_an_event_clears_nothing_and_a_later_message_goes(
        make, tmp_path):
    for how in ("a running bridge job", "an event"):
        switches = {NEW: [CallFailed("new_session", "no room for one")]} if how == "an event" else None
        agent = ScriptedOrchestrator(ready(sessions=True), [turn()], switches=switches)
        one, window = await started(make, tmp_path, agent)
        if how == "a running bridge job":
            agent.push(TaskUpdated("j1", "started", kind="bridge", label="scout"))
            await window.until(TaskUpdated)
            with pytest.raises(OrchestratorError, match=re.escape(scripted.SWITCH_TASKS.format(count=1))):
                await one.submit("/clear")
            assert "j1" in one.tasks.known
        else:
            await one.submit("/clear")
            assert await window.until(CallFailed) == CallFailed("new_session", "no room for one")
        assert not window.of(Cleared) and one.switching is None
        await one.submit("more")
        await window.until(TurnEnded)
        assert sent(agent) == ["more"], how
        await one.close()


async def test_clear_on_a_route_with_no_sessions_and_no_passthrough_clears_the_window_and_sends_nothing(
        make, tmp_path):
    agent = ScriptedOrchestrator(READY, [turn()])
    one, window = await started(make, tmp_path, agent)
    await one.submit("/clear")
    await window.until(Cleared)
    await quiet()
    assert sent(agent) == [] and not calls(agent, "new_session")
    await one.close()


async def test_a_session_ready_with_a_new_id_that_no_switch_asked_for_clears_nothing(make, tmp_path):
    agent = ScriptedOrchestrator(ready(sessions=True), [turn()])
    one, window = await started(make, tmp_path, agent)
    await one.submit("hi")
    await window.until(TurnEnded)
    agent.push(dataclasses.replace(ready(sessions=True), session_id="other"))
    await window.until(SessionReady, 2)
    await quiet()
    assert not window.of(Cleared)
    await one.close()


async def test_resume_lists_the_sessions_and_a_pick_clears_the_window_and_shows_the_history(make, tmp_path):
    opened = dataclasses.replace(ready(sessions=True), session_id="s2", name="parser work")
    agent = ScriptedOrchestrator(ready(sessions=True), [turn()], sessions=[PAGE], switches={"s2": [opened, PAST]})
    one, window = await started(make, tmp_path, agent)
    await one.list_sessions()
    listed = await window.until(SessionList)
    assert [s.session_id for s in listed.sessions] == ["s1", "s2"]
    await one.open_session("s2")
    await window.until(SessionHistory)
    told = [type(e).__name__ for e in window.told]
    assert told.index("Cleared") < told.index("SessionHistory") and told.count("Cleared") == 1
    assert calls(agent, "open_session") == [("s2",)] and one.agent.ready.name == "parser work"
    await one.close()


async def test_resume_with_no_saved_session_lists_none(make, tmp_path):
    agent = ScriptedOrchestrator(ready(sessions=True), [turn()], sessions=[[]])
    one, window = await started(make, tmp_path, agent)
    await one.list_sessions()
    assert (await window.until(SessionList)).sessions == ()
    await one.close()


async def test_a_list_refused_by_the_route_says_why_and_a_message_still_goes(make, tmp_path):
    agent = ScriptedOrchestrator(ready(sessions=True), [turn()], sessions=[PAGE])

    async def busy(cursor=None):
        raise Busy(scripted.SWITCH_TASKS.format(count=2))

    agent.list_sessions = busy
    one, window = await started(make, tmp_path, agent)
    with pytest.raises(OrchestratorError, match=re.escape(scripted.SWITCH_TASKS.format(count=2))):
        await one.list_sessions()
    await one.submit("again")
    await window.until(TurnEnded)
    assert sent(agent) == ["again"] and not window.of(SessionList)
    await one.close()


async def test_resume_with_an_id_opens_that_session_and_a_refused_one_keeps_this_one(make, tmp_path):
    agent = ScriptedOrchestrator(ready(sessions=True), [turn()], sessions=[PAGE])
    one, window = await started(make, tmp_path, agent)
    await one.submit("/resume nope")
    await window.until(lambda e: isinstance(e, CallFailed) and e.call == "open_session")
    assert not window.of(Cleared) and one.agent.ready.session_id == "s1" and one.switching is None
    await one.submit("/resume s2")
    await window.until(lambda e: isinstance(e, SessionReady) and e.session_id == "s2")
    assert calls(agent, "open_session") == [("nope",), ("s2",)] and not calls(agent, "list_sessions")
    await one.close()


async def test_the_session_offered_to_reopen_is_one_with_a_conversation_on_a_route_that_can_reopen(make, tmp_path):
    opened = dataclasses.replace(ready(sessions=True, resume=True), session_id="s2")
    agent = ScriptedOrchestrator(ready(sessions=True, resume=True), [turn()], sessions=[PAGE],
                                 switches={"s2": [opened, PAST]})
    one, window = await started(make, tmp_path, agent)
    assert one.reopen() is None  # no turn yet: nothing saved to reopen
    await one.submit("/resume s2")
    await window.until(SessionHistory)
    assert one.reopen() == ("claude", "s2")  # an opened session can be opened again
    await one.submit("/clear")
    await window.until(lambda e: isinstance(e, SessionReady) and e.session_id == "new-1")
    assert one.reopen() is None  # a fresh session with no turn is not saved
    await one.submit("hello")
    await window.until(TurnEnded)
    assert one.reopen() == ("claude", "new-1")
    await one.close()
    cannot = ScriptedOrchestrator(ready(resume=False), [turn()])
    two, window = await started(make, tmp_path, cannot)
    await two.submit("hello")
    await window.until(TurnEnded)
    assert two.reopen() is None
    await two.close()


async def test_a_session_reopened_by_id_is_offered_to_reopen_with_no_turn(make, tmp_path):
    class ByOption(Starter):
        def __init__(self, *args, resume=None, **kw):
            super().__init__(*args, **kw)
            self.resume = resume

        def open(self, agent, **asked):
            made = super().open(agent, **asked)
            made.options = SessionOptions(cwd=self.cwd, resume=self.resume)
            return made

    agent = ScriptedOrchestrator(ready(resume=True))
    one, window = await make(ByOption(tmp_path, resume="s1", claude=[agent]))
    await window.until(SessionReady)
    assert one.reopen() == ("claude", "s1")
    await one.close()


async def test_a_new_session_whose_only_turn_the_agent_never_took_is_not_offered_to_reopen(make, tmp_path):
    lost = [TurnStarted("t1"), TurnEnded("t1", "failed", "Not sent.", taken=False)]
    agent = ScriptedOrchestrator(ready(resume=True), [lost])
    one, window = await started(make, tmp_path, agent)
    await one.submit("hello")
    await window.until(TurnEnded)
    assert one.reopen() is None
    await one.close()


# --- steering ---


async def test_messages_back_with_no_turn_go_out_next_in_the_order_they_were_sent(make, tmp_path):
    agent = ScriptedOrchestrator(ready(steer=True), [HELD, turn("t2"), turn("t3")])
    one, window = await started(make, tmp_path, agent)
    await one.submit("first")
    await window.until(TurnStarted)
    await one.submit("one")
    await one.submit("two")
    one_id, two_id = [args[0] for args in calls(agent, "steer")]
    agent.push(SteerReturned(two_id, "no_turn"), SteerReturned(one_id, "no_turn"))
    await window.until(Waiting(("one", "two"), ()))
    await one.answer("r1", "yes")
    await window.until(TurnEnded, 3)
    assert sent(agent) == ["first", "one", "two"]
    assert window.of(UserMessage) == [UserMessage("first"), UserMessage("one"), UserMessage("two")]
    await one.close()


async def test_messages_that_failed_with_their_turn_come_back_each_with_one_error_line(make, tmp_path):
    agent = ScriptedOrchestrator(ready(steer=True), [HELD])
    one, window = await started(make, tmp_path, agent)
    await one.submit("first")
    await window.until(TurnStarted)
    await one.submit("one")
    await one.submit("two")
    line = "The turn failed before the agent took the message."
    for message_id, *_ in calls(agent, "steer"):
        agent.push(SteerReturned(message_id, "failed", line))
    agent.push(Notice("after both"))
    await window.until(Notice("after both"))
    assert window.of(GivenBack) == [GivenBack("one"), GivenBack("two")]
    assert window.of(CallFailed) == [CallFailed("steer", line)] and window.of(Waiting)[-1] == Waiting((), ())
    await one.close()


async def test_a_steer_the_route_refuses_is_raised_and_waits_nowhere(make, tmp_path):
    agent = ScriptedOrchestrator(ready(steer=True), [HELD])

    async def refuse(message_id, text, attachments=()):
        raise OrchestratorError("The session is still starting.")

    agent.steer = refuse
    one, window = await started(make, tmp_path, agent)
    await one.submit("first")
    await window.until(TurnStarted)
    with pytest.raises(OrchestratorError, match="still starting"):  # the window keeps the text
        await one.submit("second")
    assert one.steering == {} and one.queue == []
    await window.until(Waiting((), ()))
    await one.close()


async def test_messages_still_steering_when_the_session_ends_come_back_with_no_error(make, tmp_path):
    agent = ScriptedOrchestrator(ready(steer=True), [HELD])
    one, window = await started(make, tmp_path, agent)
    await one.submit("first")
    await window.until(TurnStarted)
    await one.submit("one")
    agent.push(SessionEnded("exited", 0))
    await window.until(SessionEnded)
    assert GivenBack("one") in window.told and not window.of(CallFailed)
    assert window.of(Waiting)[-1] == Waiting((), ())
    await one.close()


async def test_send_now_sends_what_waits_and_the_draft_in_order_and_shows_each_once_taken(make, tmp_path):
    agent = ScriptedOrchestrator(ready(send_now=True), [HELD])
    taken = []

    async def send_now(message_id, text, attachments=()):
        taken.append((message_id, text))

    agent.send_now = send_now
    one, window = await started(make, tmp_path, agent)
    await one.submit("go")
    await window.until(TurnStarted)
    await one.submit("one")
    await window.until(Waiting(("one",), ()))
    await one.send_now("two")
    assert [text for _, text in taken] == ["one", "two"] and one.queue == []
    await window.until(Waiting((), ("one", "two")))
    for message_id, _ in taken:
        agent.push(SteerDelivered(message_id))
    await window.until(UserMessage, 3)
    assert window.of(UserMessage) == [UserMessage("go"), UserMessage("one"), UserMessage("two")]
    await one.close()


async def test_what_a_shell_command_gave_goes_with_one_message_and_comes_back_with_one_the_agent_did_not_get(
        make, tmp_path):
    agent = ScriptedOrchestrator(ready(steer=True), [HELD, turn("t2"), turn("t3")])
    one, window = await started(make, tmp_path, agent)
    await one.submit("go")
    await window.until(TurnStarted)
    one.notes.append("what it gave")
    await one.submit("look")
    (message_id, text, _), = calls(agent, "steer")
    assert text.startswith("what it gave") and one.notes == []
    agent.push(SteerReturned(message_id, "stopped"))
    await window.until(GivenBack("look"))
    assert one.notes == ["what it gave"]
    await one.answer("r1", "yes")
    await window.until(TurnEnded)
    await one.submit("again")
    await window.until(TurnEnded, 2)
    await one.submit("and now")
    await window.until(TurnEnded, 3)
    assert sent(agent)[1].startswith("what it gave") and sent(agent)[1].endswith("again")
    assert sent(agent)[2] == "and now"
    await one.close()


# --- the route's own commands ---

COMMANDS = (SlashCommand("rename", "Name the session", "<name>"), SlashCommand("compact", "Compact the conversation"))


async def test_a_route_command_goes_to_run_command_with_its_argument_as_typed(make, tmp_path):
    caps = dataclasses.replace(ready(run_command=True), slash_commands=COMMANDS)
    agent = ScriptedOrchestrator(caps, commands={"rename": [Notice("This session is now named river notes.")]})
    one, window = await started(make, tmp_path, agent)
    await one.submit("/rename river notes")
    await window.until(lambda e: isinstance(e, Notice) and "river notes" in e.text)
    await one.submit("/rename   ")
    await one.submit("/compact")
    assert calls(agent, "run_command") == [("rename", "river notes"), ("rename", "  "), ("compact", "")]
    assert sent(agent) == [] and not window.of(CallFailed)
    await one.close()


async def test_a_command_that_must_wait_for_the_turn_is_refused_with_the_routes_line(make, tmp_path):
    caps = dataclasses.replace(ready(run_command=True), slash_commands=COMMANDS)
    agent = ScriptedOrchestrator(caps, [HELD], commands={"compact": [TurnStarted("c1"), TurnEnded("c1")]})
    one, window = await started(make, tmp_path, agent)
    await one.submit("first")
    await window.until(TurnStarted)
    with pytest.raises(OrchestratorError, match="A turn is still running."):
        await one.submit("/compact")
    assert calls(agent, "run_command") == [("compact", "")]
    await one.close()


async def test_a_message_typed_during_a_command_turn_comes_back_and_goes_when_that_turn_ends(make, tmp_path):
    caps = dataclasses.replace(ready(run_command=True, steer=True), slash_commands=COMMANDS)
    agent = ScriptedOrchestrator(caps, [turn("t1")], commands={"compact": [TurnStarted("c1")]})
    one, window = await started(make, tmp_path, agent)
    await one.submit("/compact")
    await window.until(TurnStarted)
    await one.submit("after")
    await window.until(Waiting(("after",), ()))  # returned at once: a command's turn takes no messages
    assert sent(agent) == [] and one.busy
    agent.push(TurnEnded("c1"))
    await window.until(TurnEnded, 2)
    assert sent(agent) == ["after"] and window.of(UserMessage) == [UserMessage("after")]
    await one.close()


async def test_a_route_without_its_own_commands_refuses_them_by_name(make, tmp_path):
    caps = dataclasses.replace(READY, slash_commands=COMMANDS)
    agent = ScriptedOrchestrator(caps)
    one, window = await started(make, tmp_path, agent)
    with pytest.raises(OrchestratorError, match="This session cannot run /rename from here."):
        await one.submit("/rename river")
    assert calls(agent, "run_command") == [] and sent(agent) == []
    await one.close()


# --- refusals, usage reads and the session's end ---


async def test_a_busy_with_no_turn_running_is_not_queued_for_good(make, tmp_path):
    agent = ScriptedOrchestrator(READY, [turn()])
    send, refused = agent.send, []

    async def once_busy(text, attachments=()):
        if not refused:
            refused.append(text)
            raise Busy("Not settled yet.")
        await send(text, attachments)

    agent.send = once_busy
    one, window = await started(make, tmp_path, agent)
    with pytest.raises(OrchestratorError, match="Not settled yet."):
        await one.submit("hello")
    assert one.queue == [] and not one.busy
    await window.until(Working(False))
    await one.submit("hello")
    await window.until(TurnEnded)
    assert refused == ["hello"] and sent(agent) == ["hello"]
    await one.close()


async def test_a_call_failed_is_told_and_changes_nothing_of_the_session(make, tmp_path):
    agent = ScriptedOrchestrator(READY)
    one, window = await started(make, tmp_path, agent)
    agent.push(CallFailed("set_model", "The agent refused set_model: not on this plan"))
    await window.until(CallFailed("set_model", "The agent refused set_model: not on this plan"))
    assert one.agent.ready.model == "m" and not window.reader.done()
    await one.close()


async def test_a_refused_usage_read_is_said_once_and_not_asked_again(make, tmp_path):
    agent = ScriptedOrchestrator(ready(context_meter=True), [turn("t1"), turn("t2")])
    one, window = await started(make, tmp_path, agent)
    await one.submit("one")
    await window.until(TurnEnded)
    await until_true(lambda: len(calls(agent, "refresh_usage")) == 1)
    agent.push(CallFailed("refresh_usage", "This agent reports no usage"))
    await window.until(CallFailed)
    await one.submit("two")
    await window.until(TurnEnded, 2)
    agent.push(CallFailed("refresh_usage", "This agent reports no usage"), StateChanged(model="small"))
    await window.until(StateChanged)
    assert len(calls(agent, "refresh_usage")) == 1 and len(window.of(CallFailed)) == 1
    await one.close()


async def test_a_route_that_only_pushes_its_usage_is_asked_once_and_nothing_is_said(make, tmp_path):
    agent = ScriptedOrchestrator(ready(context_meter=True), [turn("t1"), turn("t2")])
    asked = []

    async def unsupported():
        asked.append(1)
        raise Unsupported("This agent only pushes its usage.")

    agent.refresh_usage = unsupported
    one, window = await started(make, tmp_path, agent)
    await one.submit("one")
    await window.until(TurnEnded)
    await until_true(lambda: asked == [1])
    await one.submit("two")
    await window.until(TurnEnded, 2)
    await quiet()
    assert asked == [1] and not window.of(CallFailed)
    await one.close()


async def test_an_interrupt_straight_after_a_send_ends_the_turn_once_and_leaves_the_window_at_rest(make, tmp_path):
    agent = ScriptedOrchestrator(READY, [[TurnStarted("t1"), Notice("slow"), TurnEnded("t1")]], delay=30)
    one, window = await started(make, tmp_path, agent)
    await one.submit("go")
    await one.interrupt()  # before the window has seen the turn's TurnStarted
    await window.until(TurnEnded)
    agent.push(StateChanged(model="small"))
    await window.until(StateChanged)
    assert len(calls(agent, "interrupt")) == 1 and len(window.of(TurnEnded)) == 1
    assert not one.busy and window.of(Working)[-1] == Working(False)
    await one.close()


async def test_after_the_session_ends_a_message_is_refused_and_nothing_more_is_sent(make, tmp_path):
    agent = ScriptedOrchestrator(READY, [turn()])
    one, window = await started(make, tmp_path, agent)
    agent.push(SessionEnded("crashed", 3, "the agent died"))
    assert await window.until(SessionEnded) == SessionEnded("crashed", 3, "the agent died")
    with pytest.raises(OrchestratorError, match="The session has ended."):
        await one.submit("still there?")
    assert sent(agent) == [] and not window.reader.done()
    await one.close()


async def test_stop_on_a_finished_sub_agent_goes_to_the_route(make, tmp_path):
    agent = ScriptedOrchestrator(ready(background_tasks=True, stop_task=True))
    one, window = await started(make, tmp_path, agent)
    agent.push(TaskUpdated("c1", "completed", kind="subagent", label="scout"))
    await window.until(TaskUpdated)
    await one.stop_task("c1")
    assert calls(agent, "stop_task") == [("c1",)]
    await one.close()

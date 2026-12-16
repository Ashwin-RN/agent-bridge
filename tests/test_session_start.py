"""The start of the conversation behind abc's window (`session.py`): the message given on the command line, when it
goes and when it comes back, and `abc -r`'s pick of a saved session before or after the agent starts. Against
`ScriptedOrchestrator`. These carry over what the old window's start tests checked of this side."""

import asyncio
import dataclasses
import os
import time

import pytest

from agent_bridge.chat import kept, session as session_mod
from agent_bridge.chat.contract import (
    Call, GivenBack, Notice, OrchestratorError, PastTurn, SessionEnded, SessionHistory, SessionInfo, SessionList,
    SessionReady, TurnEnded, UserMessage)
from agent_bridge.chat.history import History
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.chat.session import Session
from agent_bridge.chat.settings import Settings
from test_session import ready as base_ready
from test_session import READY, Starter, Window, make, sent, turn, until_true  # noqa: F401 - `make` is a fixture

PAST = SessionHistory((PastTurn((UserMessage("an earlier question"),)),))


def ready(history_follows=False, fresh_instead=False, **caps):
    return dataclasses.replace(base_ready(**caps), history_follows=history_follows, fresh_instead=fresh_instead)


PAGE = (SessionInfo("s2", "parser work"), SessionInfo("s3", "docs"))
A, B = "aaaa-1111", "bbbb-2222"


def starts(agent):
    return [call.args[0] for call in agent.calls if call.name == "start"]


async def quiet(seconds=0.1):
    await asyncio.sleep(seconds)


# --- the message from the command line ---


async def test_the_command_lines_message_goes_once_is_kept_in_the_history_and_not_again_after_clear(make, tmp_path):
    agent = ScriptedOrchestrator(ready(sessions=True), [turn()])
    one, window = await make(Starter(tmp_path, claude=[agent]), message="fix the tests")
    await window.until(TurnEnded)
    assert sent(agent) == ["fix the tests"] and one.history.entries == ["fix the tests"]
    await one.submit("/clear")
    await window.until(SessionReady, 2)
    await quiet()
    assert sent(agent) == ["fix the tests"]
    await one.close()


async def test_a_blank_message_on_the_command_line_sends_nothing_and_waits_nowhere(make, tmp_path):
    agent = ScriptedOrchestrator(READY, [turn()])
    one, window = await make(Starter(tmp_path, claude=[agent]), message="   ")
    await window.until(SessionReady)
    await quiet()
    assert sent(agent) == [] and one.hello().prompt == "" and not window.of(GivenBack)
    await one.close()


async def test_a_command_on_the_command_line_runs_as_a_command_and_is_not_sent(make, tmp_path):
    agent = ScriptedOrchestrator(READY, [turn()])
    one, window = await make(Starter(tmp_path, claude=[agent]), message="/model m")
    await window.until(SessionReady)
    await until_true(lambda: any(c.name == "set_model" for c in agent.calls))
    assert sent(agent) == []
    await one.close()


async def test_with_a_reopened_session_the_message_goes_after_its_history_however_late_it_comes(make, tmp_path):
    for history in ("at once", "late", "a line in its place", "late line"):
        agent = ScriptedOrchestrator(ready(sessions=True, resume=True), [turn()],
                                     history=PAST if history == "at once" else None,
                                     notices=["no history"] if history == "a line in its place" else ())
        if history != "at once":
            agent.ready = dataclasses.replace(agent.ready, history_follows=True)
        one, window = await make(Starter(tmp_path, claude=[agent]), message="go on")
        await window.until(SessionReady)
        if history.startswith("late"):
            await quiet()
            assert sent(agent) == [], history
            agent.push(PAST if history == "late" else Notice("no history"))
        await window.until(TurnEnded)
        assert sent(agent) == ["go on"], history
        told = [e for e in window.told if isinstance(e, (SessionHistory, Notice, UserMessage))]
        assert told[-1] == UserMessage("go on") and len(told) == 2, history
        await one.close()


async def test_a_repeated_session_ready_before_the_history_does_not_send_the_message(make, tmp_path):
    agent = ScriptedOrchestrator(ready(sessions=True, history_follows=True), [turn()])
    one, window = await make(Starter(tmp_path, claude=[agent]), message="go on")
    await window.until(SessionReady)
    agent.push(ready(sessions=True))  # the same session again, say with its servers ready
    await window.until(SessionReady, 2)
    await quiet()
    assert sent(agent) == []
    agent.push(PAST)
    await window.until(TurnEnded)
    assert sent(agent) == ["go on"]
    await one.close()


@pytest.mark.parametrize("how", ["ends at start", "start raises", "ready then ends", "ends while it waits"])
async def test_a_session_that_ends_before_the_message_went_gives_it_back_unsent(make, tmp_path, how):
    agent = ScriptedOrchestrator(ready(history_follows=how == "ends while it waits"), [turn()])
    start = agent.start

    async def ending(options):
        if how == "start raises":
            raise OrchestratorError("cannot start")
        if how == "ends at start":
            agent._queue.put_nowait(SessionEnded("failed_to_start", error="no"))
            return
        await start(options)
        if how == "ready then ends":
            agent._queue.put_nowait(SessionEnded("crashed", error="gone"))

    agent.start = ending
    one, window = await make(Starter(tmp_path, claude=[agent]), message="fix the tests")
    if how == "ends while it waits":
        await window.until(SessionReady)
        agent.push(SessionEnded("crashed", error="gone"))
    await window.until(GivenBack("fix the tests"))
    await quiet()
    assert sent(agent) == [] and not window.of(UserMessage)
    assert window.of(GivenBack) == [GivenBack("fix the tests")]
    await one.close()


async def test_events_that_stop_with_no_end_give_the_waiting_message_back(make, tmp_path):
    """The route's events end with no `SessionEnded` while the message waits for the history: nothing more will
    come, so it goes back to the prompt box (the old window did this)."""
    agent = ScriptedOrchestrator(ready(history_follows=True), [turn()])
    one, window = await make(Starter(tmp_path, claude=[agent]), message="go on")
    await window.until(SessionReady)
    agent._queue.put_nowait(None)  # the stream ends
    await window.until(GivenBack("go on"), seconds=1.0)
    assert sent(agent) == []
    await one.close()


async def test_a_new_session_in_place_of_the_one_asked_for_leaves_the_message_unsent(make, tmp_path):
    agent = ScriptedOrchestrator(ready(fresh_instead=True), [turn()], notices=["no earlier session"])
    one, window = await make(Starter(tmp_path, claude=[agent]), message="go on")
    await window.until(Notice("no earlier session"))
    await window.until(GivenBack("go on"))
    await quiet()
    assert sent(agent) == []
    await one.close()


async def test_clear_while_the_message_waits_for_the_history_gives_it_back_unsent(make, tmp_path):
    agent = ScriptedOrchestrator(ready(sessions=True, history_follows=True), [turn()])
    one, window = await make(Starter(tmp_path, claude=[agent]), message="go on")
    await window.until(SessionReady)
    await one.submit("/clear")
    await window.until(lambda e: isinstance(e, SessionReady) and e.session_id == "new-1")
    await quiet()
    assert sent(agent) == [] and GivenBack("go on") in window.told
    await one.close()


async def test_a_switch_asked_while_the_message_goes_is_refused_and_the_message_stays_with_its_session(
        make, tmp_path):
    """The old window held the switch until the message had gone; here a switch is refused while it goes, so the
    message is never sent into the session switched to."""
    agent = ScriptedOrchestrator(ready(sessions=True), [turn()], sessions=[PAGE], delay=0.3)
    one, window = await make(Starter(tmp_path, claude=[agent]), message="for s1 only")
    await until_true(lambda: sent(agent) == ["for s1 only"])
    with pytest.raises(OrchestratorError, match="A turn is running"):
        await one.submit("/resume s2")
    await window.until(TurnEnded)
    assert not [c for c in agent.calls if c.name == "open_session"]
    await one.close()


# --- `abc -r`: a pick after the agent started ---


async def test_r_on_a_route_that_lists_sessions_once_it_runs_asks_for_them_and_keeps_the_message(make, tmp_path):
    opened = dataclasses.replace(ready(sessions=True), session_id="s2", name="parser work")
    agent = ScriptedOrchestrator(ready(sessions=True), [turn()], sessions=[PAGE], switches={"s2": [opened, PAST]})
    one, window = await make(Starter(tmp_path, claude=[agent]), message="fix the tests", pick=True)
    assert one.hello().prompt == "fix the tests" and one.hello().pick_session
    listed = await window.until(SessionList)
    assert [s.session_id for s in listed.sessions] == ["s2", "s3"]
    assert [c.args for c in agent.calls if c.name == "list_sessions"] == [(None,)]
    await one.open_session("s2")
    await window.until(SessionHistory)
    assert [c.args for c in agent.calls if c.name == "open_session"] == [("s2",)]
    await quiet()
    assert sent(agent) == []
    await one.close()


async def test_r_with_no_saved_session_or_no_list_says_so_and_stays_in_the_new_one(make, tmp_path):
    for caps, line in (({"sessions": True}, None), ({"sessions": False}, session_mod.NO_SESSION_LIST)):
        agent = ScriptedOrchestrator(ready(**caps), [turn()], sessions=[[]])
        one, window = await make(Starter(tmp_path, claude=[agent]), message="fix the tests", pick=True)
        await window.until(SessionReady)
        if line is not None:
            await window.until(Notice(line))
            assert not [c for c in agent.calls if c.name == "list_sessions"]
        else:
            listed = await window.until(SessionList)
            assert listed.sessions == ()
        await quiet()
        assert sent(agent) == []
        await one.close()


# --- `abc -r`: the pick before the start (Claude Code) ---


def saving(ready_=READY, saved=PAGE, refusals=None, gate=None):
    """A route that lists its saved sessions before it starts, as Claude Code does."""
    agent = ScriptedOrchestrator(ready_)
    refusals = refusals or {}

    async def saved_sessions(options):
        agent.calls.append(Call("saved_sessions", (options,)))
        if gate is not None:
            await gate.wait()
        if isinstance(saved, Exception):
            raise saved
        return saved

    async def refusal_to_reopen(session_id):
        asked.append(session_id)
        await asyncio.sleep(0)
        return refusals.get(session_id)

    asked = []
    agent.saved_sessions, agent.refusal_to_reopen, agent.asked = saved_sessions, refusal_to_reopen, asked
    return agent


PICK_PAGE = (SessionInfo(A, "first"), SessionInfo(B, "second"))


async def test_the_pick_before_the_start_starts_the_session_picked_and_never_sends_the_message(make, tmp_path):
    agent = saving(dataclasses.replace(ready(resume=True), session_id=B), PICK_PAGE)
    one, window = await make(Starter(tmp_path, claude=[agent]), message="go on", pick=True)
    await window.until(SessionList)
    assert starts(agent) == [] and one.hello().prompt == "go on"
    await one.open_session(B)
    await window.until(SessionReady)
    assert [(o.resume, o.continue_last) for o in starts(agent)] == [(B, False)] and agent.asked == [B]
    await quiet()
    assert sent(agent) == [] and not window.of(GivenBack) and not window.of(Notice)
    assert not [c for c in agent.calls if c.name in ("open_session", "list_sessions")]
    assert one.reopen() == ("claude", B)
    await one.close()


async def test_esc_in_the_pick_before_the_start_starts_a_new_session_not_offered_to_reopen(make, tmp_path):
    agent = saving(ready(resume=True), PICK_PAGE)
    one, window = await make(Starter(tmp_path, claude=[agent]), pick=True)
    await window.until(SessionList)
    await one.open_session(None)
    await window.until(SessionReady)
    assert [(o.resume, o.continue_last) for o in starts(agent)] == [(None, False)] and one.reopen() is None
    await one.close()


async def test_no_saved_session_before_the_start_says_so_and_starts_a_new_one(make, tmp_path):
    agent = saving(saved=())
    one, window = await make(Starter(tmp_path, claude=[agent]), pick=True)
    await window.until(SessionReady)
    assert Notice(session_mod.NO_SESSIONS_START) in window.told and not window.of(SessionList)
    assert [o.resume for o in starts(agent)] == [None]
    await one.close()


async def test_a_saved_list_that_cannot_be_read_is_one_line_and_a_new_session(make, tmp_path):
    agent = saving(saved=OSError("disk gone"))
    one = Session(Starter(tmp_path, claude=[agent]), "claude", Settings(path=None), History(tmp_path / "h.jsonl"),
                  tmp_path / "state", pick=True)
    window = Window(one)
    try:
        await one.start()
    except OSError as exc:
        raise AssertionError(f"the start raised instead of starting a new session: {exc!r}") from exc
    await window.until(SessionReady)
    assert [o.resume for o in starts(agent)] == [None]
    assert any("disk gone" in getattr(e, "text", getattr(e, "message", "")) for e in window.told)
    await one.close()


async def test_a_refused_pick_says_why_and_another_can_be_picked(make, tmp_path):
    agent = saving(dataclasses.replace(READY, session_id=B), PICK_PAGE, refusals={A: "a job runs in A"})
    one, window = await make(Starter(tmp_path, claude=[agent]), pick=True)
    await window.until(SessionList)
    with pytest.raises(OrchestratorError, match="a job runs in A"):
        await one.open_session(A)
    assert starts(agent) == []
    await one.list_sessions()  # the picker comes back with the same list
    assert (await window.until(SessionList, 2)).sessions == PICK_PAGE
    await one.open_session(B)
    await window.until(SessionReady)
    assert [o.resume for o in starts(agent)] == [B]
    await one.close()


async def test_closing_with_the_pick_open_starts_nothing_and_offers_no_session_to_reopen(make, tmp_path):
    agent = saving(saved=PICK_PAGE)
    one, window = await make(Starter(tmp_path, claude=[agent]), pick=True)
    await window.until(SessionList)
    await one.close()
    assert starts(agent) == [] and one.reopen() is None


async def test_a_message_while_the_list_loads_or_the_pick_is_open_or_the_picked_session_starts_is_refused(
        make, tmp_path):
    gate, begin = asyncio.Event(), asyncio.Event()
    agent = saving(dataclasses.replace(READY, session_id=A), PICK_PAGE, gate=gate)
    start = agent.start

    async def later(options):
        await begin.wait()
        await start(options)

    agent.start = later
    one = Session(Starter(tmp_path, claude=[agent]), "claude", Settings(path=None), History(tmp_path / "h.jsonl"),
                  tmp_path / "state", pick=True)
    window = Window(one)
    starting = asyncio.create_task(one.start())
    await quiet(0.05)
    for _ in ("loading", "open", "starting"):
        with pytest.raises(OrchestratorError):
            await one.submit("hello")
        if _ == "loading":
            gate.set()
            await starting
            await window.until(SessionList)
        elif _ == "open":
            picking = asyncio.create_task(one.open_session(A))
            await quiet(0.05)
    begin.set()
    await picking
    await window.until(SessionReady)
    await quiet()
    assert sent(agent) == [] and not window.of(UserMessage)
    await one.close()


@pytest.mark.parametrize("burst", ["two picks", "a pick and esc"])
async def test_a_burst_of_picks_starts_one_session(make, tmp_path, burst):
    agent = saving(dataclasses.replace(READY, session_id=B), PICK_PAGE)
    one, window = await make(Starter(tmp_path, claude=[agent]), pick=True)
    await window.until(SessionList)
    second = one.open_session(B) if burst == "two picks" else one.open_session(None)
    await asyncio.gather(one.open_session(B), second)
    await window.until(SessionReady)
    await quiet()
    assert len(starts(agent)) == 1
    if burst == "a pick and esc":  # Esc went first: a new session, with nothing in it to reopen
        assert starts(agent)[0].resume is None and one.reopen() is None
    await one.close()


async def test_a_route_with_no_list_before_the_start_starts_first_and_says_there_is_no_list(make, tmp_path):
    agent = ScriptedOrchestrator(READY, [])
    one, window = await make(Starter(tmp_path, claude=[agent]), pick=True)
    await window.until(Notice(session_mod.NO_SESSION_LIST))
    assert len(starts(agent)) == 1
    await one.close()


async def test_events_that_stop_before_the_picked_session_is_ready_stop_holding_typing(make, tmp_path):
    agent = saving(dataclasses.replace(READY, session_id=A), PICK_PAGE)

    async def silent():  # the route's events end with no SessionReady and no SessionEnded
        return
        yield

    agent.events = silent
    one, window = await make(Starter(tmp_path, claude=[agent]), pick=True)
    await window.until(SessionList)
    await one.open_session(A)
    await quiet()
    with pytest.raises(OrchestratorError) as refused:
        await one.submit("hi")
    assert str(refused.value) != session_mod.STARTING, "typing is still held as if the session were starting"
    await one.close()


async def test_big_results_past_their_days_are_deleted_when_a_window_opens_and_the_counts_stay(make, tmp_path):
    results = tmp_path / "state" / "results"
    old, new, counts = results / "s-old" / "t1.txt", results / "s-new" / "t2.txt", results / "counts.jsonl"
    for path in (old, new, counts):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x", encoding="utf-8")
    long_ago = time.time() - (kept.RESULT_DAYS + 1) * 86_400
    for path in (old, counts):
        os.utime(path, (long_ago, long_ago))
    one, window = await make(Starter(tmp_path, claude=[ScriptedOrchestrator(READY)]))
    await window.until(SessionReady)
    assert not old.parent.exists() and new.exists() and counts.exists()
    await one.close()


def test_only_abcs_own_folders_are_cleared_and_one_that_cannot_be_read_stops_nothing(tmp_path, monkeypatch):
    def old(path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x", encoding="utf-8")
        os.utime(path, (1, 1))
        return path

    theirs = old(tmp_path / "theirs" / "notes" / "mine.txt")
    linked = tmp_path / "state" / "results"
    linked.parent.mkdir()
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(tmp_path / "theirs"), str(linked))
    else:
        linked.symlink_to(tmp_path / "theirs")
    kept.drop_old(linked, 1, kept.RESULT_NAME)
    assert theirs.exists()
    root = tmp_path / "own"
    shut, gone = old(root / "a-shut" / "t.txt"), old(root / "b" / "t.txt")
    read = type(root).iterdir

    def refuse(self):
        if self.name == "a-shut":
            raise PermissionError("access denied")
        return read(self)

    monkeypatch.setattr(type(root), "iterdir", refuse)
    kept.drop_old(root, 1, kept.RESULT_NAME)
    assert shut.exists() and not gone.exists()

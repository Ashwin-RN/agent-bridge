"""`SessionReady.history_follows` (contract rule 11) on the Codex and agy routes: True on the `SessionReady` that
opens a session exactly when its `SessionHistory`, or the `Notice` in its place, is the very next event; False on a
fresh session, on a reopened one with nothing to show, and on a repeated `SessionReady`.

Played against the same recordings and composed steps as the routes' own resume and session tests (see their
docstrings); the one composed reply here is said where it is made."""

from __future__ import annotations

import asyncio
from pathlib import Path

from test_chat_agy import AgySession
from test_chat_agy_sessions import _open_a, _resumed
from test_chat_codex import THREAD, Session
from test_chat_codex_resume import TURNS_LIST, _reply, _resume_steps, _settled
from test_chat_codex_sessions import _open_steps

from agent_bridge.chat.contract import Notice, SessionHistory, SessionReady

SAVED = "00000000-0000-7000-8000-000000000002"


def _next_after(events: list, ready: SessionReady) -> object:
    at = next(i for i, e in enumerate(events) if e is ready)
    return events[at + 1] if at + 1 < len(events) else None


# --- Codex ----------------------------------------------------------------------------------------------------


async def test_codex_a_fresh_session_says_no_history_follows(tmp_path: Path) -> None:
    s = Session(tmp_path, "command")
    ready = await s.ready()
    assert ready.history_follows is False
    await s.close()


async def test_codex_a_reopened_session_says_its_history_follows_and_it_is_the_next_event(tmp_path: Path) -> None:
    s = Session(tmp_path, _resume_steps(tmp_path))
    await s.start(resume=THREAD)
    got = await _settled(s)
    ready = got[0]
    assert isinstance(ready, SessionReady) and ready.history_follows is True
    assert isinstance(_next_after(got, ready), SessionHistory)
    await s.close()


async def test_codex_a_history_that_cannot_be_read_still_follows_as_its_line(tmp_path: Path) -> None:
    """Composed: `resume` with its `thread/turns/list` answered by an error (no capture holds one)."""
    steps = _resume_steps(tmp_path)
    reply = _reply(steps, TURNS_LIST)
    reply["msg"] = {"id": reply["msg"]["id"], "error": {"code": -32603, "message": "rollout unreadable"}}
    s = Session(tmp_path, steps)
    await s.start(resume=THREAD)
    got = await _settled(s)
    assert got[0].history_follows is True and isinstance(_next_after(got, got[0]), Notice)
    await s.close()


async def test_codex_a_reopened_session_with_nothing_to_show_says_none_follows(tmp_path: Path) -> None:
    """Composed: `resume` with its `thread/turns/list` page answered empty and with no older page."""
    steps = _resume_steps(tmp_path)
    reply = _reply(steps, TURNS_LIST)
    reply["msg"]["result"] = {**reply["msg"]["result"], "data": [], "nextCursor": None}
    s = Session(tmp_path, steps)
    await s.start(resume=THREAD)
    ready = (await s.until(lambda e: isinstance(e, SessionReady)))[-1]
    assert ready.history_follows is False
    await asyncio.sleep(0.2)  # a history would be queued with the ready line, not later
    assert not [e for e in s.events if isinstance(e, SessionHistory)]
    await s.close()


async def test_codex_a_session_opened_in_the_window_says_its_history_follows(tmp_path: Path) -> None:
    s = Session(tmp_path, _open_steps(tmp_path))
    first = await s.ready()
    assert first.history_follows is False
    await s.orch.open_session(SAVED)
    got = await s.until(lambda e: isinstance(e, SessionHistory))
    opened = next(e for e in got if isinstance(e, SessionReady) and e.session_id == SAVED)
    assert opened.history_follows is True and isinstance(_next_after(got, opened), SessionHistory)
    await s.close()


# --- agy ------------------------------------------------------------------------------------------------------


async def test_agy_a_fresh_session_says_no_history_follows(tmp_path: Path) -> None:
    from test_chat_agy import START

    s = AgySession(tmp_path, "tools")
    await s.start(**START)
    got = await s.until(lambda e: isinstance(e, SessionReady))
    assert got[-1].history_follows is False
    await s.close()


async def test_agy_a_reopened_session_says_its_history_follows_and_the_repeat_does_not(tmp_path: Path) -> None:
    s, got = await _resumed(tmp_path)
    first, again = [e for e in got if isinstance(e, SessionReady)]
    assert first.history_follows is True and isinstance(_next_after(got, first), SessionHistory)
    assert again.history_follows is False  # the same session again, with agy's title
    await s.close()


async def test_agy_a_session_opened_in_the_window_says_its_history_follows(tmp_path: Path) -> None:
    o = await _open_a(tmp_path)
    ready, history = o.opened[-2], o.opened[-1]
    assert isinstance(ready, SessionReady) and ready.history_follows is True
    assert isinstance(history, SessionHistory)
    await o.s.close()


# --- fresh_instead: a new session at start in place of the one --continue asked for ---------------------------------


async def test_codex_continue_with_nothing_to_reopen_says_fresh_instead_and_a_reopen_does_not(tmp_path: Path) -> None:
    from test_chat_codex import _steps
    from test_chat_codex_resume import _then_new_thread

    s = Session(tmp_path, _then_new_thread(_steps("continue_none")))
    await s.start(continue_last=True)
    got = await s.until(lambda e: isinstance(e, Notice))
    assert isinstance(got[0], SessionReady) and got[0].fresh_instead is True and got[0].history_follows is False
    await s.close()
    again = tmp_path / "again"
    again.mkdir()
    s = Session(again, _resume_steps(again))
    await s.start(resume=THREAD)
    got = await _settled(s)
    assert isinstance(got[0], SessionReady) and got[0].fresh_instead is False
    await s.close()


async def test_agy_continue_with_nothing_to_reopen_says_fresh_instead(tmp_path: Path) -> None:
    from test_chat_agy import _steps
    from test_chat_agy_sessions import _continued, _error

    s, got = await _continued(tmp_path, _steps("continue_none"))
    assert isinstance(got[0], SessionReady) and got[0].fresh_instead is True and isinstance(got[1], Notice)
    await s.close()
    steps = _steps("continue_none")
    steps[3] = _error(4, -32603, "the list is broken")
    s, got = await _continued(tmp_path, steps)
    assert isinstance(got[0], SessionReady) and got[0].fresh_instead is True
    await s.close()


async def test_agy_continue_that_reopens_does_not_say_fresh_instead(tmp_path: Path) -> None:
    from test_chat_agy_sessions import _continued

    s, got = await _continued(tmp_path)
    ready = next(e for e in got if isinstance(e, SessionReady))
    assert ready.fresh_instead is False and ready.history_follows is True
    await s.close()


# --- the scripted stand-in ---------------------------------------------------------------------------------------


async def test_scripted_sessions_it_makes_itself_never_carry_the_opening_flags() -> None:
    """A scripted switch is played as written; the sessions the stand-in makes itself, a fresh one and a listed one
    opened, carry neither flag of the `SessionReady` that opened the window."""
    from test_chat_app import ready

    from agent_bridge.chat.contract import Capabilities, PastTurn, SessionOptions, UserMessage
    from agent_bridge.chat.scripted import ScriptedOrchestrator

    caps = Capabilities(resume=True, sessions=True)
    past = SessionHistory(turns=(PastTurn((UserMessage("earlier"),)),))
    opened = ready(caps)
    import dataclasses
    opened = dataclasses.replace(opened, session_id="s2")
    from agent_bridge.chat.contract import SessionInfo

    opened = dataclasses.replace(opened, history_follows=True)
    orch = ScriptedOrchestrator(ready(caps, history_follows=True, fresh_instead=True), [],
                                switches={"s2": [opened, past]}, sessions=[[SessionInfo("s3", name="listed")]])
    await orch.start(SessionOptions(cwd="/w"))
    await orch.open_session("s3")  # made from the opening SessionReady, which carries both flags
    await orch.open_session("s2")
    await orch.new_session()  # made from s2's, which says its history follows
    got = []
    while not orch._queue.empty():
        got.append(orch._queue.get_nowait())
    readies = [e for e in got if isinstance(e, SessionReady)]
    assert [(r.session_id, r.history_follows, r.fresh_instead) for r in readies][1:] == [
        ("s3", False, False), ("s2", True, False), ("new-1", False, False)]

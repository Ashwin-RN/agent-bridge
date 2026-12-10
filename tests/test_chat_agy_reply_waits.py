"""agy route: a session list and the `session/new` of `/clear` are waited for `reply_wait_seconds` at most
(30 s by default; a short wait here). Then the call has its one outcome, the window stays usable, and a reply
that comes later changes nothing: a late list is not shown, and the session a late `session/new` made is closed.
`--continue` whose list does not come opens a new session with the notice it gives when the list is refused.

Played over `tests/rpc_standin.py` from recordings of agy (`open_session`, `new_session`, `continue_none`), each
with the reply held back by a pause longer than the wait; agy itself is never started.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from test_chat_agy import AgySession
from test_chat_agy_sessions import S1, S2, _ask, _continued, _in_folder, _settle, _steps
from test_chat_codex import until

from agent_bridge.chat.agy import (
    CONTINUE_UNLISTED,
    LIST_ENDED,
    LIST_REFUSED,
    LIST_UNANSWERED,
    NEW_REFUSED,
    NO_REPLY,
    REPLY_WAIT,
)
from agent_bridge.chat.contract import Busy, CallFailed, Notice, SessionEnded, SessionList, SessionReady

WAIT = 0.3
LATE = {"dir": "sleep", "s": 1.0}


def test_the_wait_is_thirty_seconds() -> None:
    assert REPLY_WAIT == 30.0
    assert NO_REPLY.format(seconds=REPLY_WAIT) == "no answer came within 30 seconds"


async def test_a_list_that_does_not_come_in_time_is_one_call_failed_and_a_late_one_is_not_shown(
        tmp_path: Path) -> None:
    """`open_session`'s start, then its picker list (step 19) answered (step 20) only after the wait."""
    steps = _steps("open_session")
    assert steps[19]["msg"]["method"] == "session/list"
    s = AgySession(tmp_path, steps[:9] + [steps[19], LATE, steps[20]], reply_wait_seconds=WAIT)
    await s.ready()
    await s.orch.list_sessions()
    got = await s.until(lambda e: isinstance(e, (SessionList, CallFailed)))
    assert got[-1] == CallFailed("list_sessions", LIST_UNANSWERED.format(message=NO_REPLY.format(seconds=WAIT)))
    await s.until(lambda e: False, timeout=1.5)
    assert any(way == "in" and "sessions" in (m.get("result") or {}) for way, m in s.wire)  # the late reply came
    assert not [e for e in s.events if isinstance(e, (SessionList, CallFailed))][1:]
    rest = await s.close()
    assert not [e for e in rest if isinstance(e, (SessionList, CallFailed))]


async def test_a_new_session_that_does_not_come_in_time_is_refused_and_the_one_agy_makes_later_is_closed(
        tmp_path: Path) -> None:
    """`new_session`'s start, then `/clear`'s `session/new` (step 19) answered (step 20, session B) only after the
    wait: one `CallFailed`, the window stays in A and takes messages, and B is closed when its reply comes."""
    steps = _steps("new_session")
    assert steps[19]["msg"]["method"] == "session/new" and steps[20]["msg"]["result"]["sessionId"] == S2
    s = AgySession(tmp_path, steps[:9] + [steps[19], LATE, steps[20], _ask(70, "session/close", {"sessionId": S2})],
                   reply_wait_seconds=WAIT)
    await s.ready()
    await s.orch.new_session()
    got = await s.until(lambda e: isinstance(e, (SessionReady, CallFailed)))
    assert got[-1] == CallFailed("new_session", NEW_REFUSED.format(message=NO_REPLY.format(seconds=WAIT)))
    await s.until(lambda e: False, timeout=1.5)
    assert s.params("session/close") == [{"sessionId": S2}]
    assert [e for e in s.events if isinstance(e, (SessionReady, CallFailed))][1:] == got[-1:]  # the start's, then it
    try:
        await s.orch.send("still here")
    except Busy as exc:  # pragma: no cover - the failure this test is for
        raise AssertionError(f"the window is still held by the switch: {exc}") from exc
    await until(lambda: bool(s.params("session/prompt")))  # written once the turn opens
    assert [p["sessionId"] for p in s.params("session/prompt")] == [S1]
    rest = await s.close()
    assert not [e for e in rest if isinstance(e, (SessionReady, CallFailed))]


async def test_continue_whose_list_does_not_come_in_time_opens_a_new_session_with_the_notice(tmp_path: Path) -> None:
    """`continue_none`: its list (step 2) answered (step 3) only after the wait; the new session follows."""
    steps: list[dict[str, Any]] = _in_folder(_steps("continue_none"), tmp_path)
    assert steps[2]["msg"]["method"] == "session/list" and steps[4]["msg"]["method"] == "session/new"
    s, got = await _continued(tmp_path, steps[:3] + [LATE] + steps[3:], reply_wait_seconds=WAIT)
    assert isinstance(got[0], SessionReady) and got[0].session_id == S1 and got[0].fresh_instead
    assert got[1] == Notice(CONTINUE_UNLISTED.format(message=NO_REPLY.format(seconds=WAIT)))
    got += await _settle(s, 1.5)
    assert [e for e in got if isinstance(e, (SessionReady, Notice))] == got[:2]
    await s.close()


async def test_a_list_on_its_way_when_the_session_closes_gets_one_call_failed_before_session_ended(
        tmp_path: Path) -> None:
    """`open_session`'s start, then its picker list (step 19) never answered, and close."""
    steps = _steps("open_session")
    s = AgySession(tmp_path, steps[:9] + [steps[19]])
    await s.ready()
    await s.orch.list_sessions()
    await until(lambda: bool(s.params("session/list")))
    rest = await s.close()
    assert [e for e in rest if isinstance(e, (SessionList, CallFailed, SessionEnded))] == [
        CallFailed("list_sessions", LIST_REFUSED.format(message=LIST_ENDED)), rest[-1]]
    assert isinstance(rest[-1], SessionEnded)
    assert LIST_REFUSED.format(message=LIST_ENDED) == "agy did not list the sessions: the session ended first"

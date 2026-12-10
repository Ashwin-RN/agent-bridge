"""agy route: a session list that does not come in time says what to do next, as Codex's does: try again. Played
over `tests/rpc_standin.py` from `open_session`'s start and its picker list (step 19), answered (step 20) only after
the wait; agy is never started."""

from __future__ import annotations

from pathlib import Path

from test_chat_agy import AgySession
from test_chat_agy_sessions import _steps

from agent_bridge.chat.agy import LIST_UNANSWERED, NO_REPLY
from agent_bridge.chat.contract import CallFailed, SessionList


async def test_a_list_that_does_not_come_in_time_says_to_try_again(tmp_path: Path) -> None:
    steps = _steps("open_session")
    s = AgySession(tmp_path, steps[:9] + [steps[19], {"dir": "sleep", "s": 1.0}, steps[20]], reply_wait_seconds=0.3)
    await s.ready()
    await s.orch.list_sessions()
    got = await s.until(lambda e: isinstance(e, (SessionList, CallFailed)))
    assert got[-1] == CallFailed("list_sessions", LIST_UNANSWERED.format(message=NO_REPLY.format(seconds=0.3)))
    assert got[-1].message == "agy did not list the sessions: no answer came within 0.3 seconds. Try again."
    await s.close()

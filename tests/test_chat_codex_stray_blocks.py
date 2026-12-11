"""A start given up on at its bound (a stray) on the Codex route, after the reviews of 30b0cd4: the thread takes no new
turn until the stray settles, however long that takes; nothing of the stray (a request for approval included) is
ever shown, before or after it is named or after the window left the thread; `abc -p` ends its one turn failed.

The lines after the start-up are made up (the orders were never recorded) and played after sanitised captures of
Codex 0.172.0 through `tests/rpc_standin.py`; none starts the real CLI.
"""

from __future__ import annotations

import asyncio
import io
import re
from pathlib import Path
from typing import Any

import pytest
from test_chat_codex import MARK, Session, _marked, _of, until
from test_chat_codex_mode_holds import _startup
from test_chat_codex_sessions import A, Switch

from agent_bridge.chat import codex as codex_adapter
from agent_bridge.chat.codex import START_UNANSWERED, STRAY_WAIT
from agent_bridge.chat.contract import (
    Activity,
    ApprovalRequested,
    NotNow,
    SessionOptions,
    SessionReady,
    TurnEnded,
    TurnStarted,
)
from agent_bridge.chat.printmode import run_print

APPROVAL = "item/commandExecution/requestApproval"


@pytest.fixture
def short_holds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(codex_adapter, "HOLD_SECONDS", 1.0, raising=False)


def _out(rid: int, method: str) -> dict[str, Any]:
    return {"dir": "out", "msg": {"id": rid, "method": method, "params": {}}}


def _in(msg: dict[str, Any]) -> dict[str, Any]:
    return {"dir": "in", "msg": msg}


def _turn_line(method: str, turn: str, status: str, thread: str = A) -> dict[str, Any]:
    return _in({"method": method, "params": {"threadId": thread, "turn": {"id": turn, "status": status}}})


def _approval(rid: int, turn: str, thread: str = A) -> list[dict[str, Any]]:
    """A command approval for `turn`, shaped as `decline_command`'s, and abc's refusal of it."""
    return [_in({"method": APPROVAL, "id": rid, "params": {"threadId": thread, "turnId": turn, "itemId": "exec-1",
                                                           "command": "ls", "cwd": "/work"}}),
            {"dir": "out", "msg": {"id": rid, "result": {"decision": "decline"}}}]


def _shown_after(s: Session, start: int) -> list[Any]:
    return [e for e in s.events[start:] if isinstance(e, (ApprovalRequested, TurnStarted, Activity))]


@pytest.mark.parametrize("named", [False, True], ids=["before_it_is_named", "after_it_is_named"])
async def test_a_request_of_a_strays_turn_is_declined_and_never_shown(
        tmp_path: Path, short_holds: None, named: bool) -> None:
    """`switch`'s start-up on A; turn A's `turn/start`, answered after its bound: its approval comes before its
    `turn/started` (not yet named) or after it (named and stopped); then its completion."""
    late = [_turn_line("turn/started", "ta", "inProgress"), _in({"id": 950, "result": {"turn": {"id": "ta"}}}),
            _out(951, "turn/interrupt"), _in({"id": 951, "result": {}})]
    asked = _approval(7001, "ta")
    s = Session(tmp_path, _startup(Switch().start) + [_out(950, "turn/start"), {"dir": "sleep", "s": 1.6}]
                + (late + asked if named else asked + late) + [_turn_line("turn/completed", "ta", "interrupted"), MARK])
    await s.ready()
    await s.orch.send("first")
    await s.until(lambda e: isinstance(e, TurnEnded), timeout=5)
    at = len(s.events)
    await s.until(_marked, timeout=10)
    assert _shown_after(s, at) == []
    assert [m for d, m in s.wire if d == "out" and m.get("id") == 7001] == [{"id": 7001,
                                                                            "result": {"decision": "decline"}}]
    assert s.records("mismatch") == []
    await s.close()


async def test_a_stray_blocks_new_turns_until_clear_and_the_old_threads_lines_are_then_ignored(
        tmp_path: Path, short_holds: None) -> None:
    """`switch`'s start-up on A; turn A's `turn/start`, never answered while the window is on A; well past two of its
    bounds, `/clear` opens B (`switch`'s `thread/start` and the unsubscribe of A); then A's late turn comes: its
    `turn/started`, an item, an approval and its completion; then the new session's turn is written."""
    sw = Switch()
    old = [_turn_line("turn/started", "ta", "inProgress"),
           _in({"method": "item/started", "params": {"threadId": A, "turnId": "ta",
                                                     "item": {"type": "agentMessage", "id": "m1", "text": ""}}}),
           *_approval(7002, "ta"), _turn_line("turn/completed", "ta", "completed")]
    s = Session(tmp_path, _startup(sw.start) + [_out(950, "turn/start")] + sw.fresh + sw.unsubscribe + old
                + [MARK, _out(952, "turn/start"), {"dir": "hang"}])
    await s.ready()
    await s.orch.send("first")
    ended = (await s.until(lambda e: isinstance(e, TurnEnded), timeout=5))[-1]
    assert ended.error == START_UNANSWERED
    await asyncio.sleep(2.5)  # past what any second bound would be: still no new turn
    for refused in (lambda: s.orch.send("second"), lambda: s.orch.run_command("compact", "")):
        with pytest.raises(NotNow, match=re.escape(STRAY_WAIT)):
            await refused()
    await s.orch.new_session()
    await s.until(lambda e: isinstance(e, SessionReady) and e.session_id != A, timeout=10)
    at = len(s.events)
    await s.until(_marked, timeout=10)
    assert _shown_after(s, at) == []
    assert [m for d, m in s.wire if d == "out" and m.get("id") == 7002] == [{"id": 7002,
                                                                            "result": {"decision": "decline"}}]
    await s.orch.send("second")  # the new session takes turns
    await until(lambda: sum(1 for d, m in s.wire if d == "out" and m.get("method") == "turn/start") == 2)
    await s.close()


async def test_print_mode_ends_its_one_turn_failed_with_the_start_line(tmp_path: Path, short_holds: None) -> None:
    """`switch`'s start-up on A; the `turn/start` of `abc -p`'s message, never answered."""
    s = Session(tmp_path, _startup(Switch().start) + [_out(950, "turn/start"), {"dir": "hang"}])
    out, err = io.StringIO(), io.StringIO()
    result = await asyncio.wait_for(run_print(s.orch, SessionOptions(cwd=str(tmp_path)), "hi", out=out, err=err),
                                    30)
    assert result.code == 1 and result.session_id is None
    assert START_UNANSWERED in err.getvalue()

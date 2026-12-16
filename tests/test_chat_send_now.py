"""Ctrl+Enter: what waits goes to the agent now, in the turn that runs."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any


from agent_bridge.chat.contract import SteerDelivered, SteerReturned, TurnEnded, TurnStarted
from test_chat_claude import Session, _of, _ready, _steps


def _in(**msg: Any) -> dict[str, Any]:
    return {"dir": "in", "msg": msg}


def _out(**msg: Any) -> dict[str, Any]:
    return {"dir": "out", "msg": msg}


def _cut_short(taken: bool = True) -> list[dict[str, Any]]:
    """A turn cut short for a message, as Claude Code 2.1.347 sends it: the command goes on in the background, a
    `result`, then the turn that takes the message up."""
    steps = _steps("interrupt")
    start = next(n for n, s in enumerate(steps) if s["msg"].get("request", {}).get("subtype") == "interrupt")
    init = next(s for s in steps if s["msg"].get("subtype") == "init")
    result = copy.deepcopy(next(s for s in reversed(steps) if s["msg"].get("type") == "result"))
    ask = [_out(type="control_request", request_id="probe_2", request={"subtype": "background_tasks"}),
           _in(type="control_response", response={"subtype": "success", "request_id": "probe_2", "response": {}}),
           _out(type="user", message={"role": "user", "content": [{"type": "text", "text": "also this"}]})]
    return steps[:start] + ask + ([result, init, result] if taken else [])


async def test_claude_code_takes_a_message_into_the_turn_and_the_turn_stays_one(tmp_path: Path) -> None:
    s = Session(tmp_path, _cut_short())
    ready = await _ready(s)
    assert ready.capabilities.send_now
    await s.orch.send("wait for it")
    await s.until(lambda e: type(e).__name__ == "TaskUpdated")
    await s.orch.send_now("m1", "also this")
    got = await s.until(lambda e: isinstance(e, TurnEnded))
    assert _of(s.events, SteerDelivered) == [SteerDelivered("m1")] and not _of(s.events, SteerReturned)
    assert len(_of(s.events, TurnStarted)) == 1 and got[-1].status == "completed"
    assert s.requests("background_tasks") and s.written()[-1]["priority"] == "now"
    await s.close()


async def test_a_message_claude_code_never_took_up_comes_back_when_the_session_ends(tmp_path: Path) -> None:
    s = Session(tmp_path, _cut_short(taken=False))
    await _ready(s)
    await s.orch.send_now("m0", "early")
    await s.until(lambda e: isinstance(e, SteerReturned))
    assert _of(s.events, SteerReturned) == [SteerReturned("m0", "no_turn")]
    await s.orch.send("wait for it")
    await s.until(lambda e: type(e).__name__ == "TaskUpdated")
    await s.orch.send_now("m1", "also this")
    await s.close()
    kinds = [type(e).__name__ for e in s.events]
    assert _of(s.events, SteerReturned)[-1].message_id == "m1"
    assert kinds.index("TurnEnded") > max(n for n, k in enumerate(kinds) if k == "SteerReturned")

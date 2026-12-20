"""Claude Code route: each setting call is settled by its own reply (contract rule 8). A `status` line that reports
a mode a switch on its way asked for is held for that switch's reply: it gives no call a second outcome, and it never
confirms a call, also one made after it; a switch with no reply when the session ends fails. (`-r NAME`:
`test_chat_claude_resume_name.py`.)

The switches are played over `tests/chat_standin.py` from `live_controls` (Claude Code 2.1.337): its `/mode default`
(step 2), its reply (step 3) and its `status` line (step 4), each copied for plan.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest
from test_chat_claude import Session, _ready, _steps

from agent_bridge.chat.claude import ENDED_UNCONFIRMED
from agent_bridge.chat.contract import CallFailed, SessionEnded, StateChanged


def _mode(steps: list[dict[str, Any]], at: int, request_id: str) -> dict[str, Any]:
    """A copy of `live_controls`' `/mode default` (step 2) or its reply (step 3), for plan, with its own id."""
    step = copy.deepcopy(steps[at])
    msg = step["msg"]
    if at == 2:
        msg["request_id"], msg["request"]["mode"] = request_id, "plan"
    else:
        msg["response"]["request_id"], msg["response"]["response"]["mode"] = request_id, "plan"
    return step


def _refused(request_id: str) -> dict[str, Any]:
    return {"dir": "in", "msg": {"type": "control_response",
                                 "response": {"subtype": "error", "request_id": request_id, "error": "not now"}}}


def _status(steps: list[dict[str, Any]]) -> dict[str, Any]:
    """A copy of `live_controls`' `status` line (step 4), for plan."""
    status = copy.deepcopy(steps[4])
    status["msg"]["permissionMode"] = "plan"
    return status


def _played(case: str) -> tuple[list[dict[str, Any]], int]:
    """What Claude Code plays after its start (steps 0 and 1), and how many `/mode plan` calls abc makes."""
    steps = _steps("live_controls")
    asks = [_mode(steps, 2, "chat_2"), _mode(steps, 2, "chat_3")]
    replies = {"answered": [_mode(steps, 3, "chat_2"), _mode(steps, 3, "chat_3")],
               "first refused": [_refused("chat_2"), _mode(steps, 3, "chat_3")],
               "both refused": [_refused("chat_2"), _refused("chat_3")],
               "no replies": []}
    if case == "one call, the line before its reply":
        return steps[:2] + [asks[0], _status(steps), _mode(steps, 3, "chat_2")], 1
    if case == "the line between the calls, only the first answered":
        return steps[:2] + [asks[0], _status(steps), asks[1], _mode(steps, 3, "chat_2")], 2
    return steps[:2] + asks + [_status(steps)] + replies[case.removeprefix("two calls, the line, ")], 2


PLAN = StateChanged(mode="plan")
REFUSED = CallFailed("set_mode", "Claude Code refused set_permission_mode: not now")
UNCONFIRMED = CallFailed("set_mode", ENDED_UNCONFIRMED.format(what="mode"))


SWITCHES = [
    # Claude Code's `status` line for the mode asked comes before the reply: one outcome, not one for each.
    ("one call, the line before its reply", [PLAN], []),
    ("two calls, the line, answered", [PLAN, PLAN], []),
    ("two calls, the line, first refused", [REFUSED, PLAN], []),
    # Both refused: each call's `CallFailed`, then the mode Claude Code reported, on its own.
    ("two calls, the line, both refused", [REFUSED, REFUSED, PLAN], []),
    # The line is held for the replies, so at the close it confirms no call.
    ("two calls, the line, no replies", [], [UNCONFIRMED, UNCONFIRMED]),
    # A line that came before the second call was made confirms nothing of it.
    ("the line between the calls, only the first answered", [PLAN], [UNCONFIRMED]),
]


@pytest.mark.parametrize(("case", "before_close", "at_close"), SWITCHES, ids=[case for case, *_ in SWITCHES])
async def test_a_status_line_never_gives_a_mode_switch_a_second_outcome_or_confirms_one(
        tmp_path: Path, case: str, before_close: list[Any], at_close: list[Any]) -> None:
    steps, calls = _played(case)
    s = Session(tmp_path, steps)
    await _ready(s)
    got: list[Any] = []
    for n in range(calls):
        if n:
            got += await s.until(lambda e: False, timeout=0.5)  # the line comes before the next call
        await s.orch.set_mode("plan")
    while len(_outcomes(got)) < len(before_close):
        more = await s.until(lambda e: isinstance(e, (StateChanged, CallFailed)))
        assert more, (case, _outcomes(got))
        got += more
    got += await s.until(lambda e: False, timeout=0.5)
    assert _outcomes(got) == before_close
    rest = await s.close()
    assert _outcomes(rest) == at_close and isinstance(rest[-1], SessionEnded)
    assert s.records("mismatch") == []


def _outcomes(events: list[Any]) -> list[Any]:
    return [e for e in events if isinstance(e, (StateChanged, CallFailed))]

"""Claude Code route: a `status` line never confirms a setting call (contract rule 8). `/mode plan`, Claude Code's
`status` for plan, `/mode plan` again, then only the first switch answered before the session closes: the first
call's outcome is its reply's `StateChanged`, the second's the "not confirmed" `CallFailed`; the line that came
before the second call was made confirms nothing.

Played over `tests/chat_standin.py` from `live_controls` (Claude Code 2.1.337): its `/mode default` (step 2), its
reply (step 3) and its `status` line (step 4), each copied for plan.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

from test_chat_claude import Session, _ready, _steps

from agent_bridge.chat.claude import ENDED_UNCONFIRMED
from agent_bridge.chat.contract import CallFailed, SessionEnded, StateChanged


def _plan_status_plan() -> list[dict[str, Any]]:
    steps = _steps("live_controls")
    first, second, reply = copy.deepcopy(steps[2]), copy.deepcopy(steps[2]), copy.deepcopy(steps[3])
    first["msg"]["request"]["mode"] = second["msg"]["request"]["mode"] = "plan"
    first["msg"]["request_id"], second["msg"]["request_id"] = "chat_2", "chat_3"
    reply["msg"]["response"]["response"]["mode"] = "plan"
    status = copy.deepcopy(steps[4])
    status["msg"]["permissionMode"] = "plan"
    return steps[:2] + [first, status, second, reply]


async def test_a_status_line_before_a_call_never_confirms_it_at_close(tmp_path: Path) -> None:
    s = Session(tmp_path, _plan_status_plan())
    await _ready(s)
    await s.orch.set_mode("plan")
    got = await s.until(lambda e: False, timeout=0.5)  # the status line comes, held for the first call's reply
    await s.orch.set_mode("plan")
    got += await s.until(lambda e: isinstance(e, StateChanged))
    got += await s.close()
    assert [e for e in got if isinstance(e, (StateChanged, CallFailed))] == [
        StateChanged(mode="plan"), CallFailed("set_mode", ENDED_UNCONFIRMED.format(what="mode"))]
    assert isinstance(got[-1], SessionEnded)
    assert s.records("mismatch") == []

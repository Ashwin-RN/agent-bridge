"""Claude Code route: one `status` line that reports a mode gives no switch on its way to it a second outcome
(contract rule 8). `/mode plan` asked twice before either reply, Claude Code's `status` for plan, then both replies:
two outcomes, one each. (A close after the line: `test_chat_claude_reply_settles.py`.)

Played over `tests/chat_standin.py` from `live_controls` (Claude Code 2.1.337): its `/mode default` (step 2), its
reply (step 3) and its `status` line (step 4), each copied for plan.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

from test_chat_claude import Session, _of, _ready, _steps

from agent_bridge.chat.contract import StateChanged


def _plan_twice(replies: bool) -> list[dict[str, Any]]:
    steps = _steps("live_controls")
    asks, answers = [], []
    for request_id in ("chat_2", "chat_3"):
        ask, reply = copy.deepcopy(steps[2]), copy.deepcopy(steps[3])
        ask["msg"]["request_id"] = reply["msg"]["response"]["request_id"] = request_id
        ask["msg"]["request"]["mode"] = reply["msg"]["response"]["response"]["mode"] = "plan"
        asks.append(ask)
        answers.append(reply)
    status = copy.deepcopy(steps[4])
    status["msg"]["permissionMode"] = "plan"
    return steps[:2] + asks + [status] + (answers if replies else [])


async def test_one_status_line_and_two_replies_give_each_mode_switch_its_one_outcome(tmp_path: Path) -> None:
    s = Session(tmp_path, _plan_twice(replies=True))
    await _ready(s)
    await s.orch.set_mode("plan")
    await s.orch.set_mode("plan")
    got = await s.until(lambda e: isinstance(e, StateChanged))
    got += await s.until(lambda e: isinstance(e, StateChanged))
    got += await s.until(lambda e: False, timeout=0.5)
    assert _of(got, StateChanged) == [StateChanged(mode="plan"), StateChanged(mode="plan")]
    await s.close()
    assert s.records("mismatch") == []

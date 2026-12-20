"""Claude Code route: one outcome for each public call (contract rule 8), and a close while an id given at start is
checked for bridge jobs starts nothing (the refusals themselves: `test_chat_claude_resume_name.py`).

The switches are played over `tests/chat_standin.py` from `live_controls` (Claude Code 2.1.337): a reply that
repeats the value in force is still the call's outcome (a `status` line before the reply:
`test_chat_claude_reply_settles.py`); a switch with no reply when the session closes gets
one `CallFailed` before `SessionEnded`. No Claude Code is started (`command` names a file that does not exist).
"""

from __future__ import annotations

import asyncio
import copy
from pathlib import Path
from typing import Any

from test_chat_agy_sessions import _bridge
from test_chat_claude import Session, _of, _ready, _steps
from test_chat_claude_pick import D

from agent_bridge.chat.claude import ENDED_UNCONFIRMED
from agent_bridge.chat.contract import CallFailed, SessionEnded, StateChanged


def _quiet(s: Session) -> Any:
    return s.until(lambda e: False, timeout=0.5)


async def test_a_switch_to_the_mode_or_model_in_force_still_gets_its_outcome(tmp_path: Path) -> None:
    """`live_controls`: the start's mode is already `default` and Claude Code answers `/mode default` with
    `default`; then `sonnet` is asked twice, the second reply repeating the model in force (a copy of step 7)."""
    steps = _steps("live_controls")
    again = copy.deepcopy(steps[5])
    again["msg"]["request_id"] = "chat_4"
    reply = copy.deepcopy(steps[7])
    reply["msg"]["response"]["request_id"] = "chat_4"
    s = Session(tmp_path, steps[:8] + [again, reply])
    await _ready(s)
    await s.orch.set_mode("default")
    got = await s.until(lambda e: isinstance(e, StateChanged))
    assert _of(got, StateChanged) == [StateChanged(mode="default")]
    await s.orch.set_model("sonnet")
    assert _of(await s.until(lambda e: isinstance(e, StateChanged)), StateChanged) == [StateChanged(model="sonnet")]
    await s.orch.set_model("sonnet")
    assert _of(await s.until(lambda e: isinstance(e, StateChanged)), StateChanged) == [StateChanged(model="sonnet")]
    assert not _of(await _quiet(s), StateChanged)
    await s.close()
    assert s.records("mismatch") == []


async def test_a_switch_with_no_reply_when_the_session_closes_gets_one_call_failed_before_session_ended(
        tmp_path: Path) -> None:
    """`live_controls` up to its first `set_model` (step 5), which Claude Code never answers, then close."""
    steps = _steps("live_controls")
    s = Session(tmp_path, steps[:2] + [steps[5]])
    await _ready(s)
    await s.orch.set_model("sonnet")
    rest = await s.close()
    assert [e for e in rest if isinstance(e, (CallFailed, StateChanged, SessionEnded))][:-1] == [
        CallFailed("set_model", ENDED_UNCONFIRMED.format(what="model"))]
    assert isinstance(rest[-1], SessionEnded)


async def test_a_close_while_the_jobs_of_an_id_given_at_start_are_read_starts_nothing(tmp_path: Path) -> None:
    """`abc -r ID` closed while the bridge's jobs are read (in a thread): the session ends closed, and the stand-in
    for Claude Code is never started (it would write its log at once)."""
    state, _ = _bridge(tmp_path)
    s = Session(tmp_path, [], bridge_state_dir=state)
    starting = asyncio.create_task(s.start(resume=D))
    await asyncio.sleep(0)  # the start is reading the jobs
    await s.orch.close()
    await starting
    got = await s.until(lambda e: isinstance(e, SessionEnded))
    proc = s.orch._proc
    if proc is not None:  # the failure this test is for: do not leave the stand-in running
        proc.kill()
        await proc.wait()
    assert got == [SessionEnded("closed", None, None)] and proc is None
    await asyncio.sleep(0.5)
    assert not s.log.exists()

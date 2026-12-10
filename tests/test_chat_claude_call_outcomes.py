"""Claude Code route: one outcome for each public call (contract rule 8), and an id given at start checked for
bridge jobs as a picked one is.

The switches are played over `tests/chat_standin.py` from `live_controls` (Claude Code 2.1.337): a reply that
repeats the value in force is still the call's outcome; Claude Code's own `status` line that reports the value
before the reply is the outcome, and the reply then adds none; a switch with no reply when the session closes gets
one `CallFailed` before `SessionEnded`. The start with `resume` reads the bridge's jobs from a database the test
makes with the bridge's own store; no Claude Code is started (`command` names a file that does not exist).
"""

from __future__ import annotations

import asyncio
import copy
import os
import time
from pathlib import Path
from typing import Any

from test_chat_agy_sessions import _bridge
from test_chat_claude import Session, _of, _ready, _steps
from test_chat_claude_pick import D

from agent_bridge.chat.claude import ENDED_UNCONFIRMED, JOB_RUNNING
from agent_bridge.chat.contract import CallFailed, SessionEnded, StateChanged
from agent_bridge.models import JobRecord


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


async def test_a_status_line_before_the_reply_is_the_switchs_one_outcome(tmp_path: Path) -> None:
    """`/mode plan` (a copy of step 2) with Claude Code's `status` line for plan (a copy of step 4) before the
    reply (a copy of step 3): one `StateChanged`, not one for the line and one for the reply."""
    steps = _steps("live_controls")
    ask, reply, status = copy.deepcopy(steps[2]), copy.deepcopy(steps[3]), copy.deepcopy(steps[4])
    ask["msg"]["request"]["mode"] = "plan"
    reply["msg"]["response"]["response"]["mode"] = "plan"
    status["msg"]["permissionMode"] = "plan"
    s = Session(tmp_path, steps[:2] + [ask, status, reply])
    await _ready(s)
    await s.orch.set_mode("plan")
    got = await s.until(lambda e: isinstance(e, StateChanged))
    got += await _quiet(s)
    assert _of(got, StateChanged) == [StateChanged(mode="plan")]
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


async def test_an_id_given_at_start_with_a_bridge_job_running_in_it_is_refused_before_anything_starts(
        tmp_path: Path) -> None:
    """`abc -r ID` with the bridge running a Claude job in session ID (owner: this process): the start ends with the
    line the picker shows for that session, and Claude Code (a missing file here) is never started."""
    state, store = _bridge(tmp_path)
    store.register_owner("me", os.getpid())
    store.insert_job(JobRecord(job_id="claude-1", owner_id="me", backend="claude", cwd=str(tmp_path),
                               mode="read_only", requested_model=None, model=None, prompt_preview="p", session_id=D,
                               status="running", started_at=time.time(), provider_invoked=True))
    s = Session(tmp_path, [], command=[str(tmp_path / "no-claude-here")], bridge_state_dir=state)
    assert await s.orch.refusal_to_reopen(D) == JOB_RUNNING.format(id=D)
    await s.start(resume=D)
    got = await s.until(lambda e: isinstance(e, SessionEnded))
    assert got == [SessionEnded("failed_to_start", None, JOB_RUNNING.format(id=D))]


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

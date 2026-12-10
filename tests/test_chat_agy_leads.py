"""abc's agy route: two leads of the reviews of agy 4ad64dc. A bridge job whose bridge process has ended while the job
was queued or running is judged as the bridge judges it once it recovers that job: a session the recovered job will
block is not reopened before the bridge gets to it. And a Stop whose steer agy refuses only after the cancel ends the
turn stopped, not completed by the reply that came before the Stop.

The bridge's database is always one a test makes in its own folder with the bridge's own store. Turns are played
against the recordings of agy in `tests/fixtures/chat/agy/` through `tests/rpc_standin.py`; no test starts the real
agy: `command` names the stand-in and `agy_bin` a file that does not exist.
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from test_chat_agy import AgySession, _at, _prompt_steps, _prompt_text, _reply_to, _steps
from test_chat_agy_review import CANCEL
from test_chat_agy_sessions import NO_START, S1, _bridge
from test_chat_codex import _activity, until

from agent_bridge.chat import agy as agy_module
from agent_bridge.chat.agy import JOB_ORPHANED, read_bridge_jobs
from agent_bridge.chat.contract import ApprovalClosed, ApprovalRequested, SessionEnded, SteerReturned, TurnEnded
from agent_bridge.models import JobRecord
from agent_bridge.process_control import is_pid_alive
from agent_bridge.storage import BridgeStore


def _gone_pid() -> int:
    """The pid of a process that has ended."""
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    return gone.pid


def _orphaned(store: BridgeStore, owner: str, status: str, started: bool) -> None:
    """Bridge job neon-1 in session S1, `status` (with agy started for it, or not yet), whose owner `owner` has ended:
    "gone" is registered with a pid that has ended, "nobody" has no row at all."""
    if owner == "gone":
        store.register_owner("gone", _gone_pid())
    store.insert_job(JobRecord(job_id="neon-1", owner_id=owner, backend="neon", cwd="C:\\work\\project",
                               mode="read_only", requested_model=None, model=None, prompt_preview="a prompt",
                               session_id=S1, status=status,  # type: ignore[arg-type]
                               started_at=time.time() if started else None, provider_invoked=started))


@pytest.mark.parametrize("owner", ["gone", "nobody"])
@pytest.mark.parametrize(("status", "started"), [("running", True), ("running", False), ("queued", True),
                                                 ("queued", False)])
def test_a_job_whose_bridge_ended_is_judged_as_the_bridge_judges_it_once_recovered(
        tmp_path: Path, owner: str, status: str, started: bool) -> None:
    """abc reads the database before the bridge recovers the job, then the bridge recovers it with its own store:
    the session abc refuses is the one the bridge then blocks, by the same job, and abc says the same after."""
    state, store = _bridge(tmp_path)
    _orphaned(store, owner, status, started)
    before = agy_module._job_problem(read_bridge_jobs(state), S1)
    assert not read_bridge_jobs(state)[S1].running
    assert store.recover_dead_owner_jobs("me", is_pid_alive_fn=is_pid_alive) == ["neon-1"]
    block = store.get_session_safety_block("neon", S1)
    expected = None if block is None else JOB_ORPHANED.format(job=block["blocking_job_id"], id=S1)
    assert before == expected
    assert (block is None) == (status == "queued" and not started)  # only one never started leaves it free
    assert agy_module._job_problem(read_bridge_jobs(state), S1) == expected


async def test_resume_of_a_session_whose_running_jobs_bridge_ended_never_starts_agy(tmp_path: Path) -> None:
    state, store = _bridge(tmp_path)
    _orphaned(store, "gone", "running", True)
    s = AgySession(tmp_path, "resume_history", bridge_state_dir=state)
    await s.start(resume=S1, **NO_START)
    got = await s.until(lambda e: isinstance(e, SessionEnded))
    assert got == [SessionEnded("failed_to_start", None, JOB_ORPHANED.format(job="neon-1", id=S1))]
    assert s.records("start") == [] and s.wire == []
    await s.orch.close()


def _out(msg: dict[str, Any]) -> dict[str, Any]:
    return {"dir": "out", "msg": msg}


async def test_stop_whose_steer_agy_refuses_after_the_cancel_ends_the_turn_stopped(tmp_path: Path) -> None:
    """`steer_race` with the first prompt's reply (step 25, `end_turn`) moved before agy's refusal of the steer (step
    21), and Stop pressed once that reply is in, while the approval is open and the steer has had no reply: agy is
    owed the cancel and the answer, then refuses the steer as it waits for the permission."""
    steps = _steps("steer_race")
    first, steered = _prompt_steps(steps)[:2]
    reply, refusal = _reply_to(steps, first), _at(steps, lambda m: "error" in m)
    assert (refusal, reply) == (21, 25) and steps[reply]["msg"]["result"]["stopReason"] == "end_turn"
    cancelled = {"jsonrpc": "2.0", "id": "1", "result": {"outcome": {"outcome": "cancelled"}}}
    s = AgySession(tmp_path, steps[:refusal] + [steps[reply], _out(CANCEL), _out(cancelled), steps[refusal]])
    await s.ready()
    await s.orch.send(_prompt_text(steps, first))
    await s.until(lambda e: bool(_activity([e], "command")))
    await s.orch.steer("m1", _prompt_text(steps, steered))
    request = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    await until(lambda: any(way == "in" and "stopReason" in (m.get("result") or {}) for way, m in list(s.wire)))
    await s.until(lambda e: False, timeout=0.2)
    assert not [e for e in s.events if isinstance(e, TurnEnded)]
    await asyncio.wait_for(s.orch.interrupt(), 5)
    events = await s.until(lambda e: isinstance(e, TurnEnded), timeout=3.0)
    assert any("error" in m for way, m in s.wire if way == "in")  # the refusal came after the cancel
    assert events and isinstance(events[-1], TurnEnded), events
    assert (events[-1].turn_id, events[-1].status, events[-1].error) == ("t1", "interrupted", None)
    assert ApprovalClosed(request.request_id, "cancelled") in events
    assert [e for e in s.events if isinstance(e, SteerReturned)] == [SteerReturned("m1", "stopped")]
    await s.close()
    assert s.records("mismatch") == []

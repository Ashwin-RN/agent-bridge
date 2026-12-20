"""abc's agy route: a session the bridge's jobs hold is not reopened, by `--resume` (agy is never started) or from the
picker (nothing is written): a job running or queued in it, also one whose row is still in the WAL of a bridge that
has the database open, a job stopped while its turn may still run, a job whose bridge ended, and a database abc cannot
read. A bridge job whose bridge process has ended while the job was queued or running is judged as the bridge judges
it once it recovers that job: a session the recovered job will block is not reopened before the bridge gets to it.
And a Stop whose steer agy refuses only after the cancel ends the
turn stopped, not completed by the reply that came before the Stop.

The bridge's database is always one a test makes in its own folder with the bridge's own store. Turns are played
against the recordings of agy in `tests/fixtures/chat/agy/` through `tests/rpc_standin.py`; no test starts the real
agy: `command` names the stand-in and `agy_bin` a file that does not exist.
"""

from __future__ import annotations

import asyncio
import os
import sqlite3
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from test_chat_agy import AgySession, _at, _prompt_steps, _prompt_text, _reply_to, _steps
from test_chat_agy_review import CANCEL
from test_chat_agy_second_review import _stopped_unsettled
from test_chat_agy_sessions import (
    GARBAGE,
    NO_START,
    S1,
    S2,
    _bridge,
    _in_folder,
    _job,
    _list,
    _methods,
    _snapshot,
)
from test_chat_codex import _activity, until

from agent_bridge.chat import agy as agy_module
from agent_bridge.chat.agy import JOB_HOLDS, JOB_ORPHANED, JOB_UNSETTLED, JOBS_UNKNOWN, read_bridge_jobs
from agent_bridge.chat.contract import (
    ApprovalClosed,
    ApprovalRequested,
    CallFailed,
    SessionEnded,
    SteerReturned,
    TurnEnded,
)
from agent_bridge.models import JobRecord
from agent_bridge.process_control import is_pid_alive
from agent_bridge.storage import BridgeStore


def _gone_pid() -> int:
    """The pid of a process that has ended."""
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    return gone.pid


def _orphaned(store: BridgeStore, owner: str, status: str, started: bool, session_id: str = S1) -> None:
    """Bridge job neon-1 in `session_id`, `status` (with agy started for it, or not yet), whose owner `owner` has ended:
    "gone" is registered with a pid that has ended, "nobody" has no row at all."""
    if owner == "gone":
        store.register_owner("gone", _gone_pid())
    store.insert_job(JobRecord(job_id="neon-1", owner_id=owner, backend="neon", cwd="C:\\work\\project",
                               mode="read_only", requested_model=None, model=None, prompt_preview="a prompt",
                               session_id=session_id, status=status,  # type: ignore[arg-type]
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


# --- a session the bridge's jobs hold is not reopened ---------------------------------------------------------------


def _held(state: Path, store: BridgeStore, why: str, session_id: str) -> Callable[[], None]:
    """The bridge's database as `why` leaves it for `session_id`; what to do once the session was asked for."""
    if why == "running":
        _job(store, "neon-1", session_id=session_id, status="running")
    elif why == "queued":
        _job(store, "neon-1", requested=session_id, status="queued")
    elif why == "stopped, its turn may still run":
        _stopped_unsettled(store, "neon-1", session_id)
    elif why == "its bridge ended":
        _orphaned(store, "gone", "running", True, session_id)
    elif why == "unreadable":
        (state / "bridge.db").write_bytes(GARBAGE)
    elif why == "running, in the wal":  # a bridge that has the database open, its row not yet checkpointed
        writer = sqlite3.connect(state / "bridge.db", isolation_level=None)
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("INSERT INTO owners (owner_id, pid, started_at, last_heartbeat) VALUES ('o', ?, 0, 0)",
                       (os.getpid(),))
        writer.execute("INSERT INTO jobs (job_id, owner_id, backend, cwd, mode, prompt_preview, status, created_at, "
                       "requested_session_id) VALUES ('neon-1', 'o', 'neon', 'c', 'read_only', 'in the wal', "
                       "'running', 9, ?)", (session_id,))
        assert (state / "bridge.db-wal").stat().st_size > 0
        return writer.close
    return lambda: None


def _said(why: str, session_id: str) -> str:
    if why == "stopped, its turn may still run":
        return JOB_UNSETTLED.format(job="neon-1", id=session_id)
    if why == "its bridge ended":
        return JOB_ORPHANED.format(job="neon-1", id=session_id)
    if why == "unreadable":
        return JOBS_UNKNOWN.format(id=session_id)
    return JOB_HOLDS.format(id=session_id)


HELD = ["running", "queued", "stopped, its turn may still run", "its bridge ended", "unreadable"]


@pytest.mark.parametrize("why", HELD)
async def test_resume_of_a_session_the_bridges_jobs_hold_ends_the_start_and_never_starts_agy(
        tmp_path: Path, why: str) -> None:
    state, store = _bridge(tmp_path)
    done = _held(state, store, why, S1)
    s = AgySession(tmp_path, "resume_history", bridge_state_dir=state)
    try:
        await s.start(resume=S1, **NO_START)
        got = await s.until(lambda e: isinstance(e, SessionEnded))
    finally:
        done()
    assert got == [SessionEnded("failed_to_start", None, _said(why, S1))]
    assert s.records("start") == [] and s.wire == []  # the stand-in never ran
    await s.orch.close()


@pytest.mark.parametrize("why", [*HELD, "running, in the wal"])
async def test_opening_a_session_the_bridges_jobs_hold_is_refused_with_nothing_written(
        tmp_path: Path, why: str) -> None:
    """`open_session` with its turn and the picker's list, none of whose sessions a job holds; then the bridge's
    database changes and S2 is opened."""
    state, store = _bridge(tmp_path)
    steps = _in_folder(_steps("open_session"), tmp_path)
    s = AgySession(tmp_path, steps, bridge_state_dir=state)
    await s.ready()
    await s.turn(_prompt_text(steps, _prompt_steps(steps)[0]))
    page = await _list(s)
    assert [i.made_by for i in page.sessions] == [None, None]
    done = _held(state, store, why, S2)
    try:
        before = _snapshot(state)
        await s.orch.open_session(S2)
        got = await s.until(lambda e: isinstance(e, CallFailed))
        assert _snapshot(state) == before  # read from a copy, never written
    finally:
        done()
    assert got == [CallFailed("open_session", _said(why, S2))]
    assert _methods(s)[-1] == "session/list" and s.params("session/load") == [] and s.params("session/close") == []
    await s.close()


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

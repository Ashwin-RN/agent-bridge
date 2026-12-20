"""Claude Code route: `abc -r` with a session's id, name or file's path is checked for bridge jobs before Claude Code
starts, with the line the picker shows for that session (`refusal_to_reopen`): a bridge job running in it, one stopped
while its turn may still run, one whose bridge process ended while it ran (judged as the bridge judges it once it
recovers that job, before and after), or a database abc cannot read. Claude Code resumes the session whose name or
title matches a name exactly, so a name equal, ignoring case, to the title of a session of this folder that a bridge
job holds is refused, with a line true whatever the job's state; other names go to Claude Code. The session files are
composed in the test's own config folder and the bridge's database is made with the bridge's own store; Claude Code
is never started (`command` names a file that does not exist).
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from test_chat_agy_sessions import GARBAGE, _bridge
from test_chat_claude import Session
from test_chat_claude_pick import A, B, D, _session

from agent_bridge.chat.claude import JOB_ORPHANED, JOB_RUNNING, JOB_UNSETTLED, JOBS_UNKNOWN, NAME_HELD
from agent_bridge.chat.contract import SessionEnded
from agent_bridge.models import JobRecord
from agent_bridge.process_control import is_pid_alive
from agent_bridge.storage import BridgeStore


def _gone_pid() -> int:
    """The pid of a process that has ended."""
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    return gone.pid


def _claude_job(store: BridgeStore, session_id: str, *, owner_alive: bool = True, status: str = "running") -> None:
    """Bridge job claude-1 in `session_id`, its owner this process or one that has ended."""
    owner = "me" if owner_alive else "gone"
    store.register_owner(owner, os.getpid() if owner_alive else _gone_pid())
    store.insert_job(JobRecord(job_id="claude-1", owner_id=owner, backend="claude", cwd="C:\\work", mode="read_only",
                               requested_model=None, model=None, prompt_preview="p", session_id=session_id,
                               status=status,  # type: ignore[arg-type]
                               started_at=time.time(), provider_invoked=True))


def _held(tmp_path: Path, *, owner_alive: bool = True) -> tuple[Session, str]:
    """This folder's sessions: D, renamed "Parser fix" and held by a running bridge job, and A, not held."""
    cwd = str(tmp_path / "work")
    os.makedirs(cwd)
    config = tmp_path / "base-config"
    _session(config, cwd, D, "Fix the parser", at=2000.0, title="Parser", renamed="Parser fix")
    _session(config, cwd, A, "Write the docs", at=1000.0, renamed="Docs")
    state, store = _bridge(tmp_path)
    _claude_job(store, D, owner_alive=owner_alive)
    s = Session(tmp_path, [], command=[str(tmp_path / "no-claude-here")], bridge_state_dir=state,
                base_env={"CLAUDE_CONFIG_DIR": str(config)})
    return s, cwd


async def _start(s: Session, cwd: str, resume: str) -> Any:
    await s.start(resume=resume, cwd=cwd)
    got = await s.until(lambda e: isinstance(e, SessionEnded))
    return got[-1]


# --- an id ------------------------------------------------------------------------------------------------------------


def _jobs_as(state: Path, store: BridgeStore, why: str) -> None:
    """The bridge's database as `why` leaves it for session D."""
    if why == "running":
        _claude_job(store, D)
    elif why == "completed":
        _claude_job(store, D, status="completed")
    elif why == "stopped, its turn may still run":  # as the bridge writes one (`finalize_job`, possibly_running)
        _claude_job(store, D)
        record = store.get_job("claude-1")
        assert record is not None
        record.status, record.provider_state, record.finished_at = "cancelled", "possibly_running", time.time()
        store.finalize_job(record)
    elif why.startswith("its bridge ended"):
        _claude_job(store, D, owner_alive=False)
        if why.endswith("recovered"):
            assert store.recover_dead_owner_jobs("me", is_pid_alive_fn=is_pid_alive) == ["claude-1"]
            assert store.get_session_safety_block("claude", D) == {"blocking_job_id": "claude-1",
                                                                    "provider_state": "unknown"}
    elif why == "unreadable":
        (state / "bridge.db").write_bytes(GARBAGE)


HELD_BY = [
    ("running", JOB_RUNNING.format(id=D)),
    ("stopped, its turn may still run", JOB_UNSETTLED.format(job="claude-1", id=D)),
    ("its bridge ended", JOB_ORPHANED.format(job="claude-1", id=D)),
    ("its bridge ended, then the bridge recovered", JOB_ORPHANED.format(job="claude-1", id=D)),
    ("unreadable", JOBS_UNKNOWN.format(id=D)),
    ("completed", None),
    ("no job", None),
]


@pytest.mark.parametrize(("why", "line"), HELD_BY, ids=[why for why, _ in HELD_BY])
async def test_an_id_the_bridges_jobs_hold_is_refused_with_the_pickers_line_before_anything_starts(
        tmp_path: Path, why: str, line: str | None) -> None:
    state, store = _bridge(tmp_path)
    _jobs_as(state, store, why)
    s = Session(tmp_path, [], command=[str(tmp_path / "no-claude-here")], bridge_state_dir=state,
                base_env={"CLAUDE_CONFIG_DIR": str(tmp_path / "base-config")})
    assert await s.orch.refusal_to_reopen(D) == line
    ended = await _start(s, str(tmp_path), D)
    if line is not None:
        assert ended == SessionEnded("failed_to_start", None, line)
    else:  # here Claude Code is a file that does not exist: the start fails only there, after the check let it go
        assert ended.reason == "failed_to_start" and (ended.error or "").startswith("could not start")


# --- a name or a file's path --------------------------------------------------------------------------------------


@pytest.mark.parametrize("owner_alive", [True, False], ids=["its bridge runs", "its bridge ended"])
@pytest.mark.parametrize("name", ["Parser fix", "parser FIX"])
async def test_a_name_that_matches_a_session_a_bridge_job_holds_is_refused_before_anything_starts(
        tmp_path: Path, name: str, owner_alive: bool) -> None:
    s, cwd = _held(tmp_path, owner_alive=owner_alive)
    assert await _start(s, cwd, name) == SessionEnded("failed_to_start", None, NAME_HELD.format(id=D, name=name))


async def test_a_session_files_path_is_checked_as_its_id(tmp_path: Path) -> None:
    s, cwd = _held(tmp_path)
    path = str(next((tmp_path / "base-config" / "projects").iterdir()) / f"{D}.jsonl")
    assert await _start(s, cwd, path) == SessionEnded("failed_to_start", None, JOB_RUNNING.format(id=D))


@pytest.mark.parametrize("name", ["Docs", B, "Parser f"], ids=["another session's name", "an id no job holds",
                                                               "only the start of a held session's name"])
async def test_a_name_or_id_no_bridge_job_holds_goes_to_claude_code(tmp_path: Path, name: str) -> None:
    """Here Claude Code is a file that does not exist: the start fails only there, after the check let it go."""
    s, cwd = _held(tmp_path)
    ended = await _start(s, cwd, name)
    assert ended.reason == "failed_to_start" and (ended.error or "").startswith("could not start")

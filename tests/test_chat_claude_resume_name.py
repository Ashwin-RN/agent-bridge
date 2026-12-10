"""Claude Code route: `abc -r` with a session's name, or its file's path, is checked for bridge jobs before Claude
Code starts, as an id is. Claude Code resumes by name too, with matching abc cannot reproduce, so a name that
matches all or part of the title of a session of this folder that a bridge job holds is refused; other names go to
Claude Code. The session files are composed in the test's own config folder and the bridge's database is made with
the bridge's own store; Claude Code is never started (`command` names a file that does not exist).
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

import pytest
from test_chat_agy_sessions import _bridge
from test_chat_claude import Session
from test_chat_claude_pick import A, B, D, _session

from agent_bridge.chat.claude import JOB_RUNNING, NAME_HELD
from agent_bridge.chat.contract import SessionEnded
from agent_bridge.models import JobRecord


def _held(tmp_path: Path) -> tuple[Session, str]:
    """This folder's sessions: D, renamed "Parser fix" and held by a running bridge job, and A, not held."""
    cwd = str(tmp_path / "work")
    os.makedirs(cwd)
    config = tmp_path / "base-config"
    _session(config, cwd, D, "Fix the parser", at=2000.0, title="Parser", renamed="Parser fix")
    _session(config, cwd, A, "Write the docs", at=1000.0, renamed="Docs")
    state, store = _bridge(tmp_path)
    store.register_owner("me", os.getpid())
    store.insert_job(JobRecord(job_id="claude-1", owner_id="me", backend="claude", cwd=cwd, mode="read_only",
                               requested_model=None, model=None, prompt_preview="p", session_id=D, status="running",
                               started_at=time.time(), provider_invoked=True))
    s = Session(tmp_path, [], command=[str(tmp_path / "no-claude-here")], bridge_state_dir=state,
                base_env={"CLAUDE_CONFIG_DIR": str(config)})
    return s, cwd


async def _start(s: Session, cwd: str, resume: str) -> Any:
    await s.start(resume=resume, cwd=cwd)
    got = await s.until(lambda e: isinstance(e, SessionEnded))
    return got[-1]


@pytest.mark.parametrize("name", ["Parser fix", "parser FIX", "parser"])
async def test_a_name_that_matches_a_session_a_bridge_job_holds_is_refused_before_anything_starts(
        tmp_path: Path, name: str) -> None:
    s, cwd = _held(tmp_path)
    assert await _start(s, cwd, name) == SessionEnded("failed_to_start", None, NAME_HELD.format(id=D, name=name))
    assert NAME_HELD.format(id=D, name="x").endswith("Give the id of the session you want with -r.")


async def test_a_session_files_path_is_checked_as_its_id(tmp_path: Path) -> None:
    s, cwd = _held(tmp_path)
    path = str(next((tmp_path / "base-config" / "projects").iterdir()) / f"{D}.jsonl")
    assert await _start(s, cwd, path) == SessionEnded("failed_to_start", None, JOB_RUNNING.format(id=D))


@pytest.mark.parametrize("name", ["Docs", B])
async def test_a_name_or_id_no_bridge_job_holds_goes_to_claude_code(tmp_path: Path, name: str) -> None:
    """Here Claude Code is a file that does not exist: the start fails only there, after the check let it go."""
    s, cwd = _held(tmp_path)
    ended = await _start(s, cwd, name)
    assert ended.reason == "failed_to_start" and (ended.error or "").startswith("could not start")

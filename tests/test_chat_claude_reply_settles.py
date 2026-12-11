"""Claude Code route: each setting call is settled by its own reply (contract rule 8). A `status` line that reports
a mode a switch on its way asked for is held for that switch's reply, and stands in for it only when no reply can
come any more (the session ends). And `-r NAME` is refused only for a name equal, ignoring case, to the title of a
session a bridge job holds (Claude Code resumes by exact match), with a line true whatever the job's state.

The switches are played over `tests/chat_standin.py` from `live_controls` (Claude Code 2.1.337), as the status-credit
tests build them; the session files and the bridge's database are made in the test's own folders, and no Claude
Code is started for the name checks (`command` names a file that does not exist).
"""

from __future__ import annotations

import copy
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from test_chat_agy_sessions import _bridge
from test_chat_claude import Session, _of, _ready
from test_chat_claude_pick import D, _session
from test_chat_claude_status_credit import _plan_twice

from agent_bridge.chat.claude import ENDED_UNCONFIRMED, NAME_HELD
from agent_bridge.chat.contract import CallFailed, SessionEnded, StateChanged
from agent_bridge.models import JobRecord


def _first_refused(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """`_plan_twice` with the first reply (to `chat_2`) an error."""
    steps = copy.deepcopy(steps)
    first = next(s for s in steps if s["dir"] == "in" and s["msg"].get("type") == "control_response"
                 and s["msg"]["response"]["request_id"] == "chat_2" and "mode" in str(s["msg"]["response"]))
    first["msg"]["response"] = {"subtype": "error", "request_id": "chat_2", "error": "not now"}
    return steps


async def test_a_status_line_then_a_refused_first_switch_gives_each_switch_one_outcome(tmp_path: Path) -> None:
    """`/mode plan` twice, Claude Code's `status` for plan, then the first switch refused and the second answered:
    the first call's outcome is its `CallFailed`, the second's its `StateChanged`, and nothing else."""
    s = Session(tmp_path, _first_refused(_plan_twice(replies=True)))
    await _ready(s)
    await s.orch.set_mode("plan")
    await s.orch.set_mode("plan")
    got = await s.until(lambda e: isinstance(e, StateChanged))
    got += await s.until(lambda e: False, timeout=0.5)
    assert [e for e in got if isinstance(e, (StateChanged, CallFailed))] == [
        CallFailed("set_mode", "Claude Code refused set_permission_mode: not now"), StateChanged(mode="plan")]
    await s.close()
    assert s.records("mismatch") == []


async def test_at_the_end_a_held_status_line_stands_in_for_one_switch_and_the_other_fails(tmp_path: Path) -> None:
    s = Session(tmp_path, _plan_twice(replies=False))
    await _ready(s)
    await s.orch.set_mode("plan")
    await s.orch.set_mode("plan")
    assert not _of(await s.until(lambda e: False, timeout=0.5), StateChanged)  # held for the replies
    rest = await s.close()
    assert [e for e in rest if isinstance(e, (StateChanged, CallFailed))] == [
        StateChanged(mode="plan"), CallFailed("set_mode", ENDED_UNCONFIRMED.format(what="mode"))]
    assert isinstance(rest[-1], SessionEnded)


def _named(tmp_path: Path, title: str, *, owner_alive: bool) -> tuple[Session, str]:
    cwd = str(tmp_path / "work")
    os.makedirs(cwd)
    config = tmp_path / "base-config"
    _session(config, cwd, D, "Move the API", at=2000.0, renamed=title)
    state, store = _bridge(tmp_path)
    if owner_alive:
        store.register_owner("me", os.getpid())
    else:
        gone = subprocess.Popen([sys.executable, "-c", "pass"])
        gone.wait()
        store.register_owner("me", gone.pid)
    store.insert_job(JobRecord(job_id="claude-1", owner_id="me", backend="claude", cwd=cwd, mode="read_only",
                               requested_model=None, model=None, prompt_preview="p", session_id=D, status="running",
                               started_at=time.time(), provider_invoked=True))
    s = Session(tmp_path, [], command=[str(tmp_path / "no-claude-here")], bridge_state_dir=state,
                base_env={"CLAUDE_CONFIG_DIR": str(config)})
    return s, cwd


async def _ended(s: Session, cwd: str, name: str) -> SessionEnded:
    await s.start(resume=name, cwd=cwd)
    return (await s.until(lambda e: isinstance(e, SessionEnded)))[-1]


async def test_a_name_that_is_only_the_start_of_a_held_sessions_title_goes_to_claude_code(tmp_path: Path) -> None:
    s, cwd = _named(tmp_path, "api migration", owner_alive=True)
    ended = await _ended(s, cwd, "api")
    assert ended.reason == "failed_to_start" and (ended.error or "").startswith("could not start")


async def test_the_line_for_a_held_name_is_true_for_a_job_whose_bridge_ended(tmp_path: Path) -> None:
    s, cwd = _named(tmp_path, "api migration", owner_alive=False)
    assert await _ended(s, cwd, "API Migration") == SessionEnded(
        "failed_to_start", None, f"A bridge job holds Claude Code session {D}, named API Migration, so abc did not "
                                 "reopen it. Give the id of the session you want with -r.")
    assert NAME_HELD.format(id=D, name="API Migration") == (
        f"A bridge job holds Claude Code session {D}, named API Migration, so abc did not reopen it. Give the id of "
        "the session you want with -r.")


async def test_a_status_line_held_for_switches_that_are_all_refused_goes_out_after_them(tmp_path: Path) -> None:
    """Both switches refused after the `status` for plan: each call's `CallFailed`, then the mode Claude Code
    reported, on its own (nothing changes unless a `StateChanged` says so)."""
    steps = _first_refused(_plan_twice(replies=True))
    second = next(s for s in steps if s["dir"] == "in" and s["msg"].get("type") == "control_response"
                  and s["msg"]["response"].get("request_id") == "chat_3")
    second["msg"]["response"] = {"subtype": "error", "request_id": "chat_3", "error": "not now"}
    s = Session(tmp_path, steps)
    await _ready(s)
    await s.orch.set_mode("plan")
    await s.orch.set_mode("plan")
    got = await s.until(lambda e: isinstance(e, StateChanged))
    refused = CallFailed("set_mode", "Claude Code refused set_permission_mode: not now")
    assert [e for e in got if isinstance(e, (StateChanged, CallFailed))] == [refused, refused,
                                                                              StateChanged(mode="plan")]
    await s.close()

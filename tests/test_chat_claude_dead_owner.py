"""abc's Claude Code route reads the bridge's jobs with the agy route's reader (`agy._read_jobs`), so a Claude job
whose bridge process ended while the job ran is judged as the bridge judges it once it recovers that job: the
session is not reopened before the bridge gets to it. The bridge's database is one the test makes in its own folder
with the bridge's own store; no Claude Code is started (`command` names a file that does not exist).
"""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

from test_chat_agy_sessions import _bridge
from test_chat_claude_pick import D, _orchestrator

from agent_bridge.chat.claude import JOB_ORPHANED
from agent_bridge.models import JobRecord
from agent_bridge.process_control import is_pid_alive


async def test_reopening_a_session_whose_running_jobs_bridge_ended_is_refused_as_the_bridge_will(
        tmp_path: Path) -> None:
    state, store = _bridge(tmp_path)
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    store.register_owner("gone", gone.pid)
    store.insert_job(JobRecord(job_id="claude-1", owner_id="gone", backend="claude", cwd="C:\\work", mode="read_only",
                               requested_model=None, model=None, prompt_preview="p", session_id=D, status="running",
                               started_at=time.time(), provider_invoked=True))
    orch = _orchestrator(tmp_path, bridge_state_dir=state)
    before = await orch.refusal_to_reopen(D)
    assert store.recover_dead_owner_jobs("me", is_pid_alive_fn=is_pid_alive) == ["claude-1"]
    assert store.get_session_safety_block("claude", D) == {"blocking_job_id": "claude-1", "provider_state": "unknown"}
    assert before == JOB_ORPHANED.format(job="claude-1", id=D)
    assert await orch.refusal_to_reopen(D) == before

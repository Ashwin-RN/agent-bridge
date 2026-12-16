"""What the screen says of a bridge job: its row, the call that started it, and its opened transcript."""

from __future__ import annotations

from pathlib import Path


from agent_bridge.chat.claude import _plainly
from agent_bridge.chat.job_log import JobLog, JobNote
from test_chat_subagent import job_log


def test_codexs_notice_on_approvals_is_left_out_and_what_follows_is_kept(tmp_path: Path) -> None:
    writer = job_log(tmp_path, "codex-aa11")
    for line in ("WARNING: This thread is configured to ask a human for approval. `codex exec` runs", "- To review",
                 "a real problem", "- a line of it"):
        writer.err(line + "\n")
    notes = [item.text for item in JobLog(tmp_path, "codex-aa11").poll() if isinstance(item, JobNote)]
    assert notes == ["stderr: a real problem", "stderr: - a line of it"]


def test_allowing_an_mcp_tool_for_good_names_it_in_words() -> None:
    rule = {"type": "addRules", "behavior": "allow", "destination": "session",
            "rules": [{"toolName": "mcp__agent-bridge__run"}]}
    assert "any agent-bridge run" in _plainly([rule]) and "mcp__" not in _plainly([rule])

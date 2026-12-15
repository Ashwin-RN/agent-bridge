"""What the screen says of a bridge job: its row, the call that started it, and its opened transcript."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent_bridge.chat.claude import _plainly
from agent_bridge.chat.contract import Activity, TurnStarted
from agent_bridge.chat.subagent import JobLog, JobNote
from agent_bridge.stream_events import StreamEvent
from test_chat_app import SIZE, make, plain, screen_text, started, wait_until
from test_chat_subagent import bridge_task, job_log


@pytest.mark.parametrize("tool", ["mcp__agent-bridge__run", "agent-bridge.run"])
async def test_an_unlabelled_job_is_named_by_what_it_was_asked_and_its_receipt_reads_as_words(tool: str) -> None:
    receipt = json.dumps({"job_id": "claude-aa11", "status": "running", "model": "small-model", "next": "jobs(...)"})
    app, orch = make([[TurnStarted("t1"),
                       Activity(StreamEvent("tool_call", tool=tool, input={"prompt": "Count the files.\nBe brief."},
                                            item_id="k1")),
                       bridge_task(name=None, item_id="k1"),
                       Activity(StreamEvent("tool_result", tool=tool, output=receipt, item_id="k1", status="ok"))]])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"go", "enter")
        await wait_until(pilot, lambda: "claude-aa11 · small-model · running" in screen_text(app))
        shown = screen_text(app)
        assert "Agent(Count the files.)" in shown and "jobs(...)" not in shown
        assert plain(app.tasks["k1"]).startswith("● Count the files. · Claude")
        orch.push(bridge_task(name=None, state="progress", detail="claude · running 4s · user_input (DONE) · agy_gemini"))
        orch.push(bridge_task(name=None, state="finished", usage={"total_tokens": 12_340}))
        await wait_until(pilot, lambda: "done" in plain(app.tasks["k1"]))
        assert plain(app.tasks["k1"]).endswith("✓ done · 12.3k tokens")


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

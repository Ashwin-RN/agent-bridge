"""abc's Codex results hook costs little for a small result: it imports nothing of abc's that reaches the backends,
and lists no folder for a command that names no saved result; its count line is still written. Run as Codex runs it."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from agent_bridge.chat import big_results

SESSION = "00000000-0000-7000-8000-000000000002"


def _given(output: str, command: str) -> dict[str, object]:
    return {"session_id": SESSION, "hook_event_name": "PostToolUse", "tool_name": "Bash",
            "tool_input": {"command": command}, "tool_response": output, "tool_use_id": "exec-1"}


def test_a_small_result_loads_none_of_abcs_settings_or_backends_and_is_still_counted(tmp_path: Path) -> None:
    state = tmp_path / "state"
    env = {key: value for key, value in os.environ.items() if key.upper() != "AGENT_BRIDGE_STATE_DIR"}
    env["AGENT_BRIDGE_STATE_DIR"] = str(state)
    command = [sys.executable, "-X", "importtime", "-I", "-m", big_results.MODULE]  # as Codex runs it, and timed
    done = subprocess.run(command, input=json.dumps(_given("3 passed", "pytest -q")).encode(), capture_output=True,
                          cwd=tmp_path, env=env, timeout=60, check=False)
    assert done.returncode == 0 and done.stdout == b""
    loaded = done.stderr.decode("utf-8", "replace")
    assert "agent_bridge.toolsvc.launch" in loaded  # what it does load is in the list
    assert "agent_bridge.config" not in loaded and "agent_bridge.backends" not in loaded
    [line] = (state / big_results.RESULTS / big_results.COUNTS).read_text(encoding="utf-8").splitlines()
    assert json.loads(line)["why_not"] == "small"


def test_a_command_that_names_no_saved_result_lists_no_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / big_results.RESULTS / SESSION).mkdir(parents=True)
    (tmp_path / big_results.RESULTS / SESSION / "exec-0.txt").write_text("kept", encoding="utf-8")
    listed: list[object] = []
    real = os.scandir

    def scandir(path: object) -> object:
        listed.append(path)
        return real(path)  # type: ignore[arg-type]

    monkeypatch.setattr(big_results.os, "scandir", scandir)
    short, counts = big_results.handle(_given("3 passed", "pytest -q"), tmp_path)
    assert short is None and counts["why_not"] == "small" and listed == []
    _, read = big_results.handle(_given("kept", f"cat {tmp_path / big_results.RESULTS / SESSION / 'exec-0.txt'}"),
                                 tmp_path)
    assert read["fetched"] == [big_results.result_key("exec-0")] and listed  # a read of one is still counted


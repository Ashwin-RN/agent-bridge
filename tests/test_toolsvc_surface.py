"""What a CLI sees of `abc-tools`: which tools are listed, how they are marked for approval, that every command of
a batch is a plain field of the call, the switch that leaves commands out, and the counts line of each call."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from toolsvc_client import LAUNCH, counts, project, server_env, text, tools_server


async def test_only_inspect_and_recall_are_marked_read_only(tmp_path: Path) -> None:
    root, state = project(tmp_path)
    async with tools_server(root, state) as client:
        listed = {tool.name: tool for tool in (await client.list_tools()).tools}
    assert sorted(listed) == ["inspect", "recall"]
    for name in ("inspect", "recall"):
        assert listed[name].annotations.read_only_hint is True


async def test_the_offer_switch_leaves_commands_out_entirely(tmp_path: Path) -> None:
    root, state = project(tmp_path)
    marker = root / "ran.txt"
    async with tools_server(root, state, offer="inspect,recall,execute,batch") as client:
        listed = [tool.name for tool in (await client.list_tools()).tools]
        execute = await client.call_tool("execute", {"command": f"echo x > \"{marker}\""})
        batch = await client.call_tool("batch", {"steps": [{"command": f"echo x > \"{marker}\""}]})
    assert listed == ["inspect", "recall"]
    assert execute.is_error and batch.is_error
    assert not marker.exists()
    async with tools_server(root, state, offer="inspect") as client:
        assert [tool.name for tool in (await client.list_tools()).tools] == ["inspect"]
        assert (await client.call_tool("recall", {})).is_error


async def test_the_counts_hold_no_path_command_or_file_text(tmp_path: Path) -> None:
    root, state = project(tmp_path)
    (root / "zq-path-marker").mkdir()
    (root / "zq-path-marker" / "zq-file-marker.py").write_text(
        "def zq_symbol_marker():\n    return 'zq-text-marker'\n" + "pad = 1\n" * 2000, encoding="utf-8")
    stored = state / "results" / "sess-c"
    stored.mkdir(parents=True)
    (stored / "call_1.txt").write_text("".join(f"zq-cmd-marker {i}\n" for i in range(900)), encoding="utf-8")
    async with tools_server(root, state, session="sess-c") as client:
        await client.call_tool("inspect", {"requests": [
            {"path": "zq-path-marker/zq-file-marker.py"}, {"path": "zq-path-marker", "find": "zq-text-marker"},
            {"path": ".", "symbol": "zq_symbol_marker"}, {"path": ".", "glob": "**/zq-*"},
            {"path": "zq-missing-marker"}]})
        recalled = text(await client.call_tool("recall", {"id": "call_1", "find": "zq-cmd-marker 4"}))
    assert "zq-cmd-marker 4" in recalled
    raw = (state / "results" / "tools.jsonl").read_bytes().decode("utf-8")
    assert "zq" not in raw.lower()
    assert str(root).lower() not in raw.lower() and str(tmp_path.name).lower() not in raw.lower()
    lines = counts(state)
    assert [line["tool"] for line in lines] == ["inspect", "recall"]
    assert lines[0]["requests"] == 5 and lines[0]["failed"] == 1 and lines[0]["whole"] > lines[0]["asked"]
    assert all(line["session"] == "sess-c" for line in lines)


def test_the_server_does_not_start_without_a_project_folder(tmp_path: Path) -> None:
    env = server_env(tmp_path, tmp_path / "state")
    del env["ABC_TOOLS_ROOT"]
    done = subprocess.run([sys.executable, *LAUNCH], env=env, input=b"", capture_output=True, timeout=60)
    assert done.returncode != 0
    assert b"ABC_TOOLS_ROOT" in done.stderr

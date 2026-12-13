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
    assert sorted(listed) == ["batch", "execute", "inspect", "recall"]
    for name in ("inspect", "recall"):
        assert listed[name].annotations.read_only_hint is True
    for name in ("execute", "batch"):
        assert listed[name].annotations.read_only_hint is False
        assert listed[name].annotations.destructive_hint is True


async def test_every_command_of_a_batch_is_a_plain_field_of_the_call_and_nothing_else_runs(tmp_path: Path) -> None:
    root, state = project(tmp_path)
    (root / "a.txt").write_text("alpha\n", encoding="utf-8")
    async with tools_server(root, state) as client:
        batch = next(t for t in (await client.list_tools()).tools if t.name == "batch")
        step = batch.input_schema["properties"]["steps"]["items"]["properties"]
        ran = await client.call_tool("batch", {"mode": "parallel", "steps": [
            {"command": "echo first-command-ran"}, {"inspect": {"path": "a.txt"}},
            {"command": "echo second-command-ran"}]})
        # Each would leave a marker file in the project folder if it ran.
        hidden = [
            await client.call_tool("batch", {"steps": [{"inspect": {"path": "a.txt",
                                                                    "command": "echo x > hidden-1.txt"}}]}),
            await client.call_tool("batch", {"steps": [{"script": "echo x > hidden-2.txt"}]}),
            await client.call_tool("batch", {"steps": [{"recall": {"command": "echo x > hidden-3.txt"}}]}),
            await client.call_tool("batch", {"steps": [{"inspect": {"path": "a.txt"},
                                                        "command": "echo x > hidden-4.txt"}]}),
            await client.call_tool("inspect", {"requests": [{"path": "a.txt"}], "command": "echo x > hidden-5.txt"}),
        ]
        # The same command as a plain step does run: the marker is a fair test of whether one ran.
        await client.call_tool("execute", {"command": "echo x > shown-0.txt"})
    assert (root / "shown-0.txt").exists()
    assert not [n for n in range(1, 6) if (root / f"hidden-{n}.txt").exists()]
    assert step["command"] == {"type": "string"}
    assert set(step) == {"inspect", "recall", "command", "shell", "timeout"}
    out = text(ran)
    assert "## 1. command" in out and "first-command-ran" in out
    assert "## 2. a.txt, lines 1-1 of 1\n1: alpha" in out
    assert "## 3. command" in out and "second-command-ran" in out
    for result in hidden:
        assert result.is_error
        assert "invalid arguments" in text(result)
    assert [line["tool"] for line in counts(state)] == ["batch", "execute"]  # a refused call runs nothing


async def test_a_chain_stops_at_the_first_failure(tmp_path: Path) -> None:
    root, state = project(tmp_path)
    marker = root / "should-not-exist.txt"
    async with tools_server(root, state) as client:
        out = text(await client.call_tool("batch", {"mode": "chain", "steps": [
            {"inspect": {"path": "missing.txt"}},
            {"command": f"echo x > \"{marker}\""}]}))
    assert "## 1. missing.txt: no such file or folder" in out
    assert "[step 2 not run: step 1 failed]" in out
    assert not marker.exists()


async def test_the_offer_switch_leaves_commands_out_entirely(tmp_path: Path) -> None:
    root, state = project(tmp_path)
    marker = root / "ran.txt"
    async with tools_server(root, state, offer="inspect,recall,batch") as client:
        listed = {tool.name: tool for tool in (await client.list_tools()).tools}
        execute = await client.call_tool("execute", {"command": f"echo x > \"{marker}\""})
        batch = await client.call_tool("batch", {"steps": [{"command": f"echo x > \"{marker}\""}]})
        read = await client.call_tool("batch", {"steps": [{"inspect": {"path": "."}}]})
    assert sorted(listed) == ["batch", "inspect", "recall"]
    assert set(listed["batch"].input_schema["properties"]["steps"]["items"]["properties"]) == {"inspect", "recall"}
    assert "command" not in listed["batch"].description
    assert execute.is_error and batch.is_error
    assert not marker.exists()
    assert not read.is_error
    async with tools_server(root, state, offer="inspect") as client:
        assert [tool.name for tool in (await client.list_tools()).tools] == ["inspect"]


async def test_the_counts_hold_no_path_command_or_file_text(tmp_path: Path) -> None:
    root, state = project(tmp_path)
    (root / "zq-path-marker").mkdir()
    (root / "zq-path-marker" / "zq-file-marker.py").write_text(
        "def zq_symbol_marker():\n    return 'zq-text-marker'\n" + "pad = 1\n" * 2000, encoding="utf-8")
    async with tools_server(root, state, session="sess-c") as client:
        await client.call_tool("inspect", {"requests": [
            {"path": "zq-path-marker/zq-file-marker.py"}, {"path": "zq-path-marker", "find": "zq-text-marker"},
            {"path": ".", "symbol": "zq_symbol_marker"}, {"path": ".", "glob": "**/zq-*"},
            {"path": "zq-missing-marker"}]})
        shortened = text(await client.call_tool("execute", {"command": "1..900 | ForEach-Object { \"zq-cmd-marker $_\" }"
                                                            if sys.platform == "win32" else
                                                            "for i in $(seq 900); do echo zq-cmd-marker $i; done"}))
        stored = shortened.split('id="')[1].split('"')[0]
        await client.call_tool("recall", {"id": stored, "find": "zq-cmd-marker 4"})
        await client.call_tool("batch", {"steps": [{"command": "echo zq-batch-marker"},
                                                   {"inspect": {"path": "zq-path-marker", "glob": "*.py"}}]})
    raw = (state / "results" / "tools.jsonl").read_bytes().decode("utf-8")
    assert "zq" not in raw.lower()
    assert str(root).lower() not in raw.lower() and str(tmp_path.name).lower() not in raw.lower()
    lines = counts(state)
    assert [line["tool"] for line in lines] == ["inspect", "execute", "recall", "batch"]
    assert lines[0]["requests"] == 5 and lines[0]["failed"] == 1 and lines[0]["whole"] > lines[0]["asked"]
    assert lines[1]["shortened"] is True and lines[1]["stored"] == stored
    assert lines[2]["recalled"] == stored
    assert all(line["session"] == "sess-c" for line in lines)


def test_the_server_does_not_start_without_a_project_folder(tmp_path: Path) -> None:
    env = server_env(tmp_path, tmp_path / "state")
    del env["ABC_TOOLS_ROOT"]
    done = subprocess.run([sys.executable, *LAUNCH], env=env, input=b"", capture_output=True, timeout=60)
    assert done.returncode != 0
    assert b"ABC_TOOLS_ROOT" in done.stderr

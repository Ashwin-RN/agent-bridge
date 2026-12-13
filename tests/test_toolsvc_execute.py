"""`execute` through the real `abc-tools` server: long output shortened and kept for `recall`, a failure whole up to
its larger cap, and the whole process tree stopped at the time limit or on a cancel."""

from __future__ import annotations

import re
import sys
import time
from pathlib import Path

import anyio
import pytest
from toolsvc_client import project, text, tools_server

from agent_bridge.process_control import is_pid_alive

WINDOWS = sys.platform == "win32"


def _numbered(count: int) -> str:
    """A command that prints `line 1` to `line <count>`, in the platform's default shell."""
    return (f"1..{count} | ForEach-Object {{ \"line $_\" }}" if WINDOWS
            else f"for i in $(seq 1 {count}); do echo \"line $i\"; done")


def _python(script: Path, *args: str) -> str:
    quoted = " ".join(f'"{a}"' for a in (sys.executable, str(script), *args))
    return f"& {quoted}" if WINDOWS else quoted


async def test_long_output_is_shortened_and_recall_gives_back_exactly_the_lines_left_out(tmp_path: Path) -> None:
    root, state = project(tmp_path)
    async with tools_server(root, state, session="sess-7") as client:
        short = text(await client.call_tool("execute", {"command": _numbered(1000)}))
        note = re.search(r'recall \(id="([^"]+)", start=(\d+), end=(\d+); 1000 lines in all\)', short)
        assert note is not None, short
        stored, first, last = note.group(1), int(note.group(2)), int(note.group(3))
        back = text(await client.call_tool("recall", {"id": stored, "start": first, "end": last}))
    assert len(short) < 3000
    assert short.startswith("exit 0, ")
    shown = [int(m) for m in re.findall(r"^line (\d+)$", short, re.M)]
    recalled = [int(m) for m in re.findall(r"^\d+: line (\d+)$", back, re.M)]
    assert sorted(shown + recalled) == list(range(1, 1001))
    assert recalled == list(range(first, last + 1))
    kept = state / "results" / "sess-7" / f"{stored}.txt"
    assert kept.read_text(encoding="utf-8").split() == " ".join(f"line {n}" for n in range(1, 1001)).split()


async def test_a_very_long_line_left_out_comes_back_whole(tmp_path: Path) -> None:
    root, state = project(tmp_path)
    script = root / "wide.py"
    script.write_text("for n in range(1, 21):\n    print(f'short {n}')\nprint('w' * 9999 + 'END')\n"
                      "for n in range(21, 321):\n    print(f'short {n}')\n", encoding="utf-8")
    async with tools_server(root, state) as client:
        short = text(await client.call_tool("execute", {"command": _python(script)}))
        note = re.search(r'recall \(id="([^"]+)", start=(\d+), end=(\d+);', short)
        assert note is not None, short
        back = text(await client.call_tool("recall", {"id": note.group(1), "start": 21, "end": 21}))
    assert "END" not in short
    assert int(note.group(2)) <= 21 <= int(note.group(3))
    assert back.splitlines()[1] == "21: " + "w" * 9999 + "END"


async def test_with_no_session_long_output_is_shortened_and_not_kept(tmp_path: Path) -> None:
    root, state = project(tmp_path)
    async with tools_server(root, state, session=None) as client:
        short = text(await client.call_tool("execute", {"command": _numbered(1000)}))
        listing = await client.call_tool("recall", {})
    assert "not kept" in short
    assert listing.is_error and "no session id" in text(listing)
    assert not (state / "results").exists() or not any(p.suffix == ".txt" for p in (state / "results").rglob("*"))


async def test_a_failure_comes_through_whole_up_to_its_larger_cap(tmp_path: Path) -> None:
    root, state = project(tmp_path)
    script = root / "fail.py"
    script.write_text("import sys\nfor n in range(1, 601):\n    print(f'error line {n}')\nsys.exit(3)\n",
                      encoding="utf-8")
    async with tools_server(root, state) as client:
        out = text(await client.call_tool("execute", {"command": _python(script)}))
    assert out.startswith("exit 3, ")
    assert re.findall(r"^error line (\d+)$", out, re.M) == [str(n) for n in range(1, 601)]
    assert "left out" not in out


CHILD = """
import os, subprocess, sys, time
grandchild = "import os, pathlib, sys, time; pathlib.Path(sys.argv[1]).write_text(str(os.getpid())); time.sleep(120)"
subprocess.Popen([sys.executable, "-c", grandchild, sys.argv[1]])
print("child-is-up", flush=True)
time.sleep(120)
"""


async def _wait_for_pid(pid_file: Path) -> int:
    for _ in range(200):
        if pid_file.exists() and pid_file.read_text(encoding="utf-8").strip():
            return int(pid_file.read_text(encoding="utf-8"))
        await anyio.sleep(0.05)
    raise AssertionError("the grandchild never started")


async def _gone(pid: int) -> bool:
    for _ in range(100):
        if not is_pid_alive(pid):
            return True
        await anyio.sleep(0.05)
    return False


async def test_the_time_limit_stops_the_command_and_every_process_it_started(tmp_path: Path) -> None:
    root, state = project(tmp_path)
    (root / "child.py").write_text(CHILD, encoding="utf-8")
    pid_file = tmp_path / "grandchild.pid"
    async with tools_server(root, state) as client:
        began = time.monotonic()
        out = text(await client.call_tool("execute", {"command": _python(root / "child.py", str(pid_file)),
                                                      "timeout": 4}))
        took = time.monotonic() - began
        pid = await _wait_for_pid(pid_file)
        # Checked while the server still runs: its exit would end the processes in any case.
        assert await _gone(pid), f"grandchild {pid} outlived the time limit"
    assert out.startswith("timed out after 4s: the command and every process it started were stopped")
    assert "child-is-up" in out  # what it printed before the limit is kept
    assert took < 30


async def test_a_cancelled_call_stops_the_command_and_every_process_it_started(tmp_path: Path) -> None:
    root, state = project(tmp_path)
    (root / "child.py").write_text(CHILD, encoding="utf-8")
    pid_file = tmp_path / "grandchild.pid"
    async with tools_server(root, state) as client:
        async with anyio.create_task_group() as group:
            async def call() -> None:
                await client.call_tool("execute", {"command": _python(root / "child.py", str(pid_file)),
                                                   "timeout": 300})

            group.start_soon(call)
            pid = await _wait_for_pid(pid_file)
            group.cancel_scope.cancel()
        assert await _gone(pid), f"grandchild {pid} outlived the cancel"
        # The server is still there after the cancel.
        assert text(await client.call_tool("execute", {"command": "echo after"})).endswith("after")


@pytest.mark.skipif(not WINDOWS, reason="bash is the default elsewhere")
async def test_bash_runs_when_asked_with_its_own_quoting(tmp_path: Path) -> None:
    root, state = project(tmp_path)
    (root / "here.txt").write_text("x", encoding="utf-8")
    async with tools_server(root, state) as client:
        result = await client.call_tool("execute", {"command": "echo \"a  b\" 'c \"d\"'; ls; exit 4",
                                                    "shell": "bash"})
    out = text(result)
    if "Git's bash was not found" in out:
        pytest.skip("no Git bash on this machine")
    assert out.splitlines()[0].startswith("exit 4, ")
    assert out.splitlines()[1:] == ['a  b c "d"', "here.txt"]

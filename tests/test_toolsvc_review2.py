"""The defects a second review of `abc-tools` found, each reproduced first, through the real server where it can be."""

from __future__ import annotations

import sys
import time
from collections import Counter
from pathlib import Path

import anyio
import pytest
from test_toolsvc_review import MEASURE, _reading
from toolsvc_client import project, text, tools_server

WINDOWS = sys.platform == "win32"


# --- 1. a state folder inside the project ------------------------------------------------------------------

async def test_a_state_folder_inside_the_project_is_never_shown_by_inspect(tmp_path: Path) -> None:
    root, _ = project(tmp_path)
    state = root / ".abc-state"
    other = state / "results" / "other-session"
    other.mkdir(parents=True)
    (other / "call_9.txt").write_text("another-session-output\n", encoding="utf-8")
    (root / "a.txt").write_text("plain-text\n", encoding="utf-8")
    async with tools_server(root, state) as client:
        out = text(await client.call_tool("inspect", {"requests": [
            {"path": ".abc-state/results/other-session/call_9.txt"},
            {"path": str(other / "call_9.txt")},
            {"path": ".abc-state/results"},
            {"path": ".", "find": "output"},
            {"path": ".", "glob": "**/*.txt"},
            {"path": "."},
            {"path": "a.txt"}]}))
    assert "another-session-output" not in out
    assert "call_9" not in out.replace(".abc-state/results/other-session/call_9.txt", "").replace(
        str(other / "call_9.txt"), "")
    assert ".abc-state" not in out.split("## 6.")[1].split("## 7.")[0]  # not even its name in the listing
    assert out.count("abc's own state folder") == 3
    assert "1: plain-text" in out


# --- 2. a search of very long matching lines --------------------------------------------------------------

@pytest.mark.skipif(not WINDOWS, reason="the peak is read with a Windows call")
async def test_a_search_of_many_long_matching_lines_stays_small_in_memory(tmp_path: Path) -> None:
    root, state = project(tmp_path)
    stored = state / "results" / "sess-1"
    stored.mkdir(parents=True)
    line = b"z" * (1024 * 1024 - 1) + b"\n"
    with (stored / "call_1.txt").open("wb") as fh:
        for _ in range(400):
            fh.write(line)
    (root / "long.txt").write_bytes(b"q" * 3000 + b"\n" * 1 + (b"q" * 3000 + b"\n") * 5000)
    peak_file = tmp_path / "peak.txt"
    async with tools_server(root, state, args=["-I", "-c", MEASURE, str(peak_file)]) as client:
        base = await _reading(peak_file)
        assert base > 10 * 1024 * 1024
        recalled = text(await client.call_tool("recall", {"id": "call_1", "find": "z", "limit": 400,
                                                          "context": 0}))
        found = text(await client.call_tool("inspect", {"requests": [{"path": "long.txt", "find": "q",
                                                                      "limit": 1000, "context": 0}]}))
        peak = await _reading(peak_file)
    assert "400 matching lines" in recalled and len(recalled) < 40_000
    assert "5001 matching lines" in found and len(found) < 40_000
    assert peak - base < 250 * 1024 * 1024, f"the server grew by {(peak - base) // 2**20} MiB"


# --- 3. the search worker ------------------------------------------------------------------------------

async def test_a_pattern_over_the_length_cap_is_refused_plainly(tmp_path: Path) -> None:
    root, state = project(tmp_path)
    (root / "a.txt").write_text("alpha\n", encoding="utf-8")
    pattern = "|".join(["alpha"] * 400)  # about 2,400 characters
    async with tools_server(root, state) as client:
        out = text(await client.call_tool("inspect", {"requests": [
            {"path": "a.txt", "find": pattern, "regex": True}, {"path": "a.txt", "find": "alp+ha", "regex": True}]}))
    assert "## 1. a.txt: a regular expression is at most 1,000 characters" in out
    assert "1: alpha" in out.split("## 2.")[1]


def test_a_worker_that_does_not_read_cannot_block_a_search() -> None:
    from agent_bridge.toolsvc.searcher import Searcher, TooLong

    searcher = Searcher(4000, program="import time\ntime.sleep(60)\n")
    started = time.monotonic()
    try:
        with pytest.raises(TooLong):
            searcher.search("a", "a" * (16 * 1024 * 1024), 1, 1, time.monotonic() + 2)
    finally:
        searcher.stop()
    assert time.monotonic() - started < 10


def test_a_worker_that_cannot_start_says_search_is_unavailable(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from agent_bridge.toolsvc import text as tx
    from agent_bridge.toolsvc.gate import Gate
    from agent_bridge.toolsvc.looks import inspect_one
    from agent_bridge.toolsvc.searcher import Searcher

    (tmp_path / "a.txt").write_text("alpha\n", encoding="utf-8")
    searcher = Searcher(4000, python=str(tmp_path / "no-such-python.exe"))
    look = SimpleNamespace(path="a.txt", find="al+", regex=True, symbol=None, glob=None, start=None, end=None, col=None,
                           limit=None, context=None)
    section = inspect_one(Gate(tmp_path), look, tx.Budget(30000), "1.", searcher)
    assert section.failed
    assert section.text == "## 1. a.txt: search is unavailable (the search worker could not be started)"


AUDIT_ENV = """
import runpy, sys
log = open(sys.argv[1], "a", encoding="utf-8")
def hook(event, args):
    if event == "subprocess.Popen" and "abc-tools search worker" in str(args[1]):
        env = args[3]
        log.write("inherited\\n" if env is None else " ".join(sorted(env)) + "\\n"); log.flush()
sys.addaudithook(hook)
sys.argv = ["agent_bridge.toolsvc"]
runpy.run_module("agent_bridge.toolsvc", run_name="__main__", alter_sys=True)
"""


async def test_the_worker_gets_only_what_python_needs_from_the_environment(tmp_path: Path) -> None:
    root, state = project(tmp_path)
    (root / "a.txt").write_text("alpha\n", encoding="utf-8")
    log = tmp_path / "env.log"
    async with tools_server(root, state, args=["-I", "-c", AUDIT_ENV, str(log)],
                            extra={"ZZ_PRIVATE_TOKEN": "zz-secret"}) as client:
        out = text(await client.call_tool("inspect", {"requests": [{"path": "a.txt", "find": "al+", "regex": True}]}))
    assert "1: alpha" in out
    seen = log.read_text(encoding="utf-8").split()
    assert seen and "inherited" not in seen
    assert "ZZ_PRIVATE_TOKEN" not in seen and "PATH" not in [k.upper() for k in seen]


async def test_a_slow_search_does_not_hold_up_another(tmp_path: Path) -> None:
    root, state = project(tmp_path)
    (root / "slow.txt").write_text("a" * 32 + "!\n", encoding="utf-8")
    (root / "fast.txt").write_text("needle\n", encoding="utf-8")
    took: dict[str, float] = {}
    outs: dict[str, str] = {}
    async with tools_server(root, state) as client:
        async def look(name: str, path: str, find: str, delay: float) -> None:
            await anyio.sleep(delay)
            started = time.monotonic()
            outs[name] = text(await client.call_tool("inspect", {"requests": [
                {"path": path, "find": find, "regex": True}]}))
            took[name] = time.monotonic() - started

        async with anyio.create_task_group() as tg:
            tg.start_soon(look, "slow", "slow.txt", "^(a+)+$", 0)
            tg.start_soon(look, "fast", "fast.txt", "ne+dle", 0.5)
    assert "took too long" in outs["slow"]
    assert "1: needle" in outs["fast"]
    assert took["fast"] < 3, f"the second search waited {took['fast']:.1f}s behind the first"


# --- 4 and 5. PowerShell: nothing loaded first, and the exit code -------------------------------------------

@pytest.mark.skipif(not WINDOWS, reason="PowerShell is the default shell on Windows only")
async def test_powershell_loads_nothing_before_the_script_and_reports_named_blocks(tmp_path: Path) -> None:
    root, state = project(tmp_path)
    async with tools_server(root, state) as client:
        async def run(command: str) -> str:
            return text(await client.call_tool("execute", {"command": command, "shell": "powershell"}))

        own = await run("$global:m = @(Get-Module Microsoft.PowerShell.Archive).Count\n"
                        "function Expand-Archive { \"loaded=$global:m\" }\nExpand-Archive")
        end_block = await run("end { Write-Error failed }")
        process_block = await run("process { Write-Error failed }")
        named = await run("$abcNative = $true; $abcOk = $true; Write-Error failed")
        native_end = await run("end { cmd.exe /d /c exit 6 }")
        fine_end = await run("end { cmd.exe /d /c exit 6; 'fine' }")
    assert own.startswith("exit 0, ") and own.endswith("loaded=0")
    assert end_block.startswith("exit 1, ")
    assert process_block.startswith("exit 1, ")
    assert named.startswith("exit 1, ")
    assert native_end.startswith("exit 6, ")
    assert fine_end.startswith("exit 0, ") and fine_end.endswith("fine")


# --- 6. the root in other forms -----------------------------------------------------------------------------

@pytest.mark.skipif(not WINDOWS, reason="extended paths and junctions are Windows'")
async def test_a_root_given_in_extended_form_or_through_a_junction_works(tmp_path: Path) -> None:
    import _winapi

    root, state = project(tmp_path)
    (root / "a.txt").write_text("alpha\n", encoding="utf-8")
    (tmp_path / "outside.txt").write_text("outside-text\n", encoding="utf-8")
    door = tmp_path / "door"
    _winapi.CreateJunction(str(root), str(door))
    outs = []
    for given in ("\\\\?\\" + str(root), str(door)):
        async with tools_server(root, state, extra={"ABC_TOOLS_ROOT": given}) as client:
            outs.append(text(await client.call_tool("inspect", {"requests": [
                {"path": "a.txt"}, {"path": "../outside.txt"}, {"path": ".", "find": "alpha"}]})))
    for out in outs:
        assert "1: alpha" in out
        assert "outside-text" not in out and "leads outside the project folder" in out
        assert "1 matching lines" in out


# --- 7. a regex finds no line after the last newline --------------------------------------------------------

async def test_a_regex_finds_no_line_after_the_final_newline(tmp_path: Path) -> None:
    root, state = project(tmp_path)
    (root / "a.txt").write_text("x\n", encoding="utf-8")
    (root / "b.txt").write_text("x\n\n", encoding="utf-8")
    async with tools_server(root, state) as client:
        out = text(await client.call_tool("inspect", {"requests": [
            {"path": "a.txt", "find": "^$", "regex": True}, {"path": "b.txt", "find": "^$", "regex": True}]}))
    assert "## 1. find in a.txt: 0 matching lines" in out
    assert "## 2. find in b.txt: 1 matching lines" in out and "2: " in out


# --- 8. what a secrets refusal says -----------------------------------------------------------------------

async def test_a_secrets_refusal_says_the_clis_own_file_tool_can_open_it(tmp_path: Path) -> None:
    root, state = project(tmp_path)
    for name in ("credentials.py", "secrets.py", "signing.key.ts"):
        (root / name).write_text("def f():\n    return 1\n", encoding="utf-8")
    async with tools_server(root, state) as client:
        out = text(await client.call_tool("inspect", {"requests": [
            {"path": name} for name in ("credentials.py", "secrets.py", "signing.key.ts")]}))
    assert "return 1" not in out
    rows = [row for row in out.splitlines() if row.startswith("## ")]
    assert len(rows) == 3
    for row in rows:
        assert "abc's look-only tools never open files with such names" in row
        assert "your CLI's own file tool can" in row
    assert Counter(row.split(": ", 1)[1] for row in rows).most_common(1)[0][1] == 3

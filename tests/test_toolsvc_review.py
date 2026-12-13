"""The defects a review of `abc-tools` found, each reproduced through the real server over stdio."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import anyio
import pytest
from toolsvc_client import counts, project, text, tools_server

WINDOWS = sys.platform == "win32"


def _python(script: Path, *args: str) -> str:
    quoted = " ".join(f'"{a}"' for a in (sys.executable, str(script), *args))
    return f"& {quoted}" if WINDOWS else quoted


# --- 1. a results folder or stored file that is a link -------------------------------------------------

@pytest.mark.skipif(not WINDOWS, reason="a junction is Windows'")
async def test_recall_refuses_a_session_folder_that_is_a_junction_to_another_session(tmp_path: Path) -> None:
    import _winapi

    root, state = project(tmp_path)
    other = state / "results" / "other-session"
    other.mkdir(parents=True)
    (other / "call_9.txt").write_text("another-session-output\n", encoding="utf-8")
    _winapi.CreateJunction(str(other), str(state / "results" / "sess-1"))
    async with tools_server(root, state, session="sess-1") as client:
        listing = await client.call_tool("recall", {})
        by_id = await client.call_tool("recall", {"id": "call_9"})
    assert "call_9" not in text(listing)
    assert by_id.is_error and "another-session-output" not in text(by_id)


async def test_recall_refuses_a_stored_file_that_is_a_link(tmp_path: Path) -> None:
    root, state = project(tmp_path)
    (tmp_path / "outside.txt").write_text("outside-text\n", encoding="utf-8")
    mine = state / "results" / "sess-1"
    mine.mkdir(parents=True)
    try:
        (mine / "call_1.txt").symlink_to(tmp_path / "outside.txt")
    except OSError as exc:
        pytest.skip(f"cannot make a symlink here: {exc}")
    async with tools_server(root, state, session="sess-1") as client:
        result = await client.call_tool("recall", {"id": "call_1"})
    assert result.is_error and "outside-text" not in text(result)


# --- 2. containment compares exactly ---------------------------------------------------------------------

@pytest.mark.skipif(not WINDOWS, reason="case-sensitive folders are made with fsutil here")
async def test_a_sibling_folder_differing_only_in_case_is_outside(tmp_path: Path) -> None:
    parent = tmp_path / "cs"
    parent.mkdir()
    made = subprocess.run(["fsutil.exe", "file", "setCaseSensitiveInfo", str(parent), "enable"], capture_output=True)
    if made.returncode != 0:
        pytest.skip("this machine cannot make a case-sensitive folder")
    root, sibling = parent / "Repo", parent / "repo"
    root.mkdir()
    sibling.mkdir()
    (sibling / "notes.txt").write_text("sibling-text\n", encoding="utf-8")
    async with tools_server(root, tmp_path / "state") as client:
        result = await client.call_tool("inspect", {"requests": [{"path": "../repo/notes.txt"},
                                                                 {"path": str(sibling / "notes.txt")}]})
    assert "sibling-text" not in text(result)
    assert text(result).count("leads outside the project folder") == 2


# --- 3. more secrets names ---------------------------------------------------------------------------------

MORE_SECRETS = {".envrc": "export TOKEN=s-1", ".gitconfig": "[credential] s-2", "infra/terraform.tfvars": "key = s-3",
                "keys/private.key.bak": "s-4", "certs/site.pem.old": "s-5", "infra/x.tfstate.backup": "s-6",
                "infra/vars.tfvars.json": "s-7", ".docker/config.json": "s-8", "vault.KDBX": "s-9",
                "Cert.P12": "s-10", ".pypirc": "s-11", ".htpasswd": "s-12", "app.keystore": "s-13"}


async def test_more_secrets_files_are_refused_and_skipped(tmp_path: Path) -> None:
    root, state = project(tmp_path)
    for rel, content in MORE_SECRETS.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(f"secret-marker {content}\n", encoding="utf-8")
    async with tools_server(root, state) as client:
        direct = await client.call_tool("inspect", {"requests": [{"path": rel} for rel in MORE_SECRETS]})
        walked = await client.call_tool("inspect", {"requests": [{"path": ".", "find": "secret-marker"},
                                                                 {"path": ".", "glob": "**/*"}]})
    assert text(direct).count("files that usually hold secrets are not shown") == len(MORE_SECRETS)
    assert "secret-marker" not in text(direct) + text(walked)


# --- 4. a regex that would never finish ----------------------------------------------------------------------

async def test_a_runaway_regex_is_stopped_and_the_server_answers_the_next_call(tmp_path: Path) -> None:
    root, state = project(tmp_path)
    (root / "evil.txt").write_text("a" * 32 + "!\nplain line\n", encoding="utf-8")
    stored = state / "results" / "sess-1"
    stored.mkdir(parents=True)
    (stored / "call_1.txt").write_text("a" * 32 + "!\n", encoding="utf-8")
    async with tools_server(root, state) as client:
        with anyio.fail_after(40):
            first = text(await client.call_tool("inspect", {"requests": [
                {"path": "evil.txt", "find": "^(a+)+$", "regex": True}, {"path": "evil.txt", "find": "plain"}]}))
            again = await client.call_tool("recall", {"id": "call_1", "find": "^(a+)+$", "regex": True})
        with anyio.fail_after(5):
            after = text(await client.call_tool("inspect", {"requests": [{"path": "evil.txt", "find": "plain",
                                                                          "regex": True}]}))
    assert "search took too long" in first
    assert "2: plain line" in first  # the other look in the same call still answers
    assert "search took too long" in text(again)
    assert "2: plain line" in after


# --- 5. nested definitions of one name ---------------------------------------------------------------------

async def test_nested_same_named_classes_do_not_multiply_the_work(tmp_path: Path) -> None:
    root, state = project(tmp_path)
    (root / "deep.py").write_text("".join("    " * i + "class X:\n" for i in range(30)) + "    " * 30 + "pass\n",
                                  encoding="utf-8")
    async with tools_server(root, state) as client:
        with anyio.fail_after(20):
            out = text(await client.call_tool("inspect", {"requests": [
                {"path": "deep.py", "symbol": ".".join(["X"] * 15)}]}))
    assert "symbol X.X.X" in out
    found = int(out.split(": ", 1)[1].split(" found")[0])
    assert 1 <= found <= 16  # each definition at most once: X nested 15 deep is X at depths 15 to 30


# --- 6. bounded reads ------------------------------------------------------------------------------------------

MEASURE = """
import ctypes, runpy, sys, threading, time
from ctypes import wintypes
class Counters(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD), ("peak", ctypes.c_size_t)] + [
        (f"f{i}", ctypes.c_size_t) for i in range(7)]
def watch(out):
    get = ctypes.windll.kernel32.K32GetProcessMemoryInfo
    get.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
    get.restype = wintypes.BOOL
    current = ctypes.windll.kernel32.GetCurrentProcess
    current.restype = wintypes.HANDLE
    me = current()
    while True:
        c = Counters(); c.cb = ctypes.sizeof(c)
        get(me, ctypes.byref(c), c.cb)
        open(out, "w").write(str(c.peak))
        time.sleep(0.1)
threading.Thread(target=watch, args=(sys.argv[1],), daemon=True).start()
sys.argv = ["agent_bridge.toolsvc"]
runpy.run_module("agent_bridge.toolsvc", run_name="__main__", alter_sys=True)
"""


async def _reading(peak_file: Path) -> int:
    """The measuring thread's latest figure: waited for, since the file is empty while it is being written."""
    for _ in range(100):
        await anyio.sleep(0.1)
        try:
            return int(peak_file.read_text())
        except (OSError, ValueError):
            continue
    raise AssertionError("the server wrote no memory reading")


@pytest.mark.skipif(not WINDOWS, reason="the peak is read with a Windows call")
async def test_reads_and_searches_of_huge_files_stay_small_in_memory(tmp_path: Path) -> None:
    root, state = project(tmp_path)
    (root / "newlines.txt").write_bytes(b"\n" * (30 * 1024 * 1024))
    stored = state / "results" / "sess-1"
    stored.mkdir(parents=True)
    with (stored / "call_1.txt").open("wb") as fh:
        for _ in range(40):
            fh.write(b"y\n" * (512 * 1024))
    peak_file = tmp_path / "peak.txt"
    async with tools_server(root, state, args=["-I", "-c", MEASURE, str(peak_file)]) as client:
        base = await _reading(peak_file)
        assert base > 10 * 1024 * 1024  # the reading works: a Python server is bigger than this
        found = text(await client.call_tool("inspect", {"requests": [{"path": "newlines.txt", "find": "",
                                                                      "limit": 1}]}))
        sliced = text(await client.call_tool("recall", {"id": "call_1", "start": 5, "end": 7}))
        await anyio.sleep(0.3)
        peak = await _reading(peak_file)
    assert "1: " in found and "more matching lines left out" in found
    assert sliced.splitlines()[1:4] == ["5: y", "6: y", "7: y"]
    assert peak - base < 250 * 1024 * 1024, f"the server grew by {(peak - base) // 2**20} MiB"


# --- 7. the offer switch and batch steps ------------------------------------------------------------------

async def test_a_batch_step_of_a_tool_not_offered_is_refused(tmp_path: Path) -> None:
    root, state = project(tmp_path)
    (root / "a.txt").write_text("alpha-text\n", encoding="utf-8")
    stored = state / "results" / "sess-1"
    stored.mkdir(parents=True)
    (stored / "call_1.txt").write_text("stored-text\n", encoding="utf-8")
    async with tools_server(root, state, offer="batch") as client:
        listed = {tool.name: tool for tool in (await client.list_tools()).tools}
        recall_step = await client.call_tool("batch", {"steps": [{"recall": {"id": "call_1"}}]})
        inspect_step = await client.call_tool("batch", {"steps": [{"inspect": {"path": "a.txt"}}]})
    assert list(listed) == ["batch"]
    assert listed["batch"].input_schema["properties"]["steps"]["items"]["properties"] == {}
    for result in (recall_step, inspect_step):
        assert result.is_error
        assert "stored-text" not in text(result) and "alpha-text" not in text(result)
    async with tools_server(root, state, offer="recall,batch") as client:
        inspect_step = await client.call_tool("batch", {"steps": [{"inspect": {"path": "a.txt"}}]})
        recall_step = await client.call_tool("batch", {"steps": [{"recall": {"id": "call_1"}}]})
    assert inspect_step.is_error and "alpha-text" not in text(inspect_step)
    assert "1: stored-text" in text(recall_step)


# --- 8. PowerShell: the exit code, `using`, and the command as written -------------------------------------

@pytest.mark.skipif(not WINDOWS, reason="PowerShell is the default shell on Windows only")
async def test_powershell_reports_the_scripts_own_result_and_runs_the_command_as_written(tmp_path: Path) -> None:
    root, state = project(tmp_path)
    (root / "one.txt").write_text("x", encoding="utf-8")
    async with tools_server(root, state) as client:
        async def run(command: str) -> str:
            return text(await client.call_tool("execute", {"command": command, "shell": "powershell"}))

        stale = await run("cmd.exe /d /c exit 7; Write-Error failed")
        native = await run("cmd.exe /d /c exit 7")
        recovered = await run("cmd.exe /d /c exit 7; Write-Output fine")
        using = await run("using namespace System.Text\n[StringBuilder]::new('built-ok').ToString()")
        literal = await run("$v = 'dollar'\n@'\n\"quoted\" `tick $v\n'@\n\"$v\"")
        table = await run("Get-ChildItem -Name | Select-Object -First 1; exit 4")
    assert stale.startswith("exit 1, ")
    assert native.startswith("exit 7, ")
    assert recovered.startswith("exit 0, ") and recovered.endswith("fine")
    assert using.startswith("exit 0, ") and using.endswith("built-ok")
    assert literal.splitlines()[1:] == ['"quoted" `tick $v', "dollar"]
    assert table.startswith("exit 4, ") and "one.txt" in table


# --- 9. a character split between two reads -----------------------------------------------------------------

async def test_a_character_split_between_reads_is_kept_whole(tmp_path: Path) -> None:
    root, state = project(tmp_path)
    script = root / "split.py"
    script.write_text("import sys\nsys.stdout.buffer.write(b'a' * 4194303 + 'é'.encode() + b'\\nend\\n')\n",
                      encoding="utf-8")
    async with tools_server(root, state) as client:
        out = text(await client.call_tool("execute", {"command": _python(script)}))
    stored = out.split('id="')[1].split('"')[0]
    kept = (state / "results" / "sess-1" / f"{stored}.txt").read_text(encoding="utf-8")
    assert "\ufffd" not in kept and "\ufffd" not in out
    assert kept.endswith("aé\nend\n")


# --- 10. counts never carry a free file name -------------------------------------------------------------

async def test_counts_never_carry_a_stored_file_name_the_server_did_not_make(tmp_path: Path) -> None:
    root, state = project(tmp_path)
    stored = state / "results" / "sess-1"
    stored.mkdir(parents=True)
    (stored / "my-private-notes.txt").write_text("text\n", encoding="utf-8")
    async with tools_server(root, state) as client:
        await client.call_tool("recall", {"id": "my-private-notes"})
    raw = (state / "results" / "tools.jsonl").read_text(encoding="utf-8")
    assert "private" not in raw
    assert counts(state)[0]["recalled"] == "other"


async def test_a_file_over_the_read_cap_is_refused_not_read(tmp_path: Path) -> None:
    from agent_bridge.toolsvc.gate import MAX_FILE_BYTES

    root, state = project(tmp_path)
    with (root / "big.txt").open("wb") as fh:
        fh.write(b"line\n" * (MAX_FILE_BYTES // 5 + 1))  # one line past the cap
    async with tools_server(root, state) as client:
        result = await client.call_tool("inspect", {"requests": [{"path": "big.txt", "start": 1, "end": 2}]})
    out = text(result)
    assert "1: line" not in out
    assert f"more than the {MAX_FILE_BYTES:,} bytes read here" in out

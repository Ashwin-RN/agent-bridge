"""The third review of `abc-tools`: the user's deny rules, the session pointer, long lines, PowerShell's own
`$LASTEXITCODE`, and a counts file that cannot be written. Each reproduced first, through the real server."""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

import pytest
from toolsvc_client import counts, project, text, tools_server

WINDOWS = sys.platform == "win32"


def _deny(state: Path, rules: object) -> Path:
    state.mkdir(parents=True, exist_ok=True)
    path = state / "deny.json"
    path.write_text(rules if isinstance(rules, str) else json.dumps(rules), encoding="utf-8")
    return path


# --- A. the user's own deny rules ---------------------------------------------------------------------------

async def test_the_deny_list_refuses_what_the_users_rules_deny(tmp_path: Path) -> None:
    root, state = project(tmp_path)
    (root / "private").mkdir()
    (root / "private" / "payroll.csv").write_text("salary-figure\n", encoding="utf-8")
    (root / "private" / "helper.py").write_text("def hidden_fn():\n    return 'salary-figure'\n", encoding="utf-8")
    (root / "notes").mkdir()
    (root / "notes" / "a.txt").write_text("denied-by-question-mark\n", encoding="utf-8")
    (root / "notes" / "ab.txt").write_text("allowed-note\n", encoding="utf-8")
    (root / "deep" / "x" / "y").mkdir(parents=True)
    (root / "deep" / "x" / "y" / "keys-list.txt").write_text("deep-denied\n", encoding="utf-8")
    base = root.as_posix()
    shown = base.upper() if WINDOWS else base  # compared case-insensitively on Windows
    deny = _deny(state, [f"{shown}/private", f"{base}/notes/?.txt", f"{base}/deep/**/keys*"])
    async with tools_server(root, state, extra={"ABC_TOOLS_DENY_FILE": str(deny)}) as client:
        out = text(await client.call_tool("inspect", {"requests": [
            {"path": "private/payroll.csv"},
            {"path": "private"},
            {"path": "notes/a.txt"},
            {"path": "deep/x/y/keys-list.txt"},
            {"path": ".", "find": "-"},
            {"path": ".", "glob": "**/*"},
            {"path": "."},
            {"path": ".", "symbol": "hidden_fn"},
            {"path": "notes/ab.txt"}]}))
    sections = {int(m.group(1)): body for m in re.finditer(r"## (\d+)\.(.*?)(?=\n## \d+\.|\Z)", out, re.S)
                for body in [m.group(2)]}
    for n in (1, 2, 3, 4):
        assert "the user's own permission rules deny reading this path" in sections[n], sections[n]
    for word in ("salary-figure", "denied-by-question-mark", "deep-denied", "payroll", "keys-list", "hidden_fn()"):
        assert word not in out.replace("private/payroll.csv:", "").replace("deep/x/y/keys-list.txt:", "")
    assert "allowed-note" in sections[5] and "allowed-note" in sections[9]
    assert "ab.txt" in sections[6] and "a.txt  " not in sections[6]
    assert "private" not in sections[7]
    assert "no definition of hidden_fn found" in sections[8]
    assert "denied by the user's own permission rules" in sections[5] + sections[6]


@pytest.mark.parametrize("bad", ["not json", json.dumps({"rules": []}), json.dumps(["C:/x", 3]), None,
                                 json.dumps(["relative/path"])])
async def test_a_deny_list_that_cannot_be_read_refuses_everything(tmp_path: Path, bad: str | None) -> None:
    root, state = project(tmp_path)
    (root / "a.txt").write_text("plain-text\n", encoding="utf-8")
    deny = state / "deny.json"
    state.mkdir(parents=True)
    if bad is not None:
        deny.write_text(bad, encoding="utf-8")
    async with tools_server(root, state, extra={"ABC_TOOLS_DENY_FILE": str(deny)}) as client:
        result = await client.call_tool("inspect", {"requests": [{"path": "a.txt"}]})
    assert "plain-text" not in text(result)
    assert result.is_error
    assert text(result).startswith("inspect: the user's permission rules could not be read")


async def test_the_deny_list_is_read_at_each_call_and_must_lie_in_the_state_folder(tmp_path: Path) -> None:
    root, state = project(tmp_path)
    (root / "a.txt").write_text("plain-text\n", encoding="utf-8")
    deny = _deny(state, [])
    outside = tmp_path / "elsewhere.json"
    outside.write_text("[]", encoding="utf-8")
    async with tools_server(root, state, extra={"ABC_TOOLS_DENY_FILE": str(deny)}) as client:
        before = text(await client.call_tool("inspect", {"requests": [{"path": "a.txt"}]}))
        _deny(state, [f"{root.as_posix()}/a.txt"])
        after = text(await client.call_tool("inspect", {"requests": [{"path": "a.txt"}]}))
        batch = text(await client.call_tool("batch", {"steps": [{"inspect": {"path": "a.txt"}}]}))
    async with tools_server(root, state, extra={"ABC_TOOLS_DENY_FILE": str(outside)}) as client:
        elsewhere = await client.call_tool("inspect", {"requests": [{"path": "a.txt"}]})
    assert "1: plain-text" in before
    assert "plain-text" not in after and "deny reading this path" in after
    assert "plain-text" not in batch and "deny reading this path" in batch
    assert elsewhere.is_error and "plain-text" not in text(elsewhere)


# --- B. the session pointer -------------------------------------------------------------------------------------

def _python(script: Path) -> str:
    quoted = " ".join(f'"{a}"' for a in (sys.executable, str(script)))
    return f"& {quoted}" if WINDOWS else quoted


async def test_recall_and_storing_follow_the_session_pointer_read_at_each_call(tmp_path: Path) -> None:
    root, state = project(tmp_path)
    for session, name, body in (("s1", "call_1", "first-session"), ("s2", "call_2", "second-session")):
        (state / "results" / session).mkdir(parents=True)
        (state / "results" / session / f"{name}.txt").write_text(body + "\n", encoding="utf-8")
    pointer = state / "session.txt"
    pointer.write_text("s1", encoding="utf-8")
    (root / "many.py").write_text("for i in range(1000):\n    print('row', i)\n", encoding="utf-8")
    extra = {"ABC_TOOLS_SESSION_FILE": str(pointer)}
    async with tools_server(root, state, session="s1", extra=extra) as client:
        first = text(await client.call_tool("recall", {}))
        own = text(await client.call_tool("recall", {"id": "call_1"}))
        swap = state / "session.tmp"
        swap.write_text("s2\n", encoding="utf-8")
        os.replace(swap, pointer)
        second = text(await client.call_tool("recall", {}))
        old = await client.call_tool("recall", {"id": "call_1"})
        stored = text(await client.call_tool("execute", {"command": _python(root / "many.py")}))
        pointer.write_text("../s1", encoding="utf-8")
        malformed = await client.call_tool("recall", {})
        pointer.unlink()
        missing = await client.call_tool("recall", {})
    assert "call_1" in first and "call_2" not in first
    assert "1: first-session" in own
    assert "call_2" in second and "call_1" not in second
    assert old.is_error and "first-session" not in text(old)
    kept = re.search(r'recall \(id="(x[0-9-a-f]+)"', stored)
    assert kept and (state / "results" / "s2" / f"{kept.group(1)}.txt").exists()
    for result in (malformed, missing):
        assert not result.is_error
        assert "call_" not in text(result)
        assert "no current session" in text(result)
    assert [line["session"] for line in counts(state)][:2] == ["s1", "s1"]


async def test_a_session_pointer_outside_the_state_folder_means_no_session(tmp_path: Path) -> None:
    root, state = project(tmp_path)
    (state / "results" / "s1").mkdir(parents=True)
    (state / "results" / "s1" / "call_1.txt").write_text("first-session\n", encoding="utf-8")
    pointer = tmp_path / "session.txt"
    pointer.write_text("s1", encoding="utf-8")
    async with tools_server(root, state, session="s1", extra={"ABC_TOOLS_SESSION_FILE": str(pointer)}) as client:
        listed = text(await client.call_tool("recall", {}))
        by_id = await client.call_tool("recall", {"id": "call_1"})
    assert "call_1" not in listed and "no current session" in listed
    assert by_id.is_error and "first-session" not in text(by_id)


# --- 1. a very long line ---------------------------------------------------------------------------------------

LONG = "".join(f"{i:07d}," for i in range(5625))  # 45,000 characters, every part different
MARK_AT = 44_001


def _line(with_mark: bool) -> str:
    return LONG[:MARK_AT - 1] + "NEEDLE-HERE" + LONG[MARK_AT - 1 + 11:] if with_mark else LONG


async def _whole_line(client: object, tool: str, args: dict[str, object], line: int) -> str:
    """Line `line`, put back together by following the output's own notes."""
    got = ""
    ask = {**args, "start": line, "end": line}
    for _ in range(40):
        call = {"requests": [ask]} if tool == "inspect" else ask
        out = text(await client.call_tool(tool, call))  # type: ignore[attr-defined]
        row = next(r for r in out.splitlines() if r.startswith(f"{line}: "))
        body = row[len(f"{line}: "):]
        body = re.sub(r"^…\[from character [\d,]+\] ", "", body)
        note = re.search(r" …\[[\d,]+ more characters on this line; ask with start=\d+, end=\d+, col=(\d+)\]$", body)
        if not note:
            return got + body
        got += body[:note.start()]
        ask = {**ask, "col": int(note.group(1))}
    raise AssertionError("the notes never reached the end of the line")


async def test_a_45000_character_line_comes_back_whole_and_is_searched_to_its_end(tmp_path: Path) -> None:
    root, state = project(tmp_path)
    line = _line(True)
    (root / "long.txt").write_text(f"first\n{line}\nlast\n", encoding="utf-8")
    (state / "results" / "sess-1").mkdir(parents=True)
    (state / "results" / "sess-1" / "call_1.txt").write_text(f"first\n{line}\nlast\n", encoding="utf-8")
    async with tools_server(root, state) as client:
        from_file = await _whole_line(client, "inspect", {"path": "long.txt"}, 2)
        from_store = await _whole_line(client, "recall", {"id": "call_1"}, 2)
        found = text(await client.call_tool("inspect", {"requests": [
            {"path": "long.txt", "find": "NEEDLE-HERE", "context": 0},
            {"path": "long.txt", "find": "NEEDLE-H[E]RE", "regex": True, "context": 0}]}))
        recalled = text(await client.call_tool("recall", {"id": "call_1", "find": "NEEDLE-HERE", "context": 0}))
    assert from_file == line
    assert from_store == line
    for out in (found.split("## 2.")[0], found.split("## 2.")[1], recalled):
        assert "1 matching lines" in out
        assert re.search(rf"^2: …\[from character [\d,]+\] .*NEEDLE-HERE", out, re.M)
        assert f"match at character {MARK_AT:,}" in out


# --- 2. PowerShell leaves $LASTEXITCODE alone ----------------------------------------------------------------

@pytest.mark.skipif(not WINDOWS, reason="PowerShell is the default shell on Windows only")
async def test_powershell_leaves_the_scripts_own_last_exit_code_alone(tmp_path: Path) -> None:
    root, state = project(tmp_path)
    async with tools_server(root, state) as client:
        async def run(command: str) -> str:
            return text(await client.call_tool("execute", {"command": command, "shell": "powershell"}))

        passed_on = await run("cmd.exe /d /c exit 7; exit $LASTEXITCODE")
        read_last = await run("cmd.exe /d /c exit 7; \"code=$LASTEXITCODE\"")
        stale = await run("cmd.exe /d /c exit 7; Write-Error failed")
        native = await run("cmd.exe /d /c exit 7")
    assert passed_on.startswith("exit 7, ")
    assert read_last.startswith("exit 0, ") and read_last.endswith("code=7")
    assert stale.startswith("exit 1, ")
    assert native.startswith("exit 7, ")


# --- 3. a counts file that cannot be written ------------------------------------------------------------------

async def test_a_counts_file_that_cannot_be_written_never_fails_a_call(tmp_path: Path) -> None:
    root, state = project(tmp_path)
    (root / "a.txt").write_text("plain-text\n", encoding="utf-8")
    (state / "results" / "sess-1").mkdir(parents=True)
    (state / "results" / "sess-1" / "call_1.txt").write_text("stored\n", encoding="utf-8")
    (state / "results" / "tools.jsonl").mkdir()  # a folder where the counts file goes
    async with tools_server(root, state) as client:
        looked = await client.call_tool("inspect", {"requests": [{"path": "a.txt"}]})
        recalled = await client.call_tool("recall", {"id": "call_1"})
    assert not looked.is_error and "1: plain-text" in text(looked)
    assert not recalled.is_error and "1: stored" in text(recalled)

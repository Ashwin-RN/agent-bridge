"""The fourth review of abc's tool server, closed by class: the user's rules (only what abc can resolve exactly, and
again at each turn; what is not offered when not), the session pointer (a new file for each value, so a held file
cannot keep an old conversation's results reachable), the CLIs' credential stores, the launch folder's real place,
and Codex's readiness per thread. Each through what abc really runs: abc or its adapter on the stand-ins, and the
`abc-tools` server started as the CLI would start it, called through an MCP client.
"""

from __future__ import annotations

import asyncio
import builtins
import copy
import io
import json
import ntpath
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from claude_tools_standin import _hold, lock, unlock
from test_chat_codex import Session, _reply_to
from test_chat_codex_big_results import _given, _run_hook
from test_chat_codex_resume import _read_piece
from test_chat_codex_sessions import A, B, Picker, Switch, _is_ready
from test_chat_tools_wiring import (  # noqa: F401 - `places` and `run` are fixtures
    FIRST,
    Child,
    Places,
    _abc,
    _open,
    _big,
    _call,
    _init,
    _lines,
    _of,
    _shell,
    _write,
    places,
    run,
)
from toolsvc_client import project, text, tools_server

from agent_bridge.chat.contract import Notice, SessionOptions, SessionReady, TurnEnded
from agent_bridge.toolsvc import launch

HOLD = {"dir": "sleep", "s": 0.0102}  # the stand-in holds the pointer's newest file open, sharing reading only
RECALL = {"dir": "sleep", "s": 0.0103}  # the stand-in calls recall through the real server, as Claude Code would
LOCK = {"dir": "sleep", "s": 0.0104}  # the stand-in makes the pointer's folder refuse new files (`lock`)
SECOND = "11111111-2222-4333-8444-555555555555"
WINDOWS = sys.platform == "win32"


def _release(handle: Any) -> None:
    if WINDOWS:
        import ctypes

        ctypes.WinDLL("kernel32").CloseHandle(handle)
    else:
        handle.close()


# --- B. the session pointer ----------------------------------------------------------------------------------------


def test_a_pointer_held_open_across_clear_never_lets_the_new_conversation_recall_the_old_one(
        run: Any, tmp_path: Path) -> None:
    """`abc -p`: a result kept in the first conversation, the pointer's file held open (no one may replace, write or
    delete it), Claude Code's `/clear`, then `recall` through the real server while the session still runs."""
    child = run(_shell("cc_one", _big(word="first"), tool_use_id="toolu_one"), HOLD, _init(SECOND),
                _of(SECOND, _shell("cc_two", _big(word="second"), tool_use_id="toolu_two")), RECALL)
    assert _abc("print") == 0
    rows = child.rows()
    assert any(row["k"] == "held" for row in rows)
    [got] = [row for row in rows if row["k"] == "recall"]
    assert "toolu_one" not in got["listed"] and "toolu_two" in got["listed"]
    assert "first line 100" not in got["one"]
    assert (tmp_path / "state" / "results" / FIRST / "toolu_one.txt").is_file()  # kept, only not reachable


async def test_a_pointer_held_open_across_a_codex_thread_switch_never_lets_the_new_thread_recall_the_old_one(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state = tmp_path / "state"
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(state))
    sw = Switch()
    s = Session(tmp_path, sw.start + sw.fresh + sw.unsubscribe + sw.turn_b)
    await s.ready(tools_routes=frozenset({"codex"}))
    entry = s.params("thread/start")[0]["config"]["mcp_servers"]["abc-tools"]
    server = {"command": entry["command"], "args": entry["args"], "env": entry["env"]}
    await s.turn("Reply with the single word alpha.")
    _write(state / "results" / A / "call_alpha.txt", "alpha-only line\n")  # as the hook keeps one under A
    handle = _hold(launch.newest(Path(entry["env"]["ABC_TOOLS_SESSION_FILE"])))
    try:
        await s.orch.new_session()
        await s.until(_is_ready(B))
        work = Path(entry["env"]["ABC_TOOLS_ROOT"])
        listed = await _call(server, work, "recall", {}, session=...)
        one = await _call(server, work, "recall", {"id": "call_alpha"}, session=...)
    finally:
        _release(handle)
    assert "call_alpha" not in listed and "alpha-only" not in one
    await s.close()


def _note(text: str) -> str:
    return next(line for line in text.splitlines() if line.startswith("[abc left out"))


@pytest.mark.skipif(not WINDOWS, reason="the folder is made to refuse new files by a Windows access rule (icacls)")
def test_a_pointer_that_cannot_be_written_at_clear_leaves_recall_with_nothing_and_says_so(
        run: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """`abc -p`: a result kept in the first conversation; then no new file can be made in the pointer's folder, so
    abc cannot write the new conversation's id at `/clear`; then a result in the new conversation, and `recall`
    through the real server while the session still runs."""
    child = run(_shell("cc_one", _big(word="first"), tool_use_id="toolu_one"), LOCK, _init(SECOND),
                _of(SECOND, _shell("cc_two", _big(word="second"), tool_use_id="toolu_two")), RECALL)
    try:
        assert _abc("print") == 0
    finally:
        for row in child.rows():
            if row["k"] == "locked" and Path(row["folder"]).exists():
                unlock(Path(row["folder"]))
    rows = child.rows()
    assert any(row["k"] == "locked" for row in rows)
    [got] = [row for row in rows if row["k"] == "recall"]
    assert "toolu_one" not in got["listed"] and "toolu_two" not in got["listed"]
    assert "first line 100" not in got["one"]
    assert "abc could not point recall at this conversation" in capsys.readouterr().err
    stored = tmp_path / "state" / "results" / SECOND / "toolu_two.txt"
    assert stored.is_file()
    note = _note(child.answers()["cc_two"]["response"]["hookSpecificOutput"]["updatedToolOutput"]["stdout"])
    assert str(stored) in note and "recall(" not in note


@pytest.mark.skipif(not WINDOWS, reason="the folder is made to refuse new files by a Windows access rule (icacls)")
async def test_a_pointer_that_cannot_be_written_at_a_codex_switch_leaves_recall_with_nothing_and_says_so(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Window on A, which reports abc-tools ready and keeps a result; no new file can be made in the pointer's folder;
    a switch to B; then `recall` through the real server and the Codex hook for a result of B, the session running."""
    state = tmp_path / "state"
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(state))
    sw = Switch()
    start = list(sw.start)
    at = _reply_to(start, "thread/start")
    start[at + 1:at + 1] = [_status_line(A, "ready")]
    s = Session(tmp_path, start + sw.fresh + sw.unsubscribe + sw.turn_b)
    await s.ready(tools_routes=frozenset({"codex"}))
    entry = s.params("thread/start")[0]["config"]["mcp_servers"]["abc-tools"]
    server = {"command": entry["command"], "args": entry["args"], "env": entry["env"]}
    folder = Path(entry["env"]["ABC_TOOLS_SESSION_FILE"]).parent
    await s.turn("Reply with the single word alpha.")
    assert (folder / launch.RECALL_FLAG).is_file()  # A said ready: its notes name recall
    _write(state / "results" / A / "call_alpha.txt", "alpha-only line\n")  # as the hook keeps one under A
    lock(folder)
    try:
        await s.orch.new_session()
        await s.until(_is_ready(B))
        await s.until(lambda e: isinstance(e, Notice) and "abc could not point recall at this conversation" in e.text,
                      timeout=5)
        work = Path(entry["env"]["ABC_TOOLS_ROOT"])
        listed = await _call(server, work, "recall", {}, session=...)
        one = await _call(server, work, "recall", {"id": "call_alpha"}, session=...)
        monkeypatch.setenv(launch.LAUNCH_ENV, str(folder))  # as abc gives it to Codex, and Codex to its hook
        text = "".join(f"line {n} of the output, some words to fill it\r\n" for n in range(400))
        done = _run_hook(tmp_path, _given(text, session_id=B, tool_use_id="call_beta"))
    finally:
        unlock(folder)
    assert "call_alpha" not in listed and "alpha-only" not in one
    stored = state / "results" / B / "call_beta.txt"
    note = _note(json.loads(done.stdout)["reason"])
    assert stored.is_file() and str(stored) in note and "recall(" not in note
    await s.close()


# --- A. the user's rules, again at each turn --------------------------------------------------------------------


async def _session_with_a_turn(child: Child, cwd: Path, between: Any) -> tuple[list[Any], dict[str, Any], str]:
    """The Claude adapter on the stand-in: ready, `between()` (the user changes a setting), one turn, then the
    server's answer to `inspect` of two files while the session still runs; every event, the server entry, and that
    answer."""
    orchestrator = child.orchestrator()
    events: list[Any] = []
    ready, ended = asyncio.Event(), asyncio.Event()

    async def pump() -> None:
        async for event in orchestrator.events():
            events.append(event)
            if isinstance(event, SessionReady):
                ready.set()
            if isinstance(event, TurnEnded):
                ended.set()

    task = asyncio.create_task(pump())
    await orchestrator.start(SessionOptions(cwd=str(cwd), tools_routes=frozenset({"claude"})))
    await asyncio.wait_for(ready.wait(), 20)
    between()
    await orchestrator.send("hello")
    await asyncio.wait_for(ended.wait(), 20)
    server = child.server() or {}
    answer = await _call(server, cwd, "inspect", {"requests": [{"path": "payroll.csv"}, {"path": "open.txt"}]},
                         session=...)
    await orchestrator.close()
    await asyncio.wait_for(task, 20)
    return events, server, answer


@pytest.mark.parametrize("case", ["deny", "unresolved", "tool"])
async def test_rules_changed_during_a_session_reach_the_server_before_the_next_turn(
        tmp_path: Path, places: Places, monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(tmp_path / "state"))
    cwd = tmp_path / "project"
    cwd.mkdir()
    (cwd / "payroll.csv").write_text("salary-figure\n", encoding="utf-8")
    (cwd / "open.txt").write_text("open-words\n", encoding="utf-8")
    rule = {"deny": "Read(payroll.csv)", "unresolved": "Read([p]ayroll.csv)", "tool": "mcp__abc-tools__inspect"}[case]
    events, server, answer = await _session_with_a_turn(
        Child(tmp_path, []), cwd,
        lambda: _write(cwd / ".claude" / "settings.json", {"permissions": {"deny": [rule]}}))
    assert server["env"]["ABC_TOOLS_OFFER"] == "inspect,recall"  # at the start no rule named anything
    assert "salary-figure" not in answer
    lines = [line for line in _lines(events) if "now refuses" in line]
    if case == "deny":
        assert "open-words" in answer and lines == []  # only what the new rule denies
    elif case == "unresolved":
        assert "open-words" not in answer
        assert lines and lines[0].startswith("abc's inspect tool now refuses every read in this session:")
    else:
        assert "open-words" not in answer and "permission rules now deny or ask about this tool" in answer
        assert lines == ["abc's inspect tool now refuses every call in this session: your Claude Code permission "
                         "rules now deny or ask about it."]


# --- A. recall and the user's deny rules -----------------------------------------------------------------------


@pytest.mark.parametrize("how", ["folder", "every-txt", "unresolved"])
async def test_recall_follows_a_deny_rule_that_covers_the_saved_results(tmp_path: Path, how: str) -> None:
    root, state = project(tmp_path)
    (state / "results" / "s1").mkdir(parents=True)
    (state / "results" / "s1" / "call_1.txt").write_text("kept-output\n", encoding="utf-8")
    real = state.resolve().as_posix()
    patterns = {"folder": [f"{real}/results/**"], "every-txt": ["**/*.txt"], "unresolved": []}[how]
    content = {"patterns": patterns, "off": "a rule could not be resolved" if how == "unresolved" else None,
               "refuse": []}
    _write(state / "deny.json", content)
    async with tools_server(root, state, session="s1", extra={"ABC_TOOLS_DENY_FILE": str(state / "deny.json")}
                            ) as client:
        listed = text(await client.call_tool("recall", {}))
        one = await client.call_tool("recall", {"id": "call_1"})
    if how == "unresolved":  # rules abc could not resolve take inspect away, not recall: it reads no user file
        assert "call_1" in listed and "kept-output" in text(one)
        return
    assert "call_1" not in listed
    assert one.is_error and "kept-output" not in text(one) and "permission rules deny" in text(one)


def test_a_settings_rule_that_covers_the_saved_results_makes_recall_refuse_them(
        run: Any, places: Places, tmp_path: Path) -> None:
    """From the user's settings through abc to the server: `Read(//**/*.txt)` covers every saved result."""
    _write(places.config / "settings.json", {"permissions": {"deny": ["Read(//**/*.txt)"]}})
    child = run(_shell("cc_one", _big(word="first"), tool_use_id="toolu_one"), RECALL)
    assert _abc("print") == 0
    [got] = [row for row in child.rows() if row["k"] == "recall"]
    assert (tmp_path / "state" / "results" / FIRST / "toolu_one.txt").is_file()
    assert "toolu_one" not in got["listed"]
    assert "first line 100" not in got["one"] and "permission rules deny" in got["one"]


@pytest.mark.parametrize("case", ["deep-json"])
async def test_settings_that_cannot_be_read_again_mid_session_make_inspect_refuse_every_read(
        tmp_path: Path, places: Places, monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    """JSON nested deeper than Python reads (RecursionError, not a ValueError) in the project settings mid-session."""
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(tmp_path / "state"))
    cwd = tmp_path / "project"
    cwd.mkdir()
    (cwd / "payroll.csv").write_text("salary-figure\n", encoding="utf-8")
    (cwd / "open.txt").write_text("open-words\n", encoding="utf-8")
    events, _server, answer = await _session_with_a_turn(
        Child(tmp_path, []), cwd, lambda: _write(cwd / ".claude" / "settings.json", "[" * 100000))
    assert "salary-figure" not in answer and "open-words" not in answer
    assert any(line.startswith("abc's inspect tool now refuses every read in this session:")
               for line in _lines(events))


def _record_network_paths(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every file-system call this process makes on the network and device paths the test gives abc (`UNC`,
    `DEVICE`, in either slash) is recorded, and refused before it is made: nothing in the test reaches the network.
    Other device paths (asyncio's own pipes, `\\\\.\\pipe\\...`) are left alone."""
    touched: list[str] = []

    def guard(real: Any) -> Any:
        def call(*args: Any, **kwargs: Any) -> Any:
            try:
                given = os.fspath(args[0]) if args else ""
            except TypeError:
                given = ""
            given = given.decode(errors="replace") if isinstance(given, bytes) else given
            if given.replace("\\", "/").lower().startswith(PLACES):
                touched.append(given)
                raise FileNotFoundError(2, "not looked up in this test", given)
            return real(*args, **kwargs)
        return call

    for module, name in ((os, "stat"), (os, "lstat"), (os, "scandir"), (os, "listdir"), (os, "open"), (os, "readlink"),
                         (io, "open"), (builtins, "open"), (ntpath, "_getfinalpathname"), (ntpath, "isfile"),
                         (ntpath, "isdir"), (ntpath, "exists"), (ntpath, "lexists"), (ntpath, "islink")):
        if hasattr(module, name):
            monkeypatch.setattr(module, name, guard(getattr(module, name)))
    return touched


UNC = "\\\\abc-no-such-host.invalid\\share"
DEVICE = "\\\\?\\C:\\abc-nowhere"
PLACES = ("//abc-no-such-host.invalid/", "//?/c:/abc-nowhere")


@pytest.mark.parametrize("case", ["settings-unc", "settings-device", "gitdir-unc", "gitdir-device", "commondir-unc",
                                  "added-unc", "added-device"])
async def test_abc_makes_no_file_call_on_a_network_or_device_path_while_it_reads_the_rules(
        tmp_path: Path, places: Places, monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    """A `--settings` file, a `.git` file's `gitdir:` (or its `commondir`), or an added folder that names a network
    or device path: abc's start makes no file call on it (one could reach the network), and so cannot be sure of
    the rules there: inspect is not offered."""
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(tmp_path / "state"))
    project = tmp_path / "project"
    project.mkdir()
    place = UNC if case.endswith("-unc") else DEVICE
    extra: tuple[str, ...] = ()
    if case.startswith("settings"):
        extra = ("--settings", f"{place}\\settings.json")
    elif case.startswith("gitdir"):
        _write(project / ".git", f"gitdir: {place}\\.git\\worktrees\\x\n")
    elif case.startswith("commondir"):
        gitdir = tmp_path / "gitdir"
        _write(gitdir / "commondir", f"{place.replace(chr(92), '/')}/.git\n")
        _write(project / ".git", f"gitdir: {gitdir}\n")
    else:
        extra = ("--add-dir", place)
    child = Child(tmp_path, [])
    with pytest.MonkeyPatch.context() as calls:
        touched = _record_network_paths(calls)
        events = await _open(child.orchestrator(), SessionOptions(cwd=str(project), extra_args=extra,
                                                                  tools_routes=frozenset({"claude"})))
    assert touched == []
    server = child.server()
    assert server is not None and server["env"]["ABC_TOOLS_OFFER"] == "recall"
    [line] = [text for text in _lines(events) if "inspect" in text]
    assert line.startswith("abc's inspect tool is not offered in this session:")


# --- C. the CLIs' credential stores ----------------------------------------------------------------------------


STORES = [".codex/auth.json", ".codex/config.toml", ".claude.json", ".claude/.credentials.json",
          ".gemini/oauth_creds.json", ".gemini/google_accounts.json", ".gemini/mcp-oauth-tokens.json",
          ".config/gh/hosts.yml", "AppData/Roaming/GitHub CLI/hosts.yml", ".config/gcloud/access_tokens.db",
          ".config/gcloud/application_default_credentials.json", "AppData/Roaming/gcloud/credentials.db",
          "data/tokens.json"]
ORDINARY = ["auth.py", "src/token.go", "models/tokenizer.json", "hosts.yml", "config.toml", ".codex/notes.md"]


@pytest.mark.parametrize("start", ["home", "codex-folder"])
async def test_inspect_never_shows_the_credential_stores_of_the_clis_abc_drives(tmp_path: Path, start: str) -> None:
    home, state = project(tmp_path)
    for name in STORES + ORDINARY:
        _write(home / name, f"content-of {name}\n")
    root = home if start == "home" else home / ".codex"
    names = STORES + ORDINARY if start == "home" else ["auth.json", "config.toml", "notes.md"]
    async with tools_server(root, state) as client:
        out = {name: text(await client.call_tool("inspect", {"requests": [{"path": name}]})) for name in names}
        walked = text(await client.call_tool("inspect", {"requests": [{"path": ".", "find": "content-of"}]}))
    hidden = STORES if start == "home" else [".codex/auth.json", ".codex/config.toml"]
    shown = ORDINARY if start == "home" else [".codex/notes.md"]
    for name in hidden:
        asked = name if start == "home" else name.split("/", 1)[1]
        assert f"content-of {name}" not in out[asked] and "usually hold secrets" in out[asked], name
        assert f"content-of {name}" not in walked
    for name in shown:
        asked = name if start == "home" else name.split("/", 1)[1]
        assert f"content-of {name}" in out[asked], name
        assert f"content-of {name}" in walked


# --- D. the launch folder stays in the state folder ------------------------------------------------------------


def _junction(link: Path, target: Path) -> None:
    link.parent.mkdir(parents=True, exist_ok=True)
    target.mkdir(parents=True, exist_ok=True)
    if WINDOWS:
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)
    else:
        link.symlink_to(target, target_is_directory=True)


def test_a_tools_folder_that_is_a_junction_out_of_the_state_folder_means_no_server_on_claude(
        run: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    outside = tmp_path / "elsewhere"
    _junction(tmp_path / "state" / "tools", outside)
    child = run()
    assert _abc("print") == 0
    assert child.server() is None and child.allowed() == []
    assert "abc's tool server is not given to this session: the folder for its launch files could not be made " \
           "inside abc's state folder" in " ".join(capsys.readouterr().err.split())
    assert list(outside.iterdir()) == []  # nothing made, written or removed there


async def test_a_tools_folder_that_is_a_junction_out_of_the_state_folder_means_no_server_on_codex(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(tmp_path / "state"))
    outside = tmp_path / "elsewhere"
    _junction(tmp_path / "state" / "tools", outside)
    s = Session(tmp_path / "run", "stream")
    await s.ready(tools_routes=frozenset({"codex"}))
    said = await s.until(lambda e: isinstance(e, Notice) and "could not be made inside abc's state folder" in e.text,
                         timeout=5)
    assert "abc-tools" not in s.params("thread/start")[0]["config"]["mcp_servers"]
    assert said and isinstance(said[-1], Notice) and "could not be made inside" in said[-1].text
    assert list(outside.iterdir()) == []
    await s.close()


# --- E and F. Codex: where abc looks, and readiness per thread ---------------------------------------------------


@pytest.mark.parametrize("case", ["constructor-override", "unc-codex-home"])
async def test_codex_gets_no_server_when_abc_cannot_be_sure_of_the_name(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(tmp_path / "state"))
    kwargs: dict[str, Any] = {}
    if case == "constructor-override":
        kwargs["config_overrides"] = ['mcp_servers.abc-tools.command="other"']
        want = "name an mcp_servers.abc-tools"
    else:
        monkeypatch.setenv("CODEX_HOME", "\\\\abc-no-such-host.invalid\\share\\codex")
        want = "is not a local path"
    s = Session(tmp_path / "run", "stream", **kwargs)
    await s.ready(tools_routes=frozenset({"codex"}))
    said = await s.until(lambda e: isinstance(e, Notice) and want in e.text, timeout=5)
    assert "abc-tools" not in s.params("thread/start")[0]["config"]["mcp_servers"]
    assert said and isinstance(said[-1], Notice) and want in said[-1].text
    await s.close()


def _status_line(thread: str, status: str) -> dict[str, Any]:
    return {"dir": "in", "msg": {"method": "mcpServer/startupStatus/updated",
                                 "params": {"threadId": thread, "name": "abc-tools", "status": status, "error": None}}}


@pytest.mark.parametrize("now,on", [("ready", True), ("failed", False)])
async def test_codex_recall_counts_as_ready_only_once_the_thread_opened_says_so(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, now: str, on: bool) -> None:
    """Window on A, which reports abc-tools ready; then a switch to B, which reports `now` while it is being opened
    (Codex's report is held until the switch is done). The hook may name recall only when B's own report says
    ready; A's readiness does not carry over."""
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(tmp_path / "state"))
    sw = Switch()
    start = list(sw.start)
    at = _reply_to(start, "thread/start")
    start[at + 1:at + 1] = [_status_line(A, "ready")]
    fresh = list(sw.fresh)
    asked = next(i for i, st in enumerate(fresh) if st["dir"] == "out" and st["msg"].get("method") == "thread/start")
    fresh[asked + 1:asked + 1] = [_status_line(B, now)]
    s = Session(tmp_path, start + fresh + sw.unsubscribe + sw.turn_b)
    await s.ready(tools_routes=frozenset({"codex"}))
    folder = Path(s.params("thread/start")[0]["config"]["mcp_servers"]["abc-tools"]["env"]["ABC_TOOLS_SESSION_FILE"]
                  ).parent
    await s.turn("Reply with the single word alpha.")
    assert (folder / launch.RECALL_FLAG).is_file()  # A said ready
    await s.orch.new_session()
    await s.until(_is_ready(B))
    await asyncio.sleep(0.2)
    assert (folder / launch.RECALL_FLAG).is_file() is on
    await s.close()


@pytest.mark.parametrize("report", ["failed", None])
async def test_a_thread_opened_again_is_not_ready_on_what_it_said_in_an_earlier_opening(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, report: str | None) -> None:
    """A reports abc-tools ready; the window switches to B, then opens A again, and this time A reports `report`
    while it is being opened (failed, or nothing yet). Its earlier readiness must not carry over: the hook names the
    file, not recall."""
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(tmp_path / "state"))
    sw, pk = Switch(), Picker()
    start = list(sw.start)
    at = _reply_to(start, "thread/start")
    start[at + 1:at + 1] = [_status_line(A, "ready")]
    resume = copy.deepcopy(sw.resume_a)
    asked = next(i for i, st in enumerate(resume) if st["dir"] == "out" and st["msg"].get("method") == "thread/resume")
    resume[asked + 1:asked + 1] = [_status_line(A, report)] if report else []
    reopen = _read_piece(str(tmp_path)) + resume + pk.turns + copy.deepcopy(sw.unsubscribe)
    s = Session(tmp_path, start + sw.fresh + sw.unsubscribe + reopen)
    await s.ready(tools_routes=frozenset({"codex"}))
    folder = Path(s.params("thread/start")[0]["config"]["mcp_servers"]["abc-tools"]["env"]["ABC_TOOLS_SESSION_FILE"]
                  ).parent
    await s.turn("Reply with the single word alpha.")
    assert (folder / launch.RECALL_FLAG).is_file()  # A said ready
    await s.orch.new_session()
    await s.until(_is_ready(B))
    await s.orch.open_session(A)
    await s.until(_is_ready(A))
    await asyncio.sleep(0.2)
    assert launch.newest(folder / launch.SESSION_FILE).read_text(encoding="utf-8") == A
    assert not (folder / launch.RECALL_FLAG).is_file()
    await s.close()


# --- the big-results hook and `/clear` ----------------------------------------------------------------------------


@pytest.mark.parametrize("case", ["clear-before-the-answer", "another-conversations-result"])
async def test_a_big_result_is_kept_under_the_conversation_it_came_from(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    """The Claude adapter on the stand-in, shortening on and the server off (the default). A big result's hook request
    of the first conversation arrives; then, before abc works the answer out, Claude Code's `init` for a `/clear`d
    conversation is read (the window's conversation moves to it). Or: a request whose own `session_id` is another
    conversation's. Its output is never kept under the wrong conversation."""
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(tmp_path / "state"))
    child = Child(tmp_path, [])
    orchestrator = child.orchestrator()
    ready = asyncio.Event()

    async def pump() -> None:
        async for event in orchestrator.events():
            if isinstance(event, SessionReady):
                ready.set()

    task = asyncio.create_task(pump())
    await orchestrator.start(SessionOptions(cwd=str(tmp_path), claude_short_results=True))
    await asyncio.wait_for(ready.wait(), 20)
    answers: list[Any] = []

    async def respond(request_id: str, answer: Any) -> None:
        answers.append(answer)

    orchestrator._respond = respond  # type: ignore[method-assign]
    request = _shell("cc_race", _big(word="first"), tool_use_id="toolu_race")["msg"]
    if case == "another-conversations-result":
        request["request"]["input"]["session_id"] = SECOND
    await orchestrator._on_control_request(request)  # as the reader hands it on
    if case == "clear-before-the-answer":
        orchestrator._point_results(SECOND)  # what the reader does with the next line, the new `init`
    await asyncio.gather(*list(orchestrator._hook_work))
    await orchestrator.close()
    task.cancel()
    results = tmp_path / "state" / "results"
    assert not (results / SECOND).exists()
    [answer] = answers
    if case == "clear-before-the-answer":
        assert (results / FIRST / "toolu_race.txt").is_file()
        assert answer["hookSpecificOutput"]["updatedToolOutput"]["stdout"].startswith("first line 1:")
    else:
        assert answer == {} and not (results / FIRST).exists()


async def test_a_shortening_carries_the_time_its_request_arrived_however_late_the_work_runs(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The Claude adapter on the stand-in, shortening on. A big result's hook request arrives; the work on it is held
    up for a second (a loaded machine) while a model call starts. The counts line carries the time the request
    arrived, so that call is credited with the shortening and nothing before the request is."""
    from agent_bridge.chat import big_results, trace

    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(tmp_path / "state"))
    real = big_results.claude_answer

    def held(*args: Any, **kwargs: Any) -> Any:
        import time

        time.sleep(1.0)
        return real(*args, **kwargs)

    monkeypatch.setattr(big_results, "claude_answer", held)
    child = Child(tmp_path, [])
    orchestrator = child.orchestrator()
    ready = asyncio.Event()

    async def pump() -> None:
        async for event in orchestrator.events():
            if isinstance(event, SessionReady):
                ready.set()

    task = asyncio.create_task(pump())
    await orchestrator.start(SessionOptions(cwd=str(tmp_path), claude_short_results=True))
    await asyncio.wait_for(ready.wait(), 20)

    async def respond(request_id: str, answer: Any) -> None:
        pass

    orchestrator._respond = respond  # type: ignore[method-assign]
    import time

    before = time.time()
    await orchestrator._on_control_request(_shell("cc_late", _big(word="late"), tool_use_id="toolu_late")["msg"])
    await asyncio.sleep(0.3)
    call = time.time()  # a model call starts while the work is still held up
    await asyncio.gather(*list(orchestrator._hook_work))
    await orchestrator.close()
    task.cancel()
    [line] = [json.loads(x) for x in (tmp_path / "state" / "results" / "counts.jsonl").read_text(
        encoding="utf-8").splitlines()]
    stamped = trace._line_time(line)
    assert stamped is not None and line["shortened"] is True
    assert trace._micro(before) <= trace._micro(stamped, stamp=True) < trace._micro(call)


# --- tracing: `/clear` ------------------------------------------------------------------------------------------


def test_calls_and_tokens_after_clear_are_counted_for_the_new_conversation(run: Any, tmp_path: Path) -> None:
    """`abc -p` with tracing on and the stand-in: right after the first conversation's `init`, Claude Code's `/clear`
    begins another (its `init`), and every line after names that one, as Claude Code's do. The model call and the
    tokens of the turn are the new conversation's: none on the first, none lost."""
    from agent_bridge.chat import trace

    state = tmp_path / "state"
    state.mkdir()
    trace.apply_migrations(state)
    child = run(_init(SECOND))
    fixture = tmp_path / "fixture.jsonl"
    steps = [json.loads(line) for line in fixture.read_text(encoding="utf-8").splitlines()]
    second = next(i for i, st in enumerate(steps) if st["dir"] == "in" and st["msg"].get("session_id") == SECOND)
    for st in steps[second:]:
        if st["dir"] == "in" and "session_id" in st["msg"]:
            st["msg"]["session_id"] = SECOND
    fixture.write_text("".join(json.dumps(st) + "\n" for st in steps), encoding="utf-8")
    assert _abc("print", "--claude-tools", "off") == 0
    trace.fold(state)
    rows = trace.read_rows(state) or []

    def total(session: str, key: str) -> int:
        return sum(int(r.counts.get(key) or 0) for r in rows if r.session_id == session and r.kind == "usage")

    assert total(SECOND, "calls") == 1 and total(SECOND, "cached_read") > 0 and total(SECOND, "cache_write") > 0
    assert total(FIRST, "calls") == 0 and total(FIRST, "cached_read") == 0 and total(FIRST, "cache_write") == 0
    assert {r.session_id for r in rows if r.name == "start" and r.kind == "session"} == {FIRST, SECOND}


async def test_a_folder_listed_in_a_clis_own_folder_does_not_name_its_credential_store(tmp_path: Path) -> None:
    home, state = project(tmp_path)
    for name in (".codex/config.toml", ".codex/notes.md"):
        _write(home / name, "x\n")
    async with tools_server(home / ".codex", state) as client:
        listed = text(await client.call_tool("inspect", {"requests": [{"path": "."}]}))
    assert "notes.md" in listed and "config.toml" not in listed

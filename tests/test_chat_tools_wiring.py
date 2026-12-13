"""abc's tool server in every session, and big shell results outside the conversation on Claude Code.

What each test runs: `abc` (`cli.main`), on the screen (a stand-in that opens the session and closes it) and with
`-p`, or the route's adapter itself, with Claude Code's route on `tests/claude_tools_standin.py` (which answers abc's
arguments as the real CLI would: it reports the server abc gives, and asks about no tool abc approved) and Codex's on
`tests/rpc_standin.py`; the hook answers abc gives the stand-in; the files abc keeps for the launch while it runs; the
`abc-tools` server started exactly as abc's config says, through an MCP client; the Codex hook run as Codex runs it;
and abc's tracing record and its two views. Each test has its own state folder, home, Claude Code and Codex config
folders, managed folder and registry. No real CLI starts.
"""

from __future__ import annotations

import asyncio
import copy
import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from test_chat_claude_small_start import HOW, _Screen, _steps
from test_chat_claude_small_start import _abc as _abc_plain
from test_chat_claude_subagent_adviser import ANSWER, _hook_request
from test_chat_codex import Session, _refused_thread_start, _reply_to
from test_chat_codex import _steps as _codex_steps
from test_chat_codex_big_results import _abc as _abc_codex
from test_chat_codex_big_results import _fixture as _codex_fixture
from test_chat_codex_big_results import _given, _run_hook

from agent_bridge.chat import app as app_module
from agent_bridge.chat import big_results, claude, cli, settings, tools_policy, trace
from agent_bridge.chat.claude import ClaudeOrchestrator
from agent_bridge.chat.codex import CodexOrchestrator
from agent_bridge.chat.contract import Notice, SessionEnded, SessionOptions, SessionReady
from agent_bridge.toolsvc import launch

STANDIN = Path(__file__).parent / "claude_tools_standin.py"
TWO = ["mcp__abc-tools__inspect", "mcp__abc-tools__recall"]


def _abc(how: str, *flags: str) -> int:
    """`abc` as `_abc_plain` runs it, with abc's tool server turned on (`--claude-tools on`: a trial, off by default),
    unless the flags say otherwise."""
    return _abc_plain(how, *(flags if "--claude-tools" in flags else ("--claude-tools", "on", *flags)))
WAIT = 20.0
SNAP = {"dir": "sleep", "s": 0.0101}  # the stand-in logs the launch's files here
FIRST = "00000000-0000-4000-8000-000000000001"  # the fixture's session id


# --- where each test finds settings: its own folders, never the user's -------------------------------------------


class Places:
    def __init__(self, tmp_path: Path) -> None:
        self.home = tmp_path / "home"
        self.config = tmp_path / "claude-config"
        self.managed = tmp_path / "managed"
        self.codex_home = tmp_path / "codex-home"
        for folder in (self.home, self.config, self.managed, self.codex_home):
            folder.mkdir()
        self.registry: list[tuple[str, str | None]] = []


@pytest.fixture(autouse=True)
def places(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Places:
    found = Places(tmp_path)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(found.config))
    monkeypatch.setenv("USERPROFILE", str(found.home))
    monkeypatch.setenv("HOME", str(found.home))
    monkeypatch.setenv("CODEX_HOME", str(found.codex_home))
    monkeypatch.setattr(tools_policy, "MANAGED_DIRS", {sys.platform: found.managed})
    monkeypatch.setattr(tools_policy, "LINUX_MANAGED_DIR", found.managed)
    monkeypatch.setattr(tools_policy, "_registry_values", lambda: list(found.registry))
    return found


# --- the Claude Code stand-in ------------------------------------------------------------------------------------


def _init(session_id: str) -> dict[str, Any]:
    """Claude Code's `init` line for another session (what `/clear` gives), in the stand-in's fixture form."""
    [init] = [s for s in _steps() if s["dir"] == "in" and s["msg"].get("subtype") == "init"]
    step = copy.deepcopy(init)
    step["msg"]["session_id"] = session_id
    return step


def _paired(step: dict[str, Any]) -> list[dict[str, Any]]:
    msg = step.get("msg") or {}
    return [step, ANSWER] if step["dir"] == "in" and msg.get("type") == "control_request" else [step]


class Child:
    """The stand-in `claude`, playing the `stream` fixture's first turn with `requests` sent right after its `init`
    (or right after its first model call: `at="call"`), each request answered by abc, and `before_init` before it."""

    def __init__(self, tmp_path: Path, requests: list[dict[str, Any]], *, at: str = "init",
                 before_init: list[dict[str, Any]] | None = None) -> None:
        steps = _steps()
        user = next(i for i, s in enumerate(steps) if s["dir"] == "out" and s["msg"].get("type") == "user")
        init = next(i for i in range(user, len(steps)) if steps[i]["dir"] == "in"
                    and steps[i]["msg"].get("subtype") == "init")
        where = init + 1
        if at == "call":
            where = next(i for i in range(init, len(steps)) if steps[i]["dir"] == "in"
                         and (steps[i]["msg"].get("event") or {}).get("type") == "message_start") + 1
        steps[where:where] = [s for request in requests for s in _paired(request)]
        steps[init:init] = list(before_init or [])
        fixture = tmp_path / "fixture.jsonl"
        fixture.write_text("".join(json.dumps(s) + "\n" for s in steps), encoding="utf-8")
        self.log = tmp_path / "standin.log"
        self.command = [sys.executable, str(STANDIN), str(fixture), str(self.log)]
        self.session_id = FIRST

    def orchestrator(self, **kwargs: Any) -> ClaudeOrchestrator:
        return ClaudeOrchestrator(command=self.command, new_session_id=lambda: self.session_id, **kwargs)

    def rows(self) -> list[dict[str, Any]]:
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]

    def start(self) -> dict[str, Any]:
        [start] = [r for r in self.rows() if r["k"] == "start"]
        return start

    def argv(self) -> list[str]:
        return self.start()["argv"]

    def written(self) -> list[dict[str, Any]]:
        return [r["msg"] for r in self.rows() if r["k"] == "recv"]

    def hooks(self) -> Any:
        [init] = [m["request"] for m in self.written()
                  if m.get("type") == "control_request" and m["request"].get("subtype") == "initialize"]
        return init["hooks"]

    def answers(self) -> dict[str, dict[str, Any]]:
        return {m["response"]["request_id"]: m["response"] for m in self.written()
                if m.get("type") == "control_response"}

    def snaps(self) -> list[dict[str, Any]]:
        return [r for r in self.rows() if r["k"] == "snap"]

    def ran(self) -> list[str]:
        return [r["tool"] for r in self.rows() if r["k"] == "ran"]

    def server(self) -> dict[str, Any] | None:
        """The `abc-tools` entry of the `--mcp-config` abc gave, or None when it gave none."""
        words = self.argv()[:self.argv().index("--")] if "--" in self.argv() else self.argv()
        found = [json.loads(word.partition("=")[2]).get("mcpServers", {}).get("abc-tools")
                 for word in words if word.startswith("--mcp-config=")]  # abc's: one word, nothing swallowed
        found = [entry for entry in found if entry is not None]
        assert len(found) <= 1
        return found[0] if found else None

    def allowed(self) -> list[list[str]]:
        words = self.argv()[:self.argv().index("--")] if "--" in self.argv() else self.argv()
        found = []
        for i, word in enumerate(words):
            name, eq, value = word.partition("=")
            if name in claude.ALLOWED_FLAGS:
                found.append(value.split(",") if eq else words[i + 1].split(","))
        return found


@pytest.fixture
def run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Makes the stand-in `abc` will start, sending `requests` in its turn; abc runs in its own project folder."""
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.delenv(claude.CONNECTORS_ENV, raising=False)
    monkeypatch.setattr(app_module, "ChatApp", _Screen)
    monkeypatch.setattr(cli, "textual_available", lambda: True)

    def make(*requests: dict[str, Any], **kwargs: Any) -> Child:
        child = Child(tmp_path, list(requests), **kwargs)
        monkeypatch.setattr(cli, "load_orchestrator", lambda name: (child.orchestrator(), None))
        return child

    return make


def _settings(**values: Any) -> None:
    path = settings.default_settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(values), encoding="utf-8")


def _write(path: Path, data: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
    return path


async def _open(orchestrator: Any, options: SessionOptions) -> list[Any]:
    """The adapter opened with `options` and closed once ready: every event it gave."""
    events: list[Any] = []
    ready = asyncio.Event()

    async def pump() -> None:
        async for event in orchestrator.events():
            events.append(event)
            if isinstance(event, (SessionReady, SessionEnded)):
                ready.set()

    task = asyncio.create_task(pump())
    await orchestrator.start(options)
    await asyncio.wait_for(ready.wait(), WAIT)
    await asyncio.sleep(0.2)
    await orchestrator.close()
    await asyncio.wait_for(task, WAIT)
    return events


def _lines(events: list[Any]) -> list[str]:
    return [e.text for e in events if isinstance(e, Notice)]


# --- A. Claude Code is given the server at launch ----------------------------------------------------------------


@HOW
def test_with_the_switch_on_claude_gets_the_server_with_only_its_two_tools_approved(run: Any, how: str,
                                                                                   tmp_path: Path) -> None:
    child = run()
    assert _abc_plain(how, "--claude-tools", "on") == 0
    server = child.server()
    assert server is not None
    assert server["command"] == sys.executable and server["args"] == ["-I", "-m", "agent_bridge.toolsvc"]
    assert server["alwaysLoad"] is True
    env = server["env"]
    folder = Path(env["ABC_TOOLS_SESSION_FILE"]).parent
    assert folder.parent == tmp_path / "state" / "tools" and launch.is_results_id(folder.name)
    assert env == {"ABC_TOOLS_ROOT": str(tmp_path / "project"), "ABC_TOOLS_OFFER": "inspect,recall",
                   "AGENT_BRIDGE_STATE_DIR": str(tmp_path / "state"),
                   "ABC_TOOLS_SESSION_FILE": str(folder / "session.txt"),
                   "ABC_TOOLS_DENY_FILE": str(folder / "deny.json")}
    assert child.allowed() == [TWO]  # one word, the two full names, nothing else approved
    assert "--strict-mcp-config" not in child.argv()  # beside the user's own servers
    assert not folder.exists()  # the launch's files go with the session


@HOW
@pytest.mark.parametrize("where", ["default", "settings", "flag", "all"])
def test_with_the_switch_off_nothing_of_the_server_is_sent(run: Any, how: str, where: str, tmp_path: Path,
                                                           capsys: pytest.CaptureFixture[str]) -> None:
    """Off is abc's default (the server is a trial): no server, no approval, none of its files, no line about it."""
    child = run(*([] if where == "all" else [_shell("cc_big", _big(), tool_use_id="toolu_off")]))
    if where == "settings":
        _settings(claude_tools="off")
        assert _abc_plain(how) == 0
    elif where == "flag":
        _settings(claude_tools="on")
        assert _abc_plain(how, "--claude-tools", "off") == 0
    elif where == "all":
        assert _abc_plain(how, "--claude-with", "all") == 0
    else:
        assert _abc_plain(how) == 0
    assert child.server() is None and child.allowed() == []
    assert not any("abc-tools" in word or "--mcp-config" in word for word in child.argv())
    tools = tmp_path / "state" / "tools"
    assert not tools.exists() or not any(tools.iterdir())
    assert "tool server" not in capsys.readouterr().err
    if where != "all" and how == "print":  # big results stay shortened, the note naming the file (no turn on screen)
        short = child.answers()["cc_big"]["response"]["hookSpecificOutput"]["updatedToolOutput"]["stdout"]
        note = next(line for line in short.splitlines() if line.startswith("[abc left out"))
        assert "recall" not in note and str(tmp_path / "state" / "results") in note


def test_the_flag_turns_the_server_on_over_the_settings_file(run: Any) -> None:
    child = run()
    _settings(claude_tools="off")
    assert _abc("print", "--claude-tools", "on") == 0
    assert child.server() is not None and child.allowed() == [TWO]


async def test_the_users_own_allowed_and_disallowed_tools_still_hold(tmp_path: Path,
                                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(tmp_path / "state"))
    child = Child(tmp_path, [])
    theirs = ("--allowedTools", "Bash(git:*)", "Read", "--disallowedTools=WebFetch",
              "--allowed-tools=--dangerously-skip-permissions")
    await _open(child.orchestrator(), SessionOptions(cwd=str(tmp_path), extra_args=theirs,
                                                     left_out=frozenset(settings.CLAUDE_PARTS),
                                                     tools_routes=frozenset({"claude"})))
    argv = child.argv()
    assert child.allowed() == [[*TWO, "Bash(git:*)", "Read", "--dangerously-skip-permissions"]]
    assert "--dangerously-skip-permissions" not in argv  # a value of theirs never becomes an argument
    disallowed = [word for word in argv if word.partition("=")[0] in claude.DISALLOWED_FLAGS]
    assert len(disallowed) == 1 and disallowed[0].endswith(",WebFetch")  # theirs still refuses it


async def test_nothing_after_a_double_dash_is_taken_as_a_flag(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(tmp_path / "state"))
    child = Child(tmp_path, [])
    theirs = ("--", "--allowedTools", "Bash", "--disallowedTools=Read")
    await _open(child.orchestrator(), SessionOptions(cwd=str(tmp_path), extra_args=theirs,
                                                     left_out=frozenset(settings.CLAUDE_PARTS),
                                                     tools_routes=frozenset({"claude"})))
    argv = child.argv()
    assert child.allowed() == [TWO]  # `Bash` after `--` approves nothing
    assert argv[-4:] == list(theirs)  # left as it was, at the end
    disallowed = [word for word in argv[:-4] if word.partition("=")[0] in claude.DISALLOWED_FLAGS]
    assert len(disallowed) == 1 and "Read" not in disallowed[0].split("=", 1)[1].split(",")


@pytest.mark.parametrize("theirs", [("--", "--mcp-config", "x.json"), ("--", "--strict-mcp-config")],
                         ids=["config", "strict"])
async def test_a_server_list_after_a_double_dash_does_not_keep_abcs_server_out(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, theirs: tuple[str, ...]) -> None:
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(tmp_path / "state"))
    child = Child(tmp_path, [])
    events = await _open(child.orchestrator(), SessionOptions(cwd=str(tmp_path), extra_args=theirs,
                                                              tools_routes=frozenset({"claude"})))
    assert child.server() is not None and child.allowed() == [TWO]
    assert not any("tool server" in text for text in _lines(events))


@pytest.mark.parametrize("theirs", [("--strict-mcp-config",), ("--mcp-config", "their-servers.json"),
                                    ('--mcp-config={"mcpServers":{}}',)],
                         ids=["strict", "file", "inline"])
async def test_the_users_own_mcp_config_means_abc_sends_neither_server_nor_approval(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, theirs: tuple[str, ...]) -> None:
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(tmp_path / "state"))
    child = Child(tmp_path, [])
    events = await _open(child.orchestrator(), SessionOptions(cwd=str(tmp_path), extra_args=theirs,
                                                              tools_routes=frozenset({"claude"})))
    assert child.server() is None and child.allowed() == []
    assert child.argv()[-len(theirs):] == list(theirs)
    [line] = [text for text in _lines(events) if "tool server" in text]
    assert line.startswith("abc's tool server is not given to this session: your own arguments")


@pytest.mark.parametrize("where", ["mcp.json", "claude.json", "claude.json-project", "managed-mcp", "managed-servers"])
def test_a_server_of_the_same_name_or_a_managed_mcp_file_means_no_server(
        run: Any, places: Places, tmp_path: Path, where: str, capsys: pytest.CaptureFixture[str]) -> None:
    child = run()
    theirs = {"mcpServers": {"abc-tools": {"type": "stdio", "command": "their-own"}}}
    if where == "mcp.json":
        _write(tmp_path / ".mcp.json", theirs)  # above the session's folder
    elif where == "claude.json":
        _write(places.config / ".claude.json", theirs)
    elif where == "claude.json-project":
        _write(places.home / ".claude.json", {"projects": {str(tmp_path / "project"): theirs}})
    elif where == "managed-mcp":
        _write(places.managed / "managed-mcp.json", {"mcpServers": {}})
    else:
        _write(places.managed / "managed-settings.json",
               {"managedMcpServers": {"abc-tools": {"type": "http", "url": "https://x.example/mcp"}}})
    assert _abc("print") == 0
    assert child.server() is None and child.allowed() == []
    err = capsys.readouterr().err
    assert "abc's tool server is not given to this session:" in err
    assert ("managed-mcp.json" in err) if where == "managed-mcp" else ("already configured" in err)


def test_only_the_tools_abc_approved_run_without_asking(run: Any) -> None:
    """As the real CLI does: a tool approved in advance runs without a `can_use_tool` request; any other is asked
    about, and with `-p` in a mode that asks, refused. Without abc's approval the stand-in asks for the two as well."""
    asks = [{"dir": "in", "msg": {"type": "control_request", "request_id": f"perm_{n}",
                                  "request": {"subtype": "can_use_tool", "tool_name": tool, "input": {},
                                              "tool_use_id": f"toolu_{n}"}}}
            for n, tool in enumerate([*TWO, "mcp__abc-tools__execute", "mcp__other-server__inspect",
                                      "mcp__abc_tools__recall"])]
    child = run(*asks)
    assert _abc("print", "--mode", "default") == 0
    assert child.ran() == TWO
    answers = child.answers()
    assert "perm_0" not in answers and "perm_1" not in answers
    for n in (2, 3, 4):
        assert answers[f"perm_{n}"]["response"]["behavior"] == "deny"


# --- A. the user's own permission rules -------------------------------------------------------------------------


def test_the_users_read_deny_rules_reach_the_servers_deny_file(run: Any, places: Places, tmp_path: Path) -> None:
    project = tmp_path / "project"
    _write(project / ".claude" / "settings.json", {"permissions": {"deny": ["Read(./secrets/**)", "Read(.env)"]}})
    _write(places.config / "settings.json", {"permissions": {"deny": ["Read(~/private/**)", "Read(/notes/**)"]}})
    _write(project / ".claude" / "settings.local.json", {"permissions": {"ask": ["Read(//c/data/x.txt)", "Bash"]}})
    child = run(SNAP)
    assert _abc("print") == 0
    [snap] = child.snaps()
    written = json.loads(snap["ABC_TOOLS_DENY_FILE"])
    assert written["off"] is None and written["refuse"] == []
    deny = written["patterns"]
    p = project.as_posix()
    assert sorted(deny) == sorted([f"{p}/secrets/**", f"{p}/**/.env", f"{places.home.as_posix()}/private/**",
                                   f"{places.config.as_posix()}/notes/**", "C:/data/x.txt"])
    assert child.allowed() == [TWO]  # every rule resolved: inspect is approved, and refuses what they match
    # The server, given that file, refuses what the rules match and reads the rest.
    (project / "secrets").mkdir()
    (project / "secrets" / "a.txt").write_text("hidden\n", encoding="utf-8")
    (project / "open.txt").write_text("shown\n", encoding="utf-8")
    server = child.server() or {}
    hidden = asyncio.run(_call(server, project, "inspect", {"requests": [{"path": "secrets/a.txt"}]},
                               session=FIRST, deny=deny))
    shown = asyncio.run(_call(server, project, "inspect", {"requests": [{"path": "open.txt"}]},
                              session=FIRST, deny=deny))
    assert "hidden" not in hidden and "shown" in shown


@pytest.mark.parametrize("case", ["project-not-json", "managed-not-json", "drop-in-not-json", "registry-not-json",
                                  "managed-slash-rule", "settings-flag-missing", "char-range", "negation",
                                  "dot-dot", "backslash", "drive-letter", "space-at-end", "brace",
                                  "device-gitdir", "unc-settings", "unc-commondir"])
async def test_a_source_that_cannot_be_read_or_a_rule_that_cannot_be_resolved_means_inspect_is_not_offered(
        tmp_path: Path, places: Places, monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(tmp_path / "state"))
    project = tmp_path / "project"
    project.mkdir()
    extra: tuple[str, ...] = ()
    if case == "project-not-json":
        _write(project / ".claude" / "settings.json", "{ not json")
    elif case == "managed-not-json":
        _write(places.managed / "managed-settings.json", "[1, 2")
    elif case == "drop-in-not-json":
        _write(places.managed / "managed-settings.d" / "10-team.json", "{")
    elif case == "registry-not-json":
        places.registry.append(("HKLM\\SOFTWARE\\Policies\\ClaudeCode", "{oops"))
    elif case == "managed-slash-rule":
        _write(places.managed / "managed-settings.json", {"permissions": {"deny": ["Read(/secrets/**)"]}})
    elif case == "settings-flag-missing":
        extra = ("--settings", str(tmp_path / "missing.json"))
    elif case == "device-gitdir":  # a `.git` file naming a device path: never looked up (no network either)
        _write(project / ".git", "gitdir: \\\\?\\C:\\nowhere\\.git\\worktrees\\x\n")
    elif case == "unc-settings":
        extra = ("--settings", "\\\\abc-no-such-host.invalid\\share\\settings.json")
    elif case == "unc-commondir":
        gitdir = tmp_path / "gitdir"
        _write(gitdir / "commondir", "//abc-no-such-host.invalid/share/.git\n")
        _write(project / ".git", f"gitdir: {gitdir}\n")
    else:
        rule = {"char-range": "Read([a-z]nstall.md)", "negation": "Read(!keep.txt)", "dot-dot": "Read(./a/../b)",
                "backslash": "Read(secrets\\a.txt)", "drive-letter": "Read(C:/data/x.txt)",
                "space-at-end": "Read(payroll.csv )", "brace": "Read(*.{csv,txt})"}[case]
        _write(project / ".claude" / "settings.json", {"permissions": {"deny": [rule]}})
    child = Child(tmp_path, [])
    events = await _open(child.orchestrator(), SessionOptions(cwd=str(project), extra_args=extra,
                                                              tools_routes=frozenset({"claude"})))
    server = child.server()
    assert server is not None and server["env"]["ABC_TOOLS_OFFER"] == "recall"  # inspect is not offered at all
    assert child.allowed() == [["mcp__abc-tools__recall"]]
    [line] = [text for text in _lines(events) if "inspect" in text]
    assert line.startswith("abc's inspect tool is not offered in this session:")


@pytest.mark.parametrize("rule,left", [("mcp__abc-tools__inspect", ["mcp__abc-tools__recall"]),
                                       ("mcp__abc-tools__recall", ["mcp__abc-tools__inspect"]),
                                       ("mcp__abc-tools", []), ("mcp__abc-tools__*", []), ("mcp__*", []),
                                       ("*", [])])
def test_a_users_rule_naming_one_of_the_tools_means_it_is_not_offered(
        run: Any, places: Places, rule: str, left: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    """In `abc -p`, which starts Claude Code with permissions skipped: a tool the user's rules name is not there at
    all, so nothing depends on Claude Code asking."""
    _write(places.config / "settings.json", {"permissions": {"ask" if rule.endswith("recall") else "deny": [rule]}})
    child = run()
    assert _abc("print") == 0
    assert "--dangerously-skip-permissions" in child.argv()
    assert child.allowed() == ([left] if left else [])
    server = child.server()
    if left:
        assert server is not None and server["env"]["ABC_TOOLS_OFFER"] == left[0].rsplit("__", 1)[1]
        assert "your Claude Code permission rules deny or ask about" in capsys.readouterr().err
    else:
        assert server is None
        assert "leave it no tool to offer" in capsys.readouterr().err


# --- A. the results id: the pointer file ---------------------------------------------------------------------------


def test_the_pointer_holds_the_session_id_and_follows_clear(run: Any, tmp_path: Path) -> None:
    """The server and the hook keep and recall under the same id, the session's own; after `/clear` both move to the
    new one: the new conversation cannot recall the old one's results, and the old one, opened again, can."""
    second = "11111111-2222-4333-8444-555555555555"
    child = run(SNAP, _shell("cc_one", _big(word="first"), tool_use_id="toolu_one"), _init(second),
                _of(second, _shell("cc_two", _big(word="second"), tool_use_id="toolu_two")), SNAP)
    assert _abc("print") == 0
    assert [snap["ABC_TOOLS_SESSION_FILE"] for snap in child.snaps()] == [FIRST, second]
    results = tmp_path / "state" / "results"
    assert (results / FIRST / "toolu_one.txt").is_file() and (results / second / "toolu_two.txt").is_file()
    server = child.server() or {}
    work = tmp_path / "project"
    there = asyncio.run(_call(server, work, "recall", {"id": "toolu_two", "start": 100, "end": 101}, session=second))
    assert "second line 100" in there
    gone = asyncio.run(_call(server, work, "recall", {"id": "toolu_one", "start": 100, "end": 101}, session=second))
    assert "first line 100" not in gone
    back = asyncio.run(_call(server, work, "recall", {"id": "toolu_one", "start": 100, "end": 101}, session=FIRST))
    assert "first line 100" in back


def test_with_continue_the_pointer_waits_for_the_session_id_claude_code_reports(run: Any) -> None:
    child = run(_shell("cc_small", "small\n"), SNAP, before_init=[SNAP])  # once abc has read the init
    assert _abc("print", "-c") == 0
    assert "--continue" in child.argv()
    assert [snap["ABC_TOOLS_SESSION_FILE"] for snap in child.snaps()] == ["", FIRST]


async def test_a_session_resumed_by_its_id_starts_with_that_id(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(tmp_path / "state"))
    resumed = "0b8f2f43-58c4-4b7e-9d0a-2f3c1b9e6a11"
    child = Child(tmp_path, [], before_init=[SNAP])
    orchestrator = child.orchestrator(bridge_state_dir=tmp_path / "bridge")
    await _open(orchestrator, SessionOptions(cwd=str(tmp_path), resume=resumed, tools_routes=frozenset({"claude"})))
    assert "--resume" in child.argv()
    assert orchestrator.results_session == resumed


@pytest.mark.parametrize("tools", ["on", "off"])
def test_abcs_own_inherited_tool_variables_never_reach_claude_code(run: Any, monkeypatch: pytest.MonkeyPatch,
                                                                   tools: str) -> None:
    for name in ("ABC_TOOLS_SESSION", "ABC_TOOLS_OFFER", "ABC_RESULTS_SESSION", "abc_tools_deny_file",
                 "ABC_RESULTS_LAUNCH"):
        monkeypatch.setenv(name, "inherited")
    child = run()
    assert _abc("print", "--claude-tools", tools) == 0
    names = {name.upper() for name in child.start()["env_names"]}
    assert not any(name.startswith("ABC_TOOLS_") or name.startswith("ABC_RESULTS_") for name in names)
    server = child.server()
    if server is not None:
        assert "ABC_TOOLS_SESSION" not in server["env"] and server["env"]["ABC_TOOLS_OFFER"] == "inspect,recall"


def test_a_relative_state_folder_is_made_absolute_once_for_abc_the_server_and_the_hooks(
        run: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", "rel-state")
    child = run(_shell("cc_big", _big()))
    assert _abc("print") == 0
    state = tmp_path / "project" / "rel-state"
    assert (child.server() or {})["env"]["AGENT_BRIDGE_STATE_DIR"] == str(state)
    assert (state / "results" / FIRST / "toolu_01big.txt").is_file()
    assert os.environ["AGENT_BRIDGE_STATE_DIR"] == str(state)


# --- B. big shell results on Claude Code -------------------------------------------------------------------------


def _big(lines: int = 400, word: str = "out") -> str:
    return "".join(f"{word} line {n}: some words to fill the line\n" for n in range(1, lines + 1))


def _shell(request_id: str, stdout: str, command: str = "pytest -q", *, stderr: str = "", tool: str = "Bash",
           event: str = "PostToolUse", tool_use_id: str = "toolu_01big", **response: Any) -> dict[str, Any]:
    output = {"stdout": stdout, "stderr": stderr, "interrupted": False, "isImage": False, "noOutputExpected": False,
              **response}
    return _hook_request(request_id, claude.RESULTS_HOOK, event, tool_name=tool, tool_input={"command": command},
                         tool_response=output, tool_use_id=tool_use_id)


def _of(session_id: str, request: dict[str, Any]) -> dict[str, Any]:
    """`request` as Claude Code sends it in the conversation `session_id` (its hook input names that session)."""
    request["msg"]["request"]["input"]["session_id"] = session_id
    return request


def _stored(tmp_path: Path) -> list[Path]:
    root = tmp_path / "state" / "results"
    return sorted(p for p in root.rglob("*.txt")) if root.exists() else []


def _hook_counts(tmp_path: Path) -> list[dict[str, Any]]:
    path = tmp_path / "state" / "results" / "counts.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


async def _call(server: dict[str, Any], cwd: Path, tool: str, arguments: dict[str, Any], *, session: Any,
                deny: list[str] | None = None) -> str:
    """One call through the real server, started as the CLI would start it from abc's config, with the launch's files
    as abc keeps them while the session runs (the pointer holding `session`); `session=...`: the files as abc has
    them now, untouched (the session still running)."""
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("ABC_")}
    files = server["env"]
    if session is not ...:
        for key, text in (("ABC_TOOLS_SESSION_FILE", session or ""), ("ABC_TOOLS_DENY_FILE", json.dumps(deny or []))):
            Path(files[key]).parent.mkdir(parents=True, exist_ok=True)
            launch.write_newest(Path(files[key]), text)  # the newest value, as abc writes one
    params = StdioServerParameters(command=server["command"], args=server["args"], env={**env, **files},
                                   cwd=str(cwd))
    async with stdio_client(params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as client:
            await client.initialize()
            listed = await client.list_tools()
            assert sorted(t.name for t in listed.tools) == sorted(files["ABC_TOOLS_OFFER"].split(","))
            result = await client.call_tool(tool, arguments)
            return "\n".join(part.text for part in result.content if part.type == "text")


@HOW
def test_by_default_initialize_registers_the_results_hook_for_both_shells(run: Any, how: str) -> None:
    child = run()
    assert _abc(how) == 0
    assert child.hooks()["PostToolUse"] == [{"matcher": "Bash", "hookCallbackIds": [claude.RESULTS_HOOK]},
                                            {"matcher": "PowerShell", "hookCallbackIds": [claude.RESULTS_HOOK]}]
    assert "PostToolUseFailure" not in child.hooks()  # a failed command never reaches abc's hook: it comes whole


@HOW
@pytest.mark.parametrize("where", ["settings", "flag", "all"])
def test_with_the_results_switch_off_no_results_hook_is_registered(run: Any, how: str, where: str) -> None:
    child = run()
    if where == "settings":
        _settings(claude_results="whole")
        assert _abc(how) == 0
    elif where == "flag":
        assert _abc(how, "--claude-results", "whole") == 0
    else:
        _settings(claude_start={"all": True})
        assert _abc(how) == 0
    assert "PostToolUse" not in (child.hooks() or {})


@pytest.mark.parametrize("shell", ["Bash", "PowerShell"])
def test_a_big_result_is_kept_and_recall_through_the_server_brings_back_a_left_out_line(run: Any, shell: str,
                                                                                       tmp_path: Path) -> None:
    """In `abc -p`: the screen's stand-in sends no message, so no turn runs there."""
    text = _big()
    child = run(_shell("cc_big", text, tool=shell))
    assert _abc("print") == 0
    answer = child.answers()["cc_big"]
    assert answer["subtype"] == "success"
    output = answer["response"]["hookSpecificOutput"]
    assert output["hookEventName"] == "PostToolUse"
    replaced = output["updatedToolOutput"]
    assert replaced["stderr"] == "" and replaced["interrupted"] is False  # the rest of the result as it was
    short = replaced["stdout"]
    assert len(short) < 3000 and short.startswith("out line 1:") and short.endswith("out line 400: some words to "
                                                                                   "fill the line\n")
    [stored] = _stored(tmp_path)
    assert stored == tmp_path / "state" / "results" / child.session_id / "toolu_01big.txt"
    assert stored.read_bytes().decode("utf-8") == text
    note = next(line for line in short.splitlines() if line.startswith("[abc left out"))
    assert 'recall(id="toolu_01big", start=' in note and str(stored) not in note
    first, last = (int(n) for n in note.split("start=")[1].split(")")[0].replace(" end=", "").split(","))
    assert f"out line {first}:" not in short and f"out line {last}:" not in short
    back = asyncio.run(_call(child.server() or {}, tmp_path / "project", "recall",
                             {"id": "toolu_01big", "start": first, "end": last}, session=FIRST))
    assert f"out line {first}: some words" in back and f"out line {last}: some words" in back
    [counts] = _hook_counts(tmp_path)
    assert counts["shortened"] is True and counts["whole"] == len(text) and counts["sent"] == len(short)
    assert counts["session"] == child.session_id and "out line" not in json.dumps(counts)


@pytest.mark.parametrize("how", ["server-off", "recall-denied"])
def test_without_a_connected_recall_the_note_names_the_file(run: Any, places: Places, tmp_path: Path,
                                                            how: str) -> None:
    child = run(_shell("cc_big", _big()))
    if how == "server-off":
        assert _abc("print", "--claude-tools", "off") == 0
    else:
        _write(places.config / "settings.json", {"permissions": {"deny": ["mcp__abc-tools__recall"]}})
        assert _abc("print") == 0
    short = child.answers()["cc_big"]["response"]["hookSpecificOutput"]["updatedToolOutput"]["stdout"]
    [stored] = _stored(tmp_path)
    assert f"The whole output is in {stored}" in short and "recall" not in short


def test_stderr_is_kept_after_stdout_and_its_end_is_shown(run: Any, tmp_path: Path) -> None:
    child = run(_shell("cc_err", _big(), stderr="warning: something deprecated\nfinal error line\n"))
    assert _abc("print") == 0
    replaced = child.answers()["cc_err"]["response"]["hookSpecificOutput"]["updatedToolOutput"]
    assert replaced["stderr"] == "" and replaced["stdout"].endswith("[stderr]\nwarning: something deprecated\n"
                                                                    "final error line\n")
    [stored] = _stored(tmp_path)
    assert stored.read_text(encoding="utf-8") == _big() + "[stderr]\nwarning: something deprecated\nfinal error line\n"


@pytest.mark.parametrize("request_", [
    _shell("cc_x", "a small result\n"),
    _shell("cc_x", _big(), "cat src/big_module.py"),
    _shell("cc_x", _big(), "cat < big.txt"),
    _shell("cc_x", _big(), "Get-Content big.log | Select-Object -First 400", tool="PowerShell"),
    _shell("cc_x", _big(), event="PostToolUseFailure"),
    _shell("cc_x", _big(), interrupted=True),
    _shell("cc_x", _big(), isImage=True),
    _shell("cc_x", _big(), tool="Read"),
], ids=["small", "reads-a-file", "input-from-a-file", "powershell-reads-a-file", "failed-command", "interrupted",
        "image", "other-tool"])
def test_what_is_not_a_big_finished_shell_result_goes_whole(run: Any, tmp_path: Path, request_: dict[str, Any],
                                                            capsys: pytest.CaptureFixture[str]) -> None:
    child = run(request_)
    assert _abc("print") == 0
    assert child.answers()["cc_x"] == {"subtype": "success", "request_id": "cc_x", "response": {}}
    assert _stored(tmp_path) == []
    assert "Walnut trees" in capsys.readouterr().out  # the run went on to its answer


def test_a_hook_that_breaks_lets_the_result_through_whole_and_the_session_goes_on(
        run: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / "results").write_text("a file where the folder would be", encoding="utf-8")
    child = run(_shell("cc_big", _big()))
    assert _abc("print") == 0
    assert child.answers()["cc_big"] == {"subtype": "success", "request_id": "cc_big", "response": {}}
    assert "Walnut trees" in capsys.readouterr().out


def _junction(link: Path, target: Path) -> None:
    link.parent.mkdir(parents=True, exist_ok=True)
    target.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)
    else:
        link.symlink_to(target, target_is_directory=True)


def test_a_counts_line_still_being_written_at_the_end_is_kept(run: Any, tmp_path: Path,
                                                               monkeypatch: pytest.MonkeyPatch) -> None:
    """A slow disk: the hook's counts line is still being written when `abc -p` ends; abc waits for it, briefly."""
    real = big_results.count_line

    def slow(*args: Any, **kwargs: Any) -> Any:
        time.sleep(0.8)
        return real(*args, **kwargs)

    monkeypatch.setattr(big_results, "count_line", slow)
    run(_shell("cc_big", _big()))
    assert _abc("print") == 0
    [counts] = _hook_counts(tmp_path)
    assert counts["shortened"] is True


def test_a_session_folder_that_is_a_junction_is_refused_and_the_result_goes_whole(run: Any, tmp_path: Path) -> None:
    other = tmp_path / "state" / "results" / "99999999-9999-4999-8999-999999999999"
    _junction(tmp_path / "state" / "results" / FIRST, other)
    child = run(_shell("cc_big", _big()))
    assert _abc("print") == 0
    assert child.answers()["cc_big"]["response"] == {}
    assert list(other.iterdir()) == []  # nothing written into the other session's folder


def test_the_codex_hook_refuses_a_session_folder_that_is_a_junction(tmp_path: Path) -> None:
    given = _given(_big())
    other = tmp_path / "state" / "results" / "99999999-9999-4999-8999-999999999999"
    _junction(tmp_path / "state" / "results" / given["session_id"], other)
    done = _run_hook(tmp_path, given)
    assert done.stdout == b"" and list(other.iterdir()) == []


def test_a_slow_hook_lets_the_result_through_whole_and_never_holds_the_session(
        run: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """While the hook's work is stuck (a slow disk, here a pause), an approval that comes next is answered at once,
    and past the deadline the result goes whole, with no counts line saying it was shortened."""
    monkeypatch.setattr(claude, "RESULTS_DEADLINE", 1.0)
    real = big_results.claude_answer

    def stuck(*args: Any, **kwargs: Any) -> Any:
        time.sleep(4)
        return real(*args, **kwargs)

    monkeypatch.setattr(big_results, "claude_answer", stuck)
    ask = {"dir": "in", "msg": {"type": "control_request", "request_id": "perm_x",
                                "request": {"subtype": "can_use_tool", "tool_name": "WebFetch", "input": {},
                                            "tool_use_id": "toolu_x"}}}
    hook = _shell("cc_big", _big())
    child = Child(tmp_path, [], at="init")
    steps_file = Path(child.command[2])
    steps = [json.loads(line) for line in steps_file.read_text(encoding="utf-8").splitlines()]
    init = next(i for i, s in enumerate(steps) if s["dir"] == "in" and s["msg"].get("subtype") == "init")
    steps[init + 1:init + 1] = [hook, ask, ANSWER, ANSWER]
    steps_file.write_text("".join(json.dumps(s) + "\n" for s in steps), encoding="utf-8")
    (tmp_path / "project").mkdir(exist_ok=True)
    monkeypatch.chdir(tmp_path / "project")
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(app_module, "ChatApp", _Screen)
    monkeypatch.setattr(cli, "textual_available", lambda: True)
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (child.orchestrator(), None))
    started = time.monotonic()
    assert _abc("print", "--mode", "default") == 0
    order = [m["response"]["request_id"] for m in child.written() if m.get("type") == "control_response"]
    assert order.index("perm_x") < order.index("cc_big")  # the approval was not held behind the hook
    assert child.answers()["cc_big"]["response"] == {}
    assert not any(line.get("shortened") for line in _hook_counts(tmp_path))
    assert time.monotonic() - started < 4  # abc's exit is not held by the stuck work


# --- A. Codex is given the server in its thread config -----------------------------------------------------------


@HOW
def test_with_the_switch_on_codex_threads_get_the_server_beside_the_bridges(route_codex: Any, how: str,
                                                                            tmp_path: Path) -> None:
    codex = route_codex(_codex_fixture(None))
    assert _abc_codex(how, "--codex-tools", "on", "--codex-results", "whole") == 0
    [params] = [m["params"] for m in codex.written() if m.get("method") == "thread/start"]
    servers = params["config"]["mcp_servers"]
    assert "agent-bridge" in servers
    tools = servers["abc-tools"]
    assert tools["command"] == sys.executable and tools["args"] == ["-I", "-m", "agent_bridge.toolsvc"]
    assert tools["tools"] == {"inspect": {"approval_mode": "approve"}, "recall": {"approval_mode": "approve"}}
    env = tools["env"]
    folder = Path(env["ABC_TOOLS_SESSION_FILE"]).parent
    assert env == {"ABC_TOOLS_ROOT": os.getcwd(), "ABC_TOOLS_OFFER": "inspect,recall",
                   "AGENT_BRIDGE_STATE_DIR": str(tmp_path / "state"),
                   "ABC_TOOLS_SESSION_FILE": str(folder / "session.txt"),
                   "ABC_TOOLS_DENY_FILE": str(folder / "deny.json")}
    assert launch.LAUNCH_ENV in codex.env_names()  # the hook is told the launch's folder
    assert not any("abc-tools" in word for word in codex.argv())  # nothing at launch, nothing in Codex's config


@HOW
@pytest.mark.parametrize("where", ["default", "settings", "flag"])
def test_with_the_codex_switch_off_nothing_of_the_server_is_sent(route_codex: Any, how: str, where: str,
                                                                 monkeypatch: pytest.MonkeyPatch,
                                                                 tmp_path: Path) -> None:
    """Off is abc's default (the server is a trial): no server in the thread, none of its files."""
    monkeypatch.setenv("ABC_RESULTS_LAUNCH", "inherited")
    monkeypatch.setenv("ABC_RESULTS_SESSION", "inherited")
    codex = route_codex(_codex_fixture(None))
    if where == "settings":
        _settings(default_agent="codex", codex_tools="off", codex_results="whole")
        assert _abc_codex(how) == 0
    elif where == "flag":
        _settings(default_agent="codex", codex_tools="on", codex_results="whole")
        assert _abc_codex(how, "--codex-tools", "off") == 0
    else:
        assert _abc_codex(how, "--codex-results", "whole") == 0
    tools = tmp_path / "state" / "tools"
    assert not tools.exists() or not any(tools.iterdir())
    [params] = [m["params"] for m in codex.written() if m.get("method") == "thread/start"]
    assert "abc-tools" not in params["config"]["mcp_servers"]
    names = {name.upper() for name in codex.env_names()}
    assert launch.LAUNCH_ENV not in names and launch.RESULTS_ENV not in names  # nothing inherited passes on


def _status(steps: list[dict[str, Any]], status: str) -> list[dict[str, Any]]:
    """`steps` with Codex reporting abc-tools' start-up for the fixture's thread right after its `thread/start`."""
    at = _reply_to(steps, "thread/start")
    thread = steps[at]["msg"]["result"]["thread"]["id"]
    line = {"dir": "in", "msg": {"method": "mcpServer/startupStatus/updated",
                                 "params": {"threadId": thread, "name": "abc-tools", "status": status, "error": None}}}
    return steps[:at + 1] + [line] + steps[at + 1:]


@pytest.mark.parametrize("status", ["ready", "failed", None])
async def test_the_codex_pointer_is_the_thread_id_and_recall_is_marked_only_once_ready(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: str | None) -> None:
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(tmp_path / "state"))
    steps = _codex_steps("stream")
    s = Session(tmp_path, _status(steps, status) if status else steps)
    await s.ready(tools_routes=frozenset({"codex"}))
    await asyncio.sleep(0.3)
    env = s.params("thread/start")[0]["config"]["mcp_servers"]["abc-tools"]["env"]
    folder = Path(env["ABC_TOOLS_SESSION_FILE"]).parent
    assert launch.newest(Path(env["ABC_TOOLS_SESSION_FILE"])).read_text(encoding="utf-8") == \
        "00000000-0000-7000-8000-000000000002"
    assert launch.newest(Path(env["ABC_TOOLS_DENY_FILE"])).read_text(encoding="utf-8") == "[]"
    assert (folder / launch.RECALL_FLAG).is_file() is (status == "ready")
    await s.close()
    assert not folder.exists()


async def test_the_codex_pointer_follows_a_switch_to_another_thread(tmp_path: Path,
                                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    from test_chat_codex_sessions import A, B, Switch, _is_ready

    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(tmp_path / "state"))
    sw = Switch()
    s = Session(tmp_path, sw.start + sw.fresh + sw.unsubscribe + sw.turn_b)
    await s.ready(tools_routes=frozenset({"codex"}))
    pointer = Path(s.params("thread/start")[0]["config"]["mcp_servers"]["abc-tools"]["env"]["ABC_TOOLS_SESSION_FILE"])
    await s.turn("Reply with the single word alpha.")
    assert launch.newest(pointer).read_text(encoding="utf-8") == A
    await s.orch.new_session()
    await s.until(_is_ready(B))
    assert launch.newest(pointer).read_text(encoding="utf-8") == B
    await s.close()


async def test_a_thread_refused_for_the_bridges_entry_is_opened_again_with_the_server(tmp_path: Path) -> None:
    s = Session(tmp_path, _refused_thread_start(None))
    await s.ready(tools_routes=frozenset({"codex"}))
    first, again = s.params("thread/start")
    assert set(first["config"]["mcp_servers"]) == {"agent-bridge", "abc-tools"}
    assert set(again["config"]["mcp_servers"]) == {"abc-tools"}
    assert again["config"]["mcp_servers"]["abc-tools"] == first["config"]["mcp_servers"]["abc-tools"]
    await s.close()


def _refused_twice(messages: list[str]) -> list[dict[str, Any]]:
    """`stream` with its `thread/start` refused once for each of `messages`, then the captured reply."""
    steps = _codex_steps("stream")
    ask = next(i for i, s in enumerate(steps) if s["dir"] == "out" and s["msg"].get("method") == "thread/start")
    reply = _reply_to(steps, "thread/start")
    out: list[dict[str, Any]] = steps[:ask + 1]
    last = steps[ask]["msg"]["id"]
    for n, message in enumerate(messages):
        out.append({"dir": "in", "msg": {"id": last, "error": {"code": -32600, "message": message}}})
        again = copy.deepcopy(steps[ask])
        again["msg"]["id"] = last = 7001 + n
        out.append(again)
    answered = copy.deepcopy(steps[reply])
    answered["msg"]["id"] = last
    return out + steps[ask + 1:reply] + [answered] + steps[reply + 1:]


@pytest.mark.parametrize("messages,left", [
    (["failed to load configuration: invalid transport\nin `mcp_servers.abc-tools`\n"], {"agent-bridge"}),
    (["failed to load configuration: invalid transport\nin `mcp_servers.agent-bridge`\n",
      "failed to load configuration: invalid transport\nin `mcp_servers.abc-tools`\n"], None),
], ids=["tools-named", "bridge-then-tools"])
async def test_a_thread_refused_for_abcs_entry_starts_without_it(tmp_path: Path, messages: list[str],
                                                                 left: set[str] | None) -> None:
    s = Session(tmp_path, _refused_twice(messages))
    await s.ready(tools_routes=frozenset({"codex"}))
    sent = s.params("thread/start")
    assert len(sent) == len(messages) + 1
    last = sent[-1].get("config", {}).get("mcp_servers")
    assert (set(last) if last else None) == left
    await s.until(lambda e: isinstance(e, Notice) and "tool server" in e.text, timeout=5)  # sent after ready
    lines = [e.text for e in s.events if isinstance(e, Notice)]
    assert any(text.startswith("abc's tool server is not given to this session: Codex refused") for text in lines)
    await s.close()


async def test_an_abc_tools_server_in_the_users_codex_config_means_none_is_sent(
        tmp_path: Path, places: Places, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(tmp_path / "state"))
    _write(places.codex_home / "config.toml", '[mcp_servers.abc-tools]\nurl = "https://x.example/mcp"\n')
    s = Session(tmp_path, "stream")
    await s.ready(tools_routes=frozenset({"codex"}))
    assert "abc-tools" not in s.params("thread/start")[0]["config"]["mcp_servers"]
    await s.until(lambda e: isinstance(e, Notice) and "tool server" in e.text, timeout=5)  # sent after ready
    lines = [e.text for e in s.events if isinstance(e, Notice)]
    assert any("already configured in" in text and "config.toml" in text for text in lines)
    await s.close()


async def test_the_nvidia_route_is_never_given_the_server(tmp_path: Path) -> None:
    from test_chat_nvidia import NvSession
    from test_chat_nvidia import _steps as _nv_steps

    s = NvSession(tmp_path, _nv_steps("kids")[:10])
    await s.ready(tools_routes=frozenset({"codex", "claude"}))
    await s.close()
    assert "abc-tools" not in json.dumps(s.wire) and "abc-tools" not in s.log.read_text(encoding="utf-8")


@pytest.fixture
def route_codex(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(app_module, "ChatApp", _CodexScreen)
    monkeypatch.setattr(cli, "textual_available", lambda: True)

    def play(steps: list[dict[str, Any]]) -> Any:
        stand_in = _CodexStandIn(tmp_path, steps)
        monkeypatch.setattr(cli, "load_orchestrator", lambda name: (CodexOrchestrator(command=stand_in.command), None))
        return stand_in

    return play


class _CodexStandIn:
    def __init__(self, tmp_path: Path, steps: list[dict[str, Any]]) -> None:
        from test_chat_codex_big_results import Codex

        self._codex = Codex(tmp_path, steps)
        self.command = self._codex.command

    def rows(self) -> list[dict[str, Any]]:
        return self._codex.rows()

    def argv(self) -> list[str]:
        return self._codex.argv()

    def written(self) -> list[dict[str, Any]]:
        return [r["msg"] for r in self.rows() if r["k"] == "recv"]

    def env_names(self) -> list[str]:
        [start] = [r for r in self.rows() if r["k"] == "start"]
        return start["env_names"]


from test_chat_codex_big_results import _Screen as _CodexScreen  # noqa: E402

# --- B. the Codex hook -------------------------------------------------------------------------------------------


def _launch_files(tmp_path: Path, pointer: str, ready: bool) -> launch.LaunchFiles:
    files = launch.LaunchFiles(tmp_path / "state")
    files.point(pointer)
    files.write_deny([])
    files.mark_recall(ready)
    return files


@pytest.mark.parametrize("case", ["ready", "not-ready", "other-thread", "no-launch"])
def test_the_codex_hook_keeps_its_result_under_codexs_session_and_names_recall_only_when_ready(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    text = "".join(f"line {n} of the output, some words to fill it\r\n" for n in range(1, 401))
    given = _given(text, tool_use_id="call_abc")
    session = given["session_id"]
    if case != "no-launch":
        pointer = session if case != "other-thread" else str(uuid.uuid4())
        files = _launch_files(tmp_path, pointer, ready=case != "not-ready")
        monkeypatch.setenv(launch.LAUNCH_ENV, str(files.folder))
    done = _run_hook(tmp_path, given)
    short = json.loads(done.stdout)["reason"]
    stored = tmp_path / "state" / "results" / session / "call_abc.txt"
    assert stored.read_bytes().decode("utf-8") == text
    note = next(line for line in short.splitlines() if line.startswith("[abc left out"))
    if case != "ready":
        assert str(stored) in note and "recall" not in note
        return
    assert 'recall(id="call_abc", start=' in note and str(stored) not in note
    first, last = (int(n) for n in note.split("start=")[1].split(")")[0].replace(" end=", "").split(","))
    work = tmp_path / "work"
    server = {"command": sys.executable, "args": ["-I", "-m", "agent_bridge.toolsvc"],
              "env": launch.server_env(str(work), files)}  # the launch's own files, as abc left them
    back = asyncio.run(_call(server, work, "recall", {"id": "call_abc", "start": first, "end": last},
                             session=...))
    assert f"{first}: line {first} of the output" in back and f"{last}: line {last} of the output" in back
    [counts] = [json.loads(line) for line in (tmp_path / "state" / "results" / "counts.jsonl").read_text(
        encoding="utf-8").splitlines()]
    assert counts["session"] == session  # Codex's own id: the tracing record's join holds


# --- C. recorded and shown ---------------------------------------------------------------------------------------


def test_shortened_results_and_tool_calls_reach_the_record_and_both_views(run: Any, tmp_path: Path) -> None:
    state = tmp_path / "state"
    state.mkdir()
    trace.apply_migrations(state)
    (tmp_path / "project" / "module.py").write_text("".join(f"def f{n}():\n    return {n}\n" for n in range(500)),
                                                     encoding="utf-8")
    child = run(_shell("cc_big", _big()))
    assert _abc("print") == 0
    server = child.server() or {}
    project = tmp_path / "project"
    asyncio.run(_call(server, project, "inspect", {"requests": [{"path": "module.py", "start": 1, "end": 10}]},
                      session=FIRST))
    asyncio.run(_call(server, project, "recall", {"id": "toolu_01big", "start": 100, "end": 120}, session=FIRST))
    assert trace.fold(state) > 0
    rows = trace.read_rows(state) or []
    names = [(r.name, r.session_id) for r in rows if r.kind == "mechanism"]
    sid = child.session_id
    assert ("big_result", sid) in names and ("tool_inspect", sid) in names and ("tool_recall", sid) in names
    assert ("big_result_fetch", sid) in names
    inspect_row = next(r for r in rows if r.name == "tool_inspect")
    assert inspect_row.counts["whole"] > inspect_row.counts["returned"] > 0
    for row in rows:
        assert "module.py" not in json.dumps(row.counts) and "toolu" not in json.dumps(row.counts)
    own = [r for r in rows if (r.kind, r.name) not in trace.FOLDED_NAMES]
    view = " ".join(" ".join(trace.usage_lines(state, sid, own)).split())
    assert "Tools: inspect called once" in view and "recall called once, 1 of them" in view
    assert "Big results: 1 shortened" in view and "1 of them read again later" in view
    whole = " ".join(" ".join(trace.doctor_lines(state)).split())
    assert "Tools: inspect called once" in whole and "1 of them read again later" in whole


async def test_usage_on_the_screen_counts_the_tool_calls_of_the_conversation_it_shows(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The screen as abc opens it, its record attached as abc attaches it: after `/clear` in the turn, a call of the
    server (which reads abc's pointer itself) is counted in the new conversation's `/usage`."""
    from test_chat_app import SIZE, rows, started, wait_until

    from agent_bridge.chat.transcript import UsageRow

    state = tmp_path / "state"
    state.mkdir()
    trace.apply_migrations(state)
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(state))
    work = tmp_path / "project"
    work.mkdir()
    (work / "notes.txt").write_text("".join(f"note {n}\n" for n in range(2000)), encoding="utf-8")
    second = "11111111-2222-4333-8444-555555555555"
    child = Child(tmp_path, [_init(second)])
    orchestrator = child.orchestrator()
    options = SessionOptions(cwd=str(work), tools_routes=frozenset({"claude"}))
    app = app_module.ChatApp(orchestrator, options, tick=0.02)
    app.trace = trace.SessionTrace(state, route="claude", options=options)
    app.trace.attach(orchestrator)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"hello", "enter")
        await wait_until(pilot, lambda: app.trace.session_id == second and orchestrator.results_session == second)
        await asyncio.sleep(0.5)
        await _call(child.server() or {}, work, "inspect", {"requests": [{"path": "notes.txt", "find": "note 1999"}]},
                    session=...)
        await pilot.press(*"/usage", "enter")
        await wait_until(pilot, lambda: any("Model calls" in r.text for r in rows(app, UsageRow)))
        await asyncio.sleep(0.5)
        text = " ".join(rows(app, UsageRow)[-1].text.split())
        assert "Tools: inspect called once (1 look)" in text


def test_a_shortening_is_credited_only_to_the_model_calls_after_it(run: Any, tmp_path: Path) -> None:
    """The hook's result comes after the turn's first model call: the four calls Claude Code starts after it are
    credited with it, the first is not."""
    state = tmp_path / "state"
    state.mkdir()
    trace.apply_migrations(state)
    later = [{"dir": "in", "msg": {"type": "assistant", "parent_tool_use_id": None, "session_id": FIRST,
                                   "message": {"id": f"msg_after_{n}", "model": "claude-haiku-5-5", "role": "assistant",
                                               "type": "message", "content": [{"type": "text", "text": "."}],
                                               "usage": {"input_tokens": 1, "output_tokens": 1}}}}
             for n in range(4)]
    child = run(_shell("cc_big", _big()), {"dir": "sleep", "s": 1.6}, *later, at="call")
    assert _abc("print") == 0
    trace.fold(state)
    rows = trace.read_rows(state) or []
    [big] = [r for r in rows if r.name == "big_result"]
    kept_out = (big.counts["whole"] - big.counts["sent"]) / trace.CHARS_PER_TOKEN
    whole = " ".join(" ".join(trace.doctor_lines(state)).split())
    assert f"about {trace._n(kept_out * 4)} over the calls after them" in whole
    assert child.session_id == FIRST


def test_a_read_again_is_matched_within_its_session(tmp_path: Path) -> None:
    """Two sessions keep results under the same name (the same number); a read of one session's is not counted as
    a read of the other's."""
    state = tmp_path / "state"
    state.mkdir()
    trace.apply_migrations(state)
    one, two = str(uuid.uuid4()), str(uuid.uuid4())
    for session in (one, two):
        given = _given(_big(), tool_use_id="exec-same")
        given["session_id"] = session
        _run_hook(tmp_path, given, state=state)
    again = _given("small\n", command=f"rg line {state / 'results' / one / 'exec-same.txt'}", tool_use_id="exec-2")
    again["session_id"] = one
    _run_hook(tmp_path, again, state=state)
    now = time.time() - 100
    trace.write(state, [trace.Row("session", "start", {"resumed": 0, "run": n}, session_id=session, ts=now)
                        for n, session in enumerate((one, two))])
    trace.fold(state)
    whole = " ".join(" ".join(trace.doctor_lines(state)).split())
    assert "Big results: 2 shortened" in whole and "1 of them read again later" in whole


def test_the_usage_view_shows_this_runs_counts_only(run: Any, tmp_path: Path) -> None:
    """A session's earlier run kept a result; the view of a later run of it does not count it."""
    state = tmp_path / "state"
    state.mkdir()
    trace.apply_migrations(state)
    child = run(_shell("cc_big", _big()))
    assert _abc("print") == 0
    [line] = _hook_counts(tmp_path)
    kept_in = line["launch"]  # the window that kept the result: its rows carry this number, as the trace stamps them
    trace.fold(state)
    time.sleep(1.1)
    other = launch.launch_key(str(uuid.uuid4()))  # a later run is another launch of abc
    later = [trace.Row("session", "start", {"resumed": 1, "run": 2, "launch": other}, session_id=FIRST,
                       ts=time.time())]
    view = " ".join(" ".join(trace.usage_lines(state, FIRST, later)).split())
    assert "Big results" not in view
    earlier = [trace.Row("session", "start", {"resumed": 0, "run": 1, "launch": kept_in}, session_id=FIRST,
                         ts=time.time() - 60)]
    assert "Big results: 1 shortened" in " ".join(" ".join(trace.usage_lines(state, FIRST, earlier)).split())
    assert child.session_id == FIRST


def test_a_model_name_that_is_a_path_is_refused(tmp_path: Path) -> None:
    for route, model in (("codex", "private/plan.txt"), ("codex", "notes/x"), ("claude", "a/b"),
                         ("agy", "secrets.env")):
        with pytest.raises(trace.Refused):
            trace.check(trace.Row("usage", "turn", {"calls": 1}, route=route, model=model))
    trace.check(trace.Row("usage", "turn", {"calls": 1}, route="codex", model="gpt-6-luna"))
    trace.check(trace.Row("usage", "turn", {"calls": 1}, route="nvidia", model="nvidia/nemotron-3.1"))


def test_doctor_says_per_route_whether_the_server_and_each_hook_are_on(tmp_path: Path, places: Places,
                                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    """By default the server is off (a trial): one row says so and how to turn it on, nothing else names it."""
    from test_chat_doctor import _doctor

    from agent_bridge.chat import doctor

    home = tmp_path / "home2"
    home.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    _write(project / ".claude" / "settings.json", "{ broken")
    code, lines = _doctor(home, json_out=False)
    text = "\n".join(lines)
    assert "Claude Code: big shell results hook on; sub-agent adviser hook on" in text
    assert "Codex: big command results hook on" in text
    [row] = [line for line in lines if "tool server" in line]
    assert "off on Claude Code and Codex" in row and "`--claude-tools on`" in row and "`codex_tools`" in row
    assert "in this folder" not in text and "inspect" not in text
    path = home / "state" / "chat" / settings.FILE_NAME
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"claude_tools": "on", "codex_tools": "on"}), encoding="utf-8")
    code, lines = _doctor(home, json_out=False)
    text = " ".join(" ".join(lines).split())
    assert f"Claude Code: {doctor.SERVER_ON}; big shell results hook on; sub-agent adviser hook on" in text
    assert f"Codex: {doctor.SERVER_ON}; big command results hook on" in text
    assert "Claude Code, in this folder: abc's inspect tool is not offered in this session:" in text
    assert "a trial): off" not in text
    path.write_text(json.dumps({"codex_tools": "on", "claude_results": "whole"}), encoding="utf-8")
    code, lines = _doctor(home, json_out=False)
    text = "\n".join(lines)
    assert "Claude Code: big shell results hook off" in text
    [row] = [line for line in lines if "a trial): off" in line]
    assert "off on Claude Code;" in row and "`--codex-tools on`" not in row


def test_a_switch_value_of_the_wrong_type_is_left_out_with_one_line(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"claude_tools": True, "codex_tools": "maybe", "claude_results": "short"}),
                    encoding="utf-8")
    loaded = settings.load_settings(path)
    assert loaded.claude_tools is None and loaded.codex_tools is None and loaded.claude_results == "short"
    assert loaded.problem is not None and "claude_tools, codex_tools" in loaded.problem

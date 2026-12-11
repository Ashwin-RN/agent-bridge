"""The Claude Code route's `/mcp add` and `/mcp remove` (contract rule 16): the running session asked for its servers
with `mcp_status`, and Claude Code's own `claude mcp add-json` (the entry on its input) and `claude mcp remove` run as
side processes. Every program is a stand-in (`mcp_standin.py` over `chat_standin.py`); no real CLI starts."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import pytest
from test_chat_claude import STANDIN, Session, _ready, _steps

from agent_bridge.chat import claude as claude_mod
from agent_bridge.chat import mcp_edit
from agent_bridge.chat.contract import (
    Busy,
    CallFailed,
    McpChange,
    McpChanged,
    McpChangeReady,
    OrchestratorError,
    SessionEnded,
    TurnStarted,
)
from agent_bridge.process_control import is_pid_alive

MCP_STANDIN = Path(__file__).parent / "mcp_standin.py"
SECRET = "s3cret-token-value"
ADD = McpChange("add", "probe", command="npx", args=("-y", "@scope/pkg"), env=(("TOKEN", SECRET),))
HTTP = McpChange("add", "web", url=f"https://example.test/mcp?key={SECRET}", headers=(("Authorization", "Bearer hdr"),))
ADDED = "Added stdio MCP server probe to user config"
EXISTS = "MCP server probe already exists in user config"
IN_SESSION = ("Reading the JSON from stdin is refused inside a Claude Code session, because its permission prompt "
              "would not show the server. Run the command outside the session.")
NO_SERVER = 'No MCP server named "probe" in user scope'


ASKED = {"dir": "out", "msg": {"type": "control_request", "request_id": "m1", "request": {"subtype": "mcp_status"}}}


def _status(*names: str) -> list[dict[str, Any]]:
    """The start of a session, then `mcp_status` asked and answered with these servers."""
    return [
        *_steps("live_controls")[:2],
        ASKED,
        {"dir": "in", "msg": {"type": "control_response", "response": {
            "subtype": "success", "request_id": "m1",
            "response": {"mcpServers": [{"name": name, "status": "connected"} for name in names]}}}},
    ]


class McpSession(Session):
    """`Session` whose program also plays `claude mcp ...` (see `mcp_standin.py`)."""

    def __init__(self, tmp_path: Path, steps: list[dict[str, Any]], replies: dict[str, Any] | None = None,
                 **kwargs: Any) -> None:
        self.config = tmp_path / "mcp.json"
        self.mcp_log = tmp_path / "mcp.log"
        fixture = tmp_path / "fixture.jsonl"
        self.reply(replies or {}, standin_args=[str(fixture), str(tmp_path / "standin.log")])
        kwargs.setdefault("command", [sys.executable, str(MCP_STANDIN), str(self.config)])
        super().__init__(tmp_path, steps, **kwargs)

    def reply(self, replies: dict[str, Any], **extra: Any) -> None:
        old = json.loads(self.config.read_text(encoding="utf-8")) if self.config.exists() else {}
        old.update({"standin": str(STANDIN), "mcp_log": str(self.mcp_log), "replies": replies, **extra})
        self.config.write_text(json.dumps(old), encoding="utf-8")

    def runs(self) -> list[dict[str, Any]]:
        if not self.mcp_log.exists():
            return []
        return [json.loads(line) for line in self.mcp_log.read_text(encoding="utf-8").splitlines()
                if json.loads(line)["k"] == "mcp"]


async def _prepared(s: McpSession, change: McpChange) -> McpChangeReady:
    await s.orch.prepare_mcp_change(change)
    got = await s.until(lambda e: isinstance(e, (McpChangeReady, CallFailed)))
    assert got and isinstance(got[-1], McpChangeReady), got
    return got[-1]


async def _outcome(s: McpSession, timeout: float = 15.0) -> Any:
    got = await s.until(lambda e: isinstance(e, (McpChanged, McpChangeReady, CallFailed, SessionEnded)), timeout)
    assert got, "no outcome"
    return got[-1]


def _no_secret(events: list[Any], *secrets: str) -> None:
    for event in events:
        for secret in secrets:
            assert secret not in repr(event), event


# --- add ------------------------------------------------------------------------------------------------------------


async def test_add_asks_the_session_then_runs_add_json_with_the_entry_on_its_input(tmp_path: Path) -> None:
    s = McpSession(tmp_path, _status("other"), {"add-json": {"out": ADDED + "\n"}})
    await _ready(s)
    ready = await _prepared(s, ADD)
    assert s.requests("mcp_status") == [{"subtype": "mcp_status"}]
    assert ready.replaces is False and ready.loads == "next_session"
    assert ready.lines[0] == "Claude Code runs: claude mcp add-json --scope user probe -"
    assert ready.lines[1] == claude_mod.MCP_ON_INPUT
    assert json.loads(ready.lines[2]) == {"type": "stdio", "command": "npx", "args": ["-y", "@scope/pkg"],
                                          "env": {"TOKEN": mcp_edit.MASK}}
    assert ready.lines[3:] == (claude_mod.MCP_FILE["user"], claude_mod.MCP_NEXT_SESSION)
    assert not s.runs()  # a prepare writes nothing
    await s.orch.apply_mcp_change(ready.change_id)
    done = await _outcome(s)
    assert done == McpChanged(ready.change_id, (ADDED, claude_mod.MCP_NEXT_SESSION))
    (run,) = s.runs()
    assert run["argv"] == ["mcp", "add-json", "--scope", "user", "probe", "-"]
    assert SECRET not in json.dumps(run["argv"])  # never on a command line
    assert json.loads(run["stdin"]) == {"type": "stdio", "command": "npx", "args": ["-y", "@scope/pkg"],
                                        "env": {"TOKEN": SECRET}}
    assert Path(run["cwd"]) == tmp_path
    _no_secret(s.events, SECRET)
    with pytest.raises(OrchestratorError, match="no longer waiting"):
        await s.orch.apply_mcp_change(ready.change_id)  # an id is good for one apply
    await s.close()


async def test_an_http_server_goes_as_url_and_headers_and_its_scope_and_file_are_named(tmp_path: Path) -> None:
    s = McpSession(tmp_path, _status(), {"add-json": {"out": "Added HTTP MCP server web to project config\n"}})
    await _ready(s)
    ready = await _prepared(s, McpChange("add", "web", url=HTTP.url, headers=HTTP.headers, scope="project"))
    assert ready.lines[0] == "Claude Code runs: claude mcp add-json --scope project web -"
    assert json.loads(ready.lines[2]) == {"type": "http", "url": f"https://example.test/mcp?key={mcp_edit.MASK}",
                                          "headers": {"Authorization": mcp_edit.MASK}}
    assert ready.lines[3] == claude_mod.MCP_FILE["project"].format(cwd=str(tmp_path))
    await s.orch.apply_mcp_change(ready.change_id)
    assert isinstance(await _outcome(s), McpChanged)
    (run,) = s.runs()
    assert json.loads(run["stdin"]) == {"type": "http", "url": HTTP.url, "headers": {"Authorization": "Bearer hdr"}}
    _no_secret(s.events, SECRET, "Bearer hdr")
    await s.close()


async def test_an_add_of_a_name_the_session_has_is_asked_and_claude_code_decides(tmp_path: Path) -> None:
    s = McpSession(tmp_path, _status("probe"), {"add-json": {"out": EXISTS + "\n", "code": 0}})
    await _ready(s)
    ready = await _prepared(s, ADD)
    assert ready.replaces is None and ready.lines[-1] == claude_mod.MCP_IN_SESSION.format(name="probe")
    await s.orch.apply_mcp_change(ready.change_id)
    assert await _outcome(s) == CallFailed(mcp_edit.APPLY, EXISTS)  # its line shown, nothing written
    await s.close()


@pytest.mark.parametrize("line", [EXISTS, IN_SESSION])
async def test_claude_codes_refusals_on_stdout_with_exit_0_are_refusals(tmp_path: Path, line: str) -> None:
    s = McpSession(tmp_path, _status(), {"add-json": {"out": line + "\n", "code": 0}})
    await _ready(s)
    ready = await _prepared(s, ADD)
    await s.orch.apply_mcp_change(ready.change_id)
    assert await _outcome(s) == CallFailed(mcp_edit.APPLY, line)
    await s.close()


async def test_a_refusal_that_echoes_a_secret_is_masked(tmp_path: Path) -> None:
    s = McpSession(tmp_path, _status(), {"add-json": {"out": f"Invalid env value {SECRET}\n", "code": 1}})
    await _ready(s)
    ready = await _prepared(s, ADD)
    await s.orch.apply_mcp_change(ready.change_id)
    assert await _outcome(s) == CallFailed(mcp_edit.APPLY, f"Invalid env value {mcp_edit.MASK}")
    _no_secret(s.events, SECRET)
    await s.close()


# --- remove ---------------------------------------------------------------------------------------------------------


async def test_remove_runs_claude_mcp_remove_and_shows_both_lines(tmp_path: Path) -> None:
    out = "Removed MCP server probe from local config\nFile modified: C:\\Users\\u\\.claude.json\n"
    s = McpSession(tmp_path, _status("probe"), {"remove": {"out": out}})
    await _ready(s)
    ready = await _prepared(s, McpChange("remove", "probe", scope="local"))
    assert ready.replaces is None
    assert ready.lines == ("Claude Code runs: claude mcp remove --scope local probe", claude_mod.MCP_FILE["local"],
                           claude_mod.MCP_GONE_NEXT_SESSION, claude_mod.MCP_IN_SESSION.format(name="probe"))
    await s.orch.apply_mcp_change(ready.change_id)
    done = await _outcome(s)
    assert done.lines == ("Removed MCP server probe from local config", "File modified: C:\\Users\\u\\.claude.json",
                          claude_mod.MCP_GONE_NEXT_SESSION)
    assert s.runs()[0]["argv"] == ["mcp", "remove", "--scope", "local", "probe"] and s.runs()[0]["stdin"] == ""
    await s.close()


async def test_remove_of_a_name_claude_code_does_not_have(tmp_path: Path) -> None:
    s = McpSession(tmp_path, _status(), {"remove": {"out": NO_SERVER + "\n"}})
    await _ready(s)
    ready = await _prepared(s, McpChange("remove", "probe"))
    await s.orch.apply_mcp_change(ready.change_id)
    assert await _outcome(s) == CallFailed(mcp_edit.APPLY, NO_SERVER)
    await s.close()


# --- refusals before anything is asked ------------------------------------------------------------------------------


async def test_rules_scope_reserved_name_and_one_call_at_a_time(tmp_path: Path) -> None:
    steps = [*_steps("live_controls")[:2], ASKED]
    s = McpSession(tmp_path, steps)
    await _ready(s)
    with pytest.raises(OrchestratorError, match="user \\(the default\\), local, project"):
        await s.orch.prepare_mcp_change(McpChange("remove", "probe", scope="global"))
    with pytest.raises(OrchestratorError, match="agent-bridge install"):
        await s.orch.prepare_mcp_change(McpChange("remove", "agent-bridge"))
    await s.orch.prepare_mcp_change(ADD)
    with pytest.raises(Busy, match="still waiting"):
        await s.orch.prepare_mcp_change(ADD)
    assert s.orch._capabilities().mcp_edit and [c.id for c in s.orch._capabilities().mcp_scopes] == [
        "user", "local", "project"]
    await s.close()


async def test_busy_while_a_turn_runs(tmp_path: Path) -> None:
    steps = [*_steps("live_controls")[:2], {"dir": "out", "msg": {"type": "user"}}]
    s = McpSession(tmp_path, steps)
    await _ready(s)
    await s.orch.send("hello")
    await s.until(lambda e: isinstance(e, TurnStarted))
    with pytest.raises(Busy, match="A turn is running"):
        await s.orch.prepare_mcp_change(ADD)
    await s.close()


# --- bounds and the end ---------------------------------------------------------------------------------------------


async def test_a_status_never_answered_ends_within_the_bound(tmp_path: Path) -> None:
    steps = [*_steps("live_controls")[:2], ASKED]
    s = McpSession(tmp_path, steps, mcp_seconds=0.3)
    await _ready(s)
    await s.orch.prepare_mcp_change(ADD)
    assert await _outcome(s, 5) == CallFailed(mcp_edit.PREPARE, claude_mod.MCP_LIST_UNANSWERED)
    await s.orch.prepare_mcp_change(McpChange("remove", "probe"))  # the next call may go
    await s.close()


async def test_a_command_that_never_ends_is_stopped_within_the_bound(tmp_path: Path) -> None:
    s = McpSession(tmp_path, _status(), {"add-json": {"hang": True, "child": True}}, mcp_seconds=1.0)
    await _ready(s)
    ready = await _prepared(s, ADD)
    await s.orch.apply_mcp_change(ready.change_id)
    assert await _outcome(s, 10) == CallFailed(mcp_edit.APPLY, claude_mod.MCP_RUN_UNANSWERED)
    run = s.runs()[0]
    for pid in (run["pid"], run["child"]):
        for _ in range(200):
            if not is_pid_alive(pid):
                break
            await asyncio.sleep(0.05)
        assert not is_pid_alive(pid), pid
    await s.close()


async def test_a_status_pending_at_close_fails_before_session_ended(tmp_path: Path) -> None:
    steps = [*_steps("live_controls")[:2], ASKED]
    s = McpSession(tmp_path, steps)
    await _ready(s)
    await s.orch.prepare_mcp_change(ADD)
    rest = await s.close()
    failed = [e for e in rest if isinstance(e, CallFailed)]
    assert failed == [CallFailed(mcp_edit.PREPARE, claude_mod.MCP_LIST_ENDED)]
    assert rest.index(failed[0]) < len(rest) - 1 and isinstance(rest[-1], SessionEnded)


async def test_an_apply_pending_at_close_fails_before_session_ended_and_its_command_is_stopped(
        tmp_path: Path) -> None:
    s = McpSession(tmp_path, _status(), {"add-json": {"hang": True}})
    await _ready(s)
    ready = await _prepared(s, ADD)
    await s.orch.apply_mcp_change(ready.change_id)
    for _ in range(200):
        if s.runs():
            break
        await asyncio.sleep(0.05)
    rest = await s.close()
    assert [e for e in rest if isinstance(e, CallFailed)] == [CallFailed(mcp_edit.APPLY, claude_mod.MCP_RUN_ENDED)]
    assert isinstance(rest[-1], SessionEnded)
    pid = s.runs()[0]["pid"]
    for _ in range(200):
        if not is_pid_alive(pid):
            break
        await asyncio.sleep(0.05)
    assert not is_pid_alive(pid)


async def test_a_prepared_change_is_dropped_at_close(tmp_path: Path) -> None:
    s = McpSession(tmp_path, _status())
    await _ready(s)
    ready = await _prepared(s, ADD)
    await s.close()
    with pytest.raises(OrchestratorError):
        await s.orch.apply_mcp_change(ready.change_id)
    assert not s.runs()


def _init(session_id: str) -> dict[str, Any]:
    msg = json.loads((Path(__file__).parent / "fixtures" / "chat" / "stream.jsonl").read_text(
        encoding="utf-8").splitlines()[3])["msg"]
    return {"dir": "in", "msg": dict(msg, session_id=session_id)}


async def test_a_new_session_of_claude_codes_own_ends_a_prepare_on_its_way(tmp_path: Path) -> None:
    first, other = "00000000-0000-4000-8000-0000000000a1", "00000000-0000-4000-8000-0000000000a2"
    steps = [*_steps("live_controls")[:2], ASKED, _init(first), _init(other), _status("probe")[-1]]
    s = McpSession(tmp_path, steps)
    await _ready(s)
    await s.orch.prepare_mcp_change(McpChange("remove", "probe"))
    got = await s.until(lambda e: isinstance(e, (McpChangeReady, CallFailed)))
    assert got[-1] == CallFailed(mcp_edit.PREPARE, mcp_edit.SWITCHED), got
    assert not [e for e in await s.until(lambda e: isinstance(e, McpChangeReady), 1.0)
                if isinstance(e, McpChangeReady)]
    with pytest.raises(OrchestratorError):
        await s.orch.apply_mcp_change("mcp-1")
    await s.close()

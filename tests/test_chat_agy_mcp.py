"""The agy route's `/mcp add` and `/mcp remove` (contract rule 16): `agy mcp list` for whether the name is there, then
agy's own `agy mcp add` or `agy mcp remove`, each a side process with the program and environment `agy acp` runs
with. The program is `mcp_standin.py` over `rpc_standin.py` playing a recorded start-up; no real CLI starts."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import pytest
from test_chat_agy import START, AgySession, _clean_env, _steps

from agent_bridge.chat import agy as agy_mod
from agent_bridge.chat import mcp_edit
from agent_bridge.chat.contract import (
    Busy,
    CallFailed,
    McpChange,
    McpChanged,
    McpChangeReady,
    OrchestratorError,
    SessionEnded,
    SessionReady,
    TurnStarted,
)
from agent_bridge.process_control import is_pid_alive

MCP_STANDIN = Path(__file__).parent / "mcp_standin.py"
RPC_STANDIN = Path(__file__).parent / "rpc_standin.py"
SECRET = "s3cret-token-value"
ADD = McpChange("add", "probe", command="npx", args=("-y", "pkg"), env=(("TOKEN", SECRET),))
HTTP = McpChange("add", "web", url="https://example.test/mcp", headers=(("X-Key", SECRET),))
TABLE = ("NAME     TYPE   STATUS      COMMAND/URL\n"
         "other    stdio  connected   node C:\\srv\\other.js\n"
         "probe    http   connected   https://example.test/mcp\n")
ADDED = 'Added MCP server "probe" (stdio)'


def start() -> list[dict[str, Any]]:
    steps = _steps("tools")
    return steps[:next(i for i, st in enumerate(steps) if st.get("msg", {}).get("method") == "session/prompt")]


class McpAgy(AgySession):
    """`AgySession` whose program also plays `agy mcp ...` (see `mcp_standin.py`)."""

    def __init__(self, tmp_path: Path, replies: dict[str, Any], steps: list[dict[str, Any]] | None = None,
                 **kwargs: Any) -> None:
        tmp_path.mkdir(parents=True, exist_ok=True)
        self.config = tmp_path / "mcp.json"
        self.mcp_log = tmp_path / "mcp.log"
        self.config.write_text(json.dumps({
            "standin": str(RPC_STANDIN),
            "standin_args": [str(tmp_path / "fixture.jsonl"), str(tmp_path / "standin.log")],
            "mcp_log": str(self.mcp_log), "replies": replies}), encoding="utf-8")
        kwargs.setdefault("command", [sys.executable, str(MCP_STANDIN), str(self.config)])
        kwargs.setdefault("base_env", {**_clean_env(), "ABC_MCP_PROBE": "from-base"})
        super().__init__(tmp_path, steps if steps is not None else start(), **kwargs)

    def runs(self) -> list[dict[str, Any]]:
        if not self.mcp_log.exists():
            return []
        return [r for r in map(json.loads, self.mcp_log.read_text(encoding="utf-8").splitlines()) if r["k"] == "mcp"]


async def _outcome(s: AgySession, timeout: float = 15.0) -> Any:
    got = await s.until(lambda e: isinstance(e, (McpChanged, McpChangeReady, CallFailed, SessionEnded)), timeout)
    assert got, "no outcome"
    return got[-1]


async def _ready(s: McpAgy) -> SessionReady:
    return await s.ready(**START)


def _no_secret(s: AgySession) -> None:
    for event in s.events:
        assert SECRET not in repr(event), event


async def _gone(pid: int) -> bool:
    for _ in range(200):
        if not is_pid_alive(pid):
            return True
        await asyncio.sleep(0.05)
    return False


# --- add ------------------------------------------------------------------------------------------------------------


async def test_add_lists_then_runs_agy_mcp_add_with_flags_before_the_name_and_dashes(tmp_path: Path) -> None:
    s = McpAgy(tmp_path, {"list": {"out": TABLE.replace("probe", "third")}, "add": {"out": ADDED + "\n"}})
    ready = await _ready(s)
    assert ready.capabilities.mcp_edit and ready.capabilities.mcp_scopes == ()
    await s.orch.prepare_mcp_change(ADD)
    prepared = await _outcome(s)
    assert isinstance(prepared, McpChangeReady), prepared
    assert prepared.replaces is False and prepared.loads == "next_session"
    assert prepared.lines == (f"agy runs: agy mcp add --env TOKEN={mcp_edit.MASK} probe -- npx -y pkg",
                              agy_mod.MCP_FILE, agy_mod.MCP_ON_COMMAND_LINE, agy_mod.MCP_NEXT_START)
    (listed,) = s.runs()
    assert listed["argv"] == ["mcp", "list"]
    await s.orch.apply_mcp_change(prepared.change_id)
    done = await _outcome(s)
    assert done == McpChanged(prepared.change_id, (ADDED, agy_mod.MCP_NEXT_START))
    assert s.runs()[1]["argv"] == ["mcp", "list"]  # read again at Yes
    added = s.runs()[2]
    assert added["argv"] == ["mcp", "add", "--env", f"TOKEN={SECRET}", "probe", "--", "npx", "-y", "pkg"]
    assert Path(added["cwd"]) == tmp_path
    _no_secret(s)
    with pytest.raises(OrchestratorError, match="no longer waiting"):
        await s.orch.apply_mcp_change(prepared.change_id)
    await s.close()


async def test_an_http_server_takes_headers_and_no_dashes_and_the_name_there_is_replaced(tmp_path: Path) -> None:
    s = McpAgy(tmp_path, {"list": {"out": TABLE.replace("probe", "web")},
                          "add": {"out": 'Added MCP server "web" (http)\n'}})
    await _ready(s)
    await s.orch.prepare_mcp_change(HTTP)
    prepared = await _outcome(s)
    assert prepared.replaces is True
    assert prepared.lines[0] == f'agy runs: agy mcp add --header "X-Key: {mcp_edit.MASK}" web https://example.test/mcp'
    await s.orch.apply_mcp_change(prepared.change_id)
    assert isinstance(await _outcome(s), McpChanged)
    assert s.runs()[2]["argv"] == ["mcp", "add", "--header", f"X-Key: {SECRET}", "web", "https://example.test/mcp"]
    _no_secret(s)
    await s.close()


async def test_no_secret_no_warning_and_a_command_without_dashes(tmp_path: Path) -> None:
    s = McpAgy(tmp_path, {"list": {"out": "No MCP servers configured.\n"}, "add": {"out": ADDED + "\n"}})
    await _ready(s)
    await s.orch.prepare_mcp_change(McpChange("add", "probe", command="node", args=("server.js",)))
    prepared = await _outcome(s)
    assert prepared.replaces is False  # no table: no servers
    assert prepared.lines == ("agy runs: agy mcp add probe node server.js", agy_mod.MCP_FILE, agy_mod.MCP_NEXT_START)
    await s.close()


async def test_none_of_the_arguments_abc_starts_agy_with_go_to_its_mcp_commands(tmp_path: Path) -> None:
    """agy 1.5.27 refuses `--gemini-dir` after `mcp list`, `mcp add` and `mcp remove` (read by hand): the commands
    change agy's default folder, and a session started in a folder of its own is told so before it confirms."""
    folder = str(tmp_path / "gemini")
    s = McpAgy(tmp_path, {"list": {"out": ""}, "add": {"out": ADDED + "\n"}}, agy_args=("--gemini-dir", folder))
    await s.ready(**START, extra_args=("--session-only",))
    await s.orch.prepare_mcp_change(McpChange("add", "probe", command="node"))
    prepared = await _outcome(s)
    assert prepared.lines == ("agy runs: agy mcp add probe node", agy_mod.MCP_FILE, agy_mod.MCP_OTHER_FOLDER)
    await s.orch.apply_mcp_change(prepared.change_id)
    await _outcome(s)
    assert [r["argv"] for r in s.runs()] == [["mcp", "list"], ["mcp", "list"], ["mcp", "add", "probe", "node"]]
    assert s.runs()[0]["env"] == {}  # no keys asked for; the environment is checked below
    await s.close()


async def test_the_side_processes_get_the_sessions_environment(tmp_path: Path) -> None:
    s = McpAgy(tmp_path, {"list": {"out": ""}})
    config = json.loads(s.config.read_text(encoding="utf-8"))
    s.config.write_text(json.dumps({**config, "env_keys": ["ABC_MCP_PROBE"]}), encoding="utf-8")
    await _ready(s)
    await s.orch.prepare_mcp_change(McpChange("remove", "probe"))
    await _outcome(s)
    assert s.runs()[0]["env"] == {"ABC_MCP_PROBE": "from-base"}
    await s.close()


async def test_a_list_that_fails_leaves_it_unknown_with_a_line(tmp_path: Path) -> None:
    s = McpAgy(tmp_path, {"list": {"err": "Error: cannot read config\n", "out": TABLE, "code": 1}})
    await _ready(s)
    await s.orch.prepare_mcp_change(ADD)
    prepared = await _outcome(s)
    assert prepared.replaces is None
    assert prepared.lines[-1] == agy_mod.MCP_UNKNOWN.format(why="Error: cannot read config")
    assert not any("other.js" in line for line in prepared.lines)  # never the table: other servers' commands
    await s.close()


async def test_a_refusal_of_agy_is_its_own_line_masked(tmp_path: Path) -> None:
    s = McpAgy(tmp_path, {"list": {"out": ""}, "add": {"out": f"Error: invalid env {SECRET}\n", "code": 1}})
    await _ready(s)
    await s.orch.prepare_mcp_change(ADD)
    prepared = await _outcome(s)
    await s.orch.apply_mcp_change(prepared.change_id)
    assert await _outcome(s) == CallFailed(mcp_edit.APPLY, f"Error: invalid env {mcp_edit.MASK}")
    _no_secret(s)
    await s.close()


# --- remove ---------------------------------------------------------------------------------------------------------


async def test_remove_runs_agy_mcp_remove(tmp_path: Path) -> None:
    s = McpAgy(tmp_path, {"list": {"out": TABLE}, "remove": {"out": 'Removed MCP server "probe"\n'}})
    await _ready(s)
    await s.orch.prepare_mcp_change(McpChange("remove", "probe"))
    prepared = await _outcome(s)
    assert prepared.replaces is True
    assert prepared.lines == ("agy runs: agy mcp remove probe", agy_mod.MCP_FILE, agy_mod.MCP_GONE_NEXT_START)
    await s.orch.apply_mcp_change(prepared.change_id)
    assert (await _outcome(s)).lines == ('Removed MCP server "probe"', agy_mod.MCP_GONE_NEXT_START)
    assert s.runs()[2]["argv"] == ["mcp", "remove", "probe"]
    await s.close()


async def test_remove_of_a_name_agy_does_not_have(tmp_path: Path) -> None:
    s = McpAgy(tmp_path, {"list": {"out": ""}, "remove": {"out": 'Error: MCP server "probe" not found\n', "code": 1}})
    await _ready(s)
    await s.orch.prepare_mcp_change(McpChange("remove", "probe"))
    prepared = await _outcome(s)
    await s.orch.apply_mcp_change(prepared.change_id)
    assert await _outcome(s) == CallFailed(mcp_edit.APPLY, 'Error: MCP server "probe" not found')
    await s.close()


# --- refusals, bounds and the end -----------------------------------------------------------------------------------


async def test_scope_reserved_name_and_one_call_at_a_time(tmp_path: Path) -> None:
    s = McpAgy(tmp_path, {"list": {"hang": True}})
    await _ready(s)
    with pytest.raises(OrchestratorError, match="leave out --scope"):
        await s.orch.prepare_mcp_change(McpChange("remove", "probe", scope="user"))
    with pytest.raises(OrchestratorError, match="agent-bridge install"):
        await s.orch.prepare_mcp_change(McpChange("remove", "agent-bridge"))
    await s.orch.prepare_mcp_change(ADD)
    with pytest.raises(Busy, match="still waiting"):
        await s.orch.prepare_mcp_change(ADD)
    await s.close()


@pytest.mark.skipif(sys.platform != "win32", reason="a batch file is a Windows launcher")
async def test_a_batch_file_program_is_refused(tmp_path: Path) -> None:
    s = McpAgy(tmp_path, {})
    await _ready(s)
    s.orch._base = [str(tmp_path / "agy.cmd")]  # as `resolve_agy_command` gives for an agy.cmd on PATH
    with pytest.raises(OrchestratorError, match="batch file"):
        await s.orch.prepare_mcp_change(ADD)
    assert not s.runs()
    await s.close()


async def test_busy_while_a_turn_runs(tmp_path: Path) -> None:
    steps = [*start(), {"dir": "out", "msg": {"jsonrpc": "2.0", "id": 50, "method": "session/prompt", "params": {}}}]
    s = McpAgy(tmp_path, {}, steps)
    await _ready(s)
    await s.orch.send("hello")
    await s.until(lambda e: isinstance(e, TurnStarted))
    with pytest.raises(Busy, match="A turn is running"):
        await s.orch.prepare_mcp_change(ADD)
    await s.close()


async def test_a_list_that_never_ends_is_stopped_and_the_question_still_comes(tmp_path: Path) -> None:
    s = McpAgy(tmp_path, {"list": {"hang": True, "child": True}}, mcp_seconds=1.0)
    await _ready(s)
    await s.orch.prepare_mcp_change(ADD)
    prepared = await _outcome(s, 10)
    assert isinstance(prepared, McpChangeReady) and prepared.replaces is None
    assert prepared.lines[-1] == agy_mod.MCP_UNKNOWN.format(why=agy_mod.MCP_LIST_UNANSWERED)
    run = s.runs()[0]
    assert await _gone(run["pid"]) and await _gone(run["child"])
    await s.close()


async def test_an_add_that_never_ends_is_not_confirmed_within_the_bound(tmp_path: Path) -> None:
    s = McpAgy(tmp_path, {"list": {"out": ""}, "add": {"hang": True}}, mcp_seconds=1.0)
    await _ready(s)
    await s.orch.prepare_mcp_change(ADD)
    prepared = await _outcome(s, 10)
    await s.orch.apply_mcp_change(prepared.change_id)
    assert await _outcome(s, 10) == CallFailed(mcp_edit.APPLY, agy_mod.MCP_RUN_UNANSWERED)
    assert await _gone(s.runs()[2]["pid"])
    await s.close()


async def test_an_add_pending_at_close_fails_before_session_ended(tmp_path: Path) -> None:
    s = McpAgy(tmp_path, {"list": {"out": ""}, "add": {"hang": True}})
    await _ready(s)
    await s.orch.prepare_mcp_change(ADD)
    prepared = await _outcome(s)
    await s.orch.apply_mcp_change(prepared.change_id)
    for _ in range(200):
        if len(s.runs()) == 3:
            break
        await asyncio.sleep(0.05)
    rest = await s.close()
    assert [e for e in rest if isinstance(e, CallFailed)] == [CallFailed(mcp_edit.APPLY, agy_mod.MCP_RUN_ENDED)]
    assert isinstance(rest[-1], SessionEnded)
    assert await _gone(s.runs()[2]["pid"])


async def test_a_clear_ends_a_prepare_on_its_way_and_stops_its_list(tmp_path: Path) -> None:
    from test_chat_agy_sessions import S2, _prompt_steps, _prompt_text

    steps = _steps("new_session")
    s = McpAgy(tmp_path, {"list": {"hang": True}}, steps)
    await _ready(s)
    await s.turn(_prompt_text(steps, _prompt_steps(steps)[0]))
    await s.orch.prepare_mcp_change(ADD)
    for _ in range(200):
        if s.runs():
            break
        await asyncio.sleep(0.05)
    await s.orch.new_session()
    got = await s.until(lambda e: isinstance(e, SessionReady) and e.session_id == S2)
    assert CallFailed(mcp_edit.PREPARE, mcp_edit.SWITCHED) in got, got
    assert await _gone(s.runs()[0]["pid"])
    with pytest.raises(OrchestratorError):
        await s.orch.apply_mcp_change("mcp-1")
    await s.close()

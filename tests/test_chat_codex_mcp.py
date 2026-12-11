"""The Codex route's `/mcp add` and `/mcp remove` (contract rule 16): `config/read` with its layers, then
`config/value/write` to the user layer's file at the version read and `config/mcpServer/reload`, with no status read
after it. The app-server is `rpc_standin.py` playing a recorded start-up and these calls; `codex mcp add`
is never run and no real CLI starts."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from test_chat_codex import Session, _at, _method, _steps
from test_chat_codex_sessions import B, Switch, _bridge_env

from agent_bridge.chat import codex as codex_mod
from agent_bridge.chat import mcp_edit
from agent_bridge.chat.codex import codex_entry
from agent_bridge.chat.contract import (
    Busy,
    CallFailed,
    McpChange,
    McpChanged,
    McpChangeReady,
    OrchestratorError,
    SessionEnded,
    SessionReady,
)

FILE = "C:\\Users\\user\\.codex\\config.toml"
VERSION = "sha256:aaaa"
SECRET = "s3cret-token-value"
ADD = McpChange("add", "probe", command="npx", args=("-y", "pkg"), env=(("TOKEN", SECRET),))
HTTP = McpChange("add", "web", url=f"https://example.test/mcp?key={SECRET}", headers=(("X-Key", "hdr-secret"),))


def start() -> list[dict[str, Any]]:
    """Codex 0.172.0's start-up, as recorded, up to the first call a test adds."""
    steps = _steps("rename")
    return steps[:_at(steps, _method("thread/name/set"))]


def read(servers: dict[str, Any] | None = None, *, rid: int = 900) -> list[dict[str, Any]]:
    layers = [
        {"name": {"type": "system", "file": "C:\\ProgramData\\codex\\config.toml"}, "version": "sha256:sys",
         "config": {"mcp_servers": {"from-system": {"command": "x"}}}},
        {"name": {"type": "user", "file": FILE, "profile": None}, "version": VERSION,
         "config": {"model": "gpt-6.2-sol", "mcp_servers": servers or {}}},
    ]
    return [{"dir": "out", "msg": {"id": rid, "method": "config/read", "params": {"includeLayers": True}}},
            {"dir": "in", "msg": {"id": rid, "result": {"config": {}, "origins": {}, "layers": layers}}}]


def write(result: dict[str, Any] | None = None, error: dict[str, Any] | None = None, rid: int = 901) -> list[dict]:
    reply: dict[str, Any] = {"id": rid}
    if error is not None:
        reply["error"] = error
    else:
        reply["result"] = result or {"status": "ok", "version": "sha256:bbbb", "filePath": FILE}
    return [{"dir": "out", "msg": {"id": rid, "method": "config/value/write", "params": {}}},
            {"dir": "in", "msg": reply}]


def reload(error: dict[str, Any] | None = None, rid: int = 902) -> list[dict[str, Any]]:
    reply: dict[str, Any] = {"id": rid, "error": error} if error else {"id": rid, "result": {}}
    return [{"dir": "out", "msg": {"id": rid, "method": "config/mcpServer/reload"}}, {"dir": "in", "msg": reply}]


async def _outcome(s: Session, timeout: float = 15.0) -> Any:
    got = await s.until(lambda e: isinstance(e, (McpChanged, McpChangeReady, CallFailed, SessionEnded)), timeout)
    assert got, "no outcome"
    return got[-1]


def _no_secret(s: Session, *secrets: str) -> None:
    for event in s.events:
        for secret in secrets:
            assert secret not in repr(event), event


# --- add ------------------------------------------------------------------------------------------------------------


async def test_add_reads_the_user_layer_writes_and_reloads(tmp_path: Path) -> None:
    s = Session(tmp_path, [*start(), *read({"other": {"command": "y"}}), *write(), *reload()])
    await s.ready()
    await s.orch.prepare_mcp_change(ADD)
    ready = await _outcome(s)
    assert isinstance(ready, McpChangeReady), ready
    assert ready.replaces is False and ready.loads == "next_turn"
    assert ready.lines[0] == f"Codex writes [mcp_servers.probe] in {FILE}:"
    assert json.loads(ready.lines[1]) == {"command": "npx", "args": ["-y", "pkg"], "env": {"TOKEN": mcp_edit.MASK}}
    assert ready.lines[2] == codex_mod.MCP_NEXT_TURN
    assert s.params("config/read") == [{"includeLayers": True}] and not s.params("config/value/write")
    await s.orch.apply_mcp_change(ready.change_id)
    done = await _outcome(s)
    assert done == McpChanged(ready.change_id, (f"Codex wrote [mcp_servers.probe] in {FILE}.",
                                                "Codex reloaded its MCP servers."))
    assert s.params("config/value/write") == [{"keyPath": "mcp_servers.probe", "mergeStrategy": "replace",
                                               "filePath": FILE, "expectedVersion": VERSION,
                                               "value": {"command": "npx", "args": ["-y", "pkg"],
                                                         "env": {"TOKEN": SECRET}}}]
    assert "config/mcpServer/reload" in [m.get("method") for m in s.written()]
    assert not s.params("mcpServerStatus/list")  # it would start every configured server
    _no_secret(s, SECRET)
    with pytest.raises(OrchestratorError, match="no longer waiting"):
        await s.orch.apply_mcp_change(ready.change_id)
    await s.close()


async def test_an_http_entry_and_a_name_there_is_one_it_replaces(tmp_path: Path) -> None:
    s = Session(tmp_path, [*start(), *read({"web": {"url": "https://old.test"}}), *write(), *reload()])
    await s.ready()
    await s.orch.prepare_mcp_change(HTTP)
    ready = await _outcome(s)
    assert ready.replaces is True
    assert json.loads(ready.lines[1]) == {"url": f"https://example.test/mcp?key={mcp_edit.MASK}",
                                          "http_headers": {"X-Key": mcp_edit.MASK}}
    await s.orch.apply_mcp_change(ready.change_id)
    done = await _outcome(s)
    assert done.lines[-1] == codex_mod.MCP_RELOADED
    assert s.params("config/value/write")[0]["value"] == {"url": HTTP.url, "http_headers": {"X-Key": "hdr-secret"}}
    _no_secret(s, SECRET, "hdr-secret")
    await s.close()


def test_entries_leave_out_what_is_empty() -> None:
    assert codex_entry(McpChange("add", "p", command="x")) == {"command": "x", "args": []}
    assert codex_entry(McpChange("add", "p", url="https://x.test")) == {"url": "https://x.test"}


# --- remove ---------------------------------------------------------------------------------------------------------


async def test_remove_writes_null_and_reloads(tmp_path: Path) -> None:
    s = Session(tmp_path, [*start(), *read({"probe": {"command": "x"}}), *write(), *reload()])
    await s.ready()
    await s.orch.prepare_mcp_change(McpChange("remove", "probe"))
    ready = await _outcome(s)
    assert ready.replaces is True
    assert ready.lines == (f"Codex removes [mcp_servers.probe] from {FILE}.", codex_mod.MCP_GONE_NEXT_TURN)
    await s.orch.apply_mcp_change(ready.change_id)
    done = await _outcome(s)
    assert done.lines == (f"Codex removed [mcp_servers.probe] from {FILE}.", codex_mod.MCP_RELOADED)
    assert s.params("config/value/write")[0]["value"] is None
    await s.close()


async def test_remove_of_a_name_not_in_the_user_file_is_refused(tmp_path: Path) -> None:
    s = Session(tmp_path, [*start(), *read({"other": {"command": "x"}})])
    await s.ready()
    await s.orch.prepare_mcp_change(McpChange("remove", "from-system"))
    failed = await _outcome(s)
    assert failed == CallFailed(mcp_edit.PREPARE, codex_mod.MCP_NOT_IN_FILE.format(name="from-system"))
    assert not s.params("config/value/write")
    await s.close()


# --- refusals and what fails after the write ------------------------------------------------------------------------


async def test_a_version_conflict_writes_nothing_and_says_ask_again(tmp_path: Path) -> None:
    conflict = {"code": -32600, "message": "config version changed",
                "data": {"config_write_error_code": "configVersionConflict"}}
    s = Session(tmp_path, [*start(), *read(), *write(error=conflict)])
    await s.ready()
    await s.orch.prepare_mcp_change(ADD)
    ready = await _outcome(s)
    await s.orch.apply_mcp_change(ready.change_id)
    assert await _outcome(s) == CallFailed(mcp_edit.APPLY, codex_mod.MCP_CONFLICT)
    assert not [m for m in s.written() if m.get("method") == "config/mcpServer/reload"]
    with pytest.raises(OrchestratorError):
        await s.orch.apply_mcp_change(ready.change_id)  # ask again: the change is not kept
    await s.close()


async def test_another_write_error_is_codexs_own_line_masked(tmp_path: Path) -> None:
    s = Session(tmp_path, [*start(), *read(), *write(error={"code": -32600, "message": f"bad value {SECRET}"})])
    await s.ready()
    await s.orch.prepare_mcp_change(ADD)
    ready = await _outcome(s)
    await s.orch.apply_mcp_change(ready.change_id)
    assert await _outcome(s) == CallFailed(mcp_edit.APPLY, f"Codex refused the change: bad value {mcp_edit.MASK}")
    await s.close()


async def test_a_failed_reload_after_a_good_write_is_a_change_made_not_confirmed(tmp_path: Path) -> None:
    s = Session(tmp_path, [*start(), *read(), *write(), *reload(error={"code": -32603, "message": "reload broke"})])
    await s.ready()
    await s.orch.prepare_mcp_change(ADD)
    ready = await _outcome(s)
    await s.orch.apply_mcp_change(ready.change_id)
    done = await _outcome(s)
    assert done == McpChanged(ready.change_id, (f"Codex wrote [mcp_servers.probe] in {FILE}.",
                                                "Codex did not confirm reloading its MCP servers: reload broke"))
    assert not s.params("mcpServerStatus/list")
    await s.close()


async def test_a_read_never_answered_ends_within_the_bound(tmp_path: Path) -> None:
    steps = [*start(), {"dir": "out", "msg": {"id": 900, "method": "config/read", "params": {}}}]
    s = Session(tmp_path, steps, hold_seconds=0.5)
    await s.ready()
    await s.orch.prepare_mcp_change(ADD)
    assert await _outcome(s, 5) == CallFailed(mcp_edit.PREPARE, codex_mod.MCP_READ_UNANSWERED)
    await s.close()


async def test_a_read_pending_at_close_fails_before_session_ended(tmp_path: Path) -> None:
    steps = [*start(), {"dir": "out", "msg": {"id": 900, "method": "config/read", "params": {}}}]
    s = Session(tmp_path, steps)
    await s.ready()
    await s.orch.prepare_mcp_change(ADD)
    with pytest.raises(Busy, match="still waiting"):
        await s.orch.prepare_mcp_change(ADD)
    rest = await s.close()
    assert [e for e in rest if isinstance(e, CallFailed)] == [CallFailed(mcp_edit.PREPARE, codex_mod.MCP_READ_ENDED)]
    assert isinstance(rest[-1], SessionEnded)


async def test_a_write_pending_at_close_is_not_confirmed(tmp_path: Path) -> None:
    steps = [*start(), *read(), {"dir": "out", "msg": {"id": 901, "method": "config/value/write", "params": {}}}]
    s = Session(tmp_path, steps)
    await s.ready()
    await s.orch.prepare_mcp_change(ADD)
    ready = await _outcome(s)
    await s.orch.apply_mcp_change(ready.change_id)
    rest = await s.close()
    assert [e for e in rest if isinstance(e, CallFailed)] == [CallFailed(mcp_edit.APPLY, codex_mod.MCP_WRITE_ENDED)]


async def test_a_scope_and_the_reserved_name_are_refused(tmp_path: Path) -> None:
    s = Session(tmp_path, start())
    ready = await s.ready()
    assert ready.capabilities.mcp_edit and ready.capabilities.mcp_scopes == ()
    with pytest.raises(OrchestratorError, match="leave out --scope"):
        await s.orch.prepare_mcp_change(McpChange("remove", "probe", scope="user"))
    with pytest.raises(OrchestratorError, match="agent-bridge install"):
        await s.orch.prepare_mcp_change(McpChange("add", "agent-bridge", command="x"))
    assert not s.params("config/read")
    await s.close()


async def test_busy_while_a_turn_runs(tmp_path: Path) -> None:
    steps = _steps("rename")[:_at(_steps("rename"), _method("thread/name/set"))]
    s = Session(tmp_path, [*steps, {"dir": "out", "msg": {"id": 50, "method": "turn/start", "params": {}}}])
    await s.ready()
    await s.orch.send("hello")
    with pytest.raises(Busy, match="A turn is running"):
        await s.orch.prepare_mcp_change(ADD)
    await s.close()


async def test_a_switch_drops_the_prepared_change(tmp_path: Path) -> None:
    """Composed: `switch` start-up and turn on A, the read, then `/clear` to B."""
    sw = Switch()
    s = Session(tmp_path, [*sw.start, *read(), *sw.fresh, *sw.unsubscribe], bridge_env=_bridge_env(tmp_path))
    await s.ready()
    await s.turn("Reply with the single word alpha.")
    await s.orch.prepare_mcp_change(ADD)
    ready = await _outcome(s)
    assert isinstance(ready, McpChangeReady), ready
    await s.orch.new_session()
    await s.until(lambda e: isinstance(e, SessionReady) and e.session_id == B)
    with pytest.raises(OrchestratorError, match="no longer waiting"):
        await s.orch.apply_mcp_change(ready.change_id)
    assert not s.params("config/value/write")
    await s.close()


async def test_a_write_never_answered_is_not_confirmed_within_the_bound(tmp_path: Path) -> None:
    steps = [*start(), *read(), {"dir": "out", "msg": {"id": 901, "method": "config/value/write", "params": {}}}]
    s = Session(tmp_path, steps, hold_seconds=0.5)
    await s.ready()
    await s.orch.prepare_mcp_change(ADD)
    ready = await _outcome(s)
    await s.orch.apply_mcp_change(ready.change_id)
    assert await _outcome(s, 5) == CallFailed(mcp_edit.APPLY, codex_mod.MCP_WRITE_UNANSWERED)
    await s.close()


async def test_a_reload_never_answered_is_a_change_made_not_confirmed(tmp_path: Path) -> None:
    steps = [*start(), *read(), *write(), {"dir": "out", "msg": {"id": 902, "method": "config/mcpServer/reload"}}]
    s = Session(tmp_path, steps, hold_seconds=0.5)
    await s.ready()
    await s.orch.prepare_mcp_change(ADD)
    ready = await _outcome(s)
    await s.orch.apply_mcp_change(ready.change_id)
    done = await _outcome(s, 5)
    assert done == McpChanged(ready.change_id, (f"Codex wrote [mcp_servers.probe] in {FILE}.",
                                                codex_mod.MCP_LOAD_UNCONFIRMED.format(why=codex_mod.MCP_NO_ANSWER)))
    await s.close()


async def test_the_session_ending_after_a_good_write_is_a_change_made_not_confirmed(tmp_path: Path) -> None:
    steps = [*start(), *read(), *write(), {"dir": "out", "msg": {"id": 902, "method": "config/mcpServer/reload"}}]
    s = Session(tmp_path, steps)
    await s.ready()
    await s.orch.prepare_mcp_change(ADD)
    ready = await _outcome(s)
    await s.orch.apply_mcp_change(ready.change_id)
    for _ in range(200):
        if "config/mcpServer/reload" in [m.get("method") for m in s.written()]:
            break
        await asyncio.sleep(0.05)
    rest = await s.close()
    changed = [e for e in rest if isinstance(e, (McpChanged, CallFailed))]
    assert changed == [McpChanged(ready.change_id, (
        f"Codex wrote [mcp_servers.probe] in {FILE}.",
        codex_mod.MCP_LOAD_UNCONFIRMED.format(why=codex_mod.MCP_ENDED_AFTER_WRITE)))]
    assert isinstance(rest[-1], SessionEnded)


async def test_a_switch_ends_a_read_on_its_way(tmp_path: Path) -> None:
    sw = Switch()
    steps = [*sw.start, {"dir": "out", "msg": {"id": 900, "method": "config/read", "params": {}}}, *sw.fresh,
             *sw.unsubscribe]
    s = Session(tmp_path, steps, bridge_env=_bridge_env(tmp_path))
    await s.ready()
    await s.turn("Reply with the single word alpha.")
    await s.orch.prepare_mcp_change(ADD)
    await s.orch.new_session()
    got = await s.until(lambda e: isinstance(e, SessionReady) and e.session_id == B)
    assert CallFailed(mcp_edit.PREPARE, mcp_edit.SWITCHED) in got, got
    await s.close()

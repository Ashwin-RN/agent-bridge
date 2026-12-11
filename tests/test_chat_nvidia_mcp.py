"""The NVIDIA route's `/mcp add` and `/mcp remove` (contract rule 16): the Codex route's calls, made to NVIDIA's own
app-server, whose `CODEX_HOME` is the NVIDIA home and never Codex's own. The app-server is `rpc_standin.py` behind
`mcp_standin.py`, which logs the home it was started with; no real CLI starts."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from test_chat_codex_mcp import ADD, FILE, read, reload, write
from test_chat_nvidia import KEY, NvSession, _steps

from agent_bridge.chat.contract import CallFailed, McpChanged, McpChangeReady, SessionEnded

MCP_STANDIN = Path(__file__).parent / "mcp_standin.py"
RPC_STANDIN = Path(__file__).parent / "rpc_standin.py"


def start() -> list[dict]:
    steps = _steps("turns")
    return steps[:next(i for i, st in enumerate(steps) if st.get("msg", {}).get("method") == "turn/start")]


async def test_nvidia_writes_through_its_own_app_server_in_its_own_home(tmp_path: Path) -> None:
    fixture, log, config, homes = (tmp_path / "fixture.jsonl", tmp_path / "standin.log", tmp_path / "mcp.json",
                                   tmp_path / "homes.log")
    config.write_text(json.dumps({"standin": str(RPC_STANDIN), "standin_args": [str(fixture), str(log)],
                                  "mcp_log": str(homes), "env_keys": ["CODEX_HOME"]}), encoding="utf-8")
    s = NvSession(tmp_path, [*start(), *read(), *write(), *reload()],
                  command=[sys.executable, str(MCP_STANDIN), str(config)])
    ready = await s.ready()
    assert ready.capabilities.mcp_edit and not ready.capabilities.images
    await s.orch.prepare_mcp_change(ADD)
    prepared = (await s.until(lambda e: isinstance(e, (McpChangeReady, CallFailed, SessionEnded))))[-1]
    assert isinstance(prepared, McpChangeReady), prepared
    await s.orch.apply_mcp_change(prepared.change_id)
    done = (await s.until(lambda e: isinstance(e, (McpChanged, CallFailed, SessionEnded))))[-1]
    assert isinstance(done, McpChanged) and done.lines[0] == f"Codex wrote [mcp_servers.probe] in {FILE}."
    (session,) = [json.loads(line) for line in homes.read_text(encoding="utf-8").splitlines()]
    assert Path(session["env"]["CODEX_HOME"]) == tmp_path / "codex-nvidia"
    assert [m.get("method") for m in s.written() if m.get("method", "").startswith(("config/", "mcpServerStatus"))] \
        == ["config/read", "config/value/write", "config/mcpServer/reload"]
    assert KEY not in repr(s.events)
    await s.close()

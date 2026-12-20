"""`abc -p` refuses `/mcp add` and `/mcp remove`, and what a route does with a change it is asked to make twice
(contract rule 16). The window's own path is in `test_session_mcp.py`. No agent CLI starts."""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest
from headless import CAPS, ready
from test_chat_print import go, turn
from test_chat_print import ready as print_ready

from agent_bridge.chat.contract import Capabilities, Choice, McpChange, McpChanged, McpChangeReady, SessionOptions
from agent_bridge.chat.mcp_edit import MCP_IN_MESSAGE
from agent_bridge.chat.printmode import MCP_EDIT_REFUSED, MCP_OTHER_REFUSED
from agent_bridge.chat.scripted import ScriptedOrchestrator

SECRET = "s3cret-value"
ADD = f"/mcp add --env TOKEN={SECRET} probe npx -y pkg"
SCOPES = (Choice("user", "User"), Choice("project", "Project"))
EDIT = dataclasses.replace(CAPS, mcp_edit=True, mcp_scopes=SCOPES)


@pytest.fixture(autouse=True)
def _state_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    state = tmp_path / "state"
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(state))
    return state


async def test_a_second_apply_of_one_id_is_refused_by_the_route() -> None:
    orch = ScriptedOrchestrator(ready(EDIT), [])
    await orch.start(SessionOptions(cwd="/work"))
    await orch.prepare_mcp_change(McpChange("remove", "probe"))
    await orch.apply_mcp_change("mcp-1")
    with pytest.raises(Exception, match="no longer waiting"):
        await orch.apply_mcp_change("mcp-1")


# --- print mode -----------------------------------------------------------------------------------------------------


BROKEN = f"/mcp\nadd --env TOKEN={SECRET} probe npx -y pkg"  # a line break between the command and its word


@pytest.mark.parametrize(("message", "line"), [
    (ADD, MCP_EDIT_REFUSED), ("  /MCP remove probe", MCP_EDIT_REFUSED),
    (BROKEN, MCP_IN_MESSAGE), (f"  /mcp\n add --env TOKEN={SECRET} probe npx", MCP_IN_MESSAGE),
    (f"see\n/mcp\nadd --env TOKEN={SECRET} p npx", MCP_IN_MESSAGE),
    (f"please look\n{ADD}", MCP_IN_MESSAGE), (f"fix it\n\n  {ADD}\n", MCP_IN_MESSAGE),
    (f"\ufeff/mcp ad --env T={SECRET} x", MCP_OTHER_REFUSED),
])
async def test_print_mode_refuses_a_message_with_an_mcp_line_and_sends_nothing(message: str, line: str) -> None:
    orch = ScriptedOrchestrator(print_ready(Capabilities(mcp_edit=True)), [turn("t1")])
    result, out, err = await go(orch, message)
    assert result.code == 1 and out == ""
    assert line in err and SECRET not in err
    assert not orch.called("send") and not orch.called("prepare_mcp_change") and SECRET not in repr(orch.calls)


async def test_print_mode_takes_the_new_events_quietly() -> None:
    orch = ScriptedOrchestrator(print_ready(), [turn("t1")])
    orch.push(McpChangeReady("mcp-9", ("x",)), McpChanged("mcp-9", ("y",)))
    result, out, err = await go(orch, "fix it")
    assert result.code == 0 and "mcp-9" not in err


async def test_the_demo_answers_with_its_own_lines() -> None:
    from agent_bridge.chat.demo import MCP_DONE, MCP_LINES, demo_orchestrator

    orch = demo_orchestrator("/work")
    await orch.start(SessionOptions(cwd="/work"))
    assert orch.ready.capabilities.mcp_edit and [c.id for c in orch.ready.capabilities.mcp_scopes] == ["user",
                                                                                                        "project"]
    await orch.prepare_mcp_change(McpChange("remove", "probe"))
    await orch.apply_mcp_change("mcp-1")
    events = []
    async for event in orch.events():
        events.append(event)
        if isinstance(event, McpChanged):
            break
    ready = next(e for e in events if isinstance(e, McpChangeReady))
    assert len(ready.lines) == 2 and ready.lines == MCP_LINES
    assert events[-1].lines == MCP_DONE and len(MCP_DONE) == 1
    await orch.close()

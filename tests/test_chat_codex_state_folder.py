"""abc started with a state folder (`AGENT_BRIDGE_STATE_DIR`) hands that folder to the bridge server Codex starts, so
the bridge and abc use the same one (`cli.codex_bridge_env`). Codex passes its MCP servers only what its config names."""

from __future__ import annotations

from pathlib import Path

import pytest

from agent_bridge.chat import cli
from test_chat_codex import Session


def _bridge_server(s: Session) -> dict:
    return s.params("thread/start")[0]["config"]["mcp_servers"]["agent-bridge"]


async def test_a_state_folder_given_to_abc_reaches_codexs_bridge_server(tmp_path: Path,
                                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    state, missing = str(tmp_path / "state"), str(tmp_path / "no-such-cli.exe")
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", state)
    monkeypatch.setenv("AGENT_BRIDGE_CLAUDE_BIN", missing)
    for name in ("AGENT_BRIDGE_AGY_BIN", "AGENT_BRIDGE_CODEX_BIN", "AGENT_BRIDGE_NVIDIA_CODEX_HOME"):
        monkeypatch.delenv(name, raising=False)
    s = Session(tmp_path / "run", "stream", **cli._orchestrator_options("codex"))
    await s.ready()
    assert _bridge_server(s)["env"] == {"AGENT_BRIDGE_STATE_DIR": state, "AGENT_BRIDGE_CLAUDE_BIN": missing}
    await s.close()


async def test_with_no_state_folder_given_codexs_bridge_server_gets_no_environment_from_abc(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGENT_BRIDGE_STATE_DIR", raising=False)
    monkeypatch.setenv("AGENT_BRIDGE_CLAUDE_BIN", str(tmp_path / "no-such-cli.exe"))
    options = cli._orchestrator_options("codex")
    options["bridge_state_dir"] = tmp_path / "state"  # the watch of bridge jobs reads here, not the usual folder
    s = Session(tmp_path / "run", "stream", **options)
    await s.ready()
    assert "env" not in _bridge_server(s)
    await s.close()


async def test_with_a_state_folder_handed_over_a_refused_bridge_config_is_not_sent_again_without_it(
        tmp_path: Path) -> None:
    """Sent again without the bridge's config, the call would drop the state folder too, and the bridge Codex starts
    would open the usual one: the refusal is shown instead."""
    from agent_bridge.chat.contract import SessionEnded
    from test_chat_codex import _refused_thread_start

    s = Session(tmp_path, _refused_thread_start(None), bridge_env={"AGENT_BRIDGE_STATE_DIR": str(tmp_path / "state")})
    await s.start()
    got = await s.until(lambda e: isinstance(e, SessionEnded))
    assert isinstance(got[-1], SessionEnded) and got[-1].reason == "failed_to_start"
    assert len(s.params("thread/start")) == 1
    await s.orch.close()

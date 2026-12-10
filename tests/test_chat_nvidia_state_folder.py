"""abc's NVIDIA route: the bridge's state folder handed to the bridge Codex starts, and the one abc reads that
bridge's jobs from, when the environment's `AGENT_BRIDGE_STATE_DIR` is blank.

The bridge reads a blank value as unset (`config.state_dir_from_env`) and falls back to `~/.agent-bridge`, so a
blank value must not win over the settings' folder. No test starts the real CLI or calls NVIDIA: the session test
plays `tests/fixtures/chat/nvidia/turns.jsonl` through `tests/rpc_standin.py`.
"""

from __future__ import annotations

import os
from pathlib import Path

from test_chat_nvidia import NvSession, _base_env, _settings

from agent_bridge.chat.nvidia import bridge_server_config

STATE = "AGENT_BRIDGE_STATE_DIR"


def test_a_blank_state_folder_in_the_environment_is_unset_and_the_settings_folder_is_handed(tmp_path: Path) -> None:
    names = [STATE, STATE.lower()] if os.name == "nt" else [STATE]
    for name in names:
        for blank in ("", "  ", "\t"):
            config = bridge_server_config(_settings(tmp_path), command=["bridge.exe"],
                                          environ={name: blank, "PATH": "x"})
            assert config["mcp_servers"]["agent-bridge"]["env"] == {
                STATE: str(tmp_path / "state"), "AGENT_BRIDGE_HOST_LIMIT_SECONDS": "600"}, (name, blank)


async def test_abc_reads_the_bridge_s_jobs_from_the_folder_it_hands_that_bridge(tmp_path: Path) -> None:
    """The environment's value is blank and abc was told another folder: the settings' folder is handed, and abc
    watches the jobs there."""
    s = NvSession(tmp_path, "turns", base_env=_base_env(tmp_path, **{STATE: "  "}),
                  bridge_state_dir=tmp_path / "elsewhere")
    await s.ready()
    handed = s.params("thread/start")[0]["config"]["mcp_servers"]["agent-bridge"]["env"]
    assert handed[STATE] == str(tmp_path / "state")
    assert s.orch._bridge.state_dir == tmp_path / "state"
    assert s.records("mismatch") == []
    await s.close()

"""abc's NVIDIA route with a relative `AGENT_BRIDGE_STATE_DIR` (66a30f6 sol 6): the bridge Codex starts runs in the
session's folder and would read the folder against it, abc's watch of its jobs against abc's own working folder. The
folder is made absolute against the session's folder once, and both use that one.

No test starts the real CLI or calls NVIDIA: the session test plays `tests/fixtures/chat/nvidia/turns.jsonl` through
`tests/rpc_standin.py`, from a working folder that is not the session's.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from test_chat_nvidia import NvSession, _base_env, _settings

from agent_bridge.chat.nvidia import bridge_server_config

STATE = "AGENT_BRIDGE_STATE_DIR"


def test_a_relative_state_folder_is_handed_absolute_against_the_session_folder(tmp_path: Path) -> None:
    session = tmp_path / "project"
    config = bridge_server_config(_settings(tmp_path), command=["bridge.exe"],
                                  environ={STATE: "rel-state", "PATH": "x"}, cwd=str(session))
    assert config["mcp_servers"]["agent-bridge"]["env"][STATE] == str((session / "rel-state").resolve())


async def test_abc_watches_the_relative_state_folder_where_the_bridge_reads_it(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    elsewhere = tmp_path / "abc-cwd"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)  # abc runs in another folder than the session's
    s = NvSession(tmp_path, "turns", base_env=_base_env(tmp_path, **{STATE: "rel-state"}),
                  bridge_state_dir=tmp_path / "told")
    await s.ready()  # the session's folder is tmp_path
    handed = s.params("thread/start")[0]["config"]["mcp_servers"]["agent-bridge"]["env"][STATE]
    assert handed == str((tmp_path / "rel-state").resolve())
    assert s.orch._bridge.state_dir == Path(handed)
    assert s.records("mismatch") == []
    await s.close()


def _link(link: Path, target: Path) -> None:
    """A folder link: a junction on Windows (no privilege needed), else a symbolic link."""
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        os.symlink(target, link, target_is_directory=True)


def test_a_relative_state_folder_with_dotdot_is_the_folder_a_process_in_a_linked_session_folder_makes(
        tmp_path: Path) -> None:
    """The session's folder is a link to a folder two levels down. The handed folder is the one a process started in
    the session's folder (as Codex starts the bridge) makes from the relative value, whatever the system makes of
    `..` after a link (POSIX follows the link; Windows reads `..` by name)."""
    real = tmp_path / "deep" / "real"
    real.mkdir(parents=True)
    session = tmp_path / "project"
    _link(session, real)
    relative = os.path.join("..", "state")
    config = bridge_server_config(_settings(tmp_path), command=["bridge.exe"],
                                  environ={STATE: relative, "PATH": "x"}, cwd=str(session))
    handed = Path(config["mcp_servers"]["agent-bridge"]["env"][STATE])
    subprocess.run([sys.executable, "-c", f"import os; os.makedirs({relative!r})"], cwd=session, check=True)
    assert handed.is_dir() and handed.is_absolute()

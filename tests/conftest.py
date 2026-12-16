"""Shared test setup."""

from __future__ import annotations


import pytest

from agent_bridge import nesting
from agent_bridge.nesting import ENV_PARENT_JOB, ENV_PARENT_OWNER


@pytest.fixture(scope="session")
def _external_bridge_pids() -> set[int]:
    return {
        pid for pid, _ in nesting.ancestor_chain() or ()
        if nesting._is_bridge_command(nesting._process_command_line(pid) or [])
    }


@pytest.fixture(autouse=True)
def _not_inside_a_bridge_job(monkeypatch: pytest.MonkeyPatch, _external_bridge_pids: set[int]) -> None:
    """Run every test as if no bridge had started it.

    The suite is often run by a subagent that a bridge started, which carries the nesting marker.
    Without this, every bridge a test starts would take itself for a nested one and refuse jobs.
    Tests of the guard set the marker themselves.
    """
    monkeypatch.delenv(ENV_PARENT_JOB, raising=False)
    monkeypatch.delenv(ENV_PARENT_OWNER, raising=False)
    if _external_bridge_pids:
        command_line = nesting._process_command_line
        monkeypatch.setattr(
            nesting, "_process_command_line", lambda pid: [] if pid in _external_bridge_pids else command_line(pid),
        )


@pytest.fixture(autouse=True)
def _own_state_folder(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> None:
    """Give every test its own bridge state folder, not yet made, so nothing a test does reaches the real
    `~/.agent-bridge`: the chat screen's prompt history went there before. A test that needs another folder, or
    none, sets or removes `AGENT_BRIDGE_STATE_DIR` itself."""
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(tmp_path_factory.mktemp("own") / "state"))


@pytest.fixture(autouse=True)
def _own_claude_config(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> None:
    """Give every test its own Claude Code config folder (`CLAUDE_CONFIG_DIR`), not yet made, so nothing a test does
    reads the real `~/.claude`: abc reads Claude Code's saved sessions there. A test that needs another folder sets
    `CLAUDE_CONFIG_DIR` itself."""
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path_factory.mktemp("claude") / "config"))


@pytest.fixture(autouse=True)
def _no_real_window(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> None:
    """No test opens abc's window on this terminal, and the agent behind it: one that needs a window names its own."""
    from agent_bridge.chat import window

    monkeypatch.setattr(window, "program", lambda: [str(tmp_path_factory.getbasetemp() / "no-window")])

"""The Codex and NVIDIA routes as abc's jobs run them: the read-only mode, and no bridge server in a job's threads
(`SessionOptions.bridge_server` off), on the recorded stand-in of the Codex route's own tests."""

from __future__ import annotations

from pathlib import Path

from test_chat_codex import BRIDGE_CONFIG, Session, _refused_thread_start
from test_chat_nvidia import NvSession

OFF = {"mcp_servers": {"agent-bridge": {"enabled": False}}}


async def test_a_read_job_thread_asks_nothing_changes_nothing_and_has_no_bridge(tmp_path: Path) -> None:
    s = Session(tmp_path, "stream")
    ready = await s.ready(mode="read-only", bridge_server=False)
    assert s.params("thread/start") == [{"cwd": str(tmp_path), "approvalPolicy": "never", "sandbox": "read-only",
                                         "config": OFF}]
    assert ready.mode == "read-only" and "read-only" in [m.id for m in ready.capabilities.modes]
    await s.close()
    owner = Session(tmp_path / "owner", "stream")
    menu = await owner.ready()
    assert "read-only" not in [m.id for m in menu.capabilities.modes]
    assert owner.params("thread/start")[0]["config"] == BRIDGE_CONFIG
    await owner.close()


async def test_a_job_thread_on_a_codex_with_no_bridge_registered_goes_again_without_the_entry(tmp_path: Path) -> None:
    s = Session(tmp_path, _refused_thread_start(None), bridge_env={"AGENT_BRIDGE_STATE_DIR": str(tmp_path / "state")})
    ready = await s.ready(mode="ask", bridge_server=False)
    plain = {"cwd": str(tmp_path), "approvalPolicy": "on-request", "sandbox": "workspace-write"}
    assert s.params("thread/start") == [{**plain, "config": OFF}, plain]
    assert ready.mode == "ask"
    await s.close()


async def test_an_nvidia_job_thread_is_not_handed_the_bridge(tmp_path: Path) -> None:
    s = NvSession(tmp_path, "turns")
    await s.ready(cwd=str(tmp_path), bridge_server=False)
    assert "config" not in s.params("thread/start")[0]
    await s.close()

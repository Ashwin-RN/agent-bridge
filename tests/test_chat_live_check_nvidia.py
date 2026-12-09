"""The --nvidia guards of `scripts/live-checks/chat_codex_session.py`, proved without NVIDIA or the network.

The script is loaded as a module. The thread-call guard runs its `GatedNvidia` against `tests/rpc_standin.py`
playing `tests/fixtures/chat/nvidia/turns.jsonl` with a made-up key; the home guard reads a temp home folder
(`USERPROFILE` and `HOME` point at it); the usage check reads events made from the recorded `usage` call of
`turns` and a temp bridge database made with the bridge's own store. No test starts a real CLI, reads a real home
or calls NVIDIA.
"""

from __future__ import annotations

import asyncio
import copy
import importlib.util
import os
import shutil
import sys
import tempfile
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
from test_chat_codex import STANDIN
from test_chat_nvidia import NvSession, _base_env, _settings, _steps

from agent_bridge.chat.codex import item_events
from agent_bridge.chat.contract import Activity, CallFailed, TurnEnded
from agent_bridge.storage import BridgeStore

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "live-checks" / "chat_codex_session.py"


@pytest.fixture
def live(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    spec = importlib.util.spec_from_file_location("chat_codex_session_under_test", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setattr(sys, "path", list(sys.path))  # the script puts its checkout's src first; undone after
    spec.loader.exec_module(module)
    return module


# --- (a) the thread-call guard checks before it writes --------------------------------------------------------------


async def test_a_thread_call_without_the_isolation_variables_is_held_back_before_it_is_written(
        live: ModuleType, tmp_path: Path) -> None:
    want = {"AGENT_BRIDGE_STATE_DIR": str(tmp_path / "state")}  # what the made-up environment hands the bridge
    live.NV = live.NvidiaRun(_settings(tmp_path), want)
    threads = live.ThreadCalls(tmp_path / "state")
    s = NvSession(tmp_path, "turns")

    def wire(direction: str, obj: Any) -> None:
        s.wire.append((direction, obj))
        threads.wire(direction, obj)

    s.orch = live.GatedNvidia(threads=threads, command=[sys.executable, str(STANDIN), str(tmp_path / "fixture.jsonl"),
                                                        str(s.log)],
                              wire_log=wire, settings=_settings(tmp_path), base_env=_base_env(tmp_path),
                              bridge_command=[str(tmp_path / "bridge.exe"), "-m", "agent_bridge"])
    await s.ready()
    assert threads.isolated == [True] and len(s.params("thread/start")) == 1
    # The config the window would hand over next no longer names the temp state folder.
    s.orch._handed["mcp_servers"]["agent-bridge"]["env"]["AGENT_BRIDGE_STATE_DIR"] = str(tmp_path / "elsewhere")
    await s.orch.new_session()
    got = await s.until(lambda e: isinstance(e, CallFailed), timeout=3)
    assert len(s.params("thread/start")) == 1  # never written
    assert got[-1] == CallFailed("new_session", live.HELD_BACK)
    assert threads.held_back == 1 and threads.isolated == [True]
    with pytest.raises(live.StopRun):
        await s.orch.send("anything")  # and nothing more is sent
    await s.close()


# --- (b) the real homes: side files, appends and edits, compared in a finally ---------------------------------------


def _homes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, Path]:
    """Made-up real homes: the home folder the script reads them from (`Path.home()`) is a temp one. The bridge's
    folder, a Codex session file, and the NVIDIA home's `config.toml`."""
    home = tmp_path / "home"
    bridge, nv = home / ".agent-bridge", home / ".codex-nvidia"
    bridge.mkdir(parents=True)
    (bridge / "bridge.db").write_bytes(b"db")
    rollout = home / ".codex" / "sessions" / "2026" / "12" / "rollout-1.jsonl"
    rollout.parent.mkdir(parents=True)
    rollout.write_text("{}\n", encoding="utf-8")
    nv.mkdir()
    (nv / "config.toml").write_text("a = 1\n", encoding="utf-8")
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("HOME", str(home))
    assert Path.home() == home
    return bridge, rollout, nv / "config.toml"


def _later(path: Path) -> None:
    """Moves a file's modification time a second on, as a write does."""
    then = path.stat().st_mtime_ns + 10**9
    os.utime(path, ns=(then, then))


def test_the_home_guard_sees_a_side_file_an_append_and_an_edit_and_says_which(
        live: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bridge, rollout, config = _homes(tmp_path, monkeypatch)
    assert [ok for _, ok in live.RealHomes().checks()] == [True, True, True]
    homes = live.RealHomes()
    (bridge / "bridge.db-wal").write_bytes(b"wal")  # SQLite's side file, made
    with rollout.open("a", encoding="utf-8") as f:  # an existing session file, written to
        f.write("{}\n")
    config.write_text("a = 2\n", encoding="utf-8")  # an existing config edited, the same size
    _later(config)
    checks = homes.checks()
    assert [ok for _, ok in checks] == [False, False, False]
    assert checks[0][0].endswith("(changed: bridge.db-wal)")
    assert checks[1][0].endswith("(1 changed)")
    assert checks[2][0].endswith("(changed: config.toml)")


async def test_a_run_that_ends_with_an_exception_still_compares_the_homes_and_the_exception_goes_on(
        live: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    bridge, _, _ = _homes(tmp_path, monkeypatch)
    made = tmp_path / "made"
    made.mkdir()

    def mkdtemp(prefix: str = "") -> str:
        """The script's temp folders, made under the test's; the NVIDIA home's, made just after the guard has read
        the real homes, breaks the run once the real database has been written to."""
        if prefix == "chat-codex-live-nvidia-home-":
            _later(bridge / "bridge.db")
            raise RuntimeError("the run broke")
        return tempfile.mkdtemp(prefix=prefix, dir=made)

    monkeypatch.setattr(live, "tempfile", SimpleNamespace(mkdtemp=mkdtemp))
    monkeypatch.setattr(sys, "argv", ["chat_codex_session.py", "--nvidia"])
    with pytest.raises(RuntimeError, match="the run broke"):
        await live.main()
    assert "FAIL --nvidia guard: the real bridge database" in capsys.readouterr().out


async def test_a_run_that_returns_before_comparing_exits_with_1_when_a_home_changed(
        live: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    bridge, _, _ = _homes(tmp_path, monkeypatch)

    async def early(homes: list[Any]) -> int:
        homes.append(live.RealHomes())
        (bridge / "bridge.db-shm").write_bytes(b"shm")
        return 0

    monkeypatch.setattr(live, "run_checks", early)
    assert await live.main() == 1
    assert "FAIL --nvidia guard: the real bridge database and its side files did not change (changed: bridge.db-shm)" \
        in capsys.readouterr().out

    async def whole(homes: list[Any]) -> int:
        homes.append(live.RealHomes())
        homes[0].checks()  # the run compared them itself
        return 3

    monkeypatch.setattr(live, "run_checks", whole)
    assert await live.main() == 3  # its own exit code, and nothing printed again
    assert "--nvidia guard" not in capsys.readouterr().out


async def test_a_home_that_cannot_be_read_again_is_a_failure_and_never_hides_the_run_s_exception(
        live: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    _homes(tmp_path, monkeypatch)

    def unreadable() -> Any:
        raise PermissionError("made up: the folder cannot be listed")

    async def broken(homes: list[Any]) -> int:
        homes.append(live.RealHomes())
        monkeypatch.setattr(homes[0], "read", unreadable)
        raise RuntimeError("the run broke")

    monkeypatch.setattr(live, "run_checks", broken)
    with pytest.raises(RuntimeError, match="the run broke"):
        await live.main()
    assert "FAIL --nvidia guard: the real homes could not be read again (made up: the folder cannot be listed)" \
        in capsys.readouterr().out


def _no_configured_homes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Leaves the configured Codex and NVIDIA homes to their defaults under the temp home folder."""
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.delenv("AGENT_BRIDGE_NVIDIA_CODEX_HOME", raising=False)


def _unreadable(tmp_path: Path) -> Path:
    """A folder whose own `stat()`, and that of anything under it, fails with an error that is not absence: on Windows
    a name with "?" in it (WinError 123), elsewhere a path under a regular file (ENOTDIR)."""
    if os.name == "nt":
        return tmp_path / "what?"
    (tmp_path / "file").write_text("", encoding="utf-8")
    return tmp_path / "file" / "child"


def test_only_a_missing_file_is_absent_and_any_other_stat_error_goes_on(live: ModuleType, tmp_path: Path) -> None:
    assert live._stat(tmp_path / "missing") is None
    with pytest.raises(OSError) as raised:
        live._stat(_unreadable(tmp_path) / "bridge.db")
    assert not isinstance(raised.value, FileNotFoundError)


@pytest.mark.parametrize("variable", ["HOME", "AGENT_BRIDGE_STATE_DIR", "CODEX_HOME", "AGENT_BRIDGE_NVIDIA_CODEX_HOME"])
def test_a_home_that_cannot_be_read_is_an_error_and_never_taken_for_absent(
        live: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, variable: str) -> None:
    _homes(tmp_path, monkeypatch)
    _no_configured_homes(monkeypatch)
    live.RealHomes()  # readable as it is
    bad = str(_unreadable(tmp_path))
    for name in (("USERPROFILE", "HOME") if variable == "HOME" else (variable,)):
        monkeypatch.setenv(name, bad)
    with pytest.raises(OSError):
        live.RealHomes()


def test_the_configured_homes_are_guarded_besides_the_default_ones_and_one_folder_is_read_once(
        live: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bridge, rollout, _ = _homes(tmp_path, monkeypatch)
    state, codex, nv = tmp_path / "set-state", tmp_path / "set-codex", tmp_path / "set-nvidia"
    state.mkdir()
    (state / "bridge.db").write_bytes(b"db")
    mine = codex / "sessions" / "2026" / "rollout-9.jsonl"
    mine.parent.mkdir(parents=True)
    mine.write_text("{}\n", encoding="utf-8")
    nv.mkdir()
    (nv / "config.toml").write_text("a = 1\n", encoding="utf-8")
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(state))
    monkeypatch.setenv("CODEX_HOME", str(codex))
    monkeypatch.setenv("AGENT_BRIDGE_NVIDIA_CODEX_HOME", str(nv))
    homes = live.RealHomes()
    (state / "bridge.db-wal").write_bytes(b"wal")
    with mine.open("a", encoding="utf-8") as f:
        f.write("{}\n")
    (nv / "config.toml").write_text("a = 2\n", encoding="utf-8")
    _later(nv / "config.toml")
    checks = homes.checks()
    assert [ok for _, ok in checks] == [False, False, False]
    assert checks[0][0].endswith(f"(changed: {state / 'bridge.db-wal'})")  # a configured folder's by its full path
    assert checks[1][0].endswith("(1 changed)")
    assert checks[2][0].endswith(f"(changed: {nv / 'config.toml'})")

    # The configured folders are the default ones (in another case on Windows): each is read once, by bare names.
    home = tmp_path / "home"
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(bridge))
    monkeypatch.setenv("CODEX_HOME", str(home / ".codex").upper() if os.name == "nt" else str(home / ".codex"))
    monkeypatch.setenv("AGENT_BRIDGE_NVIDIA_CODEX_HOME", str(home / ".codex-nvidia"))
    homes = live.RealHomes()
    (bridge / "bridge.db-shm").write_bytes(b"shm")
    with rollout.open("a", encoding="utf-8") as f:
        f.write("{}\n")
    checks = homes.checks()
    assert [ok for _, ok in checks] == [False, False, True]
    assert checks[0][0].endswith("(changed: bridge.db-shm)")
    assert checks[1][0].endswith("(1 changed)")


def test_the_nvidia_home_s_session_files_are_guarded_too(
        live: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _homes(tmp_path, monkeypatch)
    _no_configured_homes(monkeypatch)
    rollout = tmp_path / "home" / ".codex-nvidia" / "sessions" / "2026" / "12" / "rollout-2.jsonl"
    rollout.parent.mkdir(parents=True)
    rollout.write_text("{}\n", encoding="utf-8")
    homes = live.RealHomes()
    with rollout.open("a", encoding="utf-8") as f:
        f.write("{}\n")
    checks = homes.checks()
    assert [ok for _, ok in checks] == [True, False, True]
    assert checks[1][0].endswith("(1 changed)")


async def test_a_home_that_cannot_be_read_at_the_end_of_the_run_is_reported_by_main(
        live: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    _homes(tmp_path, monkeypatch)
    _no_configured_homes(monkeypatch)
    sessions = tmp_path / "home" / ".codex" / "sessions"

    async def ends(homes: list[Any]) -> int:
        homes.append(live.RealHomes())
        shutil.rmtree(sessions)
        sessions.write_text("", encoding="utf-8")  # a file where the folder was: it cannot be listed
        homes[0].checks()  # as the run does last
        return 0

    monkeypatch.setattr(live, "run_checks", ends)
    with pytest.raises(NotADirectoryError):
        await live.main()
    assert "FAIL --nvidia guard: the real homes could not be read again (" in capsys.readouterr().out


class _Started(Exception):
    """Raised by the test's `mkdtemp`: the run went past the guard's first read."""


async def test_a_home_that_cannot_be_read_at_the_start_fails_the_run_with_nothing_started(
        live: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    _homes(tmp_path, monkeypatch)
    _no_configured_homes(monkeypatch)
    bad = str(_unreadable(tmp_path))
    monkeypatch.setenv("USERPROFILE", bad)
    monkeypatch.setenv("HOME", bad)
    asked: list[str] = []

    def mkdtemp(prefix: str = "") -> str:
        """No temp folder may be made, and nothing started, once the guard has failed."""
        asked.append(prefix)
        raise _Started(prefix)

    monkeypatch.setattr(live, "tempfile", SimpleNamespace(mkdtemp=mkdtemp))
    monkeypatch.setattr(sys, "argv", ["chat_codex_session.py", "--nvidia"])
    try:
        code: int | None = await live.main()
    except _Started:
        code = None
    assert code == 1 and asked == []
    assert "FAIL --nvidia guard: the real homes could not be read (" in capsys.readouterr().out


# --- (c) the usage check wants the tool's own reply and the bridge registered ---------------------------------------


def _usage_item() -> dict[str, Any]:
    """The recorded `item/completed` of `turns`' call of the bridge's `usage`."""
    for step in _steps("turns"):
        msg = step.get("msg") if isinstance(step.get("msg"), dict) else {}
        item = (msg.get("params") or {}).get("item") if msg.get("method") == "item/completed" else None
        if isinstance(item, dict) and item.get("type") == "mcpToolCall" and item.get("tool") == "usage":
            return copy.deepcopy(item)
    raise AssertionError("no usage call in turns")


class _Orch:
    """Stands in for the adapter in `nvidia_usage_turn`: its turn gives `events`, then ends completed."""

    def __init__(self, events: list[Any]) -> None:
        self._events = events

    async def send(self, text: str) -> None:
        pass

    async def events(self) -> Any:
        for event in [*self._events, TurnEnded("t1", "completed")]:
            yield event
        await asyncio.Event().wait()


async def _usage_checks(live: ModuleType, item: dict[str, Any], state: Path) -> list[tuple[str, bool]]:
    events = [Activity(e) for e in item_events("item/completed", item)]
    orch = _Orch(events)
    run = live.Run(orch)
    checks: list[tuple[str, bool]] = []
    try:
        await live.nvidia_usage_turn(orch, run, state, checks)
    finally:
        run.pump.cancel()
    return checks[:2]


async def test_the_usage_check_wants_a_completed_call_with_its_reply_and_the_bridge_registered(
        live: ModuleType, tmp_path: Path) -> None:
    state = tmp_path / "state"
    BridgeStore(state)  # the database is made, and no bridge is registered in it yet
    good = _usage_item()
    failed = copy.deepcopy(good)
    failed.update({"status": "failed", "result": None, "error": {"message": "tool call failed"}})
    assert [ok for _, ok in await _usage_checks(live, failed, state)] == [False, False]
    marked = copy.deepcopy(good)
    marked["status"] = "failed"  # made up: the tool's reply, on a call Codex marked failed
    assert [ok for _, ok in await _usage_checks(live, marked, state)] == [False, False]
    assert [ok for _, ok in await _usage_checks(live, good, state)] == [True, False]  # not registered
    BridgeStore(state).register_owner("owner-1", os.getpid())
    assert [ok for _, ok in await _usage_checks(live, good, state)] == [True, True]

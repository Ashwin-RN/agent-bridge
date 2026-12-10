"""The --nvidia home guard of `scripts/live-checks/chat_codex_session.py` when a configured home is another home's
default folder: each file is compared by its own path, so one never hides another of the same name.

The script is loaded as a module and reads a temp home folder (`USERPROFILE` and `HOME` point at it). No test
starts a real CLI, reads a real home or calls NVIDIA.
"""

from __future__ import annotations

from pathlib import Path
from types import ModuleType

import pytest
from test_chat_live_check_nvidia import _homes, _later, _no_configured_homes, live  # noqa: F401 - live is a fixture


def test_a_state_folder_set_to_the_codex_home_hides_neither_bridge_database(
        live: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bridge, _, _ = _homes(tmp_path, monkeypatch)
    _no_configured_homes(monkeypatch)
    codex = tmp_path / "home" / ".codex"
    (codex / "bridge.db").write_bytes(b"other")
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(codex))
    homes = live.RealHomes()
    _later(bridge / "bridge.db")  # the default folder's database, written
    checks = homes.checks()
    assert not checks[0][1] and checks[0][0].endswith("(changed: bridge.db)")

    homes = live.RealHomes()
    _later(codex / "bridge.db")  # the configured folder's, written: named by its full path
    checks = homes.checks()
    assert not checks[0][1] and checks[0][0].endswith(f"(changed: {codex / 'bridge.db'})")


def test_an_nvidia_home_set_to_the_codex_home_hides_neither_config(
        live: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _, _, config = _homes(tmp_path, monkeypatch)
    _no_configured_homes(monkeypatch)
    codex = tmp_path / "home" / ".codex"
    (codex / "config.toml").write_text("b = 1\n", encoding="utf-8")
    monkeypatch.setenv("AGENT_BRIDGE_NVIDIA_CODEX_HOME", str(codex))
    homes = live.RealHomes()
    config.write_text("a = 2\n", encoding="utf-8")  # the default NVIDIA home's config, edited
    _later(config)
    checks = homes.checks()
    assert not checks[2][1] and checks[2][0].endswith("(changed: config.toml)")

    homes = live.RealHomes()
    (codex / "config.toml").write_text("b = 2\n", encoding="utf-8")  # the configured one's: by its full path
    _later(codex / "config.toml")
    checks = homes.checks()
    assert not checks[2][1] and checks[2][0].endswith(f"(changed: {codex / 'config.toml'})")

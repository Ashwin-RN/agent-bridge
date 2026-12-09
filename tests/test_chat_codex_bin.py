"""Which Codex binary abc starts on the Codex and NVIDIA routes when no command is given: the one
`AGENT_BRIDGE_CODEX_BIN` names, as the bridge's own Codex jobs do.

The bridge's lookup (`agent_bridge.backends.codex.resolve_codex_command`) is replaced here by one that notes what it
was asked for and hands back the stand-in (`tests/rpc_standin.py` playing a recording), so no test looks for the real
CLI on PATH or starts it.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest
from test_chat_codex import STANDIN, Session
from test_chat_nvidia import NvSession, _base_env, _settings
from test_chat_nvidia import _steps as _nv_steps

import agent_bridge.backends.codex as codex_backend


def _asked_for(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[Any]:
    """Replaces the lookup: each call's argument is noted, and the stand-in is handed back."""
    asked: list[Any] = []

    def lookup(configured: str | None = None) -> list[str]:
        asked.append(configured)
        return [sys.executable, str(STANDIN), str(tmp_path / "fixture.jsonl"), str(tmp_path / "standin.log")]

    monkeypatch.setattr(codex_backend, "resolve_codex_command", lookup)
    return asked


async def test_the_codex_route_starts_the_binary_the_setting_names(tmp_path: Path,
                                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    asked = _asked_for(monkeypatch, tmp_path)
    binary = str(tmp_path / "tools" / "codex-pinned.exe")
    env = {"PATH": "", "SYSTEMROOT": "C:\\Windows", "AGENT_BRIDGE_CODEX_BIN": binary}
    s = Session(tmp_path, "usage", command=None, base_env=env)
    await s.ready()
    assert asked == [binary]
    await s.close()


async def test_a_binary_given_to_the_codex_route_wins_over_the_setting(tmp_path: Path,
                                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    asked = _asked_for(monkeypatch, tmp_path)
    given = str(tmp_path / "given-codex.exe")
    env = {"PATH": "", "SYSTEMROOT": "C:\\Windows", "AGENT_BRIDGE_CODEX_BIN": str(tmp_path / "set-codex.exe")}
    s = Session(tmp_path, "usage", command=None, codex_bin=given, base_env=env)
    await s.ready()
    assert asked == [given]
    await s.close()


async def test_the_nvidia_route_starts_the_binary_its_settings_name(tmp_path: Path,
                                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    asked = _asked_for(monkeypatch, tmp_path)
    binary = str(tmp_path / "tools" / "codex-pinned.exe")
    s = NvSession(tmp_path, _nv_steps("kids")[:10], command=None, settings=_settings(tmp_path, codex_bin=binary),
                  base_env=_base_env(tmp_path))
    await s.ready()
    assert asked == [binary]
    await s.close()

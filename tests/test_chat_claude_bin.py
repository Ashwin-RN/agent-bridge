"""Which Claude Code binary abc starts when no command is given: `claude_bin`, else the one
`AGENT_BRIDGE_CLAUDE_BIN` names, as the bridge's own Claude jobs do, else the one found on PATH.

The bridge's lookup (`agent_bridge.backends.claude.resolve_claude_command`) is replaced here by one that notes what it
was asked for and hands back the stand-in, so no test looks for the real CLI or starts it.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest
from test_chat_claude import STANDIN, Session, _ready

import agent_bridge.backends.claude as claude_backend


def _asked_for(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[Any]:
    asked: list[Any] = []

    def lookup(configured: str | None = None) -> list[str]:
        asked.append(configured)
        return [sys.executable, str(STANDIN), str(tmp_path / "fixture.jsonl"), str(tmp_path / "standin.log")]

    monkeypatch.setattr(claude_backend, "resolve_claude_command", lookup)
    return asked


async def test_the_claude_route_starts_the_binary_the_setting_names(tmp_path: Path,
                                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    asked = _asked_for(monkeypatch, tmp_path)
    binary = str(tmp_path / "tools" / "claude-pinned.exe")
    s = Session(tmp_path, "permission", command=None, base_env={"SYSTEMROOT": "C:\\Windows",
                                                                 "AGENT_BRIDGE_CLAUDE_BIN": binary})
    await _ready(s)
    await s.close()
    assert asked == [binary]


async def test_a_binary_given_to_the_claude_route_wins_over_the_setting(tmp_path: Path,
                                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    asked = _asked_for(monkeypatch, tmp_path)
    given = str(tmp_path / "given-claude.exe")
    s = Session(tmp_path, "permission", command=None, claude_bin=given,
                base_env={"SYSTEMROOT": "C:\\Windows", "AGENT_BRIDGE_CLAUDE_BIN": str(tmp_path / "set-claude.exe")})
    await _ready(s)
    await s.close()
    assert asked == [given]


async def test_with_no_setting_the_claude_route_looks_on_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    asked = _asked_for(monkeypatch, tmp_path)
    s = Session(tmp_path, "permission", command=None, base_env={"SYSTEMROOT": "C:\\Windows"})
    await _ready(s)
    await s.close()
    assert asked == [None]

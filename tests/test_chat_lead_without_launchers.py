"""A lead of abc's window when abc cannot write its launchers: it starts as it would by itself."""

from __future__ import annotations

from pathlib import Path

import pytest

from agent_bridge.chat import cli, record_cli
from agent_bridge.chat.contract import SessionOptions


def test_a_lead_keeps_its_own_ways_to_start_sub_agents_when_the_launchers_cannot_be_written(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    blocked = tmp_path / "state"
    blocked.write_text("a file where the state folder should be")  # so the launchers' folder cannot be made
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(blocked))
    monkeypatch.setattr(record_cli, "_WRITTEN", set(), raising=False)
    given = SessionOptions(cwd=".")
    options = cli.lead_options(given)
    assert options.bridge_server and options.own_agents and options.agents_note is None and options.env is None

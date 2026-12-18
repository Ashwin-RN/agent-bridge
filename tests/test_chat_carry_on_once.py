"""`abc --carry-on` in the window works the conversation out once: before the window opens, where a refusal is said,
and the first start takes that answer rather than reading the record again. The agent is the scripted stand-in."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from test_chat_carry_on import S3, _codex
from test_chat_fresh_start import ASK, project, seed_record, state  # noqa: F401 - the fixtures

from agent_bridge.chat import carry, cli, window


def test_the_window_works_the_carry_on_out_once_and_its_first_start_carries_it(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    conv = seed_record(state, project, route="claude")
    orch = _codex(S3, project)
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (orch, None))
    monkeypatch.setattr(window, "program", lambda: [sys.executable])
    real, resolved, started = carry.resolve, [], []

    def resolve(*args, **kwargs):
        resolved.append(args)
        return real(*args, **kwargs)

    def run(self) -> int:  # the window's first start, as the session makes it
        started.append(self.session.starter.open("codex"))
        return 0

    monkeypatch.setattr(carry, "resolve", resolve)
    monkeypatch.setattr(window.Window, "run", run)
    assert cli.main(["--orchestrator", "codex", "--carry-on", conv, ASK]) == 0
    [agent] = started
    assert len(resolved) == 1 and agent.carry is not None and agent.carry.conversation == conv

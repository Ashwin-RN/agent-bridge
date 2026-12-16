"""The screen's `/status` and `/mcp`, a route's own commands (contract rule 12), and the session to reopen,
driven headless against `ScriptedOrchestrator`. No test sleeps for a fixed time: each waits on a condition.
"""

from __future__ import annotations

import asyncio
import dataclasses
from pathlib import Path

import pytest
from headless import ready

from agent_bridge.chat.contract import (Busy, Capabilities, Notice, Orchestrator, SessionOptions, SlashCommand,
    TurnEnded, TurnStarted, Unsupported)
from agent_bridge.chat.scripted import ScriptedOrchestrator

OWN = (SlashCommand("compact", "Compact the conversation"), SlashCommand("rename", "Name the session", "<name>"))
RUNS = Capabilities(run_command=True, steer=True, resume=True, context_meter=True)  # a route like Codex


@pytest.fixture(autouse=True)
def _state_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    state = tmp_path / "state"
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(state))
    return state


def _orch(caps: Capabilities, commands: dict, turns: list | None = None, delay: float = 0.0) -> ScriptedOrchestrator:
    return ScriptedOrchestrator(ready(caps, OWN), turns or [], commands=commands, delay=delay)


# --- the contract and the stand-in ------------------------------------------------------------------


async def test_a_command_that_starts_a_turn_queues_its_turn_started_before_run_command_returns() -> None:
    assert Capabilities().run_command is False
    assert "run_command" in dir(Orchestrator)
    orch = _orch(RUNS, {"compact": [TurnStarted("c1"), Notice("compacting"), TurnEnded("c1")]})
    await orch.start(SessionOptions(cwd="/work"))
    events = orch.events()
    assert (await events.__anext__()).session_id == "s1"
    await orch.run_command("compact", "")
    assert orch._queue.get_nowait() == TurnStarted("c1")  # queued before the call returned (rules 2 and 12)
    with pytest.raises(Busy):
        await orch.send("while it runs")
    assert await asyncio.wait_for(events.__anext__(), 5) == Notice("compacting")
    assert await asyncio.wait_for(events.__anext__(), 5) == TurnEnded("c1")
    assert orch.called("run_command")[0].args == ("compact", "")


async def test_every_command_that_did_not_raise_has_an_outcome_and_one_not_run_here_raises() -> None:
    orch = _orch(RUNS, {})
    await orch.start(SessionOptions(cwd="/work"))
    await orch.run_command("rename", "river")
    assert orch._queue.get_nowait().session_id == "s1"
    assert orch._queue.get_nowait() == Notice("Ran /rename.")  # unscripted: still one outcome
    with pytest.raises(Unsupported):
        await orch.run_command("review", "")  # not listed
    plain_route = _orch(dataclasses.replace(RUNS, run_command=False), {})
    await plain_route.start(SessionOptions(cwd="/work"))
    with pytest.raises(Unsupported):
        await plain_route.run_command("compact", "")  # no flag


async def test_the_claude_code_route_runs_no_command_itself() -> None:
    from agent_bridge.chat.claude import ClaudeOrchestrator

    claude = ClaudeOrchestrator()
    assert isinstance(claude, Orchestrator)
    with pytest.raises(Unsupported):
        await claude.run_command("compact", "")

"""`/fast` on the screen (contract rule 17), driven headless against `ScriptedOrchestrator`: the agent's own faster tier
switched, set on or off, refused where the session offers none, its lines in the agent's words, its name on the bottom
line while it is on, its row in `/status`, a refusal shown, a change the agent made by itself, and print mode's
refusal. No test sleeps for a fixed time: each waits on a condition.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest
from headless import CAPS, ready
from test_chat_print import go
from test_chat_print import ready as print_ready
from test_chat_print import turn as print_turn

from agent_bridge.chat.contract import CallFailed, Capabilities, Choice, SessionOptions, Unsupported
from agent_bridge.chat.scripted import ScriptedOrchestrator

TIER = Choice("priority", "Fast", "2x speed, increased usage")
FAST_CAPS = dataclasses.replace(CAPS, fast=TIER)


@pytest.fixture(autouse=True)
def _state_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    state = tmp_path / "state"
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(state))
    return state


async def test_print_mode_refuses_fast_and_calls_nothing() -> None:
    orch = ScriptedOrchestrator(print_ready(Capabilities(fast=TIER), fast=False), [print_turn("t1")])
    result, out, err = await go(orch, "/fast on")
    assert result.code == 1 and out == "" and "/fast is a command of the chat screen" in err
    assert not orch.called("set_fast") and not orch.called("send")


async def test_the_stand_in_takes_off_while_a_tier_it_no_longer_offers_is_on_and_only_then() -> None:
    orch = ScriptedOrchestrator(ready(CAPS, fast=True), [])
    await orch.start(SessionOptions(cwd="/work"))
    with pytest.raises(Unsupported):
        await orch.set_fast(True)
    await orch.set_fast(False)
    with pytest.raises(Unsupported):
        await orch.set_fast(False)  # off now: there is no tier here
    await orch.close()


async def test_the_stand_in_ends_a_held_call_before_the_session_ends() -> None:
    orch = ScriptedOrchestrator(ready(FAST_CAPS, fast=False), [], fast_hold=True)
    await orch.start(SessionOptions(cwd="/work"))
    await orch.set_fast(True)
    await orch.close()
    events = [event async for event in orch.events()]
    assert [type(e).__name__ for e in events[1:]] == ["CallFailed", "SessionEnded"]
    assert isinstance(events[1], CallFailed) and events[1].call == "set_fast"

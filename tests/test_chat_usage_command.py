"""`/usage` on the screen (contract rule 15), driven headless against `ScriptedOrchestrator`: one panel added at once
and filled in place as the answers come, the limits read on request, a read's answer replacing the windows known and
a pushed update merging by name, the last turn's tokens and cost kept for the session, and a session that has ended.
No test sleeps for a fixed time: each waits on a condition.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from headless import ready

from agent_bridge.chat.contract import Busy, CallFailed, SessionEnded, SessionOptions, Unsupported, UsageUpdated
from agent_bridge.chat.demo import demo_orchestrator
from agent_bridge.chat.scripted import LIMITS_ENDED, READING_LIMITS, ScriptedOrchestrator


@pytest.fixture(autouse=True)
def _state_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    state = tmp_path / "state"
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(state))
    return state


# --- the stand-in and the demo ------------------------------------------------------------------------------------


async def test_the_stand_in_keeps_one_read_at_a_time_and_ends_a_read_on_its_way_before_session_ended() -> None:
    orch = ScriptedOrchestrator(ready(), limits=[])
    await orch.start(SessionOptions(cwd="/work"))
    await orch.read_limits()
    with pytest.raises(Busy, match=READING_LIMITS):
        await orch.read_limits()
    await orch.close()
    events = [event async for event in orch.events()]
    assert events[-2:] == [CallFailed("read_limits", LIMITS_ENDED), SessionEnded("closed", 0)]
    with pytest.raises(Unsupported):
        await ScriptedOrchestrator(ready()).read_limits()  # no `limits`: a route whose agent reports none


async def test_the_demo_answers_usage_with_two_windows() -> None:
    orch = demo_orchestrator("/work", delay=0)
    await orch.read_limits()
    answer = orch._queue.get_nowait()
    while not isinstance(answer, UsageUpdated) or answer.answers != "read_limits":
        answer = orch._queue.get_nowait()
    assert [limit.label for limit in answer.limits] == ["5-hour window", "Week"]

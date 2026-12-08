"""Contract rule 13 (sessions in one window) on the scripted stand-in, and on a route without the flag."""

from __future__ import annotations

import asyncio
import dataclasses
import re

import pytest

from agent_bridge.chat.claude import ClaudeOrchestrator
from agent_bridge.chat.contract import (
    Busy,
    CallFailed,
    Capabilities,
    Orchestrator,
    OrchestratorError,
    SessionHistory,
    SessionInfo,
    SessionList,
    SessionOptions,
    SessionReady,
    TaskUpdated,
    TurnEnded,
    TurnStarted,
    Unsupported,
)
from agent_bridge.chat.scripted import NEW, SWITCH_TASKS, SWITCH_TURN, ScriptedOrchestrator

SESSIONS = Capabilities(resume=True, sessions=True)
PAGES = [
    [SessionInfo("s1", name="first", used_at=100.0, made_by="abc"), SessionInfo("s2", preview="Hello there")],
    [SessionInfo("s3", preview="older", made_by="vscode")],
]


def _ready(caps: Capabilities = SESSIONS, session_id: str = "s1") -> SessionReady:
    return SessionReady(session_id=session_id, model="m", effort="low", mode="default", cwd="/work",
                        capabilities=caps, name="first")


async def _drain(orch: ScriptedOrchestrator, count: int) -> list[object]:
    events = orch.events()
    return [await asyncio.wait_for(events.__anext__(), 5) for _ in range(count)]


def test_the_routes_still_satisfy_the_protocol() -> None:
    assert isinstance(ScriptedOrchestrator(_ready(), []), Orchestrator)
    assert isinstance(ClaudeOrchestrator(), Orchestrator)


async def test_a_route_without_the_flag_raises_unsupported_for_all_three() -> None:
    for orch in (ScriptedOrchestrator(_ready(Capabilities(resume=True)), []), ClaudeOrchestrator()):
        with pytest.raises(Unsupported):
            await orch.new_session()
        with pytest.raises(Unsupported):
            await orch.list_sessions()
        with pytest.raises(Unsupported):
            await orch.open_session("s2")


async def test_a_fresh_session_is_a_repeated_session_ready_with_a_new_id_and_no_name() -> None:
    orch = ScriptedOrchestrator(_ready(), [])
    await orch.start(SessionOptions(cwd="/work"))
    await orch.new_session()
    first, fresh = await _drain(orch, 2)
    assert isinstance(first, SessionReady) and first.session_id == "s1"
    assert isinstance(fresh, SessionReady) and (fresh.session_id, fresh.name) == ("new-1", None)
    assert orch.ready.session_id == "new-1"


async def test_the_list_comes_a_page_at_a_time_with_the_cursor_and_the_current_session_marked() -> None:
    orch = ScriptedOrchestrator(_ready(), [], sessions=PAGES)
    await orch.start(SessionOptions(cwd="/work"))
    await orch.list_sessions()
    await orch.list_sessions("1")
    _, first, second = await _drain(orch, 3)
    assert isinstance(first, SessionList) and (first.cursor, first.next_cursor) == (None, "1")
    assert [(i.session_id, i.current) for i in first.sessions] == [("s1", True), ("s2", False)]
    assert isinstance(second, SessionList) and (second.cursor, second.next_cursor) == ("1", None)
    assert [i.session_id for i in second.sessions] == ["s3"]


async def test_opening_a_session_is_its_session_ready_then_its_history_and_an_unknown_one_is_refused() -> None:
    history = SessionHistory(turns=())
    opened = dataclasses.replace(_ready(), session_id="s2", name=None)
    orch = ScriptedOrchestrator(_ready(), [], sessions=PAGES, switches={"s2": [opened, history]})
    await orch.start(SessionOptions(cwd="/work"))
    await orch.open_session("s2")
    await orch.open_session("nope")
    _, ready, shown, refused = await _drain(orch, 4)
    assert ready == opened and shown == history
    assert isinstance(refused, CallFailed) and refused.call == "open_session"
    assert orch.ready.session_id == "s2"  # the refusal left the session as it was
    with pytest.raises(OrchestratorError):
        await orch.open_session("s2")  # the session the window is in


async def test_with_a_turn_running_each_call_raises_busy() -> None:
    orch = ScriptedOrchestrator(_ready(), [[TurnStarted("t1"), TurnEnded("t1")]], delay=60.0, sessions=PAGES,
                                switches={NEW: [dataclasses.replace(_ready(), session_id="x")]})
    await orch.start(SessionOptions(cwd="/work"))
    await orch.send("hello")
    for call in (orch.new_session(), orch.list_sessions(), orch.open_session("s2")):
        with pytest.raises(Busy, match=SWITCH_TURN):
            await call
    assert orch.ready.session_id == "s1"
    await orch.close()


async def test_with_a_bridge_task_running_the_switches_raise_busy_and_the_list_does_not() -> None:
    orch = ScriptedOrchestrator(_ready(), [], sessions=PAGES)
    await orch.start(SessionOptions(cwd="/work"))
    orch.push(TaskUpdated("j1", "started", label="scout", kind="bridge"))
    with pytest.raises(Busy, match=re.escape(SWITCH_TASKS.format(count=1))):
        await orch.new_session()
    with pytest.raises(Busy):
        await orch.open_session("s2")
    await orch.list_sessions()
    orch.push(TaskUpdated("j1", "finished", kind="bridge"))
    await orch.new_session()
    events = await _drain(orch, 5)
    assert isinstance(events[-1], SessionReady) and events[-1].session_id == "new-1"

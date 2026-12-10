"""The chat screen: a message queued behind a /clear the route refuses goes out once the refusal clears the switch,
and x on a sub-agent's row whose run has ended reaches the route, which knows whether work given to it waits.

Driven through the keyboard over `ScriptedOrchestrator` stand-ins; no test starts a real CLI.
"""

from __future__ import annotations

import asyncio
import dataclasses
from pathlib import Path

import pytest
from test_chat_app import SIZE, act, ready, started, wait_until
from test_chat_app_sessions import SESSIONS

from agent_bridge.chat.app import ChatApp
from agent_bridge.chat.contract import (
    Busy,
    CallFailed,
    Notice,
    OrchestratorError,
    SessionOptions,
    TaskUpdated,
    TurnEnded,
    TurnStarted,
)
from agent_bridge.chat.scripted import NEW, Call, ScriptedOrchestrator

QUEUES = dataclasses.replace(SESSIONS, steer=False)  # a message typed while a turn runs waits in the queue
ANSWER = [TurnStarted("t2"), act("message", text="the answer", item_id="m2"), TurnEnded("t2")]


@pytest.fixture(autouse=True)
def _state_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(tmp_path / "state"))


class _Late(ScriptedOrchestrator):
    """The screen's turn is still open when the switch is asked for (its end not yet read): the route's own turn
    has ended, so it takes the switch. `hold` keeps `new_session` from returning until the test lets it."""

    def __init__(self, *args: object, refuse: Exception | None = None, **kw: object) -> None:
        super().__init__(*args, **kw)  # type: ignore[arg-type]
        self.refuse = refuse
        self.hold = asyncio.Event()

    async def new_session(self) -> None:
        if self.refuse is None:
            await super().new_session()
            return
        self.calls.append(Call("new_session"))
        await self.hold.wait()
        raise self.refuse


def _sent(orch: ScriptedOrchestrator) -> list[str]:
    return [c.args[0] for c in orch.called("send")]


async def _queued_behind_an_open_turn(pilot, app: ChatApp, orch: ScriptedOrchestrator) -> None:
    """"hi" opens turn t1 whose end the route has not sent; "more" waits in the queue; then /clear."""
    await pilot.press(*"hi", "enter")
    await wait_until(pilot, lambda: app.busy and _sent(orch) == ["hi"])
    await pilot.press(*"more", "enter")
    await wait_until(pilot, lambda: app.queue == ["more"])
    await pilot.press(*"/clear", "enter")
    await wait_until(pilot, lambda: app._switching == "new_session")
    orch.push(TurnEnded("t1"))  # the turn's end is read while the switch is on its way: the queue waits
    await wait_until(pilot, lambda: not app.busy)
    await pilot.pause()
    assert _sent(orch) == ["hi"] and app.queue == ["more"]


async def test_a_message_queued_behind_a_clear_refused_by_an_event_goes_out_when_the_refusal_comes() -> None:
    orch = _Late(ready(QUEUES), [[TurnStarted("t1")], ANSWER], switches={NEW: [Notice("starting")]})
    app = ChatApp(orch, SessionOptions(cwd="/work"), tick=0.02)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await _queued_behind_an_open_turn(pilot, app, orch)
        orch.push(CallFailed("new_session", "no room for one"))
        await wait_until(pilot, lambda: _sent(orch) == ["hi", "more"])
        assert app.queue == []


async def test_a_message_queued_behind_a_clear_refused_at_the_call_goes_out_when_the_refusal_comes() -> None:
    orch = _Late(ready(QUEUES), [[TurnStarted("t1")], ANSWER], refuse=Busy("A turn is running."))
    app = ChatApp(orch, SessionOptions(cwd="/work"), tick=0.02)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await _queued_behind_an_open_turn(pilot, app, orch)
        orch.hold.set()
        await wait_until(pilot, lambda: _sent(orch) == ["hi", "more"])
        assert app.queue == []


# --- x on a sub-agent's row whose run has ended (66a30f6 sol 4) ------------------------------------------------------


class _Stops(ScriptedOrchestrator):
    def __init__(self, *args: object, refuse: bool = False, **kw: object) -> None:
        super().__init__(*args, **kw)  # type: ignore[arg-type]
        self.refuse = refuse

    async def stop_task(self, task_id: str) -> None:
        await super().stop_task(task_id)
        if self.refuse:
            raise OrchestratorError("It has already ended.")


def _sub_agent(state: str = "finished") -> TaskUpdated:
    return TaskUpdated("c1", state, kind="agent", label="alpha", backend="codex", name="Einstein",  # type: ignore[arg-type]
                       activity=True)


async def _x_on_row(pilot, app: ChatApp, task_id: str) -> None:
    await wait_until(pilot, lambda: task_id in app.tasks and not app.tasks[task_id].running)
    await pilot.press("ctrl+t")
    await wait_until(pilot, lambda: app.focused is app.tasks[task_id])
    await pilot.press("x")


async def test_x_on_a_finished_sub_agent_row_goes_to_the_route_which_holds_it_for_its_next_run() -> None:
    orch = _Stops(ready(SESSIONS), [])
    app = ChatApp(orch, SessionOptions(cwd="/work"), tick=0.02)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        orch.push(_sub_agent())
        await _x_on_row(pilot, app, "c1")
        await wait_until(pilot, lambda: [c.args for c in orch.called("stop_task")] == [("c1",)])


async def test_x_on_a_finished_sub_agent_row_the_route_refuses_says_it_has_ended_and_shows_no_error() -> None:
    orch = _Stops(ready(SESSIONS), [], refuse=True)
    app = ChatApp(orch, SessionOptions(cwd="/work"), tick=0.02)
    flashed: list[str] = []
    app.flash = flashed.append  # type: ignore[method-assign]
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        orch.push(_sub_agent())
        await _x_on_row(pilot, app, "c1")
        await wait_until(pilot, lambda: any("has already ended" in line for line in flashed))
        assert [c.args for c in orch.called("stop_task")] == [("c1",)]  # the route was asked, and refused
        assert not app.transcript.query("ErrorRow")


async def test_a_message_typed_while_a_refusals_line_is_drawn_does_not_overtake_the_queued_one() -> None:
    """As the event-refusal test; the refusal's error row takes a while to draw (held here), and a fresh message is
    sent meanwhile: it queues behind the one the refusal lets go."""
    orch = _Late(ready(QUEUES), [[TurnStarted("t1")], ANSWER, ANSWER], switches={NEW: [Notice("starting")]})
    app = ChatApp(orch, SessionOptions(cwd="/work"), tick=0.02)
    drawn = asyncio.Event()
    shown = app.show_error

    async def slow(text: str) -> None:
        await drawn.wait()
        await shown(text)

    app.show_error = slow  # type: ignore[method-assign]
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await _queued_behind_an_open_turn(pilot, app, orch)
        orch.push(CallFailed("new_session", "no room for one"))
        await wait_until(pilot, lambda: app._switching is None)
        app.run_worker(app.submit("fresh"))
        await pilot.pause(0.2)
        assert _sent(orch) == ["hi"]
        drawn.set()
        await wait_until(pilot, lambda: _sent(orch)[:2] == ["hi", "more"])
        assert "fresh" not in _sent(orch)[:2]

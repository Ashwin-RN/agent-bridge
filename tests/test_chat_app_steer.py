"""The chat screen sending messages into the running turn, driven headless against `ScriptedOrchestrator`.

A route that can steer says so in `Capabilities.steer`; the stand-in then keeps each message waiting until
the test settles it with `push(SteerDelivered(...))` or `push(SteerReturned(...))`. No test sleeps for a
fixed time: each waits on a condition.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest
from test_chat_app import ASK, CAPS, SIZE, act, make, plain, rows, screen_text, started, wait_until

from agent_bridge.chat.app import STEERING_MARK
from agent_bridge.chat.contract import (
    OrchestratorError,
    SessionEnded,
    SteerDelivered,
    SteerReturned,
    TurnEnded,
    TurnStarted,
)
from agent_bridge.chat.transcript import AssistantRow, ErrorRow, NoticeRow, StepRow, UserRow

STEERING = dataclasses.replace(CAPS, steer=True)
RUNNING = [TurnStarted("t1"), TurnEnded("t1")]  # with delay=30 the turn runs until the test ends


@pytest.fixture(autouse=True)
def _state_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    state = tmp_path / "state"
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(state))
    return state


def _conversation(app) -> list[tuple[str, str]]:
    """The user and assistant rows in the order they stand."""
    return [(type(row).__name__, row.text) for row in app.transcript.query("UserRow, AssistantRow")]


async def _busy_with(pilot, app, *texts: str) -> None:
    """Sends `first`, then each of `texts` while that turn runs."""
    await pilot.press(*"first", "enter")
    await wait_until(pilot, lambda: app.busy)
    for text in texts:
        await pilot.press(*text, "enter")


async def test_enter_while_the_agent_works_sends_into_its_turn_and_the_message_waits_marked() -> None:
    app, orch = make([RUNNING], caps=STEERING, delay=30)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await _busy_with(pilot, app, "second")
        await wait_until(pilot, lambda: len(orch.called("steer")) == 1)
        assert orch.called("steer")[0].args == ("steer-1", "second", ())
        assert app.queue == [] and [c.args[0] for c in orch.called("send")] == ["first"]
        assert plain(app.queued) == f"> second{STEERING_MARK}" and app.queued.has_class("on")
        assert f"> second{STEERING_MARK}" in screen_text(app)
        assert [row.text for row in rows(app, UserRow)] == ["first"]  # not shown as sent until it is taken
        assert app.prompt.text == ""


async def test_enter_while_the_agent_works_queues_on_a_route_that_cannot_steer() -> None:
    app, orch = make([RUNNING], delay=30)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await _busy_with(pilot, app, "second")
        await wait_until(pilot, lambda: app.queue == ["second"])
        assert orch.called("steer") == [] and plain(app.queued) == "> second"


async def test_a_delivered_message_becomes_the_users_row_and_ends_the_text_it_cut_off() -> None:
    app, orch = make([RUNNING], caps=STEERING, delay=30)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await _busy_with(pilot, app)
        orch.push(act("message_delta", text="One, two", item_id="a1"), act("command", item_id="c1", text="ls"))
        await wait_until(pilot, lambda: len(app.open_steps) == 1 and len(app.open_texts) == 1)
        await pilot.press(*"stop counting", "enter")
        await wait_until(pilot, lambda: len(orch.called("steer")) == 1)
        orch.push(SteerDelivered("steer-1"))
        await wait_until(pilot, lambda: len(rows(app, UserRow)) == 2)
        assert app.open_texts == [] and [s.item_id for s in app.open_steps] == ["c1"]  # the command still runs
        assert not app.queued.has_class("on") and app.steering == {}
        orch.push(act("message_delta", text="Stopped.", item_id="a2"))
        await wait_until(pilot, lambda: [row.text for row in rows(app, AssistantRow)] == ["One, two", "Stopped."])
        assert _conversation(app) == [("UserRow", "first"), ("AssistantRow", "One, two"),
                                      ("UserRow", "stop counting"), ("AssistantRow", "Stopped.")]
        step, = rows(app, StepRow)
        assert step.state not in ("ok", "error")


async def test_messages_given_back_go_into_the_prompt_ahead_of_the_draft_in_sending_order() -> None:
    app, orch = make([RUNNING], caps=STEERING, delay=30)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await _busy_with(pilot, app, "one", "two")
        await wait_until(pilot, lambda: len(orch.called("steer")) == 2)
        await pilot.press(*"draft")
        orch.push(SteerReturned("steer-2", "stopped"))
        await wait_until(pilot, lambda: app.prompt.text == "two\ndraft")
        orch.push(SteerReturned("steer-1", "stopped"))
        await wait_until(pilot, lambda: app.prompt.text == "one\ntwo\ndraft")
        assert rows(app, ErrorRow) == [] and not app.queued.has_class("on")
        assert [row.text for row in rows(app, UserRow)] == ["first"]


async def test_messages_given_back_with_no_turn_go_out_next_in_sending_order() -> None:
    app, orch = make([[TurnStarted("t1"), ASK, TurnEnded("t1")], [TurnStarted("t2"), TurnEnded("t2")],
                      [TurnStarted("t3"), TurnEnded("t3")]], caps=STEERING)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"first", "enter")
        await wait_until(pilot, lambda: app.approval.is_open)
        app.approval.close()  # put the prompt back to type while the turn waits
        app._restore_prompt()
        await pilot.press(*"one", "enter", *"two", "enter")
        await wait_until(pilot, lambda: len(orch.called("steer")) == 2)
        orch.push(SteerReturned("steer-2", "no_turn"), SteerReturned("steer-1", "no_turn"))
        await wait_until(pilot, lambda: app.queue == ["one", "two"])
        assert plain(app.queued) == "> one\n> two"
        await orch.answer("r1", "yes")
        await wait_until(pilot, lambda: len(orch.called("send")) == 3)
        assert [c.args[0] for c in orch.called("send")] == ["first", "one", "two"]
        await wait_until(pilot, lambda: not app.busy)
        assert [row.text for row in rows(app, UserRow)] == ["first", "one", "two"] and app.prompt.text == ""


async def test_a_message_that_failed_goes_back_to_the_prompt_with_one_error_line() -> None:
    app, orch = make([RUNNING], caps=STEERING, delay=30)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await _busy_with(pilot, app, "one", "two")
        await wait_until(pilot, lambda: len(orch.called("steer")) == 2)
        orch.push(SteerReturned("steer-1", "failed", "The turn failed before the agent took the message."),
                  SteerReturned("steer-2", "failed", "The turn failed before the agent took the message."),
                  act("notice", text="after both"))  # events are drawn in order: once it shows, both were
        await wait_until(pilot, lambda: any("after both" in plain(row) for row in rows(app, NoticeRow)))
        assert app.prompt.text == "one\ntwo"
        error, = rows(app, ErrorRow)
        assert "The turn failed before the agent took the message." in plain(error)
        assert not app.queued.has_class("on")


async def test_a_steer_the_route_refuses_puts_the_text_back_with_one_error_line() -> None:
    app, orch = make([RUNNING], caps=STEERING, delay=30)

    async def refuse(message_id: str, text: str, attachments=()) -> None:
        raise OrchestratorError("The session is still starting.")

    orch.steer = refuse  # type: ignore[method-assign]
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await _busy_with(pilot, app, "second")
        await wait_until(pilot, lambda: app.prompt.text == "second")
        error, = rows(app, ErrorRow)
        assert "The session is still starting." in plain(error)
        assert app.steering == {} and app.queue == [] and not app.queued.has_class("on")


async def test_messages_still_waiting_when_the_session_ends_go_back_to_the_prompt() -> None:
    app, orch = make([RUNNING], caps=STEERING, delay=30)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await _busy_with(pilot, app, "one")
        await wait_until(pilot, lambda: len(orch.called("steer")) == 1)
        orch.push(SessionEnded("exited", 0))
        await wait_until(pilot, lambda: app.ended)
        await wait_until(pilot, lambda: app.prompt.text == "one")
        assert rows(app, ErrorRow) == [] and not app.queued.has_class("on")


async def test_alt_enter_is_not_a_key_of_the_prompt() -> None:
    """It adds no line and sends nothing. Shift+Enter, Ctrl+J and backslash then Enter still add one."""
    app, orch = make([])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press("a", "alt+enter", "b")
        await pilot.pause()
        assert app.prompt.text == "ab" and orch.called("send") == []
        await pilot.press("shift+enter", "c", "ctrl+j", "d", "backslash", "enter", "e")
        await wait_until(pilot, lambda: app.prompt.text == "ab\nc\nd\ne")
        assert orch.called("send") == []

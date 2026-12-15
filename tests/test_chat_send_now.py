"""Ctrl+Enter: what waits goes to the agent now, in the turn that runs."""

from __future__ import annotations

import copy
import dataclasses
from pathlib import Path
from typing import Any

import pytest

from agent_bridge.chat.contract import SteerDelivered, SteerReturned, TurnEnded, TurnStarted
from agent_bridge.chat.transcript import UserRow
from test_chat_app import CAPS, SIZE, make, rows, screen_text, started, wait_until
from test_chat_claude import Session, _of, _ready, _steps

NOW = dataclasses.replace(CAPS, steer=False, send_now=True)


def _in(**msg: Any) -> dict[str, Any]:
    return {"dir": "in", "msg": msg}


def _out(**msg: Any) -> dict[str, Any]:
    return {"dir": "out", "msg": msg}


def _cut_short(taken: bool = True) -> list[dict[str, Any]]:
    """A turn cut short for a message, as Claude Code 2.1.347 sends it: the command goes on in the background, a
    `result`, then the turn that takes the message up."""
    steps = _steps("interrupt")
    start = next(n for n, s in enumerate(steps) if s["msg"].get("request", {}).get("subtype") == "interrupt")
    init = next(s for s in steps if s["msg"].get("subtype") == "init")
    result = copy.deepcopy(next(s for s in reversed(steps) if s["msg"].get("type") == "result"))
    ask = [_out(type="control_request", request_id="probe_2", request={"subtype": "background_tasks"}),
           _in(type="control_response", response={"subtype": "success", "request_id": "probe_2", "response": {}}),
           _out(type="user", message={"role": "user", "content": [{"type": "text", "text": "also this"}]})]
    return steps[:start] + ask + ([result, init, result] if taken else [])


async def test_claude_code_takes_a_message_into_the_turn_and_the_turn_stays_one(tmp_path: Path) -> None:
    s = Session(tmp_path, _cut_short())
    ready = await _ready(s)
    assert ready.capabilities.send_now
    await s.orch.send("wait for it")
    await s.until(lambda e: type(e).__name__ == "TaskUpdated")
    await s.orch.send_now("m1", "also this")
    got = await s.until(lambda e: isinstance(e, TurnEnded))
    assert _of(s.events, SteerDelivered) == [SteerDelivered("m1")] and not _of(s.events, SteerReturned)
    assert len(_of(s.events, TurnStarted)) == 1 and got[-1].status == "completed"
    assert s.requests("background_tasks") and s.written()[-1]["priority"] == "now"
    await s.close()


async def test_a_message_claude_code_never_took_up_comes_back_when_the_session_ends(tmp_path: Path) -> None:
    s = Session(tmp_path, _cut_short(taken=False))
    await _ready(s)
    await s.orch.send_now("m0", "early")
    await s.until(lambda e: isinstance(e, SteerReturned))
    assert _of(s.events, SteerReturned) == [SteerReturned("m0", "no_turn")]
    await s.orch.send("wait for it")
    await s.until(lambda e: type(e).__name__ == "TaskUpdated")
    await s.orch.send_now("m1", "also this")
    await s.close()
    kinds = [type(e).__name__ for e in s.events]
    assert _of(s.events, SteerReturned)[-1].message_id == "m1"
    assert kinds.index("TurnEnded") > max(n for n, k in enumerate(kinds) if k == "SteerReturned")


@pytest.mark.parametrize("keys", [("ctrl+enter",), ("ctrl+x", "ctrl+s")])
async def test_ctrl_enter_sends_what_waits_and_the_draft_in_order(keys: tuple[str, ...]) -> None:
    app, orch = make([[TurnStarted("t1")]], caps=NOW)
    taken: list[tuple[str, str]] = []

    async def send_now(message_id: str, text: str, attachments: Any = ()) -> None:
        taken.append((message_id, text))

    orch.send_now = send_now  # type: ignore[method-assign]
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"go", "enter")
        await wait_until(pilot, lambda: app.turn_id == "t1")
        await pilot.press(*"one", "enter")
        await wait_until(pilot, lambda: app.queue == ["one"])
        await pilot.press(*"two", *keys)
        await wait_until(pilot, lambda: len(taken) == 2)
        assert [text for _, text in taken] == ["one", "two"] and not app.queue and not app.prompt.text
        assert "going into this turn" in screen_text(app)
        orch.push(SteerDelivered(taken[0][0]))
        orch.push(SteerDelivered(taken[1][0]))
        await wait_until(pilot, lambda: [row.text for row in rows(app, UserRow)] == ["go", "one", "two"])


async def test_where_no_message_can_go_in_the_turn_is_stopped_and_it_goes_next() -> None:
    app, orch = make([[TurnStarted("t1")], [TurnStarted("t2"), TurnEnded("t2")]],
                     caps=dataclasses.replace(CAPS, steer=False))
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"go", "enter")
        await wait_until(pilot, lambda: app.turn_id == "t1")
        await pilot.press(*"now", "ctrl+enter")
        await wait_until(pilot, lambda: bool(orch.called("interrupt")))
        if app.turn_id:
            orch.push(TurnEnded("t1", "interrupted"))
        await wait_until(pilot, lambda: [call.args[0] for call in orch.called("send")] == ["go", "now"])


async def test_what_a_shell_command_gave_comes_back_with_a_message_the_agent_did_not_get() -> None:
    app, orch = make([[TurnStarted("t1")]], caps=NOW)
    sent: list[str] = []

    async def send_now(message_id: str, text: str, attachments: Any = ()) -> None:
        sent.append(text)

    orch.send_now = send_now  # type: ignore[method-assign]
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"go", "enter")
        await wait_until(pilot, lambda: app.turn_id == "t1")
        app._shell_notes.append("what it gave")
        await pilot.press(*"look", "ctrl+enter")
        await wait_until(pilot, lambda: bool(sent))
        assert sent[0].startswith("what it gave") and app._shell_notes == []
        orch.push(SteerReturned(next(iter(app.steering)), "stopped"))
        await wait_until(pilot, lambda: app.prompt.text == "look")
        assert app._shell_notes == ["what it gave"]

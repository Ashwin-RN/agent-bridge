"""The screen after a message the route refuses with no turn running (a Codex start still settling), and the reopen
line for a session whose only turn the agent never took. Every test drives the scripted stand-in; no agent CLI
starts."""

from __future__ import annotations

import dataclasses
from typing import Any

from test_chat_app import CAPS, SIZE, make, plain, rows, started, wait_until

from agent_bridge.chat.contract import Busy, NotNow, OrchestratorError, TurnEnded, TurnStarted
from agent_bridge.chat.transcript import ErrorRow, UserRow

SETTLING = "Codex has not settled the turn it did not start in time."


def _refusing_once(orch: Any, error: OrchestratorError) -> None:
    send = orch.send
    refused: list[str] = []

    async def first_refused(text: str, attachments: Any = ()) -> None:
        if not refused:
            refused.append(text)
            raise error
        await send(text, attachments)

    orch.send = first_refused


async def _refused_then_sent(error: OrchestratorError) -> None:
    app, orch = make([[TurnStarted("t1"), TurnEnded("t1")]])
    _refusing_once(orch, error)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await app.submit("hello")
        await wait_until(pilot, lambda: bool(rows(app, ErrorRow)))
        assert SETTLING in plain(rows(app, ErrorRow)[-1])
        assert app.prompt.text == "hello" and not app.busy and app.queue == []
        assert not rows(app, UserRow)
        app.prompt.set_text("")
        await app.submit("hello")  # the window takes messages again
        await wait_until(pilot, lambda: bool(orch.called("send")) and not app.busy and app.turns_started == 1)
        assert [row.text for row in rows(app, UserRow)] == ["hello"]


async def test_a_message_refused_with_no_turn_running_goes_back_to_the_prompt_with_one_line() -> None:
    await _refused_then_sent(NotNow(SETTLING))


async def test_a_busy_with_no_turn_running_is_not_queued_for_good() -> None:
    await _refused_then_sent(Busy(SETTLING))


async def test_no_reopen_line_for_a_new_session_whose_only_turn_the_agent_never_took() -> None:
    lost = [TurnStarted("t1"), TurnEnded("t1", "failed", "Not sent.", taken=False)]
    app, orch = make([lost], caps=dataclasses.replace(CAPS, resume=True))
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await app.submit("hello")
        await wait_until(pilot, lambda: app.turns_started == 1 and not app.busy)
        assert app.session_to_reopen() is None

"""Esc takes away what a command of abc's own shows, while nothing has come after it."""

from __future__ import annotations

import pytest

from agent_bridge.chat.contract import Busy, RateLimit, TurnStarted, UsageUpdated
from agent_bridge.chat.transcript import NoticeRow, UsageRow
from test_chat_app import SIZE, make, plain, rows, started, wait_until


@pytest.mark.parametrize(("command", "kind"), [
    ("/help", NoticeRow), ("/status", NoticeRow), ("/mcp", NoticeRow), ("/usage", UsageRow)])
async def test_esc_closes_the_panel(command: str, kind: type) -> None:
    app, orch = make()
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        before = app.transcript.row_count
        await pilot.press(*command, "enter")
        await wait_until(pilot, lambda: len(rows(app, kind)) == 1 and "Esc closes this" in plain(app.footer_left))
        await pilot.press("escape")
        await wait_until(pilot, lambda: not rows(app, kind))
        assert app.transcript.row_count == before and "Esc closes this" not in plain(app.footer_left)


async def test_a_panel_the_conversation_went_past_stays_and_esc_stops_the_turn() -> None:
    app, orch = make([[TurnStarted("t1")]])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"/status", "enter")
        await wait_until(pilot, lambda: bool(rows(app, NoticeRow)))
        await pilot.press(*"go", "enter")
        await wait_until(pilot, lambda: app.turn_id == "t1")
        await pilot.press("escape")
        await wait_until(pilot, lambda: bool(orch.called("interrupt")))
        assert len([row for row in rows(app, NoticeRow) if "Session" in plain(row)]) == 1


async def test_a_usage_panel_closed_before_its_answer_came_leaves_the_answer_to_the_one_opened_next() -> None:
    app, orch = make()
    calls: list[int] = []

    async def read_limits() -> None:
        calls.append(1)
        if len(calls) > 1:
            raise Busy("a read is on its way")  # the first one's answer is still to come

    orch.read_limits = read_limits  # type: ignore[method-assign]
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"/usage", "enter")
        await wait_until(pilot, lambda: len(calls) == 1 and len(rows(app, UsageRow)) == 1)
        await pilot.press("escape")
        await wait_until(pilot, lambda: not rows(app, UsageRow))
        await pilot.press(*"/usage", "enter")
        await wait_until(pilot, lambda: len(calls) == 2 and len(rows(app, UsageRow)) == 1)
        orch.push(UsageUpdated(limits=(RateLimit("5h", 12.0, None),), answers="read_limits"))
        await wait_until(pilot, lambda: "12%" in rows(app, UsageRow)[0].text)

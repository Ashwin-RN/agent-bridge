"""Finished reads, searches and commands under one line, and the line that closes a turn."""

from __future__ import annotations

from agent_bridge.chat import theme
from agent_bridge.chat.contract import Activity, TurnEnded, TurnStarted
from agent_bridge.chat.transcript import DimRow, FoldRow
from agent_bridge.stream_events import StreamEvent
from test_chat_app import SIZE, make, plain, rows, screen_text, started, wait_until


def _step(n: int, tool: str, status: str = "ok", **given: str) -> list[Activity]:
    return [Activity(StreamEvent("tool_call", tool=tool, input=given, item_id=f"i{n}")),
            Activity(StreamEvent("tool_result", tool=tool, output=f"output {n}", item_id=f"i{n}", status=status))]


def _say(text: str) -> Activity:
    return Activity(StreamEvent("message", text=text))


async def _shown(*events: object) -> tuple[object, str, str]:
    """The fold lines, and the screen folded and with Ctrl+O on."""
    app, _ = make([[TurnStarted("t1"), *events, TurnEnded("t1")]])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"go", "enter")
        await wait_until(pilot, lambda: app._turns_ended == 1)
        await pilot.pause()
        folded, lines = screen_text(app), [row.text for row in rows(app, FoldRow)]
        await pilot.press("ctrl+o")
        await pilot.pause()
        return lines, folded, screen_text(app)


async def test_steps_that_came_one_after_another_are_one_line_and_ctrl_o_shows_them() -> None:
    lines, folded, opened = await _shown(
        *_step(1, "Read", file_path="a.py"), *_step(2, "Read", file_path="b.py"), *_step(3, "Read", file_path="a.py"),
        *_step(4, "Bash", command="dir"), _say("Between."), *_step(5, "Grep", pattern="x"), _say("Done."))
    assert lines == ["Read 2 files, ran 1 shell command", "Searched for 1 pattern"]
    assert "output 1" not in folded and "Read 2 files" in folded and "Between." in folded
    assert "output 1" in opened and "output 4" in opened and "Read 2 files" not in opened


async def test_a_failed_step_and_an_edit_stay_in_sight() -> None:
    lines, folded, _ = await _shown(*_step(1, "Read", file_path="a.py"), *_step(2, "Bash", "error", command="dir"),
                                    *_step(3, "Read", file_path="b.py"), *_step(4, "Write", file_path="c.py"))
    assert lines == ["Read 1 file", "Read 1 file"]
    assert "output 2" in folded and "output 4" in folded and "output 1" not in folded


async def test_a_turn_closes_with_the_time_it_took_and_a_short_one_does_not() -> None:
    now = [0.0]
    app, orch = make([[TurnStarted("t1")], [TurnStarted("t2"), TurnEnded("t2")]], clock=lambda: now[0])
    app.wall_clock = lambda: 0.0
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"go", "enter")
        await wait_until(pilot, lambda: app.turn_id == "t1")
        now[0] = 65.0
        orch.push(TurnEnded("t1"))
        await wait_until(pilot, lambda: app._turns_ended == 1)
        [line] = [row.text for row in rows(app, DimRow) if "Worked" in row.text]
        assert "Worked for 1m 5s · done " in line and line[-2:] in ("AM", "PM")
        await pilot.press(*"go", "enter")
        await wait_until(pilot, lambda: app._turns_ended == 2)
        assert len([row for row in rows(app, DimRow) if "Worked" in row.text]) == 1


async def test_with_more_words_each_turn_takes_the_next_pair_and_closes_with_its_own(monkeypatch) -> None:
    monkeypatch.setattr(theme, "WORKING_WORDS", (("Baking", "Baked"), ("Stirring", "Stirred")))
    now = [0.0]
    app, orch = make([[TurnStarted("t1")], [TurnStarted("t2")]], clock=lambda: now[0])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        for number, (doing, done) in enumerate(theme.WORKING_WORDS, 1):
            await pilot.press(*"go", "enter")
            await wait_until(pilot, lambda: app.turn_id == f"t{number}" and f"{doing}… " in plain(app.working))
            now[0] += 5
            orch.push(TurnEnded(f"t{number}"))
            await wait_until(pilot, lambda: app._turns_ended == number)
            assert f"{done} for 5s" in rows(app, DimRow)[-1].text

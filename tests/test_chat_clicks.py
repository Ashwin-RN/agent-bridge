"""The mouse: a click on a row, an answer, a suggestion or a folded line does what its key does."""

from __future__ import annotations

import dataclasses
from pathlib import Path

from textual.widget import Widget

from agent_bridge.chat.contract import Activity, ApprovalOption, ApprovalRequested, ModelChoice, TurnEnded, TurnStarted
from agent_bridge.chat.transcript import FoldRow, StepRow
from agent_bridge.stream_events import StreamEvent
from test_chat_app import CAPS, SIZE, make, rows, screen_text, started, wait_until
from test_chat_prompt_keys import _app


async def _click(pilot, app, words: str, within: Widget, dx: int = 0) -> None:  # noqa: ANN001
    """One click on the first place in `within` where the screen shows `words`."""
    await wait_until(pilot, lambda: any(words in line for line in screen_text(app).splitlines()))
    for y, line in enumerate(screen_text(app).splitlines()):
        x = line.find(words)
        if x >= 0 and within.region.y <= y < within.region.bottom:
            await pilot.click(offset=(x + dx, y))
            return
    raise AssertionError(f"{words!r} is not in {within}")


async def test_a_click_on_an_answer_gives_it() -> None:
    options = (ApprovalOption("y", "Yes", "allow_once"), ApprovalOption("n", "No", "deny"))
    app, orch = make([[TurnStarted("t1"), ApprovalRequested("r1", "command", "Bash", options, "Bash", {"command": "ls"})]])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"go", "enter")
        await wait_until(pilot, lambda: app.approval.is_open)
        await _click(pilot, app, "2. No", app.approval.options_view, dx=3)
        await wait_until(pilot, lambda: bool(orch.called("answer")))
        assert orch.called("answer")[0].args[:2] == ("r1", "n")


async def test_a_click_on_a_suggestion_takes_it(tmp_path: Path) -> None:
    for name in ("calc.py", "calm.py"):
        (tmp_path / name).write_text("x", encoding="utf-8")
    app, _ = _app(tmp_path)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"see @cal")
        await _click(pilot, app, "calm.py", app.menu, dx=2)
        await wait_until(pilot, lambda: "calm.py" in app.prompt.text and not app.menu.is_open)


async def test_in_the_model_picker_one_click_selects_and_a_second_picks() -> None:
    models = (ModelChoice("big", "Big", efforts=("low", "high")), ModelChoice("small", "Small", efforts=("low", "high")))
    app, orch = make(caps=dataclasses.replace(CAPS, models=models, switch_model=True, switch_effort=True))
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        app.action_model_picker()
        await wait_until(pilot, lambda: app.choice.is_open)
        await _click(pilot, app, "Small", app.choice)
        await wait_until(pilot, lambda: app.choice.grid.model.id == "small")
        assert app.choice.is_open and not orch.called("set_model")
        await _click(pilot, app, "low  high", app.choice)
        await wait_until(pilot, lambda: app.choice.grid.level() == "low")
        await _click(pilot, app, "Small", app.choice)
        await wait_until(pilot, lambda: bool(orch.called("set_model")))
        assert orch.called("set_model")[0].args == ("small", "low")


async def test_a_click_opens_a_folded_line_and_closes_it_again() -> None:
    events = [event for n in range(2) for event in (
        Activity(StreamEvent("tool_call", tool="Read", input={"file_path": f"f{n}.py"}, item_id=f"r{n}")),
        Activity(StreamEvent("tool_result", tool="Read", output="x", item_id=f"r{n}", status="ok")))]
    app, _ = make([[TurnStarted("t1"), *events, TurnEnded("t1")]])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"go", "enter")
        await wait_until(pilot, lambda: "Read 2 files" in screen_text(app) and "f1.py" not in screen_text(app))
        await wait_until(pilot, lambda: not app.busy)
        await pilot.pause(0.2)  # the turn's last rows have their place
        await pilot.click(FoldRow)
        await wait_until(pilot, lambda: "f1.py" in screen_text(app) and "click to fold" in screen_text(app))
        await pilot.click(FoldRow)
        await wait_until(pilot, lambda: "f1.py" not in screen_text(app))


async def test_a_click_shows_all_of_one_step_only() -> None:
    long = "\n".join(f"line {n}" for n in range(30))
    events = [event for n in "ab" for event in (
        Activity(StreamEvent("tool_call", tool="Fetch", input={"url": n}, item_id=n)),
        Activity(StreamEvent("tool_result", tool="Fetch", output=long, item_id=n, status="ok")))]
    app, _ = make([[TurnStarted("t1"), *events, TurnEnded("t1")]])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"go", "enter")
        await wait_until(pilot, lambda: len(rows(app, StepRow)) == 2 and not app.busy)
        await pilot.pause(0.2)  # the turn's last rows have their place
        second = rows(app, StepRow)[1]
        await pilot.click(second.head)
        await wait_until(pilot, lambda: second.expanded)
        assert not rows(app, StepRow)[0].expanded

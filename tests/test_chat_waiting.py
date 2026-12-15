"""What was typed is kept and goes where it should: the file picker, the search, the picker's one switch, a fresh start."""

from __future__ import annotations

from pathlib import Path

from agent_bridge.chat.contract import Activity, TurnEnded, TurnStarted
from agent_bridge.chat.transcript import FoldRow, TranscriptBlock
from agent_bridge.stream_events import StreamEvent
from test_chat_app import SIZE, make, rows, screen_text, started, wait_until
from test_chat_prompt_keys import _app


async def test_enter_sends_when_the_cursor_has_left_the_file_name(tmp_path: Path) -> None:
    (tmp_path / "calc.py").write_text("x", encoding="utf-8")
    app, orch = _app(tmp_path, turns=1)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"see @cal")
        await wait_until(pilot, lambda: app.menu.is_open and app.menu.current is not None)
        app.prompt.move_cursor((0, 0))
        await pilot.press("enter")
        await wait_until(pilot, lambda: bool(orch.called("send")))
        assert orch.called("send")[0].args[0] == "see @cal"


async def test_a_question_that_takes_the_box_ends_the_search_and_the_draft_is_back(tmp_path: Path) -> None:
    app, _ = _app(tmp_path)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"draft", "ctrl+r", "x")
        assert app._search == "draft"
        app.action_model_picker()
        await wait_until(pilot, lambda: app.choice.is_open)
        await pilot.press("escape")
        await wait_until(pilot, lambda: not app.choice.is_open)
        assert app._search is None and app.prompt.text == "draft"


async def test_a_model_and_its_effort_go_in_one_call(tmp_path: Path) -> None:
    app, orch = _app(tmp_path)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await app._set_model("small", "low")
        await wait_until(pilot, lambda: bool(orch.called("set_model")))
        assert orch.called("set_model")[0].args == ("small", "low") and not orch.called("set_effort")


async def test_steps_folded_in_a_settled_block_leave_no_gap() -> None:
    events = [event for n in range(6) for event in (
        Activity(StreamEvent("tool_call", tool="Read", input={"file_path": f"f{n}.py"}, item_id=f"r{n}")),
        Activity(StreamEvent("tool_result", tool="Read", output="x", item_id=f"r{n}", status="ok")))]
    app, orch = make([[TurnStarted("t1"), *events]])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"go", "enter")
        await wait_until(pilot, lambda: "f5.py" in screen_text(app))
        block = app.transcript.blocks[0]
        assert isinstance(block, TranscriptBlock) and block.freeze()
        tall = block.frozen_height
        orch.push(Activity(StreamEvent("message", text="Read them.", item_id="m")))
        orch.push(TurnEnded("t1"))
        await wait_until(pilot, lambda: bool(rows(app, FoldRow)) and not block.frozen and block.region.height < tall)
        await wait_until(pilot, lambda: not app.busy and app.transcript.row_count == len(app.transcript.rows()))

"""The prompt's extra keys: ! runs a command here, @ names a file, ? shows the shortcuts, Ctrl+R searches the earlier
messages and Esc twice clears the box."""

from __future__ import annotations

import sys
from pathlib import Path

from agent_bridge.chat import prompt_keys
from agent_bridge.chat.app import ChatApp
from agent_bridge.chat.contract import SessionOptions, TurnEnded, TurnStarted
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.chat.transcript import StepRow, UserRow
from test_chat_app import CAPS, SIZE, ready, rows, screen_text, started, wait_until


def _app(folder: Path, turns: int = 0) -> tuple[ChatApp, ScriptedOrchestrator]:
    import dataclasses

    orch = ScriptedOrchestrator(dataclasses.replace(ready(CAPS), cwd=str(folder)),
                                [[TurnStarted(f"t{n}"), TurnEnded(f"t{n}")] for n in range(turns)])
    return ChatApp(orch, SessionOptions(cwd=str(folder)), tick=0.02), orch


async def test_a_shell_command_runs_in_the_folder_and_the_next_message_takes_its_result(tmp_path: Path) -> None:
    (tmp_path / "seen.txt").write_text("x", encoding="utf-8")
    app, orch = _app(tmp_path, turns=2)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        command = f'& "{sys.executable}" -c "import os; print(os.listdir())"' if sys.platform == "win32" else "ls"
        app.prompt.set_text(f"!{command}")
        await wait_until(pilot, lambda: "runs here at once" in screen_text(app))
        await pilot.press("enter")
        await wait_until(pilot, lambda: bool(rows(app, StepRow)) and rows(app, StepRow)[0].state == "ok", 30)
        assert "seen.txt" in screen_text(app) and not orch.called("send")
        for text in ("what is it", "and now"):
            await app.submit(text)
            await wait_until(pilot, lambda: not app.busy)
        first, second = [call.args[0] for call in orch.called("send")]
        assert "seen.txt" in first and "(exit code 0)" in first and first.endswith("\n\nwhat is it")
        assert second == "and now" and [row.text for row in rows(app, UserRow)] == ["what is it", "and now"]


async def test_esc_stops_a_shell_command(tmp_path: Path) -> None:
    app, orch = _app(tmp_path)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        app.prompt.set_text(f'!& "{sys.executable}" -c "import time; time.sleep(60)"' if sys.platform == "win32"
                            else "!sleep 60")
        await pilot.press("enter")
        await wait_until(pilot, lambda: bool(rows(app, StepRow)))
        await pilot.press("escape")
        await wait_until(pilot, lambda: rows(app, StepRow)[0].state == "closed", 20)
        assert app._shell_notes == []


async def test_an_at_sign_lists_the_folders_files_and_enter_puts_one_in_the_message(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    for name in ("src/calc.py", "notes.md", "a calc.txt"):
        (tmp_path / name).write_text("x", encoding="utf-8")
    app, orch = _app(tmp_path)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"see @calc")
        await wait_until(pilot, lambda: [i.name for i in app.menu.items] == ["src/calc.py", "a calc.txt"])
        await pilot.press("enter")
        assert app.prompt.text == "see @src/calc.py " and not app.menu.is_open
        await pilot.press(*"and @notes", "tab")
        assert app.prompt.text == "see @src/calc.py and @notes.md " and not orch.called("send")


def test_the_files_are_ranked_by_name_and_one_with_a_space_is_quoted() -> None:
    files = ["docs/app/readme.md", "src/my_app.py", "app.py"]
    assert prompt_keys.matching(files, "app") == ["app.py", "src/my_app.py", "docs/app/readme.md"]
    assert prompt_keys.as_typed("a b.txt") == '@"a b.txt" '


async def test_a_question_mark_in_an_empty_box_shows_the_shortcuts_and_typing_or_esc_puts_them_away(
        tmp_path: Path) -> None:
    app, _ = _app(tmp_path)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press("?")
        await wait_until(pilot, lambda: "name a file" in screen_text(app))
        assert app.prompt.text == ""
        await pilot.press(*"why?")
        await wait_until(pilot, lambda: "name a file" not in screen_text(app))
        assert app.prompt.text == "why?"
        app.prompt.set_text("")
        await pilot.press("?", "escape")
        await wait_until(pilot, lambda: "name a file" not in screen_text(app))


async def test_ctrl_r_finds_an_earlier_message_and_esc_gives_back_what_was_typed(tmp_path: Path) -> None:
    app, orch = _app(tmp_path)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        for text in ("fix the parser", "write docs", "test the parser"):
            app.history.add(text)
        await pilot.press(*"draft", "ctrl+r", *"parser")
        assert [item.name for item in app.menu.items] == ["test the parser", "fix the parser"]
        await pilot.press("escape")
        assert app.prompt.text == "draft"
        await pilot.press("ctrl+r", *"parser", "ctrl+r", "enter")
        assert app.prompt.text == "fix the parser" and not app.menu.is_open and not orch.called("send")


async def test_esc_twice_clears_the_box_and_up_brings_it_back(tmp_path: Path) -> None:
    now = [100.0]
    app, _ = _app(tmp_path)
    app.clock = lambda: now[0]
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"half", "escape")
        assert app.prompt.text == "half"
        now[0] += 60
        await pilot.press("escape")
        assert app.prompt.text == "half"  # too long after: the first of two again
        await pilot.press("escape")
        assert app.prompt.text == ""
        await pilot.press("up")
        assert app.prompt.text == "half"


async def test_with_vim_mode_on_esc_never_clears_the_box(tmp_path: Path) -> None:
    app, _ = _app(tmp_path)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        app.prompt.set_vim(True)
        await pilot.press(*"half", "escape", "escape", "escape", "escape")
        assert app.prompt.text == "half"

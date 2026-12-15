"""Vim mode in the prompt box: the key engine of `vim.py` wired into the screen, driven headless with Textual's pilot
against `ScriptedOrchestrator`. No test sleeps for a fixed time: each waits on a condition.
"""

from __future__ import annotations

import dataclasses
import json
import statistics
import threading
import time
from pathlib import Path

import pytest
from test_chat_app import CAPS, SIZE, plain, ready, rows, screen_text, started, wait_until
from test_chat_subagent import bridge_task, job_log, on_row, opened, said
from textual import events

from agent_bridge.chat import clipboard, theme, vim
from agent_bridge.chat import settings as settings_module
from agent_bridge.chat.app import CONFIG, CONFIG_ROW, REMOVED_VIM, TASK_HINT, ChatApp
from agent_bridge.chat.bottom import PromptArea, location_offset, offset_location
from agent_bridge.chat.contract import (ApprovalOption, ApprovalRequested, Busy, ImageAttachment, SessionOptions,
                                        TurnEnded, TurnStarted)
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.chat.settings import load_settings
from agent_bridge.chat.transcript import ErrorRow, NoticeRow

NAMES = ("codex", "scripted")  # the window's agent ("scripted") is one of abc's agents: six /config rows
RUNNING = [TurnStarted("t1"), TurnEnded("t1")]  # with delay=30 the turn runs until the test ends
VIM_ROW_NUMBER = 5


@pytest.fixture(autouse=True)
def _state_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    state = tmp_path / "state"
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(state))
    return state


@pytest.fixture(autouse=True)
def _no_real_clipboard(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test may read the real clipboard: it is the owner's. A test that pastes gives the window its own reader."""

    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("a test reached the real clipboard")

    monkeypatch.setattr(clipboard, "read_image", refuse)
    monkeypatch.setattr(clipboard, "Win32Clipboard", refuse)


def _path(tmp_path: Path, content: object | None = None) -> Path:
    path = tmp_path / "config" / "config.json"
    if content is not None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(content), encoding="utf-8")
    return path


def _app(tmp_path: Path, *, vim: bool | None = True, turns=None, delay: float = 0.0, caps=CAPS,
         settings: bool = True) -> tuple[ChatApp, ScriptedOrchestrator]:
    orch = ScriptedOrchestrator(ready(caps), turns or [], delay=delay)
    saved = load_settings(_path(tmp_path, {} if vim is None else {"vim": vim})) if settings else None
    app = ChatApp(orch, SessionOptions(cwd="/work"), tick=0.02, settings=saved, agent_names=NAMES)
    return app, orch


def _notices(app: ChatApp) -> list[str]:
    return [plain(row) for row in rows(app, NoticeRow)]


def _cursor(app: ChatApp) -> int:
    return app.prompt.vim_buffer().cursor


async def _busy(pilot, app: ChatApp, orch: ScriptedOrchestrator) -> None:
    await pilot.press(*"go", "enter")
    await wait_until(pilot, lambda: app.busy and len(orch.called("send")) == 1)


# --- off by default, and the /config row --------------------------------------------------------------------


async def test_vim_mode_is_off_by_default_and_the_box_types_and_esc_stops_the_turn_as_before(tmp_path: Path) -> None:
    app, orch = _app(tmp_path, settings=False, turns=[RUNNING], delay=30)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        assert not app.prompt.vim_on and app.prompt.vim_label is None
        await _busy(pilot, app, orch)
        await pilot.press(*"hjkl")
        assert app.prompt.text == "hjkl"  # typed, not moved
        assert plain(app.footer_left) == f"{theme.PLAN_ICON} manual mode on · ? for shortcuts"
        await pilot.press("escape")
        await wait_until(pilot, lambda: len(orch.called("interrupt")) == 1)
        assert app.prompt.text == "hjkl"


async def test_the_config_row_saves_vim_mode_and_turns_it_on_and_off_at_once(tmp_path: Path) -> None:
    app, _ = _app(tmp_path, vim=None)
    path = _path(tmp_path)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        assert not app.prompt.vim_on
        await pilot.press(*"/config", "enter")
        await wait_until(pilot, lambda: app.choice.is_open and app.choice.purpose == CONFIG)
        assert app.choice.items[-4].label == "Vim mode: off"  # nothing saved is off
        for pick, on, line in (("2", True, "Saved: vim mode is on. It is on now."),
                               ("3", False, "Saved: vim mode is off. It is off now."),
                               ("2", True, "Saved: vim mode is on. It is on now."),
                               ("1", False, REMOVED_VIM)):
            before = len(_notices(app))
            await pilot.press(str(VIM_ROW_NUMBER))
            await wait_until(pilot, lambda: app.choice.purpose == CONFIG_ROW + "vim")
            assert [item.label for item in app.choice.items] == ["No saved default", "On", "Off"]
            await pilot.press(pick)
            await wait_until(pilot, lambda before=before: len(_notices(app)) > before)
            assert line in _notices(app)[-1]
            assert app.prompt.vim_on is on  # at once, in this window
            assert app.choice.items[-4].label == f"Vim mode: {'on' if on else 'off'}"
            saved = json.loads(path.read_text(encoding="utf-8"))
            assert saved.get("vim") == (None if pick == "1" else on)


async def test_the_box_starts_with_the_saved_setting(tmp_path: Path) -> None:
    app, _ = _app(tmp_path, vim=True)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        assert app.prompt.vim_on and app.prompt.vim_label == "-- INSERT --"
    off, _ = _app(tmp_path, vim=False)
    async with off.run_test(size=SIZE) as pilot:
        await started(pilot, off)
        assert not off.prompt.vim_on


# --- keys ---------------------------------------------------------------------------------------------------


async def test_insert_then_esc_to_normal_then_i_types_again(tmp_path: Path) -> None:
    app, _ = _app(tmp_path)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"abc")
        assert app.prompt.text == "abc"
        await pilot.press("escape")
        assert app.prompt.vim_state.mode == "normal" and _cursor(app) == 2  # one left, on the last character
        await pilot.press("h")
        assert app.prompt.text == "abc" and _cursor(app) == 1
        await pilot.press("i", "X")
        assert app.prompt.text == "aXbc" and app.prompt.vim_label == "-- INSERT --"


async def test_normal_mode_edits_on_several_lines_land_in_the_box(tmp_path: Path) -> None:
    app, _ = _app(tmp_path)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"alpha beta", "ctrl+j", *"gamma delta", "ctrl+j", *"epsilon", "escape")
        steps = [(("g", "g", "d", "d"), "gamma delta\nepsilon", 0),
                 (("c", "w", "G", "O", "escape"), "GO delta\nepsilon", 1),
                 (("x",), "G delta\nepsilon", 1),
                 (("p",), "G Odelta\nepsilon", 2),
                 (("u",), "G delta\nepsilon", 1),
                 ((".",), "G Odelta\nepsilon", 2)]
        for keys, text, cursor in steps:
            await pilot.press(*keys)
            assert (app.prompt.text, _cursor(app)) == (text, cursor), keys


async def test_backspace_and_arrows_move_once_in_normal_mode_and_delete_nothing(tmp_path: Path) -> None:
    app, _ = _app(tmp_path)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"abcd", "escape")
        assert _cursor(app) == 3
        await pilot.press("backspace")
        assert app.prompt.text == "abcd" and _cursor(app) == 2
        app.post_message(events.Key("backspace", "\x7f"))  # as some terminals send it
        await wait_until(pilot, lambda: _cursor(app) == 1)
        assert app.prompt.text == "abcd"
        await pilot.press("right")
        assert _cursor(app) == 2
        await pilot.press("delete")  # x
        assert app.prompt.text == "abd" and _cursor(app) == 2


def test_offsets_and_locations_agree_both_ways() -> None:
    for text in ("", "a", "a\n", "\n\n", "日本x\nab\tcd", "x\n\ny"):
        lines = text.split("\n")
        for offset in range(len(text) + 1):
            location = offset_location(text, offset)
            assert location_offset(lines, location) == offset, (text, offset)
    assert offset_location("日本x\nab\tcd", 8) == (1, 4)  # a tab and a wide character are one column each
    assert offset_location("a\n", 2) == (1, 0)


async def test_the_cursor_is_where_the_engine_says_on_a_second_line_and_after_a_wide_character(tmp_path: Path) -> None:
    app, _ = _app(tmp_path)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        prompt = app.prompt
        prompt.set_text("日本x\nab\tcd")
        await pilot.press("escape")
        assert prompt.cursor_location == (1, 4) and _cursor(app) == 8  # on the "d"
        for keys, location in ((("0",), (1, 0)), (("k",), (0, 0)), (("l",), (0, 1)), (("l",), (0, 2))):
            await pilot.press(*keys)
            assert prompt.cursor_location == location, keys
        await pilot.press("x")
        assert prompt.text == "日本\nab\tcd" and prompt.cursor_location == (0, 1)
        assert prompt.cursor_screen_offset.x - prompt.content_region.x == 2  # drawn on the wide "本"
        await pilot.press("j")
        assert prompt.cursor_location == (1, 2) and _cursor(app) == 5  # on the tab, under "本"
        await pilot.press("$")
        assert prompt.cursor_location == (1, 4) and _cursor(app) == 7


def _selected(app: ChatApp, y: int = 0) -> list[bool]:
    """For each cell of a drawn line of the box: whether it is drawn as selected (in this app's terminal colours the
    box draws a selection reversed)."""
    selection = app.prompt.get_component_rich_style("text-area--selection")
    assert selection.reverse
    cells: list[bool] = []
    for segment in app.prompt.render_line(y):
        cells += [bool(segment.style and segment.style.reverse)] * len(segment.text)
    return cells


async def test_a_visual_selection_is_shown_and_d_deletes_it(tmp_path: Path) -> None:
    app, _ = _app(tmp_path)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        prompt = app.prompt
        await pilot.press(*"one two three", "escape", "0", "w", "v", "e")
        assert prompt.vim_state.selection == (4, 7)
        assert prompt.cursor_location == (0, 6)  # the cursor is drawn on the "o", inside the selection
        cells = _selected(app)
        assert cells[4] and cells[5] and not cells[3] and not cells[7]  # "t", "w" painted, the spaces not
        await pilot.press("escape")
        cells = _selected(app)
        assert not cells[4] and not cells[5]  # the paint goes with the selection; the cursor stays on the "o"
        assert prompt.cursor_location == (0, 6)
        await pilot.press("V")
        assert prompt.vim_state.selection == (0, 13) and prompt.cursor_location == (0, 6)  # inside the line
        cells = _selected(app)
        assert cells[0] and cells[12]
        await pilot.press("escape", "b", "v", "e", "d")
        assert prompt.text == "one  three" and prompt.vim_state.mode == "normal"
        cells = _selected(app)
        assert not any(cells[:4]) and not any(cells[5:10])


async def test_a_selection_over_several_lines_paints_each_line_and_an_empty_one(tmp_path: Path) -> None:
    app, _ = _app(tmp_path)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        prompt = app.prompt
        prompt.set_text("ab\n\ncd")
        await pilot.press("escape", "g", "g", "l", "v", "j", "j")
        assert prompt.vim_state.selection == (1, 6) and prompt.cursor_location == (2, 1)
        assert _selected(app, 0)[1]  # the "b", to the end of its line
        assert prompt.get_line(1).plain == "▌"  # the empty line inside the selection has its mark
        assert _selected(app, 2)[0]  # the "c" on the cursor's line
        await pilot.press("escape")
        assert prompt.get_line(1).plain == ""


async def test_esc_order_menu_first_then_vim_then_the_turn(tmp_path: Path) -> None:
    app, orch = _app(tmp_path, turns=[RUNNING], delay=30)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await _busy(pilot, app, orch)
        await pilot.press("slash")
        await wait_until(pilot, lambda: app.menu.is_open)
        await pilot.press("escape")
        await wait_until(pilot, lambda: not app.menu.is_open)
        assert app.prompt.vim_label == "-- INSERT --"  # the menu took Esc; the mode did not change
        await pilot.press("escape")
        assert app.prompt.vim_label == "-- NORMAL --"
        await pilot.press("d")
        assert app.prompt.vim_label == "-- NORMAL -- d"
        await pilot.press("escape")
        assert app.prompt.vim_label == "-- NORMAL --"  # the pending operator was cancelled
        await pilot.pause()
        assert orch.called("interrupt") == [] and app.busy
        await pilot.press("escape")  # normal mode, nothing pending: stops the turn as before
        await wait_until(pilot, lambda: len(orch.called("interrupt")) == 1)


async def test_enter_sends_from_normal_mode_and_the_box_is_empty_in_insert_mode(tmp_path: Path) -> None:
    app, orch = _app(tmp_path, turns=[[TurnStarted("t1"), TurnEnded("t1")]])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"hello", "escape", "0", "d")
        await pilot.press("enter")
        await wait_until(pilot, lambda: len(orch.called("send")) == 1)
        assert orch.called("send")[0].args[0] == "hello"
        assert app.prompt.text == "" and app.prompt.vim_label == "-- INSERT --"


async def test_enter_on_the_character_after_a_backslash_in_normal_mode_sends(tmp_path: Path) -> None:
    app, orch = _app(tmp_path, turns=[[TurnStarted("t1"), TurnEnded("t1")]])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press("a", "backslash", "b", "escape")
        assert _cursor(app) == 2  # on the "b", after the backslash
        await pilot.press("enter")
        await wait_until(pilot, lambda: len(orch.called("send")) == 1)
        assert orch.called("send")[0].args[0] == "a\\b"


async def test_k_and_j_on_the_edge_lines_walk_the_history_in_normal_mode(tmp_path: Path) -> None:
    app, orch = _app(tmp_path, turns=[[TurnStarted("t1"), TurnEnded("t1")], [TurnStarted("t2"), TurnEnded("t2")]])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        for count, text in enumerate(("first", "second"), 1):
            await pilot.press(*text, "enter")
            await wait_until(pilot, lambda count=count: len(orch.called("send")) == count and not app.busy)
        await pilot.press(*"draft", "escape")
        await pilot.press("k")
        assert app.prompt.text == "second" and app.prompt.vim_label == "-- NORMAL --"
        assert _cursor(app) == 5  # on the last character
        await pilot.press("k")
        assert app.prompt.text == "first" and app.prompt.vim_label == "-- NORMAL --"
        await pilot.press("j")
        assert app.prompt.text == "second"
        await pilot.press("j")
        assert app.prompt.text == "draft" and app.prompt.vim_label == "-- NORMAL --"


async def test_a_key_vim_refuses_rings_the_bell(tmp_path: Path) -> None:
    app, _ = _app(tmp_path)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        bells: list[int] = []
        app.bell = lambda: bells.append(1)  # type: ignore[method-assign]
        await pilot.press(*"ab", "escape", "l")
        assert bells == [1] and app.prompt.text == "ab"


async def test_the_bottom_line_shows_the_vim_mode_and_a_half_typed_command(tmp_path: Path) -> None:
    app, orch = _app(tmp_path)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        right = plain(app.footer_right)
        assert plain(app.footer_left) == f"{theme.PLAN_ICON} manual mode on · -- INSERT --"
        await pilot.press(*"one two", "escape")
        assert plain(app.footer_left) == f"{theme.PLAN_ICON} manual mode on · -- NORMAL --"
        await pilot.press("2", "d")
        assert plain(app.footer_left) == f"{theme.PLAN_ICON} manual mode on · -- NORMAL -- 2d"
        await pilot.press("escape", "v")
        assert plain(app.footer_left) == f"{theme.PLAN_ICON} manual mode on · -- VISUAL --"
        await pilot.press("escape", "V")
        assert plain(app.footer_left) == f"{theme.PLAN_ICON} manual mode on · -- VISUAL LINE --"
        assert plain(app.footer_right) == right  # the model, effort and context stay
        await pilot.press("escape", "shift+tab")  # another permission mode: its hint stays, before the vim line
        await wait_until(pilot, lambda: app.mode == "accept_edits")
        assert plain(app.footer_left) == "⏵⏵ accept edits on (shift+tab to cycle) · -- NORMAL --"
        assert len(orch.called("set_mode")) == 1


async def test_slash_and_question_mark_in_normal_mode_open_nothing(tmp_path: Path) -> None:
    app, _ = _app(tmp_path)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        app.history.add("/model")
        await pilot.press("escape", "slash")  # an empty box in normal mode, where a typed "/" opens the menu
        await pilot.pause()
        assert app.prompt.text == "" and not app.menu.is_open
        # abc opens nothing on "?" itself (the footer's "? for shortcuts" points at /help): what can go wrong is
        # that it is typed, which an empty box shows.
        await pilot.press("question_mark")
        await pilot.pause()
        assert app.prompt.text == "" and not app.menu.is_open and app.prompt.vim_label == "-- NORMAL --"
        await pilot.press("i")
        await pilot.press(*"a/mo", "escape", "0")
        await pilot.press("slash", "question_mark")
        assert app.prompt.text == "a/mo" and not app.menu.is_open
        await pilot.press("x")  # now the box starts with "/"
        await pilot.pause()
        assert app.prompt.text == "/mo" and not app.menu.is_open
        await pilot.press("k")  # the history brings back a command
        await pilot.pause()
        assert app.prompt.text == "/model" and not app.menu.is_open
        await pilot.press("a", "x", "backspace")  # typing in insert mode opens it as before
        await wait_until(pilot, lambda: app.menu.is_open)


async def test_the_apps_own_keys_still_work_in_normal_mode(tmp_path: Path) -> None:
    """The app's priority keys work in normal mode. Every key the app or its screen binds without priority is one
    vim takes in normal mode (Tab) or one the box binds itself (Super+C), so there is none of those to press here.
    What is pinned instead is that a key the engine refuses, and the box does not act on, is not stopped: it goes
    on up to the app, which looks for a binding of it."""
    app, _ = _app(tmp_path)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        seen: list[tuple[str, bool]] = []
        check = app._check_bindings

        async def looked_up(key: str, priority: bool = False) -> bool:
            seen.append((key, priority))
            return await check(key, priority)

        app._check_bindings = looked_up  # type: ignore[method-assign]
        await pilot.press(*"ab", "escape")
        await pilot.press("ctrl+b")
        await pilot.pause()
        assert ("ctrl+b", False) in seen and app.prompt.text == "ab"
        await pilot.press("shift+tab")
        await wait_until(pilot, lambda: app.mode == "accept_edits")
        await pilot.press("ctrl+o")
        assert app.expanded
        await pilot.press("ctrl+c")
        assert "Ctrl+C again" in plain(app.footer_left)
        await pilot.press("alt+p")
        await wait_until(pilot, lambda: app.choice.is_open and app.choice.purpose == "model")
        assert app.prompt.text == "ab" and app.prompt.vim_state.mode == "normal"


async def test_a_paste_in_normal_mode_goes_in_at_the_cursor_and_leaves_insert_mode_on(tmp_path: Path) -> None:
    app, _ = _app(tmp_path)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"abc", "escape", "0", "l")
        app.post_message(events.Paste("XY"))
        await wait_until(pilot, lambda: "XY" in app.prompt.text)
        await pilot.pause()
        assert app.prompt.text == "aXYbc"  # once, before the character the cursor was on
        assert app.prompt.vim_label == "-- INSERT --"
        await pilot.press("z")
        assert app.prompt.text == "aXYzbc"


async def test_the_image_key_in_normal_mode_puts_the_mark_in_at_the_cursor_and_leaves_insert_mode_on(
        tmp_path: Path) -> None:
    """Alt+V is no edit of the box's own: out of insert mode it is not refused, and the mark goes in as a paste
    does."""
    app, _ = _app(tmp_path, caps=dataclasses.replace(CAPS, images=True))
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        app.clipboard_reader = lambda: ImageAttachment(data=b"picture", media_type="image/png")
        bells = _bells(app)
        await pilot.press(*"abc", "escape", "0", "l")
        await pilot.press("alt+v")
        await wait_until(pilot, lambda: "[Image #1]" in app.prompt.text)
        assert app.prompt.text == "a[Image #1] bc" and bells == [] and len(app.image_store) == 1
        assert app.prompt.vim_label == "-- INSERT --"
        await pilot.press("z")  # typed where the mark left the cursor: after the space it adds before a word
        assert app.prompt.text == "a[Image #1] zbc"


async def test_a_pasted_image_path_is_attached_with_vim_mode_on_and_not_put_in_as_text(tmp_path: Path) -> None:
    app, _ = _app(tmp_path, caps=dataclasses.replace(CAPS, images=True))
    shot = tmp_path / "shot.png"
    shot.write_bytes(b"\x89PNG\r\n\x1a\n" + b"picture")
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"abc", "escape", "0", "l")
        app.post_message(events.Paste(str(shot)))
        await wait_until(pilot, lambda: "[Image #1]" in app.prompt.text)
        await pilot.pause()
        assert app.prompt.text == "a[Image #1] bc" and len(app.image_store) == 1  # the path itself is nowhere
        assert app.prompt.vim_label == "-- INSERT --"


async def test_backspace_after_a_mark_in_insert_mode_takes_the_whole_mark_out(tmp_path: Path) -> None:
    app, _ = _app(tmp_path, caps=dataclasses.replace(CAPS, images=True))
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        app.clipboard_reader = lambda: ImageAttachment(data=b"picture", media_type="image/png")
        await pilot.press("a", "alt+v")
        await wait_until(pilot, lambda: app.prompt.text == "a[Image #1]")
        await pilot.press("backspace")
        assert app.prompt.text == "a" and app.prompt.vim_label == "-- INSERT --"


async def test_ctrl_v_pasting_the_text_copied_in_abc_starts_the_vim_keys_afresh_as_any_paste(tmp_path: Path) -> None:
    """`u` after it took the paste and the typing before it back with what was typed after: the box was left empty."""
    app, _ = _app(tmp_path, caps=dataclasses.replace(CAPS, images=True))
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        app.clipboard_reader = lambda: None  # no image there
        app.copy_to_clipboard("XY")
        await pilot.press(*"abc", "ctrl+v")
        await wait_until(pilot, lambda: app.prompt.text == "abcXY")
        await pilot.press("d", "escape", "u")
        assert app.prompt.text == "abcXY" and app.prompt.vim_label == "-- NORMAL --"


async def test_the_text_copied_in_abc_that_lands_after_esc_leaves_insert_mode_on(tmp_path: Path) -> None:
    app, _ = _app(tmp_path, caps=dataclasses.replace(CAPS, images=True))
    gate = threading.Event()

    def slow() -> None:
        gate.wait(10)

    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        app.clipboard_reader = slow
        app.copy_to_clipboard("XY")
        await pilot.press(*"abcde", "ctrl+v", "escape", "0", "v", "l", "l")
        assert app.prompt.vim_label == "-- VISUAL --" and app.prompt._vim_span is not None
        gate.set()
        await wait_until(pilot, lambda: "XY" in app.prompt.text)
        assert app.prompt.text == "abXYcde" and app.prompt.vim_label == "-- INSERT --"
        assert app.prompt._vim_span is None  # the selection's paint went with the mode
        await pilot.press("z")
        assert app.prompt.text == "abXYzcde"


async def test_a_repeat_after_backspace_took_a_mark_out_erases_nothing_elsewhere(tmp_path: Path) -> None:
    """The engine noted the one key as ten characters erased, and `.` erased as many on another line."""
    app, _ = _app(tmp_path, caps=dataclasses.replace(CAPS, images=True))
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        app.clipboard_reader = lambda: ImageAttachment(data=b"picture", media_type="image/png")
        await pilot.press(*"keep", "space", "shift+enter", *"see", "space", "alt+v")
        await wait_until(pilot, lambda: app.prompt.text == "keep \nsee [Image #1]")
        await pilot.press("backspace")
        assert app.prompt.text == "keep \nsee "
        await pilot.press("escape", "g", "g", "$", ".")
        assert app.prompt.text == "keep \nsee "
        await pilot.press("j", "u")  # the whole insertion since the paste is one step: the mark is back, its image held
        assert app.prompt.text == "keep \nsee [Image #1]" and len(app.image_store) == 1


async def test_delete_before_a_mark_in_insert_mode_takes_the_whole_mark_out_and_is_not_repeated(tmp_path: Path) -> None:
    app, _ = _app(tmp_path, caps=dataclasses.replace(CAPS, images=True))
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        app.clipboard_reader = lambda: ImageAttachment(data=b"picture", media_type="image/png")
        await pilot.press(*"abcdefghijklmnop", "shift+enter", "alt+v")
        await wait_until(pilot, lambda: "[Image #1]" in app.prompt.text)
        await pilot.press("home", "delete")
        assert app.prompt.text == "abcdefghijklmnop\n" and app.prompt.vim_label == "-- INSERT --"
        await pilot.press("escape", "g", "g", ".")
        assert app.prompt.text == "abcdefghijklmnop\n"


async def test_a_pasted_path_with_no_file_there_goes_in_as_text_from_visual_mode_and_ends_the_selection(
        tmp_path: Path) -> None:
    app, _ = _app(tmp_path, caps=dataclasses.replace(CAPS, images=True))
    missing = str(tmp_path / "missing.png")
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"abcde", "escape", "0", "v", "l")
        assert app.prompt.vim_label == "-- VISUAL --" and app.prompt._vim_span is not None
        app.post_message(events.Paste(missing))
        await wait_until(pilot, lambda: missing in app.prompt.text)
        assert app.prompt.text == "a" + missing + "bcde"
        assert app.prompt.vim_label == "-- INSERT --" and app.prompt._vim_span is None
        assert "-- INSERT --" in plain(app.footer_left)


async def test_a_queued_message_brought_back_starts_the_engine_afresh(tmp_path: Path) -> None:
    app, orch = _app(tmp_path, turns=[RUNNING], delay=30)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await _busy(pilot, app, orch)
        await pilot.press(*"later", "enter")
        await wait_until(pilot, lambda: app.queue == ["later"])
        await pilot.press(*"dr", "escape", "x", "d")
        assert app.prompt.text == "d" and app.prompt.vim_label == "-- NORMAL -- d"
        app._unqueue()  # as a session switch does
        assert app.prompt.text == "later\nd"
        assert app.prompt.vim_label == "-- NORMAL --"  # the pending operator went, the mode stayed
        assert app.prompt.cursor_location == (1, 0)  # on the last character
        bells: list[int] = []
        app.bell = lambda: bells.append(1)  # type: ignore[method-assign]
        await pilot.press("u")  # the undo history went with it
        assert bells == [1] and app.prompt.text == "later\nd"


# --- the box's own keys, the mouse and undo, with vim mode on (review fixes) ------------------------------------

SAMPLE = "alpha beta\ngamma delta"


def _bells(app: ChatApp) -> list[int]:
    bells: list[int] = []
    app.bell = lambda: bells.append(1)  # type: ignore[method-assign]
    return bells


def _priority_keys(app: ChatApp) -> set[str]:
    return {key for key, bindings in app._bindings.key_to_bindings.items() if any(b.priority for b in bindings)}


async def _press_in(pilot, app: ChatApp, key: str, mode: str | None) -> tuple[str, bool, tuple[int, int]]:
    """`key` on SAMPLE with the cursor on the "b" of "beta", vim mode off (None) or in `mode`: the text after it,
    whether the box's own selection is a bare cursor, and the cursor."""
    prompt = app.prompt
    prompt.set_vim(mode is not None)
    prompt.set_text(SAMPLE, insert=mode == "insert", cursor=(0, 6))
    if mode == "visual":
        await pilot.press("v")
        assert prompt.vim_state.mode == "visual"
    await pilot.press(key)
    await pilot.pause()
    return prompt.text, prompt.selection.is_empty, prompt.cursor_location


async def test_out_of_insert_mode_a_key_of_the_box_that_edits_or_selects_is_refused_with_the_bell(
        tmp_path: Path) -> None:
    """Every key the box binds (its bindings, found at run time) and the box's own new-line keys, except the ones
    the app takes first and the ones vim takes: what each does with vim mode off decides. One that changes the text
    or selects text there is refused with the bell in normal and in visual mode, and changes nothing; any other
    (a move, a scroll, copy) works and rings nothing. In insert mode each does what it does with vim mode off."""
    app, _ = _app(tmp_path)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        bells = _bells(app)
        app.copy_to_clipboard("PASTED")  # so that the box's own paste key has something to put in
        prompt = app.prompt
        undo_keys = {key for key, bindings in prompt._bindings.key_to_bindings.items()
                     if any(b.action in PromptArea.UNDO_ACTIONS for b in bindings)}
        keys = [key for key in prompt._bindings.key_to_bindings
                if key not in _priority_keys(app) and key not in vim.KEY_NAMES and key not in undo_keys]
        keys += list(PromptArea.NEWLINE_KEYS)
        assert {"ctrl+u", "ctrl+k", "ctrl+x", "ctrl+w", "ctrl+d", "ctrl+v", "shift+end", "f7", "ctrl+j"} <= set(keys)
        refused = 0
        for key in keys:
            off_text, off_bare, off_cursor = await _press_in(pilot, app, key, None)
            edits = off_text != SAMPLE or not off_bare
            refused += edits
            for mode in ("normal", "visual"):
                bells.clear()
                text, bare, cursor = await _press_in(pilot, app, key, mode)
                assert text == SAMPLE and bare, (key, mode)
                assert bells == ([1] if edits else []), (key, mode)
                row, col = off_cursor
                if edits:
                    assert prompt.vim_state.mode == mode and cursor == (0, 6), (key, mode)
                elif cursor != (0, 6):  # a move of the box's own: onto a character, the engine in normal mode there
                    assert cursor == (row, min(col, max(len(prompt.document[row]) - 1, 0))), (key, mode)
                    assert prompt.vim_state.mode == "normal" and prompt.vim_state.selection is None, (key, mode)
                else:
                    assert off_cursor == (0, 6) and prompt.vim_state.mode == mode, (key, mode)
            bells.clear()
            assert await _press_in(pilot, app, key, "insert") == (off_text, off_bare, off_cursor), key
            assert bells == [], key
        assert refused >= 9


async def test_the_box_s_own_new_line_keys_out_of_insert_mode_are_not_an_undo_step(tmp_path: Path) -> None:
    app, _ = _app(tmp_path)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        bells = _bells(app)
        await pilot.press("a", "b", "escape", "ctrl+j", "shift+enter")
        assert app.prompt.text == "ab" and bells == [1, 1]
        await pilot.press("i", "c", "escape", "u")  # one step back: the "c", and nothing the new-line keys did
        assert app.prompt.text == "ab"


async def test_a_click_or_a_drag_out_of_insert_mode_ends_a_visual_selection_and_the_engine_starts_there(
        tmp_path: Path) -> None:
    app, _ = _app(tmp_path)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        prompt = app.prompt
        left = prompt.content_region.x - prompt.region.x
        top = prompt.content_region.y - prompt.region.y
        await pilot.press(*"one two three")
        await pilot.mouse_down(prompt, offset=(left + 0, top))  # in insert mode the box's own drag selects
        await pilot.hover(prompt, offset=(left + 3, top))
        await pilot.mouse_up(prompt, offset=(left + 3, top))
        assert prompt.selected_text == "one"
        await pilot.press("escape", "0", "v", "e")
        assert prompt.vim_state.selection == (0, 3) and _selected(app)[0]
        await pilot.click(prompt, offset=(left + 8, top))  # on the "t" of "three"
        assert prompt.vim_state.mode == "normal" and prompt.vim_state.selection is None
        cells = _selected(app)  # the cursor's own cell is drawn reversed too
        assert not any(cells[:8]) and not any(cells[9:13]) and prompt.selection.is_empty and _cursor(app) == 8
        await pilot.press("x")
        assert prompt.text == "one two hree"  # where the click put the cursor, not the old selection
        await pilot.mouse_down(prompt, offset=(left + 0, top))  # a drag in normal mode selects nothing
        await pilot.hover(prompt, offset=(left + 5, top))
        await pilot.mouse_up(prompt, offset=(left + 5, top))
        assert prompt.selection.is_empty and _cursor(app) == 5 and prompt.vim_state.mode == "normal"
        await pilot.press("x")
        assert prompt.text == "one to hree"


async def test_ctrl_c_copies_a_visual_selection_and_does_not_arm_the_exit(tmp_path: Path) -> None:
    app, _ = _app(tmp_path)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        copied: list[str] = []
        app.copy_to_clipboard = copied.append  # type: ignore[method-assign]
        await pilot.press(*"one two three", "escape", "0", "w", "v", "e", "ctrl+c")
        assert copied == ["two"] and "Copied to clipboard" in plain(app.footer_left)
        await pilot.press("ctrl+c")  # copies again: neither press counts toward leaving
        assert copied == ["two", "two"] and app.is_running and app._last_ctrl_c is None
        assert app.prompt.vim_state.selection == (4, 7)


async def test_with_vim_mode_on_the_box_s_own_undo_and_redo_are_refused_and_never_replay_a_vim_step(
        tmp_path: Path) -> None:
    app, _ = _app(tmp_path)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        prompt = app.prompt
        bells = _bells(app)
        undo_keys = [key for key, bindings in prompt._bindings.key_to_bindings.items()
                     if any(b.action in PromptArea.UNDO_ACTIONS for b in bindings)]
        assert {"ctrl+z", "ctrl+y"} <= set(undo_keys)
        await pilot.press(*"one two three four", "escape", "0", "d", "w", "d", "w")
        assert prompt.text == "three four" and prompt.history.undo_stack == []  # the engine's edits are not the box's
        for key in undo_keys:
            for mode_keys in ((), ("i", "X")):  # normal mode, then insert mode
                bells.clear()
                await pilot.press(*mode_keys)
                before = prompt.text
                await pilot.press(key)
                assert prompt.text == before and bells == [1], (key, mode_keys)
                await pilot.press("escape")
        typed = prompt.text.count("X")
        assert typed == len(undo_keys)
        await pilot.press("u")  # vim's undo is untouched by them: the "X" typed last goes
        assert prompt.text.count("X") == typed - 1
        prompt.set_vim(False)  # turning vim mode off leaves the box no history to replay
        text = prompt.text
        await pilot.press("ctrl+z")
        assert prompt.text == text
        await pilot.press("Y", "ctrl+z")  # the box's own undo works again with vim mode off
        assert prompt.text == text
        prompt.set_vim(True)
        bells.clear()
        await pilot.press("Q", "ctrl+z")
        with_q = prompt.text
        assert with_q.count("Q") == 1 and bells == [1]
        prompt.set_vim(False)
        await pilot.press("ctrl+z")
        assert prompt.text == with_q  # what was typed with vim mode on is not the box's to undo


async def test_a_prompt_from_the_history_puts_the_cursor_before_the_engine_starts_afresh(tmp_path: Path) -> None:
    app, orch = _app(tmp_path, turns=[[TurnStarted("t1"), TurnEnded("t1")]])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        prompt = app.prompt
        await pilot.press(*"line one", "ctrl+j", *"line two", "enter")
        await wait_until(pilot, lambda: len(orch.called("send")) == 1 and not app.busy)
        await pilot.press("up")
        assert prompt.text == "line one\nline two" and prompt.cursor_location == (0, 8)
        await pilot.press("X", "escape", "u")
        assert prompt.text == "line one\nline two"
        await pilot.press(".")
        assert prompt.text == "line onXe\nline two"
        await pilot.press("j", "j")  # past the last line: the draft, empty
        assert prompt.text == ""
        await pilot.press("k")  # from normal mode: on the last character of the first line
        assert prompt.text == "line one\nline two" and prompt.cursor_location == (0, 7)
        assert prompt.vim_label == "-- NORMAL --"


async def test_ctrl_z_where_the_box_stops_scrolling_does_not_end_the_app(tmp_path: Path) -> None:
    """Vim mode off. Textual's own undo raised when it also made the box (ten lines high) stop scrolling."""
    app, _ = _app(tmp_path, vim=False)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        prompt = app.prompt
        bells = _bells(app)
        for number in range(12):
            await pilot.press(*f"l{number}", "ctrl+j")
        assert prompt.document.line_count == 13
        for _ in range(40):
            await pilot.press("ctrl+z")
            await pilot.pause()
            row, col = prompt.cursor_location
            assert row < prompt.document.line_count and col <= len(prompt.document[row])
        assert app.is_running and prompt.text == "" and bells == [1]
        await pilot.press("z")
        assert prompt.text == "z"


# --- Esc, and the hints that name it --------------------------------------------------------------------------

ONCE, TWICE = "· esc to interrupt)", "· esc esc to interrupt)"


async def test_the_hints_that_name_esc_say_esc_esc_while_vim_takes_the_next_one(tmp_path: Path) -> None:
    app, orch = _app(tmp_path, turns=[RUNNING], delay=30)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await _busy(pilot, app, orch)
        assert TWICE in plain(app.working)  # after a send the box is in insert mode: the first Esc is vim's
        for keys, twice in ((("escape",), False), (("2",), True), (("escape",), False), (("v",), True),
                            (("escape",), False), (("i",), True), (("escape",), False)):
            await pilot.press(*keys)
            assert (TWICE if twice else ONCE) in plain(app.working), keys
        assert orch.called("interrupt") == []
        app.prompt.set_vim(False)
        assert ONCE in plain(app.working)


async def test_esc_with_a_picker_open_closes_it_in_insert_and_in_normal_mode(tmp_path: Path) -> None:
    app, orch = _app(tmp_path, turns=[RUNNING], delay=30)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await _busy(pilot, app, orch)
        for label in ("-- INSERT --", "-- NORMAL --"):
            if label == "-- NORMAL --":
                await pilot.press("escape")
            assert app.prompt.vim_label == label
            await pilot.press("alt+p")
            await wait_until(pilot, lambda: app.choice.is_open and app.choice.purpose == "model")
            await pilot.press("escape")
            await wait_until(pilot, lambda: not app.choice.is_open and app.focused is app.prompt)
            assert app.prompt.vim_label == label and orch.called("interrupt") == [] and app.busy
        await pilot.press("escape")  # then, in normal mode with nothing pending, Esc stops the turn
        await wait_until(pilot, lambda: len(orch.called("interrupt")) == 1)


def _ask(request_id: str) -> ApprovalRequested:
    return ApprovalRequested(request_id, "command", "Bash command", (ApprovalOption("yes", "Yes", "allow_once"),
                                                                     ApprovalOption("no", "No", "deny")), detail="ls")


async def test_esc_with_an_approval_open_refuses_it_in_insert_and_in_normal_mode(tmp_path: Path) -> None:
    turns = [[TurnStarted("t1"), _ask("r1"), TurnEnded("t1")], [TurnStarted("t2"), _ask("r2"), TurnEnded("t2")]]
    app, orch = _app(tmp_path, turns=turns, delay=1.0)  # the request comes two seconds after the send
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        for number, label in ((1, "-- INSERT --"), (2, "-- NORMAL --")):
            await wait_until(pilot, lambda: not app.busy)
            await pilot.press(*"go", "enter")
            await wait_until(pilot, lambda number=number: app.busy and len(orch.called("send")) == number)
            if label == "-- NORMAL --":
                await pilot.press("escape")
            assert app.prompt.vim_label == label and not app.approval.is_open
            await wait_until(pilot, lambda: app.approval.is_open)
            await pilot.press("escape")
            await wait_until(pilot, lambda number=number: len(orch.called("answer")) == number)
            assert orch.called("answer")[-1].args == (f"r{number}", "no")
            await wait_until(pilot, lambda: app.focused is app.prompt)
            assert app.prompt.vim_label == label and orch.called("interrupt") == []


async def test_esc_with_the_task_list_open_leaves_it_in_insert_and_in_normal_mode(tmp_path: Path) -> None:
    app, orch = _app(tmp_path, turns=[RUNNING], delay=30)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await _busy(pilot, app, orch)
        orch.push(bridge_task("k1"))
        for label in ("-- INSERT --", "-- NORMAL --"):
            if label == "-- NORMAL --":
                await pilot.press("escape")
            await on_row(pilot, app)
            await wait_until(pilot, lambda: plain(app.footer_left) == TASK_HINT)  # the rows take Esc before vim
            await pilot.press("escape")
            await wait_until(pilot, lambda: app.focused is app.prompt)
            assert app.prompt.vim_label == label and orch.called("interrupt") == [] and app.busy
        await pilot.press("escape")
        await wait_until(pilot, lambda: len(orch.called("interrupt")) == 1)


async def test_esc_with_a_sub_agent_open_goes_to_normal_mode_first_then_back_then_stops(tmp_path: Path,
                                                                                        _state_dir: Path) -> None:
    job_log(_state_dir, "claude-aa11", label=None).out(said("Reading the file.", "m1"))
    app, orch = _app(tmp_path, turns=[RUNNING], delay=30)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await _busy(pilot, app, orch)
        orch.push(bridge_task())
        await opened(pilot, app)
        await wait_until(pilot, lambda: "esc esc to go back" in plain(app.sub_head))  # insert mode: vim's Esc first
        await pilot.press("escape")
        assert app.prompt.vim_label == "-- NORMAL --" and app.viewing == "k1"
        assert "esc to go back" in plain(app.sub_head) and "esc esc" not in plain(app.sub_head)
        await pilot.press("escape")
        await wait_until(pilot, lambda: app.viewing is None)
        assert orch.called("interrupt") == []
        await opened(pilot, app)  # normal mode: the first Esc goes back
        await wait_until(pilot, lambda: "esc to go back" in plain(app.sub_head))
        assert "esc esc" not in plain(app.sub_head)
        await pilot.press("escape")
        await wait_until(pilot, lambda: app.viewing is None)
        assert app.prompt.vim_label == "-- NORMAL --" and orch.called("interrupt") == []
        await pilot.press("escape")
        await wait_until(pilot, lambda: len(orch.called("interrupt")) == 1)


# --- the /config row, the footer, a message given back ---------------------------------------------------------


def _failing_writes(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """The settings file cannot be written while the flag is set."""
    failing = [True]
    write = settings_module._write_atomic

    def refused(path: Path, raw: object) -> None:
        if failing[0]:
            raise OSError("the file cannot be written")
        write(path, raw)  # type: ignore[arg-type]

    monkeypatch.setattr(settings_module, "_write_atomic", refused)
    return failing


async def _pick_vim_on(pilot, app: ChatApp) -> None:
    await pilot.press(*"/config", "enter")
    await wait_until(pilot, lambda: app.choice.is_open and app.choice.purpose == CONFIG)
    await pilot.press(str(VIM_ROW_NUMBER))
    await wait_until(pilot, lambda: app.choice.purpose == CONFIG_ROW + "vim")
    await pilot.press("2")
    await wait_until(pilot, lambda: bool(rows(app, ErrorRow)))


async def test_a_save_that_fails_still_turns_vim_mode_on_in_the_window(tmp_path: Path,
                                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    app, _ = _app(tmp_path, vim=None)
    _failing_writes(monkeypatch)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await _pick_vim_on(pilot, app)
        assert "holds for this window only" in plain(rows(app, ErrorRow)[-1])
        assert app.prompt.vim_on and app.prompt.vim_label == "-- INSERT --"
        assert app.choice.items[-4].label == "Vim mode: on"
        assert "vim" not in json.loads(_path(tmp_path).read_text(encoding="utf-8"))


async def test_the_vim_row_shows_what_the_box_does_after_another_row_is_saved(tmp_path: Path,
                                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    app, _ = _app(tmp_path, vim=False)
    failing = _failing_writes(monkeypatch)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await _pick_vim_on(pilot, app)
        failing[0] = False
        before = len(_notices(app))
        await pilot.press("1")  # Default agent
        await wait_until(pilot, lambda: app.choice.purpose == CONFIG_ROW + "default_agent")
        await pilot.press("2")  # codex: written this time, and the file says vim mode is off
        await wait_until(pilot, lambda: len(_notices(app)) > before)
        assert json.loads(_path(tmp_path).read_text(encoding="utf-8"))["vim"] is False
        assert app.prompt.vim_on and app.choice.items[-4].label == "Vim mode: on"


async def test_the_footer_after_vim_mode_is_turned_off_from_insert_normal_and_visual_mode(tmp_path: Path) -> None:
    app, _ = _app(tmp_path)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        prompt = app.prompt
        for keys, label in (((), "-- INSERT --"), (("escape",), "-- NORMAL --"), (("escape", "0", "v", "l"),
                                                                                    "-- VISUAL --")):
            prompt.set_vim(True)
            prompt.set_text("abcd", insert=True)
            await pilot.press(*keys)
            assert plain(app.footer_left) == f"{theme.PLAN_ICON} manual mode on · " + label
            prompt.set_vim(False)
            await pilot.pause()
            assert plain(app.footer_left) == f"{theme.PLAN_ICON} manual mode on · ? for shortcuts" and prompt.vim_label is None, label
            assert not _selected(app)[0] and prompt.selection.is_empty, label  # no paint left (the cursor is not on 0)
            await pilot.press("z")
            assert "z" in prompt.text and plain(app.footer_left) == f"{theme.PLAN_ICON} manual mode on · ? for shortcuts", label


async def test_a_message_that_could_not_be_sent_comes_back_in_the_mode_it_was_sent_from(tmp_path: Path) -> None:
    app, orch = _app(tmp_path, turns=[[TurnStarted("t1"), TurnEnded("t1")]])
    send = orch.send
    refused: list[str] = []

    async def refuse_twice(text: str, attachments: object = ()) -> None:
        if len(refused) < 2:
            refused.append(text)
            raise Busy("Not taken.")
        await send(text, attachments)  # type: ignore[arg-type]

    orch.send = refuse_twice  # type: ignore[method-assign]
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"hello", "escape", "enter")
        await wait_until(pilot, lambda: len(rows(app, ErrorRow)) == 1)
        assert app.prompt.text == "hello" and app.prompt.vim_label == "-- NORMAL --"
        await pilot.press("d", "d", "i", *"again", "enter")
        await wait_until(pilot, lambda: len(rows(app, ErrorRow)) == 2)
        assert app.prompt.text == "again" and app.prompt.vim_label == "-- INSERT --"


async def test_on_a_narrow_window_the_vim_line_is_cut_before_the_permission_mode(tmp_path: Path) -> None:
    app, orch = _app(tmp_path)
    async with app.run_test(size=(60, 30)) as pilot:
        await started(pilot, app)
        await pilot.press("shift+tab", "shift+tab", "shift+tab")
        await wait_until(pilot, lambda: app.mode == "bypass")
        await pilot.press(*"ab", "escape")
        assert plain(app.footer_left) == "⏵⏵ bypass permissions on (shift+tab to cycle) · -- NORMAL --"
        assert "⏵⏵ bypass permissions on" in screen_text(app)


# --- speed ------------------------------------------------------------------------------------------------------


async def test_a_key_on_a_long_box_is_quick(tmp_path: Path) -> None:
    """2,000 lines of 80 characters: `x`, `dd`, `u` and `p` each under 40 ms at the median of several presses, and a
    motion under 15 ms. The bounds leave room for a loaded machine."""
    app, _ = _app(tmp_path)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        prompt = app.prompt
        prompt.set_text("\n".join(["abcd efgh " * 8] * 2000), insert=False, cursor=(1000, 0))

        async def timed(*keys: str) -> float:
            start = time.perf_counter()
            for key in keys:
                await prompt._on_key(events.Key(key, key))
            return time.perf_counter() - start

        for keys, bound in ((("x",), 0.040), (("d", "d"), 0.040), (("u",), 0.040), (("p",), 0.040),
                            (("j",), 0.015), (("k",), 0.015)):
            times = [await timed(*keys) for _ in range(7)]
            assert statistics.median(times) < bound, (keys, times)


async def test_a_repeat_after_backspaces_that_ended_at_a_mark_erases_nothing(tmp_path: Path) -> None:
    """The mark's own key was kept from the engine, and the Backspace before it was then noted as having erased the
    mark too: `.` took eleven characters of the user's text."""
    app, _ = _app(tmp_path, caps=dataclasses.replace(CAPS, images=True))
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        app.clipboard_reader = lambda: ImageAttachment(data=b"picture", media_type="image/png")
        await pilot.press(*"alpha", "space", *"beta", "space", *"gamma", "space", "alt+v")
        await wait_until(pilot, lambda: app.prompt.text == "alpha beta gamma [Image #1]")
        await pilot.press("space", *"now", *["backspace"] * 5)
        assert app.prompt.text == "alpha beta gamma "
        await pilot.press("escape", ".")
        assert app.prompt.text == "alpha beta gamma "
        await pilot.press("u")  # the repeat typed " now" and took it back: a step of its own that changed nothing
        assert app.prompt.text == "alpha beta gamma "
        await pilot.press("u")  # the insertion since the paste is one step: the mark is back, its image held
        assert app.prompt.text == "alpha beta gamma [Image #1]" and len(app.image_store) == 1


async def test_a_repeat_after_deletes_that_ended_at_a_mark_takes_only_what_the_keys_before_it_took(
        tmp_path: Path) -> None:
    app, _ = _app(tmp_path, caps=dataclasses.replace(CAPS, images=True))
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        app.clipboard_reader = lambda: ImageAttachment(data=b"picture", media_type="image/png")
        await pilot.press(*"xy", "alt+v")
        await wait_until(pilot, lambda: app.prompt.text == "xy[Image #1]")
        await pilot.press("space", *"one", "space", *"two", "space", *"three", "home", "delete", "delete", "delete")
        assert app.prompt.text == " one two three"
        await pilot.press("escape", "w", "w", ".")  # on "two": the two Deletes before the mark's, and no more
        assert app.prompt.text == " one o three"
        await pilot.press("i", "backspace", "backspace")  # as vim, the repeat left the cursor one to the left
        assert app.prompt.text == " o o three"

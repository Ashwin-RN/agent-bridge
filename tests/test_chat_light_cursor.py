"""The cursor's cell in the text boxes (the prompt box and the approval's text box) as a terminal shows it. Driven
headless with Textual's pilot against `ScriptedOrchestrator`; no test sleeps for a fixed time.

abc runs Textual with the terminal's own colours (`ansi_color`), so a cell may say `reverse` (the terminal swaps its
two colours) and may leave a colour to the terminal (its own text colour or page). `as_shown` works out what the
terminal shows from that. The cell is read from the composed screen at the box's cursor, with the box drawing its cursor
all the time (no blink), as it does in the blink's on phase.

The theme is the process's: every test here puts the default back after it.
"""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from rich.segment import Segment
from rich.style import Style
from test_chat_app import ready, started, wait_until
from test_chat_themes import APPROVAL, contrast
from textual.widgets import TextArea

from agent_bridge.chat import theme, vim
from agent_bridge.chat.app import ChatApp
from agent_bridge.chat.contract import SessionOptions, TurnStarted
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.chat.settings import load_settings

SIZE = (100, 30)
# Terminals a light theme is for: (their text colour, their page). White, and a pale one with grey text.
LIGHT_TERMINALS = {"white": ("#000000", "#FFFFFF"), "pale": ("#586E75", "#FDF6E3")}
DARK_TERMINAL = ("#E6E6E6", "#000000")
# The places the cursor is read at, each reached with keys from "ab" typed in the box.
SPOTS = {"on a character": ("left",), "at the end of the line": ("end",), "in an empty box": ("end", "backspace",
                                                                                                 "backspace")}


@pytest.fixture(autouse=True)
def _default_theme(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(tmp_path / "state"))
    yield
    theme.use(theme.DEFAULT_THEME)


def as_shown(style: Style | None, terminal: tuple[str, str]) -> tuple[str, str]:
    """(the character's colour, the cell's background) as a terminal with these (text colour, page) shows the cell: a
    colour left to the terminal is the terminal's own, and `reverse` swaps the two."""
    text, page = terminal
    style = style or Style()
    colour, bgcolor = style.color, style.bgcolor
    fore = colour.triplet.hex.upper() if colour is not None and colour.triplet is not None else text
    back = bgcolor.triplet.hex.upper() if bgcolor is not None and bgcolor.triplet is not None else page
    return (back, fore) if style.reverse else (fore, back)


def _app(tmp_path: Path, name: str, vim_on: bool) -> ChatApp:
    path = tmp_path / "config" / "config.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"theme": name, "vim": vim_on}), encoding="utf-8")
    ask = dataclasses.replace(APPROVAL, can_edit_input=True, edit_text="ab")
    orch = ScriptedOrchestrator(ready(), [[TurnStarted("t1"), ask]])
    return ChatApp(orch, SessionOptions(cwd="/work"), tick=0.02, settings=load_settings(path))


def cursor_cell(app: ChatApp, box: TextArea) -> Segment:
    """The cell at the box's cursor on the composed screen."""
    x, y = box.cursor_screen_offset
    [cell] = [segment for segment in app.screen._compositor.render_strips()[y].crop(x, x + 1) if segment.text]
    return cell


async def _box(pilot, app: ChatApp, where: str) -> TextArea:
    """The text box, focused, holding "ab", its cursor drawn all the time."""
    await started(pilot, app)
    if where == "prompt box":
        box: TextArea = app.prompt
    else:
        await pilot.press(*"go", "enter")
        await wait_until(pilot, lambda: app.approval.is_open)
        await pilot.press("e")
        await wait_until(pilot, lambda: app.approval.stage == "edit" and app.approval.editor.display)
        box = app.approval.editor
        await pilot.press("end", "backspace", "backspace")
    await pilot.press("a", "b")
    box.cursor_blink = False
    await wait_until(pilot, lambda: app.focused is box and box.text == "ab")
    return box


async def cells(pilot, app: ChatApp, where: str, *, normal: bool = False) -> dict[str, Segment]:
    """The cursor's cell at each spot in `SPOTS`, read from a fresh "ab" each time; with `normal`, in vim's normal
    mode (Esc after the keys)."""
    box = await _box(pilot, app, where)
    found = {}
    for spot, keys in SPOTS.items():
        await pilot.press(*keys)
        if normal:
            await pilot.press("escape")
            await wait_until(pilot, lambda: getattr(box, "vim_state", None) is not None
                             and box.vim_state.mode == vim.NORMAL)
        await pilot.pause()
        expected = "" if spot == "in an empty box" else "ab"
        assert box.text == expected, spot
        found[spot] = cursor_cell(app, box)
        if normal:
            await pilot.press("i")
            await wait_until(pilot, lambda: box.vim_state.mode == vim.INSERT)
        if where == "prompt box":
            app.prompt.set_text("")
        else:
            box.load_text("")
        await pilot.press("a", "b")
        await pilot.pause()
    return found


def assert_reads_in_light(found: dict[str, Segment]) -> None:
    """On a white or pale page the block stands out at 3:1 or more and the character on it reads at 4.5:1 or more."""
    for spot, cell in found.items():
        for terminal, (text, page) in LIGHT_TERMINALS.items():
            fore, back = as_shown(cell.style, (text, page))
            assert contrast(back, page) >= 3, (spot, terminal, cell.style, round(contrast(back, page), 2))
            assert contrast(fore, back) >= 4.5, (spot, terminal, cell.style, round(contrast(fore, back), 2))


# --- light --------------------------------------------------------------------------------------------------------


async def test_in_light_the_prompt_boxs_cursor_reads_on_a_white_or_pale_terminal(tmp_path: Path) -> None:
    app = _app(tmp_path, "light", False)
    async with app.run_test(size=SIZE) as pilot:
        assert_reads_in_light(await cells(pilot, app, "prompt box"))


@pytest.mark.parametrize("normal", [False, True], ids=["insert", "normal"])
async def test_in_light_with_vim_mode_on_the_prompt_boxs_cursor_reads(tmp_path: Path, normal: bool) -> None:
    app = _app(tmp_path, "light", True)
    async with app.run_test(size=SIZE) as pilot:
        assert_reads_in_light(await cells(pilot, app, "prompt box", normal=normal))


@pytest.mark.parametrize("vim_on", [False, True], ids=["vim off", "vim on"])
async def test_in_light_the_approvals_text_box_cursor_reads(tmp_path: Path, vim_on: bool) -> None:
    app = _app(tmp_path, "light", vim_on)
    async with app.run_test(size=SIZE) as pilot:
        assert_reads_in_light(await cells(pilot, app, "approval's text box"))


# --- dark ---------------------------------------------------------------------------------------------------------

# A block of the text colour with the character under it dark. Textual's own was #E0E0E0 on a #121212 block, which a
# black terminal hardly shows.
DARK_CURSOR = Style(color="#373737", bgcolor="#ffffff")


@pytest.mark.parametrize(("where", "vim_on", "normal"), [
    ("prompt box", False, False), ("prompt box", True, False), ("prompt box", True, True),
    ("approval's text box", False, False), ("approval's text box", True, False)])
async def test_in_dark_the_cursors_cell_is_as_it_was(tmp_path: Path, where: str, vim_on: bool, normal: bool,
                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(theme, "DEFAULT_SCENE", theme.OFF)  # abc's own mark, glyphs and colours: no scene
    app = _app(tmp_path, "dark", vim_on)
    async with app.run_test(size=SIZE) as pilot:
        found = await cells(pilot, app, where, normal=normal)
        for spot, cell in found.items():
            assert cell.style == DARK_CURSOR, (spot, cell.style)
            assert as_shown(cell.style, DARK_TERMINAL) == ("#373737", "#FFFFFF")

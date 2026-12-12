"""What the review of dc51145 found, each with the input that showed it.

Images: a pasted path in Windows' object namespace (`\\??\\UNC\\server\\share\\x.png`), written with either slash, as
a `file:` URL or in quotes, was looked at, so Windows signed in to the server named; now it stays text, as does any
path whose first name Windows reads as its namespace. No test here opens or looks for a path on another machine:
the guard is a pure function, and on the screen the reader is a stand-in.

Themes: a code block of a few very long lines counted as those few lines, so a window of them switched at once and
blocked for seconds; each `THEME_SWITCH_LINE_CHARS` characters of a line now count as a line. A step's long result
counted as one widget; each whole `THEME_SWITCH_TEXT_CHARS` characters of the text a row draws again on a switch now
count as one more, and a paragraph, which is not drawn again, counts as before.

The clipboard is a stand-in everywhere, and no test starts a real CLI.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from test_chat_app import SIZE, make, started, wait_until
from test_chat_images import IMAGES, TURN
from test_chat_themes import _make, _notices, _pick_theme, _settings
from textual import events

from agent_bridge.chat import app as chat_app
from agent_bridge.chat import clipboard, images, theme
from agent_bridge.chat.app import CONFIG, SAVED_THEME_LATER
from agent_bridge.chat.transcript import AssistantRow, StepRow


@pytest.fixture(autouse=True)
def _no_real_clipboard(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test may read the real clipboard: it is the owner's."""

    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a test reached the real clipboard")

    monkeypatch.setattr(clipboard, "read_image", refuse)
    monkeypatch.setattr(clipboard, "Win32Clipboard", refuse)


@pytest.fixture(autouse=True)
def _default_theme(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The theme is the process's: each test puts the default back after it."""
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(tmp_path / "state"))
    yield
    theme.use(theme.DEFAULT_THEME)


# --- a pasted path in Windows' object namespace ----------------------------------------------------------------------

NAMESPACE_SHARES = [
    "\\??\\UNC\\server\\share\\x.png", "/??/UNC/server/share/x.png", "\\??/UNC/server/share/x.png",
    "/??\\UNC\\server\\share\\x.png", "\\??\\UNC/server/share/x.png", "\\.\\??\\UNC\\server\\share\\x.png",
    "/./??/UNC/server/share/x.png", "file:///%3F%3F/UNC/server/share/x.png",
    "file://localhost/%3F%3F/UNC/server/share/x.png", "file:///%3f%3f/UNC/server/share/x.png",
    "file:///%5C%3F%3F%5CUNC%5Cserver%5Cshare%5Cx.png", '"\\??\\UNC\\server\\share\\x.png"',
    "'/??/UNC/server/share/x.png'", "   \\??\\UNC\\server\\share\\x.png  ", '  " \\??\\UNC\\server\\share\\x.png "',
    "\\??\\GLOBALROOT\\Device\\Mup\\server\\share\\x.png", "\\??\\C:\\shots\\x.png",
]


@pytest.fixture(autouse=True)
def _as_on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    """The namespace names are Windows': the tests read the rule as Windows does, whatever system runs them."""
    monkeypatch.setattr(images, "_WINDOWS", True)


@pytest.mark.parametrize("text", NAMESPACE_SHARES)
def test_a_pasted_path_in_the_object_namespace_names_no_path(text: str) -> None:
    """Windows hands `\\??\\` to its object namespace as it is, so `\\??\\UNC\\server\\share` is that machine's
    share; `Path` turns either slash into a backslash and drops a `.` name first. Each was looked at."""
    assert images.pasted_path(text) is None


@pytest.mark.parametrize("text", [
    "\\??\\UNC\\server\\share\\x.png", "/??\\UNC/server\\share/x.png", "file:///%3F%3F/UNC/server/share/x.png",
    '"\\??\\UNC\\server\\share\\x.png"',
])
async def test_a_pasted_path_in_the_object_namespace_stays_text_and_no_file_is_looked_for(
        text: str, monkeypatch: pytest.MonkeyPatch) -> None:
    looked: list[str] = []
    monkeypatch.setattr(images, "read_file", lambda path: looked.append(path))
    app, _ = make([TURN], caps=IMAGES)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        app.post_message(events.Paste(text))
        await wait_until(pilot, lambda: bool(app.prompt.text))
        await pilot.pause(0.1)
        assert app.prompt.text == text and looked == []


@pytest.mark.parametrize("text", [
    "\\DosDevices\\UNC\\server\\share\\x.png", "/dosdevices/UNC/server/share/x.png",
    "\\Device\\Mup\\server\\share\\x.png", "/DEVICE/Mup/server/share/x.png", "\\.\\Device\\Mup\\server\\x.png",
    "file:///Device/Mup/server/share/x.png",
])
def test_a_pasted_path_under_another_name_of_the_namespace_names_no_path(text: str) -> None:
    """`\\DosDevices\\` and `\\Device\\` name the object namespace too. Read through `Path` they were folders on this
    drive, but a path that names them is refused all the same: kept as text it costs nothing."""
    assert images.pasted_path(text) is None


@pytest.mark.parametrize("text", [
    "\\GLOBAL??\\UNC\\server\\share\\x.png", "/GLOBAL??/UNC/server/share/x.png", "\\?\\UNC\\server\\share\\x.png",
    "/?/UNC/server/share/x.png", "\\a?b\\x.png",
])
def test_a_pasted_path_whose_first_name_holds_a_question_mark_names_no_path(text: str) -> None:
    """No file's name holds a `?` on Windows: a first name with one names the namespace or nothing."""
    assert images.pasted_path(text) is None


@pytest.mark.parametrize(("text", "path"), [
    ("\\shots\\x.png", "\\shots\\x.png"), ("/home/me/x.png", "/home/me/x.png"), ("\\.\\shots\\x.png", "\\.\\shots\\x.png"),
    ("C:\\Device\\x.png", "C:\\Device\\x.png"), ("D:/pictures/??/x.png", "D:/pictures/??/x.png"),
    ("\\Devices\\x.png", "\\Devices\\x.png"), ("/home/me/Device/x.png", "/home/me/Device/x.png"),
    ("pictures\\x.png", "pictures\\x.png"), ("Device\\x.png", "Device\\x.png"),
])
def test_a_pasted_path_on_this_machine_is_still_a_path(text: str, path: str) -> None:
    assert images.pasted_path(text) == path


@pytest.mark.parametrize("text", ["/Device/photos/cat.png", "/DosDevices/x.png", "/what?/x.png", "/??/x.png"])
def test_off_windows_a_folder_with_a_namespace_name_is_a_path_like_any_other(
        text: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """On macOS and Linux these name folders on this machine; two slashes first stay text there as before."""
    monkeypatch.setattr(images, "_WINDOWS", False)
    assert images.pasted_path(text) == text
    assert images.pasted_path("//server/share/x.png") is None


# --- the theme limit: long lines of code -----------------------------------------------------------------------------


def _code_line(chars: int) -> str:
    """One line of Python exactly `chars` characters long."""
    line = "x = ["
    n = 0
    while len(line) < chars:
        line += f"f({n}), "
        n += 1
    return line[:chars]


async def _window_with_code(pilot, app: chat_app.ChatApp, code: str) -> int:
    """Puts one answer with `code` in a Python block on screen; the window's widgets with /config open, as when a
    theme is picked."""
    await started(pilot, app)
    await app.transcript.add_rows([AssistantRow(None, text="Here.\n\n```python\n" + code + "\n```\n")])
    await wait_until(pilot, lambda: bool(app.query("MarkdownFence")))
    await pilot.press(*"/config", "enter")
    await wait_until(pilot, lambda: app.choice.is_open and app.choice.purpose == CONFIG)
    widgets = app._widget_count()
    await pilot.press("escape")
    await wait_until(pilot, lambda: not app.choice.is_open)
    return widgets


async def test_a_code_block_of_a_few_very_long_lines_counts_over_the_limit(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Twelve answers with one line of 25,000 characters each cost 112 and blocked the window for 1.5 to 7 seconds."""
    settings = _settings(tmp_path, None)
    app, _ = _make(settings=settings)
    async with app.run_test(size=SIZE) as pilot:
        widgets = await _window_with_code(pilot, app, "\n".join([_code_line(2000)] * 3))
        monkeypatch.setattr(chat_app, "THEME_SWITCH_MOST_WIDGETS", widgets + 3)  # by its widgets and lines: goes on
        assert app._restyle_cost() > widgets + 3
        await _pick_theme(pilot, app, "3")
        await wait_until(pilot, lambda: bool(_notices(app)))
        assert _notices(app) == [SAVED_THEME_LATER.format(value="light")]
        assert theme.current() == "dark" and app.theme == "textual-dark"
        assert json.loads(settings.path.read_text(encoding="utf-8")) == {"theme": "light"}


async def test_a_step_with_a_very_long_result_counts_over_the_limit(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A step's result is drawn again in the new colours, in time that grows with its length: forty-eight steps
    whose result was one line of 25,000 characters counted 269 and blocked the window for 1.4 to 4 seconds."""
    settings = _settings(tmp_path, None)
    app, _ = _make(settings=settings)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        step = StepRow(None, "Bash", "cat data.json")
        step.finish("[" + ", ".join(str(n) for n in range(2000)) + "]", failed=False)
        await app.transcript.add_rows([step])
        await pilot.press(*"/config", "enter")
        await wait_until(pilot, lambda: app.choice.is_open and app.choice.purpose == CONFIG)
        widgets = app._widget_count()
        monkeypatch.setattr(chat_app, "THEME_SWITCH_MOST_WIDGETS", widgets)  # by its widgets alone: goes on
        assert app._restyle_cost() > widgets
        await pilot.press("escape")
        await wait_until(pilot, lambda: not app.choice.is_open)
        await _pick_theme(pilot, app, "3")
        await wait_until(pilot, lambda: bool(_notices(app)))
        assert _notices(app) == [SAVED_THEME_LATER.format(value="light")]
        assert theme.current() == "dark" and json.loads(settings.path.read_text(encoding="utf-8")) == {"theme": "light"}


async def test_a_very_long_paragraph_at_the_widget_limit_still_switches_at_once(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A paragraph is not drawn again on a switch: twelve answers of 25,000 characters took about as long as short
    ones, so its length does not count."""
    app, _ = _make(settings=_settings(tmp_path, None))
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await app.transcript.add_rows([AssistantRow(None, text=" ".join(f"word{n}" for n in range(1000)))])
        await wait_until(pilot, lambda: bool(app.query("MarkdownParagraph")))
        await pilot.press(*"/config", "enter")
        await wait_until(pilot, lambda: app.choice.is_open and app.choice.purpose == CONFIG)
        widgets = app._widget_count()
        monkeypatch.setattr(chat_app, "THEME_SWITCH_MOST_WIDGETS", widgets)
        assert app._restyle_cost() == widgets
        await pilot.press("escape")
        await wait_until(pilot, lambda: not app.choice.is_open)
        await _pick_theme(pilot, app, "3")
        await wait_until(pilot, lambda: bool(_notices(app)))
        assert _notices(app) == ["Saved: the light theme. It is on now."]
        assert theme.current() == "light" and app.theme == "textual-light"


async def test_short_lines_of_code_at_the_limit_still_switch_at_once(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A line as long as `THEME_SWITCH_LINE_CHARS`, and any shorter, counts as one line, as before."""
    app, _ = _make(settings=_settings(tmp_path, None))
    lines = [_code_line(chat_app.THEME_SWITCH_LINE_CHARS)] * 20 + [""] + [f"print({n})" for n in range(19)]
    async with app.run_test(size=SIZE) as pilot:
        widgets = await _window_with_code(pilot, app, "\n".join(lines))
        monkeypatch.setattr(chat_app, "THEME_SWITCH_MOST_WIDGETS", widgets + 40)
        assert app._restyle_cost() == widgets + 40
        await _pick_theme(pilot, app, "3")
        await wait_until(pilot, lambda: bool(_notices(app)))
        assert _notices(app) == ["Saved: the light theme. It is on now."]
        assert theme.current() == "light" and app.theme == "textual-light"

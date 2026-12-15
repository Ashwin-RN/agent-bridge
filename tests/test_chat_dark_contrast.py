"""Dark's contrast where it fell short: a table's header, a focused task row, text under a mouse selection and the red
task colour, each read where it is drawn and held to WCAG's 4.5:1 for text. Dark is drawn on the terminal's own
background, taken as black. Light draws these as it did.

Driven headless with Textual's pilot against `ScriptedOrchestrator`, as `test_chat_themes.py` is, with its helpers.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from rich.segment import Segment
from test_chat_app import started, wait_until
from test_chat_themes import (
    LIGHT,
    TABLE,
    TALL,
    _main_scene,
    _make,
    _markdown_in,
    _plan,
    _settings,
    contrast,
    palette,
    segments,
)
from textual.widget import Widget

from agent_bridge.chat import theme
from agent_bridge.chat.contract import TaskActivity, TaskUpdated, TurnStarted
from agent_bridge.chat.transcript import AssistantRow, TaskAnswerRow
from agent_bridge.stream_events import StreamEvent

BLACK = "#000000"
STATES = ("progress", "finished", "failed")


@pytest.fixture(autouse=True)
def _default_theme(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(theme, "DEFAULT_SCENE", theme.OFF)
    yield
    theme.use_look(None)
    theme.use(theme.DEFAULT_THEME)


def _hex(colour) -> str | None:
    return colour.triplet.hex.upper() if colour is not None and colour.triplet is not None else None


def _text(found: list[Segment], ground: str = BLACK) -> list[tuple[str, str, str]]:
    """The text drawn with a colour of a value: (text, foreground, background), the terminal's own background taken as
    `ground`."""
    return [(s.text, _hex(s.style.color), _hex(s.style.bgcolor) or ground)  # type: ignore[misc]
            for s in found if s.text.strip() and s.style is not None and _hex(s.style.color) is not None]


def _short(found: list[tuple[str, str, str]]) -> list[tuple[str, str, str, float]]:
    return [(text, fg, bg, round(contrast(fg, bg), 2)) for text, fg, bg in found if contrast(fg, bg) < 4.5]


async def _tasks(pilot, app, orch, kind: str) -> list[str]:
    """Eight tasks in each of three states (running, finished, failed), so each task colour is seen in each: bridge
    jobs, or sub-agents whose work comes as events."""
    ids = []
    for n in range(len(STATES) * len(theme.TASK_COLOURS)):
        state, task = STATES[n // len(theme.TASK_COLOURS)], f"t{n}"
        if kind == "agent":
            orch.push(TaskUpdated(task, "started", kind="agent", label=f"lab{n}", backend="codex", model="m",
                                  activity=True),
                      TaskActivity(task, StreamEvent("command", text="ls", input="ls", item_id=f"x{n}",
                                                     status="inProgress")))
            if state != "progress":
                orch.push(TaskUpdated(task, state, kind="agent", label=f"lab{n}", backend="codex", detail="done",
                                      activity=True))
        else:
            orch.push(TaskUpdated(task, "started", kind="bridge", label=f"job{n}", backend="codex"),
                      TaskUpdated(task, state, kind="bridge", label=f"job{n}", backend="codex", detail="reading"))
        ids.append(task)
    await wait_until(pilot, lambda: all(task in app.tasks for task in ids))
    await pilot.pause()
    return ids


async def _focused(pilot, app, task: str) -> list[Segment]:
    row = app.tasks[task]
    row.focus()
    await wait_until(pilot, lambda: app.focused is row)
    await pilot.pause()
    return list(segments(row))


async def _selected_transcript(pilot, app, orch) -> Widget:
    """A transcript with every kind of row, a table and an answer in each task colour, all of it selected."""
    await _main_scene(pilot, app, orch, "user message")
    await pilot.press("escape")
    table = AssistantRow(None, text=TABLE)
    await app.add_row(table)
    for n, colour in enumerate(theme.TASK_COLOURS):
        await app.add_row(TaskAnswerRow(f"Sub-agent {n}", "It is done.", colour, task_id=f"a{n}"))
    await wait_until(pilot, lambda: bool(table.query("MarkdownTable")))
    app.screen._select_all_in_widget(app.transcript)
    await pilot.pause()
    return app.transcript


# --- 1. a table's header ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("where", ["answer", "sub-agent transcript", "plan approval"])
async def test_in_dark_a_tables_header_reads_on_black_in_a_colour_of_the_palette(where: str) -> None:
    app, orch = _make([_plan(TABLE)] if where == "plan approval" else None)
    async with app.run_test(size=TALL) as pilot:
        holder = await _markdown_in(pilot, app, orch, where, TABLE)
        await pilot.pause()
        headers = list(holder.query("MarkdownTableContent > .header"))
        drawn = _text([s for header in headers for s in segments(header)])
        assert {"col a", "col b"} <= {text.strip() for text, _, _ in drawn}
        assert not _short(drawn)
        # Textual's own blue was 4.64:1 on black and 3.68:1 on a dark grey (#1E1E1E): the header takes dark's own
        assert {fg for _, fg, _ in drawn} <= palette("dark")


# --- 2. a focused task row ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["bridge", "agent"])
async def test_in_dark_everything_a_focused_task_row_draws_reads(kind: str) -> None:
    app, orch = _make()
    async with app.run_test(size=(140, 60)) as pilot:
        await started(pilot, app)
        drawn = []
        for task in await _tasks(pilot, app, orch, kind):
            drawn += _text(await _focused(pilot, app, task))
        assert {fg.upper() for fg in theme.TASK_COLOURS} | {theme.DIM, theme.ERROR, theme.SUCCESS} <= {
            fg for _, fg, _ in drawn}  # each task colour, the dim parts and each state's colour
        assert theme.POINTER in "".join(text for text, _, _ in drawn)  # what marks the focused row
        assert not _short(drawn)


# --- 3. the mouse selection ---------------------------------------------------------------------------------------


async def test_in_dark_text_under_a_mouse_selection_reads() -> None:
    app, orch = _make([[TurnStarted("t1")]], mode="plan")
    async with app.run_test(size=(120, 90)) as pilot:
        transcript = await _selected_transcript(pilot, app, orch)
        drawn = [found for row in transcript.walk_children(Widget) for found in _text(list(segments(row)))]
        selected = [found for found in drawn if found[2] == theme.SELECTION_BG.upper()]
        shown = "".join(text for text, _, _ in selected)
        assert all(words in shown for words in ("hello", "a notice", "an error", "a quiet line", "col a",
                                                "Sub-agent 7 answered"))
        assert not _short(selected)


# --- 4. the task colours ------------------------------------------------------------------------------------------


async def test_in_dark_each_task_colour_reads_on_black_on_its_row_and_its_answer() -> None:
    app, orch = _make()
    async with app.run_test(size=(140, 60)) as pilot:
        await started(pilot, app)
        ids = await _tasks(pilot, app, orch, "bridge")
        for n, colour in enumerate(theme.TASK_COLOURS):
            await app.add_row(TaskAnswerRow(f"Sub-agent {n}", "It is done.", colour, task_id=f"a{n}"))
        await pilot.pause()
        shown = [app.tasks[task] for task in ids] + list(app.transcript.query(TaskAnswerRow))
        drawn = [found for widget in shown for found in _text(list(segments(widget)))]
        marks = [found for found in drawn if found[1] in {colour.upper() for colour in theme.TASK_COLOURS}]
        assert {fg for _, fg, _ in marks} == {colour.upper() for colour in theme.TASK_COLOURS}
        assert not _short(marks)


# --- light draws these as it did ----------------------------------------------------------------------------------


async def test_light_draws_a_tables_header_a_focused_task_row_and_a_selection_as_before(tmp_path: Path) -> None:
    app, orch = _make([[TurnStarted("t1")]], mode="plan", settings=_settings(tmp_path, {"theme": "light"}))
    async with app.run_test(size=(120, 90)) as pilot:
        await started(pilot, app)
        ids = await _tasks(pilot, app, orch, "bridge")
        focused = _text(await _focused(pilot, app, ids[0]), "#FFFFFF")
        assert {bg for _, _, bg in focused} == {LIGHT["USER_BG"]}  # the band behind a focused row
        app.tasks[ids[0]].blur()
        transcript = await _selected_transcript(pilot, app, orch)
        [table] = transcript.query("MarkdownTableContent")
        header = _text([s for cell in table.query(".header") for s in segments(cell)], "#FFFFFF")
        assert {fg for _, fg, _ in header} == {"#004578"}  # Textual's own light $primary
        drawn = [found for row in transcript.walk_children(Widget) for found in _text(list(segments(row)), "#FFFFFF")]
        selected = {(fg, bg) for _, fg, bg in drawn if bg == LIGHT["SELECTION_BG"]}
        assert {(LIGHT["DIM"], LIGHT["SELECTION_BG"]), (LIGHT["ERROR"], LIGHT["SELECTION_BG"]),
                (LIGHT["TEXT"], LIGHT["SELECTION_BG"])} <= selected  # each text keeps its own colour

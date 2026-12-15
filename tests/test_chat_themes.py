"""Themes: the dark and light palettes in `theme.py`, `theme.use`, and the screen putting one on at start, from
/config and at once over what is already drawn. Driven headless with Textual's pilot against `ScriptedOrchestrator`
and the demo's script; no test sleeps for a fixed time.

The theme is the process's: every test here puts the default back after it (`_default_theme`).

A colour is checked where it is drawn: the segments a widget renders, with the stylesheet applied, as `drawn` reads
them. Only colours given as a value count; the terminal's own default and its sixteen named colours (a code block's
highlighting in a terminal's own palette) are the terminal's, in either theme, and are left out.
"""

from __future__ import annotations

import dataclasses
import itertools
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from rich.segment import Segment
from test_chat_app import CAPS, SIZE, plain, ready, rows, started, wait_until
from textual.geometry import Region
from textual.widget import Widget

from agent_bridge.chat import app as chat_app
from agent_bridge.chat import theme
from agent_bridge.chat.app import (
    CONFIG,
    CONFIG_ROW,
    NO_SAVED_LABEL,
    REMOVED_THEME_LATER,
    SAVED_THEME_LATER,
    STEERING_MARK,
    THEME_ROW,
    UNKNOWN_THEME,
    ChatApp,
)
from agent_bridge.chat.contract import (
    ApprovalOption,
    ApprovalRequested,
    Question,
    QuestionOption,
    SessionOptions,
    TaskActivity,
    TaskUpdated,
    TurnEnded,
    TurnStarted,
)
from agent_bridge.chat.demo import demo_orchestrator
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.chat.settings import load_settings
from agent_bridge.chat.transcript import (
    AssistantRow,
    DimRow,
    ErrorRow,
    MarkerRow,
    NoticeRow,
    StepRow,
    TaskAnswerRow,
    ThinkingRow,
    UsageRow,
    UserRow,
)
from agent_bridge.stream_events import StreamEvent

# Every colour `theme.py` held before themes, copied from the file as it was: the dark palette must keep each, so a
# later change to dark is made on purpose, here too.
TODAYS_DARK = {
    "BRAND": "#D77757",
    "BRAND_SHIMMER": "#EB9F7F",
    "TEXT": "#FFFFFF",
    "DIM": "#999999",
    "SUBTLE": "#505050",
    "PROMPT_BORDER": "#888888",
    "ACCENT": "#B1B9F9",
    "PLAN": "#48968C",
    "ACCEPT_EDITS": "#AF87FF",
    "SHELL": "#FD5DB1",
    "SUCCESS": "#4EBA65",
    "ERROR": "#FF6B80",
    "WARNING": "#FFC107",
    "BYPASS": "#FF6B80",
    "DIFF_ADDED_BG": "#022800",
    "DIFF_REMOVED_BG": "#3D0100",
    "DIFF_ADDED_WORD": "#38A660",
    "DIFF_REMOVED_WORD": "#B3596B",
    "USER_BG": "#373737",
    "SELECTION_BG": "#264F78",
    "METER_FILL": "#B1B9F9",
    "METER_EMPTY": "#505370",
    "SCROLLBAR": "#505050",
    "TASK_COLOURS": ("#6A9BCC", "#16A34A", "#CA8A04", "#827DBD", "#D97757", "#C46686", "#0891B2", "#EF4444"),
}
# The colours Textual drew by itself in the dark look, named in the palette with the value it drew.
TEXTUALS_DARK = {"CODE": "#D2D2D2", "CODE_INLINE": "#B1B9F9", "FOREGROUND": "#E0E0E0", "LINK": "#DDDDDD",
                 "LIST_MARK": "#57A5E2"}

# Light: what each colour is read against, and the least contrast it needs (WCAG's ratio): text 4.5:1 on white, marks
# and rules 3:1, and the light theme's text on each background it is drawn on.
TEXT_COLOURS = ("TEXT", "DIM", "ACCENT", "PLAN", "ACCEPT_EDITS", "SHELL", "SUCCESS", "ERROR", "WARNING", "BYPASS",
                "BRAND", "CODE", "CODE_INLINE", "FOREGROUND", "LINK", "LIST_MARK")
MARKS = ("BRAND_SHIMMER", "SUBTLE", "SCROLLBAR", "PROMPT_BORDER", "METER_FILL", "METER_EMPTY")
BACKGROUNDS = ("DIFF_ADDED_BG", "DIFF_REMOVED_BG", "DIFF_ADDED_WORD", "DIFF_REMOVED_WORD", "USER_BG", "SELECTION_BG")
WHITE = "#FFFFFF"


@pytest.fixture(autouse=True)
def _default_theme(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(theme, "DEFAULT_SCENE", theme.OFF)
    yield
    theme.use_look(None)
    theme.use(theme.DEFAULT_THEME)


def _luminance(colour: str) -> float:
    channels = []
    for start in (1, 3, 5):
        value = int(colour[start:start + 2], 16) / 255
        channels.append(value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4)
    red, green, blue = channels
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def contrast(one: str, other: str) -> float:
    high, low = sorted((_luminance(one), _luminance(other)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def palette(name: str) -> set[str]:
    """Every colour value of a theme, in capitals."""
    found: set[str] = set()
    for value in theme.THEMES[name].colours.values():
        found |= {c.upper() for c in value} if isinstance(value, tuple) else {value.upper()}
    return found


def segments(widget: Widget) -> Iterator[Segment]:
    """Every segment the widget and what it holds draw, each read at its full size: its padding and border too."""
    for node in widget.walk_children(with_self=True):
        if not isinstance(node, Widget) or not node.display or not node.outer_size.area:
            continue
        for strip in node.render_lines(Region(0, 0, *node.outer_size)):
            yield from strip


def drawn(widget: Widget) -> set[str]:
    """Every colour the widget and what it holds draw, foreground and background, as `#RRGGBB`. The terminal's default
    and its named colours carry no value and are left out."""
    found: set[str] = set()
    for segment in segments(widget):
        style = segment.style
        for colour in (style.color, style.bgcolor) if style is not None else ():
            if colour is not None and colour.triplet is not None:
                found.add(colour.triplet.hex.upper())
    return found


def _settings(tmp_path: Path, content: dict[str, Any] | None):
    path = tmp_path / "config" / "config.json"
    if content is not None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(content), encoding="utf-8")
    return load_settings(path)


# --- the palettes ------------------------------------------------------------------------------------------------


def test_the_dark_palette_is_todays_look_byte_for_byte() -> None:
    dark = theme.THEMES["dark"].colours
    assert {name: dark[name] for name in TODAYS_DARK} == TODAYS_DARK
    assert {name: dark[name] for name in TEXTUALS_DARK} == TEXTUALS_DARK
    assert set(dark) == set(TODAYS_DARK) | set(TEXTUALS_DARK)
    assert set(theme.THEMES["light"].colours) == set(dark)  # every name in both
    assert theme.DEFAULT_THEME == "dark" and list(theme.THEMES) == ["dark", "light"]
    assert {name: getattr(theme, name) for name in TODAYS_DARK} == TODAYS_DARK  # the names at import are dark's


def test_the_light_palette_reads_on_white() -> None:
    light = theme.THEMES["light"].colours
    for name in TEXT_COLOURS:
        assert contrast(light[name], WHITE) >= 4.5, name
    for name in MARKS:
        assert contrast(light[name], WHITE) >= 3, name
    for colour in light["TASK_COLOURS"]:
        assert contrast(colour, WHITE) >= 4.5, colour
    for name in BACKGROUNDS:
        assert contrast(light["TEXT"], light[name]) >= 4.5, name
        assert light[name] != WHITE and contrast(light[name], WHITE) < 2, name  # pale: a tint of the page
    assert contrast(light["USER_BG"], WHITE) > 1  # slightly darker than white
    assert palette("light").isdisjoint(palette("dark"))  # nothing of dark's left, so a stale colour shows


# --- use() -----------------------------------------------------------------------------------------------------


def test_use_sets_every_colour_name_and_refuses_a_name_it_does_not_have() -> None:
    assert theme.current() == "dark"
    assert theme.use("light") is True
    assert theme.current() == "light"
    light = theme.THEMES["light"].colours
    assert {name: getattr(theme, name) for name in light} == dict(light)
    assert theme.use("solarized") is False
    assert theme.current() == "light" and {name: getattr(theme, name) for name in light} == dict(light)
    assert theme.use("dark") is True
    assert {name: getattr(theme, name) for name in TODAYS_DARK} == TODAYS_DARK


def test_use_builds_the_mode_colours_and_the_stylesheet_again() -> None:
    dark_css = theme.CSS
    theme.use("light")
    light = theme.THEMES["light"].colours
    assert theme.MODE_COLOURS == {theme.MODE_DEFAULT: light["DIM"], theme.MODE_PLAN: light["PLAN"],
                                  theme.MODE_ACCEPT: light["ACCEPT_EDITS"], theme.MODE_BYPASS: light["BYPASS"],
                                  theme.MODE_OTHER: light["DIM"]}
    assert theme.TEXTUAL_THEME == "textual-light"
    assert theme.CSS != dark_css
    for name, value in light.items():
        if isinstance(value, str) and name in ("TEXT", "DIM", "USER_BG", "CODE", "FOREGROUND"):
            assert value in theme.CSS, name
    assert not any(value in theme.CSS for value in palette("dark"))
    theme.use("dark")
    assert theme.CSS == dark_css and theme.TEXTUAL_THEME == "textual-dark"


# --- the screen --------------------------------------------------------------------------------------------------

DARK = theme.THEMES["dark"].colours
LIGHT = theme.THEMES["light"].colours


def _make(turns: list[list[object]] | None = None, *, settings: Any = None, **kw: object) -> tuple[ChatApp,
                                                                                                 ScriptedOrchestrator]:
    orch = ScriptedOrchestrator(ready(**kw), turns or [])
    app = ChatApp(orch, SessionOptions(cwd="/work"), tick=0.02, settings=settings, agent_names=("codex", "scripted"))
    return app, orch


def _notices(app: ChatApp) -> list[str]:
    return [plain(row).split(f"{theme.RESULT}  ", 1)[-1] for row in rows(app, NoticeRow)]


async def test_apply_theme_puts_the_new_stylesheet_in_place_of_the_old() -> None:
    app, _ = _make()
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        ours = [source.content for source in app.stylesheet.source.values() if "TranscriptBlock {" in source.content]
        assert ours == [theme.CSS]
        assert app.screen.styles.color.hex.upper() == DARK["TEXT"]
        assert app.apply_theme("light") is True
        await pilot.pause()
        ours = [source.content for source in app.stylesheet.source.values() if "TranscriptBlock {" in source.content]
        assert ours == [theme.CSS] and LIGHT["USER_BG"] in ours[0]  # replaced, not added beside the old one
        assert app.screen.styles.color.hex.upper() == LIGHT["TEXT"]
        assert app.theme == "textual-light"  # Textual's own, for what it draws itself
        assert app.apply_theme("solarized") is False
        assert theme.current() == "light" and app.screen.styles.color.hex.upper() == LIGHT["TEXT"]


TASK = "TASK_COLOURS[0]"  # the first task colour, as a name below

# Each part of the screen already drawn when the theme changes, and the colours it is drawn in (by name).
PARTS = {
    "welcome box": ("BRAND", "DIM"),
    "user message": ("USER_BG", "TEXT"),
    "assistant message": ("TEXT", "CODE", "CODE_INLINE", "LINK", "SCROLLBAR"),
    "step with a diff": ("SUCCESS", "DIM", "DIFF_ADDED_BG", "DIFF_REMOVED_BG"),
    "thinking": ("DIM",),
    "notice": ("DIM",),
    "error": ("ERROR",),
    "marker": ("DIM",),
    "dim line": ("DIM",),
    "usage panel": ("TEXT",),
    "sub-agent answer": (TASK, "TEXT"),
    "footer and mode line": ("PLAN", "DIM"),
    "prompt box": ("PROMPT_BORDER", "FOREGROUND"),
    "task row": (TASK, "TEXT", "DIM"),
    "working line": ("BRAND", "DIM"),
    "queue": ("DIM",),
    "slash menu": ("ACCENT", "DIM"),
    "picker": ("ACCENT", "DIM"),
    "approval": ("ACCENT", "DIM"),
}
MESSAGE = "Run `load()` from [the docs](http://example.invalid/a).\n\n```\nentries = entries[-KEEP:]\n```\n"
APPROVAL = ApprovalRequested("r1", "command", "Bash command", (ApprovalOption("yes", "Yes", "allow_once"),
                                                               ApprovalOption("no", "No", "deny")),
                             detail="uv run pytest", tool="Bash")


def _value(colours: Any, name: str) -> str:
    return (colours["TASK_COLOURS"][0] if name == TASK else colours[name]).upper()


async def _main_scene(pilot, app: ChatApp, orch: ScriptedOrchestrator, part: str) -> Widget:
    """Every row class in the transcript, a task row, a turn running with a message queued, the slash menu open."""
    await started(pilot, app)
    step = StepRow("c1", "Edit", "a.py", call_input={"old_string": "a = 1", "new_string": "a = 2"})
    message = AssistantRow(None, text=MESSAGE)
    usage = UsageRow()
    rows_now: dict[str, Widget] = {
        "user message": UserRow("hello"), "assistant message": message, "step with a diff": step,
        "thinking": ThinkingRow("th1"), "notice": NoticeRow("a notice"), "error": ErrorRow("an error"),
        "marker": MarkerRow("a marker"), "dim line": DimRow("a quiet line"), "usage panel": usage,
        "sub-agent answer": TaskAnswerRow("Sub-agent helper", "It is done.", theme.TASK_COLOURS[0], task_id="j1"),
    }
    for row in rows_now.values():
        await app.add_row(row)
    step.edited("a.py", None, "ok", "/work")
    usage.show("Usage · scripted")
    orch.push(TaskUpdated("j1", "progress", kind="agent", label="helper", backend="codex", detail="reading"))
    await pilot.press(*"go", "enter")  # a turn that does not end: the working line stays
    await wait_until(pilot, lambda: app.busy and "j1" in app.tasks)
    await pilot.press(*"later", "enter")  # queued behind the turn
    await pilot.press("/")
    await wait_until(pilot, lambda: app.menu.is_open and bool(app.queue) and bool(message.query("MarkdownFence")))
    await pilot.pause()
    shown: dict[str, Widget] = {
        "welcome box": app.welcome, **rows_now, "footer and mode line": app.query_one("#footer"),
        "prompt box": app.query_one("#prompt-box"), "task row": app.tasks["j1"], "working line": app.working,
        "queue": app.queued, "slash menu": app.menu,
    }
    return shown[part]


async def _picker_scene(pilot, app: ChatApp, orch: ScriptedOrchestrator, part: str) -> Widget:
    await started(pilot, app)
    await pilot.press("alt+p")
    await wait_until(pilot, lambda: app.choice.is_open)
    return app.choice


async def _approval_scene(pilot, app: ChatApp, orch: ScriptedOrchestrator, part: str) -> Widget:
    await started(pilot, app)
    await pilot.press(*"go", "enter")
    await wait_until(pilot, lambda: app.approval.is_open)
    return app.approval


@pytest.mark.parametrize("part", list(PARTS))
async def test_a_switch_draws_each_part_already_on_screen_in_the_new_palette(part: str) -> None:
    scene = {"picker": _picker_scene, "approval": _approval_scene}.get(part, _main_scene)
    turn: list[object] = [TurnStarted("t1"), APPROVAL] if part == "approval" else [TurnStarted("t1")]
    app, orch = _make([turn], mode="plan")
    async with app.run_test(size=SIZE) as pilot:
        widget = await scene(pilot, app, orch, part)
        before = drawn(widget)
        assert {_value(DARK, name) for name in PARTS[part]} <= before  # drawn in dark first
        assert app.apply_theme("light") is True
        await pilot.pause()
        after = drawn(widget)
        assert {_value(LIGHT, name) for name in PARTS[part]} <= after
        assert not after & palette("dark")


# --- the theme a window starts in --------------------------------------------------------------------------------


async def test_a_window_starts_in_the_saved_theme(tmp_path: Path) -> None:
    app, _ = _make(settings=_settings(tmp_path, {"theme": "light"}))
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        assert theme.current() == "light" and app.theme == "textual-light"
        colours = drawn(app.welcome) | drawn(app.query_one("#footer"))
        assert {LIGHT["BRAND"], LIGHT["DIM"]} <= colours and not colours & palette("dark")
        assert app.screen.styles.color.hex.upper() == LIGHT["TEXT"]


async def test_a_window_with_no_settings_or_none_saved_starts_dark(tmp_path: Path) -> None:
    for settings in (None, _settings(tmp_path, {"vim": False})):
        theme.use("light")  # left on by something before: the window does not keep it
        app, _ = _make(settings=settings)
        async with app.run_test(size=SIZE) as pilot:
            await started(pilot, app)
            assert theme.current() == "dark" and app.theme == "textual-dark"
            assert DARK["BRAND"] in drawn(app.welcome)
            assert app.screen.styles.color.hex.upper() == DARK["TEXT"]


async def test_a_saved_theme_abc_does_not_have_is_said_once_and_the_default_used(tmp_path: Path) -> None:
    app, _ = _make(settings=_settings(tmp_path, {"theme": "solarized"}))
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        line = UNKNOWN_THEME.format(name="solarized", value="dark")
        assert _notices(app) == [line]
        assert line == ("The saved theme solarized is not one abc has, so this window uses the dark theme. "
                        "/config picks one.")
        assert theme.current() == "dark" and DARK["BRAND"] in drawn(app.welcome)


# --- /config ------------------------------------------------------------------------------------------------------


async def test_the_theme_row_saves_the_theme_and_puts_it_on_at_once(tmp_path: Path) -> None:
    settings = _settings(tmp_path, None)
    app, _ = _make(settings=settings)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"/config", "enter")
        await wait_until(pilot, lambda: app.choice.is_open and app.choice.purpose == CONFIG)
        labels = [item.label for item in app.choice.items]
        assert labels[-4:] == ["Vim mode: off", "Theme: not saved", "Scene: not saved", "Working strip: not saved"]
        await pilot.press(str(labels.index("Theme: not saved") + 1))
        await wait_until(pilot, lambda: app.choice.purpose == CONFIG_ROW + THEME_ROW)
        assert [item.label for item in app.choice.items] == [NO_SAVED_LABEL, "Dark", "Light"]
        await pilot.press("down", "down")  # onto Light: moving puts nothing on
        await pilot.pause()
        assert app.choice.items[app.choice.selected].label == "Light" and theme.current() == "dark"
        await pilot.press("enter")
        await wait_until(pilot, lambda: app.choice.purpose == CONFIG and "Theme: Light" in [
            item.label for item in app.choice.items])
        assert json.loads(settings.path.read_text(encoding="utf-8")) == {"theme": "light"}
        assert theme.current() == "light" and app.theme == "textual-light"
        await wait_until(pilot, lambda: bool(_notices(app)))
        assert _notices(app) == ["Saved: the light theme. It is on now."]
        colours = drawn(app.choice)  # the list drawn again in the new palette
        assert LIGHT["ACCENT"] in colours and not colours & palette("dark")
        await pilot.press(str(labels.index("Theme: not saved") + 1))
        await wait_until(pilot, lambda: app.choice.purpose == CONFIG_ROW + THEME_ROW)
        await pilot.press("1")  # No saved default: the default theme, at once
        await wait_until(pilot, lambda: len(_notices(app)) == 2)
        assert _notices(app)[1] == "Removed the saved theme, so it is the dark one. It is on now."
        assert json.loads(settings.path.read_text(encoding="utf-8")) == {}
        assert theme.current() == "dark" and DARK["ACCENT"] in drawn(app.choice)


# --- the demo -----------------------------------------------------------------------------------------------------


def _shown(app: ChatApp) -> set[str]:
    """The colours of the rows and of everything around them: the transcript, the task rows, the working line, the
    queue, the footer and an open dialog. Left out: the prompt box, whose cursor Textual draws with its own theme."""
    parts = (app.transcript, app.task_list, app.working, app.queued, app.query_one("#footer"), app.approval,
             app.choice, app.menu)
    return set().union(*(drawn(part) for part in parts))


@pytest.mark.parametrize("name", ["dark", "light"])
async def test_the_demo_draws_only_the_colours_of_the_theme_it_is_in(tmp_path: Path, name: str) -> None:
    orch = demo_orchestrator("/work", delay=0)
    app = ChatApp(orch, SessionOptions(cwd="/work"), tick=0.02, settings=_settings(tmp_path, {"theme": name}))
    allowed = palette(name)
    async with app.run_test(size=(120, 50)) as pilot:
        await started(pilot, app)
        assert theme.current() == name
        await pilot.press(*"fix the history", "enter")
        await wait_until(pilot, lambda: app.approval.is_open)
        colours = _shown(app)
        assert colours and colours <= allowed, colours - allowed
        await pilot.press("1")
        await wait_until(pilot, lambda: not app.busy)
        await pilot.press(*"plan it", "enter")
        await wait_until(pilot, lambda: app.approval.is_open and app.approval.request is not None
                         and app.approval.request.kind == "plan")
        await pilot.pause()
        colours = _shown(app)
        assert colours <= allowed, colours - allowed
        assert {theme.TEXT.upper(), theme.DIM.upper(), theme.ACCENT.upper()} <= colours


# --- what Textual draws by itself --------------------------------------------------------------------------------

FENCES = ("```\nuv run pytest\n```\n\n```\nls -la | grep x\n```\n\n"
          "```python\ndef f(x):\n    return [x, 1]  # c\n```\n\n```json\n{\"a\": [1, 2]}\n```\n")
TABLE = "| col a | col b |\n|-------|-------|\n| 1     | two   |\n| three | 4     |\n"
RULE_GLYPHS = set("─│┌┐└┘├┤┬┴┼╭╮╰╯━┃▏▌")  # rules and edges: the bar for marks and rules, 3:1


def _least(text: str) -> float:
    """The least contrast drawn text needs: a rule's 3:1, text's 4.5:1."""
    return 3 if set(text.strip()) <= RULE_GLYPHS else 4.5
TALL = (100, 50)


def _plan(detail: str) -> list[object]:
    return [TurnStarted("t1"), ApprovalRequested("p1", "plan", "Ready to code?", APPROVAL.options, detail=detail)]


async def _markdown_in(pilot, app: ChatApp, orch: ScriptedOrchestrator, where: str, doc: str) -> Widget:
    """`doc` shown in an answer, an open sub-agent transcript or a plan approval (the window made with `_plan(doc)`):
    the widget that holds it."""
    await started(pilot, app)
    if where == "answer":
        row = AssistantRow(None, text=doc)
        await app.add_row(row)
        await wait_until(pilot, lambda: bool(row.query("MarkdownBlock")))
        return row
    if where == "sub-agent transcript":
        orch.push(TaskUpdated("c1", "started", kind="agent", label="alpha", backend="codex", model="m", activity=True),
                  TaskActivity("c1", StreamEvent("message", text=doc, item_id="m1")))
        await wait_until(pilot, lambda: "c1" in app.tasks)
        await pilot.press("ctrl+t")
        await wait_until(pilot, lambda: app.focused is app.tasks["c1"])
        await pilot.press("enter")
        await wait_until(pilot, lambda: app.viewing == "c1" and bool(app.sub_view.query("MarkdownBlock")))
        return app.sub_view
    await pilot.press(*"go", "enter")
    await wait_until(pilot, lambda: app.approval.is_open and bool(app.approval.detail_md.query("MarkdownBlock")))
    return app.approval.detail_md


def _with_colour(widget: Widget) -> list[tuple[str, str]]:
    """The text the widget draws with a colour of a value, and that colour: (text, `#RRGGBB`)."""
    found = []
    for segment in segments(widget):
        colour = segment.style.color if segment.style is not None else None
        if segment.text.strip() and colour is not None and colour.triplet is not None:
            found.append((segment.text, colour.triplet.hex.upper()))
    return found


@pytest.mark.parametrize("where", ["answer", "sub-agent transcript", "plan approval"])
async def test_in_light_a_code_blocks_text_reads_on_white(where: str) -> None:
    app, orch = _make([_plan(FENCES)] if where == "plan approval" else None)
    async with app.run_test(size=TALL) as pilot:
        holder = await _markdown_in(pilot, app, orch, where, FENCES)  # drawn in dark first
        assert app.apply_theme("light") is True
        await pilot.pause()
        fences = list(holder.query("MarkdownFence"))
        assert len(fences) == 4
        coloured = [found for fence in fences for found in _with_colour(fence)]
        assert "uv run pytest" in "".join(text for text, _ in coloured)  # a block with no language: all of it
        for text, colour in coloured:
            assert contrast(colour, WHITE) >= _least(text), (text, colour)


@pytest.mark.parametrize("name", ["dark", "light"])
@pytest.mark.parametrize("where", ["answer", "plan approval"])
async def test_a_table_draws_no_background_and_reads_on_white_in_light(tmp_path: Path, where: str, name: str) -> None:
    app, orch = _make([_plan(TABLE)] if where == "plan approval" else None,
                      settings=_settings(tmp_path, {"theme": name}))
    async with app.run_test(size=TALL) as pilot:
        holder = await _markdown_in(pilot, app, orch, where, TABLE)
        await pilot.pause()
        [table] = holder.query("MarkdownTable")
        drawn_table = list(segments(table))
        assert not [s.text for s in drawn_table if s.style and s.style.bgcolor and s.style.bgcolor.triplet]
        coloured = _with_colour(table)
        shown = "".join(text for text, _ in coloured)
        assert all(word in shown for word in ("col a", "col b", "two", "three"))
        if name == "light":
            assert any(set(text.strip()) <= RULE_GLYPHS for text, _ in coloured)  # the rules are read too
            for text, colour in coloured:
                assert contrast(colour, WHITE) >= _least(text), (text, colour)


async def test_in_light_the_approvals_text_box_draws_on_the_terminals_background(tmp_path: Path) -> None:
    ask = dataclasses.replace(APPROVAL, can_edit_input=True, edit_text="uv run pytest")
    app, _ = _make([[TurnStarted("t1"), ask]], settings=_settings(tmp_path, {"theme": "light"}))
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"go", "enter")
        await wait_until(pilot, lambda: app.approval.is_open)
        await pilot.press("e")
        await wait_until(pilot, lambda: app.approval.stage == "edit" and app.approval.editor.display)
        app.approval.editor.cursor_blink = False
        await pilot.pause()
        painted = [s for s in segments(app.approval.editor) if s.style and s.style.bgcolor and s.style.bgcolor.triplet]
        assert sum(len(s.text) for s in painted) <= 1  # the cursor's cell alone
        assert "uv run pytest" in "".join(text for text, _ in _with_colour(app.approval.editor))


# --- a switch on a long conversation -----------------------------------------------------------------------------


async def test_a_switch_restyles_the_window_once() -> None:
    app, _ = _make()
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        restyles = []
        original = app.refresh_css

        def counted(*args: Any, **kwargs: Any) -> None:
            restyles.append(theme.current())
            original(*args, **kwargs)

        app.refresh_css = counted  # type: ignore[method-assign]
        for name in ("light", "dark"):
            restyles.clear()
            assert app.apply_theme(name) is True
            await pilot.pause()
            await pilot.pause()
            assert restyles == [name]
            assert app.screen.styles.color.hex.upper() == theme.THEMES[name].colours["TEXT"]


async def _pick_theme(pilot, app: ChatApp, number: str) -> None:
    """/config, its Theme row, and the choice of that number (1 No saved default, 2 Dark, 3 Light)."""
    await pilot.press(*"/config", "enter")
    await wait_until(pilot, lambda: app.choice.is_open and app.choice.purpose == CONFIG)
    labels = [item.label for item in app.choice.items]
    await pilot.press(str(next(n for n, label in enumerate(labels, 1) if label.startswith("Theme: "))))
    await wait_until(pilot, lambda: app.choice.purpose == CONFIG_ROW + THEME_ROW)
    await pilot.press(number)
    await wait_until(pilot, lambda: app.choice.purpose == CONFIG)


async def test_over_the_widget_limit_the_theme_row_saves_the_theme_for_the_next_start(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _settings(tmp_path, None)
    app, _ = _make(settings=settings)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        monkeypatch.setattr(chat_app, "THEME_SWITCH_MOST_WIDGETS", app._widget_count() - 1)
        before = drawn(app.welcome)
        await _pick_theme(pilot, app, "3")
        await wait_until(pilot, lambda: bool(_notices(app)))
        assert _notices(app) == [SAVED_THEME_LATER.format(value="light")]
        assert SAVED_THEME_LATER.format(value="light") == (
            "Saved: the light theme. The conversation on screen is long, so this window keeps its colours and the "
            "theme is used from the next start.")
        assert json.loads(settings.path.read_text(encoding="utf-8")) == {"theme": "light"}
        assert "Theme: Light" in [item.label for item in app.choice.items]  # the saved value, as the other rows
        assert theme.current() == "dark" and app.theme == "textual-dark"
        await pilot.pause()
        assert drawn(app.welcome) == before and DARK["ACCENT"] in drawn(app.choice)


async def test_over_the_widget_limit_removing_the_saved_theme_keeps_the_colours(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _settings(tmp_path, {"theme": "light"})
    app, _ = _make(settings=settings)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        monkeypatch.setattr(chat_app, "THEME_SWITCH_MOST_WIDGETS", app._widget_count() - 1)
        await _pick_theme(pilot, app, "1")
        await wait_until(pilot, lambda: bool(_notices(app)))
        assert _notices(app) == [REMOVED_THEME_LATER.format(value="dark")]
        assert REMOVED_THEME_LATER.format(value="dark") == (
            "Removed the saved theme, so it is the dark one from the next start. The conversation on screen is long, "
            "so this window keeps its colours.")
        assert json.loads(settings.path.read_text(encoding="utf-8")) == {}
        assert theme.current() == "light" and app.theme == "textual-light"
        assert LIGHT["BRAND"] in drawn(app.welcome) and not drawn(app.welcome) & palette("dark")


async def test_at_the_widget_limit_the_theme_row_puts_the_theme_on_at_once(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app, _ = _make(settings=_settings(tmp_path, None))
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"/config", "enter")
        await wait_until(pilot, lambda: app.choice.is_open and app.choice.purpose == CONFIG)
        monkeypatch.setattr(chat_app, "THEME_SWITCH_MOST_WIDGETS", app._widget_count())  # the list open: as many
        await pilot.press("escape")
        await wait_until(pilot, lambda: not app.choice.is_open)
        await _pick_theme(pilot, app, "3")
        await wait_until(pilot, lambda: bool(_notices(app)))
        assert _notices(app) == ["Saved: the light theme. It is on now."]
        assert theme.current() == "light" and app.theme == "textual-light"
        assert LIGHT["BRAND"] in drawn(app.welcome) and not drawn(app.welcome) & palette("dark")


# --- the light palette on its backgrounds -------------------------------------------------------------------------


def test_every_light_text_colour_reads_on_every_light_background_text_sits_on() -> None:
    light = theme.THEMES["light"].colours
    texts = {name: value for name, value in light.items() if name not in MARKS + BACKGROUNDS and isinstance(value, str)}
    texts |= {f"TASK_COLOURS[{n}]": value for n, value in enumerate(light["TASK_COLOURS"])}
    assert set(TEXT_COLOURS) <= set(texts) and len(texts) == len(TEXT_COLOURS) + len(light["TASK_COLOURS"])
    grounds = {"white": WHITE} | {name: str(light[name]) for name in BACKGROUNDS}
    for (text, colour), (ground, back) in itertools.product(texts.items(), grounds.items()):
        assert contrast(colour, back) >= 4.5, (text, ground, round(contrast(colour, back), 2))


# --- what a switch draws again ------------------------------------------------------------------------------------


async def test_a_switch_draws_an_open_sub_agent_transcript_and_its_head_again() -> None:
    app, orch = _make()
    async with app.run_test(size=TALL) as pilot:
        await started(pilot, app)
        orch.push(TaskUpdated("c1", "started", kind="agent", label="alpha", backend="codex", model="m", activity=True),
                  TaskActivity("c1", StreamEvent("message", text="hello", item_id="m1")),
                  TaskActivity("c1", StreamEvent("command", text="ls", input="ls", item_id="x1", status="inProgress")))
        await wait_until(pilot, lambda: "c1" in app.tasks)
        await pilot.press("ctrl+t")
        await wait_until(pilot, lambda: app.focused is app.tasks["c1"])
        await pilot.press("enter")
        await wait_until(pilot, lambda: app.viewing == "c1" and bool(app.sub_view.query("StepRow")))
        await pilot.pause()
        head = app.query_one("#subhead")
        assert drawn(app.sub_view) & palette("dark") and drawn(head) & palette("dark")
        assert app.apply_theme("light") is True
        await pilot.pause()
        for part in (app.sub_view, head):
            assert drawn(part) & palette("light") and not drawn(part) & palette("dark")


async def test_a_switch_from_light_to_dark_draws_the_rows_again(tmp_path: Path) -> None:
    app, _ = _make(settings=_settings(tmp_path, {"theme": "light"}))
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        step = StepRow("c1", "Edit", "a.py", call_input={"old_string": "a = 1", "new_string": "a = 2"})
        quiet = DimRow("a quiet line")
        for row in (step, quiet):
            await app.add_row(row)
        step.edited("a.py", None, "ok", "/work")
        await pilot.pause()
        shown = (app.welcome, step, quiet)
        assert all(drawn(part) & palette("light") for part in shown)
        assert app.apply_theme("dark") is True
        await pilot.pause()
        for part in shown:
            assert drawn(part) & palette("dark") and not drawn(part) & palette("light"), part
        assert {DARK["DIFF_ADDED_BG"], DARK["DIFF_REMOVED_BG"]} <= drawn(step)


async def test_a_switch_draws_an_ended_task_row_again() -> None:
    app, orch = _make()
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        orch.push(TaskUpdated("j1", "started", kind="bridge", label="helper", backend="codex"),
                  TaskUpdated("j1", "finished", kind="bridge", label="helper", backend="codex"))
        await wait_until(pilot, lambda: "j1" in app.tasks and not app.tasks["j1"].running)
        await pilot.pause()
        row = app.tasks["j1"]
        assert drawn(row) & palette("dark")
        assert app.apply_theme("light") is True
        await pilot.pause()
        await pilot.pause()  # the tick draws only the rows still running
        assert drawn(row) & palette("light") and not drawn(row) & palette("dark")


async def test_a_switch_draws_the_mark_of_a_message_sent_into_the_turn_again() -> None:
    orch = ScriptedOrchestrator(ready(dataclasses.replace(CAPS, steer=True)),
                                [[TurnStarted("t1"), TurnEnded("t1")]], delay=30)
    app = ChatApp(orch, SessionOptions(cwd="/work"), tick=0.02)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"first", "enter")
        await wait_until(pilot, lambda: app.busy)
        await pilot.press(*"second", "enter")
        await wait_until(pilot, lambda: bool(app.steering))
        await pilot.pause()
        assert plain(app.queued) == f"> second{STEERING_MARK}"
        assert DARK["DIM"] in drawn(app.queued)
        assert app.apply_theme("light") is True
        await pilot.pause()
        assert LIGHT["DIM"] in drawn(app.queued) and not drawn(app.queued) & palette("dark")


QUESTION = ApprovalRequested("q1", "question", "A question", (ApprovalOption("ok", "OK", "allow_once"),),
                             questions=(Question("q", "Which one?", header="Pick",
                                                 options=(QuestionOption("A", "first"), QuestionOption("B", "second")),
                                                 allow_text=True),))


async def test_a_switch_draws_an_approval_at_its_question_again() -> None:
    app, _ = _make([[TurnStarted("t1"), QUESTION]])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"go", "enter")
        await wait_until(pilot, lambda: app.approval.is_open and app.approval.stage == "question")
        await pilot.pause()
        assert DARK["ACCENT"] in drawn(app.approval.options_view)
        assert app.apply_theme("light") is True
        await pilot.pause()
        colours = drawn(app.approval.options_view)
        assert LIGHT["ACCENT"] in colours and not colours & palette("dark")


async def test_a_theme_that_cannot_be_saved_is_still_put_on_in_the_window(tmp_path: Path) -> None:
    settings = _settings(tmp_path, None)
    settings.path.mkdir(parents=True)  # the settings file is a folder: the save fails
    app, _ = _make(settings=settings)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await _pick_theme(pilot, app, "3")
        await wait_until(pilot, lambda: bool(rows(app, ErrorRow)))
        assert len(rows(app, ErrorRow)) == 1 and _notices(app) == []  # the line says why it was not saved
        assert settings.path.is_dir()
        assert theme.current() == "light" and app.theme == "textual-light"
        assert LIGHT["BRAND"] in drawn(app.welcome) and not drawn(app.welcome) & palette("dark")


def _on_screen(app: ChatApp, widget: Widget) -> list[Segment]:
    """The segments of the composed screen where the widget stands, its scrollbars with it."""
    region = widget.region
    strips = app.screen._compositor.render_strips()
    return [segment for strip in strips[region.y:region.bottom] for segment in strip.crop(region.x, region.right)]


async def test_in_light_a_tall_plan_draws_its_scrollbar_on_the_terminals_background(tmp_path: Path) -> None:
    tall = "\n\n".join(f"Step {n} of the plan." for n in range(30))
    app, orch = _make([_plan(tall)], settings=_settings(tmp_path, {"theme": "light"}))
    async with app.run_test(size=TALL) as pilot:
        holder = await _markdown_in(pilot, app, orch, "plan approval", tall)
        await pilot.pause()
        shown = _on_screen(app, holder.parent)
        assert not [s.text for s in shown if s.style and s.style.bgcolor and s.style.bgcolor.triplet]
        thumb = {s.style.color.triplet.hex.upper() for s in shown if s.text.strip() and set(s.text) <= set("▁▂▃▄▅▆▇█")}
        assert thumb == {LIGHT["SCROLLBAR"]}


async def test_in_light_a_matching_bracket_in_the_approvals_text_box_reads(tmp_path: Path) -> None:
    ask = dataclasses.replace(APPROVAL, can_edit_input=True, edit_text="f(x)")
    app, _ = _make([[TurnStarted("t1"), ask]], settings=_settings(tmp_path, {"theme": "light"}))
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"go", "enter")
        await wait_until(pilot, lambda: app.approval.is_open)
        await pilot.press("e")
        await wait_until(pilot, lambda: app.approval.stage == "edit" and app.approval.editor.display)
        app.approval.editor.cursor_blink = False
        app.approval.editor.move_cursor((0, 1))  # on "(": its ")" is marked
        await pilot.pause()
        [bracket] = [s for s in segments(app.approval.editor) if s.text == ")"]
        assert bracket.style.bgcolor.triplet.hex.upper() == LIGHT["USER_BG"]
        assert contrast(bracket.style.color.triplet.hex, LIGHT["USER_BG"]) >= 4.5


# --- the limit: long code blocks, and a save that fails --------------------------------------------------------------


async def test_a_long_code_block_counts_toward_the_limit_though_it_is_one_widget(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A code block is worked out again line by line when restyled: twelve answers of 400 lines each were a hundred
    widgets and blocked the window for a second."""
    settings = _settings(tmp_path, None)
    app, _ = _make(settings=settings)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        code = "```python\n" + "".join(f"print({n})\n" for n in range(40)) + "```\n"
        await app.transcript.add_rows([AssistantRow(None, text="Here.\n\n" + code)])
        await wait_until(pilot, lambda: bool(app.query("MarkdownFence")))
        await pilot.press(*"/config", "enter")
        await wait_until(pilot, lambda: app.choice.is_open and app.choice.purpose == CONFIG)
        widgets = app._widget_count()
        monkeypatch.setattr(chat_app, "THEME_SWITCH_MOST_WIDGETS", widgets)  # by its widgets alone the theme goes on
        assert app._restyle_cost() == widgets + 40 // chat_app.THEME_SWITCH_CODE_LINES > widgets
        await pilot.press("escape")
        await wait_until(pilot, lambda: not app.choice.is_open)
        await _pick_theme(pilot, app, "3")
        await wait_until(pilot, lambda: bool(_notices(app)))
        assert _notices(app) == [SAVED_THEME_LATER.format(value="light")]
        assert theme.current() == "dark" and app.theme == "textual-dark"
        assert json.loads(settings.path.read_text(encoding="utf-8")) == {"theme": "light"}


async def test_over_the_limit_a_theme_that_cannot_be_saved_changes_nothing_and_its_line_says_so(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The line said the theme held for this window and the row showed it, with the window in its old colours."""
    settings = _settings(tmp_path, None)
    settings.path.mkdir(parents=True)  # the settings file is a folder: the save fails
    app, _ = _make(settings=settings)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        monkeypatch.setattr(chat_app, "THEME_SWITCH_MOST_WIDGETS", app._widget_count() - 1)
        before = drawn(app.welcome)
        await _pick_theme(pilot, app, "3")
        await wait_until(pilot, lambda: bool(rows(app, ErrorRow)))
        assert [row.text for row in rows(app, ErrorRow)] == [
            chat_app.THEME_NOT_SAVED_LATER.format(path=settings.path, value="light")]
        assert chat_app.THEME_NOT_SAVED_LATER.format(path="P", value="light") == (
            "abc could not save the light theme in P. The conversation on screen is long, so this window keeps its "
            "colours too: nothing changed.")
        assert _notices(app) == [] and settings.theme is None
        labels = [item.label for item in app.choice.items]
        assert "Theme: Light" not in labels and "Theme: not saved" in labels
        assert theme.current() == "dark" and app.theme == "textual-dark"
        await pilot.pause()
        assert drawn(app.welcome) == before

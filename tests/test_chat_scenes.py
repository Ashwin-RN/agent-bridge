"""The opening scenes (`chat/scene.py`) and their looks (`theme.LOOKS`): every look reads as the palette under it does,
each scene loops and draws again only the rows a frame changes, a scene fits the window or is left out, and the
header's picture follows the look."""

from __future__ import annotations

import itertools
from collections.abc import Iterator

import pytest
from test_chat_themes import BACKGROUNDS, MARKS, TEXT_COLOURS, WHITE, contrast
from textual import constants as textual_constants
from textual.app import App, ComposeResult

from agent_bridge.chat import scene, theme
from agent_bridge.chat.transcript import WelcomeBox

BLACKS = ("#000000", "#0C0C0C")  # the terminal's black, and Windows Terminal's near-black


@pytest.fixture(autouse=True)
def _no_look() -> Iterator[None]:
    yield
    theme.use_look(None)
    theme.use(theme.DEFAULT_THEME)


def _colours() -> dict[str, str]:
    return {name: getattr(theme, name) for name in TEXT_COLOURS + MARKS + BACKGROUNDS}


# --- the looks ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("look", list(theme.LOOKS))
def test_each_look_over_light_reads_on_white_and_on_every_pale_background(look: str) -> None:
    assert theme.use_look(look) and theme.use("light")
    found = _colours()
    for name in TEXT_COLOURS:
        assert contrast(found[name], WHITE) >= 4.5, name
    for name in MARKS:
        assert contrast(found[name], WHITE) >= 3, name
    for name in BACKGROUNDS:
        assert found[name] != WHITE and contrast(found[name], WHITE) < 2, name
    for text, ground in itertools.product(TEXT_COLOURS, BACKGROUNDS):
        assert contrast(found[text], found[ground]) >= 4.5, (text, ground)


@pytest.mark.parametrize("look", list(theme.LOOKS))
def test_each_look_over_dark_reads_on_black_and_behind_a_message_or_a_diff(look: str) -> None:
    assert theme.use_look(look) and theme.use("dark")
    found = _colours()
    for name, black in itertools.product(TEXT_COLOURS, BLACKS):
        assert contrast(found[name], black) >= 4.5, (name, black)
    for name in ("TEXT", "DIM", "BRAND", "ACCENT", "SUCCESS", "ERROR"):
        assert contrast(found[name], found["USER_BG"]) >= 4.5, name
    for ground in ("DIFF_ADDED_BG", "DIFF_REMOVED_BG", "DIFF_ADDED_WORD", "DIFF_REMOVED_WORD"):
        assert contrast(found["TEXT"], found[ground]) >= 4.5, ground


def test_a_look_goes_over_the_theme_in_use_and_comes_off_whole() -> None:
    dark = _colours()
    assert theme.use_look("golden")
    assert theme.BRAND == theme.LOOKS["golden"].dark["BRAND"] and theme.METER_FILL == theme.ACCENT
    assert theme.WORKING_FRAMES == theme.FAMILY_FRAMES["meadow"]
    assert theme.use("light") and theme.BRAND == theme.LOOKS["golden"].light["BRAND"]
    assert theme.use("dark") and theme.use_look(None)
    assert _colours() == dark and theme.WORKING_FRAMES == theme.MARK_FRAMES
    assert not theme.use_look("no such look") and theme.look() is None


def test_auto_takes_the_look_of_the_hour_the_window_opens() -> None:
    by_hour = [theme.auto_look(hour) for hour in range(24)]
    assert set(by_hour) <= set(theme.LOOKS)
    for start, look in theme.AUTO_HOURS:
        assert by_hour[start] == look


# --- the scenes ---------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("look", list(theme.LOOKS))
def test_each_scene_loops_back_to_its_first_frame(look: str) -> None:
    found = scene.art(look)
    pixels = bytearray(found.first)
    seen = set()
    for frame in range(1, len(found.changes) + 1):
        for place, value in found.changes[frame % len(found.changes)]:
            pixels[place] = value
        seen.add(bytes(pixels))
    assert bytes(pixels) == found.first and len(seen) > 1
    assert max(len(change) for change in found.changes) < found.width * found.height // 10


class _One(App[None]):
    def __init__(self, look: str) -> None:
        super().__init__()
        self.look = look
        self.view: scene.SceneView | None = None

    def compose(self) -> ComposeResult:
        self.view = scene.SceneView(self.look)
        yield self.view


async def test_a_frame_draws_again_only_the_rows_it_changes() -> None:
    app = _One("golden")
    async with app.run_test(size=(110, 40)) as pilot:
        view = app.view
        assert view is not None
        view.stop()
        await pilot.pause()
        drawn: list[int] = []
        draw = view.render_line
        view.render_line = lambda y: (drawn.append(y), draw(y))[1]  # type: ignore[method-assign]
        view.moving = True
        view.step()
        await pilot.pause()
        width = view.art.width
        changed = {place // width // 2 for place, _ in view.art.changes[view.frame]}
        assert drawn and set(drawn) <= changed


@pytest.mark.parametrize(("size", "shows"), [((300, 40), True), ((110, 40), True), ((80, 40), True), ((57, 40), False),
                                             ((110, 31), False)])
async def test_a_scene_fills_the_width_or_is_left_out_by_the_window(size: tuple[int, int], shows: bool) -> None:
    app = _One("violet")
    async with app.run_test(size=size) as pilot:
        await pilot.pause()
        view = app.view
        assert view is not None
        assert view.size.height == (view.art.height // 2 if shows else 0)
        if shows:
            line = "".join(segment.text for segment in view.render_line(0))
            assert line == scene.HALF * view.size.width  # edge to edge, at any width


def test_a_scene_wider_than_its_art_runs_the_art_on_past_each_edge() -> None:
    xs = scene.columns_of(10, 5, 16)
    assert xs[3:13] == tuple(range(10))  # the art whole, in the middle
    assert xs[:3] == (2, 1, 0) and xs[13:] == (9, 8, 7)  # turned round at each edge, so it runs on without a seam


async def test_a_cut_scene_keeps_its_middle_of_interest() -> None:
    app = _One("golden")
    async with app.run_test(size=(80, 40)) as pilot:
        await pilot.pause()
        view = app.view
        assert view is not None
        xs = view._columns_now()
        assert xs is not None and len(xs) == view.size.width
        focus = scene.FOCUS["meadow"] + (view.art.width - scene.MIDDLE) // 2
        if view.art.width > len(xs):  # cut: the focus in the middle of what shows
            assert abs(xs[len(xs) // 2] - focus) <= 1
        else:  # the art whole, in the middle
            assert xs[(len(xs) - view.art.width) // 2] == 0


async def test_a_stopped_scene_draws_no_more_frames() -> None:
    app = _One("sakura")
    async with app.run_test(size=(110, 40)) as pilot:
        view = app.view
        assert view is not None
        await pilot.pause(scene.FRAME_SECONDS * 4)
        assert view.frames > 0
        view.stop()
        frames = view.frames
        await pilot.pause(scene.FRAME_SECONDS * 4)
        assert view.frames == frames and not view.moving


# --- the header's picture -----------------------------------------------------------------------------------------


class _Header(App[None]):
    def compose(self) -> ComposeResult:
        yield WelcomeBox()


@pytest.mark.parametrize("look", list(theme.LOOKS))
async def test_the_header_shows_the_looks_picture_in_its_colours_and_the_mark_with_none(look: str) -> None:
    app = _Header()
    async with app.run_test(size=(80, 10)) as pilot:
        box = app.query_one(WelcomeBox)
        box.show({"version": "1", "model": "m", "agent": "Claude Code", "folder": "~/x"})
        await pilot.pause()
        text = box.render().plain  # type: ignore[union-attr]
        assert theme.MARK[0] in text
        theme.use_look(look)
        box.redraw()
        text = box.render().plain  # type: ignore[union-attr]
        assert not all(line in text for line in theme.MARK) and "abc" in text and "~/x" in text
        colours = {str(span.style).split(" on ")[0].upper() for span in box.render().spans}  # type: ignore[union-attr]
        own = theme.LOOKS[look].marks_light if theme.current() == "light" else theme.LOOKS[look].marks_dark
        assert own.get("a", theme.BRAND).upper() in colours


@pytest.mark.parametrize("family", list(theme.FAMILY_FRAMES))
def test_each_familys_working_glyphs_are_plain_and_one_cell_wide(family: str) -> None:
    import unicodedata

    from test_chat_plain_glyphs import _emoji

    frames = theme.FAMILY_FRAMES[family]
    assert len(set(frames)) >= 3
    assert not {glyph for glyph in frames if ord(glyph) in _emoji()}
    assert all(len(glyph) == 1 and unicodedata.east_asian_width(glyph) in ("N", "Na", "A") for glyph in frames)


# --- the scene in the window --------------------------------------------------------------------------------------

BIG = (120, 40)


def _window(tmp_path, saved: dict | None = None, *, hour: int = 18, monkeypatch=None, turns=None):  # noqa: ANN001
    import json

    from test_chat_app import ready

    from agent_bridge.chat import app as chat_app
    from agent_bridge.chat.app import ChatApp
    from agent_bridge.chat.contract import SessionOptions
    from agent_bridge.chat.scripted import ScriptedOrchestrator
    from agent_bridge.chat.settings import load_settings

    path = tmp_path / "config.json"
    if saved is not None:
        path.write_text(json.dumps(saved), encoding="utf-8")
    if monkeypatch is not None:
        monkeypatch.setattr(chat_app, "scene_hour", lambda: hour)
        monkeypatch.setattr(textual_constants, "COLOR_SYSTEM", "truecolor")  # a terminal with 24-bit colour
    orch = ScriptedOrchestrator(ready(), turns or [])
    return ChatApp(orch, SessionOptions(cwd="/work"), tick=0.02, settings=load_settings(path),
                   agent_names=("codex", "scripted")), orch


async def _scene_up(pilot, app) -> None:  # noqa: ANN001
    from test_chat_app import wait_until

    await wait_until(pilot, lambda: app.scene_view is not None and app.scene_view.frames > 2)


@pytest.mark.parametrize(("hour", "look"), [(7, "sakura"), (18, "golden"), (23, "violet"), (3, "violet")])
async def test_a_new_window_plays_the_scene_of_the_hour_above_the_header(tmp_path, monkeypatch, hour, look) -> None:  # noqa: ANN001
    app, _ = _window(tmp_path, hour=hour, monkeypatch=monkeypatch)
    async with app.run_test(size=BIG) as pilot:
        await _scene_up(pilot, app)
        assert app.scene_view.look == look and theme.look() == look
        rows = app.transcript.rows()
        assert rows.index(app.scene_view) == rows.index(app.welcome) - 1
        assert theme.MARK[0] not in app.welcome.render().plain


async def test_the_first_key_stops_the_scene_and_it_stays_as_a_still(tmp_path, monkeypatch) -> None:  # noqa: ANN001
    app, _ = _window(tmp_path, monkeypatch=monkeypatch)
    async with app.run_test(size=BIG) as pilot:
        await _scene_up(pilot, app)
        await pilot.press("h")
        frames = app.scene_view.frames
        await pilot.pause(0.3)
        assert app.scene_over and not app.scene_view.moving and app.scene_view.frames == frames
        assert app.scene_view.size.height == app.scene_view.art.height // 2  # still shown


@pytest.mark.parametrize("saved", [{"scene": "off"}, {"scene": "no-such-scene"}])
async def test_scene_off_keeps_abcs_mark_and_colours_and_an_unknown_one_is_said_once(tmp_path, monkeypatch, saved) -> None:  # noqa: ANN001
    from test_chat_app import wait_until

    from agent_bridge.chat.app import UNKNOWN_SCENE

    app, _ = _window(tmp_path, saved, monkeypatch=monkeypatch)
    async with app.run_test(size=BIG) as pilot:
        await wait_until(pilot, lambda: app.ready is not None)
        await pilot.pause(0.2)
        if saved["scene"] == "off":
            assert app.scene_view is None and theme.look() is None
            assert theme.MARK[0] in app.welcome.render().plain
            assert theme.BRAND == theme.THEMES["dark"].colours["BRAND"]
        else:
            assert theme.look() == "golden"  # the default, auto, at six in the evening
            text = "\n".join(row.render().plain for row in app.transcript.rows() if hasattr(row, "render"))
            assert text.count(UNKNOWN_SCENE.format(name="no-such-scene", value=theme.DEFAULT_SCENE)) == 1


async def test_a_terminal_without_24_bit_colour_gets_no_scene(tmp_path, monkeypatch) -> None:  # noqa: ANN001
    from test_chat_app import wait_until

    _window(tmp_path, monkeypatch=monkeypatch)  # for its patches: the hour, and 24-bit colour, taken back below
    monkeypatch.setattr(textual_constants, "COLOR_SYSTEM", "256")
    app2, _ = _window(tmp_path)
    async with app2.run_test(size=BIG) as pilot:
        await wait_until(pilot, lambda: app2.ready is not None)
        await pilot.pause(0.2)
        assert app2.console.color_system != "truecolor" and app2.scene_view is None


async def test_a_window_too_small_as_it_opens_gets_no_scene(tmp_path, monkeypatch) -> None:  # noqa: ANN001
    from test_chat_app import wait_until

    app, _ = _window(tmp_path, monkeypatch=monkeypatch)
    async with app.run_test(size=(100, 30)) as pilot:
        await wait_until(pilot, lambda: app.ready is not None)
        await pilot.pause(0.2)
        assert app.scene_view is None and theme.look() == "golden"  # the colours and the picture still


async def test_a_turn_stops_the_scene_and_draws_the_strip_while_it_runs(tmp_path, monkeypatch) -> None:  # noqa: ANN001
    from agent_bridge.chat.contract import TurnStarted

    app, orch = _window(tmp_path, {"strip": "on"}, monkeypatch=monkeypatch)
    async with app.run_test(size=BIG) as pilot:
        await _scene_up(pilot, app)
        orch.push(TurnStarted("t1"))
        app.busy = True
        app._draw_working()
        await pilot.pause(0.1)
        assert app.scene_over and app.strip.has_class("on")
        drawn = {str(span.style).upper() for span in app.strip.render().spans}  # type: ignore[union-attr]
        assert drawn and drawn <= {c.upper() for c in theme.STRIP}
        assert app.query_one("#prompt-box").has_class("stripped")
        app.busy = False
        app._draw_working()
        await pilot.pause()
        assert not app.strip.has_class("on") and not app.query_one("#prompt-box").has_class("stripped")


async def test_the_strip_turned_off_leaves_the_plain_edge(tmp_path, monkeypatch) -> None:  # noqa: ANN001
    app, _ = _window(tmp_path, {"strip": "off"}, monkeypatch=monkeypatch)
    async with app.run_test(size=BIG) as pilot:
        await _scene_up(pilot, app)
        app.busy = True
        app._draw_working()
        await pilot.pause()
        assert not app.strip.has_class("on") and not app.query_one("#prompt-box").has_class("stripped")


async def test_the_scene_row_saves_a_look_and_puts_its_colours_on_at_once(tmp_path, monkeypatch) -> None:  # noqa: ANN001
    import json

    from test_chat_app import wait_until

    app, _ = _window(tmp_path, monkeypatch=monkeypatch)
    async with app.run_test(size=BIG) as pilot:
        await wait_until(pilot, lambda: app.ready is not None)
        await app._config_pick("scene", "aurora")
        await wait_until(pilot, lambda: theme.look() == "aurora")
        assert json.loads((tmp_path / "config.json").read_text(encoding="utf-8")) == {"scene": "aurora"}
        assert theme.BRAND == theme.LOOKS["aurora"].dark["BRAND"]


@pytest.mark.parametrize(("saved", "hour", "look"), [("cabin", 7, "cabin-dawn"), ("cabin", 12, "cabin-day"),
                                                     ("cabin", 22, "cabin-night"), ("desert", 12, "desert-day"),
                                                     ("desert", 18, "desert-twilight"), ("desert", 2, "desert-night")])
async def test_a_scene_of_the_time_of_day_opens_on_the_picture_of_the_hour(tmp_path, monkeypatch, saved, hour,  # noqa: ANN001
                                                                           look) -> None:
    app, _ = _window(tmp_path, {"scene": saved}, hour=hour, monkeypatch=monkeypatch)
    async with app.run_test(size=BIG) as pilot:
        await _scene_up(pilot, app)
        assert app.scene_view.look == look and theme.look() == look
        assert theme.BRAND == theme.LOOKS[look].dark["BRAND"] or theme.BRAND == theme.LOOKS[look].light["BRAND"]


async def test_the_scene_row_lists_the_scenes_of_the_time_of_day_and_not_their_pictures(tmp_path, monkeypatch) -> None:  # noqa: ANN001
    app, _ = _window(tmp_path, monkeypatch=monkeypatch)
    async with app.run_test(size=BIG):
        row = next(row for row in app._config_rows() if row.key == ("scene",))
        offered = [choice.id for choice in row.choices]
        for cycle in theme.CYCLES:
            assert cycle in offered
        for key, look in theme.LOOKS.items():
            assert (key in offered) == look.listed
        assert offered[-1] == theme.OFF


@pytest.mark.parametrize("size", [BIG, (80, 40)])
async def test_every_row_of_a_scene_is_drawn_as_the_window_opens_even_one_no_frame_changes(tmp_path, monkeypatch,  # noqa: ANN001
                                                                                          size) -> None:
    shown: dict[int, str] = {}  # what the screen was last given for each row
    draw = scene.SceneView.render_line

    def watched(self, y: int):  # noqa: ANN001, ANN202
        strip = draw(self, y)
        shown[y] = "".join(segment.text for segment in strip)
        return strip

    monkeypatch.setattr(scene.SceneView, "render_line", watched)
    app, _ = _window(tmp_path, {"scene": "desert"}, hour=22, monkeypatch=monkeypatch)  # sand no frame changes
    async with app.run_test(size=size) as pilot:
        await _scene_up(pilot, app)
        await pilot.press("x")
        await pilot.pause()
        assert not app.scene_view.moving
        rows = app.scene_view.art.height // 2
        assert [y for y in range(rows) if scene.HALF not in shown.get(y, "")] == []


async def test_the_prompts_rules_and_cursor_take_the_scenes_main_colour(tmp_path, monkeypatch) -> None:
    from test_chat_app import wait_until

    app, _ = _window(tmp_path, {"scene": "fjord"}, monkeypatch=monkeypatch)
    async with app.run_test(size=BIG) as pilot:
        await wait_until(pilot, lambda: app.ready is not None)
        await pilot.press("x")  # a character under the cursor's block would be the next one: the box ends in a space
        await pilot.pause()
        brand = theme.LOOKS["fjord"].dark["BRAND"].lower()
        strips = app.screen._compositor.render_strips()
        box = app.query_one("#prompt-box").region
        rule = [segment for segment in strips[box.y].crop(box.x, box.right) if segment.text.strip()]
        assert rule and all(segment.style.color.triplet.hex == brand for segment in rule)  # type: ignore[union-attr]
        x, y = app.prompt.cursor_screen_offset
        [cell] = [segment for segment in strips[y].crop(x, x + 1) if segment.text]
        assert cell.style.bgcolor.triplet.hex == brand  # type: ignore[union-attr]


async def test_with_nothing_saved_there_is_no_strip_while_abc_works(tmp_path, monkeypatch) -> None:  # noqa: ANN001
    app, orch = _window(tmp_path, monkeypatch=monkeypatch)
    async with app.run_test(size=BIG) as pilot:
        await _scene_up(pilot, app)
        app.busy = True
        app._draw_working()
        await pilot.pause()
        assert app.scene_over is not None and not app.strip.has_class("on")
        assert not app.query_one("#prompt-box").has_class("stripped")

"""What the last review of the phase found, each with the input that showed it.

Images: a mark with more digits than abc ever gives is plain text (one of thousands of digits, once in the prompt
history, stopped every later start); a number the window gives an image stands in no text it can recall; a pasted
`file://` URL that does not parse stays text.

The `/mcp` guard: characters that show nothing hide no `/mcp` line however many stand in it and wherever.

Settings: a mode saved for agy that abc does not know to ask before it acts never starts a window.

The clipboard is a stand-in everywhere, and no test starts a real CLI.
"""

from __future__ import annotations

import itertools
import json
import time
from pathlib import Path
from typing import Any

import pytest
from test_chat_app import SIZE, make, started, wait_until
from test_chat_images import IMAGES, TURN, _marks, last_send, picture
from textual import events

from agent_bridge.chat import cli, clipboard, images, mcp_edit
from agent_bridge.chat import settings as settings_mod
from agent_bridge.chat.history import History, default_history_path
from agent_bridge.chat.settings import load_settings


@pytest.fixture(autouse=True)
def _no_real_clipboard(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test may read the real clipboard: it is the owner's."""

    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a test reached the real clipboard")

    monkeypatch.setattr(clipboard, "read_image", refuse)
    monkeypatch.setattr(clipboard, "Win32Clipboard", refuse)


# --- image marks ------------------------------------------------------------------------------------------------------

HUGE = "[Image #" + "9" * 4301 + "]"  # more digits than Python turns into a number without being asked to


def test_a_mark_with_more_digits_than_abc_gives_is_plain_text() -> None:
    assert images.numbers_in(f"a {HUGE} b [Image #2]") == [2]
    assert images.first_number([HUGE, "[Image #4]"]) == 5
    ten = "[Image #1234567890]"
    assert images.numbers_in(ten) == [] and images.without_marks(f"x {ten} y") == f"x {ten} y"
    assert images.MARK_BEFORE.search(ten) is None and images.MARK_AFTER.search(ten) is None
    nine = "[Image #123456789]"
    assert images.numbers_in(nine) == [123456789] and images.without_marks(f"x {nine} y") == "x y"
    assert images.MARK_BEFORE.search(nine) is not None and images.MARK_AFTER.search(nine) is not None


async def test_a_window_starts_and_sends_with_a_history_that_holds_a_mark_of_thousands_of_digits() -> None:
    History(default_history_path()).add(f"look {HUGE}")
    app, orch = make([TURN], caps=IMAGES)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        app.clipboard_reader = lambda: picture(1)
        await pilot.press("alt+v")
        await wait_until(pilot, lambda: len(_marks(app)) == 1)
        assert app.prompt.text == "[Image #1]"
        await pilot.press("ctrl+u", "up")
        assert app.prompt.text == f"look {HUGE}"
        await pilot.press("enter")
        await wait_until(pilot, lambda: bool(orch.called("send")))
        assert last_send(orch) == (f"look {HUGE}", ())


@pytest.mark.parametrize("earlier", [
    ["see [Image #999998]"],
    ["see [Image #999999]"],
    ["see [Image #999999]", "and [Image #1000000]"],  # the window after one that gave 1000000
    ["see [Image #999999]", "and [Image #1000000] [Image #1000001]", "[Image #1000003]"],
    ["[Image #1] [Image #2]", "one typed by hand: [Image #3000000]"],
])
async def test_a_number_given_to_an_image_stands_in_no_text_the_window_can_recall(earlier: list[str]) -> None:
    history = History(default_history_path())
    for text in earlier:
        history.add(text)
    recalled = {number for text in earlier for number in images.numbers_in(text)}
    app, orch = make([TURN], caps=IMAGES)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        app.clipboard_reader = lambda: picture(1)
        await pilot.press("alt+v")
        await wait_until(pilot, lambda: len(_marks(app)) == 1)
        (number,) = images.numbers_in(app.prompt.text)
        assert number not in recalled
        assert app.image_store.get(number) is not None  # the mark in the box is read back as the one given
        await pilot.press("backspace")  # the picture is taken out again
        for _ in earlier:
            await pilot.press("up")
            assert not app.image_store.resolve(app.prompt.text)  # no recalled message carries it


async def test_a_mark_typed_by_hand_and_sent_is_not_the_number_of_a_later_image() -> None:
    app, orch = make([TURN, TURN], caps=IMAGES)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        app.clipboard_reader = lambda: picture(1)
        app.prompt.insert("as in [Image #1] and [Image #2]")
        await pilot.press("enter")
        await wait_until(pilot, lambda: bool(orch.called("send")) and app.turn_id is None)
        assert last_send(orch) == ("as in [Image #1] and [Image #2]", ())
        await pilot.press("alt+v")
        await wait_until(pilot, lambda: len(_marks(app)) == 1)
        assert app.prompt.text == "[Image #3]"
        await pilot.press("backspace", "up")
        assert app.prompt.text == "as in [Image #1] and [Image #2]" and not app.image_store.resolve(app.prompt.text)


def test_a_file_url_that_does_not_parse_names_no_path() -> None:
    assert images.pasted_path("file://[broken/a.png") is None
    assert images.pasted_path("file:///C:/shots/a.png") is not None


async def test_a_pasted_file_url_that_does_not_parse_stays_text() -> None:
    app, _ = make([TURN], caps=IMAGES)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        app.post_message(events.Paste("file://[broken/a.png"))
        await wait_until(pilot, lambda: bool(app.prompt.text))
        assert app.prompt.text == "file://[broken/a.png" and app.event_errors == 0
        await pilot.press("x")
        assert app.prompt.text == "file://[broken/a.pngx"


# --- the /mcp guard: characters that show nothing, more than one of them ---------------------------------------------

UNSEEN = ["\u200b", "\u2060", "\u00ad", "\x7f", "\ufeff", "\x00"]  # format and control characters, drawn as nothing
SECRET = "sk-test-0123456789abcdef"


def _placed(base: str, gaps: tuple[int, ...]) -> str:
    """`base` with one unseen character put in before each of the places `gaps` (a place may be named twice)."""
    out = []
    for at in range(len(base) + 1):
        out.extend(UNSEEN[(at + n) % len(UNSEEN)] for n in range(gaps.count(at)))
        out.append(base[at:at + 1])
    return "".join(out)


def _gaps(places: range, most: int) -> list[tuple[int, ...]]:
    return [gaps for count in range(1, most + 1) for gaps in itertools.combinations_with_replacement(places, count)]


def test_no_placing_of_up_to_three_unseen_characters_hides_an_mcp_line() -> None:
    """The guard read a line twice, with every such character as nothing and with every one as a space: `/m?cp?add`
    reads as `/mcp add` only with the first as nothing and the second as a space, and went to the agent."""
    tail = f"add --env T={SECRET} probe npx"
    spaced, joined = f"/mcp {tail}", f"/mcp{tail}"  # with its space, and with an unseen character in its place
    missed = [repr(text) for gaps in _gaps(range(6), 3) for text in [_placed(spaced, gaps)]
              if mcp_edit.mcp_kind(text) is None]
    # Without the space the line is /mcp add only when one of them stands right after the word.
    missed += [repr(text) for gaps in _gaps(range(5), 3) if 4 in gaps for text in [_placed(joined, gaps)]
               if mcp_edit.mcp_kind(text) is None]
    assert missed == []
    for text in (_placed(spaced, (2, 4)), _placed(joined, (2, 4)), _placed(joined, (1, 3, 4))):
        assert mcp_edit.is_mcp_edit(f"see this\n{text}") and mcp_edit.mcp_kind(f"see this\n{text}") == mcp_edit.MIXED


def test_unseen_characters_hide_no_mcp_line_that_runs_over_a_line_break() -> None:
    z, w = "\u200b", "\u2060"
    for text in (f"/m{z}cp{w}\nadd --env T={SECRET} p npx", f"/{z}\n{w}m{z}cp{w}add --env T={SECRET} p npx",
                 f"{w}/{z}{w}\n\n{z}\n m{z}c{w}p{z}\n{w}add p npx", f"/{z}m{w}c{z}p\n{w}\n{z}add p npx"):
        assert mcp_edit.mcp_kind(text) is not None, repr(text)


def test_another_command_and_a_bare_mcp_stay_free_with_unseen_characters_in_them() -> None:
    """`/mcpadd` and `/mcpx` are other words however they are written, and `/mcp` alone lists the servers."""
    free = ["/mcpadd x", "/mcpx y", "/mcp", "/mc p add x", "/m cp add x", "a/mcp add x"]
    free += [_placed("/mcpadd --env T=1 p npx", gaps) for gaps in _gaps(range(4), 3)]  # none right after the word
    free += [_placed("/mcpx y", gaps) for gaps in _gaps(range(4), 2)]
    free += [_placed("/mcp", gaps) for gaps in _gaps(range(5), 3)]  # nothing that shows comes after it
    free += [f"/mc{z}px y" for z in UNSEEN] + [f"/mcp-{z}x y" for z in UNSEEN] + [f"/mcp_x{z} y" for z in UNSEEN]
    found = [repr(text) for text in free if mcp_edit.mcp_kind(text) is not None]
    assert found == []


def test_the_guard_on_a_long_paste_full_of_unseen_characters_takes_time_in_step_with_its_length() -> None:
    line = "\u200b/\u200bm\u2060c\u200bpx " + "\u200b\u2060" * 40 + " é"
    paste = "\n".join([line] * 6000)
    one = "\u200b" * 400_000 + "/" + "\u2060" * 400_000 + "m\u200bcp" + "\u200b" * 400_000 + "add p npx"
    began = time.perf_counter()
    assert mcp_edit.mcp_kind(paste) is None
    assert mcp_edit.mcp_kind(f"{paste}\n/m\u200bcp\u2060add p npx") == mcp_edit.MIXED
    assert mcp_edit.mcp_kind(one) == mcp_edit.OTHER  # held, and never run: its words are not `/mcp add` as typed
    assert time.perf_counter() - began < 5.0


# --- a mode saved for agy ---------------------------------------------------------------------------------------------


def _saved(tmp_path: Path, content: dict[str, Any]) -> Any:
    path = tmp_path / "config.json"
    path.write_text(json.dumps(content), encoding="utf-8")
    return load_settings(path)


def test_a_mode_saved_for_agy_that_abc_does_not_know_never_starts_a_window(tmp_path: Path) -> None:
    """agy's modes are the ones its session lists, so one that asks nothing has no id abc could name ahead of time:
    a settings file written by hand with such a mode started the window in it, as `--mode` would."""
    saved = _saved(tmp_path, {"agents": {"agy": {"mode": "yolo", "model": "m"}, "codex": {"mode": "yolo"}}})
    args = cli.build_parser().parse_args([])
    assert cli.saved_start(args, saved, "agy", mode=True) == {"model": "m"}
    assert saved.problem == (f"abc left out the mode yolo saved for agy in {saved.path}. abc does not know that mode "
                             "of agy's to ask before it acts, so abc never starts in it from the settings file.")
    assert cli.saved_start(args, saved, "codex", mode=True) == {"mode": "yolo"}  # Codex's modes are its adapter's own
    with pytest.raises(ValueError, match="does not know the mode yolo"):
        saved.save(("agents", "agy", "mode"), "yolo")
    assert cli.saved_start(args, saved, "agy", mode=True) == {"model": "m"}


@pytest.mark.parametrize("mode", ["default", "accept-edits", "auto", "plan"])
def test_the_modes_of_agy_that_ask_or_plan_are_still_saved_and_started_from(tmp_path: Path, mode: str) -> None:
    saved = _saved(tmp_path, {})
    assert saved.save(("agents", "agy", "mode"), mode) is None
    loaded = load_settings(saved.path)
    assert loaded.problem is None
    assert cli.saved_start(cli.build_parser().parse_args([]), loaded, "agy", mode=True) == {"mode": mode}


def test_the_modes_saved_for_agy_are_the_ones_its_adapter_knows_to_ask() -> None:
    from agent_bridge.chat.agy import ASKING_MODES

    assert settings_mod.SAVED_MODES_ONLY == {"agy": ASKING_MODES}


# --- the /mcp question and the command menu ---------------------------------------------------------------------------


async def test_the_command_menu_open_when_the_agent_answers_is_never_answered_as_the_mcp_question() -> None:
    """Down and Enter, meant for the menu a `/` had opened, moved the question from No to Yes and made the change."""
    from test_chat_mcp_command import _make, _notices, _type

    from agent_bridge.chat.app import MCP_CHANGE, MCP_PICKER
    from agent_bridge.chat.contract import McpChangeReady

    app, orch = _make(mcp_hold=True)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await _type(pilot, "/mcp remove probe")
        await wait_until(pilot, lambda: orch.called("prepare_mcp_change"))
        await pilot.press("/")
        await wait_until(pilot, lambda: app.menu.is_open)
        orch.push(McpChangeReady("mcp-1", ("line",)))
        await wait_until(pilot, lambda: app._mcp_stage != "preparing")
        assert MCP_PICKER in _notices(app) and not app.choice.is_open
        assert app.menu.is_open and app.prompt.text == "/"  # the menu is as it was, for the keys meant for it
        await pilot.press("down", "enter")
        await pilot.pause(0.2)
        assert not orch.called("apply_mcp_change")
        assert not (app.choice.is_open and app.choice.purpose == MCP_CHANGE)


# --- Codex: the line about another tier, and a reopened session's history ---------------------------------------------


def _reply_of(steps: list[dict[str, Any]], method: str) -> dict[str, Any]:
    at = next(i for i, st in enumerate(steps) if st["dir"] == "out" and st["msg"].get("method") == method)
    return next(st for st in steps[at:] if st["dir"] == "in" and st["msg"].get("id") == steps[at]["msg"]["id"]
                and "method" not in st["msg"])


async def test_a_session_started_with_resume_on_another_tier_gets_its_history_right_after_session_ready(
        tmp_path: Path) -> None:
    """Composed: `resume` with the `thread/resume` reply on `flex`. The line that names the tier went between
    `SessionReady` and the history (contract rule 11), so the screen took it for the history and sent the message
    from the command line before the conversation was drawn."""
    from test_chat_codex import THREAD, Session, _of
    from test_chat_codex_resume import _resume_steps

    from agent_bridge.chat.codex import FAST_OTHER_TIER
    from agent_bridge.chat.contract import Notice, SessionHistory, SessionReady

    steps = _resume_steps(tmp_path)
    _reply_of(steps, "thread/resume")["msg"]["result"]["serviceTier"] = "flex"
    s = Session(tmp_path, steps)
    await s.start(resume=THREAD)
    got = await s.until(lambda e: isinstance(e, Notice))
    assert [type(e) for e in got[:3]] == [SessionReady, SessionHistory, Notice]
    assert got[0].history_follows and got[0].fast is False
    assert _of(got, Notice) == [Notice(FAST_OTHER_TIER.format(tier="flex", label=got[0].capabilities.fast.label))]
    await s.close()


async def test_a_session_opened_in_the_window_on_another_tier_gets_its_history_right_after_session_ready(
        tmp_path: Path) -> None:
    """Composed: `picker` with the reopened session's `thread/resume` reply on `flex`."""
    from test_chat_codex import Session, _of
    from test_chat_codex_sessions import SAVED, _open_steps

    from agent_bridge.chat.codex import FAST_OTHER_TIER
    from agent_bridge.chat.contract import Notice, SessionHistory, SessionReady

    steps = _open_steps(tmp_path)
    _reply_of(steps, "thread/resume")["msg"]["result"]["serviceTier"] = "flex"
    s = Session(tmp_path, steps)
    await s.ready()
    await s.orch.open_session(SAVED)
    got = await s.until(lambda e: isinstance(e, Notice) and "flex" in e.text)
    at = next(i for i, e in enumerate(got) if isinstance(e, SessionReady) and e.session_id == SAVED)
    assert isinstance(got[at + 1], SessionHistory) and got[at].history_follows
    named = [e for e in got[at:] if isinstance(e, Notice) and "flex" in e.text]
    assert named == [Notice(FAST_OTHER_TIER.format(tier="flex", label=got[at].capabilities.fast.label))]
    assert got.index(named[0]) > at + 1
    await s.close()


async def test_a_fast_reply_that_comes_after_a_model_switch_says_what_is_true_for_the_model_now_in_force(
        tmp_path: Path) -> None:
    """Composed: fast on written for gpt-6.2-sol (its tier `priority`), then a switch to gpt-6.1-terra made to list
    a tier of its own (`turbo`, made up), answered and notified first; the reply to the first call comes last. It
    said fast was on: the thread is on `priority`, which is not the tier the model now in force offers."""
    from test_chat_codex import MARK, Session, _marked, _of, _reply_to
    from test_chat_codex_fast import TERRA, _call, _fast, _notified, _ok, _start

    from agent_bridge.chat.codex import FAST_OTHER_TIER
    from agent_bridge.chat.contract import CallFailed, Notice, StateChanged

    steps = _start()
    models = steps[_reply_to(steps, "model/list")]["msg"]["result"]["data"]
    next(m for m in models if m["id"] == TERRA)["serviceTiers"] = [{"id": "turbo", "name": "Turbo", "description": "3x"}]
    s = Session(tmp_path, steps + [_call(801), _call(802), _ok(802), _notified(None, model=TERRA), _ok(801), MARK])
    await s.ready()
    await s.orch.set_fast(True)
    await s.orch.set_model(TERRA)
    got = await s.until(_marked)
    assert not _of(got, CallFailed)
    assert _fast(got) == [StateChanged(fast=False)]  # the call's one outcome, and it is the truth
    assert _of(got, Notice) == [Notice(FAST_OTHER_TIER.format(tier="priority", label="Turbo"))]
    await s.close()


def test_an_error_reply_to_the_reload_after_an_mcp_change_is_logged_with_its_code_only() -> None:
    """The wire log (a live check's own) kept an error to `config/read` and to the write as its code alone, and one
    to `config/mcpServer/reload`, which may name the server just added, as Codex sent it."""
    from agent_bridge.chat import codex as codex_mod

    logged: list[tuple[str, Any]] = []
    log = codex_mod._hiding_config(lambda direction, msg: logged.append((direction, msg)))
    error = {"code": -32603, "message": f"could not start probe: npx --token {SECRET}", "data": {"env": SECRET}}
    log("out", {"id": 7, "method": codex_mod.MCP_RELOAD})
    log("in", {"id": 7, "error": error})
    log("out", {"id": 8, "method": codex_mod.MCP_RELOAD})
    log("in", {"id": 8, "result": {}})
    assert SECRET not in json.dumps(logged)
    assert logged[1] == ("in", {"id": 7, "error": {"code": -32603, "message": codex_mod.WIRE_HIDDEN}})
    assert logged[3] == ("in", {"id": 8, "result": {}}) and error["message"].endswith(SECRET)  # the message unchanged


# --- a bitmap whose first pixels are its masks ------------------------------------------------------------------------


@pytest.mark.parametrize("pixels", [
    [[(255, 0, 0), (0, 255, 0), (0, 0, 255)]],
    [[(9, 9, 9), (1, 2, 3), (4, 5, 6), (7, 8, 9)], [(255, 0, 0), (0, 255, 0), (0, 0, 255), (5, 5, 5)]],
])
def test_a_bitmap_whose_first_pixels_are_the_bytes_of_its_masks_is_read_as_the_picture_it_is(
        pixels: list[list[tuple[int, int, int]]]) -> None:
    """Red, green and blue pixels first in a 32-bit bitmap with masks in its header are the very bytes of the three
    masks: they were taken for the masks Windows repeats after the header, and the picture was refused. The masks
    are repeated only when the rows still fit behind them."""
    from test_chat_clipboard import BGRA, dib, read_png

    plain = dib(pixels, 32, compression=3, header=124, masks=BGRA)
    assert read_png(clipboard.dib_to_png(plain)) == (2, pixels)
    repeated = plain[:124] + plain[40:52] + plain[124:]  # as Windows writes one: still read past the repeat
    assert read_png(clipboard.dib_to_png(repeated)) == (2, pixels)


# --- Codex: another tier of its own under a model that offers none ----------------------------------------------------


async def test_a_tier_no_model_offers_is_not_shown_as_fast_under_a_model_with_no_tier_and_off_leaves_it(
        tmp_path: Path) -> None:
    """Composed: gpt-6.2-sol lists no tier and the thread starts on `flex`, the slower tier of Codex's config. Any
    tier counted as the faster one left on there: it read as fast, and `/fast off` wrote Codex's default over it."""
    from test_chat_codex import Session, _reply_to
    from test_chat_codex_fast import SETTINGS, SOL, _start

    from agent_bridge.chat.codex import FAST_NONE
    from agent_bridge.chat.contract import Unsupported

    steps = _start([])
    steps[_reply_to(steps, "thread/start")]["msg"]["result"]["serviceTier"] = "flex"
    s = Session(tmp_path, steps)
    ready = await s.ready()
    assert ready.capabilities.fast is None and ready.fast is False
    for on in (False, True):
        with pytest.raises(Unsupported) as refused:
            await s.orch.set_fast(on)
        assert str(refused.value) == FAST_NONE.format(model=SOL)
    await s.close()
    assert s.params(SETTINGS) == []


async def test_the_faster_tier_of_another_model_left_on_under_a_model_with_no_tier_is_still_shown_and_turned_off(
        tmp_path: Path) -> None:
    """Composed: gpt-6.2-sol lists no tier and the thread is on `priority`, which the other models offer."""
    from test_chat_codex import MARK, Session, _marked
    from test_chat_codex_fast import SETTINGS, THREAD, _call, _fast, _notified, _ok, _start

    from agent_bridge.chat.contract import StateChanged

    s = Session(tmp_path, _start([], on=True) + [_call(801), _ok(801), _notified("default"), MARK])
    ready = await s.ready()
    assert ready.capabilities.fast is None and ready.fast is True
    await s.orch.set_fast(False)
    got = await s.until(_marked)
    assert _fast(got) == [StateChanged(fast=False)]
    assert s.params(SETTINGS) == [{"threadId": THREAD, "serviceTier": "default"}]
    await s.close()


# --- a second pass over the fixes above -------------------------------------------------------------------------------

SEPARATORS = [chr(code) for code in (0x1C, 0x1D, 0x1E, 0x1F)]  # control characters Python calls whitespace


@pytest.mark.parametrize("ch", SEPARATORS)
def test_an_information_separator_inside_the_command_hides_no_mcp_line(ch: str) -> None:
    """A terminal draws these four as nothing, and Python reads them as whitespace (three of them as line breaks):
    `/m?cp add` with one in the word was another word to the guard, and went to the agent."""
    tail = f"add --env T={SECRET} p npx"
    for text in (f"/m{ch}cp {tail}", f"/mc{ch}p {tail}", f"/{ch}m{ch}c{ch}p{ch}{tail}", f"/m{ch}cp\n{tail}",
                 f"see this\n/m{ch}c\u200bp {tail}"):
        assert mcp_edit.mcp_kind(text) is not None, repr(text)
    for text in (f"/mcpx{ch} y", f"/mc{ch}px y", f"/mcp{ch}", f"a{ch}b / c", f"/m{ch}cpadd x"):
        assert mcp_edit.mcp_kind(text) is None, repr(text)


@pytest.mark.parametrize("url", ["file:///1:/a.png", "file:///1|/a.png"])
def test_a_file_url_windows_cannot_turn_into_a_path_names_no_path(url: str) -> None:
    assert images.pasted_path(url) is None


async def test_a_pasted_file_url_windows_cannot_turn_into_a_path_stays_text() -> None:
    app, _ = make([TURN], caps=IMAGES)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        app.post_message(events.Paste("file:///1:/a.png"))
        await wait_until(pilot, lambda: bool(app.prompt.text))
        assert app.prompt.text == "file:///1:/a.png" and app.event_errors == 0


async def test_an_image_pasted_while_the_message_from_the_command_line_waits_gets_no_number_that_stands_in_it(
) -> None:
    """The message waits for a reopened session's history to be drawn, and goes by itself: with `[Image #1]` written
    in it, a picture pasted meanwhile was numbered 1 and went with it."""
    app, orch = make([TURN], caps=IMAGES)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        app._first_message = "look at [Image #1] and [Image #2]"  # still waiting for the history
        app.clipboard_reader = lambda: picture(1)
        await pilot.press("alt+v")
        await wait_until(pilot, lambda: len(_marks(app)) == 1)
        assert app.prompt.text == "[Image #3]"
        assert not app.image_store.resolve(app._first_message)


async def test_the_other_tier_is_named_after_the_last_of_two_fast_calls_when_that_one_fails(tmp_path: Path) -> None:
    """Composed: on and off written for gpt-6.2-sol, then a switch to gpt-6.1-terra made to list `turbo`, answered
    first; on is confirmed (the thread is on `priority`, not the tier the model in force offers) and off refused.
    The line waited for the last call, and a call that failed never said it."""
    from test_chat_codex import MARK, Session, _marked, _of, _reply_to
    from test_chat_codex_fast import TERRA, _call, _fast, _notified, _ok, _refused, _start

    from agent_bridge.chat.codex import FAST_OTHER_TIER
    from agent_bridge.chat.contract import CallFailed, Notice, StateChanged

    steps = _start()
    models = steps[_reply_to(steps, "model/list")]["msg"]["result"]["data"]
    next(m for m in models if m["id"] == TERRA)["serviceTiers"] = [{"id": "turbo", "name": "Turbo", "description": "3x"}]
    s = Session(tmp_path, steps + [_call(801), _call(802), _call(803), _ok(803), _notified(None, model=TERRA),
                                   _ok(801), _refused(802, "not now"), MARK])
    await s.ready()
    await s.orch.set_fast(True)
    await s.orch.set_fast(False)
    await s.orch.set_model(TERRA)
    got = await s.until(_marked)
    assert _fast(got) == [StateChanged(fast=False)] and len(_of(got, CallFailed)) == 1
    assert _of(got, Notice) == [Notice(FAST_OTHER_TIER.format(tier="priority", label="Turbo"))]
    await s.close()


async def test_another_tier_of_codexs_under_a_model_with_no_tier_is_named_once(tmp_path: Path) -> None:
    """Composed: gpt-6.2-sol lists no tier and the thread starts on `flex`. It is not fast, and nothing said so."""
    from test_chat_codex import MARK, Session, _marked, _of, _reply_to
    from test_chat_codex_fast import SOL, _notified, _start

    from agent_bridge.chat.codex import FAST_OTHER_NONE
    from agent_bridge.chat.contract import Notice

    steps = _start([])
    steps[_reply_to(steps, "thread/start")]["msg"]["result"]["serviceTier"] = "flex"
    s = Session(tmp_path, steps + [_notified("flex"), MARK])
    assert (await s.ready()).fast is False
    got = await s.until(_marked)
    assert _of(got, Notice) == [Notice(FAST_OTHER_NONE.format(tier="flex", model=SOL))]
    assert FAST_OTHER_NONE.format(tier="flex", model=SOL) == (
        "Codex is on its flex service tier. The model gpt-6.2-sol offers no faster tier, so /fast leaves it as it is.")
    await s.close()


# --- what the last readers of the phase found -------------------------------------------------------------------------


@pytest.mark.parametrize("text", [
    "\\/server/share/x.png", "/\\server\\share\\x.png", '"\\/server/share/x.png"', "\\/.\\C:\\shots\\x.png",
    "/\\?\\C:\\shots\\x.png", "file://localhost/\\/server/share/x.png", "file:///\\/server/share/x.png",
])
def test_a_pasted_path_on_another_machine_written_with_both_slashes_names_no_path(text: str) -> None:
    """Windows reads `\\/server/share` and `/\\server\\share` as `\\\\server\\share`: only the two spellings with one
    kind of slash were refused, and the others were opened, so Windows signed in to the server named."""
    assert images.pasted_path(text) is None
    assert images.pasted_path("\\shots\\x.png") == "\\shots\\x.png"  # one slash: this machine's own drive
    assert images.pasted_path("/home/me/x.png") == "/home/me/x.png"


async def test_a_pasted_path_with_both_slashes_stays_text_and_no_file_is_looked_for(
        monkeypatch: pytest.MonkeyPatch) -> None:
    looked: list[str] = []
    monkeypatch.setattr(images, "read_file", lambda path: looked.append(path))
    app, _ = make([TURN], caps=IMAGES)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        app.post_message(events.Paste("\\/server/share/x.png"))
        await wait_until(pilot, lambda: bool(app.prompt.text))
        await pilot.pause(0.1)
        assert app.prompt.text == "\\/server/share/x.png" and looked == []


async def test_another_tier_codex_reports_before_the_session_is_ready_is_still_named_once_it_is(
        tmp_path: Path) -> None:
    """Composed: `resume_steer` reopened in plan mode on `flex`, with Codex's `thread/settings/updated` (flex) after
    abc's own settings update and before the history's reply. The tier was noted as said while nothing could be
    said yet, so the line never came."""
    from test_chat_codex import THREAD, Session, _of, _steps
    from test_chat_codex_fast import _notified
    from test_chat_codex_resume import TURNS_LIST, _at, _call, _here, _method, _reply

    from agent_bridge.chat.codex import FAST_OTHER_TIER
    from agent_bridge.chat.contract import Notice, SessionHistory, SessionReady

    steps = _here(_steps("resume_steer"), tmp_path)
    result = _reply(steps, "thread/resume")["msg"]["result"]
    result["collaborationMode"]["mode"] = "plan"
    result["serviceTier"] = "flex"
    update = _call(_steps("settings_switch"), "thread/settings/update")
    for step in update:
        step["msg"]["id"] = 7002
    at = _at(steps, _method(TURNS_LIST))
    s = Session(tmp_path, steps[:at] + update + [_notified("flex")] + steps[at:])
    await s.start(resume=THREAD)
    got = await s.until(lambda e: isinstance(e, Notice) and "flex" in e.text)
    assert s.records("mismatch") == []
    kinds = [type(e) for e in got]
    assert kinds[:2] == [SessionReady, SessionHistory]  # the history still right behind it
    label = got[0].capabilities.fast.label
    assert [e for e in _of(got, Notice) if "flex" in e.text] == [Notice(FAST_OTHER_TIER.format(tier="flex", label=label))]
    await s.close()

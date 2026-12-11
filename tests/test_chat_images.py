"""Images in the prompt box: a mark in the text, the image in the window's store, the paste keys, a pasted path, and
what a message carries when it reaches the route; then the Claude Code and Codex routes refusing an image held in
memory that is empty or too large.

The screen tests run headless against `ScriptedOrchestrator`. The clipboard is always a stand-in: an autouse fixture
makes the real reader fail the test, and each test that presses the key gives the window its own reader. The route
tests play recordings through the stand-in scripts; no agent CLI starts.

Where a test checks that a message keeps its image while it waits somewhere (the prompt box, the queue, a message
going into the turn, the draft kept while the history is walked), it first makes the store drop every image no
waiting text marks (`crowd`), so the image is still there only because the place it waits in holds its mark.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
from pathlib import Path
from typing import Any

import pytest
from test_chat_app import CAPS, SIZE, make, plain, ready, rows, started, wait_until
from test_chat_claude import Session as ClaudeSession
from test_chat_claude import _ready as claude_ready
from test_chat_codex import RIVERS
from test_chat_codex import Session as CodexSession
from textual import events

from agent_bridge.chat import agy, claude, clipboard, codex, images, theme
from agent_bridge.chat.app import ChatApp
from agent_bridge.chat.contract import (
    MAX_IMAGE_BYTES,
    MAX_MESSAGE_IMAGE_BYTES,
    Busy,
    ImageAttachment,
    McpChange,
    Notice,
    OrchestratorError,
    SessionEnded,
    SessionOptions,
    SteerReturned,
    TurnEnded,
    TurnStarted,
)
from agent_bridge.chat.history import History, default_history_path
from agent_bridge.chat.scripted import NEW, Call, ScriptedOrchestrator
from agent_bridge.chat.transcript import ErrorRow, NoticeRow, UserRow

IMAGES = dataclasses.replace(CAPS, images=True)
STEERING = dataclasses.replace(IMAGES, steer=True)
SWITCHING = dataclasses.replace(IMAGES, sessions=True)
TURN = [TurnStarted("t1"), TurnEnded("t1")]  # with delay=30 the turn runs until the test ends
LATER = [TurnStarted("t2"), TurnEnded("t2")]


def picture(n: int, size: int = 0) -> ImageAttachment:
    return ImageAttachment(data=(b"picture %d " % n).ljust(size, b"x"), media_type="image/png")


@pytest.fixture(autouse=True)
def _no_real_clipboard(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test may read the real clipboard: it is the owner's."""

    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a test reached the real clipboard")

    monkeypatch.setattr(clipboard, "read_image", refuse)
    monkeypatch.setattr(clipboard, "Win32Clipboard", refuse)


def _marks(app: ChatApp) -> list[int]:
    return images.numbers_in(app.prompt.text)


async def paste(pilot, app: ChatApp, image: ImageAttachment, key: str = "alt+v") -> None:
    """The paste-image key with `image` in the stand-in clipboard; waits for its mark."""
    app.clipboard_reader = lambda: image
    count = len(_marks(app))
    await pilot.press(key)
    await wait_until(pilot, lambda: len(_marks(app)) == count + 1)


async def type_text(pilot, text: str) -> None:
    await pilot.press(*["space" if ch == " " else ch for ch in text])


def crowd(app: ChatApp) -> None:
    """As many new images as the store holds: every image no waiting text marks is dropped to make room."""
    for n in range(images.MAX_HELD):
        assert app.image_store.add(picture(100 + n), app._waiting_texts()) is not None


def last_send(orch: ScriptedOrchestrator) -> tuple[Any, ...]:
    return orch.called("send")[-1].args


def lines(app: ChatApp, kind: type) -> list[str]:
    """The lines of the rows of `kind`, without the mark each row starts with."""
    if kind is ErrorRow:
        return [row.text for row in rows(app, kind)]
    return [plain(row)[len(f"  {theme.RESULT}  "):] for row in rows(app, kind)]


def _refuse_once(orch: ScriptedOrchestrator, error: Exception) -> None:
    send = orch.send
    refused: list[str] = []

    async def first_refused(text: str, attachments: Any = ()) -> None:
        if not refused:
            refused.append(text)
            raise error
        await send(text, attachments)

    orch.send = first_refused  # type: ignore[method-assign]


# --- the store and the marks ------------------------------------------------------------------------------------------


def test_marks_resolve_to_their_images_in_the_order_the_marks_stand() -> None:
    store = images.ImageStore()
    one, two = store.add(picture(1)), store.add(picture(2))
    assert (one, two) == (1, 2)
    assert store.resolve("[Image #2] then [Image #1]") == (picture(2), picture(1))


def test_a_repeated_mark_attaches_its_image_once() -> None:
    store = images.ImageStore()
    store.add(picture(1))
    assert store.resolve("[Image #1] and again [Image #1]") == (picture(1),)


def test_a_mark_the_store_does_not_hold_is_plain_text() -> None:
    store = images.ImageStore()
    store.add(picture(1))
    assert store.resolve("[Image #7] [Image #1] [Image #0]") == (picture(1),)
    assert images.for_message(store, "[Image #7] typed by hand", True) == images.Resolved()


def test_numbers_are_never_reused() -> None:
    store = images.ImageStore(max_count=1)
    assert store.add(picture(1)) == 1
    assert store.add(picture(2)) == 2  # the first is dropped to make room; its number is not given again
    assert store.numbers == [2]


def test_the_store_drops_the_oldest_image_no_waiting_text_marks() -> None:
    store = images.ImageStore(max_count=3)
    for n in (1, 2, 3):
        store.add(picture(n))
    assert store.add(picture(4), ["a draft with [Image #1]"]) == 4
    assert store.numbers == [1, 3, 4]  # #2 was the oldest no waiting text marks


def test_a_paste_is_refused_when_every_image_held_is_marked_by_a_waiting_text() -> None:
    store = images.ImageStore(max_count=2)
    store.add(picture(1))
    store.add(picture(2))
    assert store.add(picture(3), ["[Image #1]", "queued [Image #2]"]) is None
    assert store.numbers == [1, 2]


def test_the_store_is_bounded_in_bytes_too() -> None:
    store = images.ImageStore(max_bytes=100)
    store.add(picture(1, 60))
    store.add(picture(2, 30))
    assert store.add(picture(3, 50)) == 3
    assert store.numbers == [2, 3]  # 60 + 30 + 50 is over 100: the oldest went
    assert store.add(picture(4, 101)) is None


def test_images_larger_together_than_a_message_carries_refuse_it() -> None:
    store = images.ImageStore()
    big = MAX_MESSAGE_IMAGE_BYTES // 2 + 1
    store.add(picture(1, big))
    store.add(picture(2, big))
    resolved = images.for_message(store, "[Image #1] [Image #2]", True)
    assert resolved.refused and resolved.attachments == ()
    assert resolved.line == images.TOO_LARGE_TOGETHER.format(size=2 * big, limit=MAX_MESSAGE_IMAGE_BYTES)


@pytest.mark.parametrize(("text", "path"), [
    ("C:\\pictures\\red.png", "C:\\pictures\\red.png"),
    ('  "C:\\my pictures\\red.JPG"  ', "C:\\my pictures\\red.JPG"),
    ("'/home/me/shot.webp'", "/home/me/shot.webp"),
    ("/tmp/a.gif\n", "/tmp/a.gif"),
    ("x.jpeg", "x.jpeg"),
])
def test_a_pasted_path_of_one_image_file_is_read_as_its_path(text: str, path: str) -> None:
    assert images.pasted_path(text) == path


def test_a_pasted_file_url_is_read_as_its_path() -> None:
    found = images.pasted_path("file:///C:/my%20pictures/red.png")
    assert found is not None and Path(found).name == "red.png" and "my pictures" in found


@pytest.mark.parametrize("text", [
    "", "   ", "C:\\notes\\todo.txt", "C:\\a.png\nC:\\b.png", "red.png and more words.txt", "https://example.com/a.png",
    "file://server/share/a.png", "C:\\pictures\\png",
])
def test_any_other_paste_is_not_a_path(text: str) -> None:
    assert images.pasted_path(text) is None


def test_an_image_file_over_the_limit_is_refused_by_its_size(tmp_path: Path) -> None:
    big = tmp_path / "big.png"
    big.write_bytes(b"x" * (MAX_IMAGE_BYTES + 1))
    with pytest.raises(images.ImageError) as raised:
        images.read_file(str(big))
    assert str(raised.value) == images.TOO_LARGE.format(size=MAX_IMAGE_BYTES + 1, limit=MAX_IMAGE_BYTES)


def test_an_image_file_over_the_limit_is_refused_by_its_size_before_it_is_read(tmp_path: Path) -> None:
    big = tmp_path / "big.png"
    big.write_bytes(b"x" * (MAX_IMAGE_BYTES + 4096))  # read, only the limit and one byte would be seen
    with pytest.raises(images.ImageError) as raised:
        images.read_file(str(big))
    assert str(raised.value) == images.TOO_LARGE.format(size=MAX_IMAGE_BYTES + 4096, limit=MAX_IMAGE_BYTES)


def test_an_empty_image_file_is_refused(tmp_path: Path) -> None:
    empty = tmp_path / "empty.png"
    empty.write_bytes(b"")
    with pytest.raises(images.ImageError, match="is empty"):
        images.read_file(str(empty))


@pytest.mark.parametrize("name, data, kind", [
    ("shot.jpg", b"\x89PNG\r\n\x1a\n rest", "image/png"),  # a PNG saved under another name is sent as a PNG
    ("shot.png", b"\xff\xd8\xff\xe0 rest", "image/jpeg"),
    ("shot.png", b"GIF89a rest", "image/gif"),
    ("shot.png", b"RIFF\x10\x00\x00\x00WEBPVP8 ", "image/webp"),
    ("shot.webp", b"RIFF\x10\x00\x00\x00WAVEfmt ", "image/webp"),  # bytes abc does not know: by its name
    ("shot.gif", b"something else", "image/gif"),
])
def test_an_image_file_is_sent_as_what_its_bytes_say_it_is(tmp_path: Path, name: str, data: bytes, kind: str) -> None:
    file = tmp_path / name
    file.write_bytes(data)
    assert images.read_file(str(file)) == ImageAttachment(data=data, media_type=kind)


def test_an_image_file_is_held_as_its_bytes_with_its_media_type(tmp_path: Path) -> None:
    photo = tmp_path / "photo.JPG"
    photo.write_bytes(b"jpeg bytes")
    assert images.read_file(str(photo)) == ImageAttachment(data=b"jpeg bytes", media_type="image/jpeg")
    assert images.read_file(str(tmp_path / "missing.png")) is None


# --- the paste keys ---------------------------------------------------------------------------------------------------


async def test_alt_v_puts_the_clipboard_image_in_as_a_mark_and_the_message_carries_it() -> None:
    app, orch = make([TURN], caps=IMAGES)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await paste(pilot, app, picture(1))
        assert app.prompt.text == "[Image #1]"
        await type_text(pilot, " look")
        await pilot.press("enter")
        await wait_until(pilot, lambda: bool(orch.called("send")))
        assert last_send(orch) == ("[Image #1] look", (picture(1),))
        assert [row.text for row in rows(app, UserRow)] == ["[Image #1] look"]  # the row shows the marks as typed


async def test_ctrl_v_pastes_the_image_too() -> None:
    app, orch = make([TURN], caps=IMAGES)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await paste(pilot, app, picture(1), key="ctrl+v")
        assert app.prompt.text == "[Image #1]" and app.image_store.get(1) == picture(1)


async def test_ctrl_v_with_no_image_pastes_the_text_copied_in_abc_as_it_did_before() -> None:
    app, orch = make(caps=IMAGES)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        app.clipboard_reader = lambda: None
        app.copy_to_clipboard("copied here")
        await pilot.press("ctrl+v")
        await wait_until(pilot, lambda: app.prompt.text == "copied here")
        assert images.NO_IMAGE not in lines(app, NoticeRow)
        app.prompt.set_text("")
        await pilot.press("alt+v")  # the image key alone never pastes text
        await wait_until(pilot, lambda: images.NO_IMAGE in lines(app, NoticeRow))
        assert app.prompt.text == ""


async def test_ctrl_v_on_an_agent_that_takes_no_images_still_pastes_the_text_copied_in_abc() -> None:
    app, orch = make()
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        app.clipboard_reader = lambda: picture(1)
        app.copy_to_clipboard("copied here")
        await pilot.press("ctrl+v")
        await wait_until(pilot, lambda: app.prompt.text == "copied here")
        assert images.NO_IMAGES not in lines(app, NoticeRow) and len(app.image_store) == 0


async def test_ctrl_v_with_no_image_and_nothing_copied_says_so() -> None:
    app, orch = make(caps=IMAGES)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        app.clipboard_reader = lambda: None
        await pilot.press("ctrl+v")
        await wait_until(pilot, lambda: images.NO_IMAGE in lines(app, NoticeRow))
        assert app.prompt.text == ""


async def test_a_mark_gets_a_space_after_it_only_when_text_follows() -> None:
    app, orch = make(caps=IMAGES)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        app.prompt.set_text("abcd")
        app.prompt.move_cursor((0, 2))
        await paste(pilot, app, picture(1))
        assert app.prompt.text == "ab[Image #1] cd"
        app.prompt.move_cursor((0, len(app.prompt.text)))
        await paste(pilot, app, picture(2))
        assert app.prompt.text == "ab[Image #1] cd[Image #2]"
        app.prompt.move_cursor((0, 2))
        app.prompt.insert(" ")
        app.prompt.move_cursor((0, 2))
        await paste(pilot, app, picture(3))
        assert app.prompt.text == "ab[Image #3] [Image #1] cd[Image #2]"  # a space was next: none added


async def test_the_key_with_no_image_in_the_clipboard_says_so() -> None:
    app, orch = make(caps=IMAGES)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        app.clipboard_reader = lambda: None
        await pilot.press("alt+v")
        await wait_until(pilot, lambda: images.NO_IMAGE in lines(app, NoticeRow))
        assert app.prompt.text == "" and len(app.image_store) == 0


async def test_a_reader_that_fails_says_why_in_one_line() -> None:
    app, orch = make(caps=IMAGES)

    def held() -> ImageAttachment | None:
        raise clipboard.ClipboardError(clipboard.HELD)

    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        app.clipboard_reader = held
        await pilot.press("alt+v")
        await wait_until(pilot, lambda: lines(app, ErrorRow) == [clipboard.HELD])
        assert app.prompt.text == ""


async def test_a_clipboard_image_over_the_limit_is_refused_with_its_size() -> None:
    app, orch = make(caps=IMAGES)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        app.clipboard_reader = lambda: picture(1, MAX_IMAGE_BYTES + 1)
        await pilot.press("alt+v")
        line = images.TOO_LARGE.format(size=MAX_IMAGE_BYTES + 1, limit=MAX_IMAGE_BYTES)
        await wait_until(pilot, lambda: lines(app, ErrorRow) == [line])
        assert app.prompt.text == "" and len(app.image_store) == 0


async def test_a_copied_image_file_is_read_when_pasted_and_the_route_gets_its_bytes(tmp_path: Path) -> None:
    photo = tmp_path / "photo.jpg"
    photo.write_bytes(b"jpeg bytes")
    app, orch = make([TURN], caps=IMAGES)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await paste(pilot, app, ImageAttachment(path=str(photo), media_type="image/jpeg"))
        photo.unlink()  # read when it was pasted: nothing is read at send time
        await pilot.press("enter")
        await wait_until(pilot, lambda: bool(orch.called("send")))
        assert last_send(orch) == ("[Image #1]", (ImageAttachment(data=b"jpeg bytes", media_type="image/jpeg"),))


async def test_on_a_route_without_images_the_key_attaches_nothing_and_says_so() -> None:
    app, orch = make(caps=CAPS)
    asked: list[int] = []

    def reader() -> ImageAttachment:
        asked.append(1)
        return picture(1)

    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        app.clipboard_reader = reader
        await pilot.press("alt+v")
        await wait_until(pilot, lambda: images.NO_IMAGES in lines(app, NoticeRow))
        assert asked == [] and app.prompt.text == ""


class _Slow(ScriptedOrchestrator):
    """A start that waits until the test lets it go."""

    def __init__(self, *args: Any, **kw: Any) -> None:
        super().__init__(*args, **kw)
        self.gate = asyncio.Event()

    async def start(self, options: SessionOptions) -> None:
        await self.gate.wait()
        await super().start(options)


async def test_a_paste_before_the_session_is_ready_says_to_wait() -> None:
    orch = _Slow(ready(IMAGES))
    app = ChatApp(orch, SessionOptions(cwd="/work"), tick=0.02)
    async with app.run_test(size=SIZE) as pilot:
        app.clipboard_reader = lambda: picture(1)
        await pilot.press("alt+v")
        await wait_until(pilot, lambda: images.NOT_READY in lines(app, NoticeRow))
        assert app.prompt.text == ""
        orch.gate.set()
        await started(pilot, app)


# --- what a message carries -------------------------------------------------------------------------------------------


async def test_marks_on_a_route_that_takes_no_images_stay_text_and_a_line_says_they_were_not_sent() -> None:
    app, orch = make([TURN], caps=IMAGES)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await paste(pilot, app, picture(1))
        orch.push(ready(CAPS))  # the session's facts change: it takes no images now
        await wait_until(pilot, lambda: not app.capabilities.images)
        await pilot.press("enter")
        await wait_until(pilot, lambda: images.NOT_SENT in lines(app, NoticeRow))
        assert last_send(orch) == ("[Image #1]", ())


async def test_a_message_of_images_alone_is_sent() -> None:
    app, orch = make([TURN], caps=IMAGES)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await paste(pilot, app, picture(1))
        await paste(pilot, app, picture(2))
        await pilot.press("enter")
        await wait_until(pilot, lambda: bool(orch.called("send")))
        assert last_send(orch) == ("[Image #1][Image #2]", (picture(1), picture(2)))


async def test_a_typed_mark_the_store_does_not_hold_is_sent_as_text_and_nothing_is_said() -> None:
    app, orch = make([TURN], caps=IMAGES)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        app.prompt.set_text("[Image #4] is what I call it")
        await pilot.press("enter")
        await wait_until(pilot, lambda: not app.busy and bool(orch.called("send")))
        assert last_send(orch) == ("[Image #4] is what I call it", ())
        assert lines(app, ErrorRow) == [] and lines(app, NoticeRow) == []


async def test_images_larger_together_than_a_message_carries_keep_the_message_in_the_box() -> None:
    app, orch = make([TURN], caps=IMAGES)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        size = MAX_MESSAGE_IMAGE_BYTES // 4 + 1
        numbers = [app.image_store.add(picture(n, size)) for n in range(4)]
        text = " ".join(images.mark(n) for n in numbers if n is not None)
        app.prompt.set_text(text)
        await pilot.press("enter")
        line = images.TOO_LARGE_TOGETHER.format(size=4 * size, limit=MAX_MESSAGE_IMAGE_BYTES)
        await wait_until(pilot, lambda: lines(app, ErrorRow) == [line])
        assert app.prompt.text == text and orch.called("send") == [] and not app.busy


# --- marks in the box -------------------------------------------------------------------------------------------------


async def test_backspace_right_after_a_mark_takes_it_out_whole() -> None:
    app, orch = make(caps=IMAGES)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        app.prompt.set_text("see [Image #1] now")
        app.prompt.move_cursor((0, 14))
        await pilot.press("backspace")
        assert app.prompt.text == "see  now" and app.prompt.cursor_location == (0, 4)
        await pilot.press("backspace")
        assert app.prompt.text == "see now"  # anywhere else one character, as before


async def test_delete_right_before_a_mark_takes_it_out_whole() -> None:
    app, orch = make(caps=IMAGES)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        app.prompt.set_text("see [Image #12] now")
        app.prompt.move_cursor((0, 4))
        await pilot.press("delete")
        assert app.prompt.text == "see  now" and app.prompt.cursor_location == (0, 4)


# --- a pasted path ----------------------------------------------------------------------------------------------------


async def test_a_pasted_image_path_attaches_the_file_in_its_place(tmp_path: Path) -> None:
    photo = tmp_path / "red picture.png"
    photo.write_bytes(b"png bytes")
    app, orch = make([TURN], caps=IMAGES)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        app.prompt.set_text("look at ")
        app.post_message(events.Paste(f'"{photo}"'))
        await wait_until(pilot, lambda: app.prompt.text == "look at [Image #1]")
        await pilot.press("enter")
        await wait_until(pilot, lambda: bool(orch.called("send")))
        assert last_send(orch) == ("look at [Image #1]", (ImageAttachment(data=b"png bytes"),))


async def test_a_pasted_path_with_no_file_there_is_text(tmp_path: Path) -> None:
    missing = str(tmp_path / "missing.png")
    app, orch = make(caps=IMAGES)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        app.post_message(events.Paste(missing))
        await wait_until(pilot, lambda: app.prompt.text == missing)
        assert len(app.image_store) == 0


async def test_a_pasted_path_of_another_kind_of_file_is_text(tmp_path: Path) -> None:
    notes = tmp_path / "notes.txt"
    notes.write_text("words", encoding="utf-8")
    app, orch = make(caps=IMAGES)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        app.post_message(events.Paste(str(notes)))
        await wait_until(pilot, lambda: app.prompt.text == str(notes))
        await pilot.pause()
        assert len(app.image_store) == 0 and app.prompt.text == str(notes)


async def test_a_pasted_image_path_on_a_route_without_images_is_text_and_says_so(tmp_path: Path) -> None:
    photo = tmp_path / "red.png"
    photo.write_bytes(b"png bytes")
    app, orch = make(caps=CAPS)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        app.post_message(events.Paste(str(photo)))
        await wait_until(pilot, lambda: images.NO_IMAGES in lines(app, NoticeRow))
        assert app.prompt.text == str(photo) and len(app.image_store) == 0


async def test_a_pasted_image_file_over_the_limit_is_refused_and_nothing_is_inserted(tmp_path: Path) -> None:
    big = tmp_path / "big.png"
    big.write_bytes(b"x" * (MAX_IMAGE_BYTES + 1))
    app, orch = make(caps=IMAGES)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        app.post_message(events.Paste(str(big)))
        line = images.TOO_LARGE.format(size=MAX_IMAGE_BYTES + 1, limit=MAX_IMAGE_BYTES)
        await wait_until(pilot, lambda: lines(app, ErrorRow) == [line])
        assert app.prompt.text == ""


# --- every place a message waits keeps its image ----------------------------------------------------------------------


async def test_a_send_refused_as_busy_goes_back_to_the_box_and_later_carries_its_image() -> None:
    app, orch = make([TURN], caps=IMAGES)
    _refuse_once(orch, Busy("Not settled yet."))
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await paste(pilot, app, picture(1))
        await type_text(pilot, " look")
        await pilot.press("enter")
        await wait_until(pilot, lambda: app.prompt.text == "[Image #1] look" and bool(rows(app, ErrorRow)))
        crowd(app)
        await pilot.press("enter")
        await wait_until(pilot, lambda: bool(orch.called("send")))
        assert last_send(orch) == ("[Image #1] look", (picture(1),))


async def test_a_message_sent_into_the_turn_carries_its_image() -> None:
    app, orch = make([TURN], caps=STEERING, delay=30)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"first", "enter")
        await wait_until(pilot, lambda: app.busy)
        await paste(pilot, app, picture(1))
        await type_text(pilot, " look")
        await pilot.press("enter")
        await wait_until(pilot, lambda: bool(orch.called("steer")))
        assert orch.called("steer")[0].args == ("steer-1", "[Image #1] look", (picture(1),))


async def test_a_steer_stopped_with_its_turn_comes_back_with_its_image() -> None:
    app, orch = make([TURN, LATER], caps=STEERING, delay=30)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"first", "enter")
        await wait_until(pilot, lambda: app.busy)
        await paste(pilot, app, picture(1))
        await type_text(pilot, " look")
        await pilot.press("enter")
        await wait_until(pilot, lambda: bool(app.steering))
        crowd(app)  # while it goes into the turn
        await pilot.press("escape")  # Stop: the stand-in returns it `stopped`, then ends the turn
        await wait_until(pilot, lambda: not app.busy and app.prompt.text == "[Image #1] look")
        await pilot.press("enter")
        await wait_until(pilot, lambda: len(orch.called("send")) == 2)
        assert last_send(orch) == ("[Image #1] look", (picture(1),))


async def test_a_steer_of_an_image_alone_that_comes_back_is_a_draft_with_its_mark_and_image() -> None:
    app, orch = make([TURN], caps=STEERING, delay=30)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"first", "enter")
        await wait_until(pilot, lambda: app.busy)
        await paste(pilot, app, picture(1))
        await pilot.press("enter")
        await wait_until(pilot, lambda: bool(app.steering))
        orch.push(SteerReturned("steer-1", "failed", "The agent refused it."))
        await wait_until(pilot, lambda: app.prompt.text == "[Image #1]")
        assert images.for_message(app.image_store, app.prompt.text, True).attachments == (picture(1),)


async def test_a_steer_that_comes_back_with_no_turn_goes_next_with_its_image() -> None:
    app, orch = make([TURN, LATER], caps=STEERING, delay=30)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"first", "enter")
        await wait_until(pilot, lambda: app.busy)
        await paste(pilot, app, picture(1))
        await type_text(pilot, " look")
        await pilot.press("enter")
        await wait_until(pilot, lambda: bool(app.steering))
        orch.push(SteerReturned("steer-1", "no_turn"))
        await wait_until(pilot, lambda: app.queue == ["[Image #1] look"])
        crowd(app)  # while it waits in the queue
        await pilot.press("escape")
        await wait_until(pilot, lambda: len(orch.called("send")) == 2)
        assert last_send(orch) == ("[Image #1] look", (picture(1),))


async def test_a_queued_message_keeps_its_image_until_it_goes() -> None:
    app, orch = make([TURN, LATER], caps=IMAGES, delay=30)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"first", "enter")
        await wait_until(pilot, lambda: app.busy)
        await paste(pilot, app, picture(1))
        await type_text(pilot, " look")
        await pilot.press("enter")
        await wait_until(pilot, lambda: app.queue == ["[Image #1] look"])
        crowd(app)
        await pilot.press("escape")
        await wait_until(pilot, lambda: len(orch.called("send")) == 2)
        assert last_send(orch) == ("[Image #1] look", (picture(1),))


class _HeldSwitch(ScriptedOrchestrator):
    """`new_session` waits until the test lets it go, then raises `refuse` (or plays as scripted when None)."""

    def __init__(self, *args: Any, refuse: Exception | None = None, **kw: Any) -> None:
        super().__init__(*args, **kw)
        self.refuse = refuse
        self.hold = asyncio.Event()

    async def new_session(self) -> None:
        if self.refuse is None:
            await super().new_session()
            return
        self.calls.append(Call("new_session"))
        await self.hold.wait()
        raise self.refuse


async def test_a_message_typed_while_a_switch_is_on_its_way_keeps_its_image_after_the_refusal() -> None:
    orch = _HeldSwitch(ready(SWITCHING), [TURN], refuse=Busy("Jobs of this session still run."))
    app = ChatApp(orch, SessionOptions(cwd="/work"), tick=0.02)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"/clear", "enter")
        await wait_until(pilot, lambda: app._switching == "new_session")
        await paste(pilot, app, picture(1))
        await type_text(pilot, " look")
        await pilot.press("enter")
        await wait_until(pilot, lambda: app.prompt.text == "[Image #1] look")
        crowd(app)
        orch.hold.set()
        await wait_until(pilot, lambda: app._switching is None)
        await pilot.press("enter")
        await wait_until(pilot, lambda: bool(orch.called("send")))
        assert last_send(orch) == ("[Image #1] look", (picture(1),))


async def test_the_queue_put_back_in_the_box_at_a_switch_keeps_its_image() -> None:
    queues = dataclasses.replace(SWITCHING, steer=False)
    orch = _HeldSwitch(ready(queues), [[TurnStarted("t1")], LATER], switches={NEW: [Notice("starting")]})
    app = ChatApp(orch, SessionOptions(cwd="/work"), tick=0.02)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"hi", "enter")
        await wait_until(pilot, lambda: app.busy)
        await paste(pilot, app, picture(1))
        await type_text(pilot, " more")
        await pilot.press("enter")
        await wait_until(pilot, lambda: app.queue == ["[Image #1] more"])
        crowd(app)
        await pilot.press(*"/clear", "enter")
        await wait_until(pilot, lambda: app._switching == "new_session")
        orch.push(TurnEnded("t1"))
        await wait_until(pilot, lambda: not app.busy)
        orch.push(ready(queues, session_id="s2"))
        await wait_until(pilot, lambda: app._switching is None and app.prompt.text == "[Image #1] more")
        await pilot.press("enter")
        await wait_until(pilot, lambda: len(orch.called("send")) == 2)
        assert last_send(orch) == ("[Image #1] more", (picture(1),))


async def test_the_draft_kept_with_the_command_line_message_keeps_its_image() -> None:
    orch = ScriptedOrchestrator(ready(IMAGES, history_follows=True))  # its history never comes
    app = ChatApp(orch, SessionOptions(cwd="/work"), tick=0.02, first_message="first")
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await paste(pilot, app, picture(1))
        crowd(app)
        orch.push(SessionEnded("crashed", 1))
        await wait_until(pilot, lambda: app.prompt.text == "first\n[Image #1]")
        assert images.for_message(app.image_store, app.prompt.text, True).attachments == (picture(1),)


# --- the prompt history -----------------------------------------------------------------------------------------------


async def test_a_recalled_message_carries_its_image_within_the_window() -> None:
    app, orch = make([TURN, LATER], caps=IMAGES)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await paste(pilot, app, picture(1))
        await type_text(pilot, " look")
        await pilot.press("enter")
        await wait_until(pilot, lambda: not app.busy and len(orch.called("send")) == 1)
        await pilot.press("up")
        assert app.prompt.text == "[Image #1] look"
        await pilot.press("enter")
        await wait_until(pilot, lambda: len(orch.called("send")) == 2)
        assert last_send(orch) == ("[Image #1] look", (picture(1),))


async def test_the_draft_kept_while_the_history_is_walked_keeps_its_image() -> None:
    app, orch = make([TURN, LATER], caps=IMAGES)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"older", "enter")
        await wait_until(pilot, lambda: not app.busy and len(orch.called("send")) == 1)
        await paste(pilot, app, picture(1))
        await type_text(pilot, " draft")
        await pilot.press("up")
        assert app.prompt.text == "older"
        crowd(app)
        await pilot.press("down")
        assert app.prompt.text == "[Image #1] draft"
        await pilot.press("enter")
        await wait_until(pilot, lambda: len(orch.called("send")) == 2)
        assert last_send(orch) == ("[Image #1] draft", (picture(1),))


async def test_the_history_on_disk_holds_the_text_with_its_marks_and_no_image() -> None:
    app, orch = make([TURN], caps=IMAGES)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await paste(pilot, app, picture(1))
        await type_text(pilot, " look")
        await pilot.press("enter")
        await wait_until(pilot, lambda: not app.busy and bool(orch.called("send")))
    saved = default_history_path().read_text(encoding="utf-8")
    assert [json.loads(line) for line in saved.splitlines()] == [{"text": "[Image #1] look"}]
    assert "picture" not in saved


async def test_in_a_later_window_a_recalled_mark_is_plain_text() -> None:
    History(default_history_path()).add("[Image #1] look")  # an earlier window's message
    app, orch = make([TURN], caps=IMAGES)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press("up")
        assert app.prompt.text == "[Image #1] look"
        await pilot.press("enter")
        await wait_until(pilot, lambda: not app.busy and bool(orch.called("send")))
        assert last_send(orch) == ("[Image #1] look", ())
        assert lines(app, ErrorRow) == [] and lines(app, NoticeRow) == []


async def test_the_images_are_dropped_at_exit() -> None:
    app, orch = make(caps=IMAGES)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await paste(pilot, app, picture(1))
        assert len(app.image_store) == 1
    assert len(app.image_store) == 0


# --- an /mcp line with a mark -----------------------------------------------------------------------------------------


@pytest.mark.parametrize("where", ["before", "after"])
async def test_a_mark_changes_nothing_about_an_mcp_line(where: str) -> None:
    app, orch = make([TURN], caps=dataclasses.replace(IMAGES, mcp_edit=True))
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        if where == "before":
            await paste(pilot, app, picture(1))
            await type_text(pilot, " /mcp add srv tool")
        else:
            await type_text(pilot, "/mcp add srv tool ")
            await paste(pilot, app, picture(1))
        await pilot.press("enter")
        await wait_until(pilot, lambda: bool(orch.called("prepare_mcp_change")))
        assert orch.called("prepare_mcp_change")[0].args == (McpChange("add", "srv", command="tool"),)
        assert orch.called("send") == [] and app.history.entries == []
        assert not default_history_path().exists()


# --- the routes refuse an image held in memory that is empty or too large ---------------------------------------------


EMPTY_OR_LARGE = [(b"", claude.IMAGE_NO_BYTES.format(name="given")),
                  (b"x" * (MAX_IMAGE_BYTES + 1), claude.IMAGE_TOO_LARGE.format(name="given", size=MAX_IMAGE_BYTES + 1,
                                                                             limit=MAX_IMAGE_BYTES))]


def test_the_routes_refuse_in_the_words_the_agy_route_uses() -> None:
    assert claude.IMAGE_NO_BYTES == codex.IMAGE_NO_BYTES == agy.IMAGE_NO_BYTES
    assert claude.IMAGE_TOO_LARGE == codex.IMAGE_TOO_LARGE == agy.IMAGE_TOO_LARGE


@pytest.mark.parametrize(("data", "line"), EMPTY_OR_LARGE, ids=["empty", "too-large"])
async def test_claude_refuses_the_image_before_a_turn_opens(tmp_path: Path, data: bytes, line: str) -> None:
    s = ClaudeSession(tmp_path, "image")
    await claude_ready(s)
    with pytest.raises(OrchestratorError) as raised:
        await s.orch.send("What colour?", [ImageAttachment(data=data)])
    assert str(raised.value) == line
    assert [m for m in s.written() if m.get("type") == "user"] == []
    await s.close()
    assert not [e for e in s.events if isinstance(e, TurnStarted)]


@pytest.mark.parametrize(("data", "line"), EMPTY_OR_LARGE, ids=["empty", "too-large"])
async def test_codex_refuses_the_image_before_a_turn_opens_or_a_file_is_written(tmp_path: Path, data: bytes,
                                                                                line: str) -> None:
    s = CodexSession(tmp_path, "stream")
    await s.ready()
    with pytest.raises(OrchestratorError) as raised:
        await s.orch.send(RIVERS, [ImageAttachment(data=b"fine"), ImageAttachment(data=data)])
    assert str(raised.value) == line
    assert s.params("turn/start") == [] and s.orch._temp_files == []
    await s.close()
    assert not [e for e in s.events if isinstance(e, TurnStarted)]

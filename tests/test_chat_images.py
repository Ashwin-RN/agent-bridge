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

from pathlib import Path
from typing import Any

import pytest
from test_chat_claude import Session as ClaudeSession
from test_chat_claude import _ready as claude_ready
from test_chat_codex import RIVERS
from test_chat_codex import Session as CodexSession

from agent_bridge.chat import agy, claude, clipboard, codex, images
from agent_bridge.chat.contract import (MAX_IMAGE_BYTES, MAX_MESSAGE_IMAGE_BYTES, ImageAttachment, OrchestratorError,
    TurnStarted)


def picture(n: int, size: int = 0) -> ImageAttachment:
    return ImageAttachment(data=(b"picture %d " % n).ljust(size, b"x"), media_type="image/png")


@pytest.fixture(autouse=True)
def _no_real_clipboard(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test may read the real clipboard: it is the owner's."""

    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a test reached the real clipboard")

    monkeypatch.setattr(clipboard, "read_image", refuse)
    monkeypatch.setattr(clipboard, "Win32Clipboard", refuse)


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
])
def test_an_image_file_is_sent_as_what_its_bytes_say_it_is(tmp_path: Path, name: str, data: bytes, kind: str) -> None:
    file = tmp_path / name
    file.write_bytes(data)
    assert images.read_file(str(file)) == ImageAttachment(data=data, media_type=kind)


def test_an_image_file_is_held_as_its_bytes_with_its_media_type(tmp_path: Path) -> None:
    photo = tmp_path / "photo.JPG"
    photo.write_bytes(b"\xff\xd8\xffjpeg bytes")
    assert images.read_file(str(photo)) == ImageAttachment(data=b"\xff\xd8\xffjpeg bytes", media_type="image/jpeg")
    assert images.read_file(str(tmp_path / "missing.png")) is None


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

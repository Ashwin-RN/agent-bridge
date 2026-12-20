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

from agent_bridge.chat import claude, clipboard, images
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


ANY_PATH = "any path"  # a path, whatever its spelling: what matters is that it is not None
SHARES_IN_THE_NAMESPACE = [
    "\\??\\UNC\\server\\share\\x.png", "/??/UNC/server/share/x.png", "\\??/UNC/server/share/x.png",
    "/??\\UNC\\server\\share\\x.png", "\\??\\UNC/server/share/x.png", "\\.\\??\\UNC\\server\\share\\x.png",
    "/./??/UNC/server/share/x.png", "file:///%3F%3F/UNC/server/share/x.png",
    "file://localhost/%3F%3F/UNC/server/share/x.png", "file:///%3f%3f/UNC/server/share/x.png",
    "file:///%5C%3F%3F%5CUNC%5Cserver%5Cshare%5Cx.png", '"\\??\\UNC\\server\\share\\x.png"',
    "'/??/UNC/server/share/x.png'", "   \\??\\UNC\\server\\share\\x.png  ", '  " \\??\\UNC\\server\\share\\x.png "',
    "\\??\\GLOBALROOT\\Device\\Mup\\server\\share\\x.png", "\\??\\C:\\shots\\x.png",
]


# What a paste names: the path of one image file, or None, when it stays text. `windows`: the rule read as Windows'
# (True), as macOS' and Linux' (False), or as this machine's (None). No row opens or looks for a path: the guard is a
# pure function.
@pytest.mark.parametrize(("text", "named", "windows"), [
    # one image file, as typed or quoted
    ("C:\\pictures\\red.png", "C:\\pictures\\red.png", None),
    ('  "C:\\my pictures\\red.JPG"  ', "C:\\my pictures\\red.JPG", None),
    ("'/home/me/shot.webp'", "/home/me/shot.webp", None), ("/tmp/a.gif\n", "/tmp/a.gif", None),
    ("x.jpeg", "x.jpeg", None), ("file:///C:/shots/a.png", ANY_PATH, None),
    # any other paste
    *[(text, None, None) for text in (
        "", "   ", "C:\\notes\\todo.txt", "C:\\a.png\nC:\\b.png", "red.png and more words.txt",
        "https://example.com/a.png", "file://server/share/a.png", "C:\\pictures\\png", "file://[broken/a.png",
        "file:///1:/a.png", "file:///1|/a.png")],
    # a path on another machine or a device, with either slash
    *[(text, None, None) for text in (
        "\\\\server\\share\\a.png", "//server/share/a.png", "\\\\.\\pipe\\a.png", "\\\\?\\C:\\pictures\\a.png",
        "file:////server/share/a.png", "file://localhost//server/share/a.png", '"\\\\server\\share\\a.png"',
        "\\/server/share/x.png", "/\\server\\share\\x.png", '"\\/server/share/x.png"', "\\/.\\C:\\shots\\x.png",
        "/\\?\\C:\\shots\\x.png", "file://localhost/\\/server/share/x.png", "file:///\\/server/share/x.png")],
    ("\\shots\\x.png", "\\shots\\x.png", None), ("/home/me/x.png", "/home/me/x.png", None),  # one slash: this machine
    # Windows' object namespace, under any of its names, or a first name holding a question mark
    *[(text, None, True) for text in SHARES_IN_THE_NAMESPACE],
    *[(text, None, True) for text in (
        "\\DosDevices\\UNC\\server\\share\\x.png", "/dosdevices/UNC/server/share/x.png",
        "\\Device\\Mup\\server\\share\\x.png", "/DEVICE/Mup/server/share/x.png", "\\.\\Device\\Mup\\server\\x.png",
        "file:///Device/Mup/server/share/x.png", "\\GLOBAL??\\UNC\\server\\share\\x.png",
        "/GLOBAL??/UNC/server/share/x.png", "\\?\\UNC\\server\\share\\x.png", "/?/UNC/server/share/x.png",
        "\\a?b\\x.png")],
    # this machine's own paths whose names only look like the namespace's
    *[(text, text, True) for text in (
        "\\shots\\x.png", "/home/me/x.png", "\\.\\shots\\x.png", "C:\\Device\\x.png", "D:/pictures/??/x.png",
        "\\Devices\\x.png", "/home/me/Device/x.png", "pictures\\x.png", "Device\\x.png")],
    # on macOS and Linux these name folders on this machine; two slashes first stay text there as before
    *[(text, text, False) for text in ("/Device/photos/cat.png", "/DosDevices/x.png", "/what?/x.png", "/??/x.png")],
    ("//server/share/x.png", None, False),
])
def test_what_a_paste_names(text: str, named: str | None, windows: bool | None,
                            monkeypatch: pytest.MonkeyPatch) -> None:
    if windows is not None:
        monkeypatch.setattr(images, "_WINDOWS", windows)
    found = images.pasted_path(text)
    assert (found is not None) if named == ANY_PATH else (found == named)


def test_a_pasted_file_url_is_read_as_its_path() -> None:
    found = images.pasted_path("file:///C:/my%20pictures/red.png")
    assert found is not None and Path(found).name == "red.png" and "my pictures" in found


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


def test_a_path_with_no_file_reads_as_nothing(tmp_path: Path) -> None:
    assert images.read_file(str(tmp_path / "missing.png")) is None


# --- the routes refuse an image held in memory that is empty or too large ---------------------------------------------


EMPTY_OR_LARGE = [(b"", claude.IMAGE_NO_BYTES.format(name="given")),
                  (b"x" * (MAX_IMAGE_BYTES + 1), claude.IMAGE_TOO_LARGE.format(name="given", size=MAX_IMAGE_BYTES + 1,
                                                                             limit=MAX_IMAGE_BYTES))]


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

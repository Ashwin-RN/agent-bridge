"""An attached file's bytes, and what a clipboard reader hands over as a PNG, are checked to be a picture.

`images.read_file` sends a file as what its first bytes say (PNG, JPEG, GIF or WebP), whatever its name, and refuses
one whose bytes are none of these with `images.NOT_A_PICTURE`. The Windows reader passes over data under the
registered "PNG" format that is no PNG, as if the format were absent; the macOS and Linux readers refuse such output
with `clipboard.NOT_READ`. No test reads the real clipboard: the readers are played through the stand-ins of
`test_chat_clipboard`, and the screen test gives the window a reader that fails the test.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from test_chat_app import started, wait_until
from test_chat_clipboard import PICTURE, PNG_FORMAT, FakeClip, FakeRunner, _which, dib, read_png
from test_chat_images import IMAGES, SIZE, lines, make
from textual import events

from agent_bridge.chat import clipboard, images
from agent_bridge.chat.clipboard import CF_DIB, PictureRefused, ToolResult
from agent_bridge.chat.contract import ImageAttachment
from agent_bridge.chat.transcript import ErrorRow

PNG = b"\x89PNG\r\n\x1a\n rest"
JPEG = b"\xff\xd8\xff\xe0 rest"
GIF = b"GIF87a rest"
WEBP = b"RIFF\x10\x00\x00\x00WEBPVP8 "
NOT_PNG = b"<html>not a picture</html>"


@pytest.fixture(autouse=True)
def _no_real_clipboard(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a test reached the real clipboard")

    monkeypatch.setattr(clipboard, "read_image", refuse)
    monkeypatch.setattr(clipboard, "Win32Clipboard", refuse)
    monkeypatch.setattr(clipboard, "run_tool", refuse)


# --- a file ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name, data", [
    ("notes.png", b"just some text\n"),
    ("shot.webp", b"RIFF\x10\x00\x00\x00WAVEfmt "),  # a RIFF file that is no WebP
    ("shot.gif", b"something else"),
])
def test_a_file_named_as_a_picture_whose_bytes_are_none_is_refused(tmp_path: Path, name: str, data: bytes) -> None:
    file = tmp_path / name
    file.write_bytes(data)
    with pytest.raises(images.ImageError) as raised:
        images.read_file(str(file))
    assert str(raised.value) == images.NOT_A_PICTURE.format(path=str(file))


@pytest.mark.parametrize("data, kind", [(PNG, "image/png"), (JPEG, "image/jpeg"), (GIF, "image/gif"),
                                        (WEBP, "image/webp")], ids=["png", "jpeg", "gif", "webp"])
@pytest.mark.parametrize("name", ["shot.png", "shot.jpg", "shot.gif", "shot.webp"])
def test_a_picture_is_sent_as_what_its_bytes_say_whatever_its_name(tmp_path: Path, name: str, data: bytes,
                                                                  kind: str) -> None:
    file = tmp_path / name
    file.write_bytes(data)
    assert images.read_file(str(file)) == ImageAttachment(data=data, media_type=kind)


async def test_a_pasted_path_to_a_file_that_is_no_picture_shows_the_line_and_attaches_nothing(tmp_path: Path) -> None:
    notes = tmp_path / "notes.png"
    notes.write_bytes(b"just some text\n")
    app, orch = make(caps=IMAGES)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        app.post_message(events.Paste(str(notes)))
        await wait_until(pilot, lambda: lines(app, ErrorRow) == [images.NOT_A_PICTURE.format(path=str(notes))])
        assert app.prompt.text == "" and len(app.image_store) == 0


# --- the Windows reader ---------------------------------------------------------------------------------------------


def test_windows_data_under_png_that_is_no_png_falls_through_to_the_next_format() -> None:
    clip = FakeClip({PNG_FORMAT: NOT_PNG, CF_DIB: dib(PICTURE)})
    found = clipboard.read_windows(clip, sleep=lambda seconds: None)
    assert found is not None and found.path is None and read_png(found.data or b"") == (2, PICTURE)
    assert clip.closed == 1


def test_windows_data_under_png_that_is_no_png_with_nothing_else_gives_none() -> None:
    clip = FakeClip({PNG_FORMAT: NOT_PNG})
    assert clipboard.read_windows(clip, sleep=lambda seconds: None) is None and clip.closed == 1


# --- macOS and Linux ------------------------------------------------------------------------------------------------


def test_macos_output_that_is_no_png_is_refused(tmp_path: Path) -> None:
    def writes(argv: Any) -> ToolResult:
        Path(argv[-1]).write_bytes(NOT_PNG)
        return ToolResult(0, b"ok\n")

    with pytest.raises(PictureRefused) as raised:
        clipboard.read_macos(FakeRunner(writes), temp_dir=str(tmp_path))
    assert str(raised.value) == clipboard.NOT_READ and list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(("env", "present", "listing"), [
    ({"WAYLAND_DISPLAY": "wayland-0"}, ("wl-paste",), b"image/png\n"),
    ({}, ("xclip",), b"TARGETS\nimage/png\n"),
], ids=["wl-paste", "xclip"])
def test_linux_output_that_is_no_png_is_refused(env: dict[str, str], present: tuple[str, ...], listing: bytes) -> None:
    runner = FakeRunner(ToolResult(0, listing), ToolResult(0, NOT_PNG))
    with pytest.raises(PictureRefused) as raised:
        clipboard.read_linux(runner, env, _which(*present))
    assert str(raised.value) == clipboard.NOT_READ and runner.commands[0][0] == present[0]

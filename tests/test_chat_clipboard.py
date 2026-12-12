"""The clipboard reader (`chat/clipboard.py`) without the real clipboard: no test here reads it, it is the owner's.

`dib_to_png` is tested with bitmaps built by hand, the PNG decoded back with `zlib` to compare pixels. The Windows
reader's order and failures are played through a fake of its few calls; the macOS and Linux readers through a fake
runner, since neither system is at hand (their real tools were not run).
"""

from __future__ import annotations

import struct
import subprocess
import zlib
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from agent_bridge.chat import clipboard
from agent_bridge.chat.clipboard import CF_DIB, CF_DIBV5, CF_HDROP, ClipboardError, ToolResult
from agent_bridge.chat.contract import ImageAttachment

RED, GREEN, BLUE, WHITE = (255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 255)
BGRA = (0x00FF0000, 0x0000FF00, 0x000000FF)  # the masks of the usual 32-bit bitmap: blue, green, red, then alpha


@pytest.fixture(autouse=True)
def _no_real_clipboard(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a test reached the real clipboard")

    monkeypatch.setattr(clipboard, "Win32Clipboard", refuse)
    monkeypatch.setattr(clipboard, "run_tool", refuse)


# --- bitmaps built by hand, and PNGs read back --------------------------------------------------------------------------


def dib(pixels: list[list[tuple[int, ...]]], bits: int = 24, *, compression: int = 0, header: int = 40,
        masks: tuple[int, int, int] | None = None, alpha_mask: int = 0, colours: int = 0, top_down: bool = False,
        planes: int = 1) -> bytes:
    """A device-independent bitmap of `pixels` (rows top first, each pixel (r, g, b) or (r, g, b, a))."""
    height, width = len(pixels), len(pixels[0])
    rows = []
    for row in pixels:
        line = b""
        for pixel in row:
            r, g, b = pixel[:3]
            a = pixel[3] if len(pixel) > 3 else 0
            if masks is not None:
                value = 0
                for channel, mask in zip((r, g, b, a), (*masks, alpha_mask)):
                    if mask:
                        value |= channel << ((mask & -mask).bit_length() - 1)
                line += struct.pack("<I", value)
            elif bits == 24:
                line += bytes((b, g, r))
            else:
                line += bytes((b, g, r, a))
        rows.append(line + b"\x00" * (-len(line) % 4))
    body = b"".join(rows if top_down else reversed(rows))
    head = struct.pack("<IiiHHIIiiII", header, width, -height if top_down else height, planes, bits, compression,
                       len(body), 0, 0, colours, 0)
    if header > 40:
        head += struct.pack("<IIII", *(masks or (0, 0, 0)), alpha_mask)
        head = head.ljust(header, b"\x00")
    elif masks is not None:
        head += struct.pack("<III", *masks)
    return head + b"\x00" * (4 * colours) + body


def read_png(data: bytes) -> tuple[int, list[list[tuple[int, ...]]]]:
    """(colour type, rows of pixels) of a PNG whose rows all use filter 0."""
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    at, idat, header = 8, b"", None
    while at < len(data):
        length = struct.unpack(">I", data[at:at + 4])[0]
        kind, body = data[at + 4:at + 8], data[at + 8:at + 8 + length]
        assert struct.unpack(">I", data[at + 8 + length:at + 12 + length])[0] == zlib.crc32(kind + body) & 0xFFFFFFFF
        if kind == b"IHDR":
            header = struct.unpack(">IIBBBBB", body)
        elif kind == b"IDAT":
            idat += body
        at += 12 + length
    assert header is not None
    width, height, depth, colour_type = header[:4]
    assert depth == 8
    step = 4 if colour_type == 6 else 3
    raw = zlib.decompress(idat)
    line = width * step + 1
    rows = []
    for row in range(height):
        chunk = raw[row * line:(row + 1) * line]
        assert chunk[0] == 0
        rows.append([tuple(chunk[1 + x * step:1 + (x + 1) * step]) for x in range(width)])
    return colour_type, rows


PICTURE = [[RED, GREEN, BLUE], [WHITE, BLUE, RED]]  # three wide: a 24-bit row is padded from 9 bytes to 12


def test_a_24_bit_bitmap_stored_bottom_up_with_padded_rows_becomes_its_pixels() -> None:
    assert read_png(clipboard.dib_to_png(dib(PICTURE))) == (2, PICTURE)


def test_a_bitmap_stored_top_down_becomes_its_pixels() -> None:
    assert read_png(clipboard.dib_to_png(dib(PICTURE, top_down=True))) == (2, PICTURE)


def test_a_32_bit_bitmap_keeps_its_alpha_when_any_alpha_byte_is_set() -> None:
    pixels = [[(255, 0, 0, 255), (0, 255, 0, 128)], [(0, 0, 255, 0), (1, 2, 3, 64)]]
    assert read_png(clipboard.dib_to_png(dib(pixels, 32))) == (6, pixels)


def test_a_32_bit_bitmap_whose_alpha_is_all_zero_is_opaque() -> None:
    pixels = [[(255, 0, 0, 0), (0, 255, 0, 0)]]
    assert read_png(clipboard.dib_to_png(dib(pixels, 32))) == (2, [[RED, GREEN]])


def test_bitfields_after_a_plain_header_are_read_from_their_masks() -> None:
    assert read_png(clipboard.dib_to_png(dib(PICTURE, 32, compression=3, masks=BGRA))) == (2, PICTURE)


def test_bitfields_in_a_v5_header_in_another_order_with_alpha_are_read_from_their_masks() -> None:
    pixels = [[(255, 0, 0, 255), (0, 255, 0, 10)], [(0, 0, 255, 0), (9, 8, 7, 200)]]
    rgba = (0x000000FF, 0x0000FF00, 0x00FF0000)
    data = dib(pixels, 32, compression=3, header=124, masks=rgba, alpha_mask=0xFF000000, top_down=True)
    assert read_png(clipboard.dib_to_png(data)) == (6, pixels)


def test_masks_repeated_after_a_v5_header_as_windows_writes_them_are_passed_over() -> None:
    """The bitmap Windows makes itself (a screenshot key's picture asked for as CF_DIBV5): a 124-byte header holding
    the masks, the same three masks again, then the rows. Read without that, every row is three pixels off."""
    pixels = [[RED, GREEN, BLUE, WHITE], [WHITE, BLUE, RED, GREEN]]
    plain = dib(pixels, 32, compression=3, header=124, masks=BGRA)
    made = plain[:124] + struct.pack("<III", *BGRA) + plain[124:]
    assert read_png(clipboard.dib_to_png(made)) == (2, pixels)
    assert read_png(clipboard.dib_to_png(plain)) == (2, pixels)  # and one without them is read as before


def test_a_colour_table_a_true_colour_bitmap_carries_is_passed_over() -> None:
    assert read_png(clipboard.dib_to_png(dib(PICTURE, colours=2))) == (2, PICTURE)


@pytest.mark.parametrize("data", [
    dib(PICTURE, 8),  # a palette
    dib(PICTURE, 24, compression=1),  # compressed
    dib(PICTURE, 16, compression=3, masks=(0xF800, 0x07E0, 0x001F)),  # 16-bit
    dib(PICTURE, 32, compression=3, masks=(0x3FF00000, 0x000FFC00, 0x000003FF)),  # masks that are not whole bytes
    dib(PICTURE)[:30],  # the header cut short
    dib(PICTURE)[:-5],  # the rows cut short
    dib(PICTURE, planes=2),
], ids=["palette", "compressed", "16-bit", "ten-bit-masks", "short-header", "short-rows", "planes"])
def test_any_other_bitmap_is_a_format_abc_does_not_read(data: bytes) -> None:
    with pytest.raises(ClipboardError) as raised:
        clipboard.dib_to_png(data)
    assert str(raised.value) == clipboard.NOT_READ


# --- the Windows reader's order ----------------------------------------------------------------------------------------

PNG_FORMAT = 49_999  # what RegisterClipboardFormatW("PNG") gives in the fake


class FakeClip:
    """The clipboard calls `read_windows` makes, played from what the test puts in it."""

    def __init__(self, formats: dict[int, bytes] | None = None, files: Sequence[str] = (),
                 opens: Sequence[bool] = ()) -> None:
        self.formats = dict(formats or {})
        self.dropped = list(files)
        self.opens = list(opens)
        self.closed = 0
        self.open_calls = 0

    def open(self) -> bool:
        self.open_calls += 1
        return self.opens.pop(0) if self.opens else True

    def close(self) -> None:
        self.closed += 1

    def register(self, name: str) -> int:
        assert name == "PNG"
        return PNG_FORMAT

    def available(self, fmt: int) -> bool:
        return fmt in self.formats or (fmt == CF_HDROP and bool(self.dropped))

    def data(self, fmt: int) -> bytes | None:
        return self.formats.get(fmt)

    def files(self) -> list[str]:
        return list(self.dropped)


def read(clip: FakeClip, **kw: Any) -> ImageAttachment | None:
    return clipboard.read_windows(clip, sleep=lambda seconds: None, **kw)


def test_the_registered_png_format_comes_first_as_it_is() -> None:
    clip = FakeClip({PNG_FORMAT: b"\x89PNG\r\n\x1a\npng bytes", CF_DIB: dib(PICTURE), CF_DIBV5: dib(PICTURE)}, files=["C:\\a.png"])
    assert read(clip) == ImageAttachment(data=b"\x89PNG\r\n\x1a\npng bytes", media_type="image/png")
    assert clip.closed == 1


def test_a_copied_image_file_comes_next_as_its_path() -> None:
    clip = FakeClip({CF_DIB: dib(PICTURE)}, files=["C:\\photos\\cat.JPEG"])
    assert read(clip) == ImageAttachment(path="C:\\photos\\cat.JPEG", media_type="image/jpeg")
    assert clip.closed == 1


@pytest.mark.parametrize("files", [["C:\\a.png", "C:\\b.png"], ["C:\\notes.txt"]], ids=["two-files", "not-an-image"])
def test_other_copied_files_leave_the_bitmap_to_be_read(files: list[str]) -> None:
    clip = FakeClip({CF_DIB: dib(PICTURE)}, files=files)
    found = read(clip)
    assert found is not None and found.path is None and read_png(found.data or b"") == (2, PICTURE)


def test_the_v5_bitmap_comes_before_the_plain_one() -> None:
    clip = FakeClip({CF_DIBV5: dib(PICTURE, top_down=True), CF_DIB: b"not read"})
    found = read(clip)
    assert found is not None and read_png(found.data or b"") == (2, PICTURE)


def test_a_clipboard_with_no_picture_gives_none_and_is_closed() -> None:
    clip = FakeClip({13: b"t\x00e\x00x\x00t\x00"})  # CF_UNICODETEXT
    assert read(clip) is None and clip.closed == 1


def test_a_clipboard_another_program_holds_is_tried_again() -> None:
    clip = FakeClip({PNG_FORMAT: b"\x89PNG\r\n\x1a\npng bytes"}, opens=[False, False, True])
    assert read(clip) == ImageAttachment(data=b"\x89PNG\r\n\x1a\npng bytes")
    assert clip.open_calls == 3 and clip.closed == 1


def test_a_clipboard_held_all_along_is_one_line_and_is_not_closed() -> None:
    clip = FakeClip({PNG_FORMAT: b"png bytes"}, opens=[False] * 5)
    with pytest.raises(ClipboardError) as raised:
        read(clip, tries=5)
    assert str(raised.value) == clipboard.HELD and clip.open_calls == 5 and clip.closed == 0


def test_a_bitmap_abc_does_not_read_is_one_line_and_the_clipboard_is_closed() -> None:
    clip = FakeClip({CF_DIB: dib(PICTURE, 8)})
    with pytest.raises(ClipboardError, match="format abc does not read"):
        read(clip)
    assert clip.closed == 1


# --- macOS and Linux, through a fake runner ----------------------------------------------------------------------------


class FakeRunner:
    """Answers each command with the next of `answers` (a `ToolResult`, an exception to raise, or a callable given the
    command), and keeps the commands."""

    def __init__(self, *answers: Any) -> None:
        self.answers = list(answers)
        self.commands: list[list[str]] = []

    def __call__(self, argv: Sequence[str], timeout: float) -> ToolResult:
        assert timeout == clipboard.TOOL_SECONDS
        self.commands.append(list(argv))
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer(argv) if callable(answer) else answer


def _writes_png(argv: Sequence[str]) -> ToolResult:
    Path(argv[-1]).write_bytes(b"\x89PNG\r\n\x1a\npng from osascript")
    return ToolResult(0, b"ok\n")


def test_macos_reads_the_png_osascript_writes_and_deletes_the_file(tmp_path: Path) -> None:
    runner = FakeRunner(_writes_png)
    assert clipboard.read_macos(runner, temp_dir=str(tmp_path)) == ImageAttachment(data=b"\x89PNG\r\n\x1a\npng from osascript")
    command, = runner.commands
    assert command[0] == "osascript" and command[1::2][:len(clipboard.MAC_SCRIPT)] == ["-e"] * len(clipboard.MAC_SCRIPT)
    assert "«class PNGf»" in " ".join(command) and Path(command[-1]).parent == tmp_path
    assert list(tmp_path.iterdir()) == []


def test_macos_with_no_picture_gives_none(tmp_path: Path) -> None:
    assert clipboard.read_macos(FakeRunner(ToolResult(0, b"none\n")), temp_dir=str(tmp_path)) is None
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(("answer", "line"), [
    (ToolResult(1, b"", b"first\nexecution error: Not authorised. (-1743)\n"),
     clipboard.TOOL_FAILED.format(tool="osascript", error="execution error: Not authorised. (-1743)")),
    (subprocess.TimeoutExpired("osascript", 5), clipboard.TOOL_SLOW.format(tool="osascript", seconds=5)),
    (FileNotFoundError(2, "No such file or directory"),
     clipboard.TOOL_FAILED.format(tool="osascript", error="No such file or directory")),
], ids=["fails", "slow", "missing"])
def test_macos_failures_are_one_line(tmp_path: Path, answer: Any, line: str) -> None:
    with pytest.raises(ClipboardError) as raised:
        clipboard.read_macos(FakeRunner(answer), temp_dir=str(tmp_path))
    assert str(raised.value) == line and list(tmp_path.iterdir()) == []


def _which(*present: str) -> Any:
    return lambda name: f"/usr/bin/{name}" if name in present else None


def test_linux_on_wayland_asks_wl_paste_for_its_types_then_the_png() -> None:
    runner = FakeRunner(ToolResult(0, b"text/plain\nimage/png\n"), ToolResult(0, b"\x89PNG\r\n\x1a\npng bytes"))
    found = clipboard.read_linux(runner, {"WAYLAND_DISPLAY": "wayland-0"}, _which("wl-paste", "xclip"))
    assert found == ImageAttachment(data=b"\x89PNG\r\n\x1a\npng bytes")
    assert runner.commands == [["wl-paste", "--list-types"], ["wl-paste", "--no-newline", "--type", "image/png"]]


@pytest.mark.parametrize(("env", "present"), [({}, ("wl-paste", "xclip")), ({"WAYLAND_DISPLAY": "w"}, ("xclip",))],
                         ids=["x11", "wayland-without-wl-paste"])
def test_linux_otherwise_asks_xclip(env: dict[str, str], present: tuple[str, ...]) -> None:
    runner = FakeRunner(ToolResult(0, b"TARGETS\nimage/png\n"), ToolResult(0, b"\x89PNG\r\n\x1a\npng bytes"))
    assert clipboard.read_linux(runner, env, _which(*present)) == ImageAttachment(data=b"\x89PNG\r\n\x1a\npng bytes")
    assert runner.commands == [["xclip", "-selection", "clipboard", "-t", "TARGETS", "-o"],
                               ["xclip", "-selection", "clipboard", "-t", "image/png", "-o"]]


def test_linux_with_neither_tool_names_both() -> None:
    with pytest.raises(ClipboardError) as raised:
        clipboard.read_linux(FakeRunner(), {"WAYLAND_DISPLAY": "w"}, _which())
    assert str(raised.value) == clipboard.NO_TOOL and "wl-paste" in clipboard.NO_TOOL and "xclip" in clipboard.NO_TOOL


def test_linux_with_no_png_in_the_clipboard_gives_none_and_asks_for_nothing_more() -> None:
    runner = FakeRunner(ToolResult(0, b"UTF8_STRING\ntext/plain\n"))
    assert clipboard.read_linux(runner, {}, _which("xclip")) is None and len(runner.commands) == 1


@pytest.mark.parametrize(("answers", "line"), [
    ((ToolResult(1, b"", b"Error: target TARGETS not available\n"),),
     clipboard.TOOL_FAILED.format(tool="xclip", error="Error: target TARGETS not available")),
    ((ToolResult(0, b"image/png\n"), ToolResult(1)), clipboard.TOOL_FAILED.format(tool="xclip", error="exit code 1")),
    ((subprocess.TimeoutExpired("xclip", 5),), clipboard.TOOL_SLOW.format(tool="xclip", seconds=5)),
], ids=["types-fail", "read-fails", "slow"])
def test_linux_failures_are_one_line(answers: tuple[Any, ...], line: str) -> None:
    with pytest.raises(ClipboardError) as raised:
        clipboard.read_linux(FakeRunner(*answers), {}, _which("xclip"))
    assert str(raised.value) == line

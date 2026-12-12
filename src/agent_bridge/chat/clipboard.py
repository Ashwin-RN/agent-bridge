"""Reading an image from the OS clipboard, for abc's paste-image key. No Textual here.

`read_image()` gives the clipboard's image as an `ImageAttachment` (bytes, or the path of an image file copied in a
file manager), None when the clipboard holds no image, or raises `ClipboardError` with one line fit to show. It
blocks: the screen runs it in a thread. Nothing is written to the clipboard.

- Windows: `ctypes` on user32, kernel32 and shell32. The clipboard is opened (tried again for a moment while another
  program holds it) and always closed. The registered `PNG` format is taken as it is when its bytes are a PNG (a
  program may put anything under that name: then it is passed over as if absent); else a copied file list
  (`CF_HDROP`) of exactly one image file, as its path (the screen reads it and checks its bytes); else `CF_DIBV5`,
  else `CF_DIB`, turned into a PNG by `dib_to_png`. The calls go through a small seam (`WindowsClipboard`) so that
  the order can be tested without the real clipboard.
- macOS: `osascript` writes the clipboard's PNG data to a temp file, read and deleted here.
- Linux: `wl-paste` when `WAYLAND_DISPLAY` is set and it is installed, else `xclip`; each is asked first which
  types the clipboard holds, then for `image/png`.
- On macOS and Linux what the tool hands over is taken only when its bytes are a PNG; else it is refused (`NOT_READ`).

Each outside program gets `TOOL_SECONDS`. The macOS and Linux readers are written from the tools' documentation and
were not run on those systems (see the known limits); their command lines and failures are tested with a fake runner.
"""

from __future__ import annotations

import os
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import zlib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from agent_bridge.chat.contract import ImageAttachment
from agent_bridge.chat.images import MEDIA_TYPES, kind_of, media_type

TOOL_SECONDS = 5.0
OPEN_TRIES = 10  # the clipboard is tried this many times while another program holds it
OPEN_WAIT = 0.03
# A bitmap is converted in memory, in several copies. Two 4K screens side by side are 16.6 million pixels.
MAX_PIXELS = 20_000_000
MAX_CLIPBOARD_BYTES = MAX_PIXELS * 4 + 4096  # the largest bitmap converted, with its header and masks

# Lines shown to the user.
HELD = "Another program is holding the clipboard. Try again in a moment."
NOT_READ = "The clipboard's picture is in a format abc does not read."
TOO_MANY_PIXELS = ("The clipboard's picture is {width:,} by {height:,} pixels, more than abc converts: the limit is "
                   "{limit:,} pixels.")
TOO_MANY_BYTES = "The clipboard's picture is {size:,} bytes, more than abc reads from the clipboard: the limit is {limit:,}."
NO_TOOL = "abc reads the clipboard with wl-paste (Wayland) or xclip (X11), and neither is installed."
TOOL_FAILED = "{tool} could not read the clipboard: {error}"
TOOL_SLOW = "{tool} did not answer within {seconds:g} seconds."
WINDOWS_FAILED = "Windows did not give abc the clipboard: {error}"

# Clipboard formats (winuser.h).
CF_DIB = 8
CF_HDROP = 15
CF_DIBV5 = 17

# Bitmap compression values (wingdi.h) that `dib_to_png` reads.
BI_RGB = 0
BI_BITFIELDS = 3


class ClipboardError(Exception):
    """The clipboard could not be read. The message is one line fit to show."""


class PictureRefused(ClipboardError):
    """The clipboard was read and holds a picture abc does not take (its format, its size)."""


def read_image() -> ImageAttachment | None:
    """The clipboard's image, None when it holds none. Raises `ClipboardError`. Blocking."""
    if sys.platform == "win32":
        return read_windows(Win32Clipboard())
    if sys.platform == "darwin":
        return read_macos(run_tool)
    return read_linux(run_tool, os.environ, shutil.which)


# --- Windows ---------------------------------------------------------------------------------------


class WindowsClipboard(Protocol):
    """The few clipboard calls `read_windows` makes, so a test can play them."""

    def open(self) -> bool: ...

    def close(self) -> None: ...

    def register(self, name: str) -> int: ...

    def available(self, fmt: int) -> bool: ...

    def data(self, fmt: int) -> bytes | None: ...

    def files(self) -> list[str]: ...


def read_windows(clip: WindowsClipboard, *, tries: int = OPEN_TRIES, wait: float = OPEN_WAIT,
                 sleep: Callable[[float], None] = time.sleep) -> ImageAttachment | None:
    """The Windows clipboard's image, in the order the module's notes give. The clipboard is always closed, and
    closed before a bitmap is converted: the conversion of a large one takes seconds, and no other program can
    copy while abc holds the clipboard."""
    for attempt in range(tries):
        if clip.open():
            break
        if attempt + 1 < tries:
            sleep(wait)
    else:
        raise ClipboardError(HELD)
    try:
        png = clip.register("PNG")
        if png and clip.available(png):
            data = clip.data(png)
            if data and kind_of(data) == "image/png":  # else what a program put there under that name is no PNG
                return ImageAttachment(data=data, media_type="image/png")
        if clip.available(CF_HDROP):
            files = clip.files()
            if len(files) == 1 and Path(files[0]).suffix.lower() in MEDIA_TYPES:
                return ImageAttachment(path=files[0], media_type=media_type(files[0]))
        bitmap = None
        for fmt in (CF_DIBV5, CF_DIB):
            if clip.available(fmt):
                bitmap = clip.data(fmt)
                if bitmap:
                    break
    finally:
        clip.close()
    return ImageAttachment(data=dib_to_png(bitmap), media_type="image/png") if bitmap else None


class Win32Clipboard:
    """The real calls, made with `ctypes` with their full argument and result types (handles are 64 bits wide on
    a 64-bit Windows). Built when a paste asks for it, never at import."""

    def __init__(self) -> None:
        import ctypes
        from ctypes import wintypes

        self._ctypes = ctypes
        user32 = ctypes.WinDLL("user32", use_last_error=True)  # type: ignore[attr-defined]
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)  # type: ignore[attr-defined]
        user32.OpenClipboard.argtypes = [wintypes.HWND]
        user32.OpenClipboard.restype = wintypes.BOOL
        user32.CloseClipboard.argtypes = []
        user32.CloseClipboard.restype = wintypes.BOOL
        user32.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
        user32.RegisterClipboardFormatW.restype = wintypes.UINT
        user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
        user32.IsClipboardFormatAvailable.restype = wintypes.BOOL
        user32.GetClipboardData.argtypes = [wintypes.UINT]
        user32.GetClipboardData.restype = wintypes.HANDLE
        kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalLock.restype = wintypes.LPVOID
        kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalUnlock.restype = wintypes.BOOL
        kernel32.GlobalSize.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalSize.restype = ctypes.c_size_t
        shell32.DragQueryFileW.argtypes = [wintypes.HANDLE, wintypes.UINT, wintypes.LPWSTR, wintypes.UINT]
        shell32.DragQueryFileW.restype = wintypes.UINT
        self._user32, self._kernel32, self._shell32 = user32, kernel32, shell32

    def open(self) -> bool:
        return bool(self._user32.OpenClipboard(None))

    def close(self) -> None:
        self._user32.CloseClipboard()

    def register(self, name: str) -> int:
        return int(self._user32.RegisterClipboardFormatW(name))

    def available(self, fmt: int) -> bool:
        return bool(self._user32.IsClipboardFormatAvailable(fmt))

    def data(self, fmt: int) -> bytes | None:
        handle = self._user32.GetClipboardData(fmt)
        if not handle:
            return None
        size = self._kernel32.GlobalSize(handle)
        if size > MAX_CLIPBOARD_BYTES:  # before anything of it is copied
            raise PictureRefused(TOO_MANY_BYTES.format(size=size, limit=MAX_CLIPBOARD_BYTES))
        pointer = self._kernel32.GlobalLock(handle)
        if not pointer:
            raise ClipboardError(WINDOWS_FAILED.format(error=self._ctypes.WinError(self._ctypes.get_last_error())))
        try:
            return self._ctypes.string_at(pointer, size)
        finally:
            self._kernel32.GlobalUnlock(handle)

    def files(self) -> list[str]:
        handle = self._user32.GetClipboardData(CF_HDROP)
        if not handle:
            return []
        count = self._shell32.DragQueryFileW(handle, 0xFFFFFFFF, None, 0)
        names = []
        for index in range(count):
            length = self._shell32.DragQueryFileW(handle, index, None, 0)
            buffer = self._ctypes.create_unicode_buffer(length + 1)
            self._shell32.DragQueryFileW(handle, index, buffer, length + 1)
            names.append(buffer.value)
        return names


def dib_to_png(data: bytes) -> bytes:
    """A Windows device-independent bitmap (the bytes of `CF_DIB` or `CF_DIBV5`: its header, then any masks and
    colour table, then its rows) as PNG bytes. Read: 24-bit and 32-bit `BI_RGB`, and 32-bit `BI_BITFIELDS` whose
    masks are whole bytes (in the header, after it, or both, as Windows writes the bitmap it makes itself), rows
    bottom-up or top-down, each padded to four bytes. A 32-bit picture keeps its alpha
    when any alpha byte is not zero, and is opaque otherwise (many programs leave it at zero). Anything else (a
    palette, compression, a header cut short) raises `ClipboardError`."""
    if len(data) < 40:
        raise PictureRefused(NOT_READ)
    header_size, width, height, planes, bits, compression = struct.unpack_from("<IiiHHI", data, 0)
    colours_used = struct.unpack_from("<I", data, 32)[0]
    if header_size < 40 or header_size > len(data) or width <= 0 or height == 0 or planes != 1:
        raise PictureRefused(NOT_READ)
    if bits not in (24, 32) or compression not in (BI_RGB, BI_BITFIELDS) or (
            compression == BI_BITFIELDS and bits != 32):
        raise PictureRefused(NOT_READ)
    if width * abs(height) > MAX_PIXELS:  # before any copy of its rows is made
        raise PictureRefused(TOO_MANY_PIXELS.format(width=width, height=abs(height), limit=MAX_PIXELS))
    offset = header_size
    alpha_mask = 0
    repeat = 0  # the bytes of the masks repeated after the header, when the rows fit behind them
    if compression == BI_BITFIELDS:
        if header_size >= 52:  # BITMAPV2INFOHEADER and later hold the masks
            masks = struct.unpack_from("<III", data, 40)
            # The bitmap Windows makes by itself from another format (a screenshot key's picture asked for as
            # `CF_DIBV5`) repeats the three masks after the header, and its rows start after them. A picture whose
            # first three pixels are those very twelve bytes (red, green, blue) is told from it by its length: the
            # masks are repeated only when the rows fit behind them.
            if data[header_size:header_size + 12] == data[40:52]:
                repeat = 12
        else:  # BITMAPINFOHEADER: three masks follow it
            if len(data) < header_size + 12:
                raise PictureRefused(NOT_READ)
            masks = struct.unpack_from("<III", data, header_size)
            offset += 12
        if header_size >= 56:
            alpha_mask = struct.unpack_from("<I", data, 52)[0]
        channels = [_byte_of(mask) for mask in masks]
        alpha = _byte_of(alpha_mask) if alpha_mask else None
        if None in channels or (alpha_mask and alpha is None):
            raise PictureRefused(NOT_READ)
        red, green, blue = channels  # type: ignore[misc]
    else:
        red, green, blue = 2, 1, 0  # stored blue, green, red
        alpha = 3 if bits == 32 else None
    offset += 4 * colours_used  # a colour table a true-colour bitmap may still carry
    rows = abs(height)
    step = bits // 8
    stride = (width * step + 3) & ~3
    if repeat and offset + repeat + stride * rows <= len(data):
        offset += repeat
    if offset + stride * rows > len(data):
        raise PictureRefused(NOT_READ)
    order = range(rows - 1, -1, -1) if height > 0 else range(rows)  # bottom-up when the height is positive
    pixels = b"".join(data[offset + row * stride: offset + row * stride + width * step] for row in order)
    count = width * rows
    has_alpha = alpha is not None and pixels[alpha::step].count(0) != count
    out_step = 4 if has_alpha else 3
    out = bytearray(count * out_step)
    out[0::out_step] = pixels[red::step]  # type: ignore[index]
    out[1::out_step] = pixels[green::step]  # type: ignore[index]
    out[2::out_step] = pixels[blue::step]  # type: ignore[index]
    if has_alpha:
        out[3::out_step] = pixels[alpha::step]  # type: ignore[index]
    line = width * out_step
    raw = b"".join(b"\x00" + out[row * line:(row + 1) * line] for row in range(rows))  # filter 0 on each row
    return _png(width, rows, 6 if has_alpha else 2, raw)


def _byte_of(mask: int) -> int | None:
    """The byte of a 32-bit pixel a mask selects, when it selects exactly one whole byte."""
    for index in range(4):
        if mask == 0xFF << (8 * index):
            return index
    return None


def _png(width: int, height: int, colour_type: int, raw: bytes) -> bytes:
    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)

    header = struct.pack(">IIBBBBB", width, height, 8, colour_type, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(raw, 6))
            + chunk(b"IEND", b""))


# --- macOS and Linux -------------------------------------------------------------------------------


def _png_from(data: bytes) -> ImageAttachment:
    """What a tool handed over as the clipboard's PNG, when its bytes are one. Raises `PictureRefused` otherwise."""
    if kind_of(data) != "image/png":
        raise PictureRefused(NOT_READ)
    return ImageAttachment(data=data, media_type="image/png")


@dataclass(frozen=True)
class ToolResult:
    returncode: int
    stdout: bytes = b""
    stderr: bytes = b""


Runner = Callable[[Sequence[str], float], ToolResult]


def run_tool(argv: Sequence[str], timeout: float) -> ToolResult:
    """Runs one outside program, its output kept. Raises `FileNotFoundError` when it is not there and
    `subprocess.TimeoutExpired` when it takes longer than `timeout`."""
    done = subprocess.run(list(argv), capture_output=True, timeout=timeout, check=False, stdin=subprocess.DEVNULL)
    return ToolResult(done.returncode, done.stdout, done.stderr)


def _run(runner: Runner, tool: str, argv: Sequence[str]) -> ToolResult:
    try:
        return runner(argv, TOOL_SECONDS)
    except subprocess.TimeoutExpired as exc:
        raise ClipboardError(TOOL_SLOW.format(tool=tool, seconds=TOOL_SECONDS)) from exc
    except OSError as exc:
        raise ClipboardError(TOOL_FAILED.format(tool=tool, error=exc.strerror or exc)) from exc


def _failed(tool: str, result: ToolResult) -> ClipboardError:
    said = result.stderr.decode("utf-8", "replace").strip().splitlines()
    return ClipboardError(TOOL_FAILED.format(tool=tool, error=said[-1] if said else f"exit code {result.returncode}"))


# The script asks for the clipboard as PNG and says "none" when it holds no picture, so that no error text has to
# be read to tell the two apart.
MAC_SCRIPT = (
    "on run argv",
    "try",
    "set png to (the clipboard as «class PNGf»)",
    "on error",
    'return "none"',
    "end try",
    "set f to open for access (POSIX file (item 1 of argv)) with write permission",
    "set eof f to 0",
    "write png to f",
    "close access f",
    'return "ok"',
    "end run",
)


def mac_command(path: str) -> list[str]:
    argv = ["osascript"]
    for line in MAC_SCRIPT:
        argv += ["-e", line]
    return [*argv, path]


def read_macos(runner: Runner, *, temp_dir: str | None = None) -> ImageAttachment | None:
    """The macOS clipboard's image as PNG, through `osascript` and a temp file deleted here."""
    handle, name = tempfile.mkstemp(prefix="abc-clipboard-", suffix=".png", dir=temp_dir)
    os.close(handle)
    path = Path(name)
    try:
        result = _run(runner, "osascript", mac_command(name))
        if result.returncode != 0:
            raise _failed("osascript", result)
        if result.stdout.strip() == b"none":
            return None
        data = path.read_bytes()
        return _png_from(data) if data else None
    except OSError as exc:
        raise ClipboardError(TOOL_FAILED.format(tool="osascript", error=exc.strerror or exc)) from exc
    finally:
        path.unlink(missing_ok=True)


def linux_commands(env: Mapping[str, str], which: Callable[[str], Any]) -> tuple[str, list[str], list[str]] | None:
    """The tool, the command that lists the clipboard's types and the one that gives its PNG, or None when neither
    tool is there."""
    if env.get("WAYLAND_DISPLAY") and which("wl-paste"):
        return "wl-paste", ["wl-paste", "--list-types"], ["wl-paste", "--no-newline", "--type", "image/png"]
    if which("xclip"):
        return ("xclip", ["xclip", "-selection", "clipboard", "-t", "TARGETS", "-o"],
                ["xclip", "-selection", "clipboard", "-t", "image/png", "-o"])
    return None


def read_linux(runner: Runner, env: Mapping[str, str], which: Callable[[str], Any]) -> ImageAttachment | None:
    """The Linux clipboard's image as PNG, through `wl-paste` or `xclip`."""
    commands = linux_commands(env, which)
    if commands is None:
        raise ClipboardError(NO_TOOL)
    tool, list_types, read_png = commands
    listed = _run(runner, tool, list_types)
    if listed.returncode != 0:
        raise _failed(tool, listed)  # the tool's own last line says why (with nothing copied, too)
    types = {line.strip() for line in listed.stdout.decode("utf-8", "replace").splitlines()}
    if "image/png" not in types:
        return None
    result = _run(runner, tool, read_png)
    if result.returncode != 0:
        raise _failed(tool, result)
    return _png_from(result.stdout) if result.stdout else None

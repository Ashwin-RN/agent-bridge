"""Image paste, what a review of it found: a window's numbering starts after the marks in the history it loaded; an
image read slowly is attached only to the draft it was pasted into; Ctrl+V still pastes abc's own text when the
clipboard cannot be read; the Windows clipboard is closed before a bitmap is converted, and a picture too large to
convert is refused before any of it is copied; a path on another machine is never looked at.

The clipboard is a stand-in everywhere. The last tests run the real `Win32Clipboard.data` and `files` (Windows only)
against memory this process allocates itself, behind a stand-in for user32: the clipboard is never opened.
"""

from __future__ import annotations

import struct
import sys
from typing import Any

import pytest
from test_chat_clipboard import FakeClip, dib, read
from test_chat_images import picture

from agent_bridge.chat import clipboard, images
from agent_bridge.chat.clipboard import CF_DIB, CF_DIBV5


@pytest.fixture(autouse=True)
def _no_real_clipboard(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test may read the real clipboard: it is the owner's."""

    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a test reached the real clipboard")

    monkeypatch.setattr(clipboard, "read_image", refuse)


# --- a window's numbering ---------------------------------------------------------------------------------------------


def test_the_first_number_is_one_past_the_highest_mark_in_the_recalled_texts() -> None:
    assert images.first_number([]) == 1
    assert images.first_number(["no mark here"]) == 1
    assert images.first_number(["compare [Image #2] with [Image #7]", "[Image #4] look"]) == 8
    store = images.ImageStore(first=images.first_number(["[Image #3] look"]))
    assert store.add(picture(1)) == 4 and store.add(picture(2)) == 5


def test_a_mark_with_a_number_abc_never_gave_does_not_move_the_numbering() -> None:
    assert images.first_number(["[Image #99999999999999999999] and [Image #2]"]) == 3


# --- the Windows clipboard: closed before the conversion, and a size limit before any copy ------------------------------


@pytest.mark.parametrize("fmt", [CF_DIBV5, CF_DIB])
def test_the_clipboard_is_closed_before_a_bitmap_is_converted(fmt: int, monkeypatch: pytest.MonkeyPatch) -> None:
    clip = FakeClip({fmt: dib([[(1, 2, 3)]])})
    convert = clipboard.dib_to_png
    closed_at_conversion: list[int] = []

    def watched(data: bytes) -> bytes:
        closed_at_conversion.append(clip.closed)
        return convert(data)

    monkeypatch.setattr(clipboard, "dib_to_png", watched)
    found = read(clip)
    assert found is not None and found.media_type == "image/png"
    assert closed_at_conversion == [1] and clip.closed == 1


def test_a_bitmap_of_more_pixels_than_abc_converts_is_refused_by_its_header() -> None:
    width, height = 5_000, 4_001
    assert width * height > clipboard.MAX_PIXELS
    # The header alone: were a row of it looked for, the bitmap would be refused as cut short (`NOT_READ`).
    header = struct.pack("<IiiHHIIiiII", 40, width, height, 1, 32, 0, 0, 0, 0, 0, 0)
    for data in (header, struct.pack("<IiiHHIIiiII", 40, width, -height, 1, 32, 0, 0, 0, 0, 0, 0)):
        with pytest.raises(clipboard.PictureRefused) as caught:
            clipboard.dib_to_png(data)
        assert str(caught.value) == clipboard.TOO_MANY_PIXELS.format(width=width, height=height,
                                                                     limit=clipboard.MAX_PIXELS)


def test_a_bitmap_of_as_many_pixels_as_the_limit_is_converted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(clipboard, "MAX_PIXELS", 6)
    assert clipboard.dib_to_png(dib([[(1, 2, 3)] * 3] * 2))[:8] == b"\x89PNG\r\n\x1a\n"
    with pytest.raises(clipboard.PictureRefused):
        clipboard.dib_to_png(dib([[(1, 2, 3)] * 7]))


# --- a path on another machine ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("text", [
    "\\\\server\\share\\a.png", "//server/share/a.png", "\\\\.\\pipe\\a.png", "\\\\?\\C:\\pictures\\a.png",
    "file:////server/share/a.png", "file://localhost//server/share/a.png", '"\\\\server\\share\\a.png"',
])
def test_a_pasted_path_on_another_machine_or_a_device_is_not_a_path(text: str) -> None:
    assert images.pasted_path(text) is None


# --- the real Windows calls, against memory of this process -----------------------------------------------------------

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="the Windows clipboard calls")


class _Memory:
    """Global memory blocks of this process, as the clipboard hands them out, freed at the end."""

    def __init__(self) -> None:
        import ctypes
        from ctypes import wintypes

        self.ctypes = ctypes
        self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        self.kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
        self.kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
        self.kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
        self.kernel32.GlobalFree.restype = wintypes.HGLOBAL
        self.kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
        self.kernel32.GlobalLock.restype = wintypes.LPVOID
        self.kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
        self.kernel32.GlobalUnlock.restype = wintypes.BOOL
        self.kernel32.GlobalFlags.argtypes = [wintypes.HGLOBAL]
        self.kernel32.GlobalFlags.restype = wintypes.UINT
        self.handles: list[int] = []

    def block(self, payload: bytes) -> int:
        handle = self.kernel32.GlobalAlloc(2, len(payload))  # GMEM_MOVEABLE, as the clipboard's blocks are
        assert handle
        pointer = self.kernel32.GlobalLock(handle)
        self.ctypes.memmove(pointer, payload, len(payload))
        self.kernel32.GlobalUnlock(handle)
        self.handles.append(handle)
        return handle

    def locks(self, handle: int) -> int:
        return self.kernel32.GlobalFlags(handle) & 0xFF

    def free(self) -> None:
        for handle in self.handles:
            self.kernel32.GlobalFree(handle)


class _User32:
    """Stands in for user32: `GetClipboardData` gives the block of this test, and nothing opens the clipboard."""

    def __init__(self, handle: int | None) -> None:
        self.handle = handle

    def GetClipboardData(self, fmt: int) -> int | None:  # noqa: N802
        return self.handle

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"a test reached the real clipboard: {name}")


@pytest.fixture
def memory() -> Any:
    held = _Memory()
    yield held
    held.free()


def _windows_clipboard(handle: int | None) -> clipboard.Win32Clipboard:
    clip = clipboard.Win32Clipboard()  # its own declarations of kernel32 and shell32 are the ones run below
    clip._user32 = _User32(handle)
    return clip


@windows_only
@pytest.mark.parametrize("size", [1, 13, 4096, 1_000_003])
def test_the_windows_data_call_gives_the_whole_block_and_leaves_it_unlocked(memory: Any, size: int) -> None:
    payload = bytes(index * 7 % 251 for index in range(size))
    handle = memory.block(payload)
    assert _windows_clipboard(handle).data(CF_DIB) == payload
    assert memory.locks(handle) == 0


@windows_only
def test_the_windows_data_call_with_no_block_gives_nothing() -> None:
    assert _windows_clipboard(None).data(CF_DIB) is None
    assert _windows_clipboard(None).files() == []


@windows_only
def test_a_clipboard_block_over_the_limit_is_refused_before_it_is_copied(
        memory: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    handle = memory.block(b"x" * 5000)
    clip = _windows_clipboard(handle)
    locked: list[int] = []
    lock = clip._kernel32.GlobalLock
    clip._kernel32 = type("Watched", (), {
        "GlobalSize": staticmethod(clip._kernel32.GlobalSize),
        "GlobalUnlock": staticmethod(clip._kernel32.GlobalUnlock),
        "GlobalLock": staticmethod(lambda block: (locked.append(block), lock(block))[1])})()
    monkeypatch.setattr(clipboard, "MAX_CLIPBOARD_BYTES", 4999)
    with pytest.raises(clipboard.PictureRefused) as caught:
        clip.data(CF_DIB)
    assert str(caught.value) == clipboard.TOO_MANY_BYTES.format(size=5000, limit=4999)
    assert locked == [] and memory.locks(handle) == 0
    monkeypatch.setattr(clipboard, "MAX_CLIPBOARD_BYTES", 5000)
    assert clip.data(CF_DIB) == b"x" * 5000 and len(locked) == 1


@windows_only
def test_the_windows_files_call_gives_every_copied_file_by_its_whole_name(memory: Any) -> None:
    names = ["C:\\Temp\\one image.png", "C:\\pictures\\" + "d" * 300 + ".png", "C:\\Temp\\caf\u00e9 \U0001f600.jpg"]
    body = "".join(name + "\0" for name in names) + "\0"
    drop = struct.pack("<IiiII", 20, 0, 0, 0, 1) + body.encode("utf-16-le")  # DROPFILES, wide names
    assert _windows_clipboard(memory.block(drop)).files() == names

"""What the review of dc51145 found, each with the input that showed it.

Images: a pasted path in Windows' object namespace (`\\??\\UNC\\server\\share\\x.png`), written with either slash, as
a `file:` URL or in quotes, was looked at, so Windows signed in to the server named; now it stays text, as does any
path whose first name Windows reads as its namespace. No test here opens or looks for a path on another machine:
the guard is a pure function, and on the screen the reader is a stand-in.

The clipboard is a stand-in everywhere, and no test starts a real CLI.
"""

from __future__ import annotations

from typing import Any

import pytest

from agent_bridge.chat import clipboard, images


@pytest.fixture(autouse=True)
def _no_real_clipboard(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test may read the real clipboard: it is the owner's."""

    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a test reached the real clipboard")

    monkeypatch.setattr(clipboard, "read_image", refuse)
    monkeypatch.setattr(clipboard, "Win32Clipboard", refuse)


# --- a pasted path in Windows' object namespace ----------------------------------------------------------------------

NAMESPACE_SHARES = [
    "\\??\\UNC\\server\\share\\x.png", "/??/UNC/server/share/x.png", "\\??/UNC/server/share/x.png",
    "/??\\UNC\\server\\share\\x.png", "\\??\\UNC/server/share/x.png", "\\.\\??\\UNC\\server\\share\\x.png",
    "/./??/UNC/server/share/x.png", "file:///%3F%3F/UNC/server/share/x.png",
    "file://localhost/%3F%3F/UNC/server/share/x.png", "file:///%3f%3f/UNC/server/share/x.png",
    "file:///%5C%3F%3F%5CUNC%5Cserver%5Cshare%5Cx.png", '"\\??\\UNC\\server\\share\\x.png"',
    "'/??/UNC/server/share/x.png'", "   \\??\\UNC\\server\\share\\x.png  ", '  " \\??\\UNC\\server\\share\\x.png "',
    "\\??\\GLOBALROOT\\Device\\Mup\\server\\share\\x.png", "\\??\\C:\\shots\\x.png",
]


@pytest.fixture(autouse=True)
def _as_on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    """The namespace names are Windows': the tests read the rule as Windows does, whatever system runs them."""
    monkeypatch.setattr(images, "_WINDOWS", True)


@pytest.mark.parametrize("text", NAMESPACE_SHARES)
def test_a_pasted_path_in_the_object_namespace_names_no_path(text: str) -> None:
    """Windows hands `\\??\\` to its object namespace as it is, so `\\??\\UNC\\server\\share` is that machine's
    share; `Path` turns either slash into a backslash and drops a `.` name first. Each was looked at."""
    assert images.pasted_path(text) is None


@pytest.mark.parametrize("text", [
    "\\DosDevices\\UNC\\server\\share\\x.png", "/dosdevices/UNC/server/share/x.png",
    "\\Device\\Mup\\server\\share\\x.png", "/DEVICE/Mup/server/share/x.png", "\\.\\Device\\Mup\\server\\x.png",
    "file:///Device/Mup/server/share/x.png",
])
def test_a_pasted_path_under_another_name_of_the_namespace_names_no_path(text: str) -> None:
    """`\\DosDevices\\` and `\\Device\\` name the object namespace too. Read through `Path` they were folders on this
    drive, but a path that names them is refused all the same: kept as text it costs nothing."""
    assert images.pasted_path(text) is None


@pytest.mark.parametrize("text", [
    "\\GLOBAL??\\UNC\\server\\share\\x.png", "/GLOBAL??/UNC/server/share/x.png", "\\?\\UNC\\server\\share\\x.png",
    "/?/UNC/server/share/x.png", "\\a?b\\x.png",
])
def test_a_pasted_path_whose_first_name_holds_a_question_mark_names_no_path(text: str) -> None:
    """No file's name holds a `?` on Windows: a first name with one names the namespace or nothing."""
    assert images.pasted_path(text) is None


@pytest.mark.parametrize(("text", "path"), [
    ("\\shots\\x.png", "\\shots\\x.png"), ("/home/me/x.png", "/home/me/x.png"), ("\\.\\shots\\x.png", "\\.\\shots\\x.png"),
    ("C:\\Device\\x.png", "C:\\Device\\x.png"), ("D:/pictures/??/x.png", "D:/pictures/??/x.png"),
    ("\\Devices\\x.png", "\\Devices\\x.png"), ("/home/me/Device/x.png", "/home/me/Device/x.png"),
    ("pictures\\x.png", "pictures\\x.png"), ("Device\\x.png", "Device\\x.png"),
])
def test_a_pasted_path_on_this_machine_is_still_a_path(text: str, path: str) -> None:
    assert images.pasted_path(text) == path


@pytest.mark.parametrize("text", ["/Device/photos/cat.png", "/DosDevices/x.png", "/what?/x.png", "/??/x.png"])
def test_off_windows_a_folder_with_a_namespace_name_is_a_path_like_any_other(
        text: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """On macOS and Linux these name folders on this machine; two slashes first stay text there as before."""
    monkeypatch.setattr(images, "_WINDOWS", False)
    assert images.pasted_path(text) == text
    assert images.pasted_path("//server/share/x.png") is None

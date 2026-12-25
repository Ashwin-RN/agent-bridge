"""Images in the prompt box: a mark in the text, the image in the window's store.

An attached image is a mark in the prompt's text, `[Image #1]`, `[Image #2]`, ... (numbered per window, never
reused), and an entry in the window's `ImageStore` (number -> `ImageAttachment` holding the bytes). The mark travels
with the text wherever the text goes (the queue, a message put back in the prompt box, joined drafts, the prompt
history), so no path keeps a second value beside the text and none can drop an image. Where the screen hands a
message to the route it resolves the marks (`for_message`): every mark the store holds is one attachment, in the
order the marks stand, each image once. The text goes with its marks, so the agent sees where each picture belongs.
A mark the store does not hold (typed by hand, or recalled from an earlier window's history) is plain text.

Every image is read when it is attached, off the screen's loop (`read_file` runs in a thread), and is held as bytes:
a route is never given a path, and nothing is read when a message is sent. The store is bounded (`MAX_HELD` images,
`MAX_HELD_BYTES` in all); to make room it drops, oldest first, an image whose mark no waiting text holds (the
screen says which texts wait: the prompt box, the draft kept while the history is walked, the queue, the messages
going into a turn). Nothing is written to disk.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from urllib.parse import urlparse

from agent_bridge.chat.contract import ImageAttachment, MAX_IMAGE_BYTES, MAX_MESSAGE_IMAGE_BYTES

# What every route says of an image it cannot send.
IMAGE_NO_BYTES = "The image {name} is empty."
IMAGE_TOO_LARGE = "The image {name} is larger than abc sends ({size} bytes; the limit is {limit})."

MARK = "[Image #{number}]"
MARKS_COUNTED = 1_000_000  # a mark with a number from here on was not given by abc: it does not move the numbering
# A mark's number has at most nine digits: abc gives none longer, and text written like a mark with more is plain
# text everywhere (it is never read as a number, however many digits it has).
_MARK = r"\[Image #(\d{1,9})\]"
MARK_RE = re.compile(_MARK)
_MARK_AND_SPACE = re.compile(_MARK + " ?")
MAX_HELD = 20  # images held at once
MAX_HELD_BYTES = 60 * 1024 * 1024
# The image files a pasted path may name, by its name, and the media type each name suggests. A file is sent as
# what its bytes say (`kind_of`), and refused when they are no picture.
MEDIA_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
               ".webp": "image/webp"}

# Lines shown to the user.
NO_IMAGES = "This agent takes no images."
NOT_READY = "The session is starting: paste the image once it is ready."
NOT_SENT = "The images in this message were not sent: this agent takes no images."
TOO_LARGE = "This image is {size:,} bytes, larger than abc sends: the limit is {limit:,} bytes."
TOO_LARGE_TOGETHER = ("The images of this message are {size:,} bytes together, more than abc sends in one message: "
                      "the limit is {limit:,} bytes. Remove one and send it again.")
EMPTY = "The image {name} is empty."
FROM_CLIPBOARD = "from the clipboard"  # the image's name in EMPTY
UNREADABLE = "Could not read the image {path}: {error}"
GONE = "The image {path} is no longer there."
NOT_A_PICTURE = "{path} is named as an image, but its bytes are not a PNG, JPEG, GIF or WebP picture."
NO_ROOM = ("There is no room for another image: the window holds as many as it keeps for messages not sent yet. "
           "Send or delete one of them first.")


class ImageError(Exception):
    """An image that cannot be attached. The message is one line fit to show."""


def mark(number: int) -> str:
    return MARK.format(number=number)


def numbers_in(text: str) -> list[int]:
    """The numbers of the marks in `text`, in the order they stand (repeats kept)."""
    return [int(found.group(1)) for found in MARK_RE.finditer(text)]


def without_marks(text: str) -> str:
    """`text` with every mark taken out, with one space that follows it; a mark that the pieces left around one
    make up (`[Image [Image #1]#2]`) is taken out too."""
    while True:
        text, taken = _MARK_AND_SPACE.subn("", text)
        if not taken:
            return text


def first_number(recalled: Iterable[str]) -> int:
    """The number a window's first image gets: one past the highest mark in the texts it can recall (the prompt
    history it loaded). Numbering from 1 in every window let an earlier window's `[Image #1]`, recalled with Up,
    name this window's first picture, one the user may have taken out of the box. A number too large to be a
    mark abc gave is passed over."""
    marked = [number for text in recalled for number in numbers_in(text) if number < MARKS_COUNTED]
    return max(marked, default=0) + 1


@dataclass(frozen=True)
class Resolved:
    """What a message carries when it goes to the route (`for_message`): its attachments, a line to show with it
    (or None), and whether it is refused (not sent at all: the line says why)."""

    attachments: tuple[ImageAttachment, ...] = ()
    line: str | None = None
    refused: bool = False


class ImageStore:
    """The window's images by number, oldest first. Everything held is in memory only. A number given to an image
    stands in none of the texts `recalled` returns then (the prompt history, with what this window sent) nor in a
    text still waiting: a mark typed by hand, or one past the numbers `first_number` counts, would otherwise come to
    name a picture put in later, and a recalled message would carry it."""

    def __init__(self, max_count: int = MAX_HELD, max_bytes: int = MAX_HELD_BYTES, first: int = 1,
                 recalled: Callable[[], Iterable[str]] | None = None) -> None:
        self.max_count = max_count
        self.max_bytes = max_bytes
        self._images: dict[int, ImageAttachment] = {}
        self._next = first  # see `first_number`
        self._recalled = recalled

    def __len__(self) -> int:
        return len(self._images)

    def __contains__(self, number: object) -> bool:
        return number in self._images

    @property
    def numbers(self) -> list[int]:
        return list(self._images)

    def get(self, number: int) -> ImageAttachment | None:
        return self._images.get(number)

    def add(self, image: ImageAttachment, waiting: Iterable[str] = ()) -> int | None:
        """Holds `image` (its bytes) and returns its number, or None when no room can be made: every image held is
        marked in one of the `waiting` texts and the store is full."""
        size = len(image.data or b"")
        if size > self.max_bytes:
            return None
        keep = {number for text in waiting for number in numbers_in(text)}
        while len(self._images) + 1 > self.max_count or self._held_bytes() + size > self.max_bytes:
            oldest = next((number for number in self._images if number not in keep), None)
            if oldest is None:
                return None
            del self._images[oldest]
        taken = keep.union(*(numbers_in(text) for text in (self._recalled() if self._recalled is not None else ())))
        number = self._next
        while number in taken:
            number += 1
        self._next = number + 1
        self._images[number] = image
        return number

    def resolve(self, text: str) -> tuple[ImageAttachment, ...]:
        """The images the marks of `text` stand for, in the order the marks stand, each once. A mark the store does
        not hold gives nothing."""
        seen: set[int] = set()
        found: list[ImageAttachment] = []
        for number in numbers_in(text):
            image = self._images.get(number)
            if image is None or number in seen:
                continue
            seen.add(number)
            found.append(image)
        return tuple(found)

    def clear(self) -> None:
        self._images.clear()

    def _held_bytes(self) -> int:
        return sum(len(image.data or b"") for image in self._images.values())


def for_message(store: ImageStore, text: str, takes_images: bool) -> Resolved:
    """What a message carries as it goes to the route. A route that takes no images is given none, and the line
    says the images were not sent (the marks stay in the text). Images larger together than a message may carry
    (`MAX_MESSAGE_IMAGE_BYTES`) refuse the message, with the line."""
    found = store.resolve(text)
    if not found:
        return Resolved()
    if not takes_images:
        return Resolved((), NOT_SENT)
    total = sum(len(image.data or b"") for image in found)
    if total > MAX_MESSAGE_IMAGE_BYTES:
        return Resolved((), TOO_LARGE_TOGETHER.format(size=total, limit=MAX_MESSAGE_IMAGE_BYTES), refused=True)
    return Resolved(found)


# --- reading an image file (blocking: run these in a thread) --------------------------------------


def pasted_path(text: str) -> str | None:
    """The path a terminal paste names when its text is exactly one path of an image file by its name (see
    `MEDIA_TYPES`): surrounding spaces and quotes taken off, a `file://` URL read as its path. None for any other
    text, and for a path on another machine or a device (`\\\\host\\share`, `//host/share`, `\\\\.\\pipe`,
    `\\??\\UNC\\host\\share`), however it is written (`elsewhere`): that one stays text. Nothing here looks at the
    disk."""
    value = text.strip()
    if not value or "\n" in value or "\r" in value:
        return None
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1].strip()
    if value.lower().startswith("file://"):
        from urllib.request import url2pathname

        try:
            parsed = urlparse(value)
            if parsed.netloc and parsed.netloc.lower() != "localhost":
                return None
            value = url2pathname(parsed.path)  # unquotes it too
        except (ValueError, OSError):  # `file://[`, `file:///1:/a.png` and the like: no URL of a file, so no path
            return None
    elif re.match(r"[A-Za-z][A-Za-z0-9+.-]*://", value):
        return None  # a URL of another kind is no file
    if not value or Path(value).suffix.lower() not in MEDIA_TYPES:
        return None
    if elsewhere(value):
        return None
    return value


# Names of Windows' object namespace that a path after one slash may start with, besides `??`: read through `Path`
# they were folders on this drive, but nothing is lost when a path that names them stays text.
_NAMESPACES = ("dosdevices", "device")
_WINDOWS = os.name == "nt"  # the namespace names mean something to Windows only: elsewhere they are folders


def elsewhere(value: str) -> bool:
    """Whether a path (pasted, or named by an agent) may name another machine, a device or a pipe on Windows: looking
    at it would sign in to that machine, and could wait on the network. Decided on the text alone:
    - two slashes first, of either kind (`\\\\host`, `//host`, `\\/host`, `\\\\?\\`, `\\\\.\\`): Windows reads each as
      `\\\\`;
    - on Windows, one slash and a first name with `?` in it, or of the namespace (`_NAMESPACES`). Windows hands a
      path that starts `\\??\\` to its object namespace as it is, so `\\??\\UNC\\host\\share` is that machine's share,
      and `Path` writes `/??/` and `\\.\\??\\` so first. No file's name holds a `?` on Windows, so the rest name
      nothing. Elsewhere these are folders like any other.
    A path with a drive letter, or none and no slash first, is on this machine's drives."""
    if value[:1] in "\\/" and value[1:2] in ("\\", "/"):
        return True
    if not _WINDOWS:
        return False  # `/Device/photos/x.png` is a folder like any other there
    path = PureWindowsPath(value)  # as `Path` hands it to Windows: either slash a backslash, a `.` name dropped
    if path.drive or not path.root or len(path.parts) < 2:
        return False
    first = path.parts[1]
    return "?" in first or first.casefold() in _NAMESPACES


def media_type(path: str) -> str:
    return MEDIA_TYPES.get(Path(path).suffix.lower(), "image/png")


def kind_of(data: bytes) -> str | None:
    """The media type the first bytes of an image file say it is, or None when they are none abc knows. A file is
    sent as what it is, and one of none of these is not sent: an agent refuses a picture whose bytes are not of the
    type it was given as."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def check(data: bytes, name: str) -> None:
    """Raises `ImageError` for an image with no bytes or one larger than `MAX_IMAGE_BYTES`."""
    if not data:
        raise ImageError(EMPTY.format(name=name))
    if len(data) > MAX_IMAGE_BYTES:
        raise ImageError(TOO_LARGE.format(size=len(data), limit=MAX_IMAGE_BYTES))


def attachment_bytes(attachment: ImageAttachment) -> bytes:
    """A route's attachment as bytes: those held, else the file at its path, read now. An image with no bytes, or
    larger than `MAX_IMAGE_BYTES` (a file by its size, before it is read, and again after), and a file that cannot be
    read raise `ImageError` with one line naming it. Blocking when it reads a file."""
    if attachment.data is None and not attachment.path:
        raise ImageError("An image attachment needs a path or data.")
    name = attachment.path or "given"
    if attachment.data is not None:
        data = attachment.data
    else:
        try:
            size = Path(attachment.path).stat().st_size  # type: ignore[arg-type]
            if size > MAX_IMAGE_BYTES:
                raise ImageError(IMAGE_TOO_LARGE.format(name=name, size=size, limit=MAX_IMAGE_BYTES))
            with open(attachment.path, "rb") as handle:  # type: ignore[arg-type]
                data = handle.read(MAX_IMAGE_BYTES + 1)
        except (OSError, ValueError) as exc:  # ValueError: a path no file can have (a NUL in it)
            raise ImageError(UNREADABLE.format(path=name, error=getattr(exc, "strerror", None) or exc)) from exc
    if not data:
        raise ImageError(IMAGE_NO_BYTES.format(name=name))
    if len(data) > MAX_IMAGE_BYTES:  # held so, or the file grew between the two looks
        raise ImageError(IMAGE_TOO_LARGE.format(name=name, size=len(data), limit=MAX_IMAGE_BYTES))
    return data


def read_file(path: str) -> ImageAttachment | None:
    """The image file at `path`, its bytes read now, or None when no file is there. Raises `ImageError` for a file
    that cannot be read, is empty, is larger than `MAX_IMAGE_BYTES` (by its size, before it is read), or whose bytes
    are no picture `kind_of` knows (its name is not trusted). Blocking."""
    file = Path(path)
    try:
        if not file.is_file():
            return None
        size = file.stat().st_size
    except (OSError, ValueError):  # ValueError: a path no file can have (a NUL in it)
        return None
    if size > MAX_IMAGE_BYTES:
        raise ImageError(TOO_LARGE.format(size=size, limit=MAX_IMAGE_BYTES))
    try:
        with open(file, "rb") as handle:
            data = handle.read(MAX_IMAGE_BYTES + 1)
    except OSError as exc:
        raise ImageError(UNREADABLE.format(path=path, error=exc.strerror or exc)) from exc
    check(data, path)
    kind = kind_of(data)
    if kind is None:
        raise ImageError(NOT_A_PICTURE.format(path=path))
    return ImageAttachment(data=data, media_type=kind)  # sent as what its bytes say it is, whatever its name

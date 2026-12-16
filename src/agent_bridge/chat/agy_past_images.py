"""The images of a reopened agy session's earlier messages, from agy's own record of the conversation.

agy's replay (`session/load`) drops images: a message of text and images comes back as its text alone, and a message
of images alone does not come back at all, its answer joined to the answer before it (agy 1.5.27, `images_load`).
agy keeps its own record of each conversation, `<agy folder>/conversations/<id>.db` (SQLite), and the images under
`<agy folder>/brain/<id>/.user_uploaded/`; the agy folder is `<--gemini-dir>/antigravity-cli` when agy is started
with `--gemini-dir`, else `~/.gemini/antigravity-cli`. This module reads that record and lays the images back on the
replay, before the route builds the history from it. Seen on agy 1.5.27, read by hand from a throwaway conversation.

The record. Its table `steps` holds one row per step, in the order of `idx`. A step of `step_type` 14 is a message
of the user's; its `step_payload` is a protocol-buffer message whose field 19 holds the message: field 2 its text,
and one field 9 per image, which holds the image's media type (field 1) and the absolute path of its file (field 5)
with its bytes. A step of `step_type` 15 is one answer of agy's; its field 20 holds the answer's text in field 1, and
the replay sends that text as one `agent_message_chunk`, after the first with `\\n\\n` before it when two answers are
joined. The blob is read by field number only, every length checked: anything else in it is passed over, and a
message step that is not of that shape makes the whole record unusable. An image counts only when its media type is
an image's and its path names a file directly in that conversation's own `.user_uploaded` folder (compared by its
text: no file is opened or looked at).

Reading it. agy's files are never opened by SQLite, so nothing is written beside them and nothing of agy's is locked:
the database is copied with its `-wal` into a temp folder until a copy settles (as the bridge's `bridge.db` is read,
`agy._copy_settled`), the copy is opened read-only, which reads the frames of a live `-wal` too, then deleted. A
record larger than `RECORD_MAX_BYTES` with its `-wal`, one that cannot be read, that never settles, or that is of
another shape is no record. A session id that is not a plain UUID names no file.

Laying it on the replay (`restore`). The user's messages of the record that have text are the replay's user
messages, one for one and in order (a message the replay gives as `/plan` and then ` <text>` is the record's
`<text>` or `/plan <text>`); when they are not, the replay is left as it is. A message of text and images is shown
as the Codex route shows one, with `IMAGE` once per image after its text, and as it is when its text already holds
abc's own marks (`[Image #1]`: abc sends them with the text). A message of images alone is put back as a user
message of `IMAGE`s, and opens a turn at its answer: the answer of the record's step right after it, when that is
one with text and the replay's text piece at the place the record's answers before it tell is that text (with or
without the `\\n\\n` that joined it). When its answer cannot be told so, the message is put at the end of the stretch
of the replay it belongs in, just before the next user message the replay has, and so is every later message of
images alone in that stretch, its answer left joined to the answer before it.
"""

from __future__ import annotations

import ntpath
import os
import posixpath
import re
import shutil
import sqlite3
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agent_bridge.chat.codex_history import IMAGE
from agent_bridge.chat.images import MARK_RE

RECORD_MAX_BYTES = 256 * 1024 * 1024  # a larger record (with its `-wal`) is not copied: no images are put back
MESSAGE_STEP = 14  # `steps.step_type` of a message of the user's
ANSWER_STEP = 15  # `steps.step_type` of an answer of agy's
_UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
_JOINER = "\n\n"  # what the replay puts before an answer it joins to the one before


@dataclass(frozen=True)
class Message:
    """A message of the user's in the record: its text and how many images it had (those that count)."""

    text: str
    images: int


@dataclass(frozen=True)
class Answer:
    """An answer of agy's in the record: its text, or None when it could not be read."""

    text: str | None


Record = tuple[Message | Answer, ...]


class _Bad(Exception):
    """A blob that is not of the shape read here."""


# --- where the record is ---------------------------------------------------------------------------------------


def agy_folder(args: Sequence[str], cwd: str | None, env: Mapping[str, str]) -> Path:
    """agy's own folder for a session started with `args`: `<--gemini-dir>/antigravity-cli` (the last one given; a
    relative one is taken from `cwd`), else `.gemini/antigravity-cli` in the home folder of the environment agy runs
    in."""
    given: str | None = None
    words = list(args)
    for n, word in enumerate(words):
        if word == "--gemini-dir" and n + 1 < len(words):
            given = words[n + 1]
        elif word.startswith("--gemini-dir="):
            given = word.split("=", 1)[1]
    if given:
        folder = Path(given)
        if not folder.is_absolute() and cwd:
            folder = Path(cwd) / folder
        return folder / "antigravity-cli"
    home = env.get("USERPROFILE" if _windows() else "HOME")
    return (Path(home) if home else Path.home()) / ".gemini" / "antigravity-cli"


def _windows() -> bool:
    return os.name == "nt"


def record_file(folder: Path, session_id: str) -> Path | None:
    """The record of the conversation `session_id` in agy's folder, or None for an id that is not a plain UUID."""
    if not _UUID.fullmatch(session_id or ""):
        return None
    return folder / "conversations" / f"{session_id}.db"


# --- reading it (blocking: run it off the event loop) ------------------------------------------------------------


def read_record(folder: Path, session_id: str, copy_settled: Callable[[Path, Path], bool], tries: int,
                pause: float) -> Record | None:
    """The record of `session_id`, or None when there is none abc can use (see Reading it). `copy_settled` copies a
    database and its `-wal` into a folder and says whether neither changed meanwhile (`agy._copy_settled`)."""
    database = record_file(folder, session_id)
    if database is None:
        return None
    try:
        sizes = [_size(database), _size(database.with_name(database.name + "-wal"))]
        if sizes[0] is None or sum(s or 0 for s in sizes) > RECORD_MAX_BYTES:
            return None
        temp = Path(tempfile.mkdtemp(prefix="abc-agy-record-"))
    except OSError:
        return None
    try:
        for attempt in range(tries):
            if attempt:
                time.sleep(pause)
            try:
                if not copy_settled(database, temp):
                    continue
                return _read_copy(temp / database.name, folder / "brain" / session_id / ".user_uploaded")
            except (OSError, sqlite3.Error):
                continue  # a copy torn by a write: tried again
        return None
    except _Bad:
        return None
    finally:
        shutil.rmtree(temp, ignore_errors=True)


def _size(path: Path) -> int | None:
    try:
        return path.stat().st_size
    except FileNotFoundError:
        return None


def _read_copy(copy: Path, uploaded: Path) -> Record:
    connection = sqlite3.connect(f"{copy.resolve().as_uri()}?mode=ro", uri=True, timeout=0, isolation_level=None)
    try:
        columns = {str(row[1]) for row in connection.execute("PRAGMA table_info(steps)")}
        if not {"idx", "step_type", "step_payload"} <= columns:
            raise _Bad("no steps table of that shape")
        rows = connection.execute(
            "SELECT step_type, step_payload FROM steps WHERE step_type IN (?, ?) ORDER BY idx",
            (MESSAGE_STEP, ANSWER_STEP)).fetchall()
    finally:
        connection.close()
    return parse_steps(rows, uploaded)


def parse_steps(rows: Sequence[tuple[Any, Any]], uploaded: Path) -> Record:
    """The record's messages and answers, in order, from its `(step_type, step_payload)` rows. Raises `_Bad` for a
    message step that is not of the shape read here."""
    steps: list[Message | Answer] = []
    for step_type, payload in rows:
        if not isinstance(payload, bytes):
            if step_type == MESSAGE_STEP:
                raise _Bad("a message step with no blob")
            steps.append(Answer(None))
            continue
        if step_type == MESSAGE_STEP:
            steps.append(_message(payload, uploaded))
        elif step_type == ANSWER_STEP:
            try:
                steps.append(Answer(_answer(payload)))
            except _Bad:
                steps.append(Answer(None))
    return tuple(steps)


def _message(payload: bytes, uploaded: Path) -> Message:
    top = _fields(payload)
    kinds = [value for number, wire, value in top if number == 1]
    if kinds and kinds != [MESSAGE_STEP]:
        raise _Bad("a message step that names another kind")
    bodies = [value for number, wire, value in top if number == 19]
    if len(bodies) != 1 or not isinstance(bodies[0], bytes):
        raise _Bad("a message step with no message")
    text: str | None = None
    images = 0
    for number, wire, value in _fields(bodies[0]):
        if number == 2:
            if not isinstance(value, bytes) or text is not None:
                raise _Bad("a message's text of another shape")
            text = _text(value)
        elif number == 9:
            if not isinstance(value, bytes):
                raise _Bad("an image of another shape")
            images += _counts(value, uploaded)
    return Message(text or "", images)


def _counts(image: bytes, uploaded: Path) -> int:
    """1 when an image's entry names an image's media type and a file directly in the conversation's own
    `.user_uploaded` folder, else 0."""
    mime = path = None
    for number, wire, value in _fields(image):
        if number == 1 and isinstance(value, bytes):
            mime = _text(value)
        elif number == 5 and isinstance(value, bytes):
            path = _text(value)
    if not mime or not mime.lower().startswith("image/") or not path:
        return 0
    return 1 if _directly_in(path, uploaded) else 0


def _directly_in(path: str, folder: Path) -> bool:
    """Whether `path` (as agy writes it, with either slash) names a file directly in `folder`, by text alone."""
    if "\0" in path:
        return False
    if _windows():
        given, own = ntpath.normcase(ntpath.normpath(path)), ntpath.normcase(ntpath.normpath(str(folder)))
        parent, name = ntpath.split(given)
        return ntpath.isabs(given) and parent == own and name not in ("", ".", "..")
    given, own = posixpath.normpath(path), posixpath.normpath(str(folder))
    parent, name = posixpath.split(given)
    return posixpath.isabs(given) and parent == own and name not in ("", ".", "..")


def _answer(payload: bytes) -> str:
    bodies = [value for number, wire, value in _fields(payload) if number == 20]
    if len(bodies) != 1 or not isinstance(bodies[0], bytes):
        raise _Bad("an answer step with no answer")
    texts = [value for number, wire, value in _fields(bodies[0]) if number == 1]
    if len(texts) > 1 or (texts and not isinstance(texts[0], bytes)):
        raise _Bad("an answer's text of another shape")
    return _text(texts[0]) if texts else ""  # type: ignore[arg-type]


def _text(value: bytes) -> str:
    try:
        return value.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise _Bad("text that is not UTF-8") from exc


def _fields(data: bytes) -> list[tuple[int, int, int | bytes | None]]:
    """The fields of one protocol-buffer message: (number, wire type, value), a varint as its number, a length-
    delimited field as its bytes, a fixed one as None. Raises `_Bad` for anything that is not well formed."""
    found: list[tuple[int, int, int | bytes | None]] = []
    at, end = 0, len(data)
    while at < end:
        key, at = _varint(data, at)
        number, wire = key >> 3, key & 7
        if number == 0:
            raise _Bad("field number 0")
        value: int | bytes | None
        if wire == 0:
            value, at = _varint(data, at)
        elif wire == 1:
            value, at = None, at + 8
        elif wire == 5:
            value, at = None, at + 4
        elif wire == 2:
            length, at = _varint(data, at)
            if length > end - at:
                raise _Bad("a length past the end")
            value, at = data[at:at + length], at + length
        else:
            raise _Bad(f"wire type {wire}")
        if at > end:
            raise _Bad("a field past the end")
        found.append((number, wire, value))
    return found


def _varint(data: bytes, at: int) -> tuple[int, int]:
    value = 0
    for shift in range(0, 70, 7):
        if at >= len(data):
            raise _Bad("a varint past the end")
        byte = data[at]
        at += 1
        value |= (byte & 0x7F) << shift
        if byte < 0x80:
            return value, at
    raise _Bad("a varint too long")


# --- laying it on the replay -------------------------------------------------------------------------------------


def restore(updates: list[dict[str, Any]], record: Record, slash: re.Pattern[str]) -> list[dict[str, Any]]:
    """`updates` (a replay) with the record's images laid on it (see Laying it on the replay), or `updates` itself
    when the record does not match it or has no image. `slash` is the route's one-word `/...` message."""
    messages = _replayed(updates, slash)
    said = [n for n, step in enumerate(record) if isinstance(step, Message) and step.text]
    if len(said) != len(messages):
        return updates
    for at, (_, _, text) in zip(said, messages):
        if not _same(text, record[at].text, slash):  # type: ignore[union-attr]
            return updates
    if not any(isinstance(step, Message) and step.images for step in record):
        return updates
    out = [dict(update) for update in updates]
    inserts: list[tuple[int, str]] = []  # (put before this index of `out`, the message's text)
    # a message of text and images: its marks after its text
    for at, (_, last, text) in zip(said, messages):
        step = record[at]
        assert isinstance(step, Message)
        if step.images and not MARK_RE.search(text):
            content = dict(out[last]["content"])
            content["text"] = content["text"] + " " + _marks(step.images)
            out[last]["content"] = content
    # each message of images alone, in the stretch between the replay's user messages it falls in
    bounds = [-1] + [at for at in said] + [len(record)]
    edges = [-1] + [first for first, _, _ in messages] + [len(updates)]
    lasts = [-1] + [last for _, last, _ in messages]
    for stretch in range(len(bounds) - 1):
        start_step, end_step = bounds[stretch], bounds[stretch + 1]
        start, end = lasts[stretch] + 1, edges[stretch + 1]
        pieces = [n for n in range(start, end) if _piece(updates[n])]
        answers = 0  # the record's answers with text since the stretch began
        known = True  # every answer so far could be read
        told = True  # every message of images alone so far in the stretch opened its turn at its answer
        floor = start  # a message put back opens no earlier than the one before it
        for n in range(start_step + 1, end_step):
            step = record[n]
            if isinstance(step, Answer):
                if step.text is None:
                    known = False
                elif step.text:
                    answers += 1
                continue
            if not step.images:
                continue  # a message with neither text nor an image that counts: nothing to show
            place = None
            following = record[n + 1] if n + 1 < len(record) else None
            if told and known and isinstance(following, Answer) and following.text and answers < len(pieces):
                candidate = pieces[answers]
                piece = updates[candidate]["content"]["text"]
                if candidate >= floor and piece in (following.text, _JOINER + following.text):
                    place = candidate
                    if piece != following.text:
                        content = dict(out[candidate]["content"])
                        content["text"] = following.text
                        out[candidate]["content"] = content
            if place is None:
                told = False
                place = end
            floor = place
            inserts.append((place, _marks(step.images)))
    for place, text in reversed(inserts):  # from the last, so the earlier places stay where they are
        out.insert(place, {"sessionUpdate": "user_message_chunk", "content": {"type": "text", "text": text}})
    return out


def _marks(count: int) -> str:
    return " ".join([IMAGE] * count)


def _piece(update: dict[str, Any]) -> bool:
    """Whether an update is a piece of the agent's text that the history shows."""
    content = update.get("content")
    text = content.get("text") if isinstance(content, dict) else None
    return update.get("sessionUpdate") == "agent_message_chunk" and isinstance(text, str) and bool(text)


def _same(replayed: str, stored: str, slash: re.Pattern[str]) -> bool:
    """Whether a replayed user message is the record's: the same text, or `/word` and ` <the text>` joined."""
    if replayed == stored:
        return True
    word, space, rest = replayed.partition(" ")
    return bool(space) and slash.fullmatch(word) is not None and rest == stored


def _replayed(updates: list[dict[str, Any]], slash: re.Pattern[str]) -> list[tuple[int, int, str]]:
    """The replay's user messages as the history makes them (`agy._history`): each one's first and last update and
    its text, a one-word `/...` message joined with the next when that starts with a space."""
    found: list[tuple[int, int, str]] = []
    held: tuple[int, str] | None = None

    def flush() -> None:
        nonlocal held
        if held is not None:
            found.append((held[0], held[0], held[1]))
            held = None

    for n, update in enumerate(updates):
        kind = update.get("sessionUpdate")
        content = update.get("content")
        piece = content.get("text") if isinstance(content, dict) else None
        if kind == "user_message_chunk" and isinstance(piece, str):
            if held is not None and piece.startswith(" "):
                found.append((held[0], n, held[1] + piece))
                held = None
                continue
            flush()
            if slash.fullmatch(piece):
                held = (n, piece)
                continue
            found.append((n, n, piece))
        elif kind in ("agent_message_chunk", "agent_thought_chunk", "tool_call", "tool_call_update"):
            flush()
    flush()
    return found

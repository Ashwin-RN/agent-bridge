"""Past images when abc reopens an agy session: agy's replay drops them, abc lays them back from agy's own record.

The replays are the recordings of agy 1.5.27 (`images_load`: a message with an image, a message of an image alone, a
message, a message steered in with an image; `continue_found`; `open_session`). The record beside each is built
here, in a temp agy folder given to agy with `--gemini-dir` (or found in the home folder of agy's environment):
`conversations/<id>.db` with agy's `steps` table, each step's blob made by a small encoder below with the field
numbers agy 1.5.27 was seen to use, and synthetic text. No real conversation is read.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from test_chat_agy import AgySession, _steps, _update
from test_chat_agy_images import COUNT, FIRST, SESSION, STEERED, _text
from test_chat_agy_sessions import S2, _continued, _in_folder, _open_a

from agent_bridge.chat.codex_history import IMAGE
from agent_bridge.chat.contract import SessionHistory, SessionReady, UserMessage

STEPS_TABLE = ("CREATE TABLE `steps` (`idx` integer,`step_type` integer NOT NULL DEFAULT 0,`status` integer NOT NULL "
               "DEFAULT 0,`has_subtrajectory` numeric NOT NULL DEFAULT false,`metadata` blob,`error_details` blob,"
               "`permissions` blob,`task_details` blob,`render_info` blob,`step_payload` blob,`step_format` integer "
               "NOT NULL DEFAULT 0,PRIMARY KEY (`idx`))")
PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 24  # stands in for the image's bytes, which agy keeps in the blob too


# --- a small protocol-buffer encoder, and agy's record ---------------------------------------------------------


def _varint(value: int) -> bytes:
    out = b""
    while True:
        byte, value = value & 0x7F, value >> 7
        out += bytes([byte | (0x80 if value else 0)])
        if not value:
            return out


def _field(number: int, value: int | bytes | str) -> bytes:
    if isinstance(value, int):
        return _varint(number << 3) + _varint(value)
    data = value.encode("utf-8") if isinstance(value, str) else value
    return _varint(number << 3 | 2) + _varint(len(data)) + data


def _user_step(text: str, images: list[str]) -> bytes:
    body = (_field(2, text) if text else b"") + (_field(3, _field(1, text)) if text else b"") + _field(4, b"")
    for path in images:
        body += _field(9, _field(1, "image/png") + _field(5, path) + _field(2, PNG))
    body += _field(12, _field(12, "file:///C:/work/project"))
    return _field(1, 14) + _field(4, 3) + _field(5, _field(1, 1)) + _field(19, body)


def _answer_step(text: str) -> bytes:
    return _field(1, 15) + _field(4, 3) + _field(20, _field(1, text) + _field(6, "req_1") + _field(8, text))


class Home:
    """A temp agy folder (`<gemini dir>/antigravity-cli`) holding the record of one conversation."""

    def __init__(self, gemini: Path, session: str) -> None:
        self.gemini, self.session = gemini, session
        self.agy = gemini / "antigravity-cli"
        self.uploaded = self.agy / "brain" / session / ".user_uploaded"
        self.database = self.agy / "conversations" / f"{session}.db"
        self.database.parent.mkdir(parents=True, exist_ok=True)
        self.uploaded.mkdir(parents=True, exist_ok=True)
        self.count = 0

    def image(self, folder: Path | None = None) -> str:
        """The path agy writes for a new uploaded image (with forward slashes, as agy writes it)."""
        self.count += 1
        return ((folder or self.uploaded) / f"uploaded_media_{1796966184700 + self.count}.png").as_posix()

    def write(self, steps: list[tuple[int, bytes]], connection: sqlite3.Connection | None = None) -> None:
        own = connection is None
        db = connection or sqlite3.connect(self.database)
        db.execute(STEPS_TABLE)
        db.executemany("INSERT INTO steps (idx, step_type, status, step_payload) VALUES (?, ?, 3, ?)",
                       [(n, kind, blob) for n, (kind, blob) in enumerate(steps)])
        db.commit()
        if own:
            db.close()


def _said(steps: list[dict[str, Any]], start: int = 0) -> list[str]:
    """The agent's text pieces of a replay, in order, from `start`."""
    return [_update(st["msg"])["content"]["text"] for st in steps[start:]
            if st["dir"] == "in" and _update(st["msg"]).get("sessionUpdate") == "agent_message_chunk"]


def _images_record(home: Home, *, alone_answer: str | None = None) -> list[tuple[int, bytes]]:
    """agy's record of the session `images_load` replays: what was asked in `images`, the answers as replayed."""
    asked = _steps("images")
    red, blue, count, green = _said(_steps("images_load"))
    assert blue.startswith("\n\n")  # the replay joined it to the answer before
    return [(14, _user_step(_text(asked, FIRST), [home.image()])), (15, _answer_step(red)),
            (14, _user_step("", [home.image()])), (15, _answer_step(alone_answer or blue[2:])),
            (14, _user_step(_text(asked, COUNT), [])), (15, _answer_step(count)),
            (14, _user_step(_text(asked, STEERED), [home.image()])), (15, _answer_step(green))]


async def _reopened(tmp_path: Path, steps: list[dict[str, Any]] | None = None, *, resume: str = SESSION,
                    **kwargs: Any) -> SessionHistory:
    """`images_load` (or `steps`) played as `--resume`: the history it shows. The stand-in matches by method only,
    so the replay comes whatever the id."""
    s = AgySession(tmp_path / "run", steps or _steps("images_load"), **kwargs)
    await s.start(resume=resume, model=None, effort=None, cwd=str(tmp_path))
    got = await s.until(lambda e: isinstance(e, SessionHistory))
    assert isinstance(got[0], SessionReady) and isinstance(got[-1], SessionHistory)
    await s.close()
    assert s.records("mismatch") == []
    return got[-1]


def _users(history: SessionHistory) -> list[list[str]]:
    return [[e.text for e in t.entries if isinstance(e, UserMessage)] for t in history.turns]


def _messages(history: SessionHistory) -> list[list[str]]:
    return [[e.text for e in t.entries if not isinstance(e, UserMessage) and e.kind == "message"]
            for t in history.turns]


def _gemini_dir(home: Home) -> dict[str, Any]:
    return {"agy_args": ("--gemini-dir", str(home.gemini))}


# --- what the history shows ----------------------------------------------------------------------------------------


async def test_a_reopened_session_shows_its_images_and_the_message_of_an_image_alone(tmp_path: Path) -> None:
    """`images_load` with agy's record beside it: a message with an image shows its text and one mark, the message
    of an image alone is back as a turn of its own that opens at its answer, which is no longer joined to the
    answer before it, and the steered message shows its mark too."""
    home = Home(tmp_path / "gemini", SESSION)
    home.write(_images_record(home))
    history = await _reopened(tmp_path, **_gemini_dir(home))
    asked = _steps("images")
    red, blue, count, green = _said(_steps("images_load"))
    assert _users(history) == [[f"{_text(asked, FIRST)} {IMAGE}"], [IMAGE], [_text(asked, COUNT)],
                               [f"{_text(asked, STEERED)} {IMAGE}"]]
    assert _messages(history) == [[red], [blue[2:]], [count], [green]]
    assert [t.status for t in history.turns] == ["completed"] * 4


async def test_the_record_is_found_in_the_home_folder_of_agys_environment(tmp_path: Path) -> None:
    """With no `--gemini-dir`, agy's folder is `.gemini/antigravity-cli` in the home folder agy runs with."""
    user = tmp_path / "user"
    home = Home(user / ".gemini", SESSION)
    home.write(_images_record(home))
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("AGENT_BRIDGE_")}
    env.update({"USERPROFILE": str(user), "HOME": str(user)})
    history = await _reopened(tmp_path, base_env=env)
    assert _users(history)[1] == [IMAGE]


async def test_a_message_of_several_images_shows_one_mark_for_each(tmp_path: Path) -> None:
    home = Home(tmp_path / "gemini", SESSION)
    steps = _images_record(home)
    asked = _steps("images")
    steps[0] = (14, _user_step(_text(asked, FIRST), [home.image(), home.image()]))
    steps[2] = (14, _user_step("", [home.image(), home.image(), home.image()]))
    home.write(steps)
    history = await _reopened(tmp_path, **_gemini_dir(home))
    assert _users(history)[:2] == [[f"{_text(asked, FIRST)} {IMAGE} {IMAGE}"], [f"{IMAGE} {IMAGE} {IMAGE}"]]


async def test_a_text_that_holds_abcs_own_marks_is_shown_as_it_is(tmp_path: Path) -> None:
    """abc sends a message's marks with its text, so agy replays them: no second mark is added."""
    steps = _steps("images_load")
    first = next(n for n, st in enumerate(steps) if _update(st["msg"]).get("sessionUpdate") == "user_message_chunk")
    marked = "[Image #1] " + _update(steps[first]["msg"])["content"]["text"]
    _update(steps[first]["msg"])["content"]["text"] = marked
    home = Home(tmp_path / "gemini", SESSION)
    record = _images_record(home)
    record[0] = (14, _user_step(marked, [home.image()]))
    home.write(record)
    history = await _reopened(tmp_path, steps, **_gemini_dir(home))
    assert _users(history)[0] == [marked]


async def test_an_answer_that_cannot_be_told_leaves_the_message_of_an_image_alone_before_the_next_message(
        tmp_path: Path) -> None:
    """The record's answer to the image alone is not the text the replay has there: the message is back, just before
    the next message the replay has, and the answer stays joined to the answer before it, as agy replayed it."""
    home = Home(tmp_path / "gemini", SESSION)
    home.write(_images_record(home, alone_answer="Some other answer."))
    history = await _reopened(tmp_path, **_gemini_dir(home))
    red, blue, _, _ = _said(_steps("images_load"))
    assert _users(history)[:3] == [[f"{_text(_steps('images'), FIRST)} {IMAGE}"], [IMAGE],
                                   [_text(_steps("images"), COUNT)]]
    assert _messages(history)[:2] == [[red + blue], []]


async def test_continue_lays_the_images_on_the_session_it_reopens(tmp_path: Path) -> None:
    """`continue_found`, with a record of its session S2 whose fourth message had an image."""
    steps = _in_folder(_steps("continue_found"), tmp_path)
    load = next(n for n, st in enumerate(steps) if st["msg"].get("method") == "session/load")
    texts = [_update(st["msg"])["content"]["text"] for st in steps[load:]
             if _update(st["msg"]).get("sessionUpdate") == "user_message_chunk"]
    home = Home(tmp_path / "gemini", S2)
    record = [(14, _user_step(text, [home.image()] if n == 3 else [])) for n, text in enumerate(texts)]
    home.write(record)
    s, got = await _continued(tmp_path, steps, **_gemini_dir(home))
    await s.close()
    history = next(e for e in got if isinstance(e, SessionHistory))
    assert [t.entries[0].text for t in history.turns] == [*texts[:3], f"{texts[3]} {IMAGE}", *texts[4:]]


async def test_opening_a_session_in_the_window_lays_its_images_on_it(tmp_path: Path) -> None:
    """`open_session`: the window opens S2, whose one message had an image in agy's record."""
    home = Home(tmp_path / "gemini", S2)
    home.write([(14, _user_step("Remember the word cobalt-5521 and reply: noted.", [home.image()])),
                (15, _answer_step("noted."))])
    o = await _open_a(tmp_path, **_gemini_dir(home))
    await o.s.close()
    history = o.opened[-1]
    assert isinstance(history, SessionHistory)
    assert [[getattr(e, "text", None) for e in t.entries] for t in history.turns] == [
        [f"Remember the word cobalt-5521 and reply: noted. {IMAGE}", "noted."]]


# --- reading agy's record --------------------------------------------------------------------------------------


async def test_a_live_wal_is_read_and_agys_files_are_left_as_they_were(tmp_path: Path) -> None:
    """The record is written in WAL mode by a connection that stays open with nothing checkpointed, as a running agy
    holds it: what is only in the `-wal` is read, agy's files are byte for byte as they were, no file is added
    beside them, and the writer goes on writing."""
    home = Home(tmp_path / "gemini", SESSION)
    writer = sqlite3.connect(home.database)
    try:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("PRAGMA wal_autocheckpoint=0")
        home.write(_images_record(home), writer)
        wal = home.database.with_name(home.database.name + "-wal")
        assert wal.stat().st_size > 0
        alone = tmp_path / "alone"
        alone.mkdir()
        shutil.copyfile(home.database, alone / "main.db")  # the main file by itself does not hold the steps
        with sqlite3.connect(alone / "main.db") as check:
            assert check.execute("SELECT name FROM sqlite_master WHERE name = 'steps'").fetchall() == []
        folder = home.database.parent
        before = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in folder.iterdir()}
        history = await _reopened(tmp_path, **_gemini_dir(home))
        assert _users(history)[1] == [IMAGE]
        assert {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in folder.iterdir()} == before
        writer.execute("INSERT INTO steps (idx, step_type, step_payload) VALUES (99, 15, ?)", (_answer_step("x"),))
        writer.commit()
    finally:
        writer.close()


@pytest.mark.parametrize("case", ["no record", "a message that differs", "a step blob cut short",
                                  "another table", "not a database", "an id that is no UUID"])
async def test_a_record_abc_cannot_use_leaves_the_replay_as_it_is(tmp_path: Path, case: str) -> None:
    """Each of these shows the history agy's replay gives by itself, with no error."""
    plain = await _reopened(tmp_path / "plain")
    assert _users(plain)[1] == [_text(_steps("images"), COUNT)]  # the image alone is not there
    home = Home(tmp_path / "gemini", SESSION)
    steps = _images_record(home)
    resume, replay = SESSION, None
    if case == "a message that differs":
        steps[4] = (14, _user_step("Count quickly.", []))
        home.write(steps)
    elif case == "a step blob cut short":
        steps[2] = (14, steps[2][1][:-5])
        home.write(steps)
    elif case == "another table":
        with sqlite3.connect(home.database) as db:
            db.execute("CREATE TABLE steps (idx integer, kind integer, payload blob)")
    elif case == "not a database":
        home.database.write_bytes(b"not a database" * 100)
    elif case == "an id that is no UUID":
        home.write(steps)
        resume = f"elsewhere/../{SESSION}"  # as a path, it names the record: as an id, no file
        replay = json.loads(json.dumps(_steps("images_load")).replace(SESSION, resume))  # agy's lines name it so
    history = await _reopened(tmp_path / "with", replay, resume=resume, **_gemini_dir(home))
    assert _users(history) == _users(plain) and _messages(history) == _messages(plain)


async def test_an_image_whose_path_is_outside_the_conversations_own_folder_does_not_count(tmp_path: Path) -> None:
    """Every image of the record names a file elsewhere (another conversation's folder, or a path that climbs out
    of its own): no mark, and no message of an image alone."""
    home = Home(tmp_path / "gemini", SESSION)
    other = home.agy / "brain" / "00000000-0000-4000-8000-0000000000ff" / ".user_uploaded"
    climbs = (home.uploaded / ".." / ".." / "elsewhere").as_posix()
    steps = _images_record(home)
    asked = _steps("images")
    steps[0] = (14, _user_step(_text(asked, FIRST), [home.image(other)]))
    steps[2] = (14, _user_step("", [f"{climbs}/uploaded_media_1.png"]))
    steps[6] = (14, _user_step(_text(asked, STEERED), [home.image(home.uploaded / "deeper")]))
    home.write(steps)
    plain = await _reopened(tmp_path / "plain")
    history = await _reopened(tmp_path / "with", **_gemini_dir(home))
    assert _users(history) == _users(plain)

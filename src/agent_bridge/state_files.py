"""How a state file that several processes write is read, locked and put in place: used by the bridge and by abc."""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

LOCK_SUFFIX = ".lock"  # held for the length of one save, so two windows' saves follow each other
LOCK_WAIT = 2.0  # seconds a save waits for another window's; then it goes on without the lock
LOCK_STALE = 10.0  # seconds after which a lock is taken for one a dead window left
LOCK_REFUSALS = 5  # times a refusal to make the lock is tried again before the save goes on without it
READ_TRIES = 5  # times the file is opened before it is taken as one that cannot be opened now
NOT_OPENED = "not opened"  # why `read_object` has no object: the file is there and could not be opened
REPLACE_TRIES = 10  # times a file is put in place before it is let go
REPLACE_PAUSE = 0.02  # seconds between them


@contextlib.contextmanager
def locked(path: Path, wait: float = LOCK_WAIT) -> Iterator[bool]:
    """Holds a state file's lock for the length of one save (the settings file's, and `models_seen`'s and the prompt
    history's): the file `<name>.lock`, made only if it is not there and removed after the save. A lock left by a window that died (older than `LOCK_STALE`) is removed.
    A lock that cannot be made, or is not had within `wait`, does not stop the save: it goes on without it, and is told so (False)."""
    lock = path.with_name(path.name + LOCK_SUFFIX)
    held = False
    end = time.monotonic() + wait
    refused = 0
    while True:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            held = True
            break
        except FileExistsError:
            with contextlib.suppress(OSError):
                if time.time() - lock.stat().st_mtime > LOCK_STALE:
                    lock.unlink()
                    continue
        except PermissionError:
            # Windows, while another window removes its lock: tried again, a few times. A folder that cannot be
            # written refuses every time, and the save says so itself without the wait.
            refused += 1
            if refused >= LOCK_REFUSALS:
                break
        except OSError:
            break
        if time.monotonic() >= end:
            break
        time.sleep(0.02)
    try:
        yield held
    finally:
        if held:
            with contextlib.suppress(OSError):
                lock.unlink()


def read_object(path: Path) -> tuple[dict[str, Any], str | None]:
    """The file's object as it is, and None; or an empty object and why it could not be read as a whole. A missing
    file is an empty object."""
    text = ""
    for attempt in range(READ_TRIES):
        try:
            text = path.read_text(encoding="utf-8-sig")
            break
        except FileNotFoundError:
            return {}, None
        except UnicodeDecodeError as exc:
            return {}, type(exc).__name__
        except OSError:  # Windows refuses for a moment while another window puts its new file in place
            if attempt == READ_TRIES - 1:
                return {}, NOT_OPENED
            time.sleep(0.02)
    try:
        raw = json.loads(text)
    except (ValueError, RecursionError) as exc:  # not JSON, or nested deeper than Python reads
        return {}, type(exc).__name__
    if not isinstance(raw, dict):
        return {}, "not an object"
    return raw, None


def write_json(path: Path, value: Any) -> None:
    """Puts the file in place whole. Windows refuses the replace while another window has the file open: it is tried
    again a few times, and `value`, when it is a function, is made again at each try, so what another window wrote
    meanwhile is kept. One that cannot be written is let go."""
    for attempt in range(REPLACE_TRIES):
        temp = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, suffix=".tmp",
                                             delete=False) as out:
                temp = out.name
                json.dump(value() if callable(value) else value, out, ensure_ascii=False)
            os.replace(temp, path)
            return
        except OSError as exc:
            if temp is not None:
                Path(temp).unlink(missing_ok=True)
            if not isinstance(exc, PermissionError) or attempt == REPLACE_TRIES - 1:
                return
        time.sleep(REPLACE_PAUSE)

"""How long abc keeps what it puts in its own folders under the state folder: a job's answers, the pages read, and the
big results kept outside the conversation. Each is deleted once nothing has written it for its days."""

from __future__ import annotations

import re
import time
from contextlib import suppress
from pathlib import Path

RESULT_DAYS = 30  # `results/<session>/*.txt`: past a week, as a conversation reopened later may ask for one by name
RESULT_NAME = re.compile(r".+\.txt")


def _own(folder: Path) -> bool:
    return folder.is_dir() and not folder.is_symlink() and not folder.is_junction()


def drop_old(root: Path, days: float, name: re.Pattern[str]) -> None:
    """Delete the files called `name` in the folders under `root` that nothing has written for `days`, and the folders
    left empty. A folder that is a link, `root` too, is not abc's, and is left alone; so is what cannot be read or is
    open in another window."""
    cutoff = time.time() - days * 86_400
    for folder in _inside(root):
        for path in _inside(folder):
            with suppress(OSError):
                if name.fullmatch(path.name) and path.lstat().st_mtime < cutoff:
                    path.unlink()
        if _own(folder):
            with suppress(OSError):
                folder.rmdir()  # only when empty


def _inside(folder: Path) -> list[Path]:
    """What is in a folder of abc's own; nothing when it is a link, no folder, or cannot be read."""
    with suppress(OSError):
        if _own(folder):
            return list(folder.iterdir())
    return []

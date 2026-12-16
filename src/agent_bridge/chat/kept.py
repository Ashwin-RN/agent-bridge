"""How long abc keeps what it puts in its own folders under the state folder: a job's answers, the pages read, and the
big results kept outside the conversation. Each is deleted once nothing has written it for its days."""

from __future__ import annotations

import re
import time
from pathlib import Path

RESULT_DAYS = 30  # `results/<session>/*.txt`: past a week, as a conversation reopened later may ask for one by name
RESULT_NAME = re.compile(r".+\.txt")


def drop_old(root: Path, days: float, name: re.Pattern[str]) -> None:
    """Delete the files called `name` in the folders under `root` that nothing has written for `days`, and the folders
    left empty. A folder that is a link is not abc's, and is left alone."""
    if not root.is_dir():
        return
    cutoff = time.time() - days * 86_400
    for folder in root.iterdir():
        if not folder.is_dir() or folder.is_symlink() or folder.is_junction():
            continue
        for path in folder.iterdir():
            try:
                if name.fullmatch(path.name) and path.lstat().st_mtime < cutoff:
                    path.unlink()
            except OSError:
                pass  # gone already, or open in another window
        try:
            folder.rmdir()
        except OSError:
            pass  # not empty

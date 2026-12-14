"""Which files changed in a job's folder while the job ran, read from Git before and after it.

For a backend that is kept read-only by an instruction in its prompt, not by a sandbox (`agy`): the bridge used to
ask the model for a last line saying whether it changed a file, which broke exact output and JSON. It now looks
itself. What it sees is the folder, not the job: a change someone else made there meanwhile is listed too. A folder
outside a Git repository, or a Git that does not answer in time, gives nothing (`None`): not known.

Seen: a file that is new, gone, or differs from the last commit and was written during the job; a commit made during
the job. Not seen: a file Git ignores, and a file changed and put back as it was.
"""

from __future__ import annotations

import asyncio
import logging
import os
from dataclasses import dataclass

logger = logging.getLogger("agent_bridge.file_changes")

GIT_SECONDS = 5.0  # for each Git call; a repository too slow for that is not watched
LISTED_MOST = 200


@dataclass(frozen=True, slots=True)
class Snapshot:
    root: str
    head: str  # "" in a repository with no commit yet
    files: dict[str, tuple[str, int | None, int | None]]  # path from the root: Git's two letters, mtime, size


def _entries(output: str) -> tuple[str, list[tuple[str, str]]]:
    """`git status --porcelain=v2 --branch -z`: the commit checked out, and `(two letters, path)` for each entry."""
    head, found = "", []
    parts = output.split("\0")
    renamed: str | None = None
    for part in parts:
        if renamed is not None:  # the path a renamed or copied file had before: listed too
            if part:
                found.append((renamed, part))
            renamed = None
            continue
        if part.startswith("# branch.oid "):
            oid = part[len("# branch.oid "):].strip()
            head = "" if oid == "(initial)" else oid
        elif part.startswith("1 "):
            fields = part.split(" ", 8)
            if len(fields) == 9:
                found.append((fields[1], fields[8]))
        elif part.startswith("2 "):
            fields = part.split(" ", 9)
            if len(fields) == 10:
                found.append((fields[1], fields[9]))
            renamed = fields[1]
        elif part.startswith("u "):
            fields = part.split(" ", 10)
            if len(fields) == 11:
                found.append((fields[1], fields[10]))
        elif part.startswith("? "):
            found.append(("??", part[2:]))
    return head, found


def _stat(root: str, path: str) -> tuple[int | None, int | None]:
    try:
        st = os.stat(os.path.join(root, path))
    except OSError:
        return (None, None)
    return (st.st_mtime_ns, st.st_size)


async def _status(root_or_cwd: str) -> tuple[str, list[tuple[str, str]]] | None:
    from agent_bridge.runners import _run_git

    code, out, _err = await _run_git(
        # No optional locks: a plain status may write the index, which could meet the owner's own Git command.
        ["--no-optional-locks", "status", "--porcelain=v2", "--branch", "-z", "--untracked-files=all"],
        cwd=root_or_cwd, timeout_seconds=GIT_SECONDS,
    )
    return _entries(out) if code == 0 else None


async def snapshot(cwd: str) -> Snapshot | None:
    """The state of the repository `cwd` is in, or None when it is in none or Git cannot say."""
    from agent_bridge.runners import _run_git

    try:
        (code, root, _err), status = await asyncio.gather(
            _run_git(["rev-parse", "--show-toplevel"], cwd=cwd, timeout_seconds=GIT_SECONDS),
            _status(cwd),
        )
        if code != 0 or not root or status is None:
            return None
        head, found = status
        files = await asyncio.to_thread(lambda: {path: (xy, *_stat(root, path)) for xy, path in found})
        return Snapshot(root=root, head=head, files=files)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - not known is an answer; the job is never held up for this
        logger.debug("No Git state for %s: %s", cwd, exc)
        return None


async def changed_since(before: Snapshot) -> list[str] | None:
    """The paths, from the repository's top folder, that differ from `before`, sorted; None when Git cannot say."""
    from agent_bridge.runners import _run_git

    after = await snapshot(before.root)
    if after is None:
        return None
    changed = {path for path in before.files.keys() | after.files.keys()
               if before.files.get(path) != after.files.get(path)}
    if after.head != before.head and after.head:
        try:
            if before.head:
                names = ["diff", "--name-only", "-z", before.head, after.head]
            else:  # the repository's first commit was made meanwhile: every file in it
                names = ["ls-tree", "-r", "--name-only", "-z", after.head]
            code, out, _err = await _run_git(names, cwd=before.root, timeout_seconds=GIT_SECONDS)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            return None
        if code != 0:
            return None
        changed.update(name for name in out.split("\0") if name)
    return sorted(changed)

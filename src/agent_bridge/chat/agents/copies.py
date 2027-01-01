"""A job's Git worktree and the changes the owner took from it."""

from __future__ import annotations

import asyncio
import os
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from agent_bridge import runners
from agent_bridge.chat.agents import scope
from agent_bridge.chat.agents.job import AgentError
from agent_bridge.chat.agents.wire import DROP_FOLDER
from agent_bridge.toolsvc.gate import is_secret

CACHES = frozenset({"__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache", "node_modules"})  # no one's work


def _git(root: Path, *args: str, index: Path | None = None, data: bytes = b"") -> bytes:
    env = runners.probe_env()
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        env.pop(key, None)
    if index:
        env["GIT_INDEX_FILE"] = str(index)
    result = subprocess.run(["git", "-c", "core.quotePath=false", *args], cwd=root, env=env, input=data,
                            capture_output=True, timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode:
        raise AgentError("abc agent: " + " ".join(result.stderr.decode("utf-8", "replace").splitlines()))
    return result.stdout


def _root(folder: Path) -> Path:
    return Path(_git(folder, "rev-parse", "--show-toplevel").decode().rstrip("\r\n")).resolve()


def _snapshot(root: Path, start: str, state: Path | None = None) -> tuple[str, list[str]]:
    """Build a tree without refreshing or writing the real index."""
    with tempfile.TemporaryDirectory() as temp:
        index = Path(temp) / "index"
        _git(root, "read-tree", start, index=index)
        names = _git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard", index=index)
        omitted = []
        for raw in names.split(b"\0"):
            if raw:
                name = os.fsdecode(raw)
                parts = Path(name).parts
                link = (root / name).is_symlink()
                if DROP_FOLDER in parts or is_secret(parts) or link and scope.secret(str(root / name), str(root)):
                    omitted.append(name)
        paths = [".", *(":(exclude,literal)" + name for name in omitted)]
        if state and state != root and state.is_relative_to(root):
            paths.append(":(exclude,literal)" + state.relative_to(root).as_posix())
        _git(root, "add", "-A", "--pathspec-from-file=-", "--pathspec-file-nul",
             index=index, data=os.fsencode("\0".join(paths) + "\0"))
        if omitted:
            _git(root, "update-index", "--force-remove", "-z", "--stdin", index=index,
                 data=os.fsencode("\0".join(omitted) + "\0"))
        return _git(root, "write-tree", index=index).decode().strip(), omitted


def _bytes(path: Path) -> bytes | None:
    """What a file holds; None for what is no file of its own, such as a link."""
    return path.read_bytes() if path.is_file() and not path.is_symlink() else None


def _line_ends_as(path: Path, like: bytes | None) -> None:
    """Git writes a text file with the line ends of its settings (CRLF under `core.autocrlf`). One that had LF keeps LF."""
    now = _bytes(path)
    if like and now and b"\n" in like and b"\r\n" not in like and b"\0" not in now and b"\r\n" in now:
        path.write_bytes(now.replace(b"\r\n", b"\n"))


@dataclass
class Taken:
    """One take: the tree it started from, its patch, and each file before and after it."""
    base: str
    patch: Path
    before: dict[str, bytes | None]
    after: dict[str, bytes | None]


@dataclass
class Copy:
    lead: Path
    path: Path
    branch: str
    commit: str
    store: Path
    initial: str
    base: str
    omitted: list[str]
    taken: list[Taken] = field(default_factory=list)
    busy: bool = False
    uncertain: bool = False

    def _current(self) -> tuple[str, list[str]]:
        if _root(self.path) != self.path or _root(self.lead) != self.lead:
            raise AgentError(f"abc agent: the repository moved. Check {self.path}")
        return _snapshot(self.path, self.base)

    def change(self, undo: bool) -> str:
        """Keep the old tree with each patch so undo also restores the next take's starting point."""
        aside = ""
        if undo:
            if _root(self.lead) != self.lead:
                raise AgentError(f"abc agent: the repository moved. Check {self.path}")
            if not self.taken:
                return "Nothing to undo."
            last = self.taken[-1]
            target, saved = last.base, last.patch
            patch = saved.read_bytes()
        else:
            target, left = self._current()
            if left:
                aside = f"\nNot taken, as they may hold secrets: {', '.join(left)}. They are in {self.path}"
            if target == self.base:
                return "Nothing to take." + aside
            patch = _git(self.path, "diff", "--binary", "--full-index", "--no-ext-diff", "--no-textconv",
                         "--no-color", "--no-relative", "--src-prefix=a/", "--dst-prefix=b/", "--no-renames",
                         self.base, target, "--")
            self.store.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=self.store, suffix=".patch", delete=False) as out:
                saved = Path(out.name)
                out.write(patch)
        files = _git(self.lead, "diff-tree", "-r", "--no-renames", "--name-only", "-z", self.base, target, "--")
        paths = [os.fsdecode(raw) for raw in files.split(b"\0") if raw]
        names = ", ".join(paths)
        before = {name: _bytes(self.lead / name) for name in paths}
        fresh = {name for name in paths if not os.path.lexists(self.lead / name)}
        args = ["-c", "apply.ignoreWhitespace=no", "apply", "--whitespace=nowarn", *(["--reverse"] if undo else [])]
        try:
            _git(self.lead, *args, "--check", data=patch)
            _git(self.lead, *args, data=patch)
        except (AgentError, subprocess.TimeoutExpired) as exc:
            for name, held in before.items():  # Git may have stopped half way, at a file another program holds open
                path = self.lead / name
                if held is not None and _bytes(path) != held:
                    path.write_bytes(held)
                elif name in fresh:
                    path.unlink(missing_ok=True)
            if not undo:
                saved.unlink(missing_ok=True)
            raise AgentError(f"abc agent: patch for {names} did not fit. Worktree: {self.path}. {exc}") from exc
        for name, held in before.items():
            if undo and held == last.after[name] and (old := last.before[name]) is not None:
                (self.lead / name).write_bytes(old)  # not touched since: exactly as it was
            elif b"\r\n" not in patch:
                _line_ends_as(self.lead / name, _bytes(self.path / name) if held is None else held)
        if undo:
            self.taken.pop()
        else:
            self.taken.append(Taken(self.base, saved, before, {name: _bytes(self.lead / name) for name in paths}))
        self.base = target
        return ("Undid changes to " if undo else "Took changes to ") + names + aside

    def remove_if_taken(self) -> bool:
        """Keep unexpected commits, staged work, ignored files and anything we cannot check."""
        try:
            if self.uncertain:
                return False
            current, omitted = self._current()
            if current != self.base or omitted:
                return False
            ignored = _git(self.path, "ls-files", "-o", "-i", "--exclude-standard", "-z").split(b"\0")
            if any(raw and CACHES.isdisjoint(Path(os.fsdecode(raw)).parts) for raw in ignored):
                return False
            if b"160000 " in _git(self.path, "ls-files", "--stage", "-z"):
                return False
            if _git(self.path, "write-tree").decode().strip() not in (self.initial, self.base):
                return False
            ref = "refs/heads/" + self.branch
            if _git(self.path, "symbolic-ref", "HEAD").decode().strip() != ref:
                return False
            if _git(self.path, "rev-parse", "HEAD").decode().strip() != self.commit:
                return False
            _git(self.lead, "worktree", "remove", "--force", str(self.path))
            _git(self.lead, "update-ref", "-d", ref, self.commit)
            return True
        except (AgentError, OSError, ValueError, subprocess.TimeoutExpired):
            return False


async def prepare(job_id: str, cwd: str, state: Path) -> tuple[Copy, str]:
    """Start at HEAD, then check out the lead's working files in the new folder."""
    try:
        made = await runners.prepare_job_worktree(job_id=job_id, cwd=cwd, state_dir=state, defer_checkout=True)
    except (RuntimeError, OSError) as exc:
        raise AgentError("abc agent: " + " ".join(str(exc).splitlines())) from exc
    path = Path(str(made["worktree_path"]))
    commit = str(made["worktree_commit"])
    try:
        lead = await asyncio.to_thread(_root, Path(cwd))
        base, omitted = await asyncio.to_thread(_snapshot, lead, commit, state.resolve())
        await asyncio.to_thread(_git, path, "read-tree", "-u", "--reset", base)
        folder = path / Path(cwd).resolve().relative_to(lead)
        folder.mkdir(parents=True, exist_ok=True)
        return Copy(lead, path, str(made["worktree_branch"]), commit, state / "chat" / "takes" / job_id,
                    base, base, omitted), str(folder)
    except (AgentError, OSError, ValueError, subprocess.TimeoutExpired) as exc:
        raise AgentError(f"abc agent: could not fill the worktree at {path}. {exc}") from exc

"""The files a job is given, counted without any model, and how to split a load too big for one agent.

`count` takes what `--files` named (files, folders, `PATH:START-END` for a part of a file), walks the folders (leaving
out `SKIP_DIRS` and files that are not text) and counts the lines. A file that may hold secrets
(`toolsvc.gate.is_secret`, by its path and by the path a link leads to) is never given, named or found in a folder,
and a walk follows no link: what a job is given may go to another provider. `over_limit` says, when the total is over
`LINE_LIMIT`, how to split it into balanced groups by lines; a file over the limit alone is cut into parts of itself.
"""

from __future__ import annotations

import math
import os
import re
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath

from agent_bridge.chat.agents.wire import DROP_FOLDER
from agent_bridge.toolsvc.gate import is_secret

# The most lines one job is given unless `--whole` is passed. NOT MEASURED YET: to be set by measurement (the share of
# its files a job really opens, by size, on the routes abc runs). The Lean Tests run gave four agents about 70,000 lines
# and most of the big files were left unread; this is a placeholder below that.
LINE_LIMIT = 15_000

SKIP_DIRS = frozenset({DROP_FOLDER, ".git", ".hg", ".svn", ".venv", "venv", "node_modules", "__pycache__",
                       ".mypy_cache", ".pytest_cache", ".ruff_cache", ".tox", "dist", "build", ".idea", ".vscode"})
FILES_MOST = 5_000  # files counted at most; past it the count says it was cut
SNIFF_BYTES = 8192  # a file with a NUL byte here is not text
LISTED_MOST = 12  # files named in a line before "and N more"
PART = re.compile(r"^(?P<path>.+):(?P<start>\d+)-(?P<end>\d+)$")


@dataclass(frozen=True)
class Given:
    """One file a job is given: all of it, or lines `start` to `end`."""

    path: str  # absolute
    shown: str  # as it is shown: relative to the job's folder where it is under it
    lines: int  # the lines given (of the part, for a part)
    start: int | None = None
    end: int | None = None

    @property
    def named(self) -> str:
        return f"{self.shown}:{self.start}-{self.end}" if self.start is not None else self.shown


@dataclass
class Scope:
    files: list[Given] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    others: list[str] = field(default_factory=list)  # files that are not text: named by their whole path, not counted
    secret: int = 0  # files that may hold secrets, left out
    links: int = 0  # links found in a folder, not followed
    cut: bool = False  # more than FILES_MOST files

    @property
    def not_text(self) -> int:
        return len(self.others)

    @property
    def total(self) -> int:
        return sum(one.lines for one in self.files)

    def words(self) -> str:
        """"12 files, 9,400 lines", with what was left out."""
        text = f"{plural(len(self.files), 'file')}, {plural(self.total, 'line')}"
        extra = []
        if self.missing:
            extra.append(f"not found: {listed(self.missing)}")
        if self.not_text:
            extra.append(f"{plural(self.not_text, 'file')} not text, not counted")
        if self.secret:
            extra.append(f"{plural(self.secret, 'file')} that may hold secrets, left out")
        if self.links:
            extra.append(f"{plural(self.links, 'link')} in a folder, not followed")
        if self.cut:
            extra.append(f"counted the first {FILES_MOST:,} files only")
        return text + (f" ({'; '.join(extra)})" if extra else "")


def plural(count: int, word: str) -> str:
    return f"{count:,} {word}{'' if count == 1 else 's'}"


def listed(names: list[str], most: int = LISTED_MOST) -> str:
    shown = ", ".join(names[:most])
    return shown + (f" and {len(names) - most:,} more" if len(names) > most else "")


def shown_path(path: str, cwd: str) -> str:
    try:
        relative = os.path.relpath(path, cwd)
    except ValueError:  # another drive
        return path
    return path if relative.startswith("..") else relative


def count_lines(path: str) -> int | None:
    """The lines of a text file, or None for one that is not text or cannot be read."""
    try:
        with open(path, "rb") as handle:
            first = handle.read(SNIFF_BYTES)
            if b"\0" in first:
                return None
            lines, last = first.count(b"\n"), first[-1:]
            while chunk := handle.read(1024 * 1024):
                lines += chunk.count(b"\n")
                last = chunk[-1:]
    except OSError:
        return None
    return lines + (1 if last and last != b"\n" else 0)


def _parts(path: str, cwd: str) -> tuple[str, ...]:
    """The parts of `path` below `cwd` where it lies there, else all of its parts."""
    try:
        relative = os.path.relpath(path, cwd)
    except ValueError:  # another drive
        return PureWindowsPath(path).parts
    if relative == os.pardir or relative.startswith(os.pardir + os.sep):
        return PureWindowsPath(path).parts
    return PureWindowsPath(relative).parts


def secret(path: str, cwd: str) -> bool:
    """Whether the file at `path` may hold secrets (`toolsvc.gate.is_secret`), by its path and by the path it resolves
    to (where a link leads): each by its parts below `cwd` where it lies there, else by all of them."""
    return is_secret(_parts(path, cwd)) or is_secret(_parts(os.path.realpath(path), os.path.realpath(cwd)))


def _link(path: str, scope: Scope) -> bool:
    if os.path.islink(path) or os.path.isjunction(path):
        scope.links += 1
        return True
    return False


def _walk(folder: str, cwd: str, scope: Scope) -> list[str]:
    """The files under `folder`: no link followed, no folder of `SKIP_DIRS`, no file that may hold secrets."""
    found: list[str] = []
    real, real_cwd = os.path.realpath(folder), os.path.realpath(cwd)  # where the folder leads; nothing below is a link
    for root, dirs, files in os.walk(folder):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not _link(os.path.join(root, d), scope))
        for name in sorted(files):
            path = os.path.join(root, name)
            if _link(path, scope):
                continue
            if is_secret(_parts(path, cwd)) or is_secret(_parts(os.path.join(real, os.path.relpath(path, folder)),
                                                                real_cwd)):
                scope.secret += 1
                continue
            found.append(path)
        if len(found) > FILES_MOST:
            break
    return found


def count(entries: list[str], cwd: str) -> Scope:
    """Count what `--files` named, made absolute from `cwd`. Each file once, its first naming kept."""
    scope, seen = Scope(), set()
    for entry in entries:
        start = end = None
        match = PART.match(entry)
        if match and not os.path.exists(os.path.join(cwd, os.path.expanduser(entry))):
            entry, start, end = match["path"], int(match["start"]), int(match["end"])
            start, end = max(1, min(start, end)), max(1, start, end)  # lines count from 1
        path = os.path.normpath(os.path.join(cwd, os.path.expanduser(entry)))
        if not (os.path.isdir(path) or os.path.isfile(path)):
            scope.missing.append(shown_path(path, cwd))
            continue
        if secret(path, cwd):  # named, or the folder named: by where it leads too
            scope.secret += 1
            continue
        paths = _walk(path, cwd, scope) if os.path.isdir(path) else [path]
        for one in paths:
            if len(scope.files) >= FILES_MOST:
                scope.cut = True
                break
            key = (os.path.normcase(one), start, end)
            if key in seen:
                continue
            seen.add(key)
            lines = count_lines(one)
            if lines is None:
                scope.others.append(one)
                continue
            if start is not None and end is not None:
                part = max(0, min(end, lines) - start + 1)
                scope.files.append(Given(one, shown_path(one, cwd), part, start, end))
            else:
                scope.files.append(Given(one, shown_path(one, cwd), lines))
    return scope


def in_copy(given: Scope, lead: Path, copy: Path, cwd: str) -> Scope:
    """Count the files again where the job will read them, keeping line ranges."""
    def there(name: str) -> str:  # a file from outside the project stays where it is
        real = Path(os.path.realpath(os.path.dirname(name)), os.path.basename(name))  # the window may be open by way of a link
        return str(copy / real.relative_to(lead)) if real.is_relative_to(lead) else name

    entries = []
    for one in given.files:
        entries.append(there(one.path) + (f":{one.start}-{one.end}" if one.start is not None else ""))
    entries.extend(there(name) for name in given.others)
    return count(entries, cwd)


def split(scope: Scope, limit: int = LINE_LIMIT) -> list[list[tuple[str, int]]]:
    """Balanced groups of the scope, each at most `limit` lines where the parts allow: (name, lines) each. A file over
    the limit alone is cut into equal parts of itself first. Largest first into the lightest group."""
    units: list[tuple[str, int]] = []
    for one in scope.files:
        if one.lines <= limit:
            units.append((one.named, one.lines))
            continue
        first = one.start or 1
        pieces = math.ceil(one.lines / limit)
        size = math.ceil(one.lines / pieces)
        for index in range(pieces):
            low = first + index * size
            high = min(first + one.lines - 1, low + size - 1)
            units.append((f"{one.shown}:{low}-{high}", high - low + 1))
    total = sum(lines for _, lines in units)
    groups_needed = max(1, math.ceil(total / limit))
    while True:
        groups: list[list[tuple[str, int]]] = [[] for _ in range(groups_needed)]
        sizes = [0] * groups_needed
        for unit in sorted(units, key=lambda unit: -unit[1]):
            lightest = sizes.index(min(sizes))
            groups[lightest].append(unit)
            sizes[lightest] += unit[1]
        if max(sizes) <= limit or groups_needed >= len(units):
            return [group for group in groups if group]
        groups_needed += 1


def over_limit(scope: Scope, limit: int = LINE_LIMIT) -> str | None:
    """The refusal of a load over `limit`, with the split it suggests; None when it is within it."""
    if scope.total <= limit:
        return None
    groups = split(scope, limit)
    lines = [f"abc agent: {scope.words()} is more than one job reads well (the limit is {limit:,} lines). Split it "
             f"into {len(groups)} jobs, each with its own --files:"]
    for number, group in enumerate(groups, 1):
        size = sum(lines for _, lines in group)
        lines.append(f"  job {number} ({plural(size, 'line')}): --files {' '.join(_quoted(name) for name, _ in group)}")
    lines.append("Or pass --whole to give it to one job all the same.")
    return "\n".join(lines)


def _quoted(name: str) -> str:
    return f'"{name}"' if any(ch.isspace() for ch in name) else name

"""Runs tests side by side and says whether all of them passed.

The verdict never rests on a count or on an exit code alone. pytest first lists the tests by name; each test then
writes a row when it ends; the run passes only if every listed test has exactly one row, none failed, and every
process ended well. A part that was lost, ran twice or died is a failure, and a failed test is never run again to make
it pass."""

from __future__ import annotations

import ast
import contextlib
import itertools
import json
import os
import queue
import shutil
import stat
import subprocess
import sys
import threading
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

RECORD = Path(__file__).with_name("record.py")
# Nothing runs beside a test that holds something to a time limit. `timed` finds those that say so in an assert; these
# files measure in ways of their own.
ALONE = {f"tests/test_{name}.py" for name in (
    "abc_page_answer", "budgets", "chat_codex_fast", "chat_fast", "chat_fresh", "scores", "session_settings",
    "toolsvc_review2")}
UNKNOWN_SECONDS = 0.2  # a test never timed here
START_SECONDS = 1.5  # what one more pytest process costs
SAID = 10  # failures told while the run goes on
SILENT_LIMIT = 600  # a part in which no test ends for so many seconds is stopped, and counts as failed


class CannotList(Exception):
    """pytest could not list the tests: its own words."""


@dataclass
class Result:
    listed: list[str]
    rows: list[dict] = field(default_factory=list)
    broken: list[str] = field(default_factory=list)  # parts whose process did not end well

    @property
    def failed(self) -> list[dict]:
        return [row for row in self.rows if row["outcome"] == "failed"]

    @property
    def skipped(self) -> list[dict]:
        return [row for row in self.rows if row["outcome"] == "skipped"]

    def faults(self) -> list[str]:
        """Why this run is no pass; nothing if it is one."""
        listed, ran = Counter(self.listed), Counter(row["id"] for row in self.rows)
        said = [f"{row['id']}: {_first(row['why'])}" for row in self.failed]
        said += [f"{name}: never finished" for name in (listed - ran)]
        said += [f"{name}: ran more often than it is listed" for name in (ran - listed)]
        # a part with a failed test ends with exit code 1: that is said already
        said += self.broken
        return said or ([] if self.listed else ["no test was listed"])


def _first(text: str) -> str:
    return next((line.strip() for line in text.splitlines() if line.strip()), "no reason given")[:300]


def _file(name: str) -> str:
    return name.split("::", 1)[0]


def _reads_clock(node: ast.AST, held: set[str]) -> bool:
    """Whether this holds a call such as `time.monotonic()` or `loop.time()`, or one of the names in `held`."""
    return any(isinstance(each, ast.Call) and isinstance(each.func, ast.Attribute)
               and each.func.attr in ("monotonic", "perf_counter", "time")
               or isinstance(each, ast.Name) and each.id in held for each in ast.walk(node))


def timed(text: str) -> set[str]:
    """The tests of this file that assert that something took less than some time."""
    found = set()
    for test in ast.walk(ast.parse(text)):
        if not isinstance(test, ast.FunctionDef | ast.AsyncFunctionDef) or not test.name.startswith("test_"):
            continue
        held: set[str] = set()  # the names that hold a time: `began = time.monotonic()`, `took = ... - began`
        for each in ast.walk(test):
            if isinstance(each, ast.Assign) and _reads_clock(each.value, held):
                held |= {name.id for target in each.targets for name in ast.walk(target) if isinstance(name, ast.Name)}
        if any(isinstance(each, ast.Compare) and any(isinstance(sign, ast.Lt | ast.LtE) for sign in each.ops)
               and _reads_clock(each, held)
               for claim in ast.walk(test) if isinstance(claim, ast.Assert) for each in ast.walk(claim.test)):
            found.add(test.name)
    return found


def _start(root: Path, out: Path, name: str, files: Iterable[str], keep: list[str] | None, args: list[str],
           list_only: bool = False) -> tuple[subprocess.Popen, Path, Path]:
    spec, rows, log = (out / f"{name}.{kind}" for kind in ("json", "rows", "txt"))
    spec.write_text(json.dumps({"files": list(files), "keep": keep, "rows": str(rows), "list_only": list_only,
                                "args": ["-q", "-p", "no:cacheprovider", "-o", "tmp_path_retention_policy=failed", *args]}), encoding="utf-8")
    rows.touch()
    with log.open("wb") as said:
        return subprocess.Popen([sys.executable, str(RECORD), str(spec)], cwd=root, stdin=subprocess.DEVNULL,
                                stdout=said, stderr=subprocess.STDOUT), rows, log


def _rows(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.endswith("}")]


def _tail(log: Path, lines: int = 12) -> str:
    return "\n".join(log.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:])


def _stop(process: subprocess.Popen) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)], capture_output=True)
    process.kill()
    process.wait()


def _ended(process: subprocess.Popen, rows: Path) -> int | str:
    """Wait for a part, however long it takes, as long as its tests go on ending."""
    size, since = 0, time.monotonic()
    while True:
        try:
            return process.wait(1)
        except subprocess.TimeoutExpired:
            now = rows.stat().st_size
            if now != size:
                size, since = now, time.monotonic()
            elif time.monotonic() - since > SILENT_LIMIT:
                _stop(process)
                return f"a stop, as no test ended for {SILENT_LIMIT} s"


def remove(folder: Path) -> None:
    """Delete a temp folder of a run, Git's read-only files in it too. What something still holds open stays."""
    def writable(act: Callable, path: str, _: BaseException) -> None:
        with contextlib.suppress(OSError):
            os.chmod(path, stat.S_IWRITE)
            act(path)

    shutil.rmtree(folder, onexc=writable)


def list_tests(root: Path, out: Path, files: list[str], lanes: int = 1) -> list[str]:
    """The tests of `files` by name, as pytest gives them; `lanes` processes share the files."""
    started = [_start(root, out, f"list{n}", files[n::lanes], None, ["--collect-only"], list_only=True)
               for n in range(min(lanes, len(files)))]
    codes = [process.wait() for process, _, _ in started]
    for code, (_, _, log) in zip(codes, started, strict=True):
        if code not in (0, 5):  # 5: no tests in these files
            raise CannotList(_tail(log, 30))
    return [row["id"] for _, rows, _ in started for row in _rows(rows)]


def parts(names: list[str], seconds: dict[str, float], lanes: int) -> list[list[str]]:
    """The tests in parts of about the same length, longest first; a file stays together unless it is long itself."""
    def cost(name: str) -> float:
        return seconds.get(name, UNKNOWN_SECONDS)

    size = max(sum(map(cost, names)) / (lanes * 4), START_SECONDS * 4)
    by_file: dict[str, list[str]] = defaultdict(list)
    for name in names:
        by_file[_file(name)].append(name)
    pieces: list[tuple[float, list[str]]] = []
    for held in by_file.values():
        piece: list[str] = []
        length = 0.0
        for name in held:
            if piece and length + cost(name) > size:
                pieces.append((length, piece))
                piece, length = [], 0.0
            piece.append(name)
            length += cost(name)
        pieces.append((length, piece))
    made: list[tuple[float, list[str]]] = []
    for length, piece in sorted(pieces, key=lambda each: -each[0]):
        room = next((i for i, (held, _) in enumerate(made) if held + length <= size), None)
        if room is None:
            made.append((length, piece))
        else:
            made[room] = (made[room][0] + length, made[room][1] + piece)
    return [piece for _, piece in sorted(made, key=lambda each: -each[0])]


def run(root: Path, out: Path, scratch: Path, names: list[str], seconds: dict[str, float], lanes: int,
        say: Callable[[str], None] = lambda text: None) -> Result:
    """Run `names`, `lanes` parts at a time, then those held to a time limit with nothing beside them."""
    result = Result(listed=names)
    scratch.mkdir(parents=True, exist_ok=True)  # pytest makes only the last folder of the path it is given
    lock, number = threading.Lock(), itertools.count(1)

    def one(part: list[str]) -> None:
        with lock:
            name = f"part{next(number)}"
        temp = scratch / name
        process, rows, log = _start(root, out, name, dict.fromkeys(map(_file, part)), part, [f"--basetemp={temp}"])
        code = _ended(process, rows)
        ran = _rows(rows)
        bad = [row for row in ran if row["outcome"] == "failed"]
        with lock:
            told = len(result.failed)
            result.rows += ran
            if code != 0 and not (code == 1 and bad):
                result.broken.append(f"{name} ended with {code}; {log}:\n{_tail(log)}")
            for row in bad[:max(0, SAID - told)]:
                say(f"failed: {row['id']}")
        if not bad:
            remove(temp)

    def lane(todo: queue.SimpleQueue) -> None:
        while True:
            try:
                part = todo.get_nowait()
            except queue.Empty:
                return
            try:
                one(part)
            except Exception as exc:  # noqa: BLE001 - a lane that dies must be heard, its tests are missed as well
                with lock:
                    result.broken.append(f"a part could not be run: {exc!r}")

    limits = {file: timed((root / file).read_text(encoding="utf-8")) for file in set(map(_file, names))}
    alone = [name for name in names
             if _file(name) in ALONE or name.split("[", 1)[0].rsplit("::", 1)[-1] in limits[_file(name)]]
    apart = set(alone)
    beside = [name for name in names if name not in apart]
    for group, width in ((beside, lanes), (alone, 1)):
        todo: queue.SimpleQueue = queue.SimpleQueue()
        for part in parts(group, seconds, width):
            todo.put(part)
        threads = [threading.Thread(target=lane, args=(todo,)) for _ in range(width if group else 0)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    return result

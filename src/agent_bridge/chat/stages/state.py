"""What abc keeps of a folder's runs.

In the folder, `.abc-run/state.json` (kept out of Git): how far the run came, with a mark of what each stage was made from, so
that a run that was cut off goes on where it was and does again only what has changed.

In abc's own state folder, and never in the project: which commands the owner agreed to, and which stages they have seen the
result of. A folder that came from somebody else can bring neither."""

from __future__ import annotations

import hashlib
import json
import os
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from agent_bridge.chat.contract import OrchestratorError
from agent_bridge.chat.settings import _write_atomic
from agent_bridge.state_files import locked
from agent_bridge.chat.stages.plan import FOLDER, Plan, Stage, found
from agent_bridge.nesting import process_identity
from agent_bridge.process_control import is_pid_alive

RUNNING, WAITING, DONE, FAILED = "running", "waiting", "done", "failed"  # waiting: done, and the owner has not said go on yet


def of(*parts: object) -> str:
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


def content(files: Iterable[Path]) -> list[list[str]]:
    """Each file's name with a mark of what is in it. Reads them all, so it is run in a thread."""
    held = []
    for file in files:
        try:
            with open(file, "rb") as opened:
                held.append([os.path.normcase(file), hashlib.file_digest(opened, "sha256").hexdigest()])
        except OSError as exc:
            held.append([os.path.normcase(file), type(exc).__name__])
    return held


def _read(path: Path) -> dict[str, Any]:
    try:
        held = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return held if isinstance(held, dict) else {}


class Kept:
    """How far the run in a folder came. One window or terminal at a time has it."""

    def __init__(self, plan: Plan) -> None:
        self.plan, self.path = plan, plan.folder / FOLDER / "state.json"
        self._load()

    def _load(self) -> None:
        held = _read(self.path)
        stages = held.get("stages")
        self.over = held.get("over") is True
        self.stages: dict[str, dict[str, str]] = {name: one for name, one in stages.items() if isinstance(one, dict)} if isinstance(stages, dict) else {}
        self.by, self.process = held.get("by") if isinstance(held.get("by"), int) else 0, held.get("process")

    def take(self, anew: bool, named: bool) -> None:
        """The run is this process's from now on. `anew` forgets how far the last one came, and so does one that begins after a
        finished one, but for `named` stages."""
        if not self.path.parent.is_dir():
            self.path.parent.mkdir(exist_ok=True)
            (self.path.parent / ".gitignore").write_text("*\n", encoding="utf-8")
        with locked(self.path):
            self._load()  # another may have begun while the owner was asked
            if self.by and self.by != os.getpid() and is_pid_alive(self.by) and self.process in (None, process_identity(self.by)):  # and not a later one of its number
                raise OrchestratorError(f"Another abc is running {self.plan.path} now (process {self.by}). Two at once would write over each other.")
            self.by, self.process = os.getpid(), process_identity(os.getpid())
            if anew or self.over and not named:
                self.stages = {}
            self.over = False
            self._write()

    def let_go(self, over: bool = False) -> None:
        self.by, self.process, self.over = 0, None, over
        self._write()

    def put(self, stage: Stage, state: str, mark: str = "") -> None:
        self.stages[stage.name] = {"state": state, "mark": mark, "at": time.strftime("%Y-%m-%d %H:%M:%S")}
        self._write()

    def state(self, stage: Stage) -> str:
        return str(self.stages.get(stage.name, {}).get("state", ""))

    def fits(self, stage: Stage, mark: str, as_it: str = DONE) -> bool:
        """Whether it is done, from what is there now, and what it gave is still there."""
        held = self.stages.get(stage.name, {})
        return held.get("state") == as_it and held.get("mark") == mark and all(found(stage, one) for one in stage.gives)

    def _write(self) -> None:
        _write_atomic(self.path, {"by": self.by, "process": self.process, "over": self.over, "stages": self.stages})


class Agreed:
    """What the owner said yes to in a folder: commands, and stages whose result they have seen."""

    def __init__(self, state_dir: Path, plan: Plan) -> None:
        self.folder = os.path.normcase(os.path.realpath(plan.folder))
        self.path = Path(state_dir) / "chat" / "stages" / f"{of(self.folder)[:32]}.json"
        self.marks = self._marks()

    def _marks(self) -> set[str]:
        return {mark for mark in _read(self.path).get("marks", []) if isinstance(mark, str)}

    def __contains__(self, mark: str) -> bool:
        return mark in self.marks

    def add(self, *marks: str) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with locked(self.path):  # another window may have written meanwhile
            self.marks |= self._marks() | set(marks)
            _write_atomic(self.path, {"folder": self.folder, "marks": sorted(self.marks)})  # the folder for who reads the file

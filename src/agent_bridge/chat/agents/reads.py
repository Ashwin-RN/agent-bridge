"""What a job really had in front of it of the files it was given. The job's own word is not used, and neither is the
wording of its commands: the text its tools gave back is compared with the files themselves, so it is the same for
every route, shell and reading tool.

A line that stands only once in all the files given says which file, and where in it, an output shows. From there the
output is followed up and down for as long as it goes on as the file does, so the lines that many files share are
counted only beside one that is the file's own. Spaces do not count, nor the number or `path:number:` that a tool writes
before a line. A line that is blank, or has a letter beyond ASCII (Windows PowerShell garbles those), shows nothing
itself and is counted when the lines around it are shown. A file with no line of its own (a copy of another) is counted when all of it is shown at once, and else said to be
one that cannot be told. Where the route cuts an output before the model reads it (Codex does, for a long one), the lines cut are
counted all the same. Shown is not understood: the record says what the job had before it, not what it made of it.
"""

from __future__ import annotations

import os
import re
from collections import Counter, deque
from typing import Any

from agent_bridge.chat.agents.scope import Scope, listed, plural, shown_path
from agent_bridge.stream_events import StreamEvent

DONE = (None, "completed", "ok", "success")
EDIT_TOOLS = frozenset({"edit", "write", "multiedit", "notebookedit", "write_file", "edit_file", "write_to_file",
                        "replace_file_content"})
SURE_CHARS = 8  # a shorter line of a file's own may stand in any output: it counts only with others around it
SURE_LINES = 3
_NUMBERED = re.compile(r"^(?:\S.*?[:-]|\s*)\d+(?:[:|→-]|\s|$)")


class _File:
    """The text of one file given (or the part given of it), without its blank lines."""

    def __init__(self, name: str, lines: list[str]) -> None:
        self.name, self.lines = name, len(lines)
        self.text: list[str] = []
        self.beside: list[tuple[int, int]] = []  # the places in `text` each line is counted by: its own, or for
        for line in lines:  # one without those before and after it
            place, plain = len(self.text), _plain(line)
            self.beside.append((place, place) if plain else (place - 1, place))
            if plain:
                self.text.append(plain)
        self.shown: set[int] = set()
        self.told = False  # whether it has a line of its own

    def lines_shown(self) -> int:
        shown = self.shown | {-1, len(self.text)} if self.shown else self.shown  # the file's two ends
        return sum(before in shown and after in shown for before, after in self.beside)


class ReadRecord:
    """Made with the job, off the event loop, from its files as they are then. `note` takes each step as it comes;
    `catch_up` compares the outputs taken since it was last called, also off the loop."""

    def __init__(self, given: Scope, cwd: str) -> None:
        self.cwd = cwd
        self.changed: list[str] = []
        self._edits: dict[str, str] = {}  # item id -> the file an edit asks to change, till its result says it did
        self._outputs: deque[str] = deque()
        self.files: list[_File] = []
        for one in given.files:
            with open(one.path, encoding="utf-8", errors="replace") as handle:
                lines = handle.read().splitlines()
            self.files.append(_File(one.named, lines[(one.start or 1) - 1:one.end]))
        times = Counter(line for file in self.files for line in file.text)
        self._own: dict[str, tuple[_File, int]] = {}  # each line that stands once in all the files
        self._copies: dict[str, list[_File]] = {}  # by its first line, each file with no line of its own
        for file in self.files:
            own = {line: (file, place) for place, line in enumerate(file.text) if times[line] == 1}
            self._own.update(own)
            file.told = bool(own)
            if file.text and not own:
                self._copies.setdefault(file.text[0], []).append(file)

    def note(self, event: StreamEvent) -> None:
        """Take one step of the job."""
        if event.kind in ("tool_result", "command_result"):
            if event.output and self.files:
                self._outputs.append(event.output)
            path = self._edits.pop(event.item_id or "", None)
            if path and event.status in DONE:
                self._changed(path)  # agy's edit that came back with no diff
        elif event.kind == "tool_call" and (event.tool or "").lower() in EDIT_TOOLS and event.item_id and event.path:
            self._edits[event.item_id] = event.path
        elif event.kind == "file_edit" and event.path and event.status in DONE:
            self._changed(event.path)

    def _changed(self, path: str) -> None:
        shown = shown_path(os.path.normpath(os.path.join(self.cwd, path)), self.cwd)
        if shown not in self.changed:
            self.changed.append(shown)

    def catch_up(self) -> None:
        while self._outputs:
            lines = self._outputs.popleft().splitlines()
            rows = [(_plain(line), _plain(_NUMBERED.sub("", line, count=1))) for line in lines if line.strip()]
            followed: dict[_File, set[int]] = {file: set() for file in self.files}  # in this output
            for row, texts in enumerate(rows):
                for text in texts:
                    if (own := self._own.get(text)) is not None and own[1] not in followed[own[0]]:
                        followed[own[0]] |= self._follow(rows, row, *own)
                    for file in self._copies.get(text, ()):
                        if len(_along(rows, row, file, 0, 1)) == len(file.text):
                            file.shown.update(range(len(file.text)))

    @staticmethod
    def _follow(rows: list[tuple[str, str]], row: int, file: _File, place: int) -> set[int]:
        shown = {*_along(rows, row, file, place, -1), *_along(rows, row, file, place, 1)}
        if len(file.text[place]) >= SURE_CHARS or len(shown) >= min(SURE_LINES, len(file.text)):
            file.shown |= shown
        return shown

    def summary(self) -> str:
        """What the job was given, how much of it came up in its tools' outputs, and what did not."""
        if not self.files:
            text = "given no files by --files, so what it read was not checked."
        else:
            lines = sum(file.lines for file in self.files)
            shown = [(file, file.lines_shown()) for file in self.files if file.told or file.shown]
            unseen = [file.name for file, count in shown if not count]
            untold = [file.name for file in self.files if file.lines and not file.told and not file.shown]
            part = [f"{file.name} ({count:,} of {file.lines:,} lines)" for file, count in shown
                    if 0 < count < file.lines]
            text = f"given {plural(len(self.files), 'file')}, {plural(lines, 'line')}; "
            if not unseen and not part and not untold:
                text += "all of it came up in what its tools showed it."
            else:
                text += f"{plural(sum(count for _, count in shown), 'line')} came up in what its tools showed it."
            if part:
                text += f" In part: {listed(part)}."
            if unseen:
                text += f" Not at all: {listed(unseen)}."
            if untold:
                text += f" Cannot be told, having no plain line that is only theirs: {listed(untold)}."
        if self.changed:
            text += f" Changed: {listed(self.changed)}."
        return text

    def data(self) -> dict[str, Any]:
        return {"files": {file.name: {"lines": file.lines, "shown": file.lines_shown()} for file in self.files},
                "changed": list(self.changed)}


def _plain(line: str) -> str:
    return "".join(line.split()) if line.isascii() else ""


def _along(rows: list[tuple[str, str]], row: int, file: _File, place: int, step: int) -> list[int]:
    """The places of `file` that the rows show one after another from here, up (-1) or down (1)."""
    found = []
    while 0 <= row < len(rows) and 0 <= place < len(file.text):
        if file.text[place] in rows[row]:
            found.append(place)
            place += step
        elif rows[row][1]:  # else a blank line with its number
            break
        row += step
    return found

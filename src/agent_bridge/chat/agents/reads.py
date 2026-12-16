"""What a job really opened, from its own events, beside what it was given. The agent's own word is not used.

`ReadRecord.note` takes each step of the job (`StreamEvent`):

- a read tool (Claude Code's `Read` and `NotebookRead`, agy's `read_file` and `view_file`): the file and the lines it
  asked for (`offset`/`limit`, `StartLine`/`EndLine`; Claude Code's `Read` with no limit reads `CLAUDE_READ_LINES`);
- a shell command (Codex reads files this way; Claude Code's Bash and agy's `run_command` too): the files it reads, as
  the work record reads them (`record.command_files`: `cat`, `type`, `Get-Content`, `head`, `sed`, ...), with the
  lines where the command says (`sed -n 'A,Bp'`, `head -n N`, `-TotalCount N`), else the whole file;
- a search (`Grep`, `Glob`, `rg`, `grep`, `Select-String`, ...): counted as a search, not as a file opened;
- any other command: counted as one abc cannot read for files, which makes the count uncertain;
- a file edit: kept, so a read-only job that changed a file says so.

The lines opened are kept as a union of ranges per file, so reading a part twice counts once. Opened is not the same as
understood: the record says what was asked for, not what the agent made of it.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from agent_bridge.chat.agents.scope import Scope, count_lines, listed, plural, shown_path
from agent_bridge.stream_events import StreamEvent

CLAUDE_READ_LINES = 2000  # what Claude Code's Read gives with no limit
READ_TOOLS = frozenset({"read", "notebookread", "read_file", "view_file", "readfile", "viewfile"})
SEARCH_TOOLS = frozenset({"grep", "glob", "search", "grep_search", "find_by_name", "codebase_search", "list_dir",
                          "ls"})
COMMAND_TOOLS = frozenset({"bash", "powershell", "shell", "run_command", "exec_command", "local_shell"})
EDIT_TOOLS = frozenset({"write", "edit", "multiedit", "notebookedit", "write_file", "edit_file", "replace_file_content",
                        "write_to_file"})
# Commands that read no file's content: they do not make the count uncertain.
QUIET_COMMANDS = frozenset({"ls", "dir", "pwd", "cd", "echo", "get-childitem", "gci", "get-location", "which", "where",
                            "where.exe", "set-location", "test-path", "wc", "find"})
PATH_KEYS = ("file_path", "notebook_path", "path", "absolutepath", "targetfile", "file", "filepath")
START_KEYS = ("offset", "startline", "start_line", "start")
END_KEYS = ("endline", "end_line", "end")
LIMIT_KEYS = ("limit", "lines", "count")
_SED = re.compile(r"\bsed\s+(?:-\w+\s+)*-n\s+['\"]?(\d+),(\d+)p")
_HEAD = re.compile(r"\bhead\s+(?:-n\s*|-)(\d+)\b")
_FIRST = re.compile(r"-(?:TotalCount|First|Head)\s+(\d+)\b", re.I)
_SEGMENTS = re.compile(r"\|\||&&|[;|&\n]")  # one command line's commands
_DRIVE_SLASH = re.compile(r"^[\\/](?=[A-Za-z]:(?:[\\/]|$))")
WHOLE = 0  # the end of a range that runs to the end of the file


def _lower_keys(given: Any) -> dict[str, Any]:
    return {str(key).lower(): value for key, value in given.items()} if isinstance(given, Mapping) else {}


def _int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isascii() and value.strip().isdigit():
        return int(value.strip())
    return None


@dataclass
class ReadRecord:
    cwd: str
    opened: dict[str, list[tuple[int, int]]] = field(default_factory=dict)  # normcased path -> ranges (end 0: whole)
    names: dict[str, str] = field(default_factory=dict)  # normcased path -> the path
    searches: int = 0
    unclear: list[str] = field(default_factory=list)  # commands abc could not read for files
    changed: list[str] = field(default_factory=list)
    _seen: set[str] = field(default_factory=set)  # command item ids already taken
    _by_item: dict[str, list[tuple[str, tuple[int, int]]]] = field(default_factory=dict)  # what each call opened

    # --- taking steps ---

    def note(self, event: StreamEvent) -> None:
        """Take one step of the job."""
        kind = event.kind
        if kind == "tool_call":
            tool = (event.tool or "").lower().rsplit(".", 1)[-1]
            given = _lower_keys(event.input)
            if tool in READ_TOOLS:
                self._read_tool(event, tool, given)
            elif tool in SEARCH_TOOLS:
                self.searches += 1
            elif tool in COMMAND_TOOLS:
                line = given.get("command") or given.get("commandline") or given.get("cmd")
                if isinstance(line, str):
                    self._command(event.item_id, line)
            elif tool in EDIT_TOOLS:
                path = self._path_of(event, given)
                if path:
                    self._changed(path)
        elif kind in ("command", "command_result"):
            if isinstance(event.input, Mapping):
                # agy: the step's text is a title and the line is `CommandLine`, at times only on the result
                given = _lower_keys(event.input)
                line = given.get("commandline") or given.get("command") or given.get("cmd")
            elif event.tool == "run_command" and not isinstance(event.input, str):
                line = None  # agy with no input yet: its text is the step's title, not the line
            else:
                line = event.text if isinstance(event.text, str) and event.text else event.input
            if isinstance(line, str) and line.strip():
                self._command(event.item_id, line)
            if kind == "command_result":
                self._result(event)
        elif kind == "tool_result":
            self._result(event)
        elif kind == "file_edit" and event.path and event.status in (None, "ok", "completed", "success", "applied"):
            self._changed(event.path)

    def _result(self, event: StreamEvent) -> None:
        """A call whose result says it failed opened nothing: what it was counted for is taken back."""
        failed = (event.exit_code is not None and event.exit_code != 0) or event.status in (
            "error", "failed", "declined", "rejected", "denied")
        if not failed or not event.item_id:
            return
        for key, span in self._by_item.pop(event.item_id, []):
            spans = self.opened.get(key, [])
            if span in spans:
                spans.remove(span)
            if not spans:
                self.opened.pop(key, None)

    def _path_of(self, event: StreamEvent, given: dict[str, Any]) -> str | None:
        for key in PATH_KEYS:
            value = given.get(key)
            if isinstance(value, str) and value.strip():
                return value
        if isinstance(event.path, str) and event.path.strip():
            return event.path
        return next((p for p in event.paths if p.strip()), None)

    def _read_tool(self, event: StreamEvent, tool: str, given: dict[str, Any]) -> None:
        path = self._path_of(event, given)
        if not path:
            return
        start = next((_int(given[k]) for k in START_KEYS if _int(given.get(k)) is not None), None)
        end = next((_int(given[k]) for k in END_KEYS if _int(given.get(k)) is not None), None)
        limit = next((_int(given[k]) for k in LIMIT_KEYS if _int(given.get(k)) is not None), None)
        low = max(1, start or 1)
        if end is not None:
            high = max(low, end)
        elif limit is not None:
            high = low + max(1, limit) - 1
        elif tool == "read":  # Claude Code's Read with no limit
            high = low + CLAUDE_READ_LINES - 1
        else:
            high = WHOLE
        self._opened(path, low, high, event.item_id)

    def _command(self, item_id: str | None, line: str) -> None:
        if item_id:
            if item_id in self._seen:
                return
            self._seen.add(item_id)
        from agent_bridge.chat import big_results as big
        from agent_bridge.chat.record import command_files
        from agent_bridge.stream_events import unwrap_shell_command

        files, searched = command_files(line)
        if searched:
            self.searches += 1
        inner = unwrap_shell_command(line)
        low, high = 1, WHOLE
        if match := _SED.search(inner):
            low, high = int(match[1]), int(match[2])
        elif (match := _HEAD.search(inner)) or (match := _FIRST.search(inner)):
            high = int(match[1])
        for path in files:
            self._opened(path, low, high, item_id)
        for segment in _SEGMENTS.split(inner):
            words = segment.split()
            while words and (words[0].lower() in big.PREFIXES or big._ASSIGN.match(words[0])):
                words = words[1:]
            verb = big._verb(words[0]) if words else ""
            if verb and verb not in QUIET_COMMANDS and verb not in big.READERS and verb not in big.SEARCHERS \
                    and verb not in ("gc", "get-content", "select-string", "sls"):
                self.unclear.append(inner.strip()[:200])
                return

    def _key(self, path: str) -> tuple[str, str]:
        path = _DRIVE_SLASH.sub("", path.strip().strip("'\""))
        full = os.path.normpath(os.path.join(self.cwd, os.path.expanduser(path)))
        return os.path.normcase(full), full

    def _opened(self, path: str, low: int, high: int, item_id: str | None = None) -> None:
        key, full = self._key(path)
        self.names.setdefault(key, full)
        self.opened.setdefault(key, []).append((low, high))
        if item_id:
            self._by_item.setdefault(item_id, []).append((key, (low, high)))

    def _changed(self, path: str) -> None:
        _, full = self._key(path)
        shown = shown_path(full, self.cwd)
        if shown not in self.changed:
            self.changed.append(shown)

    # --- the result ---

    def lines_of(self, key: str, file_lines: int, within: tuple[int, int] | None = None) -> int:
        """The lines of a file opened, counted once, within `within` (a part given) when there is one."""
        low_bound, high_bound = within or (1, file_lines)
        high_bound = min(high_bound, file_lines)
        spans = sorted((low, file_lines if high == WHOLE else min(high, file_lines))
                       for low, high in self.opened.get(key, ()))
        total, reach = 0, low_bound - 1
        for low, high in spans:
            low, high = max(low, reach + 1, low_bound), min(high, high_bound)
            if high >= low:
                total += high - low + 1
                reach = high
        return total

    def _seen_of(self, one: Any) -> int:
        key = os.path.normcase(one.path)
        if key not in self.opened:
            return 0
        within = (one.start, one.end) if one.start is not None and one.end is not None else None
        return self.lines_of(key, one.file_lines, within)

    def not_opened(self, given: Scope | None) -> list[str]:
        """The files (or parts) given of which no line was opened."""
        return [one.named for one in (given.files if given is not None else []) if not self._seen_of(one)]

    def summary(self, given: Scope | None) -> str:
        """One paragraph: what it was given, what it opened, what it did not, and what makes the count uncertain."""
        files = given.files if given is not None else []
        parts = [f"given {plural(len(files), 'file')}, {plural(sum(f.lines for f in files), 'line')}"
                 if files else "given no files"]
        given_keys = {os.path.normcase(f.path) for f in files}
        opened_given, lines_given, not_opened = 0, 0, self.not_opened(given)
        for one in files:
            seen = self._seen_of(one)
            if seen:
                opened_given += 1
                lines_given += seen
        others = [key for key in self.opened if key not in given_keys]
        if files:
            parts.append(f"opened {opened_given:,} of them, {plural(lines_given, 'line')}")
        other_lines = 0
        for key in others:
            size = count_lines(self.names[key])
            other_lines += self.lines_of(key, size) if size else 0
        if others:
            names = [shown_path(self.names[key], self.cwd) for key in others]
            parts.append(("also " if files else "") + f"opened {plural(len(others), 'file')} not given, "
                         f"{plural(other_lines, 'line')}: {listed(names, 6)}")
        elif not files:
            parts.append("opened no file")
        text = "; ".join(parts) + "."
        if not_opened:
            text += f" Not opened: {listed(not_opened)}."
        if self.searches:
            text += f" Searched {plural(self.searches, 'time')}."
        if self.unclear:
            text += (f" {plural(len(self.unclear), 'shell command')} ran that abc cannot read for files (such as "
                     f"`{self.unclear[0][:80]}`), so it may have read more.")
        if self.changed:
            text += f" Changed: {listed(self.changed, 6)}."
        return text

    def data(self, given: Scope | None) -> dict[str, Any]:
        files = given.files if given is not None else []
        opened = {shown_path(self.names[key], self.cwd): [[low, high or None] for low, high in spans]
                  for key, spans in self.opened.items()}
        return {"given_files": len(files), "given_lines": sum(f.lines for f in files), "opened": opened,
                "not_opened": self.not_opened(given),
                "searches": self.searches, "unclear_commands": len(self.unclear), "changed": list(self.changed)}

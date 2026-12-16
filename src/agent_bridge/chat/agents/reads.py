"""What a job really opened, from its own events, beside what it was given. The agent's own word is not used.

`ReadRecord.note` takes each step of the job (`StreamEvent`):

- a read tool (Claude Code's `Read` and `NotebookRead`, agy's `read_file` and `view_file`): the file and the lines it
  asked for (`offset`/`limit`, `StartLine`/`EndLine`; Claude Code's `Read` with no limit reads `CLAUDE_READ_LINES`);
- a shell command (Codex reads files this way; Claude Code's Bash and agy's `run_command` too), each command of the
  line apart (split at `;`, `&&`, `||`, `&` and line ends outside quotes; a pipeline is one command): the files it
  reads, as the work record reads them (`record.command_files`: `cat`, `type`, `Get-Content`, `head`, `sed`, ...),
  with the lines where the command says (`sed -n 'A,Bp'`, `head -n N`, `-TotalCount N`), else the whole file, from
  where a `cd` before it moved. A command whose lines abc cannot place for certain (a stage such as `tail`, `awk`,
  `grep` or `wc`, another sed script, two cuts, one cut over several files) is not counted, and makes the count
  uncertain;
- a search (`Grep`, `Glob`, `rg`, `grep`, `Select-String`, ...): counted as a search, not as a file opened;
- any other command: counted as one abc cannot read for files, which makes the count uncertain;
- a file edit the route reports as made (`file_edit`), not the call asking for it, which may be refused: kept, so a
  read-only job that changed a file says so.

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
EDIT_TOOLS = frozenset({"write", "edit", "multiedit", "notebookedit", "write_file", "edit_file", "write_to_file",
                        "replace_file_content", "multi_replace_file_content", "sed_file", "notebook_edit"})
DONE = (None, "ok", "completed", "success", "applied")  # an edit's result that says it was made
# Commands that read no file's content: they do not make the count uncertain.
QUIET_COMMANDS = frozenset({"ls", "dir", "pwd", "cd", "echo", "get-childitem", "gci", "get-location", "which", "where",
                            "where.exe", "set-location", "test-path", "wc", "find", "select-object"})
MOVES = frozenset({"cd", "set-location", "sl", "pushd", "chdir"})  # a later command's files are from where it moved
PATH_KEYS = ("file_path", "notebook_path", "path", "absolutepath", "targetfile", "file", "filepath")
START_KEYS = ("offset", "startline", "start_line", "start")
END_KEYS = ("endline", "end_line", "end")
LIMIT_KEYS = ("limit", "lines", "count")
_SED = re.compile(r"\bsed\s+(?:-\w+\s+)*-n\s+(['\"]?)(\d+),(\d+)p\1(?:\s|$)")  # the whole script: `A,Bp`
_HEAD = re.compile(r"\bhead\s+(?:-n\s*|-)(\d+)\b")
_FIRST = re.compile(r"-(?:TotalCount|First|Head)\s+(\d+)\b", re.I)
_LAST = re.compile(r"-(?:Tail|Last|Skip)\b", re.I)  # PowerShell's cuts that abc does not place
# Readers that show a file's lines as they are, and those whose cut abc places when it is written this way. A command
# with any other stage (`tail`, `awk`, `grep`, `wc`, ...) shows a part abc cannot place.
WHOLE_READERS = frozenset({"cat", "type", "gc", "get-content", "nl", "bat", "batcat", "less", "more"})
CUTS = {"head": _HEAD, "sed": _SED, "select-object": _FIRST}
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


def count_sizes(paths: Mapping[str, str]) -> dict[str, int | None]:
    """The lines of each file (key -> path), reading them: run it in a thread."""
    return {key: count_lines(path) for key, path in paths.items()}


def _commands(line: str) -> list[list[list[str]]] | None:
    """A command line's commands, each as the words of its pipe's stages: split where the shell splits them (`;`, `&&`,
    `||`, `&`, a line end), not inside quotes. None when its quotes do not close."""
    import shlex

    from agent_bridge.chat import big_results as big

    try:
        lexer = shlex.shlex(line, posix=False, punctuation_chars=big.PUNCTUATION)
        lexer.whitespace, lexer.commenters, lexer.whitespace_split = " \t\r", "", True
        tokens = [*lexer, ";"]
    except ValueError:
        return None
    commands: list[list[list[str]]] = []
    stages: list[list[str]] = []
    words: list[str] = []
    for token in tokens:
        if token in ("|", "||") or (token and set(token) <= set(";&\n")):
            stages += [words] if words else []
            words = []
            if token != "|":
                commands += [stages] if stages else []
                stages = []
        else:
            words.append(token)
    return commands


def _bare(words: list[str]) -> tuple[str, list[str]]:
    """A command's name, past `sudo`, `env`, `X=1` and the like, and its words from there."""
    from agent_bridge.chat import big_results as big

    while words and (words[0].lower() in big.PREFIXES or big._ASSIGN.match(words[0])):
        words = words[1:]
    return (big._verb(words[0]) if words else ""), words


@dataclass
class ReadRecord:
    cwd: str
    opened: dict[str, list[tuple[int, int]]] = field(default_factory=dict)  # normcased path -> ranges (end 0: whole)
    names: dict[str, str] = field(default_factory=dict)  # normcased path -> the path
    searches: int = 0
    unclear: list[str] = field(default_factory=list)  # commands abc could not read for files
    changed: list[str] = field(default_factory=list)
    sizes: dict[str, int | None] = field(default_factory=dict)  # normcased path -> its lines, counted once
    _edits: dict[str, str] = field(default_factory=dict)  # item id -> the file an edit call asks to change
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
            elif tool in EDIT_TOOLS and event.item_id and (path := self._path_of(event, given)):
                self._edits[event.item_id] = path  # counted once its result says it was made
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
            if (path := self._edits.pop(event.item_id or "", None)) and event.status in DONE:
                self._changed(path)  # agy's edit that came back with no diff
        elif kind == "file_edit" and event.path and event.status in DONE:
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

        inner = unwrap_shell_command(line)
        commands = _commands(inner)
        unclear, base = commands is None, ""  # base: where a `cd` before it in the line moved to
        for stages in commands or ():
            bare = [_bare(words) for words in stages]
            if len(bare) == 1 and bare[0][0] in MOVES:
                if len(bare[0][1]) == 2:
                    base = os.path.join(base, big._unquote(bare[0][1][1]))
                else:
                    unclear = True  # moved where abc cannot follow
                continue
            text = " | ".join(" ".join(words) for words in stages)
            files, searched = command_files(text)
            if searched:
                self.searches += 1
            if any(verb not in QUIET_COMMANDS and verb not in big.READERS and verb not in big.SEARCHERS
                   for verb, _ in bare if verb):
                unclear = True
            cuts = [(int(m[2]), int(m[3])) for m in _SED.finditer(text)]
            cuts += [(1, int(m[1])) for m in (*_HEAD.finditer(text), *_FIRST.finditer(text))]
            placed = (len(cuts) <= 1 and (not cuts or len(files) == 1) and not _LAST.search(text)
                      and all(verb in WHOLE_READERS or (verb in CUTS and CUTS[verb].search(" ".join(words)))
                              for verb, words in bare))
            if files and not placed:
                unclear = True  # what it read is not counted: the count says it may have read more
                continue
            low, high = cuts[0] if cuts else (1, WHOLE)
            for path in files:
                self._opened(os.path.join(base, path), low, high, item_id)
        if unclear:
            self.unclear.append(inner.strip()[:200])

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
        key, full = self._key(path)
        self.sizes.pop(key, None)  # its lines are counted again
        shown = shown_path(full, self.cwd)
        if shown not in self.changed:
            self.changed.append(shown)

    # --- the result ---

    def unsized(self, given: Scope | None) -> dict[str, str]:
        """The files opened and not given whose lines are not counted yet (key -> path), for `count_sizes` off the
        event loop; the summary counts any left on the loop."""
        given_keys = {os.path.normcase(one.path) for one in (given.files if given is not None else [])}
        return {key: self.names[key] for key in self.opened if key not in given_keys and key not in self.sizes}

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
            if key not in self.sizes:
                self.sizes[key] = count_lines(self.names[key])
            size = self.sizes[key]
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

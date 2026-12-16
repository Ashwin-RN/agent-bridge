"""What a job really opened, from its own events, beside what it was given. The agent's own word is not used.

The rule: a step counts as opening a file only when the file, and where it applies the lines, can be read from it
for certain. A step that may have read files abc cannot place never makes a file "not opened": the files it names
are kept as ones it may have read, and a step that may have read any file (a program, a loop, a wildcard, a
variable, a search with no path) leaves no file "not opened" at all. Then the count says "for certain" and the reply
names the command: "may have read more".

`ReadRecord.note` takes each step of the job (`StreamEvent`):

- a read tool (Claude Code's `Read` and `NotebookRead`, agy's `read_file` and `view_file`): the file and the lines it
  asked for (`offset`/`limit`, `StartLine`/`EndLine`; Claude Code's `Read` with no limit reads `CLAUDE_READ_LINES`);
- a shell command (Codex reads files this way; Claude Code's Bash and agy's `run_command` too), out of Codex's shell
  wrapper, each command of the line apart (split at `;`, `&&`, `||`, `&` and line ends outside quotes). Read for
  certain: `cat`, `type`, `nl -ba`, `less`, `more`, `bat` and `Get-Content` (`gc`; PowerShell's comma lists,
  `-Path`, `-LiteralPath`, `-TotalCount`/`-Head`/`-First`) on files named in plain words, each whole or to its cut;
  `head` (`-n N`, `-N`, 10 lines by default) on each file it names; `sed -n 'A,Bp'` (or `Ap`, or several joined by
  `;`) on one file; and a reader of one whole file piped to one cut (`head`, `sed -n`, `Select-Object -First/-Skip`).
  Any other form (`tail`, `-Tail`, `Select-Object -Last`, a filter such as `grep` or `wc` after a reader, an option
  abc does not know, output sent to a file, a command after `||`, which may not have run) may have read the files
  it names; a command abc does not know, a word that is not a plain path (`*`, `$x`, `(...)`), a reader fed by a
  pipe (`Get-ChildItem | Get-Content`), a `cd` abc cannot follow, or a relative path after a `cd` in an earlier call
  (Claude Code's shell keeps it) may have read any file;
- a search (`Grep`, `rg`, `grep`, `findstr`, `Select-String`, ...): counted as a search, not as a file opened; it
  showed lines of the files it names, or of any file when it names none, so they are not "not opened" either;
  listing tools (`Glob`, `list_dir`, ...) are counted as searches and touch no file;
- a file edit the route reports as made (`file_edit`), not the call asking for it, which may be refused: kept, so a
  read-only job that changed a file says so.

A call whose result says it failed opened nothing it was counted for; when it was one of several commands or files,
those files may have been read all the same. A file counted as opened that is not where abc placed it shows a folder
abc did not see, so then no file is said to be not opened either. The lines opened are kept as a union of ranges per
file, so reading a part twice counts once. Opened is not the same as understood: the record says what was asked for,
not what the agent made of it.
"""

from __future__ import annotations

import os
import re
import shlex
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from agent_bridge.chat.agents.scope import Scope, count_lines, listed, plural, shown_path
from agent_bridge.stream_events import StreamEvent

CLAUDE_READ_LINES = 2000  # what Claude Code's Read gives with no limit
READ_TOOLS = frozenset({"read", "notebookread", "read_file", "view_file", "readfile", "viewfile"})
CONTENT_SEARCH_TOOLS = frozenset({"grep", "search", "grep_search", "codebase_search"})  # they show lines of files
SEARCH_TOOLS = CONTENT_SEARCH_TOOLS | {"glob", "find_by_name", "list_dir", "ls"}
COMMAND_TOOLS = frozenset({"bash", "powershell", "shell", "run_command", "exec_command", "local_shell"})
EDIT_TOOLS = frozenset({"write", "edit", "multiedit", "notebookedit", "write_file", "edit_file", "write_to_file",
                        "replace_file_content", "multi_replace_file_content", "sed_file", "notebook_edit"})
DONE = (None, "ok", "completed", "success", "applied")  # an edit's result that says it was made
# Commands that show no file's content.
QUIET_COMMANDS = frozenset({"ls", "dir", "pwd", "echo", "get-childitem", "gci", "get-location", "gl", "which",
                            "where", "test-path", "wc", "find", "select-object", "select", "sort-object", "sort",
                            "measure-object", "measure", "format-table", "ft", "format-list", "fl", "out-string",
                            "start-sleep", "sleep", "write-output", "write-host", "get-item", "gi", "get-command",
                            "gcm", "resolve-path", "rvpa", "get-date", "exit", "true", "mkdir", "new-item", "tree",
                            "uniq"})
INNER = set("$(`")  # a word with a command or a variable in it
FIND_RUNS = frozenset({"-exec", "-execdir", "-ok", "-okdir"})  # `find` that runs a command on what it finds
GIT_QUIET = frozenset({"status", "branch", "rev-parse", "ls-files", "remote", "config", "log", "show-ref", "tag"})
GIT_SHOWS = re.compile(r"^(-p|-u|--patch|-L.*|--follow)$")  # `git log` that shows the files' lines
PATH_KEYS = ("file_path", "notebook_path", "path", "absolutepath", "targetfile", "file", "filepath")
START_KEYS = ("offset", "startline", "start_line", "start")
END_KEYS = ("endline", "end_line", "end")
LIMIT_KEYS = ("limit", "lines", "count")
MOVES = frozenset({"cd", "set-location", "sl", "pushd", "chdir"})  # a later command's files are from where it moved
GET_CONTENT = frozenset({"gc", "get-content"})
# Readers whose words abc reads for certain, and those that name their files but show lines abc does not place.
READERS = GET_CONTENT | {"cat", "type", "head", "sed", "nl", "bat", "batcat", "less", "more"}
OTHER_READERS = frozenset({"tail", "awk", "od", "xxd", "hexdump", "strings", "format-hex", "fhx", "get-filehash"})
CUTS = frozenset({"head", "sed", "select-object", "select"})  # a stage after one whole file that keeps some lines
CAT_FLAGS = re.compile(r"^-[AbeEnstTuv]+$|^--(number|number-nonblank|show-all|show-ends|show-tabs|squeeze-blank)$")
PLAIN_FLAGS = {"nl": {"-ba"}, "bat": {"-p", "-pp", "--plain", "-n", "--number", "-P", "--paging=never"},
               "batcat": {"-p", "-pp", "--plain", "-n", "--number", "-P", "--paging=never"}}
# Get-Content's and Select-Object's parameters, by what they do here; a shortened name counts when only one starts so.
GC_PARAMETERS = {"path": "path", "literalpath": "path", "pspath": "path", "totalcount": "first", "tail": "unsure",
                 "raw": "flag", "force": "flag", "encoding": "value", "readcount": "value", "erroraction": "value",
                 "errorvariable": "value", "warningaction": "value", "wait": "flag", "delimiter": "unsure",
                 "stream": "unsure", "filter": "unsure", "include": "unsure", "exclude": "unsure",
                 "credential": "unsure", "asbytestream": "unsure", "outvariable": "value", "outbuffer": "value"}
GC_ALIASES = {"lp": "path", "head": "first", "first": "first", "last": "unsure", "ea": "value",
              "ev": "value", "wa": "value", "ov": "value", "ob": "value"}
SELECT_PARAMETERS = {"first": "first", "skip": "skip", "last": "unsure", "skiplast": "unsure", "index": "unsure",
                     "skipindex": "unsure", "unique": "unsure", "property": "unsure", "expandproperty": "unsure",
                     "excludeproperty": "unsure", "wait": "unsure", "casesensitive": "unsure"}
POWERSHELLS = frozenset({"powershell", "pwsh"})
_SED_PART = re.compile(r"^\s*(\d+)(?:,(\d+))?p\s*$")
_HEAD_N = re.compile(r"^-n?(\d+)$|^--lines=(\d+)$")
_NOT_PLAIN = set("$`*?[](){}<>|;&@%,'\"")  # a bare word with any of these is not one plain path
_NOT_PLAIN_QUOTED = {"'": set("*?[]"), '"': set("$`*?[]")}  # wildcards still work in quotes, and `"$x"` expands
_DRIVE_SLASH = re.compile(r"^[\\/](?=[A-Za-z]:(?:[\\/]|$))")
WHOLE = 0  # the end of a range that runs to the end of the file
SHOWN_COMMAND = 80  # characters of a command that may have read more, as the summary shows it
Spans = list[tuple[int, int]]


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


def _commands(line: str) -> list[tuple[bool, list[list[str]]]] | None:
    """A command line's commands, each as the words of its pipe's stages: split where the shell splits them (`;`, `&&`,
    `||`, `&`, a line end), not inside quotes, and whether it comes after `||`, so that it may not have run. None
    when its quotes do not close."""
    from agent_bridge.chat import big_results as big

    try:
        lexer = shlex.shlex(line, posix=False, punctuation_chars=big.PUNCTUATION)
        lexer.whitespace, lexer.commenters, lexer.whitespace_split = " \t\r", "", True
        tokens = [*lexer, ";"]
    except ValueError:
        return None
    commands: list[tuple[bool, list[list[str]]]] = []
    stages: list[list[str]] = []
    words: list[str] = []
    after_or = False
    for token in tokens:
        if token in ("|", "||") or (token and set(token) <= set(";&\n")):
            stages += [words] if words else []
            words = []
            if token != "|":
                commands += [(after_or, stages)] if stages else []
                stages = []
                after_or = token == "||"
        else:
            words.append(token)
    return commands


def _bare(words: list[str]) -> tuple[str, list[str]]:
    """A command's name, past `sudo`, `env`, `X=1` and the like, and its words from there."""
    from agent_bridge.chat import big_results as big

    while words and (words[0].lower() in big.PREFIXES or big._ASSIGN.match(words[0])):
        words = words[1:]
    return (big._verb(words[0]) if words else ""), words


def _redirects(words: list[str]) -> tuple[list[str], bool, bool]:
    """A stage's words without its redirections, whether its output goes elsewhere than the agent (`> x`; errors
    sent away, `2>$null`, do not count), and whether it reads a file given as its input (`< x`)."""
    kept: list[str] = []
    away = fed = False
    i = 0
    while i < len(words):
        word = words[i]
        if word in (">", ">>", ">&", ">|") and i + 1 < len(words):
            stream = kept.pop() if kept and kept[-1] in ("1", "2", "*") else "1"
            away = away or stream != "2"
            i += 2
            continue
        if word == "<":
            fed = True
        kept.append(word)
        i += 1
    return kept, away, fed


def _plain(word: str) -> str | None:
    """The path a word names when it is one plain path for certain: no variable, wildcard, list or expression."""
    quote = word[0] if len(word) >= 2 and word[0] == word[-1] and word[0] in "'\"" else ""
    inner = word[1:-1] if quote else word
    if not inner or set(inner) & (_NOT_PLAIN_QUOTED[quote] if quote else _NOT_PLAIN) or inner.startswith("-"):
        return None
    return inner


def _join_commas(words: list[str]) -> list[str]:
    """PowerShell's list written with spaces (`a.py, b.py`, `'a.py' ,'b.py'`) as one word."""
    joined: list[str] = []
    for word in words:
        if joined and (joined[-1].endswith(",") or word.startswith(",")):
            joined[-1] += word
        else:
            joined.append(word)
    return joined


def _split_commas(word: str) -> list[str]:
    parts, part, quote = [], "", ""
    for char in word:
        if quote:
            quote = "" if char == quote else quote
        elif char in "'\"":
            quote = char
        elif char == ",":
            parts.append(part)
            part = ""
            continue
        part += char
    return [*parts, part]


def _paths(word: str, lists: bool) -> list[str] | None:
    """The paths a word names for certain, a PowerShell comma list too when `lists`; None when it is not plain."""
    parts = _split_commas(word) if lists else [word]
    plain = [_plain(part.strip()) for part in parts]
    return None if any(path is None for path in plain) else [path for path in plain if path is not None]


def _loose(words: list[str]) -> list[str] | None:
    """The files a reader's words may name, for one whose words abc does not read for certain: each word that is not an
    option, a comma list split. None when one of them is not plain, as then it may name any file."""
    found: list[str] = []
    for word in _join_commas(words):
        if word.startswith("-") or (word.startswith("/") and len(word) <= 3):  # an option, findstr's `/s` too
            continue
        paths = _paths(word, True)
        if paths is None:
            return None
        found += paths
    return found


def _parameter(word: str, known: dict[str, str], aliases: dict[str, str]) -> tuple[str, str]:
    """A PowerShell parameter's kind (from `known`, by its name, an alias or the only name it starts) and a value
    written with it (`-Path:x`). An unknown or unclear name is "unsure"."""
    name, _, value = word[1:].partition(":")
    name = name.lower()
    if name in aliases:
        return aliases[name], value
    names = [name] if name in known else [full for full in known if name and full.startswith(name)]
    return (known[names[0]] if len(names) == 1 else "unsure"), value


def _get_content(words: list[str]) -> tuple[list[str], Spans | None] | None:
    """Get-Content's files and lines. Its lines are None when abc cannot place them (`-Tail`, an unknown parameter);
    the whole is None when its files are not plain paths or it names none."""
    words = _join_commas(words)
    files: list[str] = []
    first: int | None = None
    positional = 0
    unsure = False
    i = 0
    while i < len(words):
        word = words[i]
        if word.startswith("-") and len(word) > 1:
            kind, value = _parameter(word, GC_PARAMETERS, GC_ALIASES)
            if kind != "flag" and not value and i + 1 < len(words) and (kind != "unsure" or words[i + 1][:1] != "-"):
                i += 1
                value = words[i]
            if kind == "path":
                paths = _paths(value, True)
                if paths is None:
                    return None
                files += paths
            elif kind == "first":
                first = _int(value)
                unsure = unsure or not first or first < 0
            elif kind == "unsure":
                unsure = True
        else:
            positional += 1
            paths = _paths(word, True)
            if paths is None:
                return None
            files += paths
        i += 1
    if not files:
        return None
    if unsure or positional > 1:  # a second plain word is no path of Get-Content's: the command fails or does more
        return files, None
    return files, [(1, first or WHOLE)]


def _head(words: list[str]) -> tuple[list[str], Spans | None] | None:
    """head's files and lines (the first N of each, 10 by default); its files are [] when it reads its input."""
    count: int | None = 10
    files: list[str] = []
    unsure = False
    i = 0
    while i < len(words):
        word = words[i]
        if word in ("-n", "--lines"):
            i += 1
            count = _int(words[i]) if i < len(words) else None
        elif match := _HEAD_N.match(word):
            count = int(match[1] or match[2])
        elif word in ("-q", "--quiet", "--silent", "-v", "--verbose"):
            pass
        elif word.startswith("-") and word != "-":
            unsure = True
        else:
            path = _plain(word)
            if path is None:
                return None
            files.append(path)
        i += 1
    return files, None if unsure or not count else [(1, count)]


def _sed(words: list[str]) -> tuple[list[str], Spans | None] | None:
    """`sed -n 'A,Bp'` (or `Ap`, several joined by `;`): its files and lines. One that edits, or any other script or
    option, places no lines."""
    quiet = unsure = False
    script: str | None = None
    files: list[str] = []
    for word in words:
        if word in ("-n", "--quiet", "--silent"):
            quiet = True
        elif word.startswith("-"):
            unsure = True  # `-i` edits, `-e`, `-s`, `-E`, ...
        elif script is None:
            script = word[1:-1] if len(word) >= 2 and word[0] == word[-1] and word[0] in "'\"" else word
        else:
            path = _plain(word)
            if path is None:
                return None
            files.append(path)
    spans: Spans = []
    for part in (script or "").split(";"):
        match = _SED_PART.match(part)
        low, high = (int(match[1]), int(match[2] or match[1])) if match else (0, 0)
        if not match or low < 1 or high < low:
            unsure = True
            break
        spans.append((low, high))
    # several files are one run of lines to sed: its numbers go on from one file into the next
    return files, None if unsure or not quiet or len(files) > 1 else spans


def _select(words: list[str]) -> Spans | None:
    """`Select-Object -First N`, `-Skip S` or both after one whole file: its lines; None for any other use."""
    first: int | None = None
    skip = 0
    i = 0
    while i < len(words):
        word = words[i]
        if not word.startswith("-"):
            return None
        kind, value = _parameter(word, SELECT_PARAMETERS, {})
        if kind not in ("first", "skip"):
            return None
        if not value:
            i += 1
            value = words[i] if i < len(words) else ""
        number = _int(value)
        if number is None:
            return None
        if kind == "first":
            first = number
        else:
            skip = number
        i += 1
    if first is None and not skip or first == 0:
        return None
    return [(skip + 1, skip + first if first else WHOLE)]


def _reader(verb: str, words: list[str], powershell: bool) -> tuple[list[str], Spans | None] | None:
    """What a reader at the head of a pipe opened: its files, and its lines (None when abc cannot place them). None
    when it may have read any file: a word that is not a plain path, or no file named (it reads its input)."""
    from agent_bridge.chat import big_results as big

    if verb in GET_CONTENT or (powershell and verb in ("cat", "type")):  # PowerShell's `cat` and `type` are it
        found = _get_content(words)
    elif verb == "head":
        found = _head(words)
    elif verb == "sed":
        found = _sed(words)
    elif verb in READERS:  # cat, type, nl, bat, less, more
        allowed = PLAIN_FLAGS.get(verb, set())
        options = [word for word in words if word.startswith("-") and word != "-"]
        operands = [word for word in words if not (word.startswith("-") and word != "-")]
        paths = [_plain(word) for word in operands]
        exact = all(word in allowed or (verb == "cat" and CAT_FLAGS.match(word)) for word in options)
        if any(path is None for path in paths):
            loose = _loose(operands)  # a comma list in a shell abc does not know: it may name these files
            found = (loose, None) if loose else None
        else:
            found = ([path for path in paths if path], [(1, WHOLE)] if exact else None)
    else:  # tail, awk, od, Format-Hex, ...: the files they name, lines not placed
        named = _loose(big._reader_files(verb, words) if verb in big.READERS else words)
        found = (named, None) if named else None
    return found if found is not None and found[0] else None


def _cut(verb: str, words: list[str]) -> Spans | None:
    """The lines a stage after one whole file keeps, when abc can place them."""
    if verb == "head":
        found = _head(words)
    elif verb == "sed":
        found = _sed(words)
    else:
        return _select(words)
    return found[1] if found is not None and not found[0] else None


def _quiet(verb: str, words: list[str]) -> bool:
    """A command that shows no file's content: listing, moving about, waiting, `git status`, `$x = 'plain'`. One with
    a command inside (`echo "$(cat a)"`, `Write-Output (Get-Content a)`) or a variable may show any file."""
    rest = words[1:]
    if verb == "=":  # PowerShell's `$x = ...`, its name taken off as `X=1` is: a bare word there is a command
        return all(word.isdigit() or (word[:1] in "'\"" and _plain(word) is not None) for word in rest)
    if verb == "git":
        while rest and rest[0] in ("-c", "-C"):  # `git -c x=y`, `git -C folder`
            rest = rest[2:]
        if not rest or rest[0].lower() not in GIT_QUIET or any(GIT_SHOWS.match(word) for word in rest):
            return False
    elif verb not in QUIET_COMMANDS:
        return False
    if any(set(word) & INNER for word in rest):
        return False
    if verb in ("sort", "sort-object", "uniq"):  # `sort a.py` shows the file; after a pipe it shows what came
        return all(word.startswith("-") for word in rest)
    if verb == "find":  # Unix's lists names, unless it runs a command on them; Windows' (`find "x" a.py`) searches
        return not FIND_RUNS & {word.lower() for word in rest} and not any(word.startswith('"') for word in rest)
    return True


def _shown(command: str) -> str:
    command = " ".join(command.split())
    return command if len(command) <= SHOWN_COMMAND else command[:SHOWN_COMMAND - 1] + "…"


@dataclass
class ReadRecord:
    cwd: str
    opened: dict[str, list[tuple[int, int]]] = field(default_factory=dict)  # normcased path -> ranges (end 0: whole)
    names: dict[str, str] = field(default_factory=dict)  # normcased path -> the path
    searches: int = 0
    unclear: list[str] = field(default_factory=list)  # commands that may have read more than abc counts
    maybe: set[str] = field(default_factory=set)  # normcased paths (files or folders) that may have been read
    anything: bool = False  # a step may have read any file: no file is said not to be opened
    changed: list[str] = field(default_factory=list)
    sizes: dict[str, int | None] = field(default_factory=dict)  # normcased path -> its lines, counted once
    _edits: dict[str, str] = field(default_factory=dict)  # item id -> the file an edit call asks to change
    _seen: set[str] = field(default_factory=set)  # command item ids already taken
    _by_item: dict[str, list[tuple[str, tuple[int, int]]]] = field(default_factory=dict)  # what each call opened
    _several: set[str] = field(default_factory=set)  # item ids of command lines of several commands
    _moved: bool = False  # a command moved with `cd`
    _moved_before: bool = False  # one did so in an earlier call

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
                if tool in CONTENT_SEARCH_TOOLS:
                    path = self._path_of(event, given) or given.get("searchpath") or given.get("directory")
                    self._touched([path] if isinstance(path, str) and path.strip() else None, "")
            elif tool in COMMAND_TOOLS:
                line = given.get("command") or given.get("commandline") or given.get("cmd")
                if isinstance(line, str):
                    self._command(event.item_id, line, tool == "powershell")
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
                self._command(event.item_id, line, (event.tool or "").lower() == "powershell")
            if kind == "command_result":
                self._result(event)
        elif kind == "tool_result":
            self._result(event)
            if (path := self._edits.pop(event.item_id or "", None)) and event.status in DONE:
                self._changed(path)  # agy's edit that came back with no diff
        elif kind == "file_edit" and event.path and event.status in DONE:
            self._changed(event.path)

    def _result(self, event: StreamEvent) -> None:
        """A call whose result says it failed opened nothing: what it was counted for is taken back. When the call
        was several commands or files, one may have failed and the others read: those files may have been read."""
        failed = (event.exit_code is not None and event.exit_code != 0) or event.status in (
            "error", "failed", "declined", "rejected", "denied")
        if not failed or not event.item_id:
            return
        taken = self._by_item.pop(event.item_id, [])
        several = event.item_id in self._several or len({key for key, _ in taken}) > 1
        for key, span in taken:
            spans = self.opened.get(key, [])
            if span in spans:
                spans.remove(span)
            if not spans:
                self.opened.pop(key, None)
            if several:
                self.maybe.add(key)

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

    def _command(self, item_id: str | None, line: str, powershell: bool = False) -> None:
        if item_id:
            if item_id in self._seen:
                return
            self._seen.add(item_id)
        from agent_bridge.chat import big_results as big
        from agent_bridge.stream_events import unwrap_shell_command

        inner = unwrap_shell_command(line)
        if inner != line:  # Codex's wrapper says which shell ran it
            try:
                powershell = big._verb(shlex.split(line)[0]) in POWERSHELLS
            except (ValueError, IndexError):
                pass
        commands = _commands(inner)
        if commands is None:
            self._touched(None, inner)
            return
        if item_id and len(commands) > 1:
            self._several.add(item_id)
        base = ""  # where a `cd` before it in the line moved to
        for after_or, stages in commands:
            bare = [_bare(words) for words in stages]
            if len(bare) == 1 and bare[0][0] in MOVES:
                if len(bare[0][1]) == 2 and (to := _plain(bare[0][1][1])) is not None:
                    base = os.path.join(base, to)
                    self._moved = True
                else:
                    self._touched(None, inner)  # moved where abc cannot follow: any later path may be anywhere
                    return
                continue
            # After `||` it may not have run; after a `cd` in an earlier call (Claude Code's shell keeps it) a
            # path not written whole may be in another folder.
            self._pipeline(bare, base, inner, item_id, powershell, after_or=after_or)
        self._moved_before = self._moved

    def _pipeline(self, bare: list[tuple[str, list[str]]], base: str, line: str, item_id: str | None,
                  powershell: bool, after_or: bool = False) -> None:
        """One command, as the stages of its pipe: counted when it can be read for certain, else what it may have
        read is kept."""
        from agent_bridge.chat import big_results as big

        stages: list[tuple[str, list[str]]] = []
        away = False
        for verb, words in bare:
            words, sent, fed = _redirects(words)
            if fed:
                return self._touched(None, line)  # `< x`: a file given as its input
            away = away or sent
            stages.append((verb, words[1:]))
        verb, words = stages[0]
        searched = [(v, w) for v, w in stages if v in big.SEARCHERS]
        self.searches += len(searched)
        if any(not (_quiet(v, [v, *w]) or v in READERS or v in OTHER_READERS or v in big.SEARCHERS)
               for v, w in stages):
            return self._touched(None, line)  # a program, a loop, an expression: it may have read any file
        if _quiet(verb, [verb, *words]):
            if len(stages) > 1 and not all(_quiet(v, [v, *w]) for v, w in stages[1:]):
                self._touched(None, line)  # `Get-ChildItem | Get-Content`: the files come down the pipe
            return None
        if verb in big.SEARCHERS:
            if verb == "rg" and "--files" in words:  # it lists the files' names
                return None
            named = _loose(big._searcher_files(verb, words))
            return self._touched([os.path.join(base, path) for path in named] if named else None, "")
        found = _reader(verb, words, powershell)
        if found is None:
            return self._touched(None, line)
        files, spans = found
        if len(stages) == 2 and len(files) == 1 and spans == [(1, WHOLE)] and stages[1][0] in CUTS:
            spans = _cut(*stages[1])
        elif len(stages) > 1:
            spans = None  # `cat a | grep x`, `cat a b | head`: a part abc cannot place
        paths = [os.path.join(base, path) for path in files]
        if self._moved_before and not all(os.path.isabs(os.path.expanduser(path)) for path in paths):
            return self._touched(None, line)  # its folder is where an earlier call moved, which abc does not keep
        if spans is None or away or after_or:
            return self._touched(paths, line)
        for path in paths:
            for low, high in spans:
                self._opened(path, low, high, item_id)
        return None

    def _touched(self, paths: list[str] | None, line: str) -> None:
        """A step that may have read these files (None: any file). `line` is the command, said in the summary; a
        search's is not, as it is counted as a search."""
        if paths is None:
            self.anything = True
        else:
            self.maybe.update(self._key(path)[0] for path in paths)
        if line.strip():
            self.unclear.append(line.strip()[:200])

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

    def _lost(self, given_keys: set[str]) -> list[str]:
        """The files counted as opened, not given, that are not there: abc placed a read in the wrong folder (a `cd`
        it did not see), so it cannot say that any file was not opened."""
        return [key for key in self.opened if key not in given_keys and not os.path.exists(self.names[key])]

    def _may_have(self, one: Any, lost: Any = False) -> bool:
        """Whether a step abc could not read for certain may have read this file given."""
        key = os.path.normcase(os.path.normpath(one.path))
        return bool(lost) or self.anything or any(key == path or key.startswith(path.rstrip(os.sep) + os.sep)
                                            for path in self.maybe)

    def not_opened(self, given: Scope | None) -> list[str]:
        """The files (or parts) given of which no line was opened, and that no step may have read."""
        files = given.files if given is not None else []
        lost = self._lost({os.path.normcase(one.path) for one in files})
        return [one.named for one in files if not self._seen_of(one) and not self._may_have(one, lost)]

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
        lost = self._lost(given_keys)
        others = [key for key in self.opened if key not in given_keys and os.path.exists(self.names[key])]
        if files and any(self._may_have(one, lost) for one in files):  # a lower bound, not a count of what it missed
            parts.append(f"opened {opened_given:,} of them for certain, {plural(lines_given, 'line')}"
                         if opened_given else "opened none of them for certain")
        elif files:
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
            more = f" and {plural(len(self.unclear) - 1, 'other command')}" if len(self.unclear) > 1 else ""
            text += f" May have read more: `{_shown(self.unclear[0])}`{more}."
        if lost:
            names = [shown_path(self.names[key], self.cwd) for key in lost]
            text += f" Read {listed(names, 6)}, not found where abc looked, so it may have read more."
        if self.changed:
            text += f" Changed: {listed(self.changed, 6)}."
        return text

    def data(self, given: Scope | None) -> dict[str, Any]:
        files = given.files if given is not None else []
        opened = {shown_path(self.names[key], self.cwd): [[low, high or None] for low, high in spans]
                  for key, spans in self.opened.items()}
        return {"given_files": len(files), "given_lines": sum(f.lines for f in files), "opened": opened,
                "not_opened": self.not_opened(given),
                "may_have_read": [one.named for one in files if not self._seen_of(one) and self._may_have(
                    one, self._lost({os.path.normcase(f.path) for f in files}))],
                "searches": self.searches, "unclear_commands": len(self.unclear), "changed": list(self.changed)}


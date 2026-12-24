"""Big command results outside the conversation: on the Codex route the hook program, and what abc gives Codex to
run it; on the Claude Code route the answer abc gives its own hook (`claude_answer`, below).

Each call to the model sends the whole conversation again, so a big command result is paid for on every later call.
abc gives the Codex sessions it starts a `PostToolUse` hook (`hook_override`, passed as `-c` at launch when the
switch is on; see `docs/abc.md`). Codex runs it after each shell command, as `<abc's python> -I -m
agent_bridge.chat.big_results`, with one JSON object on stdin (`tool_name`, `tool_input.command`, `tool_response`,
`session_id`, `tool_use_id`, ...). A result of more than `LIMIT` characters is saved whole under abc's state folder
(`results/<session id>/<tool use id>.txt`, UTF-8), and the model is given a short version in its place: the first and
the last part of the text, cut at line ends, about `KEEP` characters in all, with one line between them saying what
was left out and where the whole text is. Codex puts that in place of the result when the hook prints
`{"decision": "block", "reason": <the short version>}`; code mode shows such a result as a failed script, so the
short version starts by saying the command ran.

What is left whole (the hook prints nothing): a result of `LIMIT` characters or fewer; a command that reads a file
(`reads_a_file`): a model cannot safely edit a file part of which it never saw; `abc agent read`, whose answer abc
has cut to size itself (`agents/replies.py`); a result that is not plain text (only
shell commands are matched, `MATCHER`: an MCP tool's result is an object, and replacing one was never checked); and
anything that goes wrong in the hook, which ends with exit 0 and prints nothing: it never loses a result or stops
work. Codex gives the hook no exit code, so a failed command is shortened like any other: its head and tail are
kept, and the whole text is in the file.

Every result the hook is given adds one line of counts to `results/counts.jsonl` (`count_line`): no content, no
command. The session's id is written only when it has the shape of one (`SESSION_ID`), else null, and the tool only
as one of `TOOLS`, else "other". A shortened result's line carries a number that stands for its saved file
(`result`, `result_key`: a hash of the file's name, so removing a file changes no other's number), and the line of a
command that reads or searches a saved result of its session (`reads_saved`: a reader of `READERS` or a searcher of
`SEARCHERS` given the file) carries theirs (`fetched`): whether the rest was read later, never what was read or how.
A command that only names the file (`echo`), and a searcher's pattern that holds its name, are not a read; a file
given as a command's input (`< file`) is. The time is UTC to the microsecond (`line_time`). The Codex hook's line
carries the number of the window abc started that Codex in (`launch`: `launch.launch_key` of `launch.RUN_ENV`), as
abc's own Claude Code hook's and the tool server's do. abc folds these lines into its tracing record (`trace.fold`);
the hook never opens the database. The files are kept: clean-up is a later phase.

Codex runs a hook only once the user has trusted it in Codex's own `/hooks` screen. abc never passes
`--dangerously-bypass-hook-trust` and never writes Codex's trust state: it asks `hooks/list` at the start of a
session, and when its hook is there and not trusted it says so in one line (`not_trusted_line`).

The hook imports nothing of abc's but `toolsvc/launch.py`, which needs only the standard library and holds the state
folder's rule (`state_dir_of`, the rule of `config.state_dir_from_env`), so a result costs little more than Python's
start. The session's folder is listed only for a command that names a `.txt` file, abc's tool server is looked for
only for a result to shorten, and with tracing off a small result is left at once.

The hook always keeps a result under Codex's own session id, so a thread reopened later, in any window, recalls
its earlier results. With abc's tool server on (`toolsvc/launch.py`), abc puts its launch folder in the Codex
process's environment (`launch.LAUNCH_ENV`; the hook's command, which the user trusted, is unchanged), and the note
names the `recall` call that brings back the exact lines left out (`RECALL_NOTE`) instead of the file only when
`recall_ready`: Codex reported the server connected and the server's current session is this one. A session folder
that is a link or a junction is refused, as the server's store refuses one: the result then goes whole.

Claude Code (`claude_answer`). abc registers a `PostToolUse` hook for `Bash` and for `PowerShell` in the session's
`initialize` and answers it itself (`claude.py`), with `{"hookSpecificOutput": {"hookEventName": "PostToolUse",
"updatedToolOutput": <the tool's result, its stdout replaced>}}`, which Claude Code gives the model in place of the
result (checked on Claude Code 2.1.346 for both shells). The same rules hold: a result of `LIMIT` characters or fewer
and a command that reads a file are left whole (the answer is `{}`, which changes nothing), and so is anything that is
not a plain finished text result (an image, a command interrupted or sent to the background, any other shape). A
failed command never reaches this hook: Claude Code sends it to `PostToolUseFailure`, which abc does not register, so
it comes through whole. stdout and stderr are kept as one text, stdout first and stderr after a `[stderr]` line, so
the kept end carries the end of stderr, where an error is said; the model is given that text shortened as stdout and
an empty stderr. The whole text is saved under the current results id (the session's own id, which `/clear` changes, and which a
sub-agent's shell shares with its parent), as the Codex hook saves one, with the same checks, named by Claude Code's
tool use id. The note names `recall` when the tool server is given and Claude Code reported it connected with
`recall` among its tools, else the file. Anything that goes wrong is the answer `{}`: the result goes whole. The counts line is the
Codex hook's, with Claude Code's own session id, so the tracing record takes both in the same way.
"""

from __future__ import annotations

import json
import math
import os
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

LIMIT = 4000  # a result of more characters than this is shortened
KEEP = 2000  # about this many characters of it are given to the model: half from its start, half from its end
MATCHER = "^Bash$"  # the tools whose results the hook is given: shell commands only
TOOLS = ("Bash", "PowerShell")  # the tool names a count line may carry; any other is written as "other"
CLAUDE_TOOLS = ("Bash", "PowerShell")  # the Claude Code tools whose results abc's own hook is given
STDERR_MARK = "[stderr]\n"  # where a Claude Code result's stderr starts in the text kept and shortened
SESSION_ID = re.compile(r"^[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}$")
TIMEOUT = 30  # seconds Codex gives the hook
MODULE = "agent_bridge.chat.big_results"
RESULTS = "results"  # under the state folder
COUNTS = "counts.jsonl"  # under `RESULTS`

HEAD = ("The command ran, and this is its output, shortened by abc to keep the conversation small. If this result "
        "is marked as failed, the shortening is why; whether the command itself succeeded is not shown here.\n")
LEFT_OUT = ("[abc left out {chars:,} characters ({lines:,} lines) here. The whole output is in {path}; it can be "
            "searched or read in part.]")
RECALL_NOTE = ("[abc left out {chars:,} characters ({lines:,} lines) here: lines {first:,}-{last:,} of {total:,}. "
               'recall(id="{id}", start={first}, end={last}) brings them back exactly; recall can also search them '
               "(find).]")
NO_SAFE_HOOK = ("Big command results are not being shortened: abc could not give Codex its hook safely, because the "
                "path of abc's Python ({path}) has a character that Codex's shell or the command to trust the hook "
                "would read. Installed in a folder whose path has none of `\"`$%` or a line end, abc gives it.")
NOT_TRUSTED = ("Big command results are not being shortened: Codex has not been told to trust abc's hook. To trust "
               "it once, run {command} , type /hooks, trust abc's PostToolUse hook, and quit.")

# The commands that print a file, by their first word (lower case, no folder, no `.exe`). For `git`, `show` or
# `cat-file` of a `<rev>:<path>` reads a file.
READERS = frozenset({"cat", "type", "gc", "get-content", "head", "tail", "nl", "bat", "batcat", "less", "more",
                     "sed", "awk"})
SEARCHERS = frozenset({"rg", "grep", "egrep", "fgrep", "findstr", "select-string", "sls"})  # they read a file given
SCRIPTED = frozenset({"sed", "awk"})  # their first word that is not an option is the script, not a file
# The options whose value is the next word: `head -n 40`, `sed -e 's/a/b/'` (then the script is not an operand).
VALUED = {"head": {"-n", "-c", "--lines", "--bytes"}, "tail": {"-n", "-c", "--lines", "--bytes"},
          "sed": {"-e", "-f", "--expression", "--file"}, "awk": {"-f", "-v", "-F", "--file"}}
SHELLS = frozenset({"bash", "sh", "zsh", "dash", "pwsh", "powershell", "cmd"})
PREFIXES = frozenset({"sudo", "env", "time", "command", "nohup", "&", "do", "then", "else", "if", "while", "until", "!"})
PUNCTUATION = ";&|()<>{}\n"  # a word made only of these ends a command: `;`, `|`, `&&`, `;` then a line end, `(`
_ASSIGN = re.compile(r"^(\$[\w:]+|[A-Za-z_]\w*=.*)$")  # `$x` (PowerShell, then `=`) or `X=1` (bash)
_SAFE = re.compile(r"[^A-Za-z0-9._-]")
_PLAIN = re.compile(r"^[A-Za-z0-9_./:+-]+$")  # a path that needs no quoting in any shell
_POWERSHELL_UNSAFE = frozenset('"`$%')  # read by PowerShell inside `& "..."`, or by `--%` in the trust line


# --- what abc gives Codex -------------------------------------------------------------------------

def hook_command(python: str | None = None, *, windows: bool | None = None) -> str | None:
    """The command Codex runs: this Python, isolated (`-I`: the session's folder is not on its import path), with
    this module, in forward slashes. A path of plain characters (`_PLAIN`) goes as it is, the form checked by hand
    and trusted: it changes only when abc is installed elsewhere, so the user's trust holds from one session to the
    next. Another path is quoted for the shell Codex runs the hook in: on Windows PowerShell, where only
    `& "<path>"` runs a quoted path (checked by hand on Codex 0.177.3), elsewhere sh. None when no form is safe: on
    Windows a path with a character PowerShell or the trust line would read (`_POWERSHELL_UNSAFE`), anywhere a path
    with a line end."""
    windows = sys.platform == "win32" if windows is None else windows
    exe = python or sys.executable
    exe = exe.replace("\\", "/") if windows else exe
    tail = f" -I -m {MODULE}"
    if _PLAIN.fullmatch(exe):
        return exe + tail
    if "\n" in exe or "\r" in exe or (windows and set(exe) & _POWERSHELL_UNSAFE):
        return None
    return (f'& "{exe}"' if windows else shlex.quote(exe)) + tail


def hook_override(command: str) -> str:
    """The `-c` value that gives a Codex session the hook running `command`: TOML, the command a literal string
    when it has no `'`, else a basic string (JSON's escapes are TOML's)."""
    quoted = f"'{command}'" if "'" not in command else json.dumps(command)
    return (f"hooks.PostToolUse=[{{matcher='{MATCHER}', hooks=[{{type='command', command={quoted}, "
            f"timeout={TIMEOUT}}}]}}]")


def trust_command(override: str, *, windows: bool | None = None) -> str:
    """The `codex` command the user runs to see abc's hook in `/hooks`, giving Codex `override` as one argument.
    An override with no `"` goes in double quotes, as bash and PowerShell both read them. Else, on Windows, after
    `--%`, which hands the rest to Codex as it is written, quoted as Windows programs read their arguments; and
    elsewhere quoted for sh."""
    windows = sys.platform == "win32" if windows is None else windows
    if '"' not in override:
        return f'codex -c "{override}"'
    if windows:
        return "codex --% -c " + subprocess.list2cmdline([override])
    return "codex -c " + shlex.quote(override)


def not_trusted_line(hooks_list: Any, command: str, override: str) -> str | None:
    """The line for the user when abc's hook (`command`) is in Codex's `hooks/list` reply and not trusted; None when
    it is trusted, not there, turned off by the user, or the reply cannot be read."""
    data = hooks_list.get("data") if isinstance(hooks_list, dict) else None
    for entry in data if isinstance(data, list) else ():
        hooks = entry.get("hooks") if isinstance(entry, dict) else None
        for hook in hooks if isinstance(hooks, list) else ():
            if not isinstance(hook, dict) or hook.get("command") != command:
                continue
            if hook.get("enabled") is False or hook.get("trustStatus") not in ("untrusted", "modified"):
                return None
            return NOT_TRUSTED.format(command=trust_command(override))
    return None


# --- the hook -------------------------------------------------------------------------------------

def reads_a_file(command: Any, depth: int = 0) -> bool:
    """Whether the command prints a file, so its result is left whole. True when unsure: a command that is not text,
    or that cannot be split into words. The command is split into commands at every `;`, `&&`, `|`, `&`, line end,
    bracket and brace (so a command inside `( )`, `$( )` or `{ }` is one of its own), and it is a read when any of
    them, wherever it stands, is a reader (`READERS`) given a file: a word that is not an option, nor an option's
    value, nor `sed`'s or `awk`'s script (`cat x`, `head -n 40 x`, `sed -n 1,20p x`); `Get-Content` (`gc`), which
    also reads the paths piped to it; `abc agent read`, a job's answer, and `abc page`, what was asked of a page (both keep themselves short); `xargs <reader>`; or `git show`/`git cat-file` with a `<rev>:<path>`. A shell
    given a command (`bash -lc "..."`, `powershell -Command ...`) is looked into, and so is a double-quoted text
    holding `$( )` or backticks. A reader given no file only
    filters what is piped to it (`git log | head -n 50`). Not seen: a file read by a program's own code
    (`python -c "open(...)"`, `[IO.File]::ReadAllText(...)`). A `#` is not taken as a comment, which errs towards
    whole. A command given a file as its input (`< file`, not a here-document) reads it."""
    if isinstance(command, list) and all(isinstance(word, str) for word in command):
        command = " ".join(shlex.quote(word) if " " in word else word for word in command)
    if not isinstance(command, str) or depth > 2:
        return True
    try:
        lexer = shlex.shlex(command, posix=False, punctuation_chars=PUNCTUATION)
        lexer.whitespace = " \t\r"
        lexer.commenters = ""
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:  # quotes that do not close
        return True
    words: list[str] = []
    tokens = [*tokens, ";"]
    for i, token in enumerate(tokens):
        if token == "<" and i + 1 < len(tokens) and not all(char in PUNCTUATION for char in tokens[i + 1]):
            return True  # `cat < big.txt`: a file given as the command's input
        if token and all(char in PUNCTUATION for char in token):
            if _command_reads(words, depth):
                return True
            words = []
        else:
            if token.startswith('"') and ("$(" in token or "`" in token) and reads_a_file(_unquote(token), depth + 1):
                return True  # a command inside a double-quoted `"$(...)"` or `"`...`"`
            words.append(token)
    return False


def _command_reads(words: list[str], depth: int) -> bool:
    while words and (words[0].lower() in PREFIXES or _ASSIGN.match(words[0]) or words[0] in ("=", "$", "@")):
        words = words[1:]
    if not words:
        return False
    verb = _verb(words[0])
    rest = words[1:]
    if verb in ("gc", "get-content"):
        return True
    if verb == "abc":
        named = [_unquote(word) for word in rest[:2]]
        return named == ["agent", "read"] or named[:1] in (["page"], ["skill"], ["tool"])
    if verb == "xargs":
        named = [word for word in rest if not word.startswith("-")]
        return bool(named) and _verb(named[0]) in READERS
    if verb in SHELLS:
        for i, word in enumerate(rest):
            if word.lower() in ("-c", "-lc", "-command", "/c", "/k"):
                inner = " ".join(rest[i + 1:]) if verb == "cmd" else _unquote(" ".join(rest[i + 1:]))
                return reads_a_file(inner, depth + 1)
        return False
    if verb in READERS:
        valued = VALUED.get(verb, set())
        operands: list[str] = []
        scripted = verb in SCRIPTED
        skip = False
        for word in rest:
            if skip:
                skip = False
            elif word in valued:
                skip = True
                scripted = scripted and word not in ("-e", "-f", "--expression", "--file")
            elif not word.startswith("-"):
                operands.append(word)
        return len(operands) > (1 if scripted else 0)
    if verb == "git":
        while rest and rest[0].startswith("-"):  # `git -C dir`, `git --no-pager`, `git -c k=v`
            rest = rest[2:] if rest[0] in ("-C", "-c") else rest[1:]
        if rest and rest[0] in ("show", "cat-file"):
            return any(":" in _unquote(word) for word in rest[1:] if not word.startswith("-"))
    return False


def _verb(word: str) -> str:
    """A command's name: no quotes, no folder, lower case, no `.exe`."""
    return re.split(r"[\\/]", _unquote(word))[-1].lower().removesuffix(".exe")


def _unquote(word: str) -> str:
    return word[1:-1] if len(word) >= 2 and word[0] == word[-1] and word[0] in "'\"" else word


def shorten(text: str, path: Path, *, recall_id: str | None = None, lead: str = HEAD) -> str:
    """The short version of `text`: its start and its end, each cut at a line end, about `KEEP` characters in all,
    with one line between them. A text with no line end where it is cut is cut there all the same. The line names
    the file, or with `recall_id` the `recall` call that brings back the lines left out (numbered as `recall`
    numbers a stored text's lines). `lead` goes first."""
    half = KEEP // 2
    head_end = text.rfind("\n", 0, half) + 1 or half
    tail_start = text.find("\n", len(text) - half, len(text) - 1) + 1 or len(text) - half
    if tail_start <= head_end:
        tail_start = head_end
    middle = text[head_end:tail_start]
    lines = middle.count("\n") + (0 if middle.endswith("\n") or not middle else 1)
    if recall_id is None:
        note = LEFT_OUT.format(chars=len(middle), lines=lines, path=path)
    else:
        first = text.count("\n", 0, head_end) + 1
        last = text.count("\n", 0, max(tail_start - 1, head_end)) + 1
        total = text.count("\n") + (0 if text.endswith("\n") else 1)
        note = RECALL_NOTE.format(chars=len(middle), lines=lines, first=first, last=max(first, last), total=total,
                                  id=recall_id)
    head = text[:head_end]
    return lead + head + ("" if head.endswith("\n") or not head else "\n") + note + "\n" + text[tail_start:]


def _name(value: Any) -> str:
    """A file or folder name from a value Codex gave: only letters, digits, `.`, `_` and `-`, never only dots."""
    name = _SAFE.sub("_", value if isinstance(value, str) else "")[:100]
    return name if name.strip(".") else "unknown"


def line_time(now: float | None = None) -> str:
    """A count line's time: UTC, to the microsecond, so the record can tell what came after it in the same second."""
    now = time.time() if now is None else now
    # Cut to its microsecond exactly as the record cuts a call's time (`trace._micro`): taken as `now - whole` instead,
    # float error could write the microsecond before, and a call at the very same clock reading would count as after.
    whole, micro = divmod(math.floor(now * 1_000_000), 1_000_000)
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(whole)) + f".{micro:06d}Z"


def first_counts(given: Any, at: float | None = None) -> dict[str, Any]:
    """The counts every line starts with; its time is `at` (when the hook request reached abc) or now."""
    tool = given.get("tool_name") if isinstance(given, dict) else None
    session = given.get("session_id") if isinstance(given, dict) else None
    return {"time": line_time(at),
            "session": session if isinstance(session, str) and SESSION_ID.fullmatch(session) else None,
            "tool": None if tool is None else (tool if tool in TOOLS else "other")}


def save(text: str, state_dir: Path, folder: Any, stem: Any) -> Path:
    """Keeps `text` whole as `<state>/results/<folder>/<stem>.txt` (`-2`, `-3`, ... when taken), both names made
    plain (`_name`), never outside the real state folder (`_inside`); its path. The session's folder must BE
    `<real state>/results/<folder>`, as the tool server's store requires: a folder that is a link or a junction, even
    to another session's inside the state folder, is refused (ValueError), and the result goes whole."""
    real = _real(state_dir)
    results = _folder(real / RESULTS, real)
    where = _folder(results / _name(folder), real)
    expected = real / RESULTS / _name(folder)
    if os.path.normcase(str(where.resolve(strict=True))) != os.path.normcase(str(expected)):
        raise ValueError(f"{where} is not a plain folder")
    name = _name(stem)
    for n in range(1, 100):
        path = _inside(where / (f"{name}.txt" if n == 1 else f"{name}-{n}.txt"), real)
        try:
            with path.open("x", encoding="utf-8", newline="") as fh:
                fh.write(text)
            return path
        except FileExistsError:
            continue
    raise FileExistsError(where)


def handle(given: Any, state_dir: Path, recall: bool = False) -> tuple[str | None, dict[str, Any]]:
    """What the hook prints for one result (None: nothing, the result goes to the model whole), and its counts.
    The result is kept in the folder of Codex's session id; with `recall` (abc's tool server connected for this
    session, `recall_ready`) the note names `recall`, else the file."""
    counts = first_counts(given)
    session = given.get("session_id") if isinstance(given, dict) else None
    tool_input = given.get("tool_input") if isinstance(given, dict) else None
    fetched = named_results(state_dir, session,
                            tool_input.get("command") if isinstance(tool_input, dict) else None)
    if fetched:
        counts["fetched"] = fetched
    response = given.get("tool_response") if isinstance(given, dict) else None
    if not isinstance(response, str):
        return None, {**counts, "whole": None, "sent": None, "shortened": False, "why_not": "not text"}
    counts.update(whole=len(response), sent=len(response), shortened=False)
    if len(response) <= LIMIT:
        return None, {**counts, "why_not": "small"}
    if reads_a_file(tool_input.get("command") if isinstance(tool_input, dict) else None):
        return None, {**counts, "why_not": "reads a file"}
    path = save(response, state_dir, session, given.get("tool_use_id"))
    short = shorten(response, path, recall_id=path.stem if recall else None)
    return short, {**counts, "sent": len(short), "shortened": True, "why_not": None,
                   "result": result_key(path.stem)}


def claude_answer(given: Any, state_dir: Path, results_session: str, *,
                  recall: bool, at: float | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    """abc's answer to its Claude Code `PostToolUse` hook for one shell result (`{}`: the result goes whole), and the
    counts line (see the module's docstring). Kept in `results_session`'s folder; the note names `recall` when
    `recall`, else the file. `at`: when the request reached abc, the line's time (a call after it is credited with
    the shortening), whenever this thread runs. Raises on what goes wrong: the caller answers `{}` then."""
    counts = first_counts(given, at)
    tool_input = given.get("tool_input") if isinstance(given, dict) else None
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    fetched = named_results(state_dir, results_session, command)
    if fetched:
        counts["fetched"] = fetched
    response = given.get("tool_response") if isinstance(given, dict) else None
    tool = given.get("tool_name") if isinstance(given, dict) else None
    event = given.get("hook_event_name") if isinstance(given, dict) else None
    plain = (event == "PostToolUse" and tool in CLAUDE_TOOLS and isinstance(response, dict)
             and isinstance(response.get("stdout"), str)
             and isinstance(response.get("stderr", ""), str) and not response.get("isImage")
             and not response.get("interrupted") and not response.get("backgroundTaskId"))
    if not plain:
        return {}, {**counts, "whole": None, "sent": None, "shortened": False, "why_not": "not text"}
    stdout, stderr = response["stdout"], response.get("stderr") or ""
    text = stdout + (("" if not stdout or stdout.endswith("\n") else "\n") + STDERR_MARK + stderr if stderr else "")
    counts.update(whole=len(text), sent=len(text), shortened=False)
    if len(text) <= LIMIT:
        return {}, {**counts, "why_not": "small"}
    if reads_a_file(command):
        return {}, {**counts, "why_not": "reads a file"}
    path = save(text, state_dir, results_session, given.get("tool_use_id"))
    short = shorten(text, path, recall_id=path.stem if recall else None, lead="")
    output = {**response, "stdout": short, "stderr": ""}
    return ({"hookSpecificOutput": {"hookEventName": "PostToolUse", "updatedToolOutput": output}},
            {**counts, "sent": len(short), "shortened": True, "why_not": None, "result": result_key(path.stem)})


# What the tool service names the output it keeps in the same session folder (`toolsvc.results.Store.save`):
# not this hook's, so never counted as one of its results read again.
_TOOL_SERVICE_SAVED = re.compile(r"x\d{14}-[0-9a-f]{6}\.txt")


def result_key(stem: str) -> int:
    """The number that stands for a saved result in the counts: a hash of its file's name (lower case, no `.txt`),
    under 2**52, so it is the same whichever other files there are."""
    import hashlib

    return int(hashlib.sha256(stem.lower().encode("utf-8")).hexdigest()[:13], 16)


def _saved_stems(folder: Path) -> list[str]:
    """The names (lower case, no `.txt`) of the results this hook saved in a session's folder; the tool service's
    files there are left out."""
    import os

    return [entry.name[:-4].lower() for entry in os.scandir(folder) if entry.name.endswith(".txt")
            and entry.is_file() and not _TOOL_SERVICE_SAVED.fullmatch(entry.name)]


# The options of a searcher whose value is the next word (`grep -A 3 x f`), and those that give the pattern, so no
# word after them is the pattern (`grep -e x f`).
GREP_VALUED = frozenset({"-e", "-f", "-m", "-A", "-B", "-C", "-d", "-D", "--regexp", "--file", "--max-count",
                         "--after-context", "--before-context", "--context", "--include", "--exclude", "--exclude-dir",
                         "--label", "--devices", "--directories", "--binary-files"})
RG_VALUED = frozenset({"-e", "-f", "-m", "-A", "-B", "-C", "-d", "-g", "-t", "-T", "-M", "-j", "-r", "-E",
                       "--regexp", "--file", "--max-count", "--after-context", "--before-context", "--context",
                       "--max-depth", "--glob", "--iglob", "--type", "--type-not", "--type-add", "--replace",
                       "--encoding", "--max-columns", "--threads", "--sort", "--sortr", "--pre", "--pre-glob",
                       "--ignore-file", "--max-filesize", "--path-separator", "--context-separator", "--colors"})
PATTERN_GIVEN = frozenset({"-e", "-f", "--regexp", "--file"})
# `Select-String`'s parameters that take a value (any unambiguous start of one names it, as PowerShell reads them).
SLS_PARAMETERS = ("pattern", "path", "literalpath", "inputobject", "include", "exclude", "encoding", "context",
                  "culture", "simplematch", "casesensitive", "quiet", "list", "noemphasis", "notmatch", "allmatches",
                  "raw")
SLS_VALUED = frozenset({"pattern", "path", "literalpath", "inputobject", "include", "exclude", "encoding", "context",
                        "culture"})


def reads_saved(command: str, stems: list[str], depth: int = 0) -> set[str]:
    """Which of `stems` the command reads or searches: a file given to a reader (`READERS`, `gc`, `Get-Content`) or
    a searcher (`SEARCHERS`) whose name is exactly `<stem>.txt` (`_saved_named`), or such a file given as a command's
    input (`< file`), in any of its commands (split as `reads_a_file` splits them), a shell given a command looked
    into. A searcher's pattern is not a file: `grep <stem> other.txt` reads no saved result. A name that is only
    printed or passed to another program is not a read."""
    if depth > 2:
        return set()
    try:
        lexer = shlex.shlex(command, posix=False, punctuation_chars=PUNCTUATION)
        lexer.whitespace = " \t\r"
        lexer.commenters = ""
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:  # quotes that do not close: nothing is claimed
        return set()
    found: set[str] = set()
    words: list[str] = []
    tokens = [*tokens, ";"]
    given = False  # the word after `<`: a file given as the command's input
    for token in tokens:
        punctuation = bool(token) and all(char in PUNCTUATION for char in token)
        if given and not punctuation:
            found |= _saved_named([token], stems)
            given = False
            continue
        given = False
        if not punctuation:
            words.append(token)
            continue
        given = token == "<"
        while words and (words[0].lower() in PREFIXES or _ASSIGN.match(words[0])):
            words = words[1:]
        if words:
            verb, rest = _verb(words[0]), words[1:]
            if verb == "xargs":
                named = [word for word in rest if not word.startswith("-")]
                verb, rest = (_verb(named[0]), []) if named else ("", [])
            if verb in SHELLS:
                for i, word in enumerate(rest):
                    if word.lower() in ("-c", "-lc", "-command", "/c", "/k"):
                        inner = " ".join(rest[i + 1:]) if verb == "cmd" else _unquote(" ".join(rest[i + 1:]))
                        found |= reads_saved(inner, stems, depth + 1)
                        break
            elif verb in READERS or verb in ("gc", "get-content"):
                found |= _saved_named(_reader_files(verb, rest), stems)
            elif verb in SEARCHERS:
                found |= _saved_named(_searcher_files(verb, rest), stems)
        words = []
    return found


def _saved_named(words: list[str], stems: list[str]) -> set[str]:
    """The stems of the saved results the words name: a word (or one of its comma-separated parts, as PowerShell
    lists paths) whose last part, after its folders, is exactly `<stem>.txt`, in any case."""
    names = {re.split(r"[\\/]", _unquote(part))[-1].lower() for word in words for part in _unquote(word).split(",")}
    return {stem for stem in stems if f"{stem}.txt" in names}


def _reader_files(verb: str, rest: list[str]) -> list[str]:
    """The files a reader is given: its words that are not options nor an option's value, and not `sed`'s or
    `awk`'s script (as `reads_a_file` takes them)."""
    valued = VALUED.get(verb, set())
    operands: list[str] = []
    scripted = verb in SCRIPTED
    skip = False
    for word in rest:
        if skip:
            skip = False
        elif word in valued:
            skip = True
            scripted = scripted and word not in ("-e", "-f", "--expression", "--file")
        elif not word.startswith("-"):
            operands.append(word)
    return operands[1:] if scripted else operands


def _searcher_files(verb: str, rest: list[str]) -> list[str]:
    """The files a searcher is given: its words that are not options nor an option's value, but for the first,
    which is the pattern unless an option gave it (`-e`, `-f`, `--regexp`, `--file`; findstr's `/c:`, `/g:`;
    Select-String's `-Pattern`). Select-String's `-Path` and `-LiteralPath` name files too."""
    if verb in ("select-string", "sls"):
        return _select_string_files(rest)
    operands: list[str] = []
    if verb == "findstr":  # its options start with `/` (or `-`); `/c:` and `/g:` give the pattern
        given = any(word.lower().startswith(("/c:", "/g:", "-c:", "-g:")) for word in rest)
        operands = [word for word in rest if not word.startswith(("/", "-"))]
        return operands if given else operands[1:]
    valued = RG_VALUED if verb == "rg" else GREP_VALUED
    given = skip = False
    for word in rest:
        if skip:
            skip = False
        elif word in valued:
            skip = True
            given = given or word in PATTERN_GIVEN
        elif word.startswith("-"):
            given = given or word.startswith(("--regexp=", "--file="))
        else:
            operands.append(word)
    return operands if given else operands[1:]


def _select_string_files(rest: list[str]) -> list[str]:
    files: list[str] = []
    positional: list[str] = []
    given = False
    taking: str | None = None
    for word in rest:
        if taking is not None:
            if taking in ("path", "literalpath"):
                files.append(word)
            given = given or taking == "pattern"
            taking = None
        elif word.startswith("-") and len(word) > 1:
            name, _, value = word[1:].lower().partition(":")
            name = "literalpath" if name == "lp" else name
            known = [parameter for parameter in SLS_PARAMETERS if parameter.startswith(name)]
            parameter = name if name in SLS_PARAMETERS else (known[0] if len(known) == 1 else None)
            if parameter in SLS_VALUED:
                if value:
                    files += [value] if parameter in ("path", "literalpath") else []
                    given = given or parameter == "pattern"
                else:
                    taking = parameter
        else:
            positional.append(word)
    return files + (positional if given else positional[1:])


def named_results(state_dir: Path, session: Any, command: Any) -> list[int]:
    """The keys (`result_key`) of the session's saved results the command reads or searches (`reads_saved`); empty
    when none, or when the session has saved none. Only numbers leave here."""
    if isinstance(command, list):
        command = " ".join(word for word in command if isinstance(word, str))
    if not isinstance(command, str) or ".txt" not in command.lower():
        return []  # it names no saved result (`_saved_named` wants `<stem>.txt`), so the folder is not listed
    try:
        folder = state_dir.resolve() / RESULTS / _name(session)
        if not folder.is_dir():
            return []
        stems = [stem for stem in _saved_stems(folder) if len(stem) >= 4]
        return sorted(result_key(stem) for stem in reads_saved(command, stems))
    except Exception:  # noqa: BLE001 - a count lost, never the result's shortening
        return []


def count_line(state_dir: Path, counts: dict[str, Any]) -> None:
    real = _real(state_dir)
    with _inside(_folder(real / RESULTS, real) / COUNTS, real).open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(counts) + "\n")


def _real(state_dir: Path) -> Path:
    """The state folder as it really is, every link followed, made when it is not there."""
    state_dir.mkdir(parents=True, exist_ok=True)
    return state_dir.resolve()


def _inside(path: Path, real: Path) -> Path:
    """`path`, when it is inside the real state folder `real` with every link and junction on the way followed; a
    link out of it is refused (ValueError), so nothing is written there and the result goes whole."""
    if not path.resolve().is_relative_to(real):
        raise ValueError(f"{path} leads out of the state folder")
    return path


def _folder(path: Path, real: Path) -> Path:
    """`path` made as a folder inside `real`: checked before it is made, and again after."""
    _inside(path, real).mkdir(exist_ok=True)
    return _inside(path, real)


def recall_ready(state_dir: Path, given: Any) -> bool:
    """Whether the note may name `recall`: abc gave the session its tool server (`LAUNCH_ENV` names this launch's
    folder), Codex reported it connected (`RECALL_FLAG` there), and the server's current session (its pointer file)
    is the one this result is kept under. Any doubt: no."""
    try:
        from agent_bridge.toolsvc import launch

        folder = launch.launch_folder_of(state_dir, os.environ.get(launch.LAUNCH_ENV))
        session = given.get("session_id") if isinstance(given, dict) else None
        if folder is None or not isinstance(session, str) or not (folder / launch.RECALL_FLAG).is_file():
            return False
        current = launch.read_newest(state_dir, folder / launch.SESSION_FILE, cap=4096).decode("utf-8").strip()
        return bool(current) and current.lower() == session.lower()
    except Exception:  # noqa: BLE001 - the file then
        return False


def main() -> int:
    try:
        given = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        from agent_bridge.toolsvc import launch  # the standard library only

        response = given.get("tool_response") if isinstance(given, dict) else None
        big = isinstance(response, str) and len(response) > LIMIT
        counting = (os.environ.get(launch.COUNTS_ENV) or "").strip().lower() != launch.COUNTS_OFF  # tracing off: none
        if not big and not counting:
            return 0  # nothing to shorten and no line to write
        state_dir = launch.state_dir_of(os.environ)  # `config.state_dir_from_env`'s rule, without its imports
        short, counts = handle(given, state_dir, big and recall_ready(state_dir, given))
    except Exception:  # noqa: BLE001 - whatever went wrong, the result goes to the model whole
        return 0
    try:
        if counting:
            number = launch.launch_key(os.environ.get(launch.RUN_ENV))  # the window abc started this Codex in
            count_line(state_dir, {**counts, "launch": number} if number is not None else counts)
    except Exception:  # noqa: BLE001 - the counts are for abc's own use: their loss changes nothing for the model
        pass
    if short is not None:
        sys.stdout.write(json.dumps({"decision": "block", "reason": short}) + "\n")
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())

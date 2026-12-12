"""Big command results outside the conversation, on the Codex route: the hook program, and what abc gives Codex to
run it.

Each call to the model sends the whole conversation again, so a big command result is paid for on every later call.
abc gives the Codex sessions it starts a `PostToolUse` hook (`hook_override`, passed as `-c` at launch when the
switch is on; see `docs/install.md`). Codex runs it after each shell command, as `<abc's python> -I -m
agent_bridge.chat.big_results`, with one JSON object on stdin (`tool_name`, `tool_input.command`, `tool_response`,
`session_id`, `tool_use_id`, ...). A result of more than `LIMIT` characters is saved whole under abc's state folder
(`results/<session id>/<tool use id>.txt`, UTF-8), and the model is given a short version in its place: the first and
the last part of the text, cut at line ends, about `KEEP` characters in all, with one line between them saying what
was left out and where the whole text is. Codex puts that in place of the result when the hook prints
`{"decision": "block", "reason": <the short version>}`; code mode shows such a result as a failed script, so the
short version starts by saying the command ran.

What is left whole (the hook prints nothing): a result of `LIMIT` characters or fewer; a command that reads a file
(`reads_a_file`): a model cannot safely edit a file part of which it never saw; a result that is not plain text (only
shell commands are matched, `MATCHER`: an MCP tool's result is an object, and replacing one was never checked); and
anything that goes wrong in the hook, which ends with exit 0 and prints nothing: it never loses a result or stops
work. Codex gives the hook no exit code, so a failed command is shortened like any other: its head and tail are
kept, and the whole text is in the file.

Every result the hook is given adds one line of counts to `results/counts.jsonl` (`count_line`): no content, no
command. The files are kept: clean-up is a later phase.

Codex runs a hook only once the user has trusted it in Codex's own `/hooks` screen. abc never passes
`--dangerously-bypass-hook-trust` and never writes Codex's trust state: it asks `hooks/list` at the start of a
session, and when its hook is there and not trusted it says so in one line (`not_trusted_line`).

The hook imports nothing of abc's at the top, so a small result costs only Python's start; the state folder's rule
(`config.state_dir_from_env`) is loaded when a line is written.
"""

from __future__ import annotations

import json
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
TIMEOUT = 30  # seconds Codex gives the hook
MODULE = "agent_bridge.chat.big_results"
RESULTS = "results"  # under the state folder
COUNTS = "counts.jsonl"  # under `RESULTS`

HEAD = ("The command ran, and this is its output, shortened by abc to keep the conversation small. If this result "
        "is marked as failed, the shortening is why; whether the command itself succeeded is not shown here.\n")
LEFT_OUT = ("[abc left out {chars:,} characters ({lines:,} lines) here. The whole output is in {path}; it can be "
            "searched or read in part.]")
NO_SAFE_HOOK = ("Big command results are not being shortened: abc could not give Codex its hook safely, because the "
                "path of abc's Python ({path}) has a character that Codex's shell or the command to trust the hook "
                "would read. Installed in a folder whose path has none of `\"`$%` or a line end, abc gives it.")
NOT_TRUSTED = ("Big command results are not being shortened: Codex has not been told to trust abc's hook. To trust "
               "it once, run {command} , type /hooks, trust abc's PostToolUse hook, and quit.")

# The commands that print a file, by their first word (lower case, no folder, no `.exe`). For `git`, `show` or
# `cat-file` of a `<rev>:<path>` reads a file.
READERS = frozenset({"cat", "type", "gc", "get-content", "head", "tail", "nl", "bat", "batcat", "less", "more",
                     "sed", "awk"})
SCRIPTED = frozenset({"sed", "awk"})  # their first word that is not an option is the script, not a file
# The options whose value is the next word: `head -n 40`, `sed -e 's/a/b/'` (then the script is not an operand).
VALUED = {"head": {"-n", "-c", "--lines", "--bytes"}, "tail": {"-n", "-c", "--lines", "--bytes"},
          "sed": {"-e", "-f", "--expression", "--file"}, "awk": {"-f", "-v", "-F", "--file"}}
SHELLS = frozenset({"bash", "sh", "zsh", "dash", "pwsh", "powershell", "cmd"})
PREFIXES = frozenset({"sudo", "env", "time", "command", "nohup", "&"})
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
    if _PLAIN.match(exe):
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
    also reads the paths piped to it; `xargs <reader>`; or `git show`/`git cat-file` with a `<rev>:<path>`. A shell
    given a command (`bash -lc "..."`, `powershell -Command ...`) is looked into, and so is a double-quoted text
    holding `$( )` or backticks. A reader given no file only
    filters what is piped to it (`git log | head -n 50`). Not seen: a file read by a program's own code
    (`python -c "open(...)"`, `[IO.File]::ReadAllText(...)`). A `#` is not taken as a comment, which errs towards
    whole."""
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
    for token in [*tokens, ";"]:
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


def shorten(text: str, path: Path) -> str:
    """The short version of `text`: its start and its end, each cut at a line end, about `KEEP` characters in all,
    with one line between them. A text with no line end where it is cut is cut there all the same."""
    half = KEEP // 2
    head_end = text.rfind("\n", 0, half) + 1 or half
    tail_start = text.find("\n", len(text) - half, len(text) - 1) + 1 or len(text) - half
    if tail_start <= head_end:
        tail_start = head_end
    middle = text[head_end:tail_start]
    lines = middle.count("\n") + (0 if middle.endswith("\n") or not middle else 1)
    note = LEFT_OUT.format(chars=len(middle), lines=lines, path=path)
    head = text[:head_end]
    return HEAD + head + ("" if head.endswith("\n") or not head else "\n") + note + "\n" + text[tail_start:]


def _name(value: Any) -> str:
    """A file or folder name from a value Codex gave: only letters, digits, `.`, `_` and `-`, never only dots."""
    name = _SAFE.sub("_", value if isinstance(value, str) else "")[:100]
    return name if name.strip(".") else "unknown"


def handle(given: Any, state_dir: Path) -> tuple[str | None, dict[str, Any]]:
    """What the hook prints for one result (None: nothing, the result goes to the model whole), and its counts."""
    tool = given.get("tool_name") if isinstance(given, dict) else None
    counts: dict[str, Any] = {"time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                              "session": given.get("session_id") if isinstance(given, dict) else None,
                              "tool": tool if isinstance(tool, str) else None}
    response = given.get("tool_response") if isinstance(given, dict) else None
    if not isinstance(response, str):
        return None, {**counts, "whole": None, "sent": None, "shortened": False, "why_not": "not text"}
    counts.update(whole=len(response), sent=len(response), shortened=False)
    tool_input = given.get("tool_input")
    if len(response) <= LIMIT:
        return None, {**counts, "why_not": "small"}
    if reads_a_file(tool_input.get("command") if isinstance(tool_input, dict) else None):
        return None, {**counts, "why_not": "reads a file"}
    real = _real(state_dir)
    folder = _folder(_folder(real / RESULTS, real) / _name(given.get("session_id")), real)
    stem = _name(given.get("tool_use_id"))
    for n in range(1, 100):
        path = _inside(folder / (f"{stem}.txt" if n == 1 else f"{stem}-{n}.txt"), real)
        try:
            with path.open("x", encoding="utf-8", newline="") as fh:
                fh.write(response)
            break
        except FileExistsError:
            continue
    else:
        raise FileExistsError(folder)
    short = shorten(response, path)
    return short, {**counts, "sent": len(short), "shortened": True, "why_not": None}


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


def main() -> int:
    try:
        given = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        from agent_bridge.config import state_dir_from_env

        state_dir = state_dir_from_env()
        short, counts = handle(given, state_dir)
    except Exception:  # noqa: BLE001 - whatever went wrong, the result goes to the model whole
        return 0
    try:
        count_line(state_dir, counts)
    except Exception:  # noqa: BLE001 - the counts are for abc's own use: their loss changes nothing for the model
        pass
    if short is not None:
        sys.stdout.write(json.dumps({"decision": "block", "reason": short}) + "\n")
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())

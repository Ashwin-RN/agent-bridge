"""A lead's own `abc agent` and `abc page` commands that need no question to the user (`unasked`): those that only
read or manage this window's jobs, and `start` of a job that only reads, as a bridge job that only reads started
unasked before (`launches.unasked`). For `take` and `undo` the window itself asks, each time and on every agent
(`manager.change`). `start --mode edit` is always asked, and so is a `start` given a file (`--files`, `--brief-file`) outside the window's folder or one that holds secrets (`toolsvc.gate.is_secret`). `abc page` goes out
to the network, so it is asked, but for a page this window has kept already (`pages/store.py`), which is read from
what is kept.

The line is read strictly, so that Bash, PowerShell and cmd all run it as the same one command: `abc agent`, then words
of letters, digits and `_ . / : = + -`, each either bare or with one double-quoted part at its end that holds nothing a
shell expands, escapes or reads as a quote (no `$`, backtick, `%`, `!`, `^`, curly quote, control character, or
backslash before the closing quote; a Windows path's backslashes are kept by every shell there, or doubled by Bash,
which comes to the same path). No single quotes (cmd does not read them as quotes), no second command, redirect,
pipe, glob or substitution. Whatever does not match, or does not parse as one of the command's own forms, is asked. A route
that wraps the command in a shell of its own (Codex: `powershell.exe -Command '...'`, `bash -lc '...'`) is read
inside that wrapper, only when it is exactly that, and the shell is named alone or by the folder Windows has it in.
"""

from __future__ import annotations

import contextlib
import glob
import io
import os
import re
from pathlib import Path, PureWindowsPath
from typing import Any

from agent_bridge.chat.agents.scope import PART, Scope
from agent_bridge.toolsvc.gate import is_secret

_CURLY = "‘’‚‛“”„‟"
_WORD = r'(?=[^ ])[A-Za-z0-9_./:=+-]*(?:"(?:[^"$`\\%!^\x00-\x1f\x7f' + _CURLY + r']|\\(?!"))*")?'
_LINE = re.compile(f" *{_WORD}(?: +{_WORD})* *")  # no word is empty, so a line is read once over, however it ends
_SHELL = r"(?:powershell|pwsh)(?:\.exe)?"
_WINDOWS = r"[a-z]:[\\/]windows[\\/](?:system32|syswow64|sysnative)[\\/]windowspowershell[\\/]v1\.0[\\/]"
_PLACED = (r"[a-z]:[\\/](?:program files(?: \(x86\))?[\\/](?:powershell|windowsapps)[\\/][\w-][\w.-]*"
           r"|users[\\/][\w-][\w. -]*[\\/]appdata[\\/]local[\\/]microsoft[\\/]windowsapps)[\\/]")
_WRAPPED = (re.compile(rf"(?:(?:{_WINDOWS})?{_SHELL}|\"(?:{_WINDOWS}|{_PLACED}){_SHELL}\") -Command '([^']*)'", re.I | re.A),
            re.compile(r'(?:/usr)?/bin/(?:ba|z)?sh -lc \'([^\']*)\''))


def words(line: str) -> list[str] | None:
    """The words of `line` as every shell gives them to the command, or None when it is not that plain."""
    if not _LINE.fullmatch(line):
        return None
    return [word.replace('"', "") for word in re.findall(_WORD, line)]


def unwrapped(line: str) -> str:
    """The command inside a route's own shell wrapper, when the line is exactly that; else the line."""
    for wrapper in _WRAPPED:
        if (found := wrapper.fullmatch(line.strip())) is not None:
            return found.group(1)
    return line


def inside(path: str, folder: str) -> bool:
    """Whether `path`, or the file of a part (`PATH:START-END`), lies in `folder` and holds no secrets: by its text,
    and by where it leads once links are resolved, so a link in `folder` that leads out of it is not inside."""
    if (part := PART.match(path)) is not None:
        path = part["path"]
    drive, rest = os.path.splitdrive(path)
    if drive and rest[:1] not in ("/", "\\"):
        return False  # `C:name` is wherever that drive's own folder is
    given = os.path.abspath(os.path.join(folder, path))
    for home, there in ((os.path.abspath(folder), given), (os.path.realpath(folder), os.path.realpath(given))):
        home, there = os.path.normcase(home), os.path.normcase(there)
        if there != home and not there.startswith(home.rstrip(os.sep) + os.sep):
            return False
        if is_secret(PureWindowsPath(os.path.relpath(there, home)).parts):
            return False
    return True


def plain(line: object, folder: str, pages: Path) -> bool:
    """Whether `line` is one command of the window's that needs no question: a `--help`; `abc agent` list, read,
    tell, stop, or start of a job that only reads, given only files in `folder`; `abc page` of a page kept in
    `pages`; `abc skill`, which only prints a skill of the owner's; `abc tool`, as the window itself asks before a call
    (`tools/calls.py`), given only a file in `folder`; an agent's `abc key` and `abc ask`, as the window asks before those too."""
    if not isinstance(line, str):
        return False
    given = words(unwrapped(line))
    if not given or given[0] != "abc" or given[1:2] not in (["agent"], ["page"], ["skill"], ["tool"], ["key"], ["ask"]):
        return False
    if given[1] == "agent":
        from agent_bridge.chat.agents.client import build_parser

        parse = build_parser().parse_args
    elif given[1] == "skill":
        from agent_bridge.chat.skills import parse
    elif given[1] == "tool":
        from agent_bridge.chat.tools.command import parse
    elif given[1] == "key":
        from agent_bridge.chat.tools.key_command import parse
    elif given[1] == "ask":
        from agent_bridge.chat.panel.command import parse
    else:
        from agent_bridge.chat.pages.command import parse
    try:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            args = parse(given[2:])
    except SystemExit as exc:
        return exc.code == 0  # argparse ends with 0 only after printing a help
    if given[1] == "skill":
        return True
    if given[1] == "ask":
        return args.do == "result" or all(inside(one, folder) for one in args.files)
    if given[1] == "key":
        return args.do in ("list", "run", "result", "need")
    if given[1] == "tool":
        file = getattr(args, "file", None)
        return file is None or not glob.has_magic(file) and inside(file, folder)
    if given[1] == "page":
        from agent_bridge.chat.pages.answer import is_url
        from agent_bridge.chat.pages.store import place_file

        source = args.source.split("#", 1)[0]
        return is_url(source) and place_file(pages, source).is_file()
    if args.op != "start":  # list, models, read, tell, stop; take and undo, as the window asks
        return True
    given_files = [*args.files, *([args.brief_file] if args.brief_file else [])]
    return args.mode == "read" and not any(map(glob.has_magic, given_files)) and all(
        inside(path, folder) for path in given_files)  # what a pattern names is not told by its text


def let_through(request: Any, folder: str) -> str | None:
    """The answer that lets a helper's command run when it is one `abc skill`, or one `abc tool` or `abc key` that is
    `plain` for its `folder`, and nothing more; None for any other."""
    given = request.input if isinstance(request.input, dict) else {}
    line = given.get("command") or given.get("CommandLine")
    if request.kind != "command" or not isinstance(line, str):
        return None
    start = (words(unwrapped(line)) or [])[:2]
    if start != ["abc", "skill"] and (start not in (["abc", "tool"], ["abc", "key"]) or not plain(line, folder, Path(folder))):
        return None
    return next((option.id for option in request.options if option.kind == "allow_once"), None)


READS = {"Read": "file_path", "read_file": "Path", "view_file": "AbsolutePath"}  # Claude Code's tool and agy's: where each names its file


def let_read(request: Any, given: Scope) -> str | None:
    """The answer that lets a helper read a file it was given, which its agent asks about when it lies outside the helper's folder;
    None for any other file."""
    asked = request.input.get(READS.get(request.tool or "")) if isinstance(request.input, dict) else None
    if request.kind != "tool" or not isinstance(asked, str) or not os.path.isabs(asked):
        return None
    file = os.path.normcase(os.path.abspath(asked))
    if not any(os.path.normcase(one) == file for one in (*(held.path for held in given.files), *given.others)):
        return None
    return next((option.id for option in request.options if option.kind == "allow_once"), None)


def unasked(request: Any, folder: str, pages: Path) -> str | None:
    """The answer for a lead's command that needs no question, or None to ask: a command approval whose line is
    `plain` for the window's `folder` and its kept `pages`."""
    given = request.input if isinstance(request.input, dict) else {}
    line = given.get("command") or given.get("CommandLine")
    if request.kind != "command" or request.parent_id is not None or not plain(line, folder, pages):
        return None
    return next((option.id for option in request.options if option.kind == "allow_once"), None)

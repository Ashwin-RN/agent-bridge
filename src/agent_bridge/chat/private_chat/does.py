"""What the model of the private chat may do. It reads and lists files and works out sums by itself. Each thing it wants to
change is a `Change`: abc shows it to the owner, and makes it after their yes. It has no shell, no network, and nothing
that deletes.

- Where: the window's folder, secrets files included, and outside it a path that stands whole in what the owner wrote in
  this conversation. Never `.git`, abc's own folder, or what lies behind a link that leads out.
- What: a small model copies a long key wrong now and then, or leaves out its end. A value for an env file, the store or
  Windows has to stand, whole and letter for letter, in what the owner wrote or in a file that was read here; or it is the
  name of a key that `/private` keeps. One that only a file holds is shown whole, with the file's name: a file may be there
  to mislead.
- A small model also changes a piece where it means a whole line. In an env file only `put_in_env` sets a value, and a variable
  goes out only when the owner named it; elsewhere a change that runs two words together, or leaves JSON or TOML that no
  program can read, is refused.
- An env file is read by many programs, each in its own way. abc writes no value that they would not all read alike.
- After each change abc reads back what it wrote and compares it, by itself and not by a model.
- A file is changed only when it still is what the owner was shown.
"""

from __future__ import annotations

import ast
import difflib
import json
import math
import operator
import os
import re
import subprocess
import sys
import tempfile
import tomllib
from bisect import bisect_left
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath
from typing import Any

from agent_bridge.chat.tools import private
from agent_bridge.chat.tools.keys import KeysError
from agent_bridge.toolsvc.gate import Gate, Refused, final_path, is_secret

READ_MOST = 12_000  # characters of a file given to the model: about half of what it holds
LIST_MOST = 200
COPIED = 8  # from this length on a value has to stand in what the owner wrote; a shorter one, such as `false`, may be the model's
HIDDEN = 16  # from this length on a value may be a key: only its ends are shown
SEEN = "An agent that reads this file sees the value. A key that is only kept in abc is seen by none."
AS_SHOWN = "abc read it back: it holds what you were shown."
AS_GIVEN = "abc read it back: it has that value, and all else is as it was."
NOT_RIGHT = "abc read {what} back and it is not as it should be. Look at it yourself."
WINDOWS_OWN = frozenset("PATH PATHEXT COMSPEC PSMODULEPATH TEMP TMP WINDIR SYSTEMROOT SYSTEMDRIVE USERPROFILE HOMEDRIVE HOMEPATH "
                        "APPDATA LOCALAPPDATA PROGRAMDATA PROGRAMFILES USERNAME OS".split())
A_FILE = re.compile(r"\b(files?|saved?)\b|(?<![\w.])[\w-]*\.[a-z]\w{0,9}\b", re.IGNORECASE)  # the word, or a name such as `.env` or `a.json`
ENV_FILE = re.compile(r"(^|\.)env(\.|$)")
BOM = "\ufeff"  # some programs on Windows begin a text file with it
AROUND = frozenset(("\"\"", "''", "``", "**", "“”", "‘’", "«»", "()", "[]", "{}", "<>", "><"))  # what a whole value may stand between
VARIABLES = "Environment"  # the user's own variables in the registry, under HKEY_CURRENT_USER


class Not(Exception):
    """What the model asked for cannot be done; the message tells it why."""


@dataclass(frozen=True)
class Change:
    title: str
    lines: tuple[str, ...]  # what is taken out (`- `), put in (`+ `) and stands around it (`  `)
    warn: str
    make: Callable[[], str]  # does it, and says what was done. Raises `Not`, `KeysError` or `OSError`


def _tool(name: str, about: str, /, **given: str) -> dict[str, Any]:
    return {"type": "function", "function": {"name": name, "description": about, "parameters": {
        "type": "object", "properties": {one: {"type": "string", **({"description": words} if words else {})} for one, words in given.items()},
        "required": list(given)}}}


TOOLS = [  # in few words: the model reads all of them before its first answer, at some 40 tokens a second
    _tool("list_files", "List a folder", folder=""),
    _tool("read_file", "Read a file", path=""),
    _tool("calculate", "Work out a sum, always", expression="like 4200 - 0.15*4200"),
    _tool("keep_key", "Keep a key or password in abc's encrypted store", name="like SHOP_TOKEN", value=""),
    _tool("put_in_env", "Set NAME=value in an env file", path="like .env", name="", value=""),
    _tool("set_windows_variable", "Set a Windows environment variable", name="", value=""),
    _tool("change_text", "Change one piece of text in a file", path="", old="the text there now, exactly", new=""),
    _tool("new_file", "Make a file", path="", text=""),
]


@dataclass
class Does:
    root: str
    state_dir: Path
    said: list[str] = field(default_factory=list)  # what the owner wrote
    read: dict[str, str] = field(default_factory=dict)  # the files read here, by their paths
    hinted: int = 0  # how much the owner had written when the model was last told that no file was asked for

    def __call__(self, name: str, given: dict[str, Any]) -> str | Change:
        """What a tool gives, or the change it asks for. Raises `Not`."""
        tool = next((one["function"] for one in TOOLS if one["function"]["name"] == name), None)
        if tool is None:
            raise Not(f"There is no tool {name}.")
        wanted = tool["parameters"]["required"]
        words = {one: _word(one, given[one]) for one in wanted if given.get(one) is not None}
        if name == "list_files":
            words.setdefault("folder", ".")
        if missing := [one for one in wanted if one not in words]:
            raise Not(f"{name} needs {', '.join(missing)}.")
        if name in ("new_file", "change_text") and self.hinted != len(self.said) and not A_FILE.search(self.said[-1] if self.said else ""):
            self.hinted = len(self.said)  # said once: asked for two sentences, a small model makes a file, whatever its rules say
            raise Not("The owner's message names no file. When they want a text, such as a letter or a list, write it here as your "
                      "answer. When they do want a file, call this tool again.")
        try:
            return getattr(self, f"_{name}")(**words)
        except Refused as exc:
            raise Not(f"{exc}.") from None
        except KeysError as exc:
            raise Not(str(exc)) from None
        except OSError as exc:
            raise Not(f"Windows refused it: {exc.strerror or exc}.") from None

    # --- reading ---

    def _place(self, path: str) -> tuple[Gate, Path]:
        """The gate for a path and the path in it, whether or not a file is there."""
        given = path.strip().strip("\"'")
        pure = PureWindowsPath(given)
        if "\0" in given or given.replace("\\", "/").startswith("//"):  # before it is looked at: Windows would sign in there
            raise Not("A path on another PC, or of a device, is not opened.")
        if os.name == "nt" and (pure.drive and not pure.root or any(":" in part for part in pure.parts[bool(pure.drive):])):
            raise Not(f"{path} is no path of a file: a ':' stands only after the drive, as in C:\\folder\\file.")
        given = os.path.expanduser(given)
        gate = Gate(self.root, hidden=(self.state_dir,), secrets=True)
        whole = os.path.abspath(os.path.join(self.root, given))
        for root in (os.path.abspath(self.root), str(gate.root)):  # as it was given, perhaps through a link, and as it is
            if _within(whole, root):
                place = gate.root / os.path.relpath(whole, root)
                break
        else:
            drive = os.path.splitdrive(given)[0] or os.name != "nt"  # to Python 3.12 `/notes` is a whole path too, on whatever drive it is
            if not (drive and os.path.isabs(given) and self._wrote_path(path)):
                raise Not(f"{path} is outside this folder. The owner has to write its whole path themselves.")
            place = Path(whole)
            gate = Gate(place if place.is_dir() else place.parent, hidden=(self.state_dir,), secrets=True)
        real = gate.resolve(str(place.parent)) / place.name if place != gate.root else gate.root
        if os.path.lexists(real):
            real = gate.resolve(str(place))
        gate.check(real)
        if ".git" in (part.lower() for part in real.parts):
            raise Not("Git's own files are left alone.")
        return gate, real

    def _wrote_path(self, path: str) -> bool:
        """Whether the path stands in what the owner wrote as a whole one, and not as a piece of another."""
        def alike(text: str) -> str:
            return text.replace("\\", "/").lower()

        one = alike(path.strip().strip("\"'")).rstrip("/")
        forms = [one + "/"] if one.endswith(":") else [one, one + "/"]  # a drive alone is written with its slash
        return one not in ("", "~") and any(_stands(form, alike(text)) for form in forms for text in self.said)

    def _list_files(self, folder: str) -> str:
        gate, real = self._place(folder)
        if not real.is_dir():
            raise Not(f"{folder} is not a folder.")
        names = sorted(one.name + ("/" if one.is_dir(follow_symlinks=False) else "") for one in gate.entries(real) if one.name != ".git")
        return "\n".join(names[:LIST_MOST]) + (f"\n({len(names) - LIST_MOST} more)" if len(names) > LIST_MOST else "") or "(It is empty.)"

    def _bytes(self, path: str) -> tuple[Gate, Path, bytes]:
        gate, real = self._place(path)
        if not real.is_file():
            raise Not(f"There is no file {path}.")
        return gate, real, gate.read(real)

    def _read_file(self, path: str) -> str:
        _, real, data = self._bytes(path)
        text = _text(data, path).replace("\r\n", "\n")
        self.read[self._called(real)] = text
        return text[:READ_MOST] + (f"\n(cut here: {len(text) - READ_MOST:,} characters more)" if len(text) > READ_MOST else "") or "(It is empty.)"

    def _calculate(self, expression: str) -> str:
        return calculated(expression)

    # --- changes ---

    def _value(self, value: str) -> tuple[str, str]:
        """The value meant, and how it is shown."""
        kept = {name.upper(): name for name in private.names(self.state_dir)}
        if name := kept.get(value.strip().strip("[]").upper()):
            return private.values(self.state_dir, [name])[name], f"(the key {name} that abc keeps)"
        value = value.replace("\r\n", "\n").strip()  # a model puts a blank or a line's end around it
        if not value:
            raise Not("The value is empty. Ask the owner for it.")
        if len(value) < COPIED or any(_stands(value, text) for text in self.said):
            return value, shown(value) + (" as you wrote it" if len(value) >= HIDDEN else "")
        if (file := next((file for file, text in self.read.items() if _stands(value, text)), None)) is None:
            raise Not("That value does not stand like this in what the owner wrote. Copy it again, whole and letter for letter; when "
                      "it is not there at all, ask the owner for it.")
        whole = value.replace("\n", "\\n")
        return value, f"{whole} (from {file}, and not from what you wrote)"

    def _keep_key(self, name: str, value: str) -> Change:
        value, looks = self._value(value)
        given = private.parsed(value, name.strip())

        def make() -> str:
            short = private.too_short(private.keep(self.state_dir, given))
            if private.values(self.state_dir, list(given)) != given:
                raise Not(NOT_RIGHT.format(what=f"{name.strip()} in abc's store"))
            return " ".join(filter(None, (f"{name.strip()} is kept in abc's encrypted store. abc read it back: it is the same.", short)))

        there = name.strip().upper() in map(str.upper, private.names(self.state_dir))
        return Change(f"Keep {name.strip()} in abc's encrypted store" + (", in place of the one there" if there else ""),
                      (f"+ {name.strip()}={looks}",), "", make)

    def _put_in_env(self, path: str, name: str, value: str) -> Change:
        return self.in_env(path, name.strip(), *self._value(value))

    def in_env(self, path: str, name: str, value: str, looks: str) -> Change:
        """`name` set to `value` in an env file, the value shown as `looks`."""
        if not private.NAME.fullmatch(name):
            raise Not("A variable's name is letters, digits and _, and does not start with a digit.")
        gate, real = self._place(path)
        if real.is_dir():
            raise Not(f"{path} is a folder and not a file.")
        before = gate.read(real) if real.is_file() else None
        rows = _rows(_text(before, path)) if before is not None else []
        its = [one for one in _variables(rows) if one.name.upper() == name.upper()]
        at = next((one for one in reversed(its) if one.name == name), None)  # the last one is the one that counts
        line, ends, old = f"{name}={_quoted(value)}", _ends(rows), ()
        if at is None:
            if rows and not rows[-1].endswith("\n"):
                rows[-1] += ends
            rows.append(line + ends)
        else:
            stood = "".join(rows[at.first:at.last + 1]).replace("\r\n", "\n")
            if len(there := private.variables(stood)) != 1:
                raise Not(f"abc cannot tell where the value of {name} ends in {path}. The owner has to change it there.")
            old = (f"- {name}={shown(there[name])}",)
            last = rows[at.last]
            line = at.begins + line + at.note
            rows[at.first:at.last + 1] = [line + last[len(last.rstrip("\r\n")):]]
        if private.variables(line) != {name: value}:
            raise Not("This value cannot be written into an env file so that it reads back the same.")
        after = _encoded("".join(rows), before)
        where = self._called(real)
        twice = f"{name} stands in it more than once. Only the last one, which counts, is changed." if [one.name for one in its].count(name) > 1 else ""
        alike = next((f"It also has {one.name}, which is the same name to Windows." for one in its if one.name != name), "")
        return Change(f"{'Make' if before is None else 'Change'} {where}", (*old, f"+ {name}={looks}"),
                      " ".join(filter(None, (twice, alike, SEEN if len(value) >= COPIED else "", _in_git(real)))),
                      lambda: _write(gate, real, before, after) or f"{name} is in {where}. {AS_GIVEN}")

    def _set_windows_variable(self, name: str, value: str) -> Change:
        name = name.strip()
        if sys.platform != "win32":
            raise Not("This is only for Windows.")
        if not private.NAME.fullmatch(name) or name.upper() in WINDOWS_OWN:
            raise Not(f"{name} is not a variable abc sets.")
        value, looks = self._value(value)
        if re.search("[\r\n\0]", value):
            raise Not("A Windows variable holds one line.")
        import winreg

        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, VARIABLES) as here:
            try:
                had = str(winreg.QueryValueEx(here, name)[0])
            except FileNotFoundError:
                had = None

        def make() -> str:
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, VARIABLES) as here:
                winreg.SetValueEx(here, name, 0, winreg.REG_SZ, value)
                if winreg.QueryValueEx(here, name)[0] != value:
                    raise Not(NOT_RIGHT.format(what=f"the Windows variable {name}"))
            _tell_windows()
            return f"{name} is set for this Windows account. abc read it back: it is the same. Programs started from now on have it."

        return Change(f"Set the Windows variable {name}", (*((f"- {name}={shown(had)}",) if had is not None else ()), f"+ {name}={looks}"),
                      "Every program and every agent you start from now on can read it. A key that is only kept in abc is seen by none.", make)

    def _change_text(self, path: str, old: str, new: str) -> Change:
        gate, real, before = self._bytes(path)
        text = _text(before, path)
        now, old, new = text.replace("\r\n", "\n"), old.replace("\r\n", "\n"), new.replace("\r\n", "\n")
        if (times := now.count(old) if old else 0) != 1:
            raise Not(f"The old text stands {times} times in {path}. Read the file and give a piece that stands there once, exactly.")
        if old == new:
            raise Not("The old and the new text are the same.")
        at = now.index(old)
        then = now[:at] + new + now[at + len(old):]
        if ENV_FILE.search(real.name.lower()):
            self._only_taken_out(_settings(now), _settings(then))
        _sound(real.name, now, then, at, old, new)
        breaks = [match.start() - number for number, match in enumerate(re.finditer("\r\n", text))]  # where they stand in `now`
        first, last = (one + bisect_left(breaks, one) for one in (at, at + len(old)))  # and the piece in `text`
        after = _encoded(text[:first] + new.replace("\n", _ends(_rows(text))) + text[last:], before)
        secret = is_secret(real.parts[1:])  # then the lines around it may be keys
        where = self._called(real)
        return Change(f"Change {where}", tuple(_difference(now, then, 0 if secret else 1)), _in_git(real) if secret else "",
                      lambda: _write(gate, real, before, after) or f"{where} is changed. {AS_SHOWN}")

    def _new_file(self, path: str, text: str) -> Change:
        gate, real = self._place(path)
        if ENV_FILE.search(real.name.lower()):
            raise Not("An env file is made and changed with put_in_env, one variable at a time.")
        if real.exists():
            raise Not(f"{path} is there already. Use change_text.")
        if (reads := READS.get(real.suffix.lower())) is not None:
            _readable(real.name, reads, text)
        after, where = _encoded(text, None), self._called(real)
        return Change(f"Make {where}", tuple(f"+ {line}" for line in text.split("\n")), _in_git(real) if is_secret(real.parts[1:]) else "",
                      lambda: _write(gate, real, None, after) or f"{where} is made. {AS_SHOWN}")

    def _only_taken_out(self, before: list[tuple[str, str]], after: list[tuple[str, str]]) -> None:
        """A piece of text in an env file may take out a variable that the owner named, and set none: a small model that wants
        `DEBUG=false` replaces `DEBUG=` by it, and leaves `DEBUG=false=true`."""
        gone = {name for name, _ in before} - {name for name, _ in after}
        if [one for one in before if one[0] not in gone] != after:
            raise Not("To add a variable to an env file or to set its value, use put_in_env.")
        if others := [name for name in gone if not any(re.search(rf"(?<!\w){name}(?!\w)", text) for text in self.said)]:
            raise Not(f"That would take {', '.join(sorted(others))} out, which the owner did not ask for. To set a value, use put_in_env.")

    def _called(self, real: Path) -> str:
        root = Gate(self.root).root
        return real.relative_to(root).as_posix() if root in real.parents else str(real)


# --- paths and values ------------------------------------------------------------------------------------------------

def _word(name: str, given: Any) -> str:
    """What the model gave as a text, also where it gave JSON's `true` or a number."""
    if isinstance(given, list | dict):
        raise Not(f"Give {name} as one text.")
    return given if isinstance(given, str) else json.dumps(given)


def _within(path: str, root: str) -> bool:
    path, root = os.path.normcase(path), os.path.normcase(root)
    return path == root or path.startswith(os.path.join(root, ""))


def _stands(value: str, text: str) -> bool:
    """Whether the value stands in the text as a whole one: a key without its end does not."""
    text, at = text.replace("\r\n", "\n"), -1
    while (at := text.find(value, at + 1)) >= 0:
        before, after = text[at - 1:at] if at else "", text[at + len(value):]
        if before + after[:1] in AROUND or (not before or before.isspace() or before in "=:") and re.match(r"[.,;)]*(?:\s|$)", after):
            return True
    return False


# --- how a value and a change look -----------------------------------------------------------------------------------

def shown(value: str) -> str:
    """A value as the owner sees it: a short one whole, of any other enough to know which it is."""
    if len(value) < HIDDEN:
        return value
    ends = ("", "") if "\n" in value else (value[:3], value[-2:])
    return f"{ends[0]}•••••{ends[1]} ({len(value)} characters)"


def _difference(before: str, after: str, around: int) -> Iterator[str]:
    for line in list(difflib.unified_diff(before.split("\n"), after.split("\n"), lineterm="", n=around))[2:]:
        if not line.startswith("@@"):
            yield f"{line[0]} {line[1:]}"


# --- env files and writing -------------------------------------------------------------------------------------------

def _text(data: bytes, path: str) -> str:
    try:
        text = data.decode("utf-8").removeprefix(BOM)
    except UnicodeDecodeError:
        raise Not(f"{path} is not a text file in UTF-8.") from None
    if "\0" in text:
        raise Not(f"{path} is not a text file.")
    return text


def _encoded(text: str, before: bytes | None) -> bytes:
    """The bytes for a file that held `before`: with the sign at its start, when there was one."""
    if "\0" in text:
        raise Not("The text holds a character that no text file has.")
    try:
        return ((BOM if before and before.startswith(BOM.encode()) else "") + text).encode("utf-8")
    except UnicodeEncodeError:
        raise Not("The text holds a character that cannot be written.") from None


def _rows(text: str) -> list[str]:
    """The lines of a text, each with the end it has."""
    if re.search(r"\r(?!\n)", text):
        raise Not("Its lines end in a way abc does not write. An editor can save it with the usual line ends.")
    return re.findall(r"[^\n]*\n|[^\n]+", text)


def _ends(rows: list[str]) -> str:
    """How most of the lines end."""
    return "\r\n" if 2 * sum(row.endswith("\r\n") for row in rows) > sum(row.endswith("\n") for row in rows) else "\n"


@dataclass(frozen=True)
class _Variable:
    name: str
    first: int  # its lines
    last: int
    begins: str  # what stands before the name: blanks, `export`
    note: str  # what stands after the value: blanks, a comment


def _variables(rows: list[str]) -> Iterator[_Variable]:
    """The variables of an env file, also of one with lines that are none. Where a value ends is told as `private.variables`
    tells it, which reads the value: one between quotes may go on over several lines."""
    at = 0
    while at < len(rows):
        match = re.match(r"(\s*(?:export\s+)?)(" + private.NAME.pattern + r")\s*=", rows[at])
        first, last = at, at
        at += 1
        if match is None:
            continue
        given = rows[first][match.end():]
        note = found[0] if (found := re.search(r"\s+#.*", given.rstrip())) else ""
        rest = given.lstrip(" \t")
        if (sign := rest[:1]) in private.CLOSED:
            while (whole := private.CLOSED[sign].match(rest)) is None and last + 1 < len(rows):
                last += 1
                rest += rows[last]
            if whole is None or re.fullmatch(r"\s*(#.*)?\s*", rest[whole.end():]) is None:
                last = first  # a quote that is only a part of the value: it reaches no further than its line
            else:
                note = rest[whole.end():].rstrip()
        at = last + 1
        yield _Variable(match[2], first, last, match[1], note)


def _settings(text: str) -> list[tuple[str, str]]:
    """The variables of an env file, each with its lines."""
    rows = re.findall(r"[^\n]*\n|[^\n]+", text)
    return [(one.name, "".join(rows[one.first:one.last + 1]).rstrip("\n")) for one in _variables(rows)]


def names_in(text: str) -> list[str]:
    return [name for name, _ in _settings(text)]


def _sound(name: str, before: str, after: str, at: int, old: str, new: str) -> None:
    """Refuses a change that a small model gets wrong in a way that can be told without knowing what was meant."""
    def runs_on(left: str, right: str) -> bool:
        return re.fullmatch(r"\w\w", left[-1:] + right[:1]) is not None

    ahead, behind = before[:at], before[at + len(old):]
    if runs_on(new or ahead, behind) and not runs_on(old, behind) or new and runs_on(ahead, new) and not runs_on(ahead, old):
        raise Not("The new text would run into what stands beside it. Give the whole line as the old text, and the whole new line.")
    if (reads := READS.get(Path(name).suffix.lower())) is None:
        return
    try:
        reads(before)
    except (ValueError, RecursionError):
        return  # not one a program reads in this way, such as JSON with comments
    _readable(name, reads, after)


READS: dict[str, Callable[[str], Any]] = {".json": json.loads, ".toml": tomllib.loads}


def _readable(name: str, reads: Callable[[str], Any], text: str) -> None:
    try:
        reads(text)
    except (ValueError, RecursionError) as exc:
        raise Not(f"{name} could not be read after that ({exc}). Look at it again, and give the whole line.") from None


def _quoted(value: str) -> str:
    """The value as an env file has it. What the programs that read one take in different ways is refused: `$`, `\\` and quotes
    between double quotes, and two `\\`, or one before the closing quote: for some the value then goes on into the next line."""
    if re.fullmatch(r"[\w./:@+=,~%-]+", value):
        return value
    if "'" not in value and "\n" not in value and not value.endswith("\\") and "\\\\" not in value:
        return f"'{value}'"
    if re.search(r'[$`\\"]', value):
        raise Not("Programs read this value from an env file in different ways, because of the signs in it (a quote or a line's end "
                  "together with $, ` or \\, or a \\ that is doubled or at its end). So abc does not write it.")
    return '"' + value.replace("\n", "\\n") + '"'


def _in_git(real: Path) -> str:
    """What to say when Git would take the file into the next commit."""
    try:
        told = subprocess.run(["git", "-C", str(real.parent), "check-ignore", "-q", "--", real.name], capture_output=True, timeout=5,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).returncode
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return f"Git does not ignore {real.name}: the next commit could take it along." if told == 1 else ""


def _write(gate: Gate, real: Path, before: bytes | None, after: bytes) -> None:
    """Puts `after` in the file's place in one step, when it still holds `before`."""
    try:
        if (gate.read(real) if real.is_file() else None) != before:
            raise Not("The file changed meanwhile, so nothing was written. Read it again.")
        handle, temp = tempfile.mkstemp(prefix=f".{real.name}.", suffix=".tmp", dir=real.parent)
        try:
            with os.fdopen(handle, "wb") as opened:
                gate.check(final_path(handle) or Path(os.path.realpath(temp)))  # the folder may be a link to another place by now
                opened.write(after)
            os.replace(temp, real)
        except BaseException:
            Path(temp).unlink(missing_ok=True)
            raise
        now = gate.read(real)
    except Refused as exc:
        raise Not(f"{real.name} was not written, or cannot be read back: {exc}.") from None
    if now != after:
        raise Not(NOT_RIGHT.format(what=real.name))


def _tell_windows() -> None:
    """Open programs, Explorer first, read the variables anew, so that what they start has the new one."""
    import ctypes

    ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x001A, 0, "Environment", 0x0002, 1000, None)


# --- sums -----------------------------------------------------------------------------------------------------------

_SIGNS: dict[type[ast.AST], Callable[..., Any]] = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv, ast.Mod: operator.mod,
    ast.FloorDiv: operator.floordiv, ast.Pow: operator.pow, ast.USub: operator.neg, ast.UAdd: operator.pos}


def calculated(expression: str) -> str:
    text = re.sub(r"(?<=\d),(?=\d{3}\b)", "", expression).replace("×", "*").replace("÷", "/").replace("^", "**")
    if re.search(r"[\d)%]\s*[+-]\s*\d+(?:\.\d+)?\s*%(?!\s*[*/\d(])", text):  # 4200 - 15%: of what, a sum does not say
        raise Not("Write what the percent are of: 4200 - 0.15*4200.")
    text = re.sub(r"(\d+(?:\.\d+)?)\s*%(?!\s*[\d(])", r"(\1/100)", text)

    def work(node: ast.AST) -> Any:
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            return node.value
        if isinstance(node, ast.UnaryOp) and type(node.op) in _SIGNS:
            return _SIGNS[type(node.op)](work(node.operand))
        if isinstance(node, ast.BinOp) and type(node.op) in _SIGNS:
            left, right = work(node.left), work(node.right)
            if isinstance(node.op, ast.Pow) and (abs(right) > 100 or abs(left) > 1e6):
                raise ValueError
            return _SIGNS[type(node.op)](left, right)
        raise ValueError

    try:
        result = work(ast.parse(text.strip(), mode="eval").body)
        if isinstance(result, int):
            return str(result)
        if isinstance(result, float) and math.isfinite(result):
            return f"{round(result, 10):.15g}"
    except (ValueError, SyntaxError, ArithmeticError, TypeError, RecursionError):
        pass
    raise Not("That is no sum, or its result is too big. Give numbers with + - * / and brackets.")

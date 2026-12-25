"""The map (`abc.md`) and the contracts (`STAGE.md` in each stage's folder), read whole before anything runs: every fault is
said at once.

    1. collect/: run `python fetch.py` with SHOP_TOKEN
    2. sort/: read, small
    3. report/: writing, check, stop for me

A stage is a plain command, or a kind of job as `abc agent` has them. Its contract says under "What comes in" and "What goes
out" which files, in backticks and from the stage's folder, and under "Done when" which commands must pass (run `...`). All
the rest of it is for the agent."""

from __future__ import annotations

import glob
import os
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from agent_bridge.chat.contract import OrchestratorError
from agent_bridge.pick import KINDS, SIZES

MAP, CONTRACT = "abc.md", "STAGE.md"
FOLDER = ".abc-run"  # beside the map: how far its runs came (`state.py`)
MOST = 200_000  # characters of a map or a contract
COMES_IN = ("what comes in", "inputs", "input")
GOES_OUT = ("what goes out", "outputs", "output")
DONE = ("done when", "check", "checks")

_ITEM = re.compile(r" {0,3}(\d+)[.)]\s+(.*)")
_STAGE = re.compile(r"(`[^`]+`|[^:`]+?)\s*:(?![\\/])\s*(.*)")
_HEADING = re.compile(r" {0,3}#{1,6}\s+(.+?)\s*#*\s*")
_RUN = re.compile(r"run\s+`([^`]+)`(.*)", re.IGNORECASE)
_WITH = re.compile(r"\bwith\s+([A-Za-z_]\w*(?:\s+and\s+[A-Za-z_]\w*)*)")
_TOP = re.compile(r"\bfrom\s+the\s+top\b", re.IGNORECASE)
_WORDS = (f"a stage's words are: run `COMMAND` (with KEY, from the top), or a kind of job ({', '.join(KINDS)}) with a size "
          f"({', '.join(SIZES)}) and model NAME; and check, stop")


class PlanError(OrchestratorError):
    """What is wrong with a map or its contracts, one line each. Fit to show."""


@dataclass(frozen=True)
class Stage:
    number: int
    name: str  # its folder, as the map names it
    folder: Path
    line: str  # its words in the map
    top_folder: Path  # the map's
    command: str = ""  # of a stage that is plain code; else it is an agent's
    keys: tuple[str, ...] = ()
    top: bool = False  # the command runs in the map's folder, not in the stage's
    kind: str = ""
    size: str = "normal"
    model: str | None = None
    check: bool = False
    stop: bool = False
    contract: str = ""
    takes: tuple[str, ...] = ()  # as the contract writes them, from its folder; also a folder or a pattern
    gives: tuple[str, ...] = ()
    tests: tuple[str, ...] = ()

    @property
    def path(self) -> Path:
        return self.folder / CONTRACT


@dataclass(frozen=True)
class Plan:
    folder: Path
    title: str
    stages: tuple[Stage, ...]

    @property
    def path(self) -> Path:
        return self.folder / MAP

    def stage(self, word: str) -> Stage:
        """The stage of this number or folder."""
        wanted = word.strip().rstrip("/\\").lower()
        for one in self.stages:
            if wanted in (str(one.number), one.name.lower()):
                return one
        raise PlanError(f"{MAP} has no stage {word!r}. It has: {', '.join(f'{one.number} {one.name}' for one in self.stages)}.")


def read(folder: str | os.PathLike[str]) -> Plan:
    """The plan of a folder. Raises `PlanError` with every fault found."""
    top = Path(os.path.abspath(folder))  # by the name it was given: abc's jobs are held to the window's folder by that too
    text, faults, stages = _text(top / MAP), [], []
    title = next((heading[1] for line in _lines(text) if (heading := _HEADING.fullmatch(line))), top.name)
    items = [item for line in _lines(text) if (item := _ITEM.fullmatch(line))]
    if not items:
        raise PlanError(f"{top / MAP} lists no stages. {_WORDS[0].upper()}{_WORDS[1:]}.\nFor example:\n1. sort/: read, small")
    written = [int(item[1]) for item in items]
    if written != list(range(1, len(items) + 1)) and set(written) != {1}:  # `1.` before each is Markdown's own way to count
        faults.append(f"{MAP}: its stages are numbered {', '.join(map(str, written))}. Number them 1 to {len(items)}.")
    for number, item in enumerate(items, 1):
        try:
            stages.append(_stage(top, number, item[2].strip()))
        except PlanError as exc:
            faults += str(exc).split("\n")
    seen: dict[str, int] = {}
    for one in stages:
        if (first := seen.setdefault(os.path.normcase(one.folder), one.number)) != one.number:
            faults.append(f"{MAP}, stages {first} and {one.number}: both are {one.name}/. Give each a folder of its own.")
        faults += [f"{MAP}, stages {other.number} and {one.number}: {one.name}/ lies inside {other.name}/, where another agent writes. Give each a folder of its own."
                   for other in stages if other.folder != one.folder and _within(one.folder, other.folder)]
    if faults:
        raise PlanError("\n".join(faults))
    return Plan(top, title, tuple(stages))


def _text(path: Path) -> str:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        why = "is not there" if isinstance(exc, FileNotFoundError) else "is not UTF-8 text" if isinstance(exc, UnicodeError) else f"could not be read ({exc.strerror})"
        raise PlanError(f"{path} {why}.") from exc
    if len(text) > MOST:
        raise PlanError(f"{path} has {len(text):,} characters; the most is {MOST:,}.")
    return text


def _lines(text: str) -> Iterator[str]:
    """The lines outside code fences."""
    fence = ""
    for line in text.splitlines():
        mark = line.strip()[:3]
        if fence:
            fence = "" if mark == fence else fence
        elif mark in ("```", "~~~"):
            fence = mark
        else:
            yield line


def _stage(top: Path, number: int, text: str) -> Stage:
    where = f"{MAP}, stage {number}"
    if (found := _STAGE.fullmatch(text)) is None:
        raise PlanError(f"{where}: {text[:80]!r} is not FOLDER/: WORDS, as in 2. sort/: read, small")
    name = found[1].strip("`").strip().replace("\\", "/").rstrip("/").removeprefix("./")
    folder = Path(os.path.abspath(top / name))
    if not name or folder == top or not (_within(folder, top) and _real(folder, top)) or _within(folder, top / FOLDER):
        raise PlanError(f"{where}: {found[1]} is not a folder inside {top}.")
    if not folder.is_dir():
        raise PlanError(f"{where}: there is no folder {name}/ in {top}.")
    faults: list[str] = []
    given: dict[str, object] = {}
    for word in re.findall(r"(?:`[^`]*`|[^,`])+", found[2]):
        _word(word.strip().rstrip("."), given, faults)
    if not given.get("command") and "kind" not in given:
        faults.append(_WORDS)
    if given.get("command") and (more := [one for one in ("kind", "size", "model") if one in given]):
        faults.append(f"a stage that runs a command has no agent, so {', '.join(str(given[one]) for one in more)} means nothing there")
    contract = ""
    try:
        contract = _text(folder / CONTRACT) if (folder / CONTRACT).exists() or not given.get("command") else ""
    except PlanError as exc:
        faults.append(str(exc))
    parts = _parts(contract)
    takes, gives = (tuple(_files(parts[part])) for part in ("in", "out"))
    stage = Stage(number, name, folder, found[2].strip(), top, contract=contract, takes=takes, gives=gives,
                  tests=tuple(dict.fromkeys(_run[1].strip() for _run in re.finditer(r"\brun\s+`([^`]+)`", parts["done"], re.IGNORECASE))), **given)  # type: ignore[arg-type]
    if stage.check and not contract:
        faults.append(f"check needs {name}/{CONTRACT}, which says what the result is held against")
    if contract and not stage.command and not gives:
        faults.append(f"{name}/{CONTRACT} names no file in backticks under \"What goes out\", so abc could not tell when it is done")
    faults += [f"{name}/{CONTRACT}: {one} lies outside {top}" for one in takes if not _real(folder / _base(one), top)]
    home, called = (top, str(top)) if stage.command else (folder, f"{name}/, the only folder its agent writes in")
    faults += [f"{name}/{CONTRACT}: {one} goes out, but lies outside {called}" for one in gives if not _real(folder / _base(one), home)]
    if faults:
        raise PlanError("\n".join(f"{where}: {fault}." for fault in faults))
    return stage


def _word(word: str, given: dict[str, object], faults: list[str]) -> None:
    low = " ".join(word.lower().split())
    if (run := _RUN.fullmatch(word)) is not None and "command" not in given:
        given["command"] = run[1].strip()
        rest = run[2]
        if (keys := _WITH.search(rest)) is not None:
            given["keys"], rest = tuple(re.split(r"\s+and\s+", keys[1])), rest.replace(keys[0], "", 1)
        if (at_top := _TOP.search(rest)) is not None:
            given["top"], rest = True, rest.replace(at_top[0], "", 1)
        if rest.strip():
            faults.append(f"{rest.strip()!r} after the command is not known: with KEY and from the top are")
    elif low in KINDS and "kind" not in given:
        given["kind"] = low
    elif low in SIZES and "size" not in given:
        given["size"] = low
    elif low.startswith("model ") and "model" not in given:
        given["model"] = word.split(None, 1)[1].strip("` ")
    elif low == "check":
        given["check"] = True
    elif re.fullmatch(r"stop(?: (?:for|here|after).*)?", low):
        given["stop"] = True
    else:
        faults.append(f"{word!r} is not known, or stands there twice. {_WORDS[0].upper()}{_WORDS[1:]}" if word else "a word is missing between two commas")


def _parts(contract: str) -> dict[str, str]:
    """The text under each heading that abc reads itself. A smaller heading under one of them still belongs to it."""
    parts: dict[str, list[str]] = {"in": [], "out": [], "done": []}
    part, level = "", 0
    for line in _lines(contract):
        if (heading := _HEADING.fullmatch(line)) is not None:
            depth, name = len(line.lstrip()) - len(line.lstrip().lstrip("#")), heading[1].strip(":").lower()
            known = next((key for key, names in (("in", COMES_IN), ("out", GOES_OUT), ("done", DONE)) if name in names), "")
            if known or depth <= level:
                part, level = known, depth
        elif part:
            parts[part].append(line)
    return {key: "\n".join(lines) for key, lines in parts.items()}


def _files(text: str) -> Iterator[str]:
    """What in backticks is a file, a folder or a pattern of files: it has a slash, or an ending."""
    for one in dict.fromkeys(re.findall(r"`([^`\n]+)`", text)):
        if re.search(r"[\\/]|\.\w{1,10}$", one) and "://" not in one:
            yield one.strip()


def _base(one: str) -> str:
    """The part of a pattern before its first sign, which tells where all it can name lies, as nothing after that goes up."""
    if not glob.has_magic(one):
        return one
    before, after = re.match(r"([^*?\[]*)(.*)", one, re.DOTALL).groups()  # type: ignore[union-attr]
    return os.sep if ".." in re.split(r"[\\/]", after) else os.path.dirname(before) or "."


def _within(path: Path, top: Path) -> bool:
    here, there = os.path.normcase(top), os.path.normcase(path)
    return there == here or there.startswith(os.path.join(here, ""))


def _real(path: Path, top: Path) -> bool:
    """Whether `path` lies in `top` once links are followed."""
    return _within(Path(os.path.realpath(path)), Path(os.path.realpath(top)))


def split(line: str) -> list[str]:
    """The words of a command as they stand: parted by spaces, but inside quotes. No other sign means anything, so a Windows
    path stays whole. None at all when a quote is not closed."""
    if re.fullmatch(r"""(?:"[^"]*"|'[^']*'|[^"'])*""", line) is None:
        return []
    return [re.sub(r""""([^"]*)"|'([^']*)'""", lambda at: at[1] or at[2] or "", word) for word in re.findall(r"""(?:"[^"]*"|'[^']*'|[^\s"'])+""", line)]


def found(stage: Stage, named: str) -> list[Path]:
    """The files one line of a contract names, as they are now: a folder's are all in it. One that a link leads to outside the
    map's folder is none: what comes in is read without a question."""
    places = glob.glob(os.path.join(glob.escape(str(stage.folder)), named), recursive=True) if glob.has_magic(named) else [stage.folder / named]
    files: list[Path] = []
    for place in map(Path, places):
        if place.is_dir():
            files += (one for one in place.rglob("*") if one.is_file())
        elif place.is_file():
            files.append(place)
    return sorted(file for file in set(files) if _real(file, stage.top_folder))

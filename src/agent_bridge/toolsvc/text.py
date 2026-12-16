"""Lines of text as the tools show them: numbered, cut to a budget, searched, and the definitions in them.

Lines are counted at `\\n` only, from 1, and a `\\r` at a line's end is not shown, so a line number here is the
same in `inspect`, `recall` and the note of a shortened command output. Text is gone through line by line
(`iter_lines`), never split into a list of every line, so a huge file costs its own size and no more. A search keeps
the numbers of the first `limit` matches only, and counts the rest. A regular-expression search runs in the search
worker (`searcher.py`), stopped at its deadline; a plain-text search runs here. No file, no process of its own.
"""

from __future__ import annotations

import re
import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field

from agent_bridge.toolsvc.searcher import Searcher, TooLong, Unavailable

LINE_CHARS = 2000  # `inspect` shows a longer line cut, with the count of what was left out of it; `recall` whole
SCAN_CHARS = 4 * 1024 * 1024  # a search looks at this much of each line: all of any line abc stores whole
DEFAULT_LINES = 500  # a read with no end shows at most this many lines
SYMBOL_LINES = 1500  # a definition longer than this is cut, and says so
SEARCH_SECONDS = 5.0  # one search request, all its files together, may take this long
CHUNK_CHARS = 4 * 1024 * 1024  # lines go to the search worker in parts of about this size
DEF_LINE_CHARS = 300  # a definition is looked for in this much of a line
MAX_PATTERN_CHARS = 1000  # a longer regular expression is refused before it goes anywhere
MAX_SYMBOL_PARTS = 32  # the work is bounded by `find_symbol`'s sets, not by this
MAX_SYMBOL_DEFS = 200  # the definitions whose extent one lookup works out, at most

__all__ = ["TooLong", "Unavailable"]


def too_long(exc: TooLong) -> str:
    """What a search that ran out of time says."""
    said = str(exc) or "search took too long"
    return f"{said} (the limit is {SEARCH_SECONDS:g}s); use a simpler pattern or a narrower path"


def iter_lines(text: str) -> Iterator[str]:
    """The lines of `text`, one by one."""
    start = 0
    end = len(text)
    while start < end:
        stop = text.find("\n", start)
        if stop < 0:
            stop = end
        line = text[start:stop]
        yield line[:-1] if line.endswith("\r") else line
        start = stop + 1


def count_lines(text: str) -> int:
    return text.count("\n") + (1 if text and not text.endswith("\n") else 0)


def split_lines(text: str) -> list[str]:
    """Every line as a list: only for text already known to be small (a definition's file)."""
    return list(iter_lines(text))


def line_of(text: str, index: int) -> int:
    """The number of the line holding character `index` of `text`."""
    return text.count("\n", 0, max(0, index)) + 1


def clip(line: str, width: int | None = LINE_CHARS, n: int | None = None, col: int = 1) -> str:
    """`line` (which starts at character `col` of line `n`) cut at `width` characters, saying how many more there
    are and, given `n`, how to ask for them."""
    if width is None or len(line) <= width:
        return line
    rest = f"{len(line) - width:,} more characters on this line"
    if n is not None:
        rest += f"; ask with start={n}, end={n}, col={col + width}"
    return f"{line[:width]} …[{rest}]"


def from_col(n: int, line: str, col: int, width: int | None) -> str:
    """Line `n` shown from character `col` (1-based), cut at `width`."""
    if col <= 1:
        return clip(line, width, n)
    return f"…[from character {col:,}] {clip(line[col - 1:], width, n, col)}"


class Budget:
    """What is left of the characters one call may return."""

    def __init__(self, chars: int) -> None:
        self.left = chars
        self.reached = False  # something was left out because the budget ran out

    def take(self, text: str) -> bool:
        need = len(text) + 1
        if need > self.left:
            self.reached = True
            return False
        self.left -= need
        return True


@dataclass
class Shown:
    lines: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    asked: int = 0  # characters of what the request selected, before any cut
    cut: bool = False


def show_range(lines: Iterable[str], total: int, start: int | None, end: int | None, budget: Budget,
               width: int | None = LINE_CHARS, numbered_from: int = 1, col: int | None = None
               ) -> tuple[Shown, int, int]:
    """Lines `start` to `end` (1-based, inclusive; a negative start counts from the end) of `lines` (all `total` of
    them; the first one given is line `numbered_from`), numbered, within the budget, each from character `col`
    and cut at `width` characters (None: whole); a cut line says how to ask for the rest. Returns what is shown,
    and the first and last line of the range asked for (0, 0 for no lines). Raises ValueError for a range that
    holds no line."""
    col = col or 1
    if start is not None and start < 0:
        start = max(1, total + start + 1)
    first = 1 if start is None or start == 0 else start
    if total == 0:
        return Shown(notes=["(empty)"]), 0, 0
    if first > total:
        raise ValueError(f"start={first} is past the end: there are {total:,} lines")
    last = min(total, end if end is not None else first + DEFAULT_LINES - 1)
    if last < first:
        raise ValueError(f"end={end} is before start={first}")
    shown = Shown()
    n = 0
    stopped = 0
    for n, line in enumerate(lines, numbered_from):
        if n < first:
            continue
        if n > last:
            break
        shown.asked += len(line) + 1
        if stopped:
            continue
        row = f"{n}: {from_col(n, line, col, width)}"
        if not budget.take(row):
            if not shown.lines and budget.left > 200:  # one line longer than the whole budget: its start
                row = f"{n}: {from_col(n, line, col, budget.left - 200)}"
                budget.take(row)
                shown.lines.append(row)
                stopped = n + 1
            else:
                stopped = n
            continue
        shown.lines.append(row)
    if stopped and stopped <= last:
        shown.cut = True
        shown.notes.append(f"[lines {stopped}-{last} left out to keep this result small; ask with start={stopped}]")
    if last < total and end is None:
        shown.cut = True
        shown.notes.append(f"[lines {last + 1}-{total} not shown; ask with start={last + 1}]")
    return shown, first, last


class Matcher:
    """What a search looks for: a fixed text, found here, or a regular expression, compiled and run by the search
    worker only, never in the server, and at most `MAX_PATTERN_CHARS` long."""

    def __init__(self, find: str, regex: bool, searcher: Searcher | None) -> None:
        self.find = find
        self.regex = regex
        self.searcher = searcher
        self.columns: dict[int, int] = {}  # line number of each hit kept: the character its first match starts at
        if regex:
            if len(find) > MAX_PATTERN_CHARS:
                raise ValueError(f"a regular expression is at most {MAX_PATTERN_CHARS:,} characters; this one has "
                                 f"{len(find):,}")
            if searcher is None:
                raise ValueError("regular expressions are not searched here")

    def _worker(self, text: str, base: int, limit: int, deadline: float) -> tuple[list[int], int]:
        assert self.searcher is not None
        found, count = self.searcher.search(self.find, text, base, limit, deadline)
        for n, col in found:
            self.columns[n] = col
        return [n for n, _ in found], count

    def scan(self, lines: Iterable[str], limit: int, deadline: float) -> tuple[list[int], int]:
        """The numbers of the first `limit` matching lines, and how many lines match (the column of each kept hit
        in `columns`). Raises TooLong."""
        hits: list[int] = []
        total = 0
        if not self.regex:
            needle = self.find
            for n, line in enumerate(lines, 1):
                if not n % 65536 and time.monotonic() > deadline:
                    raise TooLong("search took too long")
                at = line.find(needle, 0, SCAN_CHARS)
                if at >= 0:
                    total += 1
                    if len(hits) < limit:
                        hits.append(n)
                        self.columns[n] = at + 1
            return hits, total
        assert self.searcher is not None
        part: list[str] = []
        size = 0
        base = 1
        for n, line in enumerate(lines, 1):
            part.append(line[:SCAN_CHARS])
            size += min(len(line), SCAN_CHARS) + 1
            if size >= CHUNK_CHARS:
                found, count = self._worker("\n".join(part), base, max(0, limit - len(hits)), deadline)
                hits += found
                total += count
                base, part, size = n + 1, [], 0
        if part:
            found, count = self._worker("\n".join(part), base, max(0, limit - len(hits)), deadline)
            hits += found
            total += count
        return hits, total


    def scan_text(self, text: str, limit: int, deadline: float) -> tuple[list[int], int]:
        """`scan` over a whole text in memory, fast: a fixed text is found by jumping from match to match, never
        line by line, and a regular expression goes to the worker in parts cut at line ends."""
        if self.regex:
            assert self.searcher is not None
            hits: list[int] = []
            total = 0
            if not text:
                return hits, total
            end = len(text) - 1 if text.endswith("\n") else len(text)  # a final newline starts no line
            base = 1
            pos = 0
            while True:
                stop = end if pos + CHUNK_CHARS >= end else text.rfind("\n", pos, pos + CHUNK_CHARS)
                if stop < pos:  # one line longer than a part
                    stop = text.find("\n", pos + CHUNK_CHARS)
                    stop = end if stop < 0 or stop > end else stop
                part = text[pos:stop]
                found, count = self._worker(part, base, max(0, limit - len(hits)), deadline)
                hits += found
                total += count
                if stop >= end:
                    return hits, total
                base += part.count("\n") + 1
                pos = stop + 1
        needle = self.find
        if "\n" in needle:
            return [], 0
        if not needle:
            total = count_lines(text)
            hits = list(range(1, min(limit, total) + 1))
            self.columns.update((n, 1) for n in hits)
            return hits, total
        hits = []
        total = 0
        line_no, line_start, pos = 1, 0, 0
        while True:
            at = text.find(needle, pos)
            if at < 0:
                return hits, total
            if not total % 4096 and time.monotonic() > deadline:
                raise TooLong("search took too long")
            line_no += text.count("\n", line_start, at)
            line_start = text.rfind("\n", 0, at) + 1
            line_end = text.find("\n", at)
            line_end = len(text) if line_end < 0 else line_end
            # A line is read without the `\r` that ends it (`iter_lines`), as `scan` reads it: a match that takes it
            # in is no match, nor is any later one on the line, which would end later still.
            content_end = line_end - 1 if line_end > line_start and text[line_end - 1] == "\r" else line_end
            if at + len(needle) <= min(content_end, line_start + SCAN_CHARS):
                total += 1
                if len(hits) < limit:
                    hits.append(line_no)
                    self.columns[line_no] = at - line_start + 1
            line_no += 1
            line_start = pos = line_end + 1


def blocks(lines: Iterable[str], hits: list[int], context: int, width: int | None = LINE_CHARS,
           numbered_from: int = 1, room: int | None = None, columns: dict[int, int] | None = None) -> list[str]:
    """The matched lines (`12: `) with `context` lines around them (`11- `), runs that touch merged, `--` between.
    `hits` is sorted and short (a search's limit); `lines` is gone through once. With `room`, no row is longer than
    it and rows stop once they hold that many characters, so what is built stays near what can be returned. A
    match (its column in `columns`) beyond what a row would show is shown from a little before it, and its
    column is named."""
    if not hits:
        return []
    wanted: set[int] = set()
    for hit in hits:
        wanted.update(range(max(1, hit - context), hit + context + 1))
    hit_set = set(hits)
    out: list[str] = []
    previous = 0
    top = max(wanted)
    for n, line in enumerate(lines, numbered_from):
        if n > top:
            break
        if n not in wanted:
            continue
        if out and n > previous + 1:
            out.append("--")
        cut = width if room is None else min(room, width if width is not None else room)
        col = (columns or {}).get(n, 1) if n in hit_set else 1
        # a match that would not be seen: shown from a little before it. A line of context holds no match.
        if n in hit_set and cut is not None and col + 80 > cut:
            start = max(1, col - 100)
            out.append(f"{n}: {from_col(n, line, start, cut)}")
            out.append(f"[line {n}: match at character {col:,}]")
        else:
            out.append(f"{n}{':' if n in hit_set else '-'} {clip(line, cut, n)}")
        previous = n
        if room is not None:
            room -= len(out[-1]) + 1
            if room <= 0:
                break
    return out


# --- definitions, found by plain search: no index ----------------------------------------------------

_JS = ("js", "jsx", "mjs", "cjs", "ts", "tsx", "mts", "cts")
_NOT_NAMES = frozenset({"if", "for", "while", "switch", "catch", "return", "function", "with", "else", "do"})
DEFINITIONS: dict[str, list[re.Pattern[str]]] = {
    "py": [re.compile(r"^(?P<i>[ \t]*)(?:async[ \t]+)?(?:def|class)[ \t]+(?P<n>\w+)")],
    "go": [re.compile(r"^(?P<i>)func[ \t]+(?:\([^)]*\)[ \t]*)?(?P<n>\w+)"),
           re.compile(r"^(?P<i>[ \t]*)type[ \t]+(?P<n>\w+)")],
    "rs": [re.compile(r"^(?P<i>[ \t]*)(?:pub(?:\([^)]*\))?[ \t]+)?(?:(?:async|unsafe|const|default|extern"
                      r"(?:[ \t]+\"[^\"]*\")?)[ \t]+)*(?:fn|struct|enum|trait|mod|type|union|macro_rules!)[ \t]+"
                      r"(?P<n>\w+)"),
           re.compile(r"^(?P<i>[ \t]*)(?:unsafe[ \t]+)?impl(?:<[^>]*>)?[ \t]+(?:[\w:<>, ]+[ \t]+for[ \t]+)?"
                      r"(?P<n>\w+)")],
}
DEFINITIONS.update({ext: [
    re.compile(r"^(?P<i>[ \t]*)(?:export[ \t]+)?(?:default[ \t]+)?(?:declare[ \t]+)?(?:abstract[ \t]+)?"
               r"(?:async[ \t]+)?(?:function\*?|class|interface|enum|type|namespace)[ \t]+(?P<n>[\w$]+)"),
    re.compile(r"^(?P<i>[ \t]*)(?:export[ \t]+)?(?:const|let|var)[ \t]+(?P<n>[\w$]+)[ \t]*(?::[^=]+)?="),
    re.compile(r"^(?P<i>[ \t]+)(?:(?:public|private|protected|static|readonly|async|get|set|override)[ \t]+)*"
               r"\*?(?P<n>[\w$]+)[ \t]*(?:<[^>()]*>)?\([^;]*$"),
] for ext in _JS})
LANGUAGES = frozenset(DEFINITIONS)


def language(name: str) -> str | None:
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    return ext if ext in DEFINITIONS else None


@dataclass
class Definition:
    name: str
    first: int  # 1-based, decorators and attributes included
    last: int
    line: int  # the line that names it


def definitions(lines: Iterable[str], lang: str, first: int = 1, names: set[str] | None = None,
                most: int | None = None) -> list[tuple[int, str, int]]:
    """(line, name, indent) of each definition line from line `first` on, in order; only of `names` when given;
    at most `most`. Each line is looked at only in its first `DEF_LINE_CHARS` characters."""
    found: list[tuple[int, str, int]] = []
    for n, line in enumerate(lines, 1):
        if n < first:
            continue
        line = line[:DEF_LINE_CHARS]
        if names is not None and not any(name in line for name in names):
            continue
        for pattern in DEFINITIONS[lang]:
            m = pattern.match(line)
            if m and m.group("n") not in _NOT_NAMES and (names is None or m.group("n") in names):
                found.append((n, m.group("n"), len(m.group("i").expandtabs(4))))
                break
        if most is not None and len(found) >= most:
            break
    return found


def find_symbol(lines: list[str], lang: str, symbol: str) -> tuple[list[Definition], bool]:
    """Every definition of `symbol` (`Name`, or `Outer.Name` for one anywhere inside another), whole, each once;
    and whether the lookup stopped at its bound (`MAX_SYMBOL_DEFS` definitions worked out). The work is bounded:
    the file's definition lines are found once, and each level keeps a set of definitions, never one per path."""
    names = [part for part in symbol.split(".") if part]
    if not names:
        return [], False
    if len(names) > MAX_SYMBOL_PARTS:
        raise ValueError(f"a symbol has at most {MAX_SYMBOL_PARTS} dotted parts")
    every = definitions(lines, lang, names=set(names))
    ends: dict[int, int] = {}
    worked = 0
    stopped = False

    def end_of(n: int, indent: int) -> int:
        nonlocal worked
        if n not in ends:
            worked += 1
            ends[n] = _end(lines, lang, n, indent)
        return ends[n]

    current = [(n, indent) for n, name, indent in every if name == names[0]]
    for name in names[1:]:
        spans: list[tuple[int, int]] = []
        for n, indent in current:
            if worked >= MAX_SYMBOL_DEFS and n not in ends:
                stopped = True
                break
            spans.append((n, end_of(n, indent)))
        merged = _merge(spans)
        current = [(n, indent) for n, found, indent in every if found == name and _within(merged, n)]
    result: list[Definition] = []
    for n, indent in current:
        if worked >= MAX_SYMBOL_DEFS and n not in ends:
            stopped = True
            break
        result.append(Definition(names[-1], _decorated_from(lines, lang, n), end_of(n, indent), n))
    return result, stopped


def _merge(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    merged: list[tuple[int, int]] = []
    for lo, hi in sorted(spans):
        if merged and lo <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], hi))
        else:
            merged.append((lo, hi))
    return merged


def _within(merged: list[tuple[int, int]], n: int) -> bool:
    """Whether line `n` lies inside one of the spans, after the line that opens it."""
    import bisect

    i = bisect.bisect_right(merged, (n, float("inf"))) - 1
    return i >= 0 and merged[i][0] < n <= merged[i][1]


def _decorated_from(lines: list[str], lang: str, n: int) -> int:
    first = n
    mark = "@" if lang == "py" or lang in _JS else "#[" if lang == "rs" else None
    while mark and first > 1 and lines[first - 2].lstrip().startswith(mark):
        first -= 1
    while first > 1 and lines[first - 2].lstrip().startswith(("///", "//")) and lang != "py":
        first -= 1
    return first


def _end(lines: list[str], lang: str, n: int, indent: int) -> int:
    return _python_end(lines, n, indent) if lang == "py" else _brace_end(lines, n)


def _python_end(lines: list[str], n: int, indent: int) -> int:
    i = n
    depth = 0
    while i <= len(lines):  # the header: until its brackets close
        depth += _bracket_delta(lines[i - 1])
        if depth <= 0:
            break
        i += 1
    last = min(i, len(lines))
    j = last + 1
    while j <= len(lines) and j - n <= SYMBOL_LINES * 4:
        line = lines[j - 1]
        if line.strip():
            if _indent(line) <= indent and not line.lstrip().startswith("#"):
                break
            last = j
        j += 1
    return last


def _indent(line: str) -> int:
    wide = line.expandtabs(4)
    return len(wide) - len(wide.lstrip())


def _bracket_delta(line: str) -> int:
    code = _code_only(line, "#")
    return sum(code.count(c) for c in "([{") - sum(code.count(c) for c in ")]}")


def _code_only(line: str, comment: str) -> str:
    """The line without its string literals and trailing comment, roughly: enough to count brackets."""
    out: list[str] = []
    quote = ""
    i = 0
    while i < len(line):
        c = line[i]
        if quote:
            if c == "\\":
                i += 2
                continue
            if c == quote:
                quote = ""
        elif c in "\"'`":
            quote = c
        elif line.startswith(comment, i):
            break
        else:
            out.append(c)
        i += 1
    return "".join(out)


def _brace_end(lines: list[str], n: int) -> int:
    depth = 0
    opened = False
    in_block_comment = False
    parens = 0
    for i in range(n, min(len(lines), n + SYMBOL_LINES * 4) + 1):
        line = lines[i - 1]
        if in_block_comment:
            if "*/" not in line:
                continue
            line = line.split("*/", 1)[1]
            in_block_comment = False
        if "/*" in line and "*/" not in line.split("/*", 1)[1]:
            line, in_block_comment = line.split("/*", 1)[0], True
        code = _code_only(line, "//")
        for c in code:
            if c == "{":
                depth += 1
                opened = True
            elif c == "}":
                depth -= 1
                if opened and depth <= 0:
                    return i
            elif c in "([":
                parens += 1
            elif c in ")]":
                parens -= 1
            elif c == ";" and not opened and parens <= 0:
                return i  # `struct X;`, `type X = Y;`
        stripped = code.rstrip()
        if not opened and parens <= 0 and stripped and not stripped.endswith((",", "(", "=", "|", "&", "<", ":",
                                                                               "=>", "->")):
            nxt = lines[i].lstrip() if i < len(lines) else ""
            if not nxt.startswith(("{", "|", "&", ".", "where", "extends", "implements", ":")):
                return i  # `type X int`, `type X = A | B` with no brace
    return min(len(lines), n + SYMBOL_LINES * 4)

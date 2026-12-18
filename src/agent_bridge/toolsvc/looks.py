"""`inspect`: the parts of project files a model needs, several looks to one call.

Each look is one of: a file's lines, a search (in a file or a folder), a symbol's definition, or a folder's entries
(all of them, or those a glob matches). Every path goes through the gate (`gate.py`), and every file is read through
`Gate.read`; a search, a symbol hunt and a glob walk the folder through the gate too, and say how many files they
skipped and why. A plain-text search runs here; a regular expression runs in the search worker and is stopped at
its deadline (`searcher.py`). Nothing here starts a shell or a program from the project or PATH. The output is plain
numbered text, and says what it left out and how to ask for it. One look that fails says why in its own section;
the others still answer.
"""

from __future__ import annotations

import fnmatch
import os
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agent_bridge.toolsvc import text as tx
from agent_bridge.toolsvc.gate import Gate, Refused, as_text, is_binary, is_link_entry, is_secret, secret_place
from agent_bridge.toolsvc.searcher import Searcher

SEARCH_LIMIT = 50  # matching lines shown by default
LIST_LIMIT = 200  # entries shown by default
SYMBOL_SHOWN = 3  # definitions shown whole; the rest are named
SYMBOL_SCAN = 20  # a folder hunt stops after finding this many definitions
SYMBOL_FILE_BYTES = 4 * 1024 * 1024  # a bigger file is not searched for definitions
DEFS_NOTE_CHARS = 4 * 1024 * 1024  # a bigger file's left-out part is not listed by definition


@dataclass
class Section:
    text: str
    kind: str  # one of KINDS
    asked: int = 0  # characters the look selected, before any cut
    whole: int = 0  # characters of the files it read whole to answer
    cut: bool = False
    failed: bool = False


KINDS = ("read", "search", "symbol", "list", "glob", "recall", "list stored", "command")


def inspect_one(gate: Gate, look: Any, budget: tx.Budget, label: str, searcher: Searcher | None = None) -> Section:
    kind = ("symbol" if look.symbol else "search" if look.find is not None else
            "glob" if look.glob and not (look.find or look.symbol) else "read")
    try:
        if look.symbol and look.find is not None:
            raise ValueError("give find or symbol, not both")
        real = gate.resolve(look.path)
        if look.symbol:
            return _symbol(gate, real, look, budget, label)
        if look.find is not None:
            return _search(gate, real, look, budget, label, searcher)
        if real.is_dir():
            return _glob(gate, real, look, budget, label) if look.glob else _listing(gate, real, look, budget, label)
        if look.glob:
            raise ValueError("glob is for a folder; path names a file")
        return _read(gate, real, look, budget, label)
    except tx.TooLong as exc:
        return failed(label, look.path, tx.too_long(exc), kind, budget)
    except tx.Unavailable as exc:
        return failed(label, look.path, str(exc), kind, budget)
    except (Refused, ValueError) as exc:
        return failed(label, look.path, str(exc), kind, budget)
    except OSError as exc:
        return failed(label, look.path, f"could not be read ({type(exc).__name__})", kind, budget)
    except Exception as exc:  # noqa: BLE001 - one look that breaks does not stop the others
        return failed(label, look.path, f"failed ({type(exc).__name__})", kind, budget)


def failed(label: str, path: str | None, why: str, kind: str, budget: tx.Budget) -> Section:
    text = f"## {label} {path or '.'}: {why}"
    budget.left = max(0, budget.left - len(text) - 1)  # always said, even past the budget
    return Section(text, kind, failed=True)


def _section(header: str, shown: tx.Shown, kind: str, whole: int, budget: tx.Budget) -> Section:
    body = [header, *shown.lines, *shown.notes]
    for note in shown.notes:
        budget.left = max(0, budget.left - len(note) - 1)
    budget.left = max(0, budget.left - len(header) - 1)
    return Section("\n".join(body), kind, asked=shown.asked, whole=whole, cut=shown.cut)


def _read(gate: Gate, real: Path, look: Any, budget: tx.Budget, label: str) -> Section:
    data = gate.read(real)
    rel = gate.relative(real)
    if is_binary(data):
        return _section(f"## {label} {rel}: a binary file of {len(data):,} bytes; not shown", tx.Shown(), "read",
                        len(data), budget)
    text = as_text(data)
    del data
    total = tx.count_lines(text)
    shown, first, last = tx.show_range(tx.iter_lines(text), total, look.start, look.end, budget, col=look.col)
    if last and last < total and look.end is None and len(text) <= DEFS_NOTE_CHARS:
        lang = tx.language(real.name)
        defs = tx.definitions(tx.iter_lines(text), lang, first=last + 1, most=31) if lang else []
        if defs:
            named = ", ".join(f"{n} {name}" for n, name, _ in defs[:30])
            more = " and more" if len(defs) > 30 else ""
            shown.notes.append(f"[definitions there, by line: {named}{more}]")
    where = f"lines {first}-{last} of {total}" if last else "empty"
    return _section(f"## {label} {rel}, {where}", shown, "read", len(text), budget)


def _search(gate: Gate, real: Path, look: Any, budget: tx.Budget, label: str, searcher: Searcher | None) -> Section:
    matcher = tx.Matcher(look.find, look.regex, searcher)
    deadline = time.monotonic() + tx.SEARCH_SECONDS
    limit = look.limit or SEARCH_LIMIT
    context = 2 if look.context is None else look.context
    skipped: Counter[str] = Counter()
    folder = real.is_dir()
    files = _files(gate, real, look.glob, skipped) if folder else iter([real])
    hits_total = files_hit = shown_hits = collected = 0
    rows: list[str] = []
    asked = whole = 0
    for path in files:
        if time.monotonic() > deadline:
            raise tx.TooLong("search took too long")
        try:
            data = gate.read(path)
        except (Refused, OSError):
            skipped["unreadable or too big"] += 1
            continue
        if is_binary(data):
            skipped["binary"] += folder
            continue
        text = as_text(data)
        del data
        hits, count = matcher.scan_text(text, max(0, limit - shown_hits), deadline)
        if not count:
            continue
        files_hit += 1
        hits_total += count
        if not hits:
            continue
        shown_hits += len(hits)
        whole += len(text)
        room = budget.left - collected  # rows past what this result can hold are not built
        if room <= 0:
            continue
        block = ([gate.relative(path)] if folder else []) + tx.blocks(tx.iter_lines(text), hits, context, room=room,
                                                                      columns=matcher.columns)
        added = sum(len(row) + 1 for row in block)
        asked += added
        collected += added
        rows += block
    shown = tx.Shown(asked=asked)
    for row in rows:
        if not budget.take(row):
            shown.cut = True
            shown.notes.append("[the rest of the matches left out to keep this result small; narrow path, glob "
                               "or find]")
            break
        shown.lines.append(row)
    if hits_total > shown_hits:
        shown.cut = True
        shown.notes.append(f"[{hits_total - shown_hits} more matching lines left out; narrow path, glob or find, "
                           f"or raise limit]")
    note = _skipped_note(skipped)
    if note:
        shown.notes.append(note)
    rel = gate.relative(real)
    found = f"{hits_total} matching lines" + (f" in {files_hit} files" if folder else "")
    return _section(f"## {label} find in {rel}: {found}", shown, "search", whole, budget)


def _symbol(gate: Gate, real: Path, look: Any, budget: tx.Budget, label: str) -> Section:
    symbol = look.symbol.strip()
    skipped: Counter[str] = Counter()
    if real.is_dir():
        files = (p for p in _files(gate, real, look.glob, skipped) if tx.language(p.name))
    elif tx.language(real.name):
        files = iter([real])
    else:
        raise ValueError("symbols are found in Python, JavaScript, TypeScript, Go and Rust files")
    last_name = symbol.rsplit(".", 1)[-1]
    found: list[tuple[Path, list[str], tx.Definition]] = []
    searched = 0
    whole = 0
    bounded = False
    for path in files:
        try:
            data = gate.read(path)
        except (Refused, OSError):
            skipped["unreadable or too big"] += 1
            continue
        searched += 1
        if is_binary(data) or len(data) > SYMBOL_FILE_BYTES:
            skipped["too big for symbols" if len(data) > SYMBOL_FILE_BYTES else "binary"] += 1
            continue
        text = as_text(data)
        if last_name not in text:
            continue
        lines = tx.split_lines(text)
        defs, stopped = tx.find_symbol(lines, tx.language(path.name) or "", symbol)
        bounded |= stopped
        if defs:
            whole += len(text)
        found += [(path, lines, d) for d in defs]
        if len(found) >= SYMBOL_SCAN:
            bounded = True
            break
    if not found:
        raise ValueError(f"no definition of {symbol} found ({searched} files searched)")
    parts: list[str] = []
    shown = tx.Shown()
    for path, lines, d in found[:SYMBOL_SHOWN]:
        rel = gate.relative(path)
        last = min(d.last, d.first + tx.SYMBOL_LINES - 1)
        head = f"{rel}, lines {d.first}-{d.last}"
        if not budget.take(head):
            shown.cut = True
            break
        parts.append(head)
        part, _, _ = tx.show_range(iter(lines), len(lines), d.first, last, budget)
        shown.asked += part.asked
        parts += part.lines + part.notes
        shown.cut |= part.cut
        if last < d.last:
            shown.cut = True
            parts.append(f"[lines {last + 1}-{d.last} of this definition not shown; read them with start="
                         f"{last + 1}]")
    shown.lines = parts
    rest = found[SYMBOL_SHOWN:]
    if rest:
        shown.cut = True
        named = ", ".join(f"{gate.relative(p)}:{d.line}" for p, _, d in rest)
        shown.notes.append(f"[also defined at {named}" + (" and maybe more]" if bounded else "]"))
    elif bounded:
        shown.notes.append("[the lookup stopped at its limit; there may be more]")
    note = _skipped_note(skipped)
    if note:
        shown.notes.append(note)
    return _section(f"## {label} symbol {symbol}: {len(found)} found", shown, "symbol", whole, budget)


def _listing(gate: Gate, real: Path, look: Any, budget: tx.Budget, label: str) -> Section:
    limit = look.limit or LIST_LIMIT
    skipped: Counter[str] = Counter()
    rows: list[str] = []
    entries = sorted(gate.entries(real), key=lambda e: (not e.is_dir(follow_symlinks=False), e.name.lower()))
    for entry in entries:
        path = real / entry.name
        try:
            if gate.is_hidden(path):
                skipped["state"] += 1
                continue
            if gate.is_denied(path):
                skipped["denied"] += 1
                continue
            below = path.parts[len(gate.root.parts):]
            if is_secret(below) or secret_place(gate.root.parts, below):  # as `Gate.check` judges a read
                skipped["secret"] += 1
                continue
            if is_link_entry(entry):
                rows.append(f"{entry.name} (link, not followed)")
                continue
            if entry.is_dir(follow_symlinks=False):
                rows.append(f"{entry.name}/")
            elif entry.is_file(follow_symlinks=False):
                rows.append(f"{entry.name}  {entry.stat(follow_symlinks=False).st_size:,}")
        except OSError:
            skipped["unreadable"] += 1
    return _rows_section(f"## {label} folder {gate.relative(real)}: {len(rows)} entries", rows, limit, skipped,
                         "list", budget)


def _glob(gate: Gate, real: Path, look: Any, budget: tx.Budget, label: str) -> Section:
    limit = look.limit or LIST_LIMIT
    skipped: Counter[str] = Counter()
    rows: list[str] = []
    for path in _files(gate, real, look.glob, skipped):
        try:
            rows.append(f"{gate.relative(path)}  {path.stat(follow_symlinks=False).st_size:,}")
        except OSError:
            skipped["unreadable"] += 1
    header = f"## {label} glob {look.glob} in {gate.relative(real)}: {len(rows)} files"
    return _rows_section(header, rows, limit, skipped, "glob", budget)


def _rows_section(header: str, rows: list[str], limit: int, skipped: Counter[str], kind: str,
                  budget: tx.Budget) -> Section:
    shown = tx.Shown(asked=sum(len(r) + 1 for r in rows))
    for row in rows[:limit]:
        if not budget.take(row):
            shown.cut = True
            shown.notes.append(f"[{len(rows) - len(shown.lines)} more left out to keep this result small; use glob "
                               f"or a narrower path]")
            break
        shown.lines.append(row)
    else:
        if len(rows) > limit:
            shown.cut = True
            shown.notes.append(f"[{len(rows) - limit} more left out; use glob, a narrower path or a higher limit]")
    note = _skipped_note(skipped)
    if note:
        shown.notes.append(note)
    return _section(header, shown, kind, 0, budget)


def _files(gate: Gate, folder: Path, glob: str | None, skipped: Counter[str]):
    """The files under `folder`, through the gate, matching `glob` when one is given."""
    if glob is not None:
        if ".." in glob.replace("\\", "/").split("/") or os.path.isabs(glob) or glob.startswith(("/", "\\")):
            raise ValueError("a glob is matched inside path; it cannot hold '..' or be absolute")
        pattern = glob.replace("\\", "/")
        short = pattern[3:] if pattern.startswith("**/") else None
    for path in gate.walk(folder, skipped):
        if glob is None:
            yield path
            continue
        rel = path.relative_to(folder).as_posix()
        if "/" in pattern:
            if fnmatch.fnmatch(rel, pattern) or (short is not None and fnmatch.fnmatch(rel, short)):
                yield path
        elif fnmatch.fnmatch(path.name, pattern):
            yield path


def _skipped_note(skipped: Counter[str]) -> str | None:
    words = {"secret": "secrets files or folders", "outside": "folders that changed into links while walked",
             "link": "links and junctions not followed", "cache folder": "cache or package folders not gone into "
             "(name one as path to look inside)", "binary": "binary files", "unreadable": "unreadable entries",
             "unreadable or too big": "files unreadable or too big", "limit": "files past the walk's limit",
             "too big for symbols": "files too big to search for definitions",
             "state": "folders holding abc's stored results (read them with recall)",
             "denied": "files or folders denied by the user's own permission rules"}
    parts = [f"{count} {words.get(reason, reason)}" for reason, count in skipped.items() if count]
    return f"[skipped: {', '.join(parts)}]" if parts else None

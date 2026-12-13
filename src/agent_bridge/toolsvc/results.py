"""Stored results of this session, `recall`, and the counts line of each call.

A command output too long for the conversation is kept whole in the same place the Codex hook keeps one
(`<state>/results/<session>/<id>.txt`, `big_results.RESULTS`), so `recall` brings back either kind. `recall` reads
only the folder of the session the server was started for, and that folder must BE `<real state>/results/<session>`
(its real path, exactly): a folder that is a link or a junction, to another session's or anywhere, is refused, for
reading and for keeping. An id is a plain name looked up there; a path (as a note prints it) is read only as words
naming such an id. A stored file is opened once, its real path read from the open handle must be exactly the one
expected (so a stored file that is a link is refused), and it is read from that handle, line by line, so a huge one
costs no more memory than the slice asked for. A read never makes a folder. With no session id nothing is kept and
`recall` refuses.

The session can instead come from a pointer file (`ABC_TOOLS_SESSION_FILE`, in abc's state folder, not a link):
abc writes a new value of it (`launch.write_newest`) on /clear, a session switch, or once Codex's thread id is known,
and its newest value is read at the start of every call (`Store.current`), so the call stores and recalls under the
id it holds then. A stored result, or the session's folder, that the user's deny rules match is neither listed nor
read. A pointer that is missing,
not in the state folder, or not a plain id means no current session: nothing is kept, and `recall` lists nothing
and says so.

Each call adds one line to `<state>/results/tools.jsonl` (`COUNTS`), next to the hook's `counts.jsonl`: numbers,
words from fixed lists, the session id, and ids this server made (`MADE_ID`). Never a path, a command, a file name
the server did not make, or any text a tool read or ran. A recalled result a hook kept is counted by the number the
hook's own counts give it (`big_results.result_key`, a hash of its name: `recalled_key`), so the tracing record can
say which shortened result was read again.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import time
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any, BinaryIO

from agent_bridge.chat.big_results import RESULTS, _folder, _inside, _name, _real, result_key
from agent_bridge.toolsvc import text as tx
from agent_bridge.toolsvc.gate import DENIED, DenyRules, Refused, is_link_entry, open_regular
from agent_bridge.toolsvc.launch import read_newest
from agent_bridge.toolsvc.searcher import Searcher

COUNTS = "tools.jsonl"  # under `RESULTS`, beside the Codex hook's `counts.jsonl`
LIST_LIMIT = 100
LINE_BYTES = 4 * 1024 * 1024  # a stored line longer than this is shown cut, with the count of what was left out
_ID = re.compile(r"^[A-Za-z0-9._-]{1,120}$")
MADE_ID = re.compile(r"^x\d{14}-[0-9a-f]{6}$")  # the ids `Store.save` makes


def session_name(session: str | None) -> str | None:
    """The session's folder name: the id as given, when it is a plain name; None when there is none or it is not
    plain (a name changed to make it plain could be another session's)."""
    if not session:
        return None
    return session if _name(session) == session and _ID.fullmatch(session) else None


def counted_id(stored: str | None) -> str | None:
    """What the counts may say of a recalled id: the id when this server made it, else the word `other`."""
    if stored is None:
        return None
    return stored if MADE_ID.fullmatch(stored) else "other"


def counted_key(stored: str | None) -> int | None:
    """The number a hook's counts give a result it kept (`big_results.result_key`), for a recalled id this server did
    not make; None for one it made, or none."""
    if stored is None or MADE_ID.fullmatch(stored):
        return None
    return result_key(stored)


NO_SESSION = "there is no current session (abc has given this window no results id), so nothing is stored for it"


class Store:
    def __init__(self, state_dir: Path, session: str | None, session_file: str | None = None) -> None:
        self.state_dir = state_dir
        self.session = session_name(session)
        self.session_file = session_file

    def current(self) -> Store:
        """This store for one call: with a pointer file, under the session id it holds now (none when it is
        missing, outside the state folder, a link, or not a plain id)."""
        if not self.session_file:
            return self
        try:
            held = read_newest(self.state_dir, self.session_file, cap=4096).decode("utf-8").strip()
        except (Refused, OSError, UnicodeDecodeError):
            held = None
        store = Store(self.state_dir, held)
        store.session_file = self.session_file
        return store

    # --- writing ------------------------------------------------------------------------------------

    def save(self, text: str) -> str | None:
        """Keep `text` whole under the session's folder; its new id, or None when there is no session."""
        if self.session is None:
            return None
        real = _real(self.state_dir)
        expected = real / RESULTS / self.session
        folder = _folder(_folder(real / RESULTS, real) / self.session, real)
        if str(folder.resolve(strict=True)) != str(expected):
            raise Refused("the session's results folder is not a plain folder")
        for _ in range(20):
            stored = f"x{time.strftime('%Y%m%d%H%M%S', time.gmtime())}-{secrets.token_hex(3)}"
            path = _inside(folder / f"{stored}.txt", real)
            try:
                with path.open("x", encoding="utf-8", newline="") as fh:
                    fh.write(text)
                return stored
            except FileExistsError:
                continue
        raise FileExistsError("no free name for a stored result")

    def count(self, line: dict[str, Any]) -> None:
        """Add one counts line: its time (UTC, to the microsecond), the session, and the number of the window that
        started this server (`launch.launch_key` of the launch id that names its pointer file's folder,
        `<state>/tools/<launch id>/session.txt`), when it has one. A failure to write it changes nothing for the
        call."""
        try:
            from agent_bridge.chat.big_results import line_time
            from agent_bridge.toolsvc.launch import launch_key

            real = _real(self.state_dir)
            path = _inside(_folder(real / RESULTS, real) / COUNTS, real)
            number = launch_key(Path(self.session_file).parent.name) if self.session_file else None
            line = {"time": line_time(), "session": self.session,
                    **({"launch": number} if number is not None else {}), **line}
            with path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(line) + "\n")
        except Exception:  # noqa: BLE001 - counts are for abc's own use
            pass

    # --- reading ------------------------------------------------------------------------------------

    def _folder_for_read(self) -> Path | None:
        """The session's folder when it exists and is exactly `<real state>/results/<session>`; None when there is
        none yet; Refused when it is anything else."""
        if self.session is None:
            raise Refused(NO_SESSION if self.session_file else
                          "no session id was given to this server, so nothing is stored for recall")
        try:
            real = self.state_dir.resolve(strict=True)
        except OSError:
            return None
        expected = real / RESULTS / self.session
        if not os.path.lexists(expected):
            return None
        try:
            actual = expected.resolve(strict=True)
        except OSError:
            return None
        if str(actual) != str(expected) or not actual.is_dir():
            raise Refused("this session's results folder is not a plain folder, so it is not read")
        return actual

    def open(self, given: str, deny: DenyRules | None = None) -> tuple[str, int]:
        """The stored id and an open handle of `given`: an id, or a path as a note prints it. A path is only read as
        words (`.../results/<this session>/<id>.txt`) and never opened; the file opened is in this session's folder
        and must be exactly the file named there, not a link."""
        folder = self._folder_for_read()
        given = given.strip()
        if "/" in given or "\\" in given:
            parts = given.replace("\\", "/").split("/")
            if (len(parts) < 3 or parts[-3].lower() != RESULTS or parts[-2].lower() != (self.session or "").lower()
                    or not parts[-1].lower().endswith(".txt")):
                raise Refused("that is not a stored result of this session")
            given = parts[-1][:-4]
        if not _ID.fullmatch(given) or not given.strip("."):
            raise Refused("not a stored id; call recall with no id to list them")
        if folder is None:
            raise Refused("nothing is stored for this session")
        expected = folder / (given if given.endswith(".txt") else f"{given}.txt")
        if deny is not None and (deny.matches(folder) or deny.matches(expected)):
            raise Refused(DENIED)
        try:
            fd, real = open_regular(expected)
        except Refused:
            raise Refused("that is not a stored result of this session") from None
        except OSError:
            raise Refused("no such stored result in this session; call recall with no id to list them") from None
        if str(real) != str(expected):
            os.close(fd)
            raise Refused("that is not a stored result of this session")
        return expected.stem, fd

    def entries(self, deny: DenyRules | None = None) -> list[tuple[str, int, float]]:
        folder = self._folder_for_read()
        if folder is None:
            return []
        if deny is not None and deny.matches(folder):
            raise Refused(DENIED)
        found: list[tuple[str, int, float]] = []
        with os.scandir(folder) as it:
            for entry in it:
                try:
                    if not entry.name.endswith(".txt") or is_link_entry(entry) or not entry.is_file(
                            follow_symlinks=False) or (deny is not None and deny.matches(folder / entry.name)):
                        continue
                    stat = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                found.append((entry.name[:-4], stat.st_size, stat.st_mtime))
        return sorted(found, key=lambda e: e[2], reverse=True)


def count_stored(fh: BinaryIO) -> int:
    """The number of lines of an open stored file, counted on its bytes."""
    fh.seek(0)
    total = 0
    last = b""
    while chunk := fh.read(1 << 20):
        total += chunk.count(b"\n")
        last = chunk[-1:]
    return total + (1 if last and last != b"\n" else 0)


def stored_lines(fh: BinaryIO, first: int = 1) -> Iterator[str]:
    """The lines of an open stored file from line `first` (the lines before it skipped on their bytes), read in
    parts; a line over `LINE_BYTES` is cut, saying so."""
    fh.seek(0)
    n = 1
    while n < first:
        at = fh.tell()
        chunk = fh.read(1 << 20)
        if not chunk:
            return
        count = chunk.count(b"\n")
        if n + count < first:
            n += count
            continue
        pos = -1
        for _ in range(first - n):
            pos = chunk.find(b"\n", pos + 1)
        fh.seek(at + pos + 1)
        n = first
    pending = bytearray()
    over = 0

    def line() -> str:
        text = pending.decode("utf-8", errors="replace").removesuffix("\r")
        return text + (f" …[{over:,} more bytes on this line]" if over else "")

    while chunk := fh.read(1 << 20):
        start = 0
        while True:
            stop = chunk.find(b"\n", start)
            piece = chunk[start:] if stop < 0 else chunk[start:stop]
            room = LINE_BYTES - len(pending)
            pending += piece[:max(room, 0)]
            over += max(0, len(piece) - max(room, 0))
            if stop < 0:
                break
            yield line()
            pending.clear()
            over = 0
            start = stop + 1
    if pending or over:
        yield line()


def recall(store: Store, args: Any, budget: tx.Budget, label: str, searcher: Searcher | None = None,
           deny: DenyRules | None = None) -> tuple[str, dict[str, Any]]:
    """The answer of one recall, and its counts. Raises Refused, ValueError or TooLong with the reason. A stored
    result (or the session's folder) that the user's deny rules match is neither listed nor read."""
    if not args.id and store.session is None and store.session_file:
        text = f"## {label} stored for this session: none; {NO_SESSION}"
        budget.left = max(0, budget.left - len(text))
        return text, {"kind": "list stored", "asked": len(text), "whole": 0, "cut": False, "recalled": None}
    if not args.id:
        rows = store.entries(deny)
        now = time.time()
        lines = [f"## {label} stored for this session: {len(rows)}"]
        for stored, size, mtime in rows[:LIST_LIMIT]:
            lines.append(f"{stored}  {size:,} bytes  {_age(now - mtime)} ago")
        if len(rows) > LIST_LIMIT:
            lines.append(f"[{len(rows) - LIST_LIMIT} older ones not listed]")
        text = "\n".join(lines)
        budget.left = max(0, budget.left - len(text))
        return text, {"kind": "list stored", "asked": len(text), "whole": 0, "cut": False, "recalled": None}
    stored, fd = store.open(args.id, deny)
    with os.fdopen(fd, "rb") as fh:
        size = os.fstat(fh.fileno()).st_size
        total = count_stored(fh)
        if args.find is not None:
            matcher = tx.Matcher(args.find, args.regex, searcher)
            limit = args.limit or 50
            hits, count = matcher.scan(stored_lines(fh), limit, time.monotonic() + tx.SEARCH_SECONDS)
            context = 2 if args.context is None else args.context
            begin = max(1, min(hits) - context) if hits else 1
            rows = tx.blocks(stored_lines(fh, begin), hits, context, width=None, numbered_from=begin,
                             room=budget.left, columns=matcher.columns)
            shown = tx.Shown(asked=sum(len(r) + 1 for r in rows))
            for row in rows:
                if not budget.take(row):
                    shown.cut = True
                    shown.notes.append("[the rest of the matches left out to keep this result small; narrow find]")
                    break
                shown.lines.append(row)
            if count > len(hits):
                shown.cut = True
                shown.notes.append(f"[{count - len(hits)} more matching lines left out; narrow find or raise limit]")
            header = f"## {label} {stored}: {count} matching lines of {total}"
        else:
            begin = args.start if args.start and args.start > 0 else max(1, total + args.start + 1) if args.start else 1
            shown, first, last = tx.show_range(stored_lines(fh, begin), total, args.start, args.end, budget,
                                               width=None, numbered_from=begin, col=args.col)
            header = f"## {label} {stored}, lines {first}-{last} of {total}" if last else f"## {label} {stored}"
    body = "\n".join([header, *shown.lines, *shown.notes])
    budget.left = max(0, budget.left - len(header) - sum(len(n) + 1 for n in shown.notes))
    return body, {"kind": "recall", "asked": shown.asked, "whole": size, "cut": shown.cut,
                  "recalled": counted_id(stored), "recalled_key": counted_key(stored)}


def _age(seconds: float) -> str:
    if seconds < 120:
        return f"{int(seconds)}s"
    if seconds < 7200:
        return f"{int(seconds // 60)}m"
    return f"{int(seconds // 3600)}h"


def kinds(counter: Counter[str]) -> dict[str, int]:
    return {kind: n for kind, n in sorted(counter.items()) if n}

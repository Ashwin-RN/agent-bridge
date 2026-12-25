"""abc's own tracing record: counts only, never content, kept on this PC in the bridge's database.

What is kept. One table, `trace_events` (`MIGRATION`), one row an event: when (`ts`), the session's id and its
parent's, a short hash of the project folder (`project_hash`: never the path), the route, model and effort, a `kind`
and `name` from the fixed lists in `NAMES`, and `counts_json`, an object of numbers under the keys in `KEYS`. The
writer (`check`, `write`) refuses anything else: a kind, name or key not in the lists, a count that is not a finite
number, a route not in `ROUTES`, an effort not in `EFFORTS`, a model or session id that is not a short id. So no
prompt, reply, command, path or file name can reach the table, and a later mechanism adds names and keys here, not a
migration.

The rows, by kind:
- `session`: `start` (`resumed`) and `end` (`wall_s`, `turns`, `subagents`, `instructed`).
- `usage`: `turn`, at the end of each turn, what was counted since the row before (tokens by kind, model calls,
  adviser calls and their tokens, sub-agents' calls and tokens); `after`, what was counted after the last turn.
- `limits`: `start` and `end`, the plan's windows read with no model turn (`read_limits_quietly` of the route).
- `mechanism`: `small_start` (1 for each part of Claude Code's start abc left out, 0 for one put back);
  `subagent_adviser` (one a Claude sub-agent: told not to consult the adviser, how often it did, its calls);
  `big_result` (one a shortened Codex result: characters before and after, its number in its session),
  `big_result_fetch` (a later command that named that result's file, or a `recall` of it: its number),
  `big_result_kept` (a big result left whole because the command read a file); the same three for Claude Code's
  shell results, whose hook abc answers itself and counts the same way; `tool_inspect` and `tool_recall` (one a call
  to abc's tool server: `requests`, characters `returned`, characters the looks selected (`asked`), characters of the
  files or the stored result read to answer (`whole`), `failed`, `recalled` (1 when a stored result was read), `ms`);
  `fresh_start` (one a Claude Code session abc started again from a handover, `handover.py`: the context set aside,
  in tokens (`context`), and the handover's size in characters (`handover`)).
- `job`: a job of `abc agent`, by its kind of work and on the model it had (`chat/agents/tally.py`): one a run that
  ended (`finished`, `failed` or `stopped`, `tokens` not from the cache, `wall_s`), one each time it was given more to
  do after it had ended (`again`).
- `fold`: how far `results/counts.jsonl` (`counts_jsonl`) and the tool server's `results/tools.jsonl`
  (`tools_jsonl`) have been folded in (`offset`, in bytes), each file on its own.

When it is written. Never by the migration's absence: with no table, or a table of that name abc did not make
(`table_state`), every call here is a no-op and abc behaves as it did. Never with the `tracing` setting off (or
`--tracing off`, `cli.tracing_on`): no `SessionTrace` is made, the hooks and the tool server write no counts line, and
what was recorded is kept. `SessionTrace` is made only when the table is abc's (`recording`); it counts in memory as the session runs (contract events, and the raw lines its route hands it)
and gives its rows to one writer thread (`Writer`), which opens a short connection of its own (`mode=rw`: it never
makes the database) for each batch, with a short busy timeout. A locked or missing database loses the row, never a
turn. A session's id is taken only when it has the shape of one (`_ID`); until the route gives one (a name given to
`--resume`, `--continue`) the session's rows wait in memory and are written under it once it comes. Each row carries
its run (`run`, a number drawn at the session's start in this window), so a session reopened later is a run of its
own, and its window (`launch`, a number standing for the window's launch id, `launch.launch_key`), which the count
lines of the hooks and the tool server that window started carry too, so /usage takes only its own. The Codex hook (`big_results.py`) and the tool server never open the database: they append count lines,
and `fold` takes them in once (the tool server's lines are under the window's results id, `toolsvc/launch.py`, which
the views read beside the session's own id): the lines are read and checked with no lock held, then written in small batches, each in its own short
transaction with the offset it reaches, and a batch whose start another abc has folded meanwhile is let go.

Estimates (`summary_lines`) are worked out in the view from the stored facts, so their formula can change with no
migration, and every one says it is an estimate.
"""

from __future__ import annotations

import asyncio
import calendar
import contextlib
import functools
import hashlib
import json
import math
import os
import queue
import random
import re
import sqlite3
import textwrap
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from agent_bridge.pick import KINDS

TABLE = "trace_events"
DB_NAME = "bridge.db"  # config.STATE_DB_FILENAME
MIGRATION_ID = "trace_events"
MIGRATION_TEXT = ("adds the table trace_events: abc's own record of each session and of what each of its mechanisms "
                  "did, counts only, never content. Nothing else in the database changes.")
MIGRATION: tuple[str, ...] = (
    f"""CREATE TABLE IF NOT EXISTS {TABLE} (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts REAL NOT NULL,
        session_id TEXT,
        parent_session_id TEXT,
        project TEXT,
        route TEXT,
        model TEXT,
        effort TEXT,
        kind TEXT NOT NULL,
        name TEXT NOT NULL,
        counts_json TEXT NOT NULL
    )""",
    f"CREATE INDEX IF NOT EXISTS {TABLE}_session ON {TABLE}(session_id)",
    f"CREATE INDEX IF NOT EXISTS {TABLE}_kind ON {TABLE}(kind, name, ts)",
)
NOT_RECORDING = "not recording. abc migrate --apply turns it on"
NOT_RECORDING_DOCTOR = ("Tracing: not recording. `abc migrate` says what turning it on adds to the database; "
                        "`abc migrate --apply` does it.")
# Turned off by the `tracing` setting or `--tracing off` (`cli.tracing_on`): nothing new is recorded, what was is kept.
OFF_SETTING = 'off by setting; "tracing": "on" or --tracing on turns it on'
OFF_SETTING_USAGE = f"  Tracing  {OFF_SETTING}"
OFF_SETTING_DOCTOR = ('Tracing: off by the setting "tracing" in abc\'s settings file, so nothing new is recorded. To '
                      'record again, set it to "on" there, or start with `--tracing on`.')
OFF_SETTING_BEFORE = "  Recorded before it was turned off:"
OTHER_TABLE = "not recording: the database has a table trace_events with other columns, which abc did not make"
OTHER_TABLE_DOCTOR = (f"Tracing: {OTHER_TABLE}. `abc migrate` says which; abc records nothing until that table is "
                      "renamed or removed.")
COLUMNS = ("id", "ts", "session_id", "parent_session_id", "project", "route", "model", "effort", "kind", "name",
           "counts_json")

ROUTES = ("claude", "codex", "agy", "nvidia", "openrouter")
EFFORTS = frozenset({"none", "minimal", "low", "medium", "high", "xhigh", "max"})
NAMES: dict[str, tuple[str, ...]] = {
    "session": ("start", "end"),
    "usage": ("turn", "after", "call"),
    "limits": ("start", "end"),
    "mechanism": ("small_start", "subagent_adviser", "big_result", "big_result_fetch", "big_result_kept",
                  "tool_inspect", "tool_recall", "fresh_start"),
    "job": tuple(KINDS),
    "fold": ("counts_jsonl", "tools_jsonl"),
}
TOKEN_KEYS = ("new_input", "cached_read", "cache_write", "cache_write_1h", "output", "reasoning")
# The parts of Claude Code's start abc can leave out (`settings.CLAUDE_SWITCHES`), as keys.
SMALL_START_KEYS = ("connectors", "workflow", "scheduling", "findings", "subagent_adviser")
LIMIT_KEYS = ("five_hour_percent", "week_percent", "week_model_percent")
KEYS = frozenset({
    *TOKEN_KEYS, *SMALL_START_KEYS, *LIMIT_KEYS,
    "calls", "adviser_calls", "adviser_input", "adviser_output", "subagent_calls", "subagent_tokens",
    "subagents", "instructed", "turns", "wall_s", "resumed", "whole", "sent", "result", "offset",
    "run", "launch", "hooked", "subagent_call_tokens",
    "requests", "returned", "asked", "failed", "recalled", "ms",
    "context", "handover",
    "finished", "stopped", "again", "tokens",
})

# A model's id as a route reports it (`gpt-6.3-astra`, `claude-haiku-5-5`, `nvidia/nemotron-3-ultra-550b-a55b`,
# `claude-opus-5-5[1m]`), in one accepted shape: letters, digits, `-` and `_`, each part starting with a letter or a
# digit; a `.` only between two digits (a version: `6.3`); at most one `/` (a provider's prefix); at the end, at most
# one `[...]` of letters and digits (Claude Code's `[1m]`); at most `MODEL_MOST` characters. A file's name
# (`notes.rst`, `plan.txt`) has a `.` before a letter, so it is never one, and nothing a path has (`\`, `:`, `..`, a
# second `/`) is in the shape. Anything else is no model (None): the row is kept with the model it had, or none.
_MODEL_PART = r"[A-Za-z0-9](?:[A-Za-z0-9_-]|(?<=[0-9])\.(?=[0-9]))*"
_MODEL = re.compile(rf"{_MODEL_PART}(?:/{_MODEL_PART})?(?:\[[A-Za-z0-9]+\]|:free)?")  # `:free`: OpenRouter's
MODEL_MOST = 64
# A session's id as every route gives one (Claude Code, Codex, agy and NVIDIA's: a UUID). A name given to
# `--resume`, or anything else, is not one.
_ID = re.compile(r"^[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}$")
_PROJECT = re.compile(r"^[0-9a-f]{12}$")

BUSY_MS = 250  # how long a write waits for a lock before the row is let go
LIMITS_SECONDS = 3.0  # how long the quiet read at a session's start is waited for (in the background)
FLUSH_SECONDS = 0.5  # how long closing waits for the session's last rows to be written
WRITER_IDLE_SECONDS = 30.0  # how long the writer's thread waits for work before it ends (the next job starts one)
FOLD_LINES = 2000  # the most count lines one fold takes in; the rest come at the next
FOLD_BATCH = 200  # count lines a transaction: the write lock is held for one batch only
FOLD_BYTES = 4 << 20  # the most of the count file one fold, or one view, reads
RESULTS, COUNTS = "results", "counts.jsonl"  # big_results.RESULTS, big_results.COUNTS
TOOLS_COUNTS = "tools.jsonl"  # toolsvc.results.COUNTS: the tool server's count lines, beside the hooks'
TOOL_NAMES = ("inspect", "recall")  # the tool server's tools the record counts (those abc offers)


class Refused(ValueError):
    """A row the writer will not store: something in it is not on the fixed lists, or not a number."""


@dataclass(frozen=True)
class Row:
    kind: str
    name: str
    counts: Mapping[str, Any] = field(default_factory=dict)
    session_id: str | None = None
    parent_session_id: str | None = None
    project: str | None = None
    route: str | None = None
    model: str | None = None
    effort: str | None = None
    ts: float | None = None


def check(row: Row) -> tuple[Any, ...]:
    """The row as the table's values, or `Refused` naming what is not allowed."""
    if row.kind not in NAMES:
        raise Refused(f"unknown kind {row.kind!r}")
    if row.name not in NAMES[row.kind]:
        raise Refused(f"unknown name {row.name!r} for kind {row.kind!r}")
    if not isinstance(row.counts, Mapping):
        raise Refused("counts must be an object")
    counts: dict[str, int | float] = {}
    for key, value in row.counts.items():
        if key not in KEYS:
            raise Refused(f"unknown key {key!r}")
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise Refused(f"the count {key!r} is not a number")
        counts[key] = value
    for label, value, pattern in (("session id", row.session_id, _ID), ("parent session id", row.parent_session_id,
                                  _ID), ("project", row.project, _PROJECT)):
        if value is not None and (not isinstance(value, str) or not pattern.fullmatch(value)):
            raise Refused(f"the {label} is not an id")
    if row.model is not None and safe_model(row.model, row.route) is None:
        raise Refused("the model is not a model's id")
    if row.route is not None and row.route not in ROUTES:
        raise Refused(f"unknown route {row.route!r}")
    if row.effort is not None and row.effort not in EFFORTS:
        raise Refused(f"unknown effort {row.effort!r}")
    ts = time.time() if row.ts is None else row.ts
    if isinstance(ts, bool) or not isinstance(ts, (int, float)) or not math.isfinite(ts):
        raise Refused("the time is not a number")
    return (ts, row.session_id, row.parent_session_id, row.project, row.route, row.model, row.effort, row.kind,
            row.name, json.dumps(counts, sort_keys=True))


def project_hash(cwd: str | os.PathLike[str] | None) -> str | None:
    """A short hash of the project folder, for grouping by project; the path itself is never stored."""
    if not cwd:
        return None
    return hashlib.sha256(os.path.normcase(os.path.abspath(os.fspath(cwd))).encode("utf-8")).hexdigest()[:12]


def safe_id(value: Any) -> str | None:
    """`value` when it is a short id the writer takes, else None."""
    return value if isinstance(value, str) and _ID.fullmatch(value) else None


# On the routes whose ids never hold a provider's prefix (Codex's OpenAI models, Claude Code's), a `/` makes it a
# path, not an id (`notes/x`). On NVIDIA a prefix is the route's own (`nvidia/...`, `openai/...`), so a word, a `/`
# and a word (`private/plan`) has an id's shape there and is taken.
NO_PREFIX_ROUTES = frozenset({"codex", "claude"})


def safe_model(value: Any, route: str | None = None) -> str | None:
    """`value` when it has a model id's shape (`_MODEL`), else None."""
    if not (isinstance(value, str) and len(value) <= MODEL_MOST and _MODEL.fullmatch(value)):
        return None
    if route in NO_PREFIX_ROUTES and "/" in value:
        return None
    return value


def safe_effort(value: Any) -> str | None:
    return value if isinstance(value, str) and value in EFFORTS else None


# --- the database -----------------------------------------------------------------------------------------------


def db_path(state_dir: Path) -> Path:
    return Path(state_dir).expanduser() / DB_NAME


def _open_rw(state_dir: Path, busy_ms: int = BUSY_MS) -> sqlite3.Connection | None:
    """A short read-write connection to the bridge's database, never making it; None when it is not there."""
    path = db_path(state_dir)
    if not path.is_file():
        return None
    conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=rw", uri=True, timeout=busy_ms / 1000,
                           isolation_level=None)
    conn.execute(f"PRAGMA busy_timeout={int(busy_ms)}")
    return conn


def _open_ro(state_dir: Path) -> sqlite3.Connection | None:
    """A connection that writes nothing, not even WAL side files. None when there is no database. A database in
    rollback-journal mode (the header says so: `abc migrate --apply` made it before the bridge turned WAL on) is
    read with SQLite's locks, as any reader: another abc may be writing it. In WAL mode, read-only while another
    connection holds it open (its `-wal` and `-shm` are there), else as immutable, which opens no side file: no one
    has it open, and opening it read-only would need the `-shm` made."""
    path = db_path(state_dir)
    if not path.is_file():
        return None
    with path.open("rb") as fh:
        header = fh.read(100)
    wal_mode = len(header) >= 20 and header[18] == 2 and header[19] == 2
    wal, shm = path.with_name(path.name + "-wal"), path.with_name(path.name + "-shm")
    mode = "mode=ro" if not wal_mode or (wal.exists() and shm.exists()) else "mode=ro&immutable=1"
    conn = sqlite3.connect(f"{path.resolve().as_uri()}?{mode}", uri=True, timeout=BUSY_MS / 1000)
    conn.execute(f"PRAGMA busy_timeout={BUSY_MS}")
    return conn


def _columns(conn: sqlite3.Connection) -> tuple[str, ...]:
    return tuple(str(row[1]) for row in conn.execute(f"PRAGMA table_info({TABLE})"))


def _state_of(columns: tuple[str, ...]) -> str:
    """"absent", "ours" (abc's columns), or "other" (a table of that name abc did not make)."""
    return "absent" if not columns else ("ours" if columns == COLUMNS else "other")


def _table_state(conn: sqlite3.Connection) -> str:
    return _state_of(_columns(conn))


def table_state(state_dir: Path) -> tuple[str, tuple[str, ...]]:
    """The table's state ("none": no database; "absent", "ours", "other"; "unreadable") and its columns. Writes
    nothing."""
    try:
        conn = _open_ro(state_dir)
        if conn is None:
            return "none", ()
        try:
            columns = _columns(conn)
        finally:
            conn.close()
    except (sqlite3.Error, OSError, ValueError):
        return "unreadable", ()
    return _state_of(columns), columns


def recording(state_dir: Path) -> bool:
    """Whether abc's table is there; False for anything that goes wrong. Writes nothing."""
    return table_state(state_dir)[0] == "ours"


def write(state_dir: Path, rows: Iterable[Row], *, busy_ms: int = BUSY_MS) -> bool:
    """Writes the rows in one transaction. Raises `Refused` for a row it will not store, before anything is written;
    False (nothing written) when the database or the table is not there, or it is locked or cannot be written."""
    values = [check(row) for row in rows]
    if not values:
        return True
    try:
        conn = _open_rw(state_dir, busy_ms)
        if conn is None:
            return False
        try:
            if _table_state(conn) != "ours":
                return False
            conn.execute("BEGIN IMMEDIATE")
            conn.executemany(f"INSERT INTO {TABLE} (ts, session_id, parent_session_id, project, route, model, effort, "
                             "kind, name, counts_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", values)
            conn.execute("COMMIT")
            return True
        finally:
            conn.close()
    except (sqlite3.Error, OSError):
        return False


# --- the migration ----------------------------------------------------------------------------------------------


def pending_migrations(state_dir: Path) -> list[tuple[str, str]]:
    """The steps not yet applied to the database, each (id, what it does): none when abc's table is there, and none
    for a table of that name abc did not make (`table_state`), which no step can make abc's. Writes nothing."""
    return [(MIGRATION_ID, MIGRATION_TEXT)] if table_state(state_dir)[0] in ("none", "absent") else []


def apply_migrations(state_dir: Path) -> list[str]:
    """Applies the pending steps in one transaction and returns their ids. Makes the database when there is none
    (the bridge adds its own tables to it at its next start). `Refused` when a table of that name abc did not make
    is there: nothing is changed."""
    if table_state(state_dir)[0] == "other":
        raise Refused(f"{TABLE} is there with other columns")
    if not pending_migrations(state_dir):
        return []
    path = db_path(state_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=5.0, isolation_level=None)
    try:
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("BEGIN IMMEDIATE")
        try:
            if _table_state(conn) == "other":
                raise Refused(f"{TABLE} is there with other columns")
            for statement in MIGRATION:
                conn.execute(statement)
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()
    return [MIGRATION_ID]


def migrate_main(argv: Sequence[str], *, out: Callable[[str], None] = print) -> int:
    """`abc migrate`: lists what is pending and what it does; `--apply` applies it. Only on the state folder of
    `AGENT_BRIDGE_STATE_DIR` (else `~/.agent-bridge`). Two steps, each on its own file: the tracing record's table in
    `bridge.db`, and the work record's own file, `record.db` (`record.py`). With a table of the tracing record's name
    that abc did not make, nothing is changed, the work record included."""
    import argparse

    from agent_bridge.chat import record
    from agent_bridge.config import state_dir_from_env

    parser = argparse.ArgumentParser(prog="abc migrate", description="Changes to abc's database: lists them, and "
                                     "applies them only with --apply.")
    parser.add_argument("--apply", action="store_true", help="apply the pending changes")
    args = parser.parse_args(list(argv))
    state_dir = state_dir_from_env()
    path = db_path(state_dir)
    state, columns = table_state(state_dir)
    if state == "other":
        out(f"{path} has a table {TABLE} already, with other columns than abc's ({', '.join(columns)}): abc did not "
            "make it and records nothing in it. Nothing was changed. Rename or remove that table, then run "
            "`abc migrate --apply`.")
        return 1
    if state == "unreadable":
        out(f"Could not read {path}. Nothing was changed.")
        return 1
    record_path = record.db_path(state_dir)
    pending = pending_migrations(state_dir)
    record_pending = record.pending_migrations(state_dir)
    if not pending and not record_pending:
        out(f"Nothing to do: {path} has every change abc makes (tracing is on)"
            + (f", and {record_path} is made (the work record is on)." if record.recording(state_dir) else "."))
        return 0
    if not args.apply:
        for where, steps in ((path, pending), (record_path, record_pending)):
            if steps:
                out(f"Pending for {where}:")
                for step, text in steps:
                    out(f"  {step}: {text}")
        out("Nothing was changed. Run `abc migrate --apply` to apply it.")
        return 0
    made = not path.exists()
    applied: list[str] = []
    where = path  # the file being changed, named if it fails
    try:
        applied = apply_migrations(state_dir) if pending else []
        if made and applied:
            out(f"Made {path}.")
        for step in applied:
            out(f"Applied {step}: tracing is on from the next session.")
        where = record_path
        for step in record.apply_migrations(state_dir) if record_pending else []:
            out(f"Made {record_path}.")
            out(f"Applied {step}: the work record is on from the next session.")
    except record.Unsupported as exc:
        out(f"Could not make {record_path}: {exc}." + (f" ({', '.join(applied)} was applied.)" if applied else ""))
        return 1
    except (sqlite3.Error, OSError, Refused) as exc:
        done = f" ({', '.join(applied)} was applied.)" if applied else " Nothing was changed."
        out(f"Could not apply the change to {where}: {exc}.{done}")
        return 1
    return 0


# --- the writer thread --------------------------------------------------------------------------------------------


class Writer:
    """One daemon thread that does the writes in order, each with a short connection of its own. `rows` and `fold`
    never block and never raise; `flush` waits, at most `timeout`, for what was given before it."""

    def __init__(self, state_dir: Path, *, idle: float = WRITER_IDLE_SECONDS) -> None:
        self.state_dir = Path(state_dir)
        self.idle = idle
        self._jobs: queue.SimpleQueue[tuple[str, Any]] = queue.SimpleQueue()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    def rows(self, rows: Sequence[Row]) -> None:
        if rows:
            self._put(("rows", list(rows)))

    def fold(self) -> None:
        self._put(("fold", None))

    def flush(self, timeout: float = FLUSH_SECONDS) -> bool:
        done = threading.Event()
        self._put(("flush", done))
        return done.wait(timeout)

    def _put(self, job: tuple[str, Any]) -> None:
        # Under the lock, as the thread's leaving is: a job is either taken by the thread that is running or starts
        # a new one, never left behind a thread on its way out.
        with self._lock:
            self._jobs.put(job)
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name="abc-trace", daemon=True)
                self._thread.start()

    def _run(self) -> None:
        while True:
            try:
                job, value = self._jobs.get(timeout=self.idle)
            except queue.Empty:
                with self._lock:
                    if not self._jobs.empty():
                        continue  # a job came while this thread was leaving: it is taken here
                    self._thread = None  # idle: the next job starts a new thread
                    return
            try:
                if job == "rows":
                    write(self.state_dir, value)
                elif job == "fold":
                    fold(self.state_dir)
                else:
                    value.set()
            except Exception:  # noqa: BLE001 - a lost trace row is never a lost turn
                pass


_WRITERS: dict[Path, Writer] = {}


def writer_for(state_dir: Path) -> Writer:
    key = Path(state_dir).expanduser()
    if key not in _WRITERS:
        _WRITERS[key] = Writer(key)
    return _WRITERS[key]


# --- the hook's count lines -----------------------------------------------------------------------------------


def _counts_file(state_dir: Path, name: str = COUNTS) -> Path:
    return Path(state_dir).expanduser().resolve() / RESULTS / name


def _last_offset(conn: sqlite3.Connection, fold_name: str = "counts_jsonl") -> int:
    got = conn.execute(f"SELECT counts_json FROM {TABLE} WHERE kind = 'fold' AND name = ? "
                       "ORDER BY id DESC LIMIT 1", (fold_name,)).fetchone()
    if got is None:
        return 0
    try:
        offset = json.loads(got[0]).get("offset")
    except (ValueError, AttributeError):
        return 0
    return int(offset) if isinstance(offset, (int, float)) and not isinstance(offset, bool) else 0


def _read_lines(path: Path, offset: int, *, most_lines: int | None = None,
                most_bytes: int = FOLD_BYTES) -> tuple[int, list[tuple[dict[str, Any] | None, int]]]:
    """The whole lines of the count file after `offset` (from the start when the file is now shorter), at most
    `most_lines` of them and `most_bytes` of the file: where reading started, and each line (None for one that is
    not a JSON object) with the offset just after it."""
    try:
        size = path.stat().st_size
    except OSError:
        return offset, []
    if size < offset:
        offset = 0
    with path.open("rb") as fh:
        fh.seek(offset)
        data = fh.read(min(size - offset, most_bytes))
    entries: list[tuple[dict[str, Any] | None, int]] = []
    at = 0
    while most_lines is None or len(entries) < most_lines:
        cut = data.find(b"\n", at)
        if cut < 0:
            break
        try:
            line = json.loads(data[at:cut].decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            line = None
        entries.append((line if isinstance(line, dict) else None, offset + cut + 1))
        at = cut + 1
    return offset, entries


def _number(value: Any) -> int | float | None:
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) \
        else None


# A count line's time (UTC): to the microsecond in the lines written now (`big_results.line_time`), in whole seconds
# in older ones. A time read back as a whole number is taken as whole seconds (`_whole_second`).
_LINE_TIME = re.compile(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d{1,9})?Z")


def _line_time(line: Mapping[str, Any]) -> float | None:
    raw = line.get("time")
    got = _LINE_TIME.fullmatch(raw) if isinstance(raw, str) else None
    if got is None:
        return None
    try:
        whole = calendar.timegm(time.strptime(got[1], "%Y-%m-%dT%H:%M:%S"))
    except (ValueError, OverflowError):
        return None
    return float(whole) + (float("0" + got[2]) if got[2] else 0.0)


def _whole_second(ts: float) -> bool:
    """Whether a count line's time is in whole seconds (an older line): it then stands for any time in that second."""
    return ts == math.floor(ts)


def _micro(ts: float, *, stamp: bool = False) -> int:
    """A time in whole microseconds, the precision of a count line's time: a line's own time (`stamp`) as written, any
    other cut down to its microsecond. The clock may read the same tick for a call and a line's time, so a call is
    after a line only in a later microsecond, never on a tie."""
    return round(ts * 1_000_000) if stamp else math.floor(ts * 1_000_000)


def _launch_of(line: Mapping[str, Any]) -> dict[str, int | float]:
    """The line's launch number (`launch.launch_key` of the window it came from), as counts; none when it has none."""
    number = _number(line.get("launch"))
    return {"launch": number} if number is not None else {}


def rows_from_lines(lines: Iterable[Mapping[str, Any]]) -> list[Row]:
    """The rows the hook's count lines stand for: one each for a result shortened, a big result left whole because
    the command read a file, and each saved result a later command read. Nothing of a line but its numbers (its
    window's launch number among them), its time and the session's id, taken only when it has the shape of one, is
    used: the lines are checked again here."""
    rows: list[Row] = []
    for line in lines:
        session = safe_id(line.get("session"))
        ts, launch = _line_time(line), _launch_of(line)
        whole, sent, number = _number(line.get("whole")), _number(line.get("sent")), _number(line.get("result"))
        if line.get("shortened") is True and whole is not None and sent is not None:
            counts = {"whole": whole, "sent": sent, **({"result": number} if number is not None else {}), **launch}
            rows.append(Row("mechanism", "big_result", counts, session_id=session, ts=ts))
        elif line.get("why_not") == "reads a file" and whole is not None:
            rows.append(Row("mechanism", "big_result_kept", {"whole": whole, **launch}, session_id=session, ts=ts))
        fetched = line.get("fetched")
        for named in fetched if isinstance(fetched, list) else ():
            if _number(named) is not None:
                rows.append(Row("mechanism", "big_result_fetch", {"result": named, **launch}, session_id=session,
                                ts=ts))
    return rows


def rows_from_tool_lines(lines: Iterable[Mapping[str, Any]]) -> list[Row]:
    """The rows the tool server's count lines stand for: one a call of a tool the record counts (`TOOL_NAMES`), and
    for a `recall` of a result a hook kept, that result's `big_result_fetch` (its number, as the hook counted it).
    Only numbers, the time and an id of the shape of one are taken: a line's other words are never stored."""
    rows: list[Row] = []
    for line in lines:
        tool = line.get("tool")
        if tool not in TOOL_NAMES:
            continue
        session, ts, launch = safe_id(line.get("session")), _line_time(line), _launch_of(line)
        counts: dict[str, int | float] = dict(launch)
        for key in ("requests", "returned", "asked", "whole", "failed", "ms"):
            value = _number(line.get(key))
            if value is not None:
                counts[key] = value
        recalled = line.get("recalled")
        if tool == "recall":
            counts["recalled"] = int(isinstance(recalled, str) and bool(recalled))
        rows.append(Row("mechanism", f"tool_{tool}", counts, session_id=session, ts=ts))
        key = _number(line.get("recalled_key"))
        if tool == "recall" and key is not None:
            rows.append(Row("mechanism", "big_result_fetch", {"result": key, **launch}, session_id=session, ts=ts))
    return rows


# Each count file, the fold row that says how far it is folded in, and what its lines stand for.
FOLDED = ((COUNTS, "counts_jsonl", rows_from_lines), (TOOLS_COUNTS, "tools_jsonl", rows_from_tool_lines))


_INSERT = (f"INSERT INTO {TABLE} (ts, session_id, parent_session_id, project, route, model, effort, kind, name, "
           "counts_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)")


def _checked(rows: Iterable[Row]) -> list[tuple[Any, ...]]:
    values = []
    for row in rows:
        try:
            values.append(check(row))
        except Refused:
            continue  # a line the writer will not store is let go, the rest kept
    return values


def fold(state_dir: Path, *, busy_ms: int = BUSY_MS, most: int = FOLD_LINES, batch: int = FOLD_BATCH) -> int:
    """Takes the new count lines of each count file (`FOLDED`: the hooks' and the tool server's) into the table once,
    at most `most` of each (the rest at the next fold). The number of rows added (`_fold_one`)."""
    return sum(_fold_one(state_dir, name, fold_name, reader, busy_ms=busy_ms, most=most, batch=batch)
               for name, fold_name, reader in FOLDED)


def _fold_one(state_dir: Path, name: str, fold_name: str, reader: Callable[[Iterable[Mapping[str, Any]]], list[Row]],
              *, busy_ms: int, most: int, batch: int) -> int:
    """One count file's new lines, at most `most` of them. They are read and checked with no lock held; then each
    batch of `batch` lines is written in one short transaction with the offset it reaches, after checking that the
    offset stored is still the one this fold started from: when another abc has folded those lines meanwhile, this
    one stops there. The number of rows added; 0 when there is nothing new, no table of abc's, or the database cannot
    be written now."""
    path = _counts_file(state_dir, name)
    if not path.is_file():
        return 0
    added = 0
    try:
        conn = _open_rw(state_dir, busy_ms)
        if conn is None:
            return 0
        try:
            if _table_state(conn) != "ours":
                return 0
            expected = _last_offset(conn, fold_name)
            _, entries = _read_lines(path, expected, most_lines=most)
            for at in range(0, len(entries), batch):
                chunk = entries[at:at + batch]
                end = chunk[-1][1]
                values = _checked(reader(line for line, _ in chunk if line is not None))
                values.append(check(Row("fold", fold_name, {"offset": end})))
                conn.execute("BEGIN IMMEDIATE")
                try:
                    if _last_offset(conn, fold_name) != expected:  # another abc folded these lines meanwhile
                        conn.execute("ROLLBACK")
                        break
                    conn.executemany(_INSERT, values)
                    conn.execute("COMMIT")
                except BaseException:
                    conn.execute("ROLLBACK")
                    raise
                added += len(values) - 1
                expected = end
        finally:
            conn.close()
    except (sqlite3.Error, OSError, Refused):
        return added
    return added


# --- one session's counts -------------------------------------------------------------------------------------


def _counting(obj: Mapping[str, Any]) -> bool:
    """Whether a Claude Code line is one the trace counts from (`SessionTrace._claude_line`): not a streamed text."""
    kind = obj.get("type")
    if kind == "stream_event":
        event = obj.get("event") if isinstance(obj.get("event"), dict) else {}
        return event.get("type") in ("message_start", "message_delta")
    return kind in ("assistant", "result", "system")


def _guarded(method: Callable[..., Any]) -> Callable[..., Any]:
    """A trace call never raises into the session: what goes wrong loses the count, not the turn."""

    @functools.wraps(method)
    def call(*args: Any, **kwargs: Any) -> Any:
        try:
            return method(*args, **kwargs)
        except Exception:  # noqa: BLE001
            return None

    return call


def _int(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


@dataclass
class _Sub:
    """A Claude sub-agent, by the tool call that started it."""
    calls: int = 0
    adviser_calls: int = 0
    task_id: str | None = None
    reported: int = 0  # its tokens as Claude Code reports them when it ends (`task_notification`)


def limit_counts(limits: Iterable[Any]) -> dict[str, float]:
    """The windows abc knows, as keys: the 5-hour one, the week of all models, a week of one model. Any other
    window (a limit of another name) is left out."""
    counts: dict[str, float] = {}
    for limit in limits:
        name, used = str(getattr(limit, "name", "")), _number(getattr(limit, "used_percent", None))
        if used is None:
            continue
        if name in ("five_hour", "5h"):
            counts["five_hour_percent"] = used
        elif name in ("seven_day", "weekly"):
            counts["week_percent"] = used
        elif name.startswith("seven_day_") or name == "weekly_scoped":
            counts["week_model_percent"] = used
    return counts


AHEAD_MOST = 50  # Codex reports kept for a session the window is switching to, before its SessionReady is seen
CLAUDE_AHEAD_MOST = 2000  # Claude Code's counting lines kept for a session before its SessionReady is seen


class SessionTrace:
    """One window's, one `abc -p` run's or one `abc agent` job's counts, session by session; a job's rows carry its
    lead's session (`parent`), and the limits are not read for it. Made only when abc's table is there (`open`).

    It is fed the contract's events (`event`) and the raw lines its route hands it (`claude_line`,
    `subagent_instructed`, `codex_turn`, `codex_usage`), on the event loop, and gives its rows to the writer thread.
    A session's id is taken only when it has the shape of one; rows counted before it is known wait here and are
    written under it once the route gives it (`--resume <name>`, `--continue`), so one session is one trace. For
    Claude Code the model is taken from its own lines only (`system/init`, each message's `model`): what was typed
    for `--model` is never stored. The limits are read once, quietly, at the session's start, in the background, and
    a reading that comes after a switch or the end is let go; the end's reading is the last one the session's events
    gave, so closing asks nothing. `finish` ends the session and waits a short, bounded time for its rows."""

    def __init__(self, state_dir: Path, *, route: str | None, options: Any = None, parent: str | None = None,
                 writer: Writer | None = None, clock: Callable[[], float] = time.time,
                 monotonic: Callable[[], float] = time.monotonic, limits_seconds: float = LIMITS_SECONDS) -> None:
        self.state_dir = Path(state_dir)
        self.route = route if route in ROUTES else None
        self.parent = safe_id(parent)
        self.writer = writer or writer_for(self.state_dir)
        self.left_out = frozenset(getattr(options, "left_out", ()) or ())
        self.resumed = bool(getattr(options, "resume", None) or getattr(options, "continue_last", False))
        self.project = project_hash(getattr(options, "cwd", None))
        self.limits_seconds = limits_seconds
        self._clock, self._monotonic = clock, monotonic
        self.orchestrator: Any = None
        self.session_id: str | None = None
        self.model: str | None = None
        self.effort: str | None = None
        self._ahead: dict[str, list[Mapping[str, Any]]] = {}  # Codex thread -> its reports, before its session
        self._turns_ahead: dict[str, set[str]] = {}  # Codex thread -> turns started on it before its session
        # Claude Code session -> its counting lines (with the time each was read) before the trace has seen that
        # session start: its first lines, and a `/clear`ed conversation's, are read before the window's queue hands
        # the trace its SessionReady
        self._claude_ahead: dict[str, list[tuple[float, Mapping[str, Any]]]] = {}
        self._gone: set[str] = set()  # sessions ended in this window: a late sub-agent report of theirs is let go
        self._start_read: asyncio.Task[None] | None = None
        self._reset()

    @classmethod
    def open(cls, state_dir: Path, *, route: str | None, options: Any = None, **kwargs: Any) -> SessionTrace | None:
        return cls(state_dir, route=route, options=options, **kwargs) if recording(state_dir) else None

    def _reset(self) -> None:
        self.rows: list[Row] = []  # this run's rows so far, written or waiting
        self._held: list[Row] = []  # rows waiting for the session's id
        self._run = random.randrange(1, 2 ** 31)
        self._acc: dict[str, int] = {}
        self._started: float | None = None
        self._turns = 0
        self._ended = False
        self._own_tokens = False  # the route hands its tokens over raw: TurnEnded's are not added again
        self._messages: dict[str, str | None] = {}  # Claude message id -> the sub-agent's tool call, None for main
        self._current: dict[str | None, str] = {}  # the message streaming now, by sub-agent
        self._iterations: dict[str, list[Any]] = {}  # Claude message id -> its usage's iterations, latest
        self._adviser_counted: set[str] = set()
        self._adviser_blocks: set[str] = set()
        self._subs: dict[str, _Sub] = {}
        self._sub_sizes: dict[str, int] = {}  # a sub-agent's message id -> its tokens counted so far
        self._task_tool: dict[str, str] = {}
        self._instructed = 0  # `SubagentStart` hooks answered
        self._told: set[str] = set()  # the sub-agents (Claude Code's agent ids) those answers were for
        self._threads: dict[str, dict[str, int]] = {}  # Codex thread -> its total so far
        self._codex_turns: set[str] = set()  # Codex turns started in this session
        self._codex_subagents: set[str] = set()
        self._agent_tasks: set[str] = set()
        self._reopened = False
        self._last_limits: dict[str, float] = {}
        self._limits_newer = False  # a reading came after the start's

    @property
    def results_session(self) -> str | None:
        """The window's results id its route uses for abc's tool server and big-results hooks (`toolsvc/launch.py`),
        when one is on: the tool server's counts are under it."""
        value = getattr(self.orchestrator, "results_session", None)
        return value if safe_id(value) else None

    @property
    def launch(self) -> int | None:
        """This window's launch number (`launch.launch_key` of its route's `launch_id`): the count lines of the hooks
        and the tool server this window started carry the same one, so its view takes theirs only."""
        from agent_bridge.toolsvc.launch import launch_key

        return launch_key(getattr(self.orchestrator, "launch_id", None))

    def attach(self, orchestrator: Any) -> None:
        """The session's route: given this trace for its raw lines, and asked for the limits at a session's start."""
        self.orchestrator = orchestrator
        try:
            orchestrator.trace = self
        except Exception:  # noqa: BLE001
            pass

    # --- rows ---

    def _row(self, kind: str, name: str, counts: Mapping[str, Any]) -> Row:
        launch = self.launch
        return Row(kind, name, {**counts, "run": self._run, **({"launch": launch} if launch is not None else {})},
                   session_id=self.session_id, parent_session_id=self.parent, project=self.project, route=self.route,
                   model=self.model,
                   effort=self.effort, ts=self._clock())

    def _emit(self, kind: str, name: str, counts: Mapping[str, Any], *, into: list[Row] | None = None) -> None:
        row = self._row(kind, name, counts)
        check(row)
        self.rows.append(row)
        if into is not None:
            into.append(row)
        else:
            self._send([row])

    def _send(self, rows: list[Row]) -> None:
        if not rows:
            return
        if self.session_id is None:
            self._held += rows  # written once the session's id is known
        else:
            self.writer.rows(rows)

    def _adopt(self, sid: str) -> None:
        """The session's id, known only now: the rows that waited for it are written under it."""
        self.session_id = sid
        self.rows = [replace(row, session_id=sid) if row.session_id is None else row for row in self.rows]
        held, self._held = [replace(row, session_id=sid) for row in self._held], []
        self.writer.rows(held)

    def _add(self, key: str, value: Any) -> None:
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value:
            self._acc[key] = self._acc.get(key, 0) + value

    def _flush_usage(self, name: str, *, into: list[Row] | None = None) -> None:
        counts = {key: value for key, value in self._acc.items() if value}
        self._acc = {}
        if counts or name == "turn":
            self._emit("usage", name, counts, into=into)

    def pending_rows(self) -> list[Row]:
        """This run's rows so far, with what is counted and not yet written as the end would write it: one `usage`
        row more, the newest limits reading, and each sub-agent's adviser row. Changes nothing."""
        extra = {key: value for key, value in self._acc.items() if value}
        rows = [*self.rows, *([self._row("usage", "after", extra)] if extra else [])]
        if self._started is None or self._ended:
            return rows  # the end's rows, if it came, are in `rows` already
        if self._limits_newer and self._last_limits:
            rows.append(self._row("limits", "end", dict(self._last_limits)))
        rows += [self._row("mechanism", "subagent_adviser", counts) for counts in self._sub_counts()]
        return rows

    def _sub_counts(self) -> list[dict[str, Any]]:
        """Each sub-agent's counts for its `subagent_adviser` row."""
        hooked = int(SUBAGENT_HOOKED in self.left_out)
        out = []
        for sub in self._subs.values():
            counts = {"instructed": int(sub.task_id is not None and sub.task_id in self._told), "hooked": hooked,
                      "adviser_calls": sub.adviser_calls, "calls": sub.calls}
            if sub.reported:
                counts["subagent_tokens"] = sub.reported
            out.append(counts)
        return out

    # --- the contract's events ---

    @_guarded
    def event(self, event: Any) -> None:
        kind = type(event).__name__
        if kind == "SessionReady":
            sid = safe_id(event.session_id)
            if self._started is not None and not self._ended:
                if sid is None or sid == self.session_id:
                    self._settings(event)
                    return
                if self.session_id is None:  # the id the route gives once the session runs: the same session
                    self._adopt(sid)
                    self._settings(event)
                    self._replay_ahead()
                    self._replay_claude()
                    return
                self._end()  # another session in the same window (/new, /resume): the one before ends here
            self._start(event)
            return
        if self._started is None or self._ended:
            return  # outside a session nothing is counted: a turn that ends after its session has no row
        if kind == "StateChanged":
            self._settings(event)
        elif kind == "UsageUpdated" and getattr(event, "limits", None):
            counts = limit_counts(event.limits)
            if counts:
                self._last_limits.update(counts)
                self._limits_newer = True
        elif kind == "TurnEnded":
            self._turns += 1
            if not self._own_tokens and isinstance(event.usage, dict):
                self._generic_tokens(event.usage)
            self._flush_usage("turn")
        elif kind == "TaskUpdated" and event.kind == "agent":
            self._agent_tasks.add(str(event.task_id))
        elif kind == "SessionEnded":
            self._end()

    def _settings(self, event: Any) -> None:
        """The model and effort a SessionReady or StateChanged gives. Claude Code's model is taken from its own lines
        only (`claude_line`): its SessionReady may carry the `--model` given, as typed."""
        if self.route != "claude":
            self.model = safe_model(getattr(event, "model", None), self.route) or self.model
        self.effort = safe_effort(getattr(event, "effort", None)) or self.effort

    def _start(self, ready: Any) -> None:
        self._reset()
        self.session_id = safe_id(ready.session_id)
        if self.route != "claude":
            self.model = safe_model(ready.model, self.route)
        self.effort = safe_effort(ready.effort)
        self._started = self._monotonic()
        self._own_tokens = self.route in ("claude", "codex", "nvidia", "openrouter")
        self._reopened = self.resumed or bool(getattr(ready, "history_follows", False))
        self.resumed = False  # a later session of the window is reopened only as its own SessionReady says
        kept = self._claude_ahead.get(self.session_id or "", [])
        with self._at(min(kept[0][0], self._clock()) if kept else None):  # it began with its first line read
            self._emit("session", "start", {"resumed": int(self._reopened)})
        if self.route == "claude":
            parts = {part.replace("-", "_"): int(part in self.left_out) for part in _claude_switches()}
            self._emit("mechanism", "small_start", {k: v for k, v in parts.items() if k in SMALL_START_KEYS})
        self._read_limits_later()
        self.writer.fold()  # the hook's count lines from before: taken in now, never on the way out
        self._replay_ahead()
        self._replay_claude()

    def _end(self) -> None:
        if self._ended or self._started is None:
            return
        rows: list[Row] = []
        self._flush_usage("after", into=rows)
        if self._limits_newer and self._last_limits:
            self._emit("limits", "end", self._last_limits, into=rows)
        for counts in self._sub_counts():
            self._emit("mechanism", "subagent_adviser", counts, into=rows)
        subagents = len(self._subs) or len(self._codex_subagents) or len(self._agent_tasks)
        self._emit("session", "end", {"wall_s": round(self._monotonic() - self._started, 3), "turns": self._turns,
                                      "subagents": subagents, "instructed": self._instructed}, into=rows)
        self._ended = True
        if self.session_id is not None:
            self._gone.add(self.session_id)
            self._send(rows)  # the end's rows: one write
        else:
            self.writer.rows(self._held + rows)  # no id ever came: written with none, the run keeping them together
            self._held = []
        if self._start_read is not None:
            self._start_read.cancel()
            self._start_read = None

    def _generic_tokens(self, usage: Mapping[str, Any]) -> None:
        """A turn's tokens as a route with no raw counts of its own reports them (`TurnEnded.usage`): agy's names
        (`inputTokens`, new input only, `cachedReadTokens`, `cachedWriteTokens`, `outputTokens`, `thoughtTokens`),
        or the OpenAI and Anthropic ones. One call a turn: such a route gives no count of its calls."""
        get = lambda *names: next((_int(usage.get(n)) for n in names if n in usage), 0)  # noqa: E731
        cached = get("cachedReadTokens", "cache_read_input_tokens", "cached_input_tokens", "cachedInputTokens")
        total_in = get("input_tokens", "inputTokens")
        openai_style = "cached_input_tokens" in usage or "cachedInputTokens" in usage  # input counts the cached
        self._add("new_input", total_in - cached if openai_style else total_in)
        self._add("cached_read", cached)
        self._add("cache_write", get("cachedWriteTokens", "cache_creation_input_tokens"))
        self._add("output", get("output_tokens", "outputTokens"))
        self._add("reasoning", get("thoughtTokens", "reasoning_output_tokens", "reasoningOutputTokens"))
        self._add("calls", 1)

    # --- Claude Code's raw lines (`claude.py`) ---

    @_guarded
    def claude_line(self, obj: Mapping[str, Any]) -> None:
        """One line of Claude Code's, read as it comes (before the window's queue hands the trace the events read
        with it). Counted for the session the line itself names: a line of a session the trace has not seen start
        (the first, or the conversation a `/clear` began) waits for that session's SessionReady (`_replay_claude`),
        and one of a session that ended in this window is let go."""
        sid = safe_id(obj.get("session_id"))
        if sid is not None and (self._started is None or self._ended
                                or (self.session_id is not None and sid != self.session_id)):
            if sid not in self._gone and _counting(obj):
                kept = self._claude_ahead.setdefault(sid, [])
                if len(kept) < CLAUDE_AHEAD_MOST:
                    kept.append((self._clock(), obj))
            return
        self._claude_line(obj)

    def _replay_claude(self) -> None:
        """The lines kept for the session that has just started (`claude_line`), counted now, each at the time it was
        read; what was kept for any other session is let go."""
        if self.session_id is None:
            return
        kept = self._claude_ahead.pop(self.session_id, [])
        self._claude_ahead.clear()
        for at, obj in kept:
            with self._at(at):
                self._claude_line(obj)

    @contextlib.contextmanager
    def _at(self, ts: float | None) -> Iterator[None]:
        """Rows made meanwhile carry the time `ts` (none: now)."""
        if ts is None:
            yield
            return
        clock, self._clock = self._clock, (lambda: ts)
        try:
            yield
        finally:
            self._clock = clock

    def _claude_line(self, obj: Mapping[str, Any]) -> None:
        kind = obj.get("type")
        parent = obj.get("parent_tool_use_id") if isinstance(obj.get("parent_tool_use_id"), str) else None
        if kind == "assistant":
            message = obj.get("message") if isinstance(obj.get("message"), dict) else {}
            if parent is None:
                self.model = safe_model(message.get("model"), self.route) or self.model
            self._claude_message(_str_or_none(message.get("id")), parent)
            usage = message.get("usage") if isinstance(message.get("usage"), dict) else {}
            if parent and message.get("id"):
                # A sub-agent's call: its usage as the line gives it, the latest a message (its output may still
                # grow after the line: Claude Code streams no sub-agent's own message parts). Kept beside the total
                # Claude Code reports when the sub-agent ends, which is the one shown.
                size = sum(_int(usage.get(key)) for key in ("input_tokens", "cache_read_input_tokens",
                                                             "cache_creation_input_tokens", "output_tokens"))
                before = self._sub_sizes.get(str(message["id"]), 0)
                if size > before:
                    self._sub_sizes[str(message["id"])] = size
                    self._add("subagent_call_tokens", size - before)
            if isinstance(usage.get("iterations"), list) and message.get("id"):
                self._iterations[str(message["id"])] = usage["iterations"]
            for block in message.get("content") or ():
                if isinstance(block, dict) and block.get("type") == "server_tool_use" and \
                        block.get("name") == "advisor":
                    block_id = str(block.get("id") or f"{message.get('id')}:{len(self._adviser_blocks)}")
                    if block_id in self._adviser_blocks:
                        continue
                    self._adviser_blocks.add(block_id)
                    if parent:
                        self._sub(parent).adviser_calls += 1
                    self._add("adviser_calls", 1)
        elif kind == "stream_event":
            event = obj.get("event") if isinstance(obj.get("event"), dict) else {}
            if event.get("type") == "message_start":
                message = event.get("message") if isinstance(event.get("message"), dict) else {}
                mid = _str_or_none(message.get("id"))
                if mid:
                    self._current[parent] = mid
                if parent is None:
                    self.model = safe_model(message.get("model"), self.route) or self.model
                self._claude_message(mid, parent)
            elif event.get("type") == "message_delta":
                usage = event.get("usage") if isinstance(event.get("usage"), dict) else {}
                mid = self._current.get(parent)
                if mid and isinstance(usage.get("iterations"), list):
                    self._iterations[mid] = usage["iterations"]
        elif kind == "result":
            self._claude_result(obj)
        elif kind == "system":
            sub = obj.get("subtype")
            task_id, tool = _str_or_none(obj.get("task_id")), _str_or_none(obj.get("tool_use_id"))
            if sub == "init":
                self.model = safe_model(obj.get("model"), self.route) or self.model
            elif sub == "task_started" and obj.get("task_type") == "local_agent" and task_id and tool:
                self._task_tool[task_id] = tool
                self._sub(tool).task_id = task_id
            elif sub == "task_notification":
                tool = tool or (self._task_tool.get(task_id) if task_id else None)
                usage = obj.get("usage") if isinstance(obj.get("usage"), dict) else {}
                total = _int(usage.get("total_tokens"))
                if tool and total and not self._sub(tool).reported:
                    self._sub(tool).reported = total
                    if task_id and self._sub(tool).task_id is None:
                        self._sub(tool).task_id = task_id
                    self._add("subagent_tokens", total)

    def _sub(self, tool: str) -> _Sub:
        return self._subs.setdefault(tool, _Sub())

    def _claude_message(self, mid: str | None, parent: str | None) -> None:
        if not mid or mid in self._messages:
            return
        self._messages[mid] = parent
        if parent:
            self._sub(parent).calls += 1
            self._add("subagent_calls", 1)
        else:
            # A row of its own, at the time the call starts: a big result is credited only to the calls after it
            # (`summary_sentences`). Its tokens stay in the turn's row, where Claude Code reports them.
            self._emit("usage", "call", {"calls": 1})

    def _claude_result(self, obj: Mapping[str, Any]) -> None:
        usage = obj.get("usage") if isinstance(obj.get("usage"), dict) else {}
        self._add("new_input", _int(usage.get("input_tokens")))
        self._add("cached_read", _int(usage.get("cache_read_input_tokens")))
        self._add("cache_write", _int(usage.get("cache_creation_input_tokens")))
        creation = usage.get("cache_creation") if isinstance(usage.get("cache_creation"), dict) else {}
        self._add("cache_write_1h", _int(creation.get("ephemeral_1h_input_tokens")))
        self._add("output", _int(usage.get("output_tokens")))
        details = usage.get("output_tokens_details") if isinstance(usage.get("output_tokens_details"), dict) else {}
        self._add("reasoning", _int(details.get("thinking_tokens")))
        last = next((mid for mid in reversed(self._messages) if self._messages[mid] is None), None)
        if last and isinstance(usage.get("iterations"), list) and last not in self._iterations:
            self._iterations[last] = usage["iterations"]
        for mid, steps in self._iterations.items():  # the adviser's own tokens, once a message
            if mid in self._adviser_counted:
                continue
            self._adviser_counted.add(mid)
            for step in steps:
                if isinstance(step, dict) and step.get("type") == "advisor_message":
                    self._add("adviser_input", _int(step.get("input_tokens")) + _int(step.get(
                        "cache_read_input_tokens")) + _int(step.get("cache_creation_input_tokens")))
                    self._add("adviser_output", _int(step.get("output_tokens")))

    @_guarded
    def fresh_start(self, context: int, handover: int) -> None:
        """abc started this session from a handover (`handover.py`): the context set aside and the handover's size."""
        self._emit("mechanism", "fresh_start", {"context": int(context), "handover": int(handover)})

    @_guarded
    def subagent_instructed(self, agent_id: Any = None) -> None:
        """abc answered its `SubagentStart` hook for the sub-agent `agent_id` (Claude Code's id for it, the
        `task_id` its `task_started` gives): that one was told not to consult the adviser. An answer with no id
        tells no sub-agent apart, and counts for none."""
        self._instructed += 1
        if isinstance(agent_id, str) and agent_id:
            self._told.add(agent_id)

    # --- Codex's raw lines (`codex.py`) ---

    @_guarded
    def codex_turn(self, params: Mapping[str, Any]) -> None:
        """A `turn/started`: that turn is one this session ran, so its token reports are new tokens. One on a thread
        the trace has not seen its session start for yet is kept for that session."""
        turn = params.get("turn") if isinstance(params.get("turn"), dict) else {}
        if not isinstance(turn.get("id"), str):
            return
        thread = params.get("threadId")
        if self._started is not None and not self._ended and (thread is None or thread == self.session_id):
            self._codex_turns.add(turn["id"])
        elif isinstance(thread, str):
            self._turns_ahead.setdefault(thread, set()).add(turn["id"])

    @_guarded
    def codex_usage(self, params: Mapping[str, Any], *, main: bool) -> None:
        """One `thread/tokenUsage/updated`: what the thread's total grew by is one model call's tokens. A report of
        the main thread that comes before the trace has seen its session start (a switch replays the thread's held
        lines right after queueing its SessionReady) is kept and counted once that session starts. A report of a
        turn this session did not start (the thread's past, given when it is reopened) is a base, not a call."""
        usage = params.get("tokenUsage") if isinstance(params.get("tokenUsage"), dict) else {}
        total, last = usage.get("total"), usage.get("last")
        thread = str(params.get("threadId") or "")
        if not isinstance(total, dict) or not thread:
            return
        if not main and thread in self._gone and thread != self.session_id:
            return  # a late report of a session that ended here, not one of a sub-agent
        if main and (self._started is None or self._ended or (self.session_id is not None
                                                               and thread != self.session_id)):
            kept = self._ahead.setdefault(thread, [])
            if len(kept) < AHEAD_MOST:
                kept.append(params)
            return
        if self._started is None or self._ended:
            return
        main = main or thread == self.session_id
        totals = {key: _int(value) for key, value in total.items()}
        before = self._threads.get(thread)
        if main and str(params.get("turnId") or "") not in self._codex_turns:
            self._threads[thread] = totals  # the thread's past: the next report counts from here
            return
        if before is None:
            # The first report of a thread in this session. A new one (a session started here, a sub-agent's)
            # counts from zero: Codex's first report may already cover more than one request. One reopened (its
            # session or a remembered sub-agent given work again) had a total before: only this report's own
            # request is counted.
            last = last if isinstance(last, dict) else {}
            before = {key: totals[key] - _int(last.get(key)) for key in totals} if self._reopened else {}
        grown = {key: totals[key] - _int(before.get(key)) for key in totals}
        self._threads[thread] = totals
        if not any(value > 0 for value in grown.values()):
            return
        if main:
            cached = grown.get("cachedInputTokens", 0)
            self._add("new_input", grown.get("inputTokens", 0) - cached)
            self._add("cached_read", cached)
            self._add("output", grown.get("outputTokens", 0))
            self._add("reasoning", grown.get("reasoningOutputTokens", 0))
            self._add("calls", 1)
            self._flush_usage("call")  # a row a call, at its time: what came after a big result is known exactly
        else:
            self._codex_subagents.add(thread)
            self._add("subagent_calls", 1)
            self._add("subagent_tokens", grown.get("totalTokens", 0) or (
                grown.get("inputTokens", 0) + grown.get("outputTokens", 0)))

    def _replay_ahead(self) -> None:
        if self.session_id is None:
            return
        self._codex_turns |= self._turns_ahead.pop(self.session_id, set())
        self._turns_ahead.clear()
        kept = self._ahead.pop(self.session_id, [])
        self._ahead.clear()  # what was kept for any other session is for none now
        for params in kept:
            self.codex_usage(params, main=True)

    # --- the limits, read with no model turn ---

    def _read_limits_later(self) -> None:
        reader = getattr(self.orchestrator, "read_limits_quietly", None)
        if not callable(reader) or self.parent is not None:
            return
        try:
            self._start_read = asyncio.get_running_loop().create_task(self._read_start(reader, self._run))
        except RuntimeError:
            pass

    async def _read_start(self, reader: Callable[..., Any], run: int) -> None:
        try:
            limits = await reader(self.limits_seconds)
        except Exception:  # noqa: BLE001
            return
        if run != self._run or self._ended or self._started is None:
            return  # a switch or the end came first: the reading is let go, never written under another session
        counts = limit_counts(limits or ())
        if counts:
            _guarded(self._emit)("limits", "start", counts)
            if not self._limits_newer:  # a reading the session gave while this one was on its way is newer
                self._last_limits = dict(counts)

    async def finish(self) -> None:
        """The session's end, after the route is closed: its last rows (the end's limits are the last reading the
        session's events gave: nothing is asked), a short bounded wait for them, then the hook's count lines folded
        in the background."""
        _guarded(self._end)()
        try:
            await asyncio.wait_for(asyncio.to_thread(self.writer.flush, FLUSH_SECONDS), FLUSH_SECONDS + 0.25)
        except Exception:  # noqa: BLE001
            pass
        _guarded(self.writer.fold)()


SUBAGENT_HOOKED = "subagent-adviser"  # settings.CLAUDE_SUBAGENT_ADVISER


def _claude_switches() -> tuple[str, ...]:
    from agent_bridge.chat.settings import CLAUDE_SWITCHES

    return tuple(CLAUDE_SWITCHES)


def _str_or_none(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


# --- the view ---------------------------------------------------------------------------------------------------

# Measured on Claude Code 2.1.346 (`claude.py`, the small start): the tokens each part adds to every call.
SMALL_START_TOKENS = {"connectors": 15_500, "workflow": 8_600, "scheduling": 1_700, "findings": 900}
CHARS_PER_TOKEN = 4  # the rough rule for English text and code
WIDTH = 70  # a view's line is wrapped to this, so it fits a narrow /usage panel
HOOK_TIME_STEP = 1.0  # an older count line's time is whole seconds: a call is after its result from its next second on


def read_rows(state_dir: Path, *, session_ids: Iterable[str] | None = None,
              names: Iterable[tuple[str, str]] | None = None) -> list[Row] | None:
    """The table's rows (all, or those of the sessions given, of the kinds and names given), with the hook's count
    lines not folded in yet; None when not recording. Writes nothing."""
    try:
        conn = _open_ro(state_dir)
        if conn is None:
            return None
        try:
            if _table_state(conn) != "ours":
                return None
            ids = list(session_ids) if session_ids is not None else None
            where = f" WHERE session_id IN ({', '.join('?' * len(ids))})" if ids else (" WHERE 0" if ids == [] else "")
            got = conn.execute(f"SELECT ts, session_id, route, model, effort, kind, name, counts_json FROM {TABLE}"
                               f"{where} ORDER BY id", ids or ()).fetchall()
            offsets = {fold_name: _last_offset(conn, fold_name) for _, fold_name, _ in FOLDED}
        finally:
            conn.close()
    except (sqlite3.Error, OSError, ValueError):
        return None
    rows = []
    for ts, session, route, model, effort, kind, name, counts in got:
        try:
            loaded = json.loads(counts)
        except ValueError:
            continue
        rows.append(Row(kind, name, loaded if isinstance(loaded, dict) else {}, session_id=session, route=route,
                        model=model, effort=effort, ts=ts))
    for name, fold_name, reader in FOLDED:
        try:
            _, entries = _read_lines(_counts_file(state_dir, name), offsets[fold_name])
            rows += reader(line for line, _ in entries if line is not None)
        except OSError:
            pass
    wanted = set(ids) if ids is not None else None
    chosen = set(names) if names is not None else None
    return [row for row in rows if (wanted is None or row.session_id in wanted)
            and (chosen is None or (row.kind, row.name) in chosen)]


def session_rows(state_dir: Path, session_ids: Sequence[str], kinds: Sequence[str] = ("session", "usage")
                 ) -> list[Row] | None:
    """The rows of the sessions given, of the kinds given, oldest first (by time, then as written), read from the
    table alone: the hooks' count lines are not read. None when not recording or the table cannot be read. Writes
    nothing."""
    ids = [sid for sid in session_ids if safe_id(sid)]
    try:
        conn = _open_ro(state_dir)
        if conn is None:
            return None
        try:
            if _table_state(conn) != "ours":
                return None
            if not ids or not kinds:
                return []
            got = conn.execute(f"SELECT ts, session_id, route, model, effort, kind, name, counts_json FROM {TABLE} "
                               f"WHERE session_id IN ({', '.join('?' * len(ids))}) "
                               f"AND kind IN ({', '.join('?' * len(kinds))}) ORDER BY ts, id",
                               (*ids, *kinds)).fetchall()
        finally:
            conn.close()
    except (sqlite3.Error, OSError, ValueError):
        return None
    rows = []
    for ts, session, route, model, effort, kind, name, counts in got:
        try:
            loaded = json.loads(counts)
        except ValueError:
            continue
        rows.append(Row(kind, name, loaded if isinstance(loaded, dict) else {}, session_id=session, route=route,
                        model=model, effort=effort, ts=ts))
    return rows


BIG_RESULT_NAMES = {("mechanism", "big_result"), ("mechanism", "big_result_fetch"), ("mechanism", "big_result_kept")}
TOOL_ROW_NAMES = {("mechanism", f"tool_{tool}") for tool in TOOL_NAMES}
FOLDED_NAMES = BIG_RESULT_NAMES | TOOL_ROW_NAMES  # the rows of the count files: what a session's view reads from them


def _sum(rows: Iterable[Row], key: str) -> float:
    return sum(_number(row.counts.get(key)) or 0 for row in rows)


def _n(value: float) -> str:
    return f"{round(value):,}"


def _and(words: Sequence[str]) -> str:
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " and " + words[-1]


def _run_of(row: Row) -> tuple[str | None, Any]:
    return row.session_id, row.counts.get("run")


LIMIT_WORDS = {"five_hour_percent": "5-hour", "week_percent": "week", "week_model_percent": "week of the model"}


def _times(count: int) -> str:
    """How many calls, in words: once, or N times."""
    return "once" if count == 1 else f"{_n(count)} times"


def summary_sentences(rows: Sequence[Row], *, whole_record: bool) -> list[str]:
    """What each mechanism did and what it saved, in plain words, from the rows alone. The savings are estimates,
    worked out here from the stored facts (`SMALL_START_TOKENS`, `CHARS_PER_TOKEN`), and each says so. Calls are
    counted run by run (a session reopened later is a run of its own), so a saving is never counted twice."""
    out: list[str] = []
    usage = [r for r in rows if r.kind == "usage"]
    calls_by_run: dict[tuple[str | None, Any], list[Row]] = {}
    for row in usage:
        calls_by_run.setdefault(_run_of(row), []).append(row)
    starts = [r for r in rows if r.kind == "session" and r.name == "start"]
    ends = {_run_of(r): r for r in rows if r.kind == "session" and r.name == "end"}
    if whole_record:
        by_route: dict[str, int] = {}
        for row in starts:
            by_route[row.route or "other"] = by_route.get(row.route or "other", 0) + 1
        since = time.strftime("%Y-%m-%d", time.localtime(min(r.ts or 0 for r in starts))) if starts else None
        routes = ", ".join(f"{route} {count}" for route, count in sorted(by_route.items()))
        sessions = len({r.session_id or ("run", r.counts.get("run")) for r in starts})
        runs = f" ({len(starts)} runs)" if len(starts) > sessions else ""
        out.append(f"{sessions} session{'' if sessions == 1 else 's'} recorded{runs}"
                   + (f" since {since} ({routes})." if since else "."))
    calls, adviser, sub_calls = _sum(usage, "calls"), _sum(usage, "adviser_calls"), _sum(usage, "subagent_calls")
    out.append(f"Model calls: {_n(calls)}, the adviser's {_n(adviser)}, sub-agents' {_n(sub_calls)}.")
    tokens = [(key, _sum(usage, key)) for key in ("new_input", "cached_read", "cache_write", "output", "reasoning")]
    words = {"new_input": "new input", "cached_read": "read from cache", "cache_write": "written to cache",
             "output": "written", "reasoning": "of it reasoning"}
    reported = _sum(usage, "subagent_tokens")
    out.append("Tokens: " + ", ".join(f"{_n(value)} {words[key]}" for key, value in tokens) + "."
               + (f" Sub-agents' own: {_n(reported)}, as their route reports them at their end." if reported else ""))
    # (a) the small start: each run's parts left out, over that run's calls
    small = [r for r in rows if r.kind == "mechanism" and r.name == "small_start"]
    if small:
        saved = over = 0.0
        left: set[str] = set()
        for row in small:
            parts = [part for part in SMALL_START_TOKENS if row.counts.get(part)]
            left.update(parts)
            run_calls = _sum(calls_by_run.get(_run_of(row), []), "calls")
            saved += sum(SMALL_START_TOKENS[part] for part in parts) * run_calls
            over += run_calls if parts else 0
        if left:
            each = sum(SMALL_START_TOKENS[part] for part in left)
            out.append(f"Small start: {_and(sorted(left))} left out of Claude Code's start, about {_n(each)} tokens "
                       f"fewer in each call; about {_n(saved)} tokens not sent over {_n(over)} calls (an estimate; "
                       "most of them would have been read from cache).")
        else:
            out.append("Small start: every part of Claude Code's start was put back, so it saved nothing.")
    # (b) big results: each credited with the calls after it in the run it came in
    big = [r for r in rows if r.kind == "mechanism" and r.name == "big_result"]
    # within its session: a later read of it (by the hook) or a `recall` of it (by the server, counted under the
    # results id, which is the session's own id) has the same session and the same number
    fetches = {(r.session_id, r.counts.get("result")) for r in rows if r.kind == "mechanism"
               and r.name == "big_result_fetch" and r.counts.get("result") is not None}
    kept = [r for r in rows if r.kind == "mechanism" and r.name == "big_result_kept"]
    if big or kept:
        whole, sent = _sum(big, "whole"), _sum(big, "sent")
        read_again = sum(1 for r in big if (r.session_id, r.counts.get("result")) in fetches)
        saved = 0.0
        for row in big:
            at = row.ts or 0
            # the hook's time is whole seconds: a result of a run's first second is in that run
            # and of the window it came from, when the line says (two windows on one session each have a run)
            launch = row.counts.get("launch")
            runs = [s for s in starts if s.session_id == row.session_id and row.session_id is not None
                    and (launch is None or s.counts.get("launch") == launch)
                    and math.floor(s.ts or 0) <= at <= (ends[_run_of(s)].ts or 0 if _run_of(s) in ends else math.inf)]
            if not runs:
                continue
            run = _run_of(max(runs, key=lambda s: s.ts or 0))
            # a call after the result: one that started in a later microsecond than its time (a tie is not after), or
            # with an older line's whole second, from the next second on
            after = (lambda ts: ts >= at + HOOK_TIME_STEP) if _whole_second(at) else \
                (lambda ts: _micro(ts) > _micro(at, stamp=True))
            later = _sum([u for u in calls_by_run.get(run, []) if after(u.ts or 0)], "calls")
            saved += max(0.0, (_number(row.counts.get("whole")) or 0) - (_number(row.counts.get("sent")) or 0)) \
                / CHARS_PER_TOKEN * later
        line = (f"Big results: {_n(len(big))} shortened, from {_n(whole)} to {_n(sent)} characters; {_n(read_again)} "
                f"of them read again later. About {_n((whole - sent) / CHARS_PER_TOKEN)} tokens kept out of the "
                f"conversation, about {_n(saved)} over the calls after them in the same run (an estimate: 4 "
                "characters a token, and each result taken to stay in the conversation, with no compaction).")
        if kept:
            line += f" {_n(len(kept))} more left whole because the command read a file."
        out.append(line)
    # (b2) abc's tool server: what the looks returned against the size of what they read to answer
    inspects = [r for r in rows if r.kind == "mechanism" and r.name == "tool_inspect"]
    recalls = [r for r in rows if r.kind == "mechanism" and r.name == "tool_recall"]
    if inspects or recalls:
        parts = []
        if inspects:
            returned, whole = _sum(inspects, "returned"), _sum(inspects, "whole")
            failed = _sum(inspects, "failed")
            looks = _sum(inspects, 'requests')
            parts.append(f"inspect called {_times(len(inspects))} ({_n(looks)} look{'' if looks == 1 else 's'}), returning "
                         f"{_n(returned)} characters from files of {_n(whole)} characters read to answer: about "
                         f"{_n(max(0.0, whole - returned) / CHARS_PER_TOKEN)} tokens fewer than reading those files "
                         "whole (an estimate: 4 characters a token, each file taken as read once)"
                         + (f"; {_n(failed)} looks failed" if failed else ""))
        if recalls:
            fetched = [r for r in recalls if r.counts.get("recalled")]
            parts.append(f"recall called {_times(len(recalls))}, {_n(len(fetched))} of them bringing back part of a "
                         f"stored result ({_n(_sum(fetched, 'returned'))} characters of {_n(_sum(fetched, 'whole'))})")
        out.append("Tools: " + "; ".join(parts) + ".")
    # (c) sub-agents and the adviser
    subs = [r for r in rows if r.kind == "mechanism" and r.name == "subagent_adviser"]
    if subs:
        told = [r for r in subs if r.counts.get("instructed")]
        untold = [r for r in subs if not r.counts.get("instructed") and not r.counts.get("hooked")]
        unknown = len(subs) - len(told) - len(untold)
        anyway = sum(1 for r in told if r.counts.get("adviser_calls"))
        line = (f"Sub-agents: {_n(len(told))} told not to consult the adviser, {_n(anyway)} of them consulted it "
                f"anyway ({_n(_sum(told, 'adviser_calls'))} calls).")
        if untold:
            line += (f" {_n(len(untold))} not told, {_n(sum(1 for r in untold if r.counts.get('adviser_calls')))} of "
                     "them consulted it.")
        if unknown:
            line += f" {_n(unknown)} more that abc cannot say were told: no answer to its hook was for them."
        if told and untold:
            fewer = (_sum(untold, "adviser_calls") / len(untold) - _sum(told, "adviser_calls") / len(told)) * len(told)
            if fewer > 0:
                line += (f" About {_n(fewer)} adviser calls fewer (an estimate, from the rate of calls among those not "
                         "told against those told).")
        out.append(line)
    # the limits: readings, never what one session used
    limits = sorted((r for r in rows if r.kind == "limits"), key=lambda r: r.ts or 0)
    if limits and not whole_record:
        first = next((r for r in limits if r.name == "start"), None)
        last = next((r for r in reversed(limits) if r.name == "end"), None)
        parts = []
        for key, label in LIMIT_WORDS.items():
            a = _number(first.counts.get(key)) if first else None
            b = _number(last.counts.get(key)) if last else None
            if a is not None and b is not None:
                parts.append(f"{label} {a:g}% at the start, {b:g}% at the last reading")
            elif a is not None:
                parts.append(f"{label} {a:g}% at the start")
            elif b is not None:
                parts.append(f"{label} {b:g}% at the last reading")
        if parts:
            out.append("Limits: " + "; ".join(parts) + ".")
    elif limits:
        newest: dict[str, tuple[float, float]] = {}
        for row in limits:
            for key in LIMIT_WORDS:
                value = _number(row.counts.get(key))
                if value is not None:
                    newest[key] = (value, row.ts or 0)
        if newest:
            when = time.strftime("%Y-%m-%d", time.localtime(max(ts for _, ts in newest.values())))
            out.append("Limits: " + "; ".join(f"{LIMIT_WORDS[key]} {value:g}% at the last reading"
                                              for key, (value, _) in newest.items()) + f" ({when}).")
    return out


def wrap(sentences: Iterable[str], *, indent: str = "  ", width: int = WIDTH) -> list[str]:
    lines: list[str] = []
    for sentence in sentences:
        lines += textwrap.wrap(sentence, width=width, initial_indent=indent, subsequent_indent=indent + "  ",
                               break_on_hyphens=False) or [indent]
    return lines


def off_line(state_dir: Path | None) -> str:
    """The one line /usage gives when tracing is not recording, saying why. Reads the database: off the event loop,
    or at start."""
    if state_dir is not None and table_state(state_dir)[0] == "other":
        return f"  Tracing  {OTHER_TABLE}"
    return f"  Tracing  {NOT_RECORDING}"


def jobs_sentence(rows: Sequence[Row]) -> str:
    """What the jobs abc started (`abc agent`) used, all together: their rows, one run a job's session."""
    usage = [row for row in rows if row.kind == "usage"]
    ran = {_run_of(row): row.route or "other" for row in rows}
    routes: dict[str, int] = {}
    for route in ran.values():
        routes[route] = routes.get(route, 0) + 1
    calls, cached, fresh = _sum(usage, "calls"), _sum(usage, "cached_read"), _sum(usage, "new_input") + _sum(usage, "cache_write")
    return (f"Sub-agents abc started: {', '.join(f'{route} {count}' for route, count in sorted(routes.items()))}; "
            f"{_n(calls)} model call{'' if calls == 1 else 's'}, {_n(fresh)} tokens in, {_n(cached)} read from cache, "
            f"{_n(_sum(usage, 'output'))} written. They are not in the counts above.")


def usage_lines(state_dir: Path | None, session_id: str | None, rows: Sequence[Row], *, jobs: Sequence[Row] = (),
                fold_first: bool = False, off: str | None = None, also: Sequence[str | None] = ()) -> list[str]:
    """The lines the /usage panel adds: this run's counts (`rows`, the trace's own, taken on the event loop) with
    the count files' for its session from the database (and for the ids in `also`: the window's results id, under
    which the tool server counts), what each mechanism did, and what the jobs abc started used (`jobs`, their rows). Of the count files' rows only those of this window
    are taken: those that carry the launch number `rows` carry (`SessionTrace.launch`), from this run's start on, so
    another window open on the same session, and an earlier run, are left out; a row with no launch number is no
    window's, and `rows` with none take no count file's row. With `fold_first`, the new count lines are folded in
    first. Reads the database: run it off the event loop. `state_dir` None: not recording, and `off` the line that
    says so."""
    if state_dir is None:
        return [off or f"  Tracing  {NOT_RECORDING}"]
    head = "  Tracing  this session, counts only; savings are estimates"
    ran = [jobs_sentence(jobs)] if jobs else []
    if not rows:
        return [head, *wrap(ran or ["nothing counted yet"], indent="    ", width=WIDTH)]
    ids = list(dict.fromkeys(i for i in (session_id, *also) if i is not None))
    if fold_first and ids:
        fold(state_dir)
    # The count files' rows of this run only: this window's (its launch number), from the run's start on (to the
    # second for an older line, whose time is whole seconds), so an earlier run of the session in this window is left
    # out too.
    launch = next((number for row in rows if (number := _number(row.counts.get("launch"))) is not None), None)
    since = min((row.ts for row in rows if row.ts is not None), default=0.0)

    def ours(row: Row) -> bool:
        if launch is None or _number(row.counts.get("launch")) != launch:
            return False
        if row.ts is None:
            return True
        return row.ts >= math.floor(since) if _whole_second(row.ts) else _micro(row.ts, stamp=True) >= _micro(since)

    folded = (read_rows(state_dir, session_ids=ids, names=FOLDED_NAMES) or []) if ids and launch is not None else []
    every = [*rows, *(row for row in folded if ours(row))]
    return [head, *wrap([*summary_sentences(every, whole_record=False), *ran], indent="    ", width=WIDTH)]


def doctor_lines(state_dir: Path, *, off: bool = False) -> list[str]:
    """The lines `abc doctor` adds under its checks: every recorded session together. With `off` (the `tracing`
    setting), the line that says so, then what was recorded before, when there is any. Writes nothing."""
    rows = read_rows(state_dir)
    if off:
        if not rows or not any(r.kind == "session" for r in rows):
            return [OFF_SETTING_DOCTOR]
        return [OFF_SETTING_DOCTOR, OFF_SETTING_BEFORE,
                *wrap(summary_sentences(rows, whole_record=True), indent="    ", width=100)]
    if rows is None:
        return [OTHER_TABLE_DOCTOR if table_state(state_dir)[0] == "other" else NOT_RECORDING_DOCTOR]
    head = "Tracing: abc's own record on this PC, counts only; savings are estimates."
    if not any(r.kind == "session" for r in rows):
        return [head, "  No session recorded yet."]
    return [head, *wrap(summary_sentences(rows, whole_record=True), indent="  ", width=100)]

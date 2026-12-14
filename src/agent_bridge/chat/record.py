"""abc's work record: what a conversation has already worked out, kept on this PC so a later session, a sub-agent or
another model can look it up (`abc recall`, `record_cli.py`) instead of working it out again. abc writes it; a model
never does, and no model call is made to write it.

Where. Its own SQLite file, `record.db`, in abc's state folder, made only by `abc migrate --apply`
(`pending_migrations`, `apply_migrations`, listed beside the tracing record's step). With no file, or a file abc did
not make (`state`), every call here is a quiet no-op and creates nothing. The file is in SQLite's rollback-journal
mode, never WAL, so a reader opened read-only (`mode=ro`) makes no file beside it: `abc recall` works from a shell
that may only read the state folder.

What. Four tables (`SCHEMA`):
- `conversations`: abc's own id for a conversation (a new uuid), its project folder (the real path), when it was
  made and last used, and `keep_until` (none: the usual retention).
- `sessions`: a CLI's session id (with its route and model) and the conversation it belongs to. A new session starts
  a new conversation; a session reopened (`-r`, `-c`, `/resume`) joins the one it already belongs to; a Codex
  sub-agent's thread joins its parent's (`join_conversation` is the plain call for joining one).
- `entries`: one thing worked out, of a kind in `KINDS`: `owner` (the owner's message), `reply` (a turn's final
  reply, or a Codex sub-agent's answer), `unsure` (a paragraph of a reply that says something is unsure or
  unverified: a heuristic on simple cue phrases, `UNSURE_CUES`, so it misses some and catches some that are not),
  `tried` (a command that failed: its line, exit code and a short tail of its output), `looked` (a file read or a
  search made: one entry per file or search per conversation, updated, not repeated) and `changed` (a file edited:
  a later edit of the same file replaces the entry before it, which is kept with the status `replaced`). Each entry
  says who it came from (`owner`, `model`, `tool`, `sub-agent` and its name), its session, route, model and turn,
  its time, and the files it rests on with a SHA-256 of each as it was when the entry was written.
- `entries_fts`: a full-text index (FTS5) over the entries' text.

What is never kept. A whole tool result: only a failed command's last `TRIED_TAIL` characters. A turn in which a tool
of Gmail, Google Drive, Google Calendar or a browser was used (by the main model or a sub-agent, `is_connector`), or
in which a file that usually holds secrets was read or named (`toolsvc.gate.is_secret`), keeps only the owner's own
message. Every text is scrubbed before it is stored (`scrub`): spotting secrets by their shape is not perfect, so
some can get through and some plain words can be removed.

agy. Its sessions are recorded under the same rules, and nothing of them is read back yet (`READ_ROUTES`). On agy
only a read, an edit and a command show abc all they touch (and its list of steps touches nothing); a turn that used
any other tool of agy's (a sub-agent, a workflow, a timer, the web, any MCP tool, a tool not known yet) keeps only
the owner's message, and after one that hands work off (`AGY_DELEGATES`, any MCP tool) every later turn of that
session does too, also when the session is reopened and its history shows one, or has turns or steps left out. A
call that never says what it touched counts the same, and so does a command given a folder of its own. A reopened
agy session is filed only once agy has said which folder it works in (`folder`); a turn checked before then keeps
only the owner's message, and when it never says, nothing of that session is written. A command counts by the line
agy gave it (`CommandLine`), never by its title.

When. `SessionRecord` is fed as `trace.SessionTrace` is: the contract's events, and the owner's message as it is sent.
It holds a turn's entries in memory until the turn ends, then gives them, or only the owner's message, to one writer
thread (`Writer`) that opens a short connection of its own (`mode=rw`: it never makes the file) for each batch. A
locked or missing file loses the entries, never a turn. Conversations not used for `KEEP_DAYS` days are deleted when
abc next opens the record for writing, unless `keep_until` says to keep them. The `record` setting (or
`--record off`) stops new writing; what is there is kept.
"""

from __future__ import annotations

import contextlib
import fnmatch
import functools
import hashlib
import json
import os
import queue
import re
import sqlite3
import threading
import time
import uuid
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agent_bridge.toolsvc.gate import SECRET_FILES, SECRET_FOLDERS, SECRET_IN_FOLDERS, is_secret

DB_NAME = "record.db"
MIGRATION_ID = "work_record"
MIGRATION_TEXT = ("makes record.db: abc's work record of each conversation (the owner's messages, each turn's final "
                  "reply, and what the tools reported), which `abc recall` reads. bridge.db does not change.")
APPLICATION_ID = 0x61626372  # "abcr": the file is abc's work record
VERSION = 1
SCHEMA: tuple[str, ...] = (
    """CREATE TABLE conversations (
        id TEXT PRIMARY KEY,
        project TEXT,
        created REAL NOT NULL,
        last_used REAL NOT NULL,
        keep_until REAL
    )""",
    """CREATE TABLE sessions (
        session_id TEXT PRIMARY KEY,
        conversation TEXT NOT NULL,
        route TEXT,
        model TEXT,
        parent_session TEXT,
        created REAL NOT NULL
    )""",
    "CREATE INDEX sessions_conversation ON sessions(conversation)",
    """CREATE TABLE entries (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        conversation TEXT NOT NULL,
        project TEXT,
        kind TEXT NOT NULL,
        text TEXT NOT NULL,
        source TEXT NOT NULL,
        source_name TEXT,
        session_id TEXT,
        route TEXT,
        model TEXT,
        turn INTEGER,
        ts REAL NOT NULL,
        files_json TEXT,
        path TEXT,
        status TEXT NOT NULL DEFAULT 'current',
        replaces INTEGER
    )""",
    "CREATE INDEX entries_conversation ON entries(conversation, kind, status)",
    "CREATE VIRTUAL TABLE entries_fts USING fts5(text, content='entries', content_rowid='id', "
    "tokenize='porter unicode61')",
    "CREATE TRIGGER entries_ai AFTER INSERT ON entries BEGIN "
    "INSERT INTO entries_fts(rowid, text) VALUES (new.id, new.text); END",
    "CREATE TRIGGER entries_ad AFTER DELETE ON entries BEGIN "
    "INSERT INTO entries_fts(entries_fts, rowid, text) VALUES ('delete', old.id, old.text); END",
    "CREATE TRIGGER entries_au AFTER UPDATE OF text ON entries BEGIN "
    "INSERT INTO entries_fts(entries_fts, rowid, text) VALUES ('delete', old.id, old.text); "
    "INSERT INTO entries_fts(rowid, text) VALUES (new.id, new.text); END",
)
TABLES = frozenset({"conversations", "sessions", "entries", "entries_fts"})
# FTS5's own secure delete: a deleted entry's words are taken out of the search index's pages, not left in them. An
# SQLite without it (older than 3.44) refuses the option, and then no record is made (`Unsupported`).
FTS_SECURE_DELETE = "INSERT INTO entries_fts(entries_fts, rank) VALUES('secure-delete', 1)"


class Unsupported(Exception):
    """The SQLite at hand cannot keep the record as abc keeps it."""


KINDS = ("owner", "reply", "unsure", "tried", "looked", "changed")
ROUTES = ("claude", "codex", "agy")  # the routes whose sessions are recorded: NVIDIA's are not, yet
# The routes whose sessions read the record: given `abc` on their shell's PATH and the standing line, and their
# sub-agents and bridge jobs filed under the conversation. agy's sessions are written only, for now: nothing of
# theirs reaches a model (`abc recall` finds no record for an agy session, and `--carry-on` refuses one).
READ_ROUTES = ("claude", "codex")
KEEP_DAYS = 90
BUSY_MS = 250  # how long a write waits for a lock before the batch is let go
FLUSH_SECONDS = 0.5  # how long closing waits for the session's last entries to be written
WRITER_IDLE_SECONDS = 30.0
MESSAGE_MOST = 4000  # an owner's message and a reply: start and end kept
UNSURE_MOST = 1000
TRIED_TAIL = 500  # the last characters of a failed command's output
SCRUB_WINDOW = 8000  # what is scrubbed beyond a cut, so a secret the cut falls in is seen whole
LOOK_MOST = 64 * 1024  # of a search's output, what is looked through for a secrets file's name
UNSURE_LOOK_MOST = 64 * 1024  # of a reply, what is looked through for unsure paragraphs
COMMAND_MOST = 600
FILES_MOST = 20  # the files a reply rests on
HASH_MOST_BYTES = 32 * 1024 * 1024  # a bigger file is named with no hash
REMOVED = "[removed]"

_ID = re.compile(r"^[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}$")


def safe_id(value: Any) -> str | None:
    """`value` when it has the shape of a session id (a UUID, as Claude Code and Codex give one), else None."""
    return value if isinstance(value, str) and _ID.fullmatch(value) else None


_JOB_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")


def job_id(value: Any) -> str | None:
    """`value` when it has the shape of a bridge job id (`<backend>-<8 hex>`, as `jobs.py` makes one), else None."""
    return value if isinstance(value, str) and _JOB_ID.fullmatch(value) else None


# --- scrubbing ------------------------------------------------------------------------------------------------------

_NAMES = r"(?:password|passwd|pwd|passphrase|secret|token|api[_-]?key|apikey|access[_-]?key|private[_-]?key|" \
         r"client[_-]?secret|auth[_-]?token|session[_-]?key|credentials?)"
# Each pattern and what stands in its place. Order counts: a key block first, then named values, then bare shapes.
_SCRUBS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----[\s\S]*?(?:-----END [A-Z0-9 ]*PRIVATE KEY"
                r"(?: BLOCK)?-----|\Z)"), REMOVED),
    # the end of a key block whose start was cut off before the text began
    (re.compile(r"\A[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----"), REMOVED),
    # an Authorization value: a quoted one to its closing quote (spaces and scheme inside), else the scheme, of any
    # name, and the token after it
    (re.compile(r"(?i)\b(authorization[\"']?\s*[:=]\s*)(?:([\"'])(?:(?!\2)[^\n])*\2?"
                r"|(?:[a-z][\w-]*[ \t]+(?=[A-Za-z0-9._~+/=-]{8,}))?[^\s'\",;]+)"),
     lambda m: m.group(1) + (m.group(2) + REMOVED + m.group(2) if m.group(2) else REMOVED)),  # type: ignore[arg-type]
    (re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._~+/=-]{8,}"), r"\1" + REMOVED),
    (re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)([^/\s:@'\"]+):([^/\s@'\"]+)@"), r"\1\2:" + REMOVED + "@"),
    (re.compile(r"(?i)([\"']?\b[\w.-]*" + _NAMES + r"[\w.-]*[\"']?)(\s*[:=]\s*)(\"[^\"\n]*\"|'[^'\n]*'|[^\s,;&'\"]+)"),
     r"\1\2" + REMOVED),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{16,}"), REMOVED),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"), REMOVED),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"), REMOVED),
    (re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}"), REMOVED),
    (re.compile(r"\b(?:AKIA|ASIA|AIDA|AROA)[0-9A-Z]{16}\b"), REMOVED),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"), REMOVED),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{35}"), REMOVED),
    # an AWS secret key standing alone: 40 characters of its alphabet with a `/` or `+` in them, next to "aws"
    (re.compile(r"(?i)(aws[\w\s.:=\"'-]{0,40}?)(?<![A-Za-z0-9/+])[A-Za-z0-9/+]{40}(?![A-Za-z0-9/+=])"),
     r"\1" + REMOVED),
)


def scrub(text: str) -> str:
    """`text` with what looks like a password or a key replaced by `[removed]`: private key blocks, `Authorization`
    and `Bearer` values, a URL's `user:password@`, the value of a name like `password=`, `secret:`, `token=` or
    `api_key=` (the name is kept), and the shapes of common tokens (`sk-...`, `ghp_...`, `github_pat_...`, Slack's
    `xox?-...`, AWS access key ids, JWTs, Google API keys, an AWS secret key next to "aws"). Spotting secrets by their
    shape is not perfect: one of a shape not listed gets through, and a plain word after such a name is removed."""
    for pattern, instead in _SCRUBS:
        text = pattern.sub(instead, text)  # type: ignore[arg-type]
    return text


def cap(text: str, most: int) -> str:
    """`text` cut to about `most` characters: its start and its end, with a line between them."""
    if len(text) <= most:
        return text
    head, tail = most * 2 // 3, most // 3
    return f"{text[:head]}\n[... {len(text) - head - tail:,} characters left out ...]\n{text[-tail:]}"


def kept_text(text: str, most: int) -> str:
    """What is stored of a text: scrubbed, then cut. A long text is cut first to its start and its end with
    `SCRUB_WINDOW` more on each side, so the work stays small and a secret a cut falls in is still seen whole."""
    if len(text) <= most + 2 * SCRUB_WINDOW:
        return cap(scrub(text), most)
    head, tail = most * 2 // 3, most // 3
    start = scrub(text[:head + SCRUB_WINDOW])[:head]
    end = scrub(text[-(tail + SCRUB_WINDOW):])[-tail:]
    return f"{start}\n[... {len(text) - head - tail:,} characters left out ...]\n{end}"


# --- what drops a turn ----------------------------------------------------------------------------------------------

# The services whose tools leave only the owner's message of a turn: a tool's name, any route's, in lower case with
# every character that is not a letter or a digit taken out, holding one of these. Claude Code's names are
# `mcp__claude_ai_Gmail__*`, `mcp__claude_ai_Google_Drive__*`, `mcp__claude_ai_Google_Calendar__*`,
# `mcp__claude-in-chrome__*`, `mcp__Claude_Browser__*`, `mcp__computer-use__*`; Codex's are `<server>.<tool>`.
CONNECTOR_WORDS = ("gmail", "googledrive", "gdrive", "googlecalendar", "gcal", "calendar", "drive", "chrome",
                   "browser", "computeruse", "remotedevices", "playwright", "puppeteer", "webdriver")
# Codex's connectors (its apps) are tools of one server of its own: the service cannot always be told from the
# tool's name (not seen in a recording), so every tool of it counts, towards dropping.
CONNECTOR_SERVERS = ("codexapps",)
# Web search and web fetch are not the browser.
NOT_CONNECTORS = frozenset({"websearch", "webfetch"})


def _squash(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def is_connector(tool: Any) -> bool:
    """Whether a tool's name is one of Gmail, Google Drive, Google Calendar or a browser (`CONNECTOR_WORDS`), on any
    route; a tool of Codex's own connector server counts whatever its name."""
    if not isinstance(tool, str) or not tool:
        return False
    squashed = _squash(tool)
    if squashed in NOT_CONNECTORS:
        return False
    server = _squash(tool.split(".", 1)[0]) if "." in tool and not tool.startswith("mcp__") else ""
    return server in CONNECTOR_SERVERS or any(word in squashed for word in CONNECTOR_WORDS)


def _parts(path: str) -> list[str]:
    return [part for part in re.split(r"[\\/]+", path.strip().strip("'\"")) if part]


# A quick first look, so most words cost one match: a name `SECRET_FILES` could match, or a folder that holds secrets.
_SECRET_NAME = re.compile("|".join(fnmatch.translate(pattern) for pattern in SECRET_FILES))
_STORE_FOLDERS = frozenset(folder for folder, _ in SECRET_IN_FOLDERS)


def _maybe_secret(parts: list[str]) -> bool:
    names = [part.rstrip(" .").lower() for part in parts]
    return (any(name in SECRET_FOLDERS or name in _STORE_FOLDERS for name in names)
            or bool(names and _SECRET_NAME.match(names[-1])))


def secret_path(path: Any) -> bool:
    """Whether a path a tool is given to read names a file that usually holds secrets, or lies in such a folder
    (`toolsvc.gate.is_secret`), by its name only."""
    if not isinstance(path, str) or not path.strip():
        return False
    parts = _parts(path)
    return bool(parts) and _maybe_secret(parts) and is_secret(parts)


def secret_file_there(word: str, folders: Sequence[str] | None) -> bool:
    """Whether a word names a secrets file, or a file in a secrets folder, that is there: in one of `folders`, or as
    given when it is a full path. With `folders` None (the command went where abc cannot tell) the name alone
    counts. A secrets folder named on its own (`.git`, `~/.ssh`) is not a file read."""
    parts = _parts(word)
    if not parts or parts[-1].rstrip(" .").lower() in SECRET_FOLDERS:
        return False
    try:
        raw = os.path.expanduser(word.strip().strip("'\""))
        # by the path it names: `.codex/sub/../config.toml` is `.codex/config.toml`
        named = (_maybe_secret(parts) and is_secret(parts)) or _named_secret(_joined(raw))
        if folders is None:
            return named
        if os.path.isabs(raw):
            return named and os.path.exists(raw)
        for folder in folders:  # a name read where it lies: `config.toml` in `~/.codex` is Codex's own
            full = _joined(folder, raw)
            if (named or _named_secret(full)) and os.path.exists(full):
                return True
        return False
    except (OSError, ValueError):
        return False


def _joined(*parts: str) -> str:
    """A path from its parts, with `.` and `..` taken out, as the file system reads it."""
    return os.path.normpath(os.path.join(*parts))


def _named_secret(path: str) -> bool:
    parts = _parts(path)
    return bool(parts) and _maybe_secret(parts) and is_secret(parts)


_PIECES = re.compile(r"[\s'\"`()=,;<>|&{}\[\]]+")
# A command line's words in order, a quoted one whole (`"my folder/.env"`).
_WORDS = re.compile(r"\"([^\"\n]*)\"|'([^'\n]*)'|([^\s'\"`()=,;<>|&{}\[\]]+)")
COMMAND_LOOK = 20_000  # of a command line, what is looked through for a secrets file
CD_WORDS = frozenset({"cd", "chdir", "pushd", "set-location", "sl", "push-location"})
# Options that run a tool in another folder (`git -C sub`, `make -C`, `npm --prefix`): where is not followed.
DIR_OPTIONS = frozenset({"-C", "--cwd", "--directory", "--work-tree", "--git-dir", "--prefix"})
_NOT_LITERAL = re.compile(r"[$%*?`]")


def command_folders(text: str, cwd: str) -> list[str] | None:
    """The folders a command's file names are read from: the session's, and each folder it changes to by a plain
    name (`cd sub`, `Set-Location sub`), on its own and one after another. None when it goes where abc cannot tell
    (`cd $HOME`, `cd -`, `cd` alone, a `-C`-style option): then a secrets file's name counts whether or not it is
    there."""
    folders = _folders_of(_words(text), cwd)
    # a quoted command (`bash -c "cd sub && cat .env"`, `powershell -Command "..."`) is read as a command line too
    for inner in _quoted(text):
        if folders is None:
            return None
        more = command_folders(inner, cwd)
        if more is None:
            return None
        folders += [folder for folder in more if folder not in folders]
    return folders


def _quoted(text: str) -> list[str]:
    """What a command line's quoted words hold (its first `COMMAND_LOOK` characters)."""
    return [match.group(1) if match.group(1) is not None else match.group(2)
            for match in _WORDS.finditer(text[:COMMAND_LOOK]) if match.group(1) or match.group(2)]


def _folders_of(pieces: list[str], cwd: str) -> list[str] | None:
    """`command_folders` for one command line's words."""
    folders, here = [cwd], cwd
    for at, piece in enumerate(pieces):
        if piece in DIR_OPTIONS or piece.lower() in DIR_OPTIONS:
            return None
        if re.split(r"[\\/]", piece)[-1].lower().removesuffix(".exe") not in CD_WORDS:
            continue
        # its options (`--`, `-P`, `-LiteralPath`, `/d`) are passed over: the folder is the word after them
        rest = [word for word in pieces[at + 1:at + 5] if not (word == "--" or word.lower() == "/d" or (
            len(word) > 1 and word[0] == "-" and word[1:].isalpha()))]
        target = rest[0] if rest else None
        if target is None or target == "-" or _NOT_LITERAL.search(target):
            return None
        target = os.path.expanduser(target)
        here = _joined(here, target)
        folders += [_joined(cwd, target), here]
    return folders


def names_a_secret(text: Any, cwd: str) -> bool:
    """Whether a word of a command line names a secrets file that is there (`secret_file_there`, in the folders of
    `command_folders`): `cat .env` with a `.env` in the folder, `cd sub && cat .env` with one in `sub`,
    `type C:\\x\\.aws\\credentials`. A word that only has such a name (`pytest -k credentials`, `secrets.token_hex`)
    does not count, unless the command went where abc cannot tell."""
    if not isinstance(text, str):
        return False
    folders = command_folders(text, cwd)
    pieces = {piece for piece in _PIECES.split(text[:COMMAND_LOOK]) if piece} | set(_words(text))
    return any(secret_file_there(piece, folders) for piece in pieces)


def _words(text: str) -> list[str]:
    """A command line's words in order (its first `COMMAND_LOOK` characters), a quoted one whole."""
    return [next(part for part in match.groups() if part is not None)
            for match in _WORDS.finditer(text[:COMMAND_LOOK]) if any(match.groups())]


# `path:line:text`, a context line's `path-line-`, and `path:text` (a search with no line numbers; a drive's colon is
# part of the path)
_HIT = (re.compile(r"^(.+?):\d+:"), re.compile(r"^(.+?)-\d+-"), re.compile(r"^((?:[A-Za-z]:[\\/])?[^:]+):"))


def lists_a_secret_file(output: Any, folders: Sequence[str] | None) -> bool:
    """Whether a search's output (its first `LOOK_MOST` characters) comes from a secrets file that is there: by each
    line's file name (`path:line:` or a path alone on its line), never by the text that matched."""
    if not isinstance(output, str):
        return False
    for line in output[:LOOK_MOST].splitlines():
        line = line.strip()
        if not line:
            continue
        names = [match.group(1) for match in (pattern.match(line) for pattern in _HIT) if match]
        if any(secret_file_there(name, folders) for name in [*names, line]):
            return True
    return False


UNSURE_CUES = ("not sure", "unsure", "unverified", "not verified", "did not verify", "didn't verify",
               "could not verify", "couldn't verify", "not confirmed", "unconfirmed", "could not confirm",
               "couldn't confirm", "not tested", "untested", "did not test", "didn't test", "i assume", "assuming",
               "may be wrong", "might be wrong", "unclear", "not certain", "i think", "probably", "i guess",
               "needs checking", "haven't checked", "have not checked", "did not check", "didn't check",
               "not something i checked", "haven't read", "have not read", "did not read", "didn't read")


def unsure_paragraphs(text: str) -> list[str]:
    """The paragraphs of a reply that say something is unsure or unverified: a heuristic, by the phrases in
    `UNSURE_CUES`."""
    out = []
    for paragraph in re.split(r"\n\s*\n", text[:UNSURE_LOOK_MOST]):
        lowered = paragraph.lower().replace("\u2019", "'")
        if paragraph.strip() and any(cue in lowered for cue in UNSURE_CUES):
            out.append(paragraph.strip())
    return out


# --- the file -------------------------------------------------------------------------------------------------------


def db_path(state_dir: Path) -> Path:
    return Path(state_dir).expanduser() / DB_NAME


def _uri(path: Path, mode: str) -> str:
    return f"{path.resolve().as_uri()}?mode={mode}"


def open_ro(state_dir: Path, busy_ms: int = 1000) -> sqlite3.Connection | None:
    """A read-only connection to abc's record, which makes no file (it is in rollback-journal mode); None when there
    is no file or it is not abc's (`state`: a file abc did not make is never opened)."""
    path = db_path(state_dir)
    if state(state_dir) != "ours":
        return None
    conn = sqlite3.connect(_uri(path, "ro"), uri=True, timeout=busy_ms / 1000, isolation_level=None)
    conn.execute(f"PRAGMA busy_timeout={int(busy_ms)}")
    return conn


def open_rw(state_dir: Path, busy_ms: int = BUSY_MS) -> sqlite3.Connection | None:
    """A short read-write connection, never making the file; None when it is not there or not abc's."""
    path = db_path(state_dir)
    if state(state_dir) != "ours":
        return None
    conn = sqlite3.connect(_uri(path, "rw"), uri=True, timeout=busy_ms / 1000, isolation_level=None)
    try:
        conn.execute(f"PRAGMA busy_timeout={int(busy_ms)}")
        conn.execute("PRAGMA secure_delete=ON")  # what is deleted or replaced is overwritten in the file
        ours = _ours(conn)
    except BaseException:
        conn.close()
        raise
    if not ours:
        conn.close()
        return None
    return conn


def _ours(conn: sqlite3.Connection) -> bool:
    application = conn.execute("PRAGMA application_id").fetchone()[0]
    names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type IN ('table')")}
    return application == APPLICATION_ID and TABLES <= names


_HEADER = b"SQLite format 3\x00"


def _header_ours(header: bytes) -> bool:
    """Whether a database file's first 100 bytes say it is abc's record: SQLite's own, abc's `application_id`, and
    rollback-journal mode (bytes 18 and 19 are 1), which abc's record is always in."""
    return (len(header) >= 100 and header.startswith(_HEADER) and header[18] == 1 and header[19] == 1
            and int.from_bytes(header[68:72], "big") == APPLICATION_ID)


def state(state_dir: Path) -> str:
    """"none" (no file), "ours", "other" (a file abc did not make), or "unreadable". Told from the file's header
    alone, so it opens no database: a file abc did not make, in WAL mode or not, never gets a file made beside it, and
    a record another abc is writing is still abc's. Writes nothing."""
    path = db_path(state_dir)
    if not path.exists():
        return "none"
    if not path.is_file():
        return "unreadable"
    try:
        with path.open("rb") as fh:
            header = fh.read(100)
    except OSError:
        return "unreadable"
    return "ours" if _header_ours(header) else "other"


def recording(state_dir: Path) -> bool:
    return state(state_dir) == "ours"


def pending_migrations(state_dir: Path) -> list[tuple[str, str]]:
    """The step not yet applied, (id, what it does): making `record.db`, when there is none. Writes nothing."""
    return [(MIGRATION_ID, MIGRATION_TEXT)] if state(state_dir) == "none" else []


def apply_migrations(state_dir: Path) -> list[str]:
    """Makes `record.db` when there is none, whole or not at all: it is made under another name and put in place
    once every table is in it. Returns the ids applied."""
    if not pending_migrations(state_dir):
        return []
    path = db_path(state_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f"{path.name}.{uuid.uuid4().hex}.new")
    try:
        conn = sqlite3.connect(str(temp), isolation_level=None)
        try:
            conn.execute("PRAGMA journal_mode=DELETE")
            conn.execute(f"PRAGMA application_id={APPLICATION_ID}")
            conn.execute(f"PRAGMA user_version={VERSION}")
            conn.execute("BEGIN")
            for statement in SCHEMA:
                conn.execute(statement)
            try:
                conn.execute(FTS_SECURE_DELETE)
            except sqlite3.Error as exc:
                raise Unsupported(f"this SQLite ({sqlite3.sqlite_version}) cannot take deleted text out of the "
                                  f"record's search index ({exc}), so record.db was not made") from exc
            conn.execute("COMMIT")
        finally:
            conn.close()
        if path.exists():  # another abc made it meanwhile: theirs stands
            return []
        os.replace(temp, path)
    finally:
        with contextlib.suppress(OSError):
            temp.unlink()
    return [MIGRATION_ID]


# --- writing --------------------------------------------------------------------------------------------------------


@dataclass
class Entry:
    kind: str
    text: str
    source: str  # owner, model, tool, sub-agent
    source_name: str | None = None
    path: str | None = None  # the file (or the search) a `looked` or `changed` entry is about
    files: tuple[str, ...] = ()  # the files it rests on
    ts: float = 0.0
    turn: int | None = None
    # A sub-agent's own route and model, where its task names them; else the session's (`Batch`) are stored
    route: str | None = None
    model: str | None = None


@dataclass
class Batch:
    session_id: str
    route: str | None
    model: str | None
    project: str | None
    entries: list[Entry] = field(default_factory=list)
    joins: str | None = None  # a session reopened under a new id: the session whose conversation it goes on


def file_hash(path: str) -> str | None:
    """The SHA-256 of the file now; None when it is gone, not a file, or unreadable; "" when it is too big to hash."""
    try:
        if not os.path.isfile(path):
            return None
        if os.path.getsize(path) > HASH_MOST_BYTES:
            return ""
        digest = hashlib.sha256()
        with open(path, "rb") as fh:
            for block in iter(lambda: fh.read(1 << 20), b""):
                digest.update(block)
        return digest.hexdigest()
    except OSError:
        return None


def _conversation_of(conn: sqlite3.Connection, session_id: str) -> str | None:
    got = conn.execute("SELECT conversation FROM sessions WHERE session_id = ?", (session_id,)).fetchone()
    return got[0] if got else None


def ensure_session(conn: sqlite3.Connection, session_id: str, *, route: str | None, model: str | None,
                   project: str | None, now: float) -> str:
    """The conversation the session belongs to: the one it joined before (a session reopened), else a new one."""
    conv = _conversation_of(conn, session_id)
    if conv is not None:
        conn.execute("UPDATE conversations SET last_used = ? WHERE id = ?", (now, conv))
        if model:
            conn.execute("UPDATE sessions SET model = ? WHERE session_id = ?", (model, session_id))
        return conv
    conv = str(uuid.uuid4())
    conn.execute("INSERT INTO conversations (id, project, created, last_used) VALUES (?, ?, ?, ?)",
                 (conv, project, now, now))
    conn.execute("INSERT INTO sessions (session_id, conversation, route, model, created) VALUES (?, ?, ?, ?, ?)",
                 (session_id, conv, route, model, now))
    return conv


def _join(conn: sqlite3.Connection, session_id: str, conversation: str, *, route: str | None, model: str | None,
          parent: str | None, now: float) -> bool:
    if conn.execute("SELECT 1 FROM conversations WHERE id = ?", (conversation,)).fetchone() is None:
        return False
    if _conversation_of(conn, session_id) is not None:
        return _conversation_of(conn, session_id) == conversation
    conn.execute("INSERT INTO sessions (session_id, conversation, route, model, parent_session, created) "
                 "VALUES (?, ?, ?, ?, ?, ?)", (session_id, conversation, route, model, parent, now))
    conn.execute("UPDATE conversations SET last_used = ? WHERE id = ?", (now, conversation))
    return True


def join_conversation(state_dir: Path, session_id: str, conversation: str, *, route: str | None = None,
                      model: str | None = None, parent: str | None = None) -> bool:
    """Files the session `session_id` under an existing conversation, so it reads that conversation's record. False
    when there is no record, the conversation is not there, or the session already belongs to another."""
    try:
        conn = open_rw(state_dir)
        if conn is None:
            return False
        try:
            conn.execute("BEGIN IMMEDIATE")
            done = _join(conn, session_id, conversation, route=route, model=model, parent=parent, now=time.time())
            conn.execute("COMMIT" if done else "ROLLBACK")
            return done
        finally:
            conn.close()
    except (sqlite3.Error, OSError):
        return False


def prune(conn: sqlite3.Connection, now: float, days: float = KEEP_DAYS) -> int:
    """Deletes the conversations not used for `days` days, but those `keep_until` keeps; how many."""
    old = [row[0] for row in conn.execute(
        "SELECT id FROM conversations WHERE last_used < ? AND (keep_until IS NULL OR keep_until < ?)",
        (now - days * 86400, now))]
    for conv in old:
        delete_conversation(conn, conv)
    return len(old)


def delete_conversation(conn: sqlite3.Connection, conv: str) -> None:
    conn.execute("DELETE FROM entries WHERE conversation = ?", (conv,))
    conn.execute("DELETE FROM sessions WHERE conversation = ?", (conv,))
    conn.execute("DELETE FROM conversations WHERE id = ?", (conv,))


def keep(state_dir: Path, conversation: str, until: float | None) -> bool:
    """Keeps a conversation past the usual retention until `until` (None: the usual retention again)."""
    try:
        conn = open_rw(state_dir)
        if conn is None:
            return False
        try:
            return conn.execute("UPDATE conversations SET keep_until = ? WHERE id = ?",
                                (until, conversation)).rowcount == 1
        finally:
            conn.close()
    except (sqlite3.Error, OSError):
        return False


def _insert(conn: sqlite3.Connection, conv: str, project: str | None, batch: Batch, entry: Entry,
            files_json: str | None, *, replaces: int | None = None) -> int:
    cur = conn.execute(
        "INSERT INTO entries (conversation, project, kind, text, source, source_name, session_id, route, model, turn, "
        "ts, files_json, path, replaces) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (conv, project, entry.kind, entry.text, entry.source, entry.source_name, batch.session_id,
         entry.route or batch.route, entry.model or batch.model, entry.turn, entry.ts, files_json, entry.path,
         replaces))
    return int(cur.lastrowid or 0)


def session_conversation(conn: sqlite3.Connection, batch: Batch, now: float) -> str:
    """The conversation of the batch's session: the one it belongs to already; else, for a session that goes on from
    another (`joins`: Claude Code's `/clear`, a session reopened under a new id), that one's; else a new one."""
    batch.project = scrub(batch.project) if batch.project else None  # stored as any other text is
    if _conversation_of(conn, batch.session_id) is None and batch.joins:
        before = _conversation_of(conn, batch.joins)
        if before is not None and _join(conn, batch.session_id, before, route=batch.route, model=batch.model,
                                        parent=None, now=now):
            return before
    return ensure_session(conn, batch.session_id, route=batch.route, model=batch.model, project=batch.project,
                          now=now)


# One file has many spellings on Windows (`C:\x`, `c:\X`): there a file's entries are found whatever the case.
_SAME_FILE = "path = ? COLLATE NOCASE" if os.name == "nt" else "path = ?"


def write_batch(conn: sqlite3.Connection, batch: Batch, *, now: float | None = None) -> None:
    """Writes one turn's entries in one transaction, under the session's conversation."""
    now = time.time() if now is None else now
    for entry in batch.entries:  # every text once more as it is stored, whoever made the entry
        entry.text = scrub(entry.text)
        entry.source_name = scrub(entry.source_name) if entry.source_name else None
        entry.path = scrub(entry.path) if entry.path else None
        entry.files = tuple(path for path in entry.files if scrub(path) == path)  # a path scrubbing changes: left out
    hashes = {path: file_hash(path) for entry in batch.entries for path in entry.files}  # before the lock is taken

    def files_json(files: Iterable[str]) -> str | None:
        listed = [{"path": path, "sha256": hashes.get(path)} for path in files]
        return json.dumps(listed) if listed else None

    conn.execute("BEGIN IMMEDIATE")
    try:
        conv = session_conversation(conn, batch, now)
        for entry in batch.entries:
            if entry.kind not in KINDS:
                continue
            listed = files_json(entry.files)
            same = _SAME_FILE if entry.path and not entry.path.startswith("search:") else "path = ?"
            if entry.kind == "looked" and entry.path:
                got = conn.execute(f"SELECT id FROM entries WHERE conversation = ? AND kind = 'looked' AND {same} "
                                   "AND status = 'current'", (conv, entry.path)).fetchone()
                if got is not None:
                    conn.execute("UPDATE entries SET text = ?, source = ?, source_name = ?, session_id = ?, route = ?, "
                                 "model = ?, turn = ?, ts = ?, files_json = ? WHERE id = ?",
                                 (entry.text, entry.source, entry.source_name, batch.session_id,
                                  entry.route or batch.route, entry.model or batch.model, entry.turn, entry.ts, listed,
                                  got[0]))
                    continue
            if entry.kind == "changed" and entry.path:
                got = conn.execute(f"SELECT id FROM entries WHERE conversation = ? AND kind = 'changed' AND {same} "
                                   "AND status = 'current'", (conv, entry.path)).fetchone()
                new = _insert(conn, conv, batch.project, batch, entry, listed, replaces=got[0] if got else None)
                if got is not None:
                    conn.execute("UPDATE entries SET status = 'replaced' WHERE id = ? AND id != ?", (got[0], new))
                continue
            _insert(conn, conv, batch.project, batch, entry, listed)
        conn.execute("UPDATE conversations SET last_used = ? WHERE id = ?", (now, conv))
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def drop_turn(conn: sqlite3.Connection, session_id: str, turn: int, since: float) -> None:
    """Takes out what a turn kept but the owner's messages, written from `since` on: a sub-agent of that turn used a
    connector or a secrets file after it ended. A file's edits stay one line: what replaced an edit taken out now
    replaces what that edit replaced, and when nothing replaced it, what it replaced is current again."""
    where = "session_id = ? AND turn = ? AND ts >= ?"
    conn.execute("BEGIN IMMEDIATE")
    try:
        for (gone,) in conn.execute(f"SELECT id FROM entries WHERE {where} AND kind = 'changed' ORDER BY id",
                                    (session_id, turn, since)).fetchall():
            before = conn.execute("SELECT replaces FROM entries WHERE id = ?", (gone,)).fetchone()[0]
            if conn.execute("UPDATE entries SET replaces = ? WHERE replaces = ?", (before, gone)).rowcount == 0 \
                    and before is not None:
                conn.execute("UPDATE entries SET status = 'current' WHERE id = ?", (before,))
            conn.execute("DELETE FROM entries WHERE id = ?", (gone,))
        conn.execute(f"DELETE FROM entries WHERE {where} AND kind != 'owner'", (session_id, turn, since))
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


PRUNE_EVERY = 86400.0  # a long-lived abc prunes again a day later
WRITE_TRIES = 4  # a write that meets a lock is tried this many times, `RETRY_SECONDS` apart, then let go
RETRY_SECONDS = 0.25


def _locked(exc: BaseException) -> bool:
    text = str(exc).lower()
    return isinstance(exc, sqlite3.OperationalError) and ("locked" in text or "busy" in text)


class Writer:
    """One daemon thread that does the writes in order, each with a short connection of its own. Before a write it
    deletes the conversations past their time (`prune`), once, then again a day later. A write that meets a lock is
    tried again a few times, then let go. `put` never blocks and never raises; `flush` waits, at most `timeout`, for
    what was given before it."""

    def __init__(self, state_dir: Path, *, idle: float = WRITER_IDLE_SECONDS,
                 clock: Callable[[], float] = time.time) -> None:
        self.state_dir = Path(state_dir)
        self.idle = idle
        self.clock = clock
        self._jobs: queue.SimpleQueue[tuple[str, Any]] = queue.SimpleQueue()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._pruned_at: float | None = None

    def session(self, batch: Batch) -> None:
        self._put(("session", batch))

    def batch(self, batch: Batch) -> None:
        self._put(("batch", batch))

    def join(self, child: str, parent: str, route: str | None) -> None:
        self._put(("join", (child, parent, route)))

    def unjoin(self, child: str, parent: str) -> None:
        self._put(("unjoin", (child, parent)))

    def drop_turn(self, session_id: str, turn: int, since: float) -> None:
        self._put(("drop", (session_id, turn, since)))

    def flush(self, timeout: float = FLUSH_SECONDS) -> bool:
        done = threading.Event()
        self._put(("flush", done))
        return done.wait(timeout)

    def _put(self, job: tuple[str, Any]) -> None:
        with self._lock:
            self._jobs.put(job)
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name="abc-record", daemon=True)
                self._thread.start()

    def _run(self) -> None:
        while True:
            try:
                job, value = self._jobs.get(timeout=self.idle)
            except queue.Empty:
                with self._lock:
                    if not self._jobs.empty():
                        continue
                    self._thread = None
                    return
            if job == "flush":
                value.set()
                continue
            for attempt in range(WRITE_TRIES):
                try:
                    self._do(job, value)
                    break
                except Exception as exc:  # noqa: BLE001 - a lost entry is never a lost turn
                    if not _locked(exc) or attempt + 1 == WRITE_TRIES:
                        break
                    time.sleep(RETRY_SECONDS)

    def _do(self, job: str, value: Any) -> None:
        conn = open_rw(self.state_dir)
        if conn is None:
            return
        try:
            now = self.clock()
            if self._pruned_at is None or now - self._pruned_at >= PRUNE_EVERY:
                try:
                    conn.execute("BEGIN IMMEDIATE")
                    prune(conn, now)
                    conn.execute("COMMIT")
                    self._pruned_at = now  # only once it is done: a prune that met a lock is tried at the next write
                except sqlite3.Error:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
            if job == "batch":
                write_batch(conn, value, now=now)
            elif job == "drop":
                drop_turn(conn, *value)
            elif job == "session":
                conn.execute("BEGIN IMMEDIATE")
                session_conversation(conn, value, now)
                conn.execute("COMMIT")
            elif job == "join":
                child, parent, route = value
                conn.execute("BEGIN IMMEDIATE")
                conv = _conversation_of(conn, parent)
                if conv is not None:
                    _join(conn, child, conv, route=route, model=None, parent=parent, now=now)
                conn.execute("COMMIT")
            elif job == "unjoin":
                child, parent = value
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("DELETE FROM sessions WHERE session_id = ? AND parent_session = ? AND NOT EXISTS "
                             "(SELECT 1 FROM entries WHERE session_id = ?)", (child, parent, child))
                conn.execute("COMMIT")
        finally:
            conn.close()


_WRITERS: dict[Path, Writer] = {}


def writer_for(state_dir: Path) -> Writer:
    key = Path(state_dir).expanduser()
    if key not in _WRITERS:
        _WRITERS[key] = Writer(key)
    return _WRITERS[key]


# --- one session's feed ---------------------------------------------------------------------------------------------


def _guarded(method: Callable[..., Any]) -> Callable[..., Any]:
    """A record call never raises into the session: what goes wrong loses an entry, not the turn."""

    @functools.wraps(method)
    def call(*args: Any, **kwargs: Any) -> Any:
        try:
            return method(*args, **kwargs)
        except Exception:  # noqa: BLE001
            return None

    return call


READ_TOOLS = {"read": ("file_path",), "notebookread": ("notebook_path",)}
SEARCH_TOOLS = frozenset({"grep", "glob"})
PATH_KEYS = ("file_path", "notebook_path", "path")
# An edit is kept only when it happened: Claude Code says `ok`, Codex `completed`. A failed or declined one is not.
EDIT_DONE = frozenset({None, "ok", "completed", "success", "succeeded", "applied"})
SWITCH_CALLS = ("new_session", "open_session")
RUN_ENDS = ("finished", "failed", "stopped")
# agy's tools. agy 1.5.30 listed run_command, read_file, write_file, edit_file, search_web, ask_question,
# update_steps, manage_task, schedule, invoke_subagent, define_subagent, manage_subagents, send_message,
# run_workflow and swarm; an MCP tool comes as `<server>.<tool>`. Only a read and the two edits show abc all they
# touch: a read is kept once its result says it read (`AGY_READS`), an edit by its `file_edit`, and a command comes
# as a command and is read as one. Any other tool, one not known yet among them, leaves only the owner's message of
# its turn: abc cannot tell what it touched (a workflow is a script that may open any file, and was seen to walk the
# whole folder), and the web counts as the browser does.
AGY_READS = frozenset({"read_file"})
AGY_EDITS = frozenset({"write_file", "edit_file"})
# The tools that hand work to something abc does not see, which can go on after the call and come back in a later
# turn with no tool call to show it: agy's sub-agents, workflows, swarms and timers, its background tasks
# (`manage_task` sends one input), and every MCP tool (the bridge's `run` starts a job that way). After one, every
# later turn of that session keeps only the owner's message too.
AGY_DELEGATES = frozenset({"invoke_subagent", "define_subagent", "manage_subagents", "send_message", "run_workflow",
                           "swarm", "schedule", "manage_task"})
# agy's tools that touch nothing outside the session, so they change nothing of what a turn keeps: its own list of
# steps, which agy 1.5.30 was seen to update before and after each step of a plain read-and-run turn.
AGY_QUIET = frozenset({"update_steps"})
HISTORY_CUT = "history:left_out"  # the line a reopened session's history gives in place of a long turn's cut steps
# An input key that names a path, in agy's spelling (`Path`, `AbsolutePath`, `TargetFile`, `DirectoryPath`, ...)
_PATH_KEY = re.compile(r"(?i)(path|paths|file|files|dir|directory|folder)$")
_DRIVE_SLASH = re.compile(r"^[\\/](?=[A-Za-z]:(?:[\\/]|$))")  # agy wrote some paths as `/C:/...`


def _own_folder(given: Any) -> bool:
    """Whether an agy command's input names a folder of its own to run in."""
    return isinstance(given, Mapping) and any(
        isinstance(key, str) and (_PATH_KEY.search(key) or key.lower() in ("cwd", "workdir")) for key in given)


def _same_folder(one: Any, other: Any) -> bool:
    if not isinstance(one, str) or not isinstance(other, str):
        return one == other
    return os.path.normcase(os.path.normpath(one)) == os.path.normcase(os.path.normpath(other))


def named_paths(given: Any, path: Any = None, more: Any = ()) -> list[str]:
    """The paths a tool call names: `path` and `more` (an agy route's, from the call's locations) and each input
    value under a key that names a path or a file, a list of them too."""
    out = [path] if isinstance(path, str) and path.strip() else []
    out += [p for p in (more or ()) if isinstance(p, str) and p.strip()]
    if isinstance(given, Mapping):
        for key, value in given.items():
            if isinstance(key, str) and _PATH_KEY.search(key):
                out += [v for v in (value if isinstance(value, list) else [value]) if isinstance(v, str) and v.strip()]
    return out


@dataclass
class _Turn:
    entries: list[Entry] = field(default_factory=list)
    owners: list[Entry] = field(default_factory=list)
    reply: str | None = None
    files: list[str] = field(default_factory=list)
    tainted: bool = False
    checked: bool = False  # a tool, a command or an edit of the turn was checked against the session's folder

    def add_file(self, path: str) -> None:
        if all(os.path.normcase(path) != os.path.normcase(known) for known in self.files):
            self.files.append(path)


@dataclass(frozen=True)
class _Origin:
    """A turn, as a task started in it knows it: its session, its number and when it began."""

    session_id: str
    turn: int
    since: float


class SessionRecord:
    """One window's or one `abc -p` run's feed of the work record. Made only when the record is there and on (`open`).
    Fed on the event loop: the owner's message as it is sent (`owner`, taken back with `withdraw` when the send fails;
    `steer`, kept once `SteerDelivered` says the agent has it), and the contract's events (`event`). A turn's entries
    wait in memory until its `TurnEnded`; then they go to the writer thread, or only the owner's messages when the turn
    used a connector or a secrets file, or nothing when the agent never took the turn (`taken=False`). Entries of a
    session whose id is not known yet wait for it.

    Sessions. The window's sessions are one conversation: a new session id (Claude Code's own `/clear`, a Codex
    `/clear`, an id that comes in the middle of the first turn) goes on in the conversation of the session before it,
    with the turn that is open and with the turns counted on. A session opened by its id (`opening`: `/resume`, the
    picker) goes on in that session's conversation, under whatever id it comes back with.

    A sub-agent's work that comes after the turn that started it (contract rule 14) is that turn's: written under it
    at once, and when it used a connector or a secrets file, what that turn kept but the owner's messages is taken
    out again (`Writer.drop_turn`); the turn open meanwhile is not touched."""

    def __init__(self, state_dir: Path, *, route: str | None, options: Any = None, writer: Writer | None = None,
                 clock: Callable[[], float] = time.time,
                 folder: Callable[[str], str | None] | None = None) -> None:
        self.state_dir = Path(state_dir)
        self.route = route
        self.writer = writer or writer_for(self.state_dir)
        self.clock = clock
        # A route that learns late where a reopened session works (agy's `known_folder`): asked for the session's
        # folder, None while it is not known. Such a session is filed only once it is known; until then its turns
        # wait, and when it never is (a list that failed), nothing of it is written.
        self.folder = folder
        self._unfiled: str | None = None  # the session waiting for its folder
        self._pending: set[str] = set()  # agy calls that have not yet said what they touch
        self._sealed: set[str] = set()  # the agy sessions that handed work to something abc does not see
        self.cwd = getattr(options, "cwd", None) or os.getcwd()
        self.session_id: str | None = None
        self.model: str | None = getattr(options, "model", None)
        # the session asked to be reopened: one that comes back under another id goes on in its conversation
        self._reopens = safe_id(getattr(options, "resume", None))
        self._opening = bool(getattr(options, "resume", None))  # a session asked for by its id, not a fresh one
        self._joins: str | None = None  # the session this one goes on from, sent with each batch (`Batch.joins`)
        self._joins_folder: str | None = None  # the folder of the session `/clear` left, until this one is filed
        self._turn_no = 0
        self._turn = _Turn()
        self._open = False
        self._since = clock()  # when the turn open, or the last one, began
        self._held: list[Batch] = []  # turns ended before the session's id was known
        # a tool call's item id -> its tool, its input and its task (None: the main agent's)
        self._calls: dict[str, tuple[str, Any, str | None]] = {}
        self._agents: dict[str, str] = {}  # a Claude sub-agent's tool call, or a task -> its name
        self._origins: dict[str, _Origin] = {}  # a task, or a Claude sub-agent's tool call -> the turn it began in
        self._tainted_tasks: set[str] = set()
        self._ended: set[str] = set()  # the tasks whose last run has ended
        self._tainted_turns: set[_Origin] = set()
        self._steers: dict[str, str] = {}
        # The record shared with sub-agents (the `record_share` setting): a Codex sub-agent's thread and a bridge job
        # are filed under the conversation, so `abc recall` run there answers from it (`record_cli.conversation_for`).
        self.share = bool(getattr(options, "record_share", True)) and route in READ_ROUTES
        self._filed: set[str] = set()  # the sub-agents filed so far
        self._job_of: dict[str, str] = {}  # a bridge task's job id as filed: one the wire corrects is taken out
        self._runs_on: dict[str, tuple[str | None, str | None]] = {}  # a task -> the route and model it names

    @classmethod
    def open(cls, state_dir: Path, *, route: str | None, options: Any = None, **kwargs: Any) -> SessionRecord | None:
        if route not in ROUTES or not getattr(options, "record", True) or not recording(state_dir):
            return None
        return cls(state_dir, route=route, options=options, **kwargs)

    # --- the owner ---

    @_guarded
    def owner(self, text: str) -> Entry | None:
        """The owner's message, as it is sent: kept with the turn it starts. The entry, for `withdraw`."""
        if not isinstance(text, str) or not text.strip():
            return None
        entry = Entry("owner", kept_text(text, MESSAGE_MOST), "owner", ts=self.clock())
        self._turn.owners.append(entry)
        return entry

    @_guarded
    def withdraw(self, entry: Entry | None) -> None:
        """A message whose send failed: it never reached the agent (it may be sent again)."""
        if entry is not None:
            self._turn.owners = [e for e in self._turn.owners if e is not entry]

    @_guarded
    def steer(self, message_id: str, text: str) -> None:
        self._steers[message_id] = text

    @_guarded
    def steer_dropped(self, message_id: str) -> None:
        self._steers.pop(message_id, None)

    @_guarded
    def opening(self, session_id: str | None) -> None:
        """The window asks to open a saved session by its id (None: the switch was refused): the next new session id
        goes on in that session's conversation."""
        self._reopens = safe_id(session_id)
        self._opening = session_id is not None

    # --- the events ---

    @_guarded
    def event(self, event: Any) -> None:
        kind = type(event).__name__
        if self._unfiled is not None:
            self._settle()
        if kind == "SessionReady":
            self._ready(event)
        elif kind == "StateChanged" and getattr(event, "model", None):
            self.model = event.model
        elif kind == "TurnStarted":
            self._turn_no += 1
            self._open = True
            self._since = self.clock()
        elif kind == "Activity":
            step = event.event
            parent = getattr(step, "parent_id", None)
            if parent:
                self._task_step(parent, step, self._agents.get(parent))
            else:
                self._step(step, "model", None, self._turn)
        elif kind == "TaskActivity":
            self._task_step(event.task_id, event.event, self._agents.get(event.task_id))
        elif kind == "TaskAnswer":
            self._answer(event)
        elif kind == "TaskUpdated":
            self._task(event)
        elif kind == "SessionHistory" and self.route == "agy":
            self._history(event)
        elif kind == "CallFailed" and getattr(event, "call", None) in SWITCH_CALLS:
            self._reopens, self._opening = None, False
        elif kind == "SteerDelivered":
            text = self._steers.pop(event.message_id, None)
            if text is not None:
                self.owner(text)
        elif kind == "SteerReturned":
            self._steers.pop(event.message_id, None)
        elif kind == "TurnEnded":
            if getattr(event, "taken", True):
                self._end_turn()
            else:  # the agent never took it: its message did not reach the session
                self._turn = _Turn()
                self._calls.clear()
                self._pending.clear()
                self._open = False
        elif kind == "SessionEnded":
            self._end_turn()

    def _ready(self, ready: Any) -> None:
        sid = safe_id(getattr(ready, "session_id", None))
        self.model = getattr(ready, "model", None) or self.model
        before_cwd = self.cwd
        self.cwd = getattr(ready, "cwd", None) or self.cwd
        if sid is None or sid == self.session_id:
            return
        # The session left never had its folder: nothing of it is written, and the next one does not go on in its
        # conversation, which an earlier run may have filed under another folder than this one's
        left_unfiled = self._unfiled is not None
        if left_unfiled:
            self._unfiled, self._held = None, []
        before, self.session_id = (None if left_unfiled else self.session_id), sid
        self._joins_folder = None
        if self._opening:  # a session opened by its id: its own conversation, or the one of the id it was asked by
            self._joins = self._reopens if self._reopens and self._reopens != sid else None
        else:  # `/clear`, or the id of the session started: the window's conversation goes on
            self._joins = before
            self._joins_folder = before_cwd if before is not None else None
        self._reopens, self._opening = None, False
        if self.folder is not None:
            self._unfiled = sid  # filed once the route knows its folder: now, or later
            self._settle()
            return
        self._file(sid)

    def _history(self, history: Any) -> None:
        """A reopened agy session's earlier turns: when one handed work off (`AGY_DELEGATES`, an MCP tool), or older
        turns or steps of a long turn are left out so abc cannot tell, the session is sealed as if it had happened
        in this window."""
        steps = [entry for turn in getattr(history, "turns", ()) for entry in turn.entries]
        tools = [getattr(entry, "tool", None) for entry in steps
                 if getattr(entry, "kind", None) in ("tool_call", "tool_result")]
        cut = any(getattr(entry, "raw_type", None) == HISTORY_CUT for entry in steps)  # steps of a long turn left out
        if self.session_id and (getattr(history, "older", False) or cut or any(
                isinstance(tool, str) and (tool in AGY_DELEGATES or "." in tool) for tool in tools)):
            self._sealed.add(self.session_id)

    def _settle(self) -> None:
        """The session waiting for its folder, filed under it once the route knows it."""
        sid = self._unfiled
        known = self.folder(sid) if sid is not None and self.folder is not None else None
        if sid is None or not isinstance(known, str) or not known:
            return
        # The turn open now, when a tool of it was checked against another folder's files. A message that waited
        # for the folder (agy holds it, unwritten, until then) has had no tool yet: its turn is kept as any other.
        if not _same_folder(known, self.cwd) and (self._turn.checked or self._turn.entries):
            self._turn.tainted = True
        self._unfiled, self.cwd = None, known
        self._file(sid, project=known)

    def _file(self, sid: str, project: str | None = None) -> None:
        """The session filed in the record, then the turns that waited for it (under `project`, when given). A
        session that goes on from the window's last one (`/clear`) in another folder (agy's `/new` after a session
        reopened from elsewhere) starts a conversation of its own: a conversation keeps one project folder."""
        if self._joins_folder is not None and not _same_folder(self._joins_folder, self.cwd):
            self._joins = None
        self._joins_folder = None
        self.writer.session(self._batch())
        held, self._held = self._held, []
        for batch in held:
            batch.session_id, batch.joins = sid, self._joins
            if project is not None and not _same_folder(project, batch.project):
                # its tools were checked for secrets files in another folder than the session's: owner only
                batch.entries = [entry for entry in batch.entries if entry.kind == "owner"]
                batch.project = project
            if batch.entries:
                self.writer.batch(batch)

    def _here(self) -> _Origin | None:
        return _Origin(self.session_id, self._turn_no, self._since) if self.session_id else None

    def _origin(self, task: str) -> _Origin | None:
        if task not in self._origins:
            here = self._here()
            if here is None:
                return None
            self._origins[task] = here
        return self._origins[task]

    def _late(self, origin: _Origin | None) -> bool:
        """Whether a task's work comes after the turn that started it: that turn has ended, or another is open."""
        return origin is not None and not (self._open and origin == self._here())

    def _task(self, event: Any) -> None:
        name = getattr(event, "name", None) or getattr(event, "label", None)
        if name:
            self._agents.setdefault(event.task_id, name)
            if getattr(event, "item_id", None):
                self._agents.setdefault(event.item_id, name)
        runs_on = (getattr(event, "backend", None), getattr(event, "model", None))
        if any(runs_on):
            for key in (event.task_id, getattr(event, "item_id", None)):
                if key:
                    self._runs_on[key] = runs_on
        if getattr(event, "state", None) in RUN_ENDS:
            self._ended.add(event.task_id)
        else:
            self._run(event.task_id)
        # A Codex sub-agent has a thread of its own, whose id is its task's: it reads its parent's record. A bridge
        # job is filed by its job id, which the bridge gives the job's processes (`AGENT_BRIDGE_PARENT_JOB`).
        if not self.share or self.session_id is None:
            return
        kind = getattr(event, "kind", "")
        child, route = None, None
        if self.route == "codex" and kind == "agent":
            child, route = safe_id(event.task_id), self.route
        elif kind == "bridge" and getattr(event, "job_id", None):
            child, route = job_id(event.job_id), getattr(event, "backend", None)
            before = self._job_of.get(event.task_id)
            if (child and before is not None and before != child
                    and not any(job == before for task, job in self._job_of.items() if task != event.task_id)):
                # the job first found for the call (from the bridge's logs) was another's: it loses the record,
                # unless another call of this session holds it now (two calls' log matches swapped)
                self._filed.discard(before)
                self.writer.unjoin(before, self.session_id)
            if child:
                self._job_of[event.task_id] = child
        if child and child != self.session_id and child not in self._filed:
            self._filed.add(child)
            self.writer.join(child, self.session_id, route)

    def _run(self, task: str) -> None:
        """A task at work: a task that had ended and runs again (contract rule 14) is the open turn's from now on."""
        if task in self._ended:
            self._ended.discard(task)
            # what it read with a connector stays out with the turn it read it in; later work is kept as the main
            # session's later turns are
            self._tainted_tasks.discard(task)
            here = self._here()
            if self._open and here is not None:
                self._origins[task] = here
        self._origin(task)

    def _task_step(self, task: str, step: Any, name: str | None) -> None:
        self._run(task)
        origin = self._origin(task)
        if not self._late(origin):
            before = len(self._turn.entries)
            self._step(step, "sub-agent", name, self._turn, task=task)
            self._as_run_on(task, self._turn.entries[before:])
            return
        if task in self._tainted_tasks or origin in self._tainted_turns:
            return
        sink = _Turn()
        self._step(step, "sub-agent", name, sink, task=task)
        self._as_run_on(task, sink.entries)
        self._write_late(origin, sink)  # type: ignore[arg-type]

    def _as_run_on(self, task: str, made: list[Entry]) -> None:
        """The sub-agent's own route and model on its entries, where its task named them."""
        route, model = self._runs_on.get(task, (None, None))
        for entry in made:
            entry.route, entry.model = entry.route or route, entry.model or model

    def _answer(self, event: Any) -> None:
        task = event.task_id
        name = event.name or self._agents.get(task) or event.label
        self._run(task)
        origin = self._origin(task)
        entry = (Entry("reply", kept_text(event.text, MESSAGE_MOST), "sub-agent", name, ts=self.clock())
                 if isinstance(event.text, str) and event.text.strip() else None)
        if entry is not None:
            self._as_run_on(task, [entry])
        if not self._late(origin):
            if task in self._tainted_tasks:
                self._turn.tainted = True
            elif entry is not None:
                self._turn.entries.append(entry)
        elif entry is not None and task not in self._tainted_tasks and origin not in self._tainted_turns:
            self._write_late(origin, _Turn(entries=[entry]))  # type: ignore[arg-type]

    def _write_late(self, origin: _Origin, sink: _Turn) -> None:
        """A late task's work, under the turn that started it, written now."""
        if sink.tainted:
            self._tainted_turns.add(origin)
            self.writer.drop_turn(origin.session_id, origin.turn, origin.since)
            return
        if not sink.entries:
            return
        for entry in sink.entries:
            entry.turn = origin.turn
        self.writer.batch(Batch(origin.session_id, self.route, self.model, self.cwd, sink.entries,
                                joins=self._joins))

    def _taint(self, turn: _Turn, task: str | None) -> None:
        turn.tainted = True
        if task:
            self._tainted_tasks.add(task)

    def _path(self, raw: Any) -> str | None:
        if not isinstance(raw, str) or not raw.strip():
            return None
        raw = raw.strip().strip("'\"")
        if os.name == "nt":
            raw = _DRIVE_SLASH.sub("", raw)  # `/C:/x` is `C:/x`
        return os.path.normpath(raw if os.path.isabs(raw) else os.path.join(self.cwd, raw))

    def _looked(self, turn: _Turn, raw: Any, who: str, name: str | None) -> None:
        path = self._path(raw)
        if path is None:
            return
        turn.entries.append(Entry("looked", f"read {path}", "tool" if who == "model" else who, name, path=path,
                                  files=(path,), ts=self.clock()))
        turn.add_file(path)

    def _searched(self, turn: _Turn, text: str, who: str, name: str | None) -> None:
        text = kept_text(text, COMMAND_MOST)
        turn.entries.append(Entry("looked", f"searched: {text}", "tool" if who == "model" else who, name,
                                  path=f"search:{text}", ts=self.clock()))

    def _agy_tool(self, step: Any, kind: str, who: str, name: str | None, turn: _Turn, task: str | None) -> None:
        """An agy tool's start or result (`AGY_READS`, `AGY_EDITS`, `AGY_DELEGATES`). agy gives a call's start once,
        when it is first seen, and fills it in with later updates, which the route merges into the result: so the
        paths are looked at in both, and a call whose start named nothing waits (`_pending`) for its result or its
        `file_edit` to say what it touched. One that never says leaves only the owner's message of its turn."""
        tool, call = step.tool or "", step.item_id or ""
        if tool in AGY_QUIET:
            return
        if kind == "tool_call" and step.item_id:
            self._calls[step.item_id] = (tool, step.input, task)
        if tool not in AGY_READS and tool not in AGY_EDITS:
            self._taint(turn, task)
            if (tool in AGY_DELEGATES or "." in tool) and self.session_id:
                self._sealed.add(self.session_id)
            return
        paths = named_paths(step.input, step.path, getattr(step, "paths", ()))
        if any(secret_path(path) or secret_path(self._path(path)) for path in paths):
            self._taint(turn, task)
            return
        if kind == "tool_call":
            if not paths:
                self._pending.add(call)
            return
        if not paths:  # the call ended and never said what it touched
            self._taint(turn, task)
            return
        self._pending.discard(call)
        if tool in AGY_READS and step.status == "completed":  # a read that failed read nothing
            self._looked(turn, paths[0], who, name)

    def _step(self, step: Any, who: str, name: str | None, turn: _Turn, task: str | None = None) -> None:
        kind = getattr(step, "kind", None)
        if task in self._tainted_tasks:
            turn.tainted = True
        if kind in ("tool_call", "tool_result", "command", "command_result", "file_edit"):
            turn.checked = True
        if self.route == "agy" and kind in ("tool_call", "tool_result"):
            self._agy_tool(step, kind, who, name, turn, task)
        elif kind == "tool_call":
            tool, given = step.tool or "", step.input
            if step.item_id:
                self._calls[step.item_id] = (tool, given, task)
            if is_connector(tool):
                self._taint(turn, task)
                return
            if isinstance(given, Mapping):
                if tool.lower() in ("agent", "task") and step.item_id:
                    label = given.get("description") or given.get("subagent_type")
                    if isinstance(label, str) and label:
                        self._agents.setdefault(step.item_id, label)
                    self._origin(step.item_id)
                if any(secret_path(given.get(key)) or secret_path(self._path(given.get(key))) for key in PATH_KEYS):
                    self._taint(turn, task)
                    return
                lowered = tool.lower()
                if lowered in READ_TOOLS:
                    self._looked(turn, next((given.get(k) for k in READ_TOOLS[lowered] if given.get(k)), None), who,
                                 name)
                elif lowered in SEARCH_TOOLS:
                    where = given.get("path")
                    self._searched(turn, f"{tool} {given.get('pattern', '')}" + (f" in {where}" if where else ""),
                                   who, name)
            elif isinstance(given, str) and names_a_secret(given, self.cwd):
                self._taint(turn, task)
        elif kind == "command":
            command = self._agy_command(step) if self.route == "agy" else self._command_text(step)
            if step.item_id:
                self._calls[step.item_id] = (step.tool or "command", command, task)
                if self.route == "agy" and not command.strip():
                    self._pending.add(step.item_id)  # its command line may come with its result
            if self.route == "agy" and _own_folder(step.input):
                self._taint(turn, task)  # run in a folder of its own: what it names is not looked for there
                return
            if names_a_secret(command, self.cwd):
                self._taint(turn, task)
                return
            read, searched = command_files(command)
            for path in read:
                self._looked(turn, path, who, name)
            if searched:
                self._searched(turn, command, who, name)
        elif kind == "command_result":
            command = self._agy_command(step) if self.route == "agy" else self._command_text(step)
            if self.route == "agy" and _own_folder(step.input):
                self._taint(turn, task)
                return
            late = self.route == "agy" and (step.item_id or "") in self._pending  # its line comes only now
            if command.strip():
                self._pending.discard(step.item_id or "")
            if names_a_secret(command, self.cwd):
                self._taint(turn, task)
                return
            if late and command.strip():
                read, searched = command_files(command)
                for path in read:
                    self._looked(turn, path, who, name)
                if searched:
                    self._searched(turn, command, who, name)
            if command_files(command)[1] and lists_a_secret_file(step.output, command_folders(command, self.cwd)):
                self._taint(turn, task)  # a search whose results came from a secrets file
                return
            code = step.exit_code
            failed = (isinstance(code, int) and code != 0) or step.status in ("error", "failed")
            if failed:
                tail = scrub((step.output or "")[-SCRUB_WINDOW:])[-TRIED_TAIL:]
                text = f"{kept_text(command, COMMAND_MOST)}\nexit code: {code if code is not None else 'not given'}"
                if tail.strip():
                    text += f"\noutput, last part:\n{tail}"
                turn.entries.append(Entry("tried", text, "tool" if who == "model" else who, name, ts=self.clock()))
        elif kind == "tool_result":
            tool, given, _ = self._calls.get(step.item_id or "", (step.tool or "", None, None))
            tool = step.tool or tool
            if is_connector(tool):
                self._taint(turn, task)
            elif (tool or "").lower() in SEARCH_TOOLS and lists_a_secret_file(step.output, self._searched_in(given)):
                self._taint(turn, task)
        elif kind == "file_edit":
            path = self._path(step.path)
            if path is not None:  # agy's edit of several files gives each `<call id>:<n>`
                self._pending.discard(re.sub(r":\d+$", "", step.item_id or ""))
            # agy gives each diff every file its call names (`paths`), a file with no diff among them
            if any(secret_path(given) or secret_path(self._path(given)) for given in getattr(step, "paths", ()) or ()):
                self._taint(turn, task)
                return
            if path is None or step.status not in EDIT_DONE:
                return
            if secret_path(path):
                self._taint(turn, task)
                return
            turn.entries.append(Entry("changed", f"changed {path}", "tool" if who == "model" else who, name,
                                      path=path, files=(path,), ts=self.clock()))
            turn.add_file(path)
        elif kind == "message" and who == "model" and isinstance(step.text, str) and step.text.strip():
            turn.reply = step.text

    def _searched_in(self, given: Any) -> list[str] | None:
        """The folders a search tool's results are named from: the session's, and the tool's own `path`. None when
        the call is not known (a name alone then counts)."""
        if given is None:
            return None
        where = given.get("path") if isinstance(given, Mapping) else None
        if isinstance(where, str) and where.strip():
            return [self.cwd, _joined(self.cwd, os.path.expanduser(where.strip().strip("'\"")))]
        return [self.cwd]

    def _agy_command(self, step: Any) -> str:
        """An agy command's line as agy gave it (`CommandLine`); "" when agy has not given one. The route shows the
        call's title in its place, which names nothing abc can check."""
        given = step.input if isinstance(step.input, Mapping) else None  # the result carries the call's input
        line = given.get("CommandLine") if given is not None else None
        return line if isinstance(line, str) else ""

    def _command_text(self, step: Any) -> str:
        if isinstance(step.text, str) and step.text:
            return step.text
        if isinstance(step.input, str):
            return step.input
        if isinstance(step.input, Mapping) and isinstance(step.input.get("command"), str):
            return step.input["command"]
        known = self._calls.get(step.item_id or "")
        return known[1] if known and isinstance(known[1], str) else ""

    def _batch(self) -> Batch:
        return Batch(self.session_id or "", self.route, self.model, self.cwd, joins=self._joins)

    def _end_turn(self) -> None:
        turn, self._turn = self._turn, _Turn()
        # a call of a task still at work keeps what it was given: its result may come after this turn
        self._calls = {key: call for key, call in self._calls.items() if call[2] is not None
                       and call[2] not in self._ended}
        self._open = False
        if self._pending:  # an agy call that never said what it touched
            turn.tainted = True
            self._pending.clear()
        if self.session_id in self._sealed:
            turn.tainted = True  # work handed off in this session may come back in any turn
        entries = list(turn.owners)
        if turn.tainted:
            here = self._here()
            if here is not None:
                self._tainted_turns.add(here)  # its sub-agents' later work is not kept either
        else:
            entries += turn.entries
            if turn.reply:
                files = tuple(turn.files[:FILES_MOST])
                now = self.clock()  # the reply and its unsure paragraphs share their time: `abc recall` pairs them
                entries.append(Entry("reply", kept_text(turn.reply, MESSAGE_MOST), "model", files=files, ts=now))
                entries += [Entry("unsure", kept_text(paragraph, UNSURE_MOST), "model", files=files, ts=now)
                            for paragraph in unsure_paragraphs(turn.reply)]
        if not entries:
            return
        for entry in entries:
            entry.turn = self._turn_no or None
        batch = self._batch()
        batch.entries = entries
        if self.session_id is None or self._unfiled is not None:
            self._held.append(batch)
        else:
            self.writer.batch(batch)

    async def finish(self) -> None:
        """The session's end, after the route is closed: what is still open is written, with a short bounded wait."""
        import asyncio

        _guarded(self._settle)()
        _guarded(self._end_turn)()
        try:
            await asyncio.wait_for(asyncio.to_thread(self.writer.flush, FLUSH_SECONDS), FLUSH_SECONDS + 0.25)
        except Exception:  # noqa: BLE001
            pass


COMMAND_FILES_LOOK = 8000  # of a command line, what is read for the files it reads
GC_VALUED = frozenset({"-totalcount", "-tail", "-head", "-first", "-last", "-readcount", "-encoding", "-delimiter",
                       "-stream", "-filter", "-include", "-exclude", "-credential"})
GC_PATH = frozenset({"-path", "-literalpath", "-lp", "-pspath"})


def _gc_files(rest: list[str]) -> list[str]:
    """`Get-Content`'s files: its words that are not options nor an option's value (`-TotalCount 50`)."""
    files: list[str] = []
    skip = take = False
    for word in rest:
        lowered = word.lower()
        if skip:
            skip = False
        elif take:
            take = False
            files.append(word)
        elif lowered in GC_VALUED:
            skip = True
        elif lowered in GC_PATH:
            take = True
        elif not word.startswith("-"):
            files.append(word)
    return files


def command_files(command: str) -> tuple[list[str], bool]:
    """The files a command line reads (`cat x`, `Get-Content x`, `sed -n 1,9p x`), and whether it searches (`rg`,
    `grep`, `findstr`, `Select-String`): read with the words the big-results hook reads (`big_results.READERS`,
    `SEARCHERS`). A search's files are not taken as read."""
    import shlex

    from agent_bridge.chat import big_results as big
    from agent_bridge.stream_events import unwrap_shell_command

    command = unwrap_shell_command(command[:COMMAND_FILES_LOOK])  # `bash -lc '...'`, `powershell -Command '...'`
    try:
        lexer = shlex.shlex(command, posix=False, punctuation_chars=big.PUNCTUATION)
        lexer.whitespace = " \t\r"
        lexer.commenters = ""
        lexer.whitespace_split = True
        tokens = [*lexer, ";"]
    except ValueError:
        return [], False
    read: list[str] = []
    searched = False
    words: list[str] = []
    for token in tokens:
        if token and all(char in big.PUNCTUATION for char in token):
            while words and (words[0].lower() in big.PREFIXES or big._ASSIGN.match(words[0])):
                words = words[1:]
            if words:
                verb, rest = big._verb(words[0]), words[1:]
                if verb in ("gc", "get-content"):
                    read += [big._unquote(w) for w in _gc_files(rest)]
                elif verb in big.READERS:
                    read += [big._unquote(w) for w in big._reader_files(verb, rest)]
                elif verb in big.SEARCHERS:
                    searched = True
            words = []
        else:
            words.append(token)
    return read, searched


@contextlib.contextmanager
def _closing(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    try:
        yield conn
    finally:
        conn.close()


def doctor_line(state_dir: Path, *, off: bool = False) -> str:
    """The one line `abc doctor` gives about the work record. Reads only, makes no file."""
    now = state(state_dir)
    if now == "none":
        return "Work record: not made yet. `abc migrate --apply` makes it (record.db in abc's state folder)."
    if now == "unreadable":
        return f"Work record: {db_path(state_dir)} could not be read, so nothing is recorded."
    if now != "ours":
        return f"Work record: {db_path(state_dir)} is there but abc did not make it, so nothing is recorded."
    if off:
        return ('Work record: off by the setting "record" in abc\'s settings file, so nothing new is written; what '
                'is there is kept. Set it to "on", or start with `--record on`.')
    try:
        conn = open_ro(state_dir)
        assert conn is not None
        with _closing(conn):
            conversations = conn.execute("SELECT count(*) FROM conversations").fetchone()[0]
            entries = conn.execute("SELECT count(*) FROM entries").fetchone()[0]
    except (sqlite3.Error, OSError, AssertionError):
        return "Work record: on, but record.db could not be read just now."
    return (f"Work record: on ({conversations} conversation{'' if conversations == 1 else 's'}, {entries} "
            f"entr{'y' if entries == 1 else 'ies'}); a model reads its own conversation's with `abc recall`. agy's "
            "sessions are recorded too, but nothing of theirs is read back to a model yet.")


def sessions_of(conn: sqlite3.Connection, conv: str) -> Sequence[tuple[str, str | None]]:
    return conn.execute("SELECT session_id, route FROM sessions WHERE conversation = ? ORDER BY created",
                        (conv,)).fetchall()

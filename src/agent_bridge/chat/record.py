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

agy. Its sessions are recorded under the same rules and read back as the other two (`READ_ROUTES`): agy gives its
shell the session's id (`record_cli.SESSION_ENV`), and what was cut to the owner's message stays cut. On agy only a
read, an edit and a command show abc all they touch (and its list of steps touches nothing); a turn that used
any other tool of agy's (a sub-agent, a workflow, a timer, the web, any MCP tool, a tool not known yet) keeps only
the owner's message, and after one that hands work off (`AGY_DELEGATES`, any MCP tool) every later turn of that
session does too, also when the session is reopened and its history shows one, or has turns or steps left out. A
call that never says what it touched counts the same, and so does a command given a folder of its own. A reopened
agy session is filed only once agy has said which folder it works in (`folder`); a turn checked before then keeps
only the owner's message, and when it never says, none of that session's turns is written (a session on record from
before still has its row take the model agy names, `Writer.model`). A command counts by the line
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
# sub-agents and bridge jobs filed under the conversation (agy's route shows abc neither, so none is filed there).
READ_ROUTES = ("claude", "codex", "agy")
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


# --- who a session's input goes to ------------------------------------------------------------------------------------

# Claude Code's input goes to Anthropic, Codex's to OpenAI, NVIDIA's to NVIDIA. agy is Google's service, whatever model
# it runs, and it serves other makers' models too: a session or a job on agy (the bridge's `neon`, and its shortcuts
# such as `agy-claude`) goes to Google and to the model's maker. A route is read as the bridge reads a backend: through
# its registry of backends and their spellings (`backends.registry`: `claude-code` and `anthropic` are Claude Code,
# `gpt` and `openai` Codex, `nim` NVIDIA, `agy` and `agy-claude` neon), so abc's own route names are read the same way.
# Only the names in `PLACED` are providers abc can name; anything else (a model abc cannot place, `UNKNOWN_MAKER`; a
# backend it does not know; none) is never taken as one the conversation has been on, nor as one already told of.
UNKNOWN_MAKER = "the maker of agy's model"
PLACED = frozenset({"Anthropic", "OpenAI", "Google", "NVIDIA"})
_BY_BACKEND = {"claude": "Anthropic", "codex": "OpenAI", "nvidia": "NVIDIA"}  # neon: Google and the model's maker
_MAKERS = ((re.compile(r"(?:^|[-_/])(?:claude|opus|sonnet|haiku)(?:[-_.]|$)", re.I), "Anthropic"),
           (re.compile(r"(?:^|[-_/])(?:gpt|oss)(?:[-_.]|$)", re.I), "OpenAI"),
           (re.compile(r"(?:^|[-_/])(?:gemini|neon|carbon|hydrogen)(?:[-_.]|$)", re.I), "Google"))
# A bridge job on neon with no model runs on the bridge's default, as the bridge reads it (`config.py`)
_NEON_DEFAULT_ENV, _NEON_DEFAULT = "AGENT_BRIDGE_NEON_MODEL", "neon-high"


def _backend(route: str | None) -> Any:
    """The bridge's adapter for `route` in any spelling it takes, or None."""
    if not route or not route.strip():
        return None
    try:
        from agent_bridge.backends.registry import get_adapter_optional

        return get_adapter_optional(route)
    except Exception:  # noqa: BLE001 - a registry that cannot be read places nothing
        return None


def providers(route: str | None, model: str | None = None, *, job: bool = False) -> frozenset[str]:
    """The providers a session or a job on `route` sends its input to. The model counts on agy only: the one named, else
    the one a shortcut stands for (`agy-claude`), else for a bridge job (`job`) the bridge's default; a session's own
    with none is not known (`UNKNOWN_MAKER`)."""
    adapter = _backend(route)
    name = getattr(adapter, "name", None)
    if name in _BY_BACKEND:
        return frozenset({_BY_BACKEND[name]})
    if name == "neon":
        hint = (model or "").strip() or (adapter.resolve_alias_model_hint(route, None) or "")
        if not hint and job:
            hint = os.environ.get(_NEON_DEFAULT_ENV, "").strip() or _NEON_DEFAULT
        maker = next((who for shape, who in _MAKERS if hint and shape.search(hint)), UNKNOWN_MAKER)
        return frozenset({"Google", maker})
    return frozenset({f"the provider of {route}" if route else "an unknown provider"})


def on_agy(route: str | None) -> bool:
    """Whether `route` is agy, in any spelling the bridge takes (abc's `agy`, the bridge's `neon`, `agy-claude`)."""
    return getattr(_backend(route), "name", None) == "neon"


# The line the owner is shown the first time a sub-agent or a bridge job on a provider the conversation has never been
# on is given its record (`SessionRecord.take_lines`), and the first time an agy session goes on at a model of a maker
# the conversation has never been on (a model switched to, a session reopened at another model): the same notice as a
# carry-on's (`carry.CROSS`). It warns, and blocks nothing; `"record_share": "off"` gives such a job nothing.
SHARED = ("This conversation's record goes to another provider for the first time: whatever {who} finds with abc "
          "recall goes to {provider}.")
SHARED_JOB = "the bridge job {job} on {route}"
SHARED_AGENT = "the sub-agent"
SHARED_MODEL = "agy on {model}"
SHARED_AGY = "agy"  # at a model agy did not name
SHARED_SESSION = "this session"  # a session on another route: its route decides its provider, so seldom said


def provider_words(names: Iterable[str]) -> str:
    """`Google`, `Google and Anthropic`: the providers named, Google (agy's own service) first, the unknown maker
    last."""
    names = set(names)
    named = sorted(names - {UNKNOWN_MAKER}, key=lambda name: (name != "Google", name))
    named += [UNKNOWN_MAKER] if UNKNOWN_MAKER in names else []
    return named[0] if len(named) == 1 else ", ".join(named[:-1]) + " and " + named[-1]


def conversation_providers(conn: sqlite3.Connection, conversation: str) -> frozenset[str]:
    """The providers the conversation has been on, from what the record holds: the route and model of each of its
    sessions (a sub-agent's and a bridge job's included) and of each of its entries. Only what is stored counts, never
    today's defaults: a row on agy with no model (a job filed before its model was kept, or one that never named it)
    counts as Google only, never as a maker. Anything not in `PLACED` is left out, so it is never taken as known."""
    rows = conn.execute("SELECT route, model FROM sessions WHERE conversation = ? UNION "
                        "SELECT route, model FROM entries WHERE conversation = ?", (conversation, conversation))
    seen: set[str] = set()
    for route, model in rows:
        if not route:
            continue
        if on_agy(route) and not (model or "").strip():
            seen.add("Google")
        else:
            seen |= providers(route, model)
    return frozenset(seen & PLACED)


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


_ABC_TOOL = re.compile(r"\babc(?:\.\w+)?[\"']?\s+tool\s+(call|result)\b([^\n;|&]*)", re.I)
_OPTION = re.compile(r"\s--(?:file|wait)(?:=|\s+)(?:\"[^\"]*\"|'[^']*'|\S+)")


def reaches_connector(command: str) -> bool:
    """Whether a command uses one of those services through abc (`abc tool call SERVER TOOL`), by the names of the server and
    the tool. `abc tool result` names neither, so it counts, towards dropping."""
    def named(rest: str) -> str:
        return " ".join(word.strip("\"'") for word in _OPTION.sub(" ", rest).split()[:2])

    return any(found[1].lower() == "result" or is_connector(named(found[2])) for found in _ABC_TOOL.finditer(command))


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
    if not parts:
        return False
    # also by the path it names, `.` and `..` taken out: `.env/.` is `.env`, as Windows opens it
    return (_maybe_secret(parts) and is_secret(parts)) or _named_secret(_joined(path.strip().strip("'\"")))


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
    tell: Tell | None = None  # told when filing the session puts its conversation on a new provider (`_row`)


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


# --- the one place a session's row gets its route and model ---------------------------------------------------------
#
# Whether a conversation has been on a provider is read from the record (`conversation_providers`), so the owner is
# told when a row would put it on one it has never been on, at the moment the row is written, and in the same
# transaction: every insert or change of a session row's route or model goes through `_row` (a main session filed,
# reopened, gone on after `/clear` or a carry-on, or at another model; a sub-agent or bridge job filed, or naming its
# route or model later). `_decide` is the decision, and it only reads: a write the writer cannot make is decided the
# same way through a read-only connection (`Writer._unwritten`), since `abc recall` still reads the record then.

NOTHING: frozenset[str] = frozenset()


@dataclass(frozen=True)
class Tell:
    """Who is told, and how, when a write puts a conversation on providers it has never been on: `said` is called with
    the conversation and those providers; `job` marks a bridge job (on neon with no model: the bridge's default,
    `providers`); `settled` is called once the write is done or let go, whatever came of it."""
    said: Said
    job: bool = False
    settled: Callable[[], None] | None = None


def _decide(conn: sqlite3.Connection, session_id: str, conv: str, *, route: str | None, model: str | None,
            child: bool, force: bool = False, job: bool = False, new: bool = False,
            ) -> tuple[tuple[str, str | None, str | None] | None, frozenset[str]]:
    """What writing the row of `session_id` in `conv` at `route` and `model` changes, and what it puts the conversation
    on that it had never been on; reads only. The row is inserted when there is none; when there is, its route is
    filled if it had none and its model changed when one is given. A row that does not change decides nothing, unless
    `force` (a session that goes on at the model it has now, named or not). `model` is the model the session or job
    has now: None when it named none, so on agy its maker is not known. A conversation that starts with this row (`new`)
    had been on nothing: where it starts is not news. A session filed under another conversation is let be."""
    got = conn.execute("SELECT route, model, conversation FROM sessions WHERE session_id = ?", (session_id,)).fetchone()
    stored = model_name(model) if child else (model or None)
    if got is None:
        write: tuple[str, str | None, str | None] | None = ("insert", route, stored)
        route_now = route
    else:
        if got[2] != conv:
            return None, NOTHING
        route_now, model_now = got[0] or route, stored or got[1]
        write = ("update", route_now, model_now) if (route_now, model_now) != (got[0], got[1]) else None
        if write is None and not force:
            return None, NOTHING
    if new:
        return write, NOTHING
    return write, providers(route_now, model, job=job) - conversation_providers(conn, conv)


def _row(conn: sqlite3.Connection, session_id: str, conv: str, *, route: str | None, model: str | None,
         parent: str | None = None, now: float, force: bool = False, job: bool = False, new: bool = False,
         write: bool = True) -> frozenset[str]:
    """Every insert or change of a session row's route or model, in the caller's transaction: `_decide`, then the row
    as it decides (with `write`; without, the decision only). What it puts the conversation on for the first time."""
    change, news = _decide(conn, session_id, conv, route=route, model=model, child=parent is not None, force=force,
                           job=job, new=new)
    if write and change is not None:
        kind, route_now, model_now = change
        if kind == "insert":
            conn.execute("INSERT INTO sessions (session_id, conversation, route, model, parent_session, created) "
                         "VALUES (?, ?, ?, ?, ?, ?)", (session_id, conv, route_now, model_now, parent, now))
        else:
            conn.execute("UPDATE sessions SET route = ?, model = ? WHERE session_id = ?",
                         (route_now, model_now, session_id))
    return news


def _ensured(conn: sqlite3.Connection, session_id: str, *, route: str | None, model: str | None,
             project: str | None, now: float, write: bool = True) -> tuple[str | None, frozenset[str]]:
    conv = _conversation_of(conn, session_id)
    if conv is not None:
        if write:
            conn.execute("UPDATE conversations SET last_used = ? WHERE id = ?", (now, conv))
        return conv, _row(conn, session_id, conv, route=route, model=model, now=now, write=write)
    if not write:
        return None, NOTHING
    conv = str(uuid.uuid4())
    conn.execute("INSERT INTO conversations (id, project, created, last_used) VALUES (?, ?, ?, ?)",
                 (conv, project, now, now))
    _row(conn, session_id, conv, route=route, model=model, now=now, new=True)
    return conv, NOTHING


def _join_row(conn: sqlite3.Connection, session_id: str, conversation: str, *, route: str | None, model: str | None,
            parent: str | None, now: float, job: bool = False, write: bool = True) -> tuple[bool, frozenset[str]]:
    """Files `session_id` under `conversation` (`_row`): whether it is in it, and what that put it on first. One filed
    there before (a job seen again in a later run) takes the route and model it has now, decided the same way."""
    if conn.execute("SELECT 1 FROM conversations WHERE id = ?", (conversation,)).fetchone() is None:
        return False, NOTHING
    there = _conversation_of(conn, session_id)
    if there is not None and there != conversation:
        return False, NOTHING
    if there is not None and parent is not None and conn.execute(
            "SELECT 1 FROM sessions WHERE session_id = ? AND parent_session IS NOT NULL",
            (session_id,)).fetchone() is None:
        return True, NOTHING  # a main session's row is never changed as a sub-agent's or job's
    news = _row(conn, session_id, conversation, route=route, model=model, parent=parent, now=now, job=job,
                write=write)
    if write and there is None:
        conn.execute("UPDATE conversations SET last_used = ? WHERE id = ?", (now, conversation))
    return True, news


def join_conversation(state_dir: Path, session_id: str, conversation: str, *, route: str | None = None,
                      model: str | None = None, parent: str | None = None, tell: Tell | None = None) -> bool:
    """Files the session `session_id` under an existing conversation, so it reads that conversation's record. False
    when there is no record, the conversation is not there, or the session already belongs to another. With `tell`,
    what that puts the conversation on for the first time is told of (`_row`); when it cannot be written, as decided
    through a read-only connection, and with none, all the providers it names."""
    news: frozenset[str] | None = None
    done = False
    try:
        conn = open_rw(state_dir)
        if conn is not None:
            try:
                conn.execute("BEGIN IMMEDIATE")
                done, news = _join_row(conn, session_id, conversation, route=route, model=model, parent=parent,
                                       now=time.time(), job=bool(tell and tell.job))
                conn.execute("COMMIT" if done else "ROLLBACK")
            finally:
                conn.close()
    except (sqlite3.Error, OSError):
        done, news = False, None
    if tell is not None:
        try:
            if news is None:  # not written: what it would have told of
                news = _read_only(state_dir, lambda ro: _join_row(
                    ro, session_id, conversation, route=route, model=model, parent=parent, now=0.0, job=tell.job,
                    write=False)[1], providers(route, model, job=tell.job))
            _say(tell, conversation, news)
        finally:
            settle(tell)
    return done


def _read_only(state_dir: Path, decide: Callable[[sqlite3.Connection], frozenset[str]],
               unread: frozenset[str]) -> frozenset[str]:
    """`decide` through a read-only connection; `unread` when the record cannot be read."""
    try:
        conn = open_ro(state_dir)
        if conn is None:
            return unread
        try:
            return decide(conn)
        finally:
            conn.close()
    except (sqlite3.Error, OSError):
        return unread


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
    return _filed_session(conn, batch, now)[0]  # type: ignore[return-value]


def _filed_session(conn: sqlite3.Connection, batch: Batch, now: float, *,
                   write: bool = True) -> tuple[str | None, frozenset[str]]:
    """`session_conversation`, and what filing the session put the conversation on first (`_row`)."""
    batch.project = scrub(batch.project) if batch.project else None  # stored as any other text is
    if _conversation_of(conn, batch.session_id) is None and batch.joins:
        before = _conversation_of(conn, batch.joins)
        if before is not None:
            joined, news = _join_row(conn, batch.session_id, before, route=batch.route, model=batch.model,
                                     parent=None, now=now, write=write)
            if joined:
                return before, news
    return _ensured(conn, batch.session_id, route=batch.route, model=batch.model, project=batch.project, now=now,
                    write=write)


# One file has many spellings on Windows (`C:\x`, `c:\X`): there a file's entries are found whatever the case.
_SAME_FILE = "path = ? COLLATE NOCASE" if os.name == "nt" else "path = ?"


def write_batch(conn: sqlite3.Connection, batch: Batch, *,
                now: float | None = None) -> tuple[str | None, frozenset[str]]:
    """Writes one turn's entries in one transaction, under the session's conversation. Its conversation, and what
    filing the session put it on first (`_filed_session`)."""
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
        conv, news = _filed_session(conn, batch, now)
        assert conv is not None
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
    return conv, news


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

    # Each write that gives a session's row its route or model goes through `_row` (see above), and is told of with
    # the batch's or the call's `Tell`: after the write, on this thread.

    def session(self, batch: Batch) -> None:
        """Files the batch's session (`session_conversation`)."""
        self._put(("session", batch))

    def batch(self, batch: Batch) -> None:
        self._put(("batch", batch))

    def model(self, session_id: str, *, route: str | None, model: str | None, tell: Tell | None = None) -> None:
        """A session on record goes on at `model` (None: one it has not named): a session reopened, or its model
        switched. Its row takes the model, and what that puts its conversation on first is told of. A session not on
        record is let be: it is filed, and decided, when it is."""
        self._put(("model", (session_id, route, model, tell)))

    def join(self, child: str, parent: str, route: str | None, *, model: str | None = None,
             tell: Tell | None = None) -> None:
        """Files `child` (a sub-agent or a bridge job) under `parent`'s conversation, with its route and the model its
        task names (`model_name`) on its row."""
        self._put(("join", (child, parent, route, model, tell)))

    def named(self, child: str, parent: str, *, route: str | None, model: str | None,
              tell: Tell | None = None) -> None:
        """A child filed before names its route or model, or another model, later: its row takes them."""
        self._put(("named", (child, parent, route, model, tell)))

    def unjoin(self, child: str, parent: str, *, done: Callable[[], None] | None = None) -> None:
        """Takes `child` out of `parent`'s conversation again, then calls `done` on this thread."""
        self._put(("unjoin", (child, parent, done)))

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
            placed: tuple[str | None, frozenset[str]] | None = None
            for attempt in range(WRITE_TRIES):
                try:
                    placed = self._do(job, value)
                    break
                except Exception as exc:  # noqa: BLE001 - a lost entry is never a lost turn
                    if not _locked(exc) or attempt + 1 == WRITE_TRIES:
                        break
                    time.sleep(RETRY_SECONDS)
            tell = _tell_of(job, value)
            if tell is not None:
                try:
                    conv, news = placed if placed is not None else self._unwritten(job, value)
                    _say(tell, conv, news)
                finally:
                    settle(tell)

    def _unwritten(self, job: str, value: Any) -> tuple[str | None, frozenset[str]]:
        """What a write that could not be made would have told of: decided as it would have been (`_place`), through
        a read-only connection, since `abc recall` still reads the record. When it cannot be read, nothing can be
        looked up in it, so nothing, but for a session that goes on from another (a carry-on: its handover goes
        anyway), told of all the providers it names."""
        try:
            conn = open_ro(self.state_dir)
            if conn is not None:
                try:
                    return _place(conn, job, value, now=self.clock(), write=False)
                finally:
                    conn.close()
        except (sqlite3.Error, OSError):
            pass
        if job in ("session", "batch") and value.joins:
            # its conversation cannot be read either: the session it goes on from stands for it, so what was told of
            # for the conversation is not known here, and the line can repeat one said before
            return value.joins, providers(value.route, value.model)
        return None, NOTHING

    def _do(self, job: str, value: Any) -> tuple[str | None, frozenset[str]] | None:
        """The write: what it put a conversation on first, for the jobs that can (`_place`). A record that cannot be
        written raises, so that a job with a `Tell` is decided read-only (`_unwritten`)."""
        conn = open_rw(self.state_dir)
        if conn is None:
            raise sqlite3.OperationalError("the record cannot be written")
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
            if job == "drop":
                drop_turn(conn, *value)
            elif job == "unjoin":
                child, parent, done = value
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("DELETE FROM sessions WHERE session_id = ? AND parent_session = ? AND NOT EXISTS "
                             "(SELECT 1 FROM entries WHERE session_id = ?)", (child, parent, child))
                conn.execute("COMMIT")
                if done is not None:
                    with contextlib.suppress(Exception):
                        done()
            else:
                return _place(conn, job, value, now=now)
            return None
        finally:
            conn.close()


def _place(conn: sqlite3.Connection, job: str, value: Any, *, now: float,
           write: bool = True) -> tuple[str | None, frozenset[str]]:
    """The writer's jobs that give a session's row its route or model, each through `_row`: the conversation, and what
    the job put it on first. Without `write`, the decision only, as `_row` would make it (`Writer._unwritten`)."""
    if job == "batch" and write:
        return write_batch(conn, value, now=now)
    if job in ("session", "batch"):
        if not write:
            return _filed_session(conn, value, now, write=False)
        conn.execute("BEGIN IMMEDIATE")
        placed = _filed_session(conn, value, now)
        conn.execute("COMMIT")
        return placed
    if write:
        conn.execute("BEGIN IMMEDIATE")
    news = NOTHING
    if job == "model":
        session_id, route, model, _tell = value
        conv = _conversation_of(conn, session_id)
        if conv is not None:
            news = _row(conn, session_id, conv, route=route, model=model, now=now, force=True, write=write)
    else:  # "join", "named"
        child, parent, route, model, tell = value
        job_like = bool(tell and tell.job)
        conv = _conversation_of(conn, parent)
        if conv is not None and job == "join":
            news = _join_row(conn, child, conv, route=route, model=model, parent=parent, now=now, job=job_like,
                             write=write)[1]
        elif conv is not None and conn.execute(
                "SELECT 1 FROM sessions WHERE session_id = ? AND conversation = ? AND parent_session IS NOT NULL",
                (child, conv)).fetchone() is not None:  # a sub-agent or job filed there, never a main session
            news = _row(conn, child, conv, route=route, model=model, parent=parent, now=now, job=job_like,
                        write=write)
    if write:
        conn.execute("COMMIT")
    return conv, news


def _tell_of(job: str, value: Any) -> Tell | None:
    if job in ("session", "batch"):
        return getattr(value, "tell", None)
    if job in ("model", "join", "named"):
        return value[-1]
    return None


def settle(tell: Tell) -> None:
    """The write `tell` was given for is done or let go (`Tell.settled`)."""
    if tell.settled is not None:
        with contextlib.suppress(Exception):
            tell.settled()


# What `Writer` calls with a conversation and the providers it had never been on (`SessionRecord._shared`)
Said = Callable[[str, frozenset[str]], None]
MODEL_MOST = 120  # of a model's name as it is stored


def model_name(model: Any) -> str | None:
    """A sub-agent's or a bridge job's model as its row keeps it: the name only, scrubbed as any text is, or None."""
    if not isinstance(model, str) or not model.strip():
        return None
    return scrub(model.strip())[:MODEL_MOST] or None


def _say(tell: Tell | None, conv: str | None, new: frozenset[str]) -> None:
    if tell is not None and conv is not None and new:
        with contextlib.suppress(Exception):
            tell.said(conv, new)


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
# The bridge's own two lookups (quota and what ran; the CLIs' health): MCP tools that hand no work off and bring
# nothing back later. They change nothing of what a turn keeps, as `AGY_QUIET`'s do: the turn that calls one is kept
# as any other, and the session is not sealed. `run`, `jobs` and `cancel` start, collect and stop jobs: their turn
# keeps only the owner's message and they seal the session. The owner's decision, 2026-12-14; named by the server
# name the bridge is registered under.
AGY_BRIDGE_LOOKUPS = frozenset({"agent-bridge.usage", "agent-bridge.backends"})
AGY_QUIET = frozenset({"update_steps"})


def agy_hands_off(tool: str) -> bool:
    """Whether an agy tool hands work to something abc does not see (`AGY_DELEGATES`, an MCP tool that is not one
    of the bridge's own lookups)."""
    return tool in AGY_DELEGATES or ("." in tool and tool not in AGY_BRIDGE_LOOKUPS)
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
        # a sub-agent or job filed -> the route and model it was last filed or checked at: one that names another
        # later is checked again (`Writer.named`)
        self._named: dict[str, tuple[str | None, str | None]] = {}
        self._job_of: dict[str, str] = {}  # a bridge task's job id as filed: one the wire corrects is taken out
        self._runs_on: dict[str, tuple[str | None, str | None]] = {}  # a task -> the route and model it names
        # The lines to show the owner (`take_lines`): a sub-agent or bridge job filed on a provider the conversation
        # had never been on, or an agy session gone on at another maker's model. Put by the writer's thread. `_told`
        # keeps, for each conversation, the providers told of in this run (`PLACED` ones only), and `_told_by` which
        # a sub-agent or job had told of, so a job taken out again (`unjoin`) leaves them to be told of again.
        self._lines: list[str] = []
        self.on_lines: Callable[[], None] | None = None  # called on the writer's thread when a line has come
        self._told: dict[str, set[str]] = {}
        self._told_by: dict[str, tuple[str, set[str]]] = {}
        self._lines_lock = threading.Lock()
        self._deciding = 0  # writes given a `Tell` and not yet done: a line may still come (`pending_lines`)
        # A conversation carried on (`opening` with `crossing`): the new session's own lines are in the carry-on's
        # words (`carry.CROSS`), which name the handover as well
        self._crossing: str | None = None
        self._carry: tuple[str, str] | None = None  # the carried-on session and those words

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
    def opening(self, session_id: str | None, *, crossing: str | None = None,
                told: tuple[str, Iterable[str]] | None = None) -> None:
        """The window asks to open a saved session by its id (None: the switch was refused): the next new session id
        goes on in that session's conversation. A carry-on gives the words of its line (`crossing`, with `{provider}`)
        and what its line at the start named (`told`: the conversation and those providers), so that filing the new
        session tells only of the rest."""
        self._reopens = safe_id(session_id)
        self._opening = session_id is not None
        self._crossing = crossing if session_id is not None else None
        if told is not None:
            with self._lines_lock:
                self._told.setdefault(told[0], set()).update(set(told[1]) & PLACED)

    # --- the events ---

    @_guarded
    def event(self, event: Any) -> None:
        kind = type(event).__name__
        if self._unfiled is not None:
            self._settle()
        if kind == "SessionReady":
            self._ready(event)
        elif kind == "StateChanged" and getattr(event, "model", None):
            switched = event.model != self.model
            self.model = event.model
            if switched and self.route == "agy" and self.session_id:
                # on agy the model decides the maker: a switch to another's puts the conversation on a new provider,
                # also while the session waits for its folder (a reopened one's shell reads its conversation already)
                self._moved(self.session_id)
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
        was = self.model
        named = getattr(ready, "model", None)
        # On agy the model decides the maker: a model agy has not named is not known, never the one before it
        self.model = named if self.route == "agy" else (named or self.model)
        before_cwd = self.cwd
        self.cwd = getattr(ready, "cwd", None) or self.cwd
        if sid is None:
            return
        if sid == self.session_id:
            if self.route == "agy" and self.model != was:  # agy says a model switch so when it leaves no level
                self._moved(sid)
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
        carried = self._opening and self._joins is not None
        self._carry = (sid, self._crossing) if carried and self._crossing else None
        self._crossing = None
        # On agy the model decides the maker: a reopened session's row takes the model it has now, and is decided
        # (`_row`), at once, whether or not agy ever names its folder (its shell reads its conversation already). A
        # session not on record yet (a new one, after `/clear`, a carry-on) is decided when it is filed.
        if self.route == "agy":
            self._moved(sid)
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
                isinstance(tool, str) and agy_hands_off(tool) for tool in tools)):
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
        self.writer.session(self._telling(self._batch(), wait=True))
        held, self._held = self._held, []
        for batch in held:
            batch.session_id, batch.joins = sid, self._joins
            if project is not None and not _same_folder(project, batch.project):
                # its tools were checked for secrets files in another folder than the session's: owner only
                batch.entries = [entry for entry in batch.entries if entry.kind == "owner"]
                batch.project = project
            if batch.entries:
                self.writer.batch(self._telling(batch))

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
                # unless another call of this session holds it now (two calls' log matches swapped), and what it was
                # told of is told of again for the next
                self._filed.discard(before)
                self._named.pop(before, None)
                self.writer.unjoin(before, self.session_id, done=functools.partial(self._untell, before))
            if child:
                self._job_of[event.task_id] = child
        if not child or child == self.session_id:
            return
        bridge = kind == "bridge"
        # the model the bridge says the job runs on, over the one asked for: the bridge can move a job to a model of
        # another maker (`TaskUpdated.ran_on`), and the row and its line follow the model the record goes to
        model = getattr(event, "ran_on", None) or getattr(event, "model", None)
        if child not in self._filed:
            self._filed.add(child)
            self._named[child] = (route, model)
            self.writer.join(child, self.session_id, route, model=model,
                             tell=self._tell(self._job_words(child, route, bridge), child, job=bridge))
            return
        # filed before: a backend or a model named only now, or another model (the bridge's resolver can move a job
        # from Claude to GPT in their shared pool): its row takes them, and is decided again (`_row`)
        was_route, was_model = self._named.get(child, (None, None))
        now = (route or was_route, model or was_model)
        if now != (was_route, was_model):
            self._named[child] = now
            self.writer.named(child, self.session_id, route=now[0], model=now[1],
                              tell=self._tell(self._job_words(child, now[0], bridge), child, job=bridge))

    @staticmethod
    def _job_words(child: str, route: str | None, bridge: bool) -> Callable[..., str]:
        who = SHARED_JOB.format(job=child, route=route or "an unknown backend") if bridge else SHARED_AGENT
        return functools.partial(SHARED.format, who=who)

    def _main_words(self, sid: str) -> Callable[..., str]:
        """The words of a line for the session itself: a carried-on one's in the carry-on's own (`carry.CROSS`)."""
        if self._carry is not None and self._carry[0] == sid:
            return self._carry[1].format
        if self.route == "agy":
            who = SHARED_MODEL.format(model=self.model) if self.model else SHARED_AGY
        else:
            who = SHARED_SESSION
        return functools.partial(SHARED.format, who=who)

    def _tell(self, words: Callable[..., str], child: str | None, *, job: bool = False, wait: bool = True) -> Tell:
        """How a write tells of a new provider (`Tell`). One abc is to wait for before a message goes (`wait`,
        `pending_lines`): a session filed, reopened or at another model, a sub-agent or job filed or named; not a
        turn's entries, whose session was filed before them."""
        if not wait:
            return Tell(said=functools.partial(self._shared, words, child), job=job)
        with self._lines_lock:
            self._deciding += 1
        return Tell(said=functools.partial(self._shared, words, child), job=job, settled=self._settled)

    def tell_for(self, sid: str) -> Tell:
        """How a write of the session `sid`'s own row tells of a new provider (`handover.ensure_joined`, when abc files
        a new session itself)."""
        return self._tell(self._main_words(sid), None)

    def _telling(self, batch: Batch, *, wait: bool = False) -> Batch:
        batch.tell = self._tell(self._main_words(batch.session_id), None, wait=wait)
        return batch

    def _moved(self, sid: str) -> None:
        """An agy session goes on at the model it has now (`Writer.model`). Whether or not the record is shared: the
        session's own shell reads it."""
        self.writer.model(sid, route=self.route, model=self.model, tell=self._tell(self._main_words(sid), None))

    def _settled(self) -> None:
        with self._lines_lock:
            self._deciding = max(0, self._deciding - 1)

    def pending_lines(self) -> bool:
        """Whether a line may still come, or has come and is not shown: abc shows it before a message goes."""
        with self._lines_lock:
            return self._deciding > 0 or bool(self._lines)

    def _shared(self, words: Callable[..., str], child: str | None, conversation: str, new: frozenset[str]) -> None:
        """On the writer's thread: a sub-agent or job (`child`), or the session itself (None), goes to providers
        `conversation` had never been on. One line, naming those not told of in this run for this conversation; a
        provider abc cannot name (not in `PLACED`) is never taken as told of."""
        with self._lines_lock:
            told = self._told.setdefault(conversation, set())
            fresh = frozenset(name for name in new if name not in told or name not in PLACED)
            if not fresh:
                return
            named = fresh & PLACED
            told |= named
            if child is not None and named:
                self._told_by.setdefault(child, (conversation, set()))[1].update(named)
            self._lines.append(words(provider=provider_words(fresh)))
        if self.on_lines is not None:
            self.on_lines()

    def _untell(self, child: str) -> None:
        """On the writer's thread, once `child` is taken out of its conversation again: what it told of is not."""
        with self._lines_lock:
            conversation, names = self._told_by.pop(child, ("", set()))
            self._told.get(conversation, set()).difference_update(names)

    def take_lines(self) -> list[str]:
        """The lines to show the owner since the last call (`SHARED`), each once."""
        with self._lines_lock:
            lines, self._lines = self._lines, []
        return lines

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
        self.writer.batch(self._telling(Batch(origin.session_id, self.route, self.model, self.cwd, sink.entries,
                                              joins=self._joins)))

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
        if tool in AGY_QUIET or tool in AGY_BRIDGE_LOOKUPS:
            return
        if kind == "tool_call" and step.item_id:
            self._calls[step.item_id] = (tool, step.input, task)
        if tool not in AGY_READS and tool not in AGY_EDITS:
            self._taint(turn, task)
            if agy_hands_off(tool) and self.session_id:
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
            if names_a_secret(command, self.cwd) or reaches_connector(command):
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
            if names_a_secret(command, self.cwd) or reaches_connector(command):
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
            self.writer.batch(self._telling(batch))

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
            f"entr{'y' if entries == 1 else 'ies'}); a model on Claude Code, Codex or agy reads its own "
            "conversation's with `abc recall`. NVIDIA's sessions are not recorded.")


def sessions_of(conn: sqlite3.Connection, conv: str) -> Sequence[tuple[str, str | None]]:
    return conn.execute("SELECT session_id, route FROM sessions WHERE conversation = ? ORDER BY created",
                        (conv,)).fetchall()

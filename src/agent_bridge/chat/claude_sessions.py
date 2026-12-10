"""Claude Code's saved sessions of one folder, read from Claude Code's own files, only read, for `abc -r` with no id
on the Claude Code route (Claude Code lists no sessions over its stream-json route).

Claude Code keeps each session as `<config>/projects/<slug>/<session id>.jsonl`, where `<config>` is
`CLAUDE_CONFIG_DIR` or `~/.claude` and `<slug>` is the folder's path with every character but a letter or a digit
turned into `-` (`slug`). Slugs collide (`a_b` and `a-b` share one), so a file is the folder's only when its own records name
the folder as their `cwd`. Long paths are cut and given a suffix by Claude Code; for those every project folder whose
name starts with the cut slug is read, and the `cwd` decides.

A file can be tens of megabytes and may still be written while it is read, so only its head and its tail are read,
in binary, and a line cut at either edge, or one that is not JSON, is passed over:

- the head (`HEAD_BYTES`) gives the folder (`cwd`), the app that made it (`entrypoint`: `cli` is Claude Code's own
  terminal) and the first real message: the first user record that is not marked meta or sidechain and is not a
  slash command's wrapper (`<command-name>`, `<local-command-stdout>`);
- the tail (`TAIL_BYTES`) gives the session's title, the last `custom-title` (a rename) before the last `ai-title`,
  and the last `last-prompt`, which stands in for the first message when that is too long for the head (unless
  it is a slash command); failing that, a real message read whole in the tail.

Claude Code appends its title records again as a session goes on (seen within the last 40 KB of files up to 35 MB),
so the tail holds the newest. A file with no real message read, in head or tail, is not listed: there is nothing to
name it by (a session where only a skill ran is one).
Files are taken newest first by their modification time, and reading stops at `SHOWN` listed sessions.

`any_saved_session` answers `--continue`'s question, whether the folder holds a session at all, on the lenient
side: only a folder read cleanly that holds none is False. A session counts once it has a real message or an answer
from the agent. No `projects` folder (a config folder never used, or not the one Claude Code uses), a folder or file
that cannot be read, a session whose folder cannot be told or was read only from its tail (where it is now, after a
`cd`), or a record not read whole (cut at the head's edge, or still being written) is None: not known."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agent_bridge.chat.contract import SessionInfo

HEAD_BYTES = 64 * 1024
TAIL_BYTES = 128 * 1024
SHOWN = 50  # sessions listed at most, newest first
SLUG_MAX = 200  # a longer slug is cut by Claude Code and given a suffix
WRAPPERS = ("<command-", "<local-command-")  # a slash command typed in Claude Code, not a message
PREVIEW_CHARS = 200
MADE_BY = {"cli": "Claude Code"}  # `entrypoint` values abc names; others (`sdk-cli`: abc, a script) go unnamed
BRIDGE_JOB = "bridge job"


def config_dir(env: Mapping[str, str]) -> Path:
    """Where Claude Code keeps its files for a child started with `env`."""
    value = env.get("CLAUDE_CONFIG_DIR")
    return Path(value) if value else Path.home() / ".claude"


@dataclass(frozen=True)
class Saved:
    """What a session file says of itself."""

    session_id: str
    cwd: str | None
    preview: str
    title: str | None
    entrypoint: str | None


def saved_sessions(config: Path, cwd: str, jobs: Mapping[str, Any] | None = None, *,
                   shown: int = SHOWN) -> list[SessionInfo]:
    """The folder's saved sessions, newest first. `jobs` maps a bridge job's session id to its record (anything
    with a `name`): such a session is named by its job and marked as a bridge job's. Blocking: run it in a thread."""
    jobs = jobs or {}
    rows: list[SessionInfo] = []
    for used_at, path in _files(config, cwd):
        saved = read_saved(path)
        if saved is None or saved.cwd is None or not same_folder(saved.cwd, cwd):
            continue
        job = jobs.get(saved.session_id)
        made_by = BRIDGE_JOB if job is not None else MADE_BY.get(saved.entrypoint or "")
        name = (getattr(job, "name", None) if job is not None else None) or saved.title
        rows.append(SessionInfo(saved.session_id, name=name, preview=saved.preview, used_at=used_at,
                                made_by=made_by))
        if len(rows) >= shown:
            break
    return rows


def any_saved_session(config: Path, cwd: str) -> bool | None:
    """Whether the folder holds a saved session Claude Code's `--continue` may reopen: True, False, or None when
    that cannot be told (see the module's notes). A session counts once it has a real message or an answer from the
    agent (a session where only a skill ran has no message abc reads). Blocking: run it in a thread."""
    try:
        if not (config / "projects").is_dir():
            return None
        unsure = False
        for _used_at, path in _files(config, cwd, strict=True):
            scan = _scan(path)
            held = scan.saved.preview is not None or scan.answered
            if scan.saved.cwd is None:
                unsure = unsure or held or scan.partial
            elif not same_folder(scan.saved.cwd, cwd):
                # The folder from the tail is where the session is now, after a `cd`: it may have begun here.
                unsure = unsure or (not scan.cwd_in_head and (held or scan.partial))
            elif held:
                return True
            elif scan.partial:
                unsure = True
        return None if unsure else False
    except OSError:
        return None


def same_folder(a: str, b: str) -> bool:
    return os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(b))


def slug(cwd: str) -> str:
    """The project folder's name: each UTF-16 unit that is not a letter or digit becomes `-`, as Claude Code (a
    JavaScript program) writes it, so a character past U+FFFF gives two (seen for plain paths; not checked for
    those)."""
    return "".join(c if c.isascii() and c.isalnum() else "--" if ord(c) > 0xFFFF else "-" for c in cwd)


def _folders(config: Path, cwd: str, *, strict: bool = False) -> list[Path]:
    projects = config / "projects"
    name = slug(cwd)
    if len(name) <= SLUG_MAX:
        folder = projects / name
        return [folder] if folder.is_dir() else []
    try:
        cut = os.path.normcase(name[:SLUG_MAX])  # Windows folders differ only in case: the same folder
        return [p for p in projects.iterdir() if p.is_dir() and os.path.normcase(p.name).startswith(cut)]
    except OSError:
        if strict:
            raise
        return []


def _files(config: Path, cwd: str, *, strict: bool = False) -> list[tuple[float, Path]]:
    """The session files of the folder's project folders, newest first: top level only (a session's own
    sub-folders hold its sub-agents' files). `strict` raises what could not be read instead of passing it over."""
    found: list[tuple[float, Path]] = []
    for folder in _folders(config, cwd, strict=strict):
        try:
            entries = list(folder.iterdir())
        except OSError:
            if strict:
                raise
            continue
        for path in entries:
            if path.suffix != ".jsonl" or path.name.startswith("agent-"):
                continue
            try:
                if path.is_file():
                    found.append((path.stat().st_mtime, path))
            except OSError:
                if strict:
                    raise
                continue
    found.sort(key=lambda pair: pair[0], reverse=True)
    return found


@dataclass
class _Scan:
    saved: Saved  # its preview is None when no real message was read
    answered: bool  # the agent answered in it (outside a sub-agent)
    cwd_in_head: bool  # its folder was read from its head: where it began
    partial: bool  # a record could not be read whole: cut at the head's edge, or not yet written in full


def read_saved(path: Path) -> Saved | None:
    """What the file's head and tail say of its session, or None when it holds no real message or cannot be
    read."""
    try:
        saved = _scan(path).saved
    except OSError:
        return None
    return saved if saved.preview is not None else None


def _scan(path: Path) -> _Scan:
    """Read the file's head and tail (OSError when it cannot be read)."""
    with open(path, "rb") as fh:
        size = os.fstat(fh.fileno()).st_size
        head = fh.read(HEAD_BYTES)
        if size > HEAD_BYTES:
            fh.seek(max(size - TAIL_BYTES, 0))
            tail = fh.read(TAIL_BYTES)
        else:
            tail = head
    head_lines = head.split(b"\n")
    if size > HEAD_BYTES:
        head_lines = head_lines[:-1]  # cut at the edge
    tail_lines = tail.split(b"\n")
    if size > TAIL_BYTES:
        tail_lines = tail_lines[1:]  # begun mid-line
    torn: list[bytes] = []  # lines that did not parse: a record still being written
    cwd = entrypoint = preview = None
    answered = False
    for record in _records(head_lines, torn):
        if cwd is None and isinstance(record.get("cwd"), str):
            cwd = record["cwd"]
        answered = answered or _is_answer(record)
        if preview is None and _is_message(record):
            preview = _message_text(record)
            if preview is not None:
                entrypoint = record.get("entrypoint") if isinstance(record.get("entrypoint"), str) else None
    cwd_in_head = cwd is not None
    custom = ai = last = later = None
    for record in _records(tail_lines, torn):
        kind = record.get("type")
        answered = answered or _is_answer(record)
        if later is None and preview is None and _is_message(record):
            later = _message_text(record)  # a message the head could not hold whole
        if kind == "custom-title" and _text(record.get("customTitle")):
            custom = record["customTitle"].strip()
        elif kind == "ai-title" and _text(record.get("aiTitle")):
            ai = record["aiTitle"].strip()
        elif kind == "last-prompt" and _text(record.get("lastPrompt")) and not _command(record["lastPrompt"]):
            last = _first_line(record["lastPrompt"])
        if cwd is None and isinstance(record.get("cwd"), str):
            cwd = record["cwd"]
    if preview is None:
        preview = last or later
    partial = bool(torn) or (size > HEAD_BYTES and preview is None)
    return _Scan(Saved(path.stem, cwd, preview, custom or ai, entrypoint), answered, cwd_in_head, partial)


def _records(lines: list[bytes], torn: list[bytes] | None = None) -> Iterator[dict[str, Any]]:
    for line in lines:
        line = line.strip()
        if not line.startswith(b"{"):
            continue
        try:
            record = json.loads(line)
        except ValueError:
            if torn is not None:
                torn.append(line[:40])
            continue
        if isinstance(record, dict):
            yield record


def _is_answer(record: dict[str, Any]) -> bool:
    return record.get("type") == "assistant" and not record.get("isSidechain")


def _is_message(record: dict[str, Any]) -> bool:
    return record.get("type") == "user" and not record.get("isMeta") and not record.get("isSidechain")


def _message_text(record: dict[str, Any]) -> str | None:
    """The first line of what the user wrote, or None for a tool's result, a slash command's wrapper or an empty
    message. A message of images alone is `[image]`."""
    message = record.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, str):
        return None if _wrapped(content) else _first_line(content)
    if not isinstance(content, list):
        return None
    image = False
    for part in content:
        if not isinstance(part, dict):
            continue
        if part.get("type") == "text" and _text(part.get("text")):
            return None if _wrapped(part["text"]) else _first_line(part["text"])
        image = image or part.get("type") == "image"
    return "[image]" if image else None


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _wrapped(text: str) -> bool:
    return text.lstrip().startswith(WRAPPERS)


def _command(text: str) -> bool:
    """A slash command as typed (`/clear`, `/model opus`), or its wrapper: not a message."""
    return _wrapped(text) or re.match(r"\s*/[\w:-]+(\s|$)", text) is not None


def _first_line(text: str) -> str | None:
    for line in text.splitlines():
        if line.strip():
            return line.strip()[:PREVIEW_CHARS]
    return None

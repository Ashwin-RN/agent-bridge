"""Read a job's stream log and turn each CLI's own stream format into one common event shape.

The bridge writes `<state_dir>/streams/<job_id>.jsonl` while a job runs: one JSON record per line,
each ending in a newline and flushed as it is written.

- `{"k": "header", "v": 1, "job_id", "backend", "cli", "model", ...}` first; `cli` names the format
  of the `out` lines (`codex`, `agy` or `claude`).
- `{"k": "out", "t", "line"}` for one raw stdout line of the CLI, `{"k": "err", "t", "line"}` for stderr.
- `{"k": "truncated", "t", "limit_bytes"}` once if the size cap was hit.
- `{"k": "end", "t", "status", "exit_code"}` last.

Reading is tolerant: a last line with no newline yet is held back until it is complete (a second
process really does see half-written lines on Windows), an unknown `k` is passed through for the
caller to ignore, a line that is not JSON is skipped, and the file is reopened on every poll so the
writer can delete it.

Parsing is honest: each CLI line becomes zero or more `StreamEvent`s. A line this module does not
recognise becomes nothing or a `notice`, never a guess at what it meant.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import time
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

STREAMS_DIRNAME = "streams"
STREAM_SUFFIX = ".jsonl"
DEFAULT_POLL_SECONDS = 0.25

EVENT_KINDS = frozenset(
    {
        "session",
        "message",
        "message_delta",
        "thinking",
        "thinking_delta",
        "tool_call",
        "tool_result",
        "command",
        "command_output",
        "command_result",
        "file_edit",
        "error",
        "notice",
        "usage",
        "done",
    }
)


# --- Reading the stream log ---------------------------------------------------------------------


class StreamGone(Exception):
    """The stream log was removed, or replaced by a shorter file, while it was being read."""


def streams_dir(state_dir: Path) -> Path:
    return Path(state_dir) / STREAMS_DIRNAME


def stream_path(state_dir: Path, job_id: str) -> Path:
    return streams_dir(state_dir) / f"{job_id}{STREAM_SUFFIX}"


def _decode_record(raw: bytes) -> dict[str, Any] | None:
    text = raw.decode("utf-8", errors="replace").strip()
    if not text:
        return None
    try:
        obj = json.loads(text)
    except ValueError:
        return None
    return obj if isinstance(obj, dict) else None


class StreamLogReader:
    """Reads complete records from a stream log, a poll at a time, from where the last poll stopped.

    Each poll opens the file, reads what is new and closes it again, so the file is never held open
    between polls. Bytes after the last newline are kept back until their newline arrives.
    """

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.offset = 0
        self._pending = b""
        self._file_id: tuple[int, int] | None = None

    def poll(self) -> list[dict[str, Any]]:
        """New complete records since the last poll.

        Raises FileNotFoundError when the file does not exist and nothing was read yet, and
        StreamGone when it disappears or is replaced after something was read.
        """
        try:
            with open(self.path, "rb") as fh:
                st = os.fstat(fh.fileno())
                file_id = (st.st_dev, st.st_ino)
                if self._file_id is not None and (
                    (file_id != self._file_id and st.st_ino) or st.st_size < self.offset
                ):
                    raise StreamGone(f"{self.path} was replaced while it was being read")
                self._file_id = file_id
                fh.seek(self.offset)
                data = fh.read()
        except FileNotFoundError:
            if self._file_id is not None:
                raise StreamGone(f"{self.path} was removed while it was being read") from None
            raise
        self.offset += len(data)
        buf = self._pending + data
        *complete, self._pending = buf.split(b"\n")
        records = []
        for raw in complete:
            rec = _decode_record(raw)
            if rec is not None:
                records.append(rec)
        return records


def read_records(path: Path) -> list[dict[str, Any]]:
    """Every complete record in the file now. Raises FileNotFoundError when it does not exist."""
    return StreamLogReader(path).poll()


def read_header(path: Path) -> dict[str, Any] | None:
    """The header record, or None when the file has no complete first record that is a header."""
    try:
        with open(path, "rb") as fh:
            first = fh.readline()
    except OSError:
        return None
    if not first.endswith(b"\n"):
        return None
    rec = _decode_record(first)
    return rec if rec is not None and rec.get("k") == "header" else None


def follow_records(
    path: Path,
    *,
    poll_seconds: float = DEFAULT_POLL_SECONDS,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    timeout: float | None = None,
) -> Iterator[dict[str, Any]]:
    """Yield records as the file grows, until the `end` record (inclusive).

    Stops early, without error, once `timeout` seconds pass on `clock` with no `end` record. Raises
    FileNotFoundError if the file is missing at the start and StreamGone if it goes while followed.
    """
    reader = StreamLogReader(path)
    started = clock()
    while True:
        records = reader.poll()
        for rec in records:
            yield rec
            if rec.get("k") == "end":
                return
        if timeout is not None and clock() - started >= timeout:
            return
        if not records:
            sleep(poll_seconds)


# --- The common event ---------------------------------------------------------------------------


@dataclass(frozen=True)
class StreamEvent:
    """One thing a CLI did, in the same shape whichever CLI did it.

    `status` is the CLI's own word for how a step ended (`completed`, `failed`, `error`, a state
    name), where it gives one. `raw_type` names the line it came from.
    """

    kind: str
    text: str | None = None
    tool: str | None = None
    input: dict[str, Any] | str | None = None
    output: str | None = None
    exit_code: int | None = None
    path: str | None = None
    item_id: str | None = None
    parent_id: str | None = None
    usage: dict[str, int] | None = None
    raw_type: str | None = None
    status: str | None = None
    # Every path the step names where a CLI gives more than one (agy's locations), `path` first among them. Not
    # compared: it adds to `path`, for abc's work record, and changes nothing shown.
    paths: tuple[str, ...] = field(default=(), compare=False)


def _token_counts(raw: Any) -> dict[str, int] | None:
    """The integer token counts at the top of a usage object; nested breakdowns are left out."""
    if not isinstance(raw, dict):
        return None
    out = {
        str(k): int(v)
        for k, v in raw.items()
        if isinstance(v, int) and not isinstance(v, bool)
    }
    return out or None


def _str_or_none(value: Any) -> str | None:
    if value is None:
        return None
    return value if isinstance(value, str) else str(value)


def _int_or_none(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    return None


_SHELL_WRAPPERS = {"powershell", "powershell.exe", "pwsh", "pwsh.exe"}
_POSIX_SHELLS = {"bash", "sh", "zsh"}


def unwrap_shell_command(command: str) -> str:
    """The command a CLI really ran, out of the shell wrapper Codex puts around it.

    `"C:\\...\\powershell.exe" -Command '<cmd>'` and `/bin/zsh -lc '<cmd>'` give `<cmd>`. Anything
    else, or a string that does not split cleanly, comes back unchanged.
    """
    try:
        argv = shlex.split(command, posix=True)
    except ValueError:
        return command
    if len(argv) < 3:
        return command
    exe = re.split(r"[\\/]", argv[0])[-1].lower()
    if exe in _SHELL_WRAPPERS:
        for i, arg in enumerate(argv[1:], start=1):
            if arg.lower() in {"-command", "-c"} and i + 1 < len(argv):
                return " ".join(argv[i + 1 :])
        return command
    if exe in _POSIX_SHELLS and argv[1] in {"-c", "-lc"} and len(argv) == 3:
        return argv[2]
    return command


# --- Codex `exec --json` ------------------------------------------------------------------------


class _CodexParser:
    def feed(self, obj: dict[str, Any]) -> list[StreamEvent]:
        etype = _str_or_none(obj.get("type"))  # a list or an object here is an unknown kind, never a crash
        if etype == "thread.started":
            return [StreamEvent("session", text=_str_or_none(obj.get("thread_id")), raw_type=etype)]
        if etype in {"turn.started", "item.updated"}:
            return []
        if etype in {"item.started", "item.completed"}:
            item = obj.get("item")
            if not isinstance(item, dict):
                return []
            return self._item(item, completed=etype == "item.completed", raw_type=etype)
        if etype == "turn.completed":
            return [
                StreamEvent("usage", usage=_token_counts(obj.get("usage")), raw_type=etype),
                StreamEvent("done", status="completed", raw_type=etype),
            ]
        if etype in {"turn.failed", "error"}:
            msg = obj.get("message")
            if not msg and isinstance(obj.get("error"), dict):
                msg = obj["error"].get("message")
            events = [StreamEvent("error", text=_str_or_none(msg) or "the turn failed", raw_type=etype)]
            if etype == "turn.failed":
                events.append(StreamEvent("done", status="failed", raw_type=etype))
            return events
        return [StreamEvent("notice", text=f"unrecognised codex event {etype!r}", raw_type=_str_or_none(etype))]

    def _item(self, item: dict[str, Any], *, completed: bool, raw_type: str) -> list[StreamEvent]:
        itype = _str_or_none(item.get("type"))
        item_id = _str_or_none(item.get("id"))
        status = _str_or_none(item.get("status"))
        raw = f"{raw_type}:{itype}"
        if itype == "agent_message":
            if not completed:
                return []
            return [StreamEvent("message", text=_str_or_none(item.get("text")), item_id=item_id, raw_type=raw)]
        if itype == "reasoning":
            if not completed:
                return []
            return [StreamEvent("thinking", text=_str_or_none(item.get("text")), item_id=item_id, raw_type=raw)]
        if itype == "command_execution":
            full = _str_or_none(item.get("command")) or ""
            common = dict(text=unwrap_shell_command(full), input=full, item_id=item_id, status=status, raw_type=raw)
            if not completed:
                return [StreamEvent("command", **common)]
            return [
                StreamEvent(
                    "command_result",
                    output=_str_or_none(item.get("aggregated_output")),
                    exit_code=_int_or_none(item.get("exit_code")),
                    **common,
                )
            ]
        if itype == "mcp_tool_call":
            server, tool = item.get("server"), item.get("tool")
            name = f"{server}.{tool}" if server else _str_or_none(tool)
            args = item.get("arguments")
            args = args if isinstance(args, (dict, str)) else None
            if not completed:
                return [StreamEvent("tool_call", tool=name, input=args, item_id=item_id, status=status, raw_type=raw)]
            return [
                StreamEvent(
                    "tool_result", tool=name, input=args, output=_mcp_output(item), item_id=item_id,
                    status=status, raw_type=raw,
                )
            ]
        if itype == "file_change":
            if not completed:
                return []
            changes = item.get("changes")
            events = []
            for change in changes if isinstance(changes, list) else []:
                if isinstance(change, dict) and change.get("path"):
                    events.append(
                        StreamEvent(
                            "file_edit", path=str(change["path"]), text=_str_or_none(change.get("kind")),
                            item_id=item_id, status=status, raw_type=raw,
                        )
                    )
            return events
        if itype == "error":
            # Codex reports warnings ("Model metadata ... not found", "Under-development features
            # enabled") as error items; a failed turn comes as `turn.failed` or a top-level `error`.
            if not completed:
                return []
            return [StreamEvent("notice", text=_str_or_none(item.get("message")), item_id=item_id, raw_type=raw)]
        if not completed:
            return []
        return [StreamEvent("notice", text=f"codex item {itype}", item_id=item_id, raw_type=raw)]


def _mcp_output(item: dict[str, Any]) -> str | None:
    err = item.get("error")
    if isinstance(err, dict) and err.get("message"):
        return str(err["message"])
    if isinstance(err, str) and err:
        return err
    result = item.get("result")
    if not isinstance(result, dict):
        return None
    content = result.get("content")
    if isinstance(content, list):
        texts = [c.get("text") for c in content if isinstance(c, dict) and isinstance(c.get("text"), str)]
        if texts:
            return "\n".join(texts)
    return None


# --- Claude Code `stream-json` ------------------------------------------------------------------

_CLAUDE_COMMAND_TOOLS = {"Bash", "PowerShell"}
_CLAUDE_EDIT_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}
_CLAUDE_AGENT_TOOLS = {"Agent", "Task"}
_CLAUDE_QUIET_SYSTEM = {"thinking_tokens", "task_updated", "status", "hook_started", "hook_response"}


_CLAUDE_STREAM_QUIET = {"message_delta", "message_stop", "content_block_stop", "ping"}
_CLAUDE_MESSAGES_KEPT = 64


class _ClaudeParser:
    """Claude Code `stream-json`, with or without `--include-partial-messages`.

    With that flag, `stream_event` lines carry the API's own stream: `message_start` names the
    message, `content_block_start` opens block `index`, and `content_block_delta` adds a piece of
    text or thinking to it. The whole block then comes again as an `assistant` line. A text or
    thinking block's `item_id` is `<message id>:<block index>` in both, so the pieces and the whole
    block pair up. An `assistant` line carries no index: it is taken from the streamed block of the
    same type that is not yet paired, or else from the block's place among the message's lines.
    """

    def __init__(self) -> None:
        self._tools: dict[str, tuple[str, dict[str, Any]]] = {}
        self._stream_message: dict[str | None, str] = {}  # parent -> id of the message being streamed
        self._streamed: dict[str, list[tuple[int, str]]] = {}  # message id -> (index, block type) started
        self._paired: dict[str, set[int]] = {}  # message id -> indexes an assistant line already took
        self._seen: dict[str, int] = {}  # message id -> blocks seen in assistant lines

    def feed(self, obj: dict[str, Any]) -> list[StreamEvent]:
        etype = _str_or_none(obj.get("type"))  # a list or an object here is an unknown kind, never a crash
        parent = _str_or_none(obj.get("parent_tool_use_id"))
        if etype == "stream_event":
            event = obj.get("event")
            return self._stream(event, parent) if isinstance(event, dict) else []
        if etype == "system":
            return self._system(obj)
        if etype == "assistant":
            return self._assistant(obj, parent)
        if etype == "user":
            return self._user(obj, parent)
        if etype == "rate_limit_event":
            info = obj.get("rate_limit_info")
            status = info.get("status") if isinstance(info, dict) else None
            if status in (None, "allowed"):
                return []
            text = "Close to a limit of this plan" if status == "allowed_warning" else f"rate limit {status}"
            return [StreamEvent("notice", text=text, status=str(status), raw_type=etype)]
        if etype == "conversation_reset":  # after /clear
            return []
        if etype == "result":
            events: list[StreamEvent] = []
            subtype = _str_or_none(obj.get("subtype"))
            if obj.get("is_error"):
                errors = obj.get("errors")
                text = "; ".join(str(e) for e in errors) if isinstance(errors, list) and errors else None
                events.append(StreamEvent("error", text=text or _str_or_none(obj.get("result")) or subtype, raw_type=etype))
            usage = _token_counts(obj.get("usage"))
            if usage:
                events.append(StreamEvent("usage", usage=usage, raw_type=etype))
            events.append(StreamEvent("done", text=_str_or_none(obj.get("result")), status=subtype, raw_type=etype))
            return events
        return [StreamEvent("notice", text=f"unrecognised claude event {etype!r}", raw_type=_str_or_none(etype))]

    def _system(self, obj: dict[str, Any]) -> list[StreamEvent]:
        sub = _str_or_none(obj.get("subtype"))
        raw = f"system/{sub}"
        if sub == "init":
            return [StreamEvent("session", text=_str_or_none(obj.get("session_id")), raw_type=raw)]
        if sub in _CLAUDE_QUIET_SYSTEM:
            return []
        parent = _str_or_none(obj.get("tool_use_id"))
        task_id = _str_or_none(obj.get("task_id"))
        if sub == "task_started":
            text = f"sub-agent started: {obj.get('description') or obj.get('subagent_type') or ''}".rstrip(": ")
            return [StreamEvent("notice", text=text, item_id=task_id, parent_id=parent, raw_type=raw)]
        if sub == "task_progress":
            return [StreamEvent("notice", text=_str_or_none(obj.get("description")), item_id=task_id,
                                parent_id=parent, raw_type=raw)]
        if sub == "task_notification":
            status = _str_or_none(obj.get("status"))
            text = f"sub-agent {status or 'finished'}: {obj.get('summary') or ''}".rstrip(": ")
            return [StreamEvent("notice", text=text, item_id=task_id, parent_id=parent, status=status, raw_type=raw)]
        return [StreamEvent("notice", text=f"claude system {sub}", raw_type=raw)]

    def _stream(self, event: dict[str, Any], parent: str | None) -> list[StreamEvent]:
        etype = _str_or_none(event.get("type"))
        raw = f"stream_event/{etype}"
        if etype == "message_start":
            message = event.get("message")
            msg_id = _str_or_none(message.get("id")) if isinstance(message, dict) else None
            if msg_id:
                self._stream_message[parent] = msg_id
                self._remember(msg_id)
                self._streamed.setdefault(msg_id, [])
            return []
        msg_id = self._stream_message.get(parent)
        index = _int_or_none(event.get("index"))
        if etype == "content_block_start":
            block = event.get("content_block")
            btype = block.get("type") if isinstance(block, dict) else None
            if msg_id and index is not None and isinstance(btype, str):
                self._streamed.setdefault(msg_id, []).append((index, btype))
            return []
        if etype == "content_block_delta":
            delta = event.get("delta")
            if not isinstance(delta, dict) or msg_id is None or index is None:
                return []
            item_id = f"{msg_id}:{index}"
            dtype = delta.get("type")
            raw = f"{raw}/{dtype}"
            if dtype == "text_delta":
                text = delta.get("text")
                if isinstance(text, str) and text:
                    return [StreamEvent("message_delta", text=text, item_id=item_id, parent_id=parent, raw_type=raw)]
            elif dtype == "thinking_delta":
                # Claude Code often streams thinking as empty pieces (only a token estimate): nothing to show.
                text = delta.get("thinking")
                if isinstance(text, str) and text:
                    return [StreamEvent("thinking_delta", text=text, item_id=item_id, parent_id=parent, raw_type=raw)]
            return []  # signature_delta, input_json_delta: the whole block follows as an assistant line
        if etype in _CLAUDE_STREAM_QUIET:
            return []
        return [StreamEvent("notice", text=f"unrecognised claude stream event {etype!r}", raw_type=raw)]

    def _remember(self, msg_id: str) -> None:
        """Keep the pairing state of the last few messages only."""
        for table in (self._streamed, self._paired, self._seen):
            while len(table) > _CLAUDE_MESSAGES_KEPT:
                table.pop(next(iter(table)))

    def _block_id(self, msg_id: str | None, btype: str) -> str | None:
        if not msg_id:
            return None
        ordinal = self._seen.get(msg_id, 0)
        self._seen[msg_id] = ordinal + 1
        self._remember(msg_id)
        paired = self._paired.setdefault(msg_id, set())
        for index, started_type in self._streamed.get(msg_id, ()):
            if started_type == btype and index not in paired:
                paired.add(index)
                return f"{msg_id}:{index}"
        return f"{msg_id}:{ordinal}"

    def _assistant(self, obj: dict[str, Any], parent: str | None) -> list[StreamEvent]:
        message = obj.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        msg_id = _str_or_none(message.get("id")) if isinstance(message, dict) else None
        events: list[StreamEvent] = []
        for block in content if isinstance(content, list) else []:
            if not isinstance(block, dict):
                continue
            btype = block.get("type")
            raw = f"assistant/{btype}"
            block_id = self._block_id(msg_id, btype) if isinstance(btype, str) else None
            if btype == "text":
                events.append(StreamEvent("message", text=_str_or_none(block.get("text")), item_id=block_id,
                                          parent_id=parent, raw_type=raw))
            elif btype == "thinking":
                text = block.get("thinking")
                if isinstance(text, str) and text.strip():
                    events.append(StreamEvent("thinking", text=text, item_id=block_id, parent_id=parent, raw_type=raw))
            elif btype == "tool_use":
                name = str(block.get("name") or "")
                tool_input = block.get("input") if isinstance(block.get("input"), dict) else {}
                use_id = _str_or_none(block.get("id"))
                if use_id:
                    self._tools[use_id] = (name, tool_input)
                if name in _CLAUDE_COMMAND_TOOLS:
                    events.append(StreamEvent("command", text=_str_or_none(tool_input.get("command")), tool=name,
                                              input=tool_input, item_id=use_id, parent_id=parent, raw_type=raw))
                else:
                    events.append(StreamEvent("tool_call", tool=name, input=tool_input, item_id=use_id,
                                              parent_id=parent, raw_type=raw))
        return events

    def _user(self, obj: dict[str, Any], parent: str | None) -> list[StreamEvent]:
        message = obj.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        events: list[StreamEvent] = []
        for block in content if isinstance(content, list) else []:
            if not isinstance(block, dict) or block.get("type") != "tool_result":
                continue  # the prompt itself, or a sub-agent's prompt: not something the agent did
            use_id = _str_or_none(block.get("tool_use_id"))
            name, tool_input = self._tools.get(use_id or "", ("", {}))
            output = _block_text(block.get("content"))
            is_error = bool(block.get("is_error"))
            if len(content) == 1 and not is_error:  # the structured result is of the message, so of its one block
                output = _claude_shown_result(name, obj.get("tool_use_result")) or output
            status = "error" if is_error else "ok"
            raw = "user/tool_result"
            if name in _CLAUDE_COMMAND_TOOLS:
                # Claude reports no exit code in a tool result; none is made up here.
                events.append(StreamEvent("command_result", text=_str_or_none(tool_input.get("command")), tool=name,
                                          input=tool_input, output=output, item_id=use_id, parent_id=parent,
                                          status=status, raw_type=raw))
            elif name in _CLAUDE_EDIT_TOOLS and not is_error:
                path = tool_input.get("file_path") or tool_input.get("notebook_path")
                events.append(StreamEvent("file_edit", path=_str_or_none(path), tool=name, text=output,
                                          item_id=use_id, parent_id=parent, status=status, raw_type=raw))
            else:
                events.append(StreamEvent("tool_result", tool=name or None, output=output, item_id=use_id,
                                          parent_id=parent, status=status, raw_type=raw))
        return events


def _claude_shown_result(name: str, result: Any) -> str | None:
    """What a person is to see of a Claude tool result, from the structured result sent beside the text for the model:
    an edit's patch as a unified diff, with the file's own line numbers, a sub-agent's report without the notes Claude
    Code wraps it in, and each question with its answer. None when there is nothing better than the text."""
    if not isinstance(result, dict):
        return None
    if name in _CLAUDE_EDIT_TOOLS:
        patch = result.get("structuredPatch")
        lines: list[str] = []
        for hunk in patch if isinstance(patch, list) else []:
            body = hunk.get("lines") if isinstance(hunk, dict) else None
            starts = (hunk.get("oldStart"), hunk.get("newStart")) if isinstance(hunk, dict) else ()
            if not isinstance(body, list) or not all(type(n) is int for n in starts):
                return None
            lines.append(f"@@ -{starts[0]} +{starts[1]} @@")
            lines.extend(line for line in body if isinstance(line, str))
        return "\n".join(lines) or None
    if name in _CLAUDE_AGENT_TOOLS:
        return _block_text(result.get("content"))
    if name == "AskUserQuestion" and isinstance(result.get("answers"), dict):
        return "\n".join(f"{asked} → {given}" for asked, given in result["answers"].items()) or None
    return None


def _block_text(content: Any) -> str | None:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        texts = [c.get("text") for c in content if isinstance(c, dict) and isinstance(c.get("text"), str)]
        return "\n".join(texts) if texts else None
    return None


# --- agy `--output-format stream-json` ----------------------------------------------------------

_AGY_COMMAND_TOOLS = {"run_command"}
_AGY_EDIT_TOOLS = {
    "write_file", "edit_file", "write_to_file", "replace_file_content", "multi_replace_file_content",
    "sed_file", "notebook_edit",
}
_AGY_PATH_KEYS = ("Path", "TargetFile", "AbsolutePath", "FilePath", "file_path", "path")
_AGY_EXIT_RE = re.compile(r"^Command exited with code (-?\d+)\.")
_AGY_OUTPUT_RE = re.compile(r"\n\s*Command output:\n(.*)\Z", re.S)


class _AgyParser:
    def __init__(self) -> None:
        self._deltas: dict[str, list[str]] = {}

    def feed(self, obj: dict[str, Any]) -> list[StreamEvent]:
        event = _str_or_none(obj.get("event"))
        if event == "init":
            return [StreamEvent("session", text=_str_or_none(obj.get("conversation_id")), raw_type=event)]
        if event == "step_update":
            su = obj.get("step_update")
            return self._step(su) if isinstance(su, dict) else []
        if event == "result":
            result = obj.get("result")
            if not isinstance(result, dict):
                return []
            status = _str_or_none(result.get("status"))
            events: list[StreamEvent] = []
            if status not in (None, "SUCCESS", "OK"):
                err = result.get("error")
                text = err.get("message") if isinstance(err, dict) else err
                events.append(StreamEvent("error", text=_str_or_none(text) or f"agy reported {status}", raw_type=event))
            usage = _token_counts(result.get("usage"))
            if usage:
                events.append(StreamEvent("usage", usage=usage, raw_type=event))
            events.append(StreamEvent("done", text=_str_or_none(result.get("response")), status=status, raw_type=event))
            return events
        return [StreamEvent("notice", text=f"unrecognised agy event {event!r}", raw_type=_str_or_none(event))]

    def _step(self, su: dict[str, Any]) -> list[StreamEvent]:
        stype = _str_or_none(su.get("step_type"))
        state = _str_or_none(su.get("state"))
        step = _str_or_none(su.get("step_index"))
        raw = f"step_update/{stype}"
        if stype in {"user_input", "system_message"}:
            return []
        if stype == "agent_response":
            events: list[StreamEvent] = []
            delta = su.get("text_delta")
            if isinstance(delta, str) and delta:
                self._deltas.setdefault(step or "", []).append(delta)
                events.append(StreamEvent("message_delta", text=delta, item_id=step, raw_type=raw))
            if state != "ACTIVE":
                parts = self._deltas.pop(step or "", [])
                text = "".join(parts).strip()
                if text:
                    events.append(StreamEvent("message", text=text, item_id=step, status=state, raw_type=raw))
            return events
        if stype == "tool":
            return self._tool(su, state=state, step=step, raw=raw)
        return [StreamEvent("notice", text=f"agy step {stype}", item_id=step, status=state, raw_type=raw)]

    def _tool(self, su: dict[str, Any], *, state: str | None, step: str | None, raw: str) -> list[StreamEvent]:
        info = su.get("tool_info") if isinstance(su.get("tool_info"), dict) else {}
        name = str(su.get("tool_name") or info.get("name") or "")
        params = info.get("parameters") if isinstance(info.get("parameters"), dict) else {}
        output = _str_or_none(info.get("output"))
        tool_name: str | None = name or None
        tool_input: dict[str, Any] | str | None = params
        if name == "call_mcp_tool":
            server, inner = params.get("ServerName"), params.get("ToolName")
            if inner:
                tool_name = f"{server}.{inner}" if server else str(inner)
            args = params.get("Arguments")
            tool_input = args if isinstance(args, (dict, str)) else params
        if state == "ACTIVE":
            if name in _AGY_COMMAND_TOOLS:
                return [StreamEvent("command", text=_str_or_none(params.get("CommandLine")), tool=name,
                                    input=params, item_id=step, status=state, raw_type=raw)]
            return [StreamEvent("tool_call", tool=tool_name, input=tool_input, item_id=step, status=state, raw_type=raw)]
        if name in _AGY_COMMAND_TOOLS:
            exit_code = None
            body = output
            if output:
                m = _AGY_EXIT_RE.match(output)
                if m:
                    exit_code = int(m.group(1))
                    out_m = _AGY_OUTPUT_RE.search(output)
                    body = out_m.group(1) if out_m else ""
            return [StreamEvent("command_result", text=_str_or_none(params.get("CommandLine")), tool=name,
                                input=params, output=body, exit_code=exit_code, item_id=step, status=state,
                                raw_type=raw)]
        if name in _AGY_EDIT_TOOLS and state == "DONE":
            path = next((params[k] for k in _AGY_PATH_KEYS if isinstance(params.get(k), str)), None)
            return [StreamEvent("file_edit", path=path, tool=name, text=output, item_id=step, status=state, raw_type=raw)]
        return [StreamEvent("tool_result", tool=tool_name, input=tool_input, output=output, item_id=step,
                            status=state, raw_type=raw)]


# --- The parser ---------------------------------------------------------------------------------

_PARSERS: dict[str, Callable[[], Any]] = {"codex": _CodexParser, "claude": _ClaudeParser, "agy": _AgyParser}
KNOWN_CLIS = frozenset(_PARSERS)


class StreamParser:
    """Turns raw CLI stdout lines into StreamEvents. It keeps state: Claude's tool results are
    matched to the tool calls that asked for them, and agy's text deltas are joined into messages.

    An unknown `cli` gives no events for any line.
    """

    def __init__(self, cli: str | None) -> None:
        self.cli = cli
        factory = _PARSERS.get(cli or "")
        self._impl = factory() if factory else None

    @property
    def known(self) -> bool:
        return self._impl is not None

    def feed(self, line: str) -> list[StreamEvent]:
        if self._impl is None:
            return []
        text = line.strip()
        if not text:
            return []
        try:
            obj = json.loads(text)
        except ValueError:
            return [StreamEvent("notice", text=text, raw_type="text")]
        if not isinstance(obj, dict):
            return [StreamEvent("notice", text=text, raw_type="text")]
        return self._impl.feed(obj)


def parse_lines(cli: str | None, lines: Iterable[str]) -> list[StreamEvent]:
    parser = StreamParser(cli)
    events: list[StreamEvent] = []
    for line in lines:
        events.extend(parser.feed(line))
    return events

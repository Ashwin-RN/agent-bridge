"""`agent-bridge watch`: follow one job's stream log and print what its CLI is doing, a line per event.

It only reads files under `<state_dir>/streams/`. It never opens `bridge.db`, never imports the job
manager or the server, and never registers as an owner, so it is safe beside any running window.

    agent-bridge watch [JOB_ID] [--raw] [--no-follow] [--prompt]

With no JOB_ID it picks the stream log of the most recently started job (by the header's
`started_at`, else the file's modified time).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any, TextIO

from agent_bridge.config import state_dir_from_env
from agent_bridge.status_text import sanitize, truncate
from agent_bridge.stream_events import (
    DEFAULT_POLL_SECONDS,
    STREAM_SUFFIX,
    StreamEvent,
    StreamGone,
    StreamParser,
    follow_records,
    read_header,
    read_records,
    stream_path,
    streams_dir,
)

EXIT_OK = 0
EXIT_UNKNOWN_JOB = 1
EXIT_NO_STREAMS = 3
EXIT_GONE = 4

PROMPT_PREVIEW_LINES = 5
FIELD_CHARS = 200
OUTPUT_TAIL_LINES = 3


# --- Choosing the file --------------------------------------------------------------------------


def _valid_job_id(job_id: str) -> bool:
    return bool(job_id) and all(c.isalnum() or c in "-_." for c in job_id) and not job_id.startswith(".")


def _started_at(path: Path) -> float:
    header = read_header(path)
    raw = header.get("started_at") if header else None
    if isinstance(raw, str) and raw:
        try:
            return datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
        except ValueError:
            pass
    try:
        return path.stat().st_mtime
    except OSError:
        return float("-inf")


def latest_stream(state_dir: Path) -> Path | None:
    """The stream log of the most recently started job, or None when there is none."""
    folder = streams_dir(state_dir)
    try:
        files = [p for p in folder.iterdir() if p.suffix == STREAM_SUFFIX and p.is_file()]
    except OSError:
        return None
    if not files:
        return None
    return max(files, key=lambda p: (_started_at(p), p.name))


# --- Formatting ---------------------------------------------------------------------------------


def _one_line(value: Any, limit: int = FIELD_CHARS) -> str:
    if isinstance(value, (dict, list)):
        value = json.dumps(value, ensure_ascii=False, separators=(", ", ": "))
    return truncate(sanitize(value), limit)


def _lines(value: Any) -> list[str]:
    """Text split into clean lines: control characters and escapes out, blank lines at the ends dropped."""
    if value is None:
        return []
    lines = [sanitize(line) for line in str(value).replace("\r\n", "\n").split("\n")]
    while lines and not lines[-1]:
        lines.pop()
    while lines and not lines[0]:
        lines.pop(0)
    return lines


def _usage_text(usage: dict[str, int] | None) -> str:
    if not usage:
        return "usage: none reported"
    return "usage: " + ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in usage.items())


def format_event(event: StreamEvent) -> list[str]:
    """Readable lines for one event; none for an event that a later one repeats (a text delta, a piece of a
    command's output, whose result prints the end of it)."""
    k = event.kind
    if k in ("message_delta", "command_output"):
        return []
    if k == "message":
        lines = _lines(event.text) or [""]
        return [f"assistant: {lines[0]}", *(f"  {line}" for line in lines[1:])]
    if k == "thinking":
        return [f"thinking: {_one_line(event.text)}"]
    if k == "session":
        return [f"session {_one_line(event.text)}"]
    if k == "tool_call":
        return [f"tool {_one_line(event.tool)} {_one_line(event.input)}".rstrip()]
    if k == "tool_result":
        status = f" ({event.status})" if event.status and event.status not in {"ok", "completed", "DONE"} else ""
        return [f"tool {_one_line(event.tool)} returned{status}: {_one_line(event.output)}".rstrip(": ")]
    if k == "command":
        return [f"$ {_one_line(event.text)}"]
    if k == "command_result":
        if event.exit_code is not None:
            ended = f"exit {event.exit_code}"
        else:
            ended = {"error": "failed, no exit code reported", "ok": "ok, no exit code reported"}.get(
                event.status or "", "ended, no exit code reported"
            )
        out = [f"$ {_one_line(event.text)} -> {ended}"]
        tail = _lines(event.output)[-OUTPUT_TAIL_LINES:]
        out += [f"  | {truncate(line, FIELD_CHARS)}" for line in tail]
        return out
    if k == "file_edit":
        how = f" ({_one_line(event.text, 40)})" if event.text and len(event.text) <= 40 and "@@" not in event.text else ""
        return [f"edit {_one_line(event.path)}{how}"]
    if k == "error":
        return [f"error: {_one_line(event.text)}"]
    if k == "notice":
        return [f"note: {_one_line(event.text)}"]
    if k == "usage":
        return [_usage_text(event.usage)]
    if k == "done":
        return [f"turn done: {_one_line(event.status) or 'finished'}"]
    return []


def _stamp(t: Any) -> str:
    return f"[{float(t):7.1f}s] " if isinstance(t, (int, float)) and not isinstance(t, bool) else "[      ?] "


def format_header(header: dict[str, Any], *, full_prompt: bool) -> list[str]:
    def v(key: str) -> str:
        return _one_line(header.get(key)) or "-"

    out = [
        f"job {v('job_id')}  backend {v('backend')}  model {v('model')}  effort {v('effort')}  mode {v('mode')}",
    ]
    if header.get("label") or header.get("parent_run"):
        out.append(f"label {v('label')}  parent_run {v('parent_run')}")
    out.append(f"cwd {v('cwd')}")
    out.append(f"started {v('started_at')}")
    prompt = _lines(header.get("prompt"))
    if not prompt:
        out.append("prompt: (none recorded)")
    elif full_prompt or len(prompt) <= PROMPT_PREVIEW_LINES:
        out.append("prompt:")
        out += [f"  {line}" for line in prompt]
    else:
        out.append(f"prompt (first {PROMPT_PREVIEW_LINES} of {len(prompt)} lines, --prompt for all):")
        out += [f"  {line}" for line in prompt[:PROMPT_PREVIEW_LINES]]
    return out


def _end_line(rec: dict[str, Any]) -> str:
    code = rec.get("exit_code")
    code_text = f", exit code {code}" if code is not None else ""
    t = rec.get("t")
    after = f" after {float(t):.1f}s" if isinstance(t, (int, float)) and not isinstance(t, bool) else ""
    return f"job ended: {_one_line(rec.get('status')) or 'unknown'}{code_text}{after}"


# --- The command --------------------------------------------------------------------------------


class _Printer:
    def __init__(self, out: TextIO, err: TextIO, *, raw: bool, full_prompt: bool) -> None:
        self.out, self.err = out, err
        self.raw = raw
        self.full_prompt = full_prompt
        self.parser: StreamParser | None = None
        self.saw_header = False
        self.ended = False

    def _say(self, lines: list[str], *, info: bool = False) -> None:
        # In --raw mode stdout carries only the CLI's own lines; everything else goes to stderr.
        stream = self.err if (info and self.raw) else self.out
        for line in lines:
            stream.write(line + "\n")
        stream.flush()

    def record(self, rec: dict[str, Any]) -> None:
        k = rec.get("k")
        if k == "header":
            self.saw_header = True
            self.parser = StreamParser(_str(rec.get("cli")))
            lines = format_header(rec, full_prompt=self.full_prompt)
            if not self.raw and not self.parser.known:
                lines.append(f"(stream format {_one_line(rec.get('cli')) or 'unknown'} is not known here: raw lines follow)")
            self._say(lines + [""], info=True)
        elif k == "out":
            line = rec.get("line")
            if not isinstance(line, str):
                return
            if self.raw:
                self.out.write(line.rstrip("\r\n") + "\n")
                self.out.flush()
                return
            parser = self.parser or StreamParser(None)
            if not parser.known:
                self._say([_stamp(rec.get("t")) + _one_line(line, 1000)])
                return
            for event in parser.feed(line):
                lines = format_event(event)
                if not lines:
                    continue
                indent = "  [sub-agent] " if event.parent_id else ""
                stamp = _stamp(rec.get("t"))
                self._say([stamp + indent + lines[0], *(" " * len(stamp) + indent + rest for rest in lines[1:])])
        elif k == "err":
            line = rec.get("line")
            if not isinstance(line, str):
                return
            if self.raw:
                self.err.write(line.rstrip("\r\n") + "\n")
                self.err.flush()
            else:
                self._say([_stamp(rec.get("t")) + "stderr: " + _one_line(line, 1000)])
        elif k == "truncated":
            self._say([f"(the stream log reached its size cap of {_one_line(rec.get('limit_bytes'))} bytes; "
                       "the rest of this job was not logged)"], info=True)
        elif k == "end":
            self.ended = True
            self._say(["", _end_line(rec)], info=True)
        # Any other `k` is from a newer writer: skipped.


def _str(value: Any) -> str | None:
    return value if isinstance(value, str) else None


class _WatchParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        super().error(sanitize(message))


def _parser() -> argparse.ArgumentParser:
    p = _WatchParser(
        prog="agent-bridge watch",
        description="Follow a job's stream log and print what its CLI is doing. Reads files only.",
    )
    p.add_argument("job_id", nargs="?", metavar="JOB_ID", help="the job to watch (default: the most recently started)")
    p.add_argument("--raw", action="store_true", help="print the CLI's raw output lines instead of events")
    p.add_argument("--no-follow", action="store_true", help="print what is logged so far and exit")
    p.add_argument("--prompt", action="store_true", help="print the whole prompt, not its first lines")
    p.add_argument("--interval", type=float, default=DEFAULT_POLL_SECONDS, metavar="SECONDS",
                   help=f"how often to look for new lines (default {DEFAULT_POLL_SECONDS:g})")
    p.add_argument("--state-dir", metavar="PATH",
                   help="the bridge's state folder (default AGENT_BRIDGE_STATE_DIR, else ~/.agent-bridge)")
    return p


def _safe_streams() -> None:
    """Never fail on a character the console cannot show (cp1252 on Windows): replace it."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")  # type: ignore[union-attr]
        except (AttributeError, ValueError, OSError):
            pass


def run(
    argv: list[str],
    *,
    out: TextIO | None = None,
    err: TextIO | None = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> int:
    if out is None or err is None:
        _safe_streams()
    out = out or sys.stdout
    err = err or sys.stderr
    args = _parser().parse_args(argv)
    state_dir = Path(args.state_dir).expanduser() if args.state_dir else state_dir_from_env()
    folder = streams_dir(state_dir)

    if args.job_id is not None:
        if not _valid_job_id(args.job_id):
            err.write(f"agent-bridge watch: {sanitize(args.job_id)!r} is not a job id.\n")
            return EXIT_UNKNOWN_JOB
        path = stream_path(state_dir, args.job_id)
        if not path.is_file():
            err.write(
                f"agent-bridge watch: no stream log for job {sanitize(args.job_id)!r} in {sanitize(folder)}. "
                "The id is wrong, the job has not started yet, or it ran before stream logs existed.\n"
            )
            return EXIT_UNKNOWN_JOB
    else:
        found = latest_stream(state_dir)
        if found is None:
            err.write(f"agent-bridge watch: no stream logs in {sanitize(folder)} yet: no job has written one "
                      "with this state folder.\n")
            return EXIT_NO_STREAMS
        path = found

    printer = _Printer(out, err, raw=args.raw, full_prompt=args.prompt)
    try:
        if args.no_follow:
            records = read_records(path)
        else:
            records = follow_records(path, poll_seconds=max(0.05, args.interval), sleep=sleep, clock=clock)
        for rec in records:
            printer.record(rec)
    except (StreamGone, FileNotFoundError):
        err.write(f"\nagent-bridge watch: the stream log {sanitize(path)} was removed while it was being read.\n")
        return EXIT_GONE
    except KeyboardInterrupt:
        err.write("\nagent-bridge watch: stopped watching; the job carries on.\n")
        return EXIT_OK
    except BrokenPipeError:
        try:
            sys.stdout = open(os.devnull, "w")  # noqa: SIM115 - silence the flush at exit
        except OSError:
            pass
        return EXIT_OK
    if args.no_follow and not printer.ended:
        printer._say(["", "(still running: the log has no end record yet)"], info=True)
    return EXIT_OK

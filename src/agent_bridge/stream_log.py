"""Per-job stream log: every line a subagent's CLI writes, kept on disk while the job runs.

Each job writes `<state_dir>/streams/<job_id>.jsonl`: UTF-8, one JSON object per line, flushed within
`FLUSH_SECONDS` of each record (at once off an event loop) and at the end, so another process can tail it. The
records are, in order:

- `{"k":"header","v":1,"job_id",...,"prompt"}` once, first;
- `{"k":"out","t":...,"line":...}` for each stdout line and `{"k":"err","t":...,"line":...}` for each
  stderr line, `t` being seconds since the header;
- `{"k":"truncated","t":...,"limit_bytes":N}` once, if the file reaches `MAX_BYTES`, after which no
  more `out` or `err` records are written;
- `{"k":"end","t":...,"status":...,"exit_code":...}` once, last, whichever way the job ended.

The log never changes a job's outcome: any error while opening or writing it is swallowed, and the
log turns itself off for that job. A reader task that raised would kill the job, so nothing here may.
"""

from __future__ import annotations

import contextvars
import json
import logging
import os
import threading
import time
from collections.abc import Callable, Iterable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, BinaryIO

logger = logging.getLogger(__name__)

FORMAT_VERSION = 1
MAX_BYTES = 50 * 1024 * 1024
STREAMS_DIRNAME = "streams"
SUFFIX = ".jsonl"
FLUSH_SECONDS = 0.1  # the longest a written record waits in the buffer


def streams_dir(state_dir: Path) -> Path:
    return Path(state_dir) / STREAMS_DIRNAME


def stream_path(state_dir: Path, job_id: str) -> Path:
    return streams_dir(state_dir) / f"{job_id}{SUFFIX}"


def _open_file(path: Path) -> BinaryIO:
    path.parent.mkdir(parents=True, exist_ok=True)
    return open(path, "wb")  # noqa: SIM115 - held open for the life of the job


class StreamLog:
    """Writer for one job's stream file. Every method is safe to call in any state and never raises."""

    def __init__(self, path: Path, *, redact: Callable[[str], str] | None = None) -> None:
        self.path = Path(path)
        self._redact = redact
        self._lock = threading.Lock()
        self._fh: BinaryIO | None = None
        self._t0 = 0.0
        self._bytes = 0
        self._started = False
        self._disabled = False
        self._truncated = False
        self._ended = False
        self._flush_due = False
        self._err_buf = bytearray()

    @property
    def started(self) -> bool:
        return self._started

    @property
    def active(self) -> bool:
        return self._started and not self._disabled and not self._ended

    def add_redaction(self, redact: Callable[[str], str]) -> None:
        """Apply `redact` too, after any redaction already set, to every line written from now on."""
        before = self._redact
        self._redact = redact if before is None else (lambda text: redact(before(text)))

    def start(self, header: dict[str, Any]) -> None:
        """Open the file and write the header. A second call does nothing."""
        with self._lock:
            if self._started:
                return
            self._started = True
            self._t0 = time.perf_counter()
            try:
                record = {"k": "header", "v": FORMAT_VERSION, **header}
                prompt = record.get("prompt")
                if isinstance(prompt, str):
                    record["prompt"] = self._clean(prompt)
                self._fh = _open_file(self.path)
                self._write(record)
            except Exception as exc:
                self._disable(exc)

    def out(self, line: str) -> None:
        self._line("out", line)

    def err(self, line: str) -> None:
        self._line("err", line)

    def err_chunk(self, chunk: bytes) -> None:
        """Take a raw stderr chunk and write each complete line in it; a partial line waits for more."""
        if not self.active:
            return
        try:
            if b"\n" not in chunk:
                self._err_buf.extend(chunk)
                return
            *lines, rest = chunk.split(b"\n")
            lines[0] = bytes(self._err_buf) + lines[0]
            self._err_buf = bytearray(rest)
            for raw in lines:
                self._line("err", raw.decode("utf-8", errors="replace"))
        except Exception as exc:
            with self._lock:
                self._disable(exc)

    def end(self, status: str | None, exit_code: int | None) -> None:
        """Write any partial stderr line, then the `end` record, and close the file. Runs once."""
        if self._ended or not self._started:
            self._ended = True
            return
        if self._err_buf:
            tail = bytes(self._err_buf)
            self._err_buf.clear()
            self._line("err", tail.decode("utf-8", errors="replace"))
        with self._lock:
            self._ended = True
            if not self._disabled:
                try:
                    code = exit_code if isinstance(exit_code, int) and not isinstance(exit_code, bool) else None
                    self._write({"k": "end", "t": self._elapsed(), "status": status, "exit_code": code})
                except Exception as exc:
                    self._disable(exc)
            self._close()

    # --- internals ---

    def _line(self, kind: str, line: str) -> None:
        with self._lock:
            if self._disabled or self._ended or not self._started or self._truncated:
                return
            try:
                text = self._clean(line.rstrip("\r\n"))
                data = self._encode({"k": kind, "t": self._elapsed(), "line": text})
                limit = MAX_BYTES
                if self._bytes + len(data) > limit:
                    self._truncated = True
                    self._write({"k": "truncated", "t": self._elapsed(), "limit_bytes": limit})
                    return
                self._write_bytes(data)
            except Exception as exc:
                self._disable(exc)

    def _clean(self, text: str) -> str:
        if self._redact is None:
            return text
        return self._redact(text)

    def _elapsed(self) -> float:
        return round(max(0.0, time.perf_counter() - self._t0), 6)

    @staticmethod
    def _encode(record: dict[str, Any]) -> bytes:
        return (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8", errors="replace")

    def _write(self, record: dict[str, Any]) -> None:
        self._write_bytes(self._encode(record))

    def _write_bytes(self, data: bytes) -> None:
        if self._fh is None:
            raise OSError("stream log is not open")
        self._fh.write(data)
        self._bytes += len(data)
        if self._flush_due:
            return
        import asyncio

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:  # no loop to flush later on: now
            self._fh.flush()
            return
        self._flush_due = True
        loop.call_later(FLUSH_SECONDS, self._flush)

    def _flush(self) -> None:
        with self._lock:
            self._flush_due = False
            if self._fh is not None:
                try:
                    self._fh.flush()
                except Exception as exc:
                    self._disable(exc)

    def _disable(self, exc: BaseException) -> None:
        if not self._disabled:
            logger.warning("Stream log %s turned off after an error: %s", self.path, exc)
        self._disabled = True
        self._close()

    def _close(self) -> None:
        fh, self._fh = self._fh, None
        if fh is not None:
            try:
                fh.close()
            except Exception:
                pass


class _NullStreamLog(StreamLog):
    """Stands in when no job set a log (a runner driven directly), so callers need no checks."""

    def __init__(self) -> None:
        super().__init__(Path(os.devnull))
        self._started = True
        self._disabled = True

    def start(self, header: dict[str, Any]) -> None:
        return

    def end(self, status: str | None, exit_code: int | None) -> None:
        return


NULL_STREAM_LOG: StreamLog = _NullStreamLog()

CURRENT_STREAM_LOG: contextvars.ContextVar[StreamLog | None] = contextvars.ContextVar(
    "agent_bridge_stream_log", default=None
)


def current() -> StreamLog:
    """The log of the job whose task is running, or a log that writes nothing."""
    log = CURRENT_STREAM_LOG.get()
    return log if log is not None else NULL_STREAM_LOG


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _delete_file(path: Path) -> None:
    os.remove(path)


def remove_orphan_stream_files(
    state_dir: Path,
    existing_job_ids: Callable[[set[str]], Iterable[str]],
) -> int:
    """Delete every stream file whose job row is gone. Returns how many files went.

    The folder is listed first and the rows are looked up after, so a job whose row and file both
    appear in between is never taken for an orphan (a job's row is written before its file).
    A file that cannot be deleted (on Windows, WinError 32 while another process has it open) is left
    for the next call. Never raises.
    """
    removed = 0
    try:
        folder = streams_dir(state_dir)
        if not folder.is_dir():
            return 0
        files = {
            entry.stem: entry
            for entry in folder.iterdir()
            if entry.suffix == SUFFIX and entry.is_file()
        }
        if not files:
            return 0
        keep = set(existing_job_ids(set(files)))
        for job_id, entry in files.items():
            if job_id in keep:
                continue
            try:
                _delete_file(entry)
                removed += 1
            except OSError as exc:
                logger.debug("Could not delete stream file %s yet: %s", entry, exc)
    except Exception as exc:
        logger.debug("Stream file cleanup in %s skipped: %s", state_dir, exc)
    return removed

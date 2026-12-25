"""What abc's own records (`trace.py`, `record.py`) share: the thread their writes are done on, and the guard round the
calls that feed them. Neither ever holds a turn up or ends one."""

from __future__ import annotations

import functools
import queue
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

FLUSH_SECONDS = 0.5  # how long closing waits for a session's last rows to be written
IDLE_SECONDS = 30.0  # how long the thread waits for work before it ends (the next job starts one)


class BackgroundWriter:
    """One daemon thread that does the jobs in order (`_do_job`). `_put` never blocks and never raises; `flush` waits,
    at most `timeout`, for what was given before it."""

    thread_name = "abc-writer"

    def __init__(self, state_dir: Path, *, idle: float = IDLE_SECONDS) -> None:
        self.state_dir = Path(state_dir)
        self.idle = idle
        self._jobs: queue.SimpleQueue[tuple[str, Any]] = queue.SimpleQueue()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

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
                self._thread = threading.Thread(target=self._run, name=self.thread_name, daemon=True)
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
            if job == "flush":
                value.set()
                continue
            try:
                self._do_job(job, value)
            except Exception:  # noqa: BLE001 - a lost row is never a lost turn
                pass

    def _do_job(self, job: str, value: Any) -> None:
        raise NotImplementedError


def guarded(method: Callable[..., Any]) -> Callable[..., Any]:
    """A call that feeds a record never raises into the session: what goes wrong loses an entry, not the turn."""

    @functools.wraps(method)
    def call(*args: Any, **kwargs: Any) -> Any:
        try:
            return method(*args, **kwargs)
        except Exception:  # noqa: BLE001
            return None

    return call

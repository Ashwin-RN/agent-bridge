"""Regular-expression searches in processes of their own, so a pattern that would never finish can be stopped.

Python's `re` cannot be interrupted, and a model can write a pattern that backtracks for hours. A search with
`regex=true` therefore runs in a worker: a Python process running the program in `WORKER` and nothing else, started
on the first such search and kept warm for the next. It is given a pattern, some lines of text and a limit, compiles
the pattern itself (the server never does) and answers with the numbers of the matching lines; it reads no file,
writes nothing and starts nothing. Up to `WORKERS` searches run at once, each in its own worker, so a slow one does
not hold up another; a search that finds every worker busy waits for one, its wait counted in its own deadline.
Sending the request and waiting for the answer both stop at the deadline: then the worker is killed, the search
says it took too long, and the next search starts a fresh worker. A worker that cannot be killed is set aside and
the search says so; a worker that cannot be started makes the search say it is unavailable.

The worker is the base Python (no virtual environment, no site folder, `-I`), started in Python's own folder with an
environment holding only what Python needs to start (`SYSTEMROOT` on Windows), so it never imports abc's code or
anything from the project folder, and sees none of the server's other variables. A plain-text search
(`regex=false`) runs in the server: finding a fixed text always ends.
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import time

WORKERS = 3
WORKER = r'''# abc-tools search worker: reads framed JSON on stdin, answers on stdout
import json, re, sys
scan = int(sys.argv[1])
read, write = sys.stdin.buffer.read, sys.stdout.buffer.write
while True:
    head = read(4)
    if len(head) < 4:
        break
    job = json.loads(read(int.from_bytes(head, "big")))
    try:
        pattern = re.compile(job["pattern"])
    except re.error as exc:
        answer = {"error": str(exc)}
    else:
        hits, total = [], 0
        for n, line in enumerate(job["text"].split("\n"), job["base"]):
            line = line[:-1] if line.endswith("\r") else line
            m = pattern.search(line, 0, scan)
            if m:
                total += 1
                if len(hits) < job["limit"]:
                    hits.append([n, m.start() + 1])
        answer = {"hits": hits, "total": total}
    body = json.dumps(answer).encode()
    write(len(body).to_bytes(4, "big") + body)
    sys.stdout.buffer.flush()
'''


class TooLong(Exception):
    """The search did not finish by its deadline; the worker was stopped (the message says so if it could not be)."""


class Unavailable(Exception):
    """No search worker could be started, or it stopped before answering."""


def _environment() -> dict[str, str]:
    keep = ("SYSTEMROOT",) if sys.platform == "win32" else ()
    return {name: os.environ[name] for name in keep if name in os.environ}


class _Worker:
    def __init__(self, argv: list[str], cwd: str | None) -> None:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            self.proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.DEVNULL, creationflags=flags, cwd=cwd,
                                         env=_environment())
        except OSError:
            raise Unavailable("search is unavailable (the search worker could not be started)") from None
        self.answers: queue.Queue[bytes | None] = queue.Queue()
        out = self.proc.stdout
        assert out is not None
        answers = self.answers

        def pump() -> None:
            try:
                while True:
                    head = out.read(4)
                    if len(head) < 4:
                        break
                    answers.put(out.read(int.from_bytes(head, "big")))
            except (OSError, ValueError):
                pass
            finally:
                answers.put(None)

        threading.Thread(target=pump, name="abc-tools-search", daemon=True).start()

    def alive(self) -> bool:
        return self.proc.poll() is None

    def kill(self) -> bool:
        """Stop the worker; False when it could not be seen to stop."""
        try:
            self.proc.kill()
            self.proc.wait(timeout=5)
            return True
        except Exception:  # noqa: BLE001 - reported by the caller
            return self.proc.poll() is not None


class Searcher:
    def __init__(self, scan_chars: int, *, program: str = WORKER, python: str | None = None,
                 workers: int = WORKERS) -> None:
        self.python = python or getattr(sys, "_base_executable", None) or sys.executable
        self.argv = [self.python, "-I", "-S", "-c", program, str(scan_chars)]
        self._lock = threading.Lock()
        self._idle: list[_Worker] = []
        self._slots = threading.BoundedSemaphore(workers)
        self.set_aside = 0  # workers that could not be killed

    def _take(self) -> _Worker:
        with self._lock:
            while self._idle:
                worker = self._idle.pop()
                if worker.alive():
                    return worker
        return _Worker(self.argv, os.path.dirname(self.python) or None)

    def _give_back(self, worker: _Worker) -> None:
        with self._lock:
            self._idle.append(worker)

    def _drop(self, worker: _Worker) -> str:
        if worker.kill():
            return ""
        self.set_aside += 1
        return "; the search worker could not be stopped and was set aside, and a fresh one is used from now on"

    def stop(self) -> None:
        with self._lock:
            idle, self._idle = self._idle, []
        for worker in idle:
            worker.kill()

    def search(self, pattern: str, text: str, base: int, limit: int, deadline: float
               ) -> tuple[list[list[int]], int]:
        """The numbers (from `base`) of the first `limit` lines of `text` that match, each with the column its first
        match starts at, and how many match.
        Raises TooLong at the deadline (`time.monotonic()`), ValueError for a pattern that is not valid,
        Unavailable when no worker can run it."""
        if not self._slots.acquire(timeout=max(0.0, deadline - time.monotonic())):
            raise TooLong("search took too long: every search worker was busy")
        try:
            worker = self._take()
            body = json.dumps({"pattern": pattern, "text": text, "base": base, "limit": limit}).encode()
            stdin = worker.proc.stdin
            assert stdin is not None
            failed: list[BaseException] = []

            def send() -> None:
                try:
                    stdin.write(len(body).to_bytes(4, "big") + body)
                    stdin.flush()
                except BaseException as exc:  # noqa: BLE001 - a killed worker closes the pipe mid-write
                    failed.append(exc)

            writer = threading.Thread(target=send, name="abc-tools-search-send", daemon=True)
            writer.start()
            writer.join(max(0.0, deadline - time.monotonic()))
            if writer.is_alive():
                raise TooLong("search took too long" + self._drop(worker))
            if failed:
                self._drop(worker)
                raise Unavailable("search is unavailable (the search worker stopped)")
            try:
                answer = worker.answers.get(timeout=max(0.0, deadline - time.monotonic()))
            except queue.Empty:
                raise TooLong("search took too long" + self._drop(worker)) from None
            if answer is None:
                self._drop(worker)
                raise Unavailable("search is unavailable (the search worker stopped)")
            self._give_back(worker)
        finally:
            self._slots.release()
        reply = json.loads(answer)
        if "error" in reply:
            raise ValueError(f"the pattern is not a valid regular expression: {reply['error']}")
        return reply["hits"], reply["total"]

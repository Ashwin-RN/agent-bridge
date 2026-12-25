"""The one entry of `abc page`: `answer(args, root=..., state_dir=..., window=...)`, called by the window's server
for a lead's command, or by the command itself when no window started its shell.

A page not kept yet for this window is read by `work.py` in a process of its own, stopped after `READ_SECONDS`. So is a
file, at every ask, as it may have changed or be denied by now; but of a PDF or a Word file whose content is the one
already kept, the worker says only that, and the kept text is used; all the rest (parsing its reply, keeping, ranking, the words) runs in a
thread, so the window's loop never waits on it. Raises `AgentError` with a line fit to show for anything that cannot
be done.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

from agent_bridge.chat.agents.job import AgentError
from agent_bridge.chat.kept import drop_old
from agent_bridge.chat.pages import READ_SECONDS, store
from agent_bridge.chat.pages.extract import Doc

WORKER = [sys.executable, "-I", "-m", "agent_bridge.chat.pages.work"]
_LOCKS: dict[Path, asyncio.Lock] = {}


def _keep(pages: Path, folder: Path, kept: store.Kept) -> None:
    drop_old(pages, store.KEEP_DAYS, store.KEPT_NAME)
    store.keep(folder, kept)


def is_url(source: str) -> bool:
    return source.lower().startswith(("http://", "https://"))


async def answer(args: dict[str, Any], *, root: str, state_dir: Path, window: str) -> tuple[str, dict[str, Any]]:
    source, question = args.get("source"), args.get("question") or ""
    lines, outline = args.get("lines"), bool(args.get("outline"))
    if not isinstance(source, str) or not source.strip() or not isinstance(question, str) \
            or not (lines is None or isinstance(lines, str)):
        raise AgentError("abc page: the request was not well formed.", 2)
    source = source.strip()
    if is_url(source):
        source = source.split("#", 1)[0]
    elif "://" in source:
        raise AgentError(f"abc page: only http and https pages are read, not {source.split('://', 1)[0]}.", 2)
    pages = Path(state_dir) / "chat" / "pages"
    folder = pages / window
    async with _LOCKS.setdefault(store.place_file(folder, source), asyncio.Lock()):  # one ask of a page at a time
        try:
            kept = await asyncio.to_thread(store.find, folder, source) if is_url(source) else None
            if kept is None:
                kept, fresh = await _read(source, root, state_dir, folder)
                if fresh and (kept.via != "file" or kept.mark):
                    await asyncio.to_thread(_keep, pages, folder, kept)
            if lines is not None:
                text = await asyncio.to_thread(store.show_lines, kept, lines)
            elif outline or not question.strip():
                text = await asyncio.to_thread(store.show_outline, kept)
            else:
                text = await asyncio.to_thread(store.show_passages, folder, kept, question)
        except ValueError as exc:  # --lines given wrong
            raise AgentError(f"abc page: {exc}.", 2) from None
        except (OSError, sqlite3.Error) as exc:
            raise AgentError(f"abc page: the page could not be read or kept ({exc}).") from None
    return text, {"source": source, "url": kept.url, "via": kept.via, "lines": len(kept.doc.lines),
                  "chars": kept.doc.chars}


async def _read(source: str, root: str, state_dir: Path, folder: Path) -> tuple[store.Kept, bool]:
    """The page or file, and whether it was read now rather than found kept."""
    request = json.dumps({"source": source, "root": root, "state": str(state_dir),
                          "kept": str(folder)}).encode("utf-8")
    worker = await asyncio.create_subprocess_exec(*WORKER, stdin=asyncio.subprocess.PIPE,
                                                  stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(worker.communicate(request), READ_SECONDS)
    except TimeoutError:
        raise AgentError(f"abc page: reading {source} took more than {READ_SECONDS:g} seconds; it was "
                         "stopped.") from None
    finally:
        if worker.returncode is None:  # out of time, or the ask was cancelled
            worker.kill()
            await worker.wait()
    return await asyncio.to_thread(_kept, source, out, err, folder)


def _kept(source: str, out: bytes, err: bytes, folder: Path) -> tuple[store.Kept, bool]:
    """The worker's reply as a page, and whether it is still to be kept; read off the loop, as a big page's reply takes a while to parse."""
    try:
        reply = json.loads(out.decode("utf-8"))
    except ValueError:
        last = err.decode("utf-8", errors="replace").strip().splitlines()[-1:] or ["no output"]
        raise AgentError(f"abc page: reading {source} failed ({last[0]}).") from None
    if not reply.get("ok"):
        raise AgentError(f"abc page: {reply.get('error')}.")
    mark = reply.get("mark", "")
    if "doc" not in reply:
        kept = store.find(folder, source, mark)
        if kept is None:
            raise AgentError(f"abc page: the kept text of {source} is gone; ask again.")
        return kept, False
    given = reply["doc"]
    doc = Doc(given["title"], given["kind"], given["lines"], [tuple(h) for h in given["heads"]],  # type: ignore[misc]
              [tuple(p) for p in given["pages"]])  # type: ignore[misc]
    return store.Kept(source, reply["url"], reply["via"], reply["why"], time.time(), doc, mark), True

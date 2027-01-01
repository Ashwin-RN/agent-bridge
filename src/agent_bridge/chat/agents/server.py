"""The window's end of `abc agent`: a small server in the window's process, on loopback TCP only.

Why loopback TCP: it is the one transport with a public asyncio server and a standard-library client on Windows,
macOS and Linux alike (this Python has no AF_UNIX on Windows; a named pipe needs asyncio's private Proactor calls on
the server's side). A shell sandbox decides what reaches it. Claude Code on Windows has no shell sandbox, so its
lead reaches it as any program of the owner's does. A sandbox that cuts the network may cut the loopback too; one that
runs the shell as another user (as Codex's Windows sandbox can) may also be kept off a pipe made with default rights,
so a pipe is not plainly better there. Seen on Windows (2026-12-16): Claude Code's, Codex's and agy's leads reach it;
NVIDIA's, whose shell runs in Windows' container sandbox, does not, and goes by the drop folder. On Linux, where
Codex's sandbox is said to let Unix sockets through and not TCP, a Unix socket may serve better: the address is tagged (`tcp:`), so one can be added beside it later without
changing what the lead is given.

Rules kept here:
- bound to 127.0.0.1 on a port the system picks; never another interface;
- a random token per window (`secrets.token_urlsafe`), compared in constant time; a request without it gets nothing
  but a refusal, and nothing of the request is acted on;
- one request line of at most `wire.MAX_REQUEST` bytes, read within `wire.READ_SECONDS`; one reply;
- a job's own pass (`job_env`), good for `abc tool` and `abc key` alone and while the job is at work: what it asks is answered as that
  job's (`AgentManager.use_tool`), so it can neither start nor read jobs, nor use what the owner allowed the lead;
- the same requests as files in the drop folder (`wire.DROP_ENV`): `.abc-agent/<the window's process id>` in the
  window's folder, ignored by Git, only for a lead whose sandbox keeps it off the loopback (`routes.BY_FILES`); looked
  in every `DROP_POLL`, and gone at the close. A window that ended without its close leaves its folder: the next one
  that needs its own there removes each one whose process is no longer running;
- the address and the token go to the lead only through `env()`, a pass to its job only through `job_env()`; nothing here logs or writes either;
- what a client sends wrong is answered with a line (`AgentError`); a client that goes away is let go.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import os
import secrets
import shutil
from pathlib import Path
from typing import Any

from agent_bridge.chat.agents import replies, wire
from agent_bridge.chat.agents.job import AgentError, Job, StartRequest
from agent_bridge.chat.agents.manager import AgentManager
from agent_bridge.process_control import is_pid_alive

HOST = "127.0.0.1"
DROP_POLL = 0.1
DROP_KEPT = 10.0  # a reply its command has not taken by then: the command has ended
IGNORED = ".gitignore"
OPS = frozenset({"start", "list", "models", "read", "tell", "stop", "take", "undo", "page", "tool", "key", "ask"})
JOB_ONLY = "abc agent: a job cannot do that: its pass is for `abc tool` and `abc key` alone."
NO_TOKEN = "abc agent: refused: the request did not carry this window's token."


class AgentServer:
    def __init__(self, manager: AgentManager, root: Path) -> None:
        self.manager, self.root, self.drop = manager, root, root / str(os.getpid())
        self._token = secrets.token_urlsafe(32)
        self._passes: list[tuple[str, Job]] = []
        self._server: asyncio.base_events.Server | None = None
        self._port: int | None = None
        self._clients: set[asyncio.Task[Any]] = set()
        self._watched = False  # whether the drop folder is there

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._client, HOST, 0, limit=wire.MAX_REQUEST + 2)
        self._port = self._server.sockets[0].getsockname()[1]

    @property
    def address(self) -> str:
        return f"tcp:{HOST}:{self._port}"

    def env(self, by_files: bool = False) -> dict[str, str]:
        """What a lead's shell needs to reach this server; `by_files` for one kept off the loopback."""
        return dict(zip(wire.WINDOW_ENV, self._way(self._token, by_files), strict=True))

    def job_env(self, job: Job, by_files: bool = False) -> dict[str, str]:
        """The same for a job, with a pass of its own."""
        held = next((one for one, other in self._passes if other is job), None)
        if held is None:
            self._passes.append((held := secrets.token_urlsafe(32), job))
        return dict(zip(wire.PASS_ENV, self._way(held, by_files), strict=True))

    def _way(self, token: str, by_files: bool) -> tuple[str, str, str]:
        if by_files and not self._watched:
            try:
                self._open_drop()
            except OSError:  # a folder that cannot be written: the command says that it does not reach the window
                by_files = False
        return self.address, token, str(self.drop) if by_files else ""

    def _open_drop(self) -> None:
        self.root.mkdir(exist_ok=True)
        (self.root / IGNORED).write_text("*\n", encoding="utf-8")
        for left in self.root.iterdir():  # those of windows that ended without their close
            if left.name.isdigit() and left != self.drop and not is_pid_alive(int(left.name)):
                shutil.rmtree(left, ignore_errors=True)
        self.drop.mkdir(exist_ok=True)
        self._watched = True
        self._own(self._watch())

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
            for task in list(self._clients):
                task.cancel()
            try:
                await asyncio.wait_for(self._server.wait_closed(), 2.0)
            except TimeoutError:
                pass  # a client still writing: its task was cancelled above
            self._server = None
            if not self._watched:
                return
            shutil.rmtree(self.drop, ignore_errors=True)
            try:
                if [path.name for path in self.root.iterdir()] == [IGNORED]:  # no other window's
                    (self.root / IGNORED).unlink()
                    self.root.rmdir()
            except OSError:
                pass  # another window made its folder meanwhile, or the folder is gone

    def _own(self, work: Any) -> None:
        task = asyncio.get_running_loop().create_task(work)
        self._clients.add(task)
        task.add_done_callback(self._clients.discard)

    async def _watch(self) -> None:
        taken: set[str] = set()
        while True:
            for path in self.drop.glob("*.req"):
                if path.name not in taken:
                    taken.add(path.name)
                    self._own(self._dropped(path))
            await asyncio.sleep(DROP_POLL)

    async def _dropped(self, path: Path) -> None:
        """A request dropped as a file: answered as one over the loopback, in `<id>.res` beside it."""
        try:
            line = path.read_bytes()
            path.unlink()
        except OSError:
            return  # gone again: the command gave up on it
        reply = await self._answer(line) if len(line) <= wire.MAX_REQUEST + 2 else _error(
            f"abc agent: the request is over {wire.MAX_REQUEST:,} bytes.")
        temp = path.with_suffix(".out")
        try:
            temp.write_text(json.dumps(reply, ensure_ascii=False) + "\n", encoding="utf-8")
            os.replace(temp, path.with_suffix(".res"))
            await asyncio.sleep(DROP_KEPT)
            path.with_suffix(".res").unlink(missing_ok=True)
        except OSError:
            pass  # the folder is gone: the command says the window did not answer

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        assert task is not None
        self._clients.add(task)  # cancelled at the close
        try:
            reply = await self._reply(reader)
            writer.write(json.dumps(reply, ensure_ascii=False).encode("utf-8") + b"\n")
            await asyncio.wait_for(writer.drain(), wire.READ_SECONDS)
        except (OSError, TimeoutError):
            pass  # the client went away
        finally:
            self._clients.discard(task)
            writer.close()

    async def _reply(self, reader: asyncio.StreamReader) -> dict[str, Any]:
        try:
            line = await asyncio.wait_for(reader.readline(), wire.READ_SECONDS)
        except TimeoutError:
            return _error("abc agent: the request did not come in time.")
        except ValueError:  # the stream's limit overrun
            return _error(f"abc agent: the request is over {wire.MAX_REQUEST:,} bytes.")
        return await self._answer(line)

    async def _answer(self, line: bytes) -> dict[str, Any]:
        try:
            request = json.loads(line.decode("utf-8"))
        except ValueError:  # bad UTF-8 or bad JSON
            return _error("abc agent: the request could not be read.")
        if not isinstance(request, dict):
            return _error("abc agent: the request could not be read.")
        token = request.get("token")
        if not isinstance(token, str):
            return _error(NO_TOKEN)
        held = [other for one, other in ((self._token, None), *self._passes) if hmac.compare_digest(token.encode("utf-8"), one.encode("utf-8"))]
        if not held:
            return _error(NO_TOKEN)
        job = held[0]
        op, args, cwd = request.get("op"), request.get("args"), request.get("cwd")
        if op not in OPS or not isinstance(args, dict):
            return _error("abc agent: the window does not know that request.", 2)
        try:
            if job is not None and op not in ("tool", "key"):
                raise AgentError(JOB_ONLY)
            cwd = cwd if isinstance(cwd, str) else ""
            text, data = await (self.manager.use_tool(job, args) if op == "tool" else self.manager.use_key(job, args, cwd)
                                if op == "key" else self._do(op, args, cwd))
        except AgentError as exc:
            return _error(str(exc), exc.code)
        return {"ok": True, "text": text, "data": data}

    async def _do(self, op: str, args: dict[str, Any], cwd: str) -> tuple[str, dict[str, Any]]:
        manager = self.manager
        if op == "page":
            from agent_bridge.chat.pages.answer import answer

            return await answer(args, root=manager.cwd, state_dir=manager.state_dir, window=manager.window_id)
        if op == "ask":
            return await manager.tools.ask(args, cwd)
        if op == "start":
            files = args.get("files") or []
            if not isinstance(files, list) or not all(isinstance(one, str) for one in files):
                raise _malformed("files is a list of paths")
            request = StartRequest(kind=_text(args, "kind"), size=_text(args, "size"), name=_text(args, "name"),
                                   brief=_text(args, "brief"), files=tuple(files), mode=_text(args, "mode") or "read",
                                   model=_text(args, "model") or None, why=_text(args, "why"),
                                   whole=bool(args.get("whole")), cwd=cwd, worktree=bool(args.get("worktree")))
            return replies.started(await manager.start(request), manager.max_running)
        if op == "list":
            return replies.listing(manager.jobs.values())
        if op == "models":
            return await manager.models()
        job_id = _text(args, "id")
        if op in ("take", "undo"):
            line = await (manager.take(job_id) if op == "take" else manager.undo(job_id))
            return line, {"id": job_id, "result": line}
        if op == "read":
            offset = args.get("offset")
            if offset is not None and (not isinstance(offset, int) or isinstance(offset, bool)):
                raise _malformed("offset is a number")
            wait = args.get("wait") or 0
            if not isinstance(wait, (int, float)) or isinstance(wait, bool):
                raise _malformed("wait is a number")
            job = await manager.settle(job_id, max(0.0, min(float(wait), wire.MAX_WAIT)))
            return replies.read(job, full=bool(args.get("full")), offset=offset)
        if op == "tell":
            line, _ = await manager.tell(job_id, _text(args, "text"))
            return line, {"id": job_id, "result": line}
        job = manager.job(job_id)
        job.read_run = job.run  # the lead stops it: it is not told the end again
        line = await manager.stop(job_id)
        return line, {"id": job_id, "result": line}


def _text(args: dict[str, Any], key: str) -> str:
    value = args.get(key)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise _malformed(f"{key} is text")
    return value


def _malformed(why: str) -> AgentError:
    return AgentError(f"abc agent: the request was not well formed ({why}).", 2)


def _error(message: str, code: int = 1) -> dict[str, Any]:
    return {"ok": False, "error": message, "code": code}

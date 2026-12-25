"""A newline-delimited JSON-RPC peer over a child process's stdin and stdout.

One JSON object per line goes each way. The peer knows three kinds of message:

- a response: an `id` and a `result` or an `error`, and no `method`;
- a notification: a `method` and no `id`;
- a request from the other side (a server request): a `method` and an `id`.

Codex `app-server` writes these without a `"jsonrpc"` field and agy ACP writes them with
`"jsonrpc": "2.0"`; `jsonrpc_field` says which of the two this peer writes. Reading accepts both.

How it behaves:

- `request()` writes its line at once and gives back a future for the result. There is no timeout: a
  request stays pending until its reply comes, the peer closes or the process exits.
- `notify_now()` and `respond_now()` write their line at once and wait for nothing, so lines written so one
  after another go in that order even when the process does not read; `drain()` waits for the pipe to take
  them, as long as that takes, so its caller bounds it.
- One reader handles every line in the order it arrives. A reply's `on_reply` callback runs (and is
  awaited) before the next line is read and before whoever awaits the future can run. Notification
  and server request handlers are awaited the same way, so they see the wire order.
- A handler runs on the reader. It must never await the future of a request it makes, since the
  reply it waits for can only be read once it returns; pass `on_reply` to `request()` instead.
- A server request with no handler, or whose handler raises, is refused at once with error -32601,
  so the other side never waits. A server request a handler took is answered later with `respond()`.
- Lines that are not JSON objects of one of the three kinds go to `on_unreadable` and reading goes on.
- When the process exits by itself, what it already wrote is read first, then every pending request
  fails with `RpcClosed` and `on_exit(code, stderr_tail)` is called once. `close()` ends the whole
  process tree and fails pending requests too, but does not call `on_exit`.
"""

from __future__ import annotations

import asyncio
import collections
import inspect
import json
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

_READ_CHUNK = 1 << 16
_STDERR_LINES = 20
_DRAIN_WAIT_SECONDS = 10.0  # how long the readers get to finish what an exited process had written
METHOD_NOT_FOUND = -32601

# Terminal escape sequences, in their 7-bit (ESC ...) and 8-bit (C1) forms: a control sequence (CSI), cut short or
# not; an operating system command (OSC, such as a hyperlink or a title) up to BEL or the string terminator; a device
# control, SOS, PM or APC string up to the terminator (or, left unended, the line's end); and the short escapes
# (ESC ( B, ESC 7, ESC c, ...). Each text is read alone: give it whole lines, since a sequence cut between two
# pieces leaves its second half as text.
_ANSI_RE = re.compile(
    r"(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]?"
    r"|(?:\x1b\]|\x9d)[^\x07\x1b\x9c\n]*(?:\x07|\x1b\\|\x9c)?"
    r"|(?:\x1b[PX^_]|[\x90\x98\x9e\x9f])[^\x1b\x9c\n]*(?:\x1b\\|\x9c)?"
    r"|\x1b[ -/]*[0-~]"
)
# What is left of the controls once the sequences are gone: a lone ESC, the other C0 and C1 controls and DEL. A tab,
# a line break and a carriage return are kept for `strip_ansi` to read.
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x0c\x0e-\x1f\x7f-\x9f]")

RequestId = int | str
NotificationHandler = Callable[[str, Any], Awaitable[None]]
RequestHandler = Callable[[RequestId, str, Any], Awaitable[None]]
UnreadableHandler = Callable[[str, str], None]
ExitHandler = Callable[[int | None, str], Any]
WireLog = Callable[[Literal["in", "out"], dict[str, Any]], None]


class RpcError(Exception):
    """An error response from the other side."""

    def __init__(self, code: int, message: str, data: Any = None) -> None:
        super().__init__(f"{message} (code {code})")
        self.code = code
        self.message = message
        self.data = data


class RpcClosed(Exception):
    """The peer is not running: it was closed, its process exited, or it was never started."""


class RpcStartError(Exception):
    """The process could not be started. The message names the command and is fit to show a user."""


@dataclass(frozen=True)
class Reply:
    """One response, as read: a result, or an error."""

    result: Any = None
    error: RpcError | None = None


ReplyHandler = Callable[[Reply], Any]


@dataclass
class _Pending:
    method: str
    future: asyncio.Future[Any]
    on_reply: ReplyHandler | None


def strip_ansi(text: str) -> str:
    """`text` as plain text, safe to draw: every escape sequence and every other control is taken out, so no ESC,
    C1 control or carriage return is left, however the pieces fall (`x\\x1b\\x1b[0m[31my` is `x[31my`, never a live
    colour). A tab and a line break stay. A carriage return inside a line starts it again, so a progress line shows
    what it last said (`10%\\r50%` is `50%`; a piece left empty by a trailing `\\r` changes nothing, and the rest of a
    longer piece before it is not kept, as its erase-line code would have cleared it); `\\r\\n` is a line break."""
    plain = _CONTROL_RE.sub("", _ANSI_RE.sub("", text))
    if "\r" not in plain:
        return plain
    return "\n".join(_last_said(line) for line in plain.replace("\r\n", "\n").split("\n"))


def _last_said(line: str) -> str:
    return next((piece for piece in reversed(line.split("\r")) if piece), "")


def _retrieve(future: asyncio.Future[Any]) -> None:
    """Marks a future's exception as seen, so a future nobody awaits does not log one."""
    if not future.cancelled():
        future.exception()


async def _maybe_await(value: Any) -> None:
    if inspect.isawaitable(value):
        await value


class RpcPeer:
    """A JSON-RPC peer that talks to one child process over newline-delimited JSON."""

    def __init__(
        self,
        *,
        name: str,
        jsonrpc_field: bool = False,
        on_notification: NotificationHandler | None = None,
        on_request: RequestHandler | None = None,
        on_unreadable: UnreadableHandler | None = None,
        on_exit: ExitHandler | None = None,
        wire_log: WireLog | None = None,
        close_grace_seconds: float = 3.0,
        exit_drain_seconds: float = _DRAIN_WAIT_SECONDS,
    ) -> None:
        self.name = name
        self._jsonrpc_field = jsonrpc_field
        self._on_notification = on_notification
        self._on_request = on_request
        self._on_unreadable = on_unreadable
        self._on_exit = on_exit
        self._wire_log = wire_log
        self._close_grace = close_grace_seconds
        self._exit_drain = exit_drain_seconds
        self._proc: asyncio.subprocess.Process | None = None
        self._managed: Any = None
        self._started = False
        self._closed = False  # no more writes: closed, exited or failed to start
        self._closing = False
        self._next_id = 0
        self._pending: dict[int, _Pending] = {}
        self._write_lock = asyncio.Lock()
        self._stderr: collections.deque[str] = collections.deque(maxlen=_STDERR_LINES)
        self._reader: asyncio.Task[None] | None = None
        self._stderr_reader: asyncio.Task[None] | None = None
        self._tasks: list[asyncio.Task[None]] = []
        self._drains: set[asyncio.Task[None]] = set()

    # --- state --------------------------------------------------------------------------------

    @property
    def running(self) -> bool:
        return self._proc is not None and not self._closed and not self._closing

    @property
    def pid(self) -> int | None:
        return self._proc.pid if self._proc is not None else None

    @property
    def returncode(self) -> int | None:
        return self._proc.returncode if self._proc is not None else None

    @property
    def stderr_tail(self) -> str:
        return " | ".join(self._stderr)

    # --- starting and stopping ----------------------------------------------------------------

    async def start(self, argv: Sequence[str], *, cwd: str, env: Mapping[str, str]) -> None:
        if self._started:
            raise RpcStartError(f"{self.name} was already started.")
        self._started = True
        if not argv:
            self._closed = True
            raise RpcStartError(f"could not start {self.name}: no command was given")
        from agent_bridge.process_control import spawn_managed_process

        try:
            self._proc, self._managed = await spawn_managed_process(
                *argv,
                cwd=cwd,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=dict(env),
            )
        except Exception as exc:  # a missing binary, a missing folder, a refused process
            self._closed = True
            raise RpcStartError(f"could not start {argv[0]}: {type(exc).__name__}: {exc}") from exc
        self._reader = asyncio.create_task(self._read_stdout())
        self._stderr_reader = asyncio.create_task(self._read_stderr())
        self._tasks += [self._reader, self._stderr_reader, asyncio.create_task(self._supervise())]

    async def close(self) -> None:
        """Closes stdin, waits up to the grace period, then ends the process tree. Never calls `on_exit`."""
        if self._closing:
            return
        self._closing = True
        self._closed = True
        proc = self._proc
        if proc is None:
            return
        try:
            if proc.stdin is not None and not proc.stdin.is_closing():
                proc.stdin.close()
        except Exception:
            pass
        from agent_bridge.process_control import _wait_for_leader_exit, close_transport

        try:
            await asyncio.wait_for(_wait_for_leader_exit(proc), timeout=self._close_grace)
        except (TimeoutError, asyncio.TimeoutError):
            pass
        try:
            await self._managed.terminate()
        except Exception:
            self._managed.terminate_sync()
        current = asyncio.current_task()
        tasks = [t for t in [*self._tasks, *self._drains] if t is not current]
        for task in tasks:
            if not task.done():
                task.cancel()
        for task in tasks:
            try:
                await task
            except BaseException:
                pass
        close_transport(proc)
        self._fail_pending(f"{self.name} was closed.")

    # --- writing ------------------------------------------------------------------------------

    def request(self, method: str, params: Any = None, *, on_reply: ReplyHandler | None = None) -> asyncio.Future[Any]:
        """Writes a request now and returns a future for its result. Raises `RpcClosed` when not running.

        `on_reply`, when given, is called (and awaited if it returns an awaitable) with the `Reply` on
        the reader, before the next line is read and before the future's awaiter runs. A write that
        fails later fails the future with `RpcClosed`.
        """
        self._next_id += 1
        request_id = self._next_id
        msg: dict[str, Any] = {"id": request_id, "method": method}
        if params is not None:
            msg["params"] = params
        future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        future.add_done_callback(_retrieve)
        self._send(msg)
        self._pending[request_id] = _Pending(method, future, on_reply)
        task = asyncio.create_task(self._drain_for(request_id))
        self._drains.add(task)
        task.add_done_callback(self._drains.discard)
        return future

    async def notify(self, method: str, params: Any = None) -> None:
        msg: dict[str, Any] = {"method": method}
        if params is not None:
            msg["params"] = params
        await self._write(msg)

    async def respond(self, request_id: RequestId, result: Any) -> None:
        await self._write({"id": request_id, "result": result})

    def notify_now(self, method: str, params: Any = None) -> None:
        """Writes a notification at once, without waiting for the pipe: lines written so one after another, with
        no await between them, go in that order whatever the pipe does. Raises `RpcClosed` when not running.
        `drain()` waits until they are taken."""
        msg: dict[str, Any] = {"method": method}
        if params is not None:
            msg["params"] = params
        self._send(msg)

    def respond_now(self, request_id: RequestId, result: Any) -> None:
        """Writes a response at once, as `notify_now` writes a notification."""
        self._send({"id": request_id, "result": result})

    async def drain(self) -> None:
        """Waits until what was written is taken by the pipe. It waits as long as the process does not read, so a
        caller bounds it. Raises `RpcClosed` when the pipe is gone."""
        await self._drain()

    async def respond_error(self, request_id: RequestId, code: int, message: str, data: Any = None) -> None:
        error: dict[str, Any] = {"code": code, "message": message}
        if data is not None:
            error["data"] = data
        await self._write({"id": request_id, "error": error})

    def _send(self, msg: dict[str, Any]) -> None:
        """Writes one whole line in a single call, so lines never interleave and call order is wire order."""
        proc = self._proc
        if self._closed or self._closing or proc is None or proc.stdin is None or proc.stdin.is_closing():
            raise RpcClosed(f"{self.name} is not running.")
        if self._jsonrpc_field:
            msg = {"jsonrpc": "2.0", **msg}
        data = (json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8", "replace")  # half a pair of UTF-16 is no text
        try:
            proc.stdin.write(data)
        except (OSError, RuntimeError) as exc:
            raise RpcClosed(f"{self.name} is not reading its input: {exc}") from exc
        if self._wire_log is not None:
            self._wire_log("out", msg)

    async def _drain(self) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None:
            raise RpcClosed(f"{self.name} is not running.")
        async with self._write_lock:
            try:
                await proc.stdin.drain()
            except (OSError, RuntimeError) as exc:
                raise RpcClosed(f"{self.name} is not reading its input: {exc}") from exc

    async def _write(self, msg: dict[str, Any]) -> None:
        self._send(msg)
        await self._drain()

    async def _drain_for(self, request_id: int) -> None:
        try:
            await self._drain()
        except RpcClosed as exc:
            pending = self._pending.pop(request_id, None)
            if pending is not None and not pending.future.done():
                pending.future.set_exception(exc)

    # --- reading ------------------------------------------------------------------------------

    async def _read_stdout(self) -> None:
        assert self._proc is not None and self._proc.stdout is not None
        stream = self._proc.stdout
        buf = b""
        while True:
            chunk = await stream.read(_READ_CHUNK)
            if not chunk:
                break
            buf += chunk
            start = 0
            while True:
                cut = buf.find(b"\n", start)
                if cut < 0:
                    break
                await self._line(buf[start:cut])
                start = cut + 1
            buf = buf[start:]
        if buf.strip():
            await self._line(buf)

    async def _read_stderr(self) -> None:
        assert self._proc is not None and self._proc.stderr is not None
        stream = self._proc.stderr
        buf = b""
        while True:
            chunk = await stream.read(_READ_CHUNK)
            if not chunk:
                break
            buf += chunk
            *lines, buf = buf.split(b"\n")
            for line in lines:
                self._note_stderr(line)
        self._note_stderr(buf)

    def _note_stderr(self, raw: bytes) -> None:
        text = strip_ansi(raw.decode("utf-8", "replace")).strip()
        if text:
            self._stderr.append(text)

    async def _line(self, raw: bytes) -> None:
        text = raw.decode("utf-8", "replace").strip()
        if not text:
            return
        try:
            msg = json.loads(text)
        except ValueError as exc:
            self._unreadable(text, f"not JSON: {exc}")
            return
        if not isinstance(msg, dict):
            self._unreadable(text, f"a JSON {type(msg).__name__}, not an object")
            return
        if self._wire_log is not None:
            try:
                self._wire_log("in", msg)
            except Exception:
                pass
        method = msg.get("method")
        has_id = msg.get("id") is not None
        if isinstance(method, str):
            if has_id:
                await self._server_request(msg["id"], method, msg.get("params"))
            else:
                await self._notification(method, msg.get("params"))
        elif method is None and has_id and ("result" in msg or "error" in msg):
            await self._response(text, msg)
        else:
            self._unreadable(text, "neither a response, a notification nor a request")

    async def _notification(self, method: str, params: Any) -> None:
        if self._on_notification is None:
            return
        try:
            await self._on_notification(method, params)
        except Exception:
            pass

    async def _server_request(self, request_id: Any, method: str, params: Any) -> None:
        if self._on_request is not None:
            try:
                await self._on_request(request_id, method, params)
                return
            except Exception as exc:
                why = f"{self.name} could not handle {method}: {type(exc).__name__}: {exc}"
        else:
            why = f"{self.name} does not handle {method}"
        try:
            await self.respond_error(request_id, METHOD_NOT_FOUND, why)
        except Exception:
            pass

    async def _response(self, text: str, msg: dict[str, Any]) -> None:
        request_id = msg["id"]
        pending = self._pending.pop(request_id, None) if isinstance(request_id, int) else None
        if pending is None:
            self._unreadable(text, f"a response to no pending request (id {request_id!r})")
            return
        error = msg.get("error")
        if error is not None:
            if isinstance(error, dict):
                code = error.get("code")
                reply = Reply(error=RpcError(code if isinstance(code, int) else -32603,
                                             str(error.get("message", "")), error.get("data")))
            else:
                reply = Reply(error=RpcError(-32603, str(error)))
        else:
            reply = Reply(result=msg.get("result"))
        if pending.on_reply is not None:
            try:
                await _maybe_await(pending.on_reply(reply))
            except Exception:
                pass
        if not pending.future.done():
            if reply.error is not None:
                pending.future.set_exception(reply.error)
            else:
                pending.future.set_result(reply.result)

    def _unreadable(self, text: str, why: str) -> None:
        if self._on_unreadable is None:
            return
        try:
            self._on_unreadable(text, why)
        except Exception:
            pass

    # --- the end ------------------------------------------------------------------------------

    async def _supervise(self) -> None:
        from agent_bridge.process_control import _wait_for_leader_exit

        assert self._proc is not None
        code = await _wait_for_leader_exit(self._proc)
        if self._closing:
            return
        self._closed = True
        try:
            await self._managed.terminate()  # anything the process left running, so the pipes reach their end
        except Exception:
            self._managed.terminate_sync()
        # What the process wrote before it exited is still in the pipes. The readers finish it, and a
        # reader that has not finished by the limit is stopped, so no line is handled after `on_exit`.
        for task in (self._reader, self._stderr_reader):
            if task is None:
                continue
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=self._exit_drain)
            except (TimeoutError, asyncio.TimeoutError):
                task.cancel()
                try:
                    await task
                except BaseException:
                    pass
            except Exception:
                pass
        if self._closing:
            return
        self._fail_pending(f"{self.name} exited with code {code}.")
        if self._on_exit is not None:
            try:
                await _maybe_await(self._on_exit(code, self.stderr_tail))
            except Exception:
                pass

    def _fail_pending(self, why: str) -> None:
        pending, self._pending = self._pending, {}
        for item in pending.values():
            if not item.future.done():
                item.future.set_exception(RpcClosed(why))

"""abc's window: a program of its own (`window/`, in Rust) that takes the keys and draws. This side keeps the
conversation (`session.py`).

The two talk over the window's stdin and stdout, one JSON-RPC object a line, in the words of `contract.py` and no
others: a `Hello` first, then each `WindowEvent` as a notification named for its class; each of the `WindowCalls`
comes in as a request, answered with what it gives or with the line that says why it was refused. Each call runs on
its own, in the order they came, so that Esc reaches the agent while a message is still on its way."""

from __future__ import annotations

import asyncio
import dataclasses
import os
from pathlib import Path
from typing import Any

from agent_bridge.chat.contract import OrchestratorError, WindowCalls
from agent_bridge.chat.rpc import RequestId, RpcClosed, RpcPeer

CALLS = frozenset(name for name in vars(WindowCalls) if not name.startswith("_"))  # what the window may call
REFUSED = 1
CLOSE_SECONDS = 15.0  # how long the session gets to end its agents once the window is gone


def program() -> list[str]:
    """The window's program: the one built in this checkout when there is one, else the one in the package (a
    checkout never runs a copy older than its code)."""
    name = "abc-window.exe" if os.name == "nt" else "abc-window"
    built = Path(__file__).parents[3] / "window" / "target" / "release" / name
    return [str(built if built.exists() else Path(__file__).with_name(name))]


def wire(value: Any) -> Any:
    """A value of the contract as JSON, without the fields that say nothing."""
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        fields = ((f.name, getattr(value, f.name)) for f in dataclasses.fields(value))
        return {name: wire(v) for name, v in fields if v is not None and v != ()}
    if isinstance(value, (tuple, list, frozenset)):
        return [wire(v) for v in value]
    if isinstance(value, dict):
        return {key: wire(v) for key, v in value.items()}
    return value


class Window:
    def __init__(self, session: Any) -> None:
        self.session = session  # `session.Session`: the `WindowCalls` and the events

    def run(self) -> int:
        """The window, from its start to its end: its exit code."""
        return asyncio.run(self._run())

    async def _run(self) -> int:
        self._left: asyncio.Future[tuple[int | None, str]] = asyncio.get_running_loop().create_future()
        self._calls: set[asyncio.Task[Any]] = set()
        self._peer = RpcPeer(name="abc's window", on_request=self._call,
                             on_exit=lambda code, said: self._end((code, said)))
        hello = self.session.hello()
        await self._peer.start(program(), cwd=hello.cwd, env=os.environ)
        self._peer.notify_now("Hello", wire(hello))
        talk = self._own(self._talk())
        try:
            code, said = await self._left
        finally:
            talk.cancel()
            for call in self._calls:
                call.cancel()
            await self._peer.close()
            await asyncio.wait_for(self.session.close(), CLOSE_SECONDS)
        if code:
            raise SystemExit(f"abc's window stopped (code {code}). {said}")
        return 0

    async def _talk(self) -> None:
        self._own(self.session.start())
        try:
            async for event in self.session.events():
                self._peer.notify_now(type(event).__name__, wire(event))
                await self._peer.drain()
        except RpcClosed:
            pass  # the window is gone, and `_run` is ending

    def _own(self, work: Any) -> asyncio.Task[Any]:
        """A task of this side's: a fault in it ends the window and is raised."""
        task = asyncio.create_task(work)
        self._calls.add(task)
        task.add_done_callback(self._done)
        return task

    def _done(self, task: asyncio.Task[Any]) -> None:
        self._calls.discard(task)
        if not task.cancelled() and (fault := task.exception()) is not None and not isinstance(fault, RpcClosed):
            self._end(fault)  # a window gone is said by its exit

    def _end(self, outcome: tuple[int | None, str] | BaseException) -> None:
        if self._left.done():
            return
        if isinstance(outcome, BaseException):
            self._left.set_exception(outcome)
        else:
            self._left.set_result(outcome)

    async def _call(self, request_id: RequestId, method: str, params: Any) -> None:
        """Started here in the order the calls came, each runs on its own: the reader goes on to the next line."""
        self._own(self._answer(request_id, method, params))

    async def _answer(self, request_id: RequestId, method: str, params: Any) -> None:
        if method not in CALLS:
            await self._peer.respond_error(request_id, REFUSED, f"{method} is not a call of the window's.")
            return
        try:
            result = await getattr(self.session, method)(**(params or {}))
        except OrchestratorError as exc:
            await self._peer.respond_error(request_id, REFUSED, str(exc))
        else:
            await self._peer.respond(request_id, wire(result))

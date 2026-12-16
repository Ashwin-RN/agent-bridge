"""abc's window: a program of its own (`window/`, in Rust) that takes the keys and draws. This side runs the agent.

The two talk over the window's stdin and stdout, one JSON-RPC object a line, in the words of `contract.py` and no
others: each event goes out as a notification named for its class, after a `Hello` that says where abc is; each call of
the `Orchestrator` comes in as a request, answered with nothing or with the line that says why it was refused."""

from __future__ import annotations

import asyncio
import dataclasses
import os
from datetime import datetime
from pathlib import Path
from typing import Any

import agent_bridge
from agent_bridge.chat.contract import Orchestrator, OrchestratorError, SessionOptions
from agent_bridge.chat.rpc import RequestId, RpcClosed, RpcPeer

CALLS = frozenset({"send", "interrupt", "set_model", "set_effort", "set_mode"})  # what the window may call
REFUSED = 1
_CLOSE_SECONDS = 10.0  # how long the agent gets to end its session once the window is gone


def program() -> list[str]:
    """The window's program: the one in the installed package, else the one built in this checkout."""
    name = "abc-window.exe" if os.name == "nt" else "abc-window"
    packaged = Path(__file__).with_name(name)
    built = Path(__file__).parents[3] / "window" / "target" / "release" / name
    return [str(packaged if packaged.exists() else built)]


def wire(value: Any) -> Any:
    """A value of the contract as JSON, without the fields that say nothing."""
    if dataclasses.is_dataclass(value):
        fields = ((f.name, getattr(value, f.name)) for f in dataclasses.fields(value))
        return {name: wire(v) for name, v in fields if v is not None and v != ()}
    if isinstance(value, (tuple, list, frozenset)):
        return [wire(v) for v in value]
    return value


class Window:
    def __init__(self, orchestrator: Orchestrator, options: SessionOptions, settings: Any) -> None:
        self.orchestrator = orchestrator
        self.options = options
        self.settings = settings

    def run(self) -> int:
        """The window, from its start to its end: its exit code."""
        return asyncio.run(self._run())

    async def _run(self) -> int:
        left: asyncio.Future[tuple[int | None, str]] = asyncio.get_running_loop().create_future()
        self._peer = RpcPeer(name="abc's window", on_request=self._call,
                             on_exit=lambda code, said: left.set_result((code, said)))
        await self._peer.start(program(), cwd=self.options.cwd, env=os.environ)
        self._peer.notify_now("Hello", {
            "version": agent_bridge.__version__, "cwd": self.options.cwd, "home": str(Path.home()),
            "hour": datetime.now().hour, "settings": {"theme": self.settings.theme, "scene": self.settings.scene}})
        agent = asyncio.create_task(self._agent())
        agent.add_done_callback(lambda ended: self._agent_ended(ended, left))
        try:
            code, said = await left
        finally:
            agent.cancel()
            await self._peer.close()
            await asyncio.wait_for(self.orchestrator.close(), _CLOSE_SECONDS)
        if code:
            raise SystemExit(f"abc's window stopped (code {code}). {said}")
        return 0

    async def _agent(self) -> None:
        await self.orchestrator.start(self.options)
        try:
            async for event in self.orchestrator.events():
                self._peer.notify_now(type(event).__name__, wire(event))
                await self._peer.drain()
        except RpcClosed:
            pass  # the window is gone, and `_run` is ending

    @staticmethod
    def _agent_ended(agent: asyncio.Task[None], left: asyncio.Future[Any]) -> None:
        """An agent's end leaves the window open for the user to read; a fault on this side ends it, and is raised."""
        if not agent.cancelled() and (fault := agent.exception()) and not left.done():
            left.set_exception(fault)

    async def _call(self, request_id: RequestId, method: str, params: Any) -> None:
        if method not in CALLS:
            raise OrchestratorError(f"{method} is not a call of the window's.")
        try:
            await getattr(self.orchestrator, method)(**params)
        except OrchestratorError as exc:
            await self._peer.respond_error(request_id, REFUSED, str(exc))
        else:
            await self._peer.respond(request_id, None)

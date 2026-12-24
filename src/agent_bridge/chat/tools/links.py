"""A connection to one MCP server: a program started on this PC, or an online service over streamable HTTP. (The older
kind of online server, which speaks SSE only, is not supported.)

A program gets the environment the `mcp` package holds safe and the variables the owner set for it, nothing else of
abc's. It runs in the owner's home folder and is not looked for in the project's, as a project could bring along a
program of the same name, or a file that Python or npx takes from the folder they start in. What it writes on its error output is kept aside, and its end is shown when it fails.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import tempfile
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx2
from mcp.client.client import Client
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared._httpx_utils import create_mcp_http_client
from mcp.shared.exceptions import MCPError
from mcp_types import CONNECTION_CLOSED

from agent_bridge.chat import mcp_edit
from agent_bridge.chat.contract import McpChange
from agent_bridge.chat.tools import keys
from agent_bridge.chat.tools.servers import LinkError, Server

CONNECT_SECONDS = 60.0  # a server started with npx may be downloaded first
CALL_SECONDS = 600.0
LIST_SECONDS = 600.0  # how long the list of tools is taken as it was
CLOSE_SECONDS = 5.0


def program(command: str) -> str | None:
    """Where `command` is: a path as it is, a bare name from the PATH and never from the folder abc runs in."""
    if os.path.dirname(command):
        return shutil.which(command)
    folders = [folder for folder in os.environ.get("PATH", "").split(os.pathsep) if os.path.isabs(folder)]
    return next((there for folder in folders if (there := shutil.which(os.path.join(folder, command)))), None)


@asynccontextmanager
async def client(server: Server, values: dict[str, Any], auth: httpx2.Auth | None, errors: Any) -> AsyncIterator[Client]:
    """The package's client, connected. `values`: the server's keys (`keys.read`)."""
    if server.url:
        given = values.get("headers") or {}
        async with create_mcp_http_client(headers={name: given.get(name, "") for name in server.headers}, auth=auth) as http:
            async with Client(streamable_http_client(server.url, http_client=http), read_timeout_seconds=CALL_SECONDS) as one:
                yield one
        return
    command = program(server.command or "")
    if command is None:
        raise LinkError(f"{server.name}: the program {server.command} was not found on this PC.")
    given = values.get("env") or {}
    started = StdioServerParameters(command=command, args=list(server.args), cwd=str(Path.home()),
                                    env={name: given[name] for name in server.env if name in given})
    async with Client(stdio_client(started, errlog=errors), read_timeout_seconds=CALL_SECONDS) as one:
        yield one


def innermost(exc: BaseException) -> BaseException:
    while isinstance(exc, BaseExceptionGroup):
        exc = exc.exceptions[0]
    return exc


def words(exc: BaseException) -> str:
    if isinstance(exc, (TimeoutError, asyncio.CancelledError)):
        return "it did not answer in time"
    return (exc.error.message if isinstance(exc, MCPError) else str(exc)) or type(exc).__name__


def _without(text: str, values: dict[str, Any]) -> str:
    """The end of what a program wrote, with its keys masked; nothing when one still stands there, broken over lines."""
    given = tuple((values.get("env") or {}).items())
    said = " ".join(mcp_edit.mask_text(text, McpChange("add", "", env=given)).split())
    close = "".join(said.split())
    return "" if any(len(value) >= mcp_edit.LONG and "".join(value.split()) in close for _, value in given) else said[-600:]


class Link:
    """One server, connected for as long as the window needs it. The package wants its connection opened and closed in
    one task, so it has a task of its own (`_hold`)."""

    def __init__(self, server: Server, state_dir: Path) -> None:
        self.server, self.state_dir = server, state_dir
        self.auth = keys.Signed(state_dir, server.name) if server.url else None
        self._ready: asyncio.Future[Client] = asyncio.get_running_loop().create_future()
        self._stop = asyncio.Event()
        self._tools: tuple[float, list[Any]] | None = None
        self._listing = asyncio.Lock()
        self.task = asyncio.create_task(self._hold())

    async def _hold(self) -> None:
        with tempfile.TemporaryFile() as errors:
            try:
                async with asyncio.timeout(CONNECT_SECONDS) as limit:
                    values = await asyncio.to_thread(keys.read, self.state_dir, self.server.name)
                    async with client(self.server, values, self.auth, errors) as one:
                        limit.reschedule(None)
                        self._ready.set_result(one)
                        await self._stop.wait()
            except (Exception, asyncio.CancelledError) as exc:  # noqa: BLE001 - told to who waits for it
                if not self._ready.done():
                    self._ready.set_exception(self._why(exc, errors, values if "values" in locals() else {}))
                    self._ready.exception()  # nobody may be waiting any more
                if isinstance(exc, asyncio.CancelledError):
                    raise

    def _why(self, exc: BaseException, errors: Any, values: dict[str, Any]) -> LinkError:
        exc = innermost(exc)
        if isinstance(exc, LinkError):
            return exc
        if self.auth is not None and self.auth.problem is not None:
            return LinkError(str(self.auth.problem))
        errors.seek(0, os.SEEK_END)
        errors.seek(max(0, errors.tell() - 60_000))
        said = _without(errors.read().decode("utf-8", "replace"), values)
        return LinkError(f"{self.server.name} could not be reached: {words(exc)}" + (f". It said: {said}" if said else ""))

    @property
    def over(self) -> bool:
        return self.task.done()

    async def tools(self, anew: bool = False) -> list[Any]:
        """The server's tools, asked `anew` or after `LIST_SECONDS`."""
        one = await asyncio.shield(self._ready)
        async with self._listing:
            if anew or self._tools is None or time.monotonic() - self._tools[0] > LIST_SECONDS:
                found, cursor = [], None
                try:
                    async with asyncio.timeout(CONNECT_SECONDS):
                        while True:
                            page = await one.list_tools(cursor=cursor, cache_mode="bypass")
                            found += page.tools
                            cursor = page.next_cursor
                            if not cursor:
                                break
                except Exception as exc:  # noqa: BLE001
                    raise self._failed(exc) from exc
                self._tools = (time.monotonic(), found)
            return self._tools[1]

    async def about(self) -> str:
        """What the server says of itself."""
        return (await asyncio.shield(self._ready)).instructions or ""

    async def call(self, tool: str, arguments: dict[str, Any]) -> Any:
        one = await asyncio.shield(self._ready)
        try:
            return await one.call_tool(tool, arguments)
        except Exception as exc:  # noqa: BLE001
            raise self._failed(exc) from exc

    def _failed(self, exc: BaseException) -> LinkError:
        exc = innermost(exc)
        if self.auth is not None and self.auth.problem is not None:
            return LinkError(str(self.auth.problem))
        return LinkError(f"{self.server.name} did not do it: {words(exc)}",
                         lost=not isinstance(exc, MCPError) or exc.code == CONNECTION_CLOSED)

    async def close(self) -> None:
        self._stop.set()
        if not self._ready.done():
            self.task.cancel()
        done, _ = await asyncio.wait({self.task}, timeout=CLOSE_SECONDS)
        if not done:
            self.task.cancel()
            await asyncio.wait({self.task}, timeout=CLOSE_SECONDS)

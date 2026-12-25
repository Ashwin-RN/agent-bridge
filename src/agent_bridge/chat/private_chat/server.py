"""Ollama for the private chat: a server of abc's own on a port of its own, reached from this PC alone.

It is not the one of Ollama's app, whose settings are not abc's: this one has no cloud models and no web search, and logs no
request (https://docs.ollama.com/faq and `envconfig/config.go`, read 2026-12-25). Its models are the ones the owner has. It
starts when the chat is opened and ends once nothing was asked of it for `IDLE` seconds, or with abc, and gives its memory
back.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import socket
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import httpx2

IDLE = 300.0
START_SECONDS = 30.0
WINDOW = 8192  # tokens of a conversation the model holds; more takes more memory
PLACE = Path("Programs", "Ollama", "ollama.exe")  # under %LOCALAPPDATA%, as its installer has it
OWN = {"OLLAMA_NO_CLOUD": "1", "OLLAMA_DEBUG": "0", "OLLAMA_DEBUG_LOG_REQUESTS": "0", "OLLAMA_NUM_PARALLEL": "1",
       "OLLAMA_MAX_LOADED_MODELS": "1"}


class ModelError(Exception):
    """The message is fit to show."""


def command() -> list[str]:
    found = shutil.which("ollama") or str(Path(os.environ.get("LOCALAPPDATA", ""), PLACE))
    if not Path(found).is_file():
        raise ModelError("The private chat runs a model on this PC with Ollama, which is not installed: https://ollama.com/download")
    return [found, "serve"]


class Server:
    def __init__(self, model: str) -> None:
        self.model = model
        self.started = 0  # times: a server started anew has read nothing yet
        self._managed: Any = None
        self._client: httpx2.AsyncClient | None = None
        self._lock = asyncio.Lock()
        self._using = 0  # those who start it or ask it something
        self._idle: asyncio.TimerHandle | None = None
        self._ending: asyncio.Task[None] | None = None

    async def start(self) -> httpx2.AsyncClient:
        """The way to the server, started when it is not running. Raises `ModelError`."""
        with self._used():
            return await self._start()

    @contextlib.contextmanager
    def _used(self) -> Iterator[None]:
        """Its quiet time does not run meanwhile, and begins anew after."""
        self._using += 1
        try:
            yield
        finally:
            self._using -= 1
            self._rest()

    async def _start(self) -> httpx2.AsyncClient:
        from agent_bridge.process_control import ProcessContainmentError, spawn_managed_process

        async with self._lock:
            if self._client is not None and self._proc.returncode is None:
                return self._client
            await self._end()
            with socket.socket() as free:
                free.bind(("127.0.0.1", 0))
                address = f"127.0.0.1:{free.getsockname()[1]}"
            env = {name: value for name, value in os.environ.items() if not name.upper().startswith("OLLAMA_") or name.upper() == "OLLAMA_MODELS"}
            try:
                self._proc, self._managed = await spawn_managed_process(
                    *command(), stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
                    env={**env, **OWN, "OLLAMA_HOST": address})
            except (OSError, ProcessContainmentError) as exc:
                raise ModelError(f"Ollama could not be started: {exc}") from exc
            # no proxy of the environment's: what is asked here must not leave the PC
            self._client = httpx2.AsyncClient(base_url=f"http://{address}", trust_env=False, timeout=httpx2.Timeout(600.0, connect=5.0))
            try:
                await self._ready()
            except BaseException:
                await self._end()
                raise
            self.started += 1
            return self._client

    async def _ready(self) -> None:
        assert self._client is not None
        end = asyncio.get_running_loop().time() + START_SECONDS
        while True:
            try:
                models = (await self._client.get("/api/tags", timeout=min(5.0, START_SECONDS))).json()["models"]
                break
            except (httpx2.HTTPError, ValueError, KeyError):
                if self._proc.returncode is not None or asyncio.get_running_loop().time() > end:
                    raise ModelError("Ollama did not start. See whether it does in a terminal: ollama serve") from None
                await asyncio.sleep(0.1)
        here = {str(one.get("name")): one for one in models}
        found = here.get(self.model) or here.get(f"{self.model}:latest")
        if found is None:
            raise ModelError(f"The model {self.model} is not on this PC yet. In a terminal: ollama pull {self.model}")
        if found.get("remote_host") or found.get("remote_model"):
            raise ModelError(f"{self.model} is a cloud model of Ollama's. The private chat takes only one that runs on this PC.")

    async def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]], most: int) -> AsyncIterator[dict[str, Any]]:
        """The model's answer as it comes: Ollama's own pieces (`message`, `done`). Raises `ModelError`."""
        body = {"model": self.model, "messages": messages, "tools": tools, "stream": True, "think": False, "keep_alive": -1,
                "options": {"num_ctx": WINDOW, "temperature": 0.3, "num_predict": most}}
        try:
            with self._used():
                client = await self._start()
                async with client.stream("POST", "/api/chat", json=body) as reply:
                    if reply.status_code != 200:
                        said = (await reply.aread()).decode("utf-8", "replace")[:300]
                        raise ModelError(f"The model on this PC could not answer: {said}")
                    async for line in reply.aiter_lines():
                        if line.strip():
                            piece = json.loads(line)
                            if piece.get("error"):
                                raise ModelError(f"The model on this PC could not answer: {piece['error']}")
                            yield piece
        except (httpx2.HTTPError, ValueError) as exc:
            raise ModelError(f"The model on this PC stopped answering ({type(exc).__name__}).") from exc

    def _busy(self) -> None:
        if self._idle is not None:
            self._idle.cancel()
            self._idle = None

    def _rest(self) -> None:
        """Counts the quiet time from now on, unless a question is still going or nothing runs."""
        self._busy()

        def end() -> None:
            self._idle = None
            self._ending = asyncio.ensure_future(self._quiet())

        if not self._using and self._client is not None:
            self._idle = asyncio.get_running_loop().call_later(IDLE, end)

    async def _quiet(self) -> None:
        async with self._lock:
            if not self._using and self._idle is None:  # a question may have come or gone while this waited
                await self._end()

    async def close(self) -> None:
        self._busy()
        async with self._lock:
            await self._end()

    async def _end(self) -> None:
        client, managed, self._client, self._managed = self._client, self._managed, None, None
        if client is not None:
            await client.aclose()
        if managed is not None:
            await managed.terminate()  # with the program that holds the model

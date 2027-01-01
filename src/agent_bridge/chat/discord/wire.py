"""The wire to Discord: one connection out to its Gateway, by which it tells what the owner writes and presses, and
plain HTTPS requests for what abc says. No port is opened, and nothing beyond Python is needed: the WebSocket below is
the small part of RFC 6455 that the Gateway uses (text both ways, unpacked).

The bot's token goes into the `Authorization` header and into the Gateway's `Identify` and `Resume`, to Discord's own
hosts alone, over TLS; no error, line or log holds it."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import http.client
import json
import os
import random
import ssl
import struct
import threading
import time
import urllib.error
import urllib.request
from collections.abc import AsyncIterator, Callable, Mapping
from typing import Any
from urllib.parse import urlsplit

from agent_bridge.backends.key_request import NoRedirect

API = "https://discord.com/api/v10"
GATEWAY = "wss://gateway.discord.gg"
QUERY = "/?v=10&encoding=json"
OWN_HOST = ".discord.gg"  # a Gateway address Discord gives is used only when it is one of these
AGENT = "DiscordBot (https://discord.com, 1.0)"  # the form Discord asks for; it names neither abc nor its owner

INTENTS = 1 << 0 | 1 << 9 | 1 << 15  # servers and threads, their messages, and what those say
NO_MORE = {  # close codes after which Discord wants no new try
    4004: "Discord did not take the bot's token.",
    4010: "Discord refused the connection (shard).", 4011: "Discord refused the connection (sharding).",
    4012: "Discord no longer takes this version of its Gateway.", 4013: "Discord refused what abc asked to be told of.",
    4014: "The bot may not read messages: switch on \"Message Content Intent\" on its Bot page.",
}
NEW_SESSION = {4003, 4007, 4009}  # those after which the old session cannot be taken up again

OPEN_SECONDS = 20.0
HTTP_SECONDS = 20.0
TRIES = 5  # times a request is made that Discord slows down or fails to answer
BACK_OFF, BACK_OFF_MOST = 1.0, 60.0  # seconds before the connection is made again, doubled each time
ANEW = 1.0, 5.0  # seconds, one between them, before a session Discord ended is begun anew: it asks for that
PAUSE = 1.0  # seconds before a request is made again, when Discord does not say how long
MESSAGE_MOST = 16 * 2**20  # bytes of one Gateway message


class Refused(Exception):
    """Discord said no, and asking again would not help. Its text is fit to show; `status` is the HTTP one and
    `code` Discord's own, if any."""

    def __init__(self, said: str, status: int = 0, code: int = 0) -> None:
        super().__init__(said)
        self.status, self.code = status, code


class Closed(Exception):
    def __init__(self, code: int = 1006) -> None:
        super().__init__(f"closed ({code})")
        self.code = code


class Socket:
    """One WebSocket, from this side."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._reader, self._writer = reader, writer

    @classmethod
    async def open(cls, url: str) -> Socket:
        parts = urlsplit(url)
        safe = parts.scheme == "wss"
        reader, writer = await asyncio.open_connection(
            parts.hostname, parts.port or (443 if safe else 80), ssl=ssl.create_default_context() if safe else None)
        key = base64.b64encode(os.urandom(16)).decode()
        writer.write((f"GET {parts.path or '/'}?{parts.query} HTTP/1.1\r\nHost: {parts.netloc}\r\nUpgrade: websocket\r\n"
                      f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        try:
            status, *lines = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1").split("\r\n")
            heads = {name.strip().lower(): value.strip() for name, _, value in (line.partition(":") for line in lines)}
            proof = base64.b64encode(hashlib.sha1(f"{key}258EAFA5-E914-47DA-95CA-C5AB0DC85B11".encode()).digest())
            if status.split(" ")[1:2] != ["101"] or heads.get("sec-websocket-accept") != proof.decode():
                raise Closed
        except BaseException:
            writer.close()
            raise
        return cls(reader, writer)

    async def send(self, text: str) -> None:
        await self._frame(0x1, text.encode())

    async def _frame(self, kind: int, body: bytes) -> None:
        size = len(body)
        head = bytes([0x80 | kind]) + (bytes([0x80 | size]) if size < 126 else
                                       bytes([0x80 | 126]) + struct.pack(">H", size) if size < 2**16 else
                                       bytes([0x80 | 127]) + struct.pack(">Q", size))
        mask = os.urandom(4)  # what a client sends is masked
        self._writer.write(head + mask + bytes(b ^ mask[n % 4] for n, b in enumerate(body)))
        await self._writer.drain()

    async def receive(self) -> str:
        """The next text. Raises `Closed` when there is none to come."""
        whole = b""
        while True:
            try:
                first, second = await self._reader.readexactly(2)
                size = second & 0x7F
                if size > 125:
                    size = int.from_bytes(await self._reader.readexactly(2 if size == 126 else 8), "big")
                if size + len(whole) > MESSAGE_MOST:
                    raise Closed(1009)
                body = await self._reader.readexactly(size)
            except (asyncio.IncompleteReadError, OSError) as exc:
                raise Closed from exc
            kind = first & 0x0F
            if kind == 0x8:
                raise Closed(int.from_bytes(body[:2], "big") if len(body) > 1 else 1005)
            if kind == 0x9:
                await self._frame(0xA, body)
            elif kind in (0x0, 0x1):  # text, or more of it
                whole += body
                if first & 0x80:
                    return whole.decode()

    async def close(self, code: int = 1000) -> None:
        try:
            async with asyncio.timeout(2):
                await self._frame(0x8, struct.pack(">H", code))
                self._writer.close()
                await self._writer.wait_closed()
        except (OSError, TimeoutError):
            self._writer.transport.abort()


class Discord:
    def __init__(self, token: str, *, api: str | None = None, gateway: str | None = None) -> None:
        self._token, self._api, self._gateway = token, api or API, gateway or GATEWAY

    # --- what Discord tells ---

    async def events(self) -> AsyncIterator[tuple[str, dict[str, Any]]]:
        """What happens, by Discord's names, for as long as it is read: a connection that is lost is made again, and
        what came meanwhile is told then where Discord still has it (`RESUMED` follows; else a new `READY` does).
        Raises `Refused` when Discord wants no new try."""
        session: str | None = None
        seen: int | None = None
        url, wait = self._gateway, BACK_OFF
        while True:
            code = 1006
            try:
                async with asyncio.timeout(OPEN_SECONDS):
                    socket = await Socket.open(url + QUERY)
            except (OSError, Closed, TimeoutError, asyncio.IncompleteReadError):
                url = self._gateway
            else:
                beat: asyncio.Task[None] | None = None
                heard = [True]  # whether the last heartbeat was answered
                bye = 4000  # any but 1000 and 1001, which end the session at Discord
                try:
                    while True:
                        async with asyncio.timeout(OPEN_SECONDS if beat is None else None):  # it greets at once, or is gone
                            told = json.loads(await socket.receive())
                        seen = told.get("s") or seen
                        op, data = told["op"], told.get("d")
                        if op == 10:
                            beat = asyncio.create_task(
                                self._beat(socket, data["heartbeat_interval"] / 1000, lambda: seen, heard))  # noqa: B023 - the newest
                            await socket.send(json.dumps(self._hello(session, seen)))
                        elif op == 11:
                            heard[0] = True
                        elif op == 1:
                            await socket.send(json.dumps({"op": 1, "d": seen}))
                        elif op == 7:
                            break
                        elif op == 9:
                            if not data:
                                session, seen = None, None
                                await asyncio.sleep(random.uniform(*ANEW))
                            break
                        elif op == 0:
                            if told["t"] == "READY":
                                session, given = data["session_id"], str(data.get("resume_gateway_url") or "").rstrip("/")
                                at = urlsplit(given)
                                url = given if at.scheme == "wss" and (at.hostname or "").endswith(OWN_HOST) else self._gateway
                            wait = BACK_OFF
                            yield told["t"], data
                except Closed as exc:
                    code = exc.code
                except (OSError, TimeoutError):
                    pass
                except (asyncio.CancelledError, GeneratorExit):
                    bye = 1000  # nobody listens any more: the bot is shown as away at once
                    raise
                finally:
                    if beat is not None:
                        beat.cancel()
                    await socket.close(bye)
            if code in NO_MORE:
                raise Refused(NO_MORE[code])
            if code in NEW_SESSION:
                session, seen = None, None
            if session is None:
                url = self._gateway  # the other address is for going on with a session
            await asyncio.sleep(wait * random.uniform(0.5, 1.0))
            wait = min(BACK_OFF_MOST, wait * 2)

    def _hello(self, session: str | None, seen: int | None) -> dict[str, Any]:
        if session is not None:
            return {"op": 6, "d": {"token": self._token, "session_id": session, "seq": seen}}
        return {"op": 2, "d": {"token": self._token, "intents": INTENTS,
                               "properties": {"os": "windows" if os.name == "nt" else "linux", "browser": "abc",
                                              "device": "abc"}}}

    @staticmethod
    async def _beat(socket: Socket, every: float, seen: Any, heard: list[bool]) -> None:
        await asyncio.sleep(every * random.random())
        while heard[0]:
            heard[0] = False
            try:
                await socket.send(json.dumps({"op": 1, "d": seen()}))
            except OSError:
                return  # the reader hears of it
            await asyncio.sleep(every)
        await socket.close(4000)  # a line gone dead, as after the PC slept: the reader is let go, and tries again

    # --- what abc says ---

    async def request(self, method: str, path: str, body: Mapping[str, Any] | None = None,
                      file: tuple[str, str] | None = None, *, tries: int = TRIES) -> Any:
        """One request, with `file` (its name, its text) beside the body. Waits as long as Discord asks when it is
        too much at once. Raises `Refused` with what Discord said, or `OSError` when it cannot be reached."""
        for left in range(tries - 1, -1, -1):
            try:
                code, reason, said = await _apart(self._request, method, path, body, file)
            except OSError:
                if not left:
                    raise
                await asyncio.sleep(PAUSE)
                continue
            if 200 <= code < 300:  # it is sent nowhere else, with the key, when it says to
                return said
            if not left or (code != 429 and code < 500):
                raise Refused(f"Discord said no ({code}): {said.get('message') or reason}", code, int(said.get("code") or 0))
            await asyncio.sleep(min(60.0, float(said.get("retry_after") or PAUSE)))

    def _request(self, method: str, path: str, body: Mapping[str, Any] | None, file: tuple[str, str] | None) -> tuple[int, str, Any]:
        data = json.dumps(body).encode() if body is not None else None
        kind = "application/json"
        if file is not None:
            name, text = file
            mark = f"abc-{os.urandom(12).hex()}-{time.monotonic_ns()}"
            kind = f"multipart/form-data; boundary={mark}"
            data = b"".join([
                f'--{mark}\r\nContent-Disposition: form-data; name="payload_json"\r\nContent-Type: application/json\r\n\r\n'.encode(),
                data or b"{}",
                f'\r\n--{mark}\r\nContent-Disposition: form-data; name="files[0]"; filename="{name}"\r\n'
                "Content-Type: text/plain; charset=utf-8\r\n\r\n".encode(),
                text.encode(), f"\r\n--{mark}--\r\n".encode()])
        request = urllib.request.Request(self._api + path, data=data, method=method, headers={
            "Authorization": f"Bot {self._token}", "User-Agent": AGENT, **({"Content-Type": kind} if data else {})})
        try:
            try:
                with urllib.request.build_opener(NoRedirect).open(request, timeout=HTTP_SECONDS) as answer:
                    return answer.status, "", _json(answer.read())
            except urllib.error.HTTPError as exc:
                return exc.code, str(exc.reason), _json(exc.read())
        except http.client.HTTPException as exc:
            raise OSError("Discord's answer broke off") from exc


async def _apart(work: Callable[..., Any], *given: Any) -> Any:
    """`work` in a thread of its own, which abc's end does not wait for (it does for the loop's own threads)."""
    loop = asyncio.get_running_loop()
    done: asyncio.Future[Any] = loop.create_future()

    def settle(result: Any, fault: BaseException | None) -> None:
        if not done.done():
            done.set_exception(fault) if fault is not None else done.set_result(result)

    def run() -> None:
        try:
            told = work(*given), None
        except Exception as exc:  # noqa: BLE001 - raised where it is waited for
            told = None, exc
        with contextlib.suppress(RuntimeError):  # the loop is closed: nobody waits
            loop.call_soon_threadsafe(settle, *told)

    threading.Thread(target=run, daemon=True).start()
    return await done


def _json(text: bytes) -> Any:
    try:
        return (json.loads(text) if text else None) or {}
    except ValueError:
        return {}

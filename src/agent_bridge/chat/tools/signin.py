"""Signing in to an online MCP server: the owner's browser opens, they say yes there, and the key goes to `keys.py`.

The `mcp` package does the exchange. It does not save when the key ends or where it is renewed, so both are taken from
it here and kept beside the key. Each sign-in registers abc with the service anew, as the browser comes back to a port
that is free at the time.
"""

from __future__ import annotations

import asyncio
import time
import webbrowser
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urljoin, urlsplit

from mcp.client.auth import OAuthClientProvider, OAuthRegistrationError
from mcp.client.auth.oauth2 import AuthorizationCodeResult
from mcp.shared.auth import OAuthClientInformationFull, OAuthClientMetadata, OAuthToken

from agent_bridge.chat.tools import keys, links, servers
from agent_bridge.chat.tools.servers import Server

SIGN_IN_SECONDS = 300.0
BACK = "/callback"
DONE, NOT_DONE = "abc is signed in. You can close this tab.", "Nothing was signed in. You can close this tab."
NO_NEW_PROGRAMS = ("{name} does not let a program such as abc sign in by itself. If the service gives you a key, add the "
                   "server with it: abc mcp add --header Authorization {name} {url}")


class _Memory:
    """What the package keeps during one sign-in."""

    tokens: OAuthToken | None = None
    program: OAuthClientInformationFull | None = None

    async def get_tokens(self) -> OAuthToken | None:
        return self.tokens

    async def set_tokens(self, tokens: OAuthToken) -> None:
        self.tokens = tokens

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        return self.program

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        self.program = client_info


async def login(state_dir: Path, server: Server, *, say: Callable[[str], Any] = print,
                show: Callable[[str], Any] = webbrowser.open) -> list[Any]:
    """Sign in to `server` and keep the key; its tools. Raises `KeysError` or `LinkError`."""
    came: asyncio.Future[dict[str, str]] = asyncio.get_running_loop().create_future()

    async def page(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            words = (await asyncio.wait_for(reader.readline(), 10)).decode("latin-1").split(" ")
            parts = urlsplit(words[1] if len(words) > 1 else "")
            given = dict(parse_qsl(parts.query)) if parts.path == BACK else {}
            text = (DONE if "code" in given else NOT_DONE).encode()
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nConnection: close\r\nContent-Length: "
                         + str(len(text)).encode() + b"\r\n\r\n" + text)
            await writer.drain()
            if not came.done() and ("code" in given or "error" in given):
                came.set_result(given)
        except (OSError, TimeoutError):
            pass
        finally:
            writer.close()

    async def ask(url: str) -> None:
        if not servers.safe(url):
            raise keys.KeysError(f"{server.name} wants the sign-in on an address that is not safe, so abc did not open it.")
        say(f"Your browser opens: say yes to Agent Base Console there. If it does not open, go to\n{url}")
        show(url)

    async def back() -> AuthorizationCodeResult:
        try:
            given = await asyncio.wait_for(came, SIGN_IN_SECONDS)
        except TimeoutError:
            raise keys.KeysError("Nobody said yes in the browser in time.") from None
        if "code" not in given:
            raise keys.KeysError(f"The sign-in was refused: {given.get('error')}")
        return AuthorizationCodeResult(code=given["code"], state=given.get("state"), iss=given.get("iss"))

    listening = await asyncio.start_server(page, "127.0.0.1", 0)
    try:
        port = listening.sockets[0].getsockname()[1]
        about = OAuthClientMetadata(client_name="Agent Base Console", redirect_uris=[f"http://127.0.0.1:{port}{BACK}"],
                                    grant_types=["authorization_code", "refresh_token"], response_types=["code"],
                                    token_endpoint_auth_method="none")
        memory = _Memory()
        auth = OAuthClientProvider(server.url or "", about, memory, ask, back)
        kept = await asyncio.to_thread(keys.read, state_dir, server.name)
        problem: BaseException | None = None
        tools: list[Any] = []
        try:
            async with asyncio.timeout(SIGN_IN_SECONDS + links.CONNECT_SECONDS), links.client(server, kept, auth, None) as one:
                tools = (await one.list_tools()).tools
        except Exception as exc:  # noqa: BLE001 - told below, unless the key came
            problem = links.innermost(exc)
        if memory.tokens is None or memory.program is None:
            if isinstance(problem, OAuthRegistrationError):
                raise keys.KeysError(NO_NEW_PROGRAMS.format(name=server.name, url=server.url)) from problem
            if problem is not None:
                raise problem if isinstance(problem, keys.KeysError) else keys.KeysError(
                    f"The sign-in to {server.name} did not work: {links.words(problem, server, kept)}") from problem
            say(f"{server.name} asked for no sign-in.")
            return tools
        found, program = auth.context, memory.program
        where = found.oauth_metadata.token_endpoint if found.oauth_metadata else None
        await asyncio.to_thread(keys.write, state_dir, server.name, {**kept, "sign_in": {
            "access_token": memory.tokens.access_token, "refresh_token": memory.tokens.refresh_token,
            "ends": time.time() + memory.tokens.expires_in if memory.tokens.expires_in else None,
            "token_endpoint": str(where or urljoin(found.get_authorization_base_url(server.url or ""), "/token")),
            "client_id": program.client_id, "client_secret": program.client_secret,
            "auth_method": program.token_endpoint_auth_method,
            "resource": found.get_resource_url() if found.should_include_resource_param(found.protocol_version) else None}})
        if problem is not None:
            raise keys.KeysError(f"Signed in, but {server.name} did not answer after it: {links.words(problem, server, kept)}") from problem
        return tools
    finally:
        listening.close()

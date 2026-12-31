"""The keys of the owner's MCP servers, in Windows' encrypted store: the values of a server's environment variables and
headers, and what a sign-in gave. A server's keys are one file, `<state dir>/chat/keys/<name>.json`, that only the
owner's Windows account can decrypt. Elsewhere abc keeps no keys yet (`NoStore`).

A sign-in gives a key that ends (one service's after 5 minutes) and a second one to renew it with, which a service may let
be used only once. So it is renewed under a file lock, and a window that waited for the lock takes what the other one
got (`token`). When the renewal is refused, the owner has to sign in again (`SignIn`).
"""

from __future__ import annotations

import asyncio
import base64
import json
import sys
import time
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx2

from agent_bridge.chat.settings import _write_atomic
from agent_bridge.state_files import locked
from agent_bridge.chat.tools.servers import safe

FOLDER = "keys"
_ENTROPY = b"agent-bridge mcp"  # not a secret: it keeps these apart from other programs' encrypted data
EARLY = 30.0  # seconds before its end that a key is renewed
RENEW_LIMITS = httpx2.Timeout(5.0, connect=2.5, write=1.0, pool=1.0)  # together under `settings.LOCK_STALE`, after which a lock counts as left behind
RENEW_WAIT = 15.0  # for another window's renewal


class KeysError(Exception):
    """The message is fit to show."""


class NoStore(KeysError):
    def __init__(self) -> None:
        super().__init__("abc keeps keys in Windows' encrypted store, and has no place for them on this system yet. A "
                         "server that needs a key or a sign-in cannot be used here.")


class SignIn(KeysError):
    def __init__(self, name: str) -> None:
        super().__init__(f"{name} wants a sign-in. Only the owner can do that, in a terminal: abc mcp login {name}")


def path(state_dir: Path, name: str) -> Path:
    return state_dir / "chat" / FOLDER / f"{name.lower()}.json"


def read(state_dir: Path, name: str) -> dict[str, Any]:
    """`env` and `headers` (values by name) and `sign_in`; empty when there are none, or none that can be decrypted."""
    if sys.platform != "win32":
        return {}
    import pywintypes
    import win32crypt

    try:
        sealed = base64.b64decode(json.loads(path(state_dir, name).read_text(encoding="utf-8"))["encrypted"])
        raw = json.loads(win32crypt.CryptUnprotectData(sealed, _ENTROPY, None, None, 0)[1])
    except (OSError, ValueError, KeyError, TypeError, pywintypes.error):
        return {}
    return raw if isinstance(raw, dict) else {}


def write(state_dir: Path, name: str, keys: dict[str, Any]) -> None:
    if not any(keys.values()):
        return forget(state_dir, name)
    if sys.platform != "win32":
        raise NoStore
    import win32crypt

    sealed = win32crypt.CryptProtectData(json.dumps(keys).encode(), "abc: an MCP server's keys", _ENTROPY, None, None, 0)
    try:
        _write_atomic(path(state_dir, name), {"encrypted": base64.b64encode(sealed).decode()})
    except OSError as exc:
        raise KeysError(f"The keys of {name} could not be kept: {exc}") from exc


def forget(state_dir: Path, name: str) -> None:
    path(state_dir, name).unlink(missing_ok=True)


# --- a sign-in's key ------------------------------------------------------------------------------------------------

def token(state_dir: Path, name: str, refused: str | None = None) -> str | None:
    """The key to send now, renewed when it has ended or when it is the one the server just `refused`. None: nobody
    signed in. Raises `SignIn` when only a new sign-in helps. It waits, so it is run in a thread."""
    def now() -> tuple[dict[str, Any], dict[str, Any], str | None]:
        keys = read(state_dir, name)
        kept = keys.get("sign_in") or {}
        key, ends = kept.get("access_token"), kept.get("ends")
        return keys, kept, key if key != refused and (ends is None or time.time() < ends - EARLY) else None

    _, kept, key = now()
    if key or not kept:
        return key
    with locked(path(state_dir, name), wait=RENEW_WAIT):
        keys, kept, key = now()
        if key:
            return key  # another window renewed it meanwhile
        if not kept.get("refresh_token"):
            raise SignIn(name)
        given = _renew(name, kept)
        ends = given.get("expires_in")
        keys["sign_in"] = {**kept, "access_token": given["access_token"],
                           "refresh_token": given.get("refresh_token") or kept["refresh_token"],
                           "ends": time.time() + float(ends) if ends else None}
        write(state_dir, name, keys)
        return given["access_token"]


def _renew(name: str, kept: dict[str, Any]) -> dict[str, Any]:
    if not safe(kept["token_endpoint"]):
        raise SignIn(name)
    form = {"grant_type": "refresh_token", "refresh_token": kept["refresh_token"], "client_id": kept["client_id"]}
    if kept.get("resource"):
        form["resource"] = kept["resource"]
    headers, secret = {}, kept.get("client_secret")
    if secret and kept.get("auth_method") == "client_secret_basic":
        pair = f"{quote(kept['client_id'], safe='')}:{quote(secret, safe='')}"
        headers["Authorization"] = "Basic " + base64.b64encode(pair.encode()).decode()
    elif secret:
        form["client_secret"] = secret
    try:
        reply = httpx2.post(kept["token_endpoint"], data=form, headers=headers, timeout=RENEW_LIMITS)
        if reply.status_code in (400, 401, 403):
            raise SignIn(name)
        given = reply.json() if reply.status_code == 200 else {}
    except (httpx2.HTTPError, ValueError) as exc:
        raise KeysError(f"The sign-in to {name} could not be renewed just now ({type(exc).__name__}).") from exc
    if not isinstance(given, dict) or not isinstance(given.get("access_token"), str):
        raise KeysError(f"The sign-in to {name} could not be renewed just now (HTTP {reply.status_code}).")
    return given


class Signed(httpx2.Auth):
    """Puts the sign-in's key on each request, and renews it once when the server refuses it. `problem`: why the last
    request could not be signed, as the MCP client does not pass that on."""

    def __init__(self, state_dir: Path, name: str) -> None:
        self.state_dir, self.name = state_dir, name
        self.problem: KeysError | None = None

    async def async_auth_flow(self, request: httpx2.Request) -> AsyncGenerator[httpx2.Request, httpx2.Response]:
        self.problem = None
        try:
            key = await asyncio.to_thread(token, self.state_dir, self.name)
            if key:
                request.headers["Authorization"] = f"Bearer {key}"
            response = yield request
            if response.status_code == 401 and key:
                key = await asyncio.to_thread(token, self.state_dir, self.name, key)
                request.headers["Authorization"] = f"Bearer {key}"
                response = yield request
            if response.status_code == 401:
                self.problem = SignIn(self.name)
        except KeysError as exc:
            self.problem = exc
            raise httpx2.RequestError(str(exc), request=request) from exc

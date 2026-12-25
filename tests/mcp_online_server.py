"""An online MCP server with a sign-in, on this PC, for the tests of `chat/tools`: `with online(...) as there`. Its keys can be
ended by the test (`there.end()`), and each second key works once, as strict services do it. `there.log` holds what was asked of
it."""

from __future__ import annotations

import base64
import contextlib
import hashlib
import secrets
import threading
import time
from urllib.parse import parse_qs, urlencode

import uvicorn
from mcp.server.mcpserver import MCPServer
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse, Response


class Online:
    def __init__(self, sign_in: bool = True, registers: bool = True, refuses: str = "", gives_keys_at: str = "") -> None:
        self.sign_in, self.registers, self.refuses = sign_in, registers, refuses  # `refuses`: its answer to everything
        self.gives_keys_at = gives_keys_at  # an address other than its own
        self.log: list[str] = []
        self.good: set[str] = set()
        self.second: set[str] = set()
        self.codes: dict[str, str] = {}
        self.headers: list[dict[str, str]] = []
        self.slow = 0.0  # seconds a renewal takes
        server = MCPServer("online")

        @server.tool(description="Say who you are.")
        def whoami() -> str:
            return "the owner"

        self.mcp = server.streamable_http_app()
        self.server = uvicorn.Server(uvicorn.Config(self.app, host="127.0.0.1", port=0, log_level="error",
                                                    interface="asgi3"))
        self.url = ""

    def end(self) -> None:
        self.good.clear()

    def _keys(self) -> Response:
        key, second = secrets.token_hex(8), secrets.token_hex(8)
        self.good.add(key)
        self.second.add(second)
        return JSONResponse({"access_token": key, "token_type": "Bearer", "expires_in": 3600, "refresh_token": second})

    async def app(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            return await self.mcp(scope, receive, send)
        request, base = Request(scope, receive), self.url.removesuffix("/mcp")
        path = request.url.path
        if path == "/mcp":
            key = request.headers.get("authorization", "").removeprefix("Bearer ")
            self.headers.append(dict(request.headers))
            if self.refuses:
                asked = (await request.json()).get("id") if request.method == "POST" else None
                error = {"jsonrpc": "2.0", "id": asked, "error": {"code": -32603, "message": self.refuses}}
                return await JSONResponse(error)(scope, receive, send)
            if not self.sign_in or key in self.good:
                return await self.mcp(scope, receive, send)
            self.log.append("refused")
            found = Response(status_code=401, headers={
                "WWW-Authenticate": f'Bearer resource_metadata="{base}/.well-known/oauth-protected-resource/mcp"'})
        elif path == "/.well-known/oauth-protected-resource/mcp":
            found = JSONResponse({"resource": self.url, "authorization_servers": [base]})
        elif path == "/.well-known/oauth-authorization-server":
            found = JSONResponse({"issuer": base, "authorization_endpoint": f"{base}/yes", "token_endpoint": self.gives_keys_at or f"{base}/keys/token",
                                  **({"registration_endpoint": f"{base}/register"} if self.registers else {}),
                                  "response_types_supported": ["code"], "code_challenge_methods_supported": ["S256"],
                                  "token_endpoint_auth_methods_supported": ["none"]})
        elif path == "/register" and self.registers:
            found = JSONResponse({**await request.json(), "client_id": "abc"}, status_code=201)
        elif path == "/yes":
            asked, code = request.query_params, secrets.token_hex(8)
            self.codes[code] = asked["code_challenge"]
            found = RedirectResponse(asked["redirect_uri"] + "?" + urlencode({"code": code, "state": asked["state"]}))
        elif path == "/keys/token":
            form = {key: value[0] for key, value in parse_qs((await request.body()).decode()).items()}
            self.log.append(form["grant_type"])
            if form["grant_type"] == "refresh_token":
                time.sleep(self.slow)
                good = form["refresh_token"] in self.second and form["client_id"] == "abc" and form.get("resource") == self.url
                self.second.discard(form["refresh_token"])
            else:
                proof = base64.urlsafe_b64encode(hashlib.sha256(form["code_verifier"].encode()).digest()).decode().rstrip("=")
                good = self.codes.pop(form["code"], None) == proof
            found = self._keys() if good else JSONResponse({"error": "invalid_grant"}, status_code=400)
        else:
            found = JSONResponse({"error": "nothing here"}, status_code=404)
        await found(scope, receive, send)


@contextlib.contextmanager
def online(**given):
    there = Online(**given)
    thread = threading.Thread(target=there.server.run, daemon=True)
    thread.start()
    while not there.server.started:
        time.sleep(0.01)
    there.url = f"http://127.0.0.1:{there.server.servers[0].sockets[0].getsockname()[1]}/mcp"
    try:
        yield there
    finally:
        there.server.should_exit = True
        thread.join(10)


def says_yes(url: str) -> None:
    """The owner in the browser: opens the address and is sent back to abc."""
    import httpx2

    threading.Thread(target=lambda: httpx2.get(url, follow_redirects=True), daemon=True).start()

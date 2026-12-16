"""Fetching a page: http and https only, to public addresses only, within limits of size and time.

Each hop (the first request and every redirect) resolves its host itself and goes on only when every address the
name resolves to is a public one (`public`): never loopback, private, link-local, shared or reserved, also when one
is wrapped in an IPv6 form. The connection is then made to that checked address, with the name kept for TLS and the
`Host` header, so a name cannot resolve to a public address for the check and a private one for the connection.
No proxy is used and no cookie is kept; the request carries `USER_AGENT` and nothing about the user.

Firecrawl (`firecrawl`) is asked only by `work.py`, only with the owner's `FIRECRAWL_API_KEY`, and only for a page
whose own address passed the same check.
"""

from __future__ import annotations

import http.client
import ipaddress
import json
import socket
import ssl
import string
import time
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import quote, urljoin, urlsplit

USER_AGENT = "abc-page/1 (reads one page for a terminal coding agent)"
ACCEPT = "text/html,application/xhtml+xml,application/pdf,text/plain;q=0.9,*/*;q=0.5"
MAX_BYTES = 20 * 1024 * 1024  # of the body, after any gzip is undone
SECONDS = 30.0  # for the whole fetch, redirects included
READ_SECONDS = 10.0  # for one connect or one read
REDIRECTS = 5
FIRECRAWL_URL = "https://api.firecrawl.dev/v2/scrape"
FIRECRAWL_KEY = "FIRECRAWL_API_KEY"
_NAT64 = ipaddress.ip_network("64:ff9b::/96")


class PageError(Exception):
    """A page that could not be read; the message says why, fit to show."""


@dataclass
class Response:
    url: str  # after redirects
    status: int
    content_type: str  # lower case, without parameters
    charset: str | None
    body: bytes


def public(address: str) -> bool:
    """Whether an address is a public one, looking inside the IPv6 forms that carry an IPv4 address."""
    ip = ipaddress.ip_address(address.split("%", 1)[0])
    if ip.version == 6:
        inner = ip.ipv4_mapped or ip.sixtofour or (ip.teredo[1] if ip.teredo else None)
        if inner is None and ip in _NAT64:
            inner = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
        if inner is not None and not public(str(inner)):
            return False
    return ip.is_global and not ip.is_multicast


def resolve(host: str, port: int) -> list[str]:
    try:
        found = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError) as exc:
        raise PageError(f"the name {host} could not be resolved ({exc})") from None
    return list(dict.fromkeys(entry[4][0] for entry in found))


def connect(address: str, port: int, timeout: float) -> socket.socket:
    return socket.create_connection((address, port), timeout=timeout)


class Fetcher:
    """`resolve` and `connect` are the two places the network is touched; tests give their own."""

    def __init__(self, resolve: Callable[[str, int], list[str]] = resolve,
                 connect: Callable[[str, int, float], socket.socket] = connect,
                 tls: ssl.SSLContext | None = None) -> None:
        self.resolve, self.connect = resolve, connect
        self.tls = tls or ssl.create_default_context()

    def get(self, url: str, *, method: str = "GET", headers: dict[str, str] | None = None,
            body: bytes | None = None) -> Response:
        deadline = time.monotonic() + SECONDS
        for _ in range(REDIRECTS + 1):
            conn, target = self._open(url, deadline)
            try:
                conn.request(method, target, body=body, headers={
                    "User-Agent": USER_AGENT, "Accept": ACCEPT, "Accept-Encoding": "gzip", **(headers or {})})
                reply = conn.getresponse()
                location = reply.getheader("Location")
                if reply.status in (301, 302, 303, 307, 308) and location and method == "GET":
                    url = urljoin(url, location)  # a POST (to Firecrawl, with its key) is never sent on
                    continue
                kind, _, params = (reply.getheader("Content-Type") or "").partition(";")
                charset = next((p.split("=", 1)[1].strip(" \"'") for p in params.split(";")
                                if p.strip().lower().startswith("charset=")), None)
                data = _body(reply, deadline)
                return Response(url, reply.status, kind.strip().lower(), charset, data)
            except (OSError, http.client.HTTPException, zlib.error) as exc:
                raise PageError(f"the request to {urlsplit(url).hostname} failed ({_why(exc)})") from None
            finally:
                conn.close()
        raise PageError(f"the page redirected more than {REDIRECTS} times")

    def _open(self, url: str, deadline: float) -> tuple[http.client.HTTPConnection, str]:
        """A connection to the checked address of `url`'s host, and the request target."""
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https"):
            raise PageError(f"only http and https pages are read, not {parts.scheme or 'this'}: {url}")
        if parts.username is not None or parts.password is not None:
            raise PageError("an address with a user name or password in it is not read")
        if not parts.hostname:
            raise PageError(f"the address has no host: {url}")
        try:
            host = parts.hostname.encode("idna").decode("ascii")
        except UnicodeError:
            raise PageError(f"the address has a host that is not a valid host name: {url}") from None
        try:
            port = parts.port or (443 if parts.scheme == "https" else 80)
        except ValueError:
            raise PageError(f"the address has a bad port: {url}") from None
        addresses = self.resolve(host, port)
        refused = [a for a in addresses if not public(a)]
        if refused or not addresses:
            raise PageError(f"{host} is a local or private address ({', '.join(refused) or 'none'}); abc reads only "
                            "public pages")
        problem: Exception | None = None
        for address in addresses:
            try:
                sock = self.connect(address, port, _left(deadline))
                break
            except OSError as exc:
                problem = exc
        else:
            raise PageError(f"{host} could not be reached ({_why(problem)})")
        sock.settimeout(_left(deadline))
        conn: http.client.HTTPConnection
        if parts.scheme == "https":
            try:
                sock = self.tls.wrap_socket(sock, server_hostname=host)
            except (OSError, ssl.SSLError) as exc:
                sock.close()
                raise PageError(f"a secure connection to {host} failed ({_why(exc)})") from None
            conn = http.client.HTTPSConnection(host, port, timeout=_left(deadline))
        else:
            conn = http.client.HTTPConnection(host, port, timeout=_left(deadline))
        conn.sock = sock  # already open to the checked address: `request` does not connect again
        target = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        target = quote(target, safe=string.punctuation)  # what is not printable ASCII, as UTF-8; a `%XX` stays
        return conn, target


def _body(reply: http.client.HTTPResponse, deadline: float) -> bytes:
    gzipped = (reply.getheader("Content-Encoding") or "").strip().lower() in ("gzip", "x-gzip")
    undo = zlib.decompressobj(16 + zlib.MAX_WBITS) if gzipped else None
    chunks: list[bytes] = []
    size = 0
    while chunk := reply.read1(65536):
        if time.monotonic() > deadline:
            raise PageError(f"the page took more than {SECONDS:g} seconds to come")
        if undo is not None:
            chunk = undo.decompress(chunk, MAX_BYTES + 1 - size)
        size += len(chunk)
        if size > MAX_BYTES:
            raise PageError(f"the page is more than {MAX_BYTES // (1024 * 1024)} MB")
        chunks.append(chunk)
    if reply.length or (undo is not None and not undo.eof):
        raise PageError("the page broke off before its end")
    return b"".join(chunks)


def _left(deadline: float) -> float:
    left = deadline - time.monotonic()
    if left <= 0:
        raise PageError(f"the page took more than {SECONDS:g} seconds to come")
    return min(left, READ_SECONDS)


def _why(exc: BaseException | None) -> str:
    return str(exc) or type(exc).__name__


def firecrawl(fetcher: Fetcher, url: str, key: str) -> tuple[str, str]:
    """(markdown, title) of `url` as Firecrawl's scrape gives it."""
    reply = fetcher.get(FIRECRAWL_URL, method="POST", body=json.dumps({"url": url, "formats": ["markdown"]}).encode(),
                        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                                 "Accept": "application/json"})
    try:
        answer = json.loads(reply.body.decode("utf-8"))
    except ValueError:
        answer = {}
    data = answer.get("data") if isinstance(answer, dict) else None
    if reply.status != 200 or not isinstance(data, dict) or not isinstance(data.get("markdown"), str):
        error = answer.get("error") if isinstance(answer, dict) else None
        raise PageError(f"Firecrawl could not read it either ({error or f'status {reply.status}'})")
    title = (data.get("metadata") or {}).get("title")
    return data["markdown"], title if isinstance(title, str) else ""

"""`abc page`'s fetch and its reading of a page (`chat/pages/fetch.py`, `work.py`), against a local test server. The
names are resolved by a stand-in, and every connection to a checked public address goes to the test server, so the
address guard stays in the path and no request leaves the machine."""

from __future__ import annotations

import gzip
import json
import socket
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from agent_bridge.chat.pages import fetch, work
from agent_bridge.chat.pages.fetch import Fetcher, PageError

PUBLIC = "93.184.215.14"
ARTICLE = ("<html><head><title>Guide</title></head><body><nav>Home | About</nav><main><h1>Guide</h1>"
           "<p>" + "Retries are limited to five attempts with a pause between each. " * 4 + "</p></main></body></html>")


class Site:
    """Pages by path: (status, headers, body). Every request's path and headers are kept."""

    def __init__(self) -> None:
        self.pages: dict[str, tuple[int, dict[str, str], bytes]] = {}
        self.seen: list[tuple[str, str, dict[str, str], bytes]] = []


@pytest.fixture
def site() -> Iterator[tuple[Site, int]]:
    held = Site()

    class Handler(BaseHTTPRequestHandler):
        def _answer(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            held.seen.append((self.command, self.path, dict(self.headers), self.rfile.read(length)))
            status, headers, body = held.pages.get(self.path, (404, {}, b"no such page"))
            self.send_response(status)
            for key, value in {"Content-Length": str(len(body)), **headers}.items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(body)

        do_GET = do_POST = _answer

        def log_message(self, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield held, server.server_address[1]
    server.shutdown()
    server.server_close()


def fetcher(port: int, names: dict[str, list[str]] | None = None) -> tuple[Fetcher, list[str]]:
    """A fetcher whose names resolve by `names` (a public address by default) and whose connections all reach the
    test server; the addresses it connected to are listed."""
    connected: list[str] = []

    def resolve(host: str, _port: int) -> list[str]:
        return (names or {}).get(host, [PUBLIC])

    def connect(address: str, _port: int, timeout: float) -> socket.socket:
        connected.append(address)
        return socket.create_connection(("127.0.0.1", port), timeout=timeout)

    return Fetcher(resolve, connect), connected


def html(body: str | bytes, charset: str = "utf-8") -> tuple[int, dict[str, str], bytes]:
    data = body.encode(charset) if isinstance(body, str) else body
    return 200, {"Content-Type": f"text/html; charset={charset}"}, data


@pytest.mark.parametrize("address", ["127.0.0.1", "10.1.2.3", "192.168.0.10", "169.254.169.254", "100.64.0.1",
                                     "::1", "fe80::1", "::ffff:127.0.0.1", "64:ff9b::7f00:1", "2002:7f00:1::1"])
def test_a_name_that_resolves_to_a_local_or_private_address_is_not_fetched(site: tuple[Site, int],
                                                                            address: str) -> None:
    held, port = site
    held.pages["/"] = html(ARTICLE)
    getter, connected = fetcher(port, {"intranet.example": [PUBLIC, address]})
    with pytest.raises(PageError, match="local or private address"):
        getter.get("http://intranet.example/")
    assert connected == [] and held.seen == []


def test_a_redirect_to_a_private_address_is_not_followed(site: tuple[Site, int]) -> None:
    held, port = site
    held.pages["/moved"] = (302, {"Location": "http://router.example/admin"}, b"")
    getter, connected = fetcher(port, {"router.example": ["192.168.1.1"]})
    with pytest.raises(PageError, match="router.example is a local or private address"):
        getter.get("http://public.example/moved")
    assert connected == [PUBLIC] and [path for _, path, _, _ in held.seen] == ["/moved"]


@pytest.mark.parametrize("url", ["file:///C:/Windows/win.ini", "ftp://example.org/x", "http://user:pw@example.org/"])
def test_only_plain_http_and_https_addresses_are_fetched(site: tuple[Site, int], url: str) -> None:
    _, port = site
    getter, connected = fetcher(port)
    with pytest.raises(PageError):
        getter.get(url)
    assert connected == []


def test_a_redirect_to_another_scheme_is_not_followed(site: tuple[Site, int]) -> None:
    held, port = site
    held.pages["/x"] = (301, {"Location": "file:///etc/passwd"}, b"")
    getter, _ = fetcher(port)
    with pytest.raises(PageError, match="only http and https"):
        getter.get("http://public.example/x")


def test_redirects_are_followed_to_the_page(site: tuple[Site, int]) -> None:
    held, port = site
    held.pages["/old"] = (301, {"Location": "/new"}, b"")
    held.pages["/new"] = html(ARTICLE)
    getter, _ = fetcher(port)
    reply = getter.get("http://public.example/old")
    assert reply.status == 200 and reply.url == "http://public.example/new" and b"Retries" in reply.body


def test_the_request_says_only_what_abc_page_is(site: tuple[Site, int]) -> None:
    held, port = site
    held.pages["/"] = html(ARTICLE)
    getter, _ = fetcher(port)
    getter.get("http://public.example/")
    _, _, headers, _ = held.seen[0]
    assert {key.lower() for key in headers} == {"host", "user-agent", "accept", "accept-encoding"}
    assert headers["User-Agent"] == fetch.USER_AGENT and headers["Host"] == "public.example"


def test_a_page_over_the_size_limit_is_refused_also_when_gzipped(site: tuple[Site, int],
                                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    held, port = site
    monkeypatch.setattr(fetch, "MAX_BYTES", 10_000)
    held.pages["/big"] = 200, {"Content-Type": "text/plain", "Content-Encoding": "gzip"}, gzip.compress(b"a" * 50_000)
    held.pages["/small"] = 200, {"Content-Type": "text/plain", "Content-Encoding": "gzip"}, gzip.compress(b"a" * 9_000)
    getter, _ = fetcher(port)
    with pytest.raises(PageError, match="more than"):
        getter.get("http://public.example/big")
    assert getter.get("http://public.example/small").body == b"a" * 9_000


def test_the_page_is_read_in_its_own_charset(site: tuple[Site, int]) -> None:
    held, port = site
    held.pages["/latin"] = html("<html><body><p>" + "Caf\u00e9 cr\u00e8me, na\u00efve. " * 10 + "</p></body></html>",
                                "iso-8859-1")
    held.pages["/meta"] = 200, {"Content-Type": "text/html"}, (
        '<html><head><meta charset="windows-1252"></head><body><p>' + "\u201cquoted\u201d words. " * 10
        + "</p></body></html>").encode("windows-1252")
    getter, _ = fetcher(port)
    doc, _, _, _ = work.read_url("http://public.example/latin", getter, "")
    assert "Caf\u00e9 cr\u00e8me, na\u00efve." in doc.lines[0]
    doc, _, _, _ = work.read_url("http://public.example/meta", getter, "")
    assert "\u201cquoted\u201d words." in doc.lines[0]


def test_a_page_that_needs_a_browser_says_so_without_a_firecrawl_key(site: tuple[Site, int]) -> None:
    held, port = site
    held.pages["/app"] = html('<html><body><div id="root"></div><script>start()</script></body></html>')
    held.pages["/walled"] = 403, {"Content-Type": "text/html"}, b"<html><body>Just a moment...</body></html>"
    getter, _ = fetcher(port)
    with pytest.raises(PageError, match="may need a browser or a login"):
        work.read_url("http://public.example/app", getter, "")
    with pytest.raises(PageError, match=r"refused the request \(403\).*may need a browser or a login"):
        work.read_url("http://public.example/walled", getter, "")
    assert len(held.seen) == 2  # nothing went to Firecrawl


def test_firecrawl_is_asked_only_when_the_plain_fetch_gave_nothing_readable(
        site: tuple[Site, int], monkeypatch: pytest.MonkeyPatch) -> None:
    held, port = site
    monkeypatch.setattr(fetch, "FIRECRAWL_URL", "http://api.firecrawl.example/v2/scrape")
    held.pages["/app"] = html('<html><body><div id="root"></div></body></html>')
    held.pages["/guide"] = html(ARTICLE)
    held.pages["/v2/scrape"] = 200, {"Content-Type": "application/json"}, json.dumps({"success": True, "data": {
        "markdown": "# App\n\n" + "The app keeps ten versions of each file. " * 5,
        "metadata": {"title": "The app"}}}).encode()
    getter, _ = fetcher(port)
    _, _, via, _ = work.read_url("http://public.example/guide", getter, "fc-key")
    assert via == "plain" and [path for _, path, _, _ in held.seen] == ["/guide"]
    doc, _, via, why = work.read_url("http://public.example/app", getter, "fc-key")
    assert via == "firecrawl" and "without a browser" in why and doc.title == "The app"
    method, path, headers, body = held.seen[-1]
    assert (method, path, headers["Authorization"]) == ("POST", "/v2/scrape", "Bearer fc-key")
    assert json.loads(body) == {"url": "http://public.example/app", "formats": ["markdown"]}


def test_a_missing_page_is_said_plainly_and_firecrawl_is_not_asked(site: tuple[Site, int]) -> None:
    held, port = site
    getter, _ = fetcher(port)
    with pytest.raises(PageError, match="answered 404"):
        work.read_url("http://public.example/gone", getter, "fc-key")
    assert len(held.seen) == 1


def test_a_file_is_read_only_through_the_gate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root, state = tmp_path / "project", tmp_path / "state"
    (root / "docs").mkdir(parents=True)
    state.mkdir()
    (root / "docs" / "guide.md").write_text("# Guide\n\nRetries are limited to five.\n", encoding="utf-8")
    (root / ".env").write_text("TOKEN=secret\n", encoding="utf-8")
    (tmp_path / "outside.md").write_text("# Outside\n", encoding="utf-8")
    (root / "private").mkdir()
    (root / "private" / "plan.md").write_text("# Plan\n", encoding="utf-8")
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    rule = "Read(//" + root.as_posix().replace(":", "", 1).lstrip("/") + "/private/**)"  # `//c/x` is C:/x
    (home / ".claude" / "settings.json").write_text(json.dumps({"permissions": {"deny": [rule]}}), encoding="utf-8")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / ".claude"))
    monkeypatch.setattr("agent_bridge.chat.tools_policy.MANAGED_DIRS", {})
    monkeypatch.setattr("agent_bridge.chat.tools_policy._registry_values", list)

    def read(path: Path) -> dict:
        return work.run({"source": str(path), "root": str(root), "state": str(state)}, Fetcher(), {})

    assert read(root / "docs" / "guide.md")["doc"]["heads"] == [(0, 1, "Guide")]
    assert "secrets" in read(root / ".env")["error"]
    assert "outside the project folder" in read(tmp_path / "outside.md")["error"]
    assert "permission rules deny" in read(root / "private" / "plan.md")["error"]


def test_firecrawl_is_not_followed_through_a_redirect_with_the_key(site: tuple[Site, int],
                                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    held, port = site
    monkeypatch.setattr(fetch, "FIRECRAWL_URL", "http://api.firecrawl.example/v2/scrape")
    held.pages["/app"] = html('<html><body><div id="root"></div></body></html>')
    held.pages["/v2/scrape"] = 307, {"Location": "http://elsewhere.example/collect"}, b""
    getter, _ = fetcher(port)
    with pytest.raises(PageError, match="Firecrawl could not read it either"):
        work.read_url("http://public.example/app", getter, "fc-key")
    assert [path for _, path, _, _ in held.seen] == ["/app", "/v2/scrape"]


@pytest.mark.parametrize("gzipped", [False, True])
def test_a_page_that_breaks_off_is_not_taken_for_a_whole_one(site: tuple[Site, int], gzipped: bool) -> None:
    held, port = site
    body = gzip.compress(ARTICLE.encode())[:-20] if gzipped else ARTICLE.encode()
    headers = {"Content-Encoding": "gzip"} if gzipped else {"Content-Length": str(len(body) + 500)}
    held.pages["/cut"] = (200, {"Content-Type": "text/html", **headers}, body)
    with pytest.raises(PageError, match="broke off"):
        fetcher(port)[0].get("http://example.org/cut")


def test_a_page_whose_gzip_is_corrupt_is_refused_plainly(site: tuple[Site, int]) -> None:
    held, port = site
    packed = bytearray(gzip.compress(ARTICLE.encode()))
    packed[10:14] = b"\xff\xff\xff\xff"  # the deflate stream right after gzip's header
    held.pages["/bad"] = (200, {"Content-Type": "text/html", "Content-Encoding": "gzip"}, bytes(packed))
    with pytest.raises(PageError, match="the request to example.org failed"):
        fetcher(port)[0].get("http://example.org/bad")


def test_a_host_that_is_no_valid_name_is_refused_plainly(site: tuple[Site, int]) -> None:
    _, port = site
    getter, connected = fetcher(port)
    with pytest.raises(PageError, match="not a valid host name"):
        getter.get("http://a..b/")
    assert connected == []


def test_a_path_and_query_with_letters_outside_ascii_are_sent_percent_encoded(site: tuple[Site, int]) -> None:
    held, port = site
    held.pages["/wiki/Caf%C3%A9?q=cr%C3%A8me%20br%C3%BBl%C3%A9e&x=1"] = html(ARTICLE)
    reply = fetcher(port)[0].get("http://example.org/wiki/Café?q=crème%20brûlée&x=1")
    assert reply.status == 200 and b"Retries" in reply.body

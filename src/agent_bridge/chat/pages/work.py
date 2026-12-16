"""The program that reads one page or file, run by `answer.py` in a process of its own with a deadline, so a fetch
or a PDF that never ends is stopped and the window's loop never waits on either.

stdin: `{"source": URL or absolute path, "root": the window's folder, "state": abc's state folder}`.
stdout: `{"ok": true, "url", "via", "why", "doc": {...}}` or `{"ok": false, "error": "..."}`.

A file is read only through the gate (`toolsvc/gate.py`): inside the window's folder, never a secrets file, never
abc's state folder, and never what the owner's Claude Code read rules deny; when those rules cannot be resolved, no
file is read. A page is fetched plainly first; Firecrawl is asked only when that gave nothing readable and the owner
set `FIRECRAWL_API_KEY`.
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict
from typing import Any

from agent_bridge.chat.pages import extract
from agent_bridge.chat.pages.fetch import FIRECRAWL_KEY, Fetcher, PageError, firecrawl

MIN_TEXT = 100  # characters: a page with less read plainly is one that needs a browser
WALLS = {401: "the page needs a login (401)", 403: "the site refused the request (403)",
         429: "the site is limiting requests (429)", 503: "the site did not serve the page (503)"}


def read_url(url: str, fetcher: Fetcher, key: str) -> tuple[extract.Doc, str, str, str]:
    """(the document, its address after redirects, `plain` or `firecrawl`, why Firecrawl was asked)."""
    reply = fetcher.get(url)
    if reply.status >= 400 and reply.status not in WALLS:
        raise PageError(f"the server answered {reply.status} for {reply.url}")
    if reply.status < 400:
        doc = extract.read(reply.body, reply.content_type, reply.charset, reply.url)
        if doc.chars >= MIN_TEXT:
            return doc, reply.url, "plain", ""
    why = WALLS.get(reply.status) or "the page has almost no text without a browser to run its scripts"
    if not key:
        raise PageError(f"{why}; it may need a browser or a login, which abc does not have")
    markdown, title = firecrawl(fetcher, reply.url, key)
    doc = extract.from_markdown(markdown, title, "html")
    if doc.chars < MIN_TEXT:
        raise PageError(f"{why}, and Firecrawl found no more text in it")
    return doc, reply.url, "firecrawl", why


def read_file(path: str, root: str, state: str) -> extract.Doc:
    from agent_bridge.chat.tools_policy import claude_policy
    from agent_bridge.toolsvc.gate import Gate, Refused, deny_rules

    try:
        deny = deny_rules(claude_policy(root, os.environ, (), rules_only=True).deny_content())
        if deny.off:
            raise Refused(f"the owner's read rules could not be resolved ({deny.off}), so no file is read")
        gate = Gate(root, hidden=(state,)).with_deny(deny)
        real = gate.resolve(path)
        data = gate.read(real)
    except Refused as exc:
        raise PageError(f"{path} is not read: {exc}") from None
    except OSError as exc:
        raise PageError(f"{path} could not be read ({exc})") from None
    return extract.read(data, "", None, real.name)


def run(request: dict[str, Any], fetcher: Fetcher, environ: Any) -> dict[str, Any]:
    source = request["source"]
    try:
        if source.lower().startswith(("http://", "https://")):
            doc, url, via, why = read_url(source, fetcher, (environ.get(FIRECRAWL_KEY) or "").strip())
        else:
            doc, url, via, why = read_file(source, request["root"], request["state"]), source, "file", ""
    except PageError as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True, "url": url, "via": via, "why": why, "doc": asdict(doc)}


def main() -> None:
    request = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    sys.stdout.buffer.write(json.dumps(run(request, Fetcher(), os.environ), ensure_ascii=False).encode("utf-8"))


if __name__ == "__main__":
    main()

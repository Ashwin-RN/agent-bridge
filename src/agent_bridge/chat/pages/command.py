"""`abc page`: the command an agent runs in its shell to read a web page or a document without taking all of it in.

    abc page https://example.org/guide "how are retries limited"     the passages that answer, with their places
    abc page https://example.org/guide --outline                      the headings, with the line each starts at
    abc page https://example.org/guide --lines 120-180                those lines
    abc page docs/spec.pdf "maximum payload"                          a file in the project folder

The first ask fetches the page and keeps its whole text for the window; later asks about the same address use what
is kept. In an abc window the window does the reading (`answer.py`), asked over the same address and token as `abc
agent` (`agents/wire.py`), so a shell without network still reads pages; elsewhere the command reads it itself. This
module imports only the standard library and the wire, so it starts fast. Exit codes: 0 done, 1 refused or failed,
2 a mistyped command.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from typing import Any

from agent_bridge.chat.agents import wire
from agent_bridge.chat.pages import READ_SECONDS

SLACK_SECONDS = 15.0  # beyond the reading's own limit, for the window to answer
OWN_WINDOW = "shell"  # where pages read outside an abc window are kept


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="abc page", description="Read a web page or a document: the passages that "
                                     "answer a question, its outline, or a range of its lines.")
    parser.add_argument("source", help="an http or https address, or a file in the project folder")
    parser.add_argument("question", nargs="*", help="what you want to know; the passages that answer it are shown")
    parser.add_argument("--outline", action="store_true", help="the headings, with the line each starts at")
    parser.add_argument("--lines", metavar="START-END", help="the text's lines from START to END")
    parser.add_argument("--json", action="store_true")
    return parser


def parse(argv: Sequence[str]) -> argparse.Namespace:
    """The arguments; argparse alone refuses a question that comes after an option."""
    parser = build_parser()
    args, late = parser.parse_known_args(argv)
    if any(word.startswith("-") for word in late):
        parser.error(f"unrecognized arguments: {' '.join(late)}")
    args.question += late
    return args


def main(argv: Sequence[str] | None = None, *, environ: Any = None, stdout: Any = None, stderr: Any = None) -> int:
    environ = os.environ if environ is None else environ
    stdout = sys.stdout if stdout is None else stdout
    stderr = sys.stderr if stderr is None else stderr
    try:
        args = parse(list(sys.argv[1:] if argv is None else argv))
    except SystemExit as exc:
        return int(exc.code or 0) if isinstance(exc.code, int) else 2
    source = args.source
    if not source.lower().startswith(("http://", "https://")) and "://" not in source:
        source = os.path.abspath(source)
    sent = {"source": source, "question": " ".join(args.question), "outline": args.outline, "lines": args.lines}
    address = (environ.get(wire.ADDR_ENV) or "").strip()
    token = (environ.get(wire.TOKEN_ENV) or "").strip()
    if address and token:
        try:
            reply = wire.request(address, token, "page", sent, cwd=os.getcwd(), timeout=READ_SECONDS + SLACK_SECONDS,
                                 drop=(environ.get(wire.DROP_ENV) or "").strip())
        except wire.WireError as exc:
            print(str(exc).replace("abc agent", "abc page"), file=stderr)
            return 1
    else:
        reply = _here(sent)
    if not reply.get("ok"):
        print(str(reply.get("error") or "abc page: the window refused the request."), file=stderr)
        code = reply.get("code")
        return code if isinstance(code, int) and code > 0 else 1
    if args.json:
        print(json.dumps({"text": reply.get("text"), **(reply.get("data") or {})}, ensure_ascii=False), file=stdout)
    else:
        print(str(reply.get("text") or ""), file=stdout)
    return 0


def _here(sent: dict[str, Any]) -> dict[str, Any]:
    """The reply the window would give, worked out in this process."""
    import asyncio

    from agent_bridge.chat.agents.job import AgentError
    from agent_bridge.chat.pages.answer import answer
    from agent_bridge.config import state_dir_from_env

    try:
        text, data = asyncio.run(answer(sent, root=os.getcwd(), state_dir=state_dir_from_env(), window=OWN_WINDOW))
    except AgentError as exc:
        return {"ok": False, "error": str(exc), "code": exc.code}
    return {"ok": True, "text": text, "data": data}

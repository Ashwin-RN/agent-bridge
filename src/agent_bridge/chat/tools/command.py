"""`abc tool`: the command an agent of abc's window runs in its shell to use the owner's MCP servers.

    abc tool find "body weight"                      the tools that fit, a line each; with no words, all of them
    abc tool show fitness log                        what that tool does and takes
    abc tool call fitness log item="squat 100 kg"    use it; the owner may be asked first
    abc tool call fitness log --file entry.json      the same, with all it takes in a JSON file
    abc tool result t3 --lines 40-120                a call's result again, or a part of it

The window does the work (`calls.py`), asked over the same address and token as `abc agent` (`agents/wire.py`), so an
agent never holds a server's key. This module imports only the standard library and the wire, so it starts fast. Exit
codes: 0 done, 1 refused or failed, 2 a mistyped command.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from typing import Any

from agent_bridge.chat.agents import wire

WAIT = 90.0  # seconds: an agent's shell commonly ends a command after two minutes
LINK_SECONDS = 140.0  # beyond the wait: for connecting to a server and listing its tools
NO_WINDOW = "abc tool: this works only for an agent of abc's window, not in print mode or for a sub-agent."


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="abc tool", description="Use the tools of the owner's MCP servers.")
    does = parser.add_subparsers(dest="do", required=True)
    find = does.add_parser("find", help="the tools that fit some words; with none, all there are")
    find.add_argument("words", nargs="*")
    show = does.add_parser("show", help="what a tool does and takes, or what a server has")
    show.add_argument("server")
    show.add_argument("tool", nargs="?", default="")
    call = does.add_parser("call", help="use a tool; the owner may be asked first")
    call.add_argument("server")
    call.add_argument("tool")
    call.add_argument("given", nargs="*", metavar="NAME=VALUE")
    call.add_argument("--file", help="a JSON file with all the tool takes")
    result = does.add_parser("result", help="what a call gave, or a part of it")
    result.add_argument("id")
    result.add_argument("--lines", default="", metavar="START-END")
    for one in (call, result):
        one.add_argument("--wait", type=float, default=WAIT, metavar="SECONDS", help=f"at most {wire.MAX_WAIT:.0f}")
    return parser


def parse(argv: Sequence[str]) -> argparse.Namespace:
    return build_parser().parse_args(argv) if argv[:1] != ["call"] else _call(argv)


def _call(argv: Sequence[str]) -> argparse.Namespace:
    """`call`'s words and options in any order, which argparse refuses."""
    args, late = build_parser().parse_known_args(argv)
    if any(word.startswith("-") for word in late):
        build_parser().error(f"unrecognized arguments: {' '.join(late)}")
    args.given += late
    return args


def main(argv: Sequence[str] | None = None, *, environ: Any = None, stdout: Any = None, stderr: Any = None) -> int:
    environ = os.environ if environ is None else environ
    stdout = sys.stdout if stdout is None else stdout
    stderr = sys.stderr if stderr is None else stderr
    try:
        args = parse(list(sys.argv[1:] if argv is None else argv))
    except SystemExit as exc:
        return int(exc.code or 0) if isinstance(exc.code, int) else 2
    address, token = ((environ.get(name) or "").strip() for name in (wire.ADDR_ENV, wire.TOKEN_ENV))
    if not address or not token:
        print(NO_WINDOW, file=stderr)
        return 1
    sent = dict(vars(args))
    if args.do == "find":
        sent["words"] = " ".join(args.words)
    if getattr(args, "file", None):
        sent["file"] = os.path.abspath(args.file)  # the window checks where it is: it may think of another folder
        try:
            with open(args.file, encoding="utf-8-sig") as file:
                sent["object"] = json.load(file)
        except (OSError, ValueError) as exc:
            print(f"abc tool: {args.file} cannot be read as JSON: {exc}", file=stderr)
            return 1
    try:
        reply = wire.request(address, token, "tool", sent, cwd=os.getcwd(), drop=(environ.get(wire.DROP_ENV) or "").strip(),
                             timeout=min(getattr(args, "wait", 0.0), wire.MAX_WAIT) + LINK_SECONDS)
    except wire.WireError as exc:
        print(str(exc).replace("abc agent", "abc tool"), file=stderr)
        return 1
    if not reply.get("ok"):
        print(str(reply.get("error") or "abc tool: the window refused the request."), file=stderr)
        code = reply.get("code")
        return code if isinstance(code, int) and code > 0 else 1
    print(str(reply.get("text") or ""), file=stdout)
    return 0

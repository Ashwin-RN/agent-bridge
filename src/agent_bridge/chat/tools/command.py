"""`abc tool`: the command an agent of abc's window runs in its shell to use the owner's MCP servers.

    abc tool find "body weight"                      the tools that fit, a line each; with no words, all of them
    abc tool show fitness log                        what that tool does and takes
    abc tool call fitness log item="squat 100 kg"    use it; the owner may be asked first
    abc tool call fitness log --file entry.json      the same, with all it takes in a JSON file
    abc tool result t3 --lines 40-120                a call's result again, or a part of it

The window does the work (`calls.py`), asked over the same address and token as `abc agent` (`agents/wire.py`), so an
agent never holds a server's key. A sub-agent has a pass of its own in place of them (`wire.PASS_ENV`), which is good for
this command alone. This module imports only the standard library and the wire, so it starts fast. Exit
codes: 0 done, 1 refused or failed, 2 a mistyped command.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence
from typing import Any

from agent_bridge.chat.agents import wire

WAIT = 90.0  # seconds: an agent's shell commonly ends a command after two minutes
LINK_SECONDS = 140.0  # beyond the wait: for connecting to a server and listing its tools
NO_WINDOW = ("abc tool: this works only for the agents of abc's window, not in print mode, and not for a sub-agent on NVIDIA or "
             "OpenRouter that only reads.")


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
        one.add_argument("--wait", type=seconds, default=WAIT, metavar="SECONDS", help=f"at most {wire.MAX_WAIT:.0f}")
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
    sent = dict(vars(args))
    if args.do == "find":
        sent["words"] = " ".join(args.words)
    if getattr(args, "file", None):
        sent["file"] = os.path.abspath(args.file)  # the window checks where it is, and reads it
    return ask("tool", sent, getattr(args, "wait", 0.0) + LINK_SECONDS, NO_WINDOW, environ, stdout, stderr)


def seconds(text: str) -> float:
    value = float(text)
    if not value >= 0:  # also what is no number
        raise ValueError(text)
    return value


def window(environ: Any) -> tuple[str, str, str]:
    """The address, the token and the drop folder an agent of the window was given; empty where there is no window."""
    given = [[(environ.get(name) or "").strip() for name in names] for names in (wire.WINDOW_ENV, wire.PASS_ENV)]
    address, token, drop = next((one for one in given if one[0] and one[1]), ("", "", ""))
    return address, token, drop


def ask(op: str, sent: dict[str, Any], seconds: float, no_window: str, environ: Any, stdout: Any, stderr: Any) -> int:
    """Asks the window for `abc OP`, says what it answers, and gives the exit code."""
    address, token, drop = window(environ)
    if not address:
        print(no_window, file=stderr)
        return 1
    try:
        reply = wire.request(address, token, op, sent, cwd=os.getcwd(), drop=drop, timeout=min(seconds, wire.MAX_WAIT + LINK_SECONDS))
    except wire.WireError as exc:
        print(str(exc).replace("abc agent", f"abc {op}"), file=stderr)
        return 1
    if not reply.get("ok"):
        print(str(reply.get("error") or f"abc {op}: the window refused the request."), file=stderr)
        code = reply.get("code")
        return code if isinstance(code, int) and code > 0 else 1
    print(str(reply.get("text") or ""), file=stdout)
    return 0

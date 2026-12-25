"""`abc ask`: one question to several free models (`asking.py`), from an agent of abc's window or in a terminal.

    abc ask "Which cases does this parser miss?" --files src/parser.py
    abc ask result t4-9c1e --lines 40-120            what they answered, again or a part of it

An agent's goes to the window, where the owner is asked first, every time. In a terminal it runs by itself, once the owner has
said yes to what a free service may do with a question. This module imports only what the first way needs, so it starts fast.
Exit codes: 0 answered, 1 refused or failed, 2 a mistyped command."""

from __future__ import annotations

import argparse
import os
import re
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from agent_bridge.chat.agents import wire
from agent_bridge.chat.tools.command import WAIT, ask, seconds, window

ASKED_SECONDS = 30.0  # beyond the wait, for the window's answer
NO_WINDOW = "abc ask result: only an agent of abc's window asks for a result again. There is no window here."
FIRST = "abc ask: nobody has said yes yet to what a free service may do with a question. Run it once in a terminal, or type /ask in abc's window."


def ours(argv: Sequence[str]) -> bool:
    """Whether what follows `abc ask` is this command, and not a message that begins with ask, as in: abc ask the team."""
    first = argv[0] if argv else ""
    if first == "result":
        return len(argv) > 1
    return len(argv) == 1 or " " in first.strip() or any(re.match(r"--(files|wait)\b", one) for one in argv)


def parse(argv: Sequence[str]) -> argparse.Namespace:
    again = list(argv[:1]) == ["result"]
    parser = argparse.ArgumentParser(prog="abc ask result" if again else "abc ask", description="One question to four free models of different makers.")
    parser.add_argument("--wait", type=seconds, default=WAIT, metavar="SECONDS", help=f"at most {wire.MAX_WAIT:.0f}")
    if again:
        parser.add_argument("id")
        parser.add_argument("--lines", default="", metavar="START-END")
    else:
        parser.add_argument("question", help="the question, in quotes; `result ID` for what came of one")
        parser.add_argument("--files", nargs="+", default=[], metavar="PATH", help="text files the models are to see")
    args = parser.parse_args(list(argv[again:]))
    args.do = "result" if again else "ask"
    return args


def main(argv: Sequence[str] | None = None, *, environ: Any = None, stdout: Any = None, stderr: Any = None, state_dir: Path | None = None,
         read: Callable[[str], str] | None = None) -> int:
    environ = os.environ if environ is None else environ
    stdout = sys.stdout if stdout is None else stdout
    stderr = sys.stderr if stderr is None else stderr
    try:
        args = parse(list(sys.argv[1:] if argv is None else argv))
    except SystemExit as exc:
        return int(exc.code or 0) if isinstance(exc.code, int) else 2
    if args.do == "result" or window(environ)[0]:
        return ask("ask", dict(vars(args)), args.wait + ASKED_SECONDS, NO_WINDOW, environ, stdout, stderr)
    return _here(args, stdout, stderr, state_dir, read)


def _here(args: argparse.Namespace, stdout: Any, stderr: Any, state_dir: Path | None, read: Callable[[str], str] | None) -> int:
    import asyncio

    from agent_bridge.chat.panel import asking
    from agent_bridge.chat.record_cli import terminal
    from agent_bridge.config import state_dir_from_env

    state = state_dir or state_dir_from_env()

    def told(model: asking.Model, reply: asking.Reply | None) -> None:
        if reply is not None and not reply.failed:
            print(f"\n## {model.name} ({model.maker}, by {model.provider}, {reply.seconds:.0f} s)\n\n{asking.shown(reply)}", file=stdout, flush=True)
        else:
            print(f"{model.name}: {'asked' if reply is None else reply.text}", file=stderr, flush=True)

    try:
        asked = asking.question(args.question, args.files, os.getcwd())
        if not asking.warned(state):
            read = read or (input if terminal() else None)
            if read is None:
                print(FIRST, file=stderr)
                return 1
            if read(f"{asking.WARNING}\nAsk them? (y/n) ").strip().lower() not in ("y", "yes"):
                print("Nothing was sent.", file=stderr)
                return 1
            asking.keep_warned(state)
        asyncio.run(asking.answers(asked, state, told))
        return 0
    except asking.PanelError as exc:
        print(f"abc ask: {exc}", file=stderr)
        return 1
    except (EOFError, KeyboardInterrupt):
        print("Stopped.", file=stderr)
        return 1

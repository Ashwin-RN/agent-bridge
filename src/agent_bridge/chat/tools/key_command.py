"""`abc key`: the owner's own keys (`private.py`), for the owner in a terminal and for an agent of abc's window.

    abc key list                                     the names there are, never a value
    abc key run --with GH_TOKEN -- gh repo list      an agent runs a program with a key in its environment; the owner is
                                                     asked first
    abc key result t3-1f2a --lines 40-120            what a run gave, again or a part of it
    abc key need STRIPE_KEY --in .env --why TEXT     an agent asks the owner for a key, which goes into that file, or without
                                                     `--in` to the keys kept; the agent learns only that it is there
    abc key add GH_TOKEN                             the owner keeps one: abc asks for it, and nothing shows
    abc key remove GH_TOKEN                          the owner takes it out
    abc key ask GH_TOKEN                             the owner is asked again before each command with it

The last three need a terminal, as `abc mcp` does (`owner.py`), so that an agent which may run commands without asking
does not do them. An agent's go to the window (`command.ask`). This module imports only what those need, so it starts
fast. Exit codes: 0 done, 1 refused or failed, 2 a mistyped command.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from agent_bridge.chat.agents import wire
from agent_bridge.chat.tools.command import WAIT, ask, seconds, window

ASKED_SECONDS = 30.0  # beyond the wait, for the window's answer
NO_WINDOW = "abc key: an agent of abc's window runs a command with a key. There is no window here."
NO_TERMINAL = "abc key: only the owner does this, in a terminal or with /private in abc's window."


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="abc key", description="The owner's keys, for the commands of their agents.")
    does = parser.add_subparsers(dest="do", required=True)
    does.add_parser("list", help="the names of the keys there are")
    run = does.add_parser("run", help="run a program with keys in its environment; the owner is asked first",
                          usage="abc key run --with NAME [--with NAME]... [--wait SECONDS] -- PROGRAM [ARGS...]")
    run.add_argument("--with", dest="names", action="append", required=True, metavar="NAME")
    result = does.add_parser("result", help="what a run gave, or a part of it")
    result.add_argument("id")
    result.add_argument("--lines", default="", metavar="START-END")
    need = does.add_parser("need", help="ask the owner for a key; you are told that it is there, and never see it")
    need.add_argument("name")
    need.add_argument("--in", dest="file", default="", metavar="FILE", help="the env file it goes into; without it abc keeps it for `abc key run`")
    need.add_argument("--why", default="", metavar="TEXT", help="what it is for, and where the owner finds it")
    for one in (run, result, need):
        one.add_argument("--wait", type=seconds, default=WAIT, metavar="SECONDS", help=f"at most {wire.MAX_WAIT:.0f}")
    for word, about in (("add", "keep a key: abc asks for it, and nothing shows"), ("remove", "take a key out"),
                        ("ask", "ask again before each command with this key")):
        does.add_parser(word, help=about).add_argument("name")
    return parser


def parse(argv: Sequence[str]) -> argparse.Namespace:
    """The command, with `words` all that comes after the first `--` of a `run`."""
    argv, words = list(argv), []
    if argv[:1] == ["run"] and "--" in argv:
        at = argv.index("--")
        argv, words = argv[:at], argv[at + 1:]
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.do == "run" and not words:
        parser.error("the program and its arguments come after --, as in: abc key run --with NAME -- gh repo list")
    args.words = words
    return args


def main(argv: Sequence[str] | None = None, *, environ: Any = None, stdout: Any = None, stderr: Any = None,
         state_dir: Path | None = None, tty: bool | None = None, hidden: Callable[[str], str] | None = None) -> int:
    environ = os.environ if environ is None else environ
    stdout = sys.stdout if stdout is None else stdout
    stderr = sys.stderr if stderr is None else stderr
    try:
        args = parse(list(sys.argv[1:] if argv is None else argv))
    except SystemExit as exc:
        return int(exc.code or 0) if isinstance(exc.code, int) else 2
    if args.do in ("run", "result", "need") or args.do == "list" and window(environ)[0]:
        return ask("key", dict(vars(args)), getattr(args, "wait", 0.0) + ASKED_SECONDS, NO_WINDOW, environ, stdout, stderr)
    return _owner(args, stdout, stderr, state_dir, tty, hidden)


def _owner(args: argparse.Namespace, stdout: Any, stderr: Any, state_dir: Path | None, tty: bool | None,
           hidden: Callable[[str], str] | None) -> int:
    import getpass

    from agent_bridge.chat.record_cli import terminal
    from agent_bridge.chat.tools import private
    from agent_bridge.config import state_dir_from_env

    state = state_dir or state_dir_from_env()
    try:
        if args.do == "list":
            allowed = private.always(state).values()
            for name in private.names(state):
                print(name, file=stdout)
                for one in allowed:
                    if name.upper() in map(str.upper, one["names"]):
                        print(f"  always allowed: {one['shown']}", file=stdout)
            if not private.names(state):
                print(private.NONE, file=stdout)
            return 0
        if not (terminal() and sys.stdout.isatty() if tty is None else tty):
            print(NO_TERMINAL, file=stderr)
            return 1
        if args.do == "add":
            given = private.parsed((hidden or getpass.getpass)(f"{args.name} (it does not show): "), args.name)
            short = private.too_short(private.keep(state, given))
            print(f"Kept {args.name}. Your agents can ask to use it, and never see it." + (f"\n{short}" if short else ""), file=stdout)
        elif args.do == "remove":
            private.remove(state, args.name)
            print(f"{args.name} is out of abc. At the service it is from, it still works until you end it there.", file=stdout)
        else:
            private.ask_again(state, args.name)
            print(f"abc asks again before each command with {args.name}.", file=stdout)
        return 0
    except private.KeysError as exc:
        print(f"abc key: {exc}", file=stderr)
        return 1
    except (EOFError, KeyboardInterrupt):
        print("Stopped.", file=stderr)
        return 1

"""`abc mcp`: the owner's own command for abc's list of MCP servers. All but `list` need a terminal, so that an agent
which may run commands without asking does not add a server or take a question away by itself."""

from __future__ import annotations

import argparse
import asyncio
import getpass
import os
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from agent_bridge.chat import mcp_edit
from agent_bridge.chat.contract import McpChange, OrchestratorError
from agent_bridge.chat.record_cli import terminal
from agent_bridge.chat.tools import keys, servers
from agent_bridge.config import state_dir_from_env

AGENTS = {"claude": "Claude Code", "codex": "Codex", "agy": "agy"}
NO_TERMINAL = "abc mcp: only the owner does this, in a terminal."
EMPTY = "abc has no MCP servers yet. `abc mcp add NAME URL` adds one, `abc mcp import` takes over those your agents have."
TICK = "Which may they use? Numbers (1 3-5), all, or none; Enter leaves it as it is: "
FROM_NOW = "Agents are told of it in the next new conversation."


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="abc mcp", description="The MCP servers abc gives to every agent of its window.")
    does = parser.add_subparsers(dest="do")
    does.add_parser("list", help="the servers there are, and the tools you always allow")
    add = does.add_parser("add", help="add a server: an address, or a program and its arguments",
                          usage="abc mcp add [--about TEXT] [--env NAME[=VALUE]]... [--header NAME[:VALUE]]... NAME URL\n"
                                "       abc mcp add [--about TEXT] [--env NAME[=VALUE]]... NAME PROGRAM [ARGS...]")
    add.add_argument("--about", default="", help="what it is for, in a few words: the agents are told")
    add.add_argument("--env", action="append", default=[], metavar="NAME[=VALUE]",
                     help="a variable for the program; without its value abc asks for it, and nothing shows")
    add.add_argument("--header", action="append", default=[], metavar="NAME[:VALUE]", help="the same for an address")
    add.add_argument("name")
    add.add_argument("target")
    add.add_argument("args", nargs=argparse.REMAINDER)
    does.add_parser("import", help="take over servers that Claude Code, Codex or agy have")
    for word, about in (("login", "sign in to a server in the browser"),
                        ("helpers", "tick the tools of a server that sub-agents may use without asking you"),
                        ("ask", "ask again before each tool of a server, also when a sub-agent uses it"),
                        ("remove", "take a server and its keys out of abc")):
        does.add_parser(word, help=about).add_argument("name")
    return parser


def main(argv: Sequence[str], *, state_dir: Path | None = None, environ: Mapping[str, str] | None = None,
         tty: bool | None = None, out: Callable[[str], Any] = print, ask: Callable[[str], str] | None = None,
         hidden: Callable[[str], str] | None = None, show: Callable[[str], Any] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code or 0) if isinstance(exc.code, int) else 2
    state = state_dir or state_dir_from_env()
    environ = os.environ if environ is None else environ
    say, put = out, ask or input  # a server's words, or a settings file's, are shown with nothing in them that draws

    def out(text: str) -> None:
        say(servers.plain(text))

    def ask(question: str) -> str:
        return put(servers.plain(question))

    try:
        if args.do in (None, "list"):
            return _list(state, out)
        if not (terminal() and sys.stdout.isatty() if tty is None else tty):
            out(NO_TERMINAL)
            return 1
        if args.do == "import":
            return _import(state, environ, out, ask)
        if args.do == "add":
            return _add(state, _typed(args, hidden or getpass.getpass), args.about, out, ask, show)
        known = servers.load(state)
        if args.name not in known:
            out(f"abc has no server named {args.name}." + (f" It has: {', '.join(known)}" if known else ""))
            return 1
        if args.do == "login":
            return _login(state, known[args.name], out, show)
        if args.do == "helpers":
            return _helpers(state, known[args.name], out, ask)
        if args.do == "ask":
            servers.ask_again(state, args.name)
            out(f"abc asks again before each tool of {args.name}, but for those you allowed in a chat that is open. "
                "Sub-agents that only read can use none of them.")
            return 0
        servers.remove(state, args.name)
        keys.forget(state, args.name)
        out(f"{args.name} and its keys are out of abc. In your account at the service, abc may still be listed: you can "
            "take it out there.")
        return 0
    except (servers.ListError, keys.KeysError, OrchestratorError) as exc:
        out(f"abc mcp: {exc}")
        return 1
    except (EOFError, KeyboardInterrupt):
        out("Stopped.")
        return 1


def _list(state: Path, out: Callable[[str], Any]) -> int:
    known = servers.load(state)
    if not known:
        out(EMPTY)
    for one in known.values():
        shown = mcp_edit.masked(McpChange("add", one.name, command=one.command, args=one.args, url=one.url))
        signed = ", signed in" if keys.read(state, one.name).get("sign_in") else ""
        out(f"{one.name}: {shown.url or mcp_edit.shown_words((shown.command or '', *shown.args))}{signed}"
            + (f" ({one.about})" if one.about else ""))
        for kept, words in ((servers.ALWAYS, "always allowed"), (servers.HELPERS, "free for sub-agents")):
            if tools := servers.always(state, one.name, kept):
                out(f"  {words}: {', '.join(sorted(tools))}")
    return 0


def _typed(args: argparse.Namespace, hidden: Callable[[str], str]) -> McpChange:
    def pairs(given: Sequence[str], sign: str) -> tuple[tuple[str, str], ...]:
        split = [one.partition(sign) for one in given]
        return tuple((name.strip(), value.strip() if found else hidden(f"{name.strip()} (it does not show): ").strip())
                     for name, found, value in split)

    rest = args.args[1:] if args.args[:1] == ["--"] else args.args
    if args.target.lower().startswith(("http://", "https://")):
        if rest:
            raise OrchestratorError("nothing follows the address: options come before the name.")
        return McpChange("add", args.name, url=args.target, headers=pairs(args.header, ":"), env=pairs(args.env, "="))
    return McpChange("add", args.name, command=args.target, args=tuple(rest), env=pairs(args.env, "="),
                     headers=pairs(args.header, ":"))


def _keep(state: Path, change: McpChange, about: str = "") -> servers.Server:
    """Check a server and put it in the list, its keys first."""
    mcp_edit.check(change)
    if change.url and not servers.safe(change.url):
        raise OrchestratorError("the address has to start with https://, or be on this PC.")
    known = servers.load(state)
    if (other := next((name for name in known if name.lower() == change.name.lower()), None)) is not None:
        raise OrchestratorError(f"abc has a server named {other} already: `abc mcp remove {other}` takes it out.")
    keys.write(state, change.name, {"env": dict(change.env), "headers": dict(change.headers)})
    server = servers.Server(change.name, change.url, change.command, change.args, tuple(name for name, _ in change.env),
                            tuple(name for name, _ in change.headers), " ".join(about.split()))
    servers.save(state, server)
    return server


def _add(state: Path, change: McpChange, about: str, out: Callable[[str], Any], ask: Callable[[str], str],
         show: Callable[[str], Any] | None) -> int:
    server = _keep(state, change, about)
    out(f"{server.name} is in abc's list. Trying it ...")
    tools, problem = asyncio.run(_try(state, server))
    if isinstance(problem, keys.SignIn):
        if ask(f"{server.name} wants a sign-in. Do it now in the browser? [Y/n] ").strip().lower() in ("", "y", "yes"):
            return _login(state, server, out, show)
        out(f"Later: abc mcp login {server.name}")
        return 0
    out(f"It does not work yet: {problem}\nIt stays in the list; `abc mcp remove {server.name}` takes it out." if problem
        else f"It works, with {len(tools)} tools. {FROM_NOW} {_ticking(server)}")
    return 1 if problem else 0


def _ticking(server: servers.Server) -> str:
    return f"Sub-agents use none of them without asking you, until you tick some: abc mcp helpers {server.name}"


def _helpers(state: Path, server: servers.Server, out: Callable[[str], Any], ask: Callable[[str], str]) -> int:
    """The tools of a server, and the owner's ticks at those that sub-agents use freely."""
    from agent_bridge.chat.tools.calls import _sentence

    tools, problem = asyncio.run(_try(state, server))
    if problem:
        out(f"{server.name} does not answer: {problem}")
        return 1
    ticked, marks = servers.always(state, server.name, servers.HELPERS), [servers.mark(server, tool) for tool in tools]
    out(f"The tools of {server.name}, in its own words. An x: sub-agents use it without asking you.")
    for number, (tool, mark) in enumerate(zip(tools, marks, strict=True), 1):
        sign = "x" if ticked.get(tool.name) == mark else " "
        changed = " (changed since you ticked it)" if tool.name in ticked and sign == " " else ""
        out(f"{number:>3} [{sign}] {tool.name}: {_sentence(tool.description or tool.title)}{changed}")
    typed = ask(TICK).strip().lower()
    if not typed:
        return 0
    if (chosen := _numbers(typed, len(tools))) is None:
        out(f"Not understood, so nothing was changed. Give numbers from 1 to {len(tools)}, all, or none.")
        return 1
    servers.tick(state, server.name, {tools[one - 1].name: marks[one - 1] for one in chosen})
    out(f"Sub-agents use {', '.join(tools[one - 1].name for one in chosen) or 'none of them'} without asking you."
        + ("" if len(chosen) == len(tools) else " For any other tool you are asked when the sub-agent edits; one that only reads is refused."))
    return 0


def _numbers(typed: str, most: int) -> list[int] | None:
    """The numbers of `1 3-5`, `all` or `none`, each from 1 to `most`; None when it is anything else."""
    if typed in ("all", "none"):
        return list(range(1, most + 1)) if typed == "all" else []
    chosen: set[int] = set()
    for word in typed.replace(",", " ").split():
        if (match := re.fullmatch(r"(\d{1,4})(?:-(\d{1,4}))?", word)) is None:
            return None
        first, last = int(match[1]), int(match[2] or match[1])
        if not 1 <= first <= last <= most:
            return None
        chosen.update(range(first, last + 1))
    return sorted(chosen) or None


async def _try(state: Path, server: servers.Server) -> tuple[list[Any], Exception | None]:
    from agent_bridge.chat.tools.links import Link, LinkError

    link = Link(server, state)
    try:
        return await link.tools(), None
    except LinkError as exc:
        return [], link.auth.problem if link.auth is not None and link.auth.problem is not None else exc
    finally:
        await link.close()


def _login(state: Path, server: servers.Server, out: Callable[[str], Any], show: Callable[[str], Any] | None) -> int:
    from agent_bridge.chat.tools import signin

    if not server.url:
        out(f"{server.name} is a program on this PC, and signs in by itself if it needs to.")
        return 1
    if sys.platform != "win32":
        raise keys.NoStore
    tools = asyncio.run(signin.login(state, server, say=out, **({"show": show} if show else {})))
    out(f"{server.name} works, with {len(tools)} tools. {FROM_NOW} {_ticking(server)}")
    return 0


def _import(state: Path, environ: Mapping[str, str], out: Callable[[str], Any], ask: Callable[[str], str]) -> int:
    known = list(servers.load(state).values())
    names, added = {one.name.lower() for one in known}, 0
    for agent, title in AGENTS.items():
        for change in servers.theirs(agent, Path.cwd(), environ):
            if change.name.lower() in names or any(servers._same(one, change) for one in known):
                continue
            shown = mcp_edit.masked(change)
            where = shown.url or mcp_edit.shown_words((shown.command or "", *shown.args))
            held = ", ".join(name for name, _ in (*change.env, *change.headers))
            if ask(f"{title} has {change.name}: {where}" + (f", with its {held}" if held else "") + ". Add it to abc? [y/N] "
                   ).strip().lower() not in ("y", "yes"):
                continue
            try:
                known.append(_keep(state, change))
            except (OrchestratorError, keys.KeysError) as exc:
                out(f"Not added: {exc}")
                continue
            names.add(change.name.lower())
            added += 1
    out(f"{added} added; your agents' own settings are as they were. A server you sign in to needs that once for abc: "
        "abc mcp login NAME" if added else "Nothing was added.")
    return 0

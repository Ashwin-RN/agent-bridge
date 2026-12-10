"""`abc`: the agent bridge chat app. Textual is an optional extra, so nothing here imports it at the top."""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import importlib
import os
import shlex
import sys
from collections.abc import Sequence
from typing import Any

INSTALL_HINT = "abc needs the chat extra: run `uv sync --extra chat` in the agent-bridge folder, or `pip install agent-bridge[chat]`."

# Orchestrators by name, loaded only when asked for.
ORCHESTRATORS = {
    "agy": "agent_bridge.chat.agy:AgyOrchestrator",
    "claude": "agent_bridge.chat.claude:ClaudeOrchestrator",
    "codex": "agent_bridge.chat.codex:CodexOrchestrator",
    "nvidia": "agent_bridge.chat.nvidia:NvidiaOrchestrator",
}


DOCTOR_FLAGS = {"--json", "-h", "--help"}  # `abc doctor` takes only these


# `-r` with no id: open the session picker. Never a session id.
PICK = object()


def build_parser() -> argparse.ArgumentParser:
    from agent_bridge import __version__

    parser = argparse.ArgumentParser(prog="abc", description="Chat with an agent through the agent bridge.")
    parser.add_argument("message", nargs="?", help="a message to send as soon as the session is open")
    parser.add_argument("-v", "--version", action="version", version=f"abc {__version__}")
    parser.add_argument("--orchestrator", default="claude", choices=sorted(ORCHESTRATORS), help="the agent to talk to")
    parser.add_argument("--model", help="model to start with")
    parser.add_argument("--effort", help="reasoning effort to start with")
    parser.add_argument("--mode", "--permission-mode", dest="mode", help="permission mode to start in")
    parser.add_argument("-c", "--continue", dest="continue_last", action="store_true", help="reopen the last session")
    parser.add_argument("-r", "--resume", metavar="ID", nargs="?", const=PICK,
                        help="reopen the session with this id; with no id, pick one from a list. "
                             "A word right after -r is read as the id")
    parser.add_argument("--dangerously-skip-permissions", dest="skip_permissions", action="store_true",
                        help="let the agent act without asking")
    parser.add_argument("--chrome", action="store_true", help="let the agent use the browser extension")
    parser.add_argument("--demo", action="store_true", help="play a built-in script instead of a real agent")
    parser.add_argument("-p", "--print", dest="print_mode", action="store_true",
                        help="no screen: send the message (or what is piped in), wait for the run to end, print "
                             "the agent's answer and exit. It lets the agent act without asking unless --mode is "
                             "given; whatever it still asks is refused")
    parser.add_argument("--output-format", choices=("text", "json"), default=None,
                        help="with -p: the answer as text (the default), or one JSON object")
    parser.add_argument("--verbose", action="store_true", help="with -p: one line on stderr for each step")
    return parser


def textual_available() -> bool:
    try:
        import textual  # noqa: F401
    except ImportError:
        return False
    return True


def load_orchestrator(name: str) -> tuple[Any | None, str | None]:
    """The orchestrator object, or None and a one-line reason."""
    target = ORCHESTRATORS.get(name)
    if target is None:
        return None, f"abc: no orchestrator called {name!r}."
    module_name, _, attr = target.partition(":")
    try:
        module = importlib.import_module(module_name)
    except ModuleNotFoundError as exc:
        if exc.name and (exc.name == module_name or module_name.startswith(exc.name + ".")):
            return None, f"abc: the {name} orchestrator is not in this install ({module_name} is missing)."
        raise
    factory = getattr(module, attr, None)
    if factory is None:
        return None, f"abc: {module_name} has no {attr}."
    return factory(**_orchestrator_options(name)), None


def _orchestrator_options(name: str) -> dict[str, Any]:
    """What an orchestrator is built with beyond its defaults. Codex, and NVIDIA's route over Codex, read the
    bridge's stream logs (only read) to show the jobs they start, and agy reads the bridge's database (only read) to
    know the sessions of the bridge's own agy jobs, and Claude Code's those of its Claude jobs (for `-r` with no
    id), so each is told where the bridge keeps them."""
    if name in {"codex", "nvidia", "agy", "claude"}:
        from agent_bridge.config import state_dir_from_env

        return {"bridge_state_dir": state_dir_from_env()}
    return {}


def session_options(args: argparse.Namespace, cwd: str | None = None) -> Any:
    from agent_bridge.chat.contract import SessionOptions

    return SessionOptions(
        cwd=cwd or os.getcwd(),
        model=args.model,
        effort=args.effort,
        mode=args.mode,
        resume=None if args.resume is PICK else args.resume,
        continue_last=args.continue_last,
        skip_permissions=args.skip_permissions,
        chrome=args.chrome,
    )


REOPEN = "To reopen this session: {command}"


def reopen_line(orchestrator: str, session_id: str | None) -> str | None:
    """The line printed after the screen is gone: the command that reopens the session, as it is to be typed, with
    `--orchestrator` only when the session's is not the default. None when there is no session to reopen."""
    if not session_id:
        return None
    parts = ["abc"]
    if orchestrator != build_parser().get_default("orchestrator"):
        parts += ["--orchestrator", orchestrator]
    parts += ["--resume", session_id if session_id.replace("-", "").isalnum() else shlex.quote(session_id)]
    return REOPEN.format(command=" ".join(parts))


def start_asks(args: argparse.Namespace) -> dict[str, Any]:
    """What the screen is asked to do at start beyond the session's options: send a message, open the session
    picker. Empty when neither, so the screen is made as it always was. A blank message is the screen's to drop."""
    asks: dict[str, Any] = {}
    if args.message is not None:
        asks["first_message"] = args.message
    if args.resume is PICK:
        asks["pick_session"] = True
    return asks


def main(argv: Sequence[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["doctor"] and set(argv[1:]) <= DOCTOR_FLAGS:
        # Before the Textual check: doctor runs where abc cannot start. With any other option (`abc doctor -c`), or
        # after `--` (`abc -- doctor`), the word doctor is a message.
        from agent_bridge.chat.doctor import run

        return run(argv[1:])
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.resume is PICK and args.continue_last:
        parser.error("-r with no id and -c (--continue) ask for two different sessions: give one of them")
    if isinstance(args.resume, str) and not args.resume.strip():
        parser.error("-r was given an empty session id: give an id, or -r alone to pick one from a list")
    if not args.print_mode and (args.output_format is not None or args.verbose):
        parser.error("--output-format and --verbose go with -p (--print)")
    if args.print_mode:
        # Before the Textual check: print mode needs no screen.
        if args.resume is PICK:
            parser.error("-p has no screen to pick a session on: give -r ID, or -c for the last one")
        if args.demo:
            parser.error("-p cannot play the demo: its background tasks never end, so the run would wait for ever")
        return print_main(args)
    if not textual_available():
        print(INSTALL_HINT, file=sys.stderr)
        return 1

    options = session_options(args)
    if args.demo:
        from agent_bridge.chat.demo import demo_orchestrator

        orchestrator: Any = demo_orchestrator(options.cwd)
    else:
        orchestrator, problem = load_orchestrator(args.orchestrator)
        if orchestrator is None:
            print(problem, file=sys.stderr)
            return 1

    from agent_bridge.chat.app import ChatApp

    app = ChatApp(orchestrator, options, **start_asks(args))
    app.run()
    if not args.demo:  # the demo plays a script: there is nothing to reopen
        line = reopen_line(args.orchestrator, app.session_to_reopen())
        if line:
            print(line)
    return app.return_code or 0


PRINT_USAGE = 'usage: abc -p "MESSAGE", or pipe the message in: abc -p < message.txt'


def print_main(args: argparse.Namespace) -> int:
    """`abc -p`: one message with no screen (see `printmode`). A message given is sent as it is and stdin is never
    read; with none, piped stdin is the message."""
    from agent_bridge.chat import printmode

    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except Exception:  # noqa: BLE001 - a stream that cannot be reconfigured is written as it is
            pass
    message = args.message
    if message is None and sys.stdin is not None and not sys.stdin.isatty():
        message = printmode.read_piped(sys.stdin)
    if message is None or not message.strip():
        print(PRINT_USAGE, file=sys.stderr)
        return 2
    # Print mode lets the agent act without asking, unless a permission mode is given (owner's decision).
    options = dataclasses.replace(session_options(args), skip_permissions=args.skip_permissions or args.mode is None)
    orchestrator, problem = load_orchestrator(args.orchestrator)
    if orchestrator is None:
        print(problem, file=sys.stderr)
        return 1
    try:
        result = asyncio.run(printmode.run_print(orchestrator, options, message,
                                                 output_format=args.output_format or "text", verbose=args.verbose,
                                                 out=sys.stdout, err=sys.stderr))
    except KeyboardInterrupt:  # a second Ctrl+C while the session was being closed
        return printmode.EXIT_INTERRUPTED
    line = reopen_line(args.orchestrator, result.session_id)
    if line:
        printmode.write_line(sys.stderr, line)
    return result.code


if __name__ == "__main__":
    sys.exit(main())

"""`abc`: the agent bridge chat app. Textual is an optional extra, so nothing here imports it at the top."""

from __future__ import annotations

import argparse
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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="abc", description="Chat with an agent through the agent bridge.")
    parser.add_argument("--orchestrator", default="claude", choices=sorted(ORCHESTRATORS), help="the agent to talk to")
    parser.add_argument("--model", help="model to start with")
    parser.add_argument("--effort", help="reasoning effort to start with")
    parser.add_argument("--mode", help="permission mode to start in")
    parser.add_argument("--continue", dest="continue_last", action="store_true", help="reopen the last session")
    parser.add_argument("--resume", metavar="ID", help="reopen the session with this id")
    parser.add_argument("--dangerously-skip-permissions", dest="skip_permissions", action="store_true",
                        help="let the agent act without asking")
    parser.add_argument("--chrome", action="store_true", help="let the agent use the browser extension")
    parser.add_argument("--demo", action="store_true", help="play a built-in script instead of a real agent")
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
    know the sessions of the bridge's own agy jobs, so each is told where the bridge keeps them."""
    if name in {"codex", "nvidia", "agy"}:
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
        resume=args.resume,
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


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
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

    app = ChatApp(orchestrator, options)
    app.run()
    if not args.demo:  # the demo plays a script: there is nothing to reopen
        line = reopen_line(args.orchestrator, app.session_to_reopen())
        if line:
            print(line)
    return app.return_code or 0


if __name__ == "__main__":
    sys.exit(main())

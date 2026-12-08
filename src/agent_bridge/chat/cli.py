"""`abc`: the agent bridge chat app. Textual is an optional extra, so nothing here imports it at the top."""

from __future__ import annotations

import argparse
import importlib
import os
import sys
from collections.abc import Sequence
from typing import Any

INSTALL_HINT = "abc needs the chat extra: run `uv sync --extra chat` in the agent-bridge folder, or `pip install agent-bridge[chat]`."

# Orchestrators by name, loaded only when asked for.
ORCHESTRATORS = {
    "claude": "agent_bridge.chat.claude:ClaudeOrchestrator",
    "codex": "agent_bridge.chat.codex:CodexOrchestrator",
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
    """What an orchestrator is built with beyond its defaults. Codex reads the bridge's stream logs (only
    reads) to show the jobs it starts, so it is told where the bridge keeps them."""
    if name == "codex":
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
    return app.return_code or 0


if __name__ == "__main__":
    sys.exit(main())

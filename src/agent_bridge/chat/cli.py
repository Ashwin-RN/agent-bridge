"""`abc`: the Agent Bridge Console, the bridge's chat app. Textual is an optional extra, so nothing here imports it at the top."""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import importlib
import os
import shlex
import sys
import threading
from collections.abc import Sequence
from typing import Any

INSTALL_HINT = ("abc needs the chat extra: run abc's one-line install again "
                "(https://github.com/Ashwin-RN/agent-bridge/blob/main/docs/install.md#install-abc-with-one-line), "
                'or `uv tool install --force --python 3.12 "agent-bridge[chat] @ '
                'git+https://github.com/Ashwin-RN/agent-bridge"` (newest package versions; the one-line install '
                "takes the tested ones from constraints.txt).")

# Orchestrators by name, loaded only when asked for.
ORCHESTRATORS = {
    "agy": "agent_bridge.chat.agy:AgyOrchestrator",
    "claude": "agent_bridge.chat.claude:ClaudeOrchestrator",
    "codex": "agent_bridge.chat.codex:CodexOrchestrator",
    "nvidia": "agent_bridge.chat.nvidia:NvidiaOrchestrator",
}


DEFAULT_AGENT = "claude"  # the agent with no --orchestrator and no default agent saved

DOCTOR_FLAGS = {"--json", "-h", "--help"}  # `abc doctor` takes only these
MIGRATE_FLAGS = {"--apply", "-h", "--help"}  # `abc migrate` takes only these

# Settings (see `settings.py`). The start takes each of agent, model, effort and mode from its flag, else from the
# settings file, else abc's own default; the screen takes a saved mode, print mode never does.
UNKNOWN_DEFAULT = "abc has no agent called {name!r}, the default agent saved in {path}. It starts {agent}."
RETRY_NOTICE = "The session did not start with the saved {values}, so abc started it without them. /config changes them."
RETRY_ERROR = "The first start ended with: {error}"
SAVED_AGENT = ("abc started {agent} because it is the default agent saved in {path}. --orchestrator NAME starts "
               "another agent for one start; /config changes the default.")
PRINT_SAVED = ("abc: this start used the saved {values} from {path}. Give --model or --effort to start with others, "
               "or change the saved ones with /config on the screen.")


# `-r` with no id: open the session picker. Never a session id.
PICK = object()

# The small start of Claude Code (`claude.py`): the words `--claude-with` takes, each of `settings.CLAUDE_SWITCHES`,
# `all` for Claude Code as it starts by itself, and `none` for the whole small start whatever the file says.
CLAUDE_NONE = "none"
CLAUDE_WITH_HELP = ("Claude Code only, for this start: the parts abc leaves out of its start to put back, as a comma "
                    "list of {parts}; {all} starts it as it starts by itself, {none} leaves them all out. In place "
                    "of the claude_start setting")


def claude_with(text: str) -> frozenset[str]:
    """`--claude-with`'s comma list, as a set of its words. An empty list or a word it does not take is refused."""
    from agent_bridge.chat.settings import CLAUDE_ALL, CLAUDE_SWITCHES

    words = frozenset(word.strip().lower() for word in text.split(","))
    known = {*CLAUDE_SWITCHES, CLAUDE_ALL, CLAUDE_NONE}
    if not words <= known:
        raise argparse.ArgumentTypeError(f"{text!r}: give a comma list of {', '.join(sorted(known))}")
    return words


CODEX_RESULTS_HELP = ("Codex only, for this start: {short} saves a big command result under abc's state folder and "
                      "gives the model a short version, {whole} gives it whole. In place of the codex_results setting "
                      "(default {short})")
CLAUDE_RESULTS_HELP = ("Claude Code only, for this start: {short} saves a big shell result under abc's state folder and "
                       "gives the model a short version, {whole} gives it whole. In place of the claude_results "
                       "setting (default {short})")
TOOLS_HELP = ("{route} only, for this start: {on} gives the session abc's tool server, a trial (inspect and recall), "
              "{off} sends nothing of it. In place of the {key} setting (default {off})")
TRACING_HELP = ("for this start: {on} keeps abc's own record of what the session uses (counts only, on this PC, once "
                "`abc migrate --apply` has made its table), {off} records nothing new. In place of the tracing "
                "setting (default {on})")


def build_parser() -> argparse.ArgumentParser:
    from agent_bridge import __version__
    from agent_bridge.chat.settings import (CLAUDE_ALL, CLAUDE_RESULTS, CLAUDE_SWITCHES, CODEX_RESULTS, TOOLS_SWITCH,
                                            TRACING)

    parser = argparse.ArgumentParser(prog="abc", description="Agent Bridge Console: chat with an agent through the agent bridge.",
                                     epilog="To check what abc needs: abc doctor. It writes nothing itself (Codex, "
                                            "asked for its version and sign-in, keeps its own helper files under its "
                                            "home, as any codex command does).")
    parser.add_argument("message", nargs="?", help="a message to send as soon as the session is open")
    parser.add_argument("-v", "--version", action="version", version=f"abc {__version__}")
    parser.add_argument("--orchestrator", default=None, choices=sorted(ORCHESTRATORS),
                        help=f"the agent to talk to (else the default agent saved with /config, else {DEFAULT_AGENT})")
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
    parser.add_argument("--claude-with", metavar="PARTS", type=claude_with, default=None,
                        help=CLAUDE_WITH_HELP.format(parts=", ".join(CLAUDE_SWITCHES), all=CLAUDE_ALL,
                                                     none=CLAUDE_NONE))
    parser.add_argument("--codex-results", choices=CODEX_RESULTS, default=None,
                        help=CODEX_RESULTS_HELP.format(short=CODEX_RESULTS[0], whole=CODEX_RESULTS[1]))
    parser.add_argument("--claude-results", choices=CLAUDE_RESULTS, default=None,
                        help=CLAUDE_RESULTS_HELP.format(short=CLAUDE_RESULTS[0], whole=CLAUDE_RESULTS[1]))
    for route, flag in (("Claude Code", "--claude-tools"), ("Codex", "--codex-tools")):
        parser.add_argument(flag, choices=TOOLS_SWITCH, default=None,
                            help=TOOLS_HELP.format(route=route, on=TOOLS_SWITCH[0], off=TOOLS_SWITCH[1],
                                                   key=flag.removeprefix("--").replace("-", "_")))
    parser.add_argument("--tracing", choices=TRACING, default=None,
                        help=TRACING_HELP.format(on=TRACING[0], off=TRACING[1]))
    parser.add_argument("--demo", action="store_true", help="play a built-in script instead of a real agent")
    parser.add_argument("-p", "--print", dest="print_mode", action="store_true",
                        help="no screen: send the message (or what is piped in), wait for the run to end, print "
                             "the agent's answer and exit. On claude and agy it lets the agent act without asking "
                             "unless --mode is given; codex and nvidia start in their own default (workspace: "
                             "nothing asked, work held to the project folder). Whatever is still asked is refused")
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


def claude_left_out(args: argparse.Namespace, saved: Any) -> frozenset[str]:
    """The parts of Claude Code's start that abc leaves out (the small start, `claude.py`): every part, less those
    turned back on by `--claude-with`, else by the settings file's `claude_start`. The flag, when given, decides on its
    own, as every flag does. `all` puts every part back. The sub-agent adviser word counts as a part here: left out,
    abc asks each sub-agent not to consult the adviser."""
    from agent_bridge.chat.settings import CLAUDE_ALL, CLAUDE_SWITCHES

    given = getattr(args, "claude_with", None)
    on = given if given is not None else {key for key, value in saved.claude_start.items() if value}
    if CLAUDE_ALL in on:
        return frozenset()
    return frozenset(part for part in CLAUDE_SWITCHES if part not in on)


def short_results(args: argparse.Namespace, saved: Any) -> bool:
    """Whether abc's Codex sessions shorten big command results (`big_results.py`): `--codex-results` when given,
    else the settings file's `codex_results`, else abc's default, the first of `settings.CODEX_RESULTS`."""
    from agent_bridge.chat.settings import CODEX_RESULTS

    chosen = getattr(args, "codex_results", None) or saved.codex_results or CODEX_RESULTS[0]
    return chosen == CODEX_RESULTS[0]


def _claude_own(flag: str | None, saved_value: str | None, on: str, args: argparse.Namespace, saved: Any) -> bool:
    """Whether one of abc's own additions to Claude Code's start (the big-results hook) is on: its own
    flag when given; else off when `--claude-with` names `all`; else its own setting; else off when the settings
    file's `claude_start` puts `all` back (Claude Code as it starts by itself); else on, abc's default."""
    from agent_bridge.chat.settings import CLAUDE_ALL

    if flag is not None:
        return flag == on
    given = getattr(args, "claude_with", None)
    if given is not None and CLAUDE_ALL in given:
        return False
    if saved_value is not None:
        return saved_value == on
    return not (given is None and saved.claude_start.get(CLAUDE_ALL))


def claude_short_results(args: argparse.Namespace, saved: Any) -> bool:
    """Whether abc's Claude Code sessions shorten big shell results (`big_results.claude_answer`): `--claude-results`,
    else `all` on the command line, else the settings file's `claude_results`, else its `all`, else abc's default."""
    from agent_bridge.chat.settings import CLAUDE_RESULTS

    return _claude_own(getattr(args, "claude_results", None), saved.claude_results, CLAUDE_RESULTS[0], args, saved)


def tools_routes(args: argparse.Namespace, saved: Any) -> frozenset[str]:
    """The routes whose sessions are given abc's tool server (`toolsvc/launch.py`), a trial: on Claude Code by
    `--claude-tools`, else the settings file's `claude_tools`; on Codex by `--codex-tools`, else `codex_tools`; else
    abc's default, off."""
    from agent_bridge.chat.settings import TOOLS_SWITCH

    on, off = TOOLS_SWITCH
    routes = set()
    if (getattr(args, "claude_tools", None) or saved.claude_tools or off) == on:
        routes.add("claude")
    if (getattr(args, "codex_tools", None) or saved.codex_tools or off) == on:
        routes.add("codex")
    return frozenset(routes)


def tracing_on(args: argparse.Namespace, saved: Any) -> bool:
    """Whether abc keeps its own record (`trace.py`) for this start: `--tracing`, else the settings file's
    `tracing`, else abc's default, on."""
    from agent_bridge.chat.settings import TRACING

    return (getattr(args, "tracing", None) or saved.tracing or TRACING[0]) == TRACING[0]


def session_options(args: argparse.Namespace, cwd: str | None = None, saved: Any = None) -> Any:
    """The session's options from the flags. With `saved` (the settings file), also what only the file and abc's own
    defaults decide beside the flags: which parts of Claude Code's start are left out, whether big command results
    are shortened on Codex and on Claude Code, and which routes are given abc's tool server."""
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
        left_out=claude_left_out(args, saved) if saved is not None else frozenset(),
        short_results=short_results(args, saved) if saved is not None else False,
        claude_short_results=claude_short_results(args, saved) if saved is not None else False,
        tools_routes=tools_routes(args, saved) if saved is not None else frozenset(),
        tracing=tracing_on(args, saved) if saved is not None else True,
    )


REOPEN = "To reopen this session: {command}"


def reopen_line(orchestrator: str, session_id: str | None, *, default_saved: bool = False) -> str | None:
    """The line printed after the screen is gone: the command that reopens the session, as it is to be typed, with
    `--orchestrator` when the session's is not the built-in default, and always when a default agent is saved (the
    saved one may change before the line is used). None when there is no session to reopen."""
    if not session_id:
        return None
    parts = ["abc"]
    if default_saved or orchestrator != DEFAULT_AGENT:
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


def load_saved() -> Any:
    """abc's settings file (`settings.py`), read once at start. Never raises."""
    from agent_bridge.chat import settings

    return settings.load_settings(settings.default_settings_path())


def pick_agent(args: argparse.Namespace, saved: Any) -> tuple[str, str | None]:
    """The agent to start: `--orchestrator`, else the saved default agent when it names one abc has, else the built-in
    default. With a line when a saved default names no agent abc has."""
    if args.orchestrator is not None:
        return args.orchestrator, None
    name = saved.default_agent
    if name is None:
        return DEFAULT_AGENT, None
    if name in ORCHESTRATORS:
        return name, None
    return DEFAULT_AGENT, UNKNOWN_DEFAULT.format(name=name, path=saved.path, agent=DEFAULT_AGENT)


def saved_start(args: argparse.Namespace, saved: Any, agent: str, *, mode: bool) -> dict[str, str]:
    """The saved values the start uses: the agent's saved model and effort (for a new session), and with `mode` its
    saved mode, each only where no flag gives one. A flag always wins."""
    entry = saved.agent(agent)
    # A session that is reopened (--resume ID, --continue) goes on with the model and effort it had, as one opened
    # with /resume does: the saved ones are for a new session. The mode is the window's, so the saved one still
    # counts. With the picker (-r alone) no session is chosen yet: the screen drops them when one is picked.
    reopening = (args.resume is not None and args.resume is not PICK) or args.continue_last
    keys = (() if reopening else ("model", "effort")) + (("mode",) if mode else ())
    return {key: entry[key] for key in keys if key in entry and getattr(args, key) is None}


def saved_words(used: dict[str, str]) -> str:
    """The saved values a start used, in words: "model big, effort high and mode plan"."""
    parts = [f"{key} {value}" for key, value in used.items()]
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]


def saved_agent_line(args: argparse.Namespace, saved: Any, agent: str) -> str | None:
    """The line for a start that fails when the agent came from the settings file. abc does not start another
    agent in its place: the user chose this one, and another may run on another account."""
    if args.orchestrator is None and saved.default_agent == agent:
        return SAVED_AGENT.format(agent=agent, path=saved.path)
    return None


def session_trace(orchestrator: Any, agent: str, options: Any) -> Any:
    """abc's own record of the session (`trace.py`), attached to its route, when tracing is on (the `tracing`
    setting, and its migration applied: `abc migrate`); None otherwise, and then nothing is counted or written."""
    if not getattr(options, "tracing", True):
        return None
    try:
        from agent_bridge.chat import trace
        from agent_bridge.config import state_dir_from_env

        session = trace.SessionTrace.open(state_dir_from_env(), route=agent, options=options)
        if session is not None:
            session.attach(orchestrator)
        return session
    except Exception:  # noqa: BLE001 - no record is ever a reason not to start
        return None


def trace_off_line(options: Any = None) -> str | None:
    """The /usage line that says why abc's own record is not recording (`trace.off_line`): turned off by the
    `tracing` setting or `--tracing`, else no table."""
    try:
        from agent_bridge.chat import trace
        from agent_bridge.config import state_dir_from_env

        if not getattr(options, "tracing", True):
            return trace.OFF_SETTING_USAGE
        return trace.off_line(state_dir_from_env())
    except Exception:  # noqa: BLE001
        return None


def _screen(orchestrator: Any, options: Any, asks: dict[str, Any], saved: Any, notices: list[str],
            used: dict[str, str], *, failed_note: str | None = None, hold_message: bool = False) -> Any:
    """The screen, with the settings handed to it. They go on as attributes after it is made, not as arguments:
    the screen takes them either way, and a stand-in for it in a test takes only the start-up asks."""
    from agent_bridge.chat.app import ChatApp

    app = ChatApp(orchestrator, options, **asks)
    app.settings = saved
    app.agent_names = tuple(sorted(ORCHESTRATORS))
    app.start_notices = tuple(notices)
    app.saved_start = dict(used)
    app.failed_start_note = failed_note
    app.hold_first_message = hold_message
    return app


def main(argv: Sequence[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    # A relative state folder is made absolute once, here: abc, its tool server and a hook run in the session's
    # folder then all use the same one.
    from agent_bridge.toolsvc.launch import absolute_state

    absolute_state(os.environ)  # type: ignore[arg-type]
    if argv[:1] == ["doctor"] and set(argv[1:]) <= DOCTOR_FLAGS:
        # Before the Textual check: doctor runs where abc cannot start. With any other option (`abc doctor -c`), or
        # after `--` (`abc -- doctor`), the word doctor is a message.
        from agent_bridge.chat.doctor import run

        return run(argv[1:])
    if argv[:1] == ["migrate"] and set(argv[1:]) <= MIGRATE_FLAGS:
        # As doctor: before the Textual check, and with any other option the word is a message.
        from agent_bridge.chat.trace import migrate_main

        return migrate_main(argv[1:])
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
        if args.message == "doctor" and not ("--" in argv and "doctor" in argv[argv.index("--") + 1:]):
            parser.error("abc doctor takes no -p, and -p would send the word doctor to the agent: to send the word "
                         "doctor, put -- before it (abc -p -- doctor)")
        return print_main(args)
    if not textual_available():
        print(INSTALL_HINT, file=sys.stderr)
        return 1

    saved = load_saved()
    notices = [saved.problem] if saved.problem else []  # shown on stderr now, and on the screen once it is ready
    agent, unknown = pick_agent(args, saved)
    if unknown:
        notices.append(unknown)
    for line in notices:
        print(line, file=sys.stderr)
    used = {} if args.demo else saved_start(args, saved, agent, mode=True)  # passed as the flags would be
    failed_note = None if args.demo else saved_agent_line(args, saved, agent)
    options = dataclasses.replace(session_options(args, saved=saved), **used)
    if args.demo:
        from agent_bridge.chat.demo import demo_orchestrator

        orchestrator: Any = demo_orchestrator(options.cwd)
    else:
        orchestrator, problem = load_orchestrator(agent)
        if orchestrator is None:
            print(problem, file=sys.stderr)
            if failed_note:
                print(failed_note, file=sys.stderr)
            return 1

    app = _screen(orchestrator, options, start_asks(args), saved, notices, used, failed_note=failed_note)
    if not args.demo:
        app.trace = session_trace(orchestrator, agent, options)
        app.trace_off = trace_off_line(options) if app.trace is None else None
    app.run()
    if used and getattr(app, "start_failed", False):
        # The session ended before it was ready, and its start used saved values: one fresh start without them, on a
        # fresh screen. Flags stay as they were given, and a message given goes to that screen.
        orchestrator, problem = load_orchestrator(agent)
        if orchestrator is None:
            print(problem, file=sys.stderr)
            return 1
        options = dataclasses.replace(getattr(app, "options", options), model=args.model, effort=args.effort,
                                      mode=args.mode)
        asks = start_asks(args)
        picked = bool(options.resume) and bool(asks.pop("pick_session", None))  # picked on the first screen: reopened
        # What the first screen still had of the saved values: it drops the model and effort when a session is picked.
        retry = RETRY_NOTICE.format(values=saved_words(getattr(app, "saved_start", None) or used))
        error = getattr(app, "start_error", None)
        if error:
            retry += " " + RETRY_ERROR.format(error=error)
        # A message given with `-r` is never sent into a session the user has only picked: it stays in the box.
        app = _screen(orchestrator, options, asks, saved, [*notices, retry], {}, failed_note=failed_note,
                      hold_message=picked)
        app.trace = session_trace(orchestrator, agent, options)
        app.trace_off = trace_off_line(options) if app.trace is None else None
        app.run()
    if not args.demo:  # the demo plays a script: there is nothing to reopen
        line = reopen_line(agent, app.session_to_reopen(), default_saved=saved.default_agent is not None)
        if line:
            print(line)
    return app.return_code or 0


PRINT_USAGE = 'usage: abc -p "MESSAGE", or pipe the message in: abc -p < message.txt'
STDIN_WAIT = "abc: waiting for the message on stdin (give it as an argument, or close the input)"
STDIN_WAIT_SECONDS = 2.0  # a read of stdin still going after this long gets the line above
# The routes on which -p lets the agent act without asking when no --mode is given (owner's decision). Codex and
# NVIDIA keep their own default, workspace: they ask nothing and their work is held to the project folder.
SKIP_BY_DEFAULT = frozenset({"claude", "agy"})


def read_stdin_message(stdin: Any) -> str:
    """The message piped in on stdin. A read still going after `STDIN_WAIT_SECONDS` (a stdin left open) gets one
    line on stderr saying what abc waits for."""
    from agent_bridge.chat import printmode

    timer = threading.Timer(STDIN_WAIT_SECONDS, lambda: printmode.write_line(sys.stderr, STDIN_WAIT))
    timer.daemon = True
    timer.start()
    try:
        return printmode.read_piped(stdin)
    finally:
        timer.cancel()


def print_main(args: argparse.Namespace) -> int:
    """`abc -p`: one message with no screen (see `printmode`). A message given is sent as it is and stdin is never
    read; with none, piped stdin is the message."""
    from agent_bridge.chat import printmode

    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except Exception:  # noqa: BLE001 - a stream that cannot be reconfigured is written as it is
            pass
    try:
        with printmode.CtrlC() as ctrl_c:
            return _print_run(args, ctrl_c)
    except KeyboardInterrupt:  # a press before the run took it (the handler set, the message read, the route loaded)
        return printmode.EXIT_INTERRUPTED


def _print_run(args: argparse.Namespace, ctrl_c: Any) -> int:
    from agent_bridge.chat import printmode

    message = args.message
    if message is None and sys.stdin is not None and not sys.stdin.isatty():
        message = read_stdin_message(sys.stdin)
    if message is None or not message.strip():
        print(PRINT_USAGE, file=sys.stderr)
        return 2
    saved = load_saved()
    agent, unknown = pick_agent(args, saved)
    for problem_line in (saved.problem, unknown):
        if problem_line:
            printmode.write_line(sys.stderr, problem_line)
    # On Claude Code and agy print mode lets the agent act without asking, unless a permission mode is given (owner's
    # decision); Codex and NVIDIA start in their own default. It keys on the flag only: print mode never takes a saved
    # mode, and takes the saved model and effort where no flag gives them.
    skip = args.skip_permissions or (args.mode is None and agent in SKIP_BY_DEFAULT)
    used = saved_start(args, saved, agent, mode=False)
    options = dataclasses.replace(session_options(args, saved=saved), skip_permissions=skip, **used)
    orchestrator, problem = load_orchestrator(agent)
    if orchestrator is None:
        print(problem, file=sys.stderr)
        return 1
    trace = session_trace(orchestrator, agent, options)
    result = asyncio.run(printmode.run_print(orchestrator, options, message,
                                             output_format=args.output_format or "text", verbose=args.verbose,
                                             out=sys.stdout, err=sys.stderr, ctrl_c=ctrl_c,
                                             **({"trace": trace} if trace is not None else {})))
    if used and result.start_refused:  # print mode never starts again: it says which saved values the start used
        printmode.write_line(sys.stderr, PRINT_SAVED.format(values=saved_words(used), path=saved.path))
    note = saved_agent_line(args, saved, agent)
    if note and result.start_refused:
        printmode.write_line(sys.stderr, note)
    line = reopen_line(agent, result.session_id, default_saved=saved.default_agent is not None)
    if line:
        printmode.write_line(sys.stderr, line)
    return result.code


if __name__ == "__main__":
    sys.exit(main())

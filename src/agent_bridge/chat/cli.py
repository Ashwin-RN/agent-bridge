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
from collections.abc import Mapping, Sequence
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
# The work record's two commands (`record_cli.py`): the word first is always the command, whatever follows it (a
# model's question is free text, and starting the screen from a model's shell would hang it). `abc -- recall` sends
# the word as a message.
RECORD_COMMANDS = ("recall", "record")

# Settings (see `settings.py`). The start takes each of agent, model, effort and mode from its flag, else from the
# settings file, else abc's own default; the screen takes a saved mode, print mode never does.
UNKNOWN_DEFAULT = "abc has no agent called {name!r}, the default agent saved in {path}. It starts {agent}."
RETRY_NOTICE = "The session did not start with the saved {values}, so abc started it without them. /config changes them."
RETRY_ERROR = "The first start ended with: {error}"
SAVED_AGENT = ("abc started {agent} because it is the default agent saved in {path}. --orchestrator NAME starts "
               "another agent for one start; /config changes the default.")
PRINT_SAVED = ("abc: this start used the saved {values} from {path}. Give --model or --effort to start with others, "
               "or change the saved ones with /config on the screen.")
# A start that fails. The user chose the agent: abc goes back to them (`OTHER_AGENTS` on the terminal, the model picker
# in the window). Nobody chose: abc starts the next best agent (`fallback_order`) and says so in one line.
OTHER_AGENTS = "abc also has {names}: --orchestrator NAME starts one of them."
NOT_STARTED = "{agent} did not start"
FALLBACK = "{failed}. abc started {agent} instead, {why}.{held}{extra} {pick}"
PICK_IN_WINDOW = "/model picks another."
PICK_IN_PRINT = "--orchestrator NAME picks another."
FALLBACK_RANKED = "the next best agent by the public scores and what is left of each plan"
FALLBACK_LISTED = "the next agent abc has (no plan list or public score ranks the others yet)"
FALLBACK_HELD = " Your message is in the prompt box, not sent."
PRINT_OWN_MODE = (" {agent} runs in its own default mode, workspace (it asks nothing, and its work is held to the "
                  "project folder), where {before} would have acted without asking.")
NONE_STARTED = "abc: no agent started."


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
RECORD_HELP = ("for this start: {on} keeps abc's work record of what this conversation works out (on this PC, once "
               "`abc migrate --apply` has made record.db; models read it with `abc recall`), {off} writes nothing "
               "new. In place of the record setting (default {on})")
RECORD_SHARE_HELP = ("for this start: {on} lets the sub-agents of a conversation look its work record up with abc recall "
                     "(and tells Claude Code's own sub-agents how), {off} tells no sub-agent and gives a sub-agent's "
                     "abc recall nothing. In place of the record_share setting (default {on})")
CARRY_ON_HELP = ("start a new session that carries on a conversation of the work record (its id or a session's id, "
                 "as abc record lists them; with no id, the one last used in this folder), on the agent, model and "
                 "effort given. Your first message goes with a short handover from the record")
FRESH_START_HELP = ("Claude Code only, for this start: {on} lets abc start a long conversation's session again, after a "
                    "gap of an hour or more, from a short handover it writes from the work record; {warm} does so "
                    "in a long conversation with no gap as well; {off} never does. In place of the fresh_start "
                    "setting (default {on})")


def build_parser() -> argparse.ArgumentParser:
    from agent_bridge import __version__
    from agent_bridge.chat.settings import (CLAUDE_ALL, CLAUDE_RESULTS, CLAUDE_SWITCHES, CODEX_RESULTS, FRESH_START,
                                            RECORD, RECORD_SHARE, TOOLS_SWITCH, TRACING)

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
    parser.add_argument("--record", choices=RECORD, default=None,
                        help=RECORD_HELP.format(on=RECORD[0], off=RECORD[1]))
    parser.add_argument("--fresh-start", choices=FRESH_START, default=None,
                        help=FRESH_START_HELP.format(on=FRESH_START[0], off=FRESH_START[1], warm=FRESH_START[2]))
    parser.add_argument("--record-share", choices=RECORD_SHARE, default=None,
                        help=RECORD_SHARE_HELP.format(on=RECORD_SHARE[0], off=RECORD_SHARE[1]))
    parser.add_argument("--carry-on", metavar="ID", nargs="?", const="", default=None, help=CARRY_ON_HELP)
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

        options: dict[str, Any] = {"bridge_state_dir": state_dir_from_env()}
        if name == "codex":
            handed = codex_bridge_env(os.environ)
            if handed:
                options["bridge_env"] = handed
        if name == "nvidia":
            options["list_models"] = True  # the picker offers what the key's endpoint lists, not only the model set
        return options
    return {}


HANDED_WITH_STATE = ("AGENT_BRIDGE_AGY_BIN", "AGENT_BRIDGE_CODEX_BIN", "AGENT_BRIDGE_CLAUDE_BIN",
                     "AGENT_BRIDGE_NVIDIA_CODEX_HOME")


def codex_bridge_env(environ: Mapping[str, str]) -> dict[str, str]:
    """What abc hands the bridge server Codex starts when abc itself was given a state folder
    (`AGENT_BRIDGE_STATE_DIR`): that folder, and where the bridge is to find its CLIs when those are named too.
    Codex gives its MCP servers only the variables its config names, so without this the bridge would open the
    usual folder while abc reads the one it was given. With no state folder given, nothing: Codex starts the bridge
    as its own config says."""
    state = (environ.get("AGENT_BRIDGE_STATE_DIR") or "").strip()
    if not state:
        return {}
    handed = {"AGENT_BRIDGE_STATE_DIR": state}
    handed.update({name: environ[name] for name in HANDED_WITH_STATE if (environ.get(name) or "").strip()})
    return handed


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


def record_on(args: argparse.Namespace, saved: Any) -> bool:
    """Whether abc writes its work record (`record.py`) for this start: `--record`, else the settings file's
    `record`, else abc's default, on. Off when the file's `record` could not be read (`Settings.record_unknown`): the
    owner may have turned it off."""
    from agent_bridge.chat.settings import RECORD

    if getattr(args, "record", None):
        return args.record == RECORD[0]
    if getattr(saved, "record_unknown", False):
        return False
    return (getattr(saved, "record", None) or RECORD[0]) == RECORD[0]


def fresh_start_on(args: argparse.Namespace, saved: Any) -> bool:
    """Whether abc may start a long Claude Code conversation's session again from a handover (`handover.py`) for
    this start: `--fresh-start`, else the settings file's `fresh_start`, else abc's default, on."""
    from agent_bridge.chat.settings import FRESH_START

    return fresh_start_value(args, saved) != FRESH_START[1]


def fresh_start_value(args: argparse.Namespace, saved: Any) -> str:
    """The `fresh_start` value in force for this start, one of `settings.FRESH_START`."""
    from agent_bridge.chat.settings import FRESH_START

    return getattr(args, "fresh_start", None) or getattr(saved, "fresh_start", None) or FRESH_START[0]


RECORD_UNKNOWN = ("The work record is off for this start: its setting in the settings file could not be read. Fix "
                  "the file, or start with --record on.")


def record_share_on(args: argparse.Namespace, saved: Any) -> bool:
    """Whether the work record is shared with the sub-agents of this start's conversation: `--record-share`, else the
    settings file's `record_share`, else abc's default, on. Off with the record off, and off when the file's
    `record_share` could not be read (`Settings.record_share_unknown`: an unknown value, or a file that cannot be
    read), unless `--record-share on` is given: then nothing goes to sub-agents, no line, no hook, no filing."""
    from agent_bridge.chat.settings import RECORD_SHARE

    if not record_on(args, saved):
        return False
    if getattr(args, "record_share", None):
        return args.record_share == RECORD_SHARE[0]
    if getattr(saved, "record_share_unknown", False):
        return False
    return (getattr(saved, "record_share", None) or RECORD_SHARE[0]) == RECORD_SHARE[0]


def carry_on(args: argparse.Namespace, options: Any, agent: str) -> Any:
    """The conversation `--carry-on` asks for (`carry.Carry`), or None without the flag. Raises `carry.Refused` with
    the line to show when it cannot be carried on; then nothing is started."""
    if getattr(args, "carry_on", None) is None:
        return None
    from agent_bridge.chat import carry
    from agent_bridge.config import state_dir_from_env

    if options.resume or options.continue_last or args.resume is PICK:
        raise carry.Refused(carry.WITH_RESUME)
    return carry.resolve(state_dir_from_env(), args.carry_on or None, options.cwd, agent,
                         record_on=bool(options.record), model=options.model)


def record_notice(args: argparse.Namespace, saved: Any) -> str | None:
    """The line that says the work record is off because its setting could not be read; None when that is not so, or
    there is no record to write."""
    if getattr(args, "record", None) or not getattr(saved, "record_unknown", False):
        return None
    try:
        from agent_bridge.chat import record
        from agent_bridge.config import state_dir_from_env

        return RECORD_UNKNOWN if record.recording(state_dir_from_env()) else None
    except Exception:  # noqa: BLE001
        return None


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
        record=record_on(args, saved) if saved is not None else True,
        fresh_start=fresh_start_on(args, saved),
        fresh_start_warm=fresh_start_value(args, saved) == "warm",
        record_share=record_share_on(args, saved) if saved is not None else True,
        guess=saved is not None and not getattr(args, "print_mode", False) and getattr(saved, "guess", None) != "off",
        guess_nvidia=(saved is not None and not getattr(args, "print_mode", False)
                      and getattr(saved, "guess_nvidia", None) == "on"),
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
    if getattr(args, "switched", False) and args.model is not None:
        # A model picked in the window before (`model_grid.Move`) came with its level, or with none for a model that
        # offers none: the saved level was for the saved model.
        keys = tuple(key for key in keys if key != "effort")
    return {key: entry[key] for key in keys if key in entry and getattr(args, key) is None}


def saved_words(used: dict[str, str]) -> str:
    """The saved values a start used, in words: "model big, effort high and mode plan"."""
    parts = [f"{key} {value}" for key, value in used.items()]
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]


def agent_chosen(args: argparse.Namespace, saved: Any) -> bool:
    """Whether the user chose the agent of this start, so that a start that fails goes back to them: named with
    `--orchestrator` (a pick in the model picker starts the next window that way too), or the default agent saved in
    the settings file. A start tied to one agent counts as chosen as well: a session to reopen (`-r`, `-c`), a
    conversation carried on (`--carry-on`), and a model, effort or mode typed, which are that agent's. Otherwise the
    agent is abc's own default, and a start that fails goes on to the next best agent."""
    return (args.orchestrator is not None or saved.default_agent in ORCHESTRATORS or args.resume is not None
            or bool(args.continue_last) or getattr(args, "carry_on", None) is not None
            or any(getattr(args, key, None) is not None for key in ("model", "effort", "mode")))


def other_agents_line(agent: str) -> str | None:
    """The line that names the agents abc has besides `agent`, and how to start one; None when it has no other."""
    names = [name for name in ORCHESTRATORS if name != agent]
    if not names:
        return None
    return OTHER_AGENTS.format(names=names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1])


def plan_pools(state_dir: Any) -> dict[str, Any]:
    """The plans' last quota readings the bridge kept (`quota_cache` in `bridge.db`), as the quota view's entries by
    pool. Read only, with no side file made (`trace._open_ro`); empty when there are none or they cannot be read."""
    import json

    from agent_bridge.chat import trace
    from agent_bridge.quota import build_quota_view

    readings: dict[str, Any] = {}
    try:
        conn = trace._open_ro(state_dir)
        if conn is None:
            return {}
        try:
            for backend, raw in conn.execute("SELECT backend, payload_json FROM quota_cache"):
                payload = json.loads(raw) if raw else None
                if isinstance(payload, dict):
                    readings[str(backend)] = payload
        finally:
            conn.close()
        return {entry["pool"]: entry for entry in build_quota_view(readings)["pools"]}
    except Exception:  # noqa: BLE001 - a reading only weighs the order
        return {}


def fallback_order(tried: Sequence[str]) -> list[tuple[str, str]]:
    """The agents to start in turn when abc's default agent did not start and nobody chose it: each with why, ranked as
    the bridge ranks models for a job (`pick.ranked`: a build job of normal size, by the public scores and what is left
    of each plan); those it ranks none of after, in `ORCHESTRATORS` order. An agent set up to bill by use
    (`paid.refusal`) is never started unasked. Any other failure here gives `ORCHESTRATORS` order."""
    others = [name for name in ORCHESTRATORS if name not in tried]
    try:
        from agent_bridge import paid, pick
        from agent_bridge.config import Settings, classify_quota_pool

        settings = Settings.from_env()
    except Exception:  # noqa: BLE001 - never a reason not to try the others
        return [(name, FALLBACK_LISTED) for name in others]
    try:
        others = [name for name in others if paid.refusal(pick.AGENTS.get(name, name), settings) is None]
    except Exception:  # noqa: BLE001 - not known: not started unasked
        return []
    try:
        order = pick.ranked(pick.candidates(settings.state_dir), others, plan_pools(settings.state_dir),
                            pool_of=classify_quota_pool)
    except Exception:  # noqa: BLE001
        return [(name, FALLBACK_LISTED) for name in others]
    return [(name, FALLBACK_RANKED if chosen is not None else FALLBACK_LISTED) for name, chosen in order]


def failed_words(failed: Sequence[tuple[str, str | None]]) -> str:
    """The agents that did not start, each with its error when one was given: "claude did not start: not signed in"."""
    return "; ".join(NOT_STARTED.format(agent=name) + (f": {error.strip().rstrip('.')}" if error and error.strip()
                                                       else "") for name, error in failed)


def fallback_notice(failed: Sequence[tuple[str, str | None]], agent: str, why: str, *, held: bool = False,
                    extra: str = "", pick: str = PICK_IN_WINDOW) -> str:
    """The one line a start on the next best agent opens with: which agents did not start and why, which one abc
    started instead and why, what else the start changed (`extra`), and how to pick another."""
    return FALLBACK.format(failed=failed_words(failed), agent=agent, why=why, held=FALLBACK_HELD if held else "",
                           extra=extra, pick=pick)


def _problem_words(problem: str | None) -> str | None:
    """A load problem as a reason in a line of its own: without its `abc: `."""
    return problem.removeprefix("abc: ") if problem else problem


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


def session_record(orchestrator: Any, agent: str, options: Any) -> Any:
    """abc's work record of the session (`record.py`), when it is on (the `record` setting, and `record.db` made by
    `abc migrate --apply`) and the route is one it covers; None otherwise, and then nothing is written. A route that
    learns a reopened session's folder late (agy's `known_folder`) is asked for it, so the session is filed only
    under its real folder."""
    if not getattr(options, "record", True):
        return None
    try:
        from agent_bridge.chat import record
        from agent_bridge.config import state_dir_from_env

        return record.SessionRecord.open(state_dir_from_env(), route=agent, options=options,
                                         folder=getattr(orchestrator, "known_folder", None))
    except Exception:  # noqa: BLE001 - no record is ever a reason not to start
        return None


def record_reach(options: Any, agent: str) -> Any:
    """The options with abc reachable as `abc` from the agent's own shell, when the work record is on for this
    route: the two launchers (`record_cli.launchers`) written in the state folder's `bin`, and that folder first on
    the PATH the agent is started with. Claude Code, Codex and agy (`record.READ_ROUTES`; NVIDIA is not recorded); the
    options as they were otherwise, or when the launchers cannot be written."""
    if not getattr(options, "record", True):
        return options
    try:
        from agent_bridge.chat import record, record_cli
        from agent_bridge.config import state_dir_from_env

        state_dir = state_dir_from_env()
        if agent not in record.READ_ROUTES or not record.recording(state_dir):
            return options
        folder = record_cli.launchers(state_dir)
        env = record_cli.path_env(options.env, folder)
        env[record_cli.SHARE_ENV] = "on" if getattr(options, "record_share", True) else "off"
        return dataclasses.replace(options, env=env, share_note=bool(getattr(options, "record_share", True)),
                                   recall_unasked=True)
    except Exception:  # noqa: BLE001
        return options


# The commands a lead of abc's window runs in its shell, which ask the window (`agents/server.py`), by their modules
WINDOW_COMMANDS = {"agent": "agent_bridge.chat.agents.client", "page": "agent_bridge.chat.pages.command"}


def lead_options(options: Any) -> Any:
    """A lead of abc's own window: `abc agent` reachable from its shell (the launchers first on its PATH) and named in
    its standing instructions, and the other ways to start sub-agents off: the bridge's server and the agent's own."""
    from agent_bridge.chat import record_cli
    from agent_bridge.chat.agents.routes import LEAD_NOTE
    from agent_bridge.config import state_dir_from_env

    env = record_cli.path_env(options.env, record_cli.launchers(state_dir_from_env()))
    return dataclasses.replace(options, env=env, bridge_server=False, own_agents=False, agents_note=LEAD_NOTE)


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
            used: dict[str, str], *, failed_note: str | None = None, hold_message: bool = False,
            chosen: bool = True) -> Any:
    """The screen, with the settings handed to it. They go on as attributes after it is made, not as arguments:
    the screen takes them either way, and a stand-in for it in a test takes only the start-up asks. `chosen`: the
    user chose the agent, so a start that fails opens the model picker; else the screen leaves for the next agent."""
    from agent_bridge.chat.app import ChatApp

    app = ChatApp(orchestrator, options, **asks)
    app.settings = saved
    app.agent_names = tuple(sorted(ORCHESTRATORS))
    app.start_notices = tuple(notices)
    app.saved_start = dict(used)
    app.failed_start_note = failed_note
    app.hold_first_message = hold_message
    app.pick_on_failed_start = chosen
    app.leave_on_failed_start = not chosen
    return app


def drop_outer_session_ids(environ: Any) -> None:
    """abc started from inside another agent's shell has that session's id in its environment (`record_cli.SESSION_ENV`).
    The agent abc starts would hand it on to its own shell, where `abc recall` would read two ids that disagree and
    answer nothing. They are taken out here, once, for a session abc starts; `abc recall` itself has read them by
    now. The adapters pass the environment on as it is."""
    from agent_bridge.chat.record_cli import SESSION_ENV

    for name in [key for key in environ if key.upper() in SESSION_ENV]:
        del environ[name]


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
    if argv[:1] and (argv[0] in RECORD_COMMANDS or argv[0] in WINDOW_COMMANDS):
        # As doctor: before the Textual check and the parser. `recall`, `agent` (abc's own sub-agents,
        # `agents/client.py`) and `page` (`pages/command.py`) are run by a model in its own shell: written in UTF-8, as
        # `abc -p` writes, so no character can fail the command.
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except Exception:  # noqa: BLE001
            pass
        if argv[0] in WINDOW_COMMANDS:
            return importlib.import_module(WINDOW_COMMANDS[argv[0]]).main(argv[1:])
        from agent_bridge.chat import record_cli

        return (record_cli.recall_main if argv[0] == "recall" else record_cli.record_main)(argv[1:])
    drop_outer_session_ids(os.environ)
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
    if os.environ.get("ABC_WINDOW") == "1" and not args.demo:
        return _new_window(args)  # for now: abc's window of its own (`window.py`), until it takes this one's place
    if not textual_available():
        print(INSTALL_HINT, file=sys.stderr)
        return 1

    saved = load_saved()
    notices = [saved.problem] if saved.problem else []  # shown on stderr now, and on the screen once it is ready
    agent, unknown = pick_agent(args, saved)
    if unknown:
        notices.append(unknown)
    record_line = record_notice(args, saved)
    if record_line:
        notices.append(record_line)
    for line in notices:
        print(line, file=sys.stderr)
    chosen = args.demo or agent_chosen(args, saved)
    code, app, failure = _window(args, saved, agent, notices, chosen=chosen)
    last: tuple[str, str] | None = None  # the session last left that can be reopened
    failed: list[tuple[str, str | None]] = []  # nobody chose: the agents that did not start, and why
    order: list[tuple[str, str]] | None = None
    while True:
        if failure is not None:
            # Nobody chose the agent and it did not start: the next best one, until one starts or none is left.
            failed.append((agent, failure))
            if order is None:
                order = fallback_order([agent])
            tried = {name for name, _ in failed}
            following = next(((name, why) for name, why in order if name not in tried), None)
            if following is None:
                print(NONE_STARTED, file=sys.stderr)
                for one in failed:
                    print(f"abc: {failed_words([one])}.", file=sys.stderr)
                return 1
            agent, why = following
            # A message given on the command line was for the agent asked for: it waits in the prompt box, unsent.
            held = args.message is not None and bool(args.message.strip())
            code, app, failure = _window(args, saved, agent, [*notices, fallback_notice(failed, agent, why, held=held)],
                                         chosen=False, hold_message=held)
            continue
        if app is None:
            break
        left = None if args.demo else app.session_to_reopen()
        if left:
            last = (agent, left)
        move = getattr(app, "move_to", None)
        if move is None:
            install_updates(app)
            break
        # A model of another agent was picked (`model_grid.Move`): the same start, on that agent, with that model.
        # What the first start was told to do (a message, a session to reopen, a permission mode) is not done again.
        agent = move.agent
        args = argparse.Namespace(**{**vars(args), "orchestrator": agent, "model": move.model, "effort": move.effort,
                                     "switched": True, "mode": _mode_after(move, saved), "skip_permissions": False, "resume": None, "continue_last": False,
                                     "message": move.draft.strip() or None, "carry_on": move.session})
        code, app, failure = _window(args, saved, agent, [], chosen=True, hold_message=True)
    if last is not None:  # none on the demo, which plays a script: there is nothing to reopen
        line = reopen_line(*last, default_saved=saved.default_agent is not None)
        if line:
            print(line)
    return code


def _new_window(args: argparse.Namespace) -> int:
    """abc in its window of its own: the conversation is a `session.Session`, the window draws it (`window.py`)."""
    from agent_bridge.chat import window
    from agent_bridge.chat.history import History, default_history_path
    from agent_bridge.chat.session import Session
    from agent_bridge.config import state_dir_from_env

    saved = load_saved()
    notices = [saved.problem] if saved.problem else []
    agent, unknown = pick_agent(args, saved)
    notices += [line for line in (unknown, record_notice(args, saved)) if line]
    for line in notices:
        print(line, file=sys.stderr)
    fresh = refresher(saved)
    session = Session(_Starter(args, saved, notices, agent_chosen(args, saved)), agent, saved,
                      History(default_history_path()), state_dir_from_env(), refresher=fresh, message=args.message,
                      pick=args.resume is PICK)
    code = window.Window(session).run()
    wanted = session.updates_to_install()
    if wanted and fresh is not None:
        from agent_bridge.chat import updates

        updates.install(wanted, fresh.settings)
    left = session.reopen()
    if left and (line := reopen_line(*left, default_saved=saved.default_agent is not None)):
        print(line)
    return code


class _Starter:
    """The starts of abc's own window (`session.Starter`): each agent's session made as the flags and the settings file
    ask, with abc's records of it."""

    def __init__(self, args: argparse.Namespace, saved: Any, notices: list[str], chosen: bool) -> None:
        self.args, self.saved, self.notices, self.chosen = args, saved, tuple(notices), chosen
        self.cwd, self.names = os.getcwd(), tuple(ORCHESTRATORS)
        self._order: list[tuple[str, str]] | None = None

    def open(self, agent: str, *, moved: bool = False, model: str | None = None, effort: str | None = None,
             mode: str | None = None, carry_session: str | None = None) -> Any:
        args, notices = self.args, self.notices
        if moved:  # another agent picked in the window: what the first start was told to do is not done again
            args = argparse.Namespace(**{**vars(args), "orchestrator": agent, "model": model, "effort": effort,
                                         "switched": True, "mode": mode, "skip_permissions": False, "resume": None,
                                         "continue_last": False, "message": None, "carry_on": carry_session})
            notices = ()
        used = saved_start(args, self.saved, agent, mode=True)
        options = record_reach(dataclasses.replace(session_options(args, cwd=self.cwd, saved=self.saved), **used),
                               agent)
        from agent_bridge.chat import carry
        from agent_bridge.chat.contract import OrchestratorError

        try:
            carried = carry_on(args, options, agent)
        except carry.Refused as exc:
            raise OrchestratorError(str(exc)) from exc
        return self._agent(agent, options, carried, used, notices, saved_agent_line(args, self.saved, agent))

    def again(self, failed: Any, error: str | None) -> Any:
        """The start once more without the saved values: the flags as they were given."""
        options = dataclasses.replace(failed.options, **{key: None for key in failed.saved})
        carried = failed.carry and dataclasses.replace(failed.carry, to_model=options.model)
        retry = RETRY_NOTICE.format(values=saved_words(failed.saved)) + (
            " " + RETRY_ERROR.format(error=error) if error else "")
        before = set(failed.carry.lines()) if failed.carry is not None else set()
        notices = (*(line for line in failed.notices if line not in before), retry)
        return self._agent(failed.name, options, carried, {}, notices, failed.failed_note)

    def _agent(self, agent: str, options: Any, carried: Any, used: dict[str, str], notices: Sequence[str],
               failed_note: str | None) -> Any:
        from agent_bridge.chat.contract import OrchestratorError
        from agent_bridge.chat.session import Agent

        orchestrator, problem = load_orchestrator(agent)
        if orchestrator is None:
            raise OrchestratorError(_problem_words(problem) or NOT_STARTED.format(agent=agent))
        options = lead_options(options)
        trace = session_trace(orchestrator, agent, options)
        made = Agent(agent, orchestrator, options, trace=trace, trace_off=None if trace else trace_off_line(options),
                     record=session_record(orchestrator, agent, options), carry=carried, saved=dict(used),
                     notices=(*notices, *(carried.lines() if carried is not None else ())), failed_note=failed_note)
        _carry_into(made, carried)
        return made

    def next_best(self, failed: Sequence[tuple[str, str | None]]) -> tuple[str, str] | None:
        if self._order is None:
            self._order = fallback_order([failed[0][0]])
        tried = {name for name, _ in failed}
        found = next(((name, why) for name, why in self._order if name not in tried), None)
        if found is None:
            return None
        held = bool(self.args.message and self.args.message.strip())
        return found[0], fallback_notice(failed, found[0], found[1], held=held)


def _mode_after(move: Any, saved: Any) -> str | None:
    """The mode a window opened by a switch starts in: when the one before asked, a mode that asks, the agent's saved
    one if it does; else None, and the agent starts as it does without a switch."""
    from agent_bridge.chat.model_grid import ASK_MODE, ASKING

    if not move.asks or saved.agent(move.agent).get("mode") in ASKING:
        return None
    return ASK_MODE.get(move.agent)


def _window(args: argparse.Namespace, saved: Any, agent: str, notices: list[str], *, chosen: bool = True,
            hold_message: bool = False) -> tuple[int, Any, str | None]:
    """One window on `agent`, from its start to its end: abc's exit code, the screen that ran last (None when none was
    started), and, when the user did not choose the agent (`chosen` False) and it did not start, why ("" when no reason
    was given; else None): the command line then starts the next best agent. A chosen agent that does not start goes
    back to the user: its window opens the model picker, and one whose CLI cannot be loaded names the other agents.
    `hold_message` leaves the message in the prompt box, unsent."""
    used = {} if args.demo else saved_start(args, saved, agent, mode=True)  # passed as the flags would be
    failed_note = None if args.demo else saved_agent_line(args, saved, agent)
    options = dataclasses.replace(session_options(args, saved=saved), **used)
    if not args.demo:
        options = record_reach(options, agent)
    try:
        carried = None if args.demo else carry_on(args, options, agent)
    except Exception as exc:  # noqa: BLE001 - `carry.Refused`: its line, and nothing is started
        print(str(exc), file=sys.stderr)
        return 2, None, None
    carried_lines = carried.lines() if carried is not None else []  # on the screen once it is ready
    if args.demo:
        from agent_bridge.chat.demo import demo_orchestrator

        orchestrator: Any = demo_orchestrator(options.cwd)
    else:
        orchestrator, problem = load_orchestrator(agent)
        if orchestrator is None:
            if not chosen:
                return 1, None, _problem_words(problem) or ""
            print(problem, file=sys.stderr)
            if failed_note:
                print(failed_note, file=sys.stderr)
            if others := other_agents_line(agent):
                print(others, file=sys.stderr)
            return 1, None, None

    app = _screen(orchestrator, options, start_asks(args), saved, [*notices, *carried_lines], used,
                  failed_note=failed_note, hold_message=hold_message, chosen=chosen or args.demo)
    if not args.demo:
        app.trace = session_trace(orchestrator, agent, options)
        app.trace_off = trace_off_line(options) if app.trace is None else None
        app.record = session_record(orchestrator, agent, options)
        _carry_into(app, carried)
        app.refresher = refresher(saved)
    app.run()
    if used and getattr(app, "start_failed", False):
        # The session ended before it was ready, and its start used saved values: one fresh start without them, on a
        # fresh screen. Flags stay as they were given, and a message given goes to that screen.
        orchestrator, problem = load_orchestrator(agent)
        if orchestrator is None:
            if not chosen:
                return 1, None, _problem_words(problem) or ""
            print(problem, file=sys.stderr)
            if others := other_agents_line(agent):
                print(others, file=sys.stderr)
            return 1, None, None
        options = dataclasses.replace(getattr(app, "options", options), model=args.model, effort=args.effort,
                                      mode=args.mode)
        asks = start_asks(args)
        picked = bool(options.resume) and bool(asks.pop("pick_session", None))  # picked on the first screen: reopened
        # What the first screen still had of the saved values: it drops the model and effort when a session is picked.
        retry = RETRY_NOTICE.format(values=saved_words(getattr(app, "saved_start", None) or used))
        error = getattr(app, "start_error", None)
        if error:
            retry += " " + RETRY_ERROR.format(error=error)
        if carried is not None:  # its line again, at the model this start asks for (none: agy picks its own)
            carried = dataclasses.replace(carried, to_model=options.model)
            carried_lines = carried.lines()
        # A message given with `-r` is never sent into a session the user has only picked: it stays in the box.
        app = _screen(orchestrator, options, asks, saved, [*notices, *carried_lines, retry], {},
                      failed_note=failed_note, hold_message=picked or hold_message, chosen=chosen)
        app.trace = session_trace(orchestrator, agent, options)
        app.trace_off = trace_off_line(options) if app.trace is None else None
        app.record = session_record(orchestrator, agent, options)
        _carry_into(app, carried)
        app.refresher = refresher(saved)
        app.run()
    if not chosen and getattr(app, "start_failed", False):
        return 1, app, getattr(app, "start_error", None) or ""
    return app.return_code or 0, app, None


def refresher(saved: Any) -> Any:
    """What keeps the model lists and the CLIs' versions known beside a window (`fresh.py`); None when the bridge's
    settings cannot be read."""
    from agent_bridge import scores
    from agent_bridge.chat import fresh
    from agent_bridge.config import Settings

    try:
        settings = Settings.from_env()
    except Exception:  # noqa: BLE001 - never a reason not to open a window
        return None
    return fresh.Refresher(settings.state_dir, settings, tuple(ORCHESTRATORS),
                           check_versions=getattr(saved, "updates", None) != "off", scores_from=scores.fetch)


def install_updates(app: Any) -> None:
    """The newer CLIs asked for with `/update`, or all with `updates` set to `always`, once the window is gone."""
    wanted = app.updates_to_install() if hasattr(app, "updates_to_install") else ()
    if wanted:
        from agent_bridge.chat import updates

        updates.install(wanted, app.refresher.settings)


def _carry_into(app: Any, carried: Any) -> None:
    """The window carries the conversation on (`carry.py`): its new session goes on in that conversation in the work
    record, and the first message goes with the handover."""
    app.carry = carried
    if carried is not None and app.record is not None:
        from agent_bridge.chat import carry

        # the line said at the start names the providers of the model asked for; the record says, as the session is
        # filed, any other the model it has sends to, in the carry-on's words
        app.record.opening(carried.session, crossing=carry.CROSS, told=(carried.conversation, carried.going_to()))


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


def print_fresh_start(options: Any, agent: str, message: str) -> Any:
    """The fresh start `abc -p -r ID` (or `-c`) makes on Claude Code (`handover.py`), or None. A record that cannot
    be read gives none, and one line on stderr says so."""
    import time

    from agent_bridge.chat import handover, printmode

    try:
        return handover.print_plan(options, agent, message, now=time.time())
    except handover.Unreadable:
        printmode.write_line(sys.stderr, f"abc: {handover.PRINT_NOT_READ}")
    except Exception:  # noqa: BLE001 - no fresh start is ever a reason not to run
        pass
    return None


def held_session(orchestrator: Any, session_id: str) -> bool:
    """Whether the route refuses to reopen `session_id` now (Claude Code's: a bridge job runs in it or has not
    settled, or the jobs cannot be read). A route with no such refusal holds none."""
    refusal = getattr(orchestrator, "refusal_to_reopen", None)
    if refusal is None:
        return False
    try:
        return asyncio.run(refusal(session_id)) is not None
    except Exception:  # noqa: BLE001 - not known: as held, so the route decides at its start
        return True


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
    for problem_line in (saved.problem, unknown, record_notice(args, saved)):
        if problem_line:
            printmode.write_line(sys.stderr, problem_line)
    # On Claude Code and agy print mode lets the agent act without asking, unless a permission mode is given (owner's
    # decision); Codex and NVIDIA start in their own default. It keys on the flag only: print mode never takes a saved
    # mode, and takes the saved model and effort where no flag gives them.
    skip = args.skip_permissions or (args.mode is None and agent in SKIP_BY_DEFAULT)
    chosen = agent_chosen(args, saved)
    first = agent
    code, failure, held = _print_agent(args, saved, agent, message, ctrl_c, skip=skip, chosen=chosen)
    failed: list[tuple[str, str | None]] = []
    order: list[tuple[str, str]] | None = None
    while failure is not None:
        # Nobody chose the agent and its session did not start: nothing was sent, and the next best agent gets the
        # message, until one starts or none is left.
        failed.append((agent, failure))
        if order is None:
            order = fallback_order([agent])
        tried = {name for name, _ in failed}
        following = next(((name, why) for name, why in order if name not in tried), None)
        if following is None:
            if held:
                sys.stdout.write(held)  # the last run's own output (with --output-format json, its one object)
                sys.stdout.flush()
            printmode.write_line(sys.stderr, NONE_STARTED)
            return code or 1
        agent, why = following
        # The fallback never asks less than the agent the user would have had: it acts without asking only where that
        # one would have, and the line says when it runs in its own, narrower default.
        own = args.skip_permissions or agent in SKIP_BY_DEFAULT
        agent_skip = skip and own
        extra = PRINT_OWN_MODE.format(agent=agent, before=first) if skip and not own else ""
        printmode.write_line(sys.stderr, "abc: " + fallback_notice(failed, agent, why, extra=extra, pick=PICK_IN_PRINT))
        code, failure, held = _print_agent(args, saved, agent, message, ctrl_c, skip=agent_skip, chosen=False)
    return code


def _print_agent(args: argparse.Namespace, saved: Any, agent: str, message: str, ctrl_c: Any, *, skip: bool,
                 chosen: bool) -> tuple[int, str | None, str]:
    """One print-mode run on `agent`: its exit code; when the user did not choose the agent (`chosen` False) and its
    session did not start, why ("" with no reason given; else None), and the output it held back meanwhile (abc may
    start another agent instead). A chosen agent that does not start names the other agents abc has."""
    from agent_bridge.chat import printmode

    used = saved_start(args, saved, agent, mode=False)
    options = record_reach(dataclasses.replace(session_options(args, saved=saved), skip_permissions=skip, **used),
                           agent)
    try:
        carried = carry_on(args, options, agent)
    except Exception as exc:  # noqa: BLE001 - `carry.Refused`: its line, and nothing is started
        printmode.write_line(sys.stderr, f"abc: {exc}")
        return 2, None, ""
    fresh = None if carried is not None else print_fresh_start(options, agent, message)
    while True:
        # With a fresh start (`handover.py`) the session asked for is not reopened: a new one is started, filed under
        # its conversation in the work record before anything is written, at the old one's model and effort unless
        # the command line gives them, and given the handover with the message.
        orchestrator, problem = load_orchestrator(agent)
        if orchestrator is None:
            if not chosen:
                printmode.write_line(sys.stderr, problem or "")
                return 1, _problem_words(problem) or "", ""
            print(problem, file=sys.stderr)
            if others := other_agents_line(agent):
                printmode.write_line(sys.stderr, others)
            return 1, None, ""
        if fresh is not None and held_session(orchestrator, fresh.old_session):
            fresh = None  # a bridge job holds it: the route refuses to reopen it, as it would have
        run_options = (dataclasses.replace(options, resume=None, continue_last=False,
                                           model=options.model or fresh.model, effort=options.effort or fresh.effort)
                       if fresh else options)
        trace = session_trace(orchestrator, agent, run_options)
        work_record = session_record(orchestrator, agent, run_options)
        if fresh is not None:
            if work_record is None:
                fresh = None
                continue
            work_record.opening(fresh.old_session)  # the new session goes on in the old one's conversation
        if carried is not None and work_record is not None:
            from agent_bridge.chat import carry

            # the new session goes on in the conversation carried on; the line, when its model sends to a provider
            # the conversation has never been on, is said as it is filed (`record._row`), in the carry-on's words
            work_record.opening(carried.session, crossing=carry.CROSS)
        result = asyncio.run(printmode.run_print(orchestrator, run_options, message,
                                                 output_format=args.output_format or "text", verbose=args.verbose,
                                                 out=sys.stdout, err=sys.stderr, ctrl_c=ctrl_c,
                                                 **({"trace": trace} if trace is not None else {}),
                                                 **({"record": work_record} if work_record is not None else {}),
                                                 **({"fresh": fresh} if fresh is not None else {}),
                                                 **({"carry": carried} if carried is not None else {}),
                                                 **({} if chosen else {"hold_unstarted": True})))
        if fresh is None or not result.fresh_failed:
            break
        fresh = None  # the new session got nothing: the session asked for goes on with the message as typed
    if used and result.start_refused:  # print mode never starts again: it says which saved values the start used
        printmode.write_line(sys.stderr, PRINT_SAVED.format(values=saved_words(used), path=saved.path))
    note = saved_agent_line(args, saved, agent)
    if note and result.start_refused:
        printmode.write_line(sys.stderr, note)
    if getattr(result, "not_started", False):
        if not chosen:
            return result.code, result.start_error or "", result.held_output
        if others := other_agents_line(agent):
            printmode.write_line(sys.stderr, others)
    line = reopen_line(agent, result.session_id, default_saved=saved.default_agent is not None)
    if line:
        printmode.write_line(sys.stderr, line)
    return result.code, None, ""


if __name__ == "__main__":
    sys.exit(main())

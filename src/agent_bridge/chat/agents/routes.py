"""How a job runs on each route: its permission mode and flags, matched to the bridge's own jobs (`backends/`).

A read job asks for nothing and cannot write. The manager also refuses, itself, anything a read job's agent asks
(`manager.py`), so a route whose read mode still asks never waits for anybody:

- Claude Code: `dontAsk` (whatever would ask is refused) with Write, Edit and NotebookEdit removed outright, as the
  bridge's read_only jobs run (`backends/claude.py`): a user's own allow rule for Edit cannot let one through.
  Only `abc tool`, alone on its line, is allowed in advance (`TOOL_RULES`): the window itself decides on each use, and
  Claude Code refuses it with a redirect, a pipe, a second command or a substitution (seen on 2.1, 2026-12-25).
- Codex, NVIDIA and OpenRouter: `read-only` (approval policy `never`, sandbox `read-only`, collaboration `default`), a
  mode the Codex route keeps for jobs and leaves out of the owner's mode menu (`chat/codex.py`).
- agy: its `default` mode, which asks before edits and commands (every ask refused by the manager), with the bridge's
  read-only words before the brief (`AGY_READ_ONLY_GUARD`), as the bridge's read_only agy jobs are kept.

An edit job runs in a mode that makes file edits without asking and asks before the rest; what it asks goes to the
owner through the host (`AgentManager(on_approval=...)`), and is refused when the host gives no way to answer:

- Claude Code: `acceptEdits`, with the bridge's deny rules for `git push` (`CLAUDE_EDIT_DENY_RULES`).
- Codex, NVIDIA and OpenRouter: `ask` (`workspace-write` sandbox, Codex asks before what the sandbox would block).
- agy: `accept-edits`, told to start no sub-agents of its own (`AGY_ALONE`), as its read jobs are.

No job gets the bridge's MCP server: Claude Code's by `--strict-mcp-config`; those over Codex by
`SessionOptions.bridge_server` off, as Codex hands that server only the variables its config names, so the nesting
marker set here would not reach it. agy's own MCP settings still name the bridge for a job: there the nesting marker
in the environment is what refuses it (on agy 1.6.4 the bridge says there that it is nested; no start was tried).

Nor has a job the owner's other MCP servers and connectors by its agent's own way (`SessionOptions.own_servers` off): the
owner says which tools sub-agents use freely in abc's list (`abc mcp helpers`), and a job uses them with `abc tool`, over a
pass of its own that is good for nothing else (`wire.PASS_ENV`, `server.py`). Claude Code's go by `--strict-mcp-config`,
Codex's are turned off for the job's thread. agy has no switch for its own: it asks before each use, so a read job is
refused and the owner is asked for an edit job, but for a tool that the owner's agy settings allow (`mcp(NAME/*)`), which
agy runs unasked (seen on 1.6.4, 2026-12-25).

A job's session is checked once it is ready: a route that reports another mode than the one asked for ends the job
before the brief is sent (`manager.py`), so a job never runs in a mode it was not meant to.
"""

from __future__ import annotations

import dataclasses
import os
from collections.abc import Mapping
from dataclasses import dataclass

from agent_bridge.chat.agents import wire
from agent_bridge.pick import KINDS, SIZES
from agent_bridge.chat.contract import SessionOptions
from agent_bridge.config import Settings

READ, EDIT = "read", "edit"
BY_FILES = ("nvidia", "openrouter")  # the routes whose shell is kept off the loopback (Windows' container sandbox,
# `keyed.config_flags`): a lead there asks by files (`wire.DROP_ENV`)
WINDOW_ENV = (*wire.WINDOW_ENV, *wire.PASS_ENV)  # how a lead, or another job, reaches its window: blank in a job's
# A lead's standing line (`SessionOptions.agents_note`): sent with every session, so as short as it can be.
PAGE_NOTE = ('Web pages, PDFs and long documents: `abc page URL-or-FILE "question"` gives the passages that answer; '
             "ask again in the page's own words when they do not. Never fetch them whole.")
KEY_NOTE = ("Never ask for a secret key in the chat: `abc key list` names those the owner keeps for you, and says how to use one; "
            '`abc key need NAME [--in .env] --why "TEXT"` asks the owner for another, unseen by you.')
ASK_NOTE = '`abc ask "QUESTION" --files PATH...` asks four free models of other makers: only when the owner wants other opinions.'
LEAD_NOTE = ("Sub-agents: in the shell, `abc agent start --kind " + "|".join(KINDS) + " --size " + "|".join(SIZES)
             + ' --name NAME --brief "TEXT" --files PATH... (all it is to read) [--mode edit] [--model MODEL]`. '
             "abc picks the model; use `--model` for one the owner named, or with `--why REASON` for your own choice from "
             "`abc agent models`. Here it stands in for agent-bridge's `run` tool and its skill. Send one such command a call: joined "
             "ones ask the owner. It returns at once; you are told when the job ends, then `abc agent read ID`. "
             "Also `list`, `tell ID --text`, `stop ID`. "
             "For separate edits use `--mode edit --worktree`, then `take ID` or `undo ID`. " + PAGE_NOTE
             + " " + KEY_NOTE + " " + ASK_NOTE)
# The routes whose jobs can run `abc page`: a job is kept off the window, so the command reads the page in the job's
# own shell. A job that edits asks the user before it runs a command, and on Claude Code and agy that shell reaches
# the network; Codex's and NVIDIA's sandboxes keep it off, and a job that only reads runs no command it is not let.
PAGE_ROUTES = ("claude", "agy")
# Said to a job that cannot, when its brief tells it to: a lead passes on what its own line says of `abc page`.
NO_PAGE_NOTE = "`abc page` does not run in this job: read web pages with your own web tools, only the parts you need."
# What a variable a job must not have is given in its `SessionOptions.env`: None, which takes the name out of the
# child's environment (`contract.add_env`), so the job's CLI sees no such variable, not an empty one.
REMOVED = None


@dataclass(frozen=True)
class RouteMode:
    mode: str
    extra_args: tuple[str, ...] = ()
    guard: str = ""  # words put before the brief


TOOL_RULES = ("Bash(abc tool:*)", "PowerShell(abc tool:*)")


def _claude() -> dict[str, RouteMode]:
    from agent_bridge.backends.claude import (CLAUDE_EDIT_DENY_RULES, CLAUDE_READ_ONLY_PERMISSION_MODE,
                                              CLAUDE_READ_ONLY_REMOVED_TOOLS)

    # No MCP servers of the owner's (`--strict-mcp-config`), as the bridge's Claude jobs: an allowed tool of one could
    # write in `dontAsk`, and the bridge's own would start jobs. abc's own tool server, when given, still comes.
    return {READ: RouteMode(CLAUDE_READ_ONLY_PERMISSION_MODE,
                            ("--strict-mcp-config", "--disallowedTools", *CLAUDE_READ_ONLY_REMOVED_TOOLS,
                             "--allowedTools", *TOOL_RULES)),
            EDIT: RouteMode("acceptEdits", ("--strict-mcp-config", "--disallowedTools", *CLAUDE_EDIT_DENY_RULES))}


def _agy() -> dict[str, RouteMode]:
    from agent_bridge.backends.agy import AGY_ALONE, AGY_READ_ONLY_GUARD

    return {READ: RouteMode("default", guard=AGY_READ_ONLY_GUARD), EDIT: RouteMode("accept-edits", guard=AGY_ALONE)}


def _codex() -> dict[str, RouteMode]:
    return {READ: RouteMode("read-only"), EDIT: RouteMode("ask")}


TABLE = {"claude": _claude, "agy": _agy, "codex": _codex, "nvidia": _codex, "openrouter": _codex}


def route_mode(route: str, mode: str) -> RouteMode | None:
    make = TABLE.get(route)
    return make().get(mode) if make is not None else None


def parent_job(job_id: str) -> str:
    """The bridge's nesting marker a job is given (`nesting.ENV_PARENT_JOB`), which is also how the work record finds
    the lead's conversation from the job's shell (`record_cli.JOB_ENV`), as it finds a bridge job's."""
    return f"abc-{job_id}"


def job_env(base: Mapping[str, str] | None, job_id: str, *, route: str, settings: Settings,
            environ: Mapping[str, str] | None = None) -> dict[str, str | None]:
    """A job's own environment additions; a variable the job must not have is given `REMOVED`:

    - the window's address, token and drop folder: a job cannot reach the window but by its own pass, which the
      manager adds;
    - the job's id (`wire.JOB_ENV`), under which the command refuses to work, and the bridge's nesting marker
      (`nesting.ENV_PARENT_JOB`), under which a bridge server the job's agent starts with its own environment refuses
      to start jobs;
    - what the bridge leaves out of its own jobs' environments (`runners.job_env`): names that look like
      credentials unless `child_env` is `inherit` or `child_env_keep` names them (the route of a provider reached
      with a key keeps its own key, the Claude Code route what is set for Claude Code itself: `CLAUDE_CODE_*`), and
      Claude Code's API credentials unless `claude_auth` is `inherit`. `paid.py` decides on the same settings, so a
      key that would make a job bill by use is not handed to it;
    - every provider's key (`keyed.key_names`: NVIDIA's, OpenRouter's free one and `OPENROUTER_API_KEY`) whatever
      `child_env` and `child_env_keep` say, but the route's own provider's, as the bridge keeps them from its jobs."""
    from agent_bridge.backends.keyed import PROVIDERS, env_name_matches, key_names
    from agent_bridge.nesting import ENV_PARENT_JOB, credential_env_names

    source = os.environ if environ is None else environ
    env = {key: value for key, value in (base or {}).items() if key not in WINDOW_ENV}
    own = PROVIDERS[route].key_env_in(settings) if route in PROVIDERS else None
    present = {**source, **env}
    blank = [name for name in present for other in key_names(settings)
             if env_name_matches(name, other) and not (own is not None and env_name_matches(name, own))]
    if settings.child_env != "inherit":
        blank += [name for name in credential_env_names(present) if name not in settings.child_env_keep
                  and not (own is not None and env_name_matches(name, own))
                  and not (route == "claude" and name.upper().startswith("CLAUDE_CODE_"))]
    if settings.claude_auth != "inherit":
        from agent_bridge.backends.claude import CLAUDE_API_CREDENTIAL_ENV

        blank += [name for name in {**source, **env} if name.upper() in CLAUDE_API_CREDENTIAL_ENV]
    out = {**env, **dict.fromkeys([*blank, *WINDOW_ENV], REMOVED)}
    out.update({wire.JOB_ENV: job_id, ENV_PARENT_JOB: parent_job(job_id)})
    return out


def runs_page(route: str, mode: str) -> bool:
    return mode == EDIT and route in PAGE_ROUTES


def job_options(base: SessionOptions | None, *, route: str, mode: str, cwd: str, model: str | None,
                effort: str | None, job_id: str, settings: Settings, resume: str | None = None) -> SessionOptions:
    """The session options of a job: abc's own start options (`base`, as the window started the lead) with the job's
    folder, model, effort and mode, its flags, and its environment. Nothing of the lead's own session carries over (its
    flags, a session to reopen, the next-message guess, a fresh start, the bridge's MCP server, its own sub-agents, the
    lead's line about `abc agent`, what it was told of the owner's skills). A job that can run `abc page` (`PAGE_ROUTES`) is told of it."""
    chosen = route_mode(route, mode)
    if chosen is None:
        raise ValueError(f"abc has no {mode} mode for {route} jobs.")
    fields = {"cwd": cwd, "model": model, "effort": effort, "mode": chosen.mode, "resume": resume,
              "continue_last": False, "skip_permissions": False, "chrome": False, "extra_args": chosen.extra_args,
              "env": job_env(base.env if base is not None else None, job_id, route=route, settings=settings),
              "guess": False, "guess_nvidia": False, "fresh_start": False, "fresh_start_warm": False,
              "bridge_server": False, "own_servers": False, "own_agents": False,
              "agents_note": PAGE_NOTE if runs_page(route, mode) else None, "skills": None, "tools": None, "short_cache": True}
    return dataclasses.replace(base, **fields) if base is not None else SessionOptions(**fields)

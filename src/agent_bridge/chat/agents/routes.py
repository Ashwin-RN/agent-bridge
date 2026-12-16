"""How a job runs on each route: its permission mode and flags, matched to the bridge's own jobs (`backends/`).

A read job asks for nothing and cannot write. The manager also refuses, itself, anything a read job's agent asks
(`manager.py`), so a route whose read mode still asks never waits for anybody:

- Claude Code: `dontAsk` (whatever would ask is refused) with Write, Edit and NotebookEdit removed outright, as the
  bridge's read_only jobs run (`backends/claude.py`): a user's own allow rule for Edit cannot let one through.
- Codex and NVIDIA: `read-only` (approval policy `never`, sandbox `read-only`, collaboration `default`), a mode the
  Codex route keeps for jobs and leaves out of the owner's mode menu (`chat/codex.py`).
- agy: its `default` mode, which asks before edits and commands (every ask refused by the manager), with the bridge's
  read-only words before the brief (`AGY_READ_ONLY_GUARD`), as the bridge's read_only agy jobs are kept.

An edit job runs in a mode that makes file edits without asking and asks before the rest; what it asks goes to the
owner through the host (`AgentManager(on_approval=...)`), and is refused when the host gives no way to answer:

- Claude Code: `acceptEdits`, with the bridge's deny rules for `git push` (`CLAUDE_EDIT_DENY_RULES`).
- Codex and NVIDIA: `ask` (`workspace-write` sandbox, Codex asks before what the sandbox would block).
- agy: `accept-edits`.

No job gets the bridge's MCP server: Claude Code's by `--strict-mcp-config`; Codex's and NVIDIA's by
`SessionOptions.bridge_server` off, as Codex hands that server only the variables its config names, so the nesting
marker set here would not reach it. agy's own MCP settings still name the bridge for a job: there the nesting marker
in the environment is what refuses it (NOT CHECKED on the real agy).

A job's session is checked once it is ready: a route that reports another mode than the one asked for ends the job
before the brief is sent (`manager.py`), so a job never runs in a mode it was not meant to.
"""

from __future__ import annotations

import dataclasses
import os
from collections.abc import Mapping
from dataclasses import dataclass

from agent_bridge.chat.agents import wire
from agent_bridge.chat.contract import SessionOptions
from agent_bridge.config import Settings

READ, EDIT = "read", "edit"


@dataclass(frozen=True)
class RouteMode:
    mode: str
    extra_args: tuple[str, ...] = ()
    guard: str = ""  # words put before the brief


def _claude() -> dict[str, RouteMode]:
    from agent_bridge.backends.claude import (CLAUDE_EDIT_DENY_RULES, CLAUDE_READ_ONLY_PERMISSION_MODE,
                                              CLAUDE_READ_ONLY_REMOVED_TOOLS)

    # No MCP servers of the owner's (`--strict-mcp-config`), as the bridge's Claude jobs: an allowed tool of one could
    # write in `dontAsk`, and the bridge's own would start jobs. abc's own tool server, when given, still comes.
    return {READ: RouteMode(CLAUDE_READ_ONLY_PERMISSION_MODE,
                            ("--strict-mcp-config", "--disallowedTools", *CLAUDE_READ_ONLY_REMOVED_TOOLS)),
            EDIT: RouteMode("acceptEdits", ("--strict-mcp-config", "--disallowedTools", *CLAUDE_EDIT_DENY_RULES))}


def _agy() -> dict[str, RouteMode]:
    from agent_bridge.backends.agy import AGY_READ_ONLY_GUARD

    return {READ: RouteMode("default", guard=AGY_READ_ONLY_GUARD), EDIT: RouteMode("accept-edits")}


def _codex() -> dict[str, RouteMode]:
    return {READ: RouteMode("read-only"), EDIT: RouteMode("ask")}


TABLE = {"claude": _claude, "agy": _agy, "codex": _codex, "nvidia": _codex}


def route_mode(route: str, mode: str) -> RouteMode | None:
    make = TABLE.get(route)
    return make().get(mode) if make is not None else None


def job_env(base: Mapping[str, str] | None, job_id: str, *, route: str, settings: Settings,
            environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """A job's own environment additions. A route adds `SessionOptions.env` over abc's own environment, so a variable
    can only be blanked here, not removed:

    - the window's address and token, blank: a job cannot reach the window;
    - the job's id (`wire.JOB_ENV`), under which the command refuses to work, and the bridge's nesting marker
      (`nesting.ENV_PARENT_JOB`), under which a bridge server the job's agent starts with its own environment refuses
      to start jobs;
    - what the bridge leaves out of its own jobs' environments, blank (`runners.job_env`): names that look like
      credentials unless `child_env` is `inherit` or `child_env_keep` names them (the NVIDIA route keeps its key), and
      Claude Code's API credentials unless `claude_auth` is `inherit`. `paid.py` decides on the same settings, so a
      key that would make a job bill by use is not handed to it. Whether every CLI takes an empty value for none is
      NOT CHECKED on the real CLIs."""
    from agent_bridge.nesting import ENV_PARENT_JOB, credential_env_names

    source = os.environ if environ is None else environ
    env = {key: value for key, value in (base or {}).items() if key not in (wire.ADDR_ENV, wire.TOKEN_ENV)}
    blank: list[str] = []
    if settings.child_env != "inherit":
        keep = set(settings.child_env_keep) | ({settings.nvidia_key_env} if route == "nvidia" else set())
        blank += [name for name in credential_env_names({**source, **env}) if name not in keep]
    if settings.claude_auth != "inherit":
        from agent_bridge.backends.claude import CLAUDE_API_CREDENTIAL_ENV

        blank += [name for name in {**source, **env} if name.upper() in CLAUDE_API_CREDENTIAL_ENV]
    env.update({name: "" for name in blank})
    env.update({wire.ADDR_ENV: "", wire.TOKEN_ENV: "", wire.JOB_ENV: job_id, ENV_PARENT_JOB: f"abc-{job_id}"})
    return env


def job_options(base: SessionOptions | None, *, route: str, mode: str, cwd: str, model: str | None,
                effort: str | None, job_id: str, settings: Settings, resume: str | None = None) -> SessionOptions:
    """The session options of a job: abc's own start options (`base`, as the window started the lead) with the job's
    folder, model, effort and mode, its flags, and its environment. Nothing of the lead's own session carries over (its
    flags, a session to reopen, the next-message guess, a fresh start, the bridge's MCP server)."""
    chosen = route_mode(route, mode)
    if chosen is None:
        raise ValueError(f"abc has no {mode} mode for {route} jobs.")
    fields = {"cwd": cwd, "model": model, "effort": effort, "mode": chosen.mode, "resume": resume,
              "continue_last": False, "skip_permissions": False, "chrome": False, "extra_args": chosen.extra_args,
              "env": job_env(base.env if base is not None else None, job_id, route=route, settings=settings),
              "guess": False, "guess_nvidia": False, "fresh_start": False, "fresh_start_warm": False,
              "bridge_server": False}
    return dataclasses.replace(base, **fields) if base is not None else SessionOptions(**fields)

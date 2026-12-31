"""What Claude Code and Codex are started with to start small, by the bridge for its jobs and by abc for its sessions,
and what a bridge server that Codex starts is handed."""

from __future__ import annotations

from collections.abc import Mapping

# The parts of Claude Code's start that abc leaves out unless one is turned back on (the small start, `chat/claude.py`), and
# the word that turns them all back on, as Claude Code starts by itself. Kept here as words, so the command line need
# not load the route to read them.
CLAUDE_PARTS = ("connectors", "workflow", "scheduling", "findings")
# The small start (`chat/claude.py`): the variable that leaves the claude.ai connectors out, and the tools
# each other part removes from the model's context, by the part's name in `CLAUDE_PARTS`.
CONNECTORS_ENV = "ENABLE_CLAUDEAI_MCP_SERVERS"
CONNECTORS_OFF = "false"
LEFT_OUT_TOOLS: dict[str, tuple[str, ...]] = {
    "workflow": ("Workflow",),
    "scheduling": ("ScheduleWakeup", "CronCreate", "CronDelete", "CronList"),
    "findings": ("ReportFindings",),
}
# A program that starts Claude Code gets a prompt cache of an hour, whose writes cost 2 where those of the five-minute
# cache cost 1.25 (an uncached token costs 1). Each use renews either. Claude Code's own sub-agents get five minutes.
SHORT_CACHE_ENV = "CLAUDE_CODE_PROMPT_CACHE_TTL"
SHORT_CACHE = "5m"
_CACHE_ENV = frozenset({SHORT_CACHE_ENV, "ENABLE_PROMPT_CACHING_1H", "FORCE_PROMPT_CACHING_5M"})
# Codex's own sub-agents, off without `SessionOptions.own_agents`. Its `multi_agent` features do not take them away: a
# gpt-6 thread had `spawn_agent` with both off, and none with this (Codex 0.177.4), and about 1,400 fewer tokens a call.
NO_OWN_AGENTS = "agents.enabled=false"
HANDED_WITH_STATE = ("AGENT_BRIDGE_AGY_BIN", "AGENT_BRIDGE_CODEX_BIN", "AGENT_BRIDGE_CLAUDE_BIN",
                     "AGENT_BRIDGE_NVIDIA_CODEX_HOME", "AGENT_BRIDGE_OPENROUTER_CODEX_HOME")


def small_start_env(env: dict[str, str], left_out: frozenset[str]) -> dict[str, str]:
    """`env` with the claude.ai connectors left out when `left_out` names them, unless the environment already says
    whether they load (any case of the name, as Windows reads it): the user's own value wins."""
    if "connectors" in left_out and not any(key.upper() == CONNECTORS_ENV for key in env):
        env[CONNECTORS_ENV] = CONNECTORS_OFF
    return env


def short_cache_env(env: dict[str, str]) -> dict[str, str]:
    """`env` for a session that works without a pause, such as a sub-agent's: its prompt cache lasts five minutes,
    unless the environment already says how long: the user's own value wins."""
    if not any(key.upper() in _CACHE_ENV for key in env):
        env[SHORT_CACHE_ENV] = SHORT_CACHE
    return env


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

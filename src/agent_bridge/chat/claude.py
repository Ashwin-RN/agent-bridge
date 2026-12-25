"""Claude Code as a chat orchestrator: one `claude -p` process kept running for the whole session.

The route, as tested against Claude Code 2.1.337:

    claude -p --input-format stream-json --output-format stream-json --verbose
           --include-partial-messages --permission-prompt-tool stdio [session flags]

- A user turn goes in on stdin as `{"type": "user", "message": {"role": "user", "content": [...]}}`.
  A message that starts with `/` is run by Claude Code as a slash command.
- Control goes both ways as `control_request` / `control_response`. This adapter sends `initialize`,
  `set_model`, `set_permission_mode`, `apply_flag_settings` (effort), `get_context_usage`, `get_usage`,
  `interrupt` and `stop_task`. Claude Code sends `can_use_tool` and is answered with
  `{"behavior": "allow", "updatedInput": ...}` (plus `updatedPermissions` for "allow always") or
  `{"behavior": "deny", "message": ...}`, and `hook_callback` for a callback id abc registered in this
  session's `initialize`, answered with the hook's output (`hook_answer`). Any other request it sends,
  a callback abc did not register included, is answered with an error, so it never waits on this side.
- Claude Code writes `system/init` at the start of every turn, not when it starts. So `SessionReady`
  comes first from the `initialize` reply (models, efforts, slash commands, version, mode), and once
  more when the first `init` line brings the tools and MCP servers. The second one carries the same
  `session_id` (a new session is started with `--session-id`); it completes the facts, it does not
  clear the conversation. A later `init` with another session id (after `/clear`) sends it again.
- Text and thinking stream as `stream_event` lines (the `--include-partial-messages` flag) and are
  parsed by `stream_events`, the same parser that reads every bridge job's stream.
- Background tasks (shell commands, sub-agents, agent-bridge jobs) arrive as `system` lines
  `task_started`, `task_progress`, `task_updated`, `task_notification`. They need
  `CLAUDE_AUTO_BACKGROUND_TASKS=1` and `MCP_PROTOCOL_NEGOTIATION=auto` in the child's environment.
  When one finishes after the turn ended, Claude Code starts a turn by itself: `TurnStarted(origin="agent")`.
  A bridge job's `task_progress` summary is the bridge's line for the job (`status_text.format_job_line`): the
  model it names (`status_text.line_model`) is sent as `ran_on`, the model asked for stays `model`.

The rules of `contract.py` hold here:

1. `SessionReady` is the first event. It is sent again when the session's facts change as a whole:
   the first `init` line (tools and MCP servers become known) and a new session id (`/clear`).
2. A turn is everything between `TurnStarted` and the `TurnEnded` with the same `turn_id`. Turns do
   not overlap. `send()` opens a user turn; a line of agent work with no turn open opens an agent one.
3. `Activity` and `ApprovalRequested` arrive only inside a turn. `TaskUpdated`, `UsageUpdated`,
   `StateChanged` and `CommandsChanged` may arrive at any time.
4. `message_delta` / `thinking_delta` pieces share their `item_id` (`<message id>:<block index>`)
   with the whole `message` / `thinking` that follows.
5. Tool calls and results pair by the tool use id; `parent_id` names the sub-agent's tool call.
6. An approval stays open until `answer()` or `ApprovalClosed`. `interrupt()` closes open approvals
   as `cancelled` before the turn's `TurnEnded("interrupted")`.
7. `send()` while a turn is running raises `Busy`; `steer()` sends into it (see Steering). `run_command()`
   raises `Unsupported`: Claude Code runs its commands from a "/name" message.
8. No method waits for Claude's reply; replies come back as events.
9. `SessionEnded` is the last event, whichever way the session stopped, and `events()` then ends.
15. `read_limits()` writes `get_usage {"skip_behaviors": true}`, which Claude Code 2.1.345 answered at once with no
   turn. Its reply's `rate_limits.limits[]` are the windows, one `RateLimit` per row with a percent (`LIMIT_NAMES`);
   `rate_limits_available` false, or no row with a percent, is an answer with no window. An error reply is the
   call's `CallFailed`, and so is a reply abc cannot read, one that does not come within `limits_seconds` (counted
   from before the line is written, so a Claude Code that has stopped reading is bounded too), or the session's
   end first.
   The windows Claude Code pushes itself (`rate_limit_event`) carry the same names, with labels for those it names.

Steering (contract rule 10), as seen on Claude Code 2.1.354. `steer()` writes the message as a `user` line with a `uuid`
of abc's, `priority: "next"` and `origin: {"kind": "human"}`; Claude Code puts words of its own around it. A
`command_lifecycle` line says what becomes of that uuid: `queued`, `started` once Claude Code has taken it up (after
the tool calls that run), `cancelled`, `completed`. `started` is the `SteerDelivered`. A `result` that comes with a
message not taken up, by those lines and by its own `user_message_uuids`, is not the end of abc's turn: Claude Code
starts a turn for the message by itself right after it, also after an error (an API error, `--max-turns`, a budget
spent), so the two are one turn here, as with `send_now()`, and abc never sends the message again. A message of
`steer()` and one of `send_now()` are answered in a turn each, the second's first. What waits is one list in sending
order (`_waiting`), and between a `result` and the next `init` the ending that result gave is held (`_between`): it is
the turn's own once nothing that waits can still start a turn, which is known when Claude Code cancelled it, answered a
`cancel_async_message` for it, or counts none in `queued_turn_count` though it had said `queued`. A stop takes back
what is not taken up with `cancel_async_message`. Only from
`STEER_VERSION` on, and not in the session of an `abc agent` job, whose messages keep going by `send_now()`; elsewhere
`Capabilities.steer` is off, `steer()` raises `Unsupported` and the screen queues the message.

Saved sessions. Claude Code lists no sessions over this route, so `Capabilities.sessions` stays off and `/clear`
and `/resume` keep Claude Code's own behaviour. For `abc -r` with no id the screen asks, before `start()`, for
`saved_sessions(options)`: the folder's sessions as Claude Code's own files say (`claude_sessions`, read only, in a
thread), from the config folder the child would use, with the sessions of the bridge's own Claude jobs named and
marked; and once one is picked, for `refusal_to_reopen(id)`, read again then: a line when a bridge job is running
in it, its stopped job's turn may still be running, or the bridge's jobs cannot be read, else None. `start()` with
`resume` checks the same before Claude Code starts: an id, or a session file's path, as a picked session; a name
(Claude Code resumes a session whose name or generated title matches it exactly, across the repository and
its worktrees) is refused (`NAME_HELD`) when it equals, ignoring case, the title of a session of this folder a bridge
job holds, and is otherwise passed on.

MCP servers (contract rule 16). `/mcp add` and `/mcp remove` change Claude Code's servers with its own commands, never
by writing its files here. `prepare_mcp_change` asks the running session which servers it has (the control request
`mcp_status`, bounded). The list holds every scope's servers together, so a name in it may be kept in another scope:
`replaces` is then not known, one line says so, and Claude Code decides at Yes. The reply's body is never given to the
wire log, and a close ends and waits for a command still running. `apply_mcp_change` runs `claude mcp add-json --scope
<scope> <name> -` with the entry as JSON on its input (so no secret value is on a command line), or `claude mcp remove
--scope <scope> <name>`, as a side process with the binary and child environment the session runs with, in the session's
folder, bounded. Success is exit 0 and a first line `Added ...` (`Removed ...`); Claude Code prints its refusals on
stdout with exit 0 too, and any other first line is the refusal. Scopes `user` (the default), `local` and `project`. A
change loads in
the next session. `claude mcp get` and `claude mcp list` are never run.

`--continue` is Claude Code's own: it reopens the folder's newest session. Before passing it, `start()` reads
whether the folder holds any saved session at all (`claude_sessions.any_saved_session`). Only when the folder was
read cleanly and holds none does it start a new session instead, without `--continue`, and say so: its
`SessionReady` carries `fresh_instead` (contract rule 11), with a `Notice` right after it. Anything not known
passes `--continue` as asked.

The small start (owner's decision). Measured on Claude Code 2.1.346, a session starts with about 49,000 tokens that
go again with every call, and two parts of them are large and rarely used. abc leaves each part named in
`SessionOptions.left_out` out of the session it starts: `connectors` (the claude.ai account's connectors, about 15,500
tokens) by `ENABLE_CLAUDEAI_MCP_SERVERS=false` in the child, which leaves local servers and a project's `.mcp.json`
on; `workflow` (8,600), `scheduling` (1,700) and `findings` (900) by naming their tools in `--disallowedTools`, which
takes a tool out of the model's context. Everything else Claude Code loads stays as it is. A value of that variable
in the user's own environment wins: abc does not set it then. A `--disallowedTools` (or `--disallowed-tools`) of the
user's in `extra_args` is taken out of them and its values go into abc's one flag after abc's own, so both lists hold
whatever Claude Code does with a flag given twice. Which parts are left out is the command line's to decide
(`cli.py`, from `--claude-with` or the settings file); left empty, Claude Code starts as it starts by itself.

The sub-agent adviser (owner's decision). Claude Code gives sub-agents the adviser (`advisorModel`) as it gives the
main agent, and has no switch to take it from sub-agents only. With `subagent-adviser` in `left_out`, abc registers
one `SubagentStart` hook in `initialize`, with no matcher, so for every agent type and for a resumed sub-agent too:

    "hooks": {"SubagentStart": [{"hookCallbackIds": ["abc_subagent_start"]}]}

Claude Code then asks before a sub-agent starts, as `{"subtype": "hook_callback", "callback_id": ..., "input":
{"hook_event_name": "SubagentStart", "agent_id": ..., "agent_type": ...}}`, and abc answers with `SUBAGENT_NOTE` as
`additionalContext`, which Claude Code adds to that sub-agent's context only. It is an instruction, not a guarantee.
A callback id abc did not register in this session's `initialize` (none at all with the part put back) is a request
this host does not handle, and gets the usual error answer, so Claude Code does not wait; abc's own id for another
event is answered with `{}`, a hook output that changes nothing. An answer that cannot be written is the process's
end, which the supervisor reports. Delegation itself is
unchanged. Without the part, `initialize` carries `"hooks": null`, as before.

abc's tool server (`toolsvc/launch.py`), with `claude` in `SessionOptions.tools_routes`. abc hands Claude Code the
`abc-tools` server for this session only, as one `--mcp-config=<JSON>` word beside the user's own servers (not
strict), and never with `claude mcp add` or a write to Claude Code's files. It offers `inspect` and `recall` only, and
is loaded at the start (`alwaysLoad`): measured on Claude Code 2.1.346 with Opus 5.5, its two tools add 653 tokens to
the start, while one ToolSearch call to find them costs a model call more. The two are approved in advance in every
mode by their full names, `mcp__abc-tools__inspect` and `mcp__abc-tools__recall`, in one word,
`--allowedTools=<the two>,<the user's own values>`: a user's `--allowedTools` (or `--allowed-tools`) in `extra_args`
is taken out and its values follow abc's, as `--disallowedTools` is merged, so neither list is lost and none of the
user's values becomes an argument of its own. An exact name approves that tool of that server only: not a third
tool on it, nor a tool of the same name on a server of another name. A server of the same name in the project's
`.mcp.json` is replaced by abc's for the session (checked on 2.1.346: `--mcp-config` wins). A user's
`--disallowedTools` naming either tool still refuses it. The server is told the session's folder, the window's
results id (`ClaudeOrchestrator.results_session`, below) and the state folder as the child sees it.

Big shell results (`big_results.claude_answer`), with `SessionOptions.claude_short_results`: abc registers one
`PostToolUse` hook for `Bash` and one for `PowerShell` in `initialize`, both with its callback id `RESULTS_HOOK`, and
answers it itself, off the event loop: a big result that is not a file read is kept under the state folder and the
model is given its ends and one line naming the `recall` call (the server on) or the file (off). A failed command
goes to `PostToolUseFailure`, which abc does not register, so it comes whole. Whatever goes wrong, the answer is `{}`,
which changes nothing: the result goes whole and the session goes on.

The results id (`results_session`): one per launch, for the server and the hook alike (see `toolsvc/launch.py`):
the id given to a new session with `--session-id`, or a UUID given to `--resume`; for `--continue` or a resume by
name, a new one of abc's own. `/clear` and a session opened in the window keep it: the server's environment cannot
change.
"""

from __future__ import annotations

import asyncio
import base64
import collections
import difflib
import json
import math
import os
import re
import time
import uuid
from collections.abc import AsyncIterator, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path, PureWindowsPath
from typing import Any

from agent_bridge.chat import big_results, mcp_edit, tools_policy
from agent_bridge.chat.contract import (
    PLAN_HEADING,
    PLAN_NO,
    PLAN_QUESTION,
    PLAN_YES,
    Activity,
    ApprovalClosed,
    ApprovalOption,
    ApprovalRequested,
    Busy,
    CallFailed,
    Capabilities,
    ChatEvent,
    Choice,
    CommandsChanged,
    ImageAttachment,
    McpChange,
    McpChanged,
    McpChangeReady,
    McpServer,
    MessageGuess,
    ModelChoice,
    Notice,
    OrchestratorError,
    Question,
    QuestionOption,
    RateLimit,
    SessionEnded,
    SessionInfo,
    SessionOptions,
    SessionReady,
    SlashCommand,
    StateChanged,
    SteerDelivered,
    SteerReturned,
    TaskUpdated,
    TurnEnded,
    TurnStarted,
    Unsupported,
    UsageUpdated,
    add_env,
)
from agent_bridge.chat.images import IMAGE_NO_BYTES, IMAGE_TOO_LARGE  # noqa: F401 - the route's refusals
from agent_bridge.chat.images import ImageError, attachment_bytes, elsewhere
from agent_bridge.chat.settings import CLAUDE_SUBAGENT_ADVISER
from agent_bridge.nesting import CLAUDE_SESSION_ENV, ENV_PARENT_JOB, ENV_PARENT_OWNER
from agent_bridge.status_text import line_model
from agent_bridge.stream_events import StreamEvent, StreamParser
from agent_bridge.toolsvc import launch as tools_launch

ROUTE_ARGS: tuple[str, ...] = (
    "-p",
    "--input-format", "stream-json",
    "--output-format", "stream-json",
    "--verbose",
    "--include-partial-messages",
    "--permission-prompt-tool", "stdio",
)

# Set in the child: without them Claude Code reports no background tasks on this route.
CHILD_ENV: dict[str, str] = {"CLAUDE_AUTO_BACKGROUND_TASKS": "1", "MCP_PROTOCOL_NEGOTIATION": "auto"}

# The small start (see the module's docstring): the variable that leaves the claude.ai connectors out, and the tools
# each other part removes from the model's context, by the part's name in `settings.CLAUDE_PARTS`.
CONNECTORS_ENV = "ENABLE_CLAUDEAI_MCP_SERVERS"
CONNECTORS_OFF = "false"
LEFT_OUT_TOOLS: dict[str, tuple[str, ...]] = {
    "workflow": ("Workflow",),
    "scheduling": ("ScheduleWakeup", "CronCreate", "CronDelete", "CronList"),
    "findings": ("ReportFindings",),
}
DISALLOWED_FLAGS = ("--disallowedTools", "--disallowed-tools")  # Claude Code's two names for the one flag
ALLOWED_FLAGS = ("--allowedTools", "--allowed-tools")  # the same, for the tools approved in advance
MCP_CONFIG_FLAG = "--mcp-config"
AGENT_TOOL = "Agent"  # Claude Code's own sub-agents, refused without `SessionOptions.own_agents`
BRIDGE_TOOLS = "mcp__agent-bridge"  # every tool of the bridge's server, refused without `SessionOptions.bridge_server`
TOOLS_ROUTE = "claude"  # this route's name in `SessionOptions.tools_routes`
# abc's hook for big shell results (see the module's docstring): its callback id and the tools it is given.
RESULTS_HOOK = "abc_big_results"
RESULTS_DEADLINE = 5.0  # seconds abc's big-results hook may take before the result goes whole
COUNTS_AT_CLOSE = 2.0  # seconds abc waits at close for counts lines still being written

# The sub-agent adviser (see the module's docstring): the part's name in `settings.CLAUDE_SWITCHES`, the id of abc's
# one hook, and the words every sub-agent is given at its start.
SUBAGENT_ADVISER = CLAUDE_SUBAGENT_ADVISER
SUBAGENT_HOOK = "abc_subagent_start"
SUBAGENT_NOTE = ("Do the task you were given yourself. Do not consult the advisor tool unless that task asks you "
                 "to.")

# Which CLAUDE_CODE_* variables reach Claude Code. Outside a Claude Code session all are the owner's own settings (a
# certificate, a proxy, "send nothing but the model's requests") and go on, but for a session's known marks. Inside one
# (`CLAUDECODE` is set) the unknown ones may be marks too, so only those below and the switches that turn a thing off do.
_KEEP_CLAUDE_CODE_ENV = frozenset({"CLAUDE_CODE_GIT_BASH_PATH", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX",
                                   "CLAUDE_CODE_OAUTH_TOKEN"})
_KEEP_CLAUDE_CODE_SWITCH = "CLAUDE_CODE_DISABLE_"
# Never passed on, as abc does the same thing itself: the effort (it would overrule `/effort` unseen), going on with a
# turn that was cut off, and the folder of a project's sessions, which abc looks up by Claude Code's own name for it.
_ABC_DECIDES_ENV = frozenset({"CLAUDE_CODE_EFFORT_LEVEL", "CLAUDE_CODE_RESUME_INTERRUPTED_TURN",
                              "CLAUDE_CODE_PROJECT_DIR_NAME"})

# Permission modes in the order Shift+Tab cycles them in Claude Code. `auto` is offered when a model
# supports it, `bypassPermissions` only when the session was started with it allowed.
MODE_CYCLE: tuple[Choice, ...] = (
    Choice("default", "Default", "Ask before edits and commands"),
    Choice("acceptEdits", "Accept edits", "Make file edits without asking"),
    Choice("plan", "Plan", "Read and plan; change nothing until the plan is approved"),
    Choice("auto", "Auto", "A classifier decides what needs asking"),
    Choice("bypassPermissions", "Bypass permissions", "Ask nothing"),
)
UNATTENDED_MODE = "bypassPermissions"  # asks nothing and is not held to the folder: never saved as a default
_OTHER_MODES = {"dontAsk": Choice("dontAsk", "Don't ask", "Refuse anything that would ask")}
# `--permission-mode` has no `default`; its `manual` starts in the mode the session reports as `default`.
_MODE_FLAG = {"default": "manual"}

# The levels `apply_flag_settings {"effortLevel"}` accepts (Claude Code's settings schema).
EFFORT_SETTING_LEVELS = ("low", "medium", "high", "xhigh")

BRIDGE_BACKEND = "claude"  # the backend name of the bridge's Claude jobs
CONTINUE_NONE = "There is no earlier Claude Code session in this folder, so this is a new session."
JOB_RUNNING = "A bridge job is running in Claude Code session {id}, so abc did not reopen it."
JOB_ORPHANED = ("The bridge that ran job {job} ended while the job was running, so its turn may still be running in "
                "Claude Code session {id}, and abc did not reopen it. Once that turn has ended, resume the session "
                "with a bridge job given confirm_prior_job_id={job}; abc can open it after that.")
JOB_UNSETTLED = ("Bridge job {job} was stopped, but its turn may still be running in Claude Code session {id}, so abc "
                 "did not reopen it.")
# a switch still on its way when the session ends: its one outcome (contract rule 8), before `SessionEnded`
ENDED_UNCONFIRMED = "The session ended before Claude Code confirmed the {what}."
_ENDED_WHAT = {"set_model": "model", "set_permission_mode": "mode", "apply_flag_settings": "thinking level"}
JOBS_UNKNOWN = ("abc could not check whether a bridge job is running in Claude Code session {id}, so it did not "
                "reopen it.")
# `-r NAME`: Claude Code resumes the session whose name or title matches NAME exactly, so a name equal to the title of
# a session a bridge job holds (running, stopped or left by an ended bridge) is refused (see Saved sessions)
NAME_HELD = ("A bridge job holds Claude Code session {id}, named {name}, so abc did not reopen it. Give the id of the "
             "session you want with -r.")

# Limits on request (contract rule 15): `get_usage`'s rows, each kind as the window the pushed `rate_limit_event`
# names the same way (`backends/claude.py`), with its label; a week scoped to one model is `seven_day_<model>`.
LIMITS_REQUEST = {"subtype": "get_usage", "skip_behaviors": True}
LIMITS_WAIT = 30.0  # seconds a `get_usage` reply is waited for (Claude Code 2.1.345 answered at once)
QUIET_LIMITS = "abc_trace_get_usage"  # the pending mark of abc's own read of the limits (`read_limits_quietly`)
LIMIT_NAMES = {"session": ("five_hour", "5-hour session"), "weekly_all": ("seven_day", "Week, all models")}
SCOPED_WEEK = "weekly_scoped"
SCOPED_LABEL = "Week, {model}"
PUSHED_LABELS = {"five_hour": "5-hour session", "seven_day": "Week, all models", "seven_day_opus": "Week, Opus",
                 "seven_day_sonnet": "Week, Sonnet"}
LIMITS_BUSY = "abc is reading the limits from Claude Code already: the answer comes in a moment."
LIMITS_UNANSWERED = "Claude Code did not report the limits within {seconds:g} seconds, so they were not read."
LIMITS_ENDED = "The session ended before Claude Code reported the limits."
LIMITS_UNREADABLE = "Claude Code reported the limits in a form abc cannot read, so they were not read."
# The first Claude Code whose running turn is known to take a `next` message and answer it (see Steering).
STEER_VERSION = (2, 1, 286)
NO_STEER = "This Claude Code cannot take a message into a running turn here; it is queued instead."
# The faster tier (contract rule 17): Claude Code's fast mode is not offered here.
NO_FAST = ("abc does not offer Claude Code's fast mode: it runs on usage credits bought apart, and Claude Code gives "
           "abc no way to read or set it.")
# An image that is empty or larger than `MAX_IMAGE_BYTES` is refused before a turn opens, in the words the agy route
# uses (`images.attachment_bytes`); a file given by its path is read off the event loop.
# The agent's own MCP servers (see MCP servers): where Claude Code keeps them, and every line the two calls send.
MCP_STATUS = "mcp_status"
MCP_SCOPES: tuple[Choice, ...] = (
    Choice("user", "User", "Every project of yours (.claude.json)"),
    Choice("local", "Local", "This project, for you only (.claude.json)"),
    Choice("project", "Project", "This project, for everyone who uses it (.mcp.json)"),
)
MCP_SCOPE_REFUSED = "Claude Code keeps MCP servers in these scopes: user (the default), local, project."
MCP_RUNS_ADD = "Claude Code runs: claude mcp add-json --scope {scope} {name} -"
MCP_ON_INPUT = "The entry is given on its input, not on the command line:"
MCP_RUNS_REMOVE = "Claude Code runs: claude mcp remove --scope {scope} {name}"
MCP_FILE = {
    "user": "It is kept in .claude.json in Claude Code's config folder.",
    "local": "It is kept in .claude.json in Claude Code's config folder, for this project only.",
    "project": "It is kept in .mcp.json in the project folder, {cwd}.",
}
MCP_NEXT_SESSION = "It loads in the next session."
MCP_GONE_NEXT_SESSION = "The running session keeps it until the next session."
MCP_IN_SESSION = ("This session has a server named {name}; abc cannot tell in which scope it is kept. Claude Code "
                  "decides: if it refuses, its line is shown and nothing is written.")
WIRE_HIDDEN = "(not logged by abc: it may hold secret values)"
MCP_LIST_REFUSED = "Claude Code did not list its MCP servers: {message}. Nothing was written."
MCP_LIST_UNANSWERED = "Claude Code did not list its MCP servers in time. Nothing was written."
MCP_LIST_ENDED = "The session ended before Claude Code listed its MCP servers. Nothing was written."
MCP_RUN_FAILED = "abc could not run Claude Code's command: {message}. Nothing was written."
MCP_RUN_UNANSWERED = "Claude Code's command did not end in time, so abc stopped it: the change is not confirmed."
MCP_RUN_ENDED = "The session ended before Claude Code's command did, so the change is not confirmed."
MCP_NO_OUTPUT = "Claude Code's command ended with exit code {code} and said nothing, so the change is not confirmed."

# The Orchestrator method behind each control request, for `CallFailed.call`.
_CALL_OF_REQUEST = {
    "initialize": "start",
    "set_model": "set_model",
    "set_permission_mode": "set_mode",
    "apply_flag_settings": "set_effort",
    "get_context_usage": "refresh_usage",
    "get_usage": "read_limits",
    "stop_task": "stop_task",
    "interrupt": "interrupt",
}

_COMMAND_TOOLS = {"Bash", "PowerShell"}
_QUESTION_TOOL = "AskUserQuestion"
_EDIT_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}
EDIT_PREVIEW_BYTES = 1_000_000  # a larger file is not read to show an edit of it
EDIT_PREVIEW_SECONDS = 5.0  # a read of the file for an edit's ask that takes longer: the ask opens without it
_BRIDGE_RUN_TOOL = re.compile(r"^mcp__agent[-_]bridge__run$")
_BRIDGE_JOB_STARTED = re.compile(r"server-side task ([A-Za-z0-9_.-]+?)\.?(?:\s|$)")
_BRIDGE_JOB_FIELD = re.compile(r'"job_id"\s*:\s*"([^"]+)"')
_TASK_KIND = {"local_bash": "shell", "local_agent": "agent"}
_TASK_DONE = {"completed": "finished", "failed": "failed", "stopped": "stopped", "killed": "stopped"}
_STDERR_KEPT = 20
_READ_CHUNK = 1 << 16


def host_env(base: Mapping[str, str] | None = None,
             extra: Mapping[str, str | None] | None = None) -> dict[str, str]:
    """The child's environment: `base` (this process's own by default) as a host, not a nested session.

    Drops what marks a running Claude Code session (`CLAUDE_SESSION_ENV`; inside such a session also every other
    `CLAUDE_CODE_*` variable that may be one), what abc decides itself (`_ABC_DECIDES_ENV`) and what marks a bridge job
    (`AGENT_BRIDGE_PARENT_JOB`, `AGENT_BRIDGE_PARENT_OWNER`). Everything else is kept, the two
    background-task variables are set, and `extra` is put over it last (`contract.add_env`); then the keys no session
    is handed (`keyed.session_withheld`: OpenRouter's) are taken out, whichever gave them.
    """
    from agent_bridge.backends.keyed import session_withheld, strip_env_var

    env = dict(os.environ if base is None else base)
    drop = {ENV_PARENT_JOB, ENV_PARENT_OWNER, *CLAUDE_SESSION_ENV, *_ABC_DECIDES_ENV}
    nested = any(key.upper() == "CLAUDECODE" for key in env)
    for key in list(env):
        upper = key.upper()
        maybe_mark = (nested and upper.startswith("CLAUDE_CODE_") and upper not in _KEEP_CLAUDE_CODE_ENV
                      and not upper.startswith(_KEEP_CLAUDE_CODE_SWITCH))
        if upper in drop or maybe_mark:
            env.pop(key)
    env.update(CHILD_ENV)
    env = add_env(env, extra)
    for name in session_withheld():
        strip_env_var(env, name)
    return env


def small_start_env(env: dict[str, str], left_out: frozenset[str]) -> dict[str, str]:
    """`env` with the claude.ai connectors left out when `left_out` names them, unless the environment already says
    whether they load (any case of the name, as Windows reads it): the user's own value wins."""
    if "connectors" in left_out and not any(key.upper() == CONNECTORS_ENV for key in env):
        env[CONNECTORS_ENV] = CONNECTORS_OFF
    return env


def _split_disallowed(extra: Sequence[str], flags: Sequence[str] = DISALLOWED_FLAGS) -> tuple[list[str], list[str]]:
    """`extra` without the user's `--disallowedTools` flags (or those of `flags`), and the values they gave, each as it
    was given: the word after `=`, or every word after the flag up to the next one that starts with `-`, as Claude
    Code reads it. Nothing from a `--` on is a flag: it is kept, as it was, at the end of what is left."""
    rest: list[str] = []
    values: list[str] = []
    taking = False  # in the words that follow a flag given without `=`
    extra = list(extra)
    end = extra.index("--") if "--" in extra else len(extra)
    for word in extra[:end]:
        name, eq, value = word.partition("=")
        if name in flags:
            taking = not eq
            if eq:
                values.append(value)
        elif taking and not word.startswith("-"):
            values.append(word)
        else:
            taking = False
            rest.append(word)
    return rest + extra[end:], values


def _in_thread(function: Callable[..., Any], *args: Any, **kwargs: Any) -> asyncio.Future[Any]:
    """`function(*args, **kwargs)` in a daemon thread of its own, as a future of the running loop: unlike the loop's
    executor, a thread stuck on a slow disk never holds up abc's exit."""
    import threading

    loop = asyncio.get_running_loop()
    future: asyncio.Future[Any] = loop.create_future()

    def settle(outcome: tuple[bool, Any]) -> None:
        if future.done():
            return
        ok, value = outcome
        future.set_result(value) if ok else future.set_exception(value)

    def run() -> None:
        try:
            outcome: tuple[bool, Any] = (True, function(*args, **kwargs))
        except BaseException as exc:  # noqa: BLE001 - handed to the waiting side
            outcome = (False, exc)
        try:
            loop.call_soon_threadsafe(settle, outcome)
        except RuntimeError:
            pass  # the loop has closed: nobody waits

    threading.Thread(target=run, name="abc-results-hook", daemon=True).start()
    return future


def initialize_hooks(left_out: frozenset[str], short_results: bool = False,
                     share: bool = False) -> dict[str, Any] | None:
    """The hooks abc registers in `initialize`: its `SubagentStart` hook, with no matcher, when `left_out` names the
    sub-agent adviser or the work record is shared with sub-agents (`share`); its `PostToolUse` hook for each shell
    (`big_results.CLAUDE_TOOLS`) with `short_results`; otherwise none, as Claude Code starts by itself."""
    hooks: dict[str, Any] = {}
    if SUBAGENT_ADVISER in left_out or share:
        hooks["SubagentStart"] = [{"hookCallbackIds": [SUBAGENT_HOOK]}]
    if short_results:
        hooks["PostToolUse"] = [{"matcher": tool, "hookCallbackIds": [RESULTS_HOOK]}
                                for tool in big_results.CLAUDE_TOOLS]
    return hooks or None


def hook_answer(req: Mapping[str, Any], *, adviser: bool = True, share: bool = False) -> dict[str, Any]:
    """The output of the hook a `hook_callback` request for one of abc's own callback ids runs: for abc's
    `SubagentStart` hook, `SUBAGENT_NOTE` (with `adviser`) and the work record's line (`record_cli.SUBAGENT_LINE`,
    with `share`), and for any other event `{}`, which lets Claude Code go on unchanged."""
    from agent_bridge.chat.record_cli import SUBAGENT_LINE

    given = req.get("input")
    event = given.get("hook_event_name") if isinstance(given, dict) else None
    notes = [note for note, on in ((SUBAGENT_NOTE, adviser), (SUBAGENT_LINE, share)) if on]
    if req.get("callback_id") == SUBAGENT_HOOK and event in (None, "SubagentStart") and notes:
        return {"hookSpecificOutput": {"hookEventName": "SubagentStart", "additionalContext": "\n\n".join(notes)}}
    return {}


APPEND_SYSTEM_PROMPT_FLAG = "--append-system-prompt"
APPEND_SYSTEM_PROMPT_FILE_FLAG = "--append-system-prompt-file"


def _split_appended(extra: Sequence[str]) -> tuple[list[str], list[str], bool]:
    """`extra` without the user's `--append-system-prompt` flags, the texts they gave (the word after `=`, or the one
    word after the flag, whatever it starts with), and whether the user gives `--append-system-prompt-file`. Nothing
    from a `--` on is a flag: it is kept, as it was, at the end of what is left."""
    extra = list(extra)
    end = extra.index("--") if "--" in extra else len(extra)
    rest: list[str] = []
    texts: list[str] = []
    from_file = False
    at = 0
    while at < end:
        word = extra[at]
        name, eq, value = word.partition("=")
        if name == APPEND_SYSTEM_PROMPT_FLAG:
            if eq:
                texts.append(value)
            elif at + 1 < end:
                texts.append(extra[at + 1])
                at += 1
            at += 1
            continue
        from_file = from_file or name == APPEND_SYSTEM_PROMPT_FILE_FLAG
        rest.append(word)
        at += 1
    return rest + extra[end:], texts, from_file


def build_args(options: SessionOptions, *, session_id: str | None = None, tools_server: str | None = None,
               approved: Sequence[str] | None = None) -> list[str]:
    """The `claude` arguments after the executable, for `options`. With the small start, abc's `--disallowedTools`
    comes right after the route's own flags as one word, `--disallowedTools=<abc's tools>,<the user's values>`, a
    comma list as Claude Code reads it: the user's own values from `extra_args` are kept in it as text, whatever they
    start with, so none of them can become an argument of its own. `tools_server` is the `--mcp-config` JSON of abc's
    tool server; with it, `--mcp-config=<it>` follows, and `--allowedTools=<approved>,<the user's values>`, merged the
    same way, `approved` being the tools of it abc approves in advance (both by default; none: no `--allowedTools`
    of abc's). Nothing after the user's `--` is read as a flag."""
    args = list(ROUTE_ARGS)
    extra = list(options.extra_args)
    tools = [tool for part, names in LEFT_OUT_TOOLS.items() if part in options.left_out for tool in names]
    tools += [*(() if options.own_agents else (AGENT_TOOL,)), *(() if options.bridge_server else (BRIDGE_TOOLS,))]
    if tools:
        extra, theirs = _split_disallowed(extra)
        args.append(f"{DISALLOWED_FLAGS[0]}=" + ",".join([*tools, *(value for value in theirs if value)]))
    if tools_server is not None:
        args.append(f"{MCP_CONFIG_FLAG}={tools_server}")
        names = tools_launch.claude_names() if approved is None else tuple(approved)
        if names:
            extra, theirs = _split_disallowed(extra, ALLOWED_FLAGS)
            args.append(f"{ALLOWED_FLAGS[0]}=" + ",".join([*names, *(v for v in theirs if v)]))
    if options.model:
        args += ["--model", options.model]
    if options.effort:
        args += ["--effort", options.effort]
    if options.mode:
        args += ["--permission-mode", _MODE_FLAG.get(options.mode, options.mode)]
    if options.skip_permissions:
        args.append("--dangerously-skip-permissions")
    if options.guess:
        args += ["--prompt-suggestions", "true"]
    if options.resume:
        args += ["--resume", options.resume]
    elif options.continue_last:
        args.append("--continue")
    elif session_id:
        args += ["--session-id", session_id]
    if options.chrome:
        args.append("--chrome")
    if options.skills is not None and (settings := options.skills.of(options.resume)):
        args += [tools_policy.SETTINGS_FLAG, settings]
    from agent_bridge.chat.record_cli import STANDING_LINE

    # abc's standing lines: the work record's when it is on and shared, and how a lead starts sub-agents
    standing = [*((STANDING_LINE,) if options.share_note else ()),
                *((options.agents_note,) if options.agents_note else ()),
                *((told,) if options.tools is not None and (told := options.tools.of(options.resume)) else ())]
    if standing:
        # One flag: the user's own appended texts first, then the lines, so neither is lost to the other. With the
        # user's own `--append-system-prompt-file` abc adds nothing: how Claude Code takes both is not known.
        rest, theirs, from_file = _split_appended(extra)
        if not from_file:
            extra = rest
            args += [APPEND_SYSTEM_PROMPT_FLAG, "\n\n".join([*(text for text in theirs if text), *standing])]
    args += extra
    return args


@dataclass
class _Approval:
    request_id: str
    kind: str
    tool: str
    input: dict[str, Any]
    suggestions: list[Any]
    options: tuple[ApprovalOption, ...]


@dataclass
class _Task:
    kind: str = ""
    label: str | None = None
    item_id: str | None = None
    job_id: str | None = None
    backend: str | None = None
    name: str | None = None
    model: str | None = None
    ran_on: str | None = None  # a bridge job's model as its status line last named it (`TaskUpdated.ran_on`)
    ended: str | None = None  # the end state already sent, so a repeat of it is sent only with news


@dataclass
class _Pending:
    subtype: str
    value: Any = None


@dataclass
class _Sent:
    """A message sent into the running turn, until what became of it is known (see Steering)."""

    message_id: str
    now: bool  # by `send_now()`, else by `steer()`
    state: str = "sent"  # then "queued", "taken" (its turn is about to begin) or "gone" (Claude Code has it no more)


@dataclass
class _Facts:
    session_id: str | None = None
    model: str | None = None
    effort: str | None = None
    mode: str | None = None
    tools: tuple[str, ...] = ()
    mcp: tuple[McpServer, ...] = ()
    commands: tuple[SlashCommand, ...] = ()
    command_names: frozenset[str] = frozenset()
    version: str | None = None
    models: list[dict[str, Any]] = field(default_factory=list)


class ClaudeOrchestrator:
    """`Orchestrator` for Claude Code over its stream-json route. See the module docstring.

    `command` is the argv that starts Claude Code (a test passes a stand-in script); by default it is
    found the way the bridge finds `claude`: from `claude_bin`, else `AGENT_BRIDGE_CLAUDE_BIN` (from `base_env`
    when given, else this process's environment), else PATH. `base_env` replaces this process's
    environment as the base of the child's. `wire_log` is called with `("in"|"out", object)` for every
    JSON line read or written, for a live check to print. `limits_seconds` bounds the wait for `read_limits`'s
    reply.
    """

    name = "claude"

    def __init__(
        self,
        *,
        command: Sequence[str] | None = None,
        claude_bin: str | None = None,
        base_env: Mapping[str, str] | None = None,
        wire_log: Callable[[str, Any], None] | None = None,
        close_grace_seconds: float = 3.0,
        interrupt_grace_seconds: float = 20.0,
        new_session_id: Callable[[], str] = lambda: str(uuid.uuid4()),
        bridge_state_dir: Path | None = None,
        limits_seconds: float = LIMITS_WAIT,
        mcp_seconds: float = mcp_edit.SECONDS,
    ) -> None:
        self._command = list(command) if command else None
        self._bridge_state_dir = Path(bridge_state_dir) if bridge_state_dir is not None else None
        self._claude_bin = claude_bin
        self._base_env = base_env
        self._wire_log = wire_log
        self._close_grace = close_grace_seconds
        self._interrupt_grace = interrupt_grace_seconds
        self.stop_bound = interrupt_grace_seconds  # a stopped turn has ended by then, confirmed or not
        self._limits_wait = limits_seconds
        self._limits_timer: asyncio.TimerHandle | None = None  # the bound of the `get_usage` on its way
        self._stale = False
        self._new_session_id = new_session_id

        self._queue: asyncio.Queue[ChatEvent] = asyncio.Queue()
        self._parser = StreamParser("claude")
        self._proc: asyncio.subprocess.Process | None = None
        self._managed: Any = None
        self._tasks: list[asyncio.Task[Any]] = []
        self._reader: asyncio.Task[None] | None = None
        self._write_lock = asyncio.Lock()
        self._stderr: collections.deque[str] = collections.deque(maxlen=_STDERR_KEPT)

        self._options: SessionOptions | None = None
        self._facts = _Facts()
        self._requested_model: str | None = None
        self._ready_sent = False
        self._fresh_instead = False  # `--continue` found no session: a new one, said at SessionReady
        self._init_seen = False
        self._started = False
        self._closing = False
        self._ended = False
        self._waiting: dict[str, _Sent] = {}  # sent into the turn, by Claude Code's id for each, in sending order
        # Claude Code's turn has ended, the one it starts for them has not begun: how it ended (`_close_turn`'s words)
        self._between: dict[str, Any] | None = None

        self._turn_id: str | None = None
        self._turn_count = 0
        self._interrupting = False
        self._refused = False  # the plan refused the running turn for its usage limit
        self._interrupt_watch: asyncio.Task[None] | None = None

        self._request_count = 0
        self._pending: dict[str, _Pending] = {}
        # what a line of Claude Code's own reported while a switch to that value waited for its reply: the reply is the
        # switch's outcome, and the value goes out on its own only once no switch to it waits any more (`_release`)
        self._held_state: dict[str, str] = {}
        self._approvals: dict[str, _Approval] = {}
        # asks held while the file of an edit is read for its preview, off the loop: each opens in the order they came,
        # and one closed meanwhile (a cancel, an interrupt, the turn's end) never opens (`_open_later`)
        self._unshown: set[str] = set()
        self._opening: asyncio.Task[None] | None = None  # the last ask held: the next waits for it
        self._hook_ids: frozenset[str] = frozenset()  # the callback ids abc registered in this session's `initialize`
        self._tool_parent: dict[str, str | None] = {}
        self._bridge_runs: dict[str, dict[str, str | None]] = {}
        self._task_info: dict[str, _Task] = {}
        self._changes = mcp_edit.Changes(self._emit, mcp_seconds)  # `/mcp add` and `/mcp remove` (rule 16)
        # abc's own counts (`trace.py`): given the raw lines when set; None, and nothing is counted, by default
        self.trace: Any = None
        # abc's own reads of the limits (`read_limits_quietly`) that a `/usage` read took over, by request id: the
        # one reply answers both.
        self._quiet_also: dict[str, asyncio.Future[Any]] = {}
        # The current results id (see the module's docstring): the session's own id, once known, while the tool
        # server or the big-results hook is on; the state folder both use, as the child sees it; whether the tool
        # server is given (`_results_server`) and reported connected with `recall` in the tools (`_results_recall`);
        # the launch's files for the server (`tools_launch.LaunchFiles`); the lines said at start about it.
        self.results_session: str | None = None
        self._results_state: Path | None = None
        self._results_on = False
        self._results_server = False
        self._results_recall = False
        self._recall_denied = False  # the user's own rules deny `recall`: the hook's note names the file
        self._launch_files: tools_launch.LaunchFiles | None = None
        self._pointer_failed = False  # the last pointer write failed: the notes name the file
        self._rules_at: tuple[str, dict[str, str], tuple[str, ...]] | None = None  # cwd, env, extra: for each turn
        self._deny_written: dict[str, Any] | None = None  # the deny file's content as last written
        self.launch_id = str(uuid.uuid4())  # this window's launch: its files' folder, and the id its count lines carry
        self._tools_lines: list[str] = []
        self._hook_work: set[asyncio.Task[Any]] = set()
        self._count_lines: set[asyncio.Future[Any]] = set()  # counts lines being written, waited for briefly at close

    # --- saved sessions, before start ---------------------------------------------------------

    async def saved_sessions(self, options: SessionOptions) -> list[SessionInfo]:
        """The folder's saved Claude Code sessions, newest first (see Saved sessions)."""
        from agent_bridge.chat import claude_sessions

        jobs = await self._jobs()
        config = claude_sessions.config_dir(host_env(self._base_env, options.env))
        return await asyncio.to_thread(claude_sessions.saved_sessions, config, options.cwd, jobs or {})

    async def refusal_to_reopen(self, session_id: str) -> str | None:
        """Why a picked session is not to be reopened now, or None (see Saved sessions)."""
        jobs = await self._jobs()
        if jobs is None:
            return JOBS_UNKNOWN.format(id=session_id)
        job = jobs.get(session_id)
        if job is not None and job.running:
            return JOB_RUNNING.format(id=session_id)
        if job is not None and job.unsettled:
            return (JOB_ORPHANED if job.ended else JOB_UNSETTLED).format(job=job.unsettled, id=session_id)
        return None

    async def _refusal_to_resume(self, wanted: str, options: SessionOptions) -> str | None:
        """Why `--resume wanted` is not to be started now, or None. Claude Code takes a session id, a session file's
        path or a session's name. An id, or a path named by its id, is checked as a picked session is. A name is
        refused when it equals, ignoring case, the title of a session of this folder that a bridge
        job is running in or has not settled, read from the session's own file; jobs that cannot be read refuse it
        as they refuse an id."""
        session_id = _session_id(wanted)
        if session_id is not None:
            return await self.refusal_to_reopen(session_id)
        jobs = await self._jobs()
        if jobs is None:
            return JOBS_UNKNOWN.format(id=wanted)
        held = [sid for sid, job in jobs.items() if job.running or job.unsettled]
        if not held:
            return None
        from agent_bridge.chat import claude_sessions

        config = claude_sessions.config_dir(host_env(self._base_env, options.env))
        titles = await asyncio.to_thread(_titles_of, config, options.cwd, held)
        name = wanted.casefold()
        for sid in held:
            title = titles.get(sid)
            if title and name == title.strip().casefold():
                return NAME_HELD.format(id=sid, name=wanted)
        return None

    def configured_claude_bin(self) -> str | None:
        """The Claude Code binary named for this route: `claude_bin`, else `AGENT_BRIDGE_CLAUDE_BIN` as the bridge's own
        Claude jobs read it, else None (found on PATH)."""
        if self._claude_bin:
            return self._claude_bin
        env = os.environ if self._base_env is None else self._base_env
        return (env.get("AGENT_BRIDGE_CLAUDE_BIN") or "").strip() or None

    async def _nothing_to_continue(self, options: SessionOptions) -> bool:
        """Whether the folder was read cleanly and holds no saved session (see `--continue` above)."""
        from agent_bridge.chat import claude_sessions

        config = claude_sessions.config_dir(host_env(self._base_env, options.env))
        try:
            found = await asyncio.to_thread(claude_sessions.any_saved_session, config, options.cwd)
        except Exception:  # noqa: BLE001 - not known: Claude Code's own --continue decides
            return False
        return found is False

    async def _jobs(self) -> dict[str, Any] | None:
        """The bridge's Claude jobs by session id, read in a thread; None when they cannot be known."""
        if self._bridge_state_dir is None:
            return {}
        from agent_bridge.chat.agy import _read_jobs

        try:
            return await asyncio.to_thread(_read_jobs, self._bridge_state_dir, BRIDGE_BACKEND)
        except Exception:  # noqa: BLE001 - whatever went wrong, the jobs are not known
            return None

    # --- the Orchestrator methods -------------------------------------------------------------

    async def start(self, options: SessionOptions) -> None:
        if self._started:
            raise OrchestratorError("This session was already started.")
        self._started = True
        self._options = options
        self._requested_model = options.model
        self._facts.model = options.model
        self._facts.effort = options.effort
        self._facts.mode = options.mode
        session_id = None
        if options.continue_last and not options.resume and await self._nothing_to_continue(options):
            self._fresh_instead = True
            options = self._options = replace(options, continue_last=False)
        if options.resume:
            # an id given at start is checked as a picked one is, before anything starts; a name as it can be
            refusal = await self._refusal_to_resume(options.resume.strip(), options)
            if self._ended or self._closing:
                return  # closed meanwhile: nothing is started
            if refusal is not None:
                self._ended = True
                self._queue.put_nowait(SessionEnded("failed_to_start", None, refusal))
                return
            self._facts.session_id = options.resume
        elif not options.continue_last:
            session_id = self._new_session_id()
            self._facts.session_id = session_id

        from agent_bridge.process_control import spawn_managed_process

        argv: list[str] = list(self._command or [self.configured_claude_bin() or "claude"])
        try:
            if self._command:
                base = list(self._command)
            else:
                from agent_bridge.backends.claude import resolve_claude_command

                base = resolve_claude_command(self.configured_claude_bin())
            env = small_start_env(host_env(self._base_env, options.env), options.left_out)
            tools_launch.clean_env(tools_launch.absolute_state(env))
            server, approved = await asyncio.to_thread(self._tools_at_start, options, env, session_id)
            argv = [*base, *build_args(options, session_id=session_id, tools_server=server, approved=approved)]
            self._proc, self._managed = await spawn_managed_process(
                *argv,
                cwd=options.cwd,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
            )
        except Exception as exc:  # a missing binary, a missing folder, a refused process
            self._ended = True
            self._queue.put_nowait(SessionEnded("failed_to_start", None,
                                                f"could not start {argv[0]}: {type(exc).__name__}: {exc}"))
            return

        self._reader = asyncio.create_task(self._read_stdout())
        self._tasks += [self._reader, asyncio.create_task(self._read_stderr()), asyncio.create_task(self._supervise())]
        try:
            hooks = initialize_hooks(options.left_out, options.claude_short_results, options.share_note)
            self._hook_ids = frozenset(hook_id for groups in (hooks or {}).values() for group in groups
                                       for hook_id in group["hookCallbackIds"])
            await self._control({"subtype": "initialize", "hooks": hooks})
        except OrchestratorError:
            pass  # the supervisor reports the exit

    def _tools_at_start(self, options: SessionOptions, env: dict[str, str],
                        session_id: str | None) -> tuple[str | None, tuple[str, ...] | None]:
        """The tool server's `--mcp-config` (None: not given) and the tools of it approved in advance, worked out at
        start from the user's settings (`tools_policy.claude_policy`), with the launch's files written; the results
        id the session starts with. Off the event loop: it reads files."""
        self._results_on = TOOLS_ROUTE in options.tools_routes or options.claude_short_results
        if not self._results_on:
            return None, None
        self._results_state = tools_launch.state_dir_of(env)
        known = session_id or options.resume
        self.results_session = known.lower() if tools_launch.is_results_id(known) else None
        if TOOLS_ROUTE not in options.tools_routes:
            return None, None
        policy = tools_policy.claude_policy(options.cwd, env, options.extra_args)
        self._tools_lines = policy.lines()
        if policy.no_server:
            return None, None
        try:
            files = tools_launch.LaunchFiles(self._results_state, self.launch_id)
            files.write_deny(policy.deny_content())
            files.point(self.results_session)
        except OSError as exc:
            self._tools_lines = [tools_policy.NO_SERVER.format(why=tools_policy.launch_refused(exc))]
            return None, None
        self._launch_files = files
        self._rules_at = (options.cwd, dict(env), tuple(options.extra_args))
        self._deny_written = policy.deny_content()
        self._results_server = True
        self._recall_denied = "recall" not in policy.offered()
        return (tools_launch.claude_mcp_config(options.cwd, files, offer=policy.offered(), counts=options.tracing),
                policy.approved())

    def _refresh_rules(self) -> list[str]:
        """The user's permission rules resolved again (each turn: Claude Code reloads them too), and the server's
        deny file rewritten when they changed; the lines to say. Off the event loop: it reads files."""
        files, given = self._launch_files, self._rules_at
        if files is None or given is None:
            return []
        before = self._deny_written
        try:
            content = tools_policy.claude_policy(*given, rules_only=True).deny_content()
        except Exception as exc:  # noqa: BLE001 - the rules are unknown now: inspect refuses every read
            kept = before if isinstance(before, dict) and "patterns" in before else {"patterns": [], "refuse": []}
            content = {"patterns": kept["patterns"], "refuse": kept["refuse"],
                       "off": f"abc could not read your settings again ({type(exc).__name__})"}
        self._deny_written = content
        if content == before:
            return []
        try:
            files.write_deny(content)
        except OSError as exc:
            self._deny_written = {"not written": True}  # tried again at the next turn
            self._recall_denied = True  # the notes name the file from here
            stale = isinstance(exc, tools_launch.PointerStale)
            then = tools_policy.RULES_STALE if stale else tools_policy.RULES_BLANKED
            return [tools_policy.RULES_NOT_WRITTEN.format(why=type(exc).__name__, then=then)]
        out = []
        if content["off"] and not (before or {}).get("off"):
            out.append(tools_policy.RULES_NOW_OFF.format(why=content["off"]))
        for tool in content["refuse"]:
            if tool not in (before or {}).get("refuse", ()):
                out.append(tools_policy.RULES_NOW_TOOL.format(tool=tool))
        if "recall" in content["refuse"]:
            self._recall_denied = True
        return out

    async def _rules_before_turn(self) -> None:
        """`_refresh_rules` before a turn starts, its lines said; whatever goes wrong only costs the refresh."""
        if self._launch_files is None:
            return
        try:
            lines = await asyncio.to_thread(self._refresh_rules)
        except Exception as exc:  # noqa: BLE001 - never the old rules: the deny file is emptied, so both refuse
            files = self._launch_files
            self._deny_written = {"not written": True}
            self._recall_denied = True
            clean = files is not None and await asyncio.to_thread(tools_launch.blank, files.deny_file)
            then = tools_policy.RULES_BLANKED if clean else tools_policy.RULES_STALE
            lines = [tools_policy.RULES_NOT_WRITTEN.format(why=type(exc).__name__, then=then)]
        for line in lines:
            self._emit(Notice(line, always=True))

    def _point_results(self, session_id: str | None) -> None:
        """The session the window shows is now `session_id` (its first `init`, `/clear`): the results id follows it,
        for the hook and, through the pointer file, the server."""
        if not self._results_on:
            return
        self.results_session = session_id.lower() if tools_launch.is_results_id(session_id) else None
        if self._launch_files is not None:
            try:
                self._launch_files.point(self.results_session)
                self._pointer_failed = False
            except OSError as exc:
                # The server then reads no session (its newest pointer is emptied or gone), or, when even that
                # failed, maybe the earlier one: either way the notes name the file, and one line says which.
                self._pointer_failed = True
                stale = isinstance(exc, tools_launch.PointerStale)
                then = tools_policy.POINTER_STALE if stale else tools_policy.POINTER_BLANKED
                self._emit(Notice(tools_policy.POINTER_NOT_WRITTEN.format(why=type(exc).__name__, then=then),
                                  always=True))

    async def events(self) -> AsyncIterator[ChatEvent]:
        while True:
            event = await self._queue.get()
            yield event
            if isinstance(event, SessionEnded):
                return

    async def send(self, text: str, attachments: Sequence[ImageAttachment] = ()) -> None:
        self._require_running()
        if self._turn_id is not None:
            raise Busy("A turn is still running.")
        content = await _image_blocks(attachments)
        content.append({"type": "text", "text": text})
        await self._rules_before_turn()  # the user's rules as they are now reach the server before the turn
        if self._turn_id is not None:
            raise Busy("A turn is still running.")
        self._open_turn("user")
        try:
            await self._write({"type": "user", "message": {"role": "user", "content": content}})
        except OrchestratorError:
            raise  # the supervisor ends the turn when the process is gone

    async def steer(self, message_id: str, text: str, attachments: Sequence[ImageAttachment] = ()) -> None:
        """What Enter does in Claude Code's own window: Claude reads the message in this turn, once the tool calls that
        run have ended (see Steering)."""
        if not self._steers():
            raise Unsupported(NO_STEER)
        content = await self._content_for_turn(message_id, text, attachments)
        if content is None:
            return
        sent = str(uuid.uuid4())
        self._waiting[sent] = _Sent(message_id, now=False)
        try:
            await self._write({"type": "user", "uuid": sent, "priority": "next", "origin": {"kind": "human"},
                               "parent_tool_use_id": None, "message": {"role": "user", "content": content}})
        except OrchestratorError:
            if self._waiting.pop(sent, None) is not None:
                raise

    def _steers(self) -> bool:
        """Whether `steer()` works here (see Steering); a version not known is not new enough."""
        if self._options is not None and ENV_PARENT_JOB in (self._options.env or {}):
            return False
        version = re.match(r"(\d+)\.(\d+)\.(\d+)", self._facts.version or "")
        return version is not None and tuple(map(int, version.groups())) >= STEER_VERSION

    async def _content_for_turn(self, message_id: str, text: str,
                                attachments: Sequence[ImageAttachment]) -> list[dict[str, Any]] | None:
        """The content of a message for the running turn; None, and the message given back, when no turn can take it."""
        self._require_running()
        content = None
        if self._turn_id is not None and not self._interrupting:
            content = [*await _image_blocks(attachments), {"type": "text", "text": text}]
        if self._turn_id is None or self._interrupting:  # also when it ended, or was stopped, while a file was read
            self._emit(SteerReturned(message_id, "no_turn" if self._turn_id is None else "stopped"))
            return None
        return content

    async def send_now(self, message_id: str, text: str, attachments: Sequence[ImageAttachment] = ()) -> None:
        """What Ctrl+Enter does in Claude Code's own window: running commands and sub-agents go on in the background
        and Claude reads the message next. Claude Code ends its turn with a `result` and takes up every message that
        waits, together, in a turn of its own, whose `init` line is the sign of it. Here the two are one turn
        (`_on_result`)."""
        content = await self._content_for_turn(message_id, text, attachments)
        if content is None:
            return
        sent = str(uuid.uuid4())
        self._waiting[sent] = _Sent(message_id, now=True)
        try:
            await self._control({"subtype": "background_tasks"})
            await self._write({"type": "user", "uuid": sent, "priority": "now",
                               "message": {"role": "user", "content": content}})
        except OrchestratorError:
            if self._waiting.pop(sent, None) is not None:
                raise

    async def interrupt(self) -> None:
        if self._turn_id is None or self._proc is None or self._ended:
            return
        self._interrupting = True
        for approval in list(self._approvals.values()):
            await self._respond(approval.request_id, {
                "behavior": "deny", "message": "The user interrupted the turn.", "interrupt": True,
            })
        self._close_approvals("cancelled")
        # not taken up yet: it goes back to the user, not into a turn after the stop
        for sent in [s for s, m in self._waiting.items() if m.state in ("sent", "queued")]:
            await self._control({"subtype": "cancel_async_message", "message_uuid": sent}, value=sent)
        await self._control({"subtype": "interrupt"})
        turn = self._turn_id
        if self._interrupt_watch is None or self._interrupt_watch.done():
            self._interrupt_watch = asyncio.create_task(self._end_interrupt_if_stuck(turn))

    async def answer(
        self,
        request_id: str,
        option_id: str,
        *,
        edited_input: dict[str, Any] | str | None = None,
        message: str | None = None,
        answers: Mapping[str, Sequence[str]] | None = None,
    ) -> None:
        approval = self._approvals.get(request_id)
        if approval is None:
            raise OrchestratorError(f"No open approval {request_id}.")
        option = next((o for o in approval.options if o.id == option_id), None)
        if option is None:
            raise OrchestratorError(f"Approval {request_id} has no option {option_id!r}.")
        if option.kind == "deny":
            body: dict[str, Any] = {"behavior": "deny", "message": message or "The user refused this."}
        else:
            updated = _edited(approval, edited_input)
            if answers is not None:
                # Claude Code keys the answers by the question's own text; several choices are one string.
                updated = {**updated, "answers": {key: ", ".join(value) for key, value in answers.items()}}
            body = {"behavior": "allow", "updatedInput": updated}
            if option.kind == "allow_always":
                body["updatedPermissions"] = approval.suggestions
        self._approvals.pop(request_id, None)
        await self._respond(request_id, body)
        self._emit(ApprovalClosed(request_id, "answered"))

    async def set_model(self, model: str, effort: str | None = None) -> None:
        self._require_running()
        if effort is not None:
            self._check_effort(effort)
        self._requested_model = model
        await self._control({"subtype": "set_model", "model": model}, value=model)
        if effort is not None:
            await self.set_effort(effort)

    async def set_effort(self, effort: str) -> None:
        self._require_running()
        self._check_effort(effort)
        await self._control({"subtype": "apply_flag_settings", "settings": {"effortLevel": effort}}, value=effort)

    async def set_mode(self, mode: str) -> None:
        self._require_running()
        await self._control({"subtype": "set_permission_mode", "mode": mode}, value=mode)

    async def refresh_usage(self) -> None:
        self._require_running()
        await self._control({"subtype": "get_context_usage"})

    async def read_limits(self) -> None:
        """`get_usage`, one at a time (contract rule 15): its reply, its bound or the session's end is its outcome."""
        self._require_running()
        if any(request.subtype == LIMITS_REQUEST["subtype"] for request in self._pending.values()):
            raise Busy(LIMITS_BUSY)
        quiet = next((request_id for request_id, request in self._pending.items()
                      if request.subtype == QUIET_LIMITS and not request.value.done()), None)
        if quiet is not None:  # abc's own read is on its way: this read takes it over, one get_usage for both
            self._quiet_also[quiet] = self._pending[quiet].value
            self._pending[quiet] = _Pending(LIMITS_REQUEST["subtype"], None)
            self._limits_timer = asyncio.get_running_loop().call_later(
                self._limits_wait, self._limits_unanswered, quiet)
            return
        # As `_control` does, with the bound started before the line is written: a Claude Code that has stopped
        # reading holds the write, and the call still gets its outcome, and the next `/usage` is not Busy for good.
        self._request_count += 1
        request_id = f"chat_{self._request_count}"
        self._pending[request_id] = _Pending(LIMITS_REQUEST["subtype"], None)
        self._limits_timer = asyncio.get_running_loop().call_later(
            self._limits_wait, self._limits_unanswered, request_id)
        try:
            await self._write({"type": "control_request", "request_id": request_id, "request": dict(LIMITS_REQUEST)})
        except BaseException:  # refused, or the caller gave up on the write: nothing is left waiting
            if self._pending.pop(request_id, None) is not None:
                self._limits_settled()
            raise

    async def read_limits_quietly(self, timeout: float = LIMITS_WAIT) -> tuple[RateLimit, ...] | None:
        """The limits for abc's own record (`trace.py`): `get_usage` as `read_limits` writes it, its windows
        returned here and no event sent, so the screen shows nothing of it and a `/usage` is never Busy because of
        it. One read at a time (contract rule 15): None at once, nothing asked, while a read is on its way; a
        `/usage` read that comes while this one is on its way takes it over (`read_limits`), so it is never Busy
        or late because of it. None when the session is not running, Claude Code refuses or does not answer within
        `timeout`."""
        if self._proc is None or self._ended or self._closing:
            return None
        if any(request.subtype in (LIMITS_REQUEST["subtype"], QUIET_LIMITS) for request in self._pending.values()):
            return None
        answer: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._request_count += 1
        request_id = f"chat_{self._request_count}"
        mine = self._pending[request_id] = _Pending(QUIET_LIMITS, answer)
        try:
            await self._write({"type": "control_request", "request_id": request_id, "request": dict(LIMITS_REQUEST)})
            body = await asyncio.wait_for(asyncio.shield(answer), timeout)
        except (Exception, asyncio.TimeoutError):  # noqa: BLE001 - the record goes without this reading
            return None
        finally:
            if self._pending.get(request_id) is mine:  # not taken over by a `/usage` read, which keeps its own
                self._pending.pop(request_id, None)
        try:
            return claude_limits(body) if body is not None else None
        except Exception:  # noqa: BLE001
            return None

    def _limits_unanswered(self, request_id: str) -> None:
        self._limits_timer = None
        also = self._quiet_also.pop(request_id, None)
        if also is not None and not also.done():
            also.set_result(None)
        if self._pending.pop(request_id, None) is not None:  # a reply after this finds nothing waiting for it
            self._emit(CallFailed("read_limits", LIMITS_UNANSWERED.format(seconds=self._limits_wait)))

    def _limits_settled(self) -> None:
        if self._limits_timer is not None:
            self._limits_timer.cancel()
            self._limits_timer = None

    async def stop_task(self, task_id: str) -> None:
        self._require_running()
        await self._control({"subtype": "stop_task", "task_id": task_id}, value=task_id)

    async def run_command(self, name: str, argument: str = "") -> None:
        """This route runs no command itself (`Capabilities.run_command` is off): Claude Code runs its own
        commands from a "/name args" message (`slash_passthrough`)."""
        raise Unsupported(f"Claude Code runs /{name} itself: send it as a message.")

    async def new_session(self) -> None:
        """Not on this route (`Capabilities.sessions` is off): `/clear` goes to Claude Code as a message."""
        raise Unsupported("This session cannot start another one in the same window.")

    async def list_sessions(self, cursor: str | None = None) -> None:
        raise Unsupported("This session cannot list other sessions.")

    async def open_session(self, session_id: str) -> None:
        raise Unsupported("This session cannot open another one in the same window.")

    async def set_fast(self, on: bool) -> None:
        """Not on this route (`Capabilities.fast` is None, contract rule 17): Claude Code's fast mode runs on usage
        credits bought apart, and Claude Code gives abc no way to read or set it."""
        raise Unsupported(NO_FAST)

    # --- the agent's own MCP servers (see MCP servers) ------------------------------------------

    def _require_mcp(self) -> None:
        self._require_running()
        if self._turn_id is not None:
            raise Busy(mcp_edit.MCP_TURN)
        self._changes.check_free()

    async def prepare_mcp_change(self, change: McpChange) -> None:
        """Asks the running session for its servers (`mcp_status`), then says what would be run. Writes nothing."""
        self._require_mcp()
        mcp_edit.check(change)
        mcp_edit.check_scope(change, [choice.id for choice in MCP_SCOPES], MCP_SCOPE_REFUSED)
        change_id = self._changes.begin_prepare(change, MCP_LIST_ENDED)
        try:
            await self._control({"subtype": MCP_STATUS}, value=change_id)
        except OrchestratorError:
            self._changes.abandon(change_id)
            raise
        self._changes.bound(change_id, MCP_LIST_UNANSWERED)

    def _on_mcp_status(self, change_id: str, resp: dict[str, Any], body: dict[str, Any]) -> None:
        changes = self._changes
        change = changes.change_of(change_id)
        if change is None:
            return  # given up on: its one outcome was said
        assert self._options is not None
        if resp.get("subtype") != "success":
            message = mcp_edit.agent_text(_str(resp.get("error")) or "no reason given", change)
            changes.finish(change_id, CallFailed(mcp_edit.PREPARE, MCP_LIST_REFUSED.format(message=message)))
            return
        servers = body.get("mcpServers")
        names = {str(s.get("name")) for s in servers if isinstance(s, dict)} if isinstance(servers, list) else set()
        # The list holds the servers of every scope together: a name in it may be kept in another scope than the
        # one asked for, so whether the change replaces it is not known, and Claude Code decides.
        replaces: bool | None = None if change.name in names else False
        scope = change.scope or MCP_SCOPES[0].id
        where = MCP_FILE[scope].format(cwd=self._options.cwd)
        if change.action == "add":
            shown = json.dumps(claude_entry(mcp_edit.masked(change)), ensure_ascii=False)
            lines: tuple[str, ...] = (MCP_RUNS_ADD.format(scope=scope, name=change.name), MCP_ON_INPUT, f"  {shown}",
                                      where, MCP_NEXT_SESSION)
        else:
            lines = (MCP_RUNS_REMOVE.format(scope=scope, name=change.name), where, MCP_GONE_NEXT_SESSION)
        if replaces is None:
            lines = (*lines, MCP_IN_SESSION.format(name=change.name))
        changes.ready(change_id, McpChangeReady(change_id, lines, replaces, "next_session"), scope)

    async def apply_mcp_change(self, change_id: str) -> None:
        """Runs Claude Code's own `mcp add-json` (the entry on its input) or `mcp remove`, bounded; the outcome
        comes as one `McpChanged` or one `CallFailed`."""
        self._require_mcp()
        assert self._options is not None
        options = self._options
        change, scope = self._changes.begin_apply(change_id, MCP_RUN_ENDED)
        try:
            if self._command:
                base = list(self._command)
            else:
                from agent_bridge.backends.claude import resolve_claude_command

                base = resolve_claude_command(self.configured_claude_bin())
        except Exception as exc:  # no claude any more, a configured binary that is gone
            self._changes.abandon(change_id)
            raise OrchestratorError(MCP_RUN_FAILED.format(message=f"{type(exc).__name__}: {exc}")) from exc
        if change.action == "add":
            argv = [*base, "mcp", "add-json", "--scope", scope, change.name, "-"]
            stdin: bytes | None = json.dumps(claude_entry(change)).encode("utf-8")
        else:
            argv, stdin = [*base, "mcp", "remove", "--scope", scope, change.name], None
        env = host_env(self._base_env, options.env)
        task = asyncio.create_task(self._run_mcp(change_id, change, argv, env, options.cwd, stdin))
        self._changes.attach(change_id, task)
        self._changes.bound(change_id, MCP_RUN_UNANSWERED)

    async def _run_mcp(self, change_id: str, change: McpChange, argv: list[str], env: dict[str, str], cwd: str,
                       stdin: bytes | None) -> None:
        changes = self._changes

        def failed(line: str) -> None:
            changes.finish(change_id, CallFailed(mcp_edit.APPLY, line))

        try:
            result = await mcp_edit.run_side(argv, cwd=cwd, env=env, stdin=stdin)
        except asyncio.CancelledError:
            raise  # given up on, or the session ended: its one outcome was said
        except Exception as exc:  # the command could not be started: nothing was run
            failed(MCP_RUN_FAILED.format(message=mcp_edit.agent_text(f"{type(exc).__name__}: {exc}", change)))
            return
        lines = [line.strip() for line in result.out.splitlines() if line.strip()]
        first = lines[0] if lines else ""
        expected = "Added " if change.action == "add" else "Removed "
        if result.code == 0 and first.startswith(expected):
            said = [first] if change.action == "add" else lines  # a removal says which file it changed: shown too
            said = [mcp_edit.agent_text(text, change) for text in said]
            said.append(MCP_NEXT_SESSION if change.action == "add" else MCP_GONE_NEXT_SESSION)
            changes.finish(change_id, McpChanged(change_id, tuple(said)))
            return
        agent = first or mcp_edit.first_line(result.err)
        failed(mcp_edit.agent_text(agent, change) if agent else MCP_NO_OUTPUT.format(code=result.code))

    async def close(self) -> None:
        if self._closing:
            return
        self._closing = True
        for task in list(self._hook_work):
            task.cancel()
        if self._count_lines:  # a counts line on its way is kept, within a bound: a stuck disk never holds the exit
            await asyncio.wait(list(self._count_lines), timeout=COUNTS_AT_CLOSE)
        if self._launch_files is not None:
            files, self._launch_files = self._launch_files, None
            await asyncio.to_thread(files.remove)
        self._changes.end()  # an MCP call on its way: its outcome, and its command ended and waited for (rule 16)
        await self._changes.settle()
        if self._proc is None:
            if not self._ended:
                self._end("closed", None, None)
            return
        if self._interrupt_watch is not None:
            self._interrupt_watch.cancel()
        proc = self._proc
        try:
            if proc.stdin is not None and not proc.stdin.is_closing():
                proc.stdin.close()
        except Exception:
            pass
        from agent_bridge.process_control import _wait_for_leader_exit, close_transport

        try:
            await asyncio.wait_for(_wait_for_leader_exit(proc), timeout=self._close_grace)
        except (TimeoutError, asyncio.TimeoutError):
            pass
        try:
            await self._managed.terminate()
        except Exception:
            self._managed.terminate_sync()
        for task in self._tasks:
            if not task.done():
                task.cancel()
        for task in self._tasks:
            try:
                await task
            except BaseException:
                pass
        close_transport(proc)
        self._end("closed", proc.returncode, None)

    # --- writing ------------------------------------------------------------------------------

    def _require_running(self) -> None:
        if self._proc is None or self._ended or self._closing:
            raise OrchestratorError("The Claude Code session is not running.")

    def _check_effort(self, effort: str) -> None:
        if effort not in EFFORT_SETTING_LEVELS:
            raise Unsupported(
                f"Effort {effort!r} cannot be set during a session; choose one of {', '.join(EFFORT_SETTING_LEVELS)}."
            )

    async def _write(self, obj: dict[str, Any]) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None or proc.stdin.is_closing():
            raise OrchestratorError("The Claude Code session is not running.")
        data = (json.dumps(obj) + "\n").encode("utf-8")
        async with self._write_lock:
            try:
                proc.stdin.write(data)
                await proc.stdin.drain()
            except (BrokenPipeError, ConnectionResetError, OSError) as exc:
                raise OrchestratorError(f"Claude Code is not reading its input: {exc}") from exc
        if self._wire_log:
            self._wire_log("out", obj)

    async def _control(self, request: dict[str, Any], *, value: Any = None) -> str:
        self._request_count += 1
        request_id = f"chat_{self._request_count}"
        self._pending[request_id] = _Pending(str(request["subtype"]), value)
        try:
            await self._write({"type": "control_request", "request_id": request_id, "request": request})
        except OrchestratorError:
            self._pending.pop(request_id, None)
            raise
        return request_id

    async def _respond(self, request_id: str, response: dict[str, Any]) -> None:
        await self._write({
            "type": "control_response",
            "response": {"subtype": "success", "request_id": request_id, "response": response},
        })

    # --- reading ------------------------------------------------------------------------------

    async def _read_stdout(self) -> None:
        assert self._proc is not None and self._proc.stdout is not None
        stream = self._proc.stdout
        buf = b""
        while True:
            chunk = await stream.read(_READ_CHUNK)
            if not chunk:
                break
            buf += chunk
            while True:
                cut = buf.find(b"\n")
                if cut < 0:
                    break
                line, buf = buf[:cut], buf[cut + 1:]
                await self._line(line)
        if buf.strip():
            await self._line(buf)

    async def _read_stderr(self) -> None:
        assert self._proc is not None and self._proc.stderr is not None
        stream = self._proc.stderr
        while True:
            chunk = await stream.read(_READ_CHUNK)
            if not chunk:
                return
            for line in chunk.decode("utf-8", "replace").splitlines():
                if line.strip():
                    self._stderr.append(line.strip())

    async def _supervise(self) -> None:
        from agent_bridge.process_control import _wait_for_leader_exit

        assert self._proc is not None
        code = await _wait_for_leader_exit(self._proc)
        if self._reader is not None:
            try:
                await asyncio.wait_for(asyncio.shield(self._reader), timeout=1.0)
            except BaseException:
                pass
        if self._closing:
            return
        try:
            await self._managed.terminate()  # anything the process left running
        except Exception:
            self._managed.terminate_sync()
        crashed = self._turn_id is not None or code != 0
        tail = " | ".join(self._stderr)
        error = f"Claude Code exited with code {code}" + (f": {tail}" if tail else "")
        self._end("crashed" if crashed else "exited", code, error if crashed else None)

    async def _line(self, raw: bytes) -> None:
        text = raw.decode("utf-8", "replace").strip()
        if not text:
            return
        try:
            obj = json.loads(text)
        except ValueError:
            obj = None
        try:
            if not isinstance(obj, dict):
                self._activity(self._parser.feed(text))
                return
            if self._wire_log:
                self._wire_log("in", self._logged(obj))
            await self._dispatch(obj)
        except Exception as exc:  # a line this adapter cannot handle never stops the reader
            if self._turn_id is not None:
                self._emit(Activity(StreamEvent("notice", text=f"unreadable line from Claude Code: {exc}",
                                                raw_type="adapter")))

    def _is_stale(self, obj: dict[str, Any]) -> bool:
        """True for output of a turn that was ended here because Claude Code never confirmed its interrupt.

        That turn's late lines must not open a turn of their own. Its `result` ends the stale stretch; so
        does the `init` line of a turn the user has started since.
        """
        if not self._stale:
            return False
        etype = obj.get("type")
        if etype == "result":
            self._stale = False
            return True
        if etype == "system" and obj.get("subtype") == "init" and self._turn_id is not None:
            self._stale = False
            return False
        return etype in {"assistant", "stream_event", "user"} or (etype == "system" and obj.get("subtype") == "init")

    async def _dispatch(self, obj: dict[str, Any]) -> None:
        if self._is_stale(obj):
            return
        if self.trace is not None:
            self.trace.claude_line(obj)
        etype = obj.get("type")
        if etype == "control_response":
            self._on_control_response(obj)
        elif etype == "control_request":
            await self._on_control_request(obj)
        elif etype == "control_cancel_request":
            request_id = str(obj.get("request_id") or "")
            if self._approvals.pop(request_id, None) is not None:
                self._closed(request_id, "cancelled")
        elif etype == "system":
            if self._between is not None and obj.get("subtype") == "init":
                self._turn_for_waiting()
            self._on_system(obj)
        elif etype == "command_lifecycle":
            self._on_lifecycle(str(obj.get("command_uuid")), _str(obj.get("state")))
        elif etype == "rate_limit_event":
            self._on_rate_limit(obj)
        elif etype == "prompt_suggestion":
            guess = " ".join((_str(obj.get("suggestion")) or "").split())
            if guess and self._turn_id is None:  # one that comes once the next turn runs is of no use
                self._emit(MessageGuess(guess))
        elif etype == "result":
            self._on_result(obj)
        elif etype in {"assistant", "stream_event"} or (etype == "user" and _has_tool_result(obj)):
            self._ensure_turn()
            self._track_tools(obj)
            if etype == "assistant" and not obj.get("parent_tool_use_id"):  # a sub-agent's refusal is not the turn's
                self._refused = obj.get("error") == "rate_limit"  # nor one after which the main agent went on
            self._activity(self._parser.feed_object(obj))
        elif etype == "user":
            # A prompt echoed back, or a local command's output (`set_model` writes one between turns):
            # not agent work, so it opens no turn.
            self._activity(self._parser.feed_object(obj))
        elif self._turn_id is not None:
            self._activity(self._parser.feed_object(obj))

    # --- control lines ------------------------------------------------------------------------

    def _on_control_response(self, obj: dict[str, Any]) -> None:
        resp = obj.get("response")
        if not isinstance(resp, dict):
            return
        pending = self._pending.pop(str(resp.get("request_id")), None)
        also = self._quiet_also.pop(str(resp.get("request_id")), None)
        if also is not None and not also.done():  # abc's own read, taken over by a `/usage` read: answered too
            reply = resp.get("response") if isinstance(resp.get("response"), dict) else {}
            also.set_result(reply if resp.get("subtype") == "success" else None)
        if pending is None:
            return
        body = resp.get("response") if isinstance(resp.get("response"), dict) else {}
        if pending.subtype == QUIET_LIMITS:  # abc's own read (`read_limits_quietly`): its answer, and nothing shown
            if not pending.value.done():
                pending.value.set_result(body if resp.get("subtype") == "success" else None)
            return
        if pending.subtype == "cancel_async_message":
            sent = str(pending.value)
            message = self._waiting.get(sent)
            if message is not None and message.now and (resp.get("subtype") != "success" or body.get("cancelled") is False):
                return  # not taken back: Claude Code has it, and its turn or the stopped one's `result` follows
            self._gone(sent)
        if pending.subtype in ("background_tasks", "cancel_async_message"):
            return  # steps on the way of `send_now` and `interrupt`: the message's own event says what came of it
        if pending.subtype == LIMITS_REQUEST["subtype"]:
            self._limits_settled()
        if pending.subtype == MCP_STATUS:
            self._on_mcp_status(str(pending.value), resp, body)  # its outcome is the prepare's (rule 16)
            return
        if resp.get("subtype") != "success":
            if pending.subtype == "initialize":
                self._send_ready()
            self._report(pending.subtype, f"Claude Code refused {pending.subtype}: {resp.get('error') or 'no reason given'}")
            self._release()
            return
        sub = pending.subtype
        if sub == "initialize":
            self._on_initialize(body)
        elif sub == "set_model":  # each switch's one outcome, by its own reply, also for a value already in force
            self._change(model=self._alias(_str(body.get("model")) or pending.value), always=True)
            self._release()
        elif sub == "set_permission_mode":
            self._change(mode=_str(body.get("mode")) or pending.value, always=True)
            self._release()
        elif sub == "apply_flag_settings":
            self._change(effort=pending.value, always=True)
        elif sub == "get_context_usage":
            self._emit(UsageUpdated(context_used=_int(body.get("totalTokens")), context_size=_int(body.get("maxTokens"))))
        elif sub == LIMITS_REQUEST["subtype"]:
            try:
                limits = claude_limits(body)
            except Exception:  # noqa: BLE001 - whatever the reply holds, the call has its one outcome
                self._emit(CallFailed("read_limits", LIMITS_UNREADABLE))
            else:
                self._emit(UsageUpdated(limits=limits, answers="read_limits"))

    def _on_initialize(self, body: dict[str, Any]) -> None:
        facts = self._facts
        models = body.get("models")
        facts.models = [m for m in models if isinstance(m, dict) and m.get("value")] if isinstance(models, list) else []
        commands = body.get("commands")
        facts.commands = tuple(_slash(c) for c in commands if isinstance(c, dict) and c.get("name")) if isinstance(
            commands, list) else ()
        facts.version = _str(body.get("claude_code_version")) or facts.version
        facts.mode = _str(body.get("current_permission_mode")) or facts.mode
        if facts.model:
            facts.model = self._alias(facts.model)
        self._send_ready()

    async def _on_control_request(self, obj: dict[str, Any]) -> None:
        request_id = str(obj.get("request_id") or "")
        req = obj.get("request") if isinstance(obj.get("request"), dict) else {}
        sub = req.get("subtype")
        if sub == "can_use_tool":
            self._ensure_turn()
            if self._plain_recall(req):
                # The work record's lookup, read-only: this one call is allowed, and no rule is saved for later ones.
                await self._respond(request_id, {"behavior": "allow", "updatedInput": req["input"]})
                return
            approval, event = self._approval(request_id, req)
            self._approvals[request_id] = approval
            if _edit_target(req) is None and (self._opening is None or self._opening.done()):
                self._emit(event)
                return
            # The ask of an edit opens once its file was read for the preview, off the loop; an ask that comes while
            # one is held waits for it. Registered now, so that an interrupt answers it meanwhile.
            self._unshown.add(request_id)
            task = asyncio.create_task(self._open_later(request_id, approval, req, self._opening))
            self._opening = task
            self._hook_work.add(task)
            task.add_done_callback(self._hook_work.discard)
            return
        hook_id = req.get("callback_id")
        if sub == "hook_callback" and hook_id == RESULTS_HOOK and hook_id in self._hook_ids:
            # Worked out beside the reader, never in its way: approvals, cancels and results go on meanwhile. The
            # conversation it belongs to is taken now, as the request arrives: a `/clear` read before the task runs
            # must not move it to the next conversation.
            taken = (self._results_state, self.results_session,
                     self._results_recall and not self._recall_denied and not self._pointer_failed, time.time())
            task = asyncio.create_task(self._answer_results_hook(request_id, req, taken))
            self._hook_work.add(task)
            task.add_done_callback(self._hook_work.discard)
            return
        if sub == "hook_callback" and isinstance(hook_id, str) and hook_id in self._hook_ids:
            adviser = self._options is None or SUBAGENT_ADVISER in self._options.left_out
            await self._respond(request_id, hook_answer(
                req, adviser=adviser, share=self._options is not None and self._options.share_note))
            if self.trace is not None and hook_id == SUBAGENT_HOOK and adviser:
                given = req.get("input") if isinstance(req.get("input"), dict) else {}
                self.trace.subagent_instructed(given.get("agent_id"))
            return
        await self._write({
            "type": "control_response",
            "response": {"subtype": "error", "request_id": request_id,
                         "error": f"This chat host does not handle {sub!r} requests."},
        })

    async def _answer_results_hook(self, request_id: str, req: dict[str, Any],
                                   taken: tuple[Path | None, str | None, bool, float]) -> None:
        try:
            answer = await self._results_answer(req, taken)
        except Exception:  # noqa: BLE001 - whatever went wrong, the result goes to the model whole
            answer = {}
        try:
            await self._respond(request_id, answer)
        except OrchestratorError:
            pass  # the process is gone: the supervisor says so

    async def _results_answer(self, req: dict[str, Any],
                              taken: tuple[Path | None, str | None, bool, float]) -> dict[str, Any]:
        """abc's answer to its big-results hook (`big_results.claude_answer`), worked out in a thread of its own within
        `RESULTS_DEADLINE` seconds; `{}` (the result whole) when anything goes wrong or the deadline passes. Its
        counts line is written after, in the same way, not waited for here (close waits for it, `COUNTS_AT_CLOSE` at
        most); a late answer's line says it was too slow, so no line claims a shortening the model never got. The
        threads never hold abc's exit past those bounds. `taken`: the state folder, the conversation, whether the
        note may name recall and the time, as they were when the request arrived (the line carries that time, not
        the thread's); a result whose own `session_id` is another conversation's goes whole, and nothing is saved."""
        state, session, recall, arrived = taken
        if state is None or session is None:
            return {}
        given = req.get("input")
        own = given.get("session_id") if isinstance(given, dict) else None
        if isinstance(own, str) and own.lower() != session.lower():
            return {}
        work = _in_thread(big_results.claude_answer, given, state, session, recall=recall, at=arrived)
        try:
            answer, counts = await asyncio.wait_for(asyncio.shield(work), RESULTS_DEADLINE)
        except (TimeoutError, asyncio.TimeoutError):
            work.add_done_callback(lambda done: None if done.cancelled() else done.exception())
            answer, counts = {}, {**big_results.first_counts(given, arrived), "whole": None, "sent": None,
                                  "shortened": False, "why_not": "too slow"}
        except Exception:  # noqa: BLE001 - whatever went wrong, the result goes to the model whole
            return {}
        if self._options is not None and not self._options.tracing:
            return answer  # tracing off (`SessionOptions.tracing`): the shortening, and no counts line
        number = tools_launch.launch_key(self.launch_id)  # this window's: its /usage takes its own lines only
        if number is not None:
            counts = {**counts, "launch": number}
        line = _in_thread(big_results.count_line, state, counts)
        self._count_lines.add(line)
        line.add_done_callback(self._count_lines.discard)
        line.add_done_callback(lambda done: None if done.cancelled() else done.exception())
        return answer

    def _plain_recall(self, req: dict[str, Any]) -> bool:
        """Whether the request is for a Bash command that is one `abc recall` lookup and nothing more, in a session
        whose record the model can reach (`SessionOptions.recall_unasked`). Bash only: the match is made for its
        quoting."""
        if self._options is None or not self._options.recall_unasked or req.get("tool_name") != "Bash":
            return False
        from agent_bridge.chat.record_cli import plain_recall

        tool_input = req.get("input")
        return isinstance(tool_input, dict) and plain_recall(tool_input.get("command"))

    async def _open_later(self, request_id: str, approval: _Approval, req: dict[str, Any],
                          before: asyncio.Task[None] | None) -> None:
        """Opens a held ask: an edit's once its file was read for the preview, in a worker thread and for at most
        `EDIT_PREVIEW_SECONDS` (`_edit_preview`, which looks at no file on another machine or a device), and each once
        the one held before it opened. One closed meanwhile never opens."""
        diff: str | None = None
        target = _edit_target(req)
        if target is not None:
            cwd = self._options.cwd if self._options else None
            try:
                diff = await asyncio.wait_for(asyncio.to_thread(_edit_preview, *target, cwd), EDIT_PREVIEW_SECONDS)
            except Exception:  # noqa: BLE001 - a slow or failed read: the ask opens with what the tool was given
                diff = None
        if before is not None:
            await asyncio.wait({before})
        if request_id not in self._unshown:
            return  # closed while it was held
        self._unshown.discard(request_id)
        if self._approvals.get(request_id) is approval:
            self._emit(self._approval(request_id, req, diff)[1])

    def _closed(self, request_id: str, reason: str) -> None:
        """An ask taken away, said to the screen; one still held (`_open_later`) never opens after it. The screen closes
        nothing for an ask it was never shown."""
        self._unshown.discard(request_id)
        self._emit(ApprovalClosed(request_id, reason))  # type: ignore[arg-type]

    def _approval(self, request_id: str, req: dict[str, Any],
                  diff: str | None = None) -> tuple[_Approval, ApprovalRequested]:
        """The ask of a `can_use_tool` request; an edit's with `diff`, the preview `_edit_preview` made of it."""
        tool = str(req.get("tool_name") or "")
        display = str(req.get("display_name") or tool)
        tool_input = req.get("input") if isinstance(req.get("input"), dict) else {}
        suggestions = req.get("permission_suggestions") if isinstance(req.get("permission_suggestions"), list) else []
        description = _str(req.get("description"))
        heading = about = question = ""
        questions: tuple[Question, ...] = ()
        if tool == _QUESTION_TOOL:
            questions = _questions(tool_input)
        if questions:
            kind, title, detail = "question", "The agent has a question", None
        elif tool == "ExitPlanMode":
            kind, title, detail = "plan", "Approve the plan", _str(tool_input.get("plan"))
            heading, question = PLAN_HEADING, PLAN_QUESTION
        elif tool in _COMMAND_TOOLS:
            kind, title, detail = "command", description or f"Run a {display} command", _str(tool_input.get("command"))
            heading, about = f"{display} command", description or ""
        elif tool in _EDIT_TOOLS:
            path = _str(tool_input.get("file_path") or tool_input.get("notebook_path")) or ""
            body = tool_input.get("content") or tool_input.get("new_string") or tool_input.get("new_source")
            kind, title = "edit", f"{display} {path}".strip()
            detail = path + (f"\n{body}" if isinstance(body, str) else "")
            cwd = self._options.cwd if self._options else None
            new = diff is not None and diff.startswith("@@ -0,0 ")
            heading, about = "Create file" if new else "Edit file", _inside(path, cwd)
            name = re.split(r"[\\/]", path)[-1]
            question = f"Do you want to create {name}?" if new else f"Do you want to make this edit to {name}?"
        elif tool.startswith("mcp__"):
            server = req.get("mcp_server") if isinstance(req.get("mcp_server"), dict) else {}
            name = server.get("name") or tool.split("__")[1]
            kind, title, detail = "mcp", f"{name}: {display}", json.dumps(tool_input, indent=2, ensure_ascii=False)
        else:
            kind, title, detail = "tool", description or display, json.dumps(tool_input, indent=2, ensure_ascii=False)
        allow_label = {"plan": "Approve the plan", "question": "Send the answers"}.get(kind, "Allow")
        deny_label = {"plan": "Keep planning", "question": "Skip the question"}.get(kind, "Deny")
        yes = {"plan": PLAN_YES, "question": ""}.get(kind, "Yes")
        no = {"plan": PLAN_NO, "question": ""}.get(kind, "No")
        options = [ApprovalOption("allow", allow_label, "allow_once", wording=yes)]
        if suggestions and kind != "question":
            options.append(ApprovalOption("allow_always", "Allow always", "allow_always", _describe(suggestions),
                                          wording=_plainly(suggestions)))
        options.append(ApprovalOption("deny", deny_label, "deny", wording=no))
        item_id = _str(req.get("tool_use_id"))
        approval = _Approval(request_id, kind, tool, tool_input, suggestions, tuple(options))
        event = ApprovalRequested(
            request_id=request_id,
            kind=kind,  # type: ignore[arg-type]
            title=title,
            options=approval.options,
            tool=tool,
            input=tool_input,
            detail=detail,
            can_edit_input=kind != "question",
            # A command and a plan are edited as their own text; any other tool's input as a JSON object.
            edit_text=detail if kind in {"plan", "command"} else None,
            questions=questions,
            can_add_message=True,
            item_id=item_id,
            parent_id=self._tool_parent.get(item_id or ""),
            heading=heading,
            about=about,
            question=question,
            diff=diff,
        )
        return approval, event

    # --- system, usage and result lines -------------------------------------------------------

    def _on_system(self, obj: dict[str, Any]) -> None:
        sub = obj.get("subtype")
        if sub == "init":
            self._ensure_turn()
            self._on_init(obj)
        elif sub == "status":
            mode = _str(obj.get("permissionMode"))
            if mode:
                self._change(mode=mode)
        elif sub in {"task_started", "task_progress", "task_updated", "task_notification"}:
            self._on_task(obj)
        elif sub == "background_tasks_changed":
            for task in obj.get("tasks") if isinstance(obj.get("tasks"), list) else []:
                if isinstance(task, dict) and task.get("task_id"):
                    info = self._task_info.setdefault(str(task["task_id"]), _Task())
                    info.kind = info.kind or _task_kind(task)
                    info.label = info.label or _str(task.get("description"))
        elif self._turn_id is not None:
            self._activity(self._parser.feed_object(obj))

    def _on_init(self, obj: dict[str, Any]) -> None:
        facts = self._facts
        session_id = _str(obj.get("session_id"))
        model = self._alias(_str(obj.get("model")))
        mode = _str(obj.get("permissionMode"))
        tools = tuple(str(t) for t in obj.get("tools") or () if isinstance(t, str))
        mcp = tuple(
            McpServer(str(s.get("name")), str(s.get("status") or ""))
            for s in obj.get("mcp_servers") or () if isinstance(s, dict) and s.get("name")
        )
        names = frozenset(str(n) for n in obj.get("slash_commands") or () if isinstance(n, str))
        facts.version = _str(obj.get("claude_code_version")) or facts.version
        first = not self._init_seen
        self._init_seen = True
        if not first and session_id != facts.session_id:
            self._changes.drop()  # another session (Claude Code's own /clear): a prepared change is confirmed again
        self._results_recall = self._results_server and not self._recall_denied and any(
            server.name == tools_launch.SERVER and server.status == "connected" for server in mcp) and any(
            tool == tools_launch.claude_names()[1] for tool in tools)
        if first or session_id != facts.session_id:
            self._point_results(session_id)
            facts.session_id = session_id or facts.session_id
            facts.model = model or facts.model
            facts.mode = mode or facts.mode
            facts.tools, facts.mcp, facts.command_names = tools, mcp, names
            self._ready_sent = False
            self._send_ready()
            return
        facts.tools, facts.mcp = tools, mcp
        self._change(model=model, mode=mode)
        if names and names != facts.command_names:
            facts.command_names = names
            self._emit(CommandsChanged(self._commands()))

    def _on_rate_limit(self, obj: dict[str, Any]) -> None:
        from agent_bridge.backends.claude import claude_quota_from_rate_limit

        info = obj.get("rate_limit_info")
        reading = claude_quota_from_rate_limit(info)
        if reading and isinstance(info, dict):
            unified = info.get("unifiedWindows") if isinstance(info.get("unifiedWindows"), dict) else {}
            limits = tuple(
                RateLimit(
                    name=str(w["id"]),
                    used_percent=w.get("used_percent"),
                    resets_at=w.get("reset_time"),
                    status=_str((unified.get(w["id"]) or {}).get("status")) or _str(info.get("status")),
                    label=PUSHED_LABELS.get(str(w["id"])),
                )
                for w in reading["windows"]
            )
            self._emit(UsageUpdated(limits=limits))
        if self._turn_id is not None:
            self._activity(self._parser.feed_object(obj))

    def _on_lifecycle(self, sent: str, state: str | None) -> None:
        """What Claude Code says of a message `steer()` wrote (see Steering). One of `send_now()` goes by the turn that
        takes it up (`_turn_for_waiting`); any other is not in the list."""
        message = self._waiting.get(sent)
        if message is None or message.now or message.state == "taken":
            return
        if state in ("started", "completed"):
            self._emit(SteerDelivered(message.message_id))
            if self._between is None:
                del self._waiting[sent]
            else:
                message.state = "taken"
        elif state == "queued":
            message.state = "queued"
        else:
            self._gone(sent)

    def _gone(self, sent: str) -> None:
        """Claude Code has the message no more: it comes back as the turn ends, which is now when Claude Code's own has
        ended and nothing that waits can start another."""
        message = self._waiting.get(sent)
        if message is None or message.state == "taken":
            return
        message.state = "gone"
        if self._between is not None and all(m.state == "gone" for m in self._waiting.values()):
            self._close_turn(**({**self._between, "status": "interrupted", "error": None, "limited": False}
                                if self._interrupting
                                else self._between))

    def _turn_for_waiting(self) -> None:
        """An `init` after a `result`: the turn for what waits begins. It is that of the messages said to be taken, or,
        with none, of those `send_now()` wrote."""
        self._between, self._refused = None, False
        taken = [sent for sent, m in self._waiting.items() if m.state == "taken"]
        for sent in taken or [sent for sent, m in self._waiting.items() if m.now and m.state != "gone"]:
            message = self._waiting.pop(sent)
            if message.state != "taken":
                self._emit(SteerDelivered(message.message_id))
        self._rules_soon()

    def _settle_answered(self, result: dict[str, Any]) -> None:
        """What a `result` says of the messages that wait: those it names were answered, and with none counted as waiting,
        one Claude Code had queued starts no turn (it counts none of `send_now()`'s, which say no origin)."""
        named = result.get("user_message_uuids")
        for sent, message in list(self._waiting.items()):
            if message.state == "taken" or isinstance(named, list) and sent in named:
                del self._waiting[sent]
                if message.state != "taken":
                    self._emit(SteerDelivered(message.message_id))
            elif message.state == "queued" and result.get("queued_turn_count") == 0:
                message.state = "gone"

    def _on_result(self, obj: dict[str, Any]) -> None:
        usage = _counts(obj.get("usage"))
        cost = obj.get("total_cost_usd")
        cost_usd = float(cost) if isinstance(cost, (int, float)) and not isinstance(cost, bool) else None
        if self._turn_id is not None:
            interrupted = self._interrupting
            events = [e for e in self._parser.feed_object(obj) if e.kind not in {"usage", "done"}]
            if interrupted:
                events = [e for e in events if e.kind != "error"]
            self._activity(events)
            failed = (bool(obj.get("is_error")) or self._refused) and not interrupted
            error = None
            if failed:
                errors = obj.get("errors")
                error = ("; ".join(str(e) for e in errors) if isinstance(errors, list) and errors else None) or _str(
                    obj.get("result")) or _str(obj.get("subtype"))
            duration = obj.get("duration_ms")
            ending = {
                "status": "interrupted" if interrupted else ("failed" if failed else "completed"),
                "error": error,
                "usage": usage,
                "duration_s": round(duration / 1000, 3) if isinstance(duration, (int, float)) else None,
                "limited": failed and (self._refused or obj.get("api_error_status") == 429),
            }
            self._settle_answered(obj)
            if any(m.state != "gone" and not (interrupted and m.now) for m in self._waiting.values()):
                self._between = ending
                self._emit(UsageUpdated(tokens=usage, cost_usd=cost_usd))
                return  # a message is on its way, which Claude takes up next: the same turn to the user
            self._close_turn(**ending)
        self._emit(UsageUpdated(tokens=usage, cost_usd=cost_usd))

    def _on_task(self, obj: dict[str, Any]) -> None:
        sub = obj.get("subtype")
        task_id = _str(obj.get("task_id"))
        if not task_id:
            return
        info = self._task_info.setdefault(task_id, _Task())
        info.item_id = _str(obj.get("tool_use_id")) or info.item_id
        info.kind = _task_kind(obj) or info.kind
        info.label = info.label or _str(obj.get("description"))
        if info.item_id and info.item_id in self._bridge_runs:
            info.kind = "bridge"
            run = self._bridge_runs[info.item_id]
            info.backend = info.backend or run.get("backend")
            info.job_id = info.job_id or run.get("job_id")
            info.name = info.name or run.get("name")
            info.model = info.model or run.get("model")
        summary = _str(obj.get("summary"))
        if info.kind == "bridge" and summary and not info.backend:
            info.backend = summary.split(" · ", 1)[0].strip() or None
        if info.kind == "bridge" and summary:
            # the bridge's line for the job names the model it runs on (or was moved to); one naming none keeps it
            info.ran_on = line_model(summary) or info.ran_on
        detail = summary or _str(obj.get("description"))
        if sub == "task_started":
            state = "started"
        elif sub == "task_progress":
            state = "progress"
        elif sub == "task_updated":
            patch = obj.get("patch") if isinstance(obj.get("patch"), dict) else {}
            state = _TASK_DONE.get(str(patch.get("status")))
            if state is None:
                return
            detail = None
        else:
            state = _TASK_DONE.get(str(obj.get("status")), "finished")
        if state in {"finished", "failed", "stopped"}:
            # Claude Code ends a task twice: `task_updated` with the new status, then
            # `task_notification` with the summary. The second is sent only for its summary.
            if info.ended == state and not detail:
                return
            info.ended = state
        self._emit(TaskUpdated(
            task_id=task_id,
            state=state,  # type: ignore[arg-type]
            kind=info.kind,
            label=info.label,
            detail=detail,
            job_id=info.job_id,
            backend=info.backend,
            usage=_counts(obj.get("usage")),
            item_id=info.item_id,
            name=info.name,
            model=info.model,
            ran_on=info.ran_on,
        ))

    def _track_tools(self, obj: dict[str, Any]) -> None:
        """Remember each tool call's parent, and the backend and job id of every agent-bridge `run`."""
        message = obj.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, list):
            return
        parent = _str(obj.get("parent_tool_use_id"))
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use" and block.get("id"):
                use_id = str(block["id"])
                self._tool_parent[use_id] = parent
                if _BRIDGE_RUN_TOOL.match(str(block.get("name") or "")):
                    args = block.get("input") if isinstance(block.get("input"), dict) else {}
                    self._bridge_runs[use_id] = {"backend": _str(args.get("backend")), "job_id": None,
                                                 "name": _str(args.get("label")), "model": _str(args.get("model"))}
            elif block.get("type") == "tool_result" and str(block.get("tool_use_id")) in self._bridge_runs:
                text = _block_text(block.get("content"))
                match = _BRIDGE_JOB_STARTED.search(text) or _BRIDGE_JOB_FIELD.search(text)
                if match:
                    run = self._bridge_runs[str(block["tool_use_id"])]
                    run["job_id"] = match.group(1)
                    for task_id, info in self._task_info.items():
                        if info.item_id == str(block["tool_use_id"]) and not info.job_id:
                            info.job_id = run["job_id"]
                            if info.ended is None:
                                # Claude Code starts the task before it reports the job id: say it
                                # now, so the screen can open the job without waiting for progress.
                                self._emit(TaskUpdated(
                                    task_id=task_id, state="progress", kind=info.kind, label=info.label,
                                    job_id=info.job_id, backend=info.backend, item_id=info.item_id,
                                    name=info.name, model=info.model, ran_on=info.ran_on,
                                ))

    # --- turns and state ----------------------------------------------------------------------

    def _open_turn(self, origin: str) -> None:
        self._turn_count += 1
        self._turn_id = f"turn-{self._turn_count}"
        self._interrupting = self._refused = False
        self._emit(TurnStarted(self._turn_id, origin))  # type: ignore[arg-type]

    def _ensure_turn(self) -> None:
        if self._turn_id is None:
            self._open_turn("agent")
            self._rules_soon()

    def _rules_soon(self) -> None:
        """For a turn Claude Code started itself: the rules follow as soon as can be."""
        if self._launch_files is not None:
            work = asyncio.get_running_loop().create_task(self._rules_before_turn())
            self._hook_work.add(work)
            work.add_done_callback(self._hook_work.discard)

    def _close_turn(self, status: str, *, error: str | None = None, usage: dict[str, int] | None = None,
                    duration_s: float | None = None, limited: bool = False) -> None:
        if self._turn_id is None:
            return
        self._close_approvals("cancelled")
        waiting, self._waiting, self._between = self._waiting, {}, None
        for message in waiting.values():
            if message.state != "taken":
                self._emit(SteerReturned(message.message_id, "stopped" if status == "interrupted" else "failed", error))
        turn, self._turn_id = self._turn_id, None
        self._interrupting = False
        self._emit(TurnEnded(turn, status, error, usage, duration_s, limited=limited))  # type: ignore[arg-type]

    def _close_approvals(self, reason: str) -> None:
        for request_id in list(self._approvals):
            self._approvals.pop(request_id)
            self._closed(request_id, reason)

    async def _end_interrupt_if_stuck(self, turn: str) -> None:
        """If Claude Code sends no `result` after an interrupt, end the turn here so the screen is not stuck."""
        await asyncio.sleep(self._interrupt_grace)
        if self._turn_id == turn and self._interrupting and not self._ended:
            self._close_turn("interrupted", error="Claude Code did not confirm the interrupt.")
            self._stale = True  # what that turn still sends belongs to no turn

    def _change(self, *, model: str | None = None, effort: str | None = None, mode: str | None = None,
                always: bool = False) -> None:
        """What changed goes out as one `StateChanged`; with `always` (the reply to a switch) the values go out also
        when they are already in force."""
        facts = self._facts
        if not always:
            # a value a switch on its way asked for waits for that switch's reply (contract rule 8): held, not sent
            if model and self._waited_for("set_model", model):
                self._held_state["set_model"], model = model, None
            if mode and self._waited_for("set_permission_mode", mode):
                self._held_state["set_permission_mode"], mode = mode, None
            model = model if model and model != facts.model else None
            effort = effort if effort and effort != facts.effort else None
            mode = mode if mode and mode != facts.mode else None
        if not (model or effort or mode):
            return
        facts.model, facts.effort, facts.mode = model or facts.model, effort or facts.effort, mode or facts.mode
        self._emit(StateChanged(model=model, effort=effort, mode=mode))

    def _waited_for(self, subtype: str, value: str) -> bool:
        return any((r.subtype, r.value) == (subtype, value) for r in self._pending.values())

    def _release(self) -> None:
        """A value held for a switch's reply goes out (if it is not in force already) once no switch to it waits."""
        for subtype, value in list(self._held_state.items()):
            if not self._waited_for(subtype, value):
                del self._held_state[subtype]
                self._change(**{"model" if subtype == "set_model" else "mode": value})

    def _alias(self, model: str | None) -> str | None:
        """The id in `Capabilities.models` for a model as Claude Code reports it (`claude-haiku-5-5` -> `haiku`)."""
        if not model:
            return model
        values = [str(m.get("value")) for m in self._facts.models]
        if model in values:
            return model
        matches = [str(m.get("value")) for m in self._facts.models
                   if m.get("resolvedModel") == model and m.get("value") != "default"]
        if self._requested_model in matches:
            return self._requested_model
        return matches[0] if matches else model

    def _send_ready(self) -> None:
        if self._ready_sent or self._options is None:
            return
        self._ready_sent = True
        facts = self._facts
        self._emit(SessionReady(
            session_id=facts.session_id,
            model=facts.model,
            effort=facts.effort,
            mode=facts.mode,
            cwd=self._options.cwd,
            capabilities=self._capabilities(),
            slash_commands=self._commands(),
            mcp_servers=facts.mcp,
            tools=facts.tools,
            orchestrator=self.name,
            version=facts.version,
            fresh_instead=self._fresh_instead,
        ))
        if self._fresh_instead:
            self._fresh_instead = False
            self._emit(Notice(CONTINUE_NONE))
        lines, self._tools_lines = self._tools_lines, []
        for line in lines:
            self._emit(Notice(line, always=True))

    def _capabilities(self) -> Capabilities:
        facts = self._facts
        models = claude_models(facts.models)
        allowed = {"default", "acceptEdits", "plan"}
        if any(m.get("supportsAutoMode") for m in facts.models):
            allowed.add("auto")
        options = self._options
        if (options and options.skip_permissions) or facts.mode == "bypassPermissions":
            allowed.add("bypassPermissions")
        modes = [c for c in MODE_CYCLE if c.id in allowed]
        if facts.mode and facts.mode not in {c.id for c in modes}:
            modes.append(_OTHER_MODES.get(facts.mode, Choice(facts.mode, facts.mode)))
        return Capabilities(
            models=models,
            modes=tuple(modes),
            plan_mode_id="plan",
            switch_model=True,
            switch_effort=True,
            switch_mode=True,
            images=True,
            interrupt=True,
            resume=True,
            context_meter=True,
            slash_passthrough=True,
            background_tasks=True,
            stop_task=True,
            steer=self._steers(),
            send_now=True,
            unattended_modes=(UNATTENDED_MODE,),  # listed also when this session does not offer it
            mcp_edit=True,
            mcp_scopes=MCP_SCOPES,
        )

    def _commands(self) -> tuple[SlashCommand, ...]:
        rich = list(self._facts.commands)
        known = {c.name for c in rich}
        rich += [SlashCommand(n) for n in sorted(self._facts.command_names - known)]
        return tuple(rich)

    # --- events -------------------------------------------------------------------------------

    def _logged(self, obj: dict[str, Any]) -> dict[str, Any]:
        """What the wire log is given for a line read: the reply to `mcp_status` without its body (see MCP servers)."""
        resp = obj.get("response") if obj.get("type") == "control_response" else None
        pending = self._pending.get(str(resp.get("request_id"))) if isinstance(resp, dict) else None
        return _hide_reply(obj) if pending is not None and pending.subtype == MCP_STATUS else obj

    def _emit(self, event: ChatEvent) -> None:
        if not self._ended:
            self._queue.put_nowait(event)

    def _activity(self, events: list[StreamEvent]) -> None:
        if self._turn_id is None:
            return
        for event in events:
            if event.kind in {"session", "usage", "done"}:
                continue  # these come as SessionReady, UsageUpdated and TurnEnded
            self._emit(Activity(event))

    def _report(self, subtype: str, text: str) -> None:
        """A control request Claude Code turned down: reported in or out of a turn (contract rule 8)."""
        self._emit(CallFailed(_CALL_OF_REQUEST.get(subtype, subtype), text))

    def _end(self, reason: str, code: int | None, error: str | None) -> None:
        if self._ended:
            return
        if self._turn_id is not None:
            self._close_turn("interrupted" if reason == "closed" else "failed", error=error)
        self._close_approvals("cancelled")
        pending, self._pending = self._pending, {}
        self._held_state = {}
        self._limits_settled()
        for request in pending.values():  # each switch with no reply: its one CallFailed (contract rule 8); a line of
            if request.subtype in _ENDED_WHAT:  # Claude Code's own never confirms a call, whenever it came
                self._report(request.subtype, ENDED_UNCONFIRMED.format(what=_ENDED_WHAT[request.subtype]))
            elif request.subtype == LIMITS_REQUEST["subtype"]:  # a read of the limits, too (contract rule 15)
                self._report(request.subtype, LIMITS_ENDED)
            elif request.subtype == QUIET_LIMITS and not request.value.done():
                request.value.set_result(None)  # abc's own read: no answer, and nothing to show
        for also in self._quiet_also.values():
            if not also.done():
                also.set_result(None)
        self._quiet_also.clear()
        self._changes.end()  # an MCP call on its way: its CallFailed, its command stopped (contract rule 16)
        self._queue.put_nowait(SessionEnded(reason, code, error))
        self._ended = True


# --- helpers ------------------------------------------------------------------------------------


def claude_models(raw: Iterable[dict[str, Any]]) -> tuple[ModelChoice, ...]:
    """The models of an `initialize` reply's list."""
    return tuple(
        ModelChoice(
            id=str(m["value"]),
            label=str(m.get("displayName") or m["value"]),
            description=str(m.get("description") or ""),
            efforts=tuple(str(e) for e in m.get("supportedEffortLevels") or () if str(e) in EFFORT_SETTING_LEVELS)
            if m.get("supportsEffort") else (),
        )
        for m in raw if m.get("value")
    )


def claude_limits(body: Any) -> tuple[RateLimit, ...]:
    """The windows of a `get_usage` reply (see rule 15 above): one per row of `rate_limits.limits` with a percent,
    `percent_precise` before `percent`, the severity as the status when it is not `normal`. No window when Claude Code
    says the limits are not available."""
    rate = body.get("rate_limits") if isinstance(body, dict) else None
    if not isinstance(rate, dict) or body.get("rate_limits_available") is False:
        return ()
    from agent_bridge.quota import _parse_iso_utc

    limits: list[RateLimit] = []
    for row in rate.get("limits") if isinstance(rate.get("limits"), list) else ():
        if not isinstance(row, dict) or not _str(row.get("kind")):
            continue
        used = next((value for value in (row.get("percent_precise"), row.get("percent"))
                     if isinstance(value, (int, float)) and not isinstance(value, bool)), None)
        try:
            used = float(used) if used is not None else None
        except OverflowError:  # a number no percent can be
            used = None
        if used is None or not math.isfinite(used):
            continue
        name, label = _limit_name(str(row["kind"]), row.get("scope"))
        severity = _str(row.get("severity"))
        try:
            resets = _parse_iso_utc(_str(row.get("resets_at")))
        except (OverflowError, ValueError):  # a time at the edge of what a date can hold
            resets = None
        limits.append(RateLimit(name=name, used_percent=float(used),
                                resets_at=resets.isoformat(timespec="seconds") if resets else None,
                                status=severity if severity and severity != "normal" else None, label=label))
    return tuple(limits)


def _limit_name(kind: str, scope: Any) -> tuple[str, str]:
    """A `get_usage` row's window name and label (`LIMIT_NAMES`); any kind abc does not know keeps its own word."""
    if kind in LIMIT_NAMES:
        return LIMIT_NAMES[kind]
    model = scope.get("model") if isinstance(scope, dict) else None
    shown = _str(model.get("display_name")) if isinstance(model, dict) else None
    if kind == SCOPED_WEEK and shown:
        return "seven_day_" + re.sub(r"[^a-z0-9]", "_", shown.lower()), SCOPED_LABEL.format(model=shown)
    return kind, kind.replace("_", " ")
def _hide_reply(obj: dict[str, Any]) -> dict[str, Any]:
    """A copy of a control reply with its body and its error replaced: the `mcp_status` reply lists the session's
    servers, and a refusal may echo them."""
    resp = obj.get("response")
    if not isinstance(resp, dict) or not ({"response", "error"} & resp.keys()):
        return obj
    return {**obj, "response": {**resp, **{key: WIRE_HIDDEN for key in ("response", "error") if key in resp}}}


def claude_entry(change: McpChange) -> dict[str, Any]:
    """The JSON `claude mcp add-json` takes on its input for an added server: a stdio server's `command`, `args` and
    `env` (left out when empty), or an HTTP server's `url` and `headers` (left out when empty)."""
    if change.url:
        entry: dict[str, Any] = {"type": "http", "url": change.url}
        if change.headers:
            entry["headers"] = dict(change.headers)
        return entry
    entry = {"type": "stdio", "command": change.command, "args": list(change.args)}
    if change.env:
        entry["env"] = dict(change.env)
    return entry


def _titles_of(config: Path, cwd: str, session_ids: list[str]) -> dict[str, str]:
    """The title (the name given, else Claude Code's own title) of each of `session_ids` that has a file in the
    folder's project folders, read as the picker reads it. Blocking: run it in a thread."""
    from agent_bridge.chat import claude_sessions

    titles: dict[str, str] = {}
    for folder in claude_sessions._folders(config, cwd):
        for session_id in session_ids:
            saved = claude_sessions.read_saved(folder / f"{session_id}.jsonl")
            if saved is not None and saved.title and session_id not in titles:
                titles[session_id] = saved.title
    return titles


def _session_id(wanted: str) -> str | None:
    """The session id `--resume wanted` names: an id, or a session file's path (its name is the id); None for a
    name."""
    for text in (wanted, Path(wanted).stem if wanted.endswith(".jsonl") else ""):
        try:
            return str(uuid.UUID(text))
        except ValueError:
            continue
    return None


def _str(value: Any) -> str | None:
    if value is None:
        return None
    return value if isinstance(value, str) else str(value)


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _counts(raw: Any) -> dict[str, int] | None:
    if not isinstance(raw, dict):
        return None
    out = {str(k): v for k, v in raw.items() if isinstance(v, int) and not isinstance(v, bool)}
    return out or None


def _inside(path: str, cwd: str | None) -> str:
    """The path as it is said to a person: from the session's folder when it is in it."""
    try:
        return str(Path(path).relative_to(cwd)) if cwd and path else path
    except ValueError:
        return path


def _edit_target(req: dict[str, Any]) -> tuple[str, dict[str, Any], str] | None:
    """The tool, input and path of an edit whose file is read for its ask's preview; None for any other request."""
    tool = str(req.get("tool_name") or "")
    tool_input = req.get("input") if isinstance(req.get("input"), dict) else {}
    path = _str(tool_input.get("file_path") or tool_input.get("notebook_path")) or ""
    if tool not in _EDIT_TOOLS or tool == "NotebookEdit" or not path:
        return None
    return tool, tool_input, path


_DRIVE_REMOTE = 4  # what Windows' GetDriveTypeW says of a drive letter mapped to another machine's share


def _not_here(path: str, cwd: str | None, joined: str) -> bool:
    """Whether the file an edit names may be on another machine or a device, which nothing looks at before the user
    said yes: looking would sign in to that machine and could wait on the network, and a device can block. Decided
    without looking at a file: `images.elsewhere` of the path as given, of the session's folder and of the two joined
    (`joined`, as Windows reads them), and on Windows a device's name (`NUL`, `COM1`) or a drive letter mapped to a
    share. A link on this machine that leads to a share is not seen."""
    if any(elsewhere(value) for value in (path, cwd or "", joined)):
        return True
    if os.name != "nt":
        return False
    isreserved = getattr(os.path, "isreserved", None)  # Python 3.13; `PureWindowsPath.is_reserved` before it
    if isreserved(joined) if isreserved is not None else PureWindowsPath(joined).is_reserved():
        return True
    return _network_drive(PureWindowsPath(joined).drive)


def _network_drive(drive: str) -> bool:
    """Whether a drive letter (`Z:`) is mapped to a share on another machine: Windows is asked of the letter only."""
    if len(drive) != 2 or drive[1] != ":":
        return False
    import ctypes

    try:
        return ctypes.windll.kernel32.GetDriveTypeW(drive + "\\") == _DRIVE_REMOTE  # type: ignore[attr-defined]
    except (AttributeError, OSError):
        return False


def _file_text(target: Path) -> str | None:
    """The text of the file an edit names, "" when there is none yet; None when it cannot be read or is larger than
    `EDIT_PREVIEW_BYTES`. Blocking."""
    try:
        if not target.exists():
            return ""
        if not target.is_file() or target.stat().st_size > EDIT_PREVIEW_BYTES:
            return None
        return target.read_text(encoding="utf-8")
    except (OSError, ValueError):
        return None


def _edit_preview(tool: str, tool_input: dict[str, Any], path: str, cwd: str | None) -> str | None:
    """The change an edit would make, as a unified diff against the file as it is now, so that the one asked sees what
    goes and what comes, at the file's own line numbers. None when it cannot be worked out (the file cannot be read,
    is very large, or does not hold the text to be replaced): the ask then shows what the tool was given. A file that
    may be on another machine or a device is not looked at (`_not_here`). Blocking: run it in a worker thread."""
    if tool == "NotebookEdit" or not path:
        return None
    try:
        joined = os.path.abspath(os.path.join(cwd or "", path))  # text only: Windows' GetFullPathName reads no disk
    except (OSError, ValueError):  # ValueError: a path no file can have (a NUL in it)
        return None
    if _not_here(path, cwd, joined):
        return None
    before = _file_text(Path(joined))
    if before is None:
        return None
    after = tool_input.get("content")
    if tool != "Write":
        after = before
        edits = tool_input.get("edits") if tool == "MultiEdit" else [tool_input]
        for edit in edits if isinstance(edits, list) else []:
            old, new = (edit.get("old_string"), edit.get("new_string")) if isinstance(edit, dict) else (None, None)
            if not isinstance(old, str) or not isinstance(new, str):
                return None
            if old and old not in after:
                return None
            after = after.replace(old, new, -1 if edit.get("replace_all") else 1) if old else new + after
    if not isinstance(after, str):
        return None
    lines = list(difflib.unified_diff(before.splitlines(), after.splitlines(), lineterm=""))
    return "\n".join(lines[2:]) or None  # without the two lines that name the file: the title does


def _has_tool_result(obj: dict[str, Any]) -> bool:
    message = obj.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    return isinstance(content, list) and any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content)


def _block_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(c["text"] for c in content if isinstance(c, dict) and isinstance(c.get("text"), str))
    return ""


def _task_kind(obj: dict[str, Any]) -> str:
    task_type = str(obj.get("task_type") or "")
    if task_type == "mcp_task":
        return "bridge" if str(obj.get("description") or "").startswith("agent-bridge/") else "mcp"
    return _TASK_KIND.get(task_type, task_type)


def _slash(raw: dict[str, Any]) -> SlashCommand:
    name = str(raw["name"])
    description = str(raw.get("description") or "")
    ending = raw.get("descriptionEnding")
    if isinstance(ending, str) and ending and description.endswith(ending):
        description = description[: -len(ending)]
    if raw.get("builtin"):
        source = "builtin"
    elif name.startswith("mcp__"):
        source = "mcp"
    elif ":" in name:
        source = "plugin"
    elif ending:
        source = "skill"
    else:
        source = ""
    return SlashCommand(name, description.strip(), str(raw.get("argumentHint") or ""), source)


def _describe(suggestions: list[Any]) -> str:
    parts = []
    for s in suggestions:
        if not isinstance(s, dict):
            continue
        if s.get("type") == "setMode":
            parts.append(f"switch to {s.get('mode')} for this {s.get('destination') or 'session'}")
        elif s.get("type") == "addRules":
            rules = ", ".join(
                f"{r.get('toolName')}({r.get('ruleContent')})" if r.get("ruleContent") else str(r.get("toolName"))
                for r in s.get("rules") or () if isinstance(r, dict)
            )
            parts.append(f"{s.get('behavior') or 'allow'} {rules} in {s.get('destination')}")
        else:
            parts.append(str(s.get("type")))
    return "; ".join(parts)


_KEPT_WHERE = {"session": "for this session", "localSettings": "in this project", "projectSettings": "in this project",
               "userSettings": "in every project"}


def _mcp_words(tool: str) -> str:
    """`mcp__server__tool` as "server tool"; any other tool's name as it is."""
    return " ".join(tool.split("__")[1:]) if tool.startswith("mcp__") else tool


def _plainly(suggestions: list[Any]) -> str:
    """What "allow always" does, in plain words; "" when a suggestion is of a kind or a value not known here, so that
    the answer keeps its label and Claude Code's own terms rather than say less than it does."""
    parts = []
    for s in suggestions:
        where = _KEPT_WHERE.get(str(s.get("destination") or "session")) if isinstance(s, dict) else None
        if where is None:
            return ""
        mode = next((m.label.lower() for m in MODE_CYCLE if m.id == s.get("mode")), None)
        rules = [r for r in s.get("rules") or () if isinstance(r, dict) and r.get("toolName")]
        if s.get("type") == "setMode" and mode:
            parts.append(f"switch to {mode} {where}")
        elif s.get("type") == "addRules" and s.get("behavior", "allow") == "allow" and rules:
            names = ", ".join(str(r.get("ruleContent") or f"any {_mcp_words(str(r['toolName']))}") for r in rules)
            parts.append(f"don't ask again for: {names} ({where})")
        else:
            return ""
    return "Yes, and " + ", and ".join(parts) if parts else ""


def _questions(tool_input: dict[str, Any]) -> tuple[Question, ...]:
    """The questions of an AskUserQuestion call. The id of each is its text, which is how Claude Code keys answers."""
    found: list[Question] = []
    raw = tool_input.get("questions")
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict) or not _str(item.get("question")):
            continue
        options = tuple(
            QuestionOption(str(o["label"]), _str(o.get("description")) or "")
            for o in (item.get("options") if isinstance(item.get("options"), list) else [])
            if isinstance(o, dict) and o.get("label")
        )
        text = str(item["question"])
        found.append(Question(id=text, text=text, header=_str(item.get("header")) or "", options=options,
                              multi_select=bool(item.get("multiSelect"))))
    return tuple(found)


def _edited(approval: _Approval, edited: dict[str, Any] | str | None) -> dict[str, Any]:
    if edited is None:
        return approval.input
    if isinstance(edited, dict):
        return edited
    if approval.kind == "plan":
        return {**approval.input, "plan": edited}
    if approval.kind == "command":
        return {**approval.input, "command": edited}
    raise OrchestratorError("Edited input for this tool must be a JSON object.")


async def _image_blocks(attachments: Sequence[ImageAttachment]) -> list[dict[str, Any]]:
    """The message's image blocks, each image checked (`images.attachment_bytes`); a file given by its path is read
    off the event loop, and only then is there anything to wait for."""
    try:
        return [{"type": "image", "source": {
            "type": "base64", "media_type": attachment.media_type,
            "data": base64.b64encode(attachment_bytes(attachment) if attachment.data is not None else
                                     await asyncio.to_thread(attachment_bytes, attachment)).decode("ascii")}}
            for attachment in attachments]
    except ImageError as exc:
        raise OrchestratorError(str(exc)) from exc


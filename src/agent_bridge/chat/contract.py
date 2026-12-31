"""The contract between the chat screen and whatever runs the conversation.

An *orchestrator* is one persistent agent session: Claude Code over its stream-json route, Codex
over `app-server`, agy over ACP, later a model behind an API key or a local server. The screen
knows nothing about any of them. It calls the methods of `Orchestrator` and draws the `ChatEvent`s
that come back. Everything a route can do differently (which models, which permission modes, which
answers an approval offers) is data in these events, never a branch in the screen. So is which of its
modes ask for nothing (`Capabilities.unattended_modes`): abc never saves one of those as a default.

Rules every orchestrator keeps:

1. `SessionReady` is the first event. It is sent again whenever the session's facts change as a
   whole (a cleared or resumed session) or become known late (tools and servers a route reports only
   after the first message). A repeat is the same session with newer facts: the screen updates in
   place and keeps its transcript. Only a session that cannot start has no `SessionReady`: its one
   event is `SessionEnded(reason="failed_to_start")`.
2. A turn is everything between `TurnStarted` and the `TurnEnded` with the same `turn_id`. Turns do
   not overlap. `origin="agent"` marks a turn the user did not start (a background task finished and
   the agent picked it up). The `TurnStarted` of a turn the user started is queued before `send()`
   (or `run_command()`, rule 12) returns, so an `interrupt()` straight after it ends in a `TurnEnded`
   once the route can reach the agent's turn: a route whose stop needs the agent's own id for the turn
   ends it when that id comes, so a turn the agent never starts stays open (a known limit on Codex and
   NVIDIA). A `turn_id` is the orchestrator's own name for the turn; a route's id for it may come
   later or not at all.
3. `Activity` and `ApprovalRequested` arrive only inside a turn. A repeated `SessionReady`,
   `ApprovalClosed`, `TaskUpdated`, `TaskActivity`, `TaskAnswer`, `UsageUpdated`, `StateChanged`,
   `CommandsChanged`, `CallFailed`, `SteerDelivered`, `SteerReturned`, `Notice` and `SessionList` may
   arrive at any time. So may `McpChangeReady` and `McpChanged` (rule 16), and `MessageGuess`.
4. Streamed text: `Activity` events of kind `message_delta` (and `thinking_delta`) carry the next
   piece of text for one `item_id`; the `message` (or `thinking`) event with the same `item_id`
   carries the whole text and replaces what the pieces built. A route that does not stream sends
   only the whole one. A route that sends only pieces is valid too: pieces with no `item_id` and no
   whole text after them. Such a run of pieces is one text, and it is over when any event that is
   not a piece of the same kind arrives, or at `TurnEnded`. A `SteerDelivered` also ends every text
   still streaming, with an `item_id` or without: the agent may never send the whole of a message
   that a steered message cut off, and what it writes after is a new text.
5. `tool_call`/`tool_result` and `command`/`command_result` pair by `item_id`. A `file_edit` with
   the `item_id` of an open `tool_call` is that call's result. A step with no result by `TurnEnded`
   is over; the screen closes it. `parent_id` names the tool call of the agent's own sub-agent that
   the step belongs to. Between a `command` and its `command_result`, `command_output` events with
   the same `item_id` may carry the next piece of its output in `text`, as a preview: the
   `command_result` carries the whole output and replaces what the pieces built.
6. An `ApprovalRequested` stays open until `answer()` is called for it or `ApprovalClosed` arrives.
   After `interrupt()`, open approvals are closed with reason `cancelled` before `TurnEnded`. A
   request with `questions` asks the user something: it is answered with `answers` and an allowing
   option, or refused like any other.
7. `send()` while a turn is running raises `Busy`: the screen keeps its own queue, or, on a route
   with `Capabilities.steer`, sends the message into the running turn with `steer()` (rule 10).
8. No method blocks on the agent's reply. Results come back as events. A call the route can tell is
   impossible raises at once (`Unsupported`, `Busy`, `OrchestratorError`); a call the agent turns
   down afterwards (a model it will not switch to, a mode it will not enter) comes back as
   `CallFailed`, and nothing has changed unless a `StateChanged` says so. So does one the agent never
   answers, once the route stops waiting for it: the line says it is not confirmed. A route may take
   one switch of a setting at a time and hold the next until the one before is answered; every call
   still ends in exactly one outcome, a `StateChanged` with the value (also one already in force) or
   one `CallFailed`. A route may also hold a turn after `TurnStarted` until the agent has confirmed the
   mode last asked for when it was sent (for work an approval or a command starts, when the user approved
   or gave the command); a turn it then does not start ends `failed` with a line saying why, and nothing
   of it reached the agent.
9. `SessionEnded` is the last event, whichever way the session stopped, and `events()` then ends.
   A turn still running is ended first: `ApprovalClosed` for what is open, then `TurnEnded`.
10. Steering. `steer(message_id, text)` sends a message into the running turn and returns at once
   (rule 8); `message_id` is the caller's own name for it. Every `steer()` that did not raise ends
   in exactly one of two events with that `message_id`: `SteerDelivered` (the agent has the
   message, as part of the turn, from this point on) or `SteerReturned` (it did not get it, and
   the reason says why). That event comes before the `TurnEnded` of the turn the message was sent
   into when that turn ends first, and always before `SessionEnded`. A route that cannot steer
   raises `Unsupported`. `steer()` with no turn running, or with a turn running that takes no
   messages (a compaction a command started, rule 12), does not raise: the message comes back as
   `SteerReturned(reason="no_turn")` and can go as the next message. `send_now(message_id, text)`, offered
   with `Capabilities.send_now`, is for a route whose plain message waits for the turn to end: the message
   goes into the running turn at once, ends in the same two events, and a command that holds the turn up
   goes on in the background. The turn stays one turn.
11. A reopened session (`SessionOptions.resume` or `continue_last`). `SessionHistory` carries its
   earlier conversation, for display only: the past turns, oldest first, each an ordered list of
   entries in which a `UserMessage` may stand anywhere among the steps (a message sent into a running
   turn is one more user message inside it), the steps being whole `StreamEvent`s of the kinds
   `Activity` carries (no pieces: a `message`, never a `message_delta`), and the turn's ending
   (`completed`, `interrupted`, or `failed` with its error). `older` says that older turns exist and
   are not included. It is sent at most once per session opened (at start, or by `open_session()`, rule
   13), after that session's first `SessionReady` and before any `TurnStarted`; a route with nothing to
   show sends none. It is not a turn: it opens no approval, starts no task, changes no usage, and nothing
   in it can be answered, stopped or cancelled. The `SessionReady` that opens a session (at start, or by
   `open_session()`) says `history_follows` when one event stands right behind it in the history's place: the
   `SessionHistory`, or the `Notice` a route sends instead when the history cannot be read. It is False when
   nothing follows (a fresh session, a reopened one with nothing to show) and on every repeated `SessionReady`
   of a session already open. The screen holds a message given on the command line until that event is shown,
   so the message comes after the earlier conversation. The `SessionReady` that opens a new session at start
   in place of the one asked for (`continue_last` that found none to reopen, or could not tell) says
   `fresh_instead`, with the `Notice` that says why right behind it; the screen then sends no message given on
   the command line, which was meant for the session that was not found, and leaves it in the prompt box.
12. A route's own commands. A route with `Capabilities.run_command` runs the commands it lists in
   `SessionReady.slash_commands` itself. `run_command(name, argument)` takes the name without its
   slash and the text typed after the name and the space that follows it, as typed (empty when nothing
   was), and returns at once (rule 8). A name the route does not run, or a command it cannot run now
   (one that must wait for the running turn to end raises `Busy`), raises with a line fit to show and
   changes nothing. Every call that did not raise ends in exactly one of three events: a `Notice` naming
   the command in `Notice.command` (what was done, or what there is to know; any other `Notice` that comes
   meanwhile names none and is not its outcome), the `TurnEnded` of a turn the command started, or
   `CallFailed(call="run_command")` when the agent or the route turns the command down afterwards. A turn a command
   starts is a turn like any other: its `TurnStarted` is queued before `run_command()` returns (rule 2),
   and Stop and the end of the session end it as they end any turn. A repeated `SessionReady` carrying
   what the command changed (a new session name) comes before the `Notice` that says so. A route
   without the flag raises `Unsupported`; its listed commands are run by the agent when it has
   `slash_passthrough`, and not at all otherwise.
13. Sessions in one window. A route with `Capabilities.sessions` can leave the session for another while it
   runs: `new_session()` starts a fresh one, `open_session(session_id)` reopens a saved one, and
   `list_sessions(cursor)` asks for the saved sessions a page at a time. These are calls the screen makes
   for commands of its own (`/clear`, `/resume`), not route commands (rule 12). Each returns at once (rule
   8). None is allowed while a turn runs: each then raises `Busy` and nothing changes. A route may refuse a
   switch, or the list that leads to one, at the call for reasons of its own too (work of the session still
   running, a permission mode switch still unanswered or waiting its turn, a stopped task's cleanup not
   yet done), raising `Busy` with a line fit to show. Each reply such a reason waits on is given up on
   within a bound the route picks, with one line, so replies that never come do not refuse switches for
   good; so is a reply a switch waits on, and the switch then ends in its `CallFailed`. Such work may also
   come while a switch is on its way (an item of a stopped turn can come after the turn's end): the route
   may then refuse the switch before its `SessionReady`, with the line it would have raised at the call,
   in its `CallFailed`.
   `new_session()` and `open_session()` are the two switches; while one is on its way,
   `send()`, `run_command()`, the `set_*` calls and the three calls raise `Busy`. Every switch that did not
   raise ends in exactly one of two outcomes:
   - the switch: a repeated `SessionReady` with the new session's id, then, for an opened session with an
     earlier conversation, its `SessionHistory` (rule 11), then any `Notice` about it (a session that moved
     folders). From that `SessionReady` on, everything is the new session's: its name, its model and effort,
     its usage (the context meter starts again; rate limits belong to the account and carry on), its tasks
     (no `TaskUpdated` of the old session comes after it), its turns and its MCP servers' states (one the new
     session has not reported yet is said so, never carried from the old one). The permission mode is the one
     the window was in. The old session is left as it was saved; nothing more of it arrives.
   - `CallFailed(call="new_session")` or `CallFailed(call="open_session")`, with a line saying why: the
     session is the one it was, and nothing about it changed.
   `list_sessions()` ends in exactly one `SessionList` with the `cursor` it was called with, or
   `CallFailed(call="list_sessions")`. A route without the flag raises `Unsupported` for all three.
14. A task's own work. A route may give the work of a task as events, for a task whose work no bridge
   stream log holds (a sub-agent the agent runs itself). Its `TaskUpdated` says so with `activity`, and
   `TaskActivity(task_id, event)` carries each step, in the shapes `Activity` carries. A task's work is
   never an `Activity`: the conversation's own events hold none of it. Rules 4 and 5 hold within each task
   (its item ids are its own, and a piece of one task never joins a text of another or of the
   conversation). A task runs one or more times: its first `TaskUpdated` opens the first run, one with
   state `finished`, `failed` or `stopped` ends the run, and a `started` or `progress` after an end opens
   the next (the agent gave the same sub-agent more work). Every `TaskActivity` of a task comes after its
   first `TaskUpdated` and before the `TaskUpdated` that ends the run it belongs to; a step still open at
   that end is over. A run that ends with an answer has exactly one `TaskAnswer` with its text, after the
   run's `TaskActivity` and before the `TaskUpdated` that ends it; a run with no answer has none. A
   `TaskAnswer` is the task's, never the agent's own message, and says whose it is. Both may arrive at
   any time (rule 3), with no turn open too, since a task can outlive the turn that started it. After the
   `SessionReady` of a switch (rule 13) none of the old session's arrives. A route that gives no task's
   work this way sends neither event and sets `activity` on no task: a task's transcript is then a bridge
   job's stream log, or there is none.
15. Limits on request. `read_limits()` asks the route for the account's limits as the agent reports them now, for
   a command the user typed, and returns at once (rule 8). Every call that did not raise ends in exactly one
   outcome: a `UsageUpdated` with `answers="read_limits"` whose `limits` are all the windows the agent reports
   (an empty tuple when it reports none now), or one `CallFailed(call="read_limits")` with a line fit to show.
   That `UsageUpdated` is the whole list: the screen forgets windows it knew that are not in it. A route may run
   a short command of the agent's own to read them. A route whose agent reports no limits at all raises
   `Unsupported` with the line that says so. A call still unanswered when the session ends gets its `CallFailed`
   before `SessionEnded` (rule 9); a route gives up on an answer that does not come within a bound it picks,
   with a `CallFailed` saying the limits were not read. Limits belong to the account, not the session: a session
   switch (rule 13) neither cancels a read nor clears what is known. While one read is unanswered a second
   `read_limits()` raises `Busy` with a line fit to show. The screen calls it only for a typed command, never by
   itself after a turn (`refresh_usage` is the automatic one and is unchanged).
16. The agent's own MCP servers. A route with `Capabilities.mcp_edit` changes them for the user, only through the
   agent's own command or call, never by editing the agent's file. Both calls return at once (rule 8); neither is
   allowed while a turn runs or a session switch is on its way (`Busy`, with a line fit to show), and one is taken at a
   time: either raises `Busy` while the outcome of the other is still on its way. A route without the flag raises
   `Unsupported`. `prepare_mcp_change(change)` writes nothing. A change the route can tell is impossible (a name it
   cannot take, the bridge's own server, a scope it does not have, headers on a stdio server) raises `OrchestratorError`
   with a line fit to show. Every call that did not raise ends in exactly one `McpChangeReady` or one
   `CallFailed(call="prepare_mcp_change")`. `apply_mcp_change(change_id)` carries out exactly what that `McpChangeReady`
   described and ends in exactly one `McpChanged` or one `CallFailed(call="apply_mcp_change")`; after a `CallFailed`
   nothing is known to have changed unless its line says so. A `change_id` is good for one apply. A prepared change is
   dropped, and its id refused with a line, at the next prepare, at a session switch and at close; so is one whose
   ground moved (the agent's config changed since it was prepared, where the agent can tell): the user confirms again.
   Calls still unanswered when the session ends get their `CallFailed` before `SessionEnded` (rule 9), and each is given
   up on within a bound the route picks, with a `CallFailed` saying the change is not confirmed. While an apply is on
   its way, `new_session` and `open_session` raise `Busy`; a close ends a command an unanswered call started and waits
   for it, a few seconds at most, before `SessionEnded`. When the route loaded an added server into the running session,
   the repeated `SessionReady` carrying it comes before the `McpChanged`. Secret values (environment values, header
   values, a URL's user-info and query) are masked in every line a route sends; one of them typed again in the
   command, its arguments or the URL is masked there too when it is long enough to be a credential, and a short one
   (`1`, `true`) is not, so what will run stays readable; in an agent's own text a short one is masked where it
   stands alone. A URL with an `@` after its host part is refused by every route (`mcp_edit.check`): a password
   holding a `/`, `?` or `#` cannot be told from the host there.
17. The agent's faster tier. `Capabilities.fast` is the faster service tier the session's model offers now, in the
   agent's own words (its id, its name, its description of what it costs), or None when it offers none; a route never
   emulates one. It follows the model: a switch to a model that offers another tier, or none, is told by a repeated
   `SessionReady`. `SessionReady.fast` and `StateChanged.fast` say whether the tier is on; None says nothing (a route
   with no tier never sets them). `set_fast(on)` turns it on or off for the session and returns at once (rule 8); a
   route with no tier offered now raises `Unsupported` with a line fit to show, except for off while a tier is still
   on from a model that offered one, which it carries out; a route may raise `Unsupported` for off, too, while the
   session is on another tier of the agent's own (the end of this rule), which it leaves as it is; a route may raise
   `Busy` for a call it cannot place yet.
   Every call that did not raise ends in exactly one `StateChanged` carrying `fast` (also when it was so already) or
   one `CallFailed(call="set_fast")`. A
   route gives up on an answer that does not come within a bound it picks, with a `CallFailed` saying the tier is not
   confirmed, and a call still unanswered when the session ends gets its `CallFailed` before `SessionEnded` (rule 9).
   It is allowed while a turn runs, and counts from the next model step or turn, as the agent applies it. A change of
   the tier the agent reports by itself is one `StateChanged` with `fast`. A session opened by a switch (rule 13)
   starts with the tier the agent reports for it; nothing is carried over. The screen never saves the tier. On is the
   offered tier in force: a session the agent runs on another tier of its own is not on, and the route says so in a
   `Notice` rather than show it under the offered tier's name.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, runtime_checkable

from agent_bridge.stream_events import StreamEvent

# --- What an orchestrator offers ------------------------------------------------------------------


@dataclass(frozen=True)
class Choice:
    """One pickable value: a permission mode, an effort level."""

    id: str
    label: str
    description: str = ""


@dataclass(frozen=True)
class ModelChoice:
    id: str
    label: str
    description: str = ""
    efforts: tuple[str, ...] = ()
    default_effort: str | None = None


@dataclass(frozen=True)
class Capabilities:
    """What this route can do. The screen hides or greys what is missing; it never guesses."""

    models: tuple[ModelChoice, ...] = ()
    efforts: tuple[str, ...] = ()  # used when a model lists none of its own
    modes: tuple[Choice, ...] = ()  # permission modes, in the order Shift+Tab cycles them
    plan_mode_id: str | None = None  # the id in `modes` that is plan mode, if there is one
    switch_model: bool = False  # set_model works after the session started
    switch_effort: bool = False
    switch_mode: bool = False
    images: bool = False
    interrupt: bool = True
    resume: bool = False
    context_meter: bool = False  # UsageUpdated carries context_used and context_size
    slash_passthrough: bool = False  # a "/name args" message is run by the agent as a command
    background_tasks: bool = False  # TaskUpdated events arrive
    stop_task: bool = False
    steer: bool = False  # steer() sends a message into the running turn (rule 10)
    send_now: bool = False  # send_now() does, on a route where a plain message waits for the turn's end (rule 10)
    run_command: bool = False  # run_command() runs the commands listed in slash_commands (rule 12)
    sessions: bool = False  # new_session(), list_sessions() and open_session() work (rule 13)
    # ids in `modes` in which the agent acts without asking for anything and is not held to the project folder. abc
    # never saves one as a default (see the user guide); a route lists every such mode it offers.
    unattended_modes: tuple[str, ...] = ()
    mcp_edit: bool = False  # prepare_mcp_change() and apply_mcp_change() change the agent's own MCP servers (rule 16)
    mcp_scopes: tuple[Choice, ...] = ()  # where the agent keeps them, its default first; empty: one place only
    fast: Choice | None = None  # the faster tier the session's model offers now, in the agent's words (rule 17)


@dataclass(frozen=True)
class SlashCommand:
    name: str  # without the leading slash
    description: str = ""
    argument_hint: str = ""
    source: str = ""  # "builtin", "skill", "plugin", "mcp", as far as the route tells


@dataclass(frozen=True)
class McpServer:
    name: str
    status: str = ""  # the route's own word: connected, failed, needs-auth


@dataclass(frozen=True)
class SessionOptions:
    cwd: str
    model: str | None = None
    effort: str | None = None
    mode: str | None = None
    resume: str | None = None  # a session id to reopen
    continue_last: bool = False
    skip_permissions: bool = False
    chrome: bool = False
    extra_args: tuple[str, ...] = ()
    env: Mapping[str, str | None] | None = None  # added to the child's environment; None takes the name out of it
    # Claude Code only: the parts of its start abc leaves out (`settings.CLAUDE_SWITCHES`; see the small start in
    # `claude.py`). Empty, as here, starts it as it starts by itself; `cli.py` fills it for abc's own starts.
    left_out: frozenset[str] = frozenset()
    # Codex only: big command results are saved outside the conversation and the model is given a short version
    # (`big_results.py`). Off, as here, starts Codex as it starts by itself; `cli.py` fills it for abc's own starts.
    short_results: bool = False
    # Claude Code only: big shell results are saved outside the conversation and the model is given a short version,
    # by a hook abc answers itself (`claude.py`, `big_results.claude_answer`). Off, as here; `cli.py` fills it.
    claude_short_results: bool = False
    # The routes (by `Orchestrator.name`) whose session is given abc's tool server, `abc-tools` (`toolsvc/launch.py`).
    # None, as here, gives it to none; `cli.py` fills it for abc's own starts.
    tools_routes: frozenset[str] = frozenset()
    # abc's own record (`trace.py`, the `tracing` setting): off, the hooks abc answers or starts and its tool server
    # write no counts line. On, as here; `cli.py` fills it for abc's own starts.
    tracing: bool = True
    # abc's work record (`record.py`, the `record` setting): off, nothing new is written. On, as here; `cli.py` fills
    # it for abc's own starts.
    record: bool = True
    # Claude Code only: abc may start a long conversation's session again from a short handover (`handover.py`, the
    # `fresh_start` setting). On, as here; `cli.py` fills it for abc's own starts.
    fresh_start: bool = True
    # The fresh start also in a long conversation whose cache is still warm (`fresh_start` set to `warm`). Off.
    fresh_start_warm: bool = False
    # Claude Code only: nobody types in this session, so it is not kept waiting between calls (`claude.short_cache_env`).
    short_cache: bool = False
    # Whether the route is to guess the owner's next message after each turn (`MessageGuess`). Off, as here;
    # `cli.py` turns it on for a window, not for print mode.
    guess: bool = False
    # Codex, agy and NVIDIA only: abc guesses the next message itself, with a call to a model of NVIDIA's (`guess.py`,
    # the `guess_nvidia` setting). Off, as here; `cli.py` turns it on for a window when the setting is `on`.
    guess_nvidia: bool = False
    # The work record shared with sub-agents (`record.py`, the `record_share` setting): off, no sub-agent is filed
    # under the conversation and none is told of `abc recall`. On, as here; `cli.py` fills it for abc's own starts.
    record_share: bool = True
    # Claude Code only: abc tells each of Claude Code's own sub-agents in a line how to look the work record up
    # (`claude.SHARE_NOTE`). Off, as here; `cli.record_reach` turns it on when the record is there and shared.
    share_note: bool = False
    # Claude Code only: a Bash command that is one `abc recall` lookup and nothing more (`record_cli.plain_recall`)
    # runs without asking in the modes that ask. Off, as here; `cli.record_reach` turns it on when the record is
    # there.
    recall_unasked: bool = False
    # The bridge's MCP server: on Codex and NVIDIA given to each thread with its tools approved in advance, on Claude
    # Code and agy as the owner registered it. Off for abc's own jobs and leads (`agents/`): left out of Codex's and
    # NVIDIA's threads, its tools refused on Claude Code; agy has no switch for it.
    bridge_server: bool = True
    # The MCP servers and connectors the owner set up in the agent itself. Off for abc's own jobs, which use those of
    # abc's list (`tools/`): turned off for Codex's threads; Claude Code's go by the job's flags (`agents/routes.py`).
    own_servers: bool = True
    # The agent's own sub-agents: Claude Code's Agent tool, Codex's (`agents.enabled`). Off for abc's leads, which
    # start sub-agents with `abc agent`; agy has no switch for them.
    own_agents: bool = True
    # A line for the model's standing instructions, beside the record's (`share_note`): how a lead starts sub-agents
    # (`agents.routes.LEAD_NOTE`). Sent where the route sends the record's line.
    agents_note: str | None = None
    # What the session starts with for the owner's skills (`skills.Shown`; `skills.reach` fills it): the lines on
    # those the agent does not list by itself, sent after `agents_note`; on Claude Code what its `--settings` takes.
    skills: Any = None
    # The line on the owner's MCP servers the agent has not got itself (`skills.Shown`; `tools.servers.reach` fills it), sent
    # after the others.
    tools: Any = None


@dataclass(frozen=True)
class ImageAttachment:
    """An image for the next message: a file on disk, or bytes held in memory (a pasted image)."""

    path: str | None = None
    data: bytes | None = None
    media_type: str = "image/png"


# The size of what a message may carry as images, in bytes as they are before they are encoded for the agent. A route
# refuses a larger image, or a message whose images together are larger, before it reads or writes anything, so an
# attachment can never hold the event loop for long or grow without bound. Encoding 20 MiB for an agent's input took
# about a second on the machine these were set on, 5 MiB a quarter of one.
MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_MESSAGE_IMAGE_BYTES = 20 * 1024 * 1024


# --- Events ---------------------------------------------------------------------------------------


@dataclass(frozen=True)
class SessionReady:
    session_id: str | None
    model: str | None
    effort: str | None
    mode: str | None
    cwd: str
    capabilities: Capabilities
    slash_commands: tuple[SlashCommand, ...] = ()
    mcp_servers: tuple[McpServer, ...] = ()
    tools: tuple[str, ...] = ()
    orchestrator: str = ""  # "claude", "codex", "agy", ...
    version: str | None = None  # the CLI's own version, when it reports one
    name: str | None = None  # the session's own name, when it has one
    history_follows: bool = False  # one event, its history or the Notice in its place, comes right after (rule 11)
    fresh_instead: bool = False  # a new session in place of the one asked for at start (rule 11)
    fast: bool | None = None  # the faster tier is on; None: nothing to say (rule 17)


@dataclass(frozen=True)
class TurnStarted:
    turn_id: str
    origin: Literal["user", "agent"] = "user"


@dataclass(frozen=True)
class Activity:
    """One step of the agent's work, in the shape `stream_events` already gives every CLI's output."""

    event: StreamEvent


# The plan approval's words, the same on every route.
PLAN_HEADING = "Ready to code?"
PLAN_QUESTION = "Would you like to proceed?"
PLAN_YES = "Yes, go ahead with this plan"
PLAN_NO = "No, keep planning"


@dataclass(frozen=True)
class ApprovalOption:
    id: str
    label: str
    kind: Literal["allow_once", "allow_always", "deny", "other"] = "other"
    description: str = ""
    wording: str = ""  # the whole answer in plain words, shown in the dialog in place of label and description


@dataclass(frozen=True)
class QuestionOption:
    label: str
    description: str = ""


@dataclass(frozen=True)
class Question:
    """One thing the agent asks the user, inside an `ApprovalRequested`."""

    id: str  # the key of this question in `answer(answers=...)`
    text: str
    header: str = ""  # a word or two naming the question
    options: tuple[QuestionOption, ...] = ()
    multi_select: bool = False
    allow_text: bool = True  # the user may type an answer of their own


@dataclass(frozen=True)
class ApprovalRequested:
    """The agent wants to do something and waits for the user. The route supplies the answers."""

    request_id: str
    kind: Literal["command", "edit", "tool", "mcp", "plan", "question", "key", "other"]  # `key`: a yes is `WindowCalls.give_key`
    title: str
    options: tuple[ApprovalOption, ...]
    tool: str | None = None
    input: dict[str, Any] | str | None = None
    detail: str | None = None  # the command line, the plan's Markdown, a diff: whatever is to be read
    can_edit_input: bool = False  # answer() accepts edited_input (a changed command, an edited plan)
    edit_text: str | None = None  # with can_edit_input: the text to edit (the command line, the plan);
    #                               answer() then takes the edited text as a str. None: `input` is edited.
    questions: tuple[Question, ...] = ()  # kind "question": answered with answer(answers=...)
    can_add_message: bool = False  # answer() accepts message (said to the agent with a refusal)
    item_id: str | None = None  # the tool call this is about, when the route ties them
    parent_id: str | None = None
    # How the dialog says it, each optional: the heading (else `title`), what it is about on a dim line under that,
    # the question over the answers, and kind "edit": the change as a unified diff at the file's own line numbers,
    # shown in place of `detail` (which a diff in `detail` itself also gets).
    heading: str = ""
    about: str = ""
    question: str = ""
    diff: str | None = None
    task_id: str | None = None  # a job of `abc agent` asks: it stays open when the session of the window's agent ends


@dataclass(frozen=True)
class ApprovalClosed:
    request_id: str
    reason: Literal["answered", "cancelled", "timed_out"] = "answered"


@dataclass(frozen=True)
class TaskUpdated:
    """A background task of the agent: a bridge job, one of its own sub-agents, a long command.

    A task with a `job_id` is a bridge job: the bridge keeps its stream log, so the screen can open
    its transcript while it runs and after it ends. A task with `activity` has its work sent as
    `TaskActivity` events instead (rule 14), and may run again after it ended. `label` is the route's
    own word for the task; `name` is the name the sub-agent was given, and the screen shows it in place
    of the label.
    """

    task_id: str
    state: Literal["started", "progress", "finished", "failed", "stopped"]
    kind: str = ""  # "bridge", "agent", "shell", as far as the route tells
    label: str | None = None
    detail: str | None = None  # the latest activity line
    job_id: str | None = None  # the bridge job id, when the task is a bridge job and the id is known
    backend: str | None = None
    usage: dict[str, int] | None = None
    item_id: str | None = None  # the tool call that started it
    name: str | None = None  # the name the sub-agent was given (a bridge job's label), when known
    model: str | None = None  # the model asked for, when known
    activity: bool = False  # the route sends this task's own work as `TaskActivity` events (rule 14)
    messages: bool = False  # the task takes the user's messages (`WindowCalls.tell_task`)
    # A bridge job's model as the bridge last said the job runs on it (a result, the job's log, its status line), once
    # it has said one: agy's resolver can move a job to another maker's model than the one asked for. Never sent by
    # itself. The task's row shows `model`; the work record files the job at this one (`record.py`).
    ran_on: str | None = None


@dataclass(frozen=True)
class TaskActivity:
    """One step of a task's own work (rule 14), in the shape `Activity` carries. Never part of the
    conversation: the screen keeps it for the task and shows it in the task's transcript. A `UserMessage` is a
    message the task was sent."""

    task_id: str
    event: StreamEvent | UserMessage


@dataclass(frozen=True)
class TaskAnswer:
    """The answer a run of a task ended with (rule 14), for the conversation. It is the task's, not the
    agent's own message: `name` and `label` say whose it is, as the task's row names it. One sent with no `name`
    takes the name a later `TaskUpdated` of the same task gives (the screen redraws whose it is)."""

    task_id: str
    text: str
    name: str | None = None  # the sub-agent's own name, when known
    label: str | None = None  # the task's label


@dataclass(frozen=True)
class RateLimit:
    name: str  # the route's own name for the window: "five_hour", "weekly", ...
    used_percent: float | None = None
    resets_at: str | None = None  # ISO 8601, UTC
    status: str | None = None
    label: str | None = None  # the window's name for people, as the route words it


@dataclass(frozen=True)
class UsageUpdated:
    context_used: int | None = None  # tokens in the context window now
    context_size: int | None = None
    # The last turn's counts, under the agent's own names. Sent inside a turn they are that turn so far, and the
    # screen keeps them over `TurnEnded.usage`, which a route may fill with less (Codex: its last model request).
    tokens: dict[str, int] | None = None
    cost_usd: float | None = None
    limits: tuple[RateLimit, ...] = ()
    # The call this event is the outcome of (`read_limits`, rule 15); None for every other update. Not compared.
    answers: str | None = field(default=None, compare=False)


@dataclass(frozen=True)
class StateChanged:
    """The model, effort or mode changed, whoever changed it. None means that one did not."""

    model: str | None = None
    effort: str | None = None
    mode: str | None = None
    fast: bool | None = None  # the faster tier is on or off now (rule 17)


@dataclass(frozen=True)
class CallFailed:
    """A call that returned without an error was turned down by the agent afterwards."""

    call: str  # the Orchestrator method: "set_model", "set_effort", "set_mode", "refresh_usage", "read_limits",
    #            "stop_task", "run_command", ...
    message: str  # fit to show to the user


@dataclass(frozen=True)
class CommandsChanged:
    slash_commands: tuple[SlashCommand, ...] = ()


@dataclass(frozen=True)
class SteerDelivered:
    """A message sent with `steer()` reached the agent: it is part of the turn from this point on."""

    message_id: str


@dataclass(frozen=True)
class SteerReturned:
    """A message sent with `steer()` did not reach the agent, and comes back to the user.

    `no_turn`: no turn could take it (none was running, it ended by itself before the message could
    go in, or the turn running takes no messages, as a compaction does); the message can go as the
    next one. `stopped`: the turn was stopped and
    the message went with it. `failed`: the agent refused it or the turn failed; `error` says why,
    in a line fit to show.
    """

    message_id: str
    reason: Literal["no_turn", "stopped", "failed"]
    error: str | None = None


@dataclass(frozen=True)
class UserMessage:
    """A message the user sent, in an earlier turn of a reopened session (rule 11)."""

    text: str


@dataclass(frozen=True)
class PastTurn:
    """One earlier turn of a reopened session (rule 11): what was said and done in it, in order, and how it
    ended. The steps are whole `StreamEvent`s; a step with no result was left open when the turn ended."""

    entries: tuple[StreamEvent | UserMessage, ...]
    status: Literal["completed", "interrupted", "failed"] = "completed"
    error: str | None = None


@dataclass(frozen=True)
class SessionHistory:
    """The earlier conversation of a reopened session, for display only (rule 11): past turns, oldest first."""

    turns: tuple[PastTurn, ...]
    older: bool = False  # older turns exist and are not included


@dataclass(frozen=True)
class Notice:
    """One line for the user about the session itself, outside any turn: a reopened session that moved
    folders, a new session where an earlier one was asked for. It may arrive at any time after the first
    `SessionReady` (rule 3)."""

    text: str
    # The command whose outcome this is (rule 12), as `run_command` was given it; None for every other line. Not
    # compared: a line is the same line whichever call it ends.
    command: str | None = field(default=None, compare=False)
    # A line about how the session runs that the user would not learn otherwise (abc's hook not trusted by Codex,
    # `big_results.py`): print mode writes it on stderr without `--verbose` too.
    always: bool = False


@dataclass(frozen=True)
class SessionInfo:
    """One saved session a route can reopen (rule 13)."""

    session_id: str
    name: str | None = None  # the session's own name, when it has one
    preview: str = ""  # the start of its first message
    used_at: float | None = None  # when it was last used, in seconds since the epoch
    made_by: str | None = None  # the app that made it, in the route's own word
    current: bool = False  # the session this window is in


@dataclass(frozen=True)
class SessionList:
    """One page of saved sessions, newest first, as `list_sessions(cursor)` asked (rule 13)."""

    sessions: tuple[SessionInfo, ...]
    cursor: str | None = None  # the cursor this page was asked for with; None for the first page
    next_cursor: str | None = None  # what to pass to `list_sessions` for the next page; None on the last


@dataclass(frozen=True)
class McpChange:
    """A change to the agent's own MCP servers the user asked for (rule 16): a server to add (a stdio server's
    `command`, or an HTTP server's `url`, never both) or one to remove (its name alone)."""

    action: Literal["add", "remove"]
    name: str
    command: str | None = None  # add: the program of a stdio server...
    args: tuple[str, ...] = ()
    url: str | None = None  # ...or the URL of an HTTP server; exactly one of command and url
    env: tuple[tuple[str, str], ...] = ()  # stdio only
    headers: tuple[tuple[str, str], ...] = ()  # HTTP only
    scope: str | None = None  # the route's own word for where it is kept; None: the route's default


@dataclass(frozen=True)
class McpChangeReady:
    """What `apply_mcp_change(change_id)` would do, for the user to confirm (rule 16). Nothing is written yet."""

    change_id: str
    lines: tuple[str, ...]  # what will be run or written and which file changes, secret values masked
    replaces: bool | None = None  # a server of that name is there now (an add would replace it); None: not known
    loads: str = "next_session"  # when the agent uses the change: "now", "next_turn" or "next_session"


@dataclass(frozen=True)
class McpChanged:
    """A prepared change was carried out (rule 16)."""

    change_id: str
    lines: tuple[str, ...]  # what was done, as the agent said it, secret values masked


@dataclass(frozen=True)
class TurnEnded:
    turn_id: str
    status: Literal["completed", "interrupted", "failed"] = "completed"
    error: str | None = None
    usage: dict[str, int] | None = None
    duration_s: float | None = None
    # False when the route knows the turn ended before the agent took it (its write lost, refused or never
    # written): as far as the route can tell the session got no turn from it. A route that cannot tell leaves it True (agy and Claude Code do). Not
    # compared.
    taken: bool = field(default=True, compare=False)
    limited: bool = False  # it failed because the plan it runs on refused it for its usage limit


@dataclass(frozen=True)
class SessionEnded:
    reason: str = "closed"  # "closed", "exited", "crashed", "failed_to_start"
    exit_code: int | None = None
    error: str | None = None


@dataclass(frozen=True)
class MessageGuess:
    """What the agent thinks the owner will write next, sent some time after a `TurnEnded` with
    `SessionOptions.guess`. Only shown: nothing is sent until the owner takes it and presses Enter."""

    text: str


ChatEvent = (
    SessionReady
    | TurnStarted
    | Activity
    | ApprovalRequested
    | ApprovalClosed
    | TaskUpdated
    | TaskActivity
    | TaskAnswer
    | UsageUpdated
    | StateChanged
    | CommandsChanged
    | CallFailed
    | SteerDelivered
    | SteerReturned
    | MessageGuess
    | SessionHistory
    | Notice
    | SessionList
    | TurnEnded
    | SessionEnded
    | McpChangeReady
    | McpChanged
)


def add_env(env: dict[str, str], extra: Mapping[str, str | None] | None) -> dict[str, str]:
    """`env` with a session's extra environment (`SessionOptions.env`) put over it: a value of None takes the name
    out, however it is cased on Windows."""
    for key, value in (extra or {}).items():
        if value is not None:
            env[key] = value
            continue
        for name in [n for n in env if n == key or (os.name == "nt" and n.upper() == key.upper())]:
            del env[name]
    return env


# --- Errors ---------------------------------------------------------------------------------------


class OrchestratorError(Exception):
    """A call could not be carried out. The message is fit to show to the user."""


class Busy(OrchestratorError):
    """`send()` was called while a turn is running."""


class Unsupported(OrchestratorError):
    """This route cannot do that (see `Capabilities`)."""


# --- The orchestrator -----------------------------------------------------------------------------


class SendsNow(Protocol):
    """What an orchestrator has beside `Orchestrator` when it offers `Capabilities.send_now`."""

    async def send_now(self, message_id: str, text: str, attachments: Sequence[ImageAttachment] = ()) -> None:
        """`steer()` with what holds the turn up moved to the background (rule 10)."""


@runtime_checkable
class Orchestrator(Protocol):
    name: str

    async def start(self, options: SessionOptions) -> None:
        """Start the session. Returns once the process is running; `SessionReady` follows as an event.

        A session that cannot start still ends in `SessionEnded(reason="failed_to_start")`.
        """

    def events(self) -> AsyncIterator[ChatEvent]:
        """The session's events, in order, for one consumer. Ends after `SessionEnded`."""

    async def send(self, text: str, attachments: Sequence[ImageAttachment] = ()) -> None:
        """Send the user's message and start a turn. Raises `Busy` while a turn is running."""

    async def steer(self, message_id: str, text: str, attachments: Sequence[ImageAttachment] = ()) -> None:
        """Send a message into the running turn and return at once (rule 10). `message_id` is the
        caller's own; the outcome comes back as `SteerDelivered` or `SteerReturned` with it. Raises
        `Unsupported` on a route that cannot steer."""

    async def interrupt(self) -> None:
        """Stop the running turn, and anything it left running. Does nothing between turns."""

    async def answer(
        self,
        request_id: str,
        option_id: str,
        *,
        edited_input: dict[str, Any] | str | None = None,
        message: str | None = None,
        answers: Mapping[str, Sequence[str]] | None = None,
    ) -> None:
        """Answer an open approval with one of its options.

        `answers` goes with a request that has `questions`: for each `Question.id`, the labels the
        user chose or the text they typed.
        """

    async def set_model(self, model: str, effort: str | None = None) -> None: ...

    async def set_effort(self, effort: str) -> None: ...

    async def set_mode(self, mode: str) -> None: ...

    async def refresh_usage(self) -> None:
        """Ask the route for current usage. The answer comes as `UsageUpdated`."""

    async def read_limits(self) -> None:
        """Ask the route for the account's limits now and return at once (rule 15): one `UsageUpdated` with
        `answers="read_limits"` follows, or one `CallFailed("read_limits")`. Raises `Busy` while a read is
        unanswered, and `Unsupported` on a route whose agent reports no limits."""

    async def stop_task(self, task_id: str) -> None: ...

    async def run_command(self, name: str, argument: str = "") -> None:
        """Run one of the route's own commands and return at once (rule 12). `name` is one of
        `SessionReady.slash_commands`, without its slash; `argument` is the text typed after it. Raises
        `Unsupported` on a route without `Capabilities.run_command`."""

    async def new_session(self) -> None:
        """Leave the session for a fresh one in the same window and return at once (rule 13). Raises `Busy`
        while a turn runs, and `Unsupported` on a route without `Capabilities.sessions`."""

    async def list_sessions(self, cursor: str | None = None) -> None:
        """Ask for one page of the saved sessions and return at once (rule 13); a `SessionList` follows. Raises
        `Unsupported` on a route without `Capabilities.sessions`."""

    async def open_session(self, session_id: str) -> None:
        """Leave the session for the saved one `session_id` in the same window and return at once (rule 13).
        Raises `Busy` while a turn runs, and `Unsupported` on a route without `Capabilities.sessions`."""

    async def close(self) -> None:
        """End the session and leave no process behind. Safe to call twice."""

    async def prepare_mcp_change(self, change: McpChange) -> None:
        """Say what adding or removing an MCP server of the agent would do, writing nothing, and return at once (rule
        16); a `McpChangeReady` follows. Raises `Unsupported` on a route without `Capabilities.mcp_edit`."""

    async def apply_mcp_change(self, change_id: str) -> None:
        """Carry out the change a `McpChangeReady` described and return at once (rule 16); a `McpChanged` follows.
        Raises `Unsupported` on a route without `Capabilities.mcp_edit`."""

    async def set_fast(self, on: bool) -> None:
        """Turn the agent's faster tier on or off for the session and return at once (rule 17): one `StateChanged`
        with `fast` follows, or one `CallFailed("set_fast")`. Raises `Unsupported` where `Capabilities.fast` is None,
        unless it turns off a tier that is still on."""


# --- The window -----------------------------------------------------------------------------------
#
# abc's window is a program of its own (`window/`). `session.py` keeps the conversation: it has the orchestrator, sends
# it what the window asks, and tells the window every `ChatEvent` as it came, and these. Some are told in the window's
# words, or settled on this side:
#
# - The user's message is a `UserMessage` once the agent has it: after `send` was taken (its turn's `TurnStarted` may
#   come just before it), and for a message steered into a turn when it reached the agent. `SteerDelivered` and
#   `SteerReturned` are not told: a steered message that did not reach the agent comes back as `GivenBack`, or waits in
#   `Waiting.queued` for the next turn. `GivenBack` is only ever for a message that was waiting (queued, steering, or
#   the one given on the command line); a `submit` or `send_now` refused with an error leaves its text in the prompt.
# - A refusal with no call to answer (a message sent from the queue, a steered one, a `move` that did not start) is a
#   `CallFailed` with the call's name: "send", "steer", "move".
# - `!` and a command: an `Activity` with a `command` step and then its `command_result`, tool "Shell", item ids
#   "shell-N", outside any turn. `Working` is on while it runs: Esc has something to stop.
# - A step that starts an agent, and its result, come with tool "Agent" and input {"description", "who"}
#   (`launches.py`); a bridge job's `TaskUpdated` with `backend` as who runs it and `name` as its label, else the first
#   line of its prompt. An approval abc can answer itself never reaches the window.
# - `SessionEnded(reason="failed_to_start")` comes only when nothing else will be tried; the window then opens its model
#   picker, and `agents` and `move` work.
# - `McpChangeReady.lines` begin with the question's title. It may come while an approval is open: the window asks
#   them in turn.


@dataclass(frozen=True)
class Hello:
    """The first thing the window is told."""

    version: str
    cwd: str
    home: str
    settings: dict[str, Any]  # abc's saved settings by their names in the file; what is not saved is not there
    settings_path: str | None
    agents: tuple[Choice, ...]  # the agents abc has, with their titles
    history: tuple[str, ...]  # the messages sent before, oldest first
    prompt: str = ""  # a message given on the command line that waits in the prompt (`abc -r`, or held)
    pick_session: bool = False  # a `SessionList` follows (or a `Notice` when there is none, and the session starts),
    # and the session starts with `open_session`


@dataclass(frozen=True)
class Working:
    """Whether Esc has something to stop: from the moment a message is sent, so before its `TurnStarted`, until the
    turn and what was queued behind it are over; and while the user's `!` command runs."""

    on: bool


@dataclass(frozen=True)
class Waiting:
    """The messages that have not gone yet, whole each time: `queued` go after the turn, `steering` into it."""

    queued: tuple[str, ...] = ()
    steering: tuple[str, ...] = ()


@dataclass(frozen=True)
class GivenBack:
    """A message that did not go: it returns to the prompt, before what was typed since."""

    text: str


@dataclass(frozen=True)
class Resuming:
    """The conversation's plan ran out, and abc sends "continue" itself at `at` (ISO 8601, UTC), unless Esc (`interrupt`)
    cancels it. None: it does not, or no longer."""

    at: str | None = None


@dataclass(frozen=True)
class PlanLimits:
    """What is left of one plan, for `/usage` (`read_plans`), whole each time: what was last known comes first, then what
    the plan says now."""

    plan: str
    title: str
    limits: tuple[RateLimit, ...] = ()
    read_at: str | None = None  # when `limits` were read (ISO 8601, UTC)
    note: str | None = None  # why there are none, or none newer
    reading: bool = False  # it is being asked now


@dataclass(frozen=True)
class Cleared:
    """The conversation on the screen is over: its rows and its tasks go."""


@dataclass(frozen=True)
class AgentColumn:
    """One agent in the model picker."""

    agent: str
    title: str
    models: tuple[ModelChoice, ...]
    efforts: tuple[str, ...] = ()  # for a model that lists none of its own
    model: str | None = None  # used now, or last
    effort: str | None = None
    plan: str = ""  # what is left of its plan, in a few words
    here: bool = False  # the agent of this session
    refused: str = ""  # why none of its models can be picked now


# A message of the user's that went to the agent, a step of a past turn and a step in a task's work are told by the
# same `UserMessage` and `StreamEvent`: `TaskActivity.event` may be either.
WindowEvent = (ChatEvent | Hello | UserMessage | Working | Waiting | GivenBack | Resuming | PlanLimits | Cleared)


@dataclass(frozen=True)
class KeysKept:
    """The names of the owner's keys there are now, and what there is to say of the last change."""

    names: tuple[str, ...] = ()
    note: str = ""


class WindowCalls(Protocol):
    """What the window may ask. Each is answered with its result, or with an `OrchestratorError` whose line the window
    shows. What a call brings about comes as events."""

    async def submit(self, text: str) -> bool:
        """The user pressed Enter: a message, a command abc or the agent runs, or `!` and a command for the shell. A
        message goes now, into the running turn, or after it, as the agent can take it. True: the text may be kept in
        the history (it holds no secret)."""

    async def send_now(self, text: str) -> bool:
        """`submit`, with all that waits: into the running turn at once, or in place of it."""

    async def interrupt(self) -> None:
        """Stops the user's shell command if one runs, else the turn, else the wait `Resuming` told of."""

    async def answer(self, request_id: str, option_id: str, edited_input: dict[str, Any] | str | None = None,
                     message: str | None = None, answers: Mapping[str, Sequence[str]] | None = None) -> None: ...

    async def set_model(self, model: str, effort: str | None = None) -> None: ...

    async def set_effort(self, effort: str) -> None: ...

    async def set_mode(self, mode: str) -> None: ...

    async def agents(self) -> tuple[AgentColumn, ...]:
        """The model picker's columns."""

    async def move(self, agent: str, model: str | None = None, effort: str | None = None) -> None:
        """Goes on with another agent in this window, with the conversation when it can be carried over."""

    async def list_sessions(self, cursor: str | None = None) -> None: ...

    async def open_session(self, session_id: str | None) -> None:
        """Opens a saved session; None, where `Hello.pick_session` asked, starts a new one."""

    async def read_limits(self) -> None: ...

    async def read_plans(self) -> None:
        """Asks what is left of every plan but the one in use, which `read_limits` tells: `PlanLimits` for each."""

    async def counts(self) -> tuple[str, ...]:
        """What abc's own record says of this session's use, a line each, for `/usage`."""

    async def save(self, key: Sequence[str], value: str | bool | None) -> dict[str, Any]:
        """Saves one of abc's settings; None removes it. Answers with abc's settings after it, as `Hello.settings` gives
        them, the effort saved for an agent removed when the model saved now lacks it; a `Notice` says when the setting
        was not written, or that effort was removed."""

    async def apply_mcp_change(self, change_id: str) -> None: ...

    async def drop_mcp_change(self, change_id: str) -> None: ...

    async def keys(self) -> KeysKept:
        """The owner's own keys (`tools/private.py`), for `/private`."""

    async def keep_keys(self, text: str, name: str = "") -> KeysKept:
        """Keeps the keys in `text`, the one of `name` or an `.env` file's. `text` goes to Windows' encrypted store and
        nowhere else: into no message, history, record or log."""

    async def remove_key(self, name: str) -> KeysKept: ...

    async def give_key(self, request_id: str, text: str) -> str:
        """The key an agent asked for (an `ApprovalRequested` of kind `key`). Answers with where it is now."""

    # The private chat (`private_chat/`), with a model on this PC. What it says comes as the answer to `private_next` and
    # never as an event: an event goes to more than the window.

    async def private_ready(self) -> str:
        """Starts the model, so that it is ready for the first message. Answers with its name."""

    async def private_say(self, text: str) -> None: ...

    async def private_next(self) -> tuple[dict[str, Any], ...]:
        """What came since the last call, waited for: `text` of the model, what was `did`, a change it wants to make
        (`ask`, with its `id`, `title`, `lines` and `warn`), and the `end` of its turn."""

    async def private_answer(self, asked: int, yes: bool) -> None: ...

    async def private_stop(self) -> None: ...

    async def private_clear(self) -> None:
        """Forgets the conversation."""

    async def files(self) -> tuple[str, ...]:
        """The project's files, for `@`."""

    async def paste_image(self, draft: str) -> str | None:
        """Takes the clipboard's image: the mark that stands for it in the message; None when it holds none. `draft`
        is the text in the prompt: an image it marks is kept."""

    async def attach_image(self, path: str, draft: str) -> str | None:
        """Takes an image file, as `paste_image`; None when `path` names no file. `path` is the text pasted, as it came
        (quoted, or a file URL)."""

    async def open_task(self, task_id: str) -> None:
        """Sends the work of a bridge job as `TaskActivity` events from its start, until `close_task`. (A task with
        `TaskUpdated.activity` has sent its work all along.)"""

    async def close_task(self, task_id: str) -> None: ...

    async def stop_task(self, task_id: str) -> None: ...

    async def tell_task(self, task_id: str, text: str) -> None:
        """Sends a message to a task whose `TaskUpdated.messages` is on. Shown in the task's transcript as a
        `UserMessage`; a `Notice` says what happened to it when it did not simply go."""


@dataclass
class Call:
    """One method call a test double received."""

    name: str
    args: tuple[Any, ...] = ()
    kwargs: dict[str, Any] = field(default_factory=dict)

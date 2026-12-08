"""Codex as a chat orchestrator: one `codex app-server --stdio` process kept running for the whole session.

The route, as tested against Codex 0.172.0:

    codex app-server --stdio [-c key=value ...] [extra args]

JSON-RPC goes both ways, one object per line, without a `"jsonrpc"` field (`rpc.RpcPeer`).

Start-up is exactly this, and no other call:

1. request `initialize` with the client's name and version and `capabilities.experimentalApi`;
2. on its reply, notification `initialized`, then requests `account/read` and `model/list`, both written
   before either reply comes;
3. with both replies in: no account while `requiresOpenaiAuth` is true means Codex is not logged in, and
   the session ends as `failed_to_start` with a line saying to run `codex login`. No account with
   `requiresOpenaiAuth` false is a provider with an API key, and goes on;
4. request `thread/start` with `cwd`, the mode's `approvalPolicy` and `sandbox`, and `model` when one was
   asked for. In every mode `config` also approves the bridge's own tools in advance
   (`mcp_servers.agent-bridge.tools.<name>.approval_mode = "approve"`): Codex refuses an MCP tool it would
   ask about when it may not ask, and the approval can be given at `thread/start` only, so a session that
   started without it could never switch to a mode that does not ask and keep the bridge. A Codex with no `agent-bridge` server refuses that config with an
   error that names `mcp_servers.agent-bridge`; on that error alone `thread/start` is sent once more
   without `config`. `ephemeral` is not sent;
5. its reply gives the thread id (the session id), the model, the effort and the CLI version, and
   `SessionReady` follows. Usage and limits that arrive earlier are held and sent right after it.
   `mcpServer/startupStatus/updated` fills the MCP servers; `SessionReady` is sent again when that set
   has changed and no server is still starting.

Any failure on the way (an error reply, the process exiting) is the single event
`SessionEnded("failed_to_start")`, and no process is left.

Modes (`MODES`), chosen at start on `thread/start` and switched later with `set_mode` (see Switching); no
mode is repeated on `turn/start`:

- `workspace`, the default (`DEFAULT_MODE`): approval policy `never`, sandbox `workspace-write`. Codex
  never asks: what its sandbox blocks just fails.
- `ask` (`--mode ask`): `on-request` with `workspace-write`. Codex asks when it wants to do something the
  sandbox blocked, and says why.
- `full-access`: `never` with `danger-full-access`, no sandbox. Only with `--dangerously-skip-permissions`,
  which picks it whatever `--mode` says; only then is it listed.

Approvals. Three server requests become an `ApprovalRequested` inside the open turn:
`item/commandExecution/requestApproval`, `item/fileChange/requestApproval` (its diff comes from the
`fileChange` item's `item/started`, cached by item id until the item completes) and an
`mcpServer/elicitation/request` whose `_meta.codex_approval_kind` is `mcp_tool_call`. The answers are
"Yes", "Yes, for this session", "No" and "No, and stop the turn": `accept`, `acceptForSession`, `decline`
and `cancel` for a command or a file change; for an MCP tool `accept`, `accept` with `_meta.persist =
"session"` and `decline`, and the last one is `decline` followed by `turn/interrupt`, since a cancelled
tool call does not stop the turn. Nothing ever asks Codex to save a rule for good. Codex's own id goes
back as it came; the contract's `request_id` is that id as JSON text.

A request stays open until it is answered or Codex resolves it itself (`serverRequest/resolved`). When
the turn ends for any reason, what is still open is closed as `cancelled` before `TurnEnded`.
`interrupt()` closes open requests at once and sends only `turn/interrupt`: Codex resolves the request
itself after its `turn/completed`. A request of one of Codex's own sub-agents (a child thread) is shown
the same way with its title marked; one still unanswered when the turn ends is refused on the wire, and
one that comes with no turn open is refused at once and not shown. Any other server request is answered
at once as before, and a notice in the turn names it.

A turn is `turn/start` with the thread id, the input (images as `localImage` items, then the text) and,
in a session started with an effort, the effort last asked for (see Switching). Codex's own turn id comes in the reply and in `turn/started`, and
`turn/interrupt` uses it. Only lines whose `threadId` is the session's thread count: Codex runs its own
sub-agents as child threads on the same connection, and their lines are ignored here. Items become the
same `StreamEvent` shapes `stream_events` gives `codex exec --json`: agent messages (streamed as
`message_delta`), reasoning (`thinking_delta`, then the whole `thinking`), commands, MCP tool calls, file
changes and web searches. `thread/tokenUsage/updated` and `account/rateLimits/updated` become
`UsageUpdated`; `turn/completed` ends the turn with its status, error, the last token counts and its
duration. An `error` that Codex will retry is a notice; a final one is left to `TurnEnded.error`.

Stop. A turn that `turn/completed` ends as `interrupted` gets no `item/completed` for a command that was
still open. One that was running goes on as a background terminal of the thread (one was seen alive a whole
turn later); one whose approval was still unanswered never ran and has no terminal. No result is made up
for such a command: the screen closes the rows a turn leaves open itself, as interrupted. After `TurnEnded`,
while `STOP_ENDS_COMMANDS` is on (the default), `thread/backgroundTerminals/list` is sent, and on its
reply `thread/backgroundTerminals/terminate` with the `processId` of each listed terminal whose `itemId` is
one of the stopped turn's commands that may have run, that is, whose approval was not left unanswered.
Nothing else the list names is touched, and when no open command may have run nothing is listed. Neither
call is awaited, so the next turn can start while they are in flight. An error reply, a listed command with
no process, or a `terminated` that is not true is one `CallFailed("interrupt")`, unless the command has
ended by itself meanwhile. `nextCursor` is not followed; no capture had a second page.
A terminated command's `item/completed` (failed, exit code -1) comes right after the `terminate` reply, and
a command left alone ends with its own; either carries the old turn's id and arrives between turns or in the
middle of a later turn. Every `item/*` line of a command that outlived its turn, stopped or not, is dropped
by its item id, whichever turn is open, and the id is forgotten at its `item/completed`.

Switching. `set_model`, `set_effort` and `set_mode` each write one `thread/settings/update` with the thread id
and what changes: `model`, `effort`, or `approvalPolicy` with `sandboxPolicy` (`{"type": "workspaceWrite"}` or
`{"type": "dangerFullAccess"}`, not the `thread/start` spelling). Codex 0.172.0 replies `{}` and then sends
`thread/settings/updated` with the whole settings; it takes the call between turns and in the middle of one,
and its schema says each field applies to the turns that follow. Whether a running turn picks it up was not
captured. No call waits for its reply. A reply without an error changes the adapter's model, effort and mode
and sends one `StateChanged` with only what changed, or nothing when nothing did; an error reply is one
`CallFailed` and changes nothing. No error reply was ever captured. `thread/settings/updated` is not read:
Codex sends it for a `turn/start` with an effort too, and older captures hold such lines with settings their
thread never had. `SessionReady`, when sent again, carries the state after the switches.

Codex checks nothing: it accepted an effort no model has and a model that does not exist, and only the next
turn failed. So an effort is checked here, against the efforts the model list gives the model in force (or the
one a switch still unanswered asked for); a model the list does not have takes any effort. The model is not
checked, since a provider with an API key may serve models the list does not name. A model switch with no
effort brings the new model's default effort when the effort in force is not one it offers. `full-access`
can be switched to only in a session started with `skip_permissions`. The bridge's tools are approved in
every mode, so a switch changes nothing about them.

A `turn/start` with an effort sets the thread's effort, so one carrying the start-up effort after a switch
would undo it. In a session started with an effort, `turn/start` carries the effort last asked for: the
start-up effort until a switch carries another, then that switch's effort from the moment it is written
(a `send()` straight after a switch comes after it on the wire), and the effort in force again when Codex
refuses the switch. A session started with no effort sends none on `turn/start`, switched or not.

Not built yet: resuming a session, slash commands, background tasks, and showing the work of Codex's own
sub-agents.
"""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agent_bridge.chat.contract import (
    Activity,
    ApprovalClosed,
    ApprovalOption,
    ApprovalRequested,
    Busy,
    CallFailed,
    Capabilities,
    ChatEvent,
    Choice,
    ImageAttachment,
    McpServer,
    ModelChoice,
    OrchestratorError,
    RateLimit,
    SessionEnded,
    SessionOptions,
    SessionReady,
    StateChanged,
    TurnEnded,
    TurnStarted,
    Unsupported,
    UsageUpdated,
)
from agent_bridge.chat.rpc import METHOD_NOT_FOUND, Reply, RequestId, RpcClosed, RpcPeer, RpcStartError
from agent_bridge.nesting import ENV_PARENT_JOB, ENV_PARENT_OWNER
from agent_bridge.stream_events import StreamEvent, unwrap_shell_command

ROUTE_ARGS: tuple[str, ...] = ("app-server", "--stdio")
CLIENT_NAME = "abc"
NOT_LOGGED_IN = "Codex is not logged in. Run `codex login` in a terminal, then start abc again."
DECLINED_NOTICE = "Codex asked for approval ({what}); it was declined, because abc does not handle {method} yet."
UNHANDLED_NOTICE = "Codex sent {method}; abc does not handle it yet, so it was refused."

# The bridge's MCP server as Codex names it, and the tools it registers (`agent_bridge.server`).
BRIDGE_SERVER = "agent-bridge"
BRIDGE_TOOLS: tuple[str, ...] = ("run", "jobs", "cancel", "usage", "backends")
BRIDGE_CONFIG_KEY = f"mcp_servers.{BRIDGE_SERVER}"  # how a Codex config error names the bridge's settings

DEFAULT_MODE = "workspace"
FULL_ACCESS = "full-access"
SUB_AGENT = "Sub-agent: "

# Stop also ends the commands the stopped turn left running. Codex keeps such a command alive as a background
# terminal of the thread after `turn/interrupt`; with this off it is left to end by itself.
STOP_ENDS_COMMANDS = True


@dataclass(frozen=True)
class Mode:
    choice: Choice
    approval_policy: str
    sandbox: str


MODES: dict[str, Mode] = {
    "workspace": Mode(Choice("workspace", "Never ask, stay in the project",
                             "Codex asks nothing; its commands and edits are held to the project folder"),
                      "never", "workspace-write"),
    "ask": Mode(Choice("ask", "Ask before leaving the project",
                       "Codex asks before it does what its sandbox would block"),
                "on-request", "workspace-write"),
    FULL_ACCESS: Mode(Choice(FULL_ACCESS, "Never ask, no sandbox", "Codex asks nothing and runs with no sandbox"),
                      "never", "danger-full-access"),
}

# How `thread/settings/update` spells each mode's sandbox; `thread/start` takes the names in `Mode.sandbox`.
SANDBOX_POLICY = {"workspace-write": "workspaceWrite", "danger-full-access": "dangerFullAccess"}
SETTINGS_UPDATE = "thread/settings/update"

_COMMAND_APPROVAL = "item/commandExecution/requestApproval"
_FILE_APPROVAL = "item/fileChange/requestApproval"
_ELICITATION = "mcpServer/elicitation/request"
_DECISION = {"allow": "accept", "allow_session": "acceptForSession", "deny": "decline", "stop": "cancel"}
_SESSION_ONLY = "Lasts until this session ends; nothing is saved."

_IMAGE_SUFFIX = {"image/png": ".png", "image/jpeg": ".jpg", "image/jpg": ".jpg", "image/gif": ".gif",
                 "image/webp": ".webp"}
_TURN_STATUS = {"completed": "completed", "interrupted": "interrupted", "failed": "failed"}


def mode_problem(mode: str) -> str:
    """The line a start with an unknown mode, or with `full-access` but no flag, ends with."""
    others = ", ".join(m for m in MODES if m != FULL_ACCESS)
    if mode == FULL_ACCESS:
        return (f"The {FULL_ACCESS} mode needs --dangerously-skip-permissions. "
                f"Codex's other modes are {others} (the default is {DEFAULT_MODE}).")
    return (f"Codex has no mode {mode!r}. Its modes are {others} (the default is {DEFAULT_MODE}), "
            f"and {FULL_ACCESS} with --dangerously-skip-permissions.")


def bridge_config(*, env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """The `thread/start` config for the bridge's MCP server: every bridge tool approved in advance, and the
    environment the server is to get.

    The tools are approved in every mode. Codex takes this config on `thread/start` only: a mode switch
    cannot add it later (`thread/settings/update` has no such field, and resuming the thread with it changed
    nothing), so a session started in `ask` without it and switched to a mode that never asks would have the
    bridge's tools refused for good.

    The environment has to travel here. Codex drops a launch override (`-c mcp_servers.agent-bridge.env...`)
    for a server that a thread's own config also names, so one given at launch would be lost.
    """
    server: dict[str, Any] = {"tools": {name: {"approval_mode": "approve"} for name in BRIDGE_TOOLS}}
    if env:
        server["env"] = dict(env)
    return {"mcp_servers": {BRIDGE_SERVER: server}}


@dataclass
class _Request:
    """A server request this adapter answers later: an approval shown to the user."""

    request_id: str  # the contract's id: the wire id as JSON text
    wire_id: RequestId  # the id as Codex sent it, sent back unchanged
    method: str
    kind: str  # "command", "edit" or "mcp"
    child: bool  # from one of Codex's own sub-agents (another thread)
    options: tuple[ApprovalOption, ...]
    shown: bool = True  # open on the screen: no ApprovalClosed yet
    item_id: str | None = None  # the command item a command approval is about


def child_env(base: Mapping[str, str] | None = None, extra: Mapping[str, str] | None = None) -> dict[str, str]:
    """The child's environment: `base` (this process's own by default) without the two bridge-job markers,
    then `extra`. Nothing else is dropped or added."""
    env = dict(os.environ if base is None else base)
    drop = {ENV_PARENT_JOB, ENV_PARENT_OWNER}
    for key in list(env):
        if key.upper() in drop:
            env.pop(key)
    if extra:
        env.update(extra)
    return env


def item_events(method: str, item: dict[str, Any]) -> list[StreamEvent]:
    """The stream events of one `item/started` or `item/completed` line, in the shapes `stream_events` gives
    `codex exec --json` for the same things."""
    completed = method == "item/completed"
    itype = item.get("type")
    item_id = _str(item.get("id"))
    status = _str(item.get("status"))
    raw = f"{method}:{itype}"
    if itype == "userMessage":
        return []
    if itype == "agentMessage":
        if not completed:
            return []
        return [StreamEvent("message", text=_str(item.get("text")) or "", item_id=item_id, raw_type=raw)]
    if itype == "reasoning":
        if not completed:
            return []
        text = _joined(item.get("summary")) or _joined(item.get("content"))
        return [StreamEvent("thinking", text=text, item_id=item_id, raw_type=raw)] if text else []
    if itype == "commandExecution":
        full = _str(item.get("command")) or ""
        common: dict[str, Any] = dict(text=unwrap_shell_command(full), input=full, item_id=item_id, status=status,
                                      raw_type=raw)
        if not completed:
            return [StreamEvent("command", **common)]
        return [StreamEvent("command_result", output=_str(item.get("aggregatedOutput")),
                            exit_code=_int(item.get("exitCode")), **common)]
    if itype == "mcpToolCall":
        server, tool = item.get("server"), item.get("tool")
        name = f"{server}.{tool}" if server else _str(tool)
        args = item.get("arguments")
        args = args if isinstance(args, (dict, str)) else None
        if not completed:
            return [StreamEvent("tool_call", tool=name, input=args, item_id=item_id, status=status, raw_type=raw)]
        return [StreamEvent("tool_result", tool=name, input=args, output=_mcp_output(item), item_id=item_id,
                            status=status, raw_type=raw)]
    if itype == "fileChange":
        if not completed:
            return []
        changes = [c for c in item.get("changes") or () if isinstance(c, dict) and c.get("path")]
        # One row per file: two edits with one item id would draw into the same row, the second over the first.
        return [
            StreamEvent("file_edit", path=str(change["path"]), text=_str(change.get("diff")),
                        item_id=item_id if len(changes) == 1 or item_id is None else f"{item_id}:{n}",
                        status=status, raw_type=raw)
            for n, change in enumerate(changes, start=1)
        ]
    if itype == "webSearch":
        query = _str(item.get("query")) or ""
        kind = "tool_result" if completed else "tool_call"
        return [StreamEvent(kind, tool="web_search", input=query, item_id=item_id, status=status, raw_type=raw)]
    if not completed:
        return []
    if itype == "contextCompaction":
        return [StreamEvent("notice", text="Codex compacted the conversation.", item_id=item_id, raw_type=raw)]
    return [StreamEvent("notice", text=f"codex item {itype}", item_id=item_id, raw_type=raw)]


class CodexOrchestrator:
    """`Orchestrator` for Codex over `codex app-server --stdio`. See the module docstring.

    `command` is the argv that starts Codex (a test passes a stand-in script); the route's arguments are
    added after it. By default Codex is found the way the bridge finds it, or from `codex_bin`. `base_env`
    replaces this process's environment as the base of the child's. Each of `config_overrides` is passed
    as `-c <value>`. `bridge_env` is added to the environment of the bridge's MCP server as Codex starts it
    (a live check points `AGENT_BRIDGE_STATE_DIR` at a temp folder with it); it goes in `thread/start`'s
    config, in every mode. `wire_log` is called with `("in"|"out", object)` for every JSON line read or written.
    """

    name = "codex"

    def __init__(
        self,
        *,
        command: Sequence[str] | None = None,
        codex_bin: str | None = None,
        base_env: Mapping[str, str] | None = None,
        config_overrides: Sequence[str] = (),
        bridge_env: Mapping[str, str] | None = None,
        wire_log: Callable[[str, Any], None] | None = None,
        close_grace_seconds: float = 3.0,
    ) -> None:
        self._command = list(command) if command else None
        self._codex_bin = codex_bin
        self._base_env = base_env
        self._config_overrides = tuple(config_overrides)
        self._bridge_env = dict(bridge_env) if bridge_env else None
        self._wire_log = wire_log
        self._close_grace = close_grace_seconds

        self._queue: asyncio.Queue[ChatEvent] = asyncio.Queue()
        self._peer: RpcPeer | None = None
        self._options: SessionOptions | None = None
        self._started = False
        self._closing = False
        self._ended = False
        self._shutdown_task: asyncio.Task[None] | None = None

        # start-up
        self._account: dict[str, Any] | None = None
        self._model_list: dict[str, Any] | None = None
        self._ready = False
        self._held: list[ChatEvent] = []
        self._thread_id: str | None = None
        self._model: str | None = None
        self._effort: str | None = None
        self._effort_asked: str | None = None
        self._version: str | None = None
        self._models: tuple[ModelChoice, ...] = ()
        self._mcp: dict[str, str] = {}
        self._mcp_sent: tuple[McpServer, ...] = ()

        # the turn
        self._turn_id: str | None = None
        self._turn_count = 0
        self._codex_turn: str | None = None
        self._interrupt_wanted = False
        self._interrupt_sent = False
        self._turn_tokens: dict[str, int] | None = None
        self._context_used: int | None = None
        self._context_size: int | None = None
        self._temp_files: list[Path] = []

        # modes and approvals
        self._mode = DEFAULT_MODE
        self._requests: dict[str, _Request] = {}  # answered later: open on the screen, or owed on the wire
        self._file_changes: dict[str, list[dict[str, Any]]] = {}  # `fileChange` items by id, for their diffs
        self._owed: list[tuple[RequestId, Any]] = []  # refusals to write once the handler can await

        # commands, for Stop
        self._commands: dict[str, dict[str, Any]] = {}  # the turn's started, not completed command items, in order
        self._unanswered: set[str] = set()  # the turn's command items whose approval the user has not answered
        self._outlived: set[str] = set()  # command items that outlived their turn: their late lines are dropped

        # switching: `_model`, `_effort` and `_mode` change only on a switch's reply; `_wanted` already holds what
        # the latest switch written asked for, so a `turn/start` or a check made before that reply follows it
        self._wanted: dict[str, str | None] = {}
        self._switches = 0
        self._last_switch: dict[str, int] = {}  # per field, the number of the latest switch that carried it

    # --- the Orchestrator methods -------------------------------------------------------------

    async def start(self, options: SessionOptions) -> None:
        if self._started:
            raise OrchestratorError("This session was already started.")
        self._started = True
        self._options = options
        self._effort_asked = options.effort
        unsupported = [flag for flag, on in (("--resume", bool(options.resume)), ("--continue", options.continue_last))
                       if on]
        if unsupported:
            self._end("failed_to_start", None, f"{unsupported[0]} is not supported on Codex yet.")
            return
        mode = FULL_ACCESS if options.skip_permissions else (options.mode or DEFAULT_MODE)
        if mode not in MODES or (mode == FULL_ACCESS and not options.skip_permissions):
            self._end("failed_to_start", None, mode_problem(mode))
            return
        self._mode = mode
        argv: list[str] = list(self._command or [self._codex_bin or "codex"])
        try:
            if self._command:
                base = list(self._command)
            else:
                from agent_bridge.backends.codex import resolve_codex_command

                base = resolve_codex_command(self._codex_bin)
            overrides = [part for value in self._config_overrides for part in ("-c", value)]
            argv = [*base, *ROUTE_ARGS, *overrides, *options.extra_args]
            env = child_env(self._base_env, options.env)
        except Exception as exc:  # no codex on PATH, a configured binary that does not exist
            self._end("failed_to_start", None, f"could not start {argv[0]}: {type(exc).__name__}: {exc}")
            return
        self._peer = RpcPeer(
            name="Codex",
            on_notification=self._on_notification,
            on_request=self._on_request,
            on_unreadable=self._on_unreadable,
            on_exit=self._on_exit,
            wire_log=self._wire_log,
            close_grace_seconds=self._close_grace,
        )
        try:
            await self._peer.start(argv, cwd=options.cwd, env=env)
        except RpcStartError as exc:
            self._end("failed_to_start", None, str(exc))
            return
        from agent_bridge import __version__

        self._call("initialize", {
            "clientInfo": {"name": CLIENT_NAME, "title": CLIENT_NAME, "version": __version__},
            "capabilities": {"experimentalApi": True},
        }, self._on_initialized)

    async def events(self) -> AsyncIterator[ChatEvent]:
        while True:
            event = await self._queue.get()
            yield event
            if isinstance(event, SessionEnded):
                return

    async def send(self, text: str, attachments: Sequence[ImageAttachment] = ()) -> None:
        peer = self._require_running()
        if not self._ready or self._thread_id is None:
            raise OrchestratorError("The Codex session is still starting.")
        if self._turn_id is not None:
            raise Busy("A turn is still running.")
        items = [{"type": "localImage", "path": self._image_path(a)} for a in attachments]
        items.append({"type": "text", "text": text})
        params: dict[str, Any] = {"threadId": self._thread_id, "input": items}
        if self._effort_asked and self._wanted.get("effort"):
            params["effort"] = self._wanted["effort"]  # never the start-up effort over a switch: it would undo it
        self._turn_count += 1
        turn = f"t{self._turn_count}"
        self._turn_id = turn
        self._codex_turn = None
        self._interrupt_wanted = self._interrupt_sent = False
        self._turn_tokens = None
        self._emit(TurnStarted(turn, "user"))
        try:
            peer.request("turn/start", params, on_reply=lambda reply: self._on_turn_started(turn, reply))
        except RpcClosed as exc:
            raise OrchestratorError(f"Codex is not running: {exc}") from exc  # on_exit ends the turn

    async def interrupt(self) -> None:
        if self._turn_id is None or self._ended or self._closing:
            return
        self._interrupt()

    def _interrupt(self) -> None:
        """Closes what is open on the screen, then asks Codex to stop the turn. Codex resolves an open request
        itself after its `turn/completed`, so none is answered here; a sub-agent's is refused at the turn's end."""
        self._interrupt_wanted = True
        self._close_requests()
        self._send_interrupt()

    async def answer(
        self,
        request_id: str,
        option_id: str,
        *,
        edited_input: dict[str, Any] | str | None = None,
        message: str | None = None,
        answers: Mapping[str, Sequence[str]] | None = None,
    ) -> None:
        """Answers an open approval. Codex takes no edited input and no message (the request says so with
        `can_edit_input` and `can_add_message` False); like the other routes, any given are not sent."""
        request = self._requests.get(request_id)
        if request is None or not request.shown:
            raise OrchestratorError(f"No open approval {request_id}.")
        if not any(option.id == option_id for option in request.options):
            raise OrchestratorError(f"Approval {request_id} has no option {option_id!r}.")
        peer = self._peer
        self._requests.pop(request_id, None)
        request.shown = False
        if request.item_id is not None:
            self._unanswered.discard(request.item_id)  # answered: the command may run, so Stop may have to end it
        try:
            if peer is None:
                raise RpcClosed("Codex is not running.")
            await peer.respond(request.wire_id, _answer(request.kind, option_id))
        except RpcClosed as exc:
            self._emit(ApprovalClosed(request_id, "cancelled"))
            raise OrchestratorError(f"Codex is not running: {exc}") from exc
        self._emit(ApprovalClosed(request_id, "answered"))
        if option_id == "stop" and request.kind == "mcp" and self._turn_id is not None:
            self._interrupt()  # a refused MCP tool call does not stop the turn by itself

    async def set_model(self, model: str, effort: str | None = None) -> None:
        """Switches the model for the turns that follow. The model itself is not checked: Codex accepts any, a
        turn on one that does not exist fails with a clear message, and a provider with an API key may serve
        models the list does not have. An `effort` given is checked against the new model's efforts. With none
        given, when the effort in force is one the new model does not offer, its default effort goes along.
        The effort is sent only when it changes."""
        self._require_switchable()
        if effort is not None:
            self._check_effort(effort, model)
        else:
            offered, current = self._efforts_of(model), self._wanted.get("effort")
            if offered and current is not None and current not in offered:
                effort = self._default_effort(model)
        changes: dict[str, str] = {"model": model}
        if effort is not None and effort != self._wanted.get("effort"):
            changes["effort"] = effort
        self._switch("set_model", changes)

    async def set_effort(self, effort: str) -> None:
        """Switches the effort for the turns that follow, checked against the efforts of the model in force
        (or the one a switch still unanswered asked for).

        `turn/start` carries an effort only in a session started with one, and then it is the effort last asked
        for: the start-up effort until a switch carries another, that switch's effort from the moment it is
        written, and the effort in force again when Codex refuses it. A `turn/start` with an effort sets the
        thread's own, so sending the start-up effort after a switch would undo it."""
        self._require_switchable()
        self._check_effort(effort, self._wanted.get("model"))
        self._switch("set_effort", {"effort": effort})

    async def set_mode(self, mode: str) -> None:
        """Switches the approval policy and the sandbox together, for the turns that follow. `full-access` only
        in a session started with `skip_permissions`; such a session may switch among all three. The bridge's
        tools are approved in every mode, so a switch changes nothing about them."""
        self._require_switchable()
        if mode not in MODES or (mode == FULL_ACCESS and not (self._options and self._options.skip_permissions)):
            raise Unsupported(mode_problem(mode))
        self._switch("set_mode", {"mode": mode})

    async def refresh_usage(self) -> None:
        peer = self._require_running()
        try:
            peer.request("account/rateLimits/read", {}, on_reply=self._on_rate_limits_read)
        except RpcClosed as exc:
            raise OrchestratorError(f"Codex is not running: {exc}") from exc

    async def stop_task(self, task_id: str) -> None:
        raise Unsupported("Codex background tasks are not built yet.")

    async def close(self) -> None:
        if self._shutdown_task is None:
            self._shutdown_task = asyncio.ensure_future(self._shutdown("closed", None))
        await asyncio.shield(self._shutdown_task)

    # --- start-up -----------------------------------------------------------------------------

    def _call(self, method: str, params: Any, on_reply: Callable[[Reply], Any],
              on_error: Callable[[Reply], Any] | None = None) -> None:
        """A start-up request. A failure of any kind (an error reply, a dead process) ends the start, unless
        `on_error` is given: an error reply then goes to it instead."""
        assert self._peer is not None

        async def handle(reply: Reply) -> None:
            if self._ended or self._closing:
                return
            if reply.error is not None and on_error is not None:
                on_error(reply)
                return
            if reply.error is not None:
                self._fail_start(f"Codex refused {method}: {reply.error.message}")
                return
            try:
                await _maybe(on_reply(reply))
            except Exception as exc:  # the peer would swallow it and leave the start hanging
                self._fail_start(f"Codex start-up failed at {method}: {type(exc).__name__}: {exc}")

        try:
            self._peer.request(method, params, on_reply=handle)
        except RpcClosed:
            pass  # the process is gone; `on_exit` reports it as a failed start

    async def _on_initialized(self, reply: Reply) -> None:
        assert self._peer is not None
        try:
            await self._peer.notify("initialized")
        except RpcClosed:
            return  # `on_exit` reports it
        self._call("account/read", {}, self._on_account)
        self._call("model/list", {}, self._on_model_list)

    def _on_account(self, reply: Reply) -> None:
        self._account = reply.result if isinstance(reply.result, dict) else {}
        self._after_account_and_models()

    def _on_model_list(self, reply: Reply) -> None:
        self._model_list = reply.result if isinstance(reply.result, dict) else {}
        self._after_account_and_models()

    def _after_account_and_models(self) -> None:
        if self._account is None or self._model_list is None:
            return
        if self._account.get("account") is None and self._account.get("requiresOpenaiAuth") is True:
            self._fail_start(NOT_LOGGED_IN)
            return
        data = self._model_list.get("data")
        self._models = tuple(_model_choice(m) for m in data if isinstance(m, dict) and m.get("id") and not m.get(
            "hidden")) if isinstance(data, list) else ()
        assert self._options is not None
        mode = MODES[self._mode]
        params: dict[str, Any] = {"cwd": self._options.cwd, "approvalPolicy": mode.approval_policy,
                                  "sandbox": mode.sandbox}
        if self._options.model:
            params["model"] = self._options.model
        # A Codex with no `agent-bridge` server refuses this config, and its error names the setting
        # ("failed to load configuration: invalid transport in `mcp_servers.agent-bridge`"). Only that
        # error is answered by starting again without the config: the bridge's tools are then treated
        # like any other MCP tool (asked about in `ask`, refused where Codex may not ask). Any other error
        # ends the start and is shown.
        without = dict(params)
        params["config"] = bridge_config(env=self._bridge_env)

        def refused(reply: Reply) -> None:
            message = reply.error.message if reply.error is not None else ""
            if BRIDGE_CONFIG_KEY in message:
                self._call("thread/start", without, self._on_thread_started)
            else:
                self._fail_start(f"Codex refused thread/start: {message}")

        self._call("thread/start", params, self._on_thread_started, on_error=refused)

    def _on_thread_started(self, reply: Reply) -> None:
        result = reply.result if isinstance(reply.result, dict) else {}
        thread = result.get("thread") if isinstance(result.get("thread"), dict) else {}
        thread_id = _str(thread.get("id"))
        if not thread_id:
            self._fail_start("Codex started no thread: its thread/start reply has no thread id.")
            return
        self._thread_id = thread_id
        self._model = _str(result.get("model")) or _str(thread.get("model")) or (self._options and self._options.model)
        self._effort = self._effort_asked or _str(result.get("reasoningEffort")) or _str(thread.get("reasoningEffort"))
        self._version = _str(thread.get("cliVersion"))
        self._wanted = {"model": self._model, "effort": self._effort, "mode": self._mode}
        self._ready = True
        self._send_ready()
        held, self._held = self._held, []
        for event in held:
            self._emit(event)

    def _fail_start(self, message: str) -> None:
        if self._shutdown_task is None and not self._ended:
            self._closing = True  # nothing more is handled; the task closes the process, then ends the session
            self._shutdown_task = asyncio.ensure_future(self._shutdown("failed_to_start", message))

    def _send_ready(self) -> None:
        assert self._options is not None
        self._mcp_sent = self._mcp_servers()
        self._emit(SessionReady(
            session_id=self._thread_id,
            model=self._model,
            effort=self._effort,
            mode=self._mode,
            cwd=self._options.cwd,
            capabilities=Capabilities(models=self._models, modes=self._modes(), switch_model=True, switch_effort=True,
                                      switch_mode=True, images=True, interrupt=True, context_meter=True),
            mcp_servers=self._mcp_sent,
            orchestrator=self.name,
            version=self._version,
        ))

    def _mcp_servers(self) -> tuple[McpServer, ...]:
        return tuple(McpServer(name, status) for name, status in self._mcp.items())

    def _modes(self) -> tuple[Choice, ...]:
        """The modes, `full-access` only when the session was started with the flag that allows it."""
        allowed = self._options is not None and self._options.skip_permissions
        return tuple(m.choice for name, m in MODES.items() if name != FULL_ACCESS or allowed)

    # --- switching ----------------------------------------------------------------------------

    def _require_switchable(self) -> RpcPeer:
        peer = self._require_running()
        if not self._ready or self._thread_id is None:
            raise OrchestratorError("The Codex session is still starting.")
        return peer

    def _efforts_of(self, model: str | None) -> tuple[str, ...]:
        """The efforts `model` offers by the model list. Empty when the list does not have it or names none:
        Codex gives no effort list for the session as a whole, so any effort is then sent as asked."""
        choice = next((m for m in self._models if m.id == model), None)
        return choice.efforts if choice is not None else ()

    def _default_effort(self, model: str) -> str | None:
        choice = next((m for m in self._models if m.id == model), None)
        return choice.default_effort if choice is not None else None

    def _check_effort(self, effort: str, model: str | None) -> None:
        # Codex itself takes any effort, even one no model has, so a wrong one is caught here or not at all.
        offered = self._efforts_of(model)
        if offered and effort not in offered:
            raise Unsupported(f"Effort {effort!r} is not offered by {model}; choose one of {', '.join(offered)}.")

    def _switch(self, call: str, changes: dict[str, str]) -> None:
        """Writes one `thread/settings/update` for `changes` (`model`, `effort`, `mode`) and returns at once
        (contract rule 8). Its own reply decides: `{}` changes the state and sends one `StateChanged` with what
        actually changed, an error is one `CallFailed` and changes nothing. Codex accepts it in the middle of a
        turn too; its `thread/settings/updated` notification is not read."""
        params: dict[str, Any] = {"threadId": self._thread_id}
        if "model" in changes:
            params["model"] = changes["model"]
        if "effort" in changes:
            params["effort"] = changes["effort"]
        if "mode" in changes:
            mode = MODES[changes["mode"]]
            params["approvalPolicy"] = mode.approval_policy
            params["sandboxPolicy"] = {"type": SANDBOX_POLICY[mode.sandbox]}
        self._switches += 1
        number = self._switches
        assert self._peer is not None
        try:
            self._peer.request(SETTINGS_UPDATE, params,
                               on_reply=lambda reply: self._on_switched(call, number, changes, reply))
        except RpcClosed as exc:
            raise OrchestratorError(f"Codex is not running: {exc}") from exc
        for name, value in changes.items():
            self._wanted[name] = value
            self._last_switch[name] = number

    def _on_switched(self, call: str, number: int, changes: dict[str, str], reply: Reply) -> None:
        if self._ended or self._closing:
            return
        held = {"model": self._model, "effort": self._effort, "mode": self._mode}
        if reply.error is not None:
            for name in changes:
                if self._last_switch.get(name) == number:  # no later switch of this field is waiting for its reply
                    self._wanted[name] = held[name]
            asked = " and ".join(f"the {name} to {value}" for name, value in changes.items())
            self._emit(CallFailed(call, f"Codex did not switch {asked}: {reply.error.message or 'no reason given'}"))
            return
        changed = {name: value for name, value in changes.items() if value != held[name]}
        self._model = changes.get("model", self._model)
        self._effort = changes.get("effort", self._effort)
        self._mode = changes.get("mode", self._mode)
        if changed:
            self._emit(StateChanged(**changed))

    # --- what Codex sends ---------------------------------------------------------------------

    async def _on_notification(self, method: str, params: Any) -> None:
        if self._ended or self._closing:
            return
        params = params if isinstance(params, dict) else {}
        try:
            # These two count from any thread: a sub-agent's request is shown, and so is its diff.
            if method == "serverRequest/resolved":
                self._on_resolved(params)
            elif method in {"item/started", "item/completed"}:
                self._track_file_change(method, params.get("item"))
            thread = params.get("threadId")
            if thread is None or self._thread_id is None or thread == self._thread_id:
                self._dispatch(method, params)
            # else a child thread: one of Codex's own sub-agents, whose work is not shown
        except Exception as exc:  # one line this adapter cannot handle never stops the session
            self._notice(f"could not read a Codex {method} line: {type(exc).__name__}: {exc}", "adapter")
        await self._settle()

    def _dispatch(self, method: str, params: dict[str, Any]) -> None:
        if method.startswith("item/") and self._outlived_line(method, params):
            return
        if method == "item/agentMessage/delta":
            self._activity(StreamEvent("message_delta", text=_str(params.get("delta")) or "",
                                       item_id=_str(params.get("itemId")), raw_type=method))
        elif method in {"item/reasoning/textDelta", "item/reasoning/summaryTextDelta"}:
            self._activity(StreamEvent("thinking_delta", text=_str(params.get("delta")) or "",
                                       item_id=_str(params.get("itemId")), raw_type=method))
        elif method in {"item/started", "item/completed"}:
            item = params.get("item")
            if isinstance(item, dict):
                self._track_command(method, item)
                for event in item_events(method, item):
                    self._activity(event)
        elif method == "turn/started":
            turn = params.get("turn") if isinstance(params.get("turn"), dict) else {}
            self._learn_codex_turn(_str(turn.get("id")))
        elif method == "turn/completed":
            self._on_turn_completed(params)
        elif method == "error":
            error = params.get("error") if isinstance(params.get("error"), dict) else {}
            if params.get("willRetry") is True:
                self._notice(_str(error.get("message")) or "Codex hit an error and is retrying.", method)
            # A final error is said again by the `turn/completed` that follows, and drawn from TurnEnded.error.
        elif method == "warning":
            message = _str(params.get("message"))
            if message:
                self._notice(message, method)
        elif method == "thread/tokenUsage/updated":
            self._on_token_usage(params)
        elif method == "account/rateLimits/updated":
            limits = _limits(params)
            if limits:
                self._emit_usage(UsageUpdated(limits=limits))
        elif method == "mcpServer/startupStatus/updated":
            self._on_mcp_status(params)

    async def _on_request(self, request_id: RequestId, method: str, params: Any) -> None:
        assert self._peer is not None
        params = params if isinstance(params, dict) else {}
        kind = _approval_kind(method, params)
        if kind is not None:
            await self._on_approval(request_id, method, kind, params)
            return
        approval = method.endswith("/requestApproval")
        try:
            if approval:
                await self._peer.respond(request_id, {"decision": "decline"})
            else:
                await self._peer.respond_error(request_id, METHOD_NOT_FOUND, f"abc does not handle {method} yet.")
        except RpcClosed:
            return
        try:
            mine = params.get("threadId") == self._thread_id and self._thread_id is not None
            if mine and not (self._ended or self._closing):
                if approval:
                    what = _str(params.get("command")) or method.removesuffix("/requestApproval").rsplit("/", 1)[-1]
                    self._notice(DECLINED_NOTICE.format(what=unwrap_shell_command(what), method=method), method)
                else:
                    self._notice(UNHANDLED_NOTICE.format(method=method), method)
        except Exception:
            pass  # answered already: raising here would make the peer answer a second time

    async def _on_approval(self, wire_id: RequestId, method: str, kind: str, params: dict[str, Any]) -> None:
        """One of the three approvals: shown inside the open turn, or refused at once when no turn is open."""
        assert self._peer is not None
        thread = params.get("threadId")
        child = thread is not None and thread != self._thread_id
        if self._turn_id is None or self._thread_id is None or self._ended or self._closing:
            try:
                await self._peer.respond(wire_id, _refusal(kind))
            except RpcClosed:
                pass
            return
        request_id = json.dumps(wire_id)
        try:
            event = self._approval_event(request_id, kind, params, child)
        except Exception as exc:  # a request this adapter cannot read is refused, never left waiting
            try:
                await self._peer.respond(wire_id, _refusal(kind))
            except RpcClosed:
                return
            self._notice(f"could not read a Codex {method} request, so it was refused: {type(exc).__name__}: {exc}",
                         "adapter")
            return
        item_id = _str(params.get("itemId")) if kind == "command" and not child else None
        self._requests[request_id] = _Request(request_id, wire_id, method, kind, child, event.options, item_id=item_id)
        if item_id is not None:
            self._unanswered.add(item_id)
        self._emit(event)

    def _approval_event(self, request_id: str, kind: str, params: dict[str, Any], child: bool) -> ApprovalRequested:
        reason = _str(params.get("reason"))
        tool: str | None = None
        session_offered = True
        if kind == "command":
            command = _str(params.get("command")) or ""
            title = reason or "Run this command?"
            detail: str | None = unwrap_shell_command(command)
            tool_input: dict[str, Any] = {"command": command, "cwd": _str(params.get("cwd"))}
            session_text = "Do not ask again about this command."
        elif kind == "edit":
            changes = self._file_changes.get(_str(params.get("itemId")) or "", [])
            paths = [str(c["path"]) for c in changes]
            grant_root = _str(params.get("grantRoot"))
            title = reason or (f"Change {paths[0]}?" if len(paths) == 1 else f"Change {len(paths)} files?" if paths
                               else f"Allow writing under {grant_root}?" if grant_root else "Change files?")
            if len(changes) == 1:
                detail = _str(changes[0].get("diff"))
            else:
                detail = "\n\n".join(f"{c['path']}\n{_str(c.get('diff')) or ''}".rstrip() for c in changes) or None
            tool_input = {"changes": changes}
            if grant_root:
                tool_input["grantRoot"] = grant_root
            session_text = "Do not ask again about changes to these files."
        else:
            meta = params.get("_meta") if isinstance(params.get("_meta"), dict) else {}
            server = _str(params.get("serverName")) or ""
            name = _str(meta.get("tool_name")) or ""
            tool = f"{server}.{name}" if server else name
            tool_params = meta.get("tool_params")
            tool_input = tool_params if isinstance(tool_params, dict) else {}
            title = reason or _str(params.get("message")) or f"Allow the {server} MCP server to run tool {name!r}?"
            detail = json.dumps(tool_input, indent=2, ensure_ascii=False)
            persist = meta.get("persist")
            session_offered = "session" in persist if isinstance(persist, (list, str)) else False
            session_text = "Do not ask again about this tool."
        options = [ApprovalOption("allow", "Yes", "allow_once")]
        if session_offered:
            options.append(ApprovalOption("allow_session", "Yes, for this session", "allow_always",
                                          f"{session_text} {_SESSION_ONLY}"))
        options.append(ApprovalOption("deny", "No", "deny"))
        options.append(ApprovalOption("stop", "No, and stop the turn", "other"))
        return ApprovalRequested(
            request_id=request_id,
            kind=kind,  # type: ignore[arg-type]
            title=(SUB_AGENT if child else "") + title,
            options=tuple(options),
            tool=tool,
            input=tool_input,
            detail=detail,
            can_edit_input=False,
            can_add_message=False,
            item_id=_str(params.get("itemId")),
        )

    def _on_resolved(self, params: dict[str, Any]) -> None:
        """Codex closed a request itself. One still open on the screen is closed as cancelled; one already
        answered, or closed when its turn ended, is no longer known and the line is ignored."""
        wire_id = params.get("requestId")
        if wire_id is None:
            return
        request = self._requests.pop(json.dumps(wire_id), None)
        if request is not None and request.shown:
            request.shown = False
            self._emit(ApprovalClosed(request.request_id, "cancelled"))

    def _track_file_change(self, method: str, item: Any) -> None:
        if not isinstance(item, dict) or item.get("type") != "fileChange" or not item.get("id"):
            return
        item_id = str(item["id"])
        if method == "item/completed":
            self._file_changes.pop(item_id, None)
            return
        changes = [c for c in item.get("changes") or () if isinstance(c, dict) and c.get("path")]
        self._file_changes[item_id] = changes

    def _track_command(self, method: str, item: dict[str, Any]) -> None:
        """Keeps the open turn's commands from their start to their completion, for Stop."""
        if item.get("type") != "commandExecution" or not item.get("id"):
            return
        item_id = str(item["id"])
        if method == "item/completed":
            self._commands.pop(item_id, None)
            self._unanswered.discard(item_id)
        elif self._turn_id is not None:
            self._commands[item_id] = item

    def _outlived_line(self, method: str, params: dict[str, Any]) -> bool:
        """Whether an `item/*` line belongs to a command that outlived its turn. Codex sends such a command's
        output and `item/completed` with the old turn's id, between turns or in the middle of a later turn; it
        is never shown, since the screen closed its row when its turn ended. The id is forgotten at `item/completed`,
        the item's last line."""
        if not self._outlived:
            return False
        item = params.get("item")
        item_id = _str(item.get("id")) if isinstance(item, dict) else _str(params.get("itemId"))
        if item_id is None or item_id not in self._outlived:
            return False
        if method == "item/completed":
            self._outlived.discard(item_id)
        return True

    def _close_requests(self, *, turn_over: bool = False) -> None:
        """Closes on the screen every request still open, as cancelled. At the turn's end the requests are also
        forgotten, and a sub-agent's that nobody answered is refused on the wire: its thread may still wait."""
        for request in list(self._requests.values()):
            if request.shown:
                request.shown = False
                self._emit(ApprovalClosed(request.request_id, "cancelled"))
        if not turn_over:
            return
        for request in self._requests.values():
            if request.child:
                self._owed.append((request.wire_id, _refusal(request.kind)))
        self._requests.clear()
        self._file_changes.clear()

    async def _settle(self) -> None:
        """Writes the refusals owed since the last line, now that a handler can await."""
        owed, self._owed = self._owed, []
        for wire_id, result in owed:
            if self._peer is None or self._ended or self._closing:
                return
            try:
                await self._peer.respond(wire_id, result)
            except RpcClosed:
                return

    def _on_unreadable(self, text: str, why: str) -> None:
        if not (self._ended or self._closing):
            self._notice(f"unreadable line from Codex ({why}): {text[:300]}", "adapter")

    async def _on_exit(self, code: int | None, stderr_tail: str) -> None:
        if self._ended or self._closing:
            return
        error = f"Codex exited with code {code}" + (f": {stderr_tail}" if stderr_tail else "")
        if not self._ready:
            self._end("failed_to_start", code, error)
        elif self._turn_id is not None or code != 0:
            self._end("crashed", code, error)
        else:
            self._end("exited", code, None)

    # --- turns --------------------------------------------------------------------------------

    async def _on_turn_started(self, turn: str, reply: Reply) -> None:
        if self._turn_id != turn:
            return
        if reply.error is not None:
            self._close_turn("failed", error=reply.error.message or "Codex refused the turn.")
            await self._settle()
            return
        result = reply.result if isinstance(reply.result, dict) else {}
        codex_turn = result.get("turn") if isinstance(result.get("turn"), dict) else {}
        self._learn_codex_turn(_str(codex_turn.get("id")))

    def _learn_codex_turn(self, codex_turn: str | None) -> None:
        if self._turn_id is None or not codex_turn or self._codex_turn is not None:
            return
        self._codex_turn = codex_turn
        self._send_interrupt()

    def _send_interrupt(self) -> None:
        """Sends `turn/interrupt` once, as soon as it is wanted and Codex's turn id is known."""
        if not self._interrupt_wanted or self._interrupt_sent or self._codex_turn is None or self._peer is None:
            return
        self._interrupt_sent = True
        try:
            self._peer.request("turn/interrupt", {"threadId": self._thread_id, "turnId": self._codex_turn},
                               on_reply=lambda reply: None)
        except RpcClosed:
            pass  # `on_exit` ends the turn

    def _on_turn_completed(self, params: dict[str, Any]) -> None:
        if self._turn_id is None:
            return
        turn = params.get("turn") if isinstance(params.get("turn"), dict) else {}
        error = turn.get("error") if isinstance(turn.get("error"), dict) else {}
        message = _str(error.get("message"))
        status = _TURN_STATUS.get(str(turn.get("status")), "failed" if message else "completed")
        duration = turn.get("durationMs")
        # A stopped turn's commands get no `item/completed` before `turn/completed`: one that ran goes on as a
        # background terminal, one still waiting for its approval never runs. No result is made up for them:
        # the screen closes the rows a turn leaves open itself, as interrupted.
        left_running: dict[str, str] = {}
        if status == "interrupted":
            left_running = {item_id: unwrap_shell_command(_str(item.get("command")) or "")
                            for item_id, item in self._commands.items() if item_id not in self._unanswered}
        self._close_turn(
            status,
            error=message if status == "failed" else None,
            usage=self._turn_tokens,
            duration_s=round(duration / 1000, 3) if isinstance(duration, (int, float)) else None,
        )
        if left_running and STOP_ENDS_COMMANDS:
            self._end_commands(left_running)

    def _end_commands(self, commands: dict[str, str]) -> None:
        """Asks Codex for the thread's background terminals and ends those of `commands` (item id: command
        line), the stopped turn's commands that may have run. Nothing else the list names is touched. Neither
        call is awaited, so a turn can start while they are in flight; a failure is one `CallFailed`."""
        thread, peer = self._thread_id, self._peer
        if thread is None or peer is None:
            return

        def listed(reply: Reply) -> None:
            if self._ended or self._closing:
                return
            data = reply.result.get("data") if isinstance(reply.result, dict) else None
            if reply.error is not None or not isinstance(data, list):
                why = reply.error.message if reply.error is not None else "its reply had no list"
                self._stop_failed(f"Codex could not list the commands the stopped turn left running, so they may "
                                  f"still be running: {why}")
                return
            for terminal in data:
                if not isinstance(terminal, dict):
                    continue
                item_id = _str(terminal.get("itemId"))
                text = commands.pop(item_id, None) if item_id is not None else None
                if text is None:
                    continue  # not one of the stopped turn's commands
                if item_id not in self._outlived:
                    continue  # it has ended by itself since the turn was stopped
                process = terminal.get("processId")
                if process is None:
                    self._stop_failed(f"Codex listed the command the stopped turn left running with no process to "
                                      f"stop, so it may still be running: {text}")
                    continue
                self._terminate(thread, item_id, process, text)

        try:
            peer.request("thread/backgroundTerminals/list", {"threadId": thread}, on_reply=listed)
        except RpcClosed:
            pass  # the process is gone, and its commands with it

    def _terminate(self, thread: str, item_id: str, process: Any, text: str) -> None:
        def done(reply: Reply) -> None:
            if self._ended or self._closing:
                return
            if reply.error is None and isinstance(reply.result, dict) and reply.result.get("terminated") is True:
                return
            if item_id not in self._outlived:
                return  # it ended by itself in the meantime, which is what Stop wanted
            why = reply.error.message if reply.error is not None else "Codex said it was not stopped"
            self._stop_failed(f"Codex could not stop a command the stopped turn left running ({text}): {why}")

        assert self._peer is not None
        try:
            self._peer.request("thread/backgroundTerminals/terminate", {"threadId": thread, "processId": process},
                               on_reply=done)
        except RpcClosed:
            pass

    def _stop_failed(self, message: str) -> None:
        self._emit(CallFailed("interrupt", message))

    def _close_turn(self, status: str, *, error: str | None = None, usage: dict[str, int] | None = None,
                    duration_s: float | None = None) -> None:
        if self._turn_id is None:
            return
        self._close_requests(turn_over=True)  # contract rule 6: ApprovalClosed before TurnEnded
        turn, self._turn_id = self._turn_id, None
        self._codex_turn = None
        self._interrupt_wanted = self._interrupt_sent = False
        self._outlived.update(self._commands)  # whatever they still send belongs to no turn
        self._commands.clear()
        self._unanswered.clear()
        self._emit(TurnEnded(turn, status, error, usage, duration_s))  # type: ignore[arg-type]

    def _image_path(self, attachment: ImageAttachment) -> str:
        if attachment.path:
            return attachment.path
        if attachment.data is None:
            raise OrchestratorError("An image attachment needs a path or data.")
        suffix = _IMAGE_SUFFIX.get(attachment.media_type.lower(), ".png")
        fd, name = tempfile.mkstemp(prefix="abc-image-", suffix=suffix)
        path = Path(name)
        self._temp_files.append(path)
        with os.fdopen(fd, "wb") as handle:
            handle.write(attachment.data)
        return str(path)

    # --- usage and servers --------------------------------------------------------------------

    def _on_token_usage(self, params: dict[str, Any]) -> None:
        usage = params.get("tokenUsage") if isinstance(params.get("tokenUsage"), dict) else {}
        last = _counts(usage.get("last"))
        if last is None:
            return
        self._context_used = last.get("totalTokens", self._context_used)
        self._context_size = _int(usage.get("modelContextWindow")) or self._context_size
        if self._turn_id is not None:
            self._turn_tokens = last
        self._emit_usage(UsageUpdated(context_used=self._context_used, context_size=self._context_size, tokens=last))

    def _on_rate_limits_read(self, reply: Reply) -> None:
        if self._ended or self._closing:
            return
        limits = _limits(reply.result) if reply.error is None else ()
        if not limits and self._context_used is None and self._context_size is None:
            return
        self._emit_usage(UsageUpdated(context_used=self._context_used, context_size=self._context_size, limits=limits))

    def _on_mcp_status(self, params: dict[str, Any]) -> None:
        name = _str(params.get("name"))
        if not name:
            return
        self._mcp[name] = _str(params.get("status")) or ""
        if not self._ready:
            return  # the first SessionReady carries what is known by then
        servers = self._mcp_servers()
        if servers != self._mcp_sent and not any(s.status == "starting" for s in servers):
            self._send_ready()

    # --- the end ------------------------------------------------------------------------------

    async def _shutdown(self, reason: str, error: str | None) -> None:
        if self._ended:
            if self._peer is not None:
                await self._peer.close()
            return
        self._closing = True
        if reason == "closed":
            self._close_turn("interrupted")
        if self._peer is not None:
            await self._peer.close()
        code = self._peer.returncode if self._peer is not None and reason == "closed" else None
        self._end(reason, code, error)

    def _end(self, reason: str, code: int | None, error: str | None) -> None:
        if self._ended:
            return
        if self._turn_id is not None:
            self._close_turn("interrupted" if reason == "closed" else "failed", error=error)
        self._close_requests(turn_over=True)
        self._owed.clear()  # the process is gone or going: nothing more is written
        self._held.clear()
        self._queue.put_nowait(SessionEnded(reason, code, error))
        self._ended = True
        for path in self._temp_files:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        self._temp_files.clear()

    # --- events -------------------------------------------------------------------------------

    def _require_running(self) -> RpcPeer:
        if self._peer is None or self._ended or self._closing or not self._peer.running:
            raise OrchestratorError("The Codex session is not running.")
        return self._peer

    def _emit(self, event: ChatEvent) -> None:
        if not self._ended:
            self._queue.put_nowait(event)

    def _emit_usage(self, event: UsageUpdated) -> None:
        """Usage may come at any time, but never before `SessionReady`: until then it is held."""
        if self._ready:
            self._emit(event)
        else:
            self._held.append(event)

    def _activity(self, event: StreamEvent) -> None:
        if self._turn_id is not None:
            self._emit(Activity(event))

    def _notice(self, text: str, raw_type: str) -> None:
        self._activity(StreamEvent("notice", text=text, raw_type=raw_type))


# --- helpers ------------------------------------------------------------------------------------


def _approval_kind(method: str, params: dict[str, Any]) -> str | None:
    """The kind of one of the three approvals that are shown (`command`, `edit`, `mcp`); None for any other."""
    if method == _COMMAND_APPROVAL:
        return "command"
    if method == _FILE_APPROVAL:
        return "edit"
    if method == _ELICITATION:
        meta = params.get("_meta")
        if isinstance(meta, dict) and meta.get("codex_approval_kind") == "mcp_tool_call":
            return "mcp"
    return None


def _answer(kind: str, option_id: str) -> dict[str, Any]:
    """What one option sends. Never a rule Codex would save for good: no exec-policy or network amendment,
    no `persist: "always"`."""
    if kind != "mcp":
        return {"decision": _DECISION[option_id]}
    if option_id == "allow":
        return {"action": "accept", "content": {}}
    if option_id == "allow_session":
        return {"action": "accept", "content": {}, "_meta": {"persist": "session"}}
    return {"action": "decline"}  # "deny", and "stop" before the turn is interrupted


def _refusal(kind: str) -> dict[str, Any]:
    return _answer(kind, "deny")


async def _maybe(value: Any) -> None:
    if asyncio.iscoroutine(value) or isinstance(value, asyncio.Future):
        await value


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


def _joined(parts: Any) -> str:
    """The text of a reasoning item's `summary` or `content`: its pieces, separated by blank lines."""
    if isinstance(parts, str):
        return parts.strip()
    texts = []
    for part in parts if isinstance(parts, list) else []:
        text = part if isinstance(part, str) else part.get("text") if isinstance(part, dict) else None
        if isinstance(text, str) and text.strip():
            texts.append(text.strip())
    return "\n\n".join(texts)


def _mcp_output(item: dict[str, Any]) -> str | None:
    error = item.get("error")
    if isinstance(error, dict) and error.get("message"):
        return str(error["message"])
    if isinstance(error, str) and error:
        return error
    result = item.get("result")
    content = result.get("content") if isinstance(result, dict) else None
    if isinstance(content, list):
        texts = [c["text"] for c in content if isinstance(c, dict) and isinstance(c.get("text"), str)]
        if texts:
            return "\n".join(texts)
    return None


def _model_choice(raw: dict[str, Any]) -> ModelChoice:
    efforts = tuple(
        str(e["reasoningEffort"]) for e in raw.get("supportedReasoningEfforts") or ()
        if isinstance(e, dict) and e.get("reasoningEffort")
    )
    return ModelChoice(
        id=str(raw["id"]),
        label=str(raw.get("displayName") or raw["id"]),
        description=str(raw.get("description") or ""),
        efforts=efforts,
        default_effort=_str(raw.get("defaultReasoningEffort")),
    )


def _limits(result: Any) -> tuple[RateLimit, ...]:
    """The rate-limit windows of an `account/rateLimits/*` payload; none for a provider with an API key."""
    if not isinstance(result, dict):
        return ()
    from agent_bridge.backends.codex import parse_codex_rate_limits

    reading = parse_codex_rate_limits(result)
    windows = reading.get("windows") if reading.get("status") == "ok" else None
    return tuple(
        RateLimit(name=str(w.get("window")), used_percent=w.get("used_percent"), resets_at=_str(w.get("reset_time")))
        for w in windows or () if isinstance(w, dict)
    )

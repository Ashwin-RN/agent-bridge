"""An orchestrator that plays a script: the stand-in every screen test and demo runs against.

It starts no process. `script` maps what the user does to the events that follow:

    ScriptedOrchestrator(
        ready=SessionReady(...),
        turns=[[TurnStarted("t1"), Activity(...), TurnEnded("t1")], ...],
    )

Each `send()` plays the next list in `turns`, waiting `delay` seconds between events. An
`ApprovalRequested` in a turn pauses that turn until `answer()` is called for it. `interrupt()`
drops the rest of the running turn, closes open approvals and ends the turn as interrupted. `push()`
delivers events outside any script (a background task update, a turn the user did not start).
Every call is recorded in `calls`.

Steering is off unless `ready.capabilities.steer` is set, so the screen queues as it does on a route
that cannot steer; `steer()` then raises `Unsupported`. With it on, `steer()` keeps the message as
waiting in the running turn; a test settles it with `push(SteerDelivered(...))` or
`push(SteerReturned(...))`. The stand-in keeps contract rule 10 itself: a message still waiting is
returned `stopped` when the turn is interrupted or the session closed, and `no_turn` just before a
scripted `TurnEnded`; with no turn running, or in a turn a command started (which takes no messages), it is
returned `no_turn` at once.

A reopened session: `history` (a `SessionHistory`) is queued by `start()` right after `ready`, so it comes
after the first `SessionReady` and before any turn, once, and that `SessionReady` says `history_follows`
(contract rule 11); `notices` (lines, as `Notice` events) follow it.

The route's own commands (contract rule 12) are off unless `ready.capabilities.run_command` is set;
`run_command()` then raises `Unsupported`, as it does for a name `ready.slash_commands` does not list.
`commands` maps a listed name to the events it gives. A list that starts with `TurnStarted` is played as
a turn, exactly as `send()` plays one (Busy while a turn runs, the `TurnStarted` queued before the call
returns); any other list is queued at once. A listed command with no script gives one `Notice` naming it,
so every call that did not raise has its outcome.

Sessions in one window (contract rule 13) are off unless `ready.capabilities.sessions` is set; the three calls
then raise `Unsupported`. `sessions` holds the saved sessions as pages: `list_sessions(cursor)` queues one
`SessionList` with the page the cursor names (the first for None, then "1", "2", ...), each entry marked
`current` when its id is the session's now. `switches` maps `NEW` (for `new_session()`) or a session id (for
`open_session()`) to the events of that switch, queued at once; with no script, a fresh session is a
`SessionReady` with the id `new-1`, `new-2`, ..., an id listed in `sessions` a `SessionReady` with that id and
name, and any other id one `CallFailed`. A `SessionReady` that opens a script becomes the session's facts.
The stand-in keeps the rule's refusals itself: each call raises `Busy` while a turn runs, and the two switches
also while a bridge task it has delivered (in a turn or with `push()`) has not ended.

Limits on request (contract rule 15): `limits` scripts `read_limits()`. None (the default) raises `Unsupported`, as
a route whose agent reports no limits does; an `OrchestratorError` is raised as it is; a list of events is queued
at once, an empty list queuing nothing, so a test settles the read later with `push()`. The read counts as
unanswered until a `UsageUpdated` with `answers="read_limits"` or a `CallFailed("read_limits")` is queued (scripted
or pushed): a second call meanwhile raises `Busy`, and `close()` gives it its `CallFailed` before `SessionEnded`.
The agent's own MCP servers (contract rule 16) are off unless `ready.capabilities.mcp_edit` is set; the two calls then
raise `Unsupported`. They keep the rule's checks (`mcp_edit.check`, a scope `mcp_scopes` does not list, `Busy` while a
turn runs or another of the two is unanswered). `prepare_mcp_change()` answers at once with `McpChangeReady("mcp-N",
mcp_lines, mcp_replaces)`, or `CallFailed` with `mcp_prepare_fails` when that is set; `apply_mcp_change(id)` answers
with `McpChanged(id, mcp_done)`, or `CallFailed` with `mcp_apply_fails`. With `mcp_hold` neither answers: a test then
pushes the outcome, and `mcp_settled()` lets the next call go; while a held apply waits, `new_session` and
`open_session` raise `Busy`. Nothing is written anywhere. A prepared change is dropped at the next prepare, at a switch
and at close.
The agent's faster tier (contract rule 17) is offered only where `ready.capabilities.fast` is set; `set_fast()` raises
`Unsupported` otherwise, except for off while `ready.fast` says a tier is still on. It answers at once with
`StateChanged(fast=on)`, or `CallFailed("set_fast", fast_fails)` when that is set. With `fast_hold` it answers nothing: a test pushes the outcome, and `close()` gives each call still held
its `CallFailed` before `SessionEnded`.
"""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import AsyncIterator, Mapping, Sequence
from typing import Any

from agent_bridge.chat import mcp_edit
from agent_bridge.chat.contract import (
    ApprovalClosed,
    ApprovalRequested,
    Busy,
    Call,
    CallFailed,
    ChatEvent,
    ImageAttachment,
    McpChange,
    McpChanged,
    McpChangeReady,
    Notice,
    OrchestratorError,
    SessionEnded,
    SessionHistory,
    SessionInfo,
    SessionList,
    SessionOptions,
    SessionReady,
    StateChanged,
    SteerDelivered,
    SteerReturned,
    TaskUpdated,
    TurnEnded,
    TurnStarted,
    Unsupported,
    UsageUpdated,
)

NEW = "new"  # the key of `switches` that scripts `new_session()`
SWITCH_TURN = "A turn is running."
SWITCH_TASKS = "{count} bridge task(s) of this session still running."
NO_LIMITS = "This session reports no limits."
READING_LIMITS = "The limits are being read already."
LIMITS_ENDED = "The session ended before the limits were read."
MCP_LINES = ("The agent's own command would add or remove the server.", "It loads in the next session.")
MCP_DONE = ("The agent changed its MCP servers.",)
MCP_SCOPE = "This session keeps MCP servers in: {scopes}."
MCP_ONE_PLACE = "This session keeps its MCP servers in one place: it takes no --scope."
NO_FAST = "This session has no faster tier."
FAST_ENDED = "The session ended before the faster tier was switched."


class ScriptedOrchestrator:
    name = "scripted"

    def __init__(
        self,
        ready: SessionReady,
        turns: Sequence[Sequence[ChatEvent]] = (),
        *,
        delay: float = 0.0,
        usage: UsageUpdated | None = None,
        history: SessionHistory | None = None,
        notices: Sequence[str] = (),
        commands: Mapping[str, Sequence[ChatEvent]] | None = None,
        sessions: Sequence[Sequence[SessionInfo]] = (),
        switches: Mapping[str, Sequence[ChatEvent]] | None = None,
        limits: Sequence[ChatEvent] | OrchestratorError | None = None,
        mcp_lines: Sequence[str] = MCP_LINES,
        mcp_replaces: bool | None = None,
        mcp_done: Sequence[str] = MCP_DONE,
        mcp_prepare_fails: str | None = None,
        mcp_apply_fails: str | None = None,
        mcp_hold: bool = False,
        fast_fails: str | None = None,
        fast_hold: bool = False,
    ) -> None:
        self.ready = ready
        self.turns = [list(turn) for turn in turns]
        self.delay = delay
        self.usage = usage
        self.history = history
        self.notices = tuple(notices)
        self.commands = {name: list(events) for name, events in (commands or {}).items()}
        self.sessions = [tuple(page) for page in sessions]
        self.switches = {key: list(events) for key, events in (switches or {}).items()}
        self.limits = limits if limits is None or isinstance(limits, OrchestratorError) else list(limits)
        self._reading = False  # a `read_limits()` whose outcome has not been queued
        self._fresh = 0  # fresh sessions started with no script
        self._running_tasks: set[str] = set()  # bridge tasks delivered that have not ended
        self.calls: list[Call] = []
        self._queue: asyncio.Queue[ChatEvent | None] = asyncio.Queue()
        self._turn_task: asyncio.Task[None] | None = None
        self._turn_id: str | None = None
        self._open: dict[str, asyncio.Future[None]] = {}
        self._steering: list[str] = []  # messages sent into the running turn, waiting for their outcome
        self._command_turn = False  # the running turn is one a command started: it takes no messages
        self._closed = False
        self.mcp_lines, self.mcp_replaces, self.mcp_done = tuple(mcp_lines), mcp_replaces, tuple(mcp_done)
        self.mcp_prepare_fails, self.mcp_apply_fails, self.mcp_hold = mcp_prepare_fails, mcp_apply_fails, mcp_hold
        self._mcp_count = 0
        self._mcp_prepared: str | None = None  # the change id prepared and not yet applied
        self._mcp_waiting = False  # a held call (`mcp_hold`) has not been settled
        self._mcp_applying = False  # the held call is an apply
        self.fast_fails, self.fast_hold = fast_fails, fast_hold
        self._fast_held = 0  # `set_fast()` calls held (`fast_hold`) whose outcome is not known to have been pushed
        self._fast_on = bool(ready.fast)  # the tier is on, as the session started and as `set_fast()` answered since

    # --- the Orchestrator methods ---

    async def start(self, options: SessionOptions) -> None:
        self.calls.append(Call("start", (options,)))
        ready = self.ready
        if self.history is not None and not ready.history_follows:
            ready = dataclasses.replace(ready, history_follows=True)  # contract rule 11: the history is next
        self._queue.put_nowait(ready)
        if self.history is not None:
            self._queue.put_nowait(self.history)  # contract rule 11: after SessionReady, before any turn
        for text in self.notices:
            self._queue.put_nowait(Notice(text))

    async def events(self) -> AsyncIterator[ChatEvent]:
        while True:
            event = await self._queue.get()
            if event is None:
                return
            yield event
            if isinstance(event, SessionEnded):
                return

    async def send(self, text: str, attachments: Sequence[ImageAttachment] = ()) -> None:
        self.calls.append(Call("send", (text, tuple(attachments))))
        if self._turn_task is not None and not self._turn_task.done():
            raise Busy("A turn is still running.")
        if not self.turns:
            raise OrchestratorError("The script has no more turns.")
        self._start_turn(self.turns.pop(0))

    def _start_turn(self, turn: list[ChatEvent]) -> None:
        if turn and isinstance(turn[0], TurnStarted):
            # Contract rule 2: the user's TurnStarted is queued before send() returns.
            self._turn_id = turn[0].turn_id
            self._queue.put_nowait(turn.pop(0))
        self._turn_task = asyncio.create_task(self._play(turn))

    async def steer(self, message_id: str, text: str, attachments: Sequence[ImageAttachment] = ()) -> None:
        self.calls.append(Call("steer", (message_id, text, tuple(attachments))))
        if not self.ready.capabilities.steer:
            raise Unsupported("This session cannot send a message into a running turn.")
        if self._turn_task is None or self._turn_task.done() or self._command_turn:
            self._queue.put_nowait(SteerReturned(message_id, "no_turn"))  # contract rule 10
            return
        self._steering.append(message_id)

    def _return_steering(self, reason: str) -> None:
        waiting, self._steering = self._steering, []
        for message_id in waiting:
            self._queue.put_nowait(SteerReturned(message_id, reason))  # type: ignore[arg-type]

    async def interrupt(self) -> None:
        self.calls.append(Call("interrupt"))
        await self._stop_turn()

    async def _stop_turn(self) -> None:
        task = self._turn_task
        if task is None or task.done():
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        for request_id in list(self._open):
            self._open.pop(request_id).cancel()
            self._queue.put_nowait(ApprovalClosed(request_id, "cancelled"))
        self._return_steering("stopped")
        if self._turn_id is not None:
            self._queue.put_nowait(TurnEnded(self._turn_id, "interrupted"))
            self._turn_id = None
        self._command_turn = False

    async def answer(
        self,
        request_id: str,
        option_id: str,
        *,
        edited_input: dict[str, Any] | str | None = None,
        message: str | None = None,
        answers: Mapping[str, Sequence[str]] | None = None,
    ) -> None:
        kwargs: dict[str, Any] = {"edited_input": edited_input, "message": message}
        if answers is not None:
            kwargs["answers"] = {key: tuple(value) for key, value in answers.items()}
        self.calls.append(Call("answer", (request_id, option_id), kwargs))
        waiter = self._open.pop(request_id, None)
        if waiter is None:
            raise OrchestratorError(f"No open approval {request_id}.")
        self._queue.put_nowait(ApprovalClosed(request_id, "answered"))
        waiter.set_result(None)

    async def set_model(self, model: str, effort: str | None = None) -> None:
        self.calls.append(Call("set_model", (model, effort)))
        self._queue.put_nowait(StateChanged(model=model, effort=effort))

    async def set_effort(self, effort: str) -> None:
        self.calls.append(Call("set_effort", (effort,)))
        self._queue.put_nowait(StateChanged(effort=effort))

    async def set_mode(self, mode: str) -> None:
        self.calls.append(Call("set_mode", (mode,)))
        self._queue.put_nowait(StateChanged(mode=mode))

    async def refresh_usage(self) -> None:
        self.calls.append(Call("refresh_usage"))
        if self.usage is not None:
            self._queue.put_nowait(self.usage)

    async def read_limits(self) -> None:
        self.calls.append(Call("read_limits"))
        if self.limits is None:
            raise Unsupported(NO_LIMITS)
        if isinstance(self.limits, OrchestratorError):
            raise self.limits
        if self._reading:
            raise Busy(READING_LIMITS)
        self._reading = True
        for event in self.limits:
            self._note_limits(event)
            self._queue.put_nowait(event)

    def _note_limits(self, event: ChatEvent) -> None:
        """A read's outcome (contract rule 15) settles it."""
        if (isinstance(event, UsageUpdated) and event.answers == "read_limits") or (
                isinstance(event, CallFailed) and event.call == "read_limits"):
            self._reading = False

    async def stop_task(self, task_id: str) -> None:
        self.calls.append(Call("stop_task", (task_id,)))

    async def run_command(self, name: str, argument: str = "") -> None:
        self.calls.append(Call("run_command", (name, argument)))
        if not self.ready.capabilities.run_command:
            raise Unsupported("This session runs no command of its own.")
        if not any(command.name == name for command in self.ready.slash_commands):
            raise Unsupported(f"This session has no command /{name}.")
        events = list(self.commands.get(name, ()))
        if events and isinstance(events[0], TurnStarted):
            if self._turn_task is not None and not self._turn_task.done():
                raise Busy("A turn is still running.")
            self._start_turn(events)  # contract rule 12: a turn like any other
            self._command_turn = True
            return
        for event in events or [Notice(f"Ran /{name}.")]:
            if isinstance(event, Notice) and event.command is None:
                event = dataclasses.replace(event, command=name)  # a command's own line names it (contract rule 12)
            self._queue.put_nowait(event)

    def _check_sessions(self, *, switch: bool) -> None:
        if not self.ready.capabilities.sessions:
            raise Unsupported("This session cannot switch to another one.")
        if self._turn_task is not None and not self._turn_task.done():
            raise Busy(SWITCH_TURN)  # contract rule 13
        if switch and self._running_tasks:
            raise Busy(SWITCH_TASKS.format(count=len(self._running_tasks)))

    def _play_switch(self, events: list[ChatEvent]) -> None:
        if events and isinstance(events[0], SessionReady):
            self.ready = events[0]  # a scripted switch is played as written: its script says `history_follows`
            self._running_tasks.clear()  # the old session's tasks are not this one's
            self._mcp_prepared = None  # contract rule 16: a switch drops the prepared change
        for event in events:
            self._queue.put_nowait(event)

    async def new_session(self) -> None:
        self.calls.append(Call("new_session"))
        self._check_sessions(switch=True)
        self._check_no_apply()
        events = list(self.switches.get(NEW, ()))
        if not events:
            self._fresh += 1
            events = [dataclasses.replace(self.ready, session_id=f"new-{self._fresh}", name=None,
                                          history_follows=False, fresh_instead=False)]  # nothing follows
        self._play_switch(events)

    async def open_session(self, session_id: str) -> None:
        self.calls.append(Call("open_session", (session_id,)))
        self._check_sessions(switch=True)
        self._check_no_apply()
        if session_id == self.ready.session_id:
            raise OrchestratorError("This window is in that session already.")
        events = list(self.switches.get(session_id, ()))
        if not events:
            listed = next((info for page in self.sessions for info in page if info.session_id == session_id), None)
            events = ([dataclasses.replace(self.ready, session_id=session_id, name=listed.name, history_follows=False,
                                           fresh_instead=False)]
                      if listed is not None
                      else [CallFailed("open_session", f"There is no session {session_id}.")])
        self._play_switch(events)

    async def list_sessions(self, cursor: str | None = None) -> None:
        self.calls.append(Call("list_sessions", (cursor,)))
        self._check_sessions(switch=False)
        index = int(cursor) if cursor else 0
        page = self.sessions[index] if index < len(self.sessions) else ()
        shown = tuple(dataclasses.replace(info, current=info.session_id == self.ready.session_id) for info in page)
        more = str(index + 1) if index + 1 < len(self.sessions) else None
        self._queue.put_nowait(SessionList(shown, cursor, more))

    def _note_task(self, event: ChatEvent) -> None:
        if isinstance(event, TaskUpdated) and event.kind == "bridge":
            if event.state in ("started", "progress"):
                self._running_tasks.add(event.task_id)
            else:
                self._running_tasks.discard(event.task_id)

    def _check_no_apply(self) -> None:
        if self._mcp_waiting and self._mcp_applying:
            raise Busy(mcp_edit.MCP_BUSY)  # contract rule 16: no switch while a change is being written

    def _check_mcp(self) -> None:
        if not self.ready.capabilities.mcp_edit:
            raise Unsupported("This session cannot change the agent's MCP servers.")
        if self._turn_task is not None and not self._turn_task.done():
            raise Busy(mcp_edit.MCP_TURN)
        if self._mcp_waiting:
            raise Busy(mcp_edit.MCP_BUSY)

    async def prepare_mcp_change(self, change: McpChange) -> None:
        self.calls.append(Call("prepare_mcp_change", (change,)))
        self._check_mcp()
        mcp_edit.check(change)
        scopes = [choice.id for choice in self.ready.capabilities.mcp_scopes]
        mcp_edit.check_scope(change, scopes, MCP_SCOPE.format(scopes=", ".join(scopes)) if scopes else MCP_ONE_PLACE)
        self._mcp_count += 1
        self._mcp_prepared = None  # the next prepare drops the one before
        change_id = f"mcp-{self._mcp_count}"
        if self.mcp_hold:
            self._mcp_waiting = True
            self._mcp_prepared = change_id  # a test pushes its McpChangeReady
        elif self.mcp_prepare_fails is not None:
            self._queue.put_nowait(CallFailed(mcp_edit.PREPARE, self.mcp_prepare_fails))
        else:
            self._mcp_prepared = change_id
            self._queue.put_nowait(McpChangeReady(change_id, self.mcp_lines, self.mcp_replaces))

    async def apply_mcp_change(self, change_id: str) -> None:
        self.calls.append(Call("apply_mcp_change", (change_id,)))
        self._check_mcp()
        if change_id != self._mcp_prepared:
            raise OrchestratorError(mcp_edit.NOT_PREPARED)
        self._mcp_prepared = None  # an id is good for one apply
        if self.mcp_hold:
            self._mcp_waiting = self._mcp_applying = True
        elif self.mcp_apply_fails is not None:
            self._queue.put_nowait(CallFailed(mcp_edit.APPLY, self.mcp_apply_fails))
        else:
            self._queue.put_nowait(McpChanged(change_id, self.mcp_done))

    async def set_fast(self, on: bool) -> None:
        self.calls.append(Call("set_fast", (on,)))
        if self.ready.capabilities.fast is None and (on or not self._fast_on):
            raise Unsupported(NO_FAST)  # off is still taken while a tier is on that the session no longer offers
        if self.fast_hold:
            self._fast_held += 1
        elif self.fast_fails is not None:
            self._queue.put_nowait(CallFailed("set_fast", self.fast_fails))
        else:
            self._fast_on = on
            self._queue.put_nowait(StateChanged(fast=on))

    def mcp_settled(self) -> None:
        """A held call's outcome was pushed: the next call may go."""
        self._mcp_waiting = self._mcp_applying = False

    async def close(self) -> None:
        self.calls.append(Call("close"))
        if self._closed:
            return
        self._closed = True
        await self._stop_turn()  # contract rule 9: a running turn is ended before SessionEnded
        if self._reading:
            self._reading = False
            self._queue.put_nowait(CallFailed("read_limits", LIMITS_ENDED))  # contract rule 15
        self._mcp_prepared = None
        if self._mcp_waiting:  # contract rule 16: an unanswered call ends before SessionEnded
            self._mcp_waiting = False
            self._queue.put_nowait(CallFailed(mcp_edit.APPLY, "The session ended first; the change is not confirmed."))
        held, self._fast_held = self._fast_held, 0
        for _ in range(held):  # contract rule 17: an unanswered call ends before SessionEnded
            self._queue.put_nowait(CallFailed("set_fast", FAST_ENDED))
        self._queue.put_nowait(SessionEnded("closed", 0))

    # --- for tests ---

    def push(self, *events: ChatEvent) -> None:
        """Deliver events now, outside any scripted turn. A steered message's outcome settles it."""
        for event in events:
            if isinstance(event, (SteerDelivered, SteerReturned)) and event.message_id in self._steering:
                self._steering.remove(event.message_id)
            self._note_task(event)
            self._note_limits(event)
            if (isinstance(event, StateChanged) and event.fast is not None) or (
                    isinstance(event, CallFailed) and event.call == "set_fast"):
                self._fast_held = max(0, self._fast_held - 1)  # a held call's outcome
            self._queue.put_nowait(event)

    def called(self, name: str) -> list[Call]:
        return [call for call in self.calls if call.name == name]

    async def _play(self, turn: list[ChatEvent]) -> None:
        for event in turn:
            if self.delay:
                await asyncio.sleep(self.delay)
            if isinstance(event, TurnStarted):
                self._turn_id = event.turn_id
            if isinstance(event, TurnEnded):
                self._return_steering("no_turn")  # the turn ended by itself before the message went in
            self._note_task(event)
            self._queue.put_nowait(event)
            if isinstance(event, ApprovalRequested):
                waiter: asyncio.Future[None] = asyncio.get_running_loop().create_future()
                self._open[event.request_id] = waiter
                await waiter
            if isinstance(event, TurnEnded):
                self._turn_id = None
                self._command_turn = False

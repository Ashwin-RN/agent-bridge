"""`abc -p`: one message to an agent with no screen. The session is opened, the message sent, the run waited for,
the agent's answer printed, and the session closed.

It drives the contract (`contract.py`) directly, as the screen does, and imports no part of the screen, so it runs
in an install without the chat extra. What the screen would ask the user is settled here without asking: every
approval is refused with its first option of kind "deny", and one with no such option stops the turn.

The run is done when the turn the message started has ended, no turn runs and no task runs. A task that ends may
make the agent start a turn of its own a little later (Claude Code does), so when one ended the run waits `settle`
seconds for such a turn before it is done: from the task's end when no turn ran, else from the end of the turn it
ended in. (Claude Code 2.1.341 gave such a job's result inside the same turn; 2.1.346 gave the result of a task that
ended during a turn of the agent's own in a further turn: its session file has the result taken up about 15 ms after
that turn's last message.) The answer is
the last message the agent wrote in the conversation since the message was sent; the answers of sub-agents follow
it, each under a line saying whose it is. A plan the agent wrote as a message of its own and print mode refused
(Codex shows its `<proposed_plan>` so, apart from the rest of the message) stays in the answer, in its place, with
the message that follows it.

A setting the start asked for (`--mode`, `--model`, `--effort`) that the route refuses ends the run, exit 1: print
mode never switches a setting itself, so a `CallFailed` of one is the start's own refused, and the run would go on
in a mode or on a model it did not ask for (agy holds every message after a refused mode). Before the message is
sent nothing is sent; after, the turn is stopped.

Once the run's code is decided, the output is written at once and the session closed after it: what the session
says while it closes changes neither.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import signal
import threading
import time
from dataclasses import dataclass, field
from typing import Any, TextIO

from agent_bridge.chat import mcp_edit
from agent_bridge.chat.contract import (
    Activity,
    ApprovalRequested,
    CallFailed,
    CommandsChanged,
    Notice,
    OrchestratorError,
    SessionEnded,
    SessionHistory,
    SessionOptions,
    SessionReady,
    SlashCommand,
    StateChanged,
    SteerDelivered,
    TaskAnswer,
    TaskUpdated,
    TurnEnded,
    TurnStarted,
)

SETTLE_SECONDS = 2.0  # how long a task that ended is given to start the agent's own turn, from its end or from the
#                        end of the turn it ended in (Claude Code 2.1.341 started it with no measurable gap: the same
#                        moment the task ended; 2.1.346 took the result up about 15 ms after the last message of
#                        the turn the task ended in, by its own session file)
DRAIN_SECONDS = 30.0  # how long the session is given to end once it is closed
# The longest the interrupt of a stopped run is waited for before the session is closed anyway.
INTERRUPT_SECONDS = 5.0

# The calls print mode never makes: a CallFailed of one is a setting the start asked for, refused.
START_SETTINGS = frozenset({"set_mode", "set_model", "set_effort"})

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_INTERRUPTED = 130

# The screen's own commands, which do nothing without the screen, and the flag to give instead where there is one.
SCREEN_COMMANDS: dict[str, str | None] = {
    "model": "--model",
    "effort": "--effort",
    "mode": "--mode",
    "resume": "-r",
    "tasks": None,
    "help": None,
    "status": None,
    "mcp": None,
    "exit": None,
    "clear": None,
    "config": None,
    "usage": None,
    "update": None,
    "install": None,
    "jobs": None,
    "rc": None,
    "fast": None,
    "private": None,
}

PRIVATE_REFUSED = "/private is a command of the chat screen: in a terminal, give abc key add NAME instead. Nothing was sent."
# `/mcp add` and `/mcp remove` change the agent's own config only once the user has confirmed on the screen (contract
# rule 16). Print mode has none: such a line is refused whatever its case or spacing, and never sent to the agent.
MCP_EDIT_REFUSED = ("/mcp add and /mcp remove need the chat screen, to show the change and ask before it is made. "
                    "Nothing was sent.")
MCP_OTHER_REFUSED = "/mcp is a command of the chat screen and does nothing in print mode. Nothing was sent."
STOPPED = "stopped (Ctrl+C): the turn is interrupted and the session closed."
CLOSING = "closing the session: it ends within a few seconds."
NOTHING_SENT = "nothing was sent: the message was meant for the session that was not found."
TASK_HEADER = "--- Sub-agent {whose} ---"
VERBOSE_WIDTH = 160  # a step line on stderr is cut to this many characters

_END = object()  # the session's events have stopped
_TIMEOUT = object()  # nothing came in the time given
_RUNNING = ("started", "progress")


@dataclass(frozen=True)
class PrintResult:
    """How the run ended: the exit code, and the session to offer reopening (the reopen line), when it has a
    conversation (`_session_to_reopen`). `start_refused`: the session did not start, or refused a setting the start
    asked for (the command line then names the saved values the start used)."""

    code: int
    session_id: str | None = None
    start_refused: bool = field(default=False, compare=False)
    # A fresh start (`handover.py`) whose new session could not be filed under its conversation: nothing was sent and
    # nothing printed, and the command line runs the session asked for with the message as typed.
    fresh_failed: bool = field(default=False, compare=False)
    # The session never started (`failed_to_start` before the message went), with its error when one was given; and,
    # with `hold_unstarted`, the output such a run would have printed, held back: abc may start another agent instead.
    not_started: bool = field(default=False, compare=False)
    start_error: str | None = field(default=None, compare=False)
    held_output: str = field(default="", compare=False)


def whose(name: str | None, label: str) -> str:
    """Whose a sub-agent's answer is: its name with its label, or whichever of the two it has, as the screen
    says it."""
    return f"{name} ({label})" if name and label and name != label else (name or label)


def split_command(text: str) -> tuple[str, str]:
    """A "/name argument" message: the name (its first word, without the slash) and the argument as typed after the
    name and the one space or newline that follows it."""
    body = text[1:]
    end = next((i for i, ch in enumerate(body) if ch.isspace()), len(body))
    return body[:end], body[end + 1:]


class CtrlC:
    """Ctrl+C for the whole of `abc -p`, set by the command line before stdin is read and kept until it returns:
    before the run a press raises KeyboardInterrupt (the command line gives 130); while the run runs a press is given
    to it; after the run a press is let go, so the code decided and the reopen line stand. (`asyncio.run` sets its
    own handler only over Python's default one, so it leaves this one in place; its own would raise KeyboardInterrupt
    at a second press and cut the close short.) Off the main thread it sets nothing, and when whoever started abc
    made it ignore Ctrl+C (a shell does for `abc -p ... &`) it leaves that as it is. The handler it replaced is put
    back at the end."""

    def __init__(self) -> None:
        self.presses = 0
        self._on_press: Any = None
        self._over = False
        self._previous: Any = None
        self._set = False

    def __enter__(self) -> CtrlC:
        if threading.current_thread() is not threading.main_thread():
            return self
        if signal.getsignal(signal.SIGINT) is signal.SIG_IGN:
            return self
        # Marked set first: a press that lands as the handler goes in still has it put back (`print_main` holds the
        # whole `with`, so that press is 130 and no traceback).
        self._previous, self._set = signal.getsignal(signal.SIGINT), True
        try:
            signal.signal(signal.SIGINT, self._handler)
        except BaseException:
            self.__exit__()
            raise
        return self

    def __exit__(self, *_exc: object) -> None:
        if self._set:
            # None: a handler not set from Python, which cannot be set back from it; Python's own is the nearest.
            signal.signal(signal.SIGINT, self._previous if self._previous is not None else signal.default_int_handler)
            self._set = False

    def attach(self, on_press: Any) -> None:
        self._on_press = on_press

    def detach(self) -> None:
        self._on_press = None
        self._over = True

    def _handler(self, _signum: int, _frame: Any) -> None:
        self.presses += 1
        if self._on_press is not None:
            self._on_press()
        elif not self._over:
            raise KeyboardInterrupt


async def run_print(
    orchestrator: Any,
    options: SessionOptions,
    message: str,
    *,
    output_format: str = "text",
    verbose: bool = False,
    out: TextIO,
    err: TextIO,
    settle: float = SETTLE_SECONDS,
    drain: float = DRAIN_SECONDS,
    ctrl_c: CtrlC | None = None,
    trace: Any = None,
    record: Any = None,
    fresh: Any = None,
    carry: Any = None,
    hold_unstarted: bool = False,
) -> PrintResult:
    """Run one message through a session with no screen and print its answer. Never raises for what the session
    does; Ctrl+C (the task cancelled, or KeyboardInterrupt) stops the turn, closes the session and gives 130. Given
    `ctrl_c` (the command line's, set for the whole of `abc -p`), a press while the run runs comes through it, so a
    press while the session closes says so instead of cutting the close short."""
    run = _PrintRun(orchestrator, options, message, output_format=output_format, verbose=verbose, out=out, err=err,
                    settle=settle, drain=drain, ctrl_c=ctrl_c)
    run.trace = trace  # abc's own record (`trace.py`), when tracing is on: it sees every event, and ends at the close
    run.record = record  # abc's work record (`record.py`), when it is on: the message, every event, and the close
    run.fresh = fresh  # a fresh start (`handover.Plan`): this new session is given the handover with the message
    run.carry = carry  # a conversation carried on (`carry.Carry`): this new session is given its handover as well
    run.hold_unstarted = hold_unstarted  # a session that never starts prints nothing on stdout: it is held
    return await run.run()


class _PrintRun:
    trace: Any = None
    record: Any = None
    fresh: Any = None
    fresh_failed = False
    carry: Any = None
    hold_unstarted = False
    lines_free = False  # under --carry-on the record's lines wait for the carry-on's first line (`_record_lines`)

    def __init__(self, orchestrator: Any, options: SessionOptions, message: str, *, output_format: str,
                 verbose: bool, out: TextIO, err: TextIO, settle: float, drain: float,
                 ctrl_c: CtrlC | None = None) -> None:
        self.orchestrator = orchestrator
        self.options = options
        self.message = message
        self.json = output_format == "json"
        self.verbose = verbose
        self.out = out
        self.err = err
        self.settle = settle
        self.drain = drain
        self.queue: asyncio.Queue[Any] = asyncio.Queue()
        self.pump: asyncio.Task[None] | None = None
        self.pump_error: BaseException | None = None
        self.ready: SessionReady | None = None
        self.commands: tuple[SlashCommand, ...] = ()
        self.model: str | None = None
        self.sent = False  # the message has gone: from here on events count for the answer
        self.closing = False
        self.turn: str | None = None  # the turn running now
        self.mine: str | None = None  # the turn the message started
        self.mine_ended = False
        self.command_pending = False  # a command ran and its outcome has not come yet
        self.command_name = ""  # the command it is: only a Notice naming it is its outcome (contract rule 12)
        self.command_done = False  # a command ended in a Notice or CallFailed
        self.started: set[str] = set()  # turns started since the message was sent
        self.taken: set[str] = set()  # turns started that the agent took (all but those ended `taken=False`)
        self.statuses: list[str] = []
        self.usage: dict[str, int] | None = None
        self.texts: list[str] = []  # the agent's messages since the message was sent, in order
        self.open_items: dict[str, int] = {}  # a message still streaming: its item id and its place in `texts`
        self.piece_run: int | None = None  # a run of pieces with no item id: its place in `texts`
        self.places: dict[str, int] = {}  # every message with an item id: its latest place in `texts`
        self.plan_place: int | None = None  # a refused plan the agent wrote as a message: its place in `texts`
        self.plan_end = 0  # how many texts there were when it was refused: what follows it is before this
        self.task_answers: list[TaskAnswer] = []
        self.task_names: dict[str, tuple[str | None, str | None]] = {}  # a task's name and label, latest known
        self.running: dict[str, str] = {}  # running tasks: id and what to call it
        self.settle_until: float | None = None
        self.settle_after_turn = False  # a task ended during the running turn: settle once that turn ends
        self.waiting_for: frozenset[str] | None = None
        self.refused: list[str] = []
        self.errors: list[str] = []
        self.failed = False  # something other than a turn went wrong
        self.abort = False  # stop waiting and close
        self.stopped_by_user = False
        self.ended: SessionEnded | None = None
        self.events_over = False
        self.refused_setting = False  # the route refused a setting the start asked for
        self.shown: list[str] = []  # the lines written on stderr
        self.ctrl_c_source = ctrl_c
        self.ctrl_c = 0  # Ctrl+C presses that came through `ctrl_c`
        self.decided = False  # the run's code is decided and its output written
        self.closing_said = False

    # --- the run ---

    async def run(self) -> PrintResult:
        source = self.ctrl_c_source
        if source is not None:
            task, loop = asyncio.current_task(), asyncio.get_running_loop()

            def pressed() -> None:
                self.ctrl_c += 1
                if self.ctrl_c == 1 and task is not None:
                    task.cancel()  # as asyncio.run would; once the code is decided the close takes it back
                if (self.decided or self.ctrl_c >= 2) and not self.closing_said:
                    self.closing_said = True
                    self._line(CLOSING)

            source.attach(lambda: loop.call_soon_threadsafe(pressed))
        try:
            return await self._run_and_close()
        finally:
            if source is not None:
                source.detach()

    async def _run_and_close(self) -> PrintResult:
        began = time.monotonic()
        interrupted = False
        try:
            code = await self._run()
        except (asyncio.CancelledError, KeyboardInterrupt) as exc:
            task = asyncio.current_task()
            if isinstance(exc, asyncio.CancelledError) and task is not None:
                task.uncancel()  # the cancel was Ctrl+C, and is handled here: what follows must still run
            self.stopped_by_user = True
            self.errors.append(STOPPED)  # the JSON's error says why, as for any other run that did not complete
            self._line(STOPPED)
            code, interrupted = EXIT_INTERRUPTED, True
        except BaseException:
            await self._close_to_the_end()
            raise
        # The code is decided: the output goes at once, before a close that may take seconds.
        not_started = self.ended is not None and self.ended.reason == "failed_to_start"
        unstarted = not_started and not self.sent
        held = ""
        if not self.fresh_failed:
            if self.hold_unstarted and unstarted:
                out, self.out = self.out, io.StringIO()
                try:
                    self._print_output(code, time.monotonic() - began)
                    held = self.out.getvalue()
                finally:
                    self.out = out
            else:
                self._print_output(code, time.monotonic() - began)
        self.decided = True
        await self._close_to_the_end(interrupt=interrupted)
        if self.fresh_failed:
            return PrintResult(code, None, fresh_failed=True)
        return PrintResult(code, self._session_to_reopen(), start_refused=not_started or self.refused_setting,
                           not_started=unstarted, start_error=self.ended.error if unstarted and self.ended else None,
                           held_output=held)

    def _session_to_reopen(self) -> str | None:
        """The session for the reopen line, as the screen offers it: one with a conversation, a turn the agent took
        in it (one that ended `taken=False`, its write lost or never started, is none) or an earlier one reopened
        (`resume`, or a `continue_last` that found one). A session nothing was sent to (a new one `continue_last`
        started instead, a screen command, a setting of the start refused) has none."""
        ready = self.ready
        if ready is None or not ready.session_id:
            return None
        reopened = bool(self.options.resume) or (self.options.continue_last and not ready.fresh_instead)
        return ready.session_id if self.taken or reopened else None

    async def _close_to_the_end(self, *, interrupt: bool = False) -> None:
        """Closes the session (after Ctrl+C, the turn is interrupted first) in a task of its own, which a Ctrl+C
        during it does not cut short: the run's cancel is taken back and the same close awaited again. The code
        decided before stands."""
        closing = asyncio.create_task(self._interrupt_and_close() if interrupt else self._close())
        while True:
            try:
                await asyncio.shield(closing)
                return
            except asyncio.CancelledError:
                if closing.done():
                    return  # the close itself was cancelled: nothing is left to wait for
                task = asyncio.current_task()
                if task is not None:
                    task.uncancel()

    async def _run(self) -> int:
        try:
            await self.orchestrator.start(self.options)
        except Exception as exc:  # noqa: BLE001
            return self._fail(f"could not start the session: {exc}")
        self.pump = asyncio.create_task(self._pump())

        while self.ready is None:  # events a route gives before it (a task) are kept; the first SessionReady opens
            event = await self._next()
            if (code := self._stop_event(event)) is not None:
                return code
            await self._handle(event)
            if self.refused_setting:
                return EXIT_FAILED

        if self.ready.fresh_instead:
            # Contract rule 11: a new session in place of the one asked for, and the Notice that says why behind it.
            while True:
                event = await self._next()
                if (code := self._stop_event(event)) is not None:
                    return code
                if isinstance(event, Notice):
                    self._raw_line(event.text)
                    break
                await self._handle(event)
                if self.refused_setting:
                    return EXIT_FAILED
            return self._fail(NOTHING_SENT)

        if self.ready.history_follows:
            # The one event in the history's place comes before the message goes; a repeated SessionReady before
            # it only updates the facts.
            while True:
                event = await self._next()
                if (code := self._stop_event(event)) is not None:
                    return code
                await self._handle(event)
                if self.refused_setting:
                    return EXIT_FAILED
                if isinstance(event, (SessionHistory, Notice)):
                    break

        code = await self._send()
        if code is not None:
            return code
        return await self._wait()

    async def _send(self) -> int | None:
        """Sends the message, or runs the route's command it names. A code when the run ends here."""
        text = self.message
        assert self.ready is not None
        if (code := await self._take_before_send()) is not None:
            return code
        caps = self.ready.capabilities
        if mcp_edit.private_line(text):
            return self._fail(PRIVATE_REFUSED)
        kind = mcp_edit.mcp_kind(text)  # before any other look at the text: a BOM may stand before the slash
        if kind == mcp_edit.EDIT:
            return self._fail(MCP_EDIT_REFUSED)
        if kind == mcp_edit.MIXED:
            return self._fail(mcp_edit.MCP_IN_MESSAGE)
        if kind == mcp_edit.OTHER:
            return self._fail(MCP_OTHER_REFUSED)
        if text.startswith("/"):
            name, argument = split_command(text)
            key = name.lower()
            if key in SCREEN_COMMANDS:
                flag = SCREEN_COMMANDS[key]
                instead = f": give {flag} instead" if flag else " and does nothing in print mode"
                return self._fail(f"/{name} is a command of the chat screen{instead}. Nothing was sent.")
            listed = next((c for c in self.commands if c.name.lower() == key), None)
            if listed is not None and caps.run_command:
                await self._lines_before_send()  # a session filed under a conversation carried on: its line first
                return await self._run_command(listed.name, argument)
            if listed is not None and not caps.slash_passthrough:
                return self._fail(f"this session cannot run /{name} from here. Nothing was sent.")
        sent = text
        if self.carry is not None and not text.startswith("/"):
            sent = await self._carry_message(text)
        elif self.fresh is not None:
            sent = await self._fresh_message(text)
            if sent is None:
                return EXIT_FAILED
        elif self.record is not None and self.trace is not None and (session := self.ready.session_id):
            from agent_bridge.chat import handover

            if await asyncio.to_thread(handover.was_set_aside, self.trace.state_dir, session):
                sent = handover.marked(text, await self._earlier(session, text))
        await self._lines_before_send()
        self.sent = True
        owner = self.record.owner(text) if self.record is not None else None  # before its turn's events can come
        try:
            await self.orchestrator.send(sent)
        except OrchestratorError as exc:
            if self.record is not None:
                self.record.withdraw(owner)
            return self._fail(str(exc))
        return None

    async def _carry_message(self, text: str) -> str:
        """The handover and the message of a conversation carried on (`carry.py`), once the new session is filed
        under the conversation in the work record; when it cannot be, the same, and one more line says so."""
        from agent_bridge.chat import handover
        from agent_bridge.chat.carry import NOT_FILED

        carry, ready = self.carry, self.ready
        session = ready.session_id if ready is not None else None
        self._line(carry.head())
        self.lines_free = True
        tell = getattr(self.record, "tell_for", None)
        joined = self.record is not None and await asyncio.to_thread(
            handover.ensure_joined, self.record.state_dir, session, carry.conversation, writer=self.record.writer,
            route=carry.to_route, model=ready.model if ready is not None else None,
            tell=tell(session) if callable(tell) and session else None)
        # the line when it goes to a provider the conversation has never been on: the record's own decision, made as
        # the session was filed (`record._row`, in the carry-on's words)
        self._record_lines()
        if not joined:
            self._line(NOT_FILED)
        return carry.message(text, await self._earlier(session, text) if joined else None)

    async def _earlier(self, session: str | None, text: str) -> str | None:
        from agent_bridge.chat import handover

        return await asyncio.to_thread(handover.earlier, self.record.state_dir, session, text, set())

    async def _lines_before_send(self) -> None:
        """A line the work record may still owe (a session or job on a provider its conversation has never been on,
        `record.Tell`), shown before anything goes: also before a command typed under `--carry-on`, which goes with
        no handover in a session already filed under the conversation."""
        self.lines_free = True
        pending = getattr(self.record, "pending_lines", None)
        try:
            if callable(pending) and pending():
                from agent_bridge.chat import handover

                await asyncio.to_thread(self.record.writer.flush,  # type: ignore[union-attr]
                                        handover.JOIN_WAIT_SECONDS)
        except Exception:  # noqa: BLE001 - a line not waited for is said when it comes
            pass
        self._record_lines()

    async def _fresh_message(self, text: str) -> str | None:
        """The handover and the message, once the new session is filed under its conversation in the work record,
        so the model can look it up from its first step; None when it cannot be (`fresh_failed`)."""
        from agent_bridge.chat import handover

        fresh, ready = self.fresh, self.ready
        session = ready.session_id if ready is not None else None
        joined = self.record is not None and await asyncio.to_thread(
            handover.ensure_joined, self.record.state_dir, session, fresh.conversation, writer=self.record.writer)
        if not joined:
            self.fresh_failed = True
            self._line(handover.PRINT_NOT_FILED)
            return None
        if self.trace is not None:
            self.trace.fresh_start(fresh.set_aside, len(fresh.handover))
        self._line(fresh.print_line(session))
        return fresh.message(text, await self._earlier(session, text))

    async def _take_before_send(self) -> int | None:
        """What the session has queued before the message goes is taken first: a session that ended, or a setting
        of the start refused, ends the run with nothing sent. For a command (contract rule 12) only what comes after
        the call decides its outcome, so what was already queued (a reopened session's Notice) is not taken for
        it. A code when the run ends here."""
        for event in await self._take_queued():
            if (code := self._stop_event(event)) is not None:
                return code
            await self._handle(event)
            if self.refused_setting:
                return EXIT_FAILED
        return None

    async def _run_command(self, name: str, argument: str) -> int | None:
        """One of the route's own commands (contract rule 12); what was queued before it was taken by `_send`.
        The TurnStarted of a turn the command starts is queued before the call returns, so it comes ahead of any
        Notice of the command's own."""
        self.sent = True
        self.command_pending, self.command_name = True, name
        try:
            await self.orchestrator.run_command(name, argument)
        except OrchestratorError as exc:
            self.command_pending = False
            return self._fail(str(exc))
        return None

    async def _wait(self) -> int:
        loop = asyncio.get_running_loop()
        while not self._done():
            self._waiting_line()
            timeout = None if self.settle_until is None else max(0.0, self.settle_until - loop.time())
            event = await self._next(timeout)
            if event is _TIMEOUT:
                self.settle_until = None  # no turn of the agent's own came
                continue
            if (code := self._stop_event(event)) is not None:
                return code
            await self._handle(event)
        return self._code()

    def _done(self) -> bool:
        if self.abort:
            return True
        answered = (self.mine is not None and self.mine_ended) or self.command_done
        return answered and self.turn is None and not self.running and self.settle_until is None

    def _code(self) -> int:
        if self.failed or any(status != "completed" for status in self.statuses):
            return EXIT_FAILED
        return EXIT_OK

    def _stop_event(self, event: Any) -> int | None:
        """The code for an event that ends the run before it is done: the session ended, or its events stopped."""
        if event is _END:
            self.events_over = True
            why = f": {self.pump_error}" if self.pump_error is not None else ""
            return self._fail(f"the session's events stopped before the run was done{why}.")
        if isinstance(event, SessionEnded):
            self.ended = event
            if event.reason == "failed_to_start":
                return self._fail(f"the session did not start: {event.error or 'no reason given'}")
            detail = f": {event.error}" if event.error else ""
            return self._fail(f"the session ended ({event.reason}) before the run was done{detail}")
        return None

    # --- events ---

    async def _pump(self) -> None:
        """Copies the session's events into the run's own queue, which can be waited on with a time limit."""
        try:
            async for event in self.orchestrator.events():
                if self.trace is not None:
                    self.trace.event(event)
                if self.record is not None:
                    self.record.event(event)
                    self._record_lines()
                self.queue.put_nowait(event)
        except Exception as exc:  # noqa: BLE001 - reported as the events stopping
            self.pump_error = exc
        finally:
            self.queue.put_nowait(_END)

    async def _next(self, timeout: float | None = None) -> Any:
        if timeout is None:
            return await self.queue.get()
        try:
            return await asyncio.wait_for(self.queue.get(), timeout)
        except TimeoutError:
            return _TIMEOUT

    async def _take_queued(self) -> list[Any]:
        """What the session has queued so far: the pump is let run until it has copied all of it."""
        for _ in range(3):
            await asyncio.sleep(0)
        taken = []
        while not self.queue.empty():
            event = self.queue.get_nowait()
            if event is _END:
                self.queue.put_nowait(_END)  # kept for whoever waits next
                break
            taken.append(event)
        return taken

    async def _handle(self, event: Any) -> None:
        if not (isinstance(event, Activity) and event.event.kind == "message_delta" and not event.event.item_id
                and not event.event.parent_id):
            self.piece_run = None  # contract rule 4: any other event ends a run of pieces
        if isinstance(event, SessionReady):
            self.ready = event
            self.commands = event.slash_commands
            self.model = event.model or self.model
        elif isinstance(event, StateChanged):
            self.model = event.model or self.model
        elif isinstance(event, CommandsChanged):
            self.commands = event.slash_commands
        elif isinstance(event, TurnStarted):
            self._turn_started(event)
        elif isinstance(event, TurnEnded):
            self._turn_ended(event)
        elif isinstance(event, Activity):
            self._activity(event)
        elif isinstance(event, ApprovalRequested):
            await self._approval(event)
        elif isinstance(event, TaskUpdated):
            self._task(event)
        elif isinstance(event, TaskAnswer):
            if self.sent:
                self.task_answers.append(event)
        elif isinstance(event, SteerDelivered):
            self.open_items.clear()  # contract rule 4: what is written after is a new text
        elif isinstance(event, Notice):
            if self.command_pending and event.command is not None and event.command == self.command_name:
                self.command_pending, self.command_done = False, True
                self.texts.append(event.text)  # the command's result is its answer
            elif event.always:
                self._line(event.text)  # with abc's other lines on stderr, never in the answer
            elif self.verbose:
                self._raw_line(event.text)
        elif isinstance(event, CallFailed):
            await self._call_failed(event)

    async def _call_failed(self, event: CallFailed) -> None:
        """A setting of the start refused ends the run; a command's refusal is always its line, and ends the run
        only when it is the outcome of the command the run gave; any other call's is a --verbose line."""
        if event.call in START_SETTINGS:
            if self.refused_setting:
                self._line(event.message)
                return
            self.refused_setting = True
            self.abort = True
            if not self.sent:
                self._fail(f"{event.message.rstrip('.')}. Nothing was sent.")
                return
            self._fail(f"{event.message.rstrip('.')}. The turn is stopped.")
            try:
                await self.orchestrator.interrupt()
            except Exception as exc:  # noqa: BLE001
                self._line(f"could not stop the turn: {exc}")
        elif event.call == "run_command":
            if self.command_pending:
                self.command_pending, self.command_done = False, True
                self._fail(event.message)
            else:
                self._line(f"run_command failed: {event.message}")
        elif self.verbose:
            self._raw_line(f"{event.call} failed: {event.message}")

    def _turn_started(self, event: TurnStarted) -> None:
        self.taken.add(event.turn_id)
        self.turn = event.turn_id
        if not self.sent:
            return
        self.settle_until = None  # the turn the wait was for, or one like it, has come
        self.started.add(event.turn_id)
        if self.mine is None:
            self.mine = event.turn_id
            self.command_pending = False
        elif self.verbose:
            self._raw_line(f"turn started by the {event.origin}")

    def _turn_ended(self, event: TurnEnded) -> None:
        if not event.taken:
            self.taken.discard(event.turn_id)  # its write lost, or never started: the session got no turn from it
        if self.turn == event.turn_id:
            self.turn = None
            if self.settle_after_turn:
                self.settle_after_turn = False
                self.settle_until = asyncio.get_running_loop().time() + self.settle
        self.open_items.clear()
        if event.turn_id not in self.started:
            return
        self.started.discard(event.turn_id)
        self.statuses.append(event.status)
        if event.turn_id == self.mine:
            self.mine_ended = True
        if event.usage:
            total = dict(self.usage or {})
            for key, value in event.usage.items():
                total[key] = total.get(key, 0) + value
            self.usage = total
        if event.status != "completed":
            detail = f": {event.error}" if event.error else ""
            self._line(f"the turn ended {event.status}{detail}")
            self.errors.append(event.error or f"the turn ended {event.status}")
        elif self.verbose:
            self._raw_line("turn completed")

    def _activity(self, event: Activity) -> None:
        if not self.sent:
            return
        step = event.event
        if self.verbose:
            self._step_line(step)
        if step.parent_id:
            return  # a step of the agent's own sub-agent is not its answer
        if step.kind == "message":
            place = self.open_items.pop(step.item_id, None) if step.item_id else None
            if place is None:
                self.texts.append(step.text or "")
                place = len(self.texts) - 1
            else:
                self.texts[place] = step.text or ""  # contract rule 4: the whole replaces its pieces
            if step.item_id:
                self.places[step.item_id] = place
        elif step.kind == "message_delta":
            if step.item_id:
                place = self.open_items.get(step.item_id)
                if place is None:
                    self.texts.append("")
                    place = self.open_items[step.item_id] = len(self.texts) - 1
                    self.places[step.item_id] = place
                self.texts[place] += step.text or ""
            else:
                if self.piece_run is None:
                    self.texts.append("")
                    self.piece_run = len(self.texts) - 1
                self.texts[self.piece_run] += step.text or ""

    async def _approval(self, event: ApprovalRequested) -> None:
        if self.closing:
            return  # closing ends the turn, and with it every open request
        title = event.title or event.kind
        deny = next((option for option in event.options if option.kind == "deny"), None)
        if deny is None:
            self._fail(f"{title}: abc cannot refuse this request, so the turn is stopped.")
            self.abort = True
            try:
                await self.orchestrator.interrupt()
            except Exception as exc:  # noqa: BLE001
                self._line(f"could not stop the turn: {exc}")
            return
        self.refused.append(title)
        self._line(f"refused: {title}")
        if event.kind == "plan" and event.item_id is not None and self.sent and event.item_id in self.places:
            self.plan_place = self.places[event.item_id]  # the plan stays in the answer, in its place
            self.plan_end = len(self.texts)
        try:
            await self.orchestrator.answer(event.request_id, deny.id)
        except OrchestratorError as exc:
            self._line(f"could not refuse {title}: {exc}")

    def _task(self, event: TaskUpdated) -> None:
        old_name, old_label = self.task_names.get(event.task_id, (None, None))
        self.task_names[event.task_id] = (event.name or old_name, event.label or old_label)
        name, label = self.task_names[event.task_id]
        called = name or label or event.task_id
        if event.state in _RUNNING:
            if event.task_id not in self.running and self.verbose:
                self._raw_line(f"task started: {called}")
            self.running[event.task_id] = called
        elif event.task_id in self.running:
            del self.running[event.task_id]
            if self.verbose:
                self._raw_line(f"task {event.state}: {called}")
            if self.turn is None:
                self.settle_until = asyncio.get_running_loop().time() + self.settle
            else:
                self.settle_after_turn = True  # its result may come in a turn of the agent's own after this one

    def _waiting_line(self) -> None:
        """One line while the run waits on tasks after the turn ended, again only when the tasks change."""
        answered = (self.mine is not None and self.mine_ended) or self.command_done
        if not self.running:
            self.waiting_for = None
        if not (answered and self.turn is None and self.running) or self.abort:
            return
        now = frozenset(self.running)
        if now == self.waiting_for:
            return
        self.waiting_for = now
        self._line(f"waiting for {', '.join(self.running.values())} to finish; Ctrl+C stops it.")

    # --- closing and output ---

    async def _interrupt_and_close(self) -> None:
        """Interrupts the turn, for at most INTERRUPT_SECONDS (a route writing to an agent that no longer reads its
        input would wait for ever), then closes the session whatever came of it."""
        try:
            await asyncio.wait_for(self.orchestrator.interrupt(), INTERRUPT_SECONDS)
        except (Exception, asyncio.TimeoutError):  # noqa: BLE001 - the session is closed next whatever happened here
            pass
        await self._close()

    async def _close(self) -> None:
        """Closes the session and waits a bounded time for it to end. The output is written by now: what comes
        meanwhile is read and let go, but for a bridge job that could not be confirmed stopped, and the error of a
        session that ended, when the run failed and no line has shown it."""
        self.closing = True
        try:
            await self.orchestrator.close()
        except Exception as exc:  # noqa: BLE001
            self._line(f"could not close the session: {exc}")
        if self.pump is not None and self.ended is None and not self.events_over:
            loop = asyncio.get_running_loop()
            deadline = loop.time() + self.drain
            while True:
                event = await self._next(max(0.0, deadline - loop.time()))
                if event is _TIMEOUT:
                    self._line(f"the session did not end within {self.drain:g} s of being closed.")
                    break
                if event is _END:
                    break
                if isinstance(event, SessionEnded):
                    self.ended = event
                    if self.failed and event.error and not any(event.error in line for line in self.shown):
                        self._line(f"the session ended ({event.reason}): {event.error}")
                    break
                if isinstance(event, CallFailed) and event.call == "close":
                    self._line(event.message)
        if self.pump is not None:
            self.pump.cancel()
            try:
                await self.pump
            except asyncio.CancelledError:
                pass
        if self.trace is not None:  # after the route is closed and its events read: the record keeps no agent running
            try:  # the session's last rows written, a short bounded wait (`trace.py`)
                await self.trace.finish()
            except Exception:  # noqa: BLE001
                pass
        if self.record is not None:  # the last turn's entries written, a short bounded wait (`record.py`)
            try:
                await self.record.finish()
            except Exception:  # noqa: BLE001
                pass
            self.lines_free = True  # a run that ends before it sends: a session filed still says its line
            self._record_lines()

    def _record_lines(self) -> None:
        """The work record's lines for the owner (`SessionRecord.take_lines`: a sub-agent or bridge job given the
        record on another provider for the first time), each once, on stderr."""
        if self.carry is not None and not self.lines_free:
            return  # under --carry-on, the first line goes first (`_carry_message`), or the run ends (`finish`)
        take = getattr(self.record, "take_lines", None)
        try:
            lines = take() if callable(take) else []
        except Exception:  # noqa: BLE001 - a line not shown is never a reason to stop
            lines = []
        for line in lines or ():
            self._line(line)

    def answer(self) -> str:
        """The last message; when it follows a refused plan the agent wrote as a message of its own, in the turn
        that asked for the plan, that plan first, then the message, as they were written (the plan without Codex's
        tags around it)."""
        last = next((place for place in range(len(self.texts) - 1, -1, -1) if self.texts[place]), None)
        if last is None:
            return ""
        plan = self.plan_place
        if plan is None or plan >= last or last >= self.plan_end or not self.texts[plan]:
            return self.texts[last]
        return self.texts[plan].rstrip("\n") + "\n\n" + self.texts[last].lstrip("\n")

    def _task_answers(self) -> list[dict[str, str | None]]:
        rows = []
        for event in self.task_answers:
            name, label = self.task_names.get(event.task_id, (None, None))
            rows.append({"task_id": event.task_id, "name": event.name or name, "label": event.label or label,
                         "text": event.text})
        return rows

    def _status(self) -> str:
        if self.failed or "failed" in self.statuses:
            return "failed"
        if self.stopped_by_user or "interrupted" in self.statuses:
            return "interrupted"
        return "completed"

    def _print_output(self, code: int, duration: float) -> None:
        answer = self.answer()
        if self.json:
            ready = self.ready
            result = {
                "type": "result",
                "status": self._status(),
                "is_error": code != EXIT_OK,
                "result": answer,
                "session_id": ready.session_id if ready else None,
                "orchestrator": (ready.orchestrator if ready else "") or getattr(self.orchestrator, "name", None),
                "model": self.model,
                "error": "; ".join(self.errors) if self.errors else None,
                "duration_s": round(duration, 3),
                "turns": len(self.statuses) + len(self.started),
                "usage": self.usage,
                "refused": list(self.refused),
                "task_answers": self._task_answers(),
            }
            _write(self.out, json.dumps(result, ensure_ascii=False) + "\n")
            return
        parts = [answer.rstrip("\n")] if answer else []
        for row in self._task_answers():
            label = row["label"] or row["task_id"] or ""
            parts.append(TASK_HEADER.format(whose=whose(row["name"], label)) + "\n" + (row["text"] or "").rstrip("\n"))
        if parts:
            _write(self.out, "\n".join(parts) + "\n")

    # --- lines on stderr ---

    def _fail(self, text: str) -> int:
        self.failed = True
        self.errors.append(text)
        self._line(text)
        return EXIT_FAILED

    def _line(self, text: str) -> None:
        self.shown.append(text)
        _write(self.err, f"abc: {text}\n")

    def _raw_line(self, text: str) -> None:
        self.shown.append(text)
        _write(self.err, text.rstrip("\n") + "\n")

    def _step_line(self, step: Any) -> None:
        if step.kind == "command":
            line = f"$ {step.text or step.input or ''}"
        elif step.kind == "tool_call":
            line = step.tool or "tool"
        elif step.kind == "file_edit":
            line = f"edit {step.path or step.tool or ''}"
        elif step.kind in ("notice", "error"):
            line = f"{step.kind}: {step.text or ''}"
        else:
            return
        line = " ".join(str(line).split())
        self._raw_line(line if len(line) <= VERBOSE_WIDTH else line[: VERBOSE_WIDTH - 1] + "…")


def _write(stream: TextIO, text: str) -> None:
    """Writes and flushes, and lets a stream that was closed (`abc -p ... | head`) go quietly: what is left to
    write is sent to the null device, so nothing is said about it when Python exits."""
    try:
        stream.write(text)
        stream.flush()
    except (OSError, ValueError):
        silence(stream)


def write_line(stream: TextIO, text: str) -> None:
    """One line on a stream that may have been closed."""
    _write(stream, text + "\n")


def silence(stream: TextIO) -> None:
    """Points a closed stream's file at the null device. A stream with no file of its own is left as it is."""
    try:
        fd = stream.fileno()
        null = os.open(os.devnull, os.O_WRONLY)
        os.dup2(null, fd)
        os.close(null)
    except Exception:  # noqa: BLE001 - a stream with no file of its own (a stand-in): nothing more to do
        pass


def read_piped(stdin: Any) -> str:
    """A message piped in on stdin, as UTF-8 whatever the console's code page, with its final line ending left
    out."""
    raw = stdin.buffer.read() if hasattr(stdin, "buffer") else stdin.read()
    text = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else raw
    return text.removeprefix("\ufeff").rstrip("\r\n")


"""`abc -p`: one message to an agent with no screen. The session is opened, the message sent, the run waited for,
the agent's answer printed, and the session closed.

It drives the contract (`contract.py`) directly, as the screen does, and imports no part of the screen, so it runs
in an install without the chat extra. What the screen would ask the user is settled here without asking: every
approval is refused with its first option of kind "deny", and one with no such option stops the turn.

The run is done when the turn the message started has ended, no turn runs and no task runs. A task that ends while
no turn runs may make the agent start a turn of its own a little later (Claude Code does), so the run then waits
`settle` seconds for one before it is done. The answer is the last message the agent wrote in the conversation
since the message was sent; the answers of sub-agents follow it, each under a line saying whose it is.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from dataclasses import dataclass
from typing import Any, TextIO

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

SETTLE_SECONDS = 2.0  # how long a task that ended with no turn running is given to start the agent's own turn
#                        (Claude Code 2.1.341 started it with no measurable gap: the same moment the task ended)
DRAIN_SECONDS = 30.0  # how long the session is given to end once it is closed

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
}

NOTHING_SENT = "nothing was sent: the message was meant for the session that was not found."
TASK_HEADER = "--- Sub-agent {whose} ---"
VERBOSE_WIDTH = 160  # a step line on stderr is cut to this many characters

_END = object()  # the session's events have stopped
_TIMEOUT = object()  # nothing came in the time given
_RUNNING = ("started", "progress")


@dataclass(frozen=True)
class PrintResult:
    """How the run ended: the exit code, and the session it was in (for the reopen line), when one opened."""

    code: int
    session_id: str | None = None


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
) -> PrintResult:
    """Run one message through a session with no screen and print its answer. Never raises for what the session
    does; Ctrl+C (the task cancelled, or KeyboardInterrupt) stops the turn, closes the session and gives 130."""
    run = _PrintRun(orchestrator, options, message, output_format=output_format, verbose=verbose, out=out, err=err,
                    settle=settle, drain=drain)
    return await run.run()


class _PrintRun:
    def __init__(self, orchestrator: Any, options: SessionOptions, message: str, *, output_format: str,
                 verbose: bool, out: TextIO, err: TextIO, settle: float, drain: float) -> None:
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
        self.command_done = False  # a command ended in a Notice or CallFailed
        self.started: set[str] = set()  # turns started since the message was sent
        self.statuses: list[str] = []
        self.usage: dict[str, int] | None = None
        self.texts: list[str] = []  # the agent's messages since the message was sent, in order
        self.open_items: dict[str, int] = {}  # a message still streaming: its item id and its place in `texts`
        self.piece_run: int | None = None  # a run of pieces with no item id: its place in `texts`
        self.task_answers: list[TaskAnswer] = []
        self.task_names: dict[str, tuple[str | None, str | None]] = {}  # a task's name and label, latest known
        self.running: dict[str, str] = {}  # running tasks: id and what to call it
        self.settle_until: float | None = None
        self.waiting_for: frozenset[str] | None = None
        self.refused: list[str] = []
        self.errors: list[str] = []
        self.failed = False  # something other than a turn went wrong
        self.abort = False  # stop waiting and close
        self.stopped_by_user = False
        self.ended: SessionEnded | None = None
        self.events_over = False

    # --- the run ---

    async def run(self) -> PrintResult:
        began = time.monotonic()
        try:
            code = await self._run()
        except (asyncio.CancelledError, KeyboardInterrupt) as exc:
            task = asyncio.current_task()
            if isinstance(exc, asyncio.CancelledError) and task is not None:
                task.uncancel()  # the cancel was Ctrl+C, and is handled here: what follows must still run
            self.stopped_by_user = True
            self._line("stopped (Ctrl+C): the turn is interrupted and the session closed.")
            try:
                await self.orchestrator.interrupt()
            except Exception:  # noqa: BLE001 - the session is closed next whatever happened here
                pass
            code = EXIT_INTERRUPTED
        finally:
            await self._close()
        self._print_output(code, time.monotonic() - began)
        return PrintResult(code, self.ready.session_id if self.ready else None)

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
            return self._fail(NOTHING_SENT)

        if self.ready.history_follows:
            # The one event in the history's place comes before the message goes; a repeated SessionReady before
            # it only updates the facts.
            while True:
                event = await self._next()
                if (code := self._stop_event(event)) is not None:
                    return code
                await self._handle(event)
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
        caps = self.ready.capabilities
        if text.startswith("/"):
            name, argument = split_command(text)
            key = name.lower()
            if key in SCREEN_COMMANDS:
                flag = SCREEN_COMMANDS[key]
                instead = f": give {flag} instead" if flag else " and does nothing in print mode"
                return self._fail(f"/{name} is a command of the chat screen{instead}. Nothing was sent.")
            listed = next((c for c in self.commands if c.name.lower() == key), None)
            if listed is not None and caps.run_command:
                return await self._run_command(listed.name, argument)
            if listed is not None and not caps.slash_passthrough:
                return self._fail(f"this session cannot run /{name} from here. Nothing was sent.")
        self.sent = True
        try:
            await self.orchestrator.send(text)
        except OrchestratorError as exc:
            return self._fail(str(exc))
        return None

    async def _run_command(self, name: str, argument: str) -> int | None:
        """One of the route's own commands (contract rule 12). Only what comes after the call decides its outcome,
        so what was already queued (a reopened session's Notice) is taken first. The TurnStarted of a turn the
        command starts is queued before the call returns, so it comes ahead of any Notice of the command's own."""
        for event in await self._take_queued():
            await self._handle(event)
        self.sent = True
        self.command_pending = True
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
            if self.command_pending:
                self.command_pending, self.command_done = False, True
                self.texts.append(event.text)  # the command's result is its answer
            elif self.verbose:
                self._raw_line(event.text)
        elif isinstance(event, CallFailed):
            if self.command_pending and event.call == "run_command":
                self.command_pending, self.command_done = False, True
                self._fail(event.message)
            elif self.verbose:
                self._raw_line(f"{event.call} failed: {event.message}")

    def _turn_started(self, event: TurnStarted) -> None:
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
        if self.turn == event.turn_id:
            self.turn = None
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
            else:
                self.texts[place] = step.text or ""  # contract rule 4: the whole replaces its pieces
        elif step.kind == "message_delta":
            if step.item_id:
                place = self.open_items.get(step.item_id)
                if place is None:
                    self.texts.append("")
                    place = self.open_items[step.item_id] = len(self.texts) - 1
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

    async def _close(self) -> None:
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
                    break
                await self._handle(event)
        if self.pump is not None:
            self.pump.cancel()
            try:
                await self.pump
            except asyncio.CancelledError:
                pass

    def answer(self) -> str:
        return next((text for text in reversed(self.texts) if text), "")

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
        _write(self.err, f"abc: {text}\n")

    def _raw_line(self, text: str) -> None:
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


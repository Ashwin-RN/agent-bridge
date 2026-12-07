"""The chat screen. It calls an `Orchestrator` and draws the `ChatEvent`s that come back.

Nothing here knows which agent is on the other end: models, efforts, modes, approval answers and
slash commands all arrive as data in the events (see `contract.py`).
"""

from __future__ import annotations

import asyncio
import gc
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.content import Content
from textual.widget import Widget
from textual.widgets import Static

from agent_bridge.chat import theme
from agent_bridge.chat.bottom import (
    ApprovalBox,
    ChoiceBox,
    ChoiceItem,
    MenuItem,
    PromptArea,
    SlashMenu,
    TaskRow,
)
from agent_bridge.chat.contract import (
    Activity,
    ApprovalClosed,
    ApprovalRequested,
    Busy,
    CallFailed,
    Capabilities,
    CommandsChanged,
    OrchestratorError,
    SessionEnded,
    SessionOptions,
    SessionReady,
    SlashCommand,
    StateChanged,
    TaskUpdated,
    TurnEnded,
    TurnStarted,
    Unsupported,
    UsageUpdated,
)
from agent_bridge.chat.history import History, default_history_path
from agent_bridge.chat.transcript import (
    AssistantRow,
    ErrorRow,
    MarkerRow,
    NoticeRow,
    StepRow,
    ThinkingRow,
    Transcript,
    UserRow,
    WelcomeBox,
    short_args,
)
from agent_bridge.stream_events import StreamEvent

CTRL_C_WINDOW = 2.0
FLASH_SECONDS = 2.0

APP_COMMANDS: tuple[MenuItem, ...] = (
    MenuItem("model", "Choose the model"),
    MenuItem("effort", "Choose the reasoning effort"),
    MenuItem("mode", "Choose the permission mode"),
    MenuItem("help", "Shortcuts and commands"),
    MenuItem("clear", "Clear the conversation"),
    MenuItem("exit", "Leave abc"),
)

HELP_TEXT = """Shortcuts
  enter send · shift+enter, ctrl+j or \\ then enter: new line
  up/down on the first or last line: history
  esc: close a menu, or interrupt the agent
  shift+tab or alt+m: next permission mode · alt+p: model
  ctrl+o: expand or collapse tool output · ctrl+end: newest text
  pageup/pagedown or the mouse wheel: scroll
  ctrl+c: copy the selection, or twice to exit
Commands
  /model /effort /mode /help /clear /exit, and the agent's own commands"""


class ChatApp(App[int]):
    CSS = theme.CSS
    TITLE = "abc"
    ENABLE_COMMAND_PALETTE = False

    BINDINGS = [
        Binding("escape", "escape", show=False, priority=True),
        Binding("shift+tab", "cycle_mode", show=False, priority=True),
        Binding("alt+m", "cycle_mode", show=False, priority=True),
        Binding("alt+p", "model_picker", show=False, priority=True),
        Binding("ctrl+c", "ctrl_c", show=False, priority=True),
        Binding("ctrl+o", "toggle_expand", show=False, priority=True),
        Binding("ctrl+end", "jump_end", show=False, priority=True),
        Binding("pageup", "page(-1)", show=False, priority=True),
        Binding("pagedown", "page(1)", show=False, priority=True),
    ]

    def __init__(
        self,
        orchestrator: Any,
        options: SessionOptions,
        *,
        history_path: Path | None | str = "default",
        clock: Callable[[], float] = time.monotonic,
        ansi_color: bool = True,
        tick: float = 0.12,
    ) -> None:
        super().__init__(ansi_color=ansi_color)
        self.orchestrator = orchestrator
        self.options = options
        self.clock = clock
        self.tick = tick
        self.history = History(default_history_path() if history_path == "default" else history_path)  # type: ignore[arg-type]
        self._history_pos: int | None = None
        self._history_draft = ""
        # session facts
        self.ready: SessionReady | None = None
        self.capabilities = Capabilities()
        self.model: str | None = options.model
        self.effort: str | None = options.effort
        self.mode: str | None = options.mode
        self.agent_commands: tuple[SlashCommand, ...] = ()
        self.context_left: int | None = None
        self.ended = False
        # turn state
        self.busy = False
        self.turn_id: str | None = None
        self.turn_started_at = 0.0
        self.queue: list[str] = []
        self.items: dict[str, Widget] = {}
        self.open_steps: list[StepRow] = []
        self.open_texts: list[AssistantRow] = []
        self._loose_text: AssistantRow | None = None
        self._loose_thinking: ThinkingRow | None = None
        self.approvals: list[ApprovalRequested] = []
        self.expanded = False
        self.tasks: dict[str, TaskRow] = {}
        self._frame = 0
        self._last_ctrl_c: float | None = None
        self._flash_text = ""
        self._flash_until = 0.0
        self._orchestrator_closed = False
        self._quitting = False
        self.event_errors = 0
        self._usage_refresh_ok = True

    # --- layout ---

    def compose(self) -> ComposeResult:
        self.transcript = Transcript(id="transcript")
        self.working = Static(id="working")
        self.queued = Static(id="queued")
        self.menu = SlashMenu(id="menu")
        self.prompt = PromptArea(
            id="prompt",
            on_up=self._prompt_up,
            on_down=self._prompt_down,
            on_enter=self._prompt_enter,
            on_tab=self._prompt_tab,
        )
        self.choice = ChoiceBox(id="choice")
        self.approval = ApprovalBox(id="approval")
        self.footer_left = Static(classes="left")
        self.footer_right = Static(classes="right")
        self.task_list = Vertical(id="tasks")
        yield self.transcript
        with Vertical(id="bottom"):
            yield self.working
            yield self.queued
            yield self.menu
            yield self.approval
            yield self.choice
            with Horizontal(id="prompt-box"):
                yield Static(Content("> "), classes="caret")
                yield self.prompt
            with Horizontal(id="footer"):
                yield self.footer_left
                yield self.footer_right
            yield self.task_list

    async def on_mount(self) -> None:
        self.welcome = WelcomeBox()
        await self.transcript.add_row(self.welcome)
        self.welcome.show(self._welcome_facts())
        self.transcript.anchor()
        self.prompt.focus()
        self._draw_footer()
        self.set_interval(self.tick, self._ev_tick)
        self.run_worker(self._run_session(), group="session", exit_on_error=False)

    def _welcome_facts(self) -> dict[str, str]:
        ready = self.ready
        name = (ready.orchestrator if ready else "") or getattr(self.orchestrator, "name", "")
        if ready and ready.version:
            name = f"{name} {ready.version}"
        return {
            "orchestrator": name,
            "model": self._model_label() or "",
            "cwd": (ready.cwd if ready else "") or self.options.cwd,
        }

    # --- the session ---

    async def _run_session(self) -> None:
        try:
            await self.orchestrator.start(self.options)
        except Exception as exc:  # noqa: BLE001 - every failure is shown, none ends the app
            await self.show_error(f"Could not start the session: {exc}")
        try:
            async for event in self.orchestrator.events():
                if self._quitting:
                    break
                try:
                    await self.handle_event(event)
                except Exception as exc:  # noqa: BLE001
                    self.event_errors += 1
                    await self.show_error(f"Could not show an event ({type(event).__name__}): {exc}")
        except Exception as exc:  # noqa: BLE001
            await self.show_error(f"The session's events stopped: {exc}")

    async def handle_event(self, event: Any) -> None:
        if isinstance(event, SessionReady):
            self._ev_ready(event)
        elif isinstance(event, TurnStarted):
            await self._ev_turn_started(event)
        elif isinstance(event, Activity):
            await self._ev_activity(event.event)
        elif isinstance(event, ApprovalRequested):
            self._ev_approval(event)
        elif isinstance(event, ApprovalClosed):
            self._ev_approval_closed(event.request_id)
        elif isinstance(event, TaskUpdated):
            await self._ev_task(event)
        elif isinstance(event, UsageUpdated):
            self._ev_usage(event)
        elif isinstance(event, StateChanged):
            self._ev_state(event)
        elif isinstance(event, CommandsChanged):
            self.agent_commands = tuple(event.slash_commands)
            self._refresh_menu()
        elif isinstance(event, CallFailed):
            await self._ev_call_failed(event)
        elif isinstance(event, TurnEnded):
            await self._ev_turn_ended(event)
        elif isinstance(event, SessionEnded):
            await self._ev_session_ended(event)
        else:
            await self.add_row(NoticeRow(f"Unknown event {type(event).__name__}"))

    def _ev_ready(self, ready: SessionReady) -> None:
        self.ready = ready
        self.capabilities = ready.capabilities
        self.model, self.effort, self.mode = ready.model, ready.effort, ready.mode
        self.agent_commands = tuple(ready.slash_commands)
        self.welcome.show(self._welcome_facts())
        self._draw_footer()

    async def _ev_turn_started(self, event: TurnStarted) -> None:
        self.busy = True
        self.turn_id = event.turn_id
        self.turn_started_at = self.clock()
        if event.origin == "agent":
            await self.add_row(MarkerRow(f"{theme.MARKER} The agent started this turn on its own"))
        self._draw_working()

    async def _ev_turn_ended(self, event: TurnEnded) -> None:
        for row in self.open_texts:
            await row.finish()
        self.open_texts.clear()
        reason = "Interrupted" if event.status == "interrupted" else "No result"
        for step in self.open_steps:
            step.close(reason)
        self.open_steps.clear()
        self._loose_text = self._loose_thinking = None
        if event.status == "failed":
            await self.add_row(ErrorRow(event.error or "The turn failed."))
        elif event.status == "interrupted":
            await self.add_row(NoticeRow("Interrupted · tell the agent what to do instead"))
        self.busy = False
        self.turn_id = None
        self._draw_working()
        if self.capabilities.context_meter and self._usage_refresh_ok:
            self.run_worker(self._auto_refresh_usage(), group="calls", exit_on_error=False)
        await self._send_queued()

    async def _auto_refresh_usage(self) -> None:
        """The refresh after every turn. A route that only pushes usage says so once, quietly."""
        try:
            await self.orchestrator.refresh_usage()
        except Unsupported:
            self._usage_refresh_ok = False
        except OrchestratorError as exc:
            await self.show_error(str(exc))
        except Exception as exc:  # noqa: BLE001
            await self.show_error(f"refresh_usage failed: {exc}")

    async def _ev_call_failed(self, event: CallFailed) -> None:
        if event.call == "refresh_usage":
            if not self._usage_refresh_ok:
                return
            self._usage_refresh_ok = False  # asked after every turn: say it once, then stop asking
        await self.show_error(event.message)

    async def _ev_session_ended(self, event: SessionEnded) -> None:
        self.ended = True
        self.busy = False
        self._draw_working()
        for step in self.open_steps:
            step.close("Session ended")
        self.open_steps.clear()
        for request in list(self.approvals):
            self._ev_approval_closed(request.request_id)
        text = f"Session ended ({event.reason}"
        if event.exit_code is not None:
            text += f", exit code {event.exit_code}"
        text += ")"
        if event.error:
            text += f": {event.error}"
        if event.reason in ("closed", "exited") and not event.error and event.exit_code in (None, 0):
            await self.add_row(NoticeRow(text))
        else:
            await self.add_row(ErrorRow(text))

    # --- activity ---

    async def _place(self, row: Widget, parent_id: str | None) -> Widget:
        parent = self.items.get(parent_id) if parent_id else None
        if isinstance(parent, StepRow):
            row.add_class("nested")
            await parent.kids.mount(row)
            return row
        return await self.add_row(row)

    async def add_row(self, row: Widget) -> Widget:
        return await self.transcript.add_row(row)

    async def _ev_activity(self, ev: StreamEvent) -> None:
        kind = ev.kind
        # Contract rule 4: a run of pieces with no item_id is over when anything else arrives.
        if self._loose_text is not None and kind not in ("message_delta", "message"):
            row, self._loose_text = self._loose_text, None
            await row.finish()
            if row in self.open_texts:
                self.open_texts.remove(row)
        if self._loose_thinking is not None and kind not in ("thinking_delta", "thinking"):
            self._loose_thinking = None
        if kind in ("message_delta", "message"):
            row = self._find_text(ev.item_id)
            if row is None:
                whole = kind == "message"
                row = AssistantRow(ev.item_id, text=(ev.text or "") if whole else "")
                await self._place(row, ev.parent_id)
                if ev.item_id:
                    self.items[ev.item_id] = row
                if whole:
                    return
                self.open_texts.append(row)
            if kind == "message_delta":
                if ev.item_id is None:
                    self._loose_text = row
                await row.add(ev.text or "")
            else:
                await row.replace(ev.text or "")
                if row in self.open_texts:
                    self.open_texts.remove(row)
                if ev.item_id is None:
                    self._loose_text = None
        elif kind in ("thinking_delta", "thinking"):
            thinking = self.items.get(ev.item_id) if ev.item_id else self._loose_thinking
            if not isinstance(thinking, ThinkingRow):
                thinking = ThinkingRow(ev.item_id, expanded=self.expanded)
                await self._place(thinking, ev.parent_id)
                if ev.item_id:
                    self.items[ev.item_id] = thinking
            if kind == "thinking_delta":
                if ev.item_id is None:
                    self._loose_thinking = thinking
                thinking.add(ev.text or "")
            else:
                thinking.replace(ev.text or "")
                if ev.item_id is None:
                    self._loose_thinking = None
        elif kind in ("tool_call", "command"):
            name = ev.tool or ("Shell" if kind == "command" else "Tool")
            args = ev.text if kind == "command" and ev.text else short_args(ev.input, self._cwd())
            existing = self.items.get(ev.item_id) if ev.item_id else None
            if isinstance(existing, StepRow):
                return  # a route may report the same call twice (started, then updated)
            step = StepRow(ev.item_id, name, short_args(args, self._cwd()) if kind == "command" else args,
                           call_input=ev.input, expanded=self.expanded)
            await self._place(step, ev.parent_id)
            if ev.item_id:
                self.items[ev.item_id] = step
            self.open_steps.append(step)
        elif kind in ("tool_result", "command_result"):
            step = self._step_for(ev)
            if step is None:
                name = ev.tool or ("Shell" if kind == "command_result" else "Tool")
                step = StepRow(ev.item_id, name, short_args(ev.text or ev.input, self._cwd()),
                               call_input=ev.input, expanded=self.expanded)
                await self._place(step, ev.parent_id)
            status = (ev.status or "").lower()
            failed = status in ("error", "failed", "declined") or (ev.exit_code not in (None, 0))
            step.finish(ev.output, failed=failed, exit_code=ev.exit_code)
            self._settle(step)
        elif kind == "file_edit":
            step = self._step_for(ev)
            if step is None:
                step = StepRow(ev.item_id, "Update", ev.path or "", call_input=ev.input, expanded=self.expanded)
                await self._place(step, ev.parent_id)
                if ev.item_id:
                    self.items[ev.item_id] = step
            step.edited(ev.path, ev.text, ev.status, self._cwd())
            self._settle(step)
        elif kind == "error":
            await self._place(ErrorRow(ev.text or "Error"), ev.parent_id)
        elif kind in ("session", "usage", "done"):
            return
        elif kind == "notice":
            if ev.text:
                await self._place(NoticeRow(ev.text), ev.parent_id)
        else:
            await self._place(NoticeRow(f"{kind}: {ev.text or ''}".rstrip(": ")), ev.parent_id)

    def _find_text(self, item_id: str | None) -> AssistantRow | None:
        if item_id is None:
            return self._loose_text
        row = self.items.get(item_id)
        return row if isinstance(row, AssistantRow) else None

    def _step_for(self, ev: StreamEvent) -> StepRow | None:
        row = self.items.get(ev.item_id) if ev.item_id else None
        return row if isinstance(row, StepRow) else None

    def _settle(self, step: StepRow) -> None:
        if step in self.open_steps:
            self.open_steps.remove(step)

    def _cwd(self) -> str:
        return (self.ready.cwd if self.ready else "") or self.options.cwd

    # --- approvals ---

    def _ev_approval(self, request: ApprovalRequested) -> None:
        self.approvals.append(request)
        if not self.approval.is_open:
            self._show_approval(request)

    def _show_approval(self, request: ApprovalRequested) -> None:
        self.menu.close()
        self.choice.close()
        self._set_prompt_visible(False)
        self.approval.open(request)

    def _ev_approval_closed(self, request_id: str) -> None:
        self.approvals = [r for r in self.approvals if r.request_id != request_id]
        shown = self.approval.request
        if shown is not None and shown.request_id == request_id:
            self.approval.close()
            if self.approvals:
                self._show_approval(self.approvals[0])
            else:
                self._restore_prompt()

    def on_approval_box_answered(self, event: ApprovalBox.Answered) -> None:
        request = event.request
        self._ev_approval_closed(request.request_id)
        extra = {"answers": event.answers} if event.answers is not None else {}
        self._call(self.orchestrator.answer, request.request_id, event.option.id,
                   edited_input=event.edited_input, message=event.message, **extra)

    # --- tasks, usage, state ---

    async def _ev_task(self, event: TaskUpdated) -> None:
        row = self.tasks.get(event.task_id)
        now = self.clock()
        if row is None:
            colour = theme.TASK_COLOURS[len(self.tasks) % len(theme.TASK_COLOURS)]
            row = TaskRow(event.task_id, colour, now)
            self.tasks[event.task_id] = row
            await self.task_list.mount(row)
        row.state = event.state
        if event.label:
            row.label = event.label
        if event.backend:
            row.backend = event.backend
        if event.detail:
            row.detail = event.detail
        if not row.running and row.ended is None:
            row.ended = now
        row.draw(now)

    def _ev_usage(self, event: UsageUpdated) -> None:
        if event.context_used is not None and event.context_size:
            used = event.context_used * 100 / event.context_size
            self.context_left = max(0, min(100, round(100 - used)))
        self._draw_footer()

    def _ev_state(self, event: StateChanged) -> None:
        if event.model is not None:
            self.model = event.model
        if event.effort is not None:
            self.effort = event.effort
        if event.mode is not None:
            self.mode = event.mode
        self.welcome.show(self._welcome_facts())
        self._draw_footer()

    # --- footer, working line, queue ---

    def _model_label(self) -> str | None:
        for choice in self.capabilities.models:
            if choice.id == self.model:
                return choice.label
        return self.model

    def mode_style(self) -> tuple[str, str]:
        """(style key, label) of the current mode."""
        modes = self.capabilities.modes
        for index, choice in enumerate(modes):
            if choice.id == self.mode:
                style = theme.mode_style(choice.id, choice.label, is_first=index == 0,
                                         plan_mode_id=self.capabilities.plan_mode_id)
                return style, choice.label
        if self.mode is None:
            return theme.MODE_DEFAULT, ""
        style = theme.mode_style(self.mode, self.mode, is_first=False, plan_mode_id=self.capabilities.plan_mode_id)
        return style, self.mode

    def mode_hint(self) -> Content:
        style, label = self.mode_style()
        colour = theme.MODE_COLOURS[style]
        if style == theme.MODE_DEFAULT:
            text = "? for shortcuts"
            if label and label.lower() != "default":
                text += f" · {label}"
            return Content.styled(text, theme.DIM)
        if style == theme.MODE_PLAN:
            return Content.styled(f"{theme.PLAN_ICON} plan mode on (shift+tab to cycle)", colour)
        return Content.styled(f"{theme.FAST_ICON} {label.lower()} on (shift+tab to cycle)", colour)

    def _draw_footer(self) -> None:
        if self._flash_text and self.clock() < self._flash_until:
            self.footer_left.update(Content.styled(self._flash_text, theme.DIM))
        else:
            self._flash_text = ""
            self.footer_left.update(self.mode_hint())
        parts = [part for part in (self._model_label(), self.effort) if part]
        if self.context_left is not None:
            parts.append(f"{self.context_left}% context left")
        self.footer_right.update(Content(" · ".join(parts)))
        box = self.query_one("#prompt-box")
        style, _ = self.mode_style()
        for key in (theme.MODE_PLAN, theme.MODE_ACCEPT, theme.MODE_BYPASS):
            box.set_class(style == key, f"mode-{key}")

    def flash(self, text: str) -> None:
        self._flash_text = text
        self._flash_until = self.clock() + FLASH_SECONDS
        self._draw_footer()

    def _draw_working(self) -> None:
        self.working.set_class(self.busy, "on")
        if not self.busy:
            return
        elapsed = max(0, int(self.clock() - self.turn_started_at))
        glyph = theme.WORKING_FRAMES[self._frame % len(theme.WORKING_FRAMES)]
        self.working.update(Content.assemble((f"{glyph} ", theme.BRAND), "Working… ",
                                             (f"({elapsed}s · esc to interrupt)", theme.DIM)))

    def _draw_queue(self) -> None:
        self.queued.set_class(bool(self.queue), "on")
        lines = [f"> {' '.join(text.split())}" for text in self.queue]
        self.queued.update(Content("\n".join(lines)))

    def _ev_tick(self) -> None:
        self._frame += 1
        if self.busy:
            self._draw_working()
        now = self.clock()
        for row in self.tasks.values():
            if row.running:
                row.draw(now)
        if self._flash_text and now >= self._flash_until:
            self._draw_footer()

    # --- sending ---

    def on_prompt_area_submitted(self, event: PromptArea.Submitted) -> None:
        text = event.text
        if not text.strip():
            return
        self.prompt.set_text("")
        self.menu.close()
        self._history_pos = None
        self.history.add(text)
        self.run_worker(self.submit(text), group="submit", exit_on_error=False)

    async def submit(self, text: str) -> None:
        if text.startswith("/") and await self.run_slash(text):
            return
        if self.ended:
            await self.show_error("The session has ended.")
            return
        if self.busy:
            self.queue.append(text)
            self._draw_queue()
            return
        await self._send(text)

    async def _send(self, text: str) -> None:
        row = UserRow(text)
        await self.add_row(row)
        self.transcript.follow()
        self.busy = True
        self.turn_started_at = self.clock()
        self._draw_working()
        try:
            await self.orchestrator.send(text)
        except Busy:
            await row.remove()
            self.queue.insert(0, text)
            self._draw_queue()
        except OrchestratorError as exc:
            self.busy = False
            self._draw_working()
            await self.show_error(str(exc))
        except Exception as exc:  # noqa: BLE001
            self.busy = False
            self._draw_working()
            await self.show_error(f"Could not send: {exc}")

    async def _send_queued(self) -> None:
        if not self.queue or self.busy or self.ended:
            return
        text = self.queue.pop(0)
        self._draw_queue()
        await self._send(text)

    async def show_error(self, text: str) -> None:
        try:
            await self.add_row(ErrorRow(text))
        except Exception:  # noqa: BLE001 - the app is closing
            pass

    def _call(self, method: Callable[..., Awaitable[Any]], *args: Any, **kwargs: Any) -> None:
        async def run() -> None:
            try:
                await method(*args, **kwargs)
            except OrchestratorError as exc:
                await self.show_error(str(exc))
            except Exception as exc:  # noqa: BLE001
                await self.show_error(f"{getattr(method, '__name__', 'call')} failed: {exc}")

        self.run_worker(run(), group="calls", exit_on_error=False)

    # --- slash commands ---

    def menu_items(self, typed: str) -> list[MenuItem]:
        names = {item.name for item in APP_COMMANDS}
        items = list(APP_COMMANDS)
        for command in self.agent_commands:
            if command.name not in names:
                names.add(command.name)
                items.append(MenuItem(command.name, command.description, command.source or "agent"))
        query = typed.lower()
        first = [item for item in items if item.name.lower().startswith(query)]
        rest = [item for item in items if query in item.name.lower() and item not in first]
        return first + rest

    def on_text_area_changed(self, event: PromptArea.Changed) -> None:
        if event.text_area is self.prompt:
            self._refresh_menu()

    def _refresh_menu(self) -> None:
        text = self.prompt.text
        if text.startswith("/") and not any(ch.isspace() for ch in text) and self.prompt.display:
            self.menu.show_items(self.menu_items(text[1:]))
        else:
            self.menu.close()

    async def run_slash(self, text: str) -> bool:
        """Run an app command. False means the text goes to the agent as a message."""
        name, _, rest = text[1:].partition(" ")
        name, arg = name.strip().lower(), rest.strip()
        caps = self.capabilities
        if name == "model":
            if arg:
                await self._set_model(arg)
            else:
                self.action_model_picker()
            return True
        if name == "effort":
            if arg:
                await self._set_effort(arg)
            else:
                self.open_effort_picker()
            return True
        if name == "mode":
            if arg:
                await self._set_mode(arg)
            else:
                self.open_mode_picker()
            return True
        if name == "help":
            await self.add_row(NoticeRow(HELP_TEXT))
            return True
        if name == "exit":
            await self.action_quit()
            return True
        if name == "clear":
            await self.transcript.clear_rows(keep=None)
            self.items.clear()
            self.welcome = WelcomeBox()
            await self.transcript.add_row(self.welcome)
            self.welcome.show(self._welcome_facts())
            if caps.slash_passthrough and not self.ended:
                if self.busy:
                    self.queue.append(text)
                    self._draw_queue()
                else:
                    await self._send_quiet(text)
            return True
        known = any(command.name.lower() == name for command in self.agent_commands)
        if known and not caps.slash_passthrough:
            await self.show_error(f"This session cannot run /{name} from here.")
            return True
        return False

    async def _send_quiet(self, text: str) -> None:
        """Send without a user row (a command whose effect is already on screen)."""
        self.busy = True
        self.turn_started_at = self.clock()
        self._draw_working()
        try:
            await self.orchestrator.send(text)
        except OrchestratorError as exc:
            self.busy = False
            self._draw_working()
            await self.show_error(str(exc))

    # --- pickers ---

    def _efforts(self) -> tuple[str, ...]:
        for choice in self.capabilities.models:
            if choice.id == self.model and choice.efforts:
                return choice.efforts
        return self.capabilities.efforts

    def action_model_picker(self) -> None:
        caps = self.capabilities
        if not caps.models:
            self.flash("This session lists no models to pick from")
            return
        items = [ChoiceItem(m.id, m.label, m.description) for m in caps.models]
        note = "" if caps.switch_model else "This session cannot switch models"
        self._open_choice("model", "Select model", items, self.model, caps.switch_model, note)

    def open_effort_picker(self) -> None:
        efforts = self._efforts()
        if not efforts:
            self.flash("This model has no effort levels")
            return
        items = [ChoiceItem(e, e) for e in efforts]
        note = "" if self.capabilities.switch_effort else "This session cannot switch effort"
        self._open_choice("effort", "Select effort", items, self.effort, self.capabilities.switch_effort, note)

    def open_mode_picker(self) -> None:
        modes = self.capabilities.modes
        if not modes:
            self.flash("This session has no permission modes")
            return
        items = [ChoiceItem(m.id, m.label, m.description) for m in modes]
        note = "" if self.capabilities.switch_mode else "This session cannot switch mode"
        self._open_choice("mode", "Select permission mode", items, self.mode, self.capabilities.switch_mode, note)

    def _open_choice(self, purpose: str, title: str, items: list[ChoiceItem], current: str | None,
                     enabled: bool, note: str) -> None:
        if self.approval.is_open:
            return
        self.menu.close()
        self._set_prompt_visible(False)
        self.choice.open(purpose, title, items, current, enabled=enabled, note=note)

    async def on_choice_box_picked(self, event: ChoiceBox.Picked) -> None:
        self.choice.close()
        self._restore_prompt()
        if event.purpose == "model":
            await self._set_model(event.item.id)
        elif event.purpose == "effort":
            await self._set_effort(event.item.id)
        elif event.purpose == "mode":
            await self._set_mode(event.item.id)

    async def _set_model(self, model: str) -> None:
        if not self.capabilities.switch_model:
            await self.show_error("This session cannot switch models.")
            return
        self._call(self.orchestrator.set_model, model, None)

    async def _set_effort(self, effort: str) -> None:
        if not self.capabilities.switch_effort:
            await self.show_error("This session cannot switch effort.")
            return
        self._call(self.orchestrator.set_effort, effort)

    async def _set_mode(self, mode: str) -> None:
        if not self.capabilities.switch_mode:
            await self.show_error("This session cannot switch mode.")
            return
        self._call(self.orchestrator.set_mode, mode)

    def _set_prompt_visible(self, visible: bool) -> None:
        self.query_one("#prompt-box").set_class(not visible, "hidden")
        self.prompt.display = visible

    def _restore_prompt(self) -> None:
        if self.approval.is_open or self.choice.is_open:
            return
        self._set_prompt_visible(True)
        self.prompt.focus()

    # --- prompt hooks ---

    def _prompt_up(self) -> bool:
        if self.menu.is_open:
            self.menu.move(-1)
            return True
        entries = self.history.entries
        if not entries:
            return False
        if self._history_pos is None:
            self._history_draft = self.prompt.text
            self._history_pos = len(entries)
        if self._history_pos == 0:
            return True
        self._history_pos -= 1
        self.prompt.set_text(entries[self._history_pos])
        self.prompt.move_cursor((0, len(self.prompt.document[0])))
        return True

    def _prompt_down(self) -> bool:
        if self.menu.is_open:
            self.menu.move(1)
            return True
        if self._history_pos is None:
            return False
        entries = self.history.entries
        self._history_pos += 1
        if self._history_pos >= len(entries):
            self._history_pos = None
            self.prompt.set_text(self._history_draft)
        else:
            self.prompt.set_text(entries[self._history_pos])
        return True

    def _prompt_enter(self) -> bool:
        if not self.menu.is_open or self.menu.current is None:
            return False
        item = self.menu.current
        self.menu.close()
        self.prompt.set_text("")
        self.history.add(f"/{item.name}")
        self.run_worker(self.submit(f"/{item.name}"), group="submit", exit_on_error=False)
        return True

    def _prompt_tab(self) -> bool:
        if not self.menu.is_open or self.menu.current is None:
            return False
        self.prompt.set_text(f"/{self.menu.current.name} ")
        return True

    # --- keys ---

    async def action_escape(self) -> None:
        if self.menu.is_open:
            self.menu.close()
            return
        if self.choice.is_open:
            self.choice.close()
            self._restore_prompt()
            return
        if self.approval.is_open:
            if self.approval.stage in ApprovalBox.SUB_STAGES:
                self.approval.back_to_options()
                return
            deny = self.approval.deny_option()
            request = self.approval.request
            if deny is not None and request is not None:
                self._ev_approval_closed(request.request_id)
                self._call(self.orchestrator.answer, request.request_id, deny.id, edited_input=None, message=None)
                return
        if self.busy and self.capabilities.interrupt:
            self.run_worker(self._interrupt(), group="calls", exit_on_error=False)

    async def _interrupt(self) -> None:
        try:
            await self.orchestrator.interrupt()
        except Exception as exc:  # noqa: BLE001
            await self.show_error(str(exc) if isinstance(exc, OrchestratorError) else f"interrupt failed: {exc}")
        # Contract rule 2: the turn's TurnStarted was queued before send() returned, so its TurnEnded
        # always follows an interrupt. Nothing is cleared here.

    async def action_cycle_mode(self) -> None:
        modes = self.capabilities.modes
        if not modes:
            self.flash("This session has no permission modes")
            return
        if not self.capabilities.switch_mode or len(modes) < 2:
            self.flash("This session cannot switch mode")
            return
        ids = [m.id for m in modes]
        index = ids.index(self.mode) if self.mode in ids else -1
        self._call(self.orchestrator.set_mode, ids[(index + 1) % len(ids)])

    def action_toggle_expand(self) -> None:
        self.expanded = not self.expanded
        for row in self.transcript.query("StepRow, ThinkingRow"):
            row.set_expanded(self.expanded)  # type: ignore[attr-defined]
        self.transcript.schedule_freeze()

    def action_jump_end(self) -> None:
        self.transcript.follow()
        self.transcript.schedule_freeze()

    def action_page(self, direction: int) -> None:
        if direction > 0:
            self.transcript.scroll_page_down(animate=False)
        else:
            self.transcript.scroll_page_up(animate=False)

    async def action_ctrl_c(self) -> None:
        selected = self.screen.get_selected_text()
        if selected:
            self.copy_to_clipboard(selected)
            self.screen.clear_selection()
            self.flash("Copied to clipboard")
            return
        now = self.clock()
        if self._last_ctrl_c is not None and now - self._last_ctrl_c <= CTRL_C_WINDOW:
            await self.action_quit()
            return
        self._last_ctrl_c = now
        self._flash_text = "Press Ctrl+C again to exit"
        self._flash_until = now + CTRL_C_WINDOW
        self._draw_footer()

    async def close_orchestrator(self) -> None:
        if self._orchestrator_closed:
            return
        self._orchestrator_closed = True
        try:
            await asyncio.wait_for(self.orchestrator.close(), timeout=10)
        except Exception:  # noqa: BLE001 - leaving anyway
            pass

    async def action_quit(self) -> None:
        self._quitting = True
        self.workers.cancel_group(self, "session")  # no more drawing: the screen is going away
        await self.close_orchestrator()
        self.exit(0)

    async def on_unmount(self) -> None:
        await self.close_orchestrator()
        gc.unfreeze()  # the transcript's settled objects (see transcript.settle_memory) may be freed now

"""Stream events drawn as transcript rows.

One painter per transcript: the conversation has one, and an open sub-agent view has its own, so the
two never share a row, an open step or a run of text.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable

from textual.widget import Widget

from agent_bridge.chat.transcript import (
    AssistantRow,
    ErrorRow,
    FoldRow,
    NoticeRow,
    StepRow,
    TranscriptBlock,
    ThinkingRow,
    Transcript,
    short_args,
)
from agent_bridge.stream_events import StreamEvent


BATCH_STEP = 200  # rows mounted in one go when many arrive together
BATCH_BREATH = 0.02  # seconds given back to the screen between two such steps


class ActivityPainter:
    def __init__(self, *, cwd: Callable[[], str], expanded: Callable[[], bool], folds: bool = False) -> None:
        self.transcript: Transcript  # set by the owner once the widget exists
        self._cwd = cwd
        self._expanded = expanded
        self._folds = folds  # finished reads, searches and commands go into one line each time the agent moves on
        self._run: list[StepRow] = []  # those since it last did anything else
        self.items: dict[str, Widget] = {}
        self.open_steps: list[StepRow] = []
        self.open_texts: list[AssistantRow] = []
        self.loose_text: AssistantRow | None = None
        self.loose_thinking: ThinkingRow | None = None
        self._batch: list[Widget] | None = None  # rows built but not yet on screen (see begin_batch)
        self._batch_nested: list[tuple[StepRow, Widget]] = []

    # --- many rows at once ---

    def begin_batch(self) -> None:
        """Until `end_batch`, rows are built without going on screen: a long transcript is then
        mounted in a few steps instead of one layout per row."""
        if self._batch is None:
            self._batch = []

    async def end_batch(self) -> None:
        batch, nested = self._batch, self._batch_nested
        self._batch, self._batch_nested = None, []
        # In steps, with a breath between them: the screen stays live, and the transcript sets
        # aside the blocks that have scrolled far away before the next step is laid out.
        for start in range(0, len(batch or ()), BATCH_STEP):
            await self.transcript.add_rows(batch[start:start + BATCH_STEP])
            if start + BATCH_STEP < len(batch):
                await asyncio.sleep(BATCH_BREATH)
        for parent, row in nested:  # a sub-agent's own sub-agent: its rows go under their step
            await parent.kids.mount(row)

    def _in_batch(self, row: Widget) -> bool:
        return self._batch is not None and not row.is_attached

    async def close_open(self, reason: str) -> None:
        """Nothing more is coming for what is still open: finish the texts, close the steps."""
        for row in self.open_texts:
            await row.finish()
        self.open_texts.clear()
        for step in self.open_steps:
            step.close(reason)
        self.open_steps.clear()
        await self._fold()
        self.loose_text = self.loose_thinking = None

    async def end_texts(self) -> None:
        """A steered message reached the agent (contract rule 4): every text still streaming is finished with
        what it has, so what the agent writes next starts a new row under the message. Steps stay open."""
        for row in self.open_texts:
            await row.finish()
        self.open_texts.clear()
        self.loose_text = self.loose_thinking = None

    async def place(self, row: Widget, parent_id: str | None) -> Widget:
        parent = self.items.get(parent_id) if parent_id else None
        if isinstance(parent, StepRow):
            row.add_class("nested")
            if self._batch is not None and not parent.is_attached:
                self._batch_nested.append((parent, row))
            else:
                await parent.kids.mount(row)
            return row
        if isinstance(row, StepRow) and FoldRow.kind_of(row) is not None:
            self._run.append(row)
        elif not isinstance(row, ThinkingRow):
            await self._fold()
        return await self.add_row(row)

    async def _fold(self) -> None:
        """Puts the run of reads, searches and commands that has ended under one line a group. One that failed or never
        ended stays in sight and parts the groups; with Ctrl+O on, the steps show and the line does not."""
        run, self._run = self._run, []
        if not self._folds:
            return
        groups: list[list[StepRow]] = [[]]
        for step in run:
            if step.state == "ok" and not len(step.kids.children):
                groups[-1].append(step)
            elif groups[-1]:
                groups.append([])
        for steps in filter(None, groups):
            fold = FoldRow(steps, expanded=self._expanded())
            if self._batch is not None and steps[0] in self._batch:
                self._batch.insert(self._batch.index(steps[0]), fold)
            elif steps[0].parent is not None:
                block = steps[0].parent
                await block.mount(fold, before=steps[0])  # type: ignore[union-attr]
                if isinstance(block, TranscriptBlock):
                    self.transcript.row_count += 1
                    if block.frozen:  # its height was set with the steps in sight: it takes its new one
                        block.thaw()
                        self.transcript.schedule_freeze()

    async def add_row(self, row: Widget) -> Widget:
        if self._batch is not None:
            self._batch.append(row)
            return row
        return await self.transcript.add_row(row)

    async def paint(self, ev: StreamEvent) -> None:
        kind = ev.kind
        # Contract rule 4: a run of pieces with no item_id is over when anything else arrives.
        if self.loose_text is not None and kind not in ("message_delta", "message"):
            row, self.loose_text = self.loose_text, None
            await row.finish()
            if row in self.open_texts:
                self.open_texts.remove(row)
        if self.loose_thinking is not None and kind not in ("thinking_delta", "thinking"):
            self.loose_thinking = None
        if kind in ("message_delta", "message"):
            row = self.find_text(ev.item_id)
            if row is None:
                whole = kind == "message"
                built = whole or self._batch is not None  # in a batch the row is made with its text
                row = AssistantRow(ev.item_id, text=(ev.text or "") if built else "")
                await self.place(row, ev.parent_id)
                if ev.item_id:
                    self.items[ev.item_id] = row
                if whole:
                    return
                self.open_texts.append(row)
                if built:
                    if ev.item_id is None:
                        self.loose_text = row
                    return
            if self._in_batch(row):  # more for a row that is not on screen yet
                row.set_text_unmounted((ev.text or "") if kind == "message" else row.text + (ev.text or ""))
                if kind == "message":
                    if row in self.open_texts:
                        self.open_texts.remove(row)
                    if ev.item_id is None:
                        self.loose_text = None
                elif ev.item_id is None:
                    self.loose_text = row
                return
            if kind == "message_delta":
                if ev.item_id is None:
                    self.loose_text = row
                await row.add(ev.text or "")
            else:
                await row.replace(ev.text or "")
                if row in self.open_texts:
                    self.open_texts.remove(row)
                if ev.item_id is None:
                    self.loose_text = None
        elif kind in ("thinking_delta", "thinking"):
            thinking = self.items.get(ev.item_id) if ev.item_id else self.loose_thinking
            if not isinstance(thinking, ThinkingRow):
                thinking = ThinkingRow(ev.item_id, expanded=self._expanded())
                await self.place(thinking, ev.parent_id)
                if ev.item_id:
                    self.items[ev.item_id] = thinking
            if kind == "thinking_delta":
                if ev.item_id is None:
                    self.loose_thinking = thinking
                thinking.add(ev.text or "")
            else:
                thinking.replace(ev.text or "")
                if ev.item_id is None:
                    self.loose_thinking = None
        elif kind in ("tool_call", "command"):
            name = ev.tool or ("Shell" if kind == "command" else "Tool")
            args = ev.text if kind == "command" and ev.text else short_args(ev.input, self._cwd())
            existing = self.items.get(ev.item_id) if ev.item_id else None
            if isinstance(existing, StepRow):
                return  # a route may report the same call twice (started, then updated)
            step = StepRow(ev.item_id, name, short_args(args, self._cwd()) if kind == "command" else args,
                           call_input=ev.input, expanded=self._expanded())
            await self.place(step, ev.parent_id)
            if ev.item_id:
                self.items[ev.item_id] = step
            self.open_steps.append(step)
        elif kind in ("tool_result", "command_result"):
            step = self.step_for(ev)
            if step is None:
                name = ev.tool or ("Shell" if kind == "command_result" else "Tool")
                step = StepRow(ev.item_id, name, short_args(ev.text or ev.input, self._cwd()),
                               call_input=ev.input, expanded=self._expanded())
                await self.place(step, ev.parent_id)
            status = (ev.status or "").lower()
            failed = status in ("error", "failed", "declined") or (ev.exit_code not in (None, 0))
            step.finish(ev.output, failed=failed, exit_code=ev.exit_code)
            self.settle(step)
        elif kind == "command_output":
            # A preview of a running command's output; one for no row on screen, or for a row that has
            # ended, has nothing to add to and is dropped.
            step = self.step_for(ev)
            if step is not None:
                step.add_output(ev.text or "")
        elif kind == "file_edit":
            step = self.step_for(ev)
            if step is None:
                step = StepRow(ev.item_id, "Update", ev.path or "", call_input=ev.input, expanded=self._expanded())
                await self.place(step, ev.parent_id)
                if ev.item_id:
                    self.items[ev.item_id] = step
            step.edited(ev.path, ev.text, ev.status, self._cwd())
            self.settle(step)
        elif kind == "error":
            await self.place(ErrorRow(ev.text or "Error"), ev.parent_id)
        elif kind in ("session", "usage", "done"):
            return
        elif kind == "notice":
            if ev.text:
                await self.place(NoticeRow(ev.text), ev.parent_id)
        else:
            await self.place(NoticeRow(f"{kind}: {ev.text or ''}".rstrip(": ")), ev.parent_id)

    def find_text(self, item_id: str | None) -> AssistantRow | None:
        if item_id is None:
            return self.loose_text
        row = self.items.get(item_id)
        return row if isinstance(row, AssistantRow) else None

    def step_for(self, ev: StreamEvent) -> StepRow | None:
        row = self.items.get(ev.item_id) if ev.item_id else None
        return row if isinstance(row, StepRow) else None

    def settle(self, step: StepRow) -> None:
        if step in self.open_steps:
            self.open_steps.remove(step)

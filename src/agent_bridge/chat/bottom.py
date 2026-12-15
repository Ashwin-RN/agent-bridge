"""Everything under the transcript: working line, queue, menus, the prompt, dialogs, footer, tasks."""

from __future__ import annotations

import json
import re
import textwrap
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from rich.style import Style
from rich.text import Text
from textual import events
from textual.actions import parse as parse_action
from textual.binding import Binding
from textual.containers import Vertical, VerticalScroll
from textual.content import Content
from textual.message import Message
from textual.widget import Widget
from textual.widgets import Static, TextArea
from textual.widgets.text_area import Selection

from agent_bridge.chat import clicks, images, launches, theme, vim
from agent_bridge.chat.contract import ApprovalOption, ApprovalRequested, ModelChoice, Question
from agent_bridge.chat.model_grid import Column, Grid
from agent_bridge.chat.transcript import ChatMarkdown, DiffLine, DiffRender, diff_for_edit, parse_unified_diff


def offset_location(text: str, offset: int) -> tuple[int, int]:
    """The (row, column) of an offset into text whose lines are joined by "\\n". A column counts characters, as the
    text box's locations do, so a tab or a wide character is one column whatever its width on screen."""
    offset = min(max(offset, 0), len(text))
    before = text[:offset]
    row = before.count("\n")
    return row, offset - (before.rfind("\n") + 1)


def location_offset(lines: Sequence[str], location: tuple[int, int]) -> int:
    """The offset of a (row, column) into the lines joined by "\\n": `offset_location` the other way."""
    row, col = location
    row = min(max(row, 0), len(lines) - 1) if lines else 0
    return sum(len(line) + 1 for line in lines[:row]) + min(max(col, 0), len(lines[row]) if lines else 0)


def same_start(old: str, new: str) -> int:
    """How many characters at the start of old and new are the same. Slices are compared, halving the range each
    time, so the work runs in C and not in a loop over the characters."""
    low, high = 0, min(len(old), len(new))
    while low < high:
        middle = (low + high + 1) // 2
        if old[low:middle] == new[low:middle]:
            low = middle
        else:
            high = middle - 1
    return low


def same_end(old: str, new: str, limit: int) -> int:
    """How many characters at the end of old and new are the same, at most `limit`: `same_start` from the end."""
    low, high = 0, limit
    old_len, new_len = len(old), len(new)
    while low < high:
        middle = (low + high + 1) // 2
        if old[old_len - middle:old_len - low] == new[new_len - middle:new_len - low]:
            low = middle
        else:
            high = middle - 1
    return low


def _only_moves(action: str) -> bool:
    """A binding of the box that edits nothing and selects nothing: a cursor move without its select argument, a
    scroll, copy, or the image key, which only asks the screen for the clipboard's image (the mark comes later, as
    a paste does). Any other (a deletion, cut, paste, undo, a selecting move, one Textual adds later) edits or
    selects."""
    _, name, params = parse_action(action)
    if name in ("copy", "paste_image"):
        return True
    return name.startswith(("cursor_", "page_", "scroll_")) and True not in params


class PromptArea(TextArea):
    """The prompt. Enter submits; Shift+Enter, Ctrl+J and backslash-Enter add a line. Alt+Enter does
    nothing: it is not a key of the prompt.

    Up and Down walk the history when the cursor is on the first or last line, and move through the
    slash menu while it is open.

    Vim mode (`set_vim`): each key goes to the key engine in `vim.py` first. A key the engine takes is shown
    (the text, the cursor, a visual selection) and goes no further. Any other key does what it does without vim
    mode, with two exceptions, each refused with the bell: out of insert mode a key of the box's own that edits or
    selects (found from its bindings and its key handler; Enter, which sends, and the keys that only move or scroll
    go on), and in every mode the box's own undo and redo, since vim has `u` and the engine's edits are kept out of
    the box's own history. The box starts in insert mode. Esc is the app's (a priority binding): it offers the key
    here with `vim_escape` first. Whatever the screen puts in the box itself goes through `set_text`, which starts
    the engine afresh on the new text and cursor. So does a paste, which leaves the box in insert mode, and, out of
    insert mode, a click, a drag or a move of the box's own, which leave it in normal mode.
    """

    class SendNow(Message):
        """Ctrl+Enter, or Ctrl+X Ctrl+S in a terminal that sends Ctrl+Enter as Enter: what waits goes now."""

        def __init__(self, text: str) -> None:
            super().__init__()
            self.text = text

    _ctrl_x = False  # Ctrl+X came last, with nothing selected to cut

    NEWLINE_KEYS = ("shift+enter", "ctrl+j")  # the box's own keys for a new line (`_on_key`)
    UNDO_ACTIONS = ("undo", "redo")  # the box's own undo and redo, found by their action in its bindings

    class Submitted(Message):
        def __init__(self, area: PromptArea, text: str) -> None:
            super().__init__()
            self.area = area
            self.text = text

    def __init__(self, *, on_up: Callable[[], bool] | None = None, on_down: Callable[[], bool] | None = None,
                 on_enter: Callable[[], bool] | None = None, on_tab: Callable[[], bool] | None = None,
                 on_right: Callable[[], bool] | None = None,
                 on_vim: Callable[[], None] | None = None, **kwargs: Any) -> None:
        super().__init__(soft_wrap=True, show_line_numbers=False, compact=True, **kwargs)
        self._hook_up = on_up
        self._hook_down = on_down
        self._hook_enter = on_enter
        self._hook_tab = on_tab
        self._hook_right = on_right
        # How many times the screen itself replaced the box's text (`set_text`: a message sent, the history, a
        # message put back). An image read in a thread is attached only when this has not moved since it was asked.
        self.rewrites = 0
        self._hook_vim = on_vim  # the vim mode's line changed: the app redraws the footer and the hints
        self.vim_state: vim.State | None = None  # None: vim mode is off
        self._vim_span: tuple[tuple[int, int], tuple[int, int]] | None = None  # a visual selection, as locations
        self._vim_label: str | None = None

    # --- vim mode ---

    @property
    def vim_on(self) -> bool:
        return self.vim_state is not None

    @property
    def vim_label(self) -> str | None:
        """The vim mode's line for the footer ("-- NORMAL -- 2d"), or None with vim mode off."""
        return self.vim_state.label if self.vim_state is not None else None

    @property
    def vim_typing(self) -> bool:
        """Keys type here as they do without vim mode: vim mode is off, or in insert mode."""
        return self.vim_state is None or self.vim_state.mode == vim.INSERT

    @property
    def vim_takes_escape(self) -> bool:
        """The engine takes the next Esc: insert mode, a visual mode, or a half-typed command or count."""
        state = self.vim_state
        return state is not None and (state.mode == vim.INSERT or state.pending)

    @property
    def vim_selected_text(self) -> str | None:
        """The text of a visual selection, or None when there is none."""
        state = self.vim_state
        if state is None or state.selection is None or state.mode not in (vim.VISUAL, vim.VISUAL_LINE):
            return None
        start, end = state.selection
        return "\n".join(self.document.lines)[start:end] or None

    def set_vim(self, on: bool) -> None:
        """Turns vim mode on (in insert mode, on the box as it is) or off. Either way the box's own undo history
        goes, so Ctrl+Z never brings back a step from the other side of the switch."""
        if on == self.vim_on:
            return
        self.vim_state = vim.start(True, self.vim_buffer()) if on else None
        self.history.clear()
        self._vim_drawn()

    def vim_buffer(self) -> vim.Buffer:
        """The box as the engine sees it: its lines joined by "\\n" and the cursor as an offset."""
        lines = self.document.lines
        return vim.Buffer("\n".join(lines), location_offset(lines, self.cursor_location))

    def vim_escape(self) -> bool:
        """Esc, offered by the app before it does anything else with it. True when the engine took it: an
        insertion ended, or a pending command, count or selection was cancelled."""
        if self.vim_state is None:
            return False
        return self._vim_press("escape")

    async def _vim_key(self, event: events.Key) -> bool:
        """A key in vim mode. True when it goes no further: the engine took it and it is shown, or the box must not
        act on it (the bell), or it is a move of the box's own out of insert mode, done here."""
        if event.key in vim.KEY_NAMES:
            key = event.key
        elif event.is_printable and event.character:
            key = event.character
        else:
            key = event.key  # ctrl+…, shift+tab, alt+…: never vim's
        if key in ("backspace", "delete") and self.vim_typing and self._at_mark(key):
            # The box takes an image's whole mark out for this one key. The engine is not shown the key: it would
            # note it as that many characters erased, and `.` would erase as many somewhere else. It notes what the
            # key before did now, so the mark is not put down to that one, and finds the change at the next key, as
            # one no key of its own made.
            if self.vim_state is not None:
                self.vim_state = vim.settle(self.vim_buffer(), self.vim_state)
            return False
        if self._vim_press(key):
            event.stop()
            event.prevent_default()
            self._restart_blink()  # as the box's own key handling does: the cursor shows at once where it went
            return True
        actions = [binding.action for binding in self._bindings.key_to_bindings.get(event.key, ())]
        if self._vim_refuses(event, actions):
            event.stop()
            event.prevent_default()
            self.app.bell()
            return True
        if actions and not self.vim_typing:
            # A key of the box's own that only moves or scrolls: done here rather than as a binding further up, so
            # the engine can start afresh where the cursor went.
            event.stop()
            event.prevent_default()
            before = self.selection
            for action in actions:
                if await self.run_action(action):
                    break
            self._vim_moved(before)
            return True
        return False

    def _vim_refuses(self, event: events.Key, actions: Sequence[str]) -> bool:
        """A key the engine did not take that the box must not act on: its own undo or redo in any mode, and out of
        insert mode any key of the box's own that edits or selects. Those are its bindings that do more than move
        or scroll, and what its key handler types: a printable key, a new line, and Tab when Tab indents. Enter
        sends, and a key that is not the box's goes on to the app."""
        if any(parse_action(action)[1] in self.UNDO_ACTIONS for action in actions):
            return True
        if self.vim_typing or event.key == "enter":
            return False
        if event.is_printable or event.key in self.NEWLINE_KEYS:
            return True
        if event.key == "tab" and self.tab_behavior == "indent":
            return True
        return not all(_only_moves(action) for action in actions)

    def _vim_press(self, key: str) -> bool:
        state = self.vim_state
        if state is None:
            return False
        buffer = self.vim_buffer()
        result = vim.press(buffer, state, key)
        self.vim_state = result.state  # kept even when the key is not vim's: insert mode notes the box there
        if result.handled:
            self._vim_show(buffer.text, result.buffer)
        self._vim_drawn(result.buffer.text)
        for effect in result.effects:
            if effect == vim.BELL:
                self.app.bell()
            elif effect in (vim.HISTORY_PREV, vim.HISTORY_NEXT):
                hook = self._hook_up if effect == vim.HISTORY_PREV else self._hook_down
                if hook is not None:
                    hook()  # the screen fills the box with `set_text`: the mode kept, the engine afresh
        return result.handled

    def _vim_show(self, old: str, buffer: vim.Buffer) -> None:
        """Puts the engine's text in the box, changing only the part that differs, and its cursor. A key that
        changed nothing does no work on the whole text. The edit is kept out of the box's own undo history: vim's
        undo is the engine's."""
        new = buffer.text
        if new is not old and new != old:
            start = same_start(old, new)
            end = same_end(old, new, min(len(old), len(new)) - start)
            self.replace(new[start:len(new) - end], offset_location(old, start), offset_location(old, len(old) - end),
                         maintain_selection_offset=False)
            self.history.clear()
        self.move_cursor(offset_location(new, buffer.cursor))

    def _vim_on_character(self) -> None:
        """Out of insert mode the cursor sits on a character: off the end of a line that has one, back onto it."""
        row, col = self.cursor_location
        if col > 0 and col >= len(self.document[row]):
            self.move_cursor((row, len(self.document[row]) - 1))

    def _vim_moved(self, before: Selection) -> None:
        """Out of insert mode, after a click, a drag or a move of the box's own that moved the cursor or selected
        text: the box's own selection goes back to a bare cursor, and the engine starts afresh there in normal mode
        (a visual selection ends and its paint goes)."""
        if self.vim_typing or self.vim_state is None or self.selection == before:
            return
        self.selection = Selection.cursor(self.selection.end)
        self._vim_on_character()
        self.vim_state = vim.reset(self.vim_state, False, self.vim_buffer())
        self._vim_drawn()

    def _vim_drawn(self, text: str | None = None) -> None:
        """After the vim state changed: the visual selection painted, and the app told when the line changed.
        `text` is the box's text when the caller has it."""
        state = self.vim_state
        span = None
        if state is not None and state.selection is not None and state.mode in (vim.VISUAL, vim.VISUAL_LINE):
            text = "\n".join(self.document.lines) if text is None else text
            span = (offset_location(text, state.selection[0]), offset_location(text, state.selection[1]))
        if span != self._vim_span:
            self._vim_span = span
            self.notify_style_update()  # drops the drawn lines: their cache does not know the painted selection
            self.refresh()
        label = self.vim_label
        if label != self._vim_label:
            self._vim_label = label
            if self._hook_vim is not None:
                self._hook_vim()

    def get_line(self, line_index: int) -> Text:
        """A line of the box, with a vim visual selection painted on it. It is painted here, not given to the box
        as its selection, because the box draws its cursor at one end of its selection, and in vim the cursor can
        sit inside the selected lines (visual line mode). An empty line inside the selection shows one mark, as the
        box shows its own selections, except on the cursor's line."""
        line = super().get_line(line_index)
        span = self._vim_span
        if span is None:
            return line
        (top_row, top_col), (bottom_row, bottom_col) = span
        if not top_row <= line_index <= bottom_row:
            return line
        style = self.get_component_rich_style("text-area--selection")  # what the box draws its own selection with
        start = top_col if line_index == top_row else 0
        end = bottom_col if line_index == bottom_row else len(line) + 1  # past the end: its "\n" is selected
        if not len(line):
            if end > start and line_index != self.cursor_location[0]:
                line.plain = "▌"
                line.stylize(Style(color=style.bgcolor))
            return line
        line.stylize(style, start, min(end, len(line)))
        return line

    def _vim_pasted(self) -> None:
        """After a paste, or an image's mark, went in at the cursor: with vim mode on the box is in insert mode,
        whatever mode it was in, and the engine starts afresh there."""
        if self.vim_state is not None:
            self.vim_state = vim.reset(self.vim_state, True, self.vim_buffer())
            self._vim_drawn()

    # --- the mouse: out of insert mode, the engine starts afresh where it put the cursor ---

    async def _on_mouse_down(self, event: events.MouseDown) -> None:
        if not self.vim_typing:
            self.call_next(self._vim_moved, self.selection)  # after the box's own handler, the next class down

    async def _on_mouse_move(self, event: events.MouseMove) -> None:
        if not self.vim_typing:
            self.call_next(self._vim_moved, self.selection)

    async def _on_mouse_up(self, event: events.MouseUp) -> None:
        if not self.vim_typing:
            self.call_next(self._vim_moved, self.selection)

    # --- keys ---

    async def _on_key(self, event: events.Key) -> None:
        after_ctrl_x, self._ctrl_x = self._ctrl_x, event.key == "ctrl+x" and not self.selected_text
        if event.key == "ctrl+enter" or (event.key == "ctrl+s" and after_ctrl_x):
            event.stop()
            event.prevent_default()
            self.post_message(self.SendNow(self.text))
            return
        if self._ctrl_x:  # the first of two keys: with nothing selected there is nothing to cut
            event.stop()
            event.prevent_default()
            return
        if self.vim_state is not None and await self._vim_key(event):
            return
        if event.key == "enter":
            event.stop()
            event.prevent_default()
            if self._hook_enter is not None and self._hook_enter():
                return
            row, col = self.cursor_location
            if self.vim_typing and col > 0 and self.document[row][col - 1] == "\\":
                self.replace("\n", (row, col - 1), (row, col))
                return
            self.post_message(self.Submitted(self, self.text))
            return
        if event.key in self.NEWLINE_KEYS:
            event.stop()
            event.prevent_default()
            self.insert("\n")
            return
        if event.key == "right" and not self.text and self._hook_right is not None and self._hook_right():
            event.stop()
            event.prevent_default()
            return
        if event.key == "tab" and self._hook_tab is not None:
            if self._hook_tab():
                event.stop()
                event.prevent_default()
                return
        await super()._on_key(event)

    # --- the box's own undo and redo ---

    def action_undo(self) -> None:
        """The box's own undo (Ctrl+Z). Textual can raise in it when the undo also makes the box stop scrolling (it
        looks for the cursor before putting it back): the text is undone, and here the cursor is put where it can
        be and the bell rings, rather than the app ending."""
        try:
            super().action_undo()
        except ValueError:
            self._undo_failed()

    def action_redo(self) -> None:
        """The box's own redo (Ctrl+Y), kept from ending the app as `action_undo` is."""
        try:
            super().action_redo()
        except ValueError:
            self._undo_failed()

    def _undo_failed(self) -> None:
        """What Textual left undone when its undo or redo raised: the cursor in the text, the box's size, and the
        change told to the app."""
        row, col = self.cursor_location
        if row >= self.document.line_count:
            self.selection = Selection.cursor(self.document.end)  # the lines it was on are gone: at the end
        else:
            self.selection = Selection.cursor((row, min(col, len(self.document[row]))))
        self.refresh(layout=True)
        self.post_message(self.Changed(self))
        self.app.bell()

    def action_cursor_up(self, select: bool = False) -> None:
        if not select and self.cursor_location[0] == 0 and self._hook_up is not None and self._hook_up():
            return
        super().action_cursor_up(select)

    def action_cursor_down(self, select: bool = False) -> None:
        last = self.document.line_count - 1
        if not select and self.cursor_location[0] == last and self._hook_down is not None and self._hook_down():
            return
        super().action_cursor_down(select)

    def set_text(self, text: str, *, insert: bool | None = None, cursor: tuple[int, int] | None = None) -> None:
        """The screen puts text in the box itself, the cursor at `cursor` or else at the end. Every write and cursor
        move of the screen's goes through here, so that with vim mode on the engine starts afresh after the last of
        them: in insert mode with `insert` True (after a send), in normal mode with `insert` False, else in the mode
        it had (normal after a visual one), the cursor on a character out of insert mode."""
        self.rewrites += 1
        self.load_text(text)
        self.move_cursor(self.document.end if cursor is None else cursor)
        state = self.vim_state
        if state is None:
            return
        keep_insert = state.mode == vim.INSERT if insert is None else insert
        if not keep_insert:
            self._vim_on_character()
        self.vim_state = vim.reset(state, keep_insert, self.vim_buffer())
        self._vim_drawn()

    # --- images (see images.py): the keys that paste one, a pasted path, and its mark taken out in one key ---
    #
    # Each is a small method of its own, so that another way of handling keys can call it too.

    BINDINGS = [Binding("alt+v", "paste_image", show=False)]

    class PasteImage(Message):
        """Alt+V, or Ctrl+V where the terminal passes it on: the app reads the clipboard's image. `or_text` (Ctrl+V)
        asks for the text copied in abc itself when there is no image to paste, as the key did before."""

        def __init__(self, area: PromptArea, or_text: bool = False) -> None:
            super().__init__()
            self.area = area
            self.or_text = or_text
            self.asked = area.rewrites  # at the key, before anything else of the screen runs

    class ImagePath(Message):
        """A terminal paste whose text names one image file (`images.pasted_path`); `text` is the paste as it came,
        inserted after all when no such file is there."""

        def __init__(self, area: PromptArea, path: str, text: str) -> None:
            super().__init__()
            self.area = area
            self.path = path
            self.text = text
            self.asked = area.rewrites  # at the paste

    def action_paste_image(self) -> None:
        if not self.read_only:
            self.post_message(self.PasteImage(self))

    def action_paste(self) -> None:
        """Ctrl+V pastes the clipboard's image (the terminal's own paste comes as a `Paste` event); with none there,
        the text copied in abc itself, as before."""
        if not self.read_only:
            self.post_message(self.PasteImage(self, or_text=True))

    def paste_own_text(self) -> bool:
        """Pastes the text copied in abc itself (the app's own clipboard). False when there is none."""
        if self.read_only or not self.app.clipboard:
            return False
        super().action_paste()
        self._vim_pasted()  # a paste as any other: insert mode after it, and the vim keys afresh
        return True

    async def _on_paste(self, event: events.Paste) -> None:
        """A paste that names one image file is the app's to attach. Any other goes in at the cursor as text: by
        TextArea's own handler after this one, or with vim mode on here, so that the box is in insert mode after it,
        whatever mode it was in."""
        if self.paste_image_path(event.text):
            event.prevent_default()
            return
        if self.vim_state is None or self.read_only:
            return
        await super()._on_paste(event)
        event.prevent_default()  # else the box's own paste runs once more after this one
        self._vim_pasted()

    def paste_image_path(self, text: str) -> bool:
        """Whether `text` names one image file by its name: the app is then told, and nothing is inserted here."""
        path = images.pasted_path(text)
        if path is None or self.read_only:
            return False
        self.post_message(self.ImagePath(self, path, text))
        return True

    def insert_pasted(self, text: str) -> None:
        """Inserts a paste's text as the terminal's paste would have."""
        result = self.replace(text, *self.selection, maintain_selection_offset=False)
        self.move_cursor(result.end_location)
        self._vim_pasted()

    def insert_mark(self, mark: str) -> None:
        """Puts an image's mark at the cursor, with a space after it unless a space or the line's end is next."""
        row, column = self.selection.end
        after = self.document[row][column:column + 1]
        text = mark if after in ("", " ") else f"{mark} "
        result = self.replace(text, *self.selection, maintain_selection_offset=False)
        self.move_cursor(result.end_location)
        self._vim_pasted()

    def _at_mark(self, key: str) -> bool:
        """Whether Backspace (or Delete) here takes a whole mark out: the cursor right after (right before) one."""
        if not self.selection.is_empty:
            return False
        row, column = self.cursor_location
        if key == "backspace":
            return images.MARK_BEFORE.search(self.document[row][:column]) is not None
        return images.MARK_AFTER.search(self.document[row][column:]) is not None

    def delete_mark_left(self) -> bool:
        """Backspace right after a mark takes the whole mark out. False when the cursor is not right after one."""
        if not self.selection.is_empty:
            return False
        row, column = self.cursor_location
        found = images.MARK_BEFORE.search(self.document[row][:column])
        if found is None:
            return False
        self.delete((row, found.start()), (row, column), maintain_selection_offset=False)
        self.move_cursor((row, found.start()))
        return True

    def delete_mark_right(self) -> bool:
        """Delete right before a mark takes the whole mark out. False when the cursor is not right before one."""
        if not self.selection.is_empty:
            return False
        row, column = self.cursor_location
        found = images.MARK_AFTER.search(self.document[row][column:])
        if found is None:
            return False
        self.delete((row, column), (row, column + found.end()), maintain_selection_offset=False)
        self.move_cursor((row, column))
        return True

    def action_delete_left(self) -> None:
        if not self.read_only and self.delete_mark_left():
            return
        super().action_delete_left()

    def action_delete_right(self) -> None:
        if not self.read_only and self.delete_mark_right():
            return
        super().action_delete_right()


@dataclass(frozen=True)
class MenuItem:
    name: str
    description: str = ""
    source: str = "app"


class SlashMenu(Static):
    """Rows directly above the prompt: `/name` and a dim description, the selected row highlighted."""

    VISIBLE = 8

    class Clicked(Message):
        """The selected row was clicked: it is taken as Enter takes it."""

    def on_click(self, event: events.Click) -> None:
        pick = clicks.picked(self, event)
        if pick is not None and pick < len(self.items):
            self.selected = pick
            self._draw()
            self.post_message(self.Clicked())

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.items: list[MenuItem] = []
        self.selected = 0
        self.mark = "/"

    @property
    def is_open(self) -> bool:
        return self.has_class("on")

    def show_items(self, items: Sequence[MenuItem], mark: str = "/") -> None:
        self.items = list(items)
        self.mark = mark  # before each name: "/" for a command, "@" for a file, "" for an earlier message
        self.selected = 0
        self.set_class(bool(self.items), "on")
        self._draw()

    def close(self) -> None:
        self.items = []
        self.remove_class("on")

    def move(self, delta: int) -> None:
        if self.items:
            self.selected = (self.selected + delta) % len(self.items)
            self._draw()

    @property
    def current(self) -> MenuItem | None:
        return self.items[self.selected] if self.items else None

    def redraw(self) -> None:
        """Draws the open menu again with the theme's colours now."""
        if self.is_open:
            self._draw()

    def _draw(self) -> None:
        if not self.items:
            self.update("")
            return
        start = max(0, min(self.selected - self.VISIBLE + 1, len(self.items) - self.VISIBLE))
        window = self.items[start : start + self.VISIBLE]
        width = max(len(item.name) for item in self.items) + 3
        parts: list[tuple[str, str] | str] = []
        for index, item in enumerate(window, start):
            if parts:
                parts.append("\n")
            name = " ".join(f"{self.mark}{item.name}".split()).ljust(width if self.mark == "/" else 0)
            if index == self.selected:
                parts.append(clicks.row((f"{name}  {item.description}", theme.ACCENT), pick=index))
            else:
                parts.append(clicks.row(name, (f"  {item.description}", theme.DIM), pick=index))
        self.update(Content.assemble(*parts))


@dataclass(frozen=True)
class ChoiceItem:
    id: str
    label: str
    description: str = ""


class ChoiceBox(Widget, can_focus=True):
    """A picker in the prompt's place: the model, the effort, the mode, a session to open, a setting.

    With a `window`, only that many rows are drawn, the selected one among them, as the slash menu does: a long
    list (a page of sessions) stays inside the screen. Without one every row is drawn. `foot` is dim text under the
    rows, to read only. With `numbers` off the rows are drawn without numbers and a digit picks nothing: a question
    whose answer changes something (an MCP change) is answered only with the arrows and Enter, so a digit typed ahead
    is never taken for an answer. With `wrap` off, Up on the first row and Down on the last stay where they are."""

    class Picked(Message):
        def __init__(self, box: ChoiceBox, purpose: str, item: ChoiceItem) -> None:
            super().__init__()
            self.box = box
            self.purpose = purpose
            self.item = item

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.purpose = ""
        self.title = ""
        self.items: list[ChoiceItem] = []
        self.current: str | None = None
        self.enabled = True
        self.note = ""
        self.selected = 0
        self.window: int | None = None
        self.foot = ""
        self.numbers = True
        self.wrap = True
        self.picked = False
        self.grid: Grid | None = None
        self.grid_pick: tuple[Column, ModelChoice, str | None] | None = None
        self.body = Static()

    def compose(self) -> Any:
        yield self.body

    @property
    def is_open(self) -> bool:
        return self.has_class("on")

    def open(self, purpose: str, title: str, items: Sequence[ChoiceItem], current: str | None,
             *, enabled: bool, note: str = "", window: int | None = None, select: int | None = None,
             foot: str = "", numbers: bool = True, wrap: bool = True, grid: Grid | None = None) -> None:
        self.grid = grid  # the model picker's columns (`model_grid.py`), drawn in place of the rows
        self.purpose, self.title, self.items = purpose, title, list(items)
        self.numbers, self.wrap = numbers, wrap
        self.picked = False  # a pick is on its way to the app: Esc no longer cancels this box
        self.current, self.enabled, self.note = current, enabled, note
        self.window, self.foot = window, foot
        ids = [item.id for item in self.items]
        if select is not None and 0 <= select < len(self.items):
            self.selected = select
        else:
            self.selected = ids.index(current) if current in ids else 0
        self.add_class("on")
        self._draw()
        self.focus()

    def shown_rows(self) -> range:
        """The indexes of the rows drawn: all of them, or a window holding the selected one."""
        count = len(self.items)
        if self.window is None or count <= self.window:
            return range(count)
        start = max(0, min(self.selected - self.window + 1, count - self.window))
        return range(start, start + self.window)

    def close(self) -> None:
        self.remove_class("on")

    def redraw(self) -> None:
        """Draws the open box again with the theme's colours now."""
        if self.is_open:
            self._draw()

    def on_resize(self) -> None:
        if self.is_open and self.grid is not None:
            self._draw()

    def on_click(self, event: events.Click) -> None:
        pick = clicks.picked(self, event)
        if pick is None:
            return
        if self.grid is not None:
            if self.grid.click(pick):
                self.grid_key("enter")
            else:
                self._draw()
        elif self.enabled and not self.picked and pick < len(self.items):
            self.selected = pick
            self._draw()
            self.picked = True
            self.post_message(self.Picked(self, self.purpose, self.items[pick]))

    def grid_key(self, key: str, character: str | None = None) -> bool:
        """A key of the model picker's columns: Enter and a row's number pick, any other moves. False when it is not one of theirs."""
        assert self.grid is not None
        if key == "enter" or (key.isdigit() and self.grid.number(key)):
            if not self.picked:
                self.grid_pick = self.grid.pick()
                if self.grid_pick is not None:
                    self.picked = True
                    model = self.grid_pick[1]
                    self.post_message(self.Picked(self, self.purpose, ChoiceItem(model.id, model.label)))
        elif not self.grid.key(key, character):
            return False
        self._draw()
        return True

    def _draw(self) -> None:
        if self.grid is not None:
            self.body.update(self.grid.draw((self.size.width or self.app.size.width) - 2))
            return
        parts: list[tuple[str, str] | str] = [(self.title, "bold")]
        if self.note:
            parts += ["\n", (self.note, theme.DIM)]
        parts.append("\n")
        for index in self.shown_rows():
            item = self.items[index]
            mark = " ✔" if item.id == self.current else ""
            pointer = theme.POINTER if index == self.selected else " "
            line = f"{pointer} {index + 1}. {item.label}{mark}" if self.numbers else f"{pointer} {item.label}{mark}"
            parts.append("\n")
            style = theme.DIM if not self.enabled else theme.ACCENT if index == self.selected else ""
            about = [(f"  {item.description}", theme.DIM)] if item.description else []
            parts.append(clicks.row((line, style), *about, pick=index))
        if self.foot:
            parts += ["\n\n", (self.foot, theme.DIM)]
        hint = "Esc to cancel" if not self.enabled else "Enter to select · Esc to cancel"
        parts += ["\n\n", (hint, theme.DIM)]
        self.body.update(Content.assemble(*parts))

    def on_key(self, event: events.Key) -> None:
        if self.grid is not None:
            if self.grid_key(event.key, event.character):
                event.stop()
                event.prevent_default()
            return
        if not self.items:
            return
        key = event.key
        if key in ("up", "down"):
            moved = self.selected + (1 if key == "down" else -1)
            self.selected = moved % len(self.items) if self.wrap else max(0, min(moved, len(self.items) - 1))
            self._draw()
        elif key == "enter":
            if self.enabled:
                self.picked = True
                self.post_message(self.Picked(self, self.purpose, self.items[self.selected]))
        elif self.numbers and key.isdigit() and 1 <= int(key) <= len(self.items):
            self.selected = int(key) - 1
            self._draw()
            if self.enabled:
                self.picked = True
                self.post_message(self.Picked(self, self.purpose, self.items[self.selected]))
        else:
            return
        event.stop()
        event.prevent_default()


class LineEditor(TextArea):
    """A small text box inside the approval dialog. Enter finishes; Ctrl+J adds a line."""

    class Done(Message):
        def __init__(self, editor: LineEditor, text: str) -> None:
            super().__init__()
            self.editor = editor
            self.text = text

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(soft_wrap=True, show_line_numbers=False, compact=True, **kwargs)

    async def _on_key(self, event: events.Key) -> None:
        if event.key == "enter":
            event.stop()
            event.prevent_default()
            self.post_message(self.Done(self, self.text))
            return
        if event.key in ("shift+enter", "ctrl+j"):
            event.stop()
            event.prevent_default()
            self.insert("\n")
            return
        await super()._on_key(event)


def editable_text(value: dict[str, Any] | str | None) -> tuple[str, Callable[[str], dict[str, Any] | str]]:
    """The text a user edits for an approval's input, and how to turn the edit back into an input."""
    if isinstance(value, str):
        return value, lambda text: text
    if isinstance(value, dict):
        strings = [key for key, item in value.items() if isinstance(item, str)]
        if len(strings) == 1:
            key = strings[0]
            return value[key], lambda text: {**value, key: text}
        try:
            shown = json.dumps(value, indent=2, ensure_ascii=False)
        except (TypeError, ValueError):
            shown = str(value)

        def back(text: str) -> dict[str, Any] | str:
            parsed = json.loads(text)
            if not isinstance(parsed, dict):
                raise ValueError("the edited input must stay a JSON object")
            return parsed

        return shown, back
    return "", lambda text: text


TYPE_OWN = "Type something else"


ASK_HEADINGS = {"command": "Command", "edit": "Edit file", "mcp": "Tool use", "tool": "Tool use"}


class DottedRule(Static):
    """A dim dotted line across the dialog, over and under what is to be read."""

    def render(self) -> Content:
        return Content.styled("╌" * max(1, self.size.width), theme.SUBTLE)


class ApprovalBox(Vertical, can_focus=True):
    """The approval dialog, in the prompt's place while it is open.

    A request with `questions` is asked one question at a time; the answers go back with the
    request's allowing option.
    """

    SUB_STAGES = ("message", "edit", "question_text")  # Esc leaves these back to the choices

    class Answered(Message):
        def __init__(self, box: ApprovalBox, request: ApprovalRequested, option: ApprovalOption,
                     edited_input: dict[str, Any] | str | None, message: str | None,
                     answers: dict[str, tuple[str, ...]] | None = None) -> None:
            super().__init__()
            self.box = box
            self.request = request
            self.option = option
            self.edited_input = edited_input
            self.message = message
            self.answers = answers

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.request: ApprovalRequested | None = None
        self.selected = 0
        self.stage = "options"  # options, message, edit, question, question_text
        self.edited: dict[str, Any] | str | None = None
        self.q_index = 0
        self.q_answers: dict[str, tuple[str, ...]] = {}
        self.q_ticked: set[int] = set()
        self._note_on: ApprovalOption | None = None  # the answer a note is being typed for
        self.title_view = Static(classes="title")
        self.rules = (DottedRule(classes="over"), DottedRule(classes="under"))
        self.detail_scroll = VerticalScroll(classes="detail-scroll")
        self.detail_text = Static()
        self.detail_md = ChatMarkdown("")
        self.question = Static()
        self.options_view = Static()
        self.editor = LineEditor(classes="edit")
        self.hint = Static()
        self._back: Callable[[str], dict[str, Any] | str] | None = None
        self.error = ""
        self._diff: list[DiffLine] | None = None  # what an edit would change, drawn again when the theme changes

    def compose(self) -> Any:
        yield self.title_view
        yield self.rules[0]
        with self.detail_scroll:
            yield self.detail_text
            yield self.detail_md
        yield self.rules[1]
        yield self.question
        yield self.options_view
        yield self.editor
        yield self.hint

    def on_mount(self) -> None:
        self.editor.display = False
        self.detail_md.display = False

    @property
    def is_open(self) -> bool:
        return self.has_class("on")

    def open(self, request: ApprovalRequested) -> None:
        self.request = request
        self.selected = 0
        self.stage = "options"
        self.edited = None
        self.error = ""
        self.editor.display = False
        self._draw_title()
        detail = request.detail
        if detail is None and request.input is not None and not request.questions:
            detail, _ = editable_text(request.input)  # a question is shown as a question, not as its raw input
        is_plan = request.kind == "plan"
        diff = None
        if request.kind == "edit":
            diff = parse_unified_diff(request.diff or detail or "")
            if diff is None and isinstance(request.input, dict) and "old_string" in request.input:
                diff = diff_for_edit(request.input, None)  # no line numbers: where in the file is not known
        self._diff = diff
        self.detail_md.display = is_plan
        self.detail_text.display = not is_plan
        if is_plan:
            self.detail_md.update(detail or "")
        elif diff:
            self.detail_text.update(self._diff_drawn())
        else:
            self.detail_text.update(Content(detail or ""))
        for part in (self.detail_scroll, *self.rules):
            part.display = bool(detail)
        self.detail_scroll.scroll_home(animate=False)
        self.question.update(Content(
            request.question or (request.title if not request.heading and request.title.endswith("?") else "")
            or "Do you want to proceed?"))
        self.q_index, self.q_answers, self.q_ticked = 0, {}, set()
        if request.questions:
            self.stage = "question"
        self.add_class("on")
        self._draw()
        self.focus()

    def close(self) -> None:
        self.request = None
        self.remove_class("on")
        self.editor.display = False

    def redraw(self) -> None:
        """Draws the open dialog again with the theme's colours now: its title, its choices and its hint."""
        if self.request is not None:
            self._draw_title()
            if self._diff:
                self.detail_text.update(self._diff_drawn())
            self._draw()

    def _draw_title(self) -> None:
        request = self.request
        if request is not None:
            # A title that is itself the question goes over the answers; the kind of ask is then the heading.
            asks = not request.heading and request.title.endswith("?")
            title = ASK_HEADINGS.get(request.kind, "Permission needed") if asks else request.title
            heading = (request.heading or title or "Permission needed", f"bold {theme.ACCENT}")
            about = (f"\n{request.about}", theme.DIM) if request.about else ""
            self.title_view.update(Content.assemble(heading, about))

    def _diff_drawn(self) -> DiffRender:
        request = self.request
        return DiffRender(self._diff or [], path=request.about if request is not None else "")

    @property
    def options(self) -> tuple[ApprovalOption, ...]:
        return self.request.options if self.request else ()

    def deny_option(self) -> ApprovalOption | None:
        for option in self.options:
            if option.kind == "deny":
                return option
        return None

    # --- questions ---

    @property
    def current_question(self) -> Question | None:
        request = self.request
        if request is None or self.q_index >= len(request.questions):
            return None
        return request.questions[self.q_index]

    def _question_rows(self) -> tuple[list[tuple[str, str]], int | None]:
        """The rows of the current question, and the index of the type-your-own row if it has one."""
        question = self.current_question
        if question is None:
            return [], None
        rows = [(option.label, option.description) for option in question.options]
        if question.allow_text or not rows:
            rows.append((TYPE_OWN, ""))
            return rows, len(rows) - 1
        return rows, None

    def _draw_question(self) -> None:
        request, question = self.request, self.current_question
        if request is None or question is None:
            return
        count = len(request.questions)
        head = f"{question.header}: " if question.header else ""
        where = f"  ({self.q_index + 1} of {count})" if count > 1 else ""
        self.question.update(Content(f"{head}{question.text}{where}"))
        rows, own = self._question_rows()
        parts: list[tuple[str, str] | str] = []
        for index, (label, description) in enumerate(rows):
            if parts:
                parts.append("\n")
            tick = ""
            if question.multi_select and index != own:
                tick = "[x] " if index in self.q_ticked else "[ ] "
            number = f"{tick}{index + 1}. "
            if index == self.selected:
                line = [(f"{theme.POINTER} ", theme.ACCENT), (number, theme.DIM), (label, theme.ACCENT)]
            else:
                line = ["  ", (number, theme.DIM), label]
            parts.append(clicks.row(*line, pick=index))
            if description:  # on lines of its own under the answer, in line with it
                margin = " " * (2 + len(number))
                width = max(20, (self.size.width or 80) - len(margin) - 2)
                parts += [(f"\n{margin}{line}", theme.DIM) for line in textwrap.wrap(description, width)]
        self.options_view.update(Content.assemble(*parts))
        if self.stage == "question_text":
            hint = "Type your answer · Enter to send it · Esc to go back"
        elif question.multi_select:
            hint = "Space or a number to tick · Enter to confirm · Esc to skip"
        else:
            hint = "A number or Enter to choose · Esc to skip"
        self.hint.update(Content.styled(hint, theme.DIM))

    def _question_key(self, key: str) -> bool:
        question = self.current_question
        rows, own = self._question_rows()
        if question is None or not rows:
            return False
        if key in ("up", "down"):
            self.selected = (self.selected + (1 if key == "down" else -1)) % len(rows)
        elif key.isdigit() and 1 <= int(key) <= len(rows):
            self.selected = int(key) - 1
            self._question_pick(question, rows, own, toggle=question.multi_select)
        elif key == "space" and question.multi_select:
            self._question_pick(question, rows, own, toggle=True)
        elif key == "enter":
            self._question_pick(question, rows, own, toggle=False)
        else:
            return False
        if self.request is not None and self.stage in ("question", "question_text"):
            self._draw()
        return True

    def _question_pick(self, question: Question, rows: list[tuple[str, str]], own: int | None, *, toggle: bool) -> None:
        index = self.selected
        if index == own:
            self.stage = "question_text"
            self.editor.load_text("")
            self.editor.display = True
            self.editor.focus()
            return
        if not question.multi_select:
            self._question_done(question, [rows[index][0]])
        elif toggle:
            self.q_ticked ^= {index}
        else:  # Enter confirms the ticks; with nothing ticked it takes the row it is on
            self._question_done(question, [rows[i][0] for i in sorted(self.q_ticked)] or [rows[index][0]])

    def _question_done(self, question: Question, chosen: list[str]) -> None:
        request = self.request
        if request is None:
            return
        self.q_answers[question.id] = tuple(chosen)
        self.q_index += 1
        self.selected = 0
        self.q_ticked = set()
        self.stage = "question"
        self.editor.display = False
        if self.q_index < len(request.questions):
            self.focus()
            self._draw()
            return
        allow = next((o for o in self.options if o.kind in ("allow_once", "allow_always")), None)
        if allow is None and self.options:
            allow = self.options[0]
        if allow is not None:
            self.post_message(self.Answered(self, request, allow, None, None, dict(self.q_answers)))

    def _draw(self) -> None:
        if self.stage in ("question", "question_text"):
            self._draw_question()
            return
        parts: list[tuple[str, str] | str] = []
        for index, option in enumerate(self.options):
            if parts:
                parts.append("\n")
            words = option.wording or option.label
            if index == self.selected:
                line = [(f"{theme.POINTER} ", theme.ACCENT), (f"{index + 1}. ", theme.DIM), (words, theme.ACCENT)]
            else:
                line = ["  ", (f"{index + 1}. ", theme.DIM), words]
            if option.description and not option.wording:
                line.append((f"  {option.description}", theme.DIM))
            parts.append(clicks.row(*line, pick=index))
        self.options_view.update(Content.assemble(*parts))
        request = self.request
        hints: list[str] = []
        if self.stage == "message":
            told = "what to do instead" if self._note_on is None or self._note_on.kind == "deny" else "what to do next"
            hints.append(f"Tell the agent {told} · Enter to send · Esc to go back")
        elif self.stage == "edit":
            hints.append("Edit, then Enter to keep it · Esc to go back")
        else:
            if request is not None and request.can_edit_input:
                hints.append("e to edit before allowing")
            if request is not None and request.can_add_message and self.deny_option() is not None:
                hints.append("m to refuse with a message")
            if self.options and self._takes_note(self.options[self.selected]):
                hints.append("Tab to add a note")
            hints.append("Esc to cancel")
        if self.edited is not None and self.stage == "options":
            hints.insert(0, "input edited")
        text = " · ".join(hints)
        if self.error:
            self.hint.update(Content.assemble((self.error, theme.ERROR), "\n", (text, theme.DIM)))
        else:
            self.hint.update(Content.styled(text, theme.DIM))

    # --- keys (only while the options have focus) ---

    def on_key(self, event: events.Key) -> None:
        if self.stage == "question" and self.request is not None:
            if self._question_key(event.key):
                event.stop()
                event.prevent_default()
            return
        if self.stage != "options" or self.request is None:
            return
        key = event.key
        count = len(self.options)
        if key in ("up", "down") and count:
            self.selected = (self.selected + (1 if key == "down" else -1)) % count
            self._draw()
        elif key == "enter" and count:
            self.choose(self.options[self.selected])
        elif key.isdigit() and 1 <= int(key) <= count:
            self.selected = int(key) - 1
            self._draw()
            self.choose(self.options[self.selected])
        elif key == "e" and self.request.can_edit_input:
            self.start_edit()
        elif key == "m" and self.request.can_add_message and self.deny_option() is not None:
            self.start_message()
        elif key == "tab" and count and self._takes_note(self.options[self.selected]):
            self.start_message(self.options[self.selected])
        else:
            return
        event.stop()
        event.prevent_default()

    def on_click(self, event: events.Click) -> None:
        """A click on an answer is its number typed."""
        pick = clicks.picked(self, event)
        if self.request is None or pick is None:
            return
        if self.stage == "question" and self.current_question is not None:
            rows, own = self._question_rows()
            if pick < len(rows):
                self.selected = pick
                self._question_pick(self.current_question, rows, own, toggle=self.current_question.multi_select)
                if self.request is not None and self.stage in ("question", "question_text"):
                    self._draw_question()
        elif self.stage == "options" and pick < len(self.options):
            self.selected = pick
            self._draw()
            self.choose(self.options[pick])

    def choose(self, option: ApprovalOption) -> None:
        request = self.request
        if request is None:
            return
        edited = self.edited if option.kind in ("allow_once", "allow_always") else None
        self.post_message(self.Answered(self, request, option, edited, None))

    def _takes_note(self, option: ApprovalOption) -> bool:
        """Whether Tab adds a note to this answer: a No takes it as its message; after a Yes it is sent to the agent
        as a message of the owner's, so not for a sub-agent's ask, whose own agent it would not reach."""
        request = self.request
        if request is None or not request.can_add_message:
            return False
        return option.kind == "deny" or (option.kind in ("allow_once", "allow_always") and request.parent_id is None)

    def start_message(self, option: ApprovalOption | None = None) -> None:
        self._note_on = option or self.deny_option()
        self.stage = "message"
        self.editor.load_text("")
        self.editor.display = True
        self.editor.focus()
        self._draw()

    def start_edit(self) -> None:
        request = self.request
        if request is None:
            return
        if request.edit_text is not None:  # the route names the text to edit: a command line, a plan
            text = self.edited if isinstance(self.edited, str) else request.edit_text
            back: Callable[[str], dict[str, Any] | str] = lambda value: value  # noqa: E731
        else:
            source = self.edited if self.edited is not None else request.input
            text, back = editable_text(source)
        self._back = back
        self.stage = "edit"
        self.editor.load_text(text)
        self.editor.display = True
        self.editor.focus()
        self._draw()

    def back_to_options(self) -> None:
        self.stage = "question" if self.request is not None and self.request.questions else "options"
        self.editor.display = False
        self.focus()
        self._draw()

    def on_line_editor_done(self, event: LineEditor.Done) -> None:
        event.stop()
        request = self.request
        if request is None:
            return
        if self.stage == "message":
            option = self._note_on
            if option is not None:
                edited = self.edited if option.kind in ("allow_once", "allow_always") else None
                self.post_message(self.Answered(self, request, option, edited, event.text.strip() or None))
            return
        if self.stage == "question_text":
            question = self.current_question
            typed = event.text.strip()
            if question is None or not typed:
                self.back_to_options()
                return
            rows, _ = self._question_rows()
            ticked = [rows[i][0] for i in sorted(self.q_ticked)] if question.multi_select else []
            self._question_done(question, [*ticked, typed])
            return
        if self.stage == "edit" and self._back is not None:
            try:
                self.edited = self._back(event.text)
                self.error = ""
            except ValueError as exc:
                self.error = f"Not kept: {exc}"
                self._draw()
                return
            self.back_to_options()


# What a job's detail repeats or says in the bridge's own terms: agy's steps as they start and end, the plan used.
_TASK_NOISE = re.compile(r"^(?:[a-z]+(?:_[a-z]+)* \([A-Z_]+\)|agy_gemini|agy_claude_gpt)$")
_TASK_TIMING = re.compile(r"^(?:queued|running|completed|failed|cancelled|timed out|timed_out)(?: \d[\dhms]*)?$")


def _tokens(count: int) -> str:
    return f"{count / 1_000_000:.1f}m" if count >= 999_950 else f"{count / 1000:.1f}k" if count >= 1000 else str(count)


class TaskRow(Static, can_focus=True):
    ran_on: str | None = None  # the model the bridge says the job runs on, which may not be the one asked for
    """One background task: its name, backend, elapsed time, state and latest detail.

    With the keyboard on a row (Ctrl+T or /tasks): Up and Down move, Enter opens the task's
    transcript, x stops it. The row only reports the key; the app decides what happens.
    """

    class Action(Message):
        def __init__(self, row: TaskRow, action: str) -> None:
            super().__init__()
            self.row = row
            self.action = action  # "up", "down", "open", "stop", "focus", "blur"

    KEYS = {"up": "up", "down": "down", "enter": "open", "x": "stop"}

    def __init__(self, task_id: str, colour: str, started: float) -> None:
        super().__init__()
        self.task_id = task_id
        self.colour = colour
        self.started = started
        self.ended: float | None = None
        self.state = "started"
        self.label = task_id
        self.agent = ""  # who does it, from the call that started it, where the route's event does not say
        self.name_given: str | None = None  # the sub-agent's own name, shown in place of the label
        self.tokens = 0  # what a bridge job used, once it has ended
        self.asked: str | None = None  # what an unnamed bridge job was asked, shown in place of the label
        self.kind = ""
        self.job_id: str | None = None
        self.model: str | None = None
        self.backend = ""
        self.detail = ""
        self.activity = False  # the route sends this task's own work as events (one of the agent's own sub-agents)
        self._drawn_at = started

    @property
    def running(self) -> bool:
        return self.state in ("started", "progress")

    @property
    def title(self) -> str:
        if self.activity and self.name_given and self.label and self.label != self.name_given:
            return f"{self.name_given} ({self.label})"
        return self.name_given or self.asked or self.label

    @property
    def kind_word(self) -> str:
        """What a sub-agent whose work comes as events is, as its row says: "Codex sub-agent"."""
        backend = self.backend.strip()
        return f"{backend[:1].upper()}{backend[1:]} sub-agent" if backend else "Sub-agent"

    def shown_detail(self) -> str:
        """The detail without what the row already says. Only a named sub-agent's detail is tidied:
        a bridge job's progress line repeats its backend, its name and the time it has run."""
        detail = " ".join(self.detail.split())
        if not detail or not (self.name_given or self.asked):
            return detail
        if self.kind == "bridge" and detail.startswith("{"):  # the job's whole report: opening the row shows it in words
            return ""
        if detail.startswith(self.label):  # "<the route's label> completed": the state word says it
            return ""
        said = {self.name_given, self.backend, *(["codex", "claude", "nvidia", "neon"] if self.kind == "bridge" else [])}
        parts = [part for part in detail.split(" · ")
                 if part not in said and not _TASK_TIMING.match(part) and not _TASK_NOISE.match(part)
                 and not (self.kind == "bridge" and launches.names_the_model(part, self.ran_on or self.model))]
        return " · ".join(parts)

    def draw(self, now: float | None = None) -> None:
        now = self._drawn_at if now is None else now
        self._drawn_at = now
        end = self.ended if self.ended is not None else now
        elapsed = max(0, int(end - self.started))
        state_colour = {"finished": theme.SUCCESS, "failed": theme.ERROR, "stopped": theme.DIM}.get(self.state, theme.DIM)
        word = {"started": "running", "progress": "running", "finished": "✓ done"}.get(self.state, self.state)
        mark = theme.POINTER if self.has_focus else theme.BULLET
        if self.activity:
            self.update(Content.assemble(*self._agent_parts(mark, elapsed, word, state_colour)))
            return
        parts: list[tuple[str, str] | str] = [(f"{mark} ", self.colour), (self.title, theme.TEXT)]
        agent = launches.who(self.backend, self.model, self.ran_on) if self.kind == "bridge" else self.backend or self.agent
        if agent:
            parts.append((f" · {agent}", theme.DIM))
        parts.append((f" · {elapsed}s · ", theme.DIM))
        parts.append((word, state_colour))
        if self.tokens and not self.running:
            parts.append((f" · {_tokens(self.tokens)} tokens", theme.DIM))
        detail = self.shown_detail()
        if detail:
            parts.append((f" · {detail}", theme.DIM))
        self.update(Content.assemble(*parts))

    def _agent_parts(self, mark: str, elapsed: int, word: str, state_colour: str) -> list[tuple[str, str]]:
        """A sub-agent whose work comes as events: its name when it has one, its task label, what it is, its model,
        the time its run has taken, its state and what it does now, as the route says it."""
        parts = [(f"{mark} ", self.colour), (self.name_given or self.label, theme.TEXT)]
        if self.name_given and self.label and self.label != self.name_given:
            parts.append((f" · {self.label}", theme.DIM))
        parts.append((f" · {self.kind_word}", theme.DIM))
        if self.model:
            parts.append((f" · {self.model}", theme.DIM))
        parts.append((f" · {elapsed}s · ", theme.DIM))
        parts.append((word, state_colour))
        detail = " ".join(self.detail.split())
        if detail:
            parts.append((f" · {detail}", theme.DIM))
        return parts

    async def _on_key(self, event: events.Key) -> None:
        action = self.KEYS.get(event.key)
        if action is not None:
            event.stop()
            event.prevent_default()
            self.post_message(TaskRow.Action(self, action))

    def on_click(self, event: events.Click) -> None:
        if not clicks.plain(self, event):
            return
        event.stop()
        self.post_message(TaskRow.Action(self, "open"))

    def on_focus(self) -> None:
        self.draw()
        self.post_message(TaskRow.Action(self, "focus"))

    def on_blur(self) -> None:
        self.draw()
        self.post_message(TaskRow.Action(self, "blur"))

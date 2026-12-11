"""Everything under the transcript: working line, queue, menus, the prompt, dialogs, footer, tasks."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from textual import events
from textual.binding import Binding
from textual.containers import Vertical, VerticalScroll
from textual.content import Content
from textual.message import Message
from textual.widget import Widget
from textual.widgets import Markdown, Static, TextArea

from agent_bridge.chat import images, theme
from agent_bridge.chat.contract import ApprovalOption, ApprovalRequested, Question


class PromptArea(TextArea):
    """The prompt. Enter submits; Shift+Enter, Ctrl+J and backslash-Enter add a line. Alt+Enter does
    nothing: it is not a key of the prompt.

    Up and Down walk the history when the cursor is on the first or last line, and move through the
    slash menu while it is open.
    """

    class Submitted(Message):
        def __init__(self, area: PromptArea, text: str) -> None:
            super().__init__()
            self.area = area
            self.text = text

    def __init__(self, *, on_up: Callable[[], bool] | None = None, on_down: Callable[[], bool] | None = None,
                 on_enter: Callable[[], bool] | None = None, on_tab: Callable[[], bool] | None = None,
                 **kwargs: Any) -> None:
        super().__init__(soft_wrap=True, show_line_numbers=False, compact=True, **kwargs)
        self._hook_up = on_up
        self._hook_down = on_down
        self._hook_enter = on_enter
        self._hook_tab = on_tab
        # How many times the screen itself replaced the box's text (`set_text`: a message sent, the history, a
        # message put back). An image read in a thread is attached only when this has not moved since it was asked.
        self.rewrites = 0

    async def _on_key(self, event: events.Key) -> None:
        if event.key == "enter":
            event.stop()
            event.prevent_default()
            if self._hook_enter is not None and self._hook_enter():
                return
            row, col = self.cursor_location
            if col > 0 and self.document[row][col - 1] == "\\":
                self.replace("\n", (row, col - 1), (row, col))
                return
            self.post_message(self.Submitted(self, self.text))
            return
        if event.key in ("shift+enter", "ctrl+j"):
            event.stop()
            event.prevent_default()
            self.insert("\n")
            return
        if event.key == "tab" and self._hook_tab is not None:
            if self._hook_tab():
                event.stop()
                event.prevent_default()
                return
        await super()._on_key(event)

    def action_cursor_up(self, select: bool = False) -> None:
        if not select and self.cursor_location[0] == 0 and self._hook_up is not None and self._hook_up():
            return
        super().action_cursor_up(select)

    def action_cursor_down(self, select: bool = False) -> None:
        last = self.document.line_count - 1
        if not select and self.cursor_location[0] == last and self._hook_down is not None and self._hook_down():
            return
        super().action_cursor_down(select)

    def set_text(self, text: str) -> None:
        self.rewrites += 1
        self.load_text(text)
        self.move_cursor(self.document.end)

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
        return True

    async def _on_paste(self, event: events.Paste) -> None:
        # TextArea's own handler inserts any other paste as text, after this one.
        if self.paste_image_path(event.text):
            event.prevent_default()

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

    def insert_mark(self, mark: str) -> None:
        """Puts an image's mark at the cursor, with a space after it unless a space or the line's end is next."""
        row, column = self.selection.end
        after = self.document[row][column:column + 1]
        text = mark if after in ("", " ") else f"{mark} "
        result = self.replace(text, *self.selection, maintain_selection_offset=False)
        self.move_cursor(result.end_location)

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

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.items: list[MenuItem] = []
        self.selected = 0

    @property
    def is_open(self) -> bool:
        return self.has_class("on")

    def show_items(self, items: Sequence[MenuItem]) -> None:
        self.items = list(items)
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
            name = f"/{item.name}".ljust(width)
            if index == self.selected:
                parts.append((f"{name}  {item.description}", theme.ACCENT))
            else:
                parts.append(name)
                parts.append((f"  {item.description}", theme.DIM))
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
        self.body = Static()

    def compose(self) -> Any:
        yield self.body

    @property
    def is_open(self) -> bool:
        return self.has_class("on")

    def open(self, purpose: str, title: str, items: Sequence[ChoiceItem], current: str | None,
             *, enabled: bool, note: str = "", window: int | None = None, select: int | None = None,
             foot: str = "", numbers: bool = True, wrap: bool = True) -> None:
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

    def _draw(self) -> None:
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
            if not self.enabled:
                parts.append((line, theme.DIM))
            elif index == self.selected:
                parts.append((line, theme.ACCENT))
            else:
                parts.append(line)
            if item.description:
                parts.append((f"  {item.description}", theme.DIM))
        if self.foot:
            parts += ["\n\n", (self.foot, theme.DIM)]
        hint = "Esc to cancel" if not self.enabled else "Enter to select · Esc to cancel"
        parts += ["\n\n", (hint, theme.DIM)]
        self.body.update(Content.assemble(*parts))

    def on_key(self, event: events.Key) -> None:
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
        self.title_view = Static(classes="title")
        self.detail_scroll = VerticalScroll(classes="detail-scroll")
        self.detail_text = Static()
        self.detail_md = Markdown("")
        self.question = Static()
        self.options_view = Static()
        self.editor = LineEditor(classes="edit")
        self.hint = Static()
        self._back: Callable[[str], dict[str, Any] | str] | None = None
        self.error = ""

    def compose(self) -> Any:
        yield self.title_view
        with self.detail_scroll:
            yield self.detail_text
            yield self.detail_md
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
        self.title_view.update(Content.styled(request.title or "Permission needed", f"bold {theme.ACCENT}"))
        detail = request.detail
        if detail is None and request.input is not None and not request.questions:
            detail, _ = editable_text(request.input)  # a question is shown as a question, not as its raw input
        is_plan = request.kind == "plan"
        self.detail_md.display = is_plan
        self.detail_text.display = not is_plan
        if is_plan:
            self.detail_md.update(detail or "")
        else:
            self.detail_text.update(Content(detail or ""))
        self.detail_scroll.display = bool(detail)
        self.question.update(Content("Do you want to proceed?"))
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
            line = f"{tick}{index + 1}. {label}"
            if index == self.selected:
                parts.append((f"{theme.POINTER} {line}", theme.ACCENT))
            else:
                parts.append(f"  {line}")
            if description:
                parts.append((f"  {description}", theme.DIM))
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
            line = f"{index + 1}. {option.label}"
            if index == self.selected:
                parts.append((f"{theme.POINTER} {line}", theme.ACCENT))
            else:
                parts.append(f"  {line}")
            if option.description:
                parts.append((f"  {option.description}", theme.DIM))
        self.options_view.update(Content.assemble(*parts))
        request = self.request
        hints: list[str] = []
        if self.stage == "message":
            hints.append("Tell the agent what to do instead · Enter to send · Esc to go back")
        elif self.stage == "edit":
            hints.append("Edit, then Enter to keep it · Esc to go back")
        else:
            if request is not None and request.can_edit_input:
                hints.append("e to edit before allowing")
            if request is not None and request.can_add_message and self.deny_option() is not None:
                hints.append("m to refuse with a message")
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
        else:
            return
        event.stop()
        event.prevent_default()

    def choose(self, option: ApprovalOption) -> None:
        request = self.request
        if request is None:
            return
        edited = self.edited if option.kind in ("allow_once", "allow_always") else None
        self.post_message(self.Answered(self, request, option, edited, None))

    def start_message(self) -> None:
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
            deny = self.deny_option()
            if deny is not None:
                self.post_message(self.Answered(self, request, deny, None, event.text.strip() or None))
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


_TASK_TIMING = re.compile(r"^(?:queued|running|completed|failed|cancelled|timed out|timed_out)(?: \d[\dhms]*)?$")


class TaskRow(Static, can_focus=True):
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
        self.name_given: str | None = None  # the sub-agent's own name, shown in place of the label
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
        return self.name_given or self.label

    @property
    def kind_word(self) -> str:
        """What a sub-agent whose work comes as events is, as its row says: "Codex sub-agent"."""
        backend = self.backend.strip()
        return f"{backend[:1].upper()}{backend[1:]} sub-agent" if backend else "Sub-agent"

    def shown_detail(self) -> str:
        """The detail without what the row already says. Only a named sub-agent's detail is tidied:
        a bridge job's progress line repeats its backend, its name and the time it has run."""
        detail = " ".join(self.detail.split())
        if not detail or not self.name_given:
            return detail
        if detail.startswith(self.label):  # "<the route's label> completed": the state word says it
            return ""
        said = {self.name_given, self.backend}
        parts = [part for part in detail.split(" · ")
                 if part not in said and not _TASK_TIMING.match(part)]
        return " · ".join(parts)

    def draw(self, now: float | None = None) -> None:
        now = self._drawn_at if now is None else now
        self._drawn_at = now
        end = self.ended if self.ended is not None else now
        elapsed = max(0, int(end - self.started))
        state_colour = {"finished": theme.SUCCESS, "failed": theme.ERROR, "stopped": theme.DIM}.get(self.state, theme.DIM)
        word = {"started": "running", "progress": "running"}.get(self.state, self.state)
        mark = theme.POINTER if self.has_focus else theme.BULLET
        if self.activity:
            self.update(Content.assemble(*self._agent_parts(mark, elapsed, word, state_colour)))
            return
        parts: list[tuple[str, str] | str] = [(f"{mark} ", self.colour), (self.title, theme.TEXT)]
        if self.backend:
            parts.append((f" · {self.backend}", theme.DIM))
        parts.append((f" · {elapsed}s · ", theme.DIM))
        parts.append((word, state_colour))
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

    def on_focus(self) -> None:
        self.draw()
        self.post_message(TaskRow.Action(self, "focus"))

    def on_blur(self) -> None:
        self.draw()
        self.post_message(TaskRow.Action(self, "blur"))

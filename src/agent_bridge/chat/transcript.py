"""The transcript: one widget per message or step, held in blocks so that a long session stays fast.

Rows are mounted into `TranscriptBlock`s of `BLOCK_SIZE` rows. A block far from the viewport is
*frozen*: it keeps its measured height, so the scrollbar and scroll positions stay true, but its
rows are hidden, so layout and compositing skip them. A frozen block is thawed as soon as it comes
near the viewport again. When a thawed block above the viewport turns out a different height (the
window was resized, or Ctrl+O changed what its rows show), the scroll position is moved by the
difference so the text in view does not jump.
"""

from __future__ import annotations

import difflib
import gc
import json
import os
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from markdown_it import MarkdownIt
from markdown_it.rules_core import StateCore
from pygments.token import Token
from rich.console import Console, ConsoleOptions, RenderResult
from rich.segment import Segment
from rich.style import Style
from rich.syntax import Syntax, SyntaxTheme
from rich.text import Text
from textual import events
from textual.containers import Vertical, VerticalScroll
from textual.content import Content, Span
from textual.timer import Timer
from textual.widget import Widget
from textual.widgets import Markdown, Static
from textual.widgets.markdown import MarkdownFence

from agent_bridge.chat import clicks, launches, theme

BLOCK_SIZE = 25
TEXTUAL_TEXT = "$text"  # the style Textual's highlighter gives a code block's text (`CodeFence`)
CUT_LINES = 1  # result lines shown under a step while collapsed
EXPANDED_LINE_CAP = 400  # never build a row taller than this, even expanded
DIFF_CUT = 12  # diff lines shown while collapsed
HIGHLIGHT_LINES, HIGHLIGHT_CHARS = 400, 60_000  # a longer diff is drawn without its language's colours
LIVE_LINES = 5  # newest lines of a running command's output shown while collapsed
LIVE_TAIL_CHARS = 8192  # the most of a running command's output a row keeps: its end, never the whole
LIVE_REDRAW_SECONDS = 0.1  # a running command's output is redrawn at most once in this long

# --- Small helpers ---------------------------------------------------------------------------------


def _one_line(text: str, limit: int = 100) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def short_path(path: str, cwd: str | None) -> str:
    """The path relative to the working folder when it is inside it, in the separators it came with."""
    if not cwd:
        return path
    forward = "\\" not in path
    norm_path = path.replace("\\", "/").rstrip("/")
    norm_cwd = cwd.replace("\\", "/").rstrip("/")
    windows = os.name == "nt" or (len(norm_cwd) > 1 and norm_cwd[1] == ":")
    same = norm_path.lower().startswith(norm_cwd.lower() + "/") if windows else norm_path.startswith(norm_cwd + "/")
    if not same:
        return path
    rel = norm_path[len(norm_cwd) + 1 :]
    return rel if forward else rel.replace("/", "\\")


_ARG_KEYS = (
    "command",
    "file_path",
    "notebook_path",
    "path",
    "pattern",
    "url",
    "query",
    "description",
    "prompt",
    "skill",
    "name",
)


def short_args(value: dict[str, Any] | str | None, cwd: str | None = None, limit: int = 80) -> str:
    """The few words that say what a step acts on, for the `Tool(...)` head line."""
    if value is None:
        return ""
    if isinstance(value, str):
        return _one_line(value, limit)
    if not isinstance(value, dict):
        return _one_line(str(value), limit)
    asked = value.get("questions")
    if isinstance(asked, list) and asked and all(isinstance(q, dict) for q in asked):  # a question tool's call
        return _one_line(", ".join(str(q.get("header") or q.get("question") or "") for q in asked), limit)
    for key in _ARG_KEYS:
        item = value.get(key)
        if isinstance(item, str) and item.strip():
            if key in ("file_path", "notebook_path", "path"):
                item = short_path(item, cwd)
            return _one_line(item, limit)
    for item in value.values():
        if isinstance(item, str) and item.strip():
            return _one_line(short_path(item, cwd), limit)
    if not value:
        return ""
    try:
        return _one_line(json.dumps(value, ensure_ascii=False), limit)
    except (TypeError, ValueError):
        return ""


def tool_title(name: str) -> str:
    """A tool's name as it is shown: an agent's plain `read_file` as "Read file"; an MCP tool, `mcp__server__tool` on
    Claude Code and `server.tool` on the others, as "server - tool (MCP)"; any other name as it is."""
    mcp = re.fullmatch(r"mcp__(.+?)__(.+)|([\w-]+)\.([\w-]+)", name)
    if mcp:
        return f"{mcp[1] or mcp[3]} - {mcp[2] or mcp[4]} (MCP)"
    return name.replace("_", " ").capitalize() if re.fullmatch(r"[a-z]+(?:_[a-z]+)+", name) else name


def bridge_words(name: str, output: str) -> list[str] | None:
    """What a call of the bridge's `run`, `jobs` or `cancel` gave, in words: each job with its state, and its reply or
    its error under it. None for any other tool, or a result that does not read as one."""
    if not re.fullmatch(r"(?:mcp__agent-bridge__|agent-bridge\.)(?:run|jobs|cancel)", name):
        return None
    try:
        report = json.loads(output)
    except ValueError:
        return None
    jobs = report.get("jobs", [report]) if isinstance(report, dict) else None
    if not isinstance(jobs, list) or not jobs or not all(isinstance(j, dict) and j.get("job_id") for j in jobs):
        return None
    lines = []
    for job in jobs:
        facts = (job.get("label"), job["job_id"], job.get("model"), job.get("status"))
        lines.append(" · ".join(str(fact) for fact in facts if fact))
        said = job.get("response") or job.get("error")
        lines += str(said).strip().splitlines() if said else []
    return lines


def plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


# Terminal escape sequences: CSI with its parameters, OSC up to BEL or ST, the string escapes, the 8-bit
# CSI, then any other escape (`ESC ( B` as `tput sgr0` writes it, `ESC 7`, `ESC =`, `ESC c`), so no ESC
# byte reaches the screen.
_ESCAPE = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]"
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?"
    r"|\x1b[PX^_][^\x1b]*(?:\x1b\\)?"
    r"|\x9b[0-?]*[ -/]*[@-~]"
    r"|\x1b[ -/]*[0-Z\\-~]"  # not `[`: a CSI still cut off at the end is left to the pattern below
)
# A CSI cut off at the end of the output so far: the rest of it is still on its way.
_ESCAPE_UNFINISHED = re.compile(r"(?:\x1b\[?|\x9b)[0-?]*[ -/]*\Z")


def _overwritten(line: str) -> str:
    """One line as a terminal leaves it: a carriage return goes back to the line's start, and what follows
    writes over what was there."""
    if "\r" not in line:
        return line
    shown = ""
    for part in line.split("\r"):
        shown = part + shown[len(part):]
    return shown


def live_lines(text: str) -> list[str]:
    """The lines of a running command's output so far, as a terminal would show them: escape sequences
    left out (a cut-off one at the end too), carriage returns applied, blank lines at the end dropped.
    Only a line feed ends a line: a lone carriage return does not."""
    text = _ESCAPE_UNFINISHED.sub("", _ESCAPE.sub("", text))
    lines = [_overwritten(line) for line in text.replace("\r\n", "\n").split("\n")]
    while lines and not lines[-1].strip():
        lines.pop()
    return lines


# --- Diffs -----------------------------------------------------------------------------------------


@dataclass(frozen=True)
class DiffLine:
    sign: str  # "+", "-" or " "
    number: int | None
    text: str


_HUNK = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")
_CAT_N = re.compile(r"^\s*(\d+)[\t→](.*)$")


def parse_unified_diff(text: str) -> list[DiffLine] | None:
    """Lines of a unified diff, numbered from its hunk headers; None when `text` holds no hunk."""
    if not text or "@@" not in text:
        return None
    lines: list[DiffLine] = []
    old_no = new_no = 0
    seen = False
    for raw in text.splitlines():
        match = _HUNK.match(raw)
        if match:
            old_no, new_no = int(match.group(1)), int(match.group(2))
            seen = True
            continue
        if not seen or raw.startswith(("---", "+++")):
            continue
        if raw.startswith("+"):
            lines.append(DiffLine("+", new_no, raw[1:]))
            new_no += 1
        elif raw.startswith("-"):
            lines.append(DiffLine("-", old_no, raw[1:]))
            old_no += 1
        elif raw.startswith(" ") or raw == "":
            lines.append(DiffLine(" ", new_no, raw[1:]))
            old_no += 1
            new_no += 1
    return lines if seen else None


def diff_strings(old: str, new: str, start: int | None = 1) -> list[DiffLine]:
    """A line diff of two snippets, numbered from `start` (the snippet's first line in the file); None: not known, so
    the lines carry no number."""
    a, b = old.splitlines(), new.splitlines()
    out: list[DiffLine] = []
    old_no = new_no = start or 0
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(a=a, b=b, autojunk=False).get_opcodes():
        if tag == "equal":
            for line in a[i1:i2]:
                out.append(DiffLine(" ", new_no, line))
                old_no += 1
                new_no += 1
            continue
        for line in a[i1:i2]:
            out.append(DiffLine("-", old_no, line))
            old_no += 1
        for line in b[j1:j2]:
            out.append(DiffLine("+", new_no, line))
            new_no += 1
    return out if start is not None else [DiffLine(line.sign, None, line.text) for line in out]


def _first_line_number(listing: str | None, first_new_line: str) -> int | None:
    """Where the edited snippet starts, read from a `cat -n` style listing in the tool's output; None: not said."""
    if not listing or not first_new_line.strip():
        return None
    for raw in listing.splitlines():
        match = _CAT_N.match(raw)
        if match and match.group(2).rstrip() == first_new_line.rstrip():
            return int(match.group(1))
    return None


def diff_for_edit(call_input: dict[str, Any] | str | None, text: str | None) -> list[DiffLine] | None:
    """The diff of one edit, from whatever the route gave: a unified diff, or the old and new text."""
    parsed = parse_unified_diff(text or "")
    if parsed is not None:
        return parsed
    if isinstance(call_input, str):
        return parse_unified_diff(call_input)
    if not isinstance(call_input, dict):
        return None
    for key in ("diff", "patch", "unified_diff"):
        value = call_input.get(key)
        if isinstance(value, str):
            parsed = parse_unified_diff(value)
            if parsed is not None:
                return parsed
    pairs: list[tuple[str, str]] = []
    if isinstance(call_input.get("old_string"), str) and isinstance(call_input.get("new_string"), str):
        pairs.append((call_input["old_string"], call_input["new_string"]))
    edits = call_input.get("edits")
    if isinstance(edits, list):
        for edit in edits:
            if isinstance(edit, dict) and isinstance(edit.get("old_string"), str) and isinstance(edit.get("new_string"), str):
                pairs.append((edit["old_string"], edit["new_string"]))
    if pairs:
        out: list[DiffLine] = []
        for old, new in pairs:
            first = new.splitlines()[0] if new.splitlines() else ""
            out.extend(diff_strings(old, new, _first_line_number(text, first)))
        return out
    content = call_input.get("content")
    if isinstance(content, str):
        return [DiffLine("+", n, line) for n, line in enumerate(content.splitlines(), 1)]
    return None


# The palette's colour for each kind of code in a diff, the first that fits; code of no kind here is in TEXT.
_CODE_COLOURS = ((Token.Comment, "DIM"), (Token.Keyword, "SHELL"), (Token.Operator, "SHELL"),
                 (Token.Literal.String, "WARNING"), (Token.Literal.Number, "ACCEPT_EDITS"),
                 (Token.Name.Function, "SUCCESS"), (Token.Name.Class, "SUCCESS"), (Token.Name.Decorator, "SUCCESS"),
                 (Token.Name.Builtin, "LIST_MARK"), (Token.Name.Tag, "SHELL"), (Token.Name.Attribute, "SUCCESS"))


class DiffCode(SyntaxTheme):
    """A diff's code in the colours of the theme in use, on whatever background its line has."""

    def get_style_for_token(self, token_type: Any) -> Style:
        name = next((name for kind, name in _CODE_COLOURS if token_type in kind), "TEXT")
        return Style(color=getattr(theme, name))

    def get_background_style(self) -> Style:
        return Style()


class DiffRender:
    """Diff lines on full-width coloured backgrounds, with line numbers, the code in its language's colours when
    `path` names one."""

    def __init__(self, lines: list[DiffLine], hidden: int = 0, *, path: str = "") -> None:
        self.lines = lines
        self.hidden = hidden
        self.path = path
        self._code: list[Text] | None = None

    def _coloured(self) -> list[Text] | None:
        """The lines' code highlighted as one text; None for a file of no known language or too much to colour."""
        if self._code is None and self.path and len(self.lines) <= HIGHLIGHT_LINES:
            source = "\n".join(line.text.expandtabs(4) for line in self.lines)
            lexer = Syntax.guess_lexer(self.path, source)
            if lexer not in ("default", "text") and len(source) <= HIGHLIGHT_CHARS:
                found = Syntax(source, lexer, theme=DiffCode()).highlight(source)
                self._code = list(found.split("\n", allow_blank=True))
        return self._code

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        width = max(10, options.max_width)
        numbers = [line.number for line in self.lines if line.number is not None]
        digits = len(str(max(numbers))) if numbers else 1
        added = Style(bgcolor=theme.DIFF_ADDED_BG, color=theme.TEXT)
        removed = Style(bgcolor=theme.DIFF_REMOVED_BG, color=theme.TEXT)
        context = Style(color=theme.DIM)
        coloured = self._coloured()
        for index, line in enumerate(self.lines):
            number = "" if line.number is None else str(line.number)
            style, mark = {"+": (added, theme.SUCCESS), "-": (removed, theme.ERROR)}.get(line.sign, (context, theme.DIM))
            body = Text().append(f"{number:>{digits}} {line.sign} ", Style(color=mark))
            if coloured is not None and index < len(coloured):
                body.append_text(coloured[index])
            else:
                body.append(line.text.expandtabs(4))
            body.truncate(width, overflow="ellipsis", pad=line.sign != " ")
            body.no_wrap, body.end = True, ""
            for segment in body.render(console):
                yield Segment(segment.text, style + segment.style if segment.style else style)
            yield Segment.line()
        if self.hidden:
            yield Segment(f"… +{plural(self.hidden, 'line')} (ctrl+o to expand)", context)
            yield Segment.line()


# --- Rows ------------------------------------------------------------------------------------------


class Row:
    """Mixin for every transcript row."""

    expanded: bool = False

    def set_expanded(self, expanded: bool) -> None:
        self.expanded = expanded

    def redraw(self) -> None:
        """Draws the row again with the theme's colours now (`ChatApp.apply_theme`). A row whose text carries no colour
        of its own takes its colours from the stylesheet and has nothing to do here."""


class WelcomeBox(Static, Row):
    """The header at the top of a conversation: abc's mark, and beside it the version, the model and the folder. With a
    scene's look in use (`theme.look`) the mark is the look's small moving picture (`scene.avatar_lines`), at `frame`."""

    def __init__(self) -> None:
        super().__init__(classes="row")
        self.styles.margin = (0, 0, 0, 0)
        self.facts: dict[str, str] = {}
        self.frame = 0

    def step(self, frame: int) -> None:
        """Draws the picture at another frame; nothing changes with no look in use."""
        if theme.look() is not None and frame != self.frame:
            self.frame = frame
            self.show(self.facts, layout=False)  # the same size: only this row is drawn again, not the screen laid out

    def show(self, facts: dict[str, str], *, layout: bool = True) -> None:
        self.facts = facts
        model, effort = facts.get("model", ""), facts.get("effort", "")
        using = f"{model} with {effort} effort" if model and effort else model
        beside: tuple[list[tuple[str, str]], ...] = (
            [("abc", "bold"), (f" v{facts.get('version', '')}", theme.DIM)],
            [(" · ".join(part for part in (using, facts.get("agent", "")) if part), theme.DIM)],
            [(facts.get("folder", ""), theme.DIM)],
        )
        parts: list[tuple[str, str] | str] = []
        look = theme.look()
        if look is None:
            marks: list[list[tuple[str, str]]] = [[(f"{mark}", theme.BRAND)] for mark in theme.MARK]
        else:
            from agent_bridge.chat import scene

            marks = scene.avatar_lines(theme.LOOKS[look].family, self.frame)
        for index, (mark, words) in enumerate(zip(marks, beside, strict=True)):
            parts.append(("\n" if index else "") + " ")
            parts.extend(mark)
            parts.append("  ")
            parts.extend(words)
        self.update(Content.assemble(*parts), layout=layout)

    def redraw(self) -> None:
        self.show(self.facts)


class UserRow(Static, Row):
    def __init__(self, text: str, nested: bool = False) -> None:
        super().__init__(classes="row nested" if nested else "row")
        self.text = text
        lines = text.splitlines() or [""]
        body = "\n".join([f"> {lines[0]}"] + [f"  {line}" for line in lines[1:]])
        self.update(Content(body))


class MarkerRow(Static, Row):
    def __init__(self, text: str, nested: bool = False) -> None:
        super().__init__(Content(text), classes="row nested" if nested else "row")


class NoticeRow(Static, Row):
    def __init__(self, text: str, nested: bool = False) -> None:
        super().__init__(Content(f"  {theme.RESULT}  {text}"), classes="row nested" if nested else "row")


class UsageRow(Static, Row):
    """The panel `/usage` adds: one row, drawn again whole in place as the answers come. `limits_line` is what its
    limits part says in place of the windows (waiting for the read, or the read's refusal); None shows the windows.
    `ended` marks a panel asked for once the session had ended."""

    def __init__(self) -> None:
        super().__init__(classes="row")
        self.text = ""
        self.limits_line: str | None = None
        self.ended = False
        self.trace_lines: list[str] = []  # abc's own record of the session (`trace.py`), under the rest

    def show(self, text: str) -> None:
        self.text = text
        self.update(Content(f"  {theme.RESULT}  {text}"))


class DimRow(Static, Row):
    """One quiet line about the session itself: a `Notice`, and the lines around a reopened session's history."""

    def __init__(self, text: str) -> None:
        super().__init__(Content.styled(f"  {text}", theme.DIM), classes="row")
        self.text = text

    def redraw(self) -> None:
        self.update(Content.styled(f"  {self.text}", theme.DIM))


class TaskAnswerRow(Static, Row):
    """The answer a run of a sub-agent ended with (contract rule 14), in the conversation: a line naming whose it
    is, in its row's colour, then its text under a bar, so it is never read as the agent's own message."""

    def __init__(self, who: str, text: str, colour: str, *, task_id: str | None = None, kind: str = "",
                 label: str = "", named: bool = True) -> None:
        super().__init__(classes="row")
        self.text = text
        self.colour = colour
        self.task_id = task_id
        self.kind, self.label = kind, label  # what `who` was made of, for a name that comes later (`renamed`)
        self.named = named  # whether `who` carries the sub-agent's name
        self._draw(who)

    def _draw(self, who: str) -> None:
        self.who = who
        lines = self.text.splitlines() or [""]
        parts: list[tuple[str, str] | str] = [(f"{theme.BULLET} ", self.colour), (f"{who} answered", theme.TEXT)]
        for line in lines:
            parts += ["\n", ("  │ ", self.colour), line]
        self.update(Content.assemble(*parts))

    def renamed(self, who: str) -> None:
        """The sub-agent's name came after this answer was posted: the line naming whose it is now has it."""
        self.named = True
        self._draw(who)

    def redraw(self) -> None:
        self._draw(self.who)


class ErrorRow(Static, Row):
    def __init__(self, text: str, nested: bool = False) -> None:
        lines = (text or "").splitlines() or [""]
        body = "\n".join([f"{theme.BULLET} {lines[0]}"] + [f"  {line}" for line in lines[1:]])
        super().__init__(Content(body), classes="row nested" if nested else "row")
        self.text = text


class ThinkingRow(Static, Row):
    def __init__(self, item_id: str | None, nested: bool = False, expanded: bool = False) -> None:
        super().__init__(classes="row nested" if nested else "row")
        self.item_id = item_id
        self.text = ""
        self.expanded = expanded
        self._draw()

    def add(self, delta: str) -> None:
        self.text += delta
        if self.expanded:
            self._draw()

    def replace(self, text: str) -> None:
        self.text = text
        self._draw()

    def set_expanded(self, expanded: bool) -> None:
        if expanded != self.expanded:
            self.expanded = expanded
            self._draw()

    def _draw(self) -> None:
        head = f"{theme.THINKING} Thinking…"
        if not self.expanded or not self.text.strip():
            self.update(Content(head))
            return
        lines = self.text.strip().splitlines()[:EXPANDED_LINE_CAP]
        self.update(Content("\n".join([head] + [f"  {line}" for line in lines])))


class CodeFence(MarkdownFence):
    """A code block whose plain text, what the highlighter gives no colour of its own, is drawn in the theme's text
    colour. Textual gives it `$text`, a colour worked out to contrast with the background, and takes the terminal's
    own background for black: white, the dark theme's text colour, and unreadable on a light terminal. It is
    highlighted again, with the theme in use, each time its style changes (`notify_style_update`)."""

    @classmethod
    def highlight(cls, code: str, language: str, ansi: bool = False, dark: bool = False) -> Content:
        content = super().highlight(code, language, ansi, dark)
        spans = [Span(span.start, span.end, theme.TEXT) if span.style == TEXTUAL_TEXT else span
                 for span in content.spans]
        return Content(content.plain, spans)


def _name_file_links(state: StateCore) -> None:
    """A link to a file on this computer (agy writes them) becomes its text, in the colour of code. It is no link: a
    click would hand a path of the model's choosing to the system to open, a program included."""
    for block in state.tokens:
        kept: list[Any] = []
        in_file = False
        for token in block.children or ():
            if token.type == "link_open" and str(token.attrGet("href") or "").lower().startswith("file:"):
                in_file = True
            elif token.type == "link_close" and in_file:
                in_file = False
            else:
                if in_file and token.type == "text":
                    token.type, token.tag = "code_inline", "code"
                kept.append(token)
        if block.children:
            block.children = kept


def _parser() -> MarkdownIt:
    """Textual's own parser, which leaves a `file:` link as it was typed, with those links named instead."""
    parser = MarkdownIt("gfm-like")
    usual = parser.validateLink
    parser.validateLink = lambda url: url.strip().lower().startswith("file:") or usual(url)  # type: ignore[method-assign]
    parser.core.ruler.push("name_file_links", _name_file_links)
    return parser


class ChatMarkdown(Markdown):
    """Textual's Markdown with abc's code block and its own showing of file links. Every Markdown abc shows is one."""

    BLOCKS = {**Markdown.BLOCKS, "fence": CodeFence, "code_block": CodeFence}

    def __init__(self, markdown: str | None = None) -> None:
        super().__init__(markdown, parser_factory=_parser)


class AssistantRow(Widget, Row):
    """`● ` and the Markdown of one assistant message. Only this row re-renders while it streams."""

    def __init__(self, item_id: str | None, nested: bool = False, text: str = "") -> None:
        super().__init__(classes="row nested" if nested else "row")
        self.item_id = item_id
        self.text = text
        self.markdown = ChatMarkdown(text)
        self._stream: Any = None

    def compose(self) -> Iterable[Widget]:
        yield Static(Content(f"{theme.BULLET} "), classes="gutter")
        yield self.markdown

    def set_text_unmounted(self, text: str) -> None:
        """Give the row its text before it is on screen (a batch of rows built ahead of mounting)."""
        self.text = text
        self.markdown = ChatMarkdown(text)

    async def add(self, delta: str) -> None:
        if not delta:
            return
        self.text += delta
        if self._stream is None:
            self._stream = Markdown.get_stream(self.markdown)
        await self._stream.write(delta)

    async def replace(self, text: str) -> None:
        await self.finish()
        if text == self.text and self.markdown.source == text:
            return
        self.text = text
        await self.markdown.update(text)

    async def finish(self) -> None:
        stream, self._stream = self._stream, None
        if stream is not None:
            await stream.stop()


IN_BACKGROUND = "Running in the background (ctrl+t or a click on its row opens it)"


class StepRow(Vertical, Row):
    """A tool call or a command, with its result under it; an edit with its diff."""

    def __init__(
        self,
        item_id: str | None,
        name: str,
        args: str,
        *,
        call_input: dict[str, Any] | str | None = None,
        nested: bool = False,
        expanded: bool = False,
    ) -> None:
        super().__init__(classes="row nested step" if nested else "row step")
        self.item_id = item_id
        self.tool_name = name
        self.args = args
        self.call_input = call_input
        self.state = "running"  # running, ok, error, closed
        self.output: str | None = None
        self.summary: str | None = None
        self.diff: list[DiffLine] | None = None
        self.expanded = expanded
        self.live = ""  # the end of a running command's output as it came, at most LIVE_TAIL_CHARS
        self._live_timer: Timer | None = None  # the redraw waiting for more output to come in
        self.head = Static(classes="head")
        self.result = Static(classes="result")
        self.diff_view = Static(classes="diff")
        self.kids = Vertical(classes="kids")
        self.diff_view.display = False
        self._draw()

    def compose(self) -> Iterable[Widget]:
        yield self.head
        yield self.result
        yield self.diff_view
        yield self.kids

    # --- state changes ---

    def on_click(self, event: events.Click) -> None:
        """A click shows all of this step, or its first lines again; Ctrl+O does it for every step."""
        if clicks.plain(self, event):
            event.stop()
            self.set_expanded(not self.expanded)

    def add_output(self, text: str) -> None:
        """More of a running command's output. Pieces do not follow lines, so they are joined first, and
        only the end of the joined text is kept. A burst of pieces costs one redraw, after it."""
        if self.state != "running" or not text:
            return  # a step that has ended shows its result or its reason, which nothing late may change
        live = self.live + text
        if len(live) > LIVE_TAIL_CHARS:
            live = live[-LIVE_TAIL_CHARS:]
            start = live.find("\n")
            if 0 <= start < len(live) - 1:
                live = live[start + 1:]  # from a line's start, so the first line kept is not a fragment
        self.live = live
        if self._live_timer is None:
            self._live_timer = self.set_timer(LIVE_REDRAW_SECONDS, self._redraw_live)

    def _redraw_live(self) -> None:
        self._live_timer = None
        if self.state == "running":  # an ended row was drawn by finish() or close(): nothing left to redraw
            self._draw()

    def finish(self, output: str | None, *, failed: bool, exit_code: int | None = None) -> None:
        self.state = "error" if failed else "ok"
        self.output = output
        if failed and exit_code not in (None, 0) and not (output or "").strip():
            self.output = f"Exit code {exit_code}"
        self.live = ""  # the result's output is the whole of it; the pieces were a lossy preview
        self._draw()

    def edited(self, path: str | None, text: str | None, status: str | None, cwd: str | None) -> None:
        shown = short_path(path, cwd) if path else self.args
        kind = (text or "").strip().lower()
        verb, done = ("Update", "Updated")
        if kind in ("add", "create", "created"):
            verb, done = ("Create", "Created")
        elif kind in ("delete", "remove", "deleted"):
            verb, done = ("Delete", "Deleted")
        elif isinstance(self.call_input, dict) and "content" in self.call_input and "old_string" not in self.call_input \
                and parse_unified_diff(text or "") is None:  # with a patch, the file was there before
            verb, done = ("Write", "Wrote")
        self.tool_name, self.args = verb, shown
        self.diff = diff_for_edit(self.call_input, text)
        failed = (status or "").lower() in ("error", "failed")
        self.state = "error" if failed else "ok"
        if failed:
            self.summary = _one_line(text or "The edit failed")
        elif self.diff is not None:
            adds = sum(1 for line in self.diff if line.sign == "+")
            dels = sum(1 for line in self.diff if line.sign == "-")
            if verb == "Write":
                self.summary = f"Wrote {plural(adds, 'line')} to {shown}"
            else:
                self.summary = f"{done} {shown} with {plural(adds, 'addition')} and {plural(dels, 'removal')}"
        else:
            self.summary = f"{done} {shown}"
        self.live = ""
        self._draw()

    def close(self, reason: str) -> None:
        """The turn ended before this step reported a result. Output shown so far stays, the reason under it."""
        if self.state != "running":
            return
        self.state = "closed"
        self.summary = reason
        self._draw()

    def set_expanded(self, expanded: bool) -> None:
        if expanded != self.expanded:
            self.expanded = expanded
            self._draw()

    def redraw(self) -> None:
        self._draw()

    # --- drawing ---

    def bullet_colour(self) -> str:
        return {"ok": theme.SUCCESS, "error": theme.ERROR}.get(self.state, theme.DIM)

    def result_lines(self) -> list[str]:
        if self.summary is not None:
            return [self.summary]
        if self.state == "running":
            return ["Running…"]
        text = (self.output or "").rstrip("\n")
        if not text.strip():
            return ["(No content)"]
        if launches.is_launch(self.tool_name) and launches.RESULT.match(text) and not self.expanded:
            return [IN_BACKGROUND]
        words = None if self.expanded else bridge_words(self.tool_name, text)
        return words or text.splitlines()

    def live_shown(self) -> list[str]:
        """The newest lines of a running or stopped command's output that the row shows; none before any
        visible output. A result clears the output kept (`finish`), so a finished row has none."""
        if not self.live:
            return []
        return live_lines(self.live)[-(EXPANDED_LINE_CAP if self.expanded else LIVE_LINES):]

    def _draw(self) -> None:
        name, args, agent = launches.step_words(self.tool_name, self.call_input) or (
            tool_title(self.tool_name), self.args, "")
        self.head.update(Content.assemble((f"{theme.BULLET} ", self.bullet_colour()), (name, "bold"),
                                          f"({args})" if args else "", (f"  {agent}", theme.DIM) if agent else ""))
        lines = self.result_lines()
        colour = theme.ERROR if self.state == "error" else theme.DIM
        live = self.live_shown()
        if live:
            # The tail, in place of "Running…", and a stopped command's reason under it. No count of the
            # lines above: the kept output is cut and its pieces lossy, so no count would be true.
            shown, hidden = live + ([self.summary] if self.state == "closed" and self.summary else []), 0
        elif self.expanded:
            shown, hidden = lines[:EXPANDED_LINE_CAP], max(0, len(lines) - EXPANDED_LINE_CAP)
        else:
            shown, hidden = lines[:CUT_LINES], max(0, len(lines) - CUT_LINES)
        body = [f"  {theme.RESULT}  {shown[0]}"] + [f"     {line}" for line in shown[1:]]
        parts: list[tuple[str, str] | str] = [("\n".join(body), colour)]
        if hidden:
            more = "(ctrl+o to expand)" if not self.expanded else "more"
            parts.append((f" … +{plural(hidden, 'line')} {more}", theme.DIM))
        self.result.update(Content.assemble(*parts))
        if self.diff:
            limit = EXPANDED_LINE_CAP if self.expanded else DIFF_CUT
            self.diff_view.update(DiffRender(self.diff[:limit], max(0, len(self.diff) - limit), path=self.args))
            self.diff_view.display = True


class FoldRow(Static, Row):
    """One dim line for finished reads, searches and commands that came one after another: "Read 2 files, ran 1 shell
    command". Ctrl+O shows the steps in its place. Steps and line are hidden by the class `folded` (no height), not by
    `display`, which the transcript sets on every row of a block as it freezes and thaws it."""

    LOOKUPS = "lookup"  # the agent finding its own tools: nothing the owner asked for, so the line does not name it
    KINDS = {"read": ("read", "file"), "search": ("searched for", "pattern"), "list": ("listed", "folder"),
             "command": ("ran", "shell command")}
    TOOLS = {"Read": "read", "read_file": "read", "view_file": "read", "Grep": "search", "Glob": "search",
             "grep_search": "search", "find_by_name": "search", "list_dir": "list", "Bash": "command",
             "PowerShell": "command", "Shell": "command", "shell": "command", "run_command": "command",
             "ToolSearch": LOOKUPS}

    @classmethod
    def kind_of(cls, step: StepRow) -> str | None:
        return cls.TOOLS.get(step.tool_name)

    def __init__(self, steps: Sequence[StepRow], *, expanded: bool) -> None:
        super().__init__(classes="row")
        self.steps = list(steps)
        counts = {kind: 0 for kind in (*self.KINDS, self.LOOKUPS)}
        files = set()
        for step in self.steps:
            kind = self.kind_of(step) or "command"
            if kind == "read":
                files.add(step.args)
            counts[kind] += 1
        counts["read"] = len(files)  # a file read in parts is one file
        del counts[self.LOOKUPS]
        words = ", ".join(f"{self.KINDS[kind][0]} {plural(count, self.KINDS[kind][1])}"
                          for kind, count in counts.items() if count)
        self.text = words[:1].upper() + words[1:]
        self.opened = False  # by a click on it: its steps show under it
        self.redraw()
        self.set_expanded(expanded)

    def redraw(self) -> None:
        self.update(Content.styled(f"  {self.text} ({'click to fold' if self.opened else 'ctrl+o to expand'})", theme.DIM))

    def on_click(self, event: events.Click) -> None:
        """A click shows this line's steps under it, and hides them again."""
        if clicks.plain(self, event):
            event.stop()
            self.opened = not self.opened
            self.redraw()
            for step in self.steps:
                step.set_class(not self.opened, "folded")

    def set_expanded(self, expanded: bool) -> None:
        if self.opened:
            self.opened = False
            self.redraw()
        self.set_class(expanded or not self.text, "folded")
        for step in self.steps:
            step.set_class(not expanded, "folded")


def warm_markdown() -> None:
    """Parse a few links on this thread before any row parses one on a worker thread.

    Textual parses each Markdown widget on a thread pool. The URL tables under the parser (in
    `mdurl`) are filled on first use, without a lock, so two rows mounted together as the first
    Markdown of the process could read a half-built table and raise IndexError, which ends the
    app. One parse here builds the tables first. A sub-agent opened on a long log mounts many text
    rows at once, which is how this was met.
    """
    from markdown_it import MarkdownIt

    MarkdownIt("gfm-like").parse("[a](http://example.invalid/a%20b) <http://example.invalid/c%20d> www.example.invalid/e")


# --- The scroller ----------------------------------------------------------------------------------


def settle_memory() -> None:
    """Keep the collector off the settled transcript.

    A long transcript is a large, long-lived object graph. Python's full collections walk all of it,
    which at a few thousand rows takes about a second each time: a stall while typing. Once rows are
    settled (their block froze), collect what is garbage now and move everything left into the
    permanent generation, so later collections only walk what is new. Reference counting still frees
    those objects; `Transcript.clear_rows` unfreezes before rows are removed so cycles among them can
    be collected too.
    """
    gc.collect()
    gc.freeze()


class TranscriptBlock(Vertical):
    def __init__(self) -> None:
        super().__init__()
        self.frozen = False
        self.frozen_height = 0

    def freeze(self) -> bool:
        if self.frozen or not self.children:
            return False
        height = self.region.height
        if height <= 0:
            return False
        self.frozen_height = height
        self.styles.height = height
        for child in self.children:
            child.display = False
        self.frozen = True
        return True

    def thaw(self) -> None:
        if not self.frozen:
            return
        for child in self.children:
            child.display = True
        self.styles.height = "auto"
        self.frozen = False

    def on_resize(self) -> None:
        # A thawed block gets its real height one layout later than thaw(): tell the transcript then.
        parent = self.parent
        if isinstance(parent, Transcript):
            parent.block_resized()


class Transcript(VerticalScroll):
    """Follows the newest text until the user scrolls up; Ctrl+End follows again. A conversation shorter than the
    window starts at its top: a view that follows is scrolled so that its content ends at the bottom edge, short
    content too, so an empty `floor`, as tall as the window and on a layer of its own, is under the rows."""

    can_focus = False

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.blocks: list[TranscriptBlock] = []
        self.row_count = 0
        self._freeze_scheduled = False
        # The text to keep in place while thawed blocks above the view settle: the block at the top of
        # the view and how far into it the view starts. Held until the view is scrolled by anything else.
        self._held: tuple[TranscriptBlock, float] | None = None
        self._held_y = 0.0

    def compose(self) -> Iterable[Widget]:
        yield Static(classes="floor")

    # --- following ---

    @property
    def following(self) -> bool:
        return self.is_anchored and not self._anchor_released

    def follow(self) -> None:
        self.anchor()
        self.scroll_end(animate=False, immediate=True)

    # --- rows ---

    async def add_row(self, row: Widget) -> Widget:
        if not self.blocks or len(self.blocks[-1].children) >= BLOCK_SIZE:
            block = TranscriptBlock()
            self.blocks.append(block)
            await self.mount(block)
            self.schedule_freeze()
        await self.blocks[-1].mount(row)
        self.row_count += 1
        return row

    async def add_rows(self, rows: list[Widget]) -> None:
        """Add many finished rows at once (a resumed session, a long paste of history)."""
        rows = list(rows)
        while rows:
            if not self.blocks or len(self.blocks[-1].children) >= BLOCK_SIZE:
                block = TranscriptBlock()
                self.blocks.append(block)
                await self.mount(block)
                self.schedule_freeze()
            room = BLOCK_SIZE - len(self.blocks[-1].children)
            batch, rows = rows[:room], rows[room:]
            await self.blocks[-1].mount_all(batch)
            self.row_count += len(batch)

    async def clear_rows(self, keep: Widget | None = None) -> None:
        gc.unfreeze()  # the rows going away were settled; let the collector see them again
        self._held = None
        blocks, self.blocks = self.blocks, []
        self.row_count = 0
        for block in blocks:
            await block.remove()
        if keep is not None:
            await self.add_row(keep)

    def rows(self) -> list[Widget]:
        return [row for block in self.blocks for row in block.children]

    # --- freezing ---

    def schedule_freeze(self) -> None:
        if not self._freeze_scheduled:
            self._freeze_scheduled = True
            self.call_after_refresh(self._update_freezing)

    def watch_scroll_y(self, old_value: float, new_value: float) -> None:
        super().watch_scroll_y(old_value, new_value)
        if self._held is not None and abs(new_value - self._held_y) >= 1:
            self._held = None  # the user (or the tail) moved the view: nothing to hold any more
        if len(self.blocks) > 1:
            self.schedule_freeze()

    def on_resize(self) -> None:
        self.schedule_freeze()

    def _update_freezing(self) -> None:
        self._freeze_scheduled = False
        if len(self.blocks) < 2:
            return
        view_top = self.scroll_y
        height = max(1, self.size.height)
        margin = height
        low, high = view_top - margin, view_top + height + margin
        anchor: tuple[TranscriptBlock, float] | None = None
        thawed_above = False
        froze = False
        last = self.blocks[-1]
        for block in self.blocks:
            region = block.virtual_region
            if anchor is None and region.bottom > view_top:
                anchor = (block, view_top - region.y)  # the block at the top of the view
            near = region.bottom >= low and region.y <= high
            if block is last or near:
                if block.frozen:
                    block.thaw()
                    thawed_above = thawed_above or region.bottom <= view_top
            elif not block.frozen:
                froze = block.freeze() or froze
        if froze:
            settle_memory()
        if thawed_above and anchor is not None and not self.following:
            self._held, self._held_y = anchor, view_top
            self.call_after_refresh(self._keep_anchor)

    def block_resized(self) -> None:
        """A block took a new height. If text is being held in place, put it back once that is laid out."""
        if self._held is not None:
            self.call_after_refresh(self._keep_anchor)

    def _keep_anchor(self) -> None:
        """Blocks above the view changed height as they thawed: put the text in view back in place.

        One attempt is not enough: this can run before the thawed blocks have their real height, so it
        runs again each time a block is resized, until the view is scrolled by something else.
        """
        held = self._held
        if held is None:
            return
        block, offset = held
        if not block.is_attached or self.following:
            self._held = None
            return
        target = block.virtual_region.y + offset
        if abs(target - self.scroll_y) >= 1:
            self._held_y = target
            self.scroll_to(y=target, animate=False, immediate=True, release_anchor=False)

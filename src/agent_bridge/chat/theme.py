"""The look: every colour and glyph the screen uses, in one place, and the stylesheet built from them.

The colours come in palettes, one for each theme abc has: `dark` for a dark terminal background and `light` for a white
or pale one. The screen never paints its own background (`background: ansi_default`): it draws on the terminal's, so the
theme is the one that reads on it. `use(name)` sets the module's colour names (`TEXT`, `DIM`, ...) to that palette and
builds again everything made from them (`MODE_COLOURS` and the stylesheet `CSS`). The rest of abc reads `theme.NAME`
when it draws, never once at import, so the next draw after a switch has the new colours; the screen draws what is
already up once more (`ChatApp.apply_theme`). The process has one theme at a time.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

# --- Colours ---------------------------------------------------------------------------------------

# Dark theme, the values Claude Code's own terminal UI uses.
DARK: Mapping[str, str | tuple[str, ...]] = MappingProxyType({
    "BRAND": "#D77757",  # rgb(215,119,87): working glyph, welcome box
    "BRAND_SHIMMER": "#EB9F7F",  # rgb(235,159,127): the bright phase of the working glyph
    "TEXT": "#FFFFFF",
    "DIM": "#999999",  # rgb(153,153,153) "inactive": hints, result lines
    "SUBTLE": "#505050",  # rgb(80,80,80): faint rules, separators, the scrollbar
    "PROMPT_BORDER": "#888888",  # rgb(136,136,136): the prompt box in default mode
    "ACCENT": "#B1B9F9",  # rgb(177,185,249) "permission"/"suggestion": approvals, selected menu rows
    "PLAN": "#48968C",
    "ACCEPT_EDITS": "#AF87FF",
    "SHELL": "#FD5DB1",  # rgb(253,93,177): reserved for a shell-mode prompt
    "SUCCESS": "#4EBA65",
    "ERROR": "#FF6B80",
    "WARNING": "#FFC107",
    "BYPASS": "#FF6B80",  # ERROR
    "DIFF_ADDED_BG": "#022800",
    "DIFF_REMOVED_BG": "#3D0100",
    "DIFF_ADDED_WORD": "#38A660",
    "DIFF_REMOVED_WORD": "#B3596B",
    "USER_BG": "#373737",  # rgb(55,55,55): behind a user message
    "SELECTION_BG": "#264F78",
    "METER_FILL": "#B1B9F9",  # ACCENT
    "METER_EMPTY": "#505370",
    "SCROLLBAR": "#505050",  # SUBTLE
    # One colour per background task row, in this order. The red was #DC2626 (4.35:1 on black, less on a
    # terminal's near-black): now as light as the weakest of the other seven (5.6:1 on black, 5.2:1 on #0C0C0C).
    "TASK_COLOURS": ("#6A9BCC", "#16A34A", "#CA8A04", "#827DBD", "#D97757", "#C46686", "#0891B2", "#EF4444"),
    # Text Textual coloured by itself before abc named the colour, kept as it was drawn: a code block's text (its
    # stylesheet's rgb(210,210,210)), inline code (its dark theme's `$text-warning 95%`), its dark theme's
    # `$foreground` (the text typed in a box, a plan's body in an approval), a link in Markdown (`link-color: auto
    # 87%`, which Textual works out as for a dark background whatever the terminal's is), and a list's number or
    # bullet in an approval's Markdown (its dark theme's `$text-primary`).
    "CODE": "#D2D2D2",
    "CODE_INLINE": "#B1B9F9",
    "FOREGROUND": "#E0E0E0",
    "LINK": "#DDDDDD",
    "LIST_MARK": "#57A5E2",
})

# Light theme, for a white or pale terminal background: dark text, and every colour dark enough to read on white (a
# contrast of at least 4.5:1 for text, 3:1 for marks and rules). Every text colour also reads at 4.5:1 on each pale
# background text can sit on (a user message, a focused task row, the mouse selection, a diff's lines and words), so
# no text colour is lighter than DIM and no background darker than the mouse selection.
LIGHT: Mapping[str, str | tuple[str, ...]] = MappingProxyType({
    "BRAND": "#A44A2B",
    "BRAND_SHIMMER": "#C9633F",
    "TEXT": "#1F1F1F",
    "DIM": "#666666",
    "SUBTLE": "#8F8F8F",
    "PROMPT_BORDER": "#7A7A7A",
    "ACCENT": "#4650C0",
    "PLAN": "#2B6F66",
    "ACCEPT_EDITS": "#7445CF",
    "SHELL": "#B8236F",
    "SUCCESS": "#287338",
    "ERROR": "#C2253D",
    "WARNING": "#875D00",
    "BYPASS": "#C2253D",  # ERROR
    "DIFF_ADDED_BG": "#EAF7EB",
    "DIFF_REMOVED_BG": "#FCF1F3",
    "DIFF_ADDED_WORD": "#CFEDD4",
    "DIFF_REMOVED_WORD": "#FADFE4",
    "USER_BG": "#EBEBEB",
    "SELECTION_BG": "#D7E7FA",
    "METER_FILL": "#4650C0",  # ACCENT
    "METER_EMPTY": "#868AAB",
    "SCROLLBAR": "#8F8F8F",  # SUBTLE
    "TASK_COLOURS": ("#3A6796", "#137438", "#865D00", "#5D58A6", "#A84728", "#A33C63", "#0D6D88", "#B91C1C"),
    "CODE": "#333333",
    "CODE_INLINE": "#4650C0",
    "FOREGROUND": "#1F1F1F",  # TEXT
    "LINK": "#2457A6",
    "LIST_MARK": "#2F5F8F",
})


@dataclass(frozen=True)
class Theme:
    """One theme: its name in /config, a line on what it suits, its palette, and Textual's own theme of the same kind,
    for what Textual draws by itself (the text box's cursor, a code block's highlighting)."""

    label: str
    description: str
    colours: Mapping[str, str | tuple[str, ...]]
    textual: str


# The themes, in the order /config lists them.
THEMES: Mapping[str, Theme] = MappingProxyType({
    "dark": Theme("Dark", "For a dark terminal background", DARK, "textual-dark"),
    "light": Theme("Light", "For a white or pale terminal background", LIGHT, "textual-light"),
})
DEFAULT_THEME = "dark"

# The colour names, set by `use` (the default theme's at import).
BRAND: str
BRAND_SHIMMER: str
TEXT: str
DIM: str
SUBTLE: str
PROMPT_BORDER: str
ACCENT: str
PLAN: str
ACCEPT_EDITS: str
SHELL: str
SUCCESS: str
ERROR: str
WARNING: str
BYPASS: str
DIFF_ADDED_BG: str
DIFF_REMOVED_BG: str
DIFF_ADDED_WORD: str
DIFF_REMOVED_WORD: str
USER_BG: str
SELECTION_BG: str
METER_FILL: str
METER_EMPTY: str
SCROLLBAR: str
TASK_COLOURS: tuple[str, ...]
CODE: str
CODE_INLINE: str
FOREGROUND: str
LINK: str
LIST_MARK: str
TEXTUAL_THEME: str  # Textual's own theme that goes with this one

# --- Glyphs ----------------------------------------------------------------------------------------

BULLET = "●"
RESULT = "⎿"
THINKING = "✻"
MARK = (" ▄▀▀▀▄ ", "▄█▄▄▄█▄", "▀ ▀ ▀ ▀")  # abc's mark in the header, a bridge: one line for each of the header's
# What the working line says while a turn runs, and the line that closes it: a pair a turn, taken in order. Add a pair
# to have the words change from turn to turn.
WORKING_WORDS = (("Working", "Worked"),)
# Every glyph here is plain text: none has an emoji form, which a terminal may draw in colour (U+2733, the
# eight-spoked asterisk, was a frame, and Windows Terminal can draw it as a green emoji; `test_chat_plain_glyphs.py`).
WORKING_FRAMES = ("·", "✢", "✶", "✻", "✽")
POINTER = "❯"
PLAN_ICON = "⏸"
FAST_ICON = "⏵⏵"
MARKER = "※"

# --- Mode styles -----------------------------------------------------------------------------------
# The contract names plan mode (`plan_mode_id`) but not the others, so a mode is styled by its id
# and label: the first mode is the default, plan is plan, a mode that accepts edits is purple and a
# mode that bypasses or skips permissions is red. Anything else is shown by name in the default look.

MODE_DEFAULT = "default"
MODE_PLAN = "plan"
MODE_ACCEPT = "accept"
MODE_BYPASS = "bypass"
MODE_OTHER = "other"

MODE_COLOURS: dict[str, str]  # a mode's style -> its colour, built by `use`


def mode_style(mode_id: str | None, label: str, *, is_first: bool, plan_mode_id: str | None) -> str:
    words = f"{mode_id or ''} {label}".lower()
    if plan_mode_id is not None and mode_id == plan_mode_id:
        return MODE_PLAN
    if "bypass" in words or "skip" in words or "danger" in words or "yolo" in words or "full access" in words:
        return MODE_BYPASS
    if "accept" in words or "auto edit" in words or "autoedit" in words:
        return MODE_ACCEPT
    if is_first:
        return MODE_DEFAULT
    return MODE_OTHER


def _mode_colours() -> dict[str, str]:
    return {
        MODE_DEFAULT: DIM,
        MODE_PLAN: PLAN,
        MODE_ACCEPT: ACCEPT_EDITS,
        MODE_BYPASS: BYPASS,
        MODE_OTHER: DIM,
    }


# --- Switching -------------------------------------------------------------------------------------

_current = DEFAULT_THEME


def current() -> str:
    """The name of the theme in use."""
    return _current


def use(name: str) -> bool:
    """Makes `name` the theme in use: the module's colour names take its palette's values, and what is made from them
    (`MODE_COLOURS`, `CSS`) is built again. False, and nothing changes, for a name abc has no theme of."""
    global _current, TEXTUAL_THEME, MODE_COLOURS, CSS
    found = THEMES.get(name)
    if found is None:
        return False
    globals().update(found.colours)
    _current, TEXTUAL_THEME = name, found.textual
    MODE_COLOURS = _mode_colours()
    CSS = _css()
    return True


def _css() -> str:
    """The stylesheet, from the colours in use."""
    return f"""
Screen {{
    background: ansi_default;
    color: {TEXT};
    layers: base;
    scrollbar-size-vertical: 1;
    scrollbar-color: {SCROLLBAR};
    scrollbar-color-hover: {DIM};
    scrollbar-color-active: {DIM};
    scrollbar-background: ansi_default;
    scrollbar-background-hover: ansi_default;
    scrollbar-background-active: ansi_default;
    scrollbar-corner-color: ansi_default;
}}

#transcript {{
    height: 1fr;
    scrollbar-size-vertical: 1;
    scrollbar-color: {SCROLLBAR};
    scrollbar-background: ansi_default;
    background: ansi_default;
    padding: 0 1 0 0;
}}

Transcript {{
    layers: floor default;
}}
Transcript > .floor {{
    layer: floor;
    width: 1;
    height: 100%;
    background: ansi_default;
}}

TranscriptBlock {{
    height: auto;
    width: 1fr;
}}

.row {{
    height: auto;
    width: 1fr;
    margin: 1 0 0 0;
}}
.row.nested {{
    margin: 0;
}}
.row.folded {{
    height: 0;
    margin: 0;
    overflow: hidden;
}}

WelcomeBox {{
    width: 1fr;
    height: auto;
    text-wrap: nowrap;
    text-overflow: ellipsis;
}}

UserRow {{
    background: {USER_BG};
    color: {TEXT};
    padding: 0 1 0 0;
}}

AssistantRow {{
    layout: horizontal;
}}
AssistantRow > .gutter {{
    width: 2;
    height: 1;
    color: {TEXT};
}}
AssistantRow > Markdown {{
    width: 1fr;
    height: auto;
    padding: 0;
    margin: 0;
    background: ansi_default;
    color: {TEXT};
}}
AssistantRow Markdown > MarkdownParagraph {{
    margin: 0 0 1 0;
}}
AssistantRow Markdown > MarkdownBlock:last-child {{
    margin-bottom: 0;
}}
AssistantRow MarkdownH1, AssistantRow MarkdownH2, AssistantRow MarkdownH3,
AssistantRow MarkdownH4, AssistantRow MarkdownH5, AssistantRow MarkdownH6 {{
    content-align: left top;
    background: ansi_default;
    color: {TEXT};
    text-style: bold;
    margin: 0 0 1 0;
    width: 1fr;
}}
AssistantRow MarkdownH1 {{
    text-style: bold underline;
}}
AssistantRow MarkdownFence {{
    margin: 0 0 1 0;
    padding: 0 1;
    background: ansi_default;
    border-left: vkey {SCROLLBAR};
}}
AssistantRow MarkdownBlockQuote {{
    background: ansi_default;
    border-left: outer {DIM};
}}
AssistantRow MarkdownBulletList, AssistantRow MarkdownOrderedList {{
    margin: 0 0 1 0;
}}
AssistantRow MarkdownBullet {{
    color: {DIM};
}}
AssistantRow MarkdownHorizontalRule {{
    border-bottom: solid {SCROLLBAR};
}}
MarkdownFence {{
    color: {CODE};
}}
/* Textual's light look paints a table's background (`white 30%`, laid over black): none, in either theme */
MarkdownTable {{
    background: ansi_default;
}}
/* Textual's dark header colour ($primary, #0178D4) is 4.6:1 on black and under 4.5:1 on a dark grey terminal: dark
takes its own blue of the same family */
MarkdownTableContent > .header:dark {{
    color: {LIST_MARK};
}}
MarkdownBlock > .code_inline {{
    color: {CODE_INLINE};
}}
Markdown * {{
    link-color: {LINK};
}}

StepRow {{
    layout: vertical;
}}
StepRow > .head {{
    height: auto;
}}
StepRow > .result {{
    height: auto;
    color: {DIM};
}}
StepRow > .diff {{
    height: auto;
    padding: 0 0 0 5;
}}
StepRow > .kids {{
    height: auto;
    padding: 0 0 0 2;
}}

ThinkingRow {{
    color: {DIM};
    text-style: italic;
}}

NoticeRow {{
    color: {DIM};
}}
ErrorRow {{
    color: {ERROR};
}}
MarkerRow {{
    color: {DIM};
    text-style: italic;
}}

#transcript.away {{
    display: none;
}}
#subhead {{
    height: 1;
    display: none;
    padding: 0 1 0 0;
    color: {DIM};
}}
#subhead.on {{
    display: block;
}}
#subview {{
    height: 1fr;
    display: none;
    scrollbar-size-vertical: 1;
    scrollbar-color: {SCROLLBAR};
    scrollbar-background: ansi_default;
    background: ansi_default;
    padding: 0 1 0 0;
}}
#subview.on {{
    display: block;
}}

#bottom {{
    height: auto;
    dock: bottom;
}}

#working {{
    height: 1;
    margin: 1 0 0 0;
    display: none;
}}
#working.on {{
    display: block;
}}

#queued {{
    height: auto;
    color: {DIM};
    display: none;
    padding: 0 0 0 2;
}}
#queued.on {{
    display: block;
    margin: 1 0 0 0;
}}

#shortcuts {{
    height: auto;
    display: none;
    margin: 1 0 0 0;
}}
#shortcuts.on {{
    display: block;
}}

#menu {{
    height: auto;
    display: none;
    padding: 0 1;
}}
#menu.on {{
    display: block;
}}

#prompt-box {{
    height: auto;
    border-top: solid {PROMPT_BORDER};
    border-bottom: solid {PROMPT_BORDER};
    margin: 1 0 0 0;
    layout: horizontal;
}}
#prompt-box.hidden {{ display: none; }}
#prompt-box > .caret {{
    width: 2;
    height: 1;
    color: {TEXT};
}}

PromptArea {{
    height: auto;
    max-height: 10;
    min-height: 1;
    width: 1fr;
    border: none;
    padding: 0;
    background: ansi_default;
    color: {FOREGROUND};
    scrollbar-size-vertical: 1;
}}
PromptArea .text-area--placeholder {{
    color: {DIM};
}}
PromptArea:focus {{
    border: none;
    background: ansi_default;
}}
PromptArea .text-area--cursor-line {{
    background: ansi_default;
}}

ChoiceBox, ApprovalBox {{
    height: auto;
    border-top: solid {ACCENT};
    padding: 0 1;
    margin: 1 0 0 0;
    display: none;
}}
DottedRule {{
    height: 1;
}}
DottedRule.under {{
    margin: 0 0 1 0;
}}
ApprovalBox > .title {{
    margin: 0 0 1 0;
}}
ChoiceBox.on, ApprovalBox.on {{
    display: block;
}}
ApprovalBox > .detail-scroll {{
    height: auto;
    max-height: 16;
}}
ApprovalBox Markdown {{
    background: ansi_default;
    color: {FOREGROUND};
    padding: 0 1;
    margin: 0;
}}
ApprovalBox MarkdownBullet {{
    color: {LIST_MARK};
}}
ApprovalBox Markdown > MarkdownBlock:last-child {{
    margin-bottom: 0;
}}
ApprovalBox MarkdownH1, ApprovalBox MarkdownH2, ApprovalBox MarkdownH3 {{
    content-align: left top;
    background: ansi_default;
    color: {TEXT};
    text-style: bold;
    margin: 0 0 1 0;
}}
ApprovalBox > PromptArea, ApprovalBox > .edit {{
    border: round {DIM};
    color: {FOREGROUND};
    max-height: 8;
    margin: 0 0 1 0;
}}
/* Textual paints the box behind its text box ($surface), the track of the scrollbars abc gives no colours of its own,
and a matching bracket ($foreground 30%, laid over black): dark keeps the look it had, light draws on the terminal's
background, with the screen's scrollbar and a pale mark behind the bracket */
ApprovalBox > .edit:light, ApprovalBox > .edit:light .text-area--cursor-line {{
    background: ansi_default;
}}
ApprovalBox > .edit:light .text-area--matching-bracket {{
    background: {USER_BG};
}}
/* The cursor's cell in a text box. abc runs Textual with the terminal's own colours, so Textual's rule for that
(`:ansi`) turns the cell's colours round (reverse) and its light rule gives the colours a block takes unturned: drawn
turned round, by the bytes abc writes, the block was a pale grey on white (#E7E7E7, 1.24 to 1), and in dark #121212
on black (1.12 to 1). In both: not turned round, a block of the text colour with the character under it in the
colour behind a user message */
PromptArea .text-area--cursor, ApprovalBox > .edit .text-area--cursor {{
    color: {USER_BG};
    background: {TEXT};
    text-style: none;
}}
ApprovalBox > .edit:light, ApprovalBox > .detail-scroll:light, PromptArea:light {{
    scrollbar-color: {SCROLLBAR};
    scrollbar-color-hover: {DIM};
    scrollbar-color-active: {DIM};
    scrollbar-background: ansi_default;
    scrollbar-background-hover: ansi_default;
    scrollbar-background-active: ansi_default;
}}

#footer {{
    height: 1;
    layout: horizontal;
    padding: 0 2;
}}
#footer > .left {{
    width: 1fr;
    height: 1;
}}
#footer > .right {{
    width: auto;
    height: 1;
    color: {DIM};
}}

#tasks {{
    height: auto;
    max-height: 8;
    padding: 0 2;
}}
TaskRow {{
    height: 1;
    color: {DIM};
}}
TaskRow:focus {{
    background: {USER_BG};
}}
/* In dark no band behind a focused row: the task colours, the dim parts and a failed row's red read at 4.5:1 only on a
background near black, which would not show. The pointer in place of the bullet marks the row */
TaskRow:focus:dark {{
    background: ansi_default;
}}
TaskRow.gone {{
    display: none;
}}

Screen > .screen--selection {{
    background: {SELECTION_BG};
}}
/* In dark selected text is drawn in TEXT, as terminals do (a link keeps LINK): most of dark's colours do not read on
the selection */
Screen:dark > .screen--selection {{
    color: {TEXT};
}}
"""


CSS: str  # the stylesheet, built by `use`
use(DEFAULT_THEME)

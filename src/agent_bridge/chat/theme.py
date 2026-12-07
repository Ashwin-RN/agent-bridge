"""The look: every colour and glyph the screen uses, in one place, and the stylesheet built from them."""

from __future__ import annotations

# --- Colours ---------------------------------------------------------------------------------------

# Dark theme, the values Claude Code's own terminal UI uses.
BRAND = "#D77757"  # rgb(215,119,87): working glyph, welcome box
BRAND_SHIMMER = "#EB9F7F"  # rgb(235,159,127): the bright phase of the working glyph
TEXT = "#FFFFFF"
DIM = "#999999"  # rgb(153,153,153) "inactive": hints, result lines
SUBTLE = "#505050"  # rgb(80,80,80): faint rules, separators, the scrollbar
PROMPT_BORDER = "#888888"  # rgb(136,136,136): the prompt box in default mode
ACCENT = "#B1B9F9"  # rgb(177,185,249) "permission"/"suggestion": approvals, selected menu rows
PLAN = "#48968C"
ACCEPT_EDITS = "#AF87FF"
SHELL = "#FD5DB1"  # rgb(253,93,177): reserved for a shell-mode prompt
SUCCESS = "#4EBA65"
ERROR = "#FF6B80"
WARNING = "#FFC107"
BYPASS = ERROR
DIFF_ADDED_BG = "#225C2B"
DIFF_REMOVED_BG = "#7A2936"
DIFF_ADDED_WORD = "#38A660"
DIFF_REMOVED_WORD = "#B3596B"
USER_BG = "#373737"  # rgb(55,55,55): behind a user message
SELECTION_BG = "#264F78"
METER_FILL = ACCENT
METER_EMPTY = "#505370"
SCROLLBAR = SUBTLE
# One colour per background task row, in this order.
TASK_COLOURS = ("#6A9BCC", "#16A34A", "#CA8A04", "#827DBD", "#D97757", "#C46686", "#0891B2", "#DC2626")

# --- Glyphs ----------------------------------------------------------------------------------------

BULLET = "●"
RESULT = "⎿"
THINKING = "✻"
WORKING_FRAMES = ("·", "✢", "✳", "✶", "✻", "✽")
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

MODE_COLOURS = {
    MODE_DEFAULT: DIM,
    MODE_PLAN: PLAN,
    MODE_ACCEPT: ACCEPT_EDITS,
    MODE_BYPASS: BYPASS,
    MODE_OTHER: DIM,
}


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


CSS = f"""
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

WelcomeBox {{
    width: auto;
    max-width: 100%;
    height: auto;
    border: round {BRAND};
    padding: 0 1;
    margin: 0 0 0 0;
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
    border: round {PROMPT_BORDER};
    padding: 0 1;
    margin: 1 0 0 0;
    layout: horizontal;
}}
#prompt-box.mode-plan {{ border: round {PLAN}; }}
#prompt-box.mode-accept {{ border: round {ACCEPT_EDITS}; }}
#prompt-box.mode-bypass {{ border: round {BYPASS}; }}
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
    scrollbar-size-vertical: 1;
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
    border: round {DIM};
    padding: 0 1;
    margin: 1 0 0 0;
    display: none;
}}
ApprovalBox {{
    border: round {ACCENT};
}}
ChoiceBox.on, ApprovalBox.on {{
    display: block;
}}
ApprovalBox > .detail-scroll {{
    height: auto;
    max-height: 16;
    margin: 0 0 1 0;
}}
ApprovalBox Markdown {{
    background: ansi_default;
    padding: 0 1;
    margin: 0;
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
    max-height: 8;
    margin: 0 0 1 0;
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
TaskRow.gone {{
    display: none;
}}

Screen > .screen--selection {{
    background: {SELECTION_BG};
}}
"""

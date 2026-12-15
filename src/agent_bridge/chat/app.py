"""The chat screen. It calls an `Orchestrator` and draws the `ChatEvent`s that come back.

Nothing here knows which agent is on the other end: models, efforts, modes, approval answers and
slash commands all arrive as data in the events (see `contract.py`).
"""

from __future__ import annotations

import asyncio
import bisect
import dataclasses
import gc
import os
import re
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import datetime, timezone, tzinfo
from pathlib import Path
from typing import Any

from textual import events
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.content import Content
from textual.widget import Widget
from textual.widgets import Static
from textual.widgets.markdown import MarkdownFence

from agent_bridge import __version__
from agent_bridge.chat import clipboard, handover, images, mcp_edit, theme
from agent_bridge.chat.activity import ActivityPainter
from agent_bridge.chat.bottom import (
    ApprovalBox,
    ChoiceBox,
    ChoiceItem,
    MenuItem,
    PromptArea,
    SlashMenu,
    TaskRow,
)
from agent_bridge.chat import carry as carrying_on
from agent_bridge.chat import guess as own_guess
from agent_bridge.chat import fresh, launches, model_grid, prompt_keys
from agent_bridge.chat.carry import ROUTE_NAMES
from agent_bridge.chat.contract import (
    Activity,
    ApprovalClosed,
    ApprovalRequested,
    Busy,
    CallFailed,
    Capabilities,
    CommandsChanged,
    ImageAttachment,
    McpChange,
    McpChanged,
    McpChangeReady,
    MessageGuess,
    Notice,
    OrchestratorError,
    RateLimit,
    SessionEnded,
    SessionHistory,
    SessionInfo,
    SessionList,
    SessionOptions,
    SessionReady,
    SlashCommand,
    StateChanged,
    SteerDelivered,
    SteerReturned,
    TaskActivity,
    TaskAnswer,
    TaskUpdated,
    TurnEnded,
    TurnStarted,
    Unsupported,
    UsageUpdated,
    UserMessage,
)
from agent_bridge.chat.history import History, default_history_path
from agent_bridge.chat.settings import AGENT_KEYS, Settings
from agent_bridge.chat.subagent import FeedItem, JobLog, JobNote, JobPrompt, RunEnded, TaskFeed, collapse
from agent_bridge.chat.transcript import (
    AssistantRow,
    DimRow,
    ErrorRow,
    MarkerRow,
    NoticeRow,
    Row,
    StepRow,
    short_args,
    TaskAnswerRow,
    Transcript,
    UsageRow,
    UserRow,
    WelcomeBox,
    short_path,
    warm_markdown,
)
from agent_bridge.config import state_dir_from_env
from agent_bridge.stream_events import StreamEvent, StreamGone

CTRL_C_WINDOW = 2.0
FLASH_SECONDS = 2.0

APP_COMMANDS: tuple[MenuItem, ...] = (
    MenuItem("model", "Choose the model"),
    MenuItem("effort", "Choose the reasoning effort"),
    MenuItem("mode", "Choose the permission mode"),
    MenuItem("help", "Shortcuts and commands"),
    MenuItem("clear", "Clear the conversation"),
    MenuItem("exit", "Leave abc"),
    MenuItem("tasks", "Sub-agents and background tasks: open one or stop it"),
    MenuItem("status", "The session: its id, name, folder, model, context and limits"),
    MenuItem("mcp", "The session's MCP servers and their states"),
    MenuItem("config", "abc's settings: the default agent, and the model, effort and mode it starts with"),
    MenuItem("usage", "Context, limits and the last turn's tokens, with the limits read now"),
    MenuItem("update", "Install newer versions of Claude Code and Codex when this window closes"),
    MenuItem("jobs", "Which model each kind of sub-agent job goes to, and giving one another: /jobs edit terra"),
    MenuItem("fast", "The agent's faster tier, where it offers one: on or off for this session"),
)

HELP_TEXT = """Shortcuts
  enter send · shift+enter, ctrl+j or \\ then enter: new line
  enter while the agent works: into its turn when the session can take it, else sent after the turn
  up/down on the first or last line: history
  alt+v, or ctrl+v where the terminal passes it on: paste the clipboard's image · a pasted image file path attaches it
  esc: close a menu, or interrupt the agent · esc twice: clear what is typed
  !command: run it here in your shell; the agent sees the result with your next message · @: name a file
  ctrl+r: search your earlier messages · ?: the shortcuts
  shift+tab or alt+m: next permission mode · alt+p: model
  ctrl+o: expand or collapse tool output · ctrl+end: newest text
  pageup/pagedown or the mouse wheel: scroll
  ctrl+t or /tasks: sub-agents and background tasks · up/down move · enter opens one · x stops it
  esc: leave the tasks, or close an open sub-agent
  ctrl+c: copy the selection, or twice to exit
  vim keys: /config turns vim mode on · esc: normal mode · i: type again
Commands
  /model /effort /mode /status /usage /mcp /tasks /config /help /clear /exit, and the session's own commands
  /mcp add [--env KEY=VALUE]... [--header "Key: Value"]... [--scope WORD] NAME COMMAND [ARGS...], or NAME URL
  /mcp remove [--scope WORD] NAME: change the agent's own MCP servers; abc shows what will happen and asks first"""

PICK_ANOTHER = "Select another agent and model"  # the picker's title after a start the user chose has failed
# The model picker's columns, in order (`model_grid.py`), and why a model of another agent cannot be picked now.
COLUMNS = {**ROUTE_NAMES, "nvidia": "Open models"}
NO_MOVE_TURN = "A turn is running: wait for it, or stop it, then pick another agent"
NO_MOVE_TASKS = "A sub-agent or a bridge job is running, and it would end with this session: wait for it, or stop it"
NO_MOVE_STARTING = "The session is starting"
NOT_MOVED = "This conversation was not moved to {title}. {why}"
SEARCH_HINT = "Search your earlier messages"
SEARCH_KEYS = "type to search · ctrl+r or ↑/↓ move · enter take it · esc back"
SHELL_HINT = "! shell: runs here at once, and the agent sees the result with your next message"
PANEL_HINT = "Esc closes this"
TURN_LINE = "✻ {word} for {took} · done {at}"
ASKED_CHARS = 40  # of an unnamed bridge job's prompt, as its row's name
NO_MCP = "This session has no MCP servers."

# `/mcp add` and `/mcp remove` (contract rule 16): the agent's own MCP servers, changed only after the user has seen
# what will happen and answered Yes. The typed line is never saved, queued, drawn or sent to the agent.
MCP_CHANGE = "mcp-change"  # the purpose of the box that asks
MCP_YES, MCP_NO = "yes", "no"
MCP_YES_LABEL, MCP_NO_LABEL = "Yes, do it", "No"
MCP_ADD_TITLE = "Add the MCP server {name}?"
MCP_REMOVE_TITLE = "Remove the MCP server {name}?"
MCP_REPLACES = "Replaces the server of that name."
MCP_ADD_ASK = "Add the MCP server shown above?"
MCP_REMOVE_ASK = "Remove the MCP server shown above?"
MCP_NOT_DONE = "Nothing was changed."
MCP_NO_EDIT = "This session cannot add or remove the agent's MCP servers."
MCP_ONE_PLACE = "This agent keeps its MCP servers in one place: leave out --scope."
MCP_SCOPES = "--scope takes one of: {scopes}."
MCP_STARTING = "The session is starting. Add or remove the server once it is ready."
MCP_SWITCHING = "The window is switching sessions. Add or remove the server once it is done."
MCP_GONE = "The MCP change was not made: the window moved to another session before it was confirmed."
MCP_ENDED = "The MCP change was not made: the session ended before it was confirmed."
MCP_UNCONFIRMED = "The session ended before the agent confirmed the MCP change."
MCP_ANSWER_FIRST = "Answer the MCP question first: a sub-agent's transcript would cover what it asks"
MCP_PICKER = "The MCP change was not made: another list was open when the agent answered. Ask again."
MCP_APPROVAL = "The MCP change was not made: the agent asked for something first. Ask again once it is answered."

# Sessions in one window (contract rule 13): on a route with `Capabilities.sessions`, /clear starts a fresh session
# and /resume opens a saved one. The menu and /help show them only there.
RESUME_ITEM = MenuItem("resume", "Open a saved session of this folder")
CLEAR_FRESH = "Clear the conversation and start a fresh session"
NO_SESSION_LIST = ("This agent keeps no list of saved sessions abc can show: this is a new session. "
                   "Give an id with -r ID, or reopen the last one with -c.")
HELP_SESSIONS = ("\n  /resume: pick a saved session of this folder · /resume ID: open that session"
                 "\n  /clear: start a fresh session in this window; the one you leave stays saved")
NO_SESSIONS = "There is no saved session in this folder yet."
NO_SESSIONS_START = "There is no saved session in this folder yet, so this is a new session."
START_PICK = "start-sessions"  # the purpose of the picker `abc -r` opens before the session starts
PICK_FIRST = "Pick a session to reopen, or press Esc for a new one."
STARTING = "The session is starting: send it once it is ready."
SESSIONS_TITLE = "Open a saved session"
SESSIONS_NOTE = "Newest first. The window keeps its permission mode."
SESSIONS_WINDOW = 8  # the picker shows this many sessions at a time
MORE_SESSIONS = "\x00more"  # the id of the picker's "more" row: no session has it
SWITCHING_LINE = "Switching sessions. Send it again once the new one is ready."
ALREADY_HERE = "This window is in session {id} already."
PREVIEW_WIDTH = 60

TASK_KEEP_SECONDS = 5.0  # an ended task's row stays this long, then shows only under Ctrl+T
SUB_POLL_SECONDS = 0.25  # how often an open sub-agent's log is read
SUB_BATCH = 20  # more new items than this in one read are drawn together, not one by one
SUB_TAIL = 500  # opening a log that already holds more than this draws only its newest part
# The hints that name Esc say what the next Esc does: "esc esc" while vim mode in the prompt box takes the next
# one (`ChatApp.esc_keys`).
ESC_ONCE, ESC_TWICE = "esc", "esc esc"
TASK_HINT_KEYS = "↑/↓ move · enter open · x stop · {esc} back"
TASK_HINT = TASK_HINT_KEYS.format(esc=ESC_ONCE)
SUB_HEAD_BACK = "   {esc} to go back"
PROMPT_HINT = 'Try "explain how this project is laid out"'  # dim, in an empty prompt
WORKING_HINT = "({elapsed}s · {esc} to interrupt)"
# A task whose route sends its work as events (contract rule 14): the lines its transcript puts between runs, and
# the one at its top when the oldest of what it kept were let go.
RUN_AGAIN = "It was given more work and runs again."
RUN_ENDED = {"finished": "Finished.", "failed": "Failed.", "stopped": "Stopped."}
FEED_LEFT_OUT = "The first {count} events of this sub-agent are not shown here."
QUEUED = "ctrl+enter sends it now"  # beside the mode, while a message waits for the turn's end
STEERING_MARK = " · going into this turn"  # after a message sent into the running turn, until the agent has it
# A reopened session's earlier conversation: the line above it when older turns are left out, the mark on a turn
# that was stopped, and the line that sets it apart from what follows.
OLDER_TURNS = "Older turns of this session are not shown."
PAST_INTERRUPTED = "Interrupted"
HISTORY_END = "─── the earlier conversation is above; this session goes on from here ───"

# /config: abc's own settings (see `settings.py`), a list of rows, each opening its choices in the same box. A save
# changes the next start only, never the running session; vim mode and the theme alone also change in this window at
# once.
CONFIG = "config"  # the purpose of the list of rows
CONFIG_ROW = "config/"  # the purpose of one row's choices: this, then the row's id
CONFIG_TITLE = "Settings"
CONFIG_NOTE = "Each is saved for the next start. Only vim mode and the theme also change in this session."
NO_SAVED = "\x00none"  # the id of the choice "No saved default": no value has it
NO_SAVED_LABEL = "No saved default"
NOT_SAVED = "not saved"
NONE_LISTED = "This session lists none yet."
NO_EFFORTS = "This model has no effort levels."
STALE_EFFORT = "Removed the saved effort {effort}: {model} does not have it."
NO_SETTINGS = "This window has no settings file."
CONFIG_APPROVAL = "Answer the open request first, then use /config."
OTHER_AGENTS = "Open abc with that agent to change them."
SAVED_AGENT = "Saved: abc starts with {value} from the next start. --orchestrator picks another for one start."
REMOVED_AGENT = "Removed the saved default agent. abc starts with its own default from the next start."
SAVED_MODEL = "Saved: {agent} starts with model {value} from the next start. /model changes this session."
REMOVED_MODEL = "Removed the saved model. {agent} starts with its own default model from the next start."
SAVED_EFFORT = "Saved: {agent} starts with effort {value} from the next start. /effort changes this session."
REMOVED_EFFORT = "Removed the saved effort. {agent} starts with its own default effort from the next start."
SAVED_MODE = "Saved: {agent} starts in the mode {value} from the next start. /mode changes this session."
REMOVED_MODE = "Removed the saved mode. {agent} starts in its own default mode from the next start."
SAVED_MODE_REFUSED = "The mode {mode} came from the settings file. /config changes it."
SAVED_VALUE_REFUSED = "The {what} {value} came from the settings file. /config changes it."
SAVED_TURN_FAILED = ("This session started with the saved {values}. /model and /effort change them for this session, "
                     "/config the saved ones.")
# The vim mode row: saved as true or false, and applied in this window at once. Nothing saved is off.
VIM_ROW = "vim"
VIM_ON, VIM_OFF = "on", "off"
SAVED_GUESS = "Saved: the next-message guess is {value} from the next start."
REMOVED_GUESS = "Removed the saved choice. The next message is guessed, as at first, from the next start."
GUESS_NVIDIA_ROW = "guess_nvidia"
GUESS_NVIDIA_ON = "Sends your last message and the end of each reply to a free NVIDIA model"
SAVED_GUESS_NVIDIA = "Saved: the next-message guess by NVIDIA is {value}. Off holds at once, on from the next start."
REMOVED_GUESS_NVIDIA = "Removed the saved choice. The next message is not guessed, as at first. That holds at once."
JOBS_HEAD = "Sub-agent jobs go to the cheapest model good enough. A plan that is running low passes its jobs on."
JOBS_FOOT = "/jobs edit terra gives a kind another model, /jobs edit auto gives it back. Scores: LMArena, CC BY 4.0."
JOBS_WORDS = "/jobs KIND MODEL, or /jobs KIND auto. The kinds: {kinds}."
JOBS_AUTO = "Saved: abc picks the model for {kind} jobs again."
JOBS_FIXED = "Saved: {kind} jobs go to {model}."
JOBS_UNKNOWN = "None of your plans lists a model {model} at that level. Nothing is changed."
JOBS_NONE = "abc has no model to pick from yet: it reads your plans a few seconds after a window opens."
UPDATE_QUEUED = "{names}: installed when you close this window."
UPDATE_NONE = "Claude Code and Codex are up to date, as far as abc has seen. Antigravity updates itself."
UPDATE_OFF = "abc is not looking for newer versions. /update ask turns that on again."
UPDATE_WORDS = "/update installs what is new. /update always does it unasked, /update ask says so first, /update off never looks."
UPDATE_SAVED = {"ask": "Saved: abc says when Claude Code or Codex has a newer version.",
                "always": "Saved: newer versions of Claude Code and Codex are installed when a window closes.",
                "off": "Saved: abc does not look for newer versions."}
SAVED_VIM = "Saved: vim mode is {value}. It is {value} now."
REMOVED_VIM = "Removed the saved vim mode, so it is off. It is off now."
# The theme row: the themes of `theme.THEMES`, saved by name and put on in this window at once. Nothing saved is the
# default theme. A saved name abc has no theme of is said once at start, and the default is used.
THEME_ROW = "theme"
# The scene row: the looks of `theme.LOOKS`, `auto` (by the hour the window opens) and `off`, saved by key. Its colours
# go on in this window at once; the moving scene itself only opens a window. Nothing saved is `theme.DEFAULT_SCENE`.
SCENE_ROW = "scene"
SHIMMER_STEP = 1.4  # the working word's bright spot, letters a tick
STRIP_BEAD = 3  # the strip's bead, columns a tick
STRIP_DRIFT = 0.6  # the strip's band, columns a tick
SAVED_SCENE = "Saved: the {value} scene. Its colours are on now; the scene plays as the next window opens."
SAVED_SCENE_LATER = ("Saved: the scene is {value} from the next start. The conversation on screen is long, so this window "
                     "keeps its colours.")
REMOVED_SCENE = "Removed the saved scene, so it is {value}. Its colours are on now."
UNKNOWN_SCENE = "The saved scene {name} is not one abc has, so this window uses {value}. /config picks one."
OFF_LABEL = "Off"
OFF_DESCRIPTION = "abc's mark and colours, with no scene"
# The strip row: a moving band of the scene's colours on the prompt's top edge while abc works, on unless turned off.
STRIP_ROW = "strip"
SAVED_STRIP = "Saved: the working strip is {value}. That holds now."
REMOVED_STRIP = "Removed the saved working strip, so it is off. That holds now."
SAVED_THEME = "Saved: the {value} theme. It is on now."
REMOVED_THEME = "Removed the saved theme, so it is the {value} one. It is on now."
UNKNOWN_THEME = "The saved theme {name} is not one abc has, so this window uses the {value} theme. /config picks one."
# Putting a theme on restyles every widget in the window, shown or not, which blocks it for a time that grows with
# their number (a Markdown answer is many widgets): measured, about 0.5 s with 400 widgets, 0.8 s with 750 and 2 s with
# 1,850. Over this many, a theme picked in /config is saved and not put on, so a switch stays under half a second.
# A code block is one widget however long, and a restyle works it out again line by line: measured, 0.35 to 0.8 ms a
# line, about what a widget takes (twelve answers of 400 lines each, a hundred widgets, took a second; one block of
# 700 lines 0.6 s), so its lines count, this many as one widget. Other tall widgets (a long message, a long notice)
# were measured and cost no more than short ones; a list or a table is a widget per item or cell, counted as such.
# A long line costs by its length: measured, about 10 us a character of Python and 3 us of JSON or code with no
# language, so twelve answers of one 25,000-character line each, counted as twelve lines, took 3.3 s in Python and
# 1.2 s in JSON. So each this many characters of a line, or part of them, count as one line: windows at the limit
# made of lines of 400 or 2,000 characters then took 0.42 to 0.57 s in Python and 0.26 to 0.31 s in JSON.
# Text a row draws again in the new colours (its own `redraw`) costs by its length too: forty-eight steps whose result
# was one line of 25,000 characters counted 269 and took 1.4 s (4.4 s on a busy machine, where 48 short ones took
# 0.8 s), and twelve steps opened on 400 lines of output 1.2 to 1.6 s. So each whole this many characters of such a
# row's text count as one widget more: windows at the limit of such steps, or of sub-agents' answers or quiet lines
# of 5,000 or 25,000 characters, then took 0.16 to 0.43 s, beside 0.21 s for twelve answers of short code. A long
# paragraph, table cell, message or notice is not drawn again and took about as long as a short one, and a diff shows
# each line cut to the window's width: none of those count.
THEME_SWITCH_MOST_WIDGETS = 400
THEME_SWITCH_CODE_LINES = 1
THEME_SWITCH_LINE_CHARS = 80
THEME_SWITCH_TEXT_CHARS = 500
SAVED_THEME_LATER = ("Saved: the {value} theme. The conversation on screen is long, so this window keeps its colours "
                     "and the theme is used from the next start.")
REMOVED_THEME_LATER = ("Removed the saved theme, so it is the {value} one from the next start. The conversation on "
                       "screen is long, so this window keeps its colours.")
THEME_NOT_SAVED_LATER = ("abc could not save the {value} theme in {path}. The conversation on screen is long, so this "
                         "window keeps its colours too: nothing changed.")

# /usage: one panel, filled in place as the answers come (contract rule 15). It shows what the route reported: the
# context, each limit window with a bar, the last turn's token counts and the cost. The newest panel, and one still
# waiting for its read, is drawn again whenever what it shows changes.
USAGE_TITLE = "Usage · {name}"
USAGE_READING = "reading..."
USAGE_NONE = "none reported"
USAGE_NOT_YET = "not reported yet"
USAGE_NO_TURN = "no turn reported yet"
USAGE_ENDED = "The session has ended: this is what abc knew, and nothing was asked."
USAGE_FAILED = "read_limits failed: {error}"
USAGE_COST = "Session cost"  # the routes report the session's running total, not a turn's
USAGE_KEY_WIDTH = 18  # a key longer than this has its own line in a /usage panel
TRACE_FINISH_SECONDS = 1.0  # the most the close waits, after the route is closed, for abc's own record's last rows
USE_NOT_REPORTED = "use not reported"
BAR_CELLS = 20
BAR_FULL, BAR_EMPTY = "█", "░"
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")

# /fast: the agent's own faster tier, where the session offers one (contract rule 17), in the agent's own words. It is
# never saved: it uses more of the agent's quota, so it is asked for in each session.
HELP_FAST = "\n  /fast: the agent's faster tier on or off, where it offers one · /fast on · /fast off"
NO_FAST = "This session has no faster tier."
FAST_STARTING = "The session is starting. Switch the faster tier once it is ready."
FAST_LABEL = "fast"  # by the model while a tier is on that the route gave no name for
FAST_ON = "Fast is on: {description}."
FAST_ON_BARE = "Fast is on."
FAST_OFF = "Fast is off."
FAST_TAKES = "/fast takes on or off, or nothing to switch it."


class _ClipboardUnread(images.ImageError):
    """The clipboard could not be read at all (no tool for it, another program holds it): nothing is known of what it
    holds."""


@dataclasses.dataclass(frozen=True)
class ConfigRow:
    """One row of /config: its label, where its value is saved, what can be picked, and the line a save shows (with
    `{agent}` and `{value}`) and the one a removal shows. A later setting is one more row."""

    id: str
    label: str
    key: tuple[str, ...]
    choices: tuple[ChoiceItem, ...]
    saved_line: str
    removed_line: str


def _record_tell(work_record: Any, session_id: str | None) -> Any:
    """How abc's own filing of a session tells of a new provider (`SessionRecord.tell_for`), or None."""
    tell_for = getattr(work_record, "tell_for", None)
    if not callable(tell_for) or not session_id:
        return None
    try:
        return tell_for(session_id)
    except Exception:  # noqa: BLE001 - a line not shown is never a reason to stop the carry-on
        return None


def scene_hour() -> int:
    """The hour of the day now, 0 to 23, on this computer's clock: what `auto` takes its scene's look by."""
    return datetime.now().hour


def session_label(info: SessionInfo) -> str:
    """A saved session's row in the picker: its name, else the start of its first message."""
    text = info.name or " ".join(info.preview.split()) or info.session_id
    return text if len(text) <= PREVIEW_WIDTH else text[: PREVIEW_WIDTH - 1].rstrip() + "…"


def ago(then: float | None, now: float) -> str:
    """How long ago, in words: "just now", "5 minutes ago", "3 hours ago", "2 days ago"."""
    if then is None:
        return "time not reported"
    seconds = max(0, int(now - then))
    for size, unit in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if seconds >= size:
            count = seconds // size
            return f"{count} {unit}{'' if count == 1 else 's'} ago"
    return "just now"


def _whose(name: str | None, label: str) -> str:
    """Whose a sub-agent's answer is: its name with its label, or whichever of the two it has."""
    return f"{name} ({label})" if name and label and name != label else (name or label)


def _instant(text: str | None) -> datetime | None:
    """An ISO 8601 time as the route gave it (`Z`, an offset, fractions of a second), or None when it cannot be read.
    A time with no offset is taken as UTC (contract: `RateLimit.resets_at`)."""
    if not text or not text.strip():
        return None
    raw = text.strip()
    if raw.endswith(("Z", "z")):
        raw = raw[:-1] + "+00:00"
    try:
        when = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return when if when.tzinfo is not None else when.replace(tzinfo=timezone.utc)


def _span(seconds: float) -> str:
    """How long, in words a panel line can hold: "3d 4h", "2h 14m", "14m", "under a minute"."""
    minutes = int(seconds // 60)
    days, hours, minutes = minutes // 1440, minutes // 60 % 24, minutes % 60
    if days:
        return f"{days}d {hours}h"
    if hours:
        return f"{hours}h {minutes}m"
    return f"{minutes}m" if minutes else "under a minute"


def resets_text(resets_at: str | None, now: float, tz: tzinfo | None = None) -> str | None:
    """When a limit window resets, for `/usage`: "resets in 2h 14m (14:30)", in the time zone `tz` (the system's own
    when None), with the date when it is not today. None when the route gave no time, or one that cannot be read."""
    when = _instant(resets_at)
    if when is None:
        return None
    local = when.astimezone(tz)
    today = datetime.fromtimestamp(now, tz=timezone.utc).astimezone(tz).date()
    clock = f"{local:%H:%M}" if local.date() == today else f"{local.day} {MONTHS[local.month - 1]} {local:%H:%M}"
    left = when.timestamp() - now
    if left <= 0:
        return f"reset time passed ({clock})"
    return f"resets in {_span(left)} ({clock})"


def _spell(seconds: int) -> str:
    minutes, left = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes}m" if hours else f"{minutes}m {left}s" if minutes else f"{left}s"


def _clock_time(at: float) -> str:
    return time.strftime("%I:%M %p", time.localtime(at)).lstrip("0")


def usage_bar(used_percent: float | None) -> str:
    """A `BAR_CELLS`-cell bar of how much of a window is used; all empty when the use is not reported."""
    share = 0.0 if used_percent is None else max(0.0, min(100.0, used_percent)) / 100
    full = round(share * BAR_CELLS)
    if share > 0:
        full = max(full, 1)  # something used never draws as nothing
    if share < 1:
        full = min(full, BAR_CELLS - 1)  # and the bar is full only when nothing is left
    return BAR_FULL * full + BAR_EMPTY * (BAR_CELLS - full)


def readable_key(key: str) -> str:
    """A route's own name for a token count made readable: `cachedInputTokens` and `cached_input_tokens` both read
    "cached input tokens"."""
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", key).replace("_", " ")
    return " ".join(spaced.split()).lower()


class ChatApp(App[int]):
    # The stylesheet Textual reads as the app starts: the default theme's, built at import. The window's theme is put on
    # at mount (`apply_theme`), which puts the stylesheet of the theme in use in its place.
    CSS = theme.CSS
    TITLE = "abc"
    ENABLE_COMMAND_PALETTE = False
    # abc's own record of the session (`trace.py`), set by the command line when tracing is on; None: nothing counted,
    # and `trace_off` the /usage line that says why
    trace: Any = None
    trace_off: str | None = None
    # abc's work record (`record.py`), set by the command line when it is on; None: nothing written
    record: Any = None

    BINDINGS = [
        Binding("escape", "escape", show=False, priority=True),
        Binding("shift+tab", "cycle_mode", show=False, priority=True),
        Binding("alt+m", "cycle_mode", show=False, priority=True),
        Binding("alt+p", "model_picker", show=False, priority=True),
        Binding("ctrl+c", "ctrl_c", show=False, priority=True),
        Binding("ctrl+o", "toggle_expand", show=False, priority=True),
        Binding("ctrl+t", "tasks", show=False, priority=True),
        Binding("ctrl+r", "search_history", show=False, priority=True),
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
        state_dir: Path | None = None,
        first_message: str | None = None,
        pick_session: bool = False,
        settings: Settings | None = None,
        agent_names: Sequence[str] = (),
        start_notices: Sequence[str] = (),
        saved_start: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(ansi_color=ansi_color)
        self._theme_css = self.CSS  # abc's stylesheet as Textual holds it: `apply_theme` finds it by this text
        # abc's settings (see /config), handed in by the command line: the settings read at start (None: this window
        # has none), the names of the agents abc has, the lines to show once the session is ready, and the values
        # of the start that came from the settings file (model, effort, mode). A start that used saved values and
        # ends before its session is ready leaves the screen at once with `start_failed` set: the command line then
        # starts once more without them.
        self.settings = settings
        self.agent_names = tuple(agent_names)
        self.start_notices = tuple(start_notices)
        self.saved_start = dict(saved_start or {})
        self.start_failed = False
        self.start_error: str | None = None
        # More from the command line, set as attributes: the message it was given stays in the prompt box, unsent
        # (a second start after a session was picked: the user has not seen that session yet); and the line for a
        # session that does not start when its agent came from the settings file.
        self.hold_first_message = False
        self.failed_start_note: str | None = None
        # What a start that fails before its session is ready does next, from the command line: with
        # `leave_on_failed_start` (nobody chose the agent) the screen goes at once, `start_failed` set, and the command
        # line starts the next best agent; with `pick_on_failed_start` (the user chose it) the failure is shown and the
        # model picker opens on the other agents, so the user picks where to go.
        self.leave_on_failed_start = False
        self.pick_on_failed_start = False
        self._asked: set[str] = set()  # of model, effort and mode: those the user asked for in this window
        self._saved_said: set[str] = set()  # those whose line about the settings file has been shown
        self._turns_ended = 0
        warm_markdown()  # before any text row is on screen (see transcript.warm_markdown)
        self.orchestrator = orchestrator
        self.options = options
        self.clock = clock
        self.tick = tick
        self.scene_view: Any = None  # the opening scene (`scene.SceneView`), once it is up
        self.scene_over = False  # the scene has stopped for good, or never started
        self.unknown_scene: str | None = None  # a saved scene abc has no look of, said once
        self.history = History(default_history_path() if history_path == "default" else history_path)  # type: ignore[arg-type]
        self._history_pos: int | None = None
        self._history_draft = ""
        # the prompt's extra keys (`prompt_keys.py`)
        self._search: str | None = None  # Ctrl+R: what the box held before the search of earlier messages
        self._files: list[str] | None = None  # the folder's files, read as an @ is typed
        self._shell: Any = None  # the worker of a `!` command that is running
        self._panel: Widget | None = None  # the last panel of a command of abc's own (`_add_panel`)
        self._shell_hint = False  # the box starts with "!": the footer says what that does
        # asks the agents for their models and newer versions beside the session (`fresh.py`); `cli.py` gives it
        self.refresher: Any = None
        self._refreshing: Any = None
        self.update_wanted: tuple[Any, ...] = ()  # what `/update` asked for: `cli.py` installs it after the window
        self.guess = ""  # the next message as the agent guesses it
        # Codex, agy and NVIDIA: abc's own guess (`guess.py`), when `SessionOptions.guess_nvidia` is on; else None
        self.guesser: own_guess.Guesser | None = own_guess.Guesser.for_window(orchestrator, options)
        self._shell_notes: list[str] = []  # what `!` commands gave since the last message: it goes with the next one
        self._cleared_at: float | None = None  # when Esc was pressed on a text: a second one soon after clears it
        # session facts
        self.ready: SessionReady | None = None
        self.capabilities = Capabilities()
        self.model: str | None = options.model
        self.effort: str | None = options.effort
        self.mode: str | None = options.mode
        self.agent_commands: tuple[SlashCommand, ...] = ()
        self.context_left: int | None = None
        # the usage last reported, for /status: the context's numbers, and each rate-limit window by its name
        self.context_used: int | None = None
        self.context_size: int | None = None
        self.limits: dict[str, RateLimit] = {}
        # the last turn's token counts and the cost as the route last gave them, for /usage; the session's, like
        # the context's numbers (a switch clears them), while the limits are the account's
        self.last_tokens: dict[str, int] | None = None
        self._turn_counted = False  # the turn that is open has had a token count of the route's own
        self.last_cost: float | None = None
        # /usage: the panels drawn again as what they show changes (the newest, and one waiting for its read), and
        # the one whose read of the limits has had no outcome yet (contract rule 15)
        self._usage_rows: list[UsageRow] = []
        # The /usage panels whose read of the limits was taken and has had no outcome yet, oldest first: each
        # outcome is the oldest one's (contract rule 15: one outcome a call, in the order of the calls).
        self._limits_rows: list[UsageRow] = []
        self._limits_also: list[UsageRow] = []  # panels told a read was on its way already: its outcome is theirs too
        # whether the session has a conversation to reopen: a turn started, or an earlier one was shown
        self.turns_started = 0
        self.history_shown = False
        # the same for the session the window is in now: it changes with a switch (contract rule 13)
        self._reopenable = bool(options.resume)
        self._reopenable_before_turn = self._reopenable
        # a switch the screen asked for and the route has not settled: "new_session" or "open_session"
        self._switching: str | None = None
        # A refused switch let the queue go while its line is drawn: what is typed meanwhile queues behind it.
        self._queue_held = False
        self._listing = False  # a page of saved sessions was asked for and has not come
        self._sessions: list[SessionInfo] = []  # the saved sessions listed so far, for the picker
        self._sessions_next: str | None = None  # the cursor of the next page, when there is one
        self.wall_clock: Callable[[], float] = time.time  # for how long ago a saved session was used
        # Start-up asks from the command line (see Start-up asks): a message to send once the session is open and
        # its earlier conversation shown, and whether to open the session picker instead of sending anything.
        self._first_message = first_message if first_message and first_message.strip() else None
        self._picker_at_start = pick_session
        self._before_start = False  # the picker before start is open or loading: no session has started
        self._starting = False  # the picker before start settled: the session starts, its SessionReady not yet in
        self._start_settled = False  # a pick or Esc in the picker before start was taken: keys after it are not
        self._sending: asyncio.Event | None = None  # a message on its way to the route (`_send`), set once there
        self._fresh: handover.Clearing | None = None  # abc's own `/clear` of a fresh start, on its way (`handover.py`)
        # A conversation carried on (`carry.py`, set by the command line): the first message the agent takes goes with
        # its handover, once this new session is filed under it in the work record.
        self.carry: Any = None
        self.move_to: model_grid.Move | None = None  # set as the window ends to open again on another agent
        self._carry_for: str | None = None  # the session the carry-on was made for: the first `SessionReady`'s id
        self._send_after_next = False  # the first message goes once the event behind `SessionReady` is shown
        self.ended = False
        # turn state
        self.busy = False
        self.turn_id: str | None = None
        self.turn_started_at = 0.0
        self.queue: list[str] = []
        # The messages at the queue's front that came back from steering with no turn to take them, by their
        # sending number: they go before anything queued, in the order they were sent.
        self._front: list[int] = []
        # messages sent into the running turn (steer), by their id, in sending order: (number, text)
        self.steering: dict[str, tuple[int, str]] = {}
        self._steer_notes: dict[str, list[str]] = {}  # what `!` gave, gone with a message the agent may not have yet
        self._steer_count = 0
        # messages given back to the prompt: what was put there, so later ones keep the sending order
        self._returned: list[tuple[int, str]] = []
        self._returned_draft = ""
        self._returned_shown: str | None = None
        self._steer_errors: set[str] = set()  # error lines shown for returned messages in this turn
        # the conversation's rows are drawn by its painter (see activity.py)
        self.painter = ActivityPainter(cwd=self._cwd, expanded=lambda: self.expanded, folds=True)
        # an open sub-agent: its rows are read from the bridge's stream log (see subagent.py)
        self.state_dir = Path(state_dir) if state_dir is not None else state_dir_from_env()
        self.sub_painter = ActivityPainter(cwd=self._cwd, expanded=lambda: self.expanded)
        self.viewing: str | None = None  # the task whose transcript is open
        self.sub_log: JobLog | None = None
        # a task whose work comes as events (contract rule 14): what came, kept per task while its row lives, and
        # for the one open the queue of what comes next
        self.task_feeds: dict[str, TaskFeed] = {}
        self._sub_events: asyncio.Queue[FeedItem | None] | None = None
        self._sub_worker: Any = None
        self._sub_wake = asyncio.Event()
        self._all_tasks = False  # Ctrl+T: ended rows are shown again while the keyboard is on the rows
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
        # `/mcp add` and `/mcp remove`: the change asked about, its stage ("preparing", "asking" with the box open,
        # "applying" after Yes) and its id once the route has said what it would do. One at a time.
        self._mcp_change: McpChange | None = None
        self._mcp_stage: str | None = None
        self._mcp_id: str | None = None
        self.fast: bool | None = None  # the agent's faster tier is on, as the route last said (contract rule 17)
        self._fast_label = FAST_LABEL  # the tier's name as the route last gave it
        # Images pasted into the prompt box (see images.py): held by number while a text of the window marks them,
        # and the reader the paste-image key uses (a test gives its own: none may touch the real clipboard).
        self.image_store = images.ImageStore(first=images.first_number(self.history.entries),
                                              recalled=lambda: self.history.entries)
        self.clipboard_reader: Callable[[], ImageAttachment | None] = clipboard.read_image

    @property
    def items(self) -> dict[str, Widget]:
        return self.painter.items

    @property
    def open_steps(self) -> list[StepRow]:
        return self.painter.open_steps

    @property
    def open_texts(self) -> list[AssistantRow]:
        return self.painter.open_texts

    # --- layout ---

    def compose(self) -> ComposeResult:
        self.transcript = Transcript(id="transcript")
        self.painter.transcript = self.transcript
        self.sub_head = Static(id="subhead")
        self.sub_view = Transcript(id="subview")
        self.sub_painter.transcript = self.sub_view
        self.working = Static(id="working")
        self.queued = Static(id="queued")
        self.shortcuts = Static(id="shortcuts")
        self.menu = SlashMenu(id="menu")
        self.prompt = PromptArea(
            id="prompt",
            on_up=self._prompt_up,
            on_down=self._prompt_down,
            on_enter=self._prompt_enter,
            on_tab=self._prompt_tab,
            on_right=self.take_guess,
            on_vim=self._vim_changed,
            placeholder=PROMPT_HINT,
        )
        self.choice = ChoiceBox(id="choice")
        self.approval = ApprovalBox(id="approval")
        self.footer_left = Static(classes="left")
        self.footer_right = Static(classes="right")
        self.task_list = Vertical(id="tasks")
        self.strip = Static(id="prompt-strip")
        self.prompt_box: Horizontal | None = None  # the prompt's frame, set as the window is built
        yield self.transcript
        yield self.sub_head
        yield self.sub_view
        with Vertical(id="bottom"):
            yield self.working
            yield self.queued
            yield self.shortcuts
            yield self.menu
            yield self.approval
            yield self.choice
            yield self.strip
            with Horizontal(id="prompt-box") as self.prompt_box:
                yield Static(Content(f"{theme.POINTER} "), classes="caret")
                yield self.prompt
            with Horizontal(id="footer"):
                yield self.footer_left
                yield self.footer_right
            yield self.task_list

    async def on_mount(self) -> None:
        unknown = self._start_theme()
        self.welcome = WelcomeBox()
        await self.transcript.add_row(self.welcome)
        self.welcome.show(self._welcome_facts())
        if unknown is not None:
            await self.add_row(NoticeRow(UNKNOWN_THEME.format(name=unknown, value=theme.DEFAULT_THEME)))
        if self.unknown_scene is not None:
            await self.add_row(NoticeRow(UNKNOWN_SCENE.format(name=self.unknown_scene, value=theme.DEFAULT_SCENE)))
        if theme.look() is not None:
            self.call_after_refresh(lambda: self.run_worker(self._open_scene(), group="scene", exit_on_error=False))
        self.transcript.anchor()
        self.prompt.focus()
        self.prompt.set_vim(bool(self.settings is not None and self.settings.vim))
        self._draw_footer()
        self.set_interval(self.tick, self._ev_tick)
        if self._picker_at_start and callable(getattr(self.orchestrator, "saved_sessions", None)):
            self.run_worker(self._pick_then_start(), group="session", exit_on_error=False)
        else:
            self.run_worker(self._run_session(), group="session", exit_on_error=False)

    def _welcome_facts(self) -> dict[str, str]:
        ready = self.ready
        name = (ready.orchestrator if ready else "") or getattr(self.orchestrator, "name", "")
        name = ROUTE_NAMES.get(name, name)
        if ready and ready.version:
            name = f"{name} {ready.version}"
        folder = (ready.cwd if ready else "") or self.options.cwd
        home = os.path.expanduser("~")
        inside = short_path(folder, home)
        return {
            "version": __version__,
            "agent": name,
            "model": self._model_label() or "",
            "effort": self.effort or "",
            "folder": "~" + os.sep + inside if inside != folder else folder,
        }

    # --- the theme (see theme.py) ---

    def _start_theme(self) -> str | None:
        """Puts the saved theme on as the window starts, the default with nothing saved or no settings at all, with the
        saved scene's look over it (`_start_look`). Returns a saved name abc has no theme of, which is not used, for
        the screen to say so."""
        saved = self.settings.theme if self.settings is not None else None
        known = saved if saved in theme.THEMES else None
        theme.use_look(self._start_look())
        self.apply_theme(known or theme.DEFAULT_THEME)
        return saved if known is None else None

    def _start_look(self) -> str | None:
        """The look of the saved scene (`settings.scene`), the default's with nothing saved: `auto` takes the one of the
        hour now, as each scene that follows the time of day does (`theme.cycle_look`), `off` none. A saved value abc does not have is kept in `unknown_scene`, for one
        line, and the default is used."""
        saved = self.settings.scene if self.settings is not None else None
        value = saved or theme.DEFAULT_SCENE
        if value not in theme.LOOKS and value not in theme.CYCLES and value != theme.OFF:
            self.unknown_scene, value = value, theme.DEFAULT_SCENE
        if value == theme.OFF:
            return None
        return theme.cycle_look(value, scene_hour()) if value in theme.CYCLES else value

    # --- the opening scene (see scene.py) ---

    async def _open_scene(self) -> None:
        """Puts the look's scene above the header, once the window's first frame is up, and starts it. Not when the
        scene is over before then (a key, a message, a reopened conversation), on a terminal without 24-bit colour, or
        when its file cannot be read."""
        look = theme.look()
        if look is None or self.scene_over or self.scene_view is not None or getattr(self, "welcome", None) is None:
            return
        if self.console.color_system != "truecolor":
            return
        from agent_bridge.chat.scene import SceneView, fits

        if not fits(self.transcript.size.width, self.size.height):
            return  # a window too small for it as it opens gets none

        try:
            view = SceneView(look)
        except (OSError, ValueError):
            return  # a scene is never a reason for the window to fail
        parent = self.welcome.parent
        if parent is None or self.scene_over:
            return
        view.on_frame = self._scene_frame
        self.scene_view = view
        await parent.mount(view, before=self.welcome)
        self.transcript.row_count += 1

    def _scene_frame(self, frames: int) -> None:
        welcome = getattr(self, "welcome", None)
        if welcome is not None:
            welcome.step(frames)

    def end_scene(self) -> None:
        """The scene stops for good and stays as it is: the first key, a message, a turn, a reopened conversation."""
        if self.scene_over:
            return
        self.scene_over = True
        if self.scene_view is not None:
            self.scene_view.stop()

    async def on_event(self, event: events.Event) -> None:
        if isinstance(event, events.Key) and not self.scene_over:
            self.end_scene()
        await super().on_event(event)

    def apply_theme(self, name: str) -> bool:
        """Puts the theme `name` on at once: the module's colours (`theme.use`), abc's stylesheet in place of the one
        Textual holds, Textual's own theme of the same kind for what it draws by itself, and everything already drawn
        with a colour in its text drawn again. False, and nothing changes, for a name abc has no theme of."""
        tasks = theme.TASK_COLOURS
        if not theme.use(name):
            return False
        stale = self._theme_css != theme.CSS
        # Textual keeps each stylesheet under where it was read from; abc's is found by its text, and the new one put
        # under the same key, so it stands where the old one stood. Before the app runs there is none to replace: the
        # mount puts the window's theme on.
        sheet = self.stylesheet
        for key, source in list(sheet.source.items()):
            if source.content == self._theme_css:
                sheet.add_source(theme.CSS, read_from=key, is_default_css=source.is_defaults,
                                 tie_breaker=source.tie_breaker, scope=source.scope)
                self._theme_css = theme.CSS
        # A new Textual theme restyles every widget once, on Textual's next turn (`App._watch_theme` queues its
        # `refresh_css`), with the new stylesheet. A switch that keeps Textual's theme and changes the stylesheet
        # restyles here. Restyling is what takes time on a long conversation (`THEME_SWITCH_MOST_WIDGETS`).
        if self.theme != theme.TEXTUAL_THEME:
            self.theme = theme.TEXTUAL_THEME
        elif stale and self.screen_stack:
            self.refresh_css(animate=False)
        if self.screen_stack:  # running: what carries a colour in its text is drawn again
            self._redraw_colours(tasks)
        return True

    def _widget_count(self) -> int:
        """The widgets in the window, shown or not: a restyle goes over each."""
        return sum(1 for _ in self.walk_children(Widget))

    def _restyle_cost(self) -> int:
        """What a restyle of the window takes, in widgets: each widget; the lines of each code block
        (`THEME_SWITCH_CODE_LINES` of them as one widget), a line longer than `THEME_SWITCH_LINE_CHARS` characters
        counted as one line for each of them it holds, or part of one; and each whole `THEME_SWITCH_TEXT_CHARS`
        characters of the text a row draws again in the new colours (its own `redraw`: a step's result, a sub-agent's
        answer), as one widget more."""
        widgets = lines = text = 0
        for widget in self.walk_children(Widget):
            widgets += 1
            if isinstance(widget, MarkdownFence):
                lines += sum(max(1, -(-len(line) // THEME_SWITCH_LINE_CHARS)) for line in widget.code.split("\n"))
            elif isinstance(widget, Row) and type(widget).redraw is not Row.redraw:
                for part in (widget, *widget.children):
                    content = part.content if isinstance(part, Static) else None
                    shown = getattr(content, "plain", content)
                    text += len(shown) // THEME_SWITCH_TEXT_CHARS if isinstance(shown, str) else 0
        return widgets + lines // THEME_SWITCH_CODE_LINES + text

    def _redraw_colours(self, tasks: tuple[str, ...]) -> None:
        """Draws again everything on screen whose text carries a colour, after a switch of theme: what takes its colours
        from the stylesheet alone follows it by itself. A task's colour is its place in `theme.TASK_COLOURS`, so a row
        and its answers keep their place in the new palette (`tasks` is the palette's before)."""

        def moved(colour: str) -> str:
            return theme.TASK_COLOURS[tasks.index(colour) % len(theme.TASK_COLOURS)] if colour in tasks else colour

        for task in self.tasks.values():
            task.colour = moved(task.colour)
            task.draw()
        for view in (self.transcript, self.sub_view):
            for row in view.walk_children(Widget):
                if isinstance(row, TaskAnswerRow):
                    row.colour = moved(row.colour)
                if isinstance(row, Row):
                    row.redraw()
        self.menu.redraw()
        self.choice.redraw()
        self.approval.redraw()
        self._draw_footer()
        self._draw_working()
        self._draw_queue()
        self._draw_sub_head()

    # --- the session ---

    async def _pick_then_start(self) -> None:
        """`abc -r` with no id on a route that lists its saved sessions only before it starts (Claude Code, through
        `saved_sessions`): the picker comes first, and the session starts once one is picked (reopened) or Esc is
        pressed (a new one). A message from the command line waits in the prompt box."""
        self._picker_at_start = False
        self._before_start = True
        self._keep_first_message()
        try:
            sessions = list(await self.orchestrator.saved_sessions(self.options))
        except Exception as exc:  # noqa: BLE001 - the session still starts, as a new one
            await self.show_error(f"Could not read the saved sessions: {exc}")
            sessions = []
        if self._quitting:
            return
        if not sessions:
            await self.add_row(NoticeRow(NO_SESSIONS_START))
            self._start_now()
            return
        self._sessions, self._sessions_next = sessions, None
        self.open_sessions_picker(purpose=START_PICK)

    async def _start_picked(self, session_id: str) -> None:
        refusal = await self.orchestrator.refusal_to_reopen(session_id)
        if self._quitting:
            return
        if refusal:
            await self.add_row(NoticeRow(refusal))
            self._start_settled = False
            self.open_sessions_picker(purpose=START_PICK)
            return
        self._start_now(session_id)

    def _start_now(self, resume: str | None = None) -> None:
        """Start the session the picker before start settled on: `resume`, or a new one. A message typed before its
        `SessionReady` still goes back to the prompt box (`_before_start` holds until then)."""
        if self._starting:
            return
        self._starting = True
        if resume is not None:
            # A picked session goes on with the model and effort it had: the saved ones are for a new session.
            own = {key: None for key in ("model", "effort") if self.saved_start.pop(key, None) is not None}
            self.options = dataclasses.replace(self.options, resume=resume, continue_last=False, **own)
            self._reopenable = True
            if self.record is not None:  # picked before the start: it goes on in that session's work record
                self.record.opening(resume)
            if self.trace is not None:  # and its counts go on from its earlier turns (`trace.py`)
                self.trace.resumed = True
        self.run_worker(self._run_session(), group="session", exit_on_error=False)

    async def _run_session(self) -> None:
        try:
            await self.orchestrator.start(self.options)
        except Exception as exc:  # noqa: BLE001 - every failure is shown, none ends the app
            self._before_start = self._starting = False
            self._keep_first_message()
            await self.show_error(f"Could not start the session: {exc}")
        try:
            async for event in self.orchestrator.events():
                if self.trace is not None:
                    self.trace.event(event)
                if self.record is not None:
                    self.record.event(event)
                    await self._record_lines()
                asked = self._guess_event(event)
                if self._quitting:
                    break
                try:
                    await self.handle_event(event)
                except Exception as exc:  # noqa: BLE001
                    self.event_errors += 1
                    await self.show_error(f"Could not show an event ({type(event).__name__}): {exc}")
                if asked is not None:
                    self._ask_guess(asked)
        except Exception as exc:  # noqa: BLE001
            await self.show_error(f"The session's events stopped: {exc}")
        self._before_start = self._starting = False  # events that stopped with no SessionReady: nothing to wait for
        if self._fresh is not None:
            self._fresh.lost = True  # a fresh start held for its clear's turn: no event will end that wait now
            self._fresh.ended.set()
        if not self._quitting:
            self._keep_first_message()  # the events ended with it still waiting for its history

    async def _record_lines(self) -> None:
        """The work record's lines for the owner (`SessionRecord.take_lines`: a sub-agent or bridge job given the
        record on another provider for the first time), each once, as a notice."""
        take = getattr(self.record, "take_lines", None)
        try:
            for line in (take() if callable(take) else None) or ():
                await self.add_row(NoticeRow(line))
        except Exception:  # noqa: BLE001 - a line not shown is never a reason to stop the events
            pass

    async def handle_event(self, event: Any) -> None:
        clearing = self._fresh
        if clearing is not None:  # abc's own `/clear` (`_fresh_start`): none of its steps is drawn
            if isinstance(event, Activity):
                return
            if isinstance(event, SessionReady) and event.session_id and event.session_id != clearing.old_session:
                clearing.new_session = event.session_id
        if isinstance(event, SessionReady) and self.carry is not None:
            if self._carry_for is None:
                self._carry_for = event.session_id
            elif event.session_id != self._carry_for:
                self.carry = None  # another session (a switch, a clear): the handover was for the first one only
        try:
            if self._before_start and isinstance(event, (SessionReady, SessionEnded)):
                self._before_start = self._starting = False
            if self._send_after_next and not isinstance(event, SessionReady):
                # The event right behind the opening `SessionReady` is its history, or the line in its place
                # (contract rule 11): the message from the command line goes once it is shown, or once drawing it
                # has failed.
                self._send_after_next = False
                try:
                    await self._show_event(event)
                finally:
                    self._send_first_message()
                return
            await self._show_event(event)
            if isinstance(event, SessionReady):
                await self._show_start_notices()
                await self._session_opened(event)
        finally:
            if clearing is not None and isinstance(event, (TurnEnded, SessionEnded)):
                clearing.ended.set()  # the clear's turn has ended and is drawn

    async def _refresh_line(self, text: str) -> None:
        await self.add_row(NoticeRow(text))

    def _updates(self) -> str:
        return (self.settings.updates if self.settings is not None else None) or "ask"

    def updates_to_install(self) -> tuple[Any, ...]:
        """What `cli.py` installs once the window has closed."""
        found = self.refresher.outdated if self.refresher is not None else ()
        return tuple(found) if self._updates() == "always" else self.update_wanted

    def _update_command(self, word: str) -> str:
        """`/update`: the newer versions found are installed when the window closes; with a word, that from now on."""
        from agent_bridge.chat.settings import UPDATES

        if word:
            if word not in UPDATES:
                return UPDATE_WORDS
            problem = self.settings.save(("updates",), word) if self.settings is not None else None
            self.refresher.check_versions = word != "off"
            return UPDATE_SAVED[word] + (f" {problem}" if problem else "")
        if not self.refresher.outdated:
            return UPDATE_OFF if self._updates() == "off" else UPDATE_NONE
        self.update_wanted = tuple(self.refresher.outdated)
        return UPDATE_QUEUED.format(names=" and ".join(f"{fresh.TOOLS[o.agent]} {o.latest}" for o in self.update_wanted))

    def _jobs_command(self, words: str) -> str:
        """`/jobs`: where each kind of job goes; `/jobs KIND MODEL` gives a kind a model, `/jobs KIND auto` gives it
        back to abc."""
        from agent_bridge import pick
        from agent_bridge.config import classify_quota_pool

        state_dir = self.refresher.state_dir
        if words:
            kind, _, model = words.partition(" ")
            if kind not in pick.KINDS or not model.strip():
                return JOBS_WORDS.format(kinds=", ".join(pick.KINDS))
            if model.strip() == "auto":
                value, said = None, JOBS_AUTO.format(kind=kind)
            else:
                found = pick.find(state_dir, model)
                if found is None:
                    return JOBS_UNKNOWN.format(model=model.strip())
                backend, model_id, label, level = found
                value = " ".join(part for part in (backend, model_id, level) if part)
                said = JOBS_FIXED.format(kind=kind, model=pick.spoken(label, level))
            problem = self.settings.save(("jobs", kind), value) if self.settings is not None else None
            return f"{said} {problem}" if problem else said
        abc, rows = pick.leaders(state_dir, classify_quota_pool, self.refresher.agents), []
        for kind in pick.KINDS:
            own = pick.fixed(state_dir, kind)
            if own is not None:
                rows.append(f"{kind:<9} {' '.join(part for part in own[1:] if part)} · your choice")
            elif kind in abc:
                rows.append(f"{kind:<9} {pick.spoken(abc[kind].label, abc[kind].effort)}")
        return "\n".join([JOBS_HEAD, *rows, JOBS_FOOT]) if rows else JOBS_NONE

    async def _show_start_notices(self) -> None:
        """The lines the command line handed over (a settings file that did not read, a start without the saved
        values), once: at the first `SessionReady`, or at the session's end when it never was ready."""
        if self.refresher is not None and self._refreshing is None:
            self._refreshing = self.run_worker(
                self.refresher.run(self._refresh_line, self._agent_name, lambda: self._updates() == "always"),
                group="refresh", exit_on_error=False)
        notices, self.start_notices = self.start_notices, ()
        for text in notices:
            await self.add_row(NoticeRow(text))

    async def _show_event(self, event: Any) -> None:
        if isinstance(event, SessionReady):
            moved = self.ready is not None and event.session_id != self.ready.session_id
            if moved and self._mcp_stage in ("preparing", "asking"):
                self._mcp_drop(MCP_GONE)  # a change asked about in the session left is not made in this one
            if self._switching is not None and moved:
                await self._switched()  # only a switch this screen asked for clears it: never an id change alone
            self._ev_ready(event)
        elif isinstance(event, SessionList):
            await self._ev_session_list(event)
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
        elif isinstance(event, TaskActivity):
            self._feed(event.task_id, event.event)
        elif isinstance(event, TaskAnswer):
            await self._ev_task_answer(event)
        elif isinstance(event, UsageUpdated):
            self._ev_usage(event)
        elif isinstance(event, StateChanged):
            self._ev_state(event)
            if event.fast is not None:
                await self._ev_fast(event.fast)
        elif isinstance(event, CommandsChanged):
            self.agent_commands = tuple(event.slash_commands)
            self._refresh_menu()
        elif isinstance(event, CallFailed):
            await self._ev_call_failed(event)
        elif isinstance(event, MessageGuess):
            if not self.busy and not self.queue:
                self._guessed(event.text)
        elif isinstance(event, SteerDelivered):
            await self._ev_steer_delivered(event)
        elif isinstance(event, SteerReturned):
            await self._ev_steer_returned(event)
        elif isinstance(event, SessionHistory):
            await self._ev_history(event)
        elif isinstance(event, Notice):
            await self.add_row(DimRow(event.text))
        elif isinstance(event, TurnEnded):
            await self._ev_turn_ended(event)
        elif isinstance(event, SessionEnded):
            await self._ev_session_ended(event)
        elif isinstance(event, McpChangeReady):
            await self._ev_mcp_ready(event)
        elif isinstance(event, McpChanged):
            await self._ev_mcp_changed(event)
        else:
            await self.add_row(NoticeRow(f"Unknown event {type(event).__name__}"))

    # --- start-up asks ---
    #
    # `abc "message"` sends the message as if it were typed, once: right after the first `SessionReady`, or, when
    # that says its history follows, right after the history is shown, so the message comes below the earlier
    # conversation. `abc -r` with no id opens the session picker at the first `SessionReady`, as `/resume` would,
    # and a message given with it is left in the prompt box: it is never sent into a session the user has not
    # chosen. On a route with no saved-session list one line says so and the session is a fresh one. A session
    # that does not start, or ends before it is ready, leaves the message in the prompt box, as does one that
    # ends, or whose events stop, before the message goes; so does a new session opened in place of the one asked
    # for (`SessionReady.fresh_instead`), and a switch (/clear, /resume) begun while the message waits.
    # Both asks are cleared once acted on, so a later `SessionReady` (/clear, /resume) finds nothing to do.

    async def _session_opened(self, ready: SessionReady) -> None:
        if self._send_after_next:
            return  # a repeated `SessionReady` before the history: the message still waits for the history
        if self._picker_at_start:
            self._picker_at_start = False
            self._keep_first_message()
            if ready.capabilities.sessions:
                await self._list_sessions(None)
            else:
                await self.add_row(NoticeRow(NO_SESSION_LIST))
            return
        if self._first_message is None:
            return
        if self.hold_first_message:
            self._keep_first_message()  # a second start after a pick: the user has not seen this session yet
        elif ready.fresh_instead:
            self._keep_first_message()  # it was meant for the session that was not found (the notice says why)
        elif ready.history_follows:
            self._send_after_next = True
        else:
            self._send_first_message()

    def _send_first_message(self) -> None:
        text, self._first_message = self._first_message, None
        if text is not None:
            self.run_worker(self._submit_first(text), group="submit", exit_on_error=False)

    async def _submit_first(self, text: str) -> None:
        """The message from the command line, as if typed; a session that ended before this ran leaves it in the
        prompt box."""
        if self.ended:
            self._first_message = text
            self._keep_first_message()
            return
        if self._mcp_kind(text) is None:
            self.history.add(text)  # a text with an /mcp line is never saved: it may hold secret values
        await self.submit(text)

    def _unqueue(self) -> None:
        """The queued messages go to the prompt box, in order and ahead of anything typed since, unsent."""
        if not self.queue:
            return
        texts, self.queue = list(self.queue), []
        self._front.clear()
        draft = self.prompt.text
        self.prompt.set_text("\n".join([*texts, draft] if draft else texts))
        self._draw_queue()

    def _keep_first_message(self) -> None:
        """The message from the command line goes to the prompt box, ahead of anything typed since, unsent."""
        text, self._first_message = self._first_message, None
        self._send_after_next = False
        if text is None:
            return
        draft = self.prompt.text
        self.prompt.set_text(f"{text}\n{draft}" if draft else text)

    def _ev_ready(self, ready: SessionReady) -> None:
        if self.ready is not None and self.ready.session_id != ready.session_id and self._fresh is None:
            self._shell_notes.clear()  # what `!` gave was for the conversation left
        self.ready = ready
        self.capabilities = ready.capabilities
        self.model, self.effort, self.mode = ready.model, ready.effort, ready.mode
        self.fast = ready.fast  # a switch of session starts with the new session's
        self.agent_commands = tuple(ready.slash_commands)
        self.welcome.show(self._welcome_facts())
        self._draw_footer()
        self._remember_models()

    async def _ev_turn_started(self, event: TurnStarted) -> None:
        self.turns_started += 1
        self._reopenable_before_turn = self._reopenable
        self._reopenable = True
        self.busy = True
        self.turn_id = event.turn_id
        self.turn_started_at = self.clock()
        if event.origin == "agent":
            await self.add_row(MarkerRow(f"{theme.MARKER} The agent started this turn on its own"))
        self._draw_working()

    async def _ev_turn_ended(self, event: TurnEnded) -> None:
        await self.painter.close_open("Interrupted" if event.status == "interrupted" else "No result")
        if event.status == "failed":
            await self.add_row(ErrorRow(event.error or "The turn failed."))
            saved = [f"{key} {self.saved_start[key]}" for key in ("model", "effort")
                     if key in self.saved_start and key not in self._asked and key not in self._saved_said]
            if saved and not self._turns_ended:
                # The window's first turn failed in a session started with a saved model or effort (an agent may
                # take one it does not have and refuse only the turn): one line says where they came from.
                self._saved_said.update(("model", "effort"))
                await self.add_row(NoticeRow(SAVED_TURN_FAILED.format(values=" and ".join(saved))))
        elif event.status == "completed" and self._fresh is None:
            took = int(self.clock() - self.turn_started_at)
            if took >= 1:
                await self.add_row(DimRow(TURN_LINE.format(word=self._working_words()[1], took=_spell(took), at=_clock_time(self.wall_clock()))))
        elif event.status == "interrupted":
            await self.add_row(NoticeRow("Interrupted · tell the agent what to do instead"))
        self._turns_ended += 1
        # The turn of a fresh start's own `/clear` leaves the window busy: the fresh start sends the message next
        # (`_fresh_start`), and anything typed meanwhile waits behind it.
        self.busy = self._fresh is not None
        self.turn_id = None
        if not event.taken:
            self._reopenable = self._reopenable_before_turn  # the agent never took it: no conversation came of it
        # The route's own count of the turn, when it sent one, stands; a command that ran no model ends with zeros.
        if event.usage and any(event.usage.values()) and not self._turn_counted:
            self.last_tokens = dict(event.usage)
            self._redraw_usage()
        self._turn_counted = False
        self._steer_errors.clear()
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
        if event.call == "read_limits":
            row = self._limits_rows.pop(0) if self._limits_rows else None
            also, self._limits_also = self._limits_also, []
            shown = [panel for panel in (row, *also) if panel is not None and panel.is_attached]
            for panel in shown:
                panel.limits_line = event.message  # the read's outcome goes in its panel (contract rule 15)
            if shown:
                self._redraw_usage()
                return
        if event.call in (mcp_edit.PREPARE, mcp_edit.APPLY):
            # It names no change: it is the outcome of the call on its way, or of one dropped (said nothing for).
            if self._mcp_stage == ("preparing" if event.call == mcp_edit.PREPARE else "applying"):
                self._mcp_clear()
                await self.show_error(event.message)
            return
        if event.call == "refresh_usage":
            if not self._usage_refresh_ok:
                return
            self._usage_refresh_ok = False  # asked after every turn: say it once, then stop asking
        refused = event.call in ("new_session", "open_session") and self._switching is not None
        if refused:
            self._end_switch()  # refused: the window stays in its session and nothing on screen changes
        elif event.call == "list_sessions":
            self._listing = False
        await self.show_error(event.message)
        key = event.call[len("set_"):] if event.call in ("set_model", "set_effort", "set_mode") else ""
        if key in self.saved_start and key not in self._asked and key not in self._saved_said:
            # What the start asked for was refused, and it came from the settings file: said once for each.
            self._saved_said.add(key)
            value = self.saved_start[key]
            await self.add_row(NoticeRow(SAVED_MODE_REFUSED.format(mode=value) if key == "mode"
                                         else SAVED_VALUE_REFUSED.format(what=key, value=value)))
        if refused:
            await self._send_queued()  # a message queued while the switch was on its way goes to this session now

    # --- sessions in one window (contract rule 13) ---

    async def _switched(self) -> None:
        """A switch this screen asked for is confirmed: the conversation, the open sub-agent, the task rows and the
        context meter were the old session's, and go. The rate limits are the account's and stay. What follows
        (the new `SessionReady`, an opened session's history) is drawn as at start-up."""
        call = self._switching
        try:
            self.close_task_view()
            if self._task_focused() is not None:
                self._leave_tasks()
            for row in list(self.tasks.values()):
                await row.remove()
            self.tasks.clear()
            self.task_feeds.clear()
            self._unqueue()  # queued for the session left: back to the prompt box, never sent into the new one
            await self._clear_rows()
            self.context_left = self.context_used = self.context_size = None
            self.last_tokens = self.last_cost = None
            self._usage_rows.clear()  # gone with the rows; a read on its way still answers into `limits`, and
            # its panel keeps its place in `_limits_rows` so that the outcome is not taken for a later read's
            self._reopenable = call == "open_session"  # a fresh session cannot be reopened until it has had a turn
            # No turn runs in a session just switched to (a switch is refused while one runs): the window takes messages.
            self.busy = False
            self.turn_id = None
            self._draw_working()
        finally:
            # Only now: a message typed while the old rows go still goes back to the prompt box, never to the new
            # session while the screen shows the old one.
            self._switching = None

    async def _clear_rows(self) -> None:
        self.end_scene()
        await self.transcript.clear_rows(keep=None)
        self.items.clear()
        self.welcome = WelcomeBox()
        await self.transcript.add_row(self.welcome)
        self.welcome.show(self._welcome_facts())

    async def _start_switch(self, call: str, *args: Any) -> None:
        """`new_session()` or `open_session(id)`. Nothing on screen changes here: the rows go only once the
        route confirms the switch, so a refusal (a turn or jobs still running, a session open elsewhere) leaves
        the screen as it was, with the route's line."""
        if self.ended:
            await self.show_error("The session has ended.")
            return
        if self._switching is not None:
            await self.add_row(NoticeRow(SWITCHING_LINE))
            return
        self._keep_first_message()  # it is never sent into a session it was not given for
        self._switching = call
        if call == "open_session" and self.record is not None:  # it goes on in that session's work record
            self.record.opening(args[0] if args else None)
        if self._sending is not None:
            # A message is on its way to this session (its row is being drawn): it goes first, so it is never sent
            # into the one switched to; the route then refuses the switch while its turn runs.
            await self._sending.wait()
        try:
            await getattr(self.orchestrator, call)(*args)
        except Busy as exc:
            self._end_switch()
            await self.add_row(NoticeRow(str(exc)))
        except OrchestratorError as exc:
            self._end_switch()
            await self.show_error(str(exc))
        except Exception as exc:  # noqa: BLE001
            self._end_switch()
            await self.show_error(f"{call} failed: {exc}")
        else:
            return
        # Refused at the call: a message queued while it was on its way (a turn ended meanwhile) is not left waiting
        # for a later turn.
        await self._send_queued()

    def _end_switch(self) -> None:
        """A switch on its way was refused: the window takes messages again. A message queued meanwhile keeps its
        place ahead of anything typed while the refusal's line is drawn (`_send_queued` lets the hold go)."""
        self._switching = None
        self._queue_held = bool(self.queue)
        if self.record is not None:
            self.record.opening(None)

    async def _list_sessions(self, cursor: str | None) -> None:
        if self.ended:
            await self.show_error("The session has ended.")
            return
        if cursor is None:
            self._sessions, self._sessions_next = [], None
        self._listing = True
        try:
            await self.orchestrator.list_sessions(cursor)
        except Busy as exc:
            self._listing = False
            await self.add_row(NoticeRow(str(exc)))
        except OrchestratorError as exc:
            self._listing = False
            await self.show_error(str(exc))
        except Exception as exc:  # noqa: BLE001
            self._listing = False
            await self.show_error(f"list_sessions failed: {exc}")

    async def _ev_session_list(self, event: SessionList) -> None:
        if not self._listing:
            return  # nothing asked for it any more
        self._listing = False
        if self.choice.is_open and self.choice.purpose not in ("sessions", START_PICK):
            return  # another picker (the settings, the models) was opened meanwhile: the list is not put over it
        first_new = len(self._sessions)
        self._sessions.extend(event.sessions)
        self._sessions_next = event.next_cursor
        if not self._sessions:
            await self.add_row(NoticeRow(NO_SESSIONS))
            return
        self.open_sessions_picker(select=first_new if event.cursor else None)

    def open_sessions_picker(self, *, select: int | None = None, purpose: str = "sessions") -> None:
        now = self.wall_clock()
        items = [ChoiceItem(info.session_id, session_label(info),
                            " · ".join(part for part in (ago(info.used_at, now), info.made_by) if part))
                 for info in self._sessions]
        if self._sessions_next:
            items.append(ChoiceItem(MORE_SESSIONS, "More sessions…"))
        current = next((info.session_id for info in self._sessions if info.current), None)
        if self.approval.is_open:
            return
        self.menu.close()
        self._set_prompt_visible(False)
        self.choice.open(purpose, SESSIONS_TITLE, items, current, enabled=True, note=SESSIONS_NOTE,
                         window=SESSIONS_WINDOW, select=select)

    async def _pick_session(self, session_id: str) -> None:
        if session_id == MORE_SESSIONS:
            await self._list_sessions(self._sessions_next)
            return
        await self._open_session(session_id)

    async def _open_session(self, session_id: str) -> None:
        if self.ready is not None and session_id == self.ready.session_id:
            await self.add_row(NoticeRow(ALREADY_HERE.format(id=session_id)))
            return
        await self._start_switch("open_session", session_id)

    async def _ev_session_ended(self, event: SessionEnded) -> None:
        self.ended = True
        if event.reason == "failed_to_start" and self.ready is None and (
                self.saved_start or self.leave_on_failed_start):
            # Its start used saved values, and the session never was ready: the screen goes at once, and the command
            # line starts one fresh screen without them (a value the agent refuses must not keep abc from starting).
            # Without saved values, when nobody chose the agent: the command line starts the next best one.
            self.start_failed, self.start_error = True, event.error
            self.run_worker(self.action_quit(), group="calls", exit_on_error=False)
            return
        await self._show_start_notices()
        if self._mcp_stage is not None:
            # A route gives a call on its way its CallFailed before this (rule 16); this is for one that did not.
            self._mcp_drop(MCP_UNCONFIRMED if self._mcp_stage == "applying" else MCP_ENDED)
        if event.reason == "failed_to_start" and self.ready is None and self.failed_start_note:
            await self.add_row(NoticeRow(self.failed_start_note))
        self._keep_first_message()
        self.busy = False
        self._draw_working()
        for step in self.open_steps:
            step.close("Session ended")
        self.open_steps.clear()
        for request in list(self.approvals):
            self._ev_approval_closed(request.request_id)
        # Contract rule 10 returns every steered message before this; any a route left waiting goes back to
        # the prompt all the same, with nothing drawn for it.
        for number, text in list(self.steering.values()):
            self._give_back(number, text)
        self.steering.clear()
        self._draw_queue()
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
        if event.reason == "failed_to_start" and self.ready is None and self.pick_on_failed_start:
            self.action_model_picker(title=PICK_ANOTHER)  # a pick ends the window and the command line starts it

    # --- steering: messages sent into the running turn ---

    async def _ev_steer_delivered(self, event: SteerDelivered) -> None:
        """The agent has the message: it becomes the user's row here, and a reply it cut off ends here."""
        entry = self.steering.pop(event.message_id, None)
        if entry is None:
            return
        self._steer_notes.pop(event.message_id, None)
        self._draw_queue()
        await self.painter.end_texts()
        await self.painter.add_row(UserRow(entry[1]))

    async def _ev_steer_returned(self, event: SteerReturned) -> None:
        """The agent did not get the message. With no turn running it goes out as the next message, ahead of
        anything queued; otherwise it goes back to the prompt, ahead of what the user typed since."""
        entry = self.steering.pop(event.message_id, None)
        if entry is None:
            return
        number, text = entry
        self._shell_notes[:0] = self._steer_notes.pop(event.message_id, [])  # they go with the message when it goes
        if event.reason == "no_turn" and not self.ended:
            at = bisect.bisect(self._front, number)  # among the ones that came back, by sending order
            self._front.insert(at, number)
            self.queue.insert(at, text)
            self._draw_queue()
            await self._send_queued()  # at once when no turn runs; else when this one ends
            return
        self._draw_queue()
        self._give_back(number, text)
        if event.reason == "failed":
            line = event.error or "The message did not reach the agent."
            if line not in self._steer_errors:  # several messages failed with their turn: said once
                self._steer_errors.add(line)
                await self.show_error(line)

    def _give_back(self, number: int, text: str) -> None:
        """Puts a message back in the prompt, ahead of the draft. Messages given back together keep their
        sending order; once the user changes the prompt, all of it is the draft that later ones go ahead of."""
        current = self.prompt.text
        if current != self._returned_shown:
            self._returned, self._returned_draft = [], current
        self._returned.append((number, text))
        self._returned.sort()
        parts = [returned for _, returned in self._returned]
        if self._returned_draft:
            parts.append(self._returned_draft)
        self._history_pos = None
        self.prompt.set_text("\n".join(parts))
        self._returned_shown = self.prompt.text

    async def _send_everything_now(self, draft: str) -> None:
        """Ctrl+Enter: the messages that wait, and the draft after them, go to the agent in the turn that runs. On a
        route that cannot take one in, the turn is stopped and they go next."""
        caps = self.capabilities
        waiting = [text for text in self.queue if not text.startswith("/")]  # a command waits for the turn's end
        if draft.strip():
            waiting.append(draft)
        if not waiting:
            return
        if not (caps.send_now or caps.steer):
            if draft.strip():
                self.queue.append(draft)
            self._draw_queue()
            await self._interrupt()
            return
        self.queue[:] = [text for text in self.queue if text.startswith("/")]
        self._front.clear()
        for text in waiting:
            await self._steer(text, now=caps.send_now)

    async def _steer(self, text: str, *, now: bool = False) -> None:
        self._steer_count += 1
        number = self._steer_count
        message_id = f"steer-{number}"
        carried = images.for_message(self.image_store, text, self.capabilities.images)  # its marks' images
        if carried.refused:
            self._give_back(number, text)
            await self.show_error(carried.line or "")
            return
        self.steering[message_id] = (number, text)
        self._draw_queue()
        if self.record is not None:  # kept once the agent has it (`SteerDelivered`)
            self.record.steer(message_id, text)
        if self.guesser is not None:
            self.guesser.steer(message_id, text)
        sent, notes = self._with_notes(text)
        self._steer_notes[message_id], self._shell_notes[:notes] = self._shell_notes[:notes], []
        send = self.orchestrator.send_now if now else self.orchestrator.steer
        try:
            if carried.attachments:
                await send(message_id, sent, carried.attachments)
            else:
                await send(message_id, sent)
        except Exception as exc:  # noqa: BLE001 - nothing is lost: the message goes back to the prompt
            self._shell_notes[:0] = self._steer_notes.pop(message_id, [])
            if self.record is not None:
                self.record.steer_dropped(message_id)
            if self.guesser is not None:
                self.guesser.steer_dropped(message_id)
            if self.steering.pop(message_id, None) is None:
                return
            self._draw_queue()
            self._give_back(number, text)
            await self.show_error(str(exc) if isinstance(exc, OrchestratorError) else f"Could not send: {exc}")
        else:
            if carried.line:
                await self.add_row(NoticeRow(carried.line))

    # --- activity ---

    async def _place(self, row: Widget, parent_id: str | None) -> Widget:
        return await self.painter.place(row, parent_id)

    async def add_row(self, row: Widget) -> Widget:
        return await self.transcript.add_row(row)

    async def _ev_activity(self, ev: StreamEvent) -> None:
        await self.painter.paint(ev)

    async def _ev_history(self, event: SessionHistory) -> None:
        """A reopened session's earlier conversation (contract rule 11), drawn as ordinary rows mounted together.
        It is no turn: nothing goes busy, and the prompt stays as it is.

        A painter of its own draws it, its item ids forgotten after each turn: a route may give a new item the
        id an old one had (Codex numbers its messages per process), and a live step or text must never be drawn
        into an old row. A step a past turn left open is closed as a live turn's would be."""
        self.history_shown = True
        self._reopenable = True
        self.end_scene()
        painter = ActivityPainter(cwd=self._cwd, expanded=lambda: self.expanded)
        painter.transcript = self.transcript
        painter.begin_batch()
        try:
            if event.older:
                await painter.add_row(DimRow(OLDER_TURNS))
            for turn in event.turns:
                for entry in turn.entries:
                    if isinstance(entry, UserMessage):
                        await painter.add_row(UserRow(entry.text))
                    else:
                        await painter.paint(entry)
                await painter.close_open("Interrupted" if turn.status == "interrupted" else "No result")
                if turn.status == "failed":
                    await painter.add_row(ErrorRow(turn.error or "The turn failed."))
                elif turn.status == "interrupted":
                    await painter.add_row(NoticeRow(PAST_INTERRUPTED))
                painter.items.clear()
            await painter.add_row(DimRow(HISTORY_END))
        finally:
            await painter.end_batch()  # the transcript follows its end, so the view ends at the bottom

    def _cwd(self) -> str:
        return (self.ready.cwd if self.ready else "") or self.options.cwd

    # --- approvals ---

    def _ev_approval(self, request: ApprovalRequested) -> None:
        yes = launches.unasked(request, self._cwd())
        if yes is not None:
            self._call(self.orchestrator.answer, request.request_id, yes)
            return
        self.approvals.append(request)
        if not self.approval.is_open:
            self._show_approval(request)

    def _show_approval(self, request: ApprovalRequested) -> None:
        if self._mcp_stage == "asking":
            self._mcp_drop(MCP_APPROVAL)  # the approval takes the box's place: the change is not made unasked
        self.menu.close()
        self.choice.close()
        self._set_prompt_visible(False)
        self.approval.open(launches.asked(request))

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
        if event.message and event.option.kind != "deny":  # a Yes with a note: the note is the owner's next message
            self.run_worker(self._answer_and_tell(event), group="submit", exit_on_error=False)
            return
        self._call(self.orchestrator.answer, request.request_id, event.option.id,
                   edited_input=event.edited_input, message=event.message, **extra)

    async def _answer_and_tell(self, event: ApprovalBox.Answered) -> None:
        try:
            await self.orchestrator.answer(event.request.request_id, event.option.id, edited_input=event.edited_input)
        except Exception as exc:  # noqa: BLE001 - the note is not lost: it goes to the prompt, unsent
            draft = self.prompt.text
            self.prompt.set_text(f"{event.message}\n{draft}" if draft else event.message or "")
            await self.show_error(str(exc))
            return
        await self.submit(event.message or "")

    # --- tasks, usage, state ---

    async def _ev_task(self, event: TaskUpdated) -> None:
        row = self.tasks.get(event.task_id)
        now = self.clock()
        if row is None:
            colour = theme.TASK_COLOURS[len(self.tasks) % len(theme.TASK_COLOURS)]
            row = TaskRow(event.task_id, colour, now)
            self.tasks[event.task_id] = row
            step = self.items.get(event.item_id or "")
            words = launches.step_words(step.tool_name, step.call_input) if isinstance(step, StepRow) else None
            row.agent = words[2] if words else ""
            await self.task_list.mount(row)
            was_running: bool | None = None
        else:
            was_running = row.running
        if event.activity:
            row.activity = True
        row.state = event.state
        if row.activity and was_running is not None and row.running != was_running:
            # A task whose work comes as events runs once or more (contract rule 14): its row counts the run's
            # time and stays while it runs, and its transcript marks where a run ended and the next began.
            if row.running:
                row.started, row.ended, row.detail = now, None, ""
                self._feed(event.task_id, JobNote(RUN_AGAIN))
            else:
                row.detail = ""  # what it was doing: the run's end says what became of it (its error, if any)
                self._feed(event.task_id, RunEnded(RUN_ENDED.get(event.state, event.state)))
        if event.label:
            row.label = event.label
        if event.name and event.name != row.name_given:
            row.name_given = event.name
            # An answer posted before the name came (a late nickname) says whose it is with the name from here.
            for answer in self.query(TaskAnswerRow):
                if answer.task_id == event.task_id and not answer.named:
                    answer.renamed(f"{answer.kind} {_whose(event.name, answer.label)}")
        if event.kind:
            row.kind = event.kind
        if row.kind == "bridge" and not row.name_given and not row.asked:
            step = self.painter.items.get(event.item_id or "")  # the call that started it: the job's first words
            asked = step.call_input.get("prompt") if isinstance(step, StepRow) and isinstance(step.call_input, dict) else None
            if isinstance(asked, str) and asked.strip():
                row.asked = short_args(asked.strip().splitlines()[0], limit=ASKED_CHARS)
        moved = bool(event.job_id) and row.job_id is not None and event.job_id != row.job_id
        if event.job_id:
            row.job_id = event.job_id
        if event.model:
            row.model = event.model
        if event.ran_on:
            row.ran_on = event.ran_on
        if event.backend:
            row.backend = event.backend
        if event.detail:
            row.detail = event.detail
        if event.usage:
            row.tokens = event.usage.get("total_tokens") or 0
        if not row.running and row.ended is None:
            row.ended = now
        row.draw(now)
        if self.viewing == event.task_id:
            if moved:
                # The route corrected the job (a log taken for another's): the open view follows the row's job.
                self.run_worker(self._follow_moved_job(event.task_id), group="subswitch", exit_on_error=False)
            else:
                self._draw_sub_head()

    async def _follow_moved_job(self, task_id: str) -> None:
        """The open view's row now names another job: its transcript is cleared and the new job's is followed,
        with the keyboard left where it is."""
        row = self.tasks.get(task_id)
        if row is None or self.viewing != task_id or not row.job_id:
            return
        if self.sub_log is not None and self.sub_log.facts.job_id == row.job_id:
            return
        try:
            log = JobLog(self.state_dir, row.job_id)
        except ValueError:
            self.flash(f"No transcript to open for {row.title}: {row.job_id!r} is not a job id")
            self.close_task_view()
            return
        self.sub_log = log  # the worker following the old job stops and clears its rows
        self._sub_wake.set()
        if self._sub_worker is not None:
            try:
                await self._sub_worker.wait()
            except Exception:  # noqa: BLE001 - it failed or was cancelled; its rows are its own to clear
                pass
        if self.viewing != task_id or self.sub_log is not log:
            return  # closed, or moved again, meanwhile
        self._sub_wake = asyncio.Event()
        self._draw_sub_head()
        self._sub_worker = self.run_worker(self._follow_job(task_id, log), group="subview", exit_on_error=False)

    # --- tasks: the keyboard on the rows, stopping one ---

    def _task_rows(self) -> list[TaskRow]:
        return list(self.tasks.values())

    def _task_focused(self) -> TaskRow | None:
        focused = self.focused
        return focused if isinstance(focused, TaskRow) else None

    def _show_task_rows(self) -> None:
        now = self.clock()
        for row in self._task_rows():
            old = row.ended is not None and now - row.ended > TASK_KEEP_SECONDS
            keep = self._all_tasks or row.task_id == self.viewing or row.has_focus
            row.set_class(old and not keep, "gone")

    def action_tasks(self) -> None:
        """Put the keyboard on the task rows (Ctrl+T, /tasks)."""
        if self.approval.is_open or self.choice.is_open:
            return
        rows = self._task_rows()
        if not rows:
            self.flash("No background tasks")
            return
        self.menu.close()
        self._all_tasks = True
        self._show_task_rows()
        target = self.tasks.get(self.viewing or "") or next((r for r in rows if r.running), rows[-1])
        self.call_after_refresh(target.focus)

    def _leave_tasks(self) -> None:
        self._all_tasks = False
        self._show_task_rows()
        for box in (self.approval, self.choice):
            if box.is_open:
                box.focus()
                return
        self.prompt.focus()

    def on_task_row_action(self, event: TaskRow.Action) -> None:
        if not self.screen_stack:
            return  # the window is closing: the row that had the keyboard says it lost it
        row, action = event.row, event.action
        if action in ("focus", "blur"):
            if action == "blur":
                self.call_after_refresh(self._after_task_blur)
            self._draw_footer()
            if self.prompt.vim_on:
                self._draw_sub_head()  # its Esc hint counts vim's Esc only while the prompt has the keyboard
            return
        if action in ("up", "down"):
            rows = [r for r in self._task_rows() if not r.has_class("gone")]
            if row in rows:
                rows[(rows.index(row) + (1 if action == "down" else -1)) % len(rows)].focus()
        elif action == "open":
            self.run_worker(self.open_task(row.task_id), group="calls", exit_on_error=False)
        elif action == "stop":
            self.stop_task(row.task_id)

    def _after_task_blur(self) -> None:
        if self._task_focused() is None and self._all_tasks:
            self._all_tasks = False
            self._show_task_rows()
        for row in self._task_rows():
            row.draw()  # an ended row is not redrawn by the clock: take its pointer away now
        self._draw_footer()
        if self.prompt.vim_on:
            self._draw_sub_head()

    # --- a task whose work comes as events (contract rule 14) ---

    def _feed(self, task_id: str, item: FeedItem) -> None:
        """Keeps one item of a task's own work for its transcript, and hands it to the transcript if it is open.
        Work of a task with no row is kept too: the rule puts its row first, and a row may still come."""
        feed = self.task_feeds.get(task_id)
        if feed is None:
            feed = self.task_feeds[task_id] = TaskFeed()
        feed.add(item)
        if self.viewing == task_id and self._sub_events is not None:
            self._sub_events.put_nowait(item)

    async def _ev_task_answer(self, event: TaskAnswer) -> None:
        """A sub-agent's answer, in the conversation, with or without a turn open: marked with whose it is."""
        row = self.tasks.get(event.task_id)
        name = event.name or (row.name_given if row is not None else None)
        label = event.label or (row.label if row is not None else event.task_id)
        kind = row.kind_word if row is not None else "Sub-agent"
        colour = row.colour if row is not None else theme.TASK_COLOURS[0]
        await self.add_row(TaskAnswerRow(f"{kind} {_whose(name, label)}", event.text, colour, task_id=event.task_id,
                                         kind=kind, label=label, named=bool(name)))

    async def _follow_events(self, task_id: str, first: list[FeedItem], queue: asyncio.Queue[FeedItem | None]) -> None:
        """An open transcript of a task whose work comes as events: what was kept, then each item as it comes,
        until the view closes or another opens. Its rows are cleared behind the scenes, as a job's are."""
        view, painter = self.sub_view, self.sub_painter
        try:
            if first:
                painter.begin_batch()
                try:
                    for item in first:
                        await self._paint_feed_item(painter, item)
                finally:
                    await painter.end_batch()
            while self.viewing == task_id and self._sub_events is queue:
                item = await queue.get()
                items = [item]
                while not queue.empty():
                    items.append(queue.get_nowait())
                if any(i is None for i in items) or self._sub_events is not queue:
                    break
                many = len(items) > SUB_BATCH
                if many:
                    items = collapse(items)  # type: ignore[arg-type]
                    painter.begin_batch()
                try:
                    for one in items:
                        await self._paint_feed_item(painter, one)  # type: ignore[arg-type]
                finally:
                    if many:
                        await painter.end_batch()
        finally:
            painter.items.clear()
            painter.open_steps.clear()
            painter.open_texts.clear()
            painter.loose_text = painter.loose_thinking = None
            await view.clear_rows(keep=None)

    async def _paint_feed_item(self, painter: ActivityPainter, item: FeedItem) -> None:
        if isinstance(item, RunEnded):
            await painter.close_open(item.text.rstrip("."))
            painter.items.clear()  # the next run's items are drawn as new rows
            await painter.add_row(NoticeRow(item.text))
        elif isinstance(item, JobNote):
            await painter.add_row(ErrorRow(item.text) if item.error else NoticeRow(item.text))
        else:
            await painter.paint(item)

    def stop_task(self, task_id: str) -> None:
        row = self.tasks.get(task_id)
        if row is None:
            return
        if not row.running and not (row.activity and self.capabilities.stop_task):
            self.flash(f"{row.title} has already ended")
        elif not self.capabilities.stop_task:
            self.flash("This session cannot stop a task")
        elif not row.running:
            # A sub-agent whose run has ended may have been given more work it has not started yet: its row still says
            # how its last run ended, and the route alone knows. The route stops that run as it starts, or refuses.
            self.run_worker(self._stop_ended(row), group="calls", exit_on_error=False)
        else:
            self.flash(f"Stopping {row.title.rstrip("…")}…")
            self._call(self.orchestrator.stop_task, task_id)

    async def _stop_ended(self, row: TaskRow) -> None:
        """x on a sub-agent's row whose run has ended (`stop_task`): one flash either way, never an error row."""
        try:
            await self.orchestrator.stop_task(row.task_id)
        except OrchestratorError:
            self.flash(f"{row.title} has already ended")
        except Exception as exc:  # noqa: BLE001
            await self.show_error(f"stop_task failed: {exc}")
        else:
            self.flash(f"Stopping {row.title} when it starts its work…")

    # --- an open sub-agent ---

    @property
    def active_transcript(self) -> Transcript:
        """The transcript the scrolling keys act on: the open sub-agent's, else the conversation's."""
        return self.sub_view if self.viewing is not None else self.transcript

    async def open_task(self, task_id: str) -> None:
        """Show a bridge job's transcript in place of the conversation, and follow it while it runs."""
        row = self.tasks.get(task_id)
        if row is None:
            return
        if self._mcp_stage == "asking":  # its transcript would cover the row that says what is asked
            self.flash(MCP_ANSWER_FIRST)
            return
        if not row.job_id and row.activity:
            await self._open_events(row)
            return
        if not row.job_id:
            self.flash(f"No transcript to open for {row.title}: only a bridge job has one")
            return
        try:
            log = JobLog(self.state_dir, row.job_id)
        except ValueError:
            self.flash(f"No transcript to open for {row.title}: {row.job_id!r} is not a job id")
            return
        self.close_task_view()
        if self._sub_worker is not None:  # the view before this one is still clearing its rows
            try:
                await self._sub_worker.wait()
            except Exception:  # noqa: BLE001 - it failed or was cancelled; its rows are its own to clear
                pass
        self.viewing, self.sub_log = task_id, log
        self._sub_wake = asyncio.Event()
        self.transcript.add_class("away")
        self.sub_head.add_class("on")
        self.sub_view.add_class("on")
        self.sub_view.anchor()
        self._draw_sub_head()
        self._leave_tasks()
        self._sub_worker = self.run_worker(self._follow_job(task_id, log), group="subview", exit_on_error=False)

    async def _open_events(self, row: TaskRow) -> None:
        """Show the transcript of a task whose work comes as events in place of the conversation: what was kept of
        it, then what comes while it is open (contract rule 14)."""
        self.close_task_view()
        if self._sub_worker is not None:  # the view before this one is still clearing its rows
            try:
                await self._sub_worker.wait()
            except Exception:  # noqa: BLE001 - it failed or was cancelled; its rows are its own to clear
                pass
        # What was kept and the queue for what comes next are taken together, with no wait between them, so no
        # event is drawn twice or left out.
        feed = self.task_feeds.get(row.task_id)
        first: list[FeedItem] = feed.snapshot() if feed is not None else []
        left_out = feed.left_out if feed is not None else 0
        if len(first) > SUB_TAIL:
            left_out += len(first) - SUB_TAIL
            first = first[-SUB_TAIL:]
        if left_out:
            first.insert(0, JobNote(FEED_LEFT_OUT.format(count=left_out)))
        queue: asyncio.Queue[FeedItem | None] = asyncio.Queue()
        self.viewing, self.sub_log, self._sub_events = row.task_id, None, queue
        self._sub_wake = asyncio.Event()
        self.transcript.add_class("away")
        self.sub_head.add_class("on")
        self.sub_view.add_class("on")
        self.sub_view.anchor()
        self._draw_sub_head()
        self._leave_tasks()
        self._sub_worker = self.run_worker(self._follow_events(row.task_id, first, queue), group="subview",
                                           exit_on_error=False)

    def close_task_view(self) -> None:
        """Back to the conversation, at once. The sub-agent's rows are cleared behind the scenes by
        the worker that drew them; only opening the next sub-agent waits for that."""
        if self._sub_events is not None:
            self._sub_events.put_nowait(None)  # the worker following a task's events stops and clears its rows
            self._sub_events = None
        if self.viewing is not None:
            self.viewing = self.sub_log = None
            self.sub_head.remove_class("on")
            self.sub_view.remove_class("on")
            self.transcript.remove_class("away")
            self._show_task_rows()
        self._sub_wake.set()

    def _draw_sub_head(self) -> None:
        row = self.tasks.get(self.viewing or "")
        log = self.sub_log
        if row is not None and log is None and row.activity and not row.job_id:
            state = {"started": "running", "progress": "running"}.get(row.state, row.state)
            label = row.label if row.name_given and row.label != row.name_given else ""
            parts = [row.name_given or row.label, label, row.kind_word, row.model, state]
            text = " · ".join(part for part in parts if part)
            self.sub_head.update(Content.assemble((f"{theme.POINTER} ", row.colour), (text, theme.TEXT),
                                                  (SUB_HEAD_BACK.format(esc=self.esc_keys()), theme.DIM)))
            return
        if row is None or log is None:
            return
        facts = log.facts
        state = facts.status or {"started": "running", "progress": "running"}.get(row.state, row.state)
        parts = [row.title, row.backend or facts.backend, row.model or facts.model, facts.effort,
                 f"job {facts.job_id}", state]
        text = " · ".join(part for part in parts if part)
        self.sub_head.update(Content.assemble((f"{theme.POINTER} ", row.colour), (text, theme.TEXT),
                                              (SUB_HEAD_BACK.format(esc=self.esc_keys()), theme.DIM)))

    async def _follow_job(self, task_id: str, log: JobLog) -> None:
        view, painter = self.sub_view, self.sub_painter
        first, waiting, done = True, False, False
        try:
            while self.sub_log is log:
                items: list[Any] = []
                if not done:
                    try:
                        items = await asyncio.to_thread(log.poll)
                    except FileNotFoundError:
                        row = self.tasks.get(task_id)
                        if row is not None and row.running:
                            if not waiting:
                                waiting = True
                                await view.add_row(NoticeRow(f"Waiting for the log of job {log.facts.job_id} in {log.path.parent}"))
                        else:
                            done = True
                            await view.add_row(ErrorRow(f"There is no stream log for job {log.facts.job_id} in {log.path.parent}"))
                    except StreamGone:
                        done = True
                        await view.add_row(ErrorRow("This job's stream log was removed while it was open."))
                    except OSError as exc:
                        done = True
                        await view.add_row(ErrorRow(f"This job's stream log could not be read: {exc}"))
                if self.sub_log is not log:
                    break
                if items:
                    # Many at once (a log that already holds a lot, a burst): fewer events, and the
                    # rows go on screen together. A few at a time are drawn as they come.
                    many = first or len(items) > SUB_BATCH
                    if many:
                        items = collapse(items)
                        if first and len(items) > SUB_TAIL:
                            # Every row costs time to lay out: a very long log opens on its newest
                            # part, under what the sub-agent was asked.
                            asked = [item for item in items[:1] if isinstance(item, JobPrompt)]
                            left_out = len(items) - SUB_TAIL - len(asked)
                            note = JobNote(f"The first {left_out} events of this job are not shown here. "
                                           f"`agent-bridge watch {log.facts.job_id}` prints the whole log.")
                            items = [*asked, note, *items[-SUB_TAIL:]]
                        painter.begin_batch()
                    first = False
                    try:
                        for item in items:
                            if isinstance(item, JobPrompt):
                                await painter.add_row(UserRow(item.text))
                            elif isinstance(item, JobNote):
                                await painter.add_row(ErrorRow(item.text) if item.error else NoticeRow(item.text))
                            else:
                                await painter.paint(item)
                    finally:
                        if many:
                            await painter.end_batch()
                    self._job_facts_to_row(task_id, log)
                if log.ended and not done:
                    done = True
                    await painter.close_open("Job ended")
                    self._draw_sub_head()
                try:
                    await asyncio.wait_for(self._sub_wake.wait(), SUB_POLL_SECONDS)
                except asyncio.TimeoutError:
                    pass
        finally:
            painter.items.clear()
            painter.open_steps.clear()
            painter.open_texts.clear()
            painter.loose_text = painter.loose_thinking = None
            await view.clear_rows(keep=None)

    def _job_facts_to_row(self, task_id: str, log: JobLog) -> None:
        """The log's header knows the job's name and model even when the route did not say."""
        row = self.tasks.get(task_id)
        if row is None:
            return
        facts = log.facts
        if facts.label and not row.name_given:
            row.name_given = facts.label
        row.model = row.model or facts.model
        row.backend = row.backend or (facts.backend or "")
        row.draw()
        if self.viewing == task_id:
            self._draw_sub_head()

    def _ev_usage(self, event: UsageUpdated) -> None:
        if event.context_used is not None and event.context_size:
            used = event.context_used * 100 / event.context_size
            self.context_left = max(0, min(100, round(100 - used)))
            self.context_used, self.context_size = event.context_used, event.context_size
        if event.tokens and any(event.tokens.values()):  # a command that ran no model reports all zeros
            self.last_tokens = dict(event.tokens)
            self._turn_counted = self.turn_id is not None
        if event.cost_usd is not None:
            self.last_cost = event.cost_usd
        if event.answers == "read_limits":
            # A read's answer is the whole list (contract rule 15): windows it does not name are forgotten.
            self.limits = {limit.name: limit for limit in event.limits}
            row = self._limits_rows.pop(0) if self._limits_rows else None
            also, self._limits_also = self._limits_also, []
            for panel in (row, *also):
                if panel is not None:
                    panel.limits_line = None
        else:
            for limit in event.limits:
                # An update with no windows (the context alone) keeps the ones known. A window pushed with no label
                # of its own keeps the one its route gave it before, so a read's label is not lost at the next push.
                known = self.limits.get(limit.name)
                if limit.label is None and known is not None and known.label:
                    limit = dataclasses.replace(limit, label=known.label)
                self.limits[limit.name] = limit
        if event.limits:
            self._remember_models()
        self._draw_footer()
        self._redraw_usage()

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
        """The footer's left side: the permission mode's hint. With vim mode on, the vim mode's line stands where
        "? for shortcuts" is, and after the permission mode, so a narrow window cuts it first."""
        style, label = self.mode_style()
        colour = theme.MODE_COLOURS[style]
        vim_label = self.prompt.vim_label
        if style == theme.MODE_DEFAULT:
            # A route's first mode named "Default" is the one that asks: "manual", as Claude Code calls it.
            named = label.lower() if label and label.lower() != "default" else "manual"
            hint = f"{theme.PLAN_ICON} {named} mode on · "
            return Content.styled(hint + (vim_label or (QUEUED if self.queue else "? for shortcuts")), theme.DIM)
        cycle = (f" · {QUEUED}" if self.queue else " (shift+tab to cycle)", theme.DIM)
        if style == theme.MODE_PLAN:
            hint = Content.assemble((f"{theme.PLAN_ICON} plan mode on", colour), cycle)
        else:
            hint = Content.assemble((f"{theme.FAST_ICON} {label.lower()} on", colour), cycle)
        return Content.assemble(hint, (f" · {vim_label}", theme.DIM)) if vim_label else hint

    def esc_keys(self) -> str:
        """What a hint that names Esc says to press: "esc esc" while vim mode in the prompt box takes the next Esc
        (insert mode, a visual mode, a half-typed command; `action_escape` offers it the key before what the hint
        names), else "esc"."""
        prompt = self.prompt
        return ESC_TWICE if prompt.vim_takes_escape and prompt.display and self.focused is prompt else ESC_ONCE

    def _vim_changed(self) -> None:
        """The vim mode's line changed: the footer shows it, and the hints that name Esc may now name it once."""
        self._draw_footer()
        self._draw_working()
        self._draw_sub_head()

    def _draw_footer(self) -> None:
        if self._flash_text and self.clock() < self._flash_until:
            self.footer_left.update(Content.styled(self._flash_text, theme.DIM))
        elif self._search is not None or self.prompt.text.startswith("!"):
            self.footer_left.update(Content.styled(SEARCH_KEYS if self._search is not None else SHELL_HINT, theme.DIM))
        elif self._task_focused() is not None:
            self._flash_text = ""
            self.footer_left.update(Content.styled(TASK_HINT_KEYS.format(esc=self.esc_keys()), theme.DIM))
        else:
            self._flash_text = ""
            self.footer_left.update(self.mode_hint())
        parts = [part for part in (self._model_label(), self.effort) if part]
        if self.context_left is not None:
            parts.append(f"{self.context_left}% context left")
        self.footer_right.update(self._with_fast(parts))
        box = self.query_one("#prompt-box")
        style, _ = self.mode_style()
        for key in (theme.MODE_PLAN, theme.MODE_ACCEPT, theme.MODE_BYPASS):
            box.set_class(style == key, f"mode-{key}")

    def flash(self, text: str) -> None:
        self._flash_text = text
        self._flash_until = self.clock() + FLASH_SECONDS
        self._draw_footer()

    def _working_words(self) -> tuple[str, str]:
        return theme.WORKING_WORDS[self._turns_ended % len(theme.WORKING_WORDS)]

    def _draw_working(self) -> None:
        self.working.set_class(self.busy, "on")
        self._draw_strip()
        if not self.busy:
            return
        self.end_scene()
        if self.guess:
            self._guessed("")  # a turn runs: the guess was for before it
        elapsed = max(0, int(self.clock() - self.turn_started_at))
        glyph = theme.WORKING_FRAMES[self._frame % len(theme.WORKING_FRAMES)]
        word = f"{self._working_words()[0]}…"
        if theme.look() is None:
            words: list[tuple[str, str] | str] = [f"{word} "]
        else:
            # the word in the look's colour, with a bright spot passing over it (`SHIMMER_STEP` letters a tick)
            at = (self._frame * SHIMMER_STEP) % (len(word) + 8) - 4
            words = [(c, theme.BRAND_SHIMMER if abs(n - at) < 1.5 else theme.BRAND) for n, c in enumerate(word)]
            words.append(" ")
        self.working.update(Content.assemble((f"{glyph} ", theme.BRAND), *words,
                                             (WORKING_HINT.format(elapsed=elapsed, esc=self.esc_keys()), theme.DIM)))
        welcome = getattr(self, "welcome", None)
        if welcome is not None:
            welcome.step(self._frame)  # the header's picture moves while abc works

    def _draw_strip(self) -> None:
        """The prompt's top edge while abc works, with a look in use and the strip not turned off: a band of the
        look's colours (`theme.STRIP`) drifting along, and a bright bead running across it. Otherwise the plain rule."""
        colours = theme.STRIP
        on = self.busy and bool(colours) and self.settings is not None and self.settings.strip == "on"
        self.strip.set_class(on, "on")
        if self.prompt_box is not None:  # held, not looked up: a tick can come as the window closes
            self.prompt_box.set_class(on, "stripped")
        if not on:
            return
        width = max(1, self.strip.size.width or self.size.width)
        frame, many = self._frame, len(colours)
        bead = (frame * STRIP_BEAD) % (width + 20) - 10
        runs: list[list] = []  # [cells, colour]: a run of one colour is written as one piece
        for x in range(width):
            near = abs(bead - x)
            if near < 2:
                colour = colours[-1]
            elif near < 5:
                colour = colours[-2]
            else:
                colour = colours[int(((x + frame * STRIP_DRIFT) % width) / width * (many - 2))]
            if runs and runs[-1][1] == colour:
                runs[-1][0] += 1
            else:
                runs.append([1, colour])
        parts = [("▀" * cells, colour) for cells, colour in runs]
        self.strip.update(Content.assemble(*parts), layout=False)  # one line, always: no laying out the screen

    def _draw_queue(self) -> None:
        """Above the prompt: the messages going into the running turn, marked so, then the queued ones."""
        self.queued.set_class(bool(self.queue or self.steering), "on")
        parts: list[tuple[str, str] | str] = []
        for _, text in self.steering.values():
            if parts:
                parts.append("\n")
            parts += [f"> {' '.join(text.split())}", (STEERING_MARK, theme.DIM)]
        for text in self.queue:
            if parts:
                parts.append("\n")
            parts.append(f"> {' '.join(text.split())}")
        self.queued.update(Content.assemble(*parts))
        self._draw_footer()

    def _ev_tick(self) -> None:
        self._frame += 1
        if self.busy:
            self._draw_working()
        now = self.clock()
        for row in self.tasks.values():
            if row.running:
                row.draw(now)
        self._show_task_rows()
        if self._flash_text and now >= self._flash_until:
            self._draw_footer()
        waiting = getattr(self.record, "has_lines", None)
        if callable(waiting) and waiting() is True:  # put by the record's writer between two events of the session
            self.call_later(self._record_lines)

    # --- sending ---

    def on_prompt_area_submitted(self, event: PromptArea.Submitted) -> None:
        text = event.text
        if not text.strip():
            return
        insert = self.prompt.vim_typing  # with vim mode on, the mode a message that cannot be sent comes back in
        kind = self._mcp_kind(text)
        if kind is not None:
            # Before anything else: never saved in the history, queued, steered, drawn or sent (it may hold secrets).
            # Another word after /mcp gets the usage and stays in the box too: it may be a message that only starts
            # like the command (a path, `/mcp.json`), or the command mistyped, and either is the user's to put right.
            refusal = mcp_edit.MCP_IN_MESSAGE if kind == mcp_edit.MIXED else (
                self._mcp_refusal() if kind == mcp_edit.EDIT else mcp_edit.USAGE)
            if refusal is not None:
                self.menu.close()
                self.run_worker(self.add_row(NoticeRow(refusal)), group="submit", exit_on_error=False)
                return  # left in the box as typed
            self.prompt.set_text("", insert=True)
            self.menu.close()
            self._history_pos = None
            self.run_worker(self._mcp_command(text), group="submit", exit_on_error=False)
            return
        self.prompt.set_text("", insert=True)
        self.menu.close()
        self._history_pos = None
        self.history.add(text)
        if text.startswith("!") and text[1:].strip():
            self._run_shell(text[1:].strip())
            return
        self.run_worker(self.submit(text, insert=insert), group="submit", exit_on_error=False)

    def on_prompt_area_send_now(self, event: PromptArea.SendNow) -> None:
        text = event.text
        at_rest = (not self.busy or self.ended or self._queue_held or self._before_start or self._fresh is not None
                   or self._switching is not None)
        if self._search is not None or at_rest or text.startswith(("/", "!")) or self._mcp_kind(text) is not None:
            if text.strip() and self._search is None:
                self.on_prompt_area_submitted(PromptArea.Submitted(self.prompt, text))  # as Enter does
            return
        if text.strip():
            self.prompt.set_text("", insert=True)
            self._history_pos = None
            self.history.add(text)
        self.menu.close()
        self.run_worker(self._send_everything_now(text), group="submit", exit_on_error=False)

    async def submit(self, text: str, *, insert: bool | None = None) -> None:
        """A message or command from the prompt. One that cannot be sent goes back to the prompt box, with vim mode
        on in the mode it was sent from (`insert`; None keeps the box's mode)."""
        if self._mcp_kind(text) is not None:
            await self._mcp_typed(text)  # whichever way it came: never saved, queued, steered or sent
            return
        if self._before_start and text.strip() != "/exit":
            # No session yet: the picker before start is loading, checking the one picked, or it is starting.
            draft = self.prompt.text
            self._history_pos = None
            self.prompt.set_text(f"{text}\n{draft}" if draft else text, insert=insert)
            self.flash(STARTING if self._starting else PICK_FIRST)
            return
        if text.startswith("/") and await self.run_slash(text):
            return
        if self.ended:
            await self.show_error("The session has ended.")
            return
        if self._switching is not None:
            # It would go to the session being left, or before the new one's history: it goes back to the prompt,
            # ahead of anything typed since.
            draft = self.prompt.text
            self._history_pos = None
            self.prompt.set_text(f"{text}\n{draft}" if draft else text, insert=insert)
            self.flash(SWITCHING_LINE)
            return
        if self._queue_held:
            self.queue.append(text)  # behind the message a refused switch is sending now
            self._draw_queue()
            return
        if self.busy:
            if self.capabilities.steer:
                await self._steer(text)  # into the running turn; its row comes when the agent has it
            else:
                self.queue.append(text)
                self._draw_queue()
            return
        # A message sent now is answered in the conversation: show it. One that was queued and goes
        # out later leaves an open sub-agent alone.
        self.close_task_view()
        await self._send(text, insert=insert)

    async def _send(self, text: str, *, front: int | None = None, insert: bool | None = None,
                    sending: asyncio.Event | None = None) -> None:
        sending = self._sending = sending or asyncio.Event()
        try:
            await self._send_now(text, front, insert)
        finally:
            sending.set()
            if self._sending is sending:
                self._sending = None

    async def _send_now(self, text: str, front: int | None, insert: bool | None = None) -> None:
        carried = images.for_message(self.image_store, text, self.capabilities.images)  # its marks' images
        if carried.refused:
            await self._not_sent(text, carried.line or "", insert)
            return
        row = UserRow(text)
        await self.add_row(row)
        self.transcript.follow()
        self.busy = True
        self.turn_started_at = self.clock()
        self._draw_working()
        carrying = self.carry is not None and not text.lstrip().startswith("/")
        if carrying:
            sent = await self._carry_message(text)  # the conversation carried on: its handover and the message
        else:
            sent = await self._fresh_start(text)  # the handover and the message, when the session was started again
        sent, notes = self._with_notes(sent)
        await self._lines_before_send()
        # the work record (`record.py`) keeps it before its turn's events can come, and takes it back if it is not sent;
        # the owner's own words only, never a handover
        owner = self.record.owner(text) if self.record is not None else None
        guessed = self.guesser.owner(text) if self.guesser is not None else None  # the same for abc's own guess
        try:
            try:
                if carried.attachments:
                    await self.orchestrator.send(sent, carried.attachments)
                else:
                    await self.orchestrator.send(sent)
            except BaseException:
                if self.record is not None:
                    self.record.withdraw(owner)
                if self.guesser is not None:
                    self.guesser.withdraw(guessed)
                raise
        except Busy as exc:
            await row.remove()
            if self.turn_id is not None:
                # A turn the route started that this screen has not drawn yet: the message waits behind it.
                self.queue.insert(0, text)
                if front is not None:
                    self._front.insert(0, front)
                self._draw_queue()
                return
            await self._not_sent(text, str(exc), insert)
        except OrchestratorError as exc:
            self.busy = False
            self._draw_working()
            await self.show_error(str(exc))
        except Exception as exc:  # noqa: BLE001
            self.busy = False
            self._draw_working()
            await self.show_error(f"Could not send: {exc}")
        else:
            del self._shell_notes[:notes]
            if carrying:
                self.carry = None  # given: the next messages go as typed
            if carried.line:
                await self.add_row(NoticeRow(carried.line))

    async def _fresh_start(self, text: str) -> str:
        """What goes to the agent for the owner's message: the message as typed, or, when the decision says so
        (`handover.py`), the handover and the message after the session was started again. The rows on screen stay;
        one line says what happened, or why it did not happen once it was begun. The model, effort and mode stay."""
        ready, trace, work_record = self.ready, self.trace, self.record
        if ready is None or trace is None or work_record is None or text.lstrip().startswith("/"):
            return text
        route = ready.orchestrator or getattr(self.orchestrator, "name", None)
        waiting = bool(self.queue or self.steering or self.approval.is_open or self._switching is not None
                       or self._mcp_stage is not None or any(row.running for row in self.tasks.values()))
        try:
            if route != handover.ROUTE or not getattr(self.options, "fresh_start", True) or waiting:
                return text
            # This window's counts and the record of the turn that has just ended, written first (each given the
            # same bound): the decision reads the one, the handover the other.
            await asyncio.gather(asyncio.to_thread(trace.writer.flush, handover.JOIN_WAIT_SECONDS),
                                 asyncio.to_thread(work_record.writer.flush, handover.JOIN_WAIT_SECONDS))
            plan = await asyncio.to_thread(
                handover.plan, work_record.state_dir, trace.state_dir, ready.session_id, text, route=route,
                setting=True, record_on=True, tracing_on=True, in_turn=self.turn_id is not None, waiting=waiting,
                now=self.wall_clock(), cwd=self.options.cwd,
                warm=bool(getattr(self.options, "fresh_start_warm", handover.WARM)))
        except handover.Unreadable:
            await self.add_row(NoticeRow(handover.NOT_READ))
            return text
        except Exception:  # noqa: BLE001 - no fresh start is ever a reason not to send
            return text
        if plan is None:
            return text
        model, effort, mode = self.model, self.effort, self.mode
        clearing = self._fresh = handover.Clearing(plan.old_session)
        try:
            try:
                await self.orchestrator.send(handover.CLEAR)
            except Exception as exc:  # noqa: BLE001 - refused: nothing changed
                await self.add_row(NoticeRow(handover.NO_CLEAR.format(why=str(exc) or type(exc).__name__)))
                return text
            try:
                await asyncio.wait_for(clearing.ended.wait(), handover.CLEAR_WAIT_SECONDS)
            except asyncio.TimeoutError:
                # Sent now, the message would go behind the clear's turn as typed, and into the new session with no
                # handover and without the saved model, effort and mode. It is held until that turn has ended (or
                # the session has), which says whether there is a new session: one line says so meanwhile.
                await self.add_row(NoticeRow(handover.CLEAR_LATE.format(seconds=round(handover.CLEAR_WAIT_SECONDS))))
                await clearing.ended.wait()
            if self.ended or clearing.lost:
                return text  # the session ended meanwhile: nothing was started again, and the send says so
            if clearing.new_session is None:
                await self.add_row(NoticeRow(handover.NO_CLEAR.format(why="Claude Code started no new session")))
                return text
            filed = await asyncio.to_thread(handover.ensure_joined, work_record.state_dir, clearing.new_session,
                                            plan.conversation, writer=work_record.writer, model=self.model,
                                            tell=_record_tell(work_record, clearing.new_session))
            await self._keep_settings(model, effort, mode)
            trace.fresh_start(plan.set_aside, len(plan.handover))
            await self.add_row(NoticeRow(plan.notice(filed)))
            return plan.message(text)
        finally:
            self._fresh = None
            if not self.ended:
                self.busy = True  # the clear's turn ended: the message's own turn is on its way
                self.turn_started_at = self.clock()
            self._draw_working()

    async def _carry_message(self, text: str) -> str:
        """The handover and the message of the conversation carried on (`carry.py`), once this new session is filed
        under it in the work record; when it cannot be, the same, and one line says so."""
        from agent_bridge.chat.carry import NOT_FILED

        carry, ready, work_record = self.carry, self.ready, self.record
        filed = False
        if ready is not None and work_record is not None:
            try:
                filed = await asyncio.to_thread(handover.ensure_joined, work_record.state_dir, ready.session_id,
                                                carry.conversation, writer=work_record.writer, model=self.model,
                                                route=carry.to_route, tell=_record_tell(work_record, ready.session_id))
            except Exception:  # noqa: BLE001 - not filed: said below
                filed = False
        if not filed:
            await self.add_row(NoticeRow(NOT_FILED))
        # what filing the session told of (the record's one decision, `record._row`), before the handover goes
        await self._record_lines()
        return carry.message(text)

    async def _lines_before_send(self) -> None:
        """A line the work record may still owe (a session or job on a provider its conversation has never been on,
        `record.Tell`) is shown before a message goes."""
        work_record = self.record
        pending = getattr(work_record, "pending_lines", None)
        try:
            if not callable(pending) or not pending():
                return
            await asyncio.to_thread(work_record.writer.flush, handover.JOIN_WAIT_SECONDS)  # type: ignore[union-attr]
        except Exception:  # noqa: BLE001 - a line not waited for is shown when it comes
            pass
        await self._record_lines()

    async def _keep_settings(self, model: str | None, effort: str | None, mode: str | None) -> None:
        """The model, effort and mode as they were before a fresh start's `/clear`, where the new session's differ;
        each on its own, so one refused leaves the others put back."""
        for call, value, now in ((self.orchestrator.set_model, model, self.model),
                                 (self.orchestrator.set_effort, effort, self.effort),
                                 (self.orchestrator.set_mode, mode, self.mode)):
            if value and now != value:
                try:
                    await call(value)
                except Exception:  # noqa: BLE001 - the footer shows what the session has
                    pass

    async def _not_sent(self, text: str, line: str, insert: bool | None = None) -> None:
        """The route refused a message with `Busy` while this screen shows no turn running: the window
        takes messages again, the message goes back to the prompt box ahead of anything typed since (with vim mode
        on, in the mode it was sent from), and one line says why (as for a refused steer)."""
        self.busy = False
        self._draw_working()
        draft = self.prompt.text
        self._history_pos = None
        self.prompt.set_text(f"{text}\n{draft}" if draft else text, insert=insert)
        await self.show_error(line)

    async def _send_queued(self) -> None:
        if not self.queue or self.busy or self.ended or self._switching is not None or self._fresh is not None:
            self._queue_held = False
            return  # while a switch is on its way the queue waits: it goes back to the prompt box once it is made
        text = self.queue.pop(0)
        front = self._front.pop(0) if self._front else None
        self._draw_queue()
        # Sent beside the events, never inside their reader: a fresh start (`_fresh_start`) waits for events of its
        # own. The window is busy from now, so nothing typed meanwhile goes past it, and the message is on its way
        # from now (`_sending`), so a switch asked for meanwhile waits for it (`_start_switch`).
        self.busy = True
        sending = self._sending = asyncio.Event()
        self.run_worker(self._send_from_queue(text, front, sending), group="submit", exit_on_error=False)

    async def _send_from_queue(self, text: str, front: int | None, sending: asyncio.Event) -> None:
        try:
            if self.ended or self._switching is not None:
                # The session ended, or a switch was asked for, before it went: it is never sent after the end or
                # into another session. It stays first in the queue, as an unsent queued message does: at the end
                # it stays there, and a switch made gives the queue back to the prompt box (`_switched`).
                self.queue.insert(0, text)
                if front is not None:
                    self._front.insert(0, front)
                self._draw_queue()
                if not self.ended:
                    self.busy = self.turn_id is not None
                    self._draw_working()
                return
            await self._send(text, front=front, sending=sending)
        finally:
            sending.set()
            if self._sending is sending:
                self._sending = None
            self._queue_held = False  # its turn runs (or it failed): what is typed now goes as usual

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

    def _app_commands(self) -> list[MenuItem]:
        """The screen's own commands: /resume, and /clear as a fresh session, only on a route that can switch
        sessions (contract rule 13)."""
        if not self.capabilities.sessions:
            return list(APP_COMMANDS)
        items = [dataclasses.replace(item, description=CLEAR_FRESH) if item.name == "clear" else item
                 for item in APP_COMMANDS]
        return [*items, RESUME_ITEM]

    def menu_items(self, typed: str) -> list[MenuItem]:
        items = self._app_commands()
        names = {item.name for item in items}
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
            if self._search is None and self.prompt.text == "?" and self.prompt.vim_typing:
                self.prompt.set_text("", insert=True)
                self._show_shortcuts(not self.shortcuts.has_class("on"))
                return
            if self.prompt.text:
                self._show_shortcuts(False)
            self._refresh_menu()
            shell = self.prompt.text.startswith("!")
            if shell != self._shell_hint:  # only then: a change can also come as the window closes
                self._shell_hint = shell
                self._draw_footer()

    def _refresh_menu(self) -> None:
        """The slash menu follows what is typed. A change made in vim's normal or visual mode opens nothing."""
        text = self.prompt.text
        if self._search is not None:
            self.menu.show_items([MenuItem(found) for found in prompt_keys.earlier(self.history.entries, text)], "")
            return
        token = self._file_token()
        if token is None:
            self._files = None  # read again at the next @: the agent may have made files
        elif self.prompt.display and self.prompt.vim_typing:
            if self._files is None:
                self._files = []
                self.run_worker(self._read_files(), group="files", exclusive=True, exit_on_error=False)
            self.menu.show_items([MenuItem(path) for path in prompt_keys.matching(self._files, token)], "@")
            return
        if (text.startswith("/") and not any(ch.isspace() for ch in text) and self.prompt.display
                and self.prompt.vim_typing):
            self.menu.show_items(self.menu_items(text[1:]))
        else:
            self.menu.close()

    # --- the prompt's extra keys (`prompt_keys.py`) ---

    def _file_token(self) -> str | None:
        """What follows the @ the cursor is in, or None when it is in none."""
        row, column = self.prompt.cursor_location
        found = prompt_keys.TOKEN.search(self.prompt.document.get_line(row)[:column])
        return found[1] if found else None

    async def _read_files(self) -> None:
        files = await asyncio.to_thread(prompt_keys.files_in, self._cwd())
        if self._files is not None:
            self._files = files
            self._refresh_menu()

    def _take_file(self, path: str) -> None:
        row, column = self.prompt.cursor_location
        token = self._file_token()
        if token is None:  # the cursor has left the name: there is nothing to put the file in place of
            self.menu.close()
            return
        start = column - len(token) - 1
        self.prompt.replace(prompt_keys.as_typed(path), (row, start), (row, column), maintain_selection_offset=False)
        self.menu.close()

    def _show_shortcuts(self, on: bool) -> None:
        self.shortcuts.set_class(on, "on")
        if on:
            widths = [max(len(line[i]) for line in prompt_keys.SHORTCUTS) + 3 for i in range(3)]
            self.shortcuts.update(Content.styled("\n".join(
                "  " + "".join(words.ljust(width) for words, width in zip(line, widths)).rstrip()
                for line in prompt_keys.SHORTCUTS), theme.DIM))

    def action_search_history(self) -> None:
        """Ctrl+R: what is typed searches the earlier messages; again, the next older match."""
        if self.approval.is_open or self.choice.is_open or not self.prompt.display:
            return
        if self._search is not None:
            self.menu.move(1)
            return
        self._show_shortcuts(False)
        self._search, self._history_pos = self.prompt.text, None
        self.prompt.placeholder = SEARCH_HINT
        self.prompt.set_text("", insert=True)
        self.prompt.focus()
        self._refresh_menu()
        self._draw_footer()

    def _end_search(self, text: str) -> None:
        self._search = None
        self._guessed(self.guess)
        self.menu.close()
        self.prompt.set_text(text, insert=True)
        self._draw_footer()

    def _run_shell(self, command: str) -> None:
        if self._shell is not None and self._shell.is_running:
            self.prompt.set_text(f"!{command}", insert=True)
            self.flash("A shell command is running: Esc stops it")
            return
        self._shell = self.run_worker(self._shell_command(command), group="shell", exit_on_error=False)

    async def _shell_command(self, command: str) -> None:
        """`!`: the owner's own command, run in the session's folder with no agent asked. What it gave is on screen at
        once and goes to the agent with the next message, as the footer says while it is typed."""
        step = StepRow(None, "Shell", command, expanded=self.expanded)
        await self.add_row(step)
        self.transcript.follow()
        try:
            result = await prompt_keys.run_shell(command, self._cwd())
        except asyncio.CancelledError:
            step.close("Stopped")
            raise
        except Exception as exc:  # noqa: BLE001 - no shell, or the folder is gone
            step.finish(f"Could not run it: {exc}", failed=True)
            return
        step.finish(result.output, failed=result.stopped or result.exit_code != 0, exit_code=result.exit_code)
        self._shell_notes.append(prompt_keys.note(command, result))

    def _with_notes(self, sent: str) -> tuple[str, int]:
        """The message with what `!` commands gave before it, and how many of them went in."""
        if not self._shell_notes or sent.lstrip().startswith("/"):
            return sent, 0
        return "\n\n".join([*self._shell_notes, sent]), len(self._shell_notes)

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
        if name == "tasks":
            self.action_tasks()
            return True
        if name == "help":
            await self._add_panel(NoticeRow(self._help_text()))
            return True
        if name == "status":
            await self._add_panel(NoticeRow(self.status_text()))
            return True
        if name == "usage":
            await self._show_usage()
            return True
        if name == "update" and self.refresher is not None:
            await self.add_row(NoticeRow(self._update_command(arg.strip().lower())))
            return True
        if name == "jobs" and self.refresher is not None:
            await self.add_row(NoticeRow(await asyncio.to_thread(self._jobs_command, arg.strip().lower())))
            return True
        if name == "fast" and (self.capabilities.fast is not None or self.fast
                               or not any(c.name.lower() == "fast" for c in self.agent_commands)):
            # Where the session offers no tier of abc's kind and lists a command of that name, the command is the
            # session's own and runs below as its other commands do.
            await self._fast_command(arg)
            return True
        if name == "mcp":
            await self._add_panel(NoticeRow(self.mcp_text()))
            return True
        if name == "exit":
            await self.action_quit()
            return True
        if name == "config":
            if self.approval.is_open:
                await self.add_row(NoticeRow(CONFIG_APPROVAL))
            elif self.settings is None:
                await self.add_row(NoticeRow(NO_SETTINGS))
            else:
                self.open_config()
            return True
        if name == "clear" and caps.sessions:
            await self._start_switch("new_session")  # the rows go once the fresh session is confirmed
            return True
        if name == "resume" and caps.sessions:
            if arg:
                await self._open_session(arg)
            else:
                await self._list_sessions(None)
            return True
        if name == "clear":
            self.end_scene()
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
        command = next((c for c in self.agent_commands if c.name.lower() == name), None)
        if command is not None and caps.run_command:
            # The route runs it (contract rule 12). The argument goes as typed, so a route can tell a command
            # given nothing from one given only spaces.
            await self._run_command(command.name, rest)
            return True
        if command is not None and not caps.slash_passthrough:
            await self.show_error(f"This session cannot run /{name} from here.")
            return True
        return False

    async def _run_command(self, name: str, argument: str) -> None:
        """One of the route's own commands. Its outcome comes as events; a command that must wait for the turn
        to end says so in a plain line, and any other refusal is an error line."""
        if self.ended:
            await self.show_error("The session has ended.")
            return
        try:
            await self.orchestrator.run_command(name, argument)
        except Busy as exc:
            await self.add_row(NoticeRow(str(exc)))
        except OrchestratorError as exc:
            await self.show_error(str(exc))
        except Exception as exc:  # noqa: BLE001
            await self.show_error(f"/{name} failed: {exc}")

    def _help_text(self) -> str:
        """The shortcuts and the screen's commands, then, on a route that runs commands itself (rule 12), those
        commands as it lists them."""
        mine = {item.name for item in self._app_commands()}
        base = HELP_TEXT + HELP_FAST + (HELP_SESSIONS if self.capabilities.sessions else "")
        own = [c for c in self.agent_commands if c.name.lower() not in mine]
        if not own or not self.capabilities.run_command:
            return base
        lines = [f"  /{c.name}{' ' + c.argument_hint if c.argument_hint else ''}"
                 f"{': ' + c.description if c.description else ''}" for c in own]
        return base + "\nThis session's own commands\n" + "\n".join(lines)

    def status_text(self) -> str:
        """`/status`: what the screen holds about the session, one fact a line. Nothing here asks the route."""
        ready = self.ready
        route = (ready.orchestrator if ready else "") or getattr(self.orchestrator, "name", "")
        version = ready.version if ready and ready.version else "version not reported"
        rows: list[tuple[str, str]] = [("Route", f"{route} {version}".strip())]
        rows.append(("Session", (ready.session_id if ready else None) or "not started"))
        if ready and ready.name:
            rows.append(("Name", ready.name))
        rows.append(("Folder", self._cwd()))
        label = self._model_label()
        model = f"{label} ({self.model})" if label and self.model and label != self.model else (label or "not reported")
        rows.append(("Model", model))
        rows.append(("Effort", self.effort or "not reported"))
        mode_label = next((m.label for m in self.capabilities.modes if m.id == self.mode), None)
        if mode_label and mode_label != self.mode:
            rows.append(("Mode", f"{mode_label} ({self.mode})"))
        else:
            rows.append(("Mode", self.mode or "not reported"))
        if self.capabilities.fast is not None or self.fast:
            rows.append(("Fast", self._fast_status()))
        if self.context_used is not None and self.context_size:
            left = f" · {self.context_left}% left" if self.context_left is not None else ""
            rows.append(("Context", f"{self.context_used:,} of {self.context_size:,} tokens used{left}"))
        else:
            rows.append(("Context", "not reported yet"))
        if self.limits:
            for limit in self.limits.values():
                parts = [f"{limit.used_percent:g}% used" if limit.used_percent is not None else "use not reported"]
                if limit.resets_at:
                    parts.append(f"resets {limit.resets_at}")
                if limit.status:
                    parts.append(limit.status)
                rows.append((f"Limit {limit.label or limit.name}", ", ".join(parts)))
        else:
            rows.append(("Limits", "none reported yet"))
        servers = len(ready.mcp_servers) if ready else 0
        rows.append(("MCP servers", f"{servers} (/mcp lists them)" if servers else
                     "none" if self._turns_ended else "none named yet (some agents name theirs with the first answer)"))
        path = self.settings.path if self.settings is not None else None
        rows.append(("Settings", str(path) if path is not None else "none"))
        width = max(len(key) for key, _ in rows) + 2
        return "Status\n" + "\n".join(f"  {key.ljust(width)}{value}" for key, value in rows)

    # --- /fast (contract rule 17) ---

    async def _fast_command(self, arg: str) -> None:
        """`/fast` switches the agent's faster tier, `/fast on` and `/fast off` set it. Where the session offers none,
        one line says so and nothing is called. The outcome comes as `StateChanged` or `CallFailed`."""
        word = arg.lower()
        if self.ready is None and not self.ended:
            await self.add_row(NoticeRow(FAST_STARTING))  # what the session offers is not known yet
            return
        if self.capabilities.fast is None and not (self.fast and word in ("", "off")):
            # No tier to turn on. One still on from a model that had it can be turned off: it costs quota.
            await self.add_row(NoticeRow(NO_FAST))
            return
        if word not in ("", "on", "off"):
            await self.show_error(FAST_TAKES)
            return
        on = not self.fast if not word else word == "on"
        self._call(self.orchestrator.set_fast, on)

    async def _ev_fast(self, on: bool) -> None:
        """The tier is on or off now, by the user's call or the agent's own change: one line in the agent's words."""
        self.fast = on
        tier = self.capabilities.fast
        if tier is not None:
            self._fast_label = tier.label  # kept for a model that lists no tier while this one is still on
        self._draw_footer()
        if not on:
            line = FAST_OFF
        elif tier is not None and tier.description:
            line = FAST_ON.format(description=tier.description.rstrip("."))
        else:
            line = FAST_ON_BARE
        await self.add_row(NoticeRow(line))

    def _fast_status(self) -> str:
        """`/status`'s row: on, with the agent's description of the tier, or off."""
        tier = self.capabilities.fast
        if not self.fast:
            return "off"
        return f"on ({tier.description})" if tier is not None and tier.description else "on"

    def _with_fast(self, parts: list[str]) -> Content:
        """The footer's right side. While the faster tier is on, its name in the agent's words, dim, by the model."""
        tier = self.capabilities.fast
        model = self._model_label()
        if not (self.fast and parts and model and parts[0] == model):
            return Content(" · ".join(parts))
        label = tier.label if tier is not None else self._fast_label  # still on under a model that lists none
        rest = "".join(f" · {part}" for part in parts[1:])
        return Content.assemble(model, " ", (label, theme.DIM), rest)

    # --- /usage (contract rule 15) ---

    async def _add_panel(self, row: Widget) -> None:
        """What a command of abc's own shows, a row Esc takes away again while nothing has come after it."""
        self._panel = row
        await self.add_row(row)
        self.transcript.follow()
        self.flash(PANEL_HINT)

    def _close_panel(self) -> bool:
        panel, self._panel = self._panel, None
        rows = self.transcript.rows()
        if panel is None or not rows or rows[-1] is not panel:
            return False  # none, or the conversation has gone on: it stays as part of it, and Esc does its own work
        panel.remove()  # off the screen only: a /usage panel keeps its place in `_limits_rows` for its read's answer
        self.transcript.row_count -= 1
        self._flash_until = self.clock()
        self._draw_footer()
        return True

    async def _show_usage(self) -> None:
        """One panel at once, filled in place as the answers come: the limits read now, and the context asked for as
        after a turn. Once the session has ended it shows what is known and asks nothing."""
        row = UsageRow()
        self._trace_lines(row)
        if self.ended:
            row.ended = True
            await self._add_panel(row)
            row.show(self.usage_text(row))
            return
        row.limits_line = USAGE_READING
        # the panels before it stop following, but one whose read has had no outcome yet
        self._usage_rows = [old for old in self._usage_rows if old.is_attached and (
            self._reading(old) or any(panel is old for panel in self._limits_also))]
        await self._add_panel(row)
        self._usage_rows.append(row)  # once it is on screen: a redraw lets go of a panel that is not
        row.show(self.usage_text(row))
        if self.capabilities.context_meter and self._usage_refresh_ok:
            self.run_worker(self._auto_refresh_usage(), group="calls", exit_on_error=False)
        self._limits_rows.append(row)  # in line before the call: its answer may come at once
        try:
            await self.orchestrator.read_limits()
        except Busy as exc:  # a read is on its way already: this panel shows its outcome too
            self._refused_read(row, str(exc))
            self._limits_also.append(row)
        except OrchestratorError as exc:  # Unsupported or another refusal: its line in the panel
            self._refused_read(row, str(exc))
        except Exception as exc:  # noqa: BLE001
            self._refused_read(row, USAGE_FAILED.format(error=exc))
        self._redraw_usage()

    def _trace_lines(self, row: UsageRow) -> None:
        """The panel's lines about abc's own record (`trace.py`): one line at once when it is not recording; else this
        session's counts, worked out off the event loop and drawn in when ready."""
        from agent_bridge.chat import trace as tracing

        session = self.trace
        if session is None:
            row.trace_lines = tracing.usage_lines(None, None, (), off=self.trace_off)
            return
        rows, sid, state_dir = session.pending_rows(), session.session_id, session.state_dir
        also = (session.results_session,)  # abc's tool server counts under the window's results id

        async def fill() -> None:
            try:
                lines = await asyncio.to_thread(tracing.usage_lines, state_dir, sid, rows, fold_first=True, also=also)
            except Exception:  # noqa: BLE001 - the panel goes on without them
                return
            row.trace_lines = lines
            if row.is_attached:
                row.show(self.usage_text(row))

        self.run_worker(fill(), group="trace", exit_on_error=False)

    def _reading(self, row: UsageRow) -> bool:
        return any(waiting is row for waiting in self._limits_rows)

    def _refused_read(self, row: UsageRow, line: str) -> None:
        """The read was refused at the call: no outcome comes for it, so it leaves the line, and a read on its way
        before it keeps its place."""
        self._limits_rows = [waiting for waiting in self._limits_rows if waiting is not row]
        row.limits_line = line

    def _redraw_usage(self) -> None:
        """Every /usage panel that follows draws again what it shows; one no longer on screen is let go, and so is
        one that is not the newest once its read has had its outcome."""
        rows = [row for row in self._usage_rows if row.is_attached]
        newest = rows[-1] if rows else None
        self._usage_rows = [row for row in rows if row is newest or self._reading(row)
                            or any(panel is row for panel in self._limits_also)]
        for row in rows:
            row.show(self.usage_text(row))

    def usage_text(self, row: UsageRow) -> str:
        """The text of one /usage panel: what the screen holds now, one fact a line. Nothing here asks the route."""
        ready = self.ready
        name = (ready.orchestrator if ready else "") or getattr(self.orchestrator, "name", "")
        rows: list[tuple[str, str]] = []
        if self.context_used is not None and self.context_size:
            left = f" · {self.context_left}% left" if self.context_left is not None else ""
            rows.append(("Context", f"{self.context_used:,} of {self.context_size:,} tokens used{left}"))
        else:
            rows.append(("Context", USAGE_NOT_YET))
        if row.limits_line is not None:
            rows.append(("Limits", row.limits_line))
        elif not self.limits:
            rows.append(("Limits", USAGE_NONE))
        else:
            now = self.wall_clock()
            for limit in self.limits.values():
                parts = [f"{limit.used_percent:g}% used" if limit.used_percent is not None else USE_NOT_REPORTED]
                resets = resets_text(limit.resets_at, now)
                if resets:
                    parts.append(resets)
                if limit.status:
                    parts.append(limit.status)
                rows.append((limit.label or limit.name, f"{usage_bar(limit.used_percent)} {' · '.join(parts)}"))
        tokens = self.last_tokens
        rows.append(("Last turn", " · ".join(f"{readable_key(key)} {value:,}" for key, value in tokens.items())
                     if tokens else USAGE_NO_TURN))
        if self.last_cost is not None:
            cost = f"${self.last_cost:,.2f}" if self.last_cost >= 1 else f"${self.last_cost:.4f}"
            rows.append((USAGE_COST, cost))
        # A long name (an agent's own words for a limit) has its line to itself, its figures under it, so that the
        # short keys keep one narrow column and a row fits a narrow window.
        width = max((len(key) for key, _ in rows if len(key) <= USAGE_KEY_WIDTH), default=0) + 2
        lines = []
        for key, value in rows:
            if len(key) <= USAGE_KEY_WIDTH:
                lines.append(f"  {key.ljust(width)}{value}")
            else:
                lines += [f"  {key}", f"    {value}"]
        lines += row.trace_lines  # abc's own record (`trace.py`), above the line that says the session has ended
        text = USAGE_TITLE.format(name=name) + "\n" + "\n".join(lines)
        return text + (f"\n  {USAGE_ENDED}" if row.ended else "")

    def mcp_text(self) -> str:
        """`/mcp`: the MCP servers and their states as the session last reported them, or one line for none."""
        servers = self.ready.mcp_servers if self.ready else ()
        if not servers:
            return NO_MCP
        width = max(len(server.name) for server in servers) + 2
        return "MCP servers\n" + "\n".join(f"  {s.name.ljust(width)}{s.status or 'state not reported'}"
                                           for s in servers)

    def session_to_reopen(self) -> str | None:
        """The id of the session for the line printed after abc exits: the session's id when its route can reopen
        sessions and it has a conversation (a turn started in it, or it was itself reopened). None when it never
        started. No route was recorded reopening a session that never had a turn, so none is offered. After a
        switch in the window it is the session the window ends in: an opened one, or a fresh one once it has had
        a turn."""
        ready = self.ready
        if ready is None or not ready.session_id or not ready.capabilities.resume:
            return None
        return ready.session_id if self._reopenable else None

    async def _send_quiet(self, text: str) -> None:
        """Send without a user row (a command whose effect is already on screen)."""
        carried = images.for_message(self.image_store, text, self.capabilities.images)  # its marks' images
        if carried.refused:
            await self.show_error(carried.line or "")
            return
        self.busy = True
        self.turn_started_at = self.clock()
        self._draw_working()
        try:
            if carried.attachments:
                await self.orchestrator.send(text, carried.attachments)
            else:
                await self.orchestrator.send(text)
        except OrchestratorError as exc:
            self.busy = False
            self._draw_working()
            await self.show_error(str(exc))

    # --- /mcp add and /mcp remove (contract rule 16) ---
    #
    # The line is parsed here (`mcp_edit.parse`), the route says what it would do (`prepare_mcp_change`), and a box
    # in the prompt's place shows that and asks; No is its first, default answer, Esc is No, and a digit picks
    # nothing. Yes carries the change out (`apply_mcp_change`), and its outcome is one notice row. A refusal and every
    # `CallFailed` of the two calls is one line. A change asked about is dropped, with one line, when the window moves
    # to another session or the session ends before Yes, and when an approval takes the box's place; whatever comes
    # for it later shows nothing. Every word about an agent comes from the events.

    def _mcp_refusal(self) -> str | None:
        """The line an `/mcp add` or `/mcp remove` line is refused with now (and left in the box), or None."""
        if self._before_start or self.ready is None and not self.ended:
            return MCP_STARTING
        if self.busy:
            return mcp_edit.MCP_TURN
        if self._switching is not None:
            return MCP_SWITCHING
        return None

    async def _mcp_typed(self, text: str) -> None:
        """A text holding an /mcp line that came another way than Enter in the box (the message given on the command
        line): a single other /mcp line shows the usage; that one, and one refused now, goes back to the prompt
        box, unsaved, ahead of anything typed since."""
        kind = self._mcp_kind(text)
        refusal = mcp_edit.MCP_IN_MESSAGE if kind == mcp_edit.MIXED else (
            mcp_edit.USAGE if kind == mcp_edit.OTHER else self._mcp_refusal())
        if refusal is not None:
            draft = self.prompt.text
            self._history_pos = None
            self.prompt.set_text(f"{text}\n{draft}" if draft else text)
            await self.add_row(NoticeRow(refusal))
            return
        await self._mcp_command(text)

    async def _mcp_command(self, text: str) -> None:
        if self.ended:
            await self.show_error("The session has ended.")
            return
        try:
            change = mcp_edit.parse(images.without_marks(text))  # an image's mark changes nothing about the line
        except mcp_edit.McpParseError as exc:
            await self.add_row(NoticeRow(str(exc)))  # why: option names and fixed words only
            await self.add_row(NoticeRow(mcp_edit.USAGE))
            return
        caps = self.capabilities
        if not caps.mcp_edit:
            await self.show_error(MCP_NO_EDIT)
            return
        scopes = [choice.id for choice in caps.mcp_scopes]
        if change.scope is not None and change.scope not in scopes:
            await self.add_row(NoticeRow(MCP_SCOPES.format(scopes=", ".join(scopes)) if scopes else MCP_ONE_PLACE))
            return
        if self._mcp_stage is not None:
            await self.add_row(NoticeRow(mcp_edit.MCP_BUSY))
            return
        self._mcp_change, self._mcp_stage, self._mcp_id = change, "preparing", None
        try:
            await self.orchestrator.prepare_mcp_change(change)
        except Busy as exc:
            self._mcp_clear()
            await self.add_row(NoticeRow(str(exc)))
        except OrchestratorError as exc:
            self._mcp_clear()
            await self.show_error(str(exc))
        except Exception as exc:  # noqa: BLE001
            self._mcp_clear()
            await self.show_error(f"prepare_mcp_change failed: {exc}")

    async def _ev_mcp_ready(self, event: McpChangeReady) -> None:
        """What the route would do: a row in the transcript, kept as the record of what was asked and scrollable on a
        short window, then the box that asks, which holds a title pointing at it and No/Yes only. One for a change no
        longer asked about shows nothing."""
        change = self._mcp_change
        if self._mcp_stage != "preparing" or change is None:
            return
        if self.approval.is_open:
            self._mcp_drop(MCP_APPROVAL)
            return
        if self.choice.is_open or self.menu.is_open:
            # A list opened meanwhile, the command menu too: a key meant for it (Down, Enter) must never answer
            # this question.
            self._mcp_drop(MCP_PICKER)
            return
        self._mcp_stage, self._mcp_id = "asking", event.change_id
        self.close_task_view()  # the row that says what is asked is the conversation's: it must be the one on screen
        lines = list(event.lines)
        if change.action == "add" and event.replaces:
            lines.append(MCP_REPLACES)
        title = (MCP_ADD_TITLE if change.action == "add" else MCP_REMOVE_TITLE).format(name=change.name)
        await self.add_row(NoticeRow("\n".join([title, *lines])))
        if self._mcp_stage != "asking" or self._mcp_id != event.change_id:
            return  # dropped while the row was drawn
        if self.approval.is_open or self.choice.is_open or self.menu.is_open:
            self._mcp_drop(MCP_APPROVAL if self.approval.is_open else MCP_PICKER)
            return
        self._set_prompt_visible(False)
        self.choice.open(MCP_CHANGE, MCP_ADD_ASK if change.action == "add" else MCP_REMOVE_ASK,
                         [ChoiceItem(MCP_NO, MCP_NO_LABEL), ChoiceItem(MCP_YES, MCP_YES_LABEL)],
                         None, enabled=True, select=0, numbers=False, wrap=False)

    async def _mcp_answer(self, yes: bool) -> None:
        """The box's answer, taken once: a second key of one burst finds the change no longer asked about."""
        change_id = self._mcp_id
        if self._mcp_stage != "asking" or change_id is None:
            return
        self.choice.close()
        self._restore_prompt()
        if not yes:
            self._mcp_clear()
            await self.add_row(NoticeRow(MCP_NOT_DONE))
            return
        self._mcp_stage = "applying"
        try:
            await self.orchestrator.apply_mcp_change(change_id)
        except Busy as exc:
            self._mcp_clear()
            await self.add_row(NoticeRow(str(exc)))
        except OrchestratorError as exc:
            self._mcp_clear()
            await self.show_error(str(exc))
        except Exception as exc:  # noqa: BLE001
            self._mcp_clear()
            await self.show_error(f"apply_mcp_change failed: {exc}")

    async def _ev_mcp_changed(self, event: McpChanged) -> None:
        if self._mcp_stage != "applying" or event.change_id != self._mcp_id:
            return  # a change dropped before it was confirmed: nothing to show
        self._mcp_clear()
        await self.add_row(NoticeRow("\n".join(event.lines)))

    def _mcp_clear(self) -> None:
        self._mcp_change, self._mcp_stage, self._mcp_id = None, None, None

    def _mcp_drop(self, line: str) -> None:
        """The change asked about is not made: its box closes, and one line says why."""
        asking = self._mcp_stage == "asking"
        self._mcp_clear()
        if asking and self.choice.is_open and self.choice.purpose == MCP_CHANGE:
            self.choice.close()
            self._restore_prompt()
        self.run_worker(self.add_row(NoticeRow(line)), group="calls", exit_on_error=False)

    # --- pickers ---

    def _efforts_of(self, model: str | None) -> tuple[str, ...] | None:
        """The efforts of a model the session lists: its own, else the ones the session gives for models that list
        none. None for a model the session does not list."""
        for choice in self.capabilities.models:
            if choice.id == model:
                return choice.efforts or self.capabilities.efforts
        return None

    def _efforts(self) -> tuple[str, ...]:
        for choice in self.capabilities.models:
            if choice.id == self.model and choice.efforts:
                return choice.efforts
        return self.capabilities.efforts

    def action_model_picker(self, title: str = "Select model") -> None:
        caps = self.capabilities
        others = self._other_columns()
        if not caps.models and not others:
            self.flash("This session lists no models to pick from")
            return
        agent = self._agent_name()
        here = model_grid.Column(
            agent, COLUMNS.get(agent, agent), caps.models, current=self.model, effort=self.effort, efforts=caps.efforts,
            plan=self._plan_words(), here=True,
            refused="" if caps.switch_model and caps.models else
            "This session cannot switch models" if caps.models else "This session lists no models to pick from")
        order = list(COLUMNS)
        columns = sorted([here, *others], key=lambda c: order.index(c.agent) if c.agent in order else -1)
        items = [ChoiceItem(m.id, m.label, m.description) for m in caps.models]
        self._open_choice("model", title, items, self.model, caps.switch_model, "",
                          model_grid.Grid(columns, title=title))

    def _agent_name(self) -> str:
        return (self.ready.orchestrator if self.ready else "") or getattr(self.orchestrator, "name", "")

    def _other_columns(self) -> list[model_grid.Column]:
        """The other agents abc has, each as it was last seen. None when the command line gave no names (a test), or
        this window is on none of them (the demo)."""
        mine = self._agent_name()
        if mine not in self.agent_names:
            return []
        refused = self._no_move()
        moves = self._has_conversation() and mine in carrying_on.ROUTES
        return [model_grid.remembered(self.state_dir, name, COLUMNS.get(name, name), refused=refused,
                                      moves=moves and name in carrying_on.ROUTES)
                for name in self.agent_names if name != mine]

    def _has_conversation(self) -> bool:
        return self.ready is not None and bool(self.ready.session_id) and self._reopenable

    def _no_move(self) -> str:
        """Why the window cannot go to another agent now, or ""."""
        if self._before_start or self._starting or self._switching is not None:
            return NO_MOVE_STARTING
        if self.busy or self.queue or self.steering or self._sending is not None:
            return NO_MOVE_TURN
        return NO_MOVE_TASKS if any(row.running for row in self.tasks.values()) else ""

    def _plan_words(self) -> str:
        """The plan window with the least left, in the few words a column has."""
        return fresh.plan_words(tuple(self.limits.values()))

    def _remember_models(self) -> None:
        agent = self._agent_name()
        if agent in self.agent_names and self.ready is not None:
            model_grid.remember(self.state_dir, agent, self.capabilities.models, self.capabilities.efforts,
                                self.model, self.effort, self._plan_words())

    async def _move(self, column: model_grid.Column, model: str | None, effort: str | None) -> None:
        """Ends this window to open it again on another agent, with this conversation when it can be carried on. That
        is asked before anything is closed: a refusal is shown here, and the session goes on as it was."""
        why = self._no_move()
        if not why and column.moves:
            if self.record is not None:  # the last turn may still be on its way to the file this reads
                await asyncio.to_thread(self.record.writer.flush, handover.JOIN_WAIT_SECONDS)
            try:
                await asyncio.to_thread(
                    carrying_on.resolve, self.state_dir, self.ready.session_id if self.ready else None,
                    self.options.cwd, column.agent, record_on=self.options.record, model=model)
            except carrying_on.Refused as exc:
                why = str(exc)
            why = why or self._no_move()  # a message may have gone out meanwhile
        if why:
            await self.show_error(NOT_MOVED.format(title=column.title, why=why))
            return
        self.move_to = model_grid.Move(column.agent, model, effort,
                                       self.ready.session_id if column.moves and self.ready else None, self.prompt.text,
                                       asks=self.mode in model_grid.ASKING)
        await self.action_quit()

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
                     enabled: bool, note: str, grid: model_grid.Grid | None = None) -> None:
        if self.approval.is_open or (self.choice.is_open and self.choice.purpose == MCP_CHANGE):
            return  # the MCP question is answered first
        self.menu.close()
        self._set_prompt_visible(False)
        self.choice.open(purpose, title, items, current, enabled=enabled, note=note, grid=grid)

    async def on_choice_box_picked(self, event: ChoiceBox.Picked) -> None:
        if event.purpose == MCP_CHANGE:
            await self._mcp_answer(event.item.id == MCP_YES)
            return
        if event.purpose == CONFIG:
            self._open_config_row(event.item.id)  # the box stays: it shows the row's choices
            return
        if event.purpose.startswith(CONFIG_ROW):
            await self._config_pick(event.purpose[len(CONFIG_ROW):], event.item.id)
            return
        if event.purpose == START_PICK:
            if self._start_settled:
                return  # a second key of one burst: the first pick (or Esc) decided
            self._start_settled = True
        self.choice.close()
        self._restore_prompt()
        if event.purpose == "model":
            picked, self.choice.grid_pick = self.choice.grid_pick, None
            column, level = (picked[0], picked[2]) if picked else (None, None)
            if column is not None and not column.here:
                self.run_worker(self._move(column, event.item.id or None, level), group="calls", exit_on_error=False)
                return
            changes = level is not None and level != self.effort and self.capabilities.switch_effort
            if event.item.id != self.model:
                await self._set_model(event.item.id, level if changes else None)
            elif changes and level is not None:
                await self._set_effort(level)
        elif event.purpose == "effort":
            await self._set_effort(event.item.id)
        elif event.purpose == "mode":
            await self._set_mode(event.item.id)
        elif event.purpose == "sessions":
            await self._pick_session(event.item.id)
        elif event.purpose == START_PICK:
            # A worker, so keys (Ctrl+C) are read while the bridge's jobs are checked.
            self.run_worker(self._start_picked(event.item.id), group="session", exit_on_error=False)

    # --- /config: abc's own settings ---
    #
    # One row per setting, each with its saved value. `Default agent` always; for the agent of this window (its name
    # one of `agent_names`) also `Model`, `Effort` and `Permission mode`, whose choices are what the session lists:
    # the modes without `Capabilities.unattended_modes`, which abc never saves. Each row's first choice removes the
    # saved value. The other agents' saved values are read-only lines under the rows.

    def _config_agent(self) -> str | None:
        """The agent of this window, when it is one of the agents abc has (not the demo)."""
        name = (self.ready.orchestrator if self.ready else "") or getattr(self.orchestrator, "name", "")
        return name if name in self.agent_names else None

    def _config_rows(self) -> list[ConfigRow]:
        def choices(items: Sequence[tuple[str, str, str]]) -> tuple[ChoiceItem, ...]:
            return (ChoiceItem(NO_SAVED, NO_SAVED_LABEL), *(ChoiceItem(*item) for item in items))

        rows = [ConfigRow("default_agent", "Default agent", ("default_agent",),
                          choices([(name, name, "") for name in self.agent_names]), SAVED_AGENT, REMOVED_AGENT)]
        vim_row = ConfigRow(VIM_ROW, "Vim mode", ("vim",), choices([(VIM_ON, "On", ""), (VIM_OFF, "Off", "")]),
                            SAVED_VIM, REMOVED_VIM)
        guess_row = ConfigRow("guess", "Next-message guess", ("guess",),
                              choices([("on", "On", "A small extra request of your Claude plan after each reply"),
                                       ("off", "Off", "")]), SAVED_GUESS, REMOVED_GUESS)
        nvidia_guess_row = ConfigRow(GUESS_NVIDIA_ROW, "Next-message guess by NVIDIA", (GUESS_NVIDIA_ROW,),
                                     choices([("off", "Off", ""), ("on", "On", GUESS_NVIDIA_ON)]), SAVED_GUESS_NVIDIA,
                                     REMOVED_GUESS_NVIDIA)
        theme_row = ConfigRow(THEME_ROW, "Theme", ("theme",),
                              choices([(name, one.label, one.description) for name, one in theme.THEMES.items()]),
                              SAVED_THEME, REMOVED_THEME)
        scene_row = ConfigRow(SCENE_ROW, "Scene", ("scene",),
                              choices([*((key, cycle.label, cycle.description) for key, cycle in theme.CYCLES.items()),
                                       *((key, look.label, look.description) for key, look in theme.LOOKS.items()
                                         if look.listed),
                                       (theme.OFF, OFF_LABEL, OFF_DESCRIPTION)]), SAVED_SCENE, REMOVED_SCENE)
        strip_row = ConfigRow(STRIP_ROW, "Working strip", ("strip",),
                              choices([("off", "Off", ""),
                                       ("on", "On", "A moving band of the scene's colours on the prompt while abc works")]),
                              SAVED_STRIP, REMOVED_STRIP)
        agent = self._config_agent()
        if agent is None or self.settings is None:
            return [*rows, vim_row, theme_row, scene_row, strip_row]
        caps = self.capabilities
        saved_model = self.settings.agent(agent).get("model")
        efforts = self._efforts_of(saved_model)  # of the saved model, when the session lists it
        if efforts is None:
            efforts = self._efforts()
        unattended = set(caps.unattended_modes)
        rows += [
            ConfigRow("model", "Model", ("agents", agent, "model"),
                      choices([(m.id, m.label, m.description) for m in caps.models]), SAVED_MODEL, REMOVED_MODEL),
            ConfigRow("effort", "Effort", ("agents", agent, "effort"),
                      choices([(e, e, "") for e in efforts]), SAVED_EFFORT, REMOVED_EFFORT),
            ConfigRow("mode", "Permission mode", ("agents", agent, "mode"),
                      choices([(m.id, m.label, m.description) for m in caps.modes if m.id not in unattended]),
                      SAVED_MODE, REMOVED_MODE),
            *([guess_row] if agent == "claude" else [nvidia_guess_row] if agent in own_guess.ROUTES else []),
            vim_row,
            theme_row,
            scene_row,
            strip_row,
        ]
        return rows

    def _config_saved(self, row: ConfigRow) -> str | None:
        settings = self.settings
        if settings is None:
            return None
        if row.key[0] == "agents":
            return settings.agent(row.key[1]).get(row.key[2])
        value = getattr(settings, row.key[0], None)
        if row.id == VIM_ROW:
            return None if value is None else (VIM_ON if value else VIM_OFF)
        return value if isinstance(value, str) else None

    def _config_value_text(self, row: ConfigRow, value: str | None) -> str:
        if row.id == VIM_ROW:
            return VIM_ON if value == VIM_ON else VIM_OFF  # nothing saved is off
        if value is None:
            return NOT_SAVED
        return next((item.label for item in row.choices if item.id == value), value)

    def _config_shown(self, row: ConfigRow) -> str:
        """A row's value in the list: the saved one, except vim mode, which shows what the prompt box does now (a
        save that could not be written still turns it on or off in this window)."""
        if row.id == VIM_ROW:
            return VIM_ON if self.prompt.vim_on else VIM_OFF
        return self._config_value_text(row, self._config_saved(row))

    def _config_foot(self) -> str:
        """The saved values of the other agents, one line each, and how to change them."""
        mine = self._config_agent()
        lines = []
        for name, values in sorted((self.settings.agents if self.settings is not None else {}).items()):
            if name != mine:
                lines.append(f"{name}: " + ", ".join(f"{key} {values[key]}" for key in AGENT_KEYS if key in values))
        return "\n".join([*lines, OTHER_AGENTS]) if lines else ""

    def open_config(self, *, row: str | None = None) -> None:
        """The list of rows, with `row` selected when given (back from its choices, or after a save)."""
        if self.approval.is_open or self.settings is None:
            return
        rows = self._config_rows()
        items = [ChoiceItem(r.id, f"{r.label}: {self._config_shown(r)}") for r in rows]
        select = next((index for index, r in enumerate(rows) if r.id == row), None)
        self.menu.close()
        self._set_prompt_visible(False)
        self.choice.open(CONFIG, CONFIG_TITLE, items, None, enabled=True, note=CONFIG_NOTE, select=select,
                         foot=self._config_foot())

    def _open_config_row(self, row_id: str) -> None:
        row = next((r for r in self._config_rows() if r.id == row_id), None)
        if row is None or self.approval.is_open:
            return
        current = self._config_saved(row) or NO_SAVED
        note = "" if len(row.choices) > 1 else NO_EFFORTS if row.id == "effort" and self.capabilities.models \
            else NONE_LISTED
        self.choice.open(CONFIG_ROW + row.id, row.label, row.choices, current, enabled=True, note=note)

    async def _config_pick(self, row_id: str, choice_id: str) -> None:
        """Saves the choice (or removes the saved value), back to the list with the new value, and one line that
        says so. The running session is not touched. Vim mode is also turned on or off in this window at once, and the
        theme put on (the default one for a removal), even when the file could not be written (the setting then holds
        for this window only). A theme is not put on in a window whose restyle would take too long (`_restyle_cost`
        over `THEME_SWITCH_MOST_WIDGETS`): it is saved for the next start, and its line says so; when it cannot be
        saved either, nothing changes and the line says that."""
        row = next((r for r in self._config_rows() if r.id == row_id), None)
        if row is None or self.settings is None:
            return
        value = None if choice_id == NO_SAVED else choice_id
        agent = row.key[1] if row.key[0] == "agents" else ""
        stale: str | None = None
        stored: str | bool | None = value
        if row.id == VIM_ROW and value is not None:
            stored = value == VIM_ON
        theme_before = self.settings.theme
        try:
            problem = self.settings.save(row.key, stored)
            if not problem and row.id == "model" and value is not None:
                # The saved effort goes with a model that does not have it, so the next start is not refused for it.
                effort, offered = self.settings.agent(agent).get("effort"), self._efforts_of(value)
                if effort and offered is not None and effort not in offered:
                    problem = self.settings.save(("agents", agent, "effort"), None)
                    stale = effort
        except ValueError as exc:
            problem = str(exc)
        if row.id == VIM_ROW:
            self.prompt.set_vim(value == VIM_ON)
        if row.id == GUESS_NVIDIA_ROW and value != "on" and self.guesser is not None:
            self.guesser = None  # nothing more goes to NVIDIA from this window
            self._guessed("")
        later = False  # the theme is for the next start only: the window holds too many widgets to restyle at once
        scene_later = False  # as for the theme: too many widgets to restyle at once, so from the next start
        if row.id == SCENE_ROW and not problem:
            scene_later = self._restyle_cost() > THEME_SWITCH_MOST_WIDGETS
            if not scene_later:
                theme.use_look(self._start_look())  # the saved value now, as a new window would take it
                self.apply_theme(theme.current())
        if row.id == STRIP_ROW:
            self._draw_strip()
        if row.id == THEME_ROW:
            name = value or theme.DEFAULT_THEME
            later = name != theme.current() and self._restyle_cost() > THEME_SWITCH_MOST_WIDGETS
            if not later:
                self.apply_theme(name)  # before the list is drawn again, so it has the new colours
            elif problem:
                # Neither saved nor put on: the row goes back to what holds, and the line says nothing changed.
                self.settings.theme = theme_before
                problem = THEME_NOT_SAVED_LATER.format(path=self.settings.path, value=name)
        self.open_config(row=row.id)
        if problem:
            await self.show_error(problem)
            return
        line = row.removed_line if value is None else row.saved_line
        if later:
            line = REMOVED_THEME_LATER if value is None else SAVED_THEME_LATER
        if scene_later:
            line = SAVED_SCENE_LATER
        if row.id == THEME_ROW:
            shown = value or theme.DEFAULT_THEME
        elif row.id == SCENE_ROW:
            shown = self._config_value_text(row, value or theme.DEFAULT_SCENE)
        elif row.id == STRIP_ROW:
            shown = value or "on"
        else:
            shown = self._config_value_text(row, value)
        await self.add_row(NoticeRow(line.format(agent=agent, value=shown)))
        if stale:
            await self.add_row(NoticeRow(STALE_EFFORT.format(effort=stale, model=self._config_value_text(row, value))))

    async def _set_model(self, model: str, effort: str | None = None) -> None:
        """With an `effort` both go in one call: as two they could cross on the way."""
        if not self.capabilities.switch_model:
            await self.show_error("This session cannot switch models.")
            return
        self._asked.add("model")
        if effort is not None:
            self._asked.add("effort")
        self._call(self.orchestrator.set_model, model, effort)

    async def _set_effort(self, effort: str) -> None:
        if not self.capabilities.switch_effort:
            await self.show_error("This session cannot switch effort.")
            return
        self._asked.add("effort")
        self._call(self.orchestrator.set_effort, effort)

    async def _set_mode(self, mode: str) -> None:
        if not self.capabilities.switch_mode:
            await self.show_error("This session cannot switch mode.")
            return
        self._asked.add("mode")
        self._call(self.orchestrator.set_mode, mode)

    def _set_prompt_visible(self, visible: bool) -> None:
        if not visible and self._search is not None:
            self._end_search(self._search)  # a question takes the box's place: the draft is back when it returns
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
        entry = entries[self._history_pos]
        self.prompt.set_text(entry, cursor=(0, len(entry.split("\n", 1)[0])))  # at the end of its first line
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
        if self._search is not None:
            self._end_search(self.menu.current.name if self.menu.current is not None else self._search)
            return True
        if self.menu.is_open and self.menu.mark == "@" and self._file_token() is None:
            self.menu.close()  # the cursor has left the name: Enter sends
            return False
        if self.menu.is_open and self.menu.mark == "@" and self.menu.current is not None:
            self._take_file(self.menu.current.name)
            return True
        if not self.menu.is_open or self.menu.current is None:
            return False
        item = self.menu.current
        self.menu.close()
        self.prompt.set_text("", insert=True)
        self.history.add(f"/{item.name}")
        self.run_worker(self.submit(f"/{item.name}"), group="submit", exit_on_error=False)
        return True

    def on_slash_menu_clicked(self, event: SlashMenu.Clicked) -> None:
        self.prompt.focus()
        self._prompt_enter()

    def _guessed(self, text: str) -> None:
        """The next message as the agent guesses it ("" for none): dim in the empty prompt until a turn starts."""
        self.guess = text
        if self._search is None:
            self.prompt.placeholder = f"{text}  (→ or tab to use it)" if text else PROMPT_HINT

    def _guess_event(self, event: Any) -> own_guess.Asked | None:
        """abc's own guess fed an event: what to ask after a turn that may be guessed after. A guess shown is taken back
        when a sub-agent's later work taints the turn it was made after."""
        guesser = self.guesser
        if guesser is None:
            return None
        try:
            before = guesser.generation
            asked = guesser.event(event)
            if guesser.generation != before and self.guess:
                self._guessed("")
            return asked
        except Exception:  # noqa: BLE001 - a guess that fails is never a reason to stop the events
            return None

    def _ask_guess(self, asked: own_guess.Asked) -> None:
        """Asks for abc's own guess, once the turn's end is drawn and its queue sent: not while a turn runs, something
        waits or the owner is typing."""
        if self.guesser is None or self.busy or self.queue or self.prompt.text or self._search is not None:
            return
        try:
            self.guesser.start(asked, self._own_guessed)
        except Exception:  # noqa: BLE001
            pass

    def _own_guessed(self, text: str) -> None:
        if self.guesser is not None and not (self.busy or self.queue or self.prompt.text or self._search is not None):
            self._guessed(text)

    def take_guess(self) -> bool:
        if not self.guess or self.prompt.text or self._search is not None:
            return False
        self.prompt.set_text(self.guess, insert=True)
        return True

    def _prompt_tab(self) -> bool:
        if self.take_guess():
            return True
        if not self.menu.is_open or self.menu.current is None:
            return False
        if self.menu.mark != "/":
            return self._prompt_enter()  # a file or an earlier message: taken into the box
        self.prompt.set_text(f"/{self.menu.current.name} ")
        return True

    # --- keys ---

    async def action_escape(self) -> None:
        if self._search is not None:
            self._end_search(self._search)
            return
        if self.shortcuts.has_class("on"):
            self._show_shortcuts(False)
            return
        if self.menu.is_open:
            self.menu.close()
            return
        if self.choice.is_open:
            if self.choice.picked:
                return  # a pick made just before (one burst of keys) decides; Esc does not overtake it
            purpose = self.choice.purpose
            if purpose == MCP_CHANGE:
                await self._mcp_answer(False)  # Esc is No
                return
            if purpose.startswith(CONFIG_ROW):
                self.open_config(row=purpose[len(CONFIG_ROW):])  # back one level: the list of rows
                return
            self.choice.close()
            self._restore_prompt()
            if purpose == START_PICK and not self._start_settled:
                self._start_settled = True
                self._start_now()  # no saved session picked: a new one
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
        # Vim mode: Esc in the prompt box is vim's first (insert to normal mode, or a pending command cancelled);
        # only in normal mode with nothing pending does it go on to what it does without vim mode.
        if self.prompt.vim_on and self.prompt.display and self.focused is self.prompt and self.prompt.vim_escape():
            return
        if self._task_focused() is not None:
            self._leave_tasks()
            return
        if self.viewing is not None:
            self.close_task_view()  # Esc with a sub-agent open only closes it: the turn goes on
            return
        if self._close_panel():
            return
        if self._shell is not None and self._shell.is_running:
            self._shell.cancel()
            return
        if self.busy and self.capabilities.interrupt:
            self.run_worker(self._interrupt(), group="calls", exit_on_error=False)
            return
        if self.prompt.text and self.focused is self.prompt and not self.prompt.vim_on:  # vim: Esc is a habit there
            now = self.clock()
            if self._cleared_at is not None and now - self._cleared_at <= CTRL_C_WINDOW:
                self._cleared_at = None
                self.history.add(self.prompt.text)  # Up brings it back
                self.prompt.set_text("", insert=True)
                self._flash_until = now
                self._draw_footer()
            else:
                self._cleared_at = now
                self.flash("Esc again to clear")

    async def _interrupt(self) -> None:
        try:
            await self.orchestrator.interrupt()
        except Exception as exc:  # noqa: BLE001
            await self.show_error(str(exc) if isinstance(exc, OrchestratorError) else f"interrupt failed: {exc}")
        # Contract rule 2: the turn's TurnStarted was queued before send() returned, so its TurnEnded
        # always follows an interrupt. Nothing is cleared here.

    async def action_cycle_mode(self) -> None:
        if self.choice.is_open and self.choice.grid is not None:
            self.choice.grid_key("shift+tab")  # in the model picker: the agent before
            return
        modes = self.capabilities.modes
        if not modes:
            self.flash("This session has no permission modes")
            return
        if not self.capabilities.switch_mode or len(modes) < 2:
            self.flash("This session cannot switch mode")
            return
        ids = [m.id for m in modes]
        index = ids.index(self.mode) if self.mode in ids else -1
        self._asked.add("mode")
        self._call(self.orchestrator.set_mode, ids[(index + 1) % len(ids)])

    def action_toggle_expand(self) -> None:
        self.expanded = not self.expanded
        for transcript in (self.transcript, self.sub_view):
            for row in transcript.query("StepRow, ThinkingRow, FoldRow"):
                row.set_expanded(self.expanded)  # type: ignore[attr-defined]
            transcript.schedule_freeze()

    def action_jump_end(self) -> None:
        self.active_transcript.follow()
        self.active_transcript.schedule_freeze()

    def action_page(self, direction: int) -> None:
        if direction > 0:
            self.active_transcript.scroll_page_down(animate=False)
        else:
            self.active_transcript.scroll_page_up(animate=False)

    async def action_ctrl_c(self) -> None:
        selected = self.screen.get_selected_text()
        if selected:
            self.copy_to_clipboard(selected)
            self.screen.clear_selection()
            self.flash("Copied to clipboard")
            return
        selected = self.prompt.vim_selected_text if self.prompt.display else None
        if selected:  # a vim visual selection in the prompt box: copied, and it stays
            self.copy_to_clipboard(selected)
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
        if self.trace is not None:  # after the route is closed: the record keeps no agent running
            try:  # the session's last rows written, a short bounded wait (`trace.py`)
                await asyncio.wait_for(self.trace.finish(), timeout=TRACE_FINISH_SECONDS)
            except Exception:  # noqa: BLE001 - leaving anyway
                pass
        if self.record is not None:  # the last turn's entries written, a short bounded wait (`record.py`)
            try:
                await asyncio.wait_for(self.record.finish(), timeout=TRACE_FINISH_SECONDS)
            except Exception:  # noqa: BLE001 - leaving anyway
                pass

    async def action_quit(self) -> None:
        self._quitting = True
        self.workers.cancel_group(self, "session")  # no more drawing: the screen is going away
        await self.close_orchestrator()
        self.exit(0)

    async def on_unmount(self) -> None:
        await self.close_orchestrator()
        self.image_store.clear()  # held in memory only, and dropped at exit
        gc.unfreeze()  # the transcript's settled objects (see transcript.settle_memory) may be freed now

    # --- images in the prompt box (see images.py and clipboard.py) ---
    #
    # An image is a mark in the text and an entry in `image_store`. The send hooks (`_send_now`, `_steer`,
    # `_send_quiet`) resolve the marks; everywhere else the text carries them. Every image is read here, off the
    # screen's loop, when it is attached, so a route is only ever given bytes and nothing is read at send time.

    def _waiting_texts(self) -> list[str]:
        """Every text of the window still to be sent or edited: the prompt box (where a message given back or kept
        back goes), the draft kept while the history is walked, the queue, the messages going into the turn and the
        message from the command line while it waits for a reopened session's history. An image one of them marks is
        never dropped to make room for another, and no image is given a number that stands in one of them."""
        return [self.prompt.text, self._history_draft, *self.queue, *(text for _, text in self.steering.values()),
                self._first_message or ""]

    def _mcp_kind(self, text: str) -> str | None:
        """`mcp_edit.mcp_kind` of the text, with or without an image's mark in it: a mark before the slash hides no
        /mcp line, which is never saved, queued, steered or sent."""
        return mcp_edit.mcp_kind(text) or mcp_edit.mcp_kind(images.without_marks(text))

    def _no_images_line(self) -> str:
        """Why a paste attaches nothing: the session is not ready yet, or its agent takes no images."""
        return images.NOT_READY if self.ready is None and not self.ended else images.NO_IMAGES

    def on_prompt_area_paste_image(self, event: PromptArea.PasteImage) -> None:
        event.stop()
        if not self.capabilities.images:
            if not (event.or_text and self.prompt.paste_own_text()):
                self.run_worker(self.add_row(NoticeRow(self._no_images_line())), group="images", exit_on_error=False)
            return
        self.run_worker(self._paste_image(event.asked, event.or_text), group="images", exit_on_error=False)

    async def _paste_image(self, asked: int, or_text: bool = False) -> None:
        try:
            image = await asyncio.to_thread(self._read_clipboard)
        except _ClipboardUnread as exc:
            # Ctrl+V still pastes the text copied in abc when the clipboard cannot be read (no tool for it, held).
            if not (or_text and self.prompt.paste_own_text()):
                await self.show_error(str(exc))
            return
        except images.ImageError as exc:  # it holds a picture, one abc does not take
            await self.show_error(str(exc))
            return
        if image is None:
            if not (or_text and self.prompt.paste_own_text()):
                await self.add_row(NoticeRow(images.NO_IMAGE))
            return
        await self._attach(image, asked)

    def _read_clipboard(self) -> ImageAttachment | None:
        """The clipboard's image as bytes, a copied image file read now. Runs in a thread; raises `ImageError`."""
        try:
            found = self.clipboard_reader()
        except clipboard.PictureRefused as exc:
            raise images.ImageError(str(exc)) from exc
        except clipboard.ClipboardError as exc:
            raise _ClipboardUnread(str(exc)) from exc
        except Exception as exc:  # noqa: BLE001 - a reader that broke is one line too
            raise _ClipboardUnread(images.CLIPBOARD_FAILED.format(error=exc)) from exc
        if found is None:
            return None
        if found.data is None:
            path = found.path or ""
            image = images.read_file(path)
            if image is None:
                raise images.ImageError(images.GONE.format(path=path))
            return image
        images.check(found.data, images.FROM_CLIPBOARD)
        return found

    def on_prompt_area_image_path(self, event: PromptArea.ImagePath) -> None:
        event.stop()
        if not self.capabilities.images:
            self.prompt.insert_pasted(event.text)  # the path stays text
            self.run_worker(self._no_image_for(event.path), group="images", exit_on_error=False)
            return
        self.run_worker(self._paste_path(event.path, event.text, event.asked), group="images", exit_on_error=False)

    async def _no_image_for(self, path: str) -> None:
        if await asyncio.to_thread(os.path.isfile, path):
            await self.add_row(NoticeRow(self._no_images_line()))

    async def _paste_path(self, path: str, text: str, asked: int) -> None:
        """A pasted (or dragged in) image file: read now, off the screen's loop; with no file there the paste is
        text as it came."""
        try:
            image = await asyncio.to_thread(images.read_file, path)
        except images.ImageError as exc:
            await self.show_error(str(exc))
            return
        if image is None:
            self.prompt.insert_pasted(text)  # the user's text, whatever the box holds by now
            return
        await self._attach(image, asked)

    async def _attach(self, image: ImageAttachment, asked: int) -> None:
        """Holds the image and puts its mark in the box, when the box is still the draft it was pasted into: `asked`
        is the box's count of the screen's own rewrites at the key that asked (carried by the box's message). A read that ends after the message
        was sent, or the box refilled, attaches nothing and says so."""
        if self.prompt.rewrites != asked:
            await self.add_row(NoticeRow(images.CAME_LATE))
            return
        number = self.image_store.add(image, self._waiting_texts())
        if number is None:
            await self.add_row(NoticeRow(images.NO_ROOM))
            return
        self.prompt.insert_mark(images.mark(number))

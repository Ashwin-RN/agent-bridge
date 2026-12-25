"""Adding and removing the agent's own MCP servers (contract rule 16): what the screen, print mode and the routes
share.

abc never edits an agent's config file. Each route asks its agent: Claude Code's and agy's own `mcp` commands, or
Codex's config call over the running session. Nothing is written before the user has seen what will happen and
answered Yes, each time. Secret values (environment values, header values, a URL's user-info, query and fragment)
are never shown: every line abc composes takes its values from `masked(change)`, what an agent printed is masked with
`agent_text` where it enters a line, and the screen never draws, saves or sends the typed line.

- `mcp_kind(text)`: whether a text holds an `/mcp` line with words after it, on any of its lines (see `mcp_kind`).
  Such a text is never saved in the prompt history, queued, steered, drawn or sent to the agent.
- `parse(text)`: the typed line as an `McpChange`, or `McpParseError`.
- `check(change)`: the rules every route keeps (`OrchestratorError` with a line fit to show).
- `masked(change)`, `mask_url`, `mask_text`: the change as it may be shown.
- `Changes`: one route's bookkeeping: one call at a time, one change prepared, each wait bounded.
- `run_side`: one of the agent's own commands, run to its end as a side process.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import os
import re
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from agent_bridge.chat.contract import Busy, CallFailed, ChatEvent, McpChange, McpChangeReady, OrchestratorError
from agent_bridge.hosts import SERVER_NAME

MASK = "****"
NAME_RULE = re.compile(r"[A-Za-z0-9_-]{1,64}")
ENV_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
HEADER_KEY = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
SECONDS = 30.0  # how long a route waits on its agent for each step of a change, unless it bounds its waits otherwise
SETTLE = 5.0  # how long a close waits for a cancelled command of a change to end

PREPARE = "prepare_mcp_change"
APPLY = "apply_mcp_change"

# A line that starts `/mcp add` or `/mcp remove`, whatever the case and the spacing around the words.
_EDIT = re.compile(r"\s*/\s*mcp\s+(add|remove)(?=\s|$)", re.IGNORECASE)
# What may stand before the slash of a held line: whitespace, and characters that show nothing (a byte order mark, a
# zero-width space, a direction mark, a soft hyphen: Unicode's format and control characters and its separators).
_UNSEEN = ("Cf", "Cc", "Zs", "Zl", "Zp")
# `/mcp` (any case, spaces allowed after the slash) and no letter, digit, `_` or `-` right after it. `_UNSEEN_MARK`
# stands for a character that shows nothing (`_marked`), which may be nothing or a space, each by itself: any number
# of them may stand after the slash and between the word's letters, and one right after the word ends it.
_UNSEEN_MARK = "\x00"
_HELD = re.compile(r"/[\s\x00]*m\x00*c\x00*p(?:(?=\x00)|(?![A-Za-z0-9_-]))", re.IGNORECASE)
_ASCII_PASSED = re.compile(r"[\x00-\x08\x0e-\x1b\x1f\x7f]")  # the ASCII characters `_passed` is true of
# The information separators U+001C to U+001F: Python calls all four whitespace and breaks a line at the first three,
# and a terminal draws none of them. They are read as U+001F, which is looked past like any character that shows
# nothing, so one inside the word hides no line.
_SEPARATORS = {0x1C: 0x1F, 0x1D: 0x1F, 0x1E: 0x1F}
EDIT, OTHER, MIXED = "edit", "other", "mixed"  # what `mcp_kind` finds
CAP = 300  # an agent's text is cut to this many characters in a line, after masking
LONG = 8  # an environment or header value this long is masked in the command, its arguments and the URL too
# A double quote that is not escaped by an odd run of backslashes in front of it.
_UNESCAPED_QUOTE = re.compile(r'(?<!\\)(?:\\\\)*"')
# A span in single quotes that starts a word (or follows `=`) and ends one: on Windows it is split as double quotes.
_SINGLE = re.compile(r"""(?:(?<=[\s=])|^)'([^'"]*)'(?=\s|$)""")

USAGE = ('Usage: /mcp add [--env KEY=VALUE]... [--header "Key: Value"]... [--scope WORD] NAME COMMAND [ARGS...] '
         "(or NAME URL)\n"
         "       /mcp remove [--scope WORD] NAME")
BAD_NAME = "An MCP server's name is 1 to 64 letters, digits, - or _, and does not start with -."
RESERVED = f"abc does not change the {SERVER_NAME} server: the bridge is set up with `agent-bridge install`."
NO_TARGET = "Give the server's command, or its URL."
HEADERS_ON_STDIO = "Headers go with a server reached by its URL; this one runs a command."
ENV_ON_HTTP = "--env goes with a server that runs a command; this one is reached by its URL."
REMOVE_TAKES_NAME = "/mcp remove takes the server's name alone."
MCP_IN_MESSAGE = ("This message holds an /mcp line, so abc did not send it. /mcp add and /mcp remove run only when "
                  "typed alone.")
# Why a line did not parse: option names and fixed words only, never what was typed.
UNKNOWN_OPTION = "abc knows the options --env, --header and --scope only, and they go before the name."
NEEDS_VALUE = "{option} needs a value."
SCOPE_WORD = "--scope needs a word."
ENV_FORM = "--env takes KEY=VALUE."
HEADER_FORM = '--header takes "Key: Value".'
UNCLOSED = "A quote is not closed."
NOT_SPLIT = "abc could not split the line into words."
NOT_AN_EDIT = "This is not an /mcp add or /mcp remove line."
OPTIONS_BEFORE_NAME = "The command starts with -: options go before the name."
URL_TAKES_NOTHING = "A server reached by its URL takes nothing after it; options go before the name."
URL_AT = ("This URL has an @ after its host part, so abc cannot tell where a password in it ends. Write that @ as "
          "%40, and a /, ? or # inside a password as %2F, %3F or %23, or pass the secret with --header.")
MCP_BUSY = "abc is still waiting for the agent about the last MCP change. Try again once it has answered."
MCP_TURN = "A turn is running. Add or remove the server once it ends."
SWITCHED = "The session changed before the agent answered, so nothing is prepared. Ask again."
NOT_PREPARED = "That change is no longer waiting to be confirmed. Ask again with /mcp add or /mcp remove."
BATCH = ("abc does not run {program} for an MCP change: it is a Windows batch file, which would pass the server's "
         "settings through cmd.exe. Point abc at the program itself.")


class McpParseError(ValueError):
    """A typed `/mcp add` or `/mcp remove` line that does not parse: its message is the reason, made of option names
    and fixed words only. The screen shows it, then the usage."""


def _lead(line: str) -> str:
    """The line without the whitespace and invisible characters before its first character."""
    for at, ch in enumerate(line):
        if not (ch.isspace() or unicodedata.category(ch) in _UNSEEN):
            return line[at:]
    return ""


def _passed(ch: str) -> bool:
    """A character looked past wherever it stands in a line: a format character, or a control character that is
    not whitespace, or the information separator U+001F (whitespace to Python, nothing on screen). None shows
    anything."""
    kind = unicodedata.category(ch)
    return kind == "Cf" or (kind == "Cc" and (not ch.isspace() or ch == "\x1f"))


def _marked(lines: list[str]) -> list[str]:
    """The lines with every character that is looked past written as `_UNSEEN_MARK`. `_holds` reads each of them as
    nothing or as a space, whichever makes an `/mcp` line: two readings of the whole line (all as nothing, all as
    spaces) missed `/m?cp?add`, which is `/mcp add` only with the first as nothing and the second as a space."""
    marked = []
    for line in lines:
        if line.isascii() and _ASCII_PASSED.search(line) is None:
            marked.append(line)
        else:
            marked.append("".join(_UNSEEN_MARK if _passed(ch) else ch for ch in line))
    return marked


def _blank(text: str) -> bool:
    """Whether nothing in `text` shows: whitespace and `_UNSEEN_MARK` only."""
    return not text.replace(_UNSEEN_MARK, "").strip()


def _holds(lines: Sequence[str]) -> bool:
    """Whether the text of these lines (`_marked`) holds an `/mcp` line with something after it, a line break read
    as a space:
    `/mcp` and what follows it may stand on later lines. The work grows with the text's length and no faster: each
    line is looked at as a start once, with only the blank lines after a lone slash and the line after them."""
    visible = [bool(_lead(line)) for line in lines]
    later = [False] * (len(lines) + 1)  # later[at]: a line from `at` on shows something
    for at in range(len(lines) - 1, -1, -1):
        later[at] = visible[at] or later[at + 1]
    for at, line in enumerate(lines):
        if not visible[at]:
            continue  # a start here reads as the start at the next line that shows something
        head, after = _lead(line), at + 1
        if head[:1] == "/" and _blank(head[1:]):  # a slash alone: `mcp` may open the next line that is not blank
            while after < len(lines) and _blank(lines[after]):
                after += 1
            if after < len(lines):
                head, after = f"/ {lines[after]}", after + 1
        found = _HELD.match(head)
        if found is not None and (_lead(head[found.end():]) or later[after]):
            return True
    return False


def mcp_kind(text: str) -> str | None:
    """Whether `text` holds an `/mcp` line: a line that, after leading whitespace and invisible characters, starts
    with `/mcp` (any case, spaces allowed after the slash) and has at least one more visible character after it,
    on that line or on a later one: a line break is read as a space, so `/mcp` with `add ...` on the next line is
    one too. Unicode's format characters and control characters are looked past wherever they stand, and its
    separators before the slash; a character of another kind that a terminal draws as nothing (a variation
    selector, a filler letter) is not, and is a known limit. Bare `/mcp` with nothing after it is not one,
    nor is another command (`/mcpx`). `EDIT` when the text is that one line and it is `/mcp add` or `/mcp remove`;
    `OTHER` when it is that one line with another word; `MIXED` when the text has other lines too; None when it
    holds none. A text that holds one, of any kind, is never saved in the history, queued, steered, drawn as a
    message or sent."""
    if "/" not in text:
        return None
    lines = text.splitlines()
    # Characters that show nothing are read both as nothing and as a space, each by itself, so none before the
    # slash, inside the word or right after it hides anything.
    if not _holds(_marked(text.translate(_SEPARATORS).splitlines())):
        return None
    shown = [_lead(line) for line in lines if _lead(line)]
    if len(shown) > 1:
        return MIXED
    return EDIT if _EDIT.match(shown[0]) else OTHER


def private_line(text: str) -> bool:
    """Whether a line of `text` starts with `/private`, in any case: what stands with it may be a key, so such a text is
    never saved in the history, queued, steered or sent."""
    return "/private" in text.lower() and any(re.match(r"/private(?!\S)", _lead(line), re.IGNORECASE) for line in text.splitlines())


def _unquote(value: str) -> str:
    """A value wrapped in one pair of single quotes, without them: Windows' splitting keeps single quotes."""
    return value[1:-1] if len(value) >= 2 and value[0] == value[-1] == "'" else value


def split_words(text: str) -> list[str]:
    """The words of a typed line, as the bridge's installer splits a command (Windows backslashes kept)."""
    from agent_bridge.install_cmd import _split_command

    if len(_UNESCAPED_QUOTE.findall(text)) % 2:  # Windows' own splitting takes an unclosed quote without a word
        raise McpParseError(UNCLOSED)
    if os.name == "nt":  # Windows' splitting keeps single quotes and splits at the spaces inside them
        text = _SINGLE.sub(lambda m: '"' + re.sub(r"(\\+)$", r"\1\1", m.group(1)) + '"', text)
    try:
        return _split_command(text)
    except (ValueError, OSError) as exc:  # its message may hold what was typed: never shown
        raise McpParseError(UNCLOSED if isinstance(exc, ValueError) else NOT_SPLIT) from exc


def parse(text: str) -> McpChange:
    """`/mcp add [--env KEY=VALUE]... [--header "Key: Value"]... [--scope WORD] NAME COMMAND [ARGS...]`, `/mcp add
    [...] NAME URL` (a second word starting `http://` or `https://` with nothing after it), or `/mcp remove [--scope
    WORD] NAME`. Options come before NAME, and `--` ends them; `--` right after NAME is agy's own form, the command
    following it. A command that starts with `-`, and anything after a URL, are refused: an option typed after the
    name would be read as part of the command and shown. Everything after COMMAND is its own, untouched. An option
    value in one pair of single quotes loses them."""
    text = _lead(text)
    match = _EDIT.match(text)
    if match is None or "\n" in text.strip() or "\r" in text.strip():
        raise McpParseError(NOT_AN_EDIT)
    action = match.group(1).lower()
    words = split_words(text[match.end():])
    env: list[tuple[str, str]] = []
    headers: list[tuple[str, str]] = []
    scope: str | None = None
    i = 0
    while i < len(words) and words[i].startswith("-"):
        word = words[i]
        if word == "--":
            i += 1
            break
        key, eq, value = word.partition("=")
        if key not in ("--env", "--header", "--scope"):
            raise McpParseError(UNKNOWN_OPTION)
        if not eq:
            if i + 1 >= len(words):
                raise McpParseError(NEEDS_VALUE.format(option=key))
            value = words[i + 1]
            i += 2
        else:
            i += 1
        value = _unquote(value)
        if key == "--scope":
            if not value.strip():
                raise McpParseError(SCOPE_WORD)
            scope = value.strip()
        elif key == "--env":
            name, eq, setting = value.partition("=")
            if not eq or not ENV_KEY.fullmatch(name):
                raise McpParseError(ENV_FORM)
            env.append((name, _unquote(setting)))
        else:
            name, colon, setting = value.partition(":")
            if not colon or not HEADER_KEY.fullmatch(name.strip()):
                raise McpParseError(HEADER_FORM)
            headers.append((name.strip(), _unquote(setting.strip())))
    rest = words[i:]
    if action == "remove":
        if env or headers or len(rest) != 1:
            raise McpParseError(REMOVE_TAKES_NAME)
        return McpChange("remove", rest[0], scope=scope)
    if len(rest) < 2:
        raise McpParseError(NO_TARGET)
    name, tail = rest[0], rest[1:]
    if tail[0] == "--":  # agy's own form: the command follows
        tail = tail[1:]
        if not tail:
            raise McpParseError(NO_TARGET)
    if tail[0].startswith("-"):
        raise McpParseError(OPTIONS_BEFORE_NAME)
    target, args = tail[0], tuple(tail[1:])
    if target.lower().startswith(("http://", "https://")):
        if args:
            raise McpParseError(URL_TAKES_NOTHING)
        if url_unclear(target):
            raise McpParseError(URL_AT)
        return McpChange("add", name, url=target, env=tuple(env), headers=tuple(headers), scope=scope)
    return McpChange("add", name, command=target, args=args, env=tuple(env), headers=tuple(headers), scope=scope)


def check(change: McpChange) -> None:
    """The rules every route keeps before it asks its agent anything: raises `OrchestratorError` with a line fit to
    show. A name that starts with `-` is refused too: the agents' own commands would read it as an option."""
    if not NAME_RULE.fullmatch(change.name) or change.name.startswith("-"):
        raise OrchestratorError(BAD_NAME)
    if change.name.lower() == SERVER_NAME:
        raise OrchestratorError(RESERVED)
    if change.action == "remove":
        if change.command or change.url or change.args or change.env or change.headers:
            raise OrchestratorError(REMOVE_TAKES_NAME)
        return
    if bool(change.command) == bool(change.url):
        raise OrchestratorError(NO_TARGET)
    if change.command and change.headers:
        raise OrchestratorError(HEADERS_ON_STDIO)
    if change.url and change.env:
        raise OrchestratorError(ENV_ON_HTTP)
    if change.url and url_unclear(change.url):
        raise OrchestratorError(URL_AT)


def check_scope(change: McpChange, scopes: Sequence[str], refusal: str) -> str | None:
    """The scope the change goes to: the one asked for when the route has it, else the route's default (its first);
    None for a route with one place only. `refusal` is the line for a scope the route does not have."""
    if change.scope is None:
        return scopes[0] if scopes else None
    if change.scope not in scopes:
        raise OrchestratorError(refusal)
    return change.scope


# --- masking -------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Url:
    """A URL as abc reads it, for showing and for masking alike: the user-info (None without one), the host part
    after it, the query's items as (key, value), a bare item under an empty key, and the fragment."""
    scheme: str
    info: str | None
    host: str
    path: str
    query: tuple[tuple[str, str], ...]
    fragment: str


def _url(url: str) -> _Url | None:
    """`url` in its parts, or None for one that cannot be split, which is then secret as a whole."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    info, at, host = parts.netloc.rpartition("@")
    query = tuple((item.partition("=")[0], item.partition("=")[2]) if "=" in item else ("", item)
                  for item in parts.query.split("&") if item)
    return _Url(parts.scheme, info if at else None, host, parts.path, query, parts.fragment)


def url_unclear(url: str) -> bool:
    """Whether a URL has an `@` after its host part: in its path, its query or its fragment. A password that holds
    a `/`, `?` or `#` unencoded ends the host part early, and what is then read as the host is the start of the
    password: such a URL is refused rather than shown. One with an `@` there for another reason (`/@scope/`, an
    address as a query value) is refused with it, and goes through once the `@` is written `%40`."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return False  # shown as `****` whole
    return "@" in f"{parts.path}{parts.query}{parts.fragment}"


def mask_url(url: str) -> str:
    """The URL with its user-info, each query value and its fragment as `****`."""
    parts = _url(url)
    if parts is None:
        return MASK
    netloc = parts.host if parts.info is None else f"{MASK}@{parts.host}"
    shown = f"{parts.scheme}://{netloc}{parts.path}" if parts.scheme else f"{netloc}{parts.path}"
    if parts.query:
        shown += "?" + "&".join(f"{key}={MASK}" if key else MASK for key, _ in parts.query)
    if parts.fragment:
        shown += f"#{MASK}"
    return shown


def masked(change: McpChange) -> McpChange:
    """The change as it may be shown: every environment and header value, and the URL's secret parts, masked. A
    value of `LONG` characters or more that was also typed in the command, its arguments or the URL is masked there
    too (a token given both ways); a shorter one (`1`, `true`) is left, so what will run stays readable."""
    typed = {value for _, value in change.env}
    for _, value in change.headers:
        typed.update({value, *value.split()})
    long = sorted((value for value in typed if len(value) >= LONG), key=len, reverse=True)

    def hide(text: str) -> str:
        for value in long:
            text = text.replace(value, MASK)
        return text

    return replace(change, env=tuple((key, MASK) for key, _ in change.env),
                   headers=tuple((key, MASK) for key, _ in change.headers),
                   command=hide(change.command) if change.command else change.command,
                   args=tuple(hide(arg) for arg in change.args),
                   url=hide(mask_url(change.url)) if change.url else change.url)


def secrets(change: McpChange) -> list[str]:
    """The secret values of a change, longest first: what `mask_text` hides wherever it appears in an agent's text.
    Each value as typed and JSON-escaped; each whitespace-separated part of a header value (`Bearer`, the token); a
    URL's user-info and its parts, also percent-decoded; each query value and the fragment, also percent-decoded."""
    found: set[str] = {value for _, value in change.env}
    for _, value in change.headers:
        found.update({value, *value.split()})
    if change.url:
        parts = _url(change.url)
        if parts is None:
            found.add(change.url)
        else:  # exactly what `mask_url` hides
            hidden = [value for _, value in parts.query] + [parts.fragment]
            if parts.info is not None:
                hidden += [parts.info, *parts.info.split(":", 1)]
            for piece in hidden:
                found.update({piece, unquote(piece)})
    found |= {json.dumps(value, ensure_ascii=False)[1:-1] for value in found}
    found |= {json.dumps(value)[1:-1] for value in found}
    return sorted((value for value in found if value), key=len, reverse=True)


def mask_text(text: str, change: McpChange) -> str:
    """`text` an agent printed or sent, with every secret value of the change replaced by `****`. Only for an agent's
    text: a line abc composes takes its values from `masked(change)` and is not passed through this."""
    if change.url:
        text = text.replace(change.url, mask_url(change.url))
    for value in secrets(change):
        if len(value) >= LONG:
            text = text.replace(value, MASK)
        else:  # a short one (`1`, `true`) only where it stands alone, so the agent's own words stay readable
            text = re.sub(rf"(?<![A-Za-z0-9_]){re.escape(value)}(?![A-Za-z0-9_])", lambda _: MASK, text)
    return text


def agent_text(text: str, change: McpChange) -> str:
    """An agent's text (an error message, a command's first line of output) as it enters a line: masked, then cut
    to `CAP` characters with `...`."""
    text = mask_text(text, change)
    return text if len(text) <= CAP else text[:CAP - 3] + "..."


def shown_words(words: Sequence[str]) -> str:
    """A command line for the user to read: a word with a space or a quote in it is quoted."""
    out = []
    for word in words:
        if word == "" or any(ch.isspace() or ch == '"' for ch in word):
            out.append('"' + word.replace('"', '\\"') + '"')
        else:
            out.append(word)
    return " ".join(out)


def first_line(text: str) -> str:
    """The first line of an agent's output that is not blank, stripped."""
    return next((line.strip() for line in text.splitlines() if line.strip()), "")


def batch_launcher(program: str) -> bool:
    """Whether `program` is a Windows batch file: its arguments would go through cmd.exe, which reads `&`, `|` and
    `%` in them, so a route refuses to pass an MCP server's settings through it."""
    return os.name == "nt" and Path(program).suffix.lower() in (".cmd", ".bat")


# --- one route's changes -------------------------------------------------------------------------------------------


@dataclass
class _Call:
    call: str  # PREPARE or APPLY
    change_id: str
    change: McpChange
    ended: str | ChatEvent  # its line when the session ends first, or its outcome then once it is known
    timer: asyncio.TimerHandle | None = None
    task: asyncio.Task[Any] | None = None


class Changes:
    """One route's MCP changes (contract rule 16). At most one call is on its way (`check_free`), and at most one
    change is prepared: a new prepare drops it, so do a session switch (`drop`) and the end (`end`), and an apply
    takes it (`take`), so an id is good for one apply. Each wait on the agent is bounded (`bound`): past it the call
    ends in its `CallFailed`, or in what the route gives instead. Every outcome goes through `finish`, which sends it
    only while its call is the one on its way, so each call ends in exactly one. Called on the event loop's thread."""

    def __init__(self, emit: Callable[[ChatEvent], None], seconds: float = SECONDS) -> None:
        self._emit = emit
        self.seconds = seconds
        self._ids = itertools.count(1)
        self._call: _Call | None = None
        self._prepared: tuple[str, McpChange, Any] | None = None
        self._stopped: set[asyncio.Task[Any]] = set()  # tasks cancelled and maybe still ending their command

    def check_free(self) -> None:
        if self._call is not None:
            raise Busy(MCP_BUSY)

    def check_no_apply(self) -> None:
        """A session switch is refused while a change is being written (`Busy` with `MCP_BUSY`)."""
        if self._call is not None and self._call.call == APPLY:
            raise Busy(MCP_BUSY)

    def begin_prepare(self, change: McpChange, ended: str) -> str:
        """A prepare is on its way: the change prepared before it is dropped. Returns the new change's id."""
        self.check_free()
        self._prepared = None
        change_id = f"mcp-{next(self._ids)}"
        self._call = _Call(PREPARE, change_id, change, ended)
        return change_id

    def begin_apply(self, change_id: str, ended: str) -> tuple[McpChange, Any]:
        """The prepared change `change_id` is being carried out: its change and what the route kept for it. Raises
        `OrchestratorError` for an id that is not the one prepared (used, dropped or never given)."""
        self.check_free()
        prepared = self._prepared
        if prepared is None or prepared[0] != change_id:
            raise OrchestratorError(NOT_PREPARED)
        self._prepared = None
        self._call = _Call(APPLY, change_id, prepared[1], ended)
        return prepared[1], prepared[2]

    def abandon(self, change_id: str) -> None:
        """The call raised before anything went out: it has no outcome to send, and the next call may go."""
        call = self._call
        if call is not None and call.change_id == change_id:
            self._call = None
            if call.timer is not None:
                call.timer.cancel()

    def live(self, change_id: str) -> bool:
        return self._call is not None and self._call.change_id == change_id

    def change_of(self, change_id: str) -> McpChange | None:
        """The change of the call on its way, when `change_id` is its id."""
        return self._call.change if self._call is not None and self._call.change_id == change_id else None

    def attach(self, change_id: str, task: asyncio.Task[Any]) -> None:
        """A task working for the call: cancelled when the call is given up on or the session ends."""
        if self.live(change_id):
            assert self._call is not None
            self._call.task = task

    def bound(self, change_id: str, line: str, then: Callable[[], None] | None = None) -> None:
        """(Re)starts the bound of the call's current wait. Past it, `then` runs when given (it ends the call
        itself), else the call ends in its `CallFailed` with `line`; the task attached is cancelled."""
        call = self._call
        if call is None or call.change_id != change_id:
            return
        if call.timer is not None:
            call.timer.cancel()

        def expired() -> None:
            if self._call is not call:
                return
            call.timer = None
            if then is not None:
                then()
            else:
                self.finish(change_id, CallFailed(call.call, line))

        call.timer = asyncio.get_running_loop().call_later(self.seconds, expired)

    def ready(self, change_id: str, event: McpChangeReady, kept: Any = None) -> None:
        """A prepare's outcome: the change is prepared, with what the route keeps for its apply."""
        call = self._call
        if call is None or call.change_id != change_id or call.call != PREPARE:
            return
        self._prepared = (change_id, call.change, kept)
        self.finish(change_id, event)

    def finish(self, change_id: str, event: ChatEvent) -> None:
        """The call's one outcome (`McpChanged`, or a `CallFailed`), sent only while it is the call on its way."""
        call = self._call
        if call is None or call.change_id != change_id:
            return
        self._call = None
        if call.timer is not None:
            call.timer.cancel()
        if call.task is not None and call.task is not asyncio.current_task() and not call.task.done():
            call.task.cancel()
            self._stopped.add(call.task)
        self._emit(event)

    def drop(self) -> None:
        """A session switch: the change prepared is no longer good, and a prepare on its way ends in its
        `CallFailed` now, so a late answer of the session left prepares nothing. An apply on its way goes on: the
        agent's config is not the session's."""
        self._prepared = None
        call = self._call
        if call is not None and call.call == PREPARE:
            self.finish(call.change_id, CallFailed(PREPARE, SWITCHED))

    def on_end(self, change_id: str, event: ChatEvent | str) -> None:
        """The outcome the call gets if the session ends before it is done (a change written, not confirmed), or
        the line of its `CallFailed`."""
        if self.live(change_id):
            assert self._call is not None
            self._call.ended = event

    def end(self) -> None:
        """The session ends: the call on its way gets its `CallFailed` now (before `SessionEnded`), its task is
        cancelled, and the change prepared is dropped."""
        self._prepared = None
        call = self._call
        if call is not None:
            ended = call.ended
            self.finish(call.change_id, CallFailed(call.call, ended) if isinstance(ended, str) else ended)

    async def settle(self, seconds: float = SETTLE) -> None:
        """Waits, `seconds` at most, for the tasks cancelled so far to end, and with them the commands they ran: a
        route's close awaits this before `SessionEnded`, so no command of a change outlives the session."""
        tasks = [task for task in self._stopped if not task.done()]
        self._stopped.clear()
        if tasks:
            await asyncio.wait(tasks, timeout=seconds)


# --- the agent's own commands --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class SideResult:
    code: int | None
    out: str
    err: str


async def run_side(argv: Sequence[str], *, cwd: str, env: dict[str, str], stdin: bytes | None = None) -> SideResult:
    """Runs one of the agent's own commands (`claude mcp add-json ...`, `agy mcp add ...`) to its end, with `stdin`
    written to its input, and returns its exit code and output. No shell is used. Cancelled (a bound passed, the
    session ended), it ends the command and everything it started."""
    from agent_bridge.process_control import close_transport, spawn_managed_process

    proc, managed = await spawn_managed_process(
        *argv, cwd=cwd, env=env,
        stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, err = await proc.communicate(stdin)
    except BaseException:
        managed.terminate_sync()
        try:  # the kill is asked for at once; its exit is waited for, briefly, so a close finds it gone
            await asyncio.wait_for(proc.wait(), SETTLE)
        except BaseException:  # noqa: BLE001 - cancelled again, or slow: what was asked for is done
            pass
        close_transport(proc)
        raise
    try:
        await managed.terminate()  # anything it left running
    except Exception:  # noqa: BLE001 - it has ended; what it left is ended the hard way
        managed.terminate_sync()
    close_transport(proc)
    return SideResult(proc.returncode, out.decode("utf-8", "replace"), err.decode("utf-8", "replace"))

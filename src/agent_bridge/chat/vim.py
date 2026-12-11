"""Vim keys for the prompt box: a pure key engine, with no screen and no I/O.

The prompt box is a multi-line text area. In vim mode each key the user presses goes through `press` first,
with the box's text and cursor as a `Buffer` and the `State` the last call returned. The engine answers with
a `Result`: the buffer to show, the state to keep, whether the key was vim's, and things only the screen can
do. The surface, for the screen that wires it in:

    start(insert=True, buffer=None) -> State
        The state for a new prompt box: insert mode (the box types as it does without vim mode) or normal
        mode. `buffer` is optional: pass the box as it is so the first insertion can be undone; without it
        the engine takes the box as it is at the first key it sees in insert mode.

    press(buffer, state, key) -> Result
        One key. Always keep `result.state`, even when `handled` is False: in insert mode the engine notes
        the box there. When `handled` is True the screen shows `result.buffer` (text and cursor) and does
        nothing else with the key. When it is False the screen does with the key what the box does without
        vim mode (types it, sends the message, stops the agent), and `result.buffer` is the buffer it was
        given.

    reset(state, insert, buffer=None) -> State
        For a box the screen filled or cleared itself (a prompt from history, a sent message). Keeps the
        register and the last change for `.`; drops the undo history and anything pending.

    Buffer(text, cursor): the whole prompt, lines joined by "\\n", and the cursor as an offset into it,
        0..len(text). A cursor out of range is clamped.

    Result(buffer, state, handled, effects): `effects` is a tuple of these strings:
        "history_prev"  normal mode, `k` or Up on the first line with no operator pending, with or without a
                        count: show the earlier prompt. The buffer is unchanged.
        "history_next"  the same for `j` or Down on the last line: show the later prompt.
        "bell"          vim refused the key (an unknown command, a motion that cannot move, `p` with an empty
                        register, `u` with nothing to undo, Tab). What was pending is cleared; a visual
                        selection stays. Mostly nothing else changed, but as in vim a `w`, `e` or `b` that runs
                        into the end or the start of the text still moves there, and a counted `$` on the last
                        line still makes `j` and `k` aim at line ends.

    State is frozen and opaque except for these read-only facts:
        mode       "insert", "normal", "visual" or "visual_line"
        label      the line to show: "-- INSERT --", "-- NORMAL --", "-- VISUAL --" or "-- VISUAL LINE --",
                   with the keys of a half-typed command after it ("-- NORMAL -- 2d")
        selection  None, or the (start, end) offsets to show selected in a visual mode, end exclusive. A
                   selection that reaches past the end of a line includes its "\\n", as vim's does; a
                   linewise one includes the "\\n" after its last line when there is one.
        pending    True while an operator, a count, a prefix (`g`, `i`/`a` of a text object, `f t F T r`
                   waiting for their character) or a visual selection is in progress

Keys: a printable key is its one character ("a", "$", " "). Others are these names: "escape" (also
"ctrl+["), "enter", "backspace", "delete", "left", "right", "up", "down", "home", "end", "tab". The characters
"\\t", "\\n", "\\r" and "\\x1b" are taken as "tab", "enter", "enter" and "escape". Any other name ("ctrl+c",
"shift+tab", "alt+m") is never vim's: `handled` is False and the state is the one given.

In insert mode every key but escape is the box's. Escape ends the insertion: the engine compares the box with
what it was when insert mode began, makes the whole insertion one undo step, keeps the typed text for `.`,
repeats it for a count (`3ia<Esc>`), moves the cursor one left as vim does and goes to normal mode.

In normal and visual mode the keys are vim's, with vim's own meaning where it applies to a text box: the
motions h j k l, space, backspace, the arrows, w b e W B E, 0 ^ $, Home, End, gg, G, f F t T ; , and %;
the operators d c y > < with any motion or text object and counts on either side; x X r s S D C Y p P J ~
u and . ; i I a A o O v V, and a count before v or V (as much text as the last visual operator, times the
count). In a visual mode: the motions and text objects, o and O, and d x Delete X D c s C S y Y r J ~ u U > < p P.
The text objects are iw aw iW aW i" a" i' a' and the bracket objects i( a( i) a) ib ab i[ a[ i] a] i{ a{ i}
a} iB aB. One unnamed register; no named registers, no `:` commands, no search, no redo, no block visual.
Escape with nothing pending, and Enter always, are the screen's; Enter first cancels a pending command but
keeps a visual selection. Where this differs from vim it is on purpose: the history effects, Escape and
Enter, space and backspace moving as l and h only, indenting by two spaces (vim's `shiftwidth=2 expandtab`;
`r` then Tab still puts a real tab), and `p` or `P` in a visual mode with an empty register, which rings the
bell and changes nothing where vim deletes the selection.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass, replace

INSERT = "insert"
NORMAL = "normal"
VISUAL = "visual"
VISUAL_LINE = "visual_line"

LABEL_INSERT = "-- INSERT --"
LABEL_NORMAL = "-- NORMAL --"
LABEL_VISUAL = "-- VISUAL --"
LABEL_VISUAL_LINE = "-- VISUAL LINE --"

HISTORY_PREV = "history_prev"
HISTORY_NEXT = "history_next"
BELL = "bell"

KEY_NAMES = frozenset({"escape", "enter", "backspace", "delete", "left", "right", "up", "down", "home", "end", "tab"})

SHIFT_WIDTH = 2  # what >> and << move a line by, in spaces
TAB_STOP = 8  # how wide a tab is when columns are counted for j and k
UNDO_LEVELS = 1000
MAX_COUNT = 99_999
MAX_GROWTH = 1_000_000  # a put or a repeated insertion that would add more characters than this is refused

_LABELS = {INSERT: LABEL_INSERT, NORMAL: LABEL_NORMAL, VISUAL: LABEL_VISUAL, VISUAL_LINE: LABEL_VISUAL_LINE}
_VISUALS = (VISUAL, VISUAL_LINE)
_KEY_ALIASES = {"ctrl+[": "escape", "\x1b": "escape", "\t": "tab", "\n": "enter", "\r": "enter"}
_MAXCOL = 1 << 30
_BLANKS = " \t"


# --- What the screen sees ------------------------------------------------------------------------------


@dataclass(frozen=True)
class Buffer:
    text: str  # the whole prompt, lines joined by "\n"
    cursor: int  # offset into text, 0..len(text)


@dataclass(frozen=True)
class _Register:
    text: str  # a linewise register holds its lines joined by "\n", with no "\n" after the last
    linewise: bool


@dataclass(frozen=True)
class _Undo:
    """The text before one change, and where the cursor was when the change began."""

    text: str
    row: int
    col: int


@dataclass(frozen=True)
class _Typed:
    """What an insertion did around the point where it began: characters taken away before and after that
    point, and the text put in their place."""

    before: int
    after: int
    text: str


@dataclass(frozen=True)
class _Visual:
    """How much text a visual operator worked on, for `.`: the mode, the number of lines, and the number of
    columns (one line) or the end column (more lines)."""

    mode: str
    lines: int
    vcol: int


@dataclass(frozen=True)
class _Change:
    """The last change, for `.`: its keys without their count, the count, and what was typed after it."""

    keys: tuple[str, ...]
    count: int | None
    typed: _Typed | None = None
    visual: _Visual | None = None


@dataclass(frozen=True)
class _Insert:
    """An insertion in progress."""

    start: Buffer | None  # the box when insert mode began; None until the engine has seen it
    undo: _Undo | None  # the text before the command that began the insertion
    change: _Change | None  # that command, for `.`
    count: int = 1  # how many times the typed text goes in (i a I A o O with a count)
    command: str = "i"
    changed: bool = False  # the command made an undo step even if nothing is typed (o, O, c)


@dataclass(frozen=True)
class State:
    """Where the engine is. Opaque to the screen except for `mode`, `label`, `selection` and `pending`."""

    mode: str = INSERT
    keys: tuple[str, ...] = ()  # the keys of a half-typed command
    selection: tuple[int, int] | None = None
    anchor: int | None = None  # the other end of a visual selection
    register: _Register | None = None
    last_change: _Change | None = None
    undo: tuple[_Undo, ...] = ()
    want: int | None = None  # the screen column j and k aim for; None: the cursor's own
    find: tuple[str, str] | None = None  # the last f F t T and its character, for ; and ,
    insert: _Insert | None = None
    empty: bool = True  # the box is empty as vim's empty buffer is: never typed in, or all its lines deleted
    last_visual: _Visual | None = None  # the size of the last visual operator, for [count]v

    @property
    def label(self) -> str:
        base = _LABELS.get(self.mode, LABEL_NORMAL)
        return f"{base} {''.join(self.keys)}" if self.keys else base

    @property
    def pending(self) -> bool:
        return bool(self.keys) or self.mode in _VISUALS


@dataclass(frozen=True)
class Result:
    buffer: Buffer
    state: State
    handled: bool  # False: the key is not vim's here; the box does what it does without vim mode
    effects: tuple[str, ...] = ()


def start(insert: bool = True, buffer: Buffer | None = None) -> State:
    """The state for a new prompt box."""
    return reset(State(), insert, buffer)


def reset(state: State, insert: bool, buffer: Buffer | None = None) -> State:
    """The state for a box the screen filled or cleared itself: the register and the last change are kept,
    the undo history and anything pending are dropped."""
    fresh = State(mode=INSERT if insert else NORMAL, register=state.register, last_change=state.last_change,
                  find=state.find, empty=buffer is None or not buffer.text, last_visual=state.last_visual)
    if not insert:
        return fresh
    start_buffer = _clamp(buffer) if buffer is not None else None
    undo = _undo_at(start_buffer) if start_buffer is not None else None
    return replace(fresh, insert=_Insert(start_buffer, undo, _Change(("i",), None)))


def press(buffer: Buffer, state: State, key: str) -> Result:
    """One key in the prompt box. See the module's docstring for what comes back."""
    name = _key(key)
    if name is None:
        return Result(buffer, state, False)
    clamped = _clamp(buffer)
    state = _sane(state, clamped)
    if state.mode == INSERT:
        if name == "escape":
            work = _Work(clamped, state)
            _leave_insert(work)
            return work.finish()
        insert = state.insert or _Insert(None, None, _Change(("i",), None))
        if insert.start is None:
            undo = insert.undo or _undo_at(clamped)
            state = replace(state, insert=replace(insert, start=clamped, undo=undo))
        return Result(buffer, state, False)
    visual = state.mode in _VISUALS
    if name == "enter":
        return Result(buffer, replace(state, keys=()), False)
    if name == "escape":
        if not state.keys and not visual:
            return Result(buffer, state, False)
        work = _Work(clamped, replace(state, keys=()))
        work.leave_visual()
        return work.finish()
    if name == "delete" and state.keys and all(k in _DIGITS for k in state.keys):
        return Result(clamped, replace(state, keys=state.keys[:-1]), True)  # Del takes back a count's last digit
    keys = state.keys + (name,)
    parsed = _parse(keys, visual)
    if parsed is _INCOMPLETE:
        work = _Work(clamped, replace(state, keys=keys))
        return work.finish()
    work = _Work(clamped, replace(state, keys=()))
    if isinstance(parsed, _Parsed):
        _execute(work, parsed)
    else:
        work.bell()
    return work.finish()


def _key(key: str) -> str | None:
    key = _KEY_ALIASES.get(key, key)
    if key in KEY_NAMES or (isinstance(key, str) and len(key) == 1):
        return key
    return None


def _clamp(buffer: Buffer) -> Buffer:
    cursor = min(max(buffer.cursor, 0), len(buffer.text))
    return buffer if cursor == buffer.cursor else Buffer(buffer.text, cursor)


def _undo_at(buffer: Buffer) -> _Undo:
    row, col = _split(buffer.text, buffer.cursor)
    return _Undo(buffer.text, row, col)


def _sane(state: State, buffer: Buffer) -> State:
    """Make any state usable with any buffer: an unknown mode is normal mode, a visual selection whose other
    end is outside the text is dropped."""
    if state.mode not in _LABELS:
        return replace(state, mode=NORMAL, keys=(), anchor=None, selection=None, insert=None)
    if state.mode in _VISUALS and (state.anchor is None or not 0 <= state.anchor <= len(buffer.text)):
        return replace(state, mode=NORMAL, keys=(), anchor=None, selection=None)
    return state


# --- Text helpers ---------------------------------------------------------------------------------------


def _split(text: str, offset: int) -> tuple[int, int]:
    before = text[:offset]
    row = before.count("\n")
    return row, len(before) - (before.rfind("\n") + 1)


def _indent_len(line: str) -> int:
    return len(line) - len(line.lstrip(_BLANKS))


def _first_nonblank(line: str) -> int:
    """The first non-blank of the line, or its last character when it is all blanks."""
    return min(_indent_len(line), max(len(line) - 1, 0))


def _inindent(line: str, col: int, extra: int = 0) -> bool:
    """True when the column is in the line's indent or on its first non-blank (vim's inindent())."""
    return _indent_len(line) >= col + extra


def _char_class(ch: str, big: bool) -> int:
    """0 for blanks, 1 for punctuation, 2 for word characters, 3 for emoji; with `big`, 1 for all but blanks."""
    if ch in " \t\xa0":
        return 0
    code = ord(ch)
    if code < 0x100:
        cls = 2 if (ch.isascii() and (ch.isalnum() or ch == "_")) or code >= 192 else 1
    else:
        category = unicodedata.category(ch)
        if category.startswith("Z"):
            cls = 0
        elif 0x1F000 <= code <= 0x1FAFF or 0x2600 <= code <= 0x27BF:
            cls = 3
        elif category[0] in "PS":
            cls = 1
        else:
            cls = 2
    return 1 if big and cls else cls


def _char(lines: list[str], pos: tuple[int, int]) -> str:
    line = lines[pos[0]]
    return line[pos[1]] if pos[1] < len(line) else ""


def _cls(lines: list[str], pos: tuple[int, int], big: bool) -> int:
    ch = _char(lines, pos)
    return _char_class(ch, big) if ch else 0


def _inc(lines: list[str], pos: tuple[int, int]) -> tuple[tuple[int, int], int]:
    """One position on, as vim's inc(): 0 within the line, 2 onto the end of the line, 1 onto the next
    line, -1 when there is nowhere to go."""
    row, col = pos
    size = len(lines[row])
    if col < size:
        return (row, col + 1), (0 if col + 1 < size else 2)
    if row < len(lines) - 1:
        return (row + 1, 0), 1
    return pos, -1


def _dec(lines: list[str], pos: tuple[int, int]) -> tuple[tuple[int, int], int]:
    """One position back, as vim's dec(): onto the end of the line before when at a line's start."""
    row, col = pos
    if col > 0:
        return (row, min(col, len(lines[row])) - 1), 0
    if row > 0:
        return (row - 1, len(lines[row - 1])), 1
    return pos, -1


def _incl(lines: list[str], pos: tuple[int, int]) -> tuple[tuple[int, int], int]:
    pos, r = _inc(lines, pos)
    if r >= 1 and pos[1]:
        pos, r = _inc(lines, pos)
    return pos, r


def _decl(lines: list[str], pos: tuple[int, int]) -> tuple[tuple[int, int], int]:
    pos, r = _dec(lines, pos)
    if r == 1 and pos[1]:
        pos, r = _dec(lines, pos)
    return pos, r


def _width(ch: str, vcol: int) -> int:
    if ch == "\t":
        return TAB_STOP - vcol % TAB_STOP
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def _vcol(line: str, col: int) -> int:
    """The screen column where the character at `col` starts."""
    vcol = 0
    for ch in line[:col]:
        vcol += _width(ch, vcol)
    return vcol


def _end_vcol(line: str, col: int) -> int:
    """The last screen column of the character at `col`."""
    start = _vcol(line, col)
    return start + _width(line[col], start) - 1 if col < len(line) else start


def _coladvance(line: str, want: int, one_more: bool) -> int:
    """The column of the character under screen column `want`, or the line's last one."""
    end = len(line) if one_more else max(len(line) - 1, 0)
    if want >= _MAXCOL:
        return end
    vcol = 0
    for col, ch in enumerate(line):
        vcol += _width(ch, vcol)
        if vcol > want:
            return col
    return end


def _swapcase(ch: str) -> str:
    other = ch.lower() if ch.isupper() else ch.upper()
    return other if len(other) == 1 else ch


def _upper(ch: str) -> str:
    other = ch.upper()
    return other if len(other) == 1 else ch


def _lower(ch: str) -> str:
    other = ch.lower()
    return other if len(other) == 1 else ch


# --- Word motions, as vim's own (textobject.c) -------------------------------------------------------------


def _skip(lines: list[str], pos: tuple[int, int], cls: int, forward: bool, big: bool) -> tuple[tuple[int, int], bool]:
    step = _inc if forward else _dec
    while _cls(lines, pos, big) == cls:
        pos, r = step(lines, pos)
        if r == -1:
            return pos, True
    return pos, False


def _fwd_word(lines: list[str], pos: tuple[int, int], count: int, big: bool, eol: bool) -> tuple[tuple[int, int], bool]:
    last = len(lines) - 1
    while count > 0:
        count -= 1
        sclass = _cls(lines, pos, big)
        last_line = pos[0] == last
        pos, i = _inc(lines, pos)
        if i == -1 or (i >= 1 and last_line):
            return pos, False
        if i >= 1 and eol and count == 0:
            return pos, True
        if sclass != 0:
            while _cls(lines, pos, big) == sclass:
                pos, i = _inc(lines, pos)
                if i == -1 or (i >= 1 and eol and count == 0):
                    return pos, True
        while _cls(lines, pos, big) == 0:
            if pos[1] == 0 and not lines[pos[0]]:
                break
            pos, i = _inc(lines, pos)
            if i == -1 or (i >= 1 and eol and count == 0):
                return pos, True
    return pos, True


def _bck_word(lines: list[str], pos: tuple[int, int], count: int, big: bool,
              stop: bool) -> tuple[tuple[int, int], bool]:
    while count > 0:
        count -= 1
        sclass = _cls(lines, pos, big)
        pos, i = _dec(lines, pos)
        if i == -1:
            return pos, False
        finished = False
        if not stop or sclass == _cls(lines, pos, big) or sclass == 0:
            while _cls(lines, pos, big) == 0:
                if pos[1] == 0 and not lines[pos[0]]:
                    finished = True
                    break
                pos, i = _dec(lines, pos)
                if i == -1:
                    return pos, True
            if not finished:
                pos, hit = _skip(lines, pos, _cls(lines, pos, big), False, big)
                if hit:
                    return pos, True
        if not finished:
            pos, _ = _inc(lines, pos)
        stop = False
    return pos, True


def _end_word(lines: list[str], pos: tuple[int, int], count: int, big: bool, stop: bool,
              empty: bool) -> tuple[tuple[int, int], bool]:
    while count > 0:
        count -= 1
        sclass = _cls(lines, pos, big)
        pos, i = _inc(lines, pos)
        if i == -1:
            return pos, False
        if _cls(lines, pos, big) == sclass and sclass != 0:
            pos, hit = _skip(lines, pos, sclass, True, big)
            if hit:
                return pos, False
        elif not stop or sclass == 0:
            finished = False
            while _cls(lines, pos, big) == 0:
                if pos[1] == 0 and not lines[pos[0]] and empty:
                    finished = True
                    break
                pos, i = _inc(lines, pos)
                if i == -1:
                    return pos, False
            if finished:
                stop = False
                continue
            pos, hit = _skip(lines, pos, _cls(lines, pos, big), True, big)
            if hit:
                return pos, False
        pos, _ = _dec(lines, pos)
        stop = False
    return pos, True


def _bckend_word(lines: list[str], pos: tuple[int, int], count: int, big: bool,
                 eol: bool) -> tuple[tuple[int, int], bool]:
    while count > 0:
        count -= 1
        sclass = _cls(lines, pos, big)
        pos, i = _dec(lines, pos)
        if i == -1:
            return pos, False
        if eol and i == 1:
            return pos, True
        if sclass != 0:
            while _cls(lines, pos, big) == sclass:
                pos, i = _dec(lines, pos)
                if i == -1 or (eol and i == 1):
                    return pos, True
        while _cls(lines, pos, big) == 0:
            if pos[1] == 0 and not lines[pos[0]]:
                break
            pos, i = _dec(lines, pos)
            if i == -1 or (eol and i == 1):
                return pos, True
    return pos, True


def _back_in_line(lines: list[str], pos: tuple[int, int], big: bool) -> tuple[int, int]:
    sclass = _cls(lines, pos, big)
    while pos[1] > 0:
        before = (pos[0], pos[1] - 1)
        if _cls(lines, before, big) != sclass:
            break
        pos = before
    return pos


# --- Brackets -------------------------------------------------------------------------------------------

_PAIRS = {"(": ")", "[": "]", "{": "}"}
_OPENING = {")": "(", "]": "[", "}": "{"}
_BRACKETS = "()[]{}"


def _findmatch(lines: list[str], pos: tuple[int, int], target: str) -> tuple[int, int] | None:
    """The unmatched `target` bracket before (an opening one) or after (a closing one) `pos`, not counting the
    character at `pos`."""
    if target in _PAIRS:
        nest, step = _PAIRS[target], _dec
    else:
        nest, step = _OPENING[target], _inc
    depth = 0
    while True:
        pos, r = step(lines, pos)
        if r == -1:
            return None
        ch = _char(lines, pos)
        if ch == nest:
            depth += 1
        elif ch == target:
            if depth == 0:
                return pos
            depth -= 1


def _find_forward(lines: list[str], pos: tuple[int, int], opening: str) -> tuple[int, int] | None:
    """The next `opening` bracket after `pos` that no closing one before it pairs with."""
    closing = _PAIRS[opening]
    depth = 0
    while True:
        pos, r = _inc(lines, pos)
        if r == -1:
            return None
        ch = _char(lines, pos)
        if ch == closing:
            depth += 1
        elif ch == opening:
            if depth == 0:
                return pos
            depth -= 1


# --- Parsing the keys of a command ----------------------------------------------------------------------

_DIGITS = frozenset("0123456789")
_OPERATORS = frozenset("dcy<>")
_MOTIONS = frozenset({"h", "j", "k", "l", " ", "backspace", "left", "right", "up", "down", "w", "b", "e", "W",
                      "B", "E", "0", "^", "$", "home", "end", "G", ";", ",", "%"})
_MOTION_NAMES = _MOTIONS | {"gg", "f", "F", "t", "T"}
_OBJECTS = frozenset({"w", "W", '"', "'", "(", ")", "b", "[", "]", "{", "}", "B"})
_NORMAL_COMMANDS = frozenset({"x", "X", "~", "p", "P", "J", "D", "C", "Y", "s", "S", "u", ".", "i", "I", "a", "A",
                              "o", "O", "v", "V", "delete"})
_VISUAL_OPS = {"d": ("d", False), "x": ("d", False), "delete": ("d", False), "X": ("d", True), "D": ("d", True),
               "y": ("y", False), "Y": ("y", True), "c": ("c", False), "s": ("c", False), "C": ("c", True),
               "S": ("c", True), "~": ("~", False), "u": ("u", False), "U": ("U", False), "r": ("r", False),
               "J": ("J", False), ">": (">", False), "<": ("<", False)}
_VISUAL_COMMANDS = frozenset(_VISUAL_OPS) | {"p", "P", "o", "O", "v", "V"}

_INCOMPLETE = "incomplete"
_INVALID = "invalid"


@dataclass(frozen=True)
class _Parsed:
    count: int | None  # the count typed, both sides of an operator multiplied; None when none was typed
    op: str | None
    name: str  # the motion, command or text object ("w", "gg", "x", "iw"), or "line" for dd cc yy >> <<
    arg: str | None  # the character of f F t T r
    keys: tuple[str, ...]  # the keys without the counts, for `.`


def _char_arg(key: str) -> str | None:
    if key == "tab":
        return "\t"
    return key if len(key) == 1 else None


def _read_count(keys: tuple[str, ...], i: int) -> tuple[int | None, int]:
    digits = ""
    while i < len(keys) and keys[i] in _DIGITS and (digits or keys[i] != "0"):
        digits += keys[i]
        i += 1
    return (min(int(digits), MAX_COUNT) if digits else None), i


def _parse_motion(keys: tuple[str, ...], i: int) -> tuple[str, str | None] | str | None:
    key = keys[i]
    more = len(keys) > i + 1
    if key in _MOTIONS:
        return key, None
    if key == "g":
        if not more:
            return _INCOMPLETE
        return ("gg", None) if keys[i + 1] == "g" else _INVALID
    if key in ("f", "F", "t", "T"):
        if not more:
            return _INCOMPLETE
        ch = _char_arg(keys[i + 1])
        return (key, ch) if ch is not None else _INVALID
    return None


def _parse(keys: tuple[str, ...], visual: bool) -> _Parsed | str:
    count, i = _read_count(keys, 0)
    if i == len(keys):
        return _INCOMPLETE
    key = keys[i]
    if not visual and key in _OPERATORS:
        count2, j = _read_count(keys, i + 1)
        if count2 is not None:
            count = min((count or 1) * count2, MAX_COUNT)
        if j == len(keys):
            return _INCOMPLETE
        nxt = keys[j]
        if nxt == key:
            return _Parsed(count, key, "line", None, (key, key))
        if nxt in ("i", "a"):
            if j + 1 == len(keys):
                return _INCOMPLETE
            if keys[j + 1] not in _OBJECTS:
                return _INVALID
            return _Parsed(count, key, nxt + keys[j + 1], None, (key, nxt, keys[j + 1]))
        motion = _parse_motion(keys, j)
        if motion is None:
            return _INVALID
        if isinstance(motion, str):
            return motion
        return _Parsed(count, key, motion[0], motion[1], (key, *keys[j:]))
    if visual and key in ("i", "a"):
        if i + 1 == len(keys):
            return _INCOMPLETE
        if keys[i + 1] not in _OBJECTS:
            return _INVALID
        return _Parsed(count, None, key + keys[i + 1], None, (key, keys[i + 1]))
    motion = _parse_motion(keys, i)
    if isinstance(motion, str):
        return motion
    if motion is not None:
        return _Parsed(count, None, motion[0], motion[1], tuple(keys[i:]))
    if key == "r":
        if i + 1 == len(keys):
            return _INCOMPLETE
        ch = _char_arg(keys[i + 1])
        return _Parsed(count, None, "r", ch, ("r", keys[i + 1])) if ch is not None else _INVALID
    if key in (_VISUAL_COMMANDS if visual else _NORMAL_COMMANDS):
        return _Parsed(count, None, key, None, (key,))
    return _INVALID


# --- One key's work -------------------------------------------------------------------------------------


@dataclass
class _Move:
    pos: tuple[int, int]
    linewise: bool = False
    inclusive: bool = False
    want: int | None = None  # the column j and k aim for after this motion; None: the new cursor's own
    bell: bool = False  # the motion failed, but vim leaves the cursor where it got to (w and e at the end)


class _Work:
    """The text as lines, the cursor and the rest of the state while one key is worked out."""

    def __init__(self, buffer: Buffer, state: State) -> None:
        self.text0 = buffer.text
        self.lines = buffer.text.split("\n")
        self.row, self.col = _split(buffer.text, buffer.cursor)
        self.mode = state.mode
        self.keys = state.keys
        self.anchor = _split(buffer.text, state.anchor) if state.anchor is not None and self.mode in _VISUALS \
            else None
        self.register = state.register
        self.last_change = state.last_change
        self.undo = list(state.undo)
        self.want = state.want
        self.find = state.find
        self.insert = state.insert
        self.effects: list[str] = []
        self.saved: tuple[int, int] | None = None  # where the cursor was when this key's change began
        self.undo_done = False
        self.vrec: _Visual | None = None  # the size a repeated visual operator works on
        self.empty = state.empty and not buffer.text
        self.last_visual = state.last_visual
        if self.mode == NORMAL:
            self.clamp()
        self.cursor0 = (self.row, self.col)

    @property
    def pos(self) -> tuple[int, int]:
        return self.row, self.col

    @pos.setter
    def pos(self, pos: tuple[int, int]) -> None:
        self.row, self.col = pos

    @property
    def last(self) -> int:
        return len(self.lines) - 1

    def text(self) -> str:
        return "\n".join(self.lines)

    def set_text(self, text: str) -> None:
        self.lines = text.split("\n")

    def offset(self, pos: tuple[int, int] | None = None) -> int:
        row, col = pos if pos is not None else self.pos
        return sum(len(line) + 1 for line in self.lines[:row]) + col

    def set_offset(self, offset: int) -> None:
        self.pos = _split(self.text(), offset)

    def clamp(self) -> None:
        self.row = min(max(self.row, 0), self.last)
        self.col = min(max(self.col, 0), max(len(self.lines[self.row]) - 1, 0))

    def mark(self, pos: tuple[int, int] | None = None) -> None:
        if self.saved is None:
            self.saved = pos if pos is not None else self.pos

    def bell(self) -> None:
        self.effects.append(BELL)
        self.keys = ()

    def goto(self, move: _Move) -> None:
        self.pos = move.pos
        self.want = move.want

    def leave_visual(self) -> None:
        if self.mode in _VISUALS:
            self.mode = NORMAL
        self.anchor = None

    def enter_insert(self, pos: tuple[int, int], change: _Change | None, count: int = 1, command: str = "i",
                     saved: tuple[int, int] | None = None, changed: bool = True) -> None:
        where = saved if saved is not None else pos
        if changed:
            self.mark(where)
        undo = _Undo(self.text0, *(self.saved if self.saved is not None else where))
        self.insert = _Insert(None, undo, change, max(count, 1), command, self.saved is not None)
        self.pos = pos
        self.mode = INSERT
        self.anchor = None
        self.want = None

    def finish(self) -> Result:
        if self.mode == NORMAL:
            self.clamp()
        else:
            self.row = min(max(self.row, 0), self.last)
            self.col = min(max(self.col, 0), len(self.lines[self.row]))
        text = self.text()
        buffer = Buffer(text, self.offset())
        if self.mode != INSERT and not self.undo_done and (text != self.text0 or self.saved is not None):
            # vim makes an undo step for a change that changes nothing too (<< on an unindented line)
            self.undo.append(_Undo(self.text0, *(self.saved or self.cursor0)))
        insert = None
        if self.mode == INSERT:
            insert = self.insert or _Insert(None, None, _Change(("i",), None))
            if insert.start is None:
                insert = replace(insert, start=buffer)
        anchor = selection = None
        if self.mode in _VISUALS and self.anchor is not None:
            row = min(self.anchor[0], self.last)
            self.anchor = (row, min(self.anchor[1], len(self.lines[row])))
            anchor = self.offset(self.anchor)
            first, second = sorted((self.anchor, self.pos))
            if self.mode == VISUAL_LINE:
                first, second = (first[0], 0), (second[0], len(self.lines[second[0]]))
            selection = (self.offset(first), min(self.offset(second) + 1, len(text)))
        state = State(mode=self.mode, keys=self.keys, selection=selection, anchor=anchor, register=self.register,
                      last_change=self.last_change, undo=tuple(self.undo[-UNDO_LEVELS:]), want=self.want,
                      find=self.find, insert=insert, empty=self.empty and not text, last_visual=self.last_visual)
        return Result(buffer, state, True, tuple(self.effects))


def _execute(work: _Work, parsed: _Parsed) -> None:
    if work.mode in _VISUALS:
        _visual(work, parsed)
    else:
        _normal(work, parsed)


# --- Motions --------------------------------------------------------------------------------------------


def _cursor_vcol(work: _Work) -> int:
    """The screen column the cursor shows at: on a tab, its last column, as vim's w_virtcol."""
    line = work.lines[work.row]
    if work.col < len(line) and line[work.col] == "\t":
        if not (work.mode in _VISUALS and work.anchor is not None and work.pos <= work.anchor):
            return _end_vcol(line, work.col)
    return _vcol(line, work.col)


def _motion(work: _Work, name: str, arg: str | None, count: int, has_count: bool, op: str | None) -> _Move | None:
    """Where a motion goes from the cursor, or None when it cannot move (vim beeps)."""
    lines = work.lines
    row, col = work.pos
    line = lines[row]
    size = len(line)
    visual = work.mode in _VISUALS
    if name in ("h", "left", "backspace"):
        if col == 0:
            return _Move((row, 0)) if op else None
        return _Move((row, max(0, col - count)))
    if name in ("l", "right", " "):
        if op:
            return _Move((row, min(col + count, size)))
        top = size if visual else max(size - 1, 0)
        if col >= top:
            return None
        return _Move((row, min(col + count, top)))
    if name in ("j", "down", "k", "up"):
        target = min(row + count, work.last) if name in ("j", "down") else max(row - count, 0)
        if target == row:
            return None
        want = work.want if work.want is not None else _cursor_vcol(work)
        return _Move((target, _coladvance(lines[target], want, visual)), linewise=True, want=want)
    if name in ("w", "W", "e", "E"):
        big = name in ("W", "E")
        word_end = name in ("e", "E")
        inclusive = word_end
        stop = False
        if not word_end and op == "c":
            ch = _char(lines, (row, col))
            if ch and ch not in _BLANKS:  # cw on a word changes to its end, as ce
                inclusive = word_end = stop = True
        if word_end:
            pos, ok = _end_word(lines, (row, col), count, big, stop, False)
        else:
            pos, ok = _fwd_word(lines, (row, col), count, big, op is not None)
        if pos > (row, col) and not visual and pos[1] > 0 and pos[1] >= len(lines[pos[0]]):
            pos = (pos[0], pos[1] - 1)
            inclusive = True
        return _Move(pos, inclusive=inclusive, bell=not ok and op is None)
    if name in ("b", "B"):
        pos, ok = _bck_word(lines, (row, col), count, name == "B", False)
        return _Move(pos, bell=not ok)  # run into the start: vim leaves the cursor there and beeps
    if name in ("0", "home"):
        return _Move((row, 0))
    if name == "^":
        return _Move((row, _first_nonblank(line)))
    if name in ("$", "end"):
        target = row
        if count > 1:
            if row == work.last:
                return _Move((row, col), want=_MAXCOL, bell=True)  # vim keeps aiming at line ends
            target = min(row + count - 1, work.last)
        end = len(lines[target])
        return _Move((target, end if visual else max(end - 1, 0)), inclusive=True, want=_MAXCOL)
    if name in ("G", "gg"):
        target = min(count, len(lines)) - 1 if has_count else (work.last if name == "G" else 0)
        return _Move((target, _first_nonblank(lines[target])), linewise=True)
    if name in ("f", "F", "t", "T", ";", ","):
        return _find_char(work, name, arg, count)
    if name == "%":
        if has_count:
            if count > 100:
                return None
            target = max(0, min((count * len(lines) + 99) // 100 - 1, work.last))
            return _Move((target, _first_nonblank(lines[target])), linewise=True)
        at = col
        while at < size and line[at] not in _BRACKETS:
            at += 1
        if at >= size:
            return None
        ch = line[at]
        pos = _findmatch(lines, (row, at), _PAIRS[ch] if ch in _PAIRS else _OPENING[ch])
        return _Move(pos, inclusive=True) if pos is not None else None
    return None


def _find_char(work: _Work, name: str, arg: str | None, count: int) -> _Move | None:
    if name in (";", ","):
        if work.find is None:
            return None
        kind, ch = work.find
        if name == ",":
            kind = kind.swapcase()
        again = True
    else:
        kind, ch = name, arg or ""
        work.find = (name, ch)
        again = False
    forward = kind in ("f", "t")
    till = kind in ("t", "T")
    line = work.lines[work.row]
    col = work.col
    stop = not (again and count == 1 and till)  # ; after t moves on even when right before the character
    for _ in range(count):
        while True:
            if forward:
                col += 1
                if col >= len(line):
                    return None
            else:
                if col == 0:
                    return None
                col -= 1
            if line[col] == ch and stop:
                break
            stop = True
    if till:
        col += -1 if forward else 1
    return _Move((work.row, col), inclusive=forward)


# --- Text objects ---------------------------------------------------------------------------------------

_BLOCKS = {"(": ("(", ")"), ")": ("(", ")"), "b": ("(", ")"), "[": ("[", "]"), "]": ("[", "]"),
           "{": ("{", "}"), "}": ("{", "}"), "B": ("{", "}")}

_Span = tuple[tuple[int, int], tuple[int, int], bool]  # start, end, end inclusive


def _text_object(work: _Work, name: str, count: int) -> _Span | bool | None:
    """With an operator: the span the object covers. In visual mode: True once the selection is changed to
    it. None when there is no such object here (vim beeps)."""
    include = name[0] == "a"
    obj = name[1]
    visual = work.mode in _VISUALS
    if obj in ("w", "W"):
        return _current_word(work, count, include, obj == "W", visual)
    if obj in ('"', "'"):
        return _current_quote(work, count, include, obj, visual)
    what, other = _BLOCKS[obj]
    return _current_block(work, count, include, what, other, visual)


def _current_word(work: _Work, count: int, include: bool, big: bool, visual: bool) -> _Span | bool | None:
    lines = work.lines
    cur = work.pos
    anchor = work.anchor
    inclusive = True
    include_white = False
    start_pos = cur
    if not visual or anchor == cur:
        cur = _back_in_line(lines, cur, big)
        start_pos = cur
        if (_cls(lines, cur, big) == 0) == include:
            cur, ok = _end_word(lines, cur, 1, big, True, True)
            if not ok:
                return _word_failed(work, cur)
        else:
            cur, _ = _fwd_word(lines, cur, 1, big, True)
            if cur[1] == 0:
                cur, _ = _decl(lines, cur)
            else:
                cur = (cur[0], cur[1] - 1)
            include_white = include
        if visual:
            anchor = start_pos
        count -= 1
    while count > 0:
        inclusive = True
        if visual and anchor is not None and cur < anchor:
            cur, r = _decl(lines, cur)
            if r == -1:
                return _word_failed(work, cur, anchor)
            if include != (_cls(lines, cur, big) != 0):
                cur, ok = _bck_word(lines, cur, 1, big, True)
                if not ok:
                    return _word_failed(work, cur, anchor)
            else:
                cur, ok = _bckend_word(lines, cur, 1, big, True)
                if not ok:
                    return _word_failed(work, cur, anchor)
                cur, _ = _incl(lines, cur)
        else:
            cur, r = _incl(lines, cur)
            if r == -1:
                return _word_failed(work, cur, anchor)
            if include != (_cls(lines, cur, big) == 0):
                cur, ok = _fwd_word(lines, cur, 1, big, True)
                if not ok and count > 1:
                    return _word_failed(work, cur, anchor)
                if cur[1] == 0:
                    inclusive = False
                else:
                    cur = (cur[0], cur[1] - 1)
            else:
                cur, ok = _end_word(lines, cur, 1, big, True, True)
                if not ok:
                    return _word_failed(work, cur, anchor)
        count -= 1
    if include_white and (_cls(lines, cur, big) != 0 or (cur[1] == 0 and not inclusive)):
        # No white space after the word: take the white space before it instead, but not an indent.
        if start_pos[1] > 0:
            before = _back_in_line(lines, (start_pos[0], start_pos[1] - 1), big)
            if _cls(lines, before, big) == 0 and before[1] > 0:
                if visual:
                    anchor = before
                else:
                    start_pos = before
    if visual:
        work.anchor = anchor
        work.pos = cur
        work.mode = VISUAL
        return True
    return start_pos, cur, inclusive


def _word_failed(work: _Work, cur: tuple[int, int], anchor: tuple[int, int] | None = None) -> None:
    """A word object that runs out of text: vim leaves the cursor (and a selection's other end) where it got."""
    work.pos = cur
    if work.mode in _VISUALS and anchor is not None:
        work.anchor = anchor
    return None


def _next_quote(line: str, col: int, quote: str, escape: bool) -> int:
    while True:
        if col >= len(line):
            return -1
        ch = line[col]
        if escape and ch == "\\":
            col += 1
            if col >= len(line):
                return -1
        elif ch == quote:
            return col
        col += 1


def _prev_quote(line: str, col: int, quote: str, escape: bool) -> int:
    while col > 0:
        col -= 1
        n = 0
        if escape:
            while col - n > 0 and line[col - n - 1] == "\\":
                n += 1
        if n & 1:
            col -= n
        elif line[col] == quote:
            break
    return col


def _current_quote(work: _Work, count: int, include: bool, quote: str, visual: bool) -> _Span | bool | None:
    row = work.row
    line = work.lines[row]

    def at(i: int) -> str:
        return line[i] if 0 <= i < len(line) else ""

    col_start = work.col
    col_end = 0
    vis_empty, vis_bef_curs, inside_quotes, selected_quote = True, False, False, False
    anchor = work.anchor
    if visual and anchor is not None:
        if anchor[0] != row:
            return None
        vis_bef_curs = anchor < work.pos
        vis_empty = anchor == work.pos
        if not vis_empty:
            if vis_bef_curs:
                inside_quotes = (anchor[1] > 0 and at(anchor[1] - 1) == quote and at(work.col) != ""
                                 and at(work.col + 1) == quote)
                i, col_end = anchor[1], work.col
            else:
                inside_quotes = (work.col > 0 and at(work.col - 1) == quote and at(anchor[1]) != ""
                                 and at(anchor[1] + 1) == quote)
                i, col_end = work.col, anchor[1]
            while i <= col_end:
                if at(i) == "":
                    break
                if at(i) == quote:
                    selected_quote = True
                    break
                i += 1
    if not vis_empty and at(col_start) == quote:
        if vis_bef_curs:
            col_start = _next_quote(line, col_start + 1, quote, False)
            if col_start < 0:
                return None
            col_end = _next_quote(line, col_start + 1, quote, True)
            if col_end < 0:
                col_end, col_start = col_start, work.col
        else:
            col_end = _prev_quote(line, col_start, quote, False)
            if at(col_end) != quote:
                return None
            col_start = _prev_quote(line, col_end, quote, True)
            if at(col_start) != quote:
                col_start, col_end = col_end, work.col
    elif at(col_start) == quote or not vis_empty:
        first_col = col_start
        if not vis_empty:
            first_col = (_next_quote(line, col_start, quote, False) if vis_bef_curs
                         else _prev_quote(line, col_start, quote, False))
        col_start = 0
        while True:
            col_start = _next_quote(line, col_start, quote, False)
            if col_start < 0 or col_start > first_col:
                return None
            col_end = _next_quote(line, col_start + 1, quote, True)
            if col_end < 0:
                return None
            if col_start <= first_col <= col_end:
                break
            col_start = col_end + 1
    else:
        col_start = _prev_quote(line, col_start, quote, True)
        if at(col_start) != quote:
            col_start = _next_quote(line, col_start, quote, False)
            if col_start < 0:
                return None
        col_end = _next_quote(line, col_start + 1, quote, True)
        if col_end < 0:
            return None
    if include:
        if at(col_end + 1) and at(col_end + 1) in _BLANKS:
            while at(col_end + 1) and at(col_end + 1) in _BLANKS:
                col_end += 1
        else:
            while col_start > 0 and at(col_start - 1) in _BLANKS:
                col_start -= 1
    if not include and count < 2 and (vis_empty or not inside_quotes):
        col_start += 1
    start = (row, col_start)
    if visual and anchor is not None:
        if vis_empty or (vis_bef_curs and not selected_quote
                         and (inside_quotes or (at(anchor[1]) != quote
                                                and (anchor[1] == 0 or at(anchor[1] - 1) != quote)))):
            anchor = start
    end = (row, col_end)
    inclusive = False
    if include or count > 1 or (not vis_empty and inside_quotes):
        end, r = _inc(work.lines, end)
        inclusive = r == 2
    if not visual:
        return start, end, inclusive
    if vis_empty or vis_bef_curs:
        end, _ = _dec(work.lines, end)
    else:
        if inside_quotes or (anchor is not None and not selected_quote and at(anchor[1]) != quote
                             and (at(anchor[1]) == "" or at(anchor[1] + 1) != quote)):
            end, _ = _dec(work.lines, end)
            anchor = end
        end = (row, col_start)
    work.anchor = anchor
    work.pos = end
    work.mode = VISUAL
    return True


def _current_block(work: _Work, count: int, include: bool, what: str, other: str,
                   visual: bool) -> _Span | bool | None:
    lines = work.lines
    cur = work.pos
    old_start = old_end = cur
    if not visual or work.anchor == cur:
        if what == "{":
            while _inindent(lines[cur[0]], cur[1], 1):
                cur, r = _inc(lines, cur)
                if r != 0:
                    break
        if _char(lines, cur) == what:
            cur = (cur[0], cur[1] + 1)
    elif work.anchor is not None and work.anchor < cur:
        old_start = work.anchor
        cur = work.anchor
    elif work.anchor is not None:
        old_end = work.anchor
    start_pos = cur
    pos = _findmatch(lines, cur, what)
    if pos is not None:
        while count > 0:
            count -= 1
            pos = _findmatch(lines, cur, what)
            if pos is None:
                break
            cur = start_pos = pos
    else:
        while count > 0:
            count -= 1
            pos = _find_forward(lines, cur, what)
            if pos is None:
                break
            cur = start_pos = pos
    if pos is None:
        return None
    end_pos = _findmatch(lines, cur, other)
    if end_pos is None:
        return None
    cur = end_pos
    sol = False
    while not include:
        start_pos, _ = _incl(lines, start_pos)
        sol = cur[1] == 0
        cur, _ = _decl(lines, cur)
        while _inindent(lines[cur[0]], cur[1], 1):
            sol = True
            cur, r = _decl(lines, cur)
            if r != 0:
                break
        if visual and not start_pos < old_start and not old_end < cur and start_pos != cur:
            # The selection already covers the inside of this block: take the block around it.
            cur, _ = _decl(lines, old_start)
            pos = _findmatch(lines, cur, what)
            if pos is None:
                return None
            start_pos = cur = pos
            end_pos = _findmatch(lines, cur, other)
            if end_pos is None:
                return None
            cur = end_pos
        else:
            break
    if visual:
        if sol and _char(lines, cur):
            cur, _ = _inc(lines, cur)
        work.anchor = start_pos
        work.pos = cur
        work.mode = VISUAL
        return True
    if sol:
        cur, _ = _incl(lines, cur)
        return start_pos, cur, False
    if start_pos <= cur:
        return start_pos, cur, True
    return start_pos, start_pos, False


# --- Changing the text ----------------------------------------------------------------------------------


def _charwise_end(work: _Work, end: tuple[int, int], inclusive: bool) -> int:
    """The offset just after a charwise span's end; an inclusive end at a line's end stops before its "\\n"."""
    size = len(work.lines[end[0]])
    return work.offset((end[0], min(end[1] + (1 if inclusive else 0), size)))


def _put(work: _Work, reg: _Register, forward: bool, count: int, as_lines: bool = False,
         split: bool = False) -> None:
    lines = work.lines
    if split and reg.linewise:
        line = lines[work.row]
        cut = work.col + 1 if forward and work.col < len(line) else work.col
        lines[work.row:work.row + 1] = [line[:cut], line[cut:]]
        forward = True
    if reg.linewise or as_lines:
        new = reg.text.split("\n") * count
        at = work.row + 1 if forward else work.row
        lines[at:at] = new
        work.pos = (at, _first_nonblank(lines[at]))
        return
    text = reg.text * count
    line = lines[work.row]
    col = work.col + 1 if forward and work.col < len(line) else work.col
    offset = work.offset((work.row, col))
    full = work.text()
    work.set_text(full[:offset] + text + full[offset:])
    if "\n" in text:
        work.pos = (work.row, col)
    else:
        work.pos = (work.row, col + max(len(text) - 1, 0))


def _join(work: _Work, row: int, count: int) -> None:
    """Join `count` lines from `row`, as J: leading blanks of each joined line go, one space goes between
    unless the line before ends in a space or a tab, the joined line is empty or starts with ")"."""
    lines = work.lines
    result = lines[row]
    previous = result
    col = 0
    for t in range(1, count):
        curr = lines[row + t].lstrip(_BLANKS)
        space = bool(curr) and curr[0] != ")" and bool(result) and not previous.endswith("\t") \
            and not previous.endswith(" ")
        col = len(result)
        result += (" " if space else "") + curr
        previous = curr
    lines[row:row + count] = [result]
    work.pos = (row, col)


def _shift(work: _Work, first: int, last: int, left: bool, amount: int) -> None:
    for row in range(first, last + 1):
        line = work.lines[row]
        if not line:
            continue
        body = line.lstrip(_BLANKS)
        indent = _vcol(line, len(line) - len(body))
        indent = max(0, indent - SHIFT_WIDTH * amount) if left else indent + SHIFT_WIDTH * amount
        work.lines[row] = " " * indent + body
    work.pos = (first, _first_nonblank(work.lines[first]))


def _operate(work: _Work, op: str, start: tuple[int, int], end: tuple[int, int], linewise: bool, inclusive: bool,
             parsed: _Parsed) -> None:
    """An operator over the span a motion or a text object gave, with vim's adjustments to it."""
    first, second = (start, end) if start <= end else (end, start)
    lines = work.lines
    line_count = second[0] - first[0] + 1
    if not linewise and not inclusive and second[1] == 0 and line_count > 1:
        # An exclusive span that ends at a line's start ends at the end of the line before; when it also
        # starts in an indent it becomes linewise.
        line_count -= 1
        row = second[0] - 1
        if _inindent(lines[first[0]], first[1]):
            linewise = True
            second = (row, 0)
        elif lines[row]:
            second, inclusive = (row, len(lines[row]) - 1), True
        else:
            second = (row, 0)
    empty = not linewise and not inclusive and first == second
    if op == "d" and not linewise and line_count > 1:
        rest = lines[second[0]]
        after = second[1] + (1 if inclusive and second[1] < len(rest) else 0)
        if not rest[after:].strip(_BLANKS) and _inindent(lines[first[0]], first[1]):
            linewise = True
    if op == "y":
        if linewise:
            work.register = _Register("\n".join(lines[first[0]:second[0] + 1]), True)
        else:
            full = work.text()
            high = _charwise_end(work, second, inclusive) if not empty else work.offset(first)
            work.register = _Register(full[work.offset(first):high], False)
        work.pos = first
        work.want = None
        return
    if op in ("<", ">"):
        work.mark(first)
        _shift(work, first[0], second[0], op == "<", 1)
        work.want = None
        work.last_change = _Change(parsed.keys, parsed.count)
        return
    if work.empty:
        # An empty box has nothing to delete: no undo step, the register is kept.
        if op == "c":
            work.enter_insert((0, 0), _Change(parsed.keys, parsed.count), changed=False)
            return
        work.last_change = _Change(parsed.keys, parsed.count)
        return
    if op == "d" and not linewise and not empty and line_count == 1 and not lines[first[0]]:
        work.last_change = _Change(parsed.keys, parsed.count)  # D on an empty line: nothing, as in vim
        return
    if not (linewise and op == "c"):
        work.mark(first)
    if linewise:
        work.register = _Register("\n".join(lines[first[0]:second[0] + 1]), True)
        if op == "c":
            saved = (first[0] + 1, first[1]) if second[0] > first[0] else first
            lines[first[0]:second[0] + 1] = [""]
            work.enter_insert((first[0], 0), _Change(parsed.keys, parsed.count), saved=saved)
            return
        del lines[first[0]:second[0] + 1]
        if not lines:
            lines.append("")
            work.empty = True
        row = min(first[0], len(lines) - 1)
        work.pos = (row, _first_nonblank(lines[row]))
    else:
        if not empty:
            full = work.text()
            low, high = work.offset(first), _charwise_end(work, second, inclusive)
            work.register = _Register(full[low:high], False)
            work.set_text(full[:low] + full[high:])
        if op == "c":
            work.enter_insert(first, _Change(parsed.keys, parsed.count))
            return
        work.pos = first
    work.want = None
    work.last_change = _Change(parsed.keys, parsed.count)


def _operator(work: _Work, parsed: _Parsed) -> None:
    op = parsed.op or "d"
    count = parsed.count or 1
    start = work.pos
    if parsed.name == "line":
        if count > 1 and work.row == work.last:
            return work.bell()
        row = min(work.row + count - 1, work.last)
        # dd cc >> << first put the cursor on the last line's first non-blank; yy leaves it (vim's nv_lineop)
        end = (row, work.col) if op == "y" else (row, _first_nonblank(work.lines[row]))
        _operate(work, op, start, end, True, False, parsed)
        return
    if parsed.name[0] in ("i", "a") and len(parsed.name) == 2:
        span = _text_object(work, parsed.name, count)
        if not isinstance(span, tuple):
            return work.bell()
        _operate(work, op, span[0], span[1], False, span[2], parsed)
        return
    move = _motion(work, parsed.name, parsed.arg, count, parsed.count is not None, op)
    if move is None:
        return work.bell()
    if move.bell:
        work.goto(move)
        return work.bell()
    _operate(work, op, start, move.pos, move.linewise, move.inclusive, parsed)


def _as(parsed: _Parsed, op: str, name: str) -> _Parsed:
    """A command that is an operator and a motion (x is dl), keeping its own keys for `.`."""
    return replace(parsed, op=op, name=name)


# --- Normal mode ----------------------------------------------------------------------------------------


def _normal(work: _Work, parsed: _Parsed) -> None:
    name = parsed.name
    count = parsed.count or 1
    if parsed.op is not None:
        return _operator(work, parsed)
    if name in _MOTION_NAMES:
        if name in ("k", "up") and work.row == 0:
            work.effects.append(HISTORY_PREV)
            return
        if name in ("j", "down") and work.row == work.last:
            work.effects.append(HISTORY_NEXT)
            return
        move = _motion(work, name, parsed.arg, count, parsed.count is not None, None)
        if move is None:
            return work.bell()
        work.goto(move)
        if move.bell:
            work.bell()
        return
    _NORMAL_HANDLERS[name](work, parsed)


def _cmd_operator_alias(op: str, motion: str):
    def handler(work: _Work, parsed: _Parsed) -> None:
        _operator(work, _as(parsed, op, motion))
    return handler


def _cmd_insert(command: str):
    def handler(work: _Work, parsed: _Parsed) -> None:
        row, col = work.pos
        line = work.lines[row]
        change = _Change(parsed.keys, parsed.count)
        count = parsed.count or 1
        if command == "o":
            work.mark()
            work.lines.insert(row + 1, "")
            work.enter_insert((row + 1, 0), change, count, command)
        elif command == "O":
            work.mark()
            work.lines.insert(row, "")
            work.enter_insert((row, 0), change, count, command)
        elif command == "a":
            work.enter_insert((row, col + 1 if line else 0), change, count, command, changed=False)
        elif command == "A":
            work.enter_insert((row, len(line)), change, count, command, changed=False)
        elif command == "I":
            work.enter_insert((row, _indent_len(line)), change, count, command, changed=False)
        else:
            work.enter_insert((row, col), change, count, command, changed=False)
    return handler


def _cmd_put(work: _Work, parsed: _Parsed) -> None:
    reg = work.register
    count = parsed.count or 1
    if reg is None or len(reg.text) * count > MAX_GROWTH:
        return work.bell()
    work.mark()
    _put(work, reg, parsed.name == "p", count)
    work.want = None
    work.last_change = _Change(parsed.keys, parsed.count)


def _cmd_join(work: _Work, parsed: _Parsed) -> None:
    count = parsed.count if parsed.count is not None and parsed.count > 1 else 2
    if work.row + count - 1 > work.last:
        if count <= 2:
            return work.bell()
        count = work.last - work.row + 1
    work.mark()
    _join(work, work.row, count)
    work.want = None
    work.last_change = _Change(parsed.keys, parsed.count)


def _cmd_tilde(work: _Work, parsed: _Parsed) -> None:
    line = work.lines[work.row]
    if not line:
        return work.bell()
    end = min(work.col + (parsed.count or 1), len(line))
    work.mark()
    work.lines[work.row] = line[:work.col] + "".join(_swapcase(ch) for ch in line[work.col:end]) + line[end:]
    work.col = min(end, len(line) - 1)
    work.want = None
    work.last_change = _Change(parsed.keys, parsed.count)


def _cmd_replace(work: _Work, parsed: _Parsed) -> None:
    line = work.lines[work.row]
    count = parsed.count or 1
    if work.col + count > len(line):
        return work.bell()
    work.mark()
    work.lines[work.row] = line[:work.col] + (parsed.arg or "") * count + line[work.col + count:]
    work.col += count - 1
    work.want = None
    work.last_change = _Change(parsed.keys, parsed.count)


def _undo_cursor(before: list[str], now: list[str], saved: tuple[int, int]) -> tuple[int, int]:
    """Where vim puts the cursor after undoing a change: where it was when the change began when that is on
    the lines the undo brings back, else on the first of them, at its first non-blank."""
    if before == now:
        return saved
    top = 0
    while top < len(before) and top < len(now) and before[top] == now[top]:
        top += 1
    bottom = 0
    while (bottom < len(before) - top and bottom < len(now) - top
           and before[len(before) - 1 - bottom] == now[len(now) - 1 - bottom]):
        bottom += 1
    size = len(before) - top - bottom
    grown = len(now) - len(before)
    slid = saved[0] + 1
    if 0 <= slid < top and before[slid + size:] == now[slid + size + grown:]:
        top = slid  # among equal lines the change may have been higher up, where the cursor was
    row = saved[0] if top - 1 <= saved[0] <= top + size else top
    if saved[0] + 1 == row and row >= 1:
        row -= 1
    if row >= len(before):
        return len(before) - 1, 0
    return row, saved[1] if row == saved[0] else _first_nonblank(before[row])


def _cmd_undo(work: _Work, parsed: _Parsed) -> None:
    if not work.undo:
        return work.bell()
    for _ in range(parsed.count or 1):
        if not work.undo:
            work.effects.append(BELL)
            break
        step = work.undo.pop()
        before = step.text.split("\n")
        work.pos = _undo_cursor(before, work.lines, (step.row, step.col))
        work.lines = before
    work.undo_done = True
    work.want = None


def _cmd_visual(mode: str):
    def handler(work: _Work, parsed: _Parsed) -> None:
        work.anchor = work.pos
        work.mode = mode
        count = parsed.count
        if count is None:
            return
        size = work.last_visual
        if size is None:
            # With a count and no visual operator before: that many characters or lines.
            if count > 1:
                if mode == VISUAL:
                    line = work.lines[work.row]
                    work.col = min(work.col + count - 1, len(line))
                    work.want = None
                else:
                    work.row = min(work.row + count - 1, work.last)
            return
        # With a count after a visual operator: as much text as it worked on, times the count (vim's resel).
        work.mode = size.mode
        if size.mode != VISUAL or size.lines > 1:
            work.row = min(work.row + size.lines * count - 1, work.last)
        if size.mode == VISUAL:
            if size.vcol == _MAXCOL:
                want = _MAXCOL
            elif size.lines <= 1:
                want = _vcol(work.lines[work.anchor[0]], work.anchor[1]) + size.vcol * count - 1
            else:
                want = size.vcol
            work.col = _coladvance(work.lines[work.row], want, True)
        if size.vcol == _MAXCOL:
            work.want = _MAXCOL
            work.col = len(work.lines[work.row])
        else:
            work.want = None
    return handler


def _apply_typed(work: _Work, typed: _Typed) -> None:
    full = work.text()
    offset = work.offset()
    low = max(0, offset - typed.before)
    high = min(len(full), offset + typed.after)
    work.set_text(full[:low] + typed.text + full[high:])
    work.set_offset(low + len(typed.text))


def _diff(start: Buffer, now: Buffer) -> _Typed:
    """What was typed since `start`, around the point where typing began. The cursor at the end is taken as
    the end of the typed text when that fits, so a backspace across an equal character is told apart."""
    old, new = start.text, now.text
    point = min(start.cursor, len(old))
    end = min(max(now.cursor, 0), len(new))
    tail = len(new) - end
    if len(old) - tail >= point and old.endswith(new[end:]):
        prefix = 0
        limit = min(point, end)
        while prefix < limit and old[prefix] == new[prefix]:
            prefix += 1
        return _Typed(point - prefix, len(old) - tail - point, new[prefix:end])
    prefix = 0
    limit = min(point, len(new))
    while prefix < limit and old[prefix] == new[prefix]:
        prefix += 1
    suffix = 0
    limit = min(len(old) - point, len(new) - prefix)
    while suffix < limit and old[len(old) - 1 - suffix] == new[len(new) - 1 - suffix]:
        suffix += 1
    return _Typed(point - prefix, len(old) - suffix - point, new[prefix:len(new) - suffix])


def _leave_insert(work: _Work) -> None:
    """Escape in insert mode: one undo step for the whole insertion, the typed text kept for `.` and repeated
    for a count, the cursor one left, normal mode."""
    insert = work.insert or _Insert(None, None, _Change(("i",), None))
    typed = None
    if insert.start is not None:
        typed = _diff(insert.start, Buffer(work.text(), work.offset()))
        if typed.text or typed.before or typed.after:
            work.empty = False
        extra = insert.count - 1
        if extra > 0 and (len(typed.text) + 1) * extra <= MAX_GROWTH:
            for _ in range(extra):
                if insert.command in ("o", "O"):
                    work.lines.insert(work.row + 1, "")
                    work.pos = (work.row + 1, 0)
                _apply_typed(work, typed)
    if work.col > 0:
        work.col -= 1
    work.mode = NORMAL
    work.insert = None
    work.want = None
    if insert.undo is not None and (work.text() != insert.undo.text or insert.changed):
        work.undo.append(insert.undo)
    work.undo_done = True
    if insert.change is not None:
        work.last_change = replace(insert.change, typed=typed)


def _cmd_repeat(work: _Work, parsed: _Parsed) -> None:
    change = work.last_change
    if change is None:
        return work.bell()
    if change.visual is not None:
        _replay_visual(work, change)
    else:
        count = parsed.count if parsed.count is not None else change.count
        again = _parse((tuple(str(count)) if count else ()) + change.keys, False)
        if not isinstance(again, _Parsed):
            return work.bell()
        _normal(work, again)
    if work.mode == INSERT and BELL not in work.effects and work.insert is not None:
        work.insert = replace(work.insert, start=Buffer(work.text(), work.offset()))
        if change.typed is not None:
            _apply_typed(work, change.typed)
        _leave_insert(work)


def _replay_visual(work: _Work, change: _Change) -> None:
    """`.` after a visual operator: the same operator on as much text from the cursor (vim's redo_VIsual)."""
    size = change.visual
    assert size is not None
    start = work.pos
    row = min(work.row + size.lines - 1, work.last)
    col = work.col
    want = work.want
    if size.vcol == _MAXCOL or size.mode == VISUAL:
        if size.mode == VISUAL:
            if size.vcol == _MAXCOL:
                want = _MAXCOL
            elif size.lines <= 1:
                want = _cursor_vcol(work) + size.vcol - 1
            else:
                want = size.vcol
        else:
            want = _MAXCOL
        col = _coladvance(work.lines[row], want, False)
    work.anchor = start
    work.pos = (row, col)
    work.mode = size.mode
    work.want = want
    work.vrec = size
    name = change.keys[0]
    arg = _char_arg(change.keys[1]) if name == "r" and len(change.keys) > 1 else None
    _visual(work, _Parsed(change.count, None, name, arg, change.keys))


_NORMAL_HANDLERS = {
    "x": _cmd_operator_alias("d", "l"),
    "delete": _cmd_operator_alias("d", "l"),
    "X": _cmd_operator_alias("d", "h"),
    "D": _cmd_operator_alias("d", "$"),
    "C": _cmd_operator_alias("c", "$"),
    "s": _cmd_operator_alias("c", "l"),
    "S": _cmd_operator_alias("c", "line"),
    "Y": _cmd_operator_alias("y", "line"),
    "p": _cmd_put,
    "P": _cmd_put,
    "J": _cmd_join,
    "~": _cmd_tilde,
    "r": _cmd_replace,
    "u": _cmd_undo,
    ".": _cmd_repeat,
    "i": _cmd_insert("i"),
    "a": _cmd_insert("a"),
    "I": _cmd_insert("I"),
    "A": _cmd_insert("A"),
    "o": _cmd_insert("o"),
    "O": _cmd_insert("O"),
    "v": _cmd_visual(VISUAL),
    "V": _cmd_visual(VISUAL_LINE),
}


# --- Visual mode ----------------------------------------------------------------------------------------


def _visual(work: _Work, parsed: _Parsed) -> None:
    name = parsed.name
    count = parsed.count or 1
    if name in _MOTION_NAMES:
        move = _motion(work, name, parsed.arg, count, parsed.count is not None, None)
        if move is None:
            return work.bell()
        work.goto(move)
        if move.bell:
            work.bell()
        return
    if len(name) == 2 and name[0] in ("i", "a"):
        if _text_object(work, name, count) is not True:
            work.bell()
        return
    if name in ("v", "V"):
        mode = VISUAL if name == "v" else VISUAL_LINE
        if work.mode == mode:
            work.leave_visual()
        else:
            work.mode = mode
        return
    if name in ("o", "O"):
        assert work.anchor is not None
        work.anchor, work.pos = work.pos, work.anchor
        work.want = None
        return
    if name in ("p", "P"):
        return _visual_put(work, parsed)
    op, linewise = _VISUAL_OPS[name]
    _visual_operate(work, op, linewise, parsed)


def _visual_size(work: _Work, mode: str, first: tuple[int, int], second: tuple[int, int]) -> _Visual:
    lines = second[0] - first[0] + 1
    if work.want == _MAXCOL:
        return _Visual(mode, lines, _MAXCOL)
    end = _end_vcol(work.lines[second[0]], second[1])
    if lines <= 1:
        return _Visual(mode, lines, end - _vcol(work.lines[first[0]], first[1]) + 1)
    return _Visual(mode, lines, end)


def _visual_operate(work: _Work, op: str, linewise: bool, parsed: _Parsed) -> None:
    assert work.anchor is not None
    mode = VISUAL_LINE if linewise else work.mode
    first, second = sorted((work.anchor, work.pos))
    size = work.vrec or _visual_size(work, mode, first, second)
    if work.vrec is None:
        work.last_visual = size
    work.vrec = None
    count = parsed.count or 1
    lines = work.lines
    full = work.text()
    low = high = 0
    # Where the cursor goes: the start of the selection; linewise, column 0 of the anchor's line unless the
    # cursor is on a line above it, then the cursor itself (vim's oap->start).
    start = first
    if mode == VISUAL_LINE:
        start = (work.anchor[0], 0) if work.anchor[0] <= work.row else work.pos
        first = (first[0], 0)
    else:
        low, high = work.offset(first), min(work.offset(second) + 1, len(full))
    work.leave_visual()
    work.want = None
    change = _Change(parsed.keys, parsed.count, visual=size)
    if work.empty and op in ("d", "c"):
        work.pos = first
        if op == "c":
            work.enter_insert(first, change, changed=False)
        else:
            work.last_change = change
        return
    if op == "y":
        if mode == VISUAL_LINE:
            work.register = _Register("\n".join(lines[first[0]:second[0] + 1]), True)
        else:
            work.register = _Register(full[low:high], False)
        work.pos = start
        return
    if op == "J":
        rows = max(second[0] - first[0] + 1, 2)
        if first[0] + rows - 1 > work.last:
            work.pos = start
            return work.bell()
        work.mark(start)
        _join(work, first[0], rows)
    elif op in ("<", ">"):
        work.mark(start)
        _shift(work, first[0], second[0], op == "<", count)
    elif op in ("~", "u", "U", "r"):
        work.mark(start)
        if mode == VISUAL_LINE:
            low, high = work.offset((first[0], 0)), work.offset((second[0], len(lines[second[0]])))
        if op == "r":
            middle = "".join(ch if ch == "\n" else (parsed.arg or ch) for ch in full[low:high])
        else:
            convert = {"~": _swapcase, "u": _lower, "U": _upper}[op]
            middle = "".join(convert(ch) for ch in full[low:high])
        work.set_text(full[:low] + middle + full[high:])
        work.pos = first if op == "r" else start
    elif mode == VISUAL_LINE:
        work.mark((first[0] + 1, first[1]) if op == "c" and second[0] > first[0] else first)
        work.register = _Register("\n".join(lines[first[0]:second[0] + 1]), True)
        if op == "c":
            lines[first[0]:second[0] + 1] = [""]
            work.enter_insert((first[0], 0), change)
            return
        del lines[first[0]:second[0] + 1]
        if not lines:
            lines.append("")
            work.empty = True
        row = min(first[0], len(lines) - 1)
        work.pos = (row, _first_nonblank(lines[row]))
    else:
        work.mark(first)
        if high > low:
            work.register = _Register(full[low:high], False)
        work.set_text(full[:low] + full[high:])
        if op == "c":
            work.enter_insert(first, change)
            return
        work.pos = first
    work.last_change = change


def _visual_put(work: _Work, parsed: _Parsed) -> None:
    """p and P in visual mode: the selection is replaced by the register. After p the register holds what
    was selected; after P it keeps what it had."""
    reg = work.register
    count = parsed.count or 1
    if reg is None or len(reg.text) * count > MAX_GROWTH:
        return work.bell()
    assert work.anchor is not None
    mode = work.mode
    first, second = sorted((work.anchor, work.pos))
    size = work.last_visual = _visual_size(work, mode, first, second)
    lines = work.lines
    was_empty = work.empty
    emptied = False
    work.leave_visual()
    work.want = None
    if mode == VISUAL_LINE:
        start = (first[0], 0)
        work.mark(start)
        deleted = _Register("\n".join(lines[first[0]:second[0] + 1]), True)
        del lines[first[0]:second[0] + 1]
        if not lines:
            lines.append("")
            emptied = True
        row = min(first[0], len(lines) - 1)
        work.pos = (row, _first_nonblank(lines[row]))
        forward = work.row < start[0]
    else:
        start = first
        work.mark(start)
        full = work.text()
        low, high = work.offset(first), min(work.offset(second) + 1, len(full))
        deleted = _Register(full[low:high], False)
        work.set_text(full[:low] + full[high:])
        work.pos = first
        work.clamp()
        forward = work.col < start[1]
    _put(work, reg, forward, count, as_lines=mode == VISUAL_LINE, split=mode == VISUAL and reg.linewise)
    if parsed.name == "p" and not was_empty:  # an empty box had nothing to delete
        work.register = deleted
    work.last_change = _Change(("d",), None, visual=size)  # vim's `.` repeats the delete that p made
    if emptied and len(work.lines) > 1 and work.lines[-1] == "":
        work.lines.pop()
        if work.row > work.last:
            work.row = work.last
            work.col = max(len(work.lines[work.row]) - 1, 0)

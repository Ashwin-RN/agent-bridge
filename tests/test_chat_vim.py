"""abc's vim keys for the prompt box: the engine's own surface. Keys that are not vim's, Escape and Enter, the
effects for the screen (history and bell), the label, the selection and what is pending, `start` and `reset`, and
buffers no user would type. What vim itself does with each key is checked against tables taken from vim 9 in
`test_chat_vim_motions.py`, `test_chat_vim_operators.py` and `test_chat_vim_edits.py`, which use the helpers here.

A case is written as the box's text with `|` at the cursor, and its keys with `<esc>`, `<bs>`, `<cr>`, `<del>`,
`<tab>`, `<home>`, `<end>`, `<left>`, `<right>`, `<up>` and `<down>` for the named keys. A key the engine leaves
to the box in insert mode is typed into the text here as the box would type it. No test needs vim.
"""

from __future__ import annotations

import re

import pytest

from agent_bridge.chat.vim import (
    BELL,
    HISTORY_NEXT,
    HISTORY_PREV,
    INSERT,
    KEY_NAMES,
    LABEL_INSERT,
    LABEL_NORMAL,
    LABEL_VISUAL,
    LABEL_VISUAL_LINE,
    MAX_COUNT,
    MAX_GROWTH,
    NORMAL,
    VISUAL,
    VISUAL_LINE,
    Buffer,
    State,
    press,
    reset,
    start,
)

_NAMES = {"esc": "escape", "bs": "backspace", "cr": "enter", "del": "delete", "tab": "tab", "home": "home",
          "end": "end", "left": "left", "right": "right", "up": "up", "down": "down"}


def keys_of(keys: str) -> list[str]:
    """The key names of a case's keys."""
    return [_NAMES[m.group(1)] if m.group(1) else m.group(2) for m in re.finditer(r"<(\w+)>|(.)", keys, re.S)]


def buffer_of(shown: str) -> Buffer:
    return Buffer(shown.replace("|", "", 1), shown.index("|"))


def shown(buffer: Buffer) -> str:
    return buffer.text[:buffer.cursor] + "|" + buffer.text[buffer.cursor:]


def typed(buffer: Buffer, key: str) -> Buffer:
    """What the box does with a key the engine leaves to it in insert mode."""
    text, cursor = buffer.text, buffer.cursor
    if key == "backspace":
        return Buffer(text[:cursor - 1] + text[cursor:], cursor - 1) if cursor else buffer
    if key == "enter":
        key = "\n"
    if len(key) == 1:
        return Buffer(text[:cursor] + key + text[cursor:], cursor + 1)
    return buffer


def drive(before: str, keys: str, insert: bool = False, state: State | None = None) -> tuple[Buffer, State, list]:
    """Press the keys of a case, from normal mode unless `insert`; the effects of every key in order."""
    buffer = buffer_of(before)
    if state is None:
        state = start(insert=insert, buffer=buffer)
    effects: list[str] = []
    for key in keys_of(keys):
        result = press(buffer, state, key)
        state = result.state
        effects.extend(result.effects)
        if result.handled:
            buffer = result.buffer
        elif state.mode == INSERT:
            buffer = typed(buffer, key)
    return buffer, state, effects


def register(state: State) -> str:
    """The unnamed register as vim's getreg() shows it: a linewise one ends in a newline."""
    reg = state.register
    return "" if reg is None else reg.text + ("\n" if reg.linewise else "")


def cases(table: list[tuple[str, str, str, str]]) -> list:
    return [pytest.param(*row, id=f"{row[0]!r} {row[1]}") for row in table]


def check(before: str, keys: str, after: str, reg: str) -> None:
    """A vim table row: the text and cursor after the keys, the register, and back in normal mode."""
    buffer, state, _ = drive(before, keys)
    assert (shown(buffer), register(state), state.mode) == (after, reg, NORMAL)


# Keys that are not vim's

FOREIGN = ["ctrl+c", "ctrl+r", "shift+tab", "alt+m", "f1", "pageup", "", "ab", "escape2"]


@pytest.mark.parametrize("keys", ["", "v", "d"], ids=["normal", "visual", "operator pending"])
@pytest.mark.parametrize("key", FOREIGN)
def test_a_key_that_is_not_vims_is_the_boxes_and_changes_nothing(keys: str, key: str) -> None:
    buffer, state, _ = drive("ab|c", keys)
    result = press(buffer, state, key)
    assert result.handled is False
    assert result.state is state
    assert result.buffer is buffer
    assert result.effects == ()


@pytest.mark.parametrize("key", FOREIGN + ["a", "enter", "backspace", "delete", "left", "up", "tab", "home"])
def test_in_insert_mode_every_key_but_escape_is_the_boxes(key: str) -> None:
    buffer = Buffer("abc", 1)
    result = press(buffer, start(), key)
    assert result.handled is False
    assert result.buffer is buffer
    assert result.state.mode == INSERT
    assert result.effects == ()


@pytest.mark.parametrize("key", ["escape", "ctrl+[", "\x1b"])
def test_escape_and_its_other_names_end_an_insertion(key: str) -> None:
    buffer, state, _ = drive("ab|c", "xy", insert=True)
    result = press(buffer, state, key)
    assert result.handled is True
    assert (shown(result.buffer), result.state.mode) == ("abx|yc", NORMAL)


def test_an_insertion_is_one_undo_step_and_the_text_dot_repeats() -> None:
    buffer, state, _ = drive("ab|c", "xyz<esc>", insert=True)
    assert shown(buffer) == "abxy|zc"
    after_dot, _, _ = drive(shown(buffer), ".", state=state)
    assert shown(after_dot) == "abxyxy|zzc"
    undone, _, effects = drive(shown(buffer), "u", state=state)
    assert (undone.text, effects) == ("abc", [])


def test_tab_and_the_control_characters_take_the_names_of_their_keys() -> None:
    buffer = Buffer("abc", 1)
    tab = press(buffer, start(insert=False), "\t")
    assert (tab.handled, tab.effects, tab.buffer) == (True, (BELL,), buffer)
    for key in ("\n", "\r"):
        assert press(buffer, start(insert=False), key).handled is False
    replaced, _, _ = drive("ab|cd", "r\t")
    assert shown(replaced) == "ab|\td"  # vim with noexpandtab: r<Tab> puts a real tab


# Escape and Enter

def test_escape_with_nothing_pending_is_the_screens() -> None:
    buffer, state, _ = drive("ab|c", "")
    result = press(buffer, state, "escape")
    assert (result.handled, result.state, result.buffer, result.effects) == (False, state, buffer, ())


@pytest.mark.parametrize("keys", ["2", "d", "2d3", "di", "f", "r", "g", "y"])
def test_escape_cancels_a_half_typed_command(keys: str) -> None:
    buffer, state, _ = drive("ab|c def", keys)
    assert state.pending
    result = press(buffer, state, "escape")
    assert result.handled is True
    assert BELL not in result.effects
    assert (shown(result.buffer), result.state.pending, result.state.label) == ("ab|c def", False, LABEL_NORMAL)
    after, _, _ = drive(shown(result.buffer), "x", state=result.state)
    assert shown(after) == "ab| def"  # the count and the operator are gone


@pytest.mark.parametrize("keys", ["v", "vl", "V", "Vj", "v2"])
def test_escape_leaves_a_visual_mode_without_touching_the_text(keys: str) -> None:
    buffer, state, _ = drive("ab|c\ndef", keys)
    result = press(buffer, state, "escape")
    assert result.handled is True
    assert (result.buffer.text, result.state.mode, result.state.selection) == ("abc\ndef", NORMAL, None)
    assert not result.state.pending


@pytest.mark.parametrize("keys", ["", "2", "2d", "di", "f"])
def test_enter_is_always_the_screens_and_first_drops_a_half_typed_command(keys: str) -> None:
    buffer, state, _ = drive("ab|c", keys)
    result = press(buffer, state, "enter")
    assert (result.handled, result.buffer, result.effects) == (False, buffer, ())
    assert (result.state.label, result.state.pending) == (LABEL_NORMAL, False)


def test_enter_in_a_visual_mode_keeps_the_selection() -> None:
    buffer, state, _ = drive("ab|c def", "vl")
    result = press(buffer, state, "enter")
    assert result.handled is False
    assert (result.state.mode, result.state.selection) == (VISUAL, (2, 4))


# Effects for the screen

@pytest.mark.parametrize(("before", "keys", "effect"), [
    ("ab|c\ndef", "k", HISTORY_PREV), ("ab|c\ndef", "<up>", HISTORY_PREV), ("abc\nd|ef", "j", HISTORY_NEXT),
    ("abc\nd|ef", "<down>", HISTORY_NEXT), ("a|bc", "k", HISTORY_PREV), ("a|bc", "j", HISTORY_NEXT),
    ("|", "k", HISTORY_PREV), ("|", "<down>", HISTORY_NEXT), ("ab|c\ndef", "3k", HISTORY_PREV),
])
def test_k_on_the_first_line_and_j_on_the_last_ask_the_screen_for_history(before: str, keys: str,
                                                                            effect: str) -> None:
    buffer, state, effects = drive(before, keys)
    assert effects == [effect]
    assert (shown(buffer), state.pending) == (before, False)


@pytest.mark.parametrize(("before", "keys"), [("ab|c\ndef", "j"), ("abc\nd|ef", "k"), ("abc\nd|ef\nghi", "<up>")])
def test_k_and_j_that_can_move_just_move(before: str, keys: str) -> None:
    buffer, _, effects = drive(before, keys)
    assert effects == []
    assert shown(buffer) != before


@pytest.mark.parametrize(("before", "keys"), [("ab|c\ndef", "dk"), ("abc\nd|ef", "dj"), ("ab|c\ndef", "vk"),
                                              ("abc\nd|ef", "Vj"), ("ab|c", "yk")])
def test_an_operator_or_a_visual_mode_at_the_edge_rings_the_bell_not_history(before: str, keys: str) -> None:
    buffer, state, effects = drive(before, keys)
    assert effects == [BELL]
    assert buffer.text == before.replace("|", "")
    assert not state.keys


@pytest.mark.parametrize(("before", "keys"), [
    ("|abc", "h"), ("ab|c", "l"), ("|abc", "p"), ("ab|c", "u"), ("ab|c", "dQ"), ("ab|c", "Q"),
    ("ab|c", "fz"), ("ab|c", "<tab>"), ("ab|c", "di("), ("ab|c", "%"), ("ab|c", "g!"), ("ab|c", "."),
])
def test_a_refused_key_rings_the_bell_and_changes_nothing(before: str, keys: str) -> None:
    buffer, state, effects = drive(before, keys)
    assert effects == [BELL]
    assert (shown(buffer), state.pending, state.mode) == (before, False, NORMAL)


@pytest.mark.parametrize("keys", ["p", "P", "<tab>"])
def test_a_refused_key_in_a_visual_mode_keeps_the_selection(keys: str) -> None:
    buffer, state, effects = drive("ab|c def", "vl" + keys)  # the register is empty: p has nothing to put
    assert effects == [BELL]
    assert (shown(buffer), state.mode, state.selection) == ("abc| def", VISUAL, (2, 4))


# The label, what is pending and the selection

@pytest.mark.parametrize(("insert", "keys", "label"), [
    (True, "", LABEL_INSERT), (False, "", LABEL_NORMAL), (False, "2d", LABEL_NORMAL + " 2d"),
    (False, "d2", LABEL_NORMAL + " d2"), (False, "ci", LABEL_NORMAL + " ci"), (False, "g", LABEL_NORMAL + " g"),
    (False, "v", LABEL_VISUAL), (False, "V", LABEL_VISUAL_LINE), (False, "v2", LABEL_VISUAL + " 2"),
    (False, "Vi", LABEL_VISUAL_LINE + " i"), (False, "i", LABEL_INSERT), (False, "dw", LABEL_NORMAL),
])
def test_the_label_names_the_mode_and_the_keys_typed_so_far(insert: bool, keys: str, label: str) -> None:
    _, state, _ = drive("abc |def", keys, insert=insert)
    assert state.label == label


@pytest.mark.parametrize(("keys", "pending", "mode"), [
    ("", False, NORMAL), ("2", True, NORMAL), ("d", True, NORMAL), ("d2", True, NORMAL), ("g", True, NORMAL),
    ("f", True, NORMAL), ("t", True, NORMAL), ("r", True, NORMAL), ("di", True, NORMAL), ("ya", True, NORMAL),
    ("v", True, VISUAL), ("V", True, VISUAL_LINE), ("dw", False, NORMAL), ("gg", False, NORMAL),
    ("fd", False, NORMAL), ("x", False, NORMAL), ("vd", False, NORMAL), ("i", False, INSERT),
])
def test_pending_is_true_while_a_command_or_a_selection_is_under_way(keys: str, pending: bool, mode: str) -> None:
    _, state, _ = drive("abc |def", keys)
    assert (state.pending, state.mode) == (pending, mode)


@pytest.mark.parametrize(("before", "keys", "selection"), [
    ("abc |def", "", None), ("abc |def", "v", (4, 5)), ("abc |def", "vl", (4, 6)), ("abc |def", "vh", (3, 5)),
    ("a|bc\ndef", "v$", (1, 4)), ("a|bc\ndef", "vj", (1, 6)), ("abc\nd|ef\nghi", "V", (4, 8)),
    ("abc\nd|ef", "V", (4, 7)), ("abc\nd|ef\nghi", "Vk", (0, 8)), ("abc\nd|ef\nghi", "Vj", (4, 11)),
    ("ab|c", "vlo", (2, 3)), ("|", "v", (0, 0)), ("|", "V", (0, 0)), ("abc\n|\ndef", "v", (4, 5)),
])
def test_the_selection_is_what_the_visual_mode_covers(before: str, keys: str, selection: tuple | None) -> None:
    _, state, _ = drive(before, keys)
    assert state.selection == selection


# start and reset

def test_start_gives_insert_or_normal_mode_with_nothing_pending() -> None:
    for insert, mode in ((True, INSERT), (False, NORMAL)):
        state = start(insert=insert)
        assert (state.mode, state.pending, state.selection) == (mode, False, None)


@pytest.mark.parametrize("given", [True, False], ids=["buffer given", "buffer taken at the first key"])
def test_the_first_insertion_can_be_undone(given: bool) -> None:
    box = Buffer("abc", 3)
    state = start(insert=True, buffer=box if given else None)
    result = press(box, state, "x")
    assert result.handled is False
    buffer, state, _ = drive("abcx|", "<esc>u", state=result.state)
    assert shown(buffer) == "ab|c"


def test_reset_keeps_the_register_and_the_last_change() -> None:
    _, state, _ = drive("|abc def", "ywdw")
    state = reset(state, insert=False)
    put, _, _ = drive("|xy", "P", state=state)
    assert put.text == "abc xy"
    repeated, _, _ = drive("|one two", ".", state=state)
    assert repeated.text == "two"


def test_reset_drops_the_undo_history_and_anything_pending() -> None:
    _, state, _ = drive("ab|c", "x2d")
    state = reset(state, insert=False)
    assert (state.pending, state.label) == (False, LABEL_NORMAL)
    buffer, state, effects = drive("a|b", "u", state=state)
    assert (shown(buffer), effects) == ("a|b", [BELL])


def test_reset_into_insert_mode_takes_the_box_it_is_given_as_the_start_of_the_insertion() -> None:
    _, state, _ = drive("ab|c", "vl")
    state = reset(state, insert=True, buffer=Buffer("hello", 5))
    assert (state.mode, state.selection, state.pending) == (INSERT, None, False)
    buffer, state, _ = drive("hello|", "!<esc>u", state=state)
    assert shown(buffer) == "hell|o"


# Buffers and states no user would type

@pytest.mark.parametrize(("cursor", "after"), [(99, "a|b"), (-7, "|bc"), (3, "a|b")])
def test_a_cursor_out_of_range_is_clamped(cursor: int, after: str) -> None:
    result = press(Buffer("abc", cursor), start(insert=False), "x")
    assert shown(result.buffer) == after


def test_a_cursor_before_the_start_is_taken_as_the_start() -> None:
    result = press(Buffer("abcdef", -1), start(insert=False), "x")
    assert shown(result.buffer) == "|bcdef"


def test_a_huge_count_is_capped() -> None:
    _, state, _ = drive("|abc", "9999999999")
    assert state.label == LABEL_NORMAL + " 9999999999"
    buffer, _, _ = drive("|abc", "9999999999x")
    assert shown(buffer) == "|"
    buffer, _, _ = drive("|abc\ndef", "9999999999j")
    assert shown(buffer) == "abc\n|def"
    assert MAX_COUNT < 9999999999


def test_a_count_past_the_limit_counts_as_the_limit() -> None:
    buffer, _, _ = drive("|", "9999999999ix<esc>")
    assert buffer.text == "x" * MAX_COUNT


def test_a_put_that_would_grow_the_box_past_the_limit_is_refused() -> None:
    line = "x" * 20
    buffer, _, effects = drive("|" + line, f"yy{MAX_COUNT}p")
    assert (buffer.text, effects) == (line, [BELL])
    buffer, _, effects = drive("|" + line, "yl9999p")
    assert (len(buffer.text), effects) == (20 + 9999, [])


def test_a_counted_insertion_that_would_grow_the_box_past_the_limit_is_typed_once() -> None:
    typed_text = "y" * 20
    buffer, _, _ = drive("|", f"{MAX_COUNT}i{typed_text}<esc>")
    assert buffer.text == typed_text
    assert 20 * MAX_COUNT > MAX_GROWTH
    buffer, _, _ = drive("|", "999ia<esc>")
    assert buffer.text == "a" * 999


@pytest.mark.parametrize("text", ["", "\n", "\n\n", "   ", "\t", "é", "a\r\nb", "\x00", "🙂x", "é\n",
                                  "((\n\"'", "  x\n\n  "])
@pytest.mark.parametrize("prefix", ["", "v", "V", "d", "c", "y", "2", "g", ">"])
def test_every_key_on_an_odd_buffer_leaves_a_buffer_and_a_state_that_make_sense(text: str, prefix: str) -> None:
    keys = [chr(c) for c in range(32, 127)] + sorted(KEY_NAMES)
    for cursor in {0, len(text)}:
        base, state, _ = drive(text[:cursor] + "|" + text[cursor:], prefix)
        for key in keys:
            result = press(base, state, key)
            buffer, after = result.buffer, result.state
            assert 0 <= buffer.cursor <= len(buffer.text)
            assert after.mode in (INSERT, NORMAL, VISUAL, VISUAL_LINE)
            if after.selection is not None:
                low, high = after.selection
                assert 0 <= low <= high <= len(buffer.text)
            if result.handled and after.mode == NORMAL and buffer.text:
                line_end = buffer.text.find("\n", buffer.cursor)
                at_end = buffer.cursor == (len(buffer.text) if line_end < 0 else line_end)
                line_start = buffer.text.rfind("\n", 0, buffer.cursor) + 1
                assert not at_end or buffer.cursor == line_start  # normal mode sits on a character


def test_a_long_line_is_handled_whole() -> None:
    line = "word " * 20_000
    buffer, _, _ = drive("|" + line, "$")
    assert buffer.cursor == len(line) - 1
    buffer, _, _ = drive("|" + line, "99999w")
    assert buffer.cursor == len(line) - 1
    buffer, _, _ = drive("|" + line, "dw.")
    assert buffer.text == line[10:]


def test_a_visual_state_whose_other_end_is_off_the_text_drops_the_selection() -> None:
    _, visual, _ = drive("abc|def\nghi", "vjl")
    result = press(Buffer("a", 0), visual, "0")
    assert (result.handled, result.state.mode, result.state.selection) == (True, NORMAL, None)


def test_a_state_kept_from_another_text_does_not_break_the_engine() -> None:
    _, visual, _ = drive("abc|def\nghi", "vjl")
    _, undo, _ = drive("abc|def\nghi", "xx")
    for state in (visual, undo):
        for key in ("d", "u", ".", "p", "o", "escape", "j", "y"):
            result = press(Buffer("a", 0), state, key)
            assert 0 <= result.buffer.cursor <= len(result.buffer.text)
            if result.state.selection is not None:
                assert result.state.selection[1] <= len(result.buffer.text)

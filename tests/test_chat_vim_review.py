"""abc's vim keys for the prompt box: what two reviews found by running the engine. Counts of any size and texts of
any size take no time and grow the box no further than its limits, a state kept from another text is never
trusted, a control character is no text, a counted `u` that runs out rings no bell, and what `.` repeats after a
move in insert mode is only what was typed since. The helpers are in `test_chat_vim.py`; the box here also moves
its cursor for the arrows, Home and End, and a step may be a change made outside the engine (a paste, a click).
"""

from __future__ import annotations

import time
from collections.abc import Callable

import pytest
from test_chat_vim import buffer_of, keys_of, register, shown, typed

from agent_bridge.chat.vim import (
    BELL,
    INSERT,
    LABEL_NORMAL,
    LABEL_VISUAL,
    MAX_COUNT,
    MAX_COUNT_DIGITS,
    MAX_GROWTH,
    NORMAL,
    UNDO_SIZE,
    VISUAL,
    VISUAL_LINE,
    Buffer,
    State,
    press,
    start,
)

SLOW = 1.0  # seconds: no press may take this long, even on a loaded machine (each takes a few milliseconds)

Step = str | Callable[[Buffer], Buffer]


def box(buffer: Buffer, key: str) -> Buffer:
    """What the box does with a key the engine leaves to it in insert mode, moves included."""
    text, cursor = buffer.text, buffer.cursor
    if key == "left":
        return Buffer(text, max(cursor - 1, 0))
    if key == "right":
        return Buffer(text, min(cursor + 1, len(text)))
    if key == "home":
        return Buffer(text, text.rfind("\n", 0, cursor) + 1)
    if key == "end":
        end = text.find("\n", cursor)
        return Buffer(text, len(text) if end < 0 else end)
    if key == "delete":
        return Buffer(text[:cursor] + text[cursor + 1:], cursor)
    return typed(buffer, key)


def run(before: str, steps: list[Step], state: State | None = None) -> tuple[Buffer, State, list[str], float]:
    """Press the keys of each step from normal mode, or make the step's own change to the box; the effects of
    every key, and the longest any one press took."""
    buffer = buffer_of(before)
    state = state or start(insert=False, buffer=buffer)
    effects: list[str] = []
    slowest = 0.0
    for step in steps:
        if callable(step):
            buffer = step(buffer)
            continue
        for key in keys_of(step):
            began = time.perf_counter()
            result = press(buffer, state, key)
            slowest = max(slowest, time.perf_counter() - began)
            state = result.state
            effects.extend(result.effects)
            if result.handled:
                buffer = result.buffer
            elif state.mode == INSERT:
                buffer = box(buffer, key)
    return buffer, state, effects, slowest


# Counts of any size take no time


@pytest.mark.parametrize(("keys", "size"), [
    ("99999ix<esc>", 5 + MAX_COUNT), ("99999o<esc>", 5 + MAX_COUNT), ("ix<esc>99999.", 5 + 1 + MAX_COUNT),
    ("99999ixy<bs><esc>", 5 + MAX_COUNT), ("3ia<esc>99999.", 5 + 3 + MAX_COUNT),
])
def test_a_counted_insert_or_repeat_is_built_at_once(keys: str, size: int) -> None:
    buffer, state, effects, slowest = run("|hello", [keys])
    assert (len(buffer.text), state.mode, effects) == (size, NORMAL, [])
    assert slowest < SLOW


def test_a_counted_insert_that_would_grow_the_box_past_the_limit_rings_and_stays_typed_once() -> None:
    text = "y" * 20
    buffer, state, effects, _ = run("ab|c", [f"{MAX_COUNT}i{text}<esc>"])
    assert 20 * (MAX_COUNT - 1) > MAX_GROWTH
    assert (shown(buffer), effects, state.mode) == ("ab" + text[:-1] + "|yc", [BELL], NORMAL)
    undone, _, _, _ = run(shown(buffer), ["u"], state=state)
    assert undone.text == "abc"  # what was typed once is one undo step


def test_a_counted_repeat_that_would_grow_the_box_past_the_limit_is_refused_whole() -> None:
    buffer, state, _, _ = run("|abc", ["i" + "y" * 20 + "<esc>0"])
    before = shown(buffer)
    after, state, effects, _ = run(before, [f"{MAX_COUNT}."], state=state)
    assert (shown(after), effects, state.mode) == (before, [BELL], NORMAL)
    again, _, effects, _ = run(before, ["."], state=state)  # the change itself is still there for `.`
    assert (len(again.text), effects) == (len(before) - 1 + 20, [])


@pytest.mark.parametrize(("prefix", "label", "then", "after", "selection"), [
    ("", LABEL_NORMAL + " ", "x", "", None), ("d", LABEL_NORMAL + " d", "w", "", None),
    ("2d", LABEL_NORMAL + " 2d", "w", "", None), ("v", LABEL_VISUAL + " ", "l", "abc def", (0, 7)),
])
def test_a_count_of_any_length_is_taken_and_stops_growing(prefix: str, label: str, then: str, after: str,
                                                          selection: tuple | None) -> None:
    buffer, state, effects, _ = run("|abc def", [prefix + "1" * 5000])
    assert effects == []
    assert state.label == label + "1" * MAX_COUNT_DIGITS
    buffer, state, effects, slowest = run(shown(buffer), [then], state=state)
    assert (buffer.text, effects, state.selection) == (after, [], selection)  # the count is at its cap
    assert slowest < SLOW


# Growth and memory have limits


def test_a_visual_shift_that_would_grow_the_box_past_the_limit_is_refused() -> None:
    text = "\n".join(["x"] * 1000)
    buffer, state, effects, slowest = run("|" + text, ["VG99999>"])
    assert (buffer.text, effects, state.mode, state.selection) == (text, [BELL], VISUAL_LINE, (0, len(text)))
    assert slowest < SLOW


def test_a_shift_of_lines_that_would_grow_the_box_past_the_limit_is_refused() -> None:
    line = "\t" * 100_000 + "x"  # each line's indent becomes 800,002 spaces: two of them are past the limit
    text = line + "\n" + line
    buffer, state, effects, _ = run("|" + text, ["2>>"])
    assert (buffer.text, effects, state.mode) == (text, [BELL], NORMAL)
    buffer, _, effects, _ = run("|" + text, [">j"])
    assert (buffer.text, effects) == (text, [BELL])
    buffer, _, effects, _ = run("|" + line, [">>"])
    assert (len(buffer.text), effects) == (800_002 + 1, [])  # one line is under it


def test_a_repeated_visual_shift_that_would_grow_the_box_past_the_limit_is_refused() -> None:
    text = "\n".join([""] * 1000 + ["x"] * 1000)  # shifting the empty lines adds nothing; the full ones would
    buffer, state, effects, _ = run("|" + text, ["V999j99999>"])
    assert (buffer.text, effects) == (text, [])
    buffer, state, _, _ = run(shown(buffer), ["1001G"], state=state)
    cursor = buffer.cursor
    buffer, state, effects, slowest = run(shown(buffer), ["."], state=state)
    assert (buffer.text, buffer.cursor, effects, state.mode, state.selection) == (text, cursor, [BELL], NORMAL, None)
    assert slowest < SLOW


def test_the_undo_steps_kept_hold_at_most_undo_size_characters() -> None:
    text = "x" * 200_000
    _, state, _, _ = run("|" + text, ["x" * 60])
    kept = state.undo
    assert sum(len(step.text) for step in kept) <= UNDO_SIZE
    assert len(kept) == UNDO_SIZE // 200_000  # the newest ones: the oldest went first
    assert kept[-1].text == text[59:]


# Long searches


@pytest.mark.parametrize(("before", "keys"), [("|", "Vi["), ("|", "di{"), ("|", "ya(")])
def test_a_bracket_search_over_a_long_text_without_brackets_is_quick(before: str, keys: str) -> None:
    text = "\n".join(["word word"] * 600_000)
    buffer, _, effects, slowest = run(before + text, [keys])
    assert (buffer.text, effects[-1]) == (text, BELL)
    assert slowest < SLOW


def test_a_bracket_search_still_finds_a_bracket_far_away() -> None:
    text = "[" + "\n".join(["word ( word"] * 600_000) + "]"
    buffer, state, effects, slowest = run("[|" + text[1:], ["di["])
    assert (buffer.text, effects, register(state)) == ("[]", [], text[1:-1])
    assert slowest < SLOW


# A state kept from another text


def test_escape_on_a_visual_state_whose_text_got_shorter_is_handled() -> None:
    _, state, _, _ = run("abcdef ghijk|l", ["vb"])
    result = press(Buffer("ab", 1), state, "escape")
    assert (result.handled, result.state.mode, result.state.selection, result.effects) == (True, NORMAL, None, ())


@pytest.mark.parametrize("key", ["enter", "ctrl+c", "ab"])
def test_a_key_the_screen_keeps_gives_a_selection_inside_the_text_it_was_given(key: str) -> None:
    _, state, _, _ = run("|abcdef", ["v$"])
    assert state.selection == (0, 6)
    result = press(Buffer("ab", 1), state, key)
    assert (result.handled, result.state.mode, result.state.selection) == (False, VISUAL, (0, 2))


def test_taking_back_a_digit_puts_the_cursor_where_normal_mode_allows() -> None:
    _, state, _, _ = run("|abc", ["2"])
    result = press(Buffer("abc", 3), state, "delete")
    assert (result.handled, shown(result.buffer), result.state.label) == (True, "ab|c", LABEL_NORMAL)


# Keys


@pytest.mark.parametrize("control", ["\x03", "\x00", "\x7f"])
def test_a_control_character_is_no_text(control: str) -> None:
    for keys in ("r", "f", "dt", "vr"):
        buffer, state, effects, _ = run("|abc" + control, [keys + control])
        assert (shown(buffer), effects, state.pending) == ("|abc" + control, [BELL], state.mode == VISUAL)
    result = press(Buffer("abc", 1), start(insert=False), control)
    assert (result.handled, result.effects) == (True, (BELL,))
    result = press(Buffer("abc", 1), start(), control)
    assert (result.handled, result.state.mode) == (False, INSERT)


# Undo


def test_a_counted_undo_that_runs_out_undoes_what_there_is_with_no_bell() -> None:
    buffer, _, effects, _ = run("abc de|f ghi", ["xx5u"])
    assert (shown(buffer), effects) == ("abc de|f ghi", [])
    _, _, effects, _ = run("abc de|f ghi", ["xx2uu"])
    assert effects == [BELL]  # with nothing left to undo it still rings


# What `.` repeats after a move in insert mode


def test_a_move_in_insert_mode_drops_the_count() -> None:
    buffer, _, effects, _ = run("abc|def", ["3iX<left><left>Y<esc>"])
    assert (shown(buffer), effects) == ("ab|YcXdef", [])


def test_dot_after_a_move_in_insert_mode_repeats_only_what_was_typed_since() -> None:
    buffer, _, _, _ = run("abc|def\nuvwxyz", ["iXY<left><left><left>Z<esc>j$."])
    assert shown(buffer) == "abZcXYdef\nuvwxy|Zz"
    buffer, _, _, _ = run("|abc\ndef", ["oXY<home>Z<end>W<esc>k0."])
    assert shown(buffer) == "|Wabc\nZXYW\ndef"


def paste(text: str, at: int) -> Callable[[Buffer], Buffer]:
    """A change the screen makes to the box without a key: text put in at an offset, the cursor kept on its
    character."""
    def change(buffer: Buffer) -> Buffer:
        cursor = buffer.cursor + (len(text) if at <= buffer.cursor else 0)
        return Buffer(buffer.text[:at] + text + buffer.text[at:], cursor)
    return change


@pytest.mark.parametrize("at", [0, 3, 4, 6],
                         ids=["before the insertion", "inside what was typed", "at the cursor", "after the cursor"])
def test_dot_after_a_change_made_outside_the_engine_repeats_only_what_was_typed_since(at: int) -> None:
    buffer, state, _, _ = run("ab|cd", ["ixy", paste("PASTED", at), "z<esc>"])
    before = buffer.text
    assert before.replace("PASTED", "", 1) == "abxyzcd"
    buffer, _, _, _ = run("|" + before, ["."], state=state)
    assert buffer.text == "z" + before  # one z, and nothing else deleted or changed


@pytest.mark.parametrize(("before", "keys", "after"), [
    ("abc|def", "3iXY<left><esc>0.", "XYXYX|YabcXYdef"), ("abc|def", "iab<left><right><esc>0.", "a|babcabdef"),
    ("abc|def", "iab<left>c<left><esc>0.", "|cabcacbdef"), ("abc|def", "cwXY<left><esc>0.", "X|Y"),
])
def test_dot_after_moves_with_nothing_typed_since_repeats_what_was_typed_before_them(before: str, keys: str,
                                                                                    after: str) -> None:
    """vim 9.0, checked by hand: the recording a move ends stays what `.` repeats, with its count, until something
    is typed after the move."""
    buffer, _, _, _ = run(before, [keys])
    assert shown(buffer) == after


# What the second review found against vim 9.0 (each row checked again by hand in vim 9.0 here)


def test_dot_after_a_charwise_visual_operator_takes_the_line_break_of_a_shorter_line() -> None:
    buffer, _, _, _ = run("|abcd\nxy\nz", ["vlldj0."])
    assert shown(buffer) == "d\n|z"


def test_dot_after_a_join_that_ran_out_of_lines_repeats_the_count_that_was_used() -> None:
    buffer, _, _, _ = run("a\nb\nc\nd\ne\n|f\ng\nh", ["9Jgg."])
    assert buffer.text == "a b c\nd\ne\nf g h"
    assert buffer.cursor == 3


def test_dot_replays_what_was_typed_not_its_net_effect() -> None:
    buffer, _, _, _ = run("foo b|ar\nhello", ["A<bs><bs><bs>baz<esc>j."])
    assert shown(buffer) == "foo baz\nheba|z"


def test_a_put_with_nothing_to_put_is_the_change_dot_repeats_as_nothing() -> None:
    buffer, state, effects, _ = run("|", ["ihello<esc>p."])
    assert (shown(buffer), effects) == ("hell|o", [BELL, BELL])


def test_escape_out_of_a_visual_mode_makes_j_aim_at_the_cursors_own_column() -> None:
    buffer, _, _, _ = run("abcd|ef\nx\nabcdef", ["vj<esc>j"])
    assert buffer.cursor == 9


def test_v_on_a_tab_takes_the_column_normal_mode_shows() -> None:
    buffer, _, _, _ = run("|\tone\n  \tmixed", ["vjd"])
    assert shown(buffer) == "|mixed"


def test_an_insertion_that_nets_nothing_is_still_an_undo_step() -> None:
    buffer, _, effects, _ = run("a|bc\nxyz", ["ix<bs><esc>u"])
    assert (shown(buffer), effects) == ("a|bc\nxyz", [])
    buffer, _, _, _ = run("a|bc\nxyz", ["xix<bs><esc>u"])
    assert shown(buffer) == "a|c\nxyz"  # the earlier x is not undone


@pytest.mark.parametrize(("before", "keys", "after"), [
    ("|Mixed CASE\nmore", "VUw.", "MIXED |CASE\nmore"),
    ("same\nsa|me\nsame\nother", "Vkdu", "sa|me\nsame\nsame\nother"),
])
def test_the_cursor_after_a_repeated_or_undone_linewise_visual_operator(before: str, keys: str, after: str) -> None:
    buffer, _, _, _ = run(before, [keys])
    assert shown(buffer) == after


@pytest.mark.parametrize(("before", "keys", "after"), [
    ("|abc日本", "dw", "|日本"), ("|日本abc", "dw", "|abc"), ("|ひらがなカタカナ", "dw", "|カタカナ"),
    ("|한국어abc", "de", "|abc"), ("|漢字。abc", "dw", "|。abc"), ("abc日|本", "diw", "ab|c"),
    ("|abc日本 x", "dW", "|x"), ("abc日本|x", "b", "abc|日本x"),
])
def test_a_word_ends_where_the_script_changes(before: str, keys: str, after: str) -> None:
    buffer, _, _, _ = run(before, [keys])
    assert shown(buffer) == after


@pytest.mark.parametrize(("before", "keys", "after"), [
    ('print|("a)") x', "ci(xy<esc>", 'print(x|y) x'), ("(|a \\) b) c", "di(", "(|) c"),
    ('|f("(") x', "%", 'f("("|) x'), ('x = "a(b" + (|c)', "di(", 'x = "a(b" + (|)'),
])
def test_a_bracket_in_a_quoted_string_or_after_a_backslash_is_not_counted(before: str, keys: str,
                                                                          after: str) -> None:
    buffer, _, _, _ = run(before, [keys])
    assert shown(buffer) == after


def test_a_bracket_search_on_one_long_line_full_of_quoted_strings_is_quick() -> None:
    text = "{" + '{"k": "v"}, ' * 30_000 + "}"
    buffer, _, effects, slowest = run("|" + text, ["di{"])
    assert (buffer.text, effects) == ("{}", [])
    assert slowest < SLOW


def test_a_key_the_engine_does_not_name_may_type_what_it_types() -> None:
    def newline(buffer: Buffer) -> Buffer:
        return Buffer(buffer.text[:buffer.cursor] + "\n" + buffer.text[buffer.cursor:], buffer.cursor + 1)
    buffer, state, _, _ = run("|abc\nxyz", ["ia"])
    result = press(buffer, state, "shift+enter")  # a box that puts in a line break for it
    assert result.handled is False
    buffer, _, _, _ = run(shown(newline(buffer)), ["b<esc>j."], state=result.state)
    assert buffer.text == "a\nbabc\na\nbxyz"


# The second review: regressions an old-against-new run found, each checked against vim 9.0


def test_undo_keeps_the_newest_step_whatever_its_size() -> None:
    text = "x" * (UNDO_SIZE + 100_000)
    buffer, _, effects, _ = run("|" + text, ["dGu"])
    assert (buffer.text == text, effects) == (True, [])
    buffer, _, effects, _ = run("|" + text, ["xu"])
    assert (buffer.text == text, effects) == (True, [])


def test_a_counted_bracket_object_stops_where_the_levels_end_and_is_quick() -> None:
    text = "(\n" * 8000 + "|x" + "\n)" * 8000
    buffer, _, effects, slowest = run(text, ["99999di("])
    assert (buffer.text, effects) == (text.replace("|", ""), [BELL])
    assert slowest < SLOW


def test_j_after_a_visual_text_object_aims_at_where_the_object_left_the_cursor() -> None:
    buffer, _, _, _ = run("hello |world\nfoo bar baz", ["viwjd"])
    assert shown(buffer) == "hello| "


@pytest.mark.parametrize(("before", "keys", "after"), [
    ('say("a|\\nb")', "di(", "say(|)"), ('say("a\\|nb")', "di(", "say(|)"), ('|x = "f(a, b)"', "di(", 'x = "f(|)"'),
    ("f(|a\\(b) c", "di(", "f(|) c"), ("f(a\\|(b) c", "di(", "f(|) c"), ("x \\|( (a) y", "%", "x \\|( (a) y"),
    ("x| \\( (a) \\) y", "%", "x \\( (a) \\|) y"), ('x "(|a)" (b)', "di(", 'x "(|)" (b)'),
    ('a (|b "c) d', "di(", "a (|) d"),
])
def test_bracket_objects_find_what_vim_finds_around_strings_and_backslashes(before: str, keys: str,
                                                                            after: str) -> None:
    buffer, _, _, _ = run(before, [keys])
    assert shown(buffer) == after


@pytest.mark.parametrize(("keys", "after"), [("r\xa0", "|\xa0b　c"), ("f　", "ab|　c"),
                                             ("dt　", "|　c"), ("r　", "|　b　c")])
def test_r_f_and_t_take_a_space_that_is_no_control_character(keys: str, after: str) -> None:
    buffer, _, effects, _ = run("|ab　c", [keys])
    assert (shown(buffer), effects) == (after, [])


@pytest.mark.parametrize(("before", "keys", "after"), [
    ("| ", "I<bs>x<esc>4.", "xxxxx"), ("ab|c\nxyz", "i<bs>X<esc>gg0.j$.", "XaXc\nxyXz"),
])
def test_dot_drops_a_backspace_that_had_nothing_to_take(before: str, keys: str, after: str) -> None:
    buffer, _, _, _ = run(before, [keys])
    assert buffer.text == after


def test_a_click_after_typing_keeps_all_that_was_typed_for_dot() -> None:
    def click(buffer: Buffer) -> Buffer:
        return Buffer(buffer.text, buffer.cursor - 2)
    buffer, _, _, _ = run("|abc\nxyz", ["ihello", click, "<esc>gg0."])
    assert buffer.text == "hellohelloabc\nxyz"


def test_a_paste_right_after_enter_is_not_repeated_by_dot() -> None:
    buffer, _, _, _ = run("|abc\nxyz", ["ia<cr>", paste("PASTED", 2), "<esc>G$."])
    assert buffer.text == "a\nPASTEDabc\nxya\nz"


def test_a_linewise_put_counts_its_line_breaks_against_the_growth_limit() -> None:
    assert (10 + 1) * MAX_COUNT > MAX_GROWTH >= 10 * MAX_COUNT
    buffer, _, effects, _ = run("|0123456789\nq", [f"yy{MAX_COUNT}p"])
    assert (buffer.text, effects) == ("0123456789\nq", [BELL])


def test_dot_of_an_insertion_larger_than_the_growth_limit_is_refused() -> None:
    big = "z" * (MAX_GROWTH + 1)
    buffer, state, _, _ = run("|abc", ["i"])
    result = press(buffer, state, "ctrl+v")  # a key the box pastes with: what it puts in is typed
    assert result.handled is False
    buffer, state, _, _ = run(shown(Buffer(big + buffer.text, len(big))), ["<esc>0"], state=result.state)
    before = buffer.text
    buffer, _, effects, _ = run(shown(buffer), ["."], state=state)
    assert (buffer.text == before, effects) == (True, [BELL])


def test_v_at_the_end_of_a_long_line_is_quick() -> None:
    _, state, _, slowest = run("x" * 3_000_000 + "|y", ["v"])
    assert state.mode == VISUAL
    assert slowest < SLOW


@pytest.mark.parametrize(("before", "keys", "after"), [
    ("|abc", "i<end>xy<end>z<esc>0.", "|zabcxyz"), ("|abc", "ix<cr><home>z<esc>$.", "x\nzab|zc"),
])
def test_home_and_end_end_what_dot_repeats_even_where_they_do_not_move(before: str, keys: str, after: str) -> None:
    buffer, _, _, _ = run(before, [keys])
    assert shown(buffer) == after


def test_dot_repeats_a_delete_that_had_nothing_to_take() -> None:
    buffer, _, _, _ = run("|ab", ["i<end>x<del>y<esc>0."])
    assert shown(buffer) == "x|ybxy"


def test_undo_after_a_dot_that_came_to_nothing_undoes_that_dot() -> None:
    buffer, _, effects, _ = run("ab\n|cd\nef", ["i<bs><cr><esc>j.u"])
    assert (shown(buffer), effects) == ("ab\ncd\n|ef", [])


def test_a_counted_bracket_object_finds_its_levels_in_one_pass_with_quotes_in_the_text() -> None:
    text = '"(" x\n' + "(\n" * 30_000 + "|x" + "\n)" * 30_000
    buffer, _, effects, slowest = run(text, [f"{30_000}di("])
    assert (buffer.text, effects) == ('"(" x\n(\n)', [])
    assert slowest < SLOW


def test_a_delete_with_nothing_to_take_stays_in_what_a_later_dot_repeats() -> None:
    buffer, _, _, _ = run("|ab\ncd\nef", ["A<del>Q<esc>G.gg."])
    assert shown(buffer) == "abQcd|QefQ"


@pytest.mark.parametrize(("before", "keys", "after"), [
    ('(a ")|" b)', "di(", '(a ")|" b)'), ('"(" (|x) ")"', "2di(", '"(|)"'),
    ('[a "]" {|b "{" c}]', "da[", '[a "]" {|b "{" c}]'),
    ('a "b" (c "d)|" e) f', "di(", 'a "b" (c "d)|" e) f'),
])
def test_the_search_for_a_bracket_objects_opening_bracket_counts_brackets_in_strings(before: str, keys: str,
                                                                                     after: str) -> None:
    buffer, _, _, _ = run(before, [keys])
    assert shown(buffer) == after


def test_a_bracket_object_with_the_largest_count_at_that_depth_is_quick() -> None:
    text = "(\n" * MAX_COUNT + "|x" + "\n)" * MAX_COUNT
    buffer, _, effects, slowest = run(text, [f"{MAX_COUNT}di("])
    assert (buffer.text, effects) == ("(\n)", [])
    assert slowest < SLOW


def test_v_at_the_end_of_a_very_long_line_is_quick() -> None:
    _, state, _, slowest = run("x" * 12_000_000 + "|y", ["v"])
    assert state.mode == VISUAL
    assert slowest < SLOW


def test_j_after_a_click_in_a_visual_mode_aims_at_the_clicked_column() -> None:
    def click(buffer: Buffer) -> Buffer:
        return Buffer(buffer.text, 5)
    buffer, _, _, _ = run("|abcdefgh\nabcdefgh", ["v", click, "jd"])
    assert shown(buffer) == "|gh"


# --- a third review: a repeat that types and erases, and four behaviours no test held -----------------------------------

# The expected values of these rows were taken from runs of vim 9.0, one fresh vim for each.
REPEATED_TYPING_THAT_CAME_TO_NOTHING = [
    # `.` types the "x" again and erases it: no text changes, and it is still a step `u` takes back
    ("|abc\nxyz", "ax<bs><esc>j.ux", "abc\nx|z"),
    ("|abc\nxyz", "ax<bs><esc>j..uux", "abc\nx|z"),
    ("|abc\nxyz", "ax<bs><esc>j3.ux", "abc\nx|z"),
    ("|abc\nxyz", "ax<bs><esc>j.x.u", "abc\n|yz"),
    ("|abc\nxyz", "ixy<bs><bs><esc>j.uix<esc>", "abc\n|xxyz"),
    ("a|bc\nxyz", "ix<bs><bs><esc>.ux", "|c\nxyz"),
    # nothing typed, or a Backspace with nothing to take: no step
    ("|abc\nxyz", "a<esc>j.ux", "abc\n|yz"),
    ("a|bc\nxyz", "i<bs><esc>.uu", "a|bc\nxyz"),
    ("a|bc\nxyz", "i<bs><esc>.ux", "a|c\nxyz"),
    # a move after the typing: `.` repeats the typing before the move, and that is a step too
    ("|abc\nxyz", "ax<bs><left><esc>j.ux", "abc\nx|z"),
]


@pytest.mark.parametrize(("before", "keys", "after"), REPEATED_TYPING_THAT_CAME_TO_NOTHING)
def test_a_repeat_of_typing_that_came_to_nothing_is_an_undo_step_only_when_a_character_went_in(
        before: str, keys: str, after: str) -> None:
    buffer, state, effects, _ = run(before, [keys])
    assert (shown(buffer), state.mode) == (after, NORMAL)


def test_a_visual_put_counts_the_line_breaks_of_a_linewise_register_in_the_growth_limit() -> None:
    line = "0123456789"
    assert len(line) * MAX_COUNT < MAX_GROWTH < (len(line) + 1) * MAX_COUNT  # only its line breaks take it over
    buffer, state, effects, _ = run(f"|{line}\nab", ["yy", f"V{MAX_COUNT}p"])
    assert (shown(buffer), effects) == (f"|{line}\nab", [BELL])
    buffer, state, effects, _ = run(f"|{line}\nab", ["yy", "V90000p"])  # under the limit: put
    assert (len(buffer.text), effects) == (90_000 * (len(line) + 1) + 2, [])


def test_a_counted_o_counts_the_line_break_of_each_line_it_opens_in_the_growth_limit() -> None:
    line = "0123456789"
    assert len(line) * (MAX_COUNT - 1) < MAX_GROWTH < (len(line) + 1) * (MAX_COUNT - 1)
    buffer, state, effects, _ = run("|ab", [f"{MAX_COUNT}o{line}<esc>"])
    assert (shown(buffer), effects, state.mode) == ("ab\n012345678|9", [BELL], NORMAL)  # typed once, not repeated
    buffer, state, effects, _ = run("|ab", [f"90000o{line}<esc>"])
    assert (len(buffer.text), effects) == (2 + 90_000 * (len(line) + 1), [])


@pytest.mark.parametrize(("keys", "after"), [("c$<right><esc>", "ab\n|ef gh"), ("c$<right><esc>.", "ab\n|")])
def test_a_move_as_the_first_key_of_an_insertion_keeps_the_change_for_the_repeat(keys: str, after: str) -> None:
    """As vim 9.0 (with whichwrap=[,], as the box moves): `c$`, an arrow onto the next line, Esc; `.` is the `c$`
    again, there."""
    buffer, state, effects, _ = run("ab| cd\nef gh", [keys])
    assert (shown(buffer), effects, state.mode) == (after, [], NORMAL)


def test_a_quote_between_single_quotes_does_not_open_a_string_for_the_matching_bracket() -> None:
    """As vim 9.0: in `f('"', "(", b)` the `"` between single quotes is a character, so the `(` in the string after it
    stays inside a string and `%` on the last bracket finds the first."""
    buffer, state, effects, _ = run("f('\"', \"(\", b|)", ["%"])
    assert (shown(buffer), effects) == ("f|('\"', \"(\", b)", [])

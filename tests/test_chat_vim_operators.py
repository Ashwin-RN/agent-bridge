"""abc's vim keys for the prompt box: the operators, against vim itself. Every row is the box with `|` at the cursor,
the keys, and what vim 9.0 (`vim -u NONE -N`, with `shiftwidth=2 expandtab nojoinspaces whichwrap=` and an empty
unnamed register) showed after them: the text with the cursor, and the unnamed register as `getreg()` gives it, a
linewise one ending in a newline. Every row ends in normal mode. The helpers are in `test_chat_vim.py`.
"""

from __future__ import annotations

import pytest
from test_chat_vim import cases, check

MODES = [
    ('abc |def', 'ix<esc>', 'abc |xdef', ''),
    ('abc |def', 'ax<esc>', 'abc d|xef', ''),
    ('  abc |def', 'Ix<esc>', '  |xabc def', ''),
    ('abc |def', 'Ax<esc>', 'abc def|x', ''),
    ('abc |def\nghi', 'ox<esc>', 'abc def\n|x\nghi', ''),
    ('abc\n|def', 'Ox<esc>', 'abc\n|x\ndef', ''),
    ('|', 'ax<esc>', '|x', ''),
    ('|', 'ox<esc>', '\n|x', ''),
    ('abc |def', '3ix<esc>', 'abc xx|xdef', ''),
    ('abc |def', '2ox<esc>', 'abc def\nx\n|x', ''),
    ('abc |def', '3Ox<esc>', 'x\nx\n|x\nabc def', ''),
    ('ab|c', '2Axy<esc>', 'abcxyx|y', ''),
    ('abc |def', 'i<esc>', 'abc| def', ''),
    ('|abc', 'i<esc>', '|abc', ''),
    ('abc |def', 'a<esc>', 'abc |def', ''),
    ('    |', 'Ix<esc>', '    |x', ''),
    ('abc |def', 'ixy<bs>z<esc>', 'abc x|zdef', ''),
    ('abc |def', 'i<cr>x<esc>', 'abc \n|xdef', ''),
    ('abc\n|def', 'i<bs>x<esc>', 'abc|xdef', ''),
]

DELETE = [
    ('|foo\nbar\nbaz', 'd2w', '|baz', 'foo\nbar\n'),
    ('x |foo\nbar\nbaz', 'd2w', 'x| \nbaz', 'foo\nbar'),
    ('  |foo\nbar\n', 'd2w', '|', '  foo\nbar\n'),
    ('x |foo\n\nbaz', 'd2w', 'x| \nbaz', 'foo\n'),
    ('a |b\n  c\nd', 'd2w', 'a| \nd', 'b\n  c'),
    ('foo |bar baz', 'dw', 'foo |baz', 'bar '),
    ('foo bar |baz', 'dw', 'foo bar| ', 'baz'),
    ('foo |bar\nbaz', 'dw', 'foo| \nbaz', 'bar'),
    ('foo |bar\nbaz', 'd2w', 'foo| ', 'bar\nbaz'),
    ('|foo bar\n  baz', 'd3w', '|', 'foo bar\n  baz\n'),
    ('foo |bar baz', 'de', 'foo | baz', 'bar'),
    ('foo |bar baz', 'db', '|bar baz', 'foo '),
    ('foo |bar baz', 'd0', '|bar baz', 'foo '),
    ('foo |bar baz', 'd$', 'foo| ', 'bar baz'),
    ('foo |bar baz', 'D', 'foo| ', 'bar baz'),
    ('foo |bar\nbaz\nqux', '2D', 'foo| \nqux', 'bar\nbaz'),
    ('|', 'D', '|', ''),
    ('ab|c', 'x', 'a|b', 'c'),
    ('ab|c', '5x', 'a|b', 'c'),
    ('|', 'x', '|', ''),
    ('ab|c', 'X', 'a|c', 'b'),
    ('ab|c', '5X', '|c', 'ab'),
    ('|abc', 'X', '|abc', ''),
    ('abc\n|def\nghi', 'dd', 'abc\n|ghi', 'def\n'),
    ('abc\n|def\nghi', '2dd', '|abc', 'def\nghi\n'),
    ('abc\ndef\n|ghi', 'dd', 'abc\n|def', 'ghi\n'),
    ('abc\ndef\n|ghi', '2dd', 'abc\ndef\n|ghi', ''),
    ('a\n  b|c\nd', 'dj', '|a', '  bc\nd\n'),
    ('a\n  b|c\nd', 'dk', '|d', 'a\n  bc\n'),
    ('a|bc\nd', 'dk', 'a|bc\nd', ''),
    ('ab|c def', 'dfe', 'ab|f', 'c de'),
    ('ab|c def', 'dte', 'ab|ef', 'c d'),
    ('abc d|ef', 'dFb', 'a|ef', 'bc d'),
    ('abc d|ef', 'dTb', 'ab|ef', 'c d'),
    ('a(b|c)d', 'd%', 'a|)d', '(bc'),
    ('a|b\ncd\nef', 'dG', '|', 'ab\ncd\nef\n'),
    ('ab\ncd\ne|f', 'dgg', '|', 'ab\ncd\nef\n'),
    ('abc|', 'dl', 'a|b', 'c'),
    ('abc |def', 'dh', 'abc|def', ' '),
    ('|abc def', 'dh', '|abc def', ''),
    ('abc\n|\ndef', 'dd', 'abc\n|def', '\n'),
    ('|', 'dd', '|', ''),
    ('ab|c d', 'd<end>', 'a|b', 'c d'),
    ('foo\n  |bar baz\nqux', 'dw', 'foo\n  |baz\nqux', 'bar '),
    ('x\n  foo |bar\n  baz', 'd2w', 'x\n  foo| ', 'bar\n  baz'),
    ('foo |\nbar', 'dw', 'fo|o\nbar', ' '),
    ('abc|\n  def', 'dw', 'a|b\n  def', 'c'),
]

CHANGE = [
    ('foo |bar baz', 'cwX<esc>', 'foo |X baz', 'bar'),
    ('foo b|ar baz', 'cwX<esc>', 'foo b|X baz', 'ar'),
    ('foo |  bar', 'cwX<esc>', 'foo |Xbar', '  '),
    ('foo ba|r baz', 'cwX<esc>', 'foo ba|X baz', 'r'),
    ('foo |bar baz', 'c2wX<esc>', 'foo |X', 'bar baz'),
    ('foo |bar baz', 'ceX<esc>', 'foo |X baz', 'bar'),
    ('foo |bar baz', 'cbX<esc>', '|Xbar baz', 'foo '),
    ('foo |bar baz', 'CX<esc>', 'foo |X', 'bar baz'),
    ('  foo |bar\nbaz', 'ccX<esc>', '|X\nbaz', '  foo bar\n'),
    ('  foo |bar\nbaz\nqux', '2ccX<esc>', '|X\nqux', '  foo bar\nbaz\n'),
    ('  foo |bar\nbaz', 'SX<esc>', '|X\nbaz', '  foo bar\n'),
    ('fo|o', 'sX<esc>', 'fo|X', 'o'),
    ('fo|o', '3sX<esc>', 'fo|X', 'o'),
    ('|', 'sX<esc>', '|X', ''),
    ('a\n|b\nc', 'cjX<esc>', 'a\n|X', 'b\nc\n'),
    ('foo |bar', 'c$<esc>', 'foo| ', 'bar'),
    ('foo\n|\nbar', 'cwX<esc>', 'foo\n|X\nbar', '\n'),
    ('foo |bar\nbaz', 'c3wX<esc>', 'foo |X', 'bar\nbaz'),
]

YANK = [
    ('foo |bar baz', 'yw', 'foo |bar baz', 'bar '),
    ('foo |bar baz', 'yb', '|foo bar baz', 'foo '),
    ('foo |bar baz', 'y$', 'foo |bar baz', 'bar baz'),
    ('foo |bar\nbaz', 'yy', 'foo |bar\nbaz', 'foo bar\n'),
    ('foo |bar\nbaz', 'Y', 'foo |bar\nbaz', 'foo bar\n'),
    ('foo |bar\nbaz', '2yy', 'foo |bar\nbaz', 'foo bar\nbaz\n'),
    ('  a|bc\n  def\nghi', 'yj', '  a|bc\n  def\nghi', '  abc\n  def\n'),
    ('  abc\n  d|ef\nghi', 'yk', '  a|bc\n  def\nghi', '  abc\n  def\n'),
    ('foo |bar baz', 'yiw', 'foo |bar baz', 'bar'),
    ('a\nb|c\nd', 'ygg', '|a\nbc\nd', 'a\nbc\n'),
    ('ab|c', 'y0', '|abc', 'ab'),
    ('|abc', 'y0', '|abc', ''),
]

SHIFT = [
    ('ab|c\ndef', '>>', '  |abc\ndef', ''),
    ('  ab|c\ndef', '<<', '|abc\ndef', ''),
    ('ab|c\ndef', '<<', '|abc\ndef', ''),
    ('ab|c\ndef\nghi', '2>>', '  |abc\n  def\nghi', ''),
    ('ab|c\ndef\nghi', '9>>', '  |abc\n  def\n  ghi', ''),
    ('abc\ndef\ng|hi', '2>>', 'abc\ndef\ng|hi', ''),
    ('ab|c\n\ndef', '>2j', '  |abc\n\n  def', ''),
    (' |abc', '<<', '|abc', ''),
    ('\tab|c', '<<', '      |abc', ''),
    ('ab|c', '3>>', 'ab|c', ''),
    ('   |  ', '>>', '      | ', ''),
]

SMALL = [
    ('ab|cd', 'rx', 'ab|xd', ''),
    ('ab|cd', '2rx', 'abx|x', ''),
    ('ab|cd', '5rx', 'ab|cd', ''),
    ('|', 'rx', '|', ''),
    ('a|bCd', '~', 'aB|Cd', ''),
    ('a|bCd', '3~', 'aBc|D', ''),
    ('a|bCd', '9~', 'aBc|D', ''),
    ('|', '~', '|', ''),
    ('a|b12', '4~', 'aB1|2', ''),
    ('ab|c\ndef', 'J', 'abc| def', ''),
    ('ab|c\n   def', 'J', 'abc| def', ''),
    ('|abc \ndef', 'J', 'abc |def', ''),
    ('a|bc\n\ndef', '3J', 'abc| def', ''),
    ('a|bc\n)def', 'J', 'abc|)def', ''),
    ('abc\n|def', 'J', 'abc\n|def', ''),
    ('a|\nb\nc\nd', '9J', 'a b c| d', ''),
    ('a|\nb', '3J', 'a| b', ''),
    ('a|bc\t\ndef', 'J', 'abc\t|def', ''),
    ('|\nabc', 'J', '|abc', ''),
    ('|abc\ndef\nghi', '2J', 'abc| def\nghi', ''),
]

OBJECTS = [
    ('foo b|ar baz', 'diw', 'foo | baz', 'bar'),
    ('foo b|ar baz', 'daw', 'foo |baz', 'bar '),
    ('foo b|ar', 'daw', 'fo|o', ' bar'),
    ('foo b|ar baz', 'd2aw', 'fo|o', ' bar baz'),
    ('foo  |  bar', 'diw', 'foo|bar', '    '),
    ('foo  |  bar', 'daw', 'fo|o', '    bar'),
    ('x.y|.z q', 'diW', '| q', 'x.y.z'),
    ('x.y|.z q', 'daW', '|q', 'x.y.z '),
    ('foo b|ar baz', 'd3iw', 'foo| ', 'bar baz'),
    ('  f|oo', 'daw', ' | ', 'foo'),
    ('abc\n|', 'diw', 'a|b', 'c\n'),
    ('abc\n|\nx', 'diw', 'abc\n|\nx', ''),
    ('say "he|llo" now', 'di"', 'say "|" now', 'hello'),
    ('say "he|llo" now', 'da"', 'say |now', '"hello" '),
    ('say "hello" |now', 'di"', 'say "hello" |now', ''),
    ("say 'a|b' x", "di'", "say '|' x", 'ab'),
    ('|say "hi" x', 'di"', 'say "|" x', 'hi'),
    ('a "b\\"c|" d', 'di"', 'a "|" d', 'b\\"c'),
    ('"a" |"b"', 'di"', '"a" "|"', 'b'),
    ('""|', 'di"', '"|"', ''),
    ('f(a, |b) c', 'di(', 'f(|) c', 'a, b'),
    ('f(a, |b) c', 'da(', 'f| c', '(a, b)'),
    ('f(a, |b) c', 'dib', 'f(|) c', 'a, b'),
    ('f(a, |b) c', 'dab', 'f| c', '(a, b)'),
    ('f(a, (b|)) c', 'd2i(', 'f(|) c', 'a, (b)'),
    ('|f(a) b', 'di(', 'f(|) b', 'a'),
    ('[1, |2]', 'di[', '[|]', '1, 2'),
    ('[1, |2]', 'da]', '|', '[1, 2]'),
    ('x{ |y }', 'diB', 'x{|}', ' y '),
    ('x{ |y }', 'da{', '|x', '{ y }'),
    ('{\n  a|b\n}', 'di{', '{\n|}', '  ab\n'),
    ('{\n  a|b\n}', 'da}', '|', '{\n  ab\n}\n'),
    ('f(|)', 'di(', 'f(|)', ''),
    ('|abc', 'di(', '|abc', ''),
    ('a (b) |c', 'di)', 'a (b) |c', ''),
    ('foo b|ar', 'ciwX<esc>', 'foo |X', 'bar'),
    ('say "he|llo"', 'ci"X<esc>', 'say "|X"', 'hello'),
    ('f(a|b)', 'yi(', 'f(|ab)', 'ab'),
]

COUNTS = [
    ('|a b c d e f g h', '2d3w', '|g h', 'a b c d e f '),
    ('|a b c d e f g h', '3dw', '|d e f g h', 'a b c '),
    ('|a b c d e f g h', 'd3w', '|d e f g h', 'a b c '),
    ('|abcdef', '3x', '|def', 'abc'),
    ('|abc', '10x', '|', 'abc'),
    ('|a\nb\nc\nd\ne', '2d2d', '|e', 'a\nb\nc\nd\n'),
    ('abc|', '2<del>', 'ab|c', ''),
    ('|abcdef', '12<del>x', '|bcdef', 'a'),
    ('|abc def', '2yw$p', 'abc defabc de|f', 'abc def'),
    ('|a b c d', '0<del>w', ' |b c d', 'a'),
]


@pytest.mark.parametrize(("before", "keys", "after", "reg"), cases(MODES))
def test_insert_commands_and_leaving_insert_mode(before: str, keys: str, after: str, reg: str) -> None:
    """i a I A o O with counts; Escape moves one left."""
    check(before, keys, after, reg)


@pytest.mark.parametrize(("before", "keys", "after", "reg"), cases(DELETE))
def test_delete(before: str, keys: str, after: str, reg: str) -> None:
    """d with motions, x X D dd, and vim's rules for where a delete starts and ends."""
    check(before, keys, after, reg)


@pytest.mark.parametrize(("before", "keys", "after", "reg"), cases(CHANGE))
def test_change(before: str, keys: str, after: str, reg: str) -> None:
    """c with motions, cw as ce, cc C s S, with counts."""
    check(before, keys, after, reg)


@pytest.mark.parametrize(("before", "keys", "after", "reg"), cases(YANK))
def test_yank(before: str, keys: str, after: str, reg: str) -> None:
    """y with motions and objects, yy Y; where the cursor goes after."""
    check(before, keys, after, reg)


@pytest.mark.parametrize(("before", "keys", "after", "reg"), cases(SHIFT))
def test_shift(before: str, keys: str, after: str, reg: str) -> None:
    """>> << > < by two spaces, blank lines left alone."""
    check(before, keys, after, reg)


@pytest.mark.parametrize(("before", "keys", "after", "reg"), cases(SMALL))
def test_replace_tilde_and_join(before: str, keys: str, after: str, reg: str) -> None:
    """r ~ J, with counts, and their refusals."""
    check(before, keys, after, reg)


@pytest.mark.parametrize(("before", "keys", "after", "reg"), cases(OBJECTS))
def test_text_objects(before: str, keys: str, after: str, reg: str) -> None:
    """iw aw iW aW, the quote objects and the bracket objects, with counts."""
    check(before, keys, after, reg)


@pytest.mark.parametrize(("before", "keys", "after", "reg"), cases(COUNTS))
def test_counts(before: str, keys: str, after: str, reg: str) -> None:
    """Counts on both sides of an operator, and Delete taking back a digit."""
    check(before, keys, after, reg)

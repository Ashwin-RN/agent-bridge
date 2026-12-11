"""abc's vim keys for the prompt box: put, undo, repeat and the visual modes, against vim itself. Every row is the box
with `|` at the cursor, the keys, and what vim 9.0 (`vim -u NONE -N`, with `shiftwidth=2 expandtab nojoinspaces
whichwrap=` and an empty unnamed register) showed after them: the text with the cursor, and the unnamed register as
`getreg()` gives it, a linewise one ending in a newline. Every row ends in normal mode. The helpers are in
`test_chat_vim.py`.
"""

from __future__ import annotations

import pytest
from test_chat_vim import cases, check

PUT = [
    ('abc |def', 'ylp', 'abc d|def', 'd'),
    ('abc |def', 'ylP', 'abc |ddef', 'd'),
    ('abc |def', 'yl3p', 'abc ddd|def', 'd'),
    ('abc |def\nx', 'yyp', 'abc def\n|abc def\nx', 'abc def\n'),
    ('abc |def\nx', 'yyP', '|abc def\nabc def\nx', 'abc def\n'),
    ('abc\nde|f', 'yyp', 'abc\ndef\n|def', 'def\n'),
    ('abc\nde|f', 'yy2p', 'abc\ndef\n|def\ndef', 'def\n'),
    ('a|bc\nx', 'yjjp', 'abc\nx\n|abc\nx', 'abc\nx\n'),
    ('abc |def', 'dwP', 'abcde|f ', 'def'),
    ('ab|c\nd', 'vjyp', 'abc|c\nd\nd', 'c\nd'),
    ('ab|c\nd', 'vjyP', 'ab|c\ndc\nd', 'c\nd'),
    ('|', 'p', '|', ''),
    ('abc |def', 'xp', 'abc e|df', 'd'),
    ('a|b\ncd', 'ddp', 'cd\n|ab', 'ab\n'),
    ('ab|\ncd', 'ddP', '|ab\ncd', 'ab\n'),
    ('|ab', 'yl$p', 'ab|a', 'a'),
    ('|', 'yyp', '\n|', '\n'),
]

UNDO = [
    ('abc |def', 'xu', 'abc |def', 'd'),
    ('abc |def', 'dwu', 'abc |def', 'def'),
    ('abc |def', 'xxxuu', 'abc |ef', 'f'),
    ('abc |def', 'x2u', 'abc |def', 'd'),
    ('abc |def', 'u', 'abc |def', ''),
    ('abc |def', 'Axyz<esc>u', 'abc de|f', ''),
    ('abc |def\nghi', 'oxyz<esc>u', 'abc |def\nghi', ''),
    ('abc\nd|ef', 'Oxyz<esc>u', 'abc\nd|ef', ''),
    ('  abc |def\nghi', 'ddu', '  |abc def\nghi', '  abc def\n'),
    ('  abc |def\nghi', '>>u', '  |abc def\nghi', ''),
    ('abc |def', '<<u', '|abc def', ''),
    ('a|bc\ndef', 'Ju', 'a|bc\ndef', ''),
    ('abc |def', 'cwX<esc>u', 'abc |def', 'def'),
    ('abc |def', 'ylpu', 'abc |def', 'd'),
    ('abc |def\nx', 'yypu', 'abc |def\nx', 'abc def\n'),
    ('abc |def\nx\ny', '2ccZ<esc>u', 'abc def\n|x\ny', 'abc def\nx\n'),
    ('abc |def', 'vlldu', 'abc |def', 'def'),
    ('abc |def', '~u', 'abc |def', ''),
    ('abc |def', 'ixx<esc>uu', 'abc |def', ''),
    ('abc |def', 'xxx3u', 'abc |def', 'f'),
    ('ab|c\n\n\nx', 'o<esc>u', 'ab|c\n\n\nx', ''),
]

REPEAT = [
    ('|a b c d e', 'dw.', '|c d e', 'b '),
    ('|a b c d e', 'dw2.', '|d e', 'b c '),
    ('|a b c d e', '2dw.', '|e', 'c d '),
    ('|a b c d e', '2dw3.', '|', 'c d e'),
    ('|abcdef', 'x..', '|def', 'c'),
    ('|foo bar baz', 'cwX<esc>w.', 'X |X baz', 'bar'),
    ('|foo bar baz', 'ciwX<esc>w.', 'X |X baz', 'bar'),
    ('|abc', 'ix<esc>.', '|xxabc', ''),
    ('|abc', 'Axy<esc>.', 'abcxyx|y', ''),
    ('|abc\ndef', 'Ax<esc>j.', 'abcx\ndef|x', ''),
    ('|abc\ndef', 'ox<esc>.', 'abc\nx\n|x\ndef', ''),
    ('|abc', '3ix<esc>.', 'xxxx|xxabc', ''),
    ('|abc', '2ix<esc>3.', 'xxx|xxabc', ''),
    ('|abcdef', 'rxl.', 'x|xcdef', ''),
    ('|abcdef', '~.', 'AB|cdef', ''),
    ('|a\nb\nc\nd', 'J.', 'a b| c\nd', ''),
    ('|ab\ncd', '>>j.', '  ab\n  |cd', ''),
    ('|abc def ghi', 'vld.', '|def ghi', 'c '),
    ('|abc\ndef\nghi\njkl', 'Vjd.', '|', 'ghi\njkl\n'),
    ('|abc def ghi', 'vlcX<esc>w.', 'Xc |Xf ghi', 'de'),
    ('|abc def ghi', 'vlU.', '|ABc def ghi', ''),
    ('|ab\ncd\nef', 'Vj>.', '    |ab\n    cd\nef', ''),
    ('|abc def', '.', '|abc def', ''),
    ('|abc def', 'yw.', '|abc def', 'abc '),
    ('|abc def', 'ylp.', 'aa|abc def', 'a'),
    ('|abc\ndef', 'ddu.', '|def', 'abc\n'),
    ('|abc def ghi', 'dwu.', '|def ghi', 'abc '),
    ('|ab\ncd', 'a<cr><esc>.', 'a\nb\n|\ncd', ''),
    ('|abc', 'ixy<bs><esc>.', '|xxabc', ''),
    ('|abc def ghi', 'ywwviwp.', 'abc abc|hi', '  g'),
]

VISUAL = [
    ('abc |def ghi', 'vlld', 'abc | ghi', 'def'),
    ('abc |def ghi', 'vhhd', 'ab|ef ghi', 'c d'),
    ('abc |def\nghi', 'vjd', 'abc| ', 'def\nghi'),
    ('abc |def\nghi', 'v$d', 'abc |ghi', 'def\n'),
    ('abc |def\nghi', 'v$y', 'abc |def\nghi', 'def\n'),
    ('abc |def\nghi', 'vjy', 'abc |def\nghi', 'def\nghi'),
    ('abc |def\nghi', 'Vd', '|ghi', 'abc def\n'),
    ('abc |def\nghi\njkl', 'Vjd', '|jkl', 'abc def\nghi\n'),
    ('abc |def\nghi', 'Vy', '|abc def\nghi', 'abc def\n'),
    ('  abc |def\nghi', 'Vjy', '|  abc def\nghi', '  abc def\nghi\n'),
    ('abc\n  gh|i', 'Vky', 'ab|c\n  ghi', 'abc\n  ghi\n'),
    ('abc |def', 'vllx', 'abc| ', 'def'),
    ('abc |def', 'vllcX<esc>', 'abc |X', 'def'),
    ('abc |def', 'vllsX<esc>', 'abc |X', 'def'),
    ('abc |def\nghi', 'VcX<esc>', '|X\nghi', 'abc def\n'),
    ('abc |def\nghi', 'VjSX<esc>', '|X', 'abc def\nghi\n'),
    ('abc |def', 'vll~', 'abc |DEF', ''),
    ('abc |DEF', 'vllu', 'abc |def', ''),
    ('abc |def', 'vllU', 'abc |DEF', ''),
    ('abc |def', 'vllrx', 'abc |xxx', ''),
    ('abc |def\nghi', 'Vjrx', '|xxxxxxx\nxxx', ''),
    ('ab|c\nd\ne', 'vjJ', 'abc| d\ne', ''),
    ('ab|c\nd\ne', 'VJ', 'abc| d\ne', ''),
    ('ab|c\nd', 'vjjJ', 'abc| d', ''),
    ('ab|c\nd', 'v>', '  |abc\nd', ''),
    ('ab|c\nd', 'Vj2>', '    |abc\n    d', ''),
    ('  ab|c\n  d', 'Vj<', '|abc\nd', ''),
    ('abc |def ghi', 'vllolld', 'abc de| ghi', 'f'),
    ('abc |def ghi', 'vlloh d', 'abc | ghi', 'def'),
    ('abc |def\nghi', 'vVd', '|ghi', 'abc def\n'),
    ('abc |def\nghi', 'Vvd', 'abc |ef\nghi', 'd'),
    ('abc |def', 'vv', 'abc |def', ''),
    ('abc |def', 'VV', 'abc |def', ''),
    ('abc |def', 'viwd', 'abc| ', 'def'),
    ('abc |def ghi', 'vawd', 'abc |ghi', 'def '),
    ('abc |def ghi', 'viwiwiwd', 'abc| ', 'def ghi'),
    ('f(a |b) c', 'vi(d', 'f(|) c', 'a b'),
    ('f(a |b) c', 'va(d', 'f| c', '(a b)'),
    ('f((a |b)) c', 'vi(i(d', 'f(|) c', '(a b)'),
    ('x "a |b" y', 'vi"d', 'x "|" y', 'a b'),
    ('x "a |b" y', 'va"d', 'x |y', '"a b" '),
    ('abc |def ghi', 'Viwd', 'abc | ghi', 'def'),
    ('abc |def ghi', 'vllXu', '|abc def ghi', 'abc def ghi\n'),
    ('abc |def\nghi', 'vDu', '|abc def\nghi', 'abc def\n'),
    ('abc |def\nghi', 'vYP', '|abc def\nabc def\nghi', 'abc def\n'),
    ('abc |def ghi', 'ywwvep', 'abc def def| ', 'ghi'),
    ('abc |def ghi', 'ywwveP', 'abc def def| ', 'def '),
    ('abc |def\nx', 'yywvep', 'abc def\n\n|abc def\n', 'x'),
    ('abc |def\nx\ny', 'ylVjp', '|d\ny', 'abc def\nx\n'),
    ('abc |def\nx', 'yyjVp', 'abc def\n|abc def', 'x\n'),
    ('|abc', 'Vd', '|', 'abc\n'),
    ('abc\n|def', 'vk$d', 'abc|ef', '\nd'),
    ('abc |def', 'vlll<esc>', 'abc de|f', ''),
    ('abc |def', '3vd', 'abc| ', 'def'),
    ('abc |def\nghi\njk', '2Vd', '|jk', 'abc def\nghi\n'),
]


@pytest.mark.parametrize(("before", "keys", "after", "reg"), cases(PUT))
def test_put(before: str, keys: str, after: str, reg: str) -> None:
    """p P of characters and lines, with counts, and where the cursor lands."""
    check(before, keys, after, reg)


@pytest.mark.parametrize(("before", "keys", "after", "reg"), cases(UNDO))
def test_undo(before: str, keys: str, after: str, reg: str) -> None:
    """u undoes one change at a time and puts the cursor where vim does."""
    check(before, keys, after, reg)


@pytest.mark.parametrize(("before", "keys", "after", "reg"), cases(REPEAT))
def test_dot_repeats_the_last_change(before: str, keys: str, after: str, reg: str) -> None:
    """. with and without a new count, after inserts and visual operators."""
    check(before, keys, after, reg)


@pytest.mark.parametrize(("before", "keys", "after", "reg"), cases(VISUAL))
def test_visual_modes(before: str, keys: str, after: str, reg: str) -> None:
    """v and V with motions, objects, o, every operator, p P and a count before v."""
    check(before, keys, after, reg)

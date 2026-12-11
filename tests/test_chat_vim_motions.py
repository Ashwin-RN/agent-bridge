"""abc's vim keys for the prompt box: the motions, against vim itself. Every row is the box with `|` at the cursor,
the keys, and what vim 9.0 (`vim -u NONE -N`, with `shiftwidth=2 expandtab nojoinspaces whichwrap=` and an empty
unnamed register) showed after them: the text with the cursor, and the unnamed register as `getreg()` gives it, a
linewise one ending in a newline. Every row ends in normal mode. The helpers are in `test_chat_vim.py`.
"""

from __future__ import annotations

import pytest
from test_chat_vim import cases, check

HJKL = [
    ('ab|cd', 'h', 'a|bcd', ''),
    ('ab|cd', '5h', '|abcd', ''),
    ('|abcd', 'h', '|abcd', ''),
    ('ab|cd', 'l', 'abc|d', ''),
    ('ab|cd', '9l', 'abc|d', ''),
    ('abc|d', 'l', 'abc|d', ''),
    ('ab|cd', ' ', 'abc|d', ''),
    ('ab|cd', '<bs>', 'a|bcd', ''),
    ('ab|cd', '<left>', 'a|bcd', ''),
    ('ab|cd', '<right>', 'abc|d', ''),
    ('ab|c\ndef', ' ', 'ab|c\ndef', ''),
    ('abc\n|def', '<bs>', 'abc\n|def', ''),
    ('ab|cd\nef\nghij', 'j', 'abcd\ne|f\nghij', ''),
    ('ab|cd\nef\nghij', 'jj', 'abcd\nef\ngh|ij', ''),
    ('abc|d\nef\nghij', '2j', 'abcd\nef\nghi|j', ''),
    ('abcd\nef\nghi|j', 'kk', 'abc|d\nef\nghij', ''),
    ('abcd\nef\nghi|j', '5k', 'abc|d\nef\nghij', ''),
    ('ab|cd\n\nghij', 'jj', 'abcd\n\ngh|ij', ''),
    ('ab|cd\nef', '<down>', 'abcd\ne|f', ''),
    ('abcd\nef|', '<up>', 'a|bcd\nef', ''),
    ('abc|d\nx\nabcdef', '$jj', 'abcd\nx\nabcde|f', ''),
    ('a\tb|c\nabcdefghijk', 'j', 'a\tbc\nabcdefghi|jk', ''),
    ('abcdefghi|jk\na\tbc', 'j', 'abcdefghijk\na\tb|c', ''),
    ('|', 'l', '|', ''),
    ('|', 'h', '|', ''),
]

WORDS = [
    ('|foo bar baz', 'w', 'foo |bar baz', ''),
    ('|foo bar baz', '2w', 'foo bar |baz', ''),
    ('|foo bar baz', '9w', 'foo bar ba|z', ''),
    ('foo bar ba|z', 'w', 'foo bar ba|z', ''),
    ('|foo.bar baz', 'w', 'foo|.bar baz', ''),
    ('|foo.bar baz', 'W', 'foo.bar |baz', ''),
    ('foo b|ar\n\nbaz', 'w', 'foo bar\n|\nbaz', ''),
    ('foo b|ar\n\nbaz', '2w', 'foo bar\n\n|baz', ''),
    ('foo |bar\n  baz', 'w', 'foo bar\n  |baz', ''),
    ('|foo bar', 'e', 'fo|o bar', ''),
    ('f|oo bar', 'e', 'fo|o bar', ''),
    ('fo|o bar', 'e', 'foo ba|r', ''),
    ('fo|o\n\n bar', 'e', 'foo\n\n ba|r', ''),
    ('|foo.bar', 'E', 'foo.ba|r', ''),
    ('foo ba|r', 'b', 'foo |bar', ''),
    ('foo |bar', 'b', '|foo bar', ''),
    ('foo\n\n|bar', 'b', 'foo\n|\nbar', ''),
    ('foo\n\n|bar', '2b', '|foo\n\nbar', ''),
    ('foo.bar b|az', 'B', 'foo.bar |baz', ''),
    ('foo.bar b|az', '2b', 'foo.|bar baz', ''),
    ('|foo', 'b', '|foo', ''),
    ('foo ba|r', 'e', 'foo ba|r', ''),
    ('x y\n|z', 'b', 'x |y\nz', ''),
    ('a  |  b', 'w', 'a    |b', ''),
    ('a  |  b', 'e', 'a    |b', ''),
    ('a  |  b', 'b', '|a    b', ''),
    ('é|tat ok', 'w', 'état |ok', ''),
    ('|a_b-c', 'w', 'a_b|-c', ''),
]

LINES = [
    ('  ab|c  ', '0', '|  abc  ', ''),
    ('  ab|c  ', '^', '  |abc  ', ''),
    ('  ab|c  ', '$', '  abc | ', ''),
    ('  a|bc\nde\nf', '2$', '  abc\nd|e\nf', ''),
    ('  a|bc\nde', '3$', '  abc\nd|e', ''),
    ('ab|c', '<home>', '|abc', ''),
    ('|abc', '<end>', 'ab|c', ''),
    ('   |  ', '^', '    | ', ''),
    ('|', '$', '|', ''),
    ('ab\n  c|d\nef', 'gg', '|ab\n  cd\nef', ''),
    ('ab\n  cd\n  e|f', 'gg', '|ab\n  cd\n  ef', ''),
    ('ab|\n  cd\n  ef', 'G', 'ab\n  cd\n  |ef', ''),
    ('ab\n  cd\n|ef', '2G', 'ab\n  |cd\nef', ''),
    ('ab\n  cd\n|ef', '9G', 'ab\n  cd\n|ef', ''),
    ('ab\n  cd\n|ef', '2gg', 'ab\n  |cd\nef', ''),
    ('a|b\ncd\nef\ngh', '50%', 'ab\n|cd\nef\ngh', ''),
]

FIND = [
    ('|a,b,c,d', 'f,', 'a|,b,c,d', ''),
    ('|a,b,c,d', '2f,', 'a,b|,c,d', ''),
    ('|a,b,c,d', '9f,', '|a,b,c,d', ''),
    ('a,b,c,|d', 'F,', 'a,b,c|,d', ''),
    ('a,b,c,|d', '2F,', 'a,b|,c,d', ''),
    ('|a,b,c,d', 't,', '|a,b,c,d', ''),
    ('a|,b,c,d', 't,', 'a,|b,c,d', ''),
    ('a,b,c,|d', 'T,', 'a,b,c,|d', ''),
    ('|a,b,c,d', 'f,;', 'a,b|,c,d', ''),
    ('|a,b,c,d', 'f,;,', 'a|,b,c,d', ''),
    ('|a,b,c,d', 't,;', 'a,|b,c,d', ''),
    ('a,b,c,|d', 'T,;', 'a,b,|c,d', ''),
    ('|a,b,c,d', 'fz', '|a,b,c,d', ''),
    ('|abc', ';', '|abc', ''),
    ('|a\tb', 'f<tab>', 'a|\tb', ''),
    ('|a,b,c,d', 'f,2;', 'a,b,c|,d', ''),
    ('a,b,c|,d', 'F,,', 'a,b,c|,d', ''),
]

PERCENT = [
    ('|(a [b] c)', '%', '(a [b] c|)', ''),
    ('(a [b] c|)', '%', '|(a [b] c)', ''),
    ('(a |[b] c)', '%', '(a [b|] c)', ''),
    ('x |y (a) b', '%', 'x y (a|) b', ''),
    ('|{\n  a\n}', '%', '{\n  a\n|}', ''),
    ('|abc', '%', '|abc', ''),
    ('|((a)', '%', '|((a)', ''),
    ('a (b|) c', '%', 'a |(b) c', ''),
    ('(a) b|', '%', '(a) |b', ''),
]


@pytest.mark.parametrize(("before", "keys", "after", "reg"), cases(HJKL))
def test_h_j_k_l_space_backspace_and_the_arrows(before: str, keys: str, after: str, reg: str) -> None:
    """Left and right stop at the line's ends; j and k keep the column they aim for."""
    check(before, keys, after, reg)


@pytest.mark.parametrize(("before", "keys", "after", "reg"), cases(WORDS))
def test_word_motions(before: str, keys: str, after: str, reg: str) -> None:
    """w b e W B E, with counts, across lines, blank lines and punctuation."""
    check(before, keys, after, reg)


@pytest.mark.parametrize(("before", "keys", "after", "reg"), cases(LINES))
def test_line_motions(before: str, keys: str, after: str, reg: str) -> None:
    """0 ^ $ Home End gg G and N%, with counts."""
    check(before, keys, after, reg)


@pytest.mark.parametrize(("before", "keys", "after", "reg"), cases(FIND))
def test_find_motions(before: str, keys: str, after: str, reg: str) -> None:
    """f F t T and ; , with counts; a character not on the line moves nothing."""
    check(before, keys, after, reg)


@pytest.mark.parametrize(("before", "keys", "after", "reg"), cases(PERCENT))
def test_percent_jumps_to_the_matching_bracket(before: str, keys: str, after: str, reg: str) -> None:
    """% from a bracket or from before one on the line."""
    check(before, keys, after, reg)

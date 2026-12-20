"""The `/mcp` guard (`mcp_edit.mcp_kind`): which texts hold an `/mcp` line, so that they are never saved in the history,
queued, steered, drawn as a message or sent; the classes of characters that show nothing and hide none; and the
guard's cost on a long paste. `abc -p`'s refusal of such a message is in `test_chat_mcp_command.py`.
"""

from __future__ import annotations

import itertools
import re
import sys
import time
import unicodedata
from pathlib import Path

import pytest

from agent_bridge.chat import mcp_edit
from agent_bridge.chat.history import History

SECRET = "s3cret-value"
ADD = f"/mcp add --env TOKEN={SECRET} probe npx -y pkg"
MIXED = f"please look\n{ADD}"
BROKEN = f"/mcp\nadd --env TOKEN={SECRET} probe npx -y pkg"  # a line break between the command and its word
EDIT, OTHER, MIX = mcp_edit.EDIT, mcp_edit.OTHER, mcp_edit.MIXED
HELD = "held"  # any of the three
SEPARATORS = [chr(code) for code in (0x1C, 0x1D, 0x1E, 0x1F)]  # control characters Python calls whitespace
UNSEEN = ["\u200b", "\u2060", "\u00ad", "\x7f", "\ufeff", "\x00"]  # format and control characters, drawn as nothing


def _separator_rows() -> list[tuple[str, str | None]]:
    """A terminal draws these four as nothing, and Python reads them as whitespace (three of them as line breaks):
    `/m?cp add` with one in the word was another word to the guard, and went to the agent."""
    tail = f"add --env T={SECRET} p npx"
    rows: list[tuple[str, str | None]] = []
    for ch in SEPARATORS:
        rows += [(text, HELD) for text in (f"/m{ch}cp {tail}", f"/mc{ch}p {tail}", f"/{ch}m{ch}c{ch}p{ch}{tail}",
                                           f"/m{ch}cp\n{tail}", f"see this\n/m{ch}c\u200bp {tail}")]
        rows += [(text, None) for text in (f"/mcpx{ch} y", f"/mc{ch}px y", f"/mcp{ch}", f"a{ch}b / c", f"/m{ch}cpadd x")]
    return rows


z, w = "\u200b", "\u2060"
ROWS: list[tuple[str, str | None]] = [
    # any case and spacing
    ("/mcp add x y", HELD), ("/MCP Add x y", HELD), ("  /mcp   remove x", HELD), ("/ mcp add", HELD),
    ("/mcp\tremove", HELD), ("/mcp add", HELD), ("/Mcp REMOVE --scope user x\nmore", HELD), ("/mcp list", HELD),
    ("/mcp addx y", HELD),
    # other lines
    ("/mcp", None), ("/mcpadd x", None), ("hello /mcp add x y", None), ("mcp add x", None), ("/mcpremove x", None),
    ("/model", None),
    # characters that show nothing
    (f"\u200e{ADD}", EDIT),  # a left-to-right mark before the slash
    (f"\u00ad\u2066 {ADD}", EDIT),  # a soft hyphen and a direction isolate
    (f"\x1f{ADD}", EDIT),  # a control character
    (f"/\u200bmcp add --env T={SECRET} probe npx", OTHER),  # a zero-width space inside the word
    (f"/mcp\u200badd --env T={SECRET} probe npx", OTHER),  # and right after it
    (f"/m\u2060cp add --env T={SECRET} probe npx", OTHER),  # a word joiner between its letters
    (f"/mcp\u00a0add --env T={SECRET} probe npx", EDIT),  # a no-break space is a space
    (f"/mcp: --env T={SECRET}", OTHER),
    (f"hello\n\u200f/mcp\u200b add --env T={SECRET} probe npx", MIX),
    ("/mcp\u200b", None), ("/mcp \u200e\u00a0", None), ("/mcpx add y", None), ("/mcp-servers list", None),
    # an /mcp line on any of a text's lines
    (ADD, EDIT), (f"\ufeff\u200b  {ADD}", EDIT), (f"/MCP ad --env T={SECRET} x", OTHER),
    ("/mcp add-json probe {}", OTHER), (MIXED, MIX), (f"{ADD}\r\nthanks", MIX),
    ("hi\u2028/mcp list", MIX),  # U+2028 is a line break: `/mcp list` stands on a line of its own
    ("/mcp", None), ("/mcp   ", None), ("see /mcp add x", None),
    # a line break after the command
    (BROKEN, MIX), ("/mcp\r\n  remove probe", MIX), (f"/\nmcp add --env T={SECRET} p npx", MIX),
    (f"hello\n  /mcp\n\nadd --env T={SECRET} p npx", MIX), (f"/mcp\u2028add --env T={SECRET} p npx", MIX),
    ("/mcp\n", None), ("\n\n/mcp\n  \n", None), ("hello\n/mcpx\nadd y", None),
    # characters that show nothing, and a line break
    (f"/m{z}cp{w}\nadd --env T={SECRET} p npx", HELD), (f"/{z}\n{w}m{z}cp{w}add --env T={SECRET} p npx", HELD),
    (f"{w}/{z}{w}\n\n{z}\n m{z}c{w}p{z}\n{w}add p npx", HELD), (f"/{z}m{w}c{z}p\n{w}\n{z}add p npx", HELD),
    *_separator_rows(),
]


@pytest.mark.parametrize(("text", "kind"), ROWS)
def test_which_texts_hold_an_mcp_line(text: str, kind: str | None) -> None:
    found = mcp_edit.mcp_kind(text)
    assert (found is not None) if kind == HELD else (found == kind)


def test_every_text_the_first_guard_held_is_still_held() -> None:
    """The guard this part first had matched `/mcp add` across any whitespace. Over every text of up to five pieces
    from a small alphabet, whatever that one held, `mcp_kind` holds."""
    first = re.compile(r"\s*/\s*mcp\s+(add|remove)(?=\s|$)", re.IGNORECASE)
    pieces = ("/", "mcp", "MCP", "add", "remove", " ", "\n", "\r\n", "\t", "\u200b", "x")
    missed = [text for size in range(1, 6) for parts in itertools.product(pieces, repeat=size)
              if first.match(text := "".join(parts)) and mcp_edit.mcp_kind(text) is None]
    assert missed == []


# --- whole classes of characters --------------------------------------------------------------------------------------


def _of(*kinds: str) -> list[str]:
    """Every character of these Unicode categories."""
    return [chr(n) for n in range(sys.maxunicode + 1) if unicodedata.category(chr(n)) in kinds]


def test_every_format_control_and_separator_character_before_the_slash_hides_no_mcp_line() -> None:
    """Not named samples: every character Unicode calls a format character, a control character or a separator."""
    characters = _of("Cf", "Cc", "Zs", "Zl", "Zp")
    assert len(characters) > 200
    missed = [f"U+{ord(ch):04X}" for ch in characters
              if mcp_edit.mcp_kind(f"{ch}/mcp add --env T={SECRET} p npx") is None]
    assert missed == []


def test_every_format_and_control_character_inside_the_command_hides_no_mcp_line() -> None:
    """Right after the slash and right after the word: every format and control character (a line break there is
    read as a space). Between the word's letters: every one that shows nothing; a space, a tab or a line break
    there shows, and makes another word of it."""
    characters = _of("Cf", "Cc")
    unseen = [ch for ch in characters if not ch.isspace()]
    assert len(characters) > 200 and len(unseen) > 180
    missed = [f"U+{ord(ch):04X} {where}" for ch in characters for where, text in (
        ("after the slash", f"/{ch}mcp add --env T={SECRET} p npx"),
        ("after the word", f"/mcp{ch}add --env T={SECRET} p")) if mcp_edit.mcp_kind(text) is None]
    missed += [f"U+{ord(ch):04X} in the word" for ch in unseen
               if mcp_edit.mcp_kind(f"/m{ch}cp add --env T={SECRET} p npx") is None]
    assert missed == []


def _placed(base: str, gaps: tuple[int, ...]) -> str:
    """`base` with one unseen character put in before each of the places `gaps` (a place may be named twice)."""
    out = []
    for at in range(len(base) + 1):
        out.extend(UNSEEN[(at + n) % len(UNSEEN)] for n in range(gaps.count(at)))
        out.append(base[at:at + 1])
    return "".join(out)


def _gaps(places: range, most: int) -> list[tuple[int, ...]]:
    return [gaps for count in range(1, most + 1) for gaps in itertools.combinations_with_replacement(places, count)]


def test_no_placing_of_up_to_three_unseen_characters_hides_an_mcp_line() -> None:
    """The guard read a line twice, with every such character as nothing and with every one as a space: `/m?cp?add`
    reads as `/mcp add` only with the first as nothing and the second as a space, and went to the agent."""
    tail = f"add --env T={SECRET} probe npx"
    spaced, joined = f"/mcp {tail}", f"/mcp{tail}"  # with its space, and with an unseen character in its place
    missed = [repr(text) for gaps in _gaps(range(6), 3) for text in [_placed(spaced, gaps)]
              if mcp_edit.mcp_kind(text) is None]
    # Without the space the line is /mcp add only when one of them stands right after the word.
    missed += [repr(text) for gaps in _gaps(range(5), 3) if 4 in gaps for text in [_placed(joined, gaps)]
               if mcp_edit.mcp_kind(text) is None]
    assert missed == []
    for text in (_placed(spaced, (2, 4)), _placed(joined, (2, 4)), _placed(joined, (1, 3, 4))):
        assert mcp_edit.mcp_kind(f"see this\n{text}") == MIX


def test_another_command_and_a_bare_mcp_stay_free_with_unseen_characters_in_them() -> None:
    """`/mcpadd` and `/mcpx` are other words however they are written, and `/mcp` alone lists the servers."""
    free = ["/mcpadd x", "/mcpx y", "/mcp", "/mc p add x", "/m cp add x", "a/mcp add x"]
    free += [_placed("/mcpadd --env T=1 p npx", gaps) for gaps in _gaps(range(4), 3)]  # none right after the word
    free += [_placed("/mcpx y", gaps) for gaps in _gaps(range(4), 2)]
    free += [_placed("/mcp", gaps) for gaps in _gaps(range(5), 3)]  # nothing that shows comes after it
    free += [f"/mc{u}px y" for u in UNSEEN] + [f"/mcp-{u}x y" for u in UNSEEN] + [f"/mcp_x{u} y" for u in UNSEEN]
    found = [repr(text) for text in free if mcp_edit.mcp_kind(text) is not None]
    assert found == []


# --- the guard's cost ---------------------------------------------------------------------------------------------------


def test_the_guard_on_a_long_paste_takes_time_in_step_with_its_length() -> None:
    """A paste of thousands of lines was read once per line from that line on: seconds for 300 lines, and the screen
    held meanwhile. Each text here took minutes that way, plain or full of characters that show nothing."""
    paste = "\n".join(f"line {n}: see src/a/b.py and /etc/hosts, é / alone" for n in range(6000))
    lone_slash = "/\n" + "\n" * 6000 + "mcp add probe npx"
    slashes = ("/\n" + "\n" * 40) * 300
    line = "\u200b/\u200bm\u2060c\u200bpx " + "\u200b\u2060" * 40 + " é"
    unseen_paste = "\n".join([line] * 6000)
    one = "\u200b" * 400_000 + "/" + "\u2060" * 400_000 + "m\u200bcp" + "\u200b" * 400_000 + "add p npx"
    began = time.perf_counter()
    assert mcp_edit.mcp_kind(paste) is None
    assert mcp_edit.mcp_kind(f"{paste}\n/mcp add probe npx") == MIX  # still found, at its end
    assert mcp_edit.mcp_kind(lone_slash) == MIX  # the slash alone, the word far below it
    assert mcp_edit.mcp_kind(slashes) is None
    assert time.perf_counter() - began < 5.0
    began = time.perf_counter()
    assert mcp_edit.mcp_kind(unseen_paste) is None
    assert mcp_edit.mcp_kind(f"{unseen_paste}\n/m\u200bcp\u2060add p npx") == MIX
    assert mcp_edit.mcp_kind(one) == OTHER  # held, and never run: its words are not `/mcp add` as typed
    assert time.perf_counter() - began < 5.0


# --- the history --------------------------------------------------------------------------------------------------------


def test_history_keeps_no_text_with_an_mcp_line_in_memory_or_on_disk(tmp_path: Path) -> None:
    history = History(tmp_path / "history.jsonl")
    for text in (ADD, MIXED, f"\ufeff/mcp list {SECRET}", BROKEN):
        history.add(text)
    assert history.entries == [] and not (tmp_path / "history.jsonl").exists()

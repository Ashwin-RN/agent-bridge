"""The working line's moving glyph is plain text: no frame that Unicode gives an emoji form (the `Emoji` property), which a
terminal such as Windows Terminal may draw in colour, and none that is an emoji by default (`Emoji_Presentation`, two
cells wide). Checked against Unicode's own list (`tests/fixtures/unicode/emoji-data-17.txt`), which `unicodedata` does
not hold."""

from __future__ import annotations

import unicodedata
from pathlib import Path

from test_chat_app import FakeClock, make, plain, started, wait_until

from agent_bridge.chat import theme
from agent_bridge.chat.contract import TurnStarted

SIZE = (100, 30)
EMOJI_DATA = Path(__file__).parent / "fixtures" / "unicode" / "emoji-data-17.txt"


def _emoji() -> set[int]:
    """Every code point with an emoji form or an emoji presentation."""
    found: set[int] = set()
    for line in EMOJI_DATA.read_text(encoding="utf-8").splitlines():
        points = line.split("#")[0].split(";")[0].strip()
        if points:
            first, _, last = points.partition("..")
            found.update(range(int(first, 16), int(last or first, 16) + 1))
    return found


def _named(chars: set[str]) -> list[str]:
    return sorted(f"U+{ord(c):04X} {unicodedata.name(c, '?')}" for c in chars)


async def test_the_working_lines_frames_are_plain_and_at_least_three() -> None:
    emoji = _emoji()
    app, orch = make(clock=FakeClock())
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        orch.push(TurnStarted("t1"))
        await wait_until(pilot, lambda: app.working.has_class("on"))
        seen: set[str] = set()
        # every frame the line takes, read from the line as drawn, until it has shown as many as it has
        await wait_until(pilot, lambda: seen.add(plain(app.working)[0]) or len(seen) >= len(set(theme.WORKING_FRAMES)))
    assert len(seen) >= 3
    assert not _named({c for c in seen if ord(c) in emoji})


async def test_the_footers_mode_mark_is_plain() -> None:
    app, _ = make(clock=FakeClock())
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        mark = plain(app.footer_left).split()[0]
    assert mark == theme.PLAN_ICON
    assert not _named({c for c in mark if ord(c) in _emoji()})

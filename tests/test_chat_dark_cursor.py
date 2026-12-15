"""The cursor's cell in the text boxes in abc's dark theme, as a dark terminal shows it: read from the composed screen,
as `test_chat_light_cursor.py` reads it in light (its helpers), with the box drawing its cursor all the time."""

from __future__ import annotations

from pathlib import Path

import pytest
from test_chat_light_cursor import _app, _default_theme, as_shown, cells  # noqa: F401 - the fixture is autouse
from test_chat_themes import contrast

SIZE = (100, 30)
# Dark terminals: (their text colour, their page). Black, Windows Terminal's Campbell and One Half Dark, and a grey.
DARK_TERMINALS = {"black": ("#E6E6E6", "#000000"), "campbell": ("#CCCCCC", "#0C0C0C"),
                  "one half dark": ("#DCDFE4", "#282C34"), "grey": ("#D4D4D4", "#1E1E1E")}


@pytest.mark.parametrize(("where", "vim_on", "normal"), [
    ("prompt box", False, False), ("prompt box", True, False), ("prompt box", True, True),
    ("approval's text box", False, False), ("approval's text box", True, False)])
async def test_in_dark_the_cursors_block_stands_out_and_the_character_on_it_reads(
        tmp_path: Path, where: str, vim_on: bool, normal: bool) -> None:
    """On each dark page the block stands out at 3:1 or more and the character on it reads at 4.5:1 or more."""
    app = _app(tmp_path, "dark", vim_on)
    async with app.run_test(size=SIZE) as pilot:
        found = await cells(pilot, app, where, normal=normal)
    for spot, cell in found.items():
        for terminal, (text, page) in DARK_TERMINALS.items():
            fore, back = as_shown(cell.style, (text, page))
            assert contrast(back, page) >= 3, (spot, terminal, cell.style, round(contrast(back, page), 2))
            assert contrast(fore, back) >= 4.5, (spot, terminal, cell.style, round(contrast(fore, back), 2))

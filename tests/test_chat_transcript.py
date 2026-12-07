"""The long-transcript machinery of the chat screen: far blocks are set aside, and the text in view stays put.

Added after `test_1b` in `test_chat_app.py` failed about one run in eight: a jump into old history
could land some fifty lines off, because the one attempt to put the view back ran before the
thawed blocks above it had their real height.
"""

from __future__ import annotations

import re

from test_chat_app import SIZE, make, screen_text, started, wait_until

from agent_bridge.chat.transcript import BLOCK_SIZE, StepRow


def _top_file(text: str) -> str | None:
    found = re.search(r"Read\(file(\d+)\.py\)", text)
    return found.group(0) if found else None


async def test_text_in_view_stays_put_when_a_thawed_block_above_gets_its_height_late() -> None:
    app, orch = make()
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        scroller = app.transcript
        for start in range(0, 12 * BLOCK_SIZE, BLOCK_SIZE):
            batch = []
            for n in range(start, start + BLOCK_SIZE):
                step = StepRow(f"s{n}", "Read", f"file{n}.py")
                step.finish("\n".join(f"out {n}.{k}" for k in range(5)), failed=False)
                batch.append(step)
            await scroller.add_rows(batch)
        await wait_until(pilot, lambda: sum(block.frozen for block in scroller.blocks) > 5)
        await wait_until(pilot, lambda: scroller.scroll_y >= scroller.max_scroll_y - 1)
        middle = scroller.blocks[6]
        scroller.scroll_to(y=middle.virtual_region.y, animate=False)
        await wait_until(pilot, lambda: not middle.frozen and f"file{6 * BLOCK_SIZE}.py" in screen_text(app))
        await pilot.pause()
        top_before = _top_file(screen_text(app))
        y_before = scroller.scroll_y
        assert top_before is not None

        far = scroller.blocks[1]
        assert far.frozen
        for row in far.children:
            row.set_expanded(True)  # its rows are taller now than when the block was set aside
        top_block = next(block for block in scroller.blocks if block.virtual_region.bottom > y_before)
        scroller._held, scroller._held_y = (top_block, y_before - top_block.virtual_region.y), y_before
        far.thaw()
        scroller._keep_anchor()  # the first attempt, before the block is laid out at its real height

        await wait_until(pilot, lambda: far.region.height > far.frozen_height)  # now it is
        await wait_until(pilot, lambda: scroller.scroll_y > y_before)  # and the view was put back after that
        await pilot.pause()
        assert _top_file(screen_text(app)) == top_before  # the same text is still at the top of the view

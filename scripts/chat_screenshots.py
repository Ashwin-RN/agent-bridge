"""Run `abc --demo` headless at 120x36 and save SVG screenshots of its main states.

    uv run --extra chat python scripts/chat_screenshots.py [OUT_DIR]

Nothing is shown on screen: the app runs in Textual's headless test mode. Each SVG gets a `.txt`
beside it with the same frame as plain text. The prompt history goes to a temporary folder.
"""

from __future__ import annotations

import asyncio
import io
import os
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

from rich.console import Console

from agent_bridge.chat.app import ChatApp
from agent_bridge.chat.contract import SessionOptions
from agent_bridge.chat.demo import demo_orchestrator

SIZE = (120, 36)


def frame_text(app: ChatApp) -> str:
    width, height = app.size
    console = Console(width=width, height=height, file=io.StringIO(), force_terminal=True,
                      color_system="truecolor", record=True, legacy_windows=False)
    console.print(app.screen._compositor.render_update(full=True))
    return console.export_text()


async def wait_for(pilot, condition: Callable[[], bool], timeout: float = 20.0) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            raise TimeoutError("the demo did not reach the expected state")
        await pilot.pause(0.02)


async def shoot(out: Path) -> list[Path]:
    out.mkdir(parents=True, exist_ok=True)
    saved: list[Path] = []
    with tempfile.TemporaryDirectory() as tmp:
        cwd = os.path.join(tmp, "project")
        orchestrator = demo_orchestrator(cwd, delay=0.0)
        app = ChatApp(orchestrator, SessionOptions(cwd=cwd), history_path=Path(tmp) / "history.jsonl")

        async with app.run_test(size=SIZE) as pilot:

            async def save(name: str) -> None:
                await pilot.pause()
                svg = out / f"{name}.svg"
                svg.write_text(app.export_screenshot(title=f"abc: {name}"), encoding="utf-8")
                svg.with_suffix(".txt").write_text(frame_text(app), encoding="utf-8")
                saved.append(svg)

            await wait_for(pilot, lambda: app.ready is not None and len(app.tasks) == 3)
            await save("01_welcome")

            await pilot.press(*"Fix the history bug", "enter")
            await wait_for(pilot, lambda: app.approval.is_open)
            await save("02_streaming_tools_and_diff")
            await save("03_approval")
            await pilot.press("1")
            await wait_for(pilot, lambda: not app.busy)

            await pilot.press(*"Plan the next step", "enter")
            await wait_for(pilot, lambda: app.approval.is_open)
            await save("04_plan_approval")
            await pilot.press("2")
            await wait_for(pilot, lambda: not app.busy)

            await pilot.press("slash")
            await wait_for(pilot, lambda: app.menu.is_open)
            await save("05_slash_menu")
            await pilot.press("escape")
            app.prompt.set_text("")

            await pilot.press("alt+p")
            await wait_for(pilot, lambda: app.choice.is_open)
            await save("06_model_picker")
            await pilot.press("escape")

            orchestrator.delay = 0.3
            await pilot.press(*"Run the whole suite", "enter")
            await wait_for(pilot, lambda: app.busy and bool(app.open_steps))
            await pilot.press(*"Then update the changelog", "enter")
            await wait_for(pilot, lambda: bool(app.queue))
            await save("07_queued_and_tasks")
            await pilot.press("escape")
            await wait_for(pilot, lambda: not app.busy)
    return saved


def main() -> int:
    default = Path(tempfile.gettempdir()) / "abc_shots"
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else default
    for path in asyncio.run(shoot(out)):
        print(path)
    return 0


if __name__ == "__main__":
    sys.exit(main())

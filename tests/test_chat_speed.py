"""Speed of the chat screen on a long transcript while a reply streams.

Timing is taken from the app's own refresh (`call_after_refresh`), not from `pilot.pause()`, which
walks every widget in the test harness and would measure the harness instead of the app. Each
figure is a median over many samples so that a single slow moment on a busy machine does not
decide the result.
"""

from __future__ import annotations

import asyncio
import statistics
import time
from pathlib import Path

import pytest
from textual import events

from agent_bridge.chat.app import ChatApp
from agent_bridge.chat.contract import Activity, Capabilities, SessionOptions, SessionReady, TurnStarted
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.chat.transcript import BLOCK_SIZE, AssistantRow, NoticeRow, StepRow, UserRow
from agent_bridge.stream_events import StreamEvent

SIZE = (120, 36)
LONG = 3000
SHORT = 100
SAMPLES = 40
# A typed key must reach the prompt within this median. People notice lag from about 100 ms; the
# bound sits at that line, and the measured figure (a few milliseconds) leaves headroom for a
# machine that is busy with other work while the suite runs.
KEY_BOUND_S = 0.100
APPEND_RATIO = 3.0


@pytest.fixture(autouse=True)
def _state_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(tmp_path / "state"))


def act(kind: str, **fields: object) -> Activity:
    return Activity(StreamEvent(kind, **fields))  # type: ignore[arg-type]


def make() -> tuple[ChatApp, ScriptedOrchestrator]:
    ready = SessionReady("s", "m", None, None, "/work", Capabilities(), orchestrator="scripted")
    orch = ScriptedOrchestrator(ready, [])
    return ChatApp(orch, SessionOptions(cwd="/work")), orch


async def refreshed(app: ChatApp) -> None:
    done = asyncio.get_running_loop().create_future()
    app.screen.call_after_refresh(lambda: done.done() or done.set_result(None))
    await asyncio.wait_for(done, 30)


async def wait_until(condition, timeout: float = 60.0) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "condition not reached before the deadline"
        await asyncio.sleep(0.005)


def finished_step(n: int) -> StepRow:
    step = StepRow(f"c{n}", "Read", f"f{n}.py")
    step.finish("one\ntwo\nthree", failed=False)
    return step


async def fill(app: ChatApp, upto: int) -> None:
    """Fill the transcript to `upto` rows of every kind: user, assistant Markdown, tool steps, notices.

    A few rows go through the event path; the bulk is mounted a block at a time, the way a resumed
    session would be, so that building 3,000 rows does not dominate the run.
    """
    await app.handle_event(TurnStarted("fill"))
    for n in range(4):
        await app.handle_event(act("message", text=f"Reply {n} with **bold**.\n\n- a\n- b", item_id=f"e{n}-{upto}"))
        await app.handle_event(act("tool_call", tool="Read", input={"file_path": f"/work/e{n}.py"}, item_id=f"ec{n}-{upto}"))
        await app.handle_event(act("tool_result", output="one\ntwo", item_id=f"ec{n}-{upto}", status="ok"))
    batch: list = []
    while app.transcript.row_count + len(batch) < upto:
        k = app.transcript.row_count + len(batch)
        kind = k % 10
        if kind == 0:
            batch.append(AssistantRow(f"m{k}", text=f"Reply {k} with **bold** and `code`.\n\n- a\n- b"))
        elif kind == 1:
            batch.append(UserRow(f"question {k}"))
        elif kind in (2, 3, 4):
            batch.append(finished_step(k))
        else:
            batch.append(NoticeRow(f"notice {k}"))
        if len(batch) == BLOCK_SIZE:
            await app.transcript.add_rows(batch)
            batch = []
    await app.transcript.add_rows(batch)
    await refreshed(app)


class Streamer:
    """Streams a new reply at the bottom through the orchestrator, as a real turn would."""

    def __init__(self, orch: ScriptedOrchestrator) -> None:
        self.orch = orch
        self.sent = 0
        self.item_id = ""
        self.task: asyncio.Task[None] | None = None

    async def _run(self) -> None:
        while True:
            self.orch.push(act("message_delta", text=f"word{self.sent} ", item_id=self.item_id))
            self.sent += 1
            if self.sent % 40 == 0:
                self.orch.push(act("message_delta", text="\n\n", item_id=self.item_id))
            await asyncio.sleep(0.01)

    async def start(self, item_id: str) -> None:
        self.item_id, self.sent = item_id, 0
        self.task = asyncio.create_task(self._run())
        await wait_until(lambda: self.sent > 5)

    async def stop(self) -> None:
        if self.task is not None:
            self.task.cancel()
            try:
                await self.task
            except asyncio.CancelledError:
                pass


async def append_cost(app: ChatApp) -> float:
    samples = []
    for k in range(SAMPLES):
        start = time.perf_counter()
        await app.add_row(NoticeRow(f"measured {k}"))
        await refreshed(app)
        samples.append(time.perf_counter() - start)
    return statistics.median(samples)


async def test_append_at_3000_rows_costs_at_most_three_times_100_rows() -> None:
    """Two rounds of (100 rows, 3,000 rows); each side keeps its best round.

    The two sizes are measured a minute apart, so load from other work on the machine can fall on
    one of them only. Taking each side's best of two rounds compares the app with itself.
    """
    app, orch = make()
    async with app.run_test(size=SIZE):
        await wait_until(lambda: app.ready is not None)
        streamer = Streamer(orch)
        shorts, longs = [], []
        for round_no in range(2):
            await app.transcript.clear_rows()
            await fill(app, SHORT)
            await streamer.start(f"reply-short-{round_no}")
            shorts.append(await append_cost(app))
            await streamer.stop()
            await fill(app, LONG)
            await streamer.start(f"reply-long-{round_no}")
            longs.append(await append_cost(app))
            await streamer.stop()
            assert app.transcript.row_count >= LONG
            assert app.transcript.following
            assert "word5" in app.items[f"reply-long-{round_no}"].text  # a reply really was streaming meanwhile
        short, long = min(shorts), min(longs)
        print(f"append median: {short * 1000:.1f} ms at {SHORT} rows, {long * 1000:.1f} ms at {LONG} rows, "
              f"ratio {long / short:.2f} (rounds: {[round(s * 1000) for s in shorts]} / {[round(s * 1000) for s in longs]})")
        assert long <= APPEND_RATIO * short, f"{long * 1000:.1f} ms at {LONG} rows vs {short * 1000:.1f} ms at {SHORT}"


async def test_typed_key_reaches_the_prompt_fast_at_3000_rows_while_streaming() -> None:
    app, orch = make()
    async with app.run_test(size=SIZE):
        await wait_until(lambda: app.ready is not None)
        await fill(app, LONG)
        streamer = Streamer(orch)
        await streamer.start("reply")
        assert app.focused is app.prompt
        driver = app._driver
        assert driver is not None
        samples = []
        for _ in range(30):
            before = app.prompt.text
            key = events.Key("a", "a")
            key.set_sender(app)
            start = time.perf_counter()
            driver.send_message(key)
            await wait_until(lambda: app.prompt.text != before, timeout=30)
            samples.append(time.perf_counter() - start)
            await asyncio.sleep(0.005)
        await streamer.stop()
        assert app.prompt.text == "a" * 30
        assert app.transcript.row_count >= LONG
        assert "word5" in app.items["reply"].text  # the reply really was streaming meanwhile
        median = statistics.median(samples)
        print(f"key to prompt median {median * 1000:.1f} ms, worst {max(samples) * 1000:.1f} ms at {LONG} rows")
        assert median <= KEY_BOUND_S

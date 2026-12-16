"""abc's window with nothing drawn: `abc` as it runs (`cli.main`, the real `Session` behind the window), with a stand-in
for the window's program that opens it, waits until the conversation stands or has failed, and closes it."""

from __future__ import annotations

import asyncio
import sys
from typing import Any, ClassVar

import pytest

from agent_bridge.chat import cli, window
from agent_bridge.chat.contract import (
    Activity, Capabilities, Choice, ModelChoice, Notice, SessionEnded, SessionList, SessionOptions, SessionReady,
    SlashCommand, TurnEnded, TurnStarted)
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.stream_events import StreamEvent

WAIT = 20.0
QUIET = 0.05  # no event for this long after the session stands: what comes with the opening has come


CAPS = Capabilities(
    models=(
        ModelChoice("large", "Large", efforts=("low", "medium", "high")),
        ModelChoice("medium", "Medium", efforts=("low", "high")),
        ModelChoice("small", "Small"),
    ),
    efforts=("low", "medium", "high"),
    modes=(
        Choice("default", "Default"),
        Choice("accept_edits", "Accept edits"),
        Choice("plan", "Plan"),
        Choice("bypass", "Bypass permissions"),
    ),
    plan_mode_id="plan",
    switch_model=True,
    switch_effort=True,
    switch_mode=True,
    context_meter=True,
    slash_passthrough=True,
    background_tasks=True,
)


def ready(caps: Capabilities = CAPS, commands: tuple[SlashCommand, ...] = (), **kw: object) -> SessionReady:
    fields: dict[str, object] = dict(session_id="s1", model="large", effort="high", mode="default", cwd="/work",
                                     capabilities=caps, slash_commands=commands, orchestrator="scripted")
    fields.update(kw)
    return SessionReady(**fields)  # type: ignore[arg-type]


def act(kind: str, **fields: object) -> Activity:
    return Activity(StreamEvent(kind, **fields))  # type: ignore[arg-type]


class Headless:
    """Stands in for `window.Window`. `made`: each one opened; its `session`, what it was `told`, and the `agents` it
    started, in order."""

    made: ClassVar[list[Headless]] = []

    def __init__(self, session: Any) -> None:
        self.session, self.told, self.agents = session, [], []
        Headless.made.append(self)

    def run(self) -> int:
        asyncio.run(self._run())
        return 0

    async def _run(self) -> None:
        self.hello = self.session.hello()
        start = asyncio.create_task(self.session.start())
        events = self.session.events()
        stands = acted = False
        coming = asyncio.ensure_future(anext(events))
        while True:
            await asyncio.wait({coming}, timeout=QUIET if stands else WAIT)
            if not coming.done():
                assert stands, f"the conversation never stood: {self.told}"
                if acted:
                    break
                acted = True
                await self.on_ready()
                continue
            event = coming.result()
            coming = asyncio.ensure_future(anext(events))
            self.told.append(event)
            if isinstance(event, SessionList):
                await self.on_list()
            stands = stands or isinstance(event, (SessionReady, SessionEnded, SessionList))
        coming.cancel()
        await start
        self.agents = list(self.session._agents)
        await self.session.close()

    async def on_list(self) -> None:
        """What the user does once the saved sessions are listed."""

    async def on_ready(self) -> None:
        """What the user does once the conversation stands."""

    @property
    def lines(self) -> list[str]:
        return [event.text for event in self.told if isinstance(event, Notice)]

    @property
    def error(self) -> str | None:
        """Why no agent started, when none did."""
        return next((event.error for event in self.told if isinstance(event, SessionEnded)), None)


def headless(monkeypatch: pytest.MonkeyPatch) -> type[Headless]:
    """`abc` opens this in place of the window's program, and asks no CLI for its models or its version."""
    Headless.made = []
    monkeypatch.setattr(window, "Window", Headless)
    monkeypatch.setattr(window, "program", lambda: [sys.executable])  # there is one to open
    monkeypatch.setattr(cli, "refresher", lambda saved: None)
    return Headless


class Scripted(ScriptedOrchestrator):
    """An agent's stand-in: its session opens, or, with `fails`, ends as one that never was ready does."""

    def __init__(self, name: str, turns: Any = (), *, fails: str | None = None, session_id: str = "s-1",
                 mode: str = "default") -> None:
        super().__init__(SessionReady(session_id=session_id, model="m", effort=None, mode=mode, cwd="/work",
                                      capabilities=Capabilities(resume=True), orchestrator=name), turns)
        self.fails = fails

    async def start(self, options: SessionOptions) -> None:
        await super().start(options)
        if self.fails is not None:
            self._queue = asyncio.Queue()
            self._queue.put_nowait(SessionEnded("failed_to_start", None, self.fails))

    @property
    def sent(self) -> list[str]:
        return [call.args[0] for call in self.called("send")]


def answered(turn: str = "t1") -> list[Any]:
    return [TurnStarted(turn), TurnEnded(turn)]


async def open_and_close(orchestrator: Any, options: SessionOptions) -> list[Any]:
    """The adapter alone, opened with `options` and closed once its session is ready: the events it gave."""
    events: list[Any] = []
    stands = asyncio.Event()

    async def pump() -> None:
        async for event in orchestrator.events():
            events.append(event)
            if isinstance(event, (SessionReady, SessionEnded)):
                stands.set()

    task = asyncio.create_task(pump())
    await orchestrator.start(options)
    await asyncio.wait_for(stands.wait(), WAIT)
    await orchestrator.close()
    await asyncio.wait_for(task, WAIT)
    return events

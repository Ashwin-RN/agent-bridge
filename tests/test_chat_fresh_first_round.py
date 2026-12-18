"""The refresher's first round asks only the agent the window is on; the others, their CLIs' versions and the public
scores wait until `/model` or `/jobs` first needs them (`Refresher.rest`); npm's tags for the CLIs are looked up at
once. Stand-in readers throughout: no CLI starts and nothing goes to the network."""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from typing import Any

from test_session import READY, Starter, make  # noqa: F401 - the fixture

from agent_bridge.chat.contract import ModelChoice
from agent_bridge.chat.fresh import Listed, Refresher
from agent_bridge.chat.scripted import ScriptedOrchestrator

LISTS = {"claude": Listed((ModelChoice("opus", "Opus 5"),)), "codex": Listed((ModelChoice("gpt-6-luna", "GPT-6-Luna"),))}


class Asked:
    def __init__(self) -> None:
        self.lists: list[str] = []
        self.versions: list[str] = []
        self.scores = 0

    async def read(self, agent: str, settings: Any) -> Listed | None:
        self.lists.append(agent)
        return LISTS.get(agent)

    async def installed(self, agent: str, settings: Any) -> str | None:
        self.versions.append(agent)
        return "1.0.0"

    def get(self, config: str) -> list[dict[str, Any]]:
        self.scores += 1
        return []

    def refresher(self, state: Path, **kw: Any) -> Refresher:
        return Refresher(state, None, ("claude", "codex"), read=self.read, installed=self.installed,
                         latest=lambda agent: "1.0.0", first_after=0.0, rest_after=3600.0, scores_from=self.get, **kw)


async def test_the_first_round_asks_the_agent_in_use_and_the_picker_asks_the_rest(make, tmp_path):  # noqa: F811
    asked = Asked()
    found = asked.refresher(tmp_path / "state")
    one, window = await make(Starter(tmp_path, claude=[ScriptedOrchestrator(READY)]), refresher=found)
    for _ in range(200):
        if asked.lists:
            break
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.05)
    assert asked.lists == ["claude"] and sorted(asked.versions) == ["claude", "codex"] and asked.scores == 0
    columns = await one.agents()  # `/model`: Codex has no list kept, so the picker waits for it
    assert asked.lists == ["claude", "codex"] and asked.scores > 0
    scored = asked.scores
    assert [c.models for c in columns if c.agent == "codex"] == [LISTS["codex"].models]
    await one.agents()  # asked once
    assert len(asked.lists) == 2 and asked.scores == scored
    await one.close()


async def test_the_cli_versions_are_looked_up_at_the_same_time(tmp_path: Path) -> None:
    both = threading.Barrier(2, timeout=5)

    def latest(agent: str) -> str:
        both.wait()  # only returns once the other agent's lookup has started too
        return "1.0.0"

    async def installed(agent: str, settings: Any) -> str:
        return "1.0.0"

    async def read(agent: str, settings: Any) -> None:
        return None

    one = Refresher(tmp_path, None, ("claude", "codex"), read=read, installed=installed, latest=latest)
    assert await asyncio.wait_for(one.once(), 10) == []
    assert not both.broken

"""Jobs on agy that start together ask agy for its models once."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any

import pytest

from agent_bridge.model_resolver import NeonModelCatalog
from agent_bridge.process_control import (
    CURRENT_PROCESS_TRACKER,
    ProcessTracker,
    communicate_managed,
    spawn_managed_process,
)

MODELS = [{"id": "gemini-4-neon-high", "label": "Gemini Neon (High)"}]


class Agy:
    """Plays `agy models`: slow, counted, and it says when it was stopped."""

    def __init__(self, seconds: float = 0.1, fails: bool = False) -> None:
        self.seconds, self.fails, self.asked, self.stopped = seconds, fails, 0, 0

    async def __call__(self) -> list[dict[str, str]]:
        self.asked += 1
        try:
            await asyncio.sleep(self.seconds)
        except asyncio.CancelledError:
            self.stopped += 1
            raise
        if self.fails:
            raise RuntimeError("agy is not well")
        return list(MODELS)


def _catalog(agy: Agy, folder: Path) -> NeonModelCatalog:
    return NeonModelCatalog(fetcher=agy, cache_path=folder / "models.json")


async def test_jobs_started_together_share_one_lookup(tmp_path: Path) -> None:
    agy = Agy()
    catalog = _catalog(agy, tmp_path)
    found = await asyncio.gather(*(catalog.resolve("neon-high", timeout_seconds=5) for _ in range(5)))
    assert {one.resolved for one in found} == {"gemini-4-neon-high"} and agy.asked == 1
    await catalog.get_models(refresh=True)  # a later one that wants it fresh asks again
    assert agy.asked == 2


async def test_a_failed_lookup_is_not_kept_for_the_next_job(tmp_path: Path) -> None:
    agy = Agy(fails=True)
    catalog = _catalog(agy, tmp_path)
    assert await asyncio.gather(catalog.get_models(), catalog.get_models()) == [[], []] and agy.asked == 1
    agy.fails = False
    assert await catalog.get_models() == MODELS


async def test_a_job_that_gives_up_leaves_the_lookup_to_the_others(tmp_path: Path) -> None:
    agy = Agy(seconds=0.4)
    catalog = _catalog(agy, tmp_path)
    impatient, cancelled, patient = (
        asyncio.create_task(catalog.get_models(**given)) for given in ({"timeout_seconds": 0.05}, {}, {}))
    await asyncio.sleep(0.02)
    cancelled.cancel()
    assert await impatient == []
    with pytest.raises(asyncio.CancelledError):
        await cancelled
    assert await patient == MODELS and (agy.asked, agy.stopped) == (1, 0)

    alone: Any = Agy(seconds=30)
    assert await _catalog(alone, tmp_path / "other").get_models(timeout_seconds=0.05) == []
    assert alone.stopped == 1  # nobody is left to wait for it, so agy is not left running


async def test_the_end_of_one_job_does_not_end_the_lookup_of_the_others(tmp_path: Path) -> None:
    """A job's end kills every process it started; the shared lookup is no job's own."""
    async def agy() -> list[dict[str, str]]:
        process, managed = await spawn_managed_process(
            sys.executable, "-c", "import time; time.sleep(1.5); print('listed')",
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        said, _, _ = await communicate_managed(process, managed, timeout=20)
        return MODELS if b"listed" in said else []

    catalog = NeonModelCatalog(fetcher=agy, cache_path=tmp_path / "models.json")
    first = ProcessTracker()

    async def job(tracker: ProcessTracker) -> list[dict[str, str]]:
        CURRENT_PROCESS_TRACKER.set(tracker)
        return await catalog.get_models()

    one, other = asyncio.create_task(job(first)), asyncio.create_task(job(ProcessTracker()))
    await asyncio.sleep(0.7)
    one.cancel()
    first.terminate_all_sync()
    assert await other == MODELS

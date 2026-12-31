"""The facts a model is picked by (the plans' lists, the public scores) kept fresh by the bridge itself."""

from __future__ import annotations

import asyncio
import dataclasses
import json
import os
import subprocess
import sys
import time
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

from agent_bridge import facts, jobs, model_names, pick, scores
from agent_bridge.chat import models_seen
from agent_bridge.chat.contract import ModelChoice
from agent_bridge.chat.fresh import Listed, Refresher
from agent_bridge.config import Settings
from agent_bridge.server import create_server
from test_choice_left_to_the_bridge import Seen, run
from test_pick import ask, world  # noqa: F401 - `world` is a fixture
from test_scores import source

HOUR, DAY = 3600.0, 86_400.0
START = 1_900_000_000.0


class Sources:
    """The plans and the public table, with every reading counted."""

    def __init__(self) -> None:
        self.asked: list[str] = []
        self.down = False
        self.names = ["GPT-7-Astra"]

    async def read(self, agent: str, settings: Any) -> Listed | None:
        self.asked.append(agent)
        return None if self.down else Listed(tuple(ModelChoice(n.lower(), n) for n in self.names))

    def get(self, config: str) -> list[dict[str, Any]]:
        self.asked.append(config)
        if self.down:
            raise OSError("no network")
        return source(hydrogen=0.30) if config == "agent" else []

    async def refresh(self, settings: Any, now: float) -> list[str]:
        self.asked.clear()
        await facts.refresh(settings, now=now, read=self.read, get=self.get)
        return sorted(self.asked)


ALL = ["agent", "agent_capability", "agy", "claude", "codex"]


async def test_the_facts_are_read_once_a_day_and_a_failure_is_tried_again_the_same_day(world: Any) -> None:  # noqa: F811
    manager, _ = world
    settings, state = manager.settings, manager.settings.state_dir
    sources = Sources()
    before = model_names.load(state)
    sources.down = True
    assert await sources.refresh(settings, START) == ["agent", "agy", "claude", "codex"]
    assert model_names.load(state) == before and scores.table(state) == scores.table()  # what there was stays
    assert await sources.refresh(settings, START + 60) == []
    sources.down = False
    later = START + facts.RETRY + 60
    assert later < START + DAY and await sources.refresh(settings, later) == ALL
    assert [m["label"] for m in model_names.load(state)["codex"]["models"]] == sources.names
    assert scores.table(state)[0] == "2027-01-01"
    assert await sources.refresh(settings, later + 23 * HOUR) == []
    assert await sources.refresh(settings, later + DAY + 60) == ALL
    await manager.shutdown()


async def test_only_the_plans_on_this_pc_are_asked_and_none_once_it_is_switched_off(
        world: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    manager, _ = world
    sources = Sources()
    here = dataclasses.replace(manager.settings, agy_bin="none", claude_bin="none")
    assert await sources.refresh(here, START) == ["agent", "agent_capability", "codex"]
    config = manager.settings.state_dir / "chat" / "config.json"
    config.write_text(json.dumps({"updates": "off"}), encoding="utf-8")
    assert await sources.refresh(manager.settings, START + 9 * DAY) == []
    for unclear in ('{"updates": "of', '{"updates": false}'):  # what it says cannot be told: it may be off
        config.write_text(unclear, encoding="utf-8")
        assert await sources.refresh(manager.settings, START + 9 * DAY) == []
    config.unlink()
    monkeypatch.setenv("AGENT_BRIDGE_REFRESH", "Off")
    assert await sources.refresh(dataclasses.replace(
        manager.settings, refresh=Settings.from_env().refresh), START + 9 * DAY) == []
    monkeypatch.setenv("AGENT_BRIDGE_REFRESH", "sometimes")
    with pytest.raises(ValueError, match="AGENT_BRIDGE_REFRESH"):
        Settings.from_env()
    config.write_text('{"theme": 5}', encoding="utf-8")  # another setting's fault is not this one's
    assert await sources.refresh(manager.settings, START + 9 * DAY) == ALL
    await manager.shutdown()


async def test_a_window_of_abc_still_says_what_is_new_after_the_bridge_read_it_first(world: Any) -> None:  # noqa: F811
    manager, _ = world
    state, sources = manager.settings.state_dir, Sources()
    models_seen.refreshed(state, "codex", (ModelChoice("gpt-7-astra", "GPT-7-Astra"),), now=START - 3 * DAY)
    sources.names = ["GPT-7-Astra", "GPT-8-Astra"]
    assert "codex" in await sources.refresh(manager.settings, START)
    assert "GPT-8-Astra" in {one.label for one in pick.listed(state)}  # the bridge picks from it already

    async def nothing(agent: str, settings: Any) -> None:
        return None

    window = Refresher(state, None, ("codex",), read=sources.read, installed=nothing, latest=lambda agent: None,
                       clock=lambda: START + 60)  # opened a minute after
    said = await window.once()
    assert any("GPT-8-Astra" in line and "Codex" in line for line in said), said
    assert await sources.refresh(manager.settings, START + DAY - HOUR) == []
    await manager.shutdown()


async def test_a_turn_that_cannot_be_taken_for_certain_is_left(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_bridge.chat import settings as kept_settings

    kept = tmp_path / "chat" / "refresh.json"
    assert facts.claim(tmp_path, "codex", START) and facts.claim(tmp_path, "agy", START)
    whole = kept.read_text(encoding="utf-8")
    lock = kept.with_name(kept.name + kept_settings.LOCK_SUFFIX)
    lock.touch()  # another process holds it, and goes on holding it
    monkeypatch.setattr(facts, "LOCK_FOR", 0.05)
    assert facts.claim(tmp_path, "scores", START) is False
    lock.unlink()
    read = Path.read_text

    def refused(self: Path, *args: Any, **kwargs: Any) -> str:
        if self == kept:
            raise PermissionError("in use")
        return read(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", refused)
    assert facts.claim(tmp_path, "scores", START) is False
    monkeypatch.undo()
    assert kept.read_text(encoding="utf-8") == whole  # and nothing kept there is lost
    assert facts.claim(tmp_path, "scores", START)


PROCESS = """
import asyncio, pathlib, sys, time
sys.path.insert(0, {tests!r})
from agent_bridge import facts
from agent_bridge.config import Settings
from test_facts import Sources, START
folder, settings = pathlib.Path(sys.argv[1]), Settings.from_env()
(folder / ("ready" + sys.argv[2])).touch()
while not (folder / "go").exists():
    time.sleep(0.005)
print(*asyncio.run(Sources().refresh(settings, START)))
"""


def test_of_many_bridges_at_once_one_reads(tmp_path: Path) -> None:
    env = {**os.environ, "AGENT_BRIDGE_STATE_DIR": str(tmp_path / "state"), **{
        f"AGENT_BRIDGE_{name}_BIN": sys.executable for name in ("AGY", "CODEX", "CLAUDE")}}
    script = PROCESS.format(tests=str(Path(__file__).parent))
    bridges = [subprocess.Popen([sys.executable, "-c", script, str(tmp_path), str(n)], env=env, text=True,
                                stdout=subprocess.PIPE) for n in range(6)]
    try:
        until = time.monotonic() + 60
        while len(list(tmp_path.glob("ready*"))) < len(bridges) and time.monotonic() < until:
            time.sleep(0.02)
        (tmp_path / "go").touch()
        asked = sorted(word for one in bridges for word in one.communicate(timeout=60)[0].split())
    finally:
        for one in bridges:
            one.kill()
    assert asked == ALL


async def test_a_job_starts_the_reading_and_waits_for_none_of_it(world: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    first, folder = world
    await first.shutdown()
    started, stopped = [], []

    async def refresh(settings: Any) -> None:
        started.append(settings)
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            stopped.append(settings)
            raise

    mcp, manager = create_server(settings=first.settings)
    manager.codex_runner = manager.neon_runner = manager.claude_runner = Seen()
    assert (await run(mcp, folder, kind="look-up", prompt="x"))["status"] == "completed"
    assert started == []  # only the program itself is given a reading to do, no server made in a test
    manager.refresh_facts = refresh
    for given in ({"backend": "codex"}, {"kind": "look-up"}):  # also for a job that names its backend
        assert (await run(mcp, folder, prompt="x", **given))["status"] == "completed"
        assert len(started) == 1
    monkeypatch.setattr(jobs, "QUOTA_ASKED_EVERY", 0.0)
    await run(mcp, folder, prompt="x", kind="look-up")
    assert len(started) == 1  # the one under way is not left behind for another
    began = time.monotonic()
    await manager.shutdown()  # one still under way holds nothing up
    assert time.monotonic() - began < 5 and len(stopped) == 1


ENDS = """
import asyncio, sys, time
from agent_bridge import scores, server
asked = []
def hangs(config):
    print("asked", file=sys.stderr, flush=True)
    asked.append(config)
    time.sleep(60)
scores.fetch = hangs
made = server.create_server
def create(*args, **kwargs):
    mcp, manager = made(*args, **kwargs)
    async def session():  # what a host's session does, as far as this goes: a job, then the end
        manager.freshen_facts()
        until = time.monotonic() + 20
        while not asked and time.monotonic() < until:
            await asyncio.sleep(0.05)
    mcp.run = lambda **given: asyncio.run(session())
    return mcp, manager
server.create_server = create
server.main()
"""


def test_the_program_reads_them_and_ends_at_once_while_the_source_hangs(tmp_path: Path) -> None:
    env = {**os.environ, "AGENT_BRIDGE_STATE_DIR": str(tmp_path / "state"), **{
        f"AGENT_BRIDGE_{name}_BIN": str(tmp_path / "none") for name in ("AGY", "CODEX", "CLAUDE")}}
    done = subprocess.run([sys.executable, "-c", ENDS], env=env, capture_output=True, text=True, timeout=40)
    assert done.returncode == 0 and "asked" in done.stderr, done.stderr


async def test_a_pick_by_old_facts_says_of_which_day_they_are(world: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    manager, folder = world
    state, today = manager.settings.state_dir, date.today()

    def held(asked_days: int, listed_days: int | None) -> str:
        day = (today - timedelta(days=asked_days)).isoformat()
        rows = [dataclasses.asdict(row) for row in scores.table()[1]]
        scores.kept_path(state).write_text(json.dumps({"published": "2099-01-01", "models": rows, "asked_at":
                                                       time.time() - asked_days * DAY}), encoding="utf-8")
        saved = model_names.load(state)
        for entry in saved.values():
            entry.pop("listed_at", None)
            if listed_days is not None:
                entry["listed_at"] = time.time() - listed_days * DAY
        model_names.models_path(state).write_text(json.dumps(saved), encoding="utf-8")
        why = ask(manager, folder, kind="look-up").pick["why"]
        return why.replace(day, "SCORES").replace((today - timedelta(days=listed_days or 0)).isoformat(), "LIST")

    assert "last read" not in held(1, 1) and "last read" not in held(1, None)
    assert "last read on SCORES" in held(20, 1)
    assert "last read on LIST" in held(1, 30)
    assert "last read on LIST" in held(20, 30)  # the older of the two
    await manager.shutdown()

"""abc keeps itself current: what the plans list, the names the lead agent gets, newer CLIs, and `/update`."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest

from agent_bridge import model_names, runners
from agent_bridge.chat import fresh, models_seen, updates
from agent_bridge.chat.agy import listed_models
from agent_bridge.chat.contract import ModelChoice
from agent_bridge.chat.fresh import Listed, Outdated, Refresher


def models(*labels: str) -> Listed:
    return Listed(tuple(ModelChoice(label.lower().replace(" ", "-"), label) for label in labels))


class World:
    """What the agents would say now, and what was asked."""

    def __init__(self, tmp_path: Path, **lists: Listed | None) -> None:
        self.lists, self.asked, self.now = dict(lists), [], 1_000_000.0
        self.have: dict[str, str] = {"claude": "2.1.0", "codex": "0.9.0"}
        self.tags: dict[str, str] = {"claude": "2.1.0", "codex": "0.9.0"}
        self.tags_asked = 0
        self.state = tmp_path

    async def read(self, agent: str, settings: Any) -> Listed | None:
        self.asked.append(agent)
        return self.lists.get(agent)

    async def installed(self, agent: str, settings: Any) -> str | None:
        return self.have.get(agent)

    def latest(self, agent: str) -> str | None:
        self.tags_asked += 1
        return self.tags[agent]

    def refresher(self, **kw: Any) -> Refresher:
        return Refresher(self.state, None, ("claude", "codex", "agy"), read=self.read, installed=self.installed,
                         latest=self.latest, first_after=0.0, clock=lambda: self.now, **kw)


async def test_a_new_model_and_one_gone_are_said_once_and_the_first_list_says_nothing(tmp_path: Path) -> None:
    world = World(tmp_path, codex=models("GPT-6-Luna", "GPT-5-Sol"), claude=models("Opus 5"))
    one = world.refresher()
    assert await one.once() == []
    world.now += fresh.EVERY
    world.lists.update(codex=models("GPT-6-Luna", "GPT-7-Astra"), claude=models("Opus 6"))
    lines = await one.once(own="codex")
    assert any("New on your Codex plan: GPT-7-Astra" in line and "new window" in line for line in lines)
    assert any("No longer on your Codex plan: GPT-5-Sol" in line for line in lines)
    assert any("New on your Claude plan: Opus 6" in line for line in lines)  # the same id, "opus", for a newer model
    world.now += fresh.EVERY
    assert await one.once() == []


async def test_a_list_that_cannot_be_read_changes_nothing(tmp_path: Path) -> None:
    world = World(tmp_path, codex=models("GPT-6-Luna"))
    one = world.refresher()
    await one.once()
    for answer in (None, Listed(())):
        world.now += fresh.EVERY
        world.lists["codex"] = answer
        assert await one.once() == []
    assert [m.label for m in models_seen.seen(tmp_path, "codex")["models"]] == ["GPT-6-Luna"]


async def test_what_a_session_last_used_stays_and_a_second_window_asks_nothing(tmp_path: Path) -> None:
    models_seen.remember(tmp_path, "codex", models("GPT-6-Luna").models, ("low",), "gpt-6-luna", "low", "Week 40% left")
    world = World(tmp_path, codex=models("GPT-6-Luna", "GPT-7-Astra"), claude=models("Opus 5"), agy=models("Neon 4"))
    await world.refresher().once()
    seen = models_seen.seen(tmp_path, "codex")
    assert (seen["model"], seen["effort"], len(seen["models"])) == ("gpt-6-luna", "low", 2)
    asked = len(world.asked)
    world.now += 60
    await world.refresher().once()
    assert len(world.asked) == asked


async def test_a_newer_cli_is_said_once_and_looked_up_once_a_day(tmp_path: Path) -> None:
    world = World(tmp_path)
    world.tags["codex"] = "0.10.0"  # newer than 0.9.0 by number, not by letter
    one = world.refresher()
    lines = await one.once()
    assert len(lines) == 1 and "Codex 0.10.0" in lines[0] and "/update" in lines[0]
    assert one.outdated == (Outdated("codex", "0.9.0", "0.10.0"),)
    looked = world.tags_asked
    world.now += 3600
    assert await one.once() == [] and world.tags_asked == looked
    world.have["codex"] = "0.10.0"  # updated since: the kept answer no longer says it is behind
    await one.once()
    assert one.outdated == ()


async def test_off_asks_the_registry_nothing_and_no_network_says_nothing(tmp_path: Path) -> None:
    world = World(tmp_path)
    world.tags["codex"] = "9.0.0"
    assert await world.refresher(check_versions=False).once() == [] and world.tags_asked == 0

    def broken(agent: str) -> str:
        raise OSError("no network")

    one = Refresher(tmp_path, None, ("codex",), read=world.read, installed=world.installed, latest=broken)
    assert await one.once() == [] and one.outdated == ()


@pytest.mark.parametrize("after,answers,words", [("0.10.0", True, "abc can talk to it"),
                                                 ("0.10.0", False, "npm install -g @openai/codex@0.9.0"),
                                                 ("0.9.0", True, "not updated")])
def test_an_update_is_checked_afterwards(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, after: str, answers: bool,
                                         words: str) -> None:
    ran = tmp_path / "ran"
    script = tmp_path / "codex.py"
    script.write_text(f"import sys; open({str(ran)!r}, 'w').write(' '.join(sys.argv[1:]))", encoding="utf-8")

    async def installed(agent: str, settings: Any) -> str:
        return after

    async def read(agent: str, settings: Any) -> Listed | None:
        return models("GPT-6-Luna") if answers else None

    monkeypatch.setattr(fresh, "command", lambda agent, settings: [sys.executable, str(script)])
    monkeypatch.setattr(fresh, "installed", installed)
    monkeypatch.setattr(fresh, "read", read)
    said: list[str] = []
    wanted = [Outdated("codex", "0.9.0", "0.10.0")]
    updates.install(wanted, None, say=said.append, running=lambda name: True)
    assert "another window" in said[-1] and not ran.exists()  # in use: left alone
    updates.install(wanted, None, say=said.append, running=lambda name: False)
    assert ran.read_text() == "update" and words in said[-1]


def test_a_codex_from_npm_is_updated_by_its_package_launcher(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The program inside the package cannot update itself when asked directly: it does not know npm put it there."""
    package = tmp_path / "node_modules" / "@openai" / "codex"
    native = package / "node_modules" / "@openai" / "codex-win32-x64" / "vendor" / "x" / "bin" / "codex.exe"
    launcher, ran, play = package / "bin" / "codex.js", tmp_path / "ran.json", tmp_path / "node.py"
    for file in (native, launcher):
        file.parent.mkdir(parents=True)
        file.write_text("", encoding="utf-8")
    play.write_text(f"import json, sys; json.dump(sys.argv[1:], open({str(ran)!r}, 'w'))", encoding="utf-8")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    if sys.platform == "win32":
        (bin_dir / "node.cmd").write_text(f'@"{sys.executable}" "{play}" %*\n', encoding="utf-8")
    else:
        (bin_dir / "node").write_text(f'#!/bin/sh\nexec "{sys.executable}" "{play}" "$@"\n', encoding="utf-8")
        (bin_dir / "node").chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ["PATH"])

    async def installed(agent: str, settings: Any) -> str:
        return "0.10.0" if ran.exists() else "0.9.0"

    async def read(agent: str, settings: Any) -> Listed | None:
        return models("GPT-6-Luna")

    monkeypatch.setattr(fresh, "command", lambda agent, settings: [str(native)])
    monkeypatch.setattr(fresh, "installed", installed)
    monkeypatch.setattr(fresh, "read", read)
    said: list[str] = []
    updates.install([Outdated("codex", "0.9.0", "0.10.0")], None, say=said.append, running=lambda name: False)
    assert json.loads(ran.read_text()) == [str(launcher), "update"] and "Codex is now 0.10.0" in said[-1]


def test_the_lead_agent_is_told_the_newest_of_each_family_the_plans_list(tmp_path: Path) -> None:
    assert model_names.names(tmp_path) == model_names.FALLBACK
    models_seen.refreshed(tmp_path, "codex", models("GPT-7-Zephyr").models)  # the others are not known yet
    assert "Zephyr 7" in model_names.names(tmp_path) and "Nemotron" in model_names.names(tmp_path)
    for agent, listed in {"codex": models("GPT-7-Astra", "GPT-6.2-Astra", "GPT-6-Luna"),
                          "agy": models("Gemini 5 Neon", "Claude Opus 5.5", "Orchestrator (Neon)"),
                          "nvidia": models("nvidia/nemotron-4-ultra-9b", "other/model-1")}.items():
        models_seen.refreshed(tmp_path, agent, listed.models)
    assert model_names.names(tmp_path) == "`neon` Neon 5; `codex` Astra 7, Luna 6; `nvidia` Nemotron 4"
    models_seen.refreshed(tmp_path, "codex", models(*(f"GPT-7-{'x' * 40}{c}" for c in "abcdef")).models)
    assert len(model_names.names(tmp_path, 120)) <= 120


def test_the_server_tells_those_names_within_its_budget(tmp_path: Path) -> None:
    import dataclasses

    from agent_bridge.config import Settings
    from agent_bridge.nesting import Nesting
    from agent_bridge.server import create_server

    models_seen.refreshed(tmp_path, "codex", models("GPT-7-Zephyr", *(f"GPT-7-Family{c * 12}" for c in "abcde")).models)
    server, _ = create_server(dataclasses.replace(Settings.from_env(), state_dir=tmp_path), nesting=Nesting(nested=False))
    run = next(tool for tool in asyncio.run(server.list_tools()) if tool.name == "run")
    assert "Zephyr 7" in (run.description or "") and "Zephyr 7" not in (server.instructions or "")


def test_agys_lines_are_one_model_with_its_levels() -> None:
    found = listed_models([{"id": "gemini-4-neon-high", "label": "Gemini 4 Neon (High)"},
                           {"id": "gemini-4-neon-low", "label": "Gemini 4 Neon (Low)"},
                           {"id": "gemini-pro-orchestrator", "label": "Orchestrator (Carbon)"}])
    assert [(m.id, m.label, m.efforts) for m in found] == [
        ("gemini-4-neon", "Gemini 4 Neon", ("low", "high")), ("gemini-pro-orchestrator", "Orchestrator (Carbon)", ())]


def test_a_short_question_to_agy_starts_no_update_and_a_job_still_may() -> None:
    assert runners.probe_env(base={})[runners.AGY_NO_UPDATE] == "true"
    source = json.dumps(runners.probe_env(base={"PATH": "x"}))
    assert "PATH" in source

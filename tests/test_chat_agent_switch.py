"""Another agent picked in the window: what `abc` starts it with."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from headless import Headless, Scripted, answered, headless

from agent_bridge.chat import cli


@pytest.mark.parametrize(("flags", "kept", "expected"), [
    (["--mode", "plan"], None, "ask"), (["--mode", "plan"], "workspace", "ask"), (["--mode", "plan"], "plan", "plan"),
    (["--mode", "bypassPermissions"], None, None)])
def test_the_agent_picked_starts_with_its_model_in_the_same_conversation_and_asks_if_the_one_before_it_asked(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], flags: list[str],
        kept: str | None, expected: str | None) -> None:
    state = tmp_path / "state"
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(state))
    if kept:
        (state / "chat").mkdir(parents=True)
        (state / "chat" / "config.json").write_text(json.dumps({"agents": {"codex": {"mode": kept}}}), encoding="utf-8")
    headless(monkeypatch)
    agents: dict[str, Scripted] = {}
    carried: list[tuple[str | None, str]] = []

    def load(name: str) -> tuple[Scripted, None]:
        agents[name] = Scripted(name, [answered()], session_id=f"of-{name}", mode=flags[1])
        return agents[name], None

    async def picks(one: Headless) -> None:
        await one.session.move("codex", "sol", "low")

    def carry_on(args: Any, options: Any, agent: str) -> None:
        carried.append((args.carry_on, agent))

    monkeypatch.setattr(cli, "load_orchestrator", load)
    monkeypatch.setattr(cli, "carry_on", carry_on)
    monkeypatch.setattr("agent_bridge.chat.carry.resolve", lambda *a, **k: None)  # it can be carried on
    monkeypatch.setattr(Headless, "on_ready", picks)
    assert cli.main(["--orchestrator", "claude", *flags, "first words"]) == 0
    assert carried == [(None, "claude"), ("of-claude", "codex")]
    options = agents["codex"].called("start")[0].args[0]
    assert (options.model, options.effort, options.mode) == ("sol", "low", expected)
    assert agents["claude"].sent == ["first words"] and agents["codex"].sent == []

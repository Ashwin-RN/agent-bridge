"""Picking a model of another agent in the window: what is asked first, what is refused, and the window opened next."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from agent_bridge.chat import carry, cli, model_grid
from agent_bridge.chat.app import NO_MOVE_TASKS, ChatApp
from agent_bridge.chat.contract import Capabilities, ModelChoice, SessionOptions, SessionReady, TurnEnded, TurnStarted
from agent_bridge.chat.scripted import ScriptedOrchestrator
from test_chat_app import screen_text, started, wait_until
from test_chat_subagent import bridge_task

WIDE = (130, 40)
HERE = Capabilities(models=(ModelChoice("opus", "Opus 5.5", efforts=("low", "high")), ModelChoice("haiku", "Haiku 5.5")),
                    switch_model=True, switch_effort=True, resume=True)
THERE = (ModelChoice("sol", "GPT-6.2-Sol", efforts=("low", "high")), ModelChoice("luna", "GPT-6-Luna"))


def _app(tmp_path: Path, turns: list[list[object]] | None = None) -> tuple[ChatApp, ScriptedOrchestrator]:
    model_grid.remember(tmp_path, "codex", THERE, (), "sol", "low")
    ready = SessionReady(session_id="s-1", model="opus", effort="low", mode="default", cwd="/work", capabilities=HERE,
                         orchestrator="claude")
    orch = ScriptedOrchestrator(ready, turns or [])
    return ChatApp(orch, SessionOptions(cwd="/work"), tick=0.02, state_dir=tmp_path,
                   agent_names=("agy", "claude", "codex", "nvidia")), orch


async def _open(pilot: Any, app: ChatApp, *keys: str) -> None:
    await pilot.press("alt+p")
    await wait_until(pilot, lambda: app.choice.is_open)
    await pilot.press(*keys)


async def test_every_agent_has_a_column_and_this_ones_models_and_levels_are_set_in_place(tmp_path: Path) -> None:
    app, orch = _app(tmp_path)
    async with app.run_test(size=WIDE) as pilot:
        await started(pilot, app)
        await _open(pilot, app)
        await wait_until(pilot, lambda: "GPT-6.2-Sol" in screen_text(app))
        shown = screen_text(app)
        assert all(title in shown for title in ("Claude Code", "Codex", "agy", "Open models", "Opus 5.5 ✔"))
        await pilot.press("tab", "shift+tab", "right", "enter")  # back here, one level up
        await wait_until(pilot, lambda: app.effort == "high")
        assert not orch.called("set_model") and app.move_to is None
        await _open(pilot, app, "2")
        await wait_until(pilot, lambda: app.model == "haiku")


async def test_with_no_conversation_yet_another_agents_model_ends_the_window_for_a_new_chat(tmp_path: Path) -> None:
    app, _ = _app(tmp_path)
    async with app.run_test(size=WIDE) as pilot:
        await started(pilot, app)
        app.prompt.set_text("not sent yet")
        await _open(pilot, app, "tab", "right", "enter")
        await wait_until(pilot, lambda: app.move_to is not None)
    assert app.move_to == model_grid.Move("codex", "sol", "high", None, "not sent yet", asks=True)


async def test_a_conversation_is_moved_only_when_it_can_be_carried_on(tmp_path: Path, monkeypatch) -> None:
    asked: list[tuple[Any, ...]] = []

    def resolve(state_dir: Path, given: str | None, cwd: str, route: str, **facts: Any) -> None:
        asked.append((given, cwd, route, facts["model"]))
        if len(asked) == 1:
            raise carry.Refused("The record is off.")

    monkeypatch.setattr(carry, "resolve", resolve)
    app, orch = _app(tmp_path, [[TurnStarted("t1"), TurnEnded("t1")]])
    async with app.run_test(size=WIDE) as pilot:
        await started(pilot, app)
        await app.submit("hello")
        await wait_until(pilot, lambda: app._turns_ended == 1 and not app.busy)
        await _open(pilot, app, "tab", "enter")
        await wait_until(pilot, lambda: "not moved to Codex. The record is off." in screen_text(app))
        assert app.move_to is None and not orch.called("close")  # nothing was closed
        await _open(pilot, app, "tab", "enter")
        await wait_until(pilot, lambda: app.move_to is not None)
    assert app.move_to is not None and app.move_to.session == "s-1"
    assert asked == [("s-1", "/work", "codex", "sol")] * 2


async def test_no_move_while_a_job_runs(tmp_path: Path) -> None:
    app, _ = _app(tmp_path)
    async with app.run_test(size=WIDE) as pilot:
        await started(pilot, app)
        await app._ev_task(bridge_task())
        await _open(pilot, app, "tab", "enter")
        await wait_until(pilot, lambda: NO_MOVE_TASKS in " ".join(screen_text(app).split()))
        assert app.move_to is None and app.choice.is_open


def test_the_next_window_is_on_the_agent_picked_with_its_model_and_the_text_unsent(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    windows: list[tuple[str, ChatApp]] = []
    carried: list[tuple[str | None, str]] = []
    agents: list[str] = []

    def load(name: str) -> tuple[ScriptedOrchestrator, None]:
        agents.append(name)
        return ScriptedOrchestrator(SessionReady(session_id=name, model=None, effort=None, mode=None, cwd=".",
                                                 capabilities=HERE, orchestrator=name), []), None

    def run(self: ChatApp, *a: Any, **k: Any) -> None:
        windows.append((agents[-1], self))
        self.ready, self._reopenable = self.orchestrator.ready, len(windows) == 1  # only the first had a turn
        if len(windows) == 1:
            self.move_to = model_grid.Move("codex", "sol", "low", "claude", "half a thought", asks=True)

    def carry_on(args: Any, options: Any, agent: str) -> None:
        carried.append((args.carry_on, agent))

    monkeypatch.setattr(cli, "textual_available", lambda: True)
    monkeypatch.setattr(cli, "load_orchestrator", load)
    monkeypatch.setattr(cli, "carry_on", carry_on)
    monkeypatch.setattr(ChatApp, "run", run)
    assert cli.main(["--orchestrator", "claude", "--mode", "plan", "first words"]) == 0
    (first, before), (second, after) = windows
    assert (first, second) == ("claude", "codex") and carried == [(None, "claude"), ("claude", "codex")]
    assert (after.options.model, after.options.effort, after.options.mode) == ("sol", "low", "ask")  # it asked before, so it asks
    assert after.hold_first_message and after._first_message == "half a thought"
    assert "--resume claude" in capsys.readouterr().out  # the last session that has a conversation


@pytest.mark.parametrize(("asks", "kept", "expected"), [
    (True, None, "ask"), (True, "workspace", "ask"), (True, "plan", None), (False, None, None)])
def test_a_window_that_asked_is_followed_by_one_that_asks(asks: bool, kept: str | None, expected: str | None) -> None:
    class Saved:
        def agent(self, name: str) -> dict[str, str]:
            return {"mode": kept} if kept else {}

    assert cli._mode_after(model_grid.Move("codex", None, None, None, asks=asks), Saved()) == expected

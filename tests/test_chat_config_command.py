"""The screen's `/config`: abc's own settings in the picker box, two levels deep, and the screen's side of a start
that used saved values. Driven headless with Textual's pilot against `ScriptedOrchestrator`; no test sleeps for a
fixed time.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import pytest
from test_chat_app import ASK, CAPS, SIZE, plain, ready, rows, started, wait_until

from agent_bridge.chat import settings as settings_mod
from agent_bridge.chat import theme
from agent_bridge.chat.app import (
    CONFIG,
    CONFIG_APPROVAL,
    CONFIG_ROW,
    NO_SAVED_LABEL,
    NO_SETTINGS,
    OTHER_AGENTS,
    ChatApp,
)
from agent_bridge.chat.contract import (
    Call,
    CallFailed,
    SessionEnded,
    SessionOptions,
    SlashCommand,
    TurnEnded,
    TurnStarted,
)
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.chat.settings import load_settings
from agent_bridge.chat.transcript import ErrorRow, NoticeRow

UNATTENDED = dataclasses.replace(CAPS, unattended_modes=("bypass",))  # a route like Claude Code, as data
NAMES = ("codex", "scripted")  # the window's agent ("scripted") is one of the agents abc has


@pytest.fixture(autouse=True)
def _state_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    state = tmp_path / "state"
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(state))
    return state


def _path(tmp_path: Path, content: object | None = None) -> Path:
    path = tmp_path / "config" / "config.json"
    if content is not None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(content), encoding="utf-8")
    return path


def _app(path: Path | None, *, caps=UNATTENDED, names=NAMES, turns=None, commands=(), **kw) -> tuple[ChatApp,
                                                                                                       ScriptedOrchestrator]:
    orch = ScriptedOrchestrator(ready(caps, commands), turns or [])
    settings = load_settings(path) if path is not None else None
    app = ChatApp(orch, SessionOptions(cwd="/work"), tick=0.02, settings=settings, agent_names=names, **kw)
    return app, orch


def _labels(app: ChatApp) -> list[str]:
    return [item.label for item in app.choice.items]


def _notices(app: ChatApp) -> list[str]:
    """The text of each notice row, without the mark in front of it."""
    return [plain(row).split(f"{theme.RESULT}  ", 1)[-1] for row in rows(app, NoticeRow)]


async def _open(pilot, app: ChatApp) -> None:
    await pilot.press(*"/config", "enter")
    await wait_until(pilot, lambda: app.choice.is_open and app.choice.purpose == CONFIG)


async def _row(pilot, app: ChatApp, number: int, row_id: str) -> None:
    await pilot.press(str(number))
    await wait_until(pilot, lambda: app.choice.purpose == CONFIG_ROW + row_id)


# --- the list ---------------------------------------------------------------------------------------------------


async def test_config_lists_one_row_per_setting_with_its_saved_value_and_the_other_agents_under_it(
        tmp_path: Path) -> None:
    path = _path(tmp_path, {"default_agent": "codex", "agents": {"scripted": {"model": "medium"},
                                                                 "codex": {"model": "gpt", "mode": "ask"}}})
    app, _ = _app(path)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await _open(pilot, app)
        assert _labels(app) == ["Default agent: codex", "Model: Medium", "Effort: not saved",
                                "Permission mode: not saved", "Vim mode: off", "Theme: not saved",
                                "Scene: not saved", "Working strip: not saved"]
        assert app.choice.foot == f"codex: model gpt, mode ask\n{OTHER_AGENTS}"
        drawn = plain(app.choice.body)
        assert drawn.index("Permission mode: not saved") < drawn.index("codex: model gpt, mode ask") < drawn.index(
            OTHER_AGENTS)  # drawn under the rows
        assert not app.prompt.display


async def test_a_window_with_no_settings_says_one_line(tmp_path: Path) -> None:
    app, _ = _app(None)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"/config", "enter")
        await wait_until(pilot, lambda: NO_SETTINGS in _notices(app))
        assert not app.choice.is_open


async def test_a_window_whose_agent_is_not_one_of_abcs_has_the_default_agent_row_only(tmp_path: Path) -> None:
    path = _path(tmp_path, {"agents": {"scripted": {"model": "large"}}})
    app, _ = _app(path, names=("codex", "claude"))  # as the demo: its name is no agent of abc's
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await _open(pilot, app)
        assert _labels(app) == ["Default agent: not saved", "Vim mode: off", "Theme: not saved", "Scene: not saved",
                                "Working strip: not saved"]
        assert app.choice.foot == f"scripted: model large\n{OTHER_AGENTS}"
        await _row(pilot, app, 1, "default_agent")
        assert _labels(app) == [NO_SAVED_LABEL, "codex", "claude"]


# --- picking, removing, Esc -------------------------------------------------------------------------------------


async def test_picking_a_choice_saves_it_returns_to_the_list_and_says_so_without_touching_the_session(
        tmp_path: Path) -> None:
    path = _path(tmp_path)
    app, orch = _app(path)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await _open(pilot, app)
        await _row(pilot, app, 2, "model")
        assert _labels(app) == [NO_SAVED_LABEL, "Large", "Medium", "Small"] and app.choice.current is not None
        await pilot.press("3")
        await wait_until(pilot, lambda: app.choice.purpose == CONFIG and "Model: Medium" in _labels(app))
        assert app.choice.selected == 1  # back on the row just changed
        assert json.loads(path.read_text(encoding="utf-8")) == {"agents": {"scripted": {"model": "medium"}}}
        await wait_until(pilot, lambda: bool(_notices(app)))
        assert _notices(app) == [
            "Saved: scripted starts with model Medium from the next start. /model changes this session."]
        assert orch.called("set_model") == [] and app.model == "large"


async def test_each_rows_saved_line(tmp_path: Path) -> None:
    path = _path(tmp_path)
    app, _ = _app(path)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await _open(pilot, app)
        for number, row_id, pick in ((1, "default_agent", "2"), (3, "effort", "2"), (4, "mode", "3")):
            await _row(pilot, app, number, row_id)
            await pilot.press(pick)
            await wait_until(pilot, lambda: app.choice.purpose == CONFIG)
        await wait_until(pilot, lambda: len(_notices(app)) == 3)
        assert _notices(app) == [
            "Saved: abc starts with codex from the next start. --orchestrator picks another for one start.",
            "Saved: scripted starts with effort low from the next start. /effort changes this session.",
            "Saved: scripted starts in the mode Accept edits from the next start. /mode changes this session."]
        assert json.loads(path.read_text(encoding="utf-8")) == {
            "default_agent": "codex", "agents": {"scripted": {"effort": "low", "mode": "accept_edits"}}}


async def test_no_saved_default_removes_the_saved_value(tmp_path: Path) -> None:
    path = _path(tmp_path, {"default_agent": "codex", "agents": {"scripted": {"effort": "high", "model": "small"}}})
    app, _ = _app(path)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await _open(pilot, app)
        await _row(pilot, app, 3, "effort")
        assert app.choice.current == "high"
        await pilot.press("1")
        await wait_until(pilot, lambda: "Effort: not saved" in _labels(app))
        await _row(pilot, app, 1, "default_agent")
        await pilot.press("1")
        await wait_until(pilot, lambda: "Default agent: not saved" in _labels(app))
        await wait_until(pilot, lambda: len(_notices(app)) == 2)
        assert _notices(app) == [
            "Removed the saved effort. scripted starts with its own default effort from the next start.",
            "Removed the saved default agent. abc starts with its own default from the next start."]
        assert json.loads(path.read_text(encoding="utf-8")) == {"agents": {"scripted": {"model": "small"}}}


async def test_esc_from_a_rows_choices_goes_back_to_the_list_and_esc_from_the_list_closes_it(tmp_path: Path) -> None:
    path = _path(tmp_path)
    app, orch = _app(path, turns=[[TurnStarted("t1"), TurnEnded("t1")]])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await _open(pilot, app)
        await _row(pilot, app, 4, "mode")
        await pilot.press("escape")
        await wait_until(pilot, lambda: app.choice.purpose == CONFIG and app.choice.is_open)
        assert app.choice.selected == 3  # on the row it came from
        await pilot.press("escape")
        await wait_until(pilot, lambda: not app.choice.is_open and app.prompt.display)
        assert not path.exists() and not _notices(app)
        assert orch.called("interrupt") == []


async def test_the_mode_row_never_offers_a_mode_that_asks_nothing(tmp_path: Path) -> None:
    app, _ = _app(_path(tmp_path))
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await _open(pilot, app)
        await _row(pilot, app, 4, "mode")
        assert [item.id for item in app.choice.items][1:] == ["default", "accept_edits", "plan"]
        assert "bypass" in [m.id for m in app.capabilities.modes]  # the session offers it; /config does not


async def test_the_effort_row_offers_the_efforts_of_the_saved_model(tmp_path: Path) -> None:
    app, _ = _app(_path(tmp_path, {"agents": {"scripted": {"model": "medium"}}}))
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await _open(pilot, app)
        await _row(pilot, app, 3, "effort")
        assert _labels(app) == [NO_SAVED_LABEL, "low", "high"]  # medium's, not the session's large


async def test_a_save_that_cannot_be_written_holds_for_the_window_with_one_line(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = _path(tmp_path)
    app, _ = _app(path)

    def refuse(src: object, dst: object) -> None:
        raise PermissionError("read-only")

    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        monkeypatch.setattr(settings_mod.os, "replace", refuse)
        await _open(pilot, app)
        await _row(pilot, app, 2, "model")
        await pilot.press("2")
        await wait_until(pilot, lambda: bool(rows(app, ErrorRow)))
        assert rows(app, ErrorRow)[0].text == (
            f"abc could not save the setting in {path}, so it holds for this window only.")
        assert "Model: Large" in _labels(app) and not path.exists() and not _notices(app)


# --- when /config runs ------------------------------------------------------------------------------------------


async def test_config_is_refused_while_an_approval_is_open_and_runs_while_a_turn_does(tmp_path: Path) -> None:
    app, orch = _app(_path(tmp_path), turns=[[TurnStarted("t1"), ASK, TurnEnded("t1")]])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"go", "enter")
        await wait_until(pilot, lambda: app.approval.is_open)
        await app.submit("/config")
        assert _notices(app)[-1] == CONFIG_APPROVAL and not app.choice.is_open and app.approval.is_open
        app.approval.close()  # put the prompt back to type while the turn still runs
        app._restore_prompt()
        assert app.busy
        await _open(pilot, app)
        assert orch.called("send") == [orch.called("send")[0]]  # /config sent nothing


async def test_abcs_own_config_wins_over_a_session_command_of_the_same_name(tmp_path: Path) -> None:
    app, orch = _app(_path(tmp_path), commands=(SlashCommand("config", "the agent's own"),))
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await _open(pilot, app)
        assert orch.called("send") == [] and orch.called("run_command") == []


async def test_status_names_the_settings_file_or_none(tmp_path: Path) -> None:
    path = _path(tmp_path)
    for settings_path, shown in ((path, str(path)), (None, "none")):
        app, _ = _app(settings_path)
        async with app.run_test(size=SIZE) as pilot:
            await started(pilot, app)
            await pilot.press(*"/status", "enter")
            await wait_until(pilot, lambda shown_app=app: bool(_notices(shown_app)))
            line = next(line for line in _notices(app)[-1].splitlines() if line.strip().startswith("Settings"))
            assert line.split(None, 1)[1] == shown


# --- the screen's side of a start with saved values -------------------------------------------------------------


class _NoStart(ScriptedOrchestrator):
    """A session that cannot start: its one event is `SessionEnded(failed_to_start)`."""

    async def start(self, options: SessionOptions) -> None:
        self.calls.append(Call("start", (options,)))
        self._queue.put_nowait(SessionEnded("failed_to_start", None, "no model m1"))


async def test_a_start_with_saved_values_that_never_was_ready_leaves_the_screen_for_one_fresh_start(
        tmp_path: Path) -> None:
    orch = _NoStart(ready())
    app = ChatApp(orch, SessionOptions(cwd="/work", model="m1"), tick=0.02, settings=load_settings(_path(tmp_path)),
                  agent_names=NAMES, saved_start={"model": "m1"}, first_message="hello")
    async with app.run_test(size=SIZE) as pilot:
        await wait_until(pilot, lambda: app.start_failed)
        await wait_until(pilot, lambda: bool(orch.called("close")))
    assert app.start_error == "no model m1" and app.return_code == 0


async def test_a_start_without_saved_values_that_fails_ends_as_before(tmp_path: Path) -> None:
    orch = _NoStart(ready())
    app = ChatApp(orch, SessionOptions(cwd="/work", model="m1"), tick=0.02, settings=load_settings(_path(tmp_path)),
                  agent_names=NAMES, start_notices=["a line from the start"])
    async with app.run_test(size=SIZE) as pilot:
        await wait_until(pilot, lambda: app.ended)
        await wait_until(pilot, lambda: bool(rows(app, ErrorRow)))
        assert not app.start_failed and "no model m1" in rows(app, ErrorRow)[-1].text
        assert _notices(app) == ["a line from the start"]  # handed over lines still show
        assert orch.called("close") == []


async def test_the_lines_handed_over_show_once_the_session_is_ready(tmp_path: Path) -> None:
    app, _ = _app(_path(tmp_path), start_notices=["first line", "second line"])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await wait_until(pilot, lambda: len(_notices(app)) == 2)
        assert _notices(app) == ["first line", "second line"]


async def test_a_saved_mode_refused_after_the_session_is_ready_says_it_came_from_the_settings_file(
        tmp_path: Path) -> None:
    app, orch = _app(_path(tmp_path), saved_start={"mode": "plan"})
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        orch.push(CallFailed("set_mode", "agy refused the mode: plan mode is off today"),
                  CallFailed("set_mode", "refused again"))
        await wait_until(pilot, lambda: len(rows(app, ErrorRow)) == 2)
        assert _notices(app) == ["The mode plan came from the settings file. /config changes it."]  # once

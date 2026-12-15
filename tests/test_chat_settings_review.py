"""What the reviews of abc's settings and `/config` found, each fixed and pinned here.

The settings file: two windows saving at the same moment, a file nested deeper than Python reads, a value in the
file that cannot be written back, a file another window holds open as the new one is put in place. The command
line: a message given with `-r` after a second start, and the line for a saved default agent that does not start.
The screen: that message left in the prompt box, that line, a page of saved sessions that comes while `/config` is
open, and the lines that say a refused model or effort came from the settings file.
"""

from __future__ import annotations

import dataclasses
import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any, ClassVar

import pytest
from test_chat_app import CAPS, SIZE, plain, ready, rows, started, wait_until

from agent_bridge.chat import app as app_module
from agent_bridge.chat import cli, theme
from agent_bridge.chat import settings as settings_mod
from agent_bridge.chat.app import CONFIG, CONFIG_ROW, ChatApp
from agent_bridge.chat.contract import (
    Call,
    CallFailed,
    Capabilities,
    SessionEnded,
    SessionInfo,
    SessionList,
    SessionOptions,
    SessionReady,
    TurnEnded,
    TurnStarted,
)
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.chat.settings import load_settings
from agent_bridge.chat.transcript import NoticeRow

NAMES = ("codex", "scripted")


def _file(tmp_path: Path, content: Any = None) -> Path:
    path = tmp_path / "chat" / "config.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    if content is not None:
        path.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")
    return path


def _on_disk(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


# --- the settings file ------------------------------------------------------------------------------------------


def test_a_save_waits_for_another_windows_save_so_both_settings_stay(tmp_path: Path) -> None:
    path = _file(tmp_path, {})
    holding, let_go = threading.Event(), threading.Event()

    def other_window() -> None:
        with settings_mod._locked(path):  # in the middle of its save: it has read the file and not yet written
            holding.set()
            let_go.wait(10)
            settings_mod._write_atomic(path, {"default_agent": "codex"})

    other = threading.Thread(target=other_window)
    other.start()
    assert holding.wait(10)
    threading.Timer(0.2, let_go.set).start()
    assert load_settings(path).save(("theme",), "light") is None
    other.join(10)
    assert _on_disk(path) == {"default_agent": "codex", "theme": "light"}


def test_a_save_leaves_no_lock_behind_and_removes_one_a_dead_window_left(tmp_path: Path) -> None:
    path = _file(tmp_path, {})
    lock = path.with_name("config.json.lock")
    lock.write_text("", encoding="utf-8")
    long_ago = time.time() - 3600
    os.utime(lock, (long_ago, long_ago))
    began = time.monotonic()
    assert load_settings(path).save(("theme",), "light") is None
    assert time.monotonic() - began < settings_mod.LOCK_WAIT  # it did not wait for the dead window
    assert [p.name for p in path.parent.iterdir()] == ["config.json"] and _on_disk(path) == {"theme": "light"}


def test_a_lock_that_is_never_let_go_does_not_stop_a_save(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = _file(tmp_path, {})
    path.with_name("config.json.lock").write_text("", encoding="utf-8")  # fresh: held by a window that is alive
    monkeypatch.setattr(settings_mod, "LOCK_WAIT", 0.1)
    assert load_settings(path).save(("theme",), "light") is None
    assert _on_disk(path) == {"theme": "light"}
    assert path.with_name("config.json.lock").exists()  # not this save's to remove


def test_a_file_nested_deeper_than_python_reads_is_left_out_as_a_whole(tmp_path: Path) -> None:
    depth = sys.getrecursionlimit() * 50
    path = _file(tmp_path, '{"later": ' + "[" * depth + "]" * depth + ', "theme": "light"}')
    loaded = load_settings(path)
    assert loaded.theme is None
    assert loaded.problem == f"abc could not read its settings file {path}. It starts with its own defaults."


def test_a_value_in_the_file_that_cannot_be_written_back_holds_the_setting_in_the_window(tmp_path: Path) -> None:
    text = '{"later": "\\ud800", "theme": "dark"}'  # half of a pair: it reads, and cannot be written as UTF-8
    path = _file(tmp_path, text)
    loaded = load_settings(path)
    assert loaded.problem is None and loaded.theme == "dark"
    line = loaded.save(("theme",), "light")
    assert line == f"abc could not save the setting in {path}, so it holds for this window only."
    assert loaded.theme == "light" and path.read_text(encoding="utf-8") == text
    assert [p.name for p in path.parent.iterdir()] == ["config.json"]


def test_the_new_file_is_put_in_place_again_when_another_window_had_the_old_one_open(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = _file(tmp_path, {"default_agent": "agy"})
    real, tries = os.replace, []

    def busy_once(src: Any, dst: Any) -> None:
        tries.append(dst)
        if len(tries) == 1:
            raise PermissionError("the file is open in another window")
        real(src, dst)

    monkeypatch.setattr(settings_mod.os, "replace", busy_once)
    assert load_settings(path).save(("theme",), "light") is None
    assert len(tries) == 2 and _on_disk(path) == {"default_agent": "agy", "theme": "light"}


# --- the command line -------------------------------------------------------------------------------------------


class _Screen:
    """Stands in for `ChatApp`. The first one ends as a start that never was ready does; with `picked`, after the
    user picked that session in its picker."""

    made: ClassVar[list[_Screen]] = []
    picked: ClassVar[str | None] = None

    def __init__(self, orchestrator: Any, options: SessionOptions, **asks: Any) -> None:
        self.orchestrator, self.options, self.asks = orchestrator, options, asks
        self.return_code = 0
        self.start_failed = False
        self.start_error: str | None = None
        _Screen.made.append(self)

    def run(self) -> None:
        if len(_Screen.made) == 1:
            self.start_failed, self.start_error = True, "no such model"
            if _Screen.picked:
                self.options = dataclasses.replace(self.options, resume=_Screen.picked)

    def session_to_reopen(self) -> str | None:
        return None


@pytest.fixture
def screens(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    state = tmp_path / "state"
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(state))
    _Screen.made, _Screen.picked = [], None
    monkeypatch.setattr(app_module, "ChatApp", _Screen)
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (object(), None))
    return _file(state, {"default_agent": "codex", "agents": {"codex": {"model": "m1"}}})


def test_a_message_given_with_a_picked_session_stays_unsent_on_the_second_start(screens: Path) -> None:
    _Screen.picked = "the-picked-session"
    assert cli.main(["hello there", "-r"]) == 0  # the picker, and a message
    first, second = _Screen.made
    assert first.asks == {"first_message": "hello there", "pick_session": True} and not first.hold_first_message
    assert second.options.resume == "the-picked-session" and second.asks == {"first_message": "hello there"}
    assert second.hold_first_message  # the screen leaves it in the prompt box


def test_a_message_given_alone_is_sent_on_the_second_start(screens: Path) -> None:
    assert cli.main(["hello there"]) == 0
    second = _Screen.made[1]
    assert second.asks == {"first_message": "hello there"} and not second.hold_first_message


def test_the_screen_is_handed_the_line_for_a_saved_default_agent_that_does_not_start(screens: Path) -> None:
    assert cli.main([]) == 0
    line = (f"abc started codex because it is the default agent saved in {screens}. --orchestrator NAME starts "
            "another agent for one start; /config changes the default.")
    assert [screen.failed_start_note for screen in _Screen.made] == [line, line]


def test_no_such_line_when_the_agent_was_asked_for_by_flag(screens: Path) -> None:
    assert cli.main(["--orchestrator", "codex"]) == 0
    assert [screen.failed_start_note for screen in _Screen.made] == [None, None]


def test_a_saved_default_agent_that_does_not_load_is_named_on_the_terminal(
        screens: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (None, "codex is not set up"))
    assert cli.main([]) == 1
    assert capsys.readouterr().err.splitlines() == [
        "codex is not set up",
        f"abc started codex because it is the default agent saved in {screens}. --orchestrator NAME starts another "
        "agent for one start; /config changes the default.",
        cli.other_agents_line("codex")]


class _NoStart(ScriptedOrchestrator):
    """A session that cannot start: its one event is `SessionEnded(failed_to_start)`."""

    async def start(self, options: SessionOptions) -> None:
        self.calls.append(Call("start", (options,)))
        self._queue.put_nowait(SessionEnded("failed_to_start", None, "codex is not signed in"))


class _Stdin:
    def isatty(self) -> bool:
        return True


def test_print_mode_names_a_saved_default_agent_that_does_not_start(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    state = tmp_path / "state"
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(state))
    path = _file(state, {"default_agent": "codex"})
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (_NoStart(ready()), None))
    monkeypatch.setattr(sys, "stdin", _Stdin())
    assert cli.main(["-p", "hello"]) == 1
    assert capsys.readouterr().err.splitlines()[-2:] == [
        f"abc started codex because it is the default agent saved in {path}. --orchestrator NAME starts another "
        "agent for one start; /config changes the default.", cli.other_agents_line("codex")]


# --- the screen -------------------------------------------------------------------------------------------------


def _notices(app: ChatApp) -> list[str]:
    return [plain(row).split(f"{theme.RESULT}  ", 1)[-1] for row in rows(app, NoticeRow)]


def _screen(orch: ScriptedOrchestrator, tmp_path: Path, **kw: Any) -> ChatApp:
    return ChatApp(orch, SessionOptions(cwd="/work"), tick=0.02, settings=load_settings(_file(tmp_path)),
                   agent_names=NAMES, **kw)


async def test_a_held_message_is_left_in_the_prompt_box_and_not_sent(tmp_path: Path) -> None:
    orch = ScriptedOrchestrator(ready(), [[TurnStarted("t1"), TurnEnded("t1")]])
    app = _screen(orch, tmp_path, first_message="hello there")
    app.hold_first_message = True
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await wait_until(pilot, lambda: app.prompt.text == "hello there")
        await pilot.pause(0.2)
        assert orch.called("send") == []


async def test_a_start_that_fails_shows_the_line_about_the_saved_default_agent(tmp_path: Path) -> None:
    app = _screen(_NoStart(ready()), tmp_path)
    app.failed_start_note = "abc started codex because it is the default agent saved."
    async with app.run_test(size=SIZE) as pilot:
        await wait_until(pilot, lambda: app.ended)
        await wait_until(pilot, lambda: bool(_notices(app)))
        assert _notices(app) == ["abc started codex because it is the default agent saved."]


async def test_a_session_that_started_never_shows_that_line(tmp_path: Path) -> None:
    orch = ScriptedOrchestrator(ready())
    app = _screen(orch, tmp_path)
    app.failed_start_note = "abc started codex because it is the default agent saved."
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        orch.push(SessionEnded("failed_to_start", None, "it went away"))
        await wait_until(pilot, lambda: app.ended)
        await pilot.pause(0.1)
        assert _notices(app) == []


class _SlowList(ScriptedOrchestrator):
    """Its page of saved sessions comes only when the test pushes it."""

    async def list_sessions(self, cursor: str | None = None) -> None:
        self.calls.append(Call("list_sessions", (cursor,)))


async def test_a_page_of_sessions_that_comes_while_config_is_open_is_not_put_over_it(tmp_path: Path) -> None:
    caps = dataclasses.replace(CAPS, resume=True, sessions=True)
    orch = _SlowList(ready(caps))
    app = _screen(orch, tmp_path)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"/resume", "enter")
        await wait_until(pilot, lambda: bool(orch.called("list_sessions")))
        await pilot.press(*"/config", "enter")
        await wait_until(pilot, lambda: app.choice.is_open and app.choice.purpose == CONFIG)
        await pilot.press("1")  # the default agent's choices
        await wait_until(pilot, lambda: app.choice.purpose == CONFIG_ROW + "default_agent")
        orch.push(SessionList((SessionInfo("other-session", name="another conversation"),)))
        await pilot.pause(0.2)
        assert app.choice.purpose == CONFIG_ROW + "default_agent"  # the settings, still
        await pilot.press("2")  # codex
        await wait_until(pilot, lambda: app.settings.default_agent == "codex")
        assert orch.called("open_session") == []


def _refusing(call: str, message: str) -> ScriptedOrchestrator:
    """A session that says, right after it is ready, that it refused what the start asked for (as agy does)."""
    orch = ScriptedOrchestrator(ready())
    orch.push(CallFailed(call, message))
    return orch


@pytest.mark.parametrize(("call", "key", "value", "line"), [
    ("set_model", "model", "m1", "The model m1 came from the settings file. /config changes it."),
    ("set_effort", "effort", "e1", "The effort e1 came from the settings file. /config changes it."),
])
async def test_a_saved_model_or_effort_the_agent_refuses_is_said_to_come_from_the_settings_file(
        tmp_path: Path, call: str, key: str, value: str, line: str) -> None:
    orch = ScriptedOrchestrator(ready())
    app = _screen(orch, tmp_path, saved_start={key: value})
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        orch.push(CallFailed(call, f"no {key} {value}"))
        await wait_until(pilot, lambda: line in _notices(app))
        orch.push(CallFailed(call, f"no {key} {value}"))
        await pilot.pause(0.2)
        assert _notices(app).count(line) == 1  # said once


async def test_a_model_the_user_picked_in_the_window_is_not_said_to_come_from_the_settings_file(
        tmp_path: Path) -> None:
    orch = ScriptedOrchestrator(ready())
    app = _screen(orch, tmp_path, saved_start={"model": "m1"})
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"/model small", "enter")
        await wait_until(pilot, lambda: bool(orch.called("set_model")))
        orch.push(CallFailed("set_model", "no model small"))
        await pilot.pause(0.2)
        assert not any("settings file" in text for text in _notices(app))


FAILS = [TurnStarted("t1"), TurnEnded("t1", status="failed", error="There is no model m1.")]
FAILS_AGAIN = [TurnStarted("t2"), TurnEnded("t2", status="failed", error="There is no model m1.")]
TURN_LINE = ("This session started with the saved model m1 and effort e1. /model and /effort change them for this "
             "session, /config the saved ones.")


async def test_a_first_turn_that_fails_in_a_session_started_with_saved_values_says_so_once(tmp_path: Path) -> None:
    orch = ScriptedOrchestrator(ready(), [FAILS, FAILS_AGAIN])
    app = _screen(orch, tmp_path, saved_start={"model": "m1", "effort": "e1", "mode": "plan"})
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"go", "enter")
        await wait_until(pilot, lambda: TURN_LINE in _notices(app))
        await pilot.press(*"again", "enter")
        await wait_until(pilot, lambda: app._turns_ended == 2)
        await pilot.pause(0.1)
        assert _notices(app).count(TURN_LINE) == 1


async def test_a_later_turn_that_fails_says_nothing_about_the_settings_file(tmp_path: Path) -> None:
    orch = ScriptedOrchestrator(ready(), [[TurnStarted("t1"), TurnEnded("t1")], FAILS_AGAIN])
    app = _screen(orch, tmp_path, saved_start={"model": "m1", "effort": "e1"})
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"go", "enter")
        await wait_until(pilot, lambda: app._turns_ended == 1)
        await pilot.press(*"again", "enter")
        await wait_until(pilot, lambda: app._turns_ended == 2)
        await pilot.pause(0.1)
        assert not any("saved" in text for text in _notices(app))


async def test_a_first_turn_that_fails_without_saved_values_says_nothing_more(tmp_path: Path) -> None:
    orch = ScriptedOrchestrator(ready(), [FAILS])
    app = _screen(orch, tmp_path)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"go", "enter")
        await wait_until(pilot, lambda: app._turns_ended == 1)
        await pilot.pause(0.1)
        assert _notices(app) == []


# --- what the second review found -------------------------------------------------------------------------------


def test_a_file_that_cannot_be_opened_is_not_written_over(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    whole = {"default_agent": "agy", "later": {"kept": 1}, "agents": {"agy": {"model": "m"}}}
    path = _file(tmp_path, whole)
    loaded = load_settings(path)
    real = Path.read_text

    def refused(self: Path, *args: Any, **kw: Any) -> str:
        if self == path:
            raise PermissionError("another program has the file")
        return real(self, *args, **kw)

    monkeypatch.setattr(Path, "read_text", refused)
    line = loaded.save(("theme",), "light")
    monkeypatch.undo()
    assert line == f"abc could not save the setting in {path}, so it holds for this window only."
    assert _on_disk(path) == whole and loaded.theme == "light"
    assert [p.name for p in path.parent.iterdir()] == ["config.json"]  # no copy of a file that was never broken


def test_a_file_that_opens_on_the_second_try_is_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = _file(tmp_path, {"theme": "light"})
    real, tries = Path.read_text, []

    def busy_once(self: Path, *args: Any, **kw: Any) -> str:
        if self == path:
            tries.append(self)
            if len(tries) == 1:
                raise PermissionError("another window is putting its new file in place")
        return real(self, *args, **kw)

    monkeypatch.setattr(Path, "read_text", busy_once)
    loaded = load_settings(path)
    assert loaded.problem is None and loaded.theme == "light" and len(tries) == 2


@pytest.mark.parametrize("mode", ["BYPASSPERMISSIONS", "bypass-permissions", "Full-Access", "full_access",
                                  "fullAccess"])
def test_a_never_saved_mode_in_another_case_or_punctuation_is_never_saved_either(tmp_path: Path, mode: str) -> None:
    path = _file(tmp_path, {"agents": {"claude": {"mode": mode, "model": "m"}}})
    loaded = load_settings(path)
    assert loaded.agent("claude") == {"model": "m"}
    assert loaded.problem == (f"abc left out the mode {mode} saved for claude in {path}. That mode asks nothing, so "
                              "abc never starts in it from the settings file.")
    with pytest.raises(ValueError, match="asks nothing"):
        loaded.save(("agents", "claude", "mode"), mode)


@pytest.mark.parametrize("mode", ["bypassPermissions ", " plan", "plan​", "full access", "plan\n"])
def test_a_saved_mode_with_anything_but_plain_id_characters_is_left_out(tmp_path: Path, mode: str) -> None:
    path = _file(tmp_path, {"agents": {"claude": {"mode": mode, "model": "m"}}})
    loaded = load_settings(path)
    assert loaded.agent("claude") == {"model": "m"}
    assert loaded.problem == (f"abc left out what it could not read in its settings file {path}: "
                              "agents.claude.mode. It uses its own defaults there.")
    with pytest.raises(ValueError, match="cannot be"):
        loaded.save(("agents", "claude", "mode"), mode)


def test_the_modes_the_agents_have_today_are_still_saved(tmp_path: Path) -> None:
    loaded = load_settings(_file(tmp_path, {}))
    for mode in ("default", "acceptEdits", "plan", "auto", "dontAsk", "workspace", "ask", "accept-edits"):
        assert loaded.save(("agents", "a", "mode"), mode) is None
        assert load_settings(loaded.path).agent("a") == {"mode": mode}


def test_every_agent_abc_has_lists_only_unattended_modes_the_never_saved_list_holds() -> None:
    assert sorted(cli.ORCHESTRATORS) == ["agy", "claude", "codex", "nvidia"]  # a new agent: read its modes first
    for name in cli.ORCHESTRATORS:
        orchestrator, problem = cli.load_orchestrator(name)
        assert problem is None, name
        for mode in orchestrator._capabilities().unattended_modes:
            assert settings_mod.never_saved(mode) and mode in settings_mod.NEVER_SAVED_MODES, (name, mode)


def test_a_mode_agy_lists_that_abc_does_not_know_is_not_offered_for_saving() -> None:
    from agent_bridge.chat.agy import AgyOrchestrator
    from agent_bridge.chat.contract import Choice

    orch = AgyOrchestrator()
    orch._modes = (Choice("default", "Default"), Choice("plan", "Plan"), Choice("yolo", "Yolo"))
    assert orch._capabilities().unattended_modes == ("yolo",)
    orch._modes = tuple(Choice(mode, mode) for mode in ("default", "accept-edits", "auto", "plan"))
    assert orch._capabilities().unattended_modes == ()


def _options(argv: list[str], saved: Any, *, mode: bool) -> dict[str, str]:
    args = cli.build_parser().parse_args(argv)
    return cli.saved_start(args, saved, "codex", mode=mode)


def test_a_reopened_session_keeps_its_own_model_and_effort_and_takes_the_saved_mode(tmp_path: Path) -> None:
    saved = load_settings(_file(tmp_path, {"agents": {"codex": {"model": "m1", "effort": "e1", "mode": "ask"}}}))
    everything = {"model": "m1", "effort": "e1", "mode": "ask"}
    assert _options([], saved, mode=True) == everything
    assert _options(["-r"], saved, mode=True) == everything  # the picker: no session is chosen yet
    assert _options(["--resume", "some-id"], saved, mode=True) == {"mode": "ask"}
    assert _options(["--continue"], saved, mode=True) == {"mode": "ask"}
    assert _options(["--resume", "some-id"], saved, mode=False) == {}  # print mode never takes the mode
    assert _options(["--resume", "some-id", "--model", "typed"], saved, mode=True) == {"mode": "ask"}


async def test_a_session_picked_before_the_start_keeps_its_own_model_and_effort() -> None:
    from test_chat_claude_pick import CLAUDE, PAGE, B, _picker, _Saved, _starts

    orch = _Saved(dataclasses.replace(ready(CLAUDE), session_id=B), [], saved=PAGE)
    app = ChatApp(orch, SessionOptions(cwd="/work", model="m1", effort="e1", mode="plan"), tick=0.02,
                  history_path=None, pick_session=True, saved_start={"model": "m1", "effort": "e1", "mode": "plan"})
    async with app.run_test(size=SIZE) as pilot:
        await _picker(pilot, app)
        await pilot.press("2")
        await started(pilot, app)
        (options,) = _starts(orch)
        assert (options.resume, options.model, options.effort, options.mode) == (B, None, None, "plan")
        assert app.saved_start == {"mode": "plan"}


async def test_a_new_session_from_the_picker_before_the_start_takes_the_saved_model_and_effort() -> None:
    from test_chat_claude_pick import CLAUDE, PAGE, _picker, _Saved, _starts

    orch = _Saved(ready(CLAUDE), [], saved=PAGE)
    app = ChatApp(orch, SessionOptions(cwd="/work", model="m1", effort="e1"), tick=0.02, history_path=None,
                  pick_session=True, saved_start={"model": "m1", "effort": "e1"})
    async with app.run_test(size=SIZE) as pilot:
        await _picker(pilot, app)
        await pilot.press("escape")
        await started(pilot, app)
        (options,) = _starts(orch)
        assert (options.resume, options.model, options.effort) == (None, "m1", "e1")


async def test_saving_a_model_removes_a_saved_effort_that_model_does_not_have(tmp_path: Path) -> None:
    path = _file(tmp_path, {"agents": {"scripted": {"model": "large", "effort": "medium"}}})
    orch = ScriptedOrchestrator(ready())
    app = ChatApp(orch, SessionOptions(cwd="/work"), tick=0.02, settings=load_settings(path), agent_names=NAMES)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"/config", "enter")
        await wait_until(pilot, lambda: app.choice.is_open and app.choice.purpose == CONFIG)
        await pilot.press("2")
        await wait_until(pilot, lambda: app.choice.purpose == CONFIG_ROW + "model")
        await pilot.press("3")  # Medium: its efforts are low and high
        await wait_until(pilot, lambda: app.choice.purpose == CONFIG)
        assert _on_disk(path) == {"agents": {"scripted": {"model": "medium"}}}
        await wait_until(pilot, lambda: "Removed the saved effort medium: Medium does not have it." in _notices(app))
        assert [item.label for item in app.choice.items][2] == "Effort: not saved"


async def test_saving_a_model_keeps_a_saved_effort_that_model_has(tmp_path: Path) -> None:
    path = _file(tmp_path, {"agents": {"scripted": {"model": "large", "effort": "high"}}})
    orch = ScriptedOrchestrator(ready())
    app = ChatApp(orch, SessionOptions(cwd="/work"), tick=0.02, settings=load_settings(path), agent_names=NAMES)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"/config", "enter")
        await wait_until(pilot, lambda: app.choice.is_open and app.choice.purpose == CONFIG)
        await pilot.press("2")
        await wait_until(pilot, lambda: app.choice.purpose == CONFIG_ROW + "model")
        await pilot.press("3")
        await wait_until(pilot, lambda: app.choice.purpose == CONFIG)
        assert _on_disk(path) == {"agents": {"scripted": {"model": "medium", "effort": "high"}}}
        assert not any("Removed" in text for text in _notices(app))


async def test_the_effort_row_of_a_saved_model_with_no_efforts_says_so(tmp_path: Path) -> None:
    caps = dataclasses.replace(CAPS, efforts=())  # no shared list: "Small" has no effort at all
    path = _file(tmp_path, {"agents": {"scripted": {"model": "small"}}})
    orch = ScriptedOrchestrator(ready(caps))
    app = ChatApp(orch, SessionOptions(cwd="/work"), tick=0.02, settings=load_settings(path), agent_names=NAMES)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"/config", "enter")
        await wait_until(pilot, lambda: app.choice.is_open and app.choice.purpose == CONFIG)
        await pilot.press("3")
        await wait_until(pilot, lambda: app.choice.purpose == CONFIG_ROW + "effort")
        assert [item.label for item in app.choice.items] == ["No saved default"]
        assert app.choice.note == "This model has no effort levels."


# --- after the reviews ------------------------------------------------------------------------------------------


async def test_the_modes_real_agy_lists_are_all_offered_for_saving(tmp_path: Path) -> None:
    from test_chat_agy import AgySession

    session = AgySession(tmp_path, "tools")  # a recording of agy 1.5: default, accept-edits, auto and plan
    caps = (await session.ready()).capabilities
    assert [mode.id for mode in caps.modes] == ["default", "accept-edits", "auto", "plan"]
    assert caps.unattended_modes == ()
    await session.close()


def test_a_folder_that_refuses_the_lock_does_not_hold_the_save_back(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = _file(tmp_path, {})
    real, tries = os.open, []

    def refuse_the_lock(target: Any, *args: Any, **kw: Any) -> int:
        if str(target).endswith(".lock"):
            tries.append(target)
            raise PermissionError("the folder cannot be written")
        return real(target, *args, **kw)

    monkeypatch.setattr(settings_mod.os, "open", refuse_the_lock)
    began = time.monotonic()
    assert load_settings(path).save(("theme",), "light") is None  # the save itself went through
    assert len(tries) == settings_mod.LOCK_REFUSALS and time.monotonic() - began < settings_mod.LOCK_WAIT / 2


def test_the_second_starts_line_names_only_the_saved_values_the_first_screen_still_had(
        screens: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _file(screens.parent.parent, {"agents": {"claude": {"model": "m1", "mode": "plan"}}})
    _Screen.picked = "the-picked-session"

    class _Picked(_Screen):
        def run(self) -> None:
            if len(_Screen.made) == 1:
                self.saved_start = {"mode": "plan"}  # as the screen does when a session is picked
            super().run()

    monkeypatch.setattr(app_module, "ChatApp", _Picked)
    assert cli.main(["-r"]) == 0
    second = _Screen.made[1]
    assert second.start_notices[-1].startswith("The session did not start with the saved mode plan, so abc started")

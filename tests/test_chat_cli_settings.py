"""`abc` and `abc -p` with a settings file: where each start value comes from (flag, else saved, else built-in), the
modes never taken from the file, the reopen line, the one fresh start without refused saved values, and doctor's row.

`main` runs with a stand-in for the screen and a scripted session in place of a real agent, so no screen and no agent
CLI start. Each test writes its own settings file into its own state folder.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, ClassVar

import pytest

from agent_bridge.chat import app as app_module
from agent_bridge.chat import cli, doctor
from agent_bridge.chat.contract import (
    Activity,
    Call,
    Capabilities,
    SessionEnded,
    SessionOptions,
    SessionReady,
    TurnEnded,
    TurnStarted,
)
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.stream_events import StreamEvent

SESSION = "00000000-0000-7000-8000-000000000009"


@pytest.fixture
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "state"
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(folder))
    return folder


def _save(state: Path, content: Any) -> Path:
    path = state / "chat" / "config.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")
    return path


class _App:
    """Stands in for `ChatApp`: runs nothing. `fail_first` makes the first one end as a start that never was ready
    would, with `start_failed` set."""

    made: ClassVar[list[_App]] = []
    fail_first = False
    reopen: str | None = None

    def __init__(self, orchestrator: Any, options: SessionOptions, **asks: Any) -> None:
        self.orchestrator, self.options, self.asks = orchestrator, options, asks
        self.return_code = 0
        self.start_failed = False
        self.start_error: str | None = None
        _App.made.append(self)

    def run(self) -> None:
        if _App.fail_first and len(_App.made) == 1:
            self.start_failed, self.start_error = True, "the model is not available"

    def session_to_reopen(self) -> str | None:
        return _App.reopen


@pytest.fixture
def screen(monkeypatch: pytest.MonkeyPatch, state: Path) -> list[str]:
    """The stand-in screen; gives the names `load_orchestrator` was called with."""
    _App.made, _App.fail_first, _App.reopen = [], False, None
    loaded: list[str] = []

    def load(name: str) -> tuple[object, None]:
        loaded.append(name)
        return object(), None

    monkeypatch.setattr(app_module, "ChatApp", _App)
    monkeypatch.setattr(cli, "load_orchestrator", load)
    return loaded


# --- where each start value comes from --------------------------------------------------------------------------


def test_the_agent_is_the_flag_else_the_saved_default_else_claude(
        screen: list[str], state: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main([]) == 0
    _save(state, {"default_agent": "codex"})
    assert cli.main([]) == 0
    assert cli.main(["--orchestrator", "agy"]) == 0
    assert screen == ["claude", "codex", "agy"]
    assert capsys.readouterr().err == ""


def test_a_saved_default_agent_abc_does_not_have_starts_claude_with_one_line(
        screen: list[str], state: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = _save(state, {"default_agent": "nope"})
    assert cli.main([]) == 0
    assert screen == ["claude"]
    line = f"abc has no agent called 'nope', the default agent saved in {path}. It starts claude."
    assert capsys.readouterr().err == line + "\n"
    assert _App.made[0].start_notices == (line,)


@pytest.mark.parametrize("key", ["model", "effort", "mode"])
def test_each_start_value_is_the_flag_else_the_saved_value_of_the_agent_used_else_none(
        screen: list[str], state: Path, key: str) -> None:
    _save(state, {"default_agent": "codex", "agents": {"codex": {"model": "m1", "effort": "e1", "mode": "ask"},
                                                       "claude": {"model": "m2"}}})
    saved = {"model": "m1", "effort": "e1", "mode": "ask"}[key]
    assert cli.main([]) == 0
    assert getattr(_App.made[-1].options, key) == saved
    assert _App.made[-1].saved_start == {"model": "m1", "effort": "e1", "mode": "ask"}
    assert cli.main([f"--{key}", "typed"]) == 0
    assert getattr(_App.made[-1].options, key) == "typed"  # the flag wins
    assert key not in _App.made[-1].saved_start
    assert cli.main(["--orchestrator", "agy"]) == 0
    assert getattr(_App.made[-1].options, key) is None  # nothing saved for agy: the built-in default


def test_a_saved_mode_that_asks_nothing_is_never_started_in_and_gets_one_line(
        screen: list[str], state: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = _save(state, {"agents": {"claude": {"mode": "bypassPermissions", "model": "opus"}}})
    assert cli.main([]) == 0
    app = _App.made[-1]
    assert app.options.mode is None and app.options.model == "opus" and not app.options.skip_permissions
    line = (f"abc left out the mode bypassPermissions saved for claude in {path}. That mode asks nothing, so abc "
            "never starts in it from the settings file.")
    assert capsys.readouterr().err == line + "\n"
    assert app.start_notices == (line,)  # and on the screen once it is ready


def test_the_screen_is_handed_the_settings_and_the_agent_names(screen: list[str], state: Path) -> None:
    path = _save(state, {"theme": "dark"})
    assert cli.main([]) == 0
    app = _App.made[-1]
    assert app.settings.path == path and app.settings.theme == "dark"
    assert app.agent_names == tuple(sorted(cli.ORCHESTRATORS))


# --- the reopen line --------------------------------------------------------------------------------------------


def test_the_reopen_line_names_the_agent_whenever_a_default_agent_is_saved(
        screen: list[str], state: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.reopen_line("claude", SESSION, default_saved=True) == (
        f"To reopen this session: abc --orchestrator claude --resume {SESSION}")
    assert cli.reopen_line("claude", SESSION) == f"To reopen this session: abc --resume {SESSION}"
    _App.reopen = SESSION
    _save(state, {"default_agent": "claude"})
    assert cli.main([]) == 0
    assert capsys.readouterr().out == f"To reopen this session: abc --orchestrator claude --resume {SESSION}\n"
    _save(state, {"default_agent": "codex"})
    assert cli.main([]) == 0
    assert capsys.readouterr().out == f"To reopen this session: abc --orchestrator codex --resume {SESSION}\n"


# --- one fresh start without the saved values -------------------------------------------------------------------


def test_a_start_with_saved_values_that_never_was_ready_starts_once_more_without_them(
        screen: list[str], state: Path) -> None:
    _save(state, {"default_agent": "codex", "agents": {"codex": {"model": "m1", "effort": "e1", "mode": "ask"}}})
    _App.fail_first = True
    assert cli.main(["--effort", "low", "hello there"]) == 0
    first, second = _App.made
    assert screen == ["codex", "codex"] and second.orchestrator is not first.orchestrator  # a fresh orchestrator
    assert (first.options.model, first.options.effort, first.options.mode) == ("m1", "low", "ask")
    assert (second.options.model, second.options.effort, second.options.mode) == (None, "low", None)
    assert second.saved_start == {} and second.asks == {"first_message": "hello there"}
    assert second.start_notices[-1] == (
        "The session did not start with the saved model m1 and mode ask, so abc started it without them. /config "
        "changes them. The first start ended with: the model is not available")


def test_no_second_start_without_saved_values(screen: list[str], state: Path) -> None:
    _save(state, {"agents": {"codex": {"model": "m1"}}})
    _App.fail_first = True
    assert cli.main(["--orchestrator", "codex", "--model", "typed"]) == 0
    assert len(_App.made) == 1 and screen == ["codex"]


# --- print mode -------------------------------------------------------------------------------------------------


class _Stdin:
    def isatty(self) -> bool:
        return True


def _scripted(name: str) -> ScriptedOrchestrator:
    ready = SessionReady(session_id=SESSION, model="m", effort=None, mode="default", cwd="/work",
                         capabilities=Capabilities(), orchestrator=name)
    return ScriptedOrchestrator(ready, [[TurnStarted("t1"), Activity(StreamEvent("message", text="Done.")),
                                         TurnEnded("t1")]])


@pytest.fixture
def printing(monkeypatch: pytest.MonkeyPatch, state: Path) -> dict[str, ScriptedOrchestrator]:
    made: dict[str, ScriptedOrchestrator] = {}

    def load(name: str) -> tuple[ScriptedOrchestrator, None]:
        made[name] = _scripted(name)
        return made[name], None

    monkeypatch.setattr(cli, "load_orchestrator", load)
    monkeypatch.setattr(sys, "stdin", _Stdin())
    monkeypatch.setattr(cli, "textual_available", lambda: False)
    return made


def _start_options(orch: ScriptedOrchestrator) -> SessionOptions:
    return orch.called("start")[0].args[0]


@pytest.mark.parametrize(("agent", "skip"), [("claude", True), ("agy", True), ("codex", False), ("nvidia", False)])
def test_print_mode_takes_the_saved_model_and_effort_never_the_saved_mode_and_keeps_its_skip_rule(
        printing: dict[str, ScriptedOrchestrator], state: Path, agent: str, skip: bool) -> None:
    _save(state, {"default_agent": agent, "agents": {agent: {"model": "m1", "effort": "e1", "mode": "plan"}}})
    assert cli.main(["-p", "hi"]) == 0
    options = _start_options(printing[agent])
    assert (options.model, options.effort, options.mode, options.skip_permissions) == ("m1", "e1", None, skip)


def test_print_mode_with_a_typed_mode_keeps_it_and_turns_the_skip_off(
        printing: dict[str, ScriptedOrchestrator], state: Path) -> None:
    _save(state, {"agents": {"claude": {"mode": "plan"}}})
    assert cli.main(["-p", "--mode", "default", "hi"]) == 0
    options = _start_options(printing["claude"])
    assert (options.mode, options.skip_permissions) == ("default", False)


def test_print_mode_names_the_saved_values_when_the_start_fails_and_does_not_start_again(
        monkeypatch: pytest.MonkeyPatch, state: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = _save(state, {"agents": {"codex": {"model": "m1", "mode": "ask"}}})
    made: list[ScriptedOrchestrator] = []

    class _NoStart(ScriptedOrchestrator):
        async def start(self, options: SessionOptions) -> None:
            await super().start(options)
            self._queue = type(self._queue)()
            self._queue.put_nowait(SessionEnded("failed_to_start", None, "no model m1"))

    def load(name: str) -> tuple[ScriptedOrchestrator, None]:
        made.append(_NoStart(_scripted(name).ready))
        return made[-1], None

    monkeypatch.setattr(cli, "load_orchestrator", load)
    monkeypatch.setattr(sys, "stdin", _Stdin())
    assert cli.main(["-p", "--orchestrator", "codex", "hi"]) == 1
    err = capsys.readouterr().err
    assert len(made) == 1  # never a second start
    assert "the session did not start: no model m1" in err
    assert (f"abc: this start used the saved model m1 from {path}. Give --model or --effort to start with others, "
            "or change the saved ones with /config on the screen.") in err


# --- abc doctor -------------------------------------------------------------------------------------------------


def test_doctor_has_one_row_for_the_settings_file(tmp_path: Path) -> None:
    folder = tmp_path / "state"
    path = folder / "chat" / "config.json"
    row = doctor.check_settings(folder)
    assert (row.status, row.detail) == ("ok", f"{path.resolve()} (not there yet: /config in abc makes it)")
    _save(folder, {"theme": "dark"})
    row = doctor.check_settings(folder)
    assert (row.status, row.detail) == ("ok", f"{path.resolve()} reads")
    _save(folder, "{broken")
    before = path.read_bytes()
    row = doctor.check_settings(folder)
    assert row.status == "warn" and row.detail == (
        f"abc could not read its settings file {path.resolve()}. It starts with its own defaults.")
    assert path.read_bytes() == before and not path.with_name("config.json.bad").exists()  # read only


def test_doctor_shows_the_settings_row_in_its_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    _save(home / "state", {"vim": "yes"})
    lines: list[str] = []
    doctor.run(["--json"], env={"AGENT_BRIDGE_STATE_DIR": str(home / "state")}, home=home,
               runner=lambda argv: (_ for _ in ()).throw(FileNotFoundError(argv[0])),
               resolvers={name: (lambda configured=None: (_ for _ in ()).throw(FileNotFoundError("no")))
                          for name in ("claude", "codex", "agy")},
               path_lookup=lambda name: None, lookup_all=lambda name: [], textual_version=lambda: "8.2.8",
               terminal=(True, None, "utf-8"), out=lines.append)
    rows = {c["name"]: c for c in json.loads("\n".join(lines))["checks"]}
    assert rows["settings"]["status"] == "warn" and "vim" in rows["settings"]["detail"]


# --- the names the settings are kept under ----------------------------------------------------------------------


def test_each_agents_name_on_the_screen_is_the_name_the_command_line_reads_its_settings_under() -> None:
    """`/config` saves under the name the session reports (`SessionReady.orchestrator`, the route's `name`); the
    command line reads under its `--orchestrator` name. They must be one word."""
    import importlib

    for key, target in cli.ORCHESTRATORS.items():
        module, _, attr = target.partition(":")
        assert getattr(importlib.import_module(module), attr).name == key


def test_print_mode_says_what_it_could_not_read_in_the_settings_file(
        printing: dict[str, ScriptedOrchestrator], state: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = _save(state, "{broken")
    assert cli.main(["-p", "hi"]) == 0
    assert f"abc could not read its settings file {path}. It starts with its own defaults." in capsys.readouterr().err
    assert _start_options(printing["claude"]).model is None


# --- two real screens in one run --------------------------------------------------------------------------------


def test_a_refused_start_with_saved_values_runs_a_second_real_screen(
        monkeypatch: pytest.MonkeyPatch, state: Path) -> None:
    """The whole path with the real screen, headless: the first session never is ready, the screen leaves, and a
    second screen opens on a fresh session without the saved values and shows the line about them."""
    from agent_bridge.chat.app import ChatApp
    from agent_bridge.chat.transcript import NoticeRow

    _save(state, {"agents": {"codex": {"model": "m1"}}})
    made: list[ChatApp] = []
    shown: list[str] = []

    class _NoStart(ScriptedOrchestrator):
        async def start(self, options: SessionOptions) -> None:
            self.calls.append(Call("start", (options,)))
            self._queue.put_nowait(SessionEnded("failed_to_start", None, "no model m1"))

    orchestrators = [_NoStart(_scripted("codex").ready), _scripted("codex")]

    class _Headless(ChatApp):
        def run(self, *args: Any, **kwargs: Any) -> Any:  # as the command line calls it, with no terminal
            made.append(self)
            return super().run(headless=True)

        async def on_mount(self) -> None:
            await super().on_mount()
            self.set_interval(0.02, self._leave_when_shown)

        def _leave_when_shown(self) -> None:
            if self.ready is not None and self.query(NoticeRow):
                shown.extend(str(row.render()) for row in self.query(NoticeRow))
                self.exit(0)

    monkeypatch.setattr(app_module, "ChatApp", _Headless)
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (orchestrators.pop(0), None))
    assert cli.main(["--orchestrator", "codex"]) == 0
    assert len(made) == 2 and made[0].start_failed and not made[1].start_failed
    assert made[0].orchestrator.called("start")[0].args[0].model == "m1"
    assert made[1].orchestrator.called("start")[0].args[0].model is None
    assert any("The session did not start with the saved model m1" in text for text in shown)

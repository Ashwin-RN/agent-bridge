"""`abc` and `abc -p` with a settings file: where each start value comes from (flag, else saved, else built-in), the
modes never taken from the file, the reopen line, the one fresh start without refused saved values, and doctor's row.

`main` runs with a stand-in for the screen and a scripted session in place of a real agent, so no screen and no agent
CLI start. Each test writes its own settings file into its own state folder.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest
from headless import Headless, Scripted, answered, headless

from agent_bridge.chat import cli, doctor
from agent_bridge.chat.contract import (Activity, Capabilities, SessionEnded, SessionOptions, SessionReady, TurnEnded,
    TurnStarted)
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


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch, state: Path) -> list[Scripted]:
    """The agents' stand-ins `abc` loaded, in order. Codex's first does not start when its model is `broken`."""
    headless(monkeypatch)
    loaded: list[Scripted] = []

    def load(name: str) -> tuple[Scripted, None]:
        saved = cli.load_saved().agent(name).get("model")
        loaded.append(Scripted(name, [answered()], session_id=SESSION,
                               fails="the model is not available" if saved == "broken" and not loaded else None))
        return loaded[-1], None

    monkeypatch.setattr(cli, "load_orchestrator", load)
    return loaded


def _names(opened: list[Scripted]) -> list[str]:
    return [one.ready.orchestrator for one in opened]


# --- where each start value comes from --------------------------------------------------------------------------


def test_the_agent_is_the_flag_else_the_saved_default_else_claude(
        opened: list[Scripted], state: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main([]) == 0
    _save(state, {"default_agent": "codex"})
    assert cli.main([]) == 0
    assert cli.main(["--orchestrator", "agy"]) == 0
    assert _names(opened) == ["claude", "codex", "agy"]
    assert capsys.readouterr().err == ""


def test_a_saved_default_agent_abc_does_not_have_starts_claude_with_one_line(
        opened: list[Scripted], state: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = _save(state, {"default_agent": "nope"})
    assert cli.main([]) == 0
    assert _names(opened) == ["claude"]
    line = f"abc has no agent called 'nope', the default agent saved in {path}. It starts claude."
    assert capsys.readouterr().err == line + "\n"
    assert Headless.made[0].lines == [line]


@pytest.mark.parametrize("key", ["model", "effort", "mode"])
def test_each_start_value_is_the_flag_else_the_saved_value_of_the_agent_used_else_none(
        opened: list[Scripted], state: Path, key: str) -> None:
    values = {"model": "m1", "effort": "e1", "mode": "ask"}
    _save(state, {"default_agent": "codex", "agents": {"codex": values, "claude": {"model": "m2"}}})
    assert cli.main([]) == 0
    assert getattr(_start_options(opened[-1]), key) == values[key]
    assert Headless.made[-1].agents[-1].saved == values
    assert cli.main([f"--{key}", "typed"]) == 0
    assert getattr(_start_options(opened[-1]), key) == "typed"  # the flag wins
    assert key not in Headless.made[-1].agents[-1].saved
    assert cli.main(["--orchestrator", "agy"]) == 0
    assert getattr(_start_options(opened[-1]), key) is None  # nothing saved for agy: the built-in default


def test_a_saved_mode_that_asks_nothing_is_never_started_in_and_gets_one_line(
        opened: list[Scripted], state: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = _save(state, {"agents": {"claude": {"mode": "bypassPermissions", "model": "opus"}}})
    assert cli.main([]) == 0
    options = _start_options(opened[-1])
    assert options.mode is None and options.model == "opus" and not options.skip_permissions
    line = (f"abc left out the mode bypassPermissions saved for claude in {path}. That mode asks nothing, so abc "
            "never starts in it from the settings file.")
    assert capsys.readouterr().err == line + "\n"
    assert Headless.made[-1].lines == [line]  # and in the window once the session is ready


def test_the_window_is_handed_the_settings_and_the_agent_names(opened: list[Scripted], state: Path) -> None:
    path = _save(state, {"theme": "dark"})
    assert cli.main([]) == 0
    hello = Headless.made[-1].hello
    assert hello.settings_path == str(path) and hello.settings == {"theme": "dark"}
    assert {agent.id for agent in hello.agents} == set(cli.ORCHESTRATORS)


# --- the reopen line --------------------------------------------------------------------------------------------


def test_the_reopen_line_names_the_agent_whenever_a_default_agent_is_saved(
        opened: list[Scripted], state: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.reopen_line("claude", SESSION, default_saved=True) == (
        f"To reopen this session: abc --orchestrator claude --resume {SESSION}")
    assert cli.reopen_line("claude", SESSION) == f"To reopen this session: abc --resume {SESSION}"
    _save(state, {"default_agent": "claude"})
    assert cli.main(["hello"]) == 0
    assert capsys.readouterr().out == f"To reopen this session: abc --orchestrator claude --resume {SESSION}\n"
    _save(state, {"default_agent": "codex"})
    assert cli.main(["hello"]) == 0
    assert capsys.readouterr().out == f"To reopen this session: abc --orchestrator codex --resume {SESSION}\n"


# --- one fresh start without the saved values -------------------------------------------------------------------


def test_a_start_with_saved_values_that_never_was_ready_starts_once_more_without_them(
        opened: list[Scripted], state: Path) -> None:
    _save(state, {"default_agent": "codex", "agents": {"codex": {"model": "broken", "effort": "e1", "mode": "ask"}}})
    assert cli.main(["--effort", "low", "hello there"]) == 0
    first, second = opened
    assert _names(opened) == ["codex", "codex"]  # a fresh orchestrator
    before, after = _start_options(first), _start_options(second)
    assert (before.model, before.effort, before.mode) == ("broken", "low", "ask")
    assert (after.model, after.effort, after.mode) == (None, "low", None)
    assert Headless.made[0].agents[-1].saved == {} and second.sent == ["hello there"] and first.sent == []
    assert Headless.made[0].lines[-1] == (
        "The session did not start with the saved model broken and mode ask, so abc started it without them. /config "
        "changes them. The first start ended with: the model is not available")


def test_no_second_start_without_saved_values(opened: list[Scripted], state: Path) -> None:
    _save(state, {"agents": {"codex": {"model": "broken"}}})
    assert cli.main(["--orchestrator", "codex", "--model", "typed"]) == 0
    assert _names(opened) == ["codex"] and Headless.made[0].error == "the model is not available"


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
    _save(home / "state", {"strip": "yes"})
    lines: list[str] = []
    doctor.run(["--json"], env={"AGENT_BRIDGE_STATE_DIR": str(home / "state")}, home=home,
               runner=lambda argv: (_ for _ in ()).throw(FileNotFoundError(argv[0])),
               resolvers={name: (lambda configured=None: (_ for _ in ()).throw(FileNotFoundError("no")))
                          for name in ("claude", "codex", "agy")},
               path_lookup=lambda name: None, lookup_all=lambda name: [],
               terminal=(True, None, "utf-8"), out=lines.append)
    rows = {c["name"]: c for c in json.loads("\n".join(lines))["checks"]}
    assert rows["settings"]["status"] == "warn" and "strip" in rows["settings"]["detail"]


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

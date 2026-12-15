"""A start whose agent does not start. The user chose the agent (`--orchestrator`, a saved default agent, a pick in the
window, or a start tied to it): abc goes back to the user, with the model picker in the window and the other agents
named on the terminal. Nobody chose (abc's own default): abc starts the next best agent by the public scores and what
is left of each plan, says so in one line, and goes on down the list; when none starts it says so and exits 1.

No agent CLI starts: `load_orchestrator` hands out stand-ins, and each test has its own state folder.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, ClassVar

import pytest

from agent_bridge import model_names, pick
from agent_bridge.chat import app as app_module
from agent_bridge.chat import cli, model_grid
from agent_bridge.chat.app import PICK_ANOTHER, ChatApp
from agent_bridge.chat.contract import (
    Activity,
    Call,
    Capabilities,
    ModelChoice,
    SessionEnded,
    SessionOptions,
    SessionReady,
    TurnEnded,
    TurnStarted,
)
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.config import classify_quota_pool
from agent_bridge.storage import BridgeStore
from agent_bridge.stream_events import StreamEvent
from test_chat_app import screen_text, wait_until

NOW = datetime.now(timezone.utc)
CODEX = [{"id": "gpt-7-astra", "label": "GPT-7-Astra", "efforts": ["high", "xhigh"]},
         {"id": "gpt-6-luna", "label": "GPT-6-Luna", "efforts": ["low", "medium", "xhigh"]}]
AGY = [{"id": "gemini-4-neon", "label": "Gemini 4 Neon", "efforts": ["high", "xhigh"]}]


def _week(backend: str, left: float) -> dict[str, Any]:
    return {"backend": backend, "pool": backend, "status": "ok", "windows": [
        {"id": "weekly", "window": "weekly", "used_percent": 100 - left, "remaining_percent": left,
         "reset_time": (NOW + timedelta(hours=100)).isoformat()}]}


@pytest.fixture
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A state folder whose plans list Codex's and agy's models, with Codex's week all but used up: agy ranks first,
    and Codex, with nothing it can be picked for, goes after with NVIDIA, in abc's order."""
    folder = tmp_path / "state"
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(folder))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex-home"))  # no API key sign-in: Codex is no paid backend
    path = model_names.models_path(folder)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"codex": {"models": CODEX}, "agy": {"models": AGY}}), encoding="utf-8")
    store = BridgeStore(folder)
    store.set_cached_quota("codex", _week("codex", 4))
    return folder


class _Screen:
    """Stands in for `ChatApp`. A screen on an agent in `failing` ends as a start that never was ready does: when the
    command line told it to leave (nobody chose the agent), at once with `start_failed` set."""

    made: ClassVar[list[_Screen]] = []
    failing: ClassVar[set[str]] = set()

    def __init__(self, orchestrator: Any, options: SessionOptions, **asks: Any) -> None:
        self.orchestrator, self.options, self.asks = orchestrator, options, asks
        self.return_code = 0
        self.start_failed = False
        self.start_error: str | None = None
        _Screen.made.append(self)

    def run(self) -> None:
        if self.orchestrator in _Screen.failing and self.leave_on_failed_start:
            self.start_failed, self.start_error = True, f"{self.orchestrator} is not signed in"

    def session_to_reopen(self) -> str | None:
        return None


@pytest.fixture
def screens(monkeypatch: pytest.MonkeyPatch, state: Path) -> list[str]:
    """The stand-in screen; gives the agents loaded, in order. An agent's orchestrator is its name."""
    _Screen.made, _Screen.failing = [], set()
    loaded: list[str] = []

    def load(name: str) -> tuple[str, None]:
        loaded.append(name)
        return name, None

    monkeypatch.setattr(app_module, "ChatApp", _Screen)
    monkeypatch.setattr(cli, "load_orchestrator", load)
    monkeypatch.setattr(cli, "textual_available", lambda: True)
    monkeypatch.setattr(cli, "refresher", lambda saved: None)
    return loaded


def _save(state: Path, content: dict[str, Any]) -> Path:
    path = state / "chat" / "config.json"
    path.write_text(json.dumps(content), encoding="utf-8")
    return path


# --- the order -------------------------------------------------------------------------------------------------


def test_the_agents_are_ranked_as_a_job_would_be_and_those_with_nothing_to_pick_go_last(state: Path) -> None:
    found = pick.candidates(state)
    plenty = pick.ranked(found, ["codex", "agy", "nvidia"], {}, pool_of=classify_quota_pool)
    assert [agent for agent, _ in plenty][-1] == "nvidia" and plenty[-1][1] is None
    assert {agent for agent, chosen in plenty if chosen is not None} == {"codex", "agy"}
    codex_out = {"codex": {"weekly": {"left_percent": 4, "reset_time": (NOW + timedelta(hours=100)).isoformat()}}}
    ranked = pick.ranked(found, ["codex", "agy", "nvidia"], codex_out, pool_of=classify_quota_pool)
    assert [(agent, chosen is not None) for agent, chosen in ranked] == [("agy", True), ("codex", False),
                                                                          ("nvidia", False)]


def test_the_order_reads_what_is_left_of_each_plan_from_the_bridges_last_readings(state: Path) -> None:
    assert cli.fallback_order(["claude"]) == [("agy", cli.FALLBACK_RANKED), ("codex", cli.FALLBACK_LISTED),
                                              ("nvidia", cli.FALLBACK_LISTED)]


# --- the window: nobody chose ----------------------------------------------------------------------------------


def test_a_default_agent_that_does_not_start_hands_the_window_to_the_next_best_agent(
        screens: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    _Screen.failing = {"claude"}
    assert cli.main([]) == 0
    assert screens == ["claude", "agy"]
    first, second = _Screen.made
    assert first.leave_on_failed_start and not first.pick_on_failed_start
    assert second.start_notices == ("claude did not start: claude is not signed in. abc started agy instead, the next "
                                    "best agent by the public scores and what is left of each plan. /model picks "
                                    "another.",)
    assert capsys.readouterr().err == ""


def test_a_message_given_for_the_default_agent_waits_unsent_on_the_next_one(screens: list[str]) -> None:
    _Screen.failing = {"claude"}
    assert cli.main(["fix the tests"]) == 0
    second = _Screen.made[1]
    assert second.asks == {"first_message": "fix the tests"} and second.hold_first_message
    assert cli.FALLBACK_HELD.strip() in second.start_notices[-1]


def test_the_fallback_goes_on_down_the_list_and_ends_non_zero_when_none_starts(
        screens: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    _Screen.failing = {"claude", "agy", "codex", "nvidia"}
    assert cli.main([]) == 1
    assert screens == ["claude", "agy", "codex", "nvidia"]
    assert _Screen.made[2].start_notices[-1].startswith(
        "claude did not start: claude is not signed in; agy did not start: agy is not signed in. abc started codex "
        "instead, the next agent abc has")
    assert capsys.readouterr().err.splitlines() == [
        "abc: no agent started.", *(f"abc: {name} did not start: {name} is not signed in." for name in screens)]


def test_a_default_agent_whose_cli_does_not_load_hands_over_with_its_problem(
        screens: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    loaded: list[str] = []

    def load(name: str) -> tuple[str | None, str | None]:
        loaded.append(name)
        return (None, "abc: the claude orchestrator is not in this install.") if name == "claude" else (name, None)

    monkeypatch.setattr(cli, "load_orchestrator", load)
    assert cli.main([]) == 0
    assert loaded == ["claude", "agy"]
    assert _Screen.made[0].start_notices[-1].startswith(
        "claude did not start: the claude orchestrator is not in this install. abc started agy instead")


def test_an_agent_that_bills_by_use_is_never_started_unasked(
        screens: list[str], state: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = state.parent / "codex-home"
    home.mkdir()
    (home / "auth.json").write_text(json.dumps({"auth_mode": "apikey"}), encoding="utf-8")
    _Screen.failing = {"claude", "agy", "codex", "nvidia"}
    assert cli.main([]) == 1
    assert screens == ["claude", "agy", "nvidia"]


# --- the window: the user chose ---------------------------------------------------------------------------------


@pytest.mark.parametrize("given", [["--orchestrator", "claude"], ["-c"], ["-r", "s-1"], ["--model", "opus"],
                                   ["--effort", "high"], ["--mode", "plan"], "saved"])
def test_a_chosen_or_tied_start_that_fails_goes_back_to_the_user(
        screens: list[str], state: Path, given: Any) -> None:
    if given == "saved":
        _save(state, {"default_agent": "claude"})
        given = []
    _Screen.failing = {"claude"}
    cli.main(given)
    assert screens == ["claude"]
    assert _Screen.made[0].pick_on_failed_start and not _Screen.made[0].leave_on_failed_start


def test_a_carry_on_is_tied_to_its_agent(state: Path) -> None:
    args = cli.build_parser().parse_args(["--carry-on", "c-1"])
    assert cli.agent_chosen(args, cli.load_saved())
    assert not cli.agent_chosen(cli.build_parser().parse_args([]), cli.load_saved())


def test_a_chosen_agent_whose_cli_does_not_load_names_the_others(
        screens: list[str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (None, "codex is not set up"))
    assert cli.main(["--orchestrator", "codex"]) == 1
    assert capsys.readouterr().err.splitlines() == [
        "codex is not set up", "abc also has agy, claude and nvidia: --orchestrator NAME starts one of them."]


class _NoStart(ScriptedOrchestrator):
    """A session that cannot start: its one event is `SessionEnded(failed_to_start)`."""

    async def start(self, options: SessionOptions) -> None:
        self.calls.append(Call("start", (options,)))
        self._queue.put_nowait(SessionEnded("failed_to_start", None, "not signed in"))


def _ready(name: str) -> SessionReady:
    return SessionReady(session_id="s-1", model="m", effort=None, mode="default", cwd="/work",
                        capabilities=Capabilities(), orchestrator=name)


async def test_the_window_of_a_chosen_agent_that_fails_opens_the_picker_and_a_pick_moves_to_that_agent(
        tmp_path: Path) -> None:
    model_grid.remember(tmp_path, "codex", (ModelChoice("sol", "GPT-6.2-Sol"),), (), "sol", None)
    orch = _NoStart(_ready("claude"))
    orch.name = "claude"
    app = ChatApp(orch, SessionOptions(cwd="/work"), tick=0.02, state_dir=tmp_path,
                  agent_names=("agy", "claude", "codex", "nvidia"))
    app.pick_on_failed_start = True
    async with app.run_test(size=(130, 40)) as pilot:
        await wait_until(pilot, lambda: app.ended and app.choice.is_open)
        await wait_until(pilot, lambda: PICK_ANOTHER in screen_text(app), timeout=3)
        assert PICK_ANOTHER in screen_text(app) and "not signed in" in screen_text(app)
        await pilot.press("tab", "enter")
        await wait_until(pilot, lambda: app.move_to is not None)
    assert app.move_to is not None and (app.move_to.agent, app.move_to.model) == ("codex", "sol")
    assert not app.start_failed


async def test_the_window_of_an_agent_nobody_chose_leaves_at_once_when_it_fails(tmp_path: Path) -> None:
    orch = _NoStart(_ready("claude"))
    app = ChatApp(orch, SessionOptions(cwd="/work"), tick=0.02, state_dir=tmp_path, agent_names=("claude", "codex"))
    app.leave_on_failed_start = True
    async with app.run_test(size=(100, 30)) as pilot:
        await wait_until(pilot, lambda: app.start_failed)
        await wait_until(pilot, lambda: bool(orch.called("close")))
    assert app.start_error == "not signed in" and not app.choice.is_open


# --- print mode -------------------------------------------------------------------------------------------------


class _Stdin:
    def isatty(self) -> bool:
        return True


class _PrintNoStart(ScriptedOrchestrator):
    async def start(self, options: SessionOptions) -> None:
        await super().start(options)
        self._queue = type(self._queue)()
        self._queue.put_nowait(SessionEnded("failed_to_start", None, "not signed in"))


@pytest.fixture
def printing(monkeypatch: pytest.MonkeyPatch, state: Path) -> dict[str, ScriptedOrchestrator]:
    """Print mode with Codex next in line; `failing` agents' sessions never start, the others answer "Done."."""
    made: dict[str, ScriptedOrchestrator] = {}
    failing: set[str] = {"claude"}

    def load(name: str) -> tuple[ScriptedOrchestrator, None]:
        kind = _PrintNoStart if name in failing else ScriptedOrchestrator
        made[name] = kind(_ready(name), [[TurnStarted("t1"), Activity(StreamEvent("message", text="Done.")),
                                          TurnEnded("t1")]])
        made[name].name = name
        return made[name], None

    monkeypatch.setattr(cli, "load_orchestrator", load)
    monkeypatch.setattr(cli, "fallback_order", lambda tried: [(name, cli.FALLBACK_RANKED) for name in
                                                              ("codex", "agy", "nvidia") if name not in tried])
    monkeypatch.setattr(sys, "stdin", _Stdin())
    made["failing"] = failing  # type: ignore[assignment]
    return made


def _options(orch: ScriptedOrchestrator) -> SessionOptions:
    return orch.called("start")[0].args[0]


def test_print_mode_runs_the_message_on_the_next_best_agent_and_says_its_narrower_mode(
        printing: dict[str, Any], capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["-p", "hi"]) == 0
    out, err = capsys.readouterr()
    assert out == "Done.\n"
    assert _options(printing["claude"]).skip_permissions and not _options(printing["codex"]).skip_permissions
    assert ("abc: claude did not start: not signed in. abc started codex instead, the next best agent by the public "
            "scores and what is left of each plan. codex runs in its own default mode, workspace (it asks nothing, "
            "and its work is held to the project folder), where claude would have acted without asking. "
            "--orchestrator NAME picks another.") in err.splitlines()


def test_print_mode_keeps_acting_without_asking_on_an_agent_that_offers_it(
        printing: dict[str, Any], capsys: pytest.CaptureFixture[str]) -> None:
    printing["failing"].add("codex")
    assert cli.main(["-p", "hi"]) == 0
    assert _options(printing["agy"]).skip_permissions
    assert "runs in its own default mode" not in capsys.readouterr().err.splitlines()[-1]


def test_print_mode_with_json_prints_one_object_however_many_agents_were_tried(
        printing: dict[str, Any], capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["-p", "--output-format", "json", "hi"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert len(out) == 1 and json.loads(out[0])["orchestrator"] == "codex"
    printing["failing"].update({"codex", "agy", "nvidia"})
    assert cli.main(["-p", "--output-format", "json", "hi"]) == 1
    out, err = capsys.readouterr()
    assert len(out.splitlines()) == 1 and json.loads(out)["orchestrator"] == "nvidia" and json.loads(out)["is_error"]
    assert err.splitlines()[-1] == "abc: no agent started."


def test_print_mode_goes_back_to_the_user_when_the_agent_was_chosen(
        printing: dict[str, Any], capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["-p", "--orchestrator", "claude", "hi"]) == 1
    assert "codex" not in printing
    assert capsys.readouterr().err.splitlines()[-1] == (
        "abc also has agy, codex and nvidia: --orchestrator NAME starts one of them.")

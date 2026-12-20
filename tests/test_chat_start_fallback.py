"""A start whose agent does not start. The user chose the agent (`--orchestrator`, a saved default agent, a pick in the
window, or a start tied to it): abc goes back to the user, who picks another in the window (`abc -p` names them). Nobody chose (abc's own default): abc starts the next best agent by the public scores and what
is left of each plan, says so in one line, and goes on down the list; when none starts it says so (`abc -p` exits 1).

No agent CLI starts: `load_orchestrator` hands out stand-ins, and each test has its own state folder.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from headless import Headless, Scripted, answered, headless

from agent_bridge import model_names, pick
from agent_bridge.chat import cli
from agent_bridge.chat.contract import (Activity, Capabilities, GivenBack, SessionEnded, SessionOptions, SessionReady, TurnEnded,
    TurnStarted)
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.config import classify_quota_pool
from agent_bridge.storage import BridgeStore
from agent_bridge.stream_events import StreamEvent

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


@pytest.fixture
def agents(monkeypatch: pytest.MonkeyPatch, state: Path) -> dict[str, Scripted]:
    """The agents' stand-ins loaded, in order; one named in `FAILING` is not signed in."""
    headless(monkeypatch)
    FAILING.clear()
    loaded: dict[str, Scripted] = {}

    def load(name: str) -> tuple[Scripted, None]:
        loaded[name] = Scripted(name, [answered()], fails=f"{name} is not signed in" if name in FAILING else None)
        return loaded[name], None

    monkeypatch.setattr(cli, "load_orchestrator", load)
    return loaded


FAILING: set[str] = set()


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
                                              ("nvidia", cli.FALLBACK_LISTED), ("openrouter", cli.FALLBACK_LISTED)]


# --- the window: nobody chose ----------------------------------------------------------------------------------


def test_a_default_agent_that_does_not_start_hands_the_window_to_the_next_best_agent(
        agents: dict[str, Scripted], capsys: pytest.CaptureFixture[str]) -> None:
    FAILING.add("claude")
    assert cli.main([]) == 0
    assert list(agents) == ["claude", "agy"]
    [one] = Headless.made
    assert one.lines == ["claude did not start: claude is not signed in. abc started agy instead, the next best agent "
                         "by the public scores and what is left of each plan. /model picks another."]
    assert one.error is None and capsys.readouterr().err == ""


def test_a_message_given_for_the_default_agent_comes_back_unsent_on_the_next_one(agents: dict[str, Scripted]) -> None:
    FAILING.add("claude")
    assert cli.main(["fix the tests"]) == 0
    [one] = Headless.made
    assert [event.text for event in one.told if isinstance(event, GivenBack)] == ["fix the tests"]
    assert agents["agy"].sent == [] and cli.FALLBACK_HELD.strip() in one.lines[-1]


def test_the_fallback_goes_on_down_the_list_and_the_window_is_told_when_none_starts(
        agents: dict[str, Scripted]) -> None:
    FAILING.update({"claude", "agy", "codex", "nvidia", "openrouter"})
    assert cli.main([]) == 0
    assert list(agents) == ["claude", "agy", "codex", "nvidia", "openrouter"]
    [one] = Headless.made
    assert one.error == "openrouter is not signed in"
    for name in ("claude", "agy", "codex"):
        assert f"{name} did not start: {name} is not signed in" in one.lines[-1]


def test_a_default_agent_whose_cli_does_not_load_hands_over_with_its_problem(
        agents: dict[str, Scripted], monkeypatch: pytest.MonkeyPatch) -> None:
    load = cli.load_orchestrator
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (
        (None, "abc: the claude orchestrator is not in this install.") if name == "claude" else load(name)))
    assert cli.main([]) == 0
    assert list(agents) == ["agy"]
    assert Headless.made[0].lines[-1].startswith(
        "claude did not start: the claude orchestrator is not in this install. abc started agy instead")


def test_an_agent_that_bills_by_use_is_never_started_unasked(agents: dict[str, Scripted], state: Path) -> None:
    home = state.parent / "codex-home"
    home.mkdir()
    (home / "auth.json").write_text(json.dumps({"auth_mode": "apikey"}), encoding="utf-8")
    FAILING.update({"claude", "agy", "codex", "nvidia", "openrouter"})
    assert cli.main([]) == 0
    assert list(agents) == ["claude", "agy", "nvidia", "openrouter"]


# --- the window: the user chose ---------------------------------------------------------------------------------


@pytest.mark.parametrize("given", [["--orchestrator", "claude"], ["-c"], ["-r", "s-1"], ["--model", "opus"],
                                   ["--effort", "high"], ["--mode", "plan"], "saved"])
def test_a_chosen_or_tied_start_that_fails_goes_back_to_the_user(
        agents: dict[str, Scripted], state: Path, given: Any) -> None:
    if given == "saved":
        _save(state, {"default_agent": "claude"})
        given = []
    FAILING.add("claude")
    assert cli.main(given) == 0
    assert list(agents) == ["claude"] and Headless.made[0].error == "claude is not signed in"


def test_a_carry_on_is_tied_to_its_agent(state: Path) -> None:
    args = cli.build_parser().parse_args(["--carry-on", "c-1"])
    assert cli.agent_chosen(args, cli.load_saved())
    assert not cli.agent_chosen(cli.build_parser().parse_args([]), cli.load_saved())


def test_a_chosen_agent_whose_cli_does_not_load_goes_back_to_the_user(
        agents: dict[str, Scripted], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (None, "codex is not set up"))
    assert cli.main(["--orchestrator", "codex"]) == 0
    assert Headless.made[0].error == "codex is not set up"


def _ready(name: str) -> SessionReady:
    return SessionReady(session_id="s-1", model="m", effort=None, mode="default", cwd="/work",
                        capabilities=Capabilities(), orchestrator=name)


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
        "abc also has agy, codex, nvidia and openrouter: --orchestrator NAME starts one of them.")

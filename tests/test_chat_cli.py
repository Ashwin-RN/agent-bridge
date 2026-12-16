"""`abc` start-up: its arguments, an install without its window, the demo, and loading an agent's route by name."""

from __future__ import annotations

import pytest
from headless import Headless, headless

from agent_bridge.chat import cli, window
from agent_bridge.chat.contract import TurnStarted


def test_abc_where_its_window_is_not_in_the_install_says_so_in_one_line_and_exits_1(
        monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(window, "program", lambda: ["no-such-window"])
    assert cli.main(["--demo"]) == 1
    out, err = capsys.readouterr()
    assert out == "" and len(err.splitlines()) == 1 and "abc -p" in err


def test_an_agent_that_is_not_in_the_install_is_said_in_the_window(monkeypatch: pytest.MonkeyPatch) -> None:
    headless(monkeypatch)
    monkeypatch.setattr(cli, "ORCHESTRATORS", {"claude": "agent_bridge.chat.not_built_here:Missing"})
    assert cli.main(["--orchestrator", "claude"]) == 0
    assert "claude orchestrator is not in this install" in (Headless.made[0].error or "")


def test_the_demo_plays_its_script_and_starts_no_agent(monkeypatch: pytest.MonkeyPatch) -> None:
    async def says(one: Headless) -> None:
        await one.session.submit("show me")

    headless(monkeypatch)
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: pytest.fail("the demo started an agent"))
    monkeypatch.setattr(Headless, "on_ready", says)
    assert cli.main(["--demo"]) == 0
    assert any(isinstance(event, TurnStarted) for event in Headless.made[0].told)


def test_orchestrator_is_loaded_by_name_only_when_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "ORCHESTRATORS", {"probe": "collections:OrderedDict"})
    made, problem = cli.load_orchestrator("probe")
    assert problem is None and type(made).__name__ == "OrderedDict"
    made, problem = cli.load_orchestrator("nope")
    assert made is None and "no orchestrator called 'nope'" in (problem or "")


def test_every_flag_reaches_the_session_options() -> None:
    args = cli.build_parser().parse_args([
        "--orchestrator", "claude", "--model", "big", "--effort", "high", "--mode", "plan", "--continue",
        "--resume", "abc123", "--dangerously-skip-permissions", "--chrome",
    ])
    options = cli.session_options(args, cwd="/somewhere")
    assert (options.cwd, options.model, options.effort, options.mode) == ("/somewhere", "big", "high", "plan")
    assert options.continue_last and options.skip_permissions and options.chrome
    assert options.resume == "abc123"
    assert cli.build_parser().parse_args(["--demo"]).demo


def test_help_names_abc_doctor() -> None:
    help_text = " ".join(cli.build_parser().format_help().split())
    assert ("To check what abc needs: abc doctor. It writes nothing itself (Codex, asked for its version and "
            "sign-in, keeps its own helper files under its home, as any codex command does).") in help_text

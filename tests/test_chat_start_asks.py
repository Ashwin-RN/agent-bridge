"""What `abc` is asked to do at start beyond the session's options: `abc "message"` sends the message once the
session is open and its earlier conversation shown; `abc -r` with no id opens the session picker, and a message
given with it waits unsent in the prompt box. The flags themselves (`-c`, `-r [ID]`, `--permission-mode`, `-v`)
are checked on the parser. Driven headless against `ScriptedOrchestrator`; no test sleeps for a fixed time."""

from __future__ import annotations

from pathlib import Path

import pytest
from headless import Headless, Scripted, answered, headless

from agent_bridge.chat import cli


@pytest.fixture(autouse=True)
def _state_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    state = tmp_path / "state"
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(state))
    return state


# --- the command line -------------------------------------------------------------------------------------------


def test_r_alone_asks_for_the_picker_and_reaches_no_session_option_as_an_id() -> None:
    args = cli.build_parser().parse_args(["-r"])
    assert args.resume is cli.PICK
    assert cli.session_options(args, cwd="/w").resume is None


def test_a_word_right_after_r_is_read_as_the_session_id() -> None:
    args = cli.build_parser().parse_args(["-r", "fix the tests"])
    assert cli.session_options(args, cwd="/w").resume == "fix the tests" and args.message is None


def test_the_short_flags_reach_the_session() -> None:
    args = cli.build_parser().parse_args(["-c", "--permission-mode", "plan", "fix the tests"])
    options = cli.session_options(args, cwd="/w")
    assert options.continue_last and options.mode == "plan" and options.resume is None
    assert args.message == "fix the tests"


def test_version_prints_abcs_version_and_exits_0(capsys: pytest.CaptureFixture[str]) -> None:
    from agent_bridge import __version__

    with pytest.raises(SystemExit) as done:
        cli.main(["-v"])
    assert done.value.code == 0 and capsys.readouterr().out.strip() == f"abc {__version__}"


def test_r_with_no_id_and_c_together_is_refused(capsys: pytest.CaptureFixture[str],
                                                monkeypatch: pytest.MonkeyPatch) -> None:
    # Were the refusal gone, main would go on to start a real agent: fail here instead.
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: pytest.fail("-r -c went on to start a session"))
    with pytest.raises(SystemExit) as done:
        cli.main(["-r", "-c"])
    assert done.value.code == 2 and "two different sessions" in capsys.readouterr().err


def test_the_message_is_sent_once_the_session_is_open_or_waits_for_the_session_to_be_picked(
        monkeypatch: pytest.MonkeyPatch) -> None:
    headless(monkeypatch)
    agents: list[Scripted] = []

    def load(name: str) -> tuple[Scripted, None]:
        agents.append(Scripted(name, [answered()]))
        return agents[-1], None

    monkeypatch.setattr(cli, "load_orchestrator", load)
    assert cli.main(["-r", "fix the tests"]) == 0  # the word after -r is the session
    assert cli.main(["fix the tests"]) == 0
    assert cli.main(["  "]) == 0
    assert cli.main(["fix the tests", "-r"]) == 0
    assert [agent.sent for agent in agents] == [[], ["fix the tests"], [], []]
    assert [(one.hello.prompt, one.hello.pick_session) for one in Headless.made] == [
        ("", False), ("", False), ("", False), ("fix the tests", True)]


# --- the message: what the reviews of the first part found -------------------------------------------------------


@pytest.mark.parametrize("argv", [["-r", ""], ["--resume=", "fix it"], ["-r", "  "]])
def test_an_empty_session_id_is_refused(argv: list[str], capsys: pytest.CaptureFixture[str],
                                        monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: pytest.fail("an empty id went on to start a session"))
    with pytest.raises(SystemExit) as done:
        cli.main(argv)
    assert done.value.code == 2 and "empty session id" in capsys.readouterr().err


def test_r_then_two_dashes_picks_and_keeps_the_message() -> None:
    args = cli.build_parser().parse_args(["-r", "--", "fix the tests"])
    assert args.resume is cli.PICK and args.message == "fix the tests"

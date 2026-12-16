"""The line `abc` prints once its window has closed: the command that reopens the session."""

from __future__ import annotations

import pytest
from headless import Scripted, answered, headless

from agent_bridge.chat import cli

SESSION = "00000000-0000-7000-8000-000000000002"


@pytest.fixture(autouse=True)
def agents(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each agent's stand-in has one answer to give."""
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(tmp_path / "state"))
    headless(monkeypatch)
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (Scripted(name, [answered()], session_id=SESSION), None))


def test_the_reopen_line_names_codex_and_leaves_out_the_default_orchestrator() -> None:
    assert cli.reopen_line("codex", SESSION) == f"To reopen this session: abc --orchestrator codex --resume {SESSION}"
    assert cli.reopen_line("claude", SESSION) == f"To reopen this session: abc --resume {SESSION}"
    assert cli.reopen_line("codex", None) is None and cli.reopen_line("claude", "") is None
    args = cli.build_parser().parse_args(cli.reopen_line("codex", SESSION).split(": ", 1)[1].split()[1:])
    assert (args.orchestrator, args.resume) == ("codex", SESSION)  # it parses back as printed


def test_abc_prints_the_line_once_the_window_has_closed_for_codex_and_claude_code(
        capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["--orchestrator", "codex", "hello"]) == 0
    assert capsys.readouterr().out == f"To reopen this session: abc --orchestrator codex --resume {SESSION}\n"
    assert cli.main(["hello"]) == 0
    assert capsys.readouterr().out == f"To reopen this session: abc --resume {SESSION}\n"


def test_nothing_is_printed_when_nothing_was_said_or_for_the_demo(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["--orchestrator", "codex"]) == 0
    assert capsys.readouterr().out == ""
    assert cli.main(["--demo"]) == 0
    assert capsys.readouterr().out == ""

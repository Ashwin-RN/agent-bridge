"""The line `abc` prints after the screen is gone: the command that reopens the session.

`main` is run with a stand-in for the app, so no screen and no agent start: the stand-in's `run()` returns at
once and it reports the session to reopen as the real app would (`ChatApp.session_to_reopen`, tested on the
screen in `test_chat_app_commands.py`).
"""

from __future__ import annotations

from typing import Any

import pytest

from agent_bridge.chat import app as app_module
from agent_bridge.chat import cli

SESSION = "00000000-0000-7000-8000-000000000002"


class _App:
    """Stands in for `ChatApp`: runs nothing, and has the session it is given to reopen."""

    reopen: str | None = None
    made: list[_App] = []

    def __init__(self, orchestrator: Any, options: Any) -> None:
        self.options = options
        self.ran = False
        self.return_code = 0
        _App.made.append(self)

    def run(self) -> None:
        self.ran = True

    def session_to_reopen(self) -> str | None:
        return _App.reopen


@pytest.fixture
def stand_in(monkeypatch: pytest.MonkeyPatch) -> type[_App]:
    _App.made = []
    _App.reopen = None
    monkeypatch.setattr(app_module, "ChatApp", _App)
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (object(), None))
    return _App


def test_the_reopen_line_names_codex_and_leaves_out_the_default_orchestrator() -> None:
    assert cli.reopen_line("codex", SESSION) == f"To reopen this session: abc --orchestrator codex --resume {SESSION}"
    assert cli.reopen_line("claude", SESSION) == f"To reopen this session: abc --resume {SESSION}"
    assert cli.reopen_line("codex", None) is None and cli.reopen_line("claude", "") is None
    args = cli.build_parser().parse_args(cli.reopen_line("codex", SESSION).split(": ", 1)[1].split()[1:])
    assert (args.orchestrator, args.resume) == ("codex", SESSION)  # it parses back as printed


def test_abc_prints_the_line_after_the_screen_for_codex_and_claude_code(
        stand_in: type[_App], capsys: pytest.CaptureFixture[str]) -> None:
    stand_in.reopen = SESSION
    assert cli.main(["--orchestrator", "codex"]) == 0
    assert stand_in.made[-1].ran
    assert capsys.readouterr().out == f"To reopen this session: abc --orchestrator codex --resume {SESSION}\n"
    assert cli.main([]) == 0
    assert capsys.readouterr().out == f"To reopen this session: abc --resume {SESSION}\n"


def test_nothing_is_printed_when_no_session_started_or_for_the_demo(
        stand_in: type[_App], capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["--orchestrator", "codex"]) == 0
    assert stand_in.made[-1].ran and capsys.readouterr().out == ""
    stand_in.reopen = SESSION
    assert cli.main(["--demo"]) == 0
    assert capsys.readouterr().out == ""

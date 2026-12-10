"""`abc -p` from the command line: its flags, the message (given or piped), permissions, the streams and the line
that reopens the session.

Every test hands `main` a scripted session through `load_orchestrator` and its own stdin, so no agent CLI starts and
a run never waits on a real terminal.
"""

from __future__ import annotations

import io
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from agent_bridge.chat import cli
from agent_bridge.chat.contract import Activity, Capabilities, SessionReady, TurnEnded, TurnStarted
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.stream_events import StreamEvent

SESSION = "00000000-0000-7000-8000-000000000003"
SRC = str(Path(__file__).resolve().parents[1] / "src")


def scripted(answer: str = "The answer.") -> ScriptedOrchestrator:
    ready = SessionReady(session_id=SESSION, model="big", effort=None, mode="default", cwd="/work",
                         capabilities=Capabilities(), orchestrator="claude")
    return ScriptedOrchestrator(ready, [[TurnStarted("t1"), Activity(StreamEvent("message", text=answer)),
                                         TurnEnded("t1")]])


class _Stdin:
    """A stdin that is a pipe holding `data`, or a terminal; with `fail`, any use of it fails the test."""

    def __init__(self, data: bytes = b"", *, tty: bool = False, fail: bool = False) -> None:
        self._tty, self._fail = tty, fail
        self.buffer = io.BytesIO(data)

    def isatty(self) -> bool:
        if self._fail:
            pytest.fail("stdin was looked at though a message was given")
        return self._tty

    def read(self) -> str:
        pytest.fail("stdin was read as text, not as UTF-8 bytes")


@pytest.fixture
def session(monkeypatch: pytest.MonkeyPatch) -> ScriptedOrchestrator:
    orch = scripted()
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (orch, None))
    monkeypatch.setattr(sys, "stdin", _Stdin(tty=True))
    # As in an install without the chat extra: were -p to reach the screen, it would stop at the install line.
    monkeypatch.setattr(cli, "textual_available", lambda: False)
    return orch


def _refused(argv: list[str], capsys: pytest.CaptureFixture[str]) -> str:
    with pytest.raises(SystemExit) as done:
        cli.main(argv)
    assert done.value.code == 2
    return capsys.readouterr().err


def _child(code: str, **env: str) -> subprocess.CompletedProcess[bytes]:
    """Runs `code` in a fresh Python with a scripted session in place of a real agent."""
    prelude = (
        "import sys\n"
        "sys.path.insert(0, 'tests')\n"
        "from agent_bridge.chat import cli\n"
        "from test_chat_print_cli import scripted\n"
    )
    return subprocess.run([sys.executable, "-c", prelude + code], capture_output=True, stdin=subprocess.DEVNULL,
                          timeout=60, cwd=str(Path(__file__).resolve().parents[1]),
                          env={**os.environ, "PYTHONPATH": SRC, **env})


def test_print_mode_runs_without_textual() -> None:
    done = _child(
        "sys.modules['textual'] = None\n"  # as if the chat extra were not installed
        "cli.load_orchestrator = lambda name: (scripted('No screen needed.'), None)\n"
        "sys.exit(cli.main(['-p', 'hello']))\n"
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.decode().replace("\r\n", "\n") == "No screen needed.\n"
    assert b"needs the chat extra" not in done.stderr


def test_print_mode_writes_utf8_whatever_the_console_takes() -> None:
    done = _child(
        "cli.load_orchestrator = lambda name: (scripted('Fixed \\u2713 \\u2192 caf\\u00e9'), None)\n"
        "sys.exit(cli.main(['-p', 'hello']))\n",
        PYTHONIOENCODING="ascii",
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.decode("utf-8").replace("\r\n", "\n") == "Fixed ✓ → café\n"


def test_output_format_and_verbose_need_print_mode(session: ScriptedOrchestrator,
                                                   capsys: pytest.CaptureFixture[str]) -> None:
    assert "go with -p" in _refused(["--output-format", "json", "hi"], capsys)
    assert "go with -p" in _refused(["--verbose", "hi"], capsys)
    assert not session.calls


def test_print_mode_cannot_pick_a_session_from_a_list(session: ScriptedOrchestrator,
                                                      capsys: pytest.CaptureFixture[str]) -> None:
    assert "-r ID" in _refused(["-p", "hi", "-r"], capsys)
    assert not session.calls


def test_print_mode_refuses_the_demo_whose_tasks_never_end(session: ScriptedOrchestrator,
                                                           capsys: pytest.CaptureFixture[str]) -> None:
    assert "demo" in _refused(["-p", "--demo", "hi"], capsys)
    assert not session.calls


def test_a_piped_message_is_read_as_utf8(monkeypatch: pytest.MonkeyPatch, session: ScriptedOrchestrator,
                                        capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(sys, "stdin", _Stdin("fix the café ✓ tests\r\n".encode()))
    assert cli.main(["-p"]) == 0
    assert [call.args[0] for call in session.called("send")] == ["fix the café ✓ tests"]
    assert capsys.readouterr().out == "The answer.\n"


def test_a_message_given_means_stdin_is_never_read(monkeypatch: pytest.MonkeyPatch, session: ScriptedOrchestrator,
                                                   capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(sys, "stdin", _Stdin(b"not this", fail=True))
    assert cli.main(["-p", "this one"]) == 0
    assert [call.args[0] for call in session.called("send")] == ["this one"]


def test_no_message_or_a_blank_one_is_exit_2_with_a_usage_line(monkeypatch: pytest.MonkeyPatch,
                                                              session: ScriptedOrchestrator,
                                                              capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["-p"]) == 2  # stdin is a terminal: there is nothing to read
    assert "usage: abc -p" in capsys.readouterr().err
    assert cli.main(["-p", "   "]) == 2
    assert "usage: abc -p" in capsys.readouterr().err
    monkeypatch.setattr(sys, "stdin", _Stdin(b" \r\n"))
    assert cli.main(["-p"]) == 2
    assert "usage: abc -p" in capsys.readouterr().err
    assert not session.called("start")


def test_print_mode_skips_permissions_unless_a_mode_is_given(monkeypatch: pytest.MonkeyPatch) -> None:
    made: list[ScriptedOrchestrator] = []

    def load(name: str) -> tuple[Any, None]:
        made.append(scripted())
        return made[-1], None

    monkeypatch.setattr(cli, "load_orchestrator", load)
    monkeypatch.setattr(sys, "stdin", _Stdin(tty=True))
    monkeypatch.setattr(cli, "textual_available", lambda: False)
    assert cli.main(["-p", "hi"]) == 0
    assert cli.main(["-p", "hi", "--mode", "default"]) == 0
    assert cli.main(["-p", "hi", "--mode", "plan", "--dangerously-skip-permissions"]) == 0
    skips = [orch.called("start")[0].args[0].skip_permissions for orch in made]
    assert skips == [True, False, True]


def test_the_reopen_line_goes_to_stderr_and_stdout_holds_only_the_answer(
        session: ScriptedOrchestrator, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["-p", "hi"]) == 0
    got = capsys.readouterr()
    assert got.out == "The answer.\n"
    assert got.err.splitlines()[-1] == f"To reopen this session: abc --resume {SESSION}"


def test_a_closed_stdout_is_no_traceback_and_the_session_is_still_closed(monkeypatch: pytest.MonkeyPatch,
                                                                       session: ScriptedOrchestrator) -> None:
    class Closed(io.StringIO):
        def write(self, text: str) -> int:
            raise OSError(22, "Invalid argument")  # what Windows gives for a pipe whose reader has gone

    monkeypatch.setattr(sys, "stdout", Closed())
    assert cli.main(["-p", "hi"]) == 0
    assert session.called("close")

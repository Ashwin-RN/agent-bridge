"""`abc -p`, fixes from the review of its first part: a setting of the start refused, output before the close and a close a Ctrl+C cannot cut short, a session that ends before or after the
message, the routes that keep their sandbox, a stdin left open, the word doctor, and gaps in the first tests.

Every test drives the scripted stand-in, or for agy the recording stand-in its own tests use; no agent CLI starts.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from test_chat_agy import START, AgySession
from test_chat_agy_review import _plan_refused
from test_chat_print import LIMIT, act, go, ready, started, turn, until
from test_chat_print_cli import SRC, _Stdin, scripted

from agent_bridge.chat import cli
from agent_bridge.chat.contract import (
    CallFailed,
    Capabilities,
    Notice,
    OrchestratorError,
    SessionEnded,
    SessionOptions,
    SlashCommand,
    TaskUpdated,
    TurnEnded,
    TurnStarted,
)
from agent_bridge.chat.printmode import SCREEN_COMMANDS, run_print
from agent_bridge.chat.scripted import ScriptedOrchestrator

ROOT = Path(__file__).resolve().parents[1]


# --- 2. a setting of the start refused ------------------------------------------------------------------------------


class _RefusedAtStart(ScriptedOrchestrator):
    """A route that refuses the start's mode right after its SessionReady, before the message goes."""

    async def start(self, options: SessionOptions) -> None:
        await super().start(options)
        self._queue.put_nowait(CallFailed("set_mode", "agy refused the mode: plan mode is off today"))


async def test_a_mode_refused_before_the_message_goes_sends_nothing_and_exits_1() -> None:
    orch = _RefusedAtStart(ready(), [turn("t1", act("message", text="never"))])
    result, out, err = await go(orch)
    assert result.code == 1 and out == ""
    assert "agy refused the mode: plan mode is off today" in err
    assert not orch.called("send")


async def test_a_mode_refused_after_the_message_went_stops_the_held_turn_and_exits_1() -> None:
    orch = ScriptedOrchestrator(ready(), [turn("t1", act("message", text="never"))], delay=30)  # the turn is held
    run = asyncio.create_task(go(orch))
    await until(started(orch))
    await asyncio.sleep(0.05)
    orch.push(CallFailed("set_mode", "agy refused the mode: plan mode is off today"))
    result, out, err = await run
    assert result.code == 1 and out == ""
    assert "agy refused the mode: plan mode is off today" in err
    assert orch.called("interrupt")


async def test_another_calls_refusal_does_not_fail_the_run_and_shows_only_with_verbose() -> None:
    def script() -> ScriptedOrchestrator:
        return ScriptedOrchestrator(ready(), [turn("t1", CallFailed("stop_task", "the task had ended"),
                                                   act("message", text="Done."))])

    result, out, err = await go(script())
    assert result.code == 0 and out == "Done.\n" and "the task had ended" not in err
    result, out, err = await go(script(), verbose=True)
    assert result.code == 0 and out == "Done.\n" and "the task had ended" in err


async def test_a_commands_refusal_is_always_a_line_and_fails_no_message() -> None:
    orch = ScriptedOrchestrator(ready(), [turn("t1", CallFailed("run_command", "Codex refused the review."),
                                               act("message", text="Done."))])
    result, out, err = await go(orch)
    assert result.code == 0 and out == "Done.\n"
    assert "Codex refused the review." in err


async def test_agy_refusing_the_start_mode_ends_the_run_with_exit_1_and_no_hang(tmp_path: Path) -> None:
    steps = _plan_refused()
    refusal = next(i for i, step in enumerate(steps) if "error" in step["msg"])
    s = AgySession(tmp_path, steps[: refusal + 1])  # agy refuses plan; the user's later switch is not played
    out, err = io.StringIO(), io.StringIO()
    began = time.monotonic()
    result = await asyncio.wait_for(
        run_print(s.orch, SessionOptions(cwd=str(tmp_path), mode="plan", **START), "hello", out=out, err=err,
                  settle=0.05, drain=5.0),
        30.0)
    assert result.code == 1, err.getvalue()
    assert "agy refused the mode: plan mode is off today" in err.getvalue()
    assert time.monotonic() - began < 20.0
    assert out.getvalue() == ""


# --- 3. output before the close, and a close a Ctrl+C cannot cut short ---------------------------------------------


class _SlowClose(ScriptedOrchestrator):
    """A close that waits until `release` is set, then closes as the stand-in does."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.release = asyncio.Event()
        self.closing = asyncio.Event()
        self.close_done = False

    async def close(self) -> None:
        self.closing.set()
        await self.release.wait()
        await super().close()
        self.close_done = True


async def test_the_output_is_written_before_the_session_is_closed() -> None:
    orch = _SlowClose(ready(), [turn("t1", act("message", text="The answer."))])
    out, err = io.StringIO(), io.StringIO()
    run = asyncio.create_task(run_print(orch, SessionOptions(cwd="/work"), "go", out=out, err=err, settle=0.05))
    await asyncio.wait_for(orch.closing.wait(), LIMIT)
    await asyncio.sleep(0.05)
    assert out.getvalue() == "The answer.\n"  # while the close still runs
    orch.release.set()
    result = await asyncio.wait_for(run, LIMIT)
    assert result.code == 0 and orch.close_done


async def test_a_ctrl_c_during_the_close_lets_the_close_end_and_the_code_stands() -> None:
    orch = _SlowClose(ready(), [turn("t1", act("message", text="The answer."))])
    out, err = io.StringIO(), io.StringIO()
    run = asyncio.create_task(run_print(orch, SessionOptions(cwd="/work"), "go", out=out, err=err, settle=0.05))
    await asyncio.wait_for(orch.closing.wait(), LIMIT)
    run.cancel()  # what asyncio.run does to the main task on Ctrl+C
    await asyncio.sleep(0.05)
    orch.release.set()
    result = await asyncio.wait_for(run, LIMIT)
    assert result.code == 0 and out.getvalue() == "The answer.\n"
    assert orch.close_done


async def test_what_comes_while_the_session_closes_changes_neither_the_output_nor_the_code() -> None:
    class TurnAtClose(ScriptedOrchestrator):
        async def close(self) -> None:
            self.calls.append(type(self.calls[0])("close"))
            self._queue.put_nowait(TurnStarted("x1", origin="agent"))
            self._queue.put_nowait(TurnEnded("x1", "interrupted"))
            self._queue.put_nowait(SessionEnded("closed", 0))

    orch = TurnAtClose(ready(), [turn("t1", act("message", text="Done."))])
    result, out, err = await go(orch, output_format="json")
    record = json.loads(out)
    assert result.code == 0
    assert record["status"] == "completed" and record["is_error"] is False and record["turns"] == 1
    assert "interrupted" not in err


# --- 4 and 5. a session that ends before the message, or after a send that failed ---------------------------------


async def test_a_session_that_ended_before_a_command_is_its_error_and_exit_1() -> None:
    class EndsAtStart(ScriptedOrchestrator):
        async def start(self, options: SessionOptions) -> None:
            await super().start(options)
            self._queue.put_nowait(SessionEnded("crashed", 3, "boom"))

    caps = Capabilities(run_command=True)
    orch = EndsAtStart(ready(caps, slash_commands=(SlashCommand("cost"),)), commands={"cost": [Notice("12%")]})
    result, out, err = await go(orch, "/cost")
    assert result.code == 1 and out == ""
    assert "boom" in err and not orch.called("run_command")


async def test_a_session_that_ends_after_a_send_that_failed_has_its_error_shown_once() -> None:
    class Dies(ScriptedOrchestrator):
        async def send(self, text: str, attachments: Any = ()) -> None:
            self.calls.append(type(self.calls[0])("send", (text,)))
            self._queue.put_nowait(SessionEnded("crashed", 3, "boom"))
            raise OrchestratorError("the agent is not running.")

    orch = Dies(ready(), [])
    result, out, err = await go(orch)
    assert result.code == 1 and out == ""
    assert err.count("boom") == 1


# --- 6. the routes that keep their sandbox --------------------------------------------------------------------------


def test_print_mode_skips_permissions_by_default_only_on_claude_and_agy(monkeypatch: pytest.MonkeyPatch) -> None:
    made: dict[str, list[ScriptedOrchestrator]] = {}

    def load(name: str) -> tuple[Any, None]:
        made.setdefault(name, []).append(scripted())
        return made[name][-1], None

    monkeypatch.setattr(cli, "load_orchestrator", load)
    monkeypatch.setattr(sys, "stdin", _Stdin(tty=True))
    monkeypatch.setattr(cli, "textual_available", lambda: False)
    names = ("claude", "agy", "codex", "nvidia")
    for name in names:
        assert cli.main(["-p", "hi", "--orchestrator", name]) == 0
        assert cli.main(["-p", "hi", "--orchestrator", name, "--dangerously-skip-permissions"]) == 0
    skips = {name: [orch.called("start")[0].args[0].skip_permissions for orch in made[name]] for name in names}
    assert skips == {"claude": [True, True], "agy": [True, True], "codex": [False, True], "nvidia": [False, True]}


# --- 7. a stdin left open -------------------------------------------------------------------------------------------


class _HeldStdin(_Stdin):
    """A piped stdin whose read waits until `release` is set (or a few seconds pass)."""

    def __init__(self, data: bytes, release: threading.Event) -> None:
        super().__init__(data)
        held = self.buffer

        class Buffer:
            def read(self_inner) -> bytes:
                release.wait(5.0)
                return held.read()

        self.buffer = Buffer()  # type: ignore[assignment]


class _Err(io.StringIO):
    pass


def test_a_stdin_read_that_does_not_end_gets_one_line_saying_what_abc_waits_for(
        monkeypatch: pytest.MonkeyPatch, session: ScriptedOrchestrator) -> None:
    release = threading.Event()
    err = _Err()
    monkeypatch.setattr(cli, "STDIN_WAIT_SECONDS", 0.1)
    monkeypatch.setattr(sys, "stdin", _HeldStdin(b"fix it", release))
    monkeypatch.setattr(sys, "stderr", err)
    monkeypatch.setattr(sys, "stdout", io.StringIO())

    def watch() -> None:
        for _ in range(500):
            if cli.STDIN_WAIT in err.getvalue():
                break
            time.sleep(0.01)
        release.set()

    watcher = threading.Thread(target=watch)
    watcher.start()
    assert cli.main(["-p"]) == 0
    watcher.join()
    assert err.getvalue().count(cli.STDIN_WAIT) == 1
    assert [call.args[0] for call in session.called("send")] == ["fix it"]


def test_a_stdin_read_that_ends_in_time_gets_no_line(monkeypatch: pytest.MonkeyPatch,
                                                     session: ScriptedOrchestrator) -> None:
    err = _Err()
    monkeypatch.setattr(cli, "STDIN_WAIT_SECONDS", 0.2)
    monkeypatch.setattr(sys, "stdin", _Stdin(b"fix it"))
    monkeypatch.setattr(sys, "stderr", err)
    monkeypatch.setattr(sys, "stdout", io.StringIO())
    assert cli.main(["-p"]) == 0
    time.sleep(0.4)  # past the time the line would have come
    assert cli.STDIN_WAIT not in err.getvalue()


@pytest.fixture
def session(monkeypatch: pytest.MonkeyPatch) -> ScriptedOrchestrator:
    orch = scripted()
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (orch, None))
    monkeypatch.setattr(sys, "stdin", _Stdin(tty=True))
    monkeypatch.setattr(cli, "textual_available", lambda: False)
    return orch


# --- 8. the word doctor ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("argv", [["doctor", "-p"], ["-p", "doctor"]])
def test_print_mode_refuses_the_word_doctor_with_no_double_dash(argv: list[str], session: ScriptedOrchestrator,
                                                                capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as done:
        cli.main(argv)
    assert done.value.code == 2
    assert "put -- before it" in capsys.readouterr().err
    assert not session.calls


def test_print_mode_sends_the_word_doctor_after_a_double_dash(session: ScriptedOrchestrator) -> None:
    assert cli.main(["-p", "--", "doctor"]) == 0
    assert [call.args[0] for call in session.called("send")] == ["doctor"]


# --- 9. the screen's own commands -----------------------------------------------------------------------------------


def test_the_screen_commands_print_mode_refuses_are_the_screens_own() -> None:
    from agent_bridge.chat.app import APP_COMMANDS, RESUME_ITEM

    assert set(SCREEN_COMMANDS) == {item.name for item in APP_COMMANDS} | {RESUME_ITEM.name}


# --- 10. gaps in the first tests ------------------------------------------------------------------------------------


async def test_json_on_failure_says_failed_with_its_error() -> None:
    orch = ScriptedOrchestrator(ready(), [turn("t1", act("message", text="Partly."), status="failed",
                                               error="The rate limit was reached.")])
    result, out, _ = await go(orch, output_format="json")
    record = json.loads(out)
    assert result.code == 1
    assert record["status"] == "failed" and record["is_error"] is True
    assert "The rate limit was reached." in record["error"]


async def test_a_turn_that_ends_interrupted_is_exit_1() -> None:
    orch = ScriptedOrchestrator(ready(), [turn("t1", act("message", text="Partly."), status="interrupted")])
    result, _, _ = await go(orch)
    assert result.code == 1


async def test_a_notice_in_the_historys_place_releases_the_message() -> None:
    orch = ScriptedOrchestrator(ready(history_follows=True), [turn("t1", act("message", text="after it"))],
                                notices=["The earlier conversation could not be read."])
    result, out, _ = await go(orch)
    assert result.code == 0 and out == "after it\n" and orch.called("send")


@pytest.mark.parametrize("name", sorted(SCREEN_COMMANDS))
async def test_each_screen_command_is_refused(name: str) -> None:
    orch = ScriptedOrchestrator(ready(Capabilities(run_command=True, slash_passthrough=True),
                                      slash_commands=(SlashCommand(name),)), [turn("t1")])
    result, out, err = await go(orch, f"/{name}")
    assert result.code == 1 and out == "" and "command of the chat screen" in err
    assert not orch.called("send") and not orch.called("run_command")


def test_a_bom_at_the_start_of_piped_stdin_is_dropped(monkeypatch: pytest.MonkeyPatch,
                                                      session: ScriptedOrchestrator) -> None:
    monkeypatch.setattr(sys, "stdin", _Stdin("﻿fix it\n".encode()))
    monkeypatch.setattr(sys, "stdout", io.StringIO())
    assert cli.main(["-p"]) == 0
    assert [call.args[0] for call in session.called("send")] == ["fix it"]


def _python(code: str, **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run([sys.executable, "-c", code], check=False, capture_output=True, timeout=60,
                          cwd=str(ROOT), env={**os.environ, "PYTHONPATH": SRC}, **kwargs)


def test_a_stdout_whose_reader_has_gone_is_no_message_at_exit() -> None:
    # The child points its stdout at a pipe and closes the pipe's read end before writing: the write fails as it does
    # for `abc -p ... | head` once head has gone, and Python then flushes stdout once more as it exits.
    done = _python(
        "import os, sys\n"
        "from agent_bridge.chat import printmode\n"
        "r, w = os.pipe()\n"
        "sys.stdout.flush()\n"
        "os.dup2(w, sys.stdout.fileno())\n"
        "os.close(w)\n"
        "os.close(r)\n"
        "printmode.write_line(sys.stdout, 'The answer.')\n",  # short: it stays in stdout's buffer for the exit
        stdin=subprocess.DEVNULL,
    )
    assert done.returncode == 0, done.stderr
    assert b"Exception ignored" not in done.stderr, done.stderr


def test_print_mode_and_the_four_routes_import_without_textual() -> None:
    done = _python(
        "import sys\n"
        "sys.modules['textual'] = None\n"
        "import agent_bridge.chat.printmode, agent_bridge.chat.claude, agent_bridge.chat.codex\n"
        "import agent_bridge.chat.agy, agent_bridge.chat.nvidia\n",
        stdin=subprocess.DEVNULL,
    )
    assert done.returncode == 0, done.stderr


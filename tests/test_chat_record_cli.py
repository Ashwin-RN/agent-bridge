"""The work record's commands (`record_cli.py`): `abc recall` and the launchers run as real processes, as a model's
shell runs them; `abc record` as the owner runs it. The record is filled by playing sessions through `abc -p` on a
scripted route (`test_chat_record`). No real CLI starts.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from test_chat_record import (ASK, CHILD, REPLY, S1, S2, claude_turn, entries, migrate, play, ready)

from agent_bridge.chat import cli, record, record_cli
from agent_bridge.chat.contract import TaskUpdated, TurnEnded, TurnStarted
from agent_bridge.chat.scripted import ScriptedOrchestrator
from test_chat_record import act, project, state  # noqa: F401 - fixtures

SESSION_VARS = ("CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID", "AGENT_BRIDGE_STATE_DIR")
QUESTIONS = (
    "What retry limit did we settle on for the uploader, and why not the first choice?",
    "Prior decisions and constraints relevant to renaming split in uploader/parts.py; include any "
    "repository-specific guidance for this task.",
    "which region did we decide to host the bucket in",
    "retry limit uploader",
    '"quoted" AND (weird* -chars: NEAR/2',
)


def run(state: Path, *args: str, env: dict[str, str] | None = None, command: list[str] | None = None,
        timeout: float = 60) -> subprocess.CompletedProcess[str]:
    """abc run as a model's shell runs it: its own process, the session's id only as the CLI would set it."""
    base = {key: value for key, value in os.environ.items() if key.upper() not in SESSION_VARS}
    base["AGENT_BRIDGE_STATE_DIR"] = str(state)
    base.update(env or {})
    return subprocess.run([*(command or record_cli.abc_command()), *args], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", env=base, timeout=timeout, stdin=subprocess.DEVNULL)


def recall(state: Path, *args: str, session: str | None = S1, var: str = "CLAUDE_CODE_SESSION_ID",
           **kwargs: object) -> subprocess.CompletedProcess[str]:
    return run(state, "recall", *args, env={var: session} if session else {}, **kwargs)  # type: ignore[arg-type]


def seed(monkeypatch: pytest.MonkeyPatch, project: Path, session: str = S1, route: str = "claude",
         turn: list | None = None, message: str = ASK, *, reopen: bool = False) -> None:
    orch = ScriptedOrchestrator(ready(session, project, route), [turn or claude_turn(project)])
    argv = ["--orchestrator", route, *(["-r", session] if reopen else []), "-p", message]
    assert play(monkeypatch, orch, *argv) == 0


# --- abc recall -------------------------------------------------------------------------------------------------------


def test_recall_answers_from_the_conversation_of_the_claude_code_session(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    migrate()
    seed(monkeypatch, project)
    done = recall(state, QUESTIONS[0])
    assert done.returncode == 0, done.stderr
    lines = done.stdout.splitlines()
    first = next(line for line in lines if line.startswith("[reply #"))
    assert "retry limit of five" in first and "(from: model, claude/claude-haiku-5-5, " in first
    assert lines[-1] == record_cli.EVIDENCE
    assert done.stderr == ""


def test_recall_answers_from_the_conversation_of_the_codex_thread_and_its_sub_agent(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    migrate()
    turn = [TurnStarted("t1"), TaskUpdated(CHILD, "started", kind="agent", backend="codex", name="c", activity=True),
            TaskUpdated(CHILD, "finished", kind="agent", backend="codex", name="c", activity=True),
            act("message", text="The bucket is hosted in eu-west-2, close to the users."), TurnEnded("t1")]
    seed(monkeypatch, project, S2, "codex", turn)
    for thread in (S2, CHILD):
        done = recall(state, QUESTIONS[2], session=thread, var="CODEX_THREAD_ID")
        assert done.returncode == 0 and "eu-west-2" in done.stdout, (thread, done.stdout)


@pytest.mark.parametrize("session", [None, "44444444-4444-4444-8444-444444444444"], ids=["no id", "unknown id"])
def test_recall_refuses_with_no_session_id_or_one_the_record_does_not_hold(
        session: str | None, state: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    migrate()
    seed(monkeypatch, project)
    done = recall(state, QUESTIONS[3], session=session)
    assert (done.returncode, done.stdout.strip()) == (1, record_cli.NO_RECORD)


def test_recall_refuses_when_there_is_no_record_at_all(state: Path) -> None:
    done = recall(state, QUESTIONS[3])
    assert (done.returncode, done.stdout.strip()) == (1, record_cli.NO_RECORD)
    assert not state.exists()


def test_another_conversation_is_never_seen(state: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    migrate()
    seed(monkeypatch, project)
    other = [TurnStarted("t1"), act("message", text="Lunch is at noon."), TurnEnded("t1")]
    seed(monkeypatch, project, S2, turn=other, message="when is lunch")
    done = recall(state, QUESTIONS[3], session=S2)
    assert done.returncode == 0
    assert done.stdout.splitlines() == [record_cli.NOTHING, record_cli.NOTHING_MORE]
    number = next(row["id"] for row in entries(state) if row["kind"] == "reply" and "five" in row["text"])
    refused = recall(state, "--id", str(number), session=S2)
    assert refused.returncode == 1 and "five" not in refused.stdout


@pytest.mark.parametrize("question", QUESTIONS)
def test_questions_with_any_characters_never_raise(question: str, state: Path, project: Path,
                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    migrate()
    seed(monkeypatch, project)
    done = recall(state, question)
    assert done.returncode == 0 and done.stderr == "", done.stderr
    assert done.stdout.strip()


def test_the_answer_is_capped_and_an_entry_is_given_whole_by_its_id(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    migrate()
    long = " ".join(["the retry limit for the uploader stays at five"] * 120)
    seed(monkeypatch, project, turn=claude_turn(project, reply=long), message=long)
    seed(monkeypatch, project, turn=claude_turn(project, reply=long + " again"), message=long, reopen=True)
    done = recall(state, "retry limit uploader")
    assert done.returncode == 0
    assert len(done.stdout.replace("\r\n", "\n")) <= record_cli.ANSWER_MOST + 1
    number = next(row["id"] for row in entries(state) if row["kind"] == "reply")
    whole = recall(state, "--id", str(number))
    assert whole.returncode == 0 and len(whole.stdout) > record_cli.ANSWER_MOST
    assert len(whole.stdout) <= record_cli.ENTRY_MOST + 600


def test_an_entry_on_a_file_that_changed_since_says_so(state: Path, project: Path,
                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    migrate()
    seed(monkeypatch, project)
    before = recall(state, "read uploader")
    assert "has changed since" not in before.stdout
    (project / "uploader.py").write_text("RETRIES = 7\n", encoding="utf-8")
    after = recall(state, "read uploader")
    assert "(the file uploader.py has changed since)" in after.stdout


def test_recall_writes_nothing_and_works_when_the_state_folder_is_read_only(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    migrate()
    seed(monkeypatch, project)
    record._WRITERS.clear()
    before = sorted(path.name for path in state.rglob("*"))
    user = os.environ.get("USERNAME", "")
    if sys.platform != "win32" or not user or shutil.which("icacls") is None:
        pytest.fail("this check denies writing to the folder with icacls, on Windows")
    # Writing, adding, changing attributes and deleting inside are denied; reading is not (denying `W` or `D` whole
    # would deny the right every open asks for, reading too).
    deny = subprocess.run(["icacls", str(state), "/deny", f"{user}:(OI)(CI)(WD,AD,WEA,WA,DC)"], capture_output=True)
    assert deny.returncode == 0, deny.stdout
    try:
        probe = state / "probe.txt"
        with pytest.raises(OSError):
            probe.write_text("x")  # the folder really is read-only for this user now
        done = recall(state, QUESTIONS[0])
    finally:
        subprocess.run(["icacls", str(state), "/remove:d", user], capture_output=True)
    assert done.returncode == 0 and "retry limit of five" in done.stdout, done.stdout + done.stderr
    assert sorted(path.name for path in state.rglob("*")) == before


def test_recall_waits_for_a_write_and_says_so_plainly_when_it_lasts(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    migrate()
    seed(monkeypatch, project)
    writer = sqlite3.connect(record.db_path(state), isolation_level=None, check_same_thread=False)
    writer.execute("BEGIN EXCLUSIVE")  # another abc's write, holding the file
    let_go = threading.Timer(0.4, lambda: writer.execute("COMMIT"))
    let_go.start()
    short = recall(state, QUESTIONS[0])
    let_go.join()
    assert short.returncode == 0 and "retry limit of five" in short.stdout, short.stdout + short.stderr
    writer.execute("BEGIN EXCLUSIVE")
    try:
        long = recall(state, QUESTIONS[0])
    finally:
        writer.execute("COMMIT")
        writer.close()
    assert (long.returncode, long.stdout.strip()) == (1, record_cli.BUSY)
    assert "locked" not in long.stdout + long.stderr and "Traceback" not in long.stderr


def test_abc_dash_dash_recall_sends_the_word_as_a_message(state: Path, project: Path,
                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    orch = ScriptedOrchestrator(ready(S1, project), [claude_turn(project)])
    assert play(monkeypatch, orch, "-p", "--", "recall") == 0
    assert [call.args[0] for call in orch.called("send")] == ["recall"]
    assert cli.build_parser().parse_args(["--", "recall"]).message == "recall"


# --- abc record -------------------------------------------------------------------------------------------------------


def test_abc_record_lists_shows_and_deletes(state: Path, project: Path, monkeypatch: pytest.MonkeyPatch,
                                            capsys: pytest.CaptureFixture[str]) -> None:
    migrate()
    seed(monkeypatch, project)
    seed(monkeypatch, project, S2, message="something else")
    capsys.readouterr()
    assert cli.main(["record"]) == 0
    listed = capsys.readouterr().out
    with sqlite3.connect(record.db_path(state)) as conn:
        first, second = [row[0] for row in conn.execute("SELECT id FROM conversations ORDER BY created")]
    assert "2 conversations" in listed and first in listed and second in listed
    assert cli.main(["record", "show", first[:8]]) == 0
    shown = capsys.readouterr().out
    assert REPLY in shown and ASK in shown and "something else" not in shown and S1 in shown
    assert run(state, "record", "delete", first).returncode == 1  # no terminal, no --yes: refused
    assert len({row["conversation"] for row in entries(state)}) == 2
    assert cli.main(["record", "delete", first, "--yes"]) == 0
    assert {row["conversation"] for row in entries(state)} == {second}
    refused = run(state, "record", "delete", "--all")
    assert refused.returncode == 1 and "needs --yes" in refused.stdout
    assert run(state, "record", "delete", "--all", "--yes").returncode == 0
    assert entries(state) == []


# --- reaching abc from the model's shell --------------------------------------------------------------------------------


def test_the_agents_path_starts_with_abcs_launchers_and_they_run_recall(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    migrate()
    orch = ScriptedOrchestrator(ready(S1, project), [claude_turn(project)])
    assert play(monkeypatch, orch, "-p", ASK) == 0
    env = orch.called("start")[0].args[0].env
    folder = (state / record_cli.BIN).resolve()
    [key] = [name for name in env if name.upper() == "PATH"]
    assert env[key].split(os.pathsep)[0] == str(folder)
    assert (folder / "abc").read_bytes().count(b"\r") == 0  # the sh launcher has LF line ends
    shell_env = {key: env[key]}
    via_cmd = subprocess.run(["cmd", "/c", "abc", "recall", QUESTIONS[0]], capture_output=True, text=True,
                             encoding="utf-8", errors="replace", timeout=60, stdin=subprocess.DEVNULL,
                             env={**_plain_env(state), **shell_env, "CLAUDE_CODE_SESSION_ID": S1})
    assert via_cmd.returncode == 0 and "retry limit of five" in via_cmd.stdout, via_cmd.stdout + via_cmd.stderr
    sh = _git_sh()
    via_sh = subprocess.run([sh, "-c", 'abc recall "$1"', "sh", QUESTIONS[0]], capture_output=True, text=True,
                            encoding="utf-8", errors="replace", timeout=60, stdin=subprocess.DEVNULL,
                            env={**_plain_env(state), "PATH": str(folder) + os.pathsep + str(Path(sh).parent)
                                 + os.pathsep + os.environ.get("PATH", ""), "CLAUDE_CODE_SESSION_ID": S1})
    assert via_sh.returncode == 0 and "retry limit of five" in via_sh.stdout, via_sh.stdout + via_sh.stderr


@pytest.mark.parametrize("route", ["nvidia"])
def test_nvidia_is_not_given_the_launchers(route: str, state: Path, project: Path,
                                           monkeypatch: pytest.MonkeyPatch) -> None:
    migrate()
    orch = ScriptedOrchestrator(ready(S1, project, route), [claude_turn(project)])
    assert play(monkeypatch, orch, "--orchestrator", route, "-p", ASK) == 0
    assert orch.called("start")[0].args[0].env is None
    if route == "nvidia":
        assert entries(state) == []  # nor recorded, yet; agy is (test_chat_agy_record.py)


def _plain_env(state: Path) -> dict[str, str]:
    base = {key: value for key, value in os.environ.items() if key.upper() not in (*SESSION_VARS, "PATH")}
    base["AGENT_BRIDGE_STATE_DIR"] = str(state)
    base["SYSTEMROOT"] = os.environ.get("SYSTEMROOT", r"C:\Windows")
    return base


def _git_sh() -> str:
    git = shutil.which("git")
    assert git, "Git for Windows is needed for its sh"
    for root in Path(git).resolve().parents:
        for candidate in (root / "bin" / "sh.exe", root / "usr" / "bin" / "sh.exe"):
            if candidate.is_file():
                return str(candidate)
    pytest.fail(f"no sh.exe beside {git}")


@pytest.mark.skipif(sys.platform != "win32", reason="PowerShell and cmd.exe are Windows'")
def test_powershell_hands_abc_its_arguments_as_typed_and_an_old_batch_launcher_is_gone(tmp_path: Path) -> None:
    if len(record_cli.abc_command()) != 1:
        pytest.skip("this Python has no abc.exe beside it")
    state = tmp_path / "state"
    (state / record_cli.BIN).mkdir(parents=True)
    (state / record_cli.BIN / "abc.cmd").write_text("@echo off\r\necho old launcher\r\n", encoding="ascii")
    folder = record_cli.launchers(state)
    assert sorted(path.name for path in folder.iterdir()) == ["abc", "abc.exe"]
    system32 = Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32"
    shell = system32 / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    done = subprocess.run([str(shell), "-NoProfile", "-Command", "abc recall 'a&whoami>marker.txt'"],
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
                          cwd=tmp_path, stdin=subprocess.DEVNULL,
                          env={**_plain_env(state), "PATH": f"{folder}{os.pathsep}{system32}"})
    assert "abc recall" in done.stdout + done.stderr, done.stdout + done.stderr  # abc itself answered
    assert not (tmp_path / "marker.txt").exists()  # and no shell ran what followed the &


def test_without_an_abc_program_only_the_sh_launcher_is_written(tmp_path: Path) -> None:
    folder = tmp_path / "state" / record_cli.BIN
    folder.mkdir(parents=True)
    (folder / "abc.exe").write_bytes(b"an abc of another install")
    record_cli.launchers(tmp_path / "state", [sys.executable, "-I", "-m", "agent_bridge.chat.cli"])
    assert [path.name for path in folder.iterdir()] == ["abc"]


def test_a_launcher_that_cannot_be_replaced_is_left_as_it_is(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = tmp_path / "state" / record_cli.BIN
    folder.mkdir(parents=True)
    (folder / "abc").write_bytes(b"#!/bin/sh\nexec abc-of-another-start \"$@\"\n")

    def in_use(source: object, target: object) -> None:
        raise PermissionError(13, "the file is in use")

    monkeypatch.setattr(record_cli.os, "replace", in_use)
    assert record_cli.launchers(tmp_path / "state", ["abc-here"]) == folder.resolve()
    assert [path.name for path in folder.iterdir()] == ["abc"] and b"another" in (folder / "abc").read_bytes()


def test_a_second_start_in_the_same_process_does_not_write_the_launchers_again(tmp_path: Path) -> None:
    folder = record_cli.launchers(tmp_path / "state", ["abc-here"])
    (folder / "abc").unlink()
    assert record_cli.launchers(tmp_path / "state", ["abc-here"]) == folder
    assert list(folder.iterdir()) == []

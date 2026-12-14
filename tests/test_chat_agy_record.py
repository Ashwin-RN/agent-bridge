"""abc's work record on agy (`record.py`), write only: agy's sessions are recorded under the same rules as Claude Code's
and Codex's, and nothing recorded on agy reaches a model yet.

The sessions run as `abc -p --orchestrator agy` (`cli.main`) on agy's own route (`AgyOrchestrator`) played by
`tests/rpc_standin.py` from recordings of a real agy 1.5.30 (`record_reads`, `record_delegated`, `record_moved`,
sanitised as the other agy fixtures were: the folder is `C:\\work\\project`, the session ids are made up), and a
window's several turns run on the route with the record fed as print mode feeds it. A test that needs a shape the
recordings do not hold takes a copy of one and changes it, and says how. What was written is read back from
`record.db`. No real CLI starts.
"""

from __future__ import annotations

import copy
import json
import sqlite3
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from test_chat_agy import AgySession, _allow, _clean_env, _deny, _prompt_steps, _prompt_text, _steps
from test_chat_codex import STANDIN
from test_chat_record import ready
from test_chat_record_cli import run

from agent_bridge.chat import carry, cli, record, record_cli
from agent_bridge.chat.agy import AgyOrchestrator
from agent_bridge.chat.contract import SessionOptions
from agent_bridge.chat.scripted import ScriptedOrchestrator

S1 = "00000000-0000-4000-8000-000000000001"  # `record_delegated` and `record_moved`
S2 = "00000000-0000-4000-8000-000000000002"  # `record_reads`
RECORDED = r"C:\work\project"  # the recordings' folder
MESSAGE = "Do the steps."


class _Stdin:
    def isatty(self) -> bool:
        return True


@pytest.fixture
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    state = tmp_path / "state"
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(state))
    monkeypatch.setattr(cli, "textual_available", lambda: False)
    monkeypatch.setattr(sys, "stdin", _Stdin())
    assert cli.main(["migrate", "--apply"]) == 0
    return state


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "project"
    (folder / "sub").mkdir(parents=True)
    (folder / "notes.txt").write_text("first line\nplanned 3318\n", encoding="utf-8")
    (folder / ".env").write_text("TOKEN=not-a-real-token\n", encoding="utf-8")
    (folder / "sub" / "deep.txt").write_text("deep 5521 marker\n", encoding="utf-8")
    monkeypatch.chdir(folder)
    return folder


# --- the recordings, and copies of them ------------------------------------------------------------------------------


def _moved(value: Any, folder: Path) -> Any:
    """`value` with the recordings' folder, in each spelling agy used, written as `folder`."""
    if isinstance(value, str):
        return (value.replace(RECORDED, str(folder)).replace("/C:/work/project", "/" + folder.as_posix())
                .replace("C:/work/project", folder.as_posix()))
    if isinstance(value, list):
        return [_moved(item, folder) for item in value]
    if isinstance(value, dict):
        return {key: _moved(item, folder) for key, item in value.items()}
    return value


def recording(name: str, folder: Path) -> list[dict[str, Any]]:
    return _moved(_steps(name), folder)


def _update(step: dict[str, Any]) -> dict[str, Any]:
    msg = step.get("msg") if isinstance(step.get("msg"), dict) else {}
    update = (msg.get("params") or {}).get("update") if step.get("dir") == "in" else None
    return update if isinstance(update, dict) else {}


def _call_of(steps: list[dict[str, Any]], pred: Callable[[dict[str, Any]], bool]) -> str:
    """The id of the first call whose first update matches."""
    return next(_update(s)["toolCallId"] for s in steps
                if _update(s).get("sessionUpdate") == "tool_call" and pred(_update(s)))


def without_calls(steps: list[dict[str, Any]], *calls: str) -> list[dict[str, Any]]:
    """A copy of `steps` with every update of the calls `calls` taken out."""
    return [copy.deepcopy(s) for s in steps if _update(s).get("toolCallId") not in calls]


def _reads_env(update: dict[str, Any]) -> bool:
    return str((update.get("rawInput") or {}).get("Path", "")).endswith(".env")


def reads_no_env(folder: Path) -> list[dict[str, Any]]:
    """`record_reads` without its read of `.env`: a read, a search by `findstr`, and a command that ended with 1."""
    steps = recording("record_reads", folder)
    return without_calls(steps, _call_of(steps, _reads_env))


def _plain_reads(folder: Path) -> list[dict[str, Any]]:
    """`record_delegated` without its sub-agent, timer, workflow and the read of agy's own skill file."""
    steps = recording("record_delegated", folder)
    opaque = [_call_of(steps, lambda u, n=name: u.get("name") == n) for name in
              ("invoke_subagent", "schedule", "run_workflow")]
    skill = _call_of(steps, lambda u: "SKILL.md" in str(u.get("rawInput")))
    return without_calls(steps, *opaque, skill)


# --- running it -------------------------------------------------------------------------------------------------------


def play(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, steps: list[dict[str, Any]], *argv: str,
         message: str = MESSAGE, **route: Any) -> tuple[int, Path]:
    """`abc -p --orchestrator agy` on agy's route, played by the stand-in from `steps`. The exit code and the
    stand-in's log."""
    folder = tmp_path / "agy"
    folder.mkdir(exist_ok=True)
    fixture, log = folder / "fixture.jsonl", folder / "standin.log"
    fixture.write_text("".join(json.dumps(s, ensure_ascii=False) + "\n" for s in steps), encoding="utf-8")
    orch = AgyOrchestrator(command=[sys.executable, str(STANDIN), str(fixture), str(log)],
                           agy_bin=str(tmp_path / "missing-agy.exe"), base_env=_clean_env(), **route)
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (orch, None))
    code = cli.main(["--orchestrator", "agy", "-p", "--model", "gemini-4-carbon", "--effort", "low", *argv, message])
    return code, log


async def window(tmp_path: Path, state: Path, steps: list[dict[str, Any]],
                 answers: list[Callable[[Any], tuple[str, dict[str, Any]]]]) -> None:
    """A window's turns on agy's route, one per prompt of `steps`, each approval answered as `answers` says, with the
    work record fed as print mode feeds it: the owner's message as it is sent, then every event."""
    s = AgySession(tmp_path / "agy", steps)
    work = record.SessionRecord(state, route="agy", options=SessionOptions(cwd=str(tmp_path / "agy")),
                                folder=s.orch.known_folder)
    work.event(await s.ready())
    for out, choose in zip(_prompt_steps(steps), answers):
        text = _prompt_text(steps, out)
        work.owner(text)
        for event in await s.answering(text, choose):
            work.event(event)
    for event in await s.close():
        work.event(event)
    await work.finish()


def entries(state: Path) -> list[dict[str, Any]]:
    with sqlite3.connect(record.db_path(state)) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(row) for row in conn.execute("SELECT * FROM entries ORDER BY id")]


def kinds(state: Path) -> list[tuple[str, str]]:
    return [(row["kind"], row["text"]) for row in entries(state)]


def conversations(state: Path) -> list[dict[str, Any]]:
    with sqlite3.connect(record.db_path(state)) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(row) for row in conn.execute("SELECT * FROM conversations")]


def sessions(state: Path) -> list[tuple[str, str]]:
    with sqlite3.connect(record.db_path(state)) as conn:
        return [(row[0], row[1]) for row in conn.execute("SELECT session_id, route FROM sessions")]


# --- recorded, written only --------------------------------------------------------------------------------------------


def test_an_agy_session_is_recorded_with_its_search_and_its_failed_command_and_given_no_launchers(
        state: Path, project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`record_reads` without the `.env` read. Real agy ran `cmd /c exit 3` and said it ended with 1."""
    code, log = play(monkeypatch, tmp_path, reads_no_env(project))
    assert code == 0
    assert sessions(state) == [(S2, "agy")]
    assert [c["project"] for c in conversations(state)] == [str(project)]
    got = kinds(state)
    assert [kind for kind, _ in got] == ["owner", "looked", "tried", "reply"]
    assert got[0] == ("owner", MESSAGE)
    assert got[1] == ("looked", "searched: findstr /s /n 5521 *")
    assert got[2][1].startswith("cmd /c exit 3\nexit code: 1\n")
    assert got[3] == ("reply", "done")
    # agy's shell is not given abc or the share setting: nothing of the record is offered to it
    names = next(json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()
                 if json.loads(line).get("k") == "start")["env_names"]
    assert record_cli.SHARE_ENV not in names


def test_agys_list_of_steps_changes_nothing_of_what_a_turn_keeps(
        state: Path, project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`record_steps` as recorded (agy 1.5.30, run through abc end to end; the reply's chunks joined into one so the
    folder could be written as `C:\\work\\project`): agy updated its list of steps before and after a read, a search
    by `findstr` and `cmd /c exit 3`."""
    assert play(monkeypatch, tmp_path, recording("record_steps", project))[0] == 0
    assert [kind for kind, _ in kinds(state)] == ["owner", "looked", "looked", "tried", "reply"]
    assert kinds(state)[1] == ("looked", f"read {project / 'notes.txt'}")


def test_a_read_is_kept_once_agy_says_it_read_and_a_read_that_failed_is_not(
        state: Path, project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`record_delegated` without its sub-agent, timer, workflow and the read of agy's own skill file: a read, a
    read in a subfolder, a read of a file that is not there (failed), a command."""
    assert play(monkeypatch, tmp_path, _plain_reads(project))[0] == 0
    looked = [text for kind, text in kinds(state) if kind == "looked"]
    # agy named each file as `C:\\...` in its input and as `/C:/...` in its result: one file each
    assert looked == [f"read {project / 'notes.txt'}", f"read {project / 'sub' / 'deep.txt'}"]
    assert ("reply", "\n\ndone") in kinds(state)


# --- what leaves only the owner's message ----------------------------------------------------------------------------


def test_a_turn_that_read_a_secrets_file_keeps_only_the_owners_message(
        state: Path, project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`record_reads` as recorded: agy read the made-up `.env` with `read_file`."""
    assert play(monkeypatch, tmp_path, recording("record_reads", project))[0] == 0
    assert kinds(state) == [("owner", MESSAGE)]
    assert "not-a-real-token" not in json.dumps(entries(state))


def test_a_sub_agent_or_a_workflow_leaves_only_the_owners_message(
        state: Path, project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`record_delegated` as recorded: agy handed the search to a sub-agent, waited on a timer, then ran a workflow
    script that opened every file of the folder, `.env` among them, and showed none of it."""
    assert play(monkeypatch, tmp_path, recording("record_delegated", project))[0] == 0
    assert kinds(state) == [("owner", MESSAGE)]


def test_a_tool_abc_does_not_know_leaves_only_the_owners_message(
        state: Path, project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`record_reads` without the `.env` read, its `findstr` command renamed to a tool agy has never listed."""
    steps = reads_no_env(project)
    call = _call_of(steps, lambda u: u.get("name") == "run_command" and "findstr" in str(u.get("rawInput")))
    for step in steps:
        update = _update(step)
        if update.get("toolCallId") == call:
            update.update(name="grep_everything", kind="search", rawInput={"Query": "5521"})
    assert play(monkeypatch, tmp_path, steps)[0] == 0
    assert kinds(state) == [("owner", MESSAGE)]


async def test_after_an_mcp_tool_every_later_turn_of_the_session_keeps_only_the_owners_message(
        state: Path, tmp_path: Path) -> None:
    """`tools` (a command allowed, one refused, a read and an edit, the bridge's `usage` tool), then a fifth turn:
    `record_reads`'s turn without the `.env` read, moved into this session."""
    steps = _steps("tools")
    session = next(s["msg"]["result"]["sessionId"] for s in steps
                   if s["dir"] == "in" and "sessionId" in (s["msg"].get("result") or {}))
    reads = reads_no_env(tmp_path)
    prompt = _prompt_steps(reads)[0]
    fifth = json.loads(json.dumps(reads[prompt:]).replace(S2, session))
    fifth[0]["msg"]["id"] = 99
    fifth[-1]["msg"]["id"] = 99
    await window(tmp_path, state, steps + fifth, [_allow, _deny, _allow, _allow, _allow])
    by_turn: dict[int, list[str]] = {}
    for row in entries(state):
        by_turn.setdefault(row["turn"], []).append(row["kind"])
    assert by_turn[3] == ["owner", "looked", "changed", "reply"]
    assert by_turn[4] == ["owner"]  # the MCP tool's own turn
    assert by_turn[5] == ["owner"]  # and the one after it


async def test_a_refused_command_is_kept_as_tried_with_agys_word_on_it(state: Path, tmp_path: Path) -> None:
    """`tools`, its second turn's command answered No."""
    steps = _steps("tools")
    await window(tmp_path, state, steps, [_allow, _deny, _allow, _allow])
    tried = [row["text"] for row in entries(state) if row["kind"] == "tried" and row["turn"] == 2]
    assert len(tried) == 1
    assert tried[0].startswith("echo second-7720\nexit code: not given\noutput, last part:\n")
    assert "user denied permission" in tried[0]


def test_a_reopened_session_that_handed_work_off_before_keeps_only_the_owners_message(
        state: Path, project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`record_moved` as recorded: the reopened session's history shows a sub-agent and a workflow; the turn after
    them uses no tool."""
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    assert play(monkeypatch, tmp_path, recording("record_moved", project), "--resume", S1)[0] == 0
    assert kinds(state) == [("owner", MESSAGE)]


def test_a_command_given_a_folder_of_its_own_leaves_only_the_owners_message(
        state: Path, project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`record_reads` without the `.env` read, its `findstr` command given a working folder. No `run_command` in
    the recordings (51 calls) had one; abc checks a command's words against the session's folder, so one run
    elsewhere is not kept."""
    steps = reads_no_env(project)
    call = _call_of(steps, lambda u: u.get("name") == "run_command" and "findstr" in str(u.get("rawInput")))
    for step in steps:
        update = _update(step)
        if update.get("toolCallId") == call and isinstance(update.get("rawInput"), dict):
            update["rawInput"]["Cwd"] = str(project / "sub")
    assert play(monkeypatch, tmp_path, steps)[0] == 0
    assert kinds(state) == [("owner", MESSAGE)]


# --- a call that says late, or never, what it touched -----------------------------------------------------------------


def _late(steps: list[dict[str, Any]], call: str) -> list[dict[str, Any]]:
    """A copy of `steps` whose first update of `call` names nothing: no input, no locations, a plain title."""
    steps = copy.deepcopy(steps)
    first = next(s for s in steps if _update(s).get("toolCallId") == call)
    for key in ("rawInput", "args", "locations"):
        _update(first).pop(key, None)
    _update(first)["title"] = "Read a file"
    return steps


def test_a_secrets_file_named_only_in_a_later_update_still_leaves_only_the_owners_message(
        state: Path, project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`record_reads` with the `.env` read's first update naming nothing: its path comes only with its result. Never
    seen on agy 1.5.30, where every call named its input in its first update."""
    steps = recording("record_reads", project)
    assert play(monkeypatch, tmp_path, _late(steps, _call_of(steps, _reads_env)))[0] == 0
    assert kinds(state) == [("owner", MESSAGE)]


def test_a_call_that_never_says_what_it_touched_leaves_only_the_owners_message(
        state: Path, project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`record_delegated` as the read test has it, its first read naming nothing at first and given no result (as
    when a turn is stopped while it runs)."""
    steps = _plain_reads(project)
    call = _call_of(steps, lambda u: u.get("name") == "read_file")
    steps = [s for s in _late(steps, call) if not (_update(s).get("toolCallId") == call
                                                     and _update(s).get("sessionUpdate") == "tool_call_update")]
    assert play(monkeypatch, tmp_path, steps)[0] == 0
    assert kinds(state) == [("owner", MESSAGE)]


# --- the folder ------------------------------------------------------------------------------------------------------


def _moved_session(project: Path) -> list[dict[str, Any]]:
    """`record_moved` without the sub-agent, timer and workflow in its history, so its turn is kept."""
    steps = recording("record_moved", project)
    opaque = [_call_of(steps, lambda u, n=name: u.get("name") == n) for name in
              ("invoke_subagent", "schedule", "run_workflow")]
    return without_calls(steps, *opaque)


def test_a_session_reopened_from_another_folder_is_filed_under_the_folder_agy_names(
        state: Path, project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """abc runs in `elsewhere`; agy's list says the session works in `project`, after the session is ready."""
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    assert play(monkeypatch, tmp_path, _moved_session(project), "--resume", S1)[0] == 0
    assert [c["project"] for c in conversations(state)] == [str(project)]
    assert {row["project"] for row in entries(state)} == {str(project)}
    assert [kind for kind, _ in kinds(state)] == ["owner", "reply"]


def test_a_session_whose_folder_agy_never_names_is_not_recorded(
        state: Path, project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """As above, with agy's list answered by an error: the message goes, and nothing of the session is written."""
    steps = _moved_session(project)
    listed = next(i for i, s in enumerate(steps) if s["dir"] == "out" and s["msg"].get("method") == "session/list")
    reply = next(i for i in range(listed + 1, len(steps))
                 if steps[i]["dir"] == "in" and steps[i]["msg"].get("id") == steps[listed]["msg"]["id"])
    steps[reply] = {"dir": "in", "msg": {"jsonrpc": "2.0", "id": steps[listed]["msg"]["id"],
                                         "error": {"code": -32603, "message": "no list today"}}}
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    assert play(monkeypatch, tmp_path, steps, "--resume", S1)[0] == 0
    assert conversations(state) == [] and entries(state) == [] and sessions(state) == []


# --- the settings, recall and carry-on ---------------------------------------------------------------------------------


def test_the_record_off_writes_nothing_for_agy(state: Path, project: Path, tmp_path: Path,
                                               monkeypatch: pytest.MonkeyPatch) -> None:
    assert play(monkeypatch, tmp_path, reads_no_env(project), "--record", "off")[0] == 0
    assert conversations(state) == [] and entries(state) == []


def test_abc_recall_from_agys_shell_finds_no_record(state: Path, project: Path, tmp_path: Path,
                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    """agy gives its shell `ANTIGRAVITY_CONVERSATION_ID`, the session's id: it is not read yet."""
    assert play(monkeypatch, tmp_path, reads_no_env(project))[0] == 0
    assert sessions(state) == [(S2, "agy")]
    got = run(state, "recall", "findstr 5521", env={"ANTIGRAVITY_CONVERSATION_ID": S2})
    assert got.returncode == 1 and got.stdout.strip() == record_cli.NO_RECORD, got.stdout + got.stderr


@pytest.mark.parametrize("given", ["id", "none"])
def test_carry_on_to_claude_code_refuses_an_agy_conversation(given: str, state: Path, project: Path, tmp_path: Path,
                                                               monkeypatch: pytest.MonkeyPatch,
                                                               capsys: pytest.CaptureFixture[str]) -> None:
    assert play(monkeypatch, tmp_path, reads_no_env(project))[0] == 0
    [conversation] = [c["id"] for c in conversations(state)]
    capsys.readouterr()
    started = ScriptedOrchestrator(ready(S1, project), [])  # what Claude Code would be: never started
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (started, None))
    argv = ["--orchestrator", "claude", "-p", "go on", "--carry-on", *([conversation] if given == "id" else [])]
    assert cli.main(argv) == 2
    assert carry.FROM_AGY.format(conversation=conversation) in capsys.readouterr().err
    assert started.called("start") == []


def test_abc_record_shows_and_deletes_an_agy_conversation_and_doctor_says_agy_is_recorded(
        state: Path, project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    assert play(monkeypatch, tmp_path, reads_no_env(project))[0] == 0
    [conversation] = [c["id"] for c in conversations(state)]
    capsys.readouterr()
    assert "agy" in record.doctor_line(state)  # the line `abc doctor` prints, without its checks of the real CLIs
    assert cli.main(["record"]) == 0
    assert conversation in capsys.readouterr().out
    assert cli.main(["record", "show", conversation[:8]]) == 0
    shown = capsys.readouterr().out
    assert MESSAGE in shown and "findstr /s /n 5521 *" in shown and S2 in shown and "agy" in shown
    assert cli.main(["record", "delete", conversation, "--yes"]) == 0
    assert conversations(state) == [] and entries(state) == []


# --- the window's switches: --continue, /new, a session opened from the list ------------------------------------------


@pytest.fixture
def recorded(state: Path, monkeypatch: pytest.MonkeyPatch) -> list[record.SessionRecord]:
    """Every `AgySession` the sessions tests' helpers start is fed to a work record as the window feeds one: each event
    as the route gives it, the owner's message as it is sent, and a session to open as it is asked for. The records
    made, to finish."""
    import test_chat_agy_sessions as sessions_tests

    made: list[record.SessionRecord] = []

    class Recorded(AgySession):
        def __init__(self, tmp_path: Path, fixture: Any, **kwargs: Any) -> None:
            super().__init__(tmp_path, fixture, **kwargs)
            work = record.SessionRecord(state, route="agy", options=SessionOptions(cwd=str(tmp_path)),
                                        folder=self.orch.known_folder)
            made.append(work)
            send = self.orch.send

            async def sent(text: str, **kw: Any) -> None:
                work.owner(text)
                await send(text, **kw)

            self.orch.send = sent  # type: ignore[method-assign]
            open_session = self.orch.open_session

            async def opened(session_id: str) -> None:
                work.opening(session_id)  # as the window does before it asks the route
                await open_session(session_id)

            self.orch.open_session = opened  # type: ignore[method-assign]

        async def _run_pump(self) -> None:
            async for event in self.orch.events():
                made[-1].event(event)
                await self._queue.put(event)

    monkeypatch.setattr(sessions_tests, "AgySession", Recorded)
    return made


async def _finish(made: list[record.SessionRecord]) -> None:
    for work in made:
        await work.finish()


async def test_a_session_continue_finds_is_filed_under_this_folder(
        state: Path, tmp_path: Path, recorded: list[record.SessionRecord]) -> None:
    """`continue_found`: agy's list names the session in this folder before it is loaded."""
    from test_chat_agy_sessions import S2 as FOUND, _continued

    s, _ = await _continued(tmp_path)
    await s.close()
    await _finish(recorded)
    assert sessions(state) == [(FOUND, "agy")]
    assert [c["project"] for c in conversations(state)] == [str(tmp_path)]


async def test_new_files_the_next_session_in_the_same_conversation(
        state: Path, tmp_path: Path, recorded: list[record.SessionRecord]) -> None:
    """`new_session`: a turn in the first session, then `/new`."""
    from test_chat_agy_sessions import S1 as FIRST, S2 as NEXT, _cleared

    s, _, _ = await _cleared(tmp_path, _steps("new_session"))
    await s.close()
    await _finish(recorded)
    assert sorted(sessions(state)) == sorted([(FIRST, "agy"), (NEXT, "agy")])
    assert [c["project"] for c in conversations(state)] == [str(tmp_path)]
    assert [row["kind"] for row in entries(state)][:1] == ["owner"]


async def test_a_session_opened_from_the_list_goes_on_in_its_own_conversation_under_its_folder(
        state: Path, tmp_path: Path, recorded: list[record.SessionRecord]) -> None:
    """`open_session`: a turn in one session, the picker's list (which names the other in this folder), the other
    opened and a turn in it. The opened session was never recorded, so it starts a conversation of its own."""
    from test_chat_agy_sessions import S1 as FIRST, S2 as OPENED, _open_a

    o = await _open_a(tmp_path)
    await o.s.close()
    await _finish(recorded)
    assert sorted(sessions(state)) == sorted([(FIRST, "agy"), (OPENED, "agy")])
    assert [c["project"] for c in conversations(state)] == [str(tmp_path)] * 2
    by_session = {row["session_id"]: row["conversation"] for row in entries(state)}
    assert by_session[FIRST] != by_session[OPENED]
    opened = [row["kind"] for row in entries(state) if row["session_id"] == OPENED]
    assert opened[0] == "owner" and "reply" in opened


# --- after review -----------------------------------------------------------------------------------------------------


def _command(session: str, call: str, line: str, output: str) -> list[dict[str, Any]]:
    """A `run_command` call as agy 1.5.30 gave one (`record_reads`' `cmd /c exit 3`), with `line` and `output`."""
    steps = recording("record_reads", Path(RECORDED))
    first = _call_of(steps, lambda u: u.get("name") == "run_command" and "exit 3" in str(u.get("rawInput")))
    pair = json.loads(json.dumps([s for s in steps if _update(s).get("toolCallId") == first]).replace(S2, session))
    for step in pair:
        update = _update(step)
        update["toolCallId"] = call
        update["title"] = line
        for key in ("args", "rawInput"):
            update[key]["CommandLine"] = line
        if "rawOutput" in update:
            text = f"Command exited with code 0.\n\nCommand output:\n{output}\n"
            update["rawOutput"] = {"output": text, "exit_code": 0}
            update["content"] = [{"type": "content", "content": {"type": "text", "text": text}}]
    return pair


def test_a_turn_run_before_agy_named_the_folder_keeps_only_the_owners_message(
        state: Path, project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`record_moved` without its hand-offs, reopened from `elsewhere`, with agy's list answered only after the turn
    (the prompt goes once abc stops waiting for it), and a `type .env` in the turn: there is no `.env` in
    `elsewhere`, so the command was checked against the wrong folder's files."""
    steps = _moved_session(project)
    listed = next(i for i, s in enumerate(steps) if s["dir"] == "out" and s["msg"].get("method") == "session/list")
    reply = next(i for i in range(listed + 1, len(steps))
                 if steps[i]["dir"] == "in" and steps[i]["msg"].get("id") == steps[listed]["msg"]["id"])
    answer = steps.pop(reply)
    prompt = _prompt_steps(steps)[0]
    steps[prompt + 1:prompt + 1] = _command(S1, "call_90", "type .env", "TOKEN=not-a-real-token")
    steps.append(answer)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    assert play(monkeypatch, tmp_path, steps, "--resume", S1, folder_wait_seconds=0.3)[0] == 0
    assert [c["project"] for c in conversations(state)] == [str(project)]
    assert kinds(state) == [("owner", MESSAGE)]


def test_a_command_agy_never_gave_the_line_of_keeps_only_the_owners_message(
        state: Path, project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`record_reads` without the `.env` read, its `findstr` command's input without `CommandLine`: only its title
    names it, and a title is for showing."""
    steps = reads_no_env(project)
    call = _call_of(steps, lambda u: u.get("name") == "run_command" and "findstr" in str(u.get("rawInput")))
    for step in steps:
        update = _update(step)
        if update.get("toolCallId") == call:
            for key in ("args", "rawInput"):
                update[key].pop("CommandLine")
    assert play(monkeypatch, tmp_path, steps)[0] == 0
    assert kinds(state) == [("owner", MESSAGE)]


def test_a_command_given_its_own_folder_only_with_its_result_keeps_only_the_owners_message(
        state: Path, project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`record_reads` without the `.env` read, its `findstr` command's last update given a working folder."""
    steps = reads_no_env(project)
    call = _call_of(steps, lambda u: u.get("name") == "run_command" and "findstr" in str(u.get("rawInput")))
    last = [s for s in steps if _update(s).get("toolCallId") == call][-1]
    _update(last)["rawInput"]["Cwd"] = str(project / "sub")
    assert play(monkeypatch, tmp_path, steps)[0] == 0
    assert kinds(state) == [("owner", MESSAGE)]


def test_a_read_whose_second_location_is_a_secrets_file_keeps_only_the_owners_message(
        state: Path, project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`record_delegated` as the read test has it, its read of `notes.txt` naming `.env` as a second location when it
    completes."""
    steps = _plain_reads(project)
    call = _call_of(steps, lambda u: u.get("name") == "read_file")
    last = [s for s in steps if _update(s).get("toolCallId") == call][-1]
    _update(last)["locations"].append({"path": "/" + (project / ".env").as_posix()})
    assert play(monkeypatch, tmp_path, steps)[0] == 0
    assert kinds(state) == [("owner", MESSAGE)]


async def test_an_edit_whose_second_location_is_a_secrets_file_keeps_only_the_owners_message(
        state: Path, tmp_path: Path) -> None:
    """`tools`, its third turn's edit of `notes.txt` naming `.env` as a second location when it completes, with its
    one diff still of `notes.txt`."""
    steps = _steps("tools")
    call = _call_of(steps, lambda u: u.get("name") == "edit_file")
    last = [s for s in steps if _update(s).get("toolCallId") == call][-1]
    _update(last)["locations"].append({"path": "/C:/work/project/.env"})
    await window(tmp_path, state, steps, [_allow, _allow, _allow, _allow])
    assert [row["kind"] for row in entries(state) if row["turn"] == 3] == ["owner"]


def test_a_reopened_session_whose_hand_off_is_among_the_cut_steps_of_a_long_turn_keeps_only_the_owners_message(
        state: Path, project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`record_moved` with its replay made one long turn: the owner's message, the sub-agent, 250 reads of
    `notes.txt` (copies of its own), then the reply. abc shows the newest steps of so long a turn only, so the
    sub-agent is not among those it is given."""
    steps = recording("record_moved", project)
    load = next(i for i, s in enumerate(steps) if s["dir"] == "out" and s["msg"].get("method") == "session/load")
    end = next(i for i in range(load + 1, len(steps)) if steps[i]["dir"] == "in" and "result" in steps[i]["msg"])
    replay = steps[load + 1:end]
    user = [s for s in replay if _update(s).get("sessionUpdate") == "user_message_chunk"][:1]
    sub = [s for s in replay if _update(s).get("name") == "invoke_subagent"]
    read = next(s for s in replay if _update(s).get("name") == "read_file")
    reply = [s for s in replay if _update(s).get("sessionUpdate") == "agent_message_chunk"][-1:]
    reads = []
    for n in range(250):
        copied = copy.deepcopy(read)
        _update(copied)["toolCallId"] = f"call_{100 + n}"
        reads.append(copied)
    steps[load + 1:end] = user + sub + reads + reply
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    assert play(monkeypatch, tmp_path, steps, "--resume", S1)[0] == 0
    assert kinds(state) == [("owner", MESSAGE)]


async def test_new_after_a_session_reopened_from_another_folder_starts_a_conversation_of_its_own(
        state: Path, project: Path, tmp_path: Path) -> None:
    """The record fed as the window feeds it: a session reopened from `elsewhere` that agy says works in `project`,
    a turn, then `/new`, which agy starts in `elsewhere`, and a turn there."""
    from test_chat_record import act, ready as ready_event

    from agent_bridge.chat.contract import TurnEnded, TurnStarted

    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    folders = {S1: str(project), S2: str(elsewhere)}
    work = record.SessionRecord(state, route="agy", options=SessionOptions(cwd=str(elsewhere), resume=S1),
                                folder=lambda sid: folders.get(sid))
    for session, text in ((S1, "first"), (S2, "second")):
        work.event(ready_event(session, elsewhere, "agy"))
        work.owner(text)
        for event in (TurnStarted("t"), act("message", text="done"), TurnEnded("t")):
            work.event(event)
    await work.finish()
    projects = {c["id"]: c["project"] for c in conversations(state)}
    by_session = {row["session_id"]: projects[row["conversation"]] for row in entries(state)}
    assert by_session == {S1: str(project), S2: str(elsewhere)}


@pytest.mark.parametrize("named", ["after the turn", "during the turn"])
async def test_a_folder_named_late_leaves_the_turns_checked_against_another_folder_only_the_owners_message(
        named: str, state: Path, project: Path, tmp_path: Path) -> None:
    """The record fed as the window feeds it, each way agy's late list can land: a turn that ran `type .env` in a
    session reopened from `elsewhere`, where there is no `.env`, and agy naming `project` as its folder once the
    turn has ended, or while it runs. The test above plays the route, where which comes first is a matter of
    timing."""
    from test_chat_record import act, ready as ready_event

    from agent_bridge.chat.contract import TurnEnded, TurnStarted

    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    known: dict[str, str] = {}
    work = record.SessionRecord(state, route="agy", options=SessionOptions(cwd=str(elsewhere), resume=S1),
                                folder=lambda sid: known.get(sid))
    work.event(ready_event(S1, elsewhere, "agy"))
    work.owner(MESSAGE)
    given = {"CommandLine": "type .env"}
    turn = [TurnStarted("t"),
            act("command", text="type .env", tool="run_command", input=given, item_id="c1"),
            act("command_result", text="type .env", tool="run_command", input=given, item_id="c1",
                output="TOKEN=not-a-real-token", exit_code=0, status="completed"),
            act("message", text="done"), TurnEnded("t")]
    for n, event in enumerate(turn):
        if named == "during the turn" and n == 3:
            known[S1] = str(project)
        work.event(event)
    known[S1] = str(project)
    work.event(ready_event(S1, project, "agy"))  # agy's SessionReady with the folder its list named
    await work.finish()
    assert [c["project"] for c in conversations(state)] == [str(project)]
    assert kinds(state) == [("owner", MESSAGE)]


def test_a_command_whose_line_comes_only_with_its_result_is_kept_as_the_search_it_was(
        state: Path, project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`record_reads` without the `.env` read, its `findstr` command's first update without `CommandLine`: the line
    comes with the result."""
    steps = reads_no_env(project)
    call = _call_of(steps, lambda u: u.get("name") == "run_command" and "findstr" in str(u.get("rawInput")))
    first = next(s for s in steps if _update(s).get("toolCallId") == call)
    for key in ("args", "rawInput"):
        _update(first)[key].pop("CommandLine")
    assert play(monkeypatch, tmp_path, steps)[0] == 0
    assert ("looked", "searched: findstr /s /n 5521 *") in kinds(state)


def _agy_turn(work: record.SessionRecord, text: str, *tools: str) -> None:
    """One turn fed to the record as agy's route gives it: the owner's message, a call of each of `tools`, a reply."""
    from test_chat_record import act

    from agent_bridge.chat.contract import TurnEnded, TurnStarted

    work.owner(text)
    events: list[Any] = [TurnStarted("t")]
    for n, tool in enumerate(tools):
        events += [act("tool_call", tool=tool, input={"Prompt": "go on"}, item_id=f"c{n}", status="in_progress"),
                   act("tool_result", tool=tool, input={"Prompt": "go on"}, output="started", item_id=f"c{n}",
                       status="completed")]
    for event in [*events, act("message", text=f"reply to {text}"), TurnEnded("t")]:
        work.event(event)


async def test_each_session_that_handed_work_off_stays_sealed_when_the_window_goes_back_to_it(
        state: Path, project: Path) -> None:
    """The record fed as the window feeds it: S1 starts a sub-agent, `/new` to S2, which starts one too, then S1 is
    opened again and its next turn uses no tool (agy gives no history in this run of it)."""
    from test_chat_record import ready as ready_event

    work = record.SessionRecord(state, route="agy", options=SessionOptions(cwd=str(project)))
    work.event(ready_event(S1, project, "agy"))
    _agy_turn(work, "one", "invoke_subagent")
    work.event(ready_event(S2, project, "agy"))
    _agy_turn(work, "two", "invoke_subagent")
    work.opening(S1)
    work.event(ready_event(S1, project, "agy"))
    _agy_turn(work, "three")
    await work.finish()
    assert [(row["session_id"], row["kind"], row["text"]) for row in entries(state)] == [
        (S1, "owner", "one"), (S2, "owner", "two"), (S1, "owner", "three")]


async def test_a_background_task_given_input_seals_the_session(state: Path, project: Path) -> None:
    """The record fed as the window feeds it: a turn that sends input to one of agy's background tasks
    (`manage_task`), then a turn that uses no tool."""
    from test_chat_record import ready as ready_event

    work = record.SessionRecord(state, route="agy", options=SessionOptions(cwd=str(project)))
    work.event(ready_event(S1, project, "agy"))
    _agy_turn(work, "one", "manage_task")
    _agy_turn(work, "two")
    await work.finish()
    assert kinds(state) == [("owner", "one"), ("owner", "two")]


async def test_a_session_opened_by_an_id_no_list_named_is_filed_once_agy_names_its_folder(
        state: Path, tmp_path: Path, recorded: list[record.SessionRecord]) -> None:
    """`open_session` with the picker's list moved after the switch: abc writes it only to learn the opened
    session's folder, which agy names as the recordings' `C:\\work\\project`."""
    from test_chat_agy_sessions import S2 as OPENED, _open_a

    o = await _open_a(tmp_path, list_first=False)
    await o.s.close()
    await _finish(recorded)
    projects = {c["id"]: c["project"] for c in conversations(state)}
    filed = {row["session_id"]: projects[row["conversation"]] for row in entries(state)}
    assert filed[OPENED] == RECORDED


def test_a_message_that_waited_for_agys_folder_keeps_its_turn(
        state: Path, project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`record_moved` without its hand-offs, reopened from `elsewhere`, with a `type notes.txt` in its turn and agy's
    list answered half a second late, well within the wait: the message is sent at once and waits, unwritten, for
    the folder, so every tool of the turn runs once abc knows it and is checked in `project`."""
    steps = _moved_session(project)
    listed = next(i for i, s in enumerate(steps) if s["dir"] == "out" and s["msg"].get("method") == "session/list")
    reply = next(i for i in range(listed + 1, len(steps))
                 if steps[i]["dir"] == "in" and steps[i]["msg"].get("id") == steps[listed]["msg"]["id"])
    steps.insert(reply, {"dir": "sleep", "s": 0.5})
    prompt = _prompt_steps(steps)[0]
    steps[prompt + 1:prompt + 1] = _command(S1, "call_90", "type notes.txt", "first line")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    assert play(monkeypatch, tmp_path, steps, "--resume", S1)[0] == 0
    assert [c["project"] for c in conversations(state)] == [str(project)]
    assert [kind for kind, _ in kinds(state)] == ["owner", "looked", "reply"]
    assert kinds(state)[1] == ("looked", f"read {project / 'notes.txt'}")


async def test_new_after_a_session_whose_folder_never_came_does_not_join_its_earlier_conversation(
        state: Path, project: Path, tmp_path: Path) -> None:
    """The record fed as the window feeds it. An earlier run of abc recorded S1 in `project`. Now S1 is reopened from
    `elsewhere`, agy's list fails so its folder is never known, and `/new` starts S2 in `elsewhere`: S2 is not filed
    under S1's conversation, which belongs to `project`."""
    from test_chat_record import act, ready as ready_event

    from agent_bridge.chat.contract import TurnEnded, TurnStarted

    def turn(work: record.SessionRecord, text: str) -> None:
        work.owner(text)
        for event in (TurnStarted("t"), act("message", text="done"), TurnEnded("t")):
            work.event(event)

    earlier = record.SessionRecord(state, route="agy", options=SessionOptions(cwd=str(project)),
                                   folder=lambda sid: str(project))
    earlier.event(ready_event(S1, project, "agy"))
    turn(earlier, "first")
    await earlier.finish()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    work = record.SessionRecord(state, route="agy", options=SessionOptions(cwd=str(elsewhere), resume=S1),
                                folder=lambda sid: str(elsewhere) if sid == S2 else None)
    work.event(ready_event(S1, elsewhere, "agy"))
    work.event(ready_event(S2, elsewhere, "agy"))  # `/new`
    turn(work, "second")
    await work.finish()
    projects = {c["id"]: c["project"] for c in conversations(state)}
    by_session = {row["session_id"]: projects[row["conversation"]] for row in entries(state)}
    assert by_session == {S1: str(project), S2: str(elsewhere)}


async def test_new_right_after_agy_confirmed_a_reopened_sessions_folder_still_files_that_session(
        state: Path, project: Path, tmp_path: Path, recorded: list[record.SessionRecord]) -> None:
    """`record_moved` without its hand-offs, reopened in its own folder: agy names the session (`session_info_update`)
    before its list answers, and the list then confirms the folder and name abc already shows, so no event comes of
    it; then `/new` at once, as `new_session` recorded it."""
    import test_chat_agy_sessions as sessions_tests
    from test_chat_agy_sessions import S1 as FIRST, S2 as NEXT

    steps = _moved_session(project)
    steps = steps[:_prompt_steps(steps)[0]]
    # the list answers once the record has read every event before it, so no event of S1 comes after it
    listed = next(i for i, s in enumerate(steps) if s["dir"] == "out" and s["msg"].get("method") == "session/list")
    reply = next(i for i in range(listed + 1, len(steps))
                 if steps[i]["dir"] == "in" and steps[i]["msg"].get("id") == steps[listed]["msg"]["id"])
    steps.insert(reply, {"dir": "sleep", "s": 0.3})
    new = _moved(_steps("new_session"), project)
    second = [i for i, s in enumerate(new) if s["dir"] == "out" and s["msg"].get("method") == "session/new"][1]
    prompt = [i for i, s in enumerate(new) if s["dir"] == "out" and s["msg"].get("method") == "session/prompt"][1]
    steps += new[second:prompt]
    s = sessions_tests.AgySession(tmp_path / "agy", steps)  # the one `recorded` feeds to a record
    await s.ready(resume=FIRST, cwd=str(project), model="gemini-4-carbon", effort="low")
    await s.until(lambda e: False, timeout=0.8)  # agy's list comes and confirms the folder: no event
    await s.orch.new_session()
    await s.until(lambda e: getattr(e, "session_id", None) == NEXT)
    await s.close()
    await _finish(recorded)
    assert sorted(sessions(state)) == sorted([(FIRST, "agy"), (NEXT, "agy")])

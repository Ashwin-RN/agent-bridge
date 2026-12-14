"""abc's work record read back on agy (part A2): `abc recall` from agy's shell, carrying a conversation on to and from
agy, the line the first time the record goes to another provider (on agy the model decides the provider), and the
standing line agy is given at a session's start.

agy runs on its own route (`AgyOrchestrator`) played by `tests/rpc_standin.py` from the recordings of real agy 1.5.30
that `test_chat_agy_record.py` uses, or as the scripted orchestrator where only what abc does with it counts. Claude
Code and Codex are scripted too. `abc recall` runs as its own process, as a model's shell runs it. No real CLI
starts.
"""

from __future__ import annotations

import copy
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from test_chat_agy import _clean_env
from test_chat_agy_record import (MESSAGE, S1, S2, _moved_session, conversations, play, project, reads_no_env,
                                  recording, sessions, state)
from test_chat_app import SIZE, started, wait_until
from test_chat_codex import STANDIN
from test_chat_fresh_start import DECIDED, QUESTION, notices, seed_record, settle_record
from test_chat_record import claude_turn, ready
from test_chat_record_cli import run

from agent_bridge.chat import carry, cli, handover, record, record_cli
from agent_bridge.chat.agy import AgyOrchestrator
from agent_bridge.chat.app import ChatApp
from agent_bridge.chat.contract import Activity, SessionOptions, TaskUpdated, TurnEnded, TurnStarted
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.stream_events import StreamEvent

_ = (state, project)  # the fixtures, used by name
S3 = "33333333-3333-4333-8333-333333333333"  # the session a conversation is carried on into
ASK = "Go on with it."
TOKEN = "tok-5f1e2d3c4b5a69788796a5b4c3d2e1f0"  # not a real key: stands for one in the caller's environment
ID_VAR = {"claude": "CLAUDE_CODE_SESSION_ID", "codex": "CODEX_THREAD_ID", "agy": "ANTIGRAVITY_CONVERSATION_ID"}
MODEL = {"claude": "claude-haiku-5-5", "codex": "gpt-6-luna", "agy": "gemini-4-neon"}
# A stand-in for agy that writes down the environment it was started in, then plays `rpc_standin.py`: the names of
# its variables, and the values of only the few the test reads (`PATH`, abc's and the bridge's own, and the variables
# `abc recall` takes a session or job from). A key or token in the caller's environment is never written out.
DUMPS_ITS_ENV = r'''
import json, os, runpy, sys
dump, standin, *rest = sys.argv[1:]
kept = {"PATH", "CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID", "ANTIGRAVITY_CONVERSATION_ID"}
values = {name: value for name, value in os.environ.items()
          if name.upper() in kept or name.upper().startswith(("ABC_", "AGENT_BRIDGE_"))}
with open(dump, "w", encoding="utf-8") as fh:
    json.dump({"names": sorted(os.environ), "values": values}, fh)
sys.argv = [standin, *rest]
runpy.run_path(standin, run_name="__main__")
'''


@pytest.fixture(autouse=True)
def _no_neon_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """A bridge job on neon with no model runs on the bridge's default: no test here depends on the caller's own."""
    monkeypatch.delenv("AGENT_BRIDGE_NEON_MODEL", raising=False)


def _target(route: str, session: str, project: Path, model: str | None = None) -> ScriptedOrchestrator:
    """The route a conversation is carried on to: ready at `model`, one turn that replies `done`."""
    return ScriptedOrchestrator(ready(session, project, route, model or MODEL[route]),
                                [[TurnStarted("t1"), Activity(StreamEvent("message", text="done")), TurnEnded("t1")]])


def _carry(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], orch: ScriptedOrchestrator,
           route: str, given: str | None, *more: str) -> tuple[int, str]:
    """`abc -p ASK --orchestrator ROUTE --carry-on [ID]`: the exit code and stderr."""
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (orch, None))
    capsys.readouterr()
    code = cli.main(["-p", ASK, "--orchestrator", route, *more, "--carry-on", *([given] if given else [])])
    return code, capsys.readouterr().err


def _route_of(state: Path, session: str) -> str | None:
    with sqlite3.connect(record.db_path(state)) as conn:
        got = conn.execute("SELECT route FROM sessions WHERE session_id = ?", (session,)).fetchone()
    return got[0] if got else None


def _received(log: Path, method: str) -> list[dict[str, Any]]:
    """What the stand-in was sent as `method`, in order."""
    got = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    return [rec["msg"] for rec in got if rec.get("k") == "recv" and rec["msg"].get("method") == method]


# --- abc recall from agy's shell -------------------------------------------------------------------------------------


def test_abc_recall_from_agys_shell_answers_from_the_sessions_conversation(
        state: Path, project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """agy gives its shell `ANTIGRAVITY_CONVERSATION_ID`, the session's own id (seen on agy 1.5.30)."""
    assert play(monkeypatch, tmp_path, reads_no_env(project))[0] == 0
    got = run(state, "recall", "findstr 5521", env={"ANTIGRAVITY_CONVERSATION_ID": S2})
    assert got.returncode == 0, got.stdout + got.stderr
    first = got.stdout.splitlines()[0]
    assert "searched: findstr /s /n 5521 *" in first and "(from: tool, agy/gemini-4-carbon, " in first
    assert got.stdout.splitlines()[-1] == record_cli.EVIDENCE


def test_agy_is_started_with_the_launchers_first_on_its_path_and_they_run_recall_from_its_shell(
        state: Path, project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`record_reads` without the `.env` read, played by a stand-in that writes down the environment agy's process was
    started in; `abc recall` then runs from cmd in that environment, with the session's id agy gives its shell."""
    folder = tmp_path / "agy"
    folder.mkdir()
    fixture, log, dump, wrapper = (folder / name for name in ("fixture.jsonl", "standin.log", "env.json", "agy.py"))
    fixture.write_text("".join(json.dumps(s, ensure_ascii=False) + "\n" for s in reads_no_env(project)),
                       encoding="utf-8")
    wrapper.write_text(DUMPS_ITS_ENV, encoding="utf-8")
    monkeypatch.setenv("ABCTEST_SERVICE_TOKEN", TOKEN)  # a key in the caller's environment, as a real one would be
    for name in record_cli.SESSION_ENV:  # abc's own start takes a caller's session id out before agy is made
        monkeypatch.delenv(name, raising=False)
    orch = AgyOrchestrator(command=[sys.executable, str(wrapper), str(dump), str(STANDIN), str(fixture), str(log)],
                           agy_bin=str(tmp_path / "missing-agy.exe"),
                           base_env={**_clean_env(), "AGENT_BRIDGE_STATE_DIR": str(state)})
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (orch, None))
    assert cli.main(["--orchestrator", "agy", "-p", "--model", "gemini-4-carbon", "--effort", "low", MESSAGE]) == 0
    assert TOKEN not in dump.read_text(encoding="utf-8")  # its name only: a key is never written out
    dumped = json.loads(dump.read_text(encoding="utf-8"))
    assert "ABCTEST_SERVICE_TOKEN" in dumped["names"]
    started_in = dumped["values"]
    assert set(started_in) <= set(dumped["names"])
    [key] = [name for name in started_in if name.upper() == "PATH"]
    assert started_in[key].split(os.pathsep)[0] == str((state / record_cli.BIN).resolve())
    assert started_in.get(record_cli.SHARE_ENV) == "on"
    # cmd in agy's environment: what agy's process had of the variables the test reads, the rest as the test's own
    agys = {**{name: value for name, value in _clean_env().items() if name.upper() != "PATH"}, **started_in}
    via_cmd = subprocess.run(["cmd", "/c", "abc", "recall", "findstr 5521"], capture_output=True, text=True,
                             encoding="utf-8", errors="replace", timeout=60, stdin=subprocess.DEVNULL, cwd=project,
                             env={**agys, "ANTIGRAVITY_CONVERSATION_ID": S2})
    assert via_cmd.returncode == 0, via_cmd.stdout + via_cmd.stderr
    assert "searched: findstr /s /n 5521 *" in via_cmd.stdout


@pytest.mark.parametrize("case", ["read a secrets file", "handed work to a sub-agent",
                                  "a later turn of a session that handed work off"])
def test_abc_recall_on_agy_gives_only_what_the_record_kept_of_a_cut_turn(
        case: str, state: Path, project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`record_reads` as recorded (agy read `.env`, searched with `findstr`, ran `cmd /c exit 3`, replied `done`),
    `record_delegated` (a sub-agent, a timer, a workflow, then the reply) and `record_moved` (that session reopened, its
    history showing the sub-agent and the workflow, then a turn that used no tool and replied with a list of agy's
    tools): each turn kept only the owner's message (part A1), and that is all recall finds of it."""
    if case == "read a secrets file":
        assert play(monkeypatch, tmp_path, recording("record_reads", project))[0] == 0
        session, gone = S2, ["5521 deep notes findstr", "cmd exit"]
    elif case == "handed work to a sub-agent":
        assert play(monkeypatch, tmp_path, recording("record_delegated", project))[0] == 0
        session, gone = S1, ["5521 deep notes findstr", "waiting search directory listing finish"]
    else:
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        monkeypatch.chdir(elsewhere)
        assert play(monkeypatch, tmp_path, recording("record_moved", project), "--resume", S1)[0] == 0
        session, gone = S1, ["manage task subagent workflow swarm", "5521 deep notes"]
    shell = {"ANTIGRAVITY_CONVERSATION_ID": session}
    for question in gone:
        searched = run(state, "recall", question, env=shell)
        assert searched.returncode == 0
        assert searched.stdout.splitlines() == [record_cli.NOTHING, record_cli.NOTHING_MORE], question
    asked = run(state, "recall", MESSAGE, env=shell)
    lines = asked.stdout.splitlines()
    assert asked.returncode == 0 and lines[-1] == record_cli.EVIDENCE
    assert lines[:-1] and all(line.startswith("[owner #") for line in lines[:-1]), lines
    # every entry recall gives by its number: the reply (`done` is no word a search takes) and the command are not there
    given = []
    for number in range(1, 9):
        out: list[str] = []
        if record_cli.recall_main(["--id", str(number)], env=shell, out=out.append) == 0:
            given.append(out[0].split(" #", 1)[0])
    assert given == ["[owner"]
    assert "not-a-real-token" not in asked.stdout


def test_abc_started_from_agys_shell_takes_agys_session_id_out_of_its_environment(
        monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """The agent abc starts would hand it on to its own shell, where recall would read two ids that disagree."""
    monkeypatch.setenv("ANTIGRAVITY_CONVERSATION_ID", S3)
    with pytest.raises(SystemExit):  # a start that gets past the recall and record commands, and ends at the parser
        cli.main(["--output-format", "json", "hello"])
    capsys.readouterr()
    assert "ANTIGRAVITY_CONVERSATION_ID" not in os.environ


# --- carrying a conversation on, to and from agy ----------------------------------------------------------------------


@pytest.mark.parametrize("given", ["id", "none"])
@pytest.mark.parametrize("to", ["claude", "codex", "agy"])
def test_an_agy_conversation_is_carried_on_and_its_record_read_from_the_new_session(
        to: str, given: str, state: Path, project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    assert play(monkeypatch, tmp_path, reads_no_env(project))[0] == 0
    [conv] = [c["id"] for c in conversations(state)]
    orch = _target(to, S3, project)
    code, err = _carry(monkeypatch, capsys, orch, to, conv if given == "id" else None)
    assert code == 0, err
    [sent] = [call.args[0] for call in orch.called("send")]
    assert sent.startswith(carry.HEAD) and sent.endswith(f"\n\n{handover.OWNER_MARK}\n{ASK}")
    assert MESSAGE in sent
    assert f"abc: Carrying on conversation {conv} (last on agy, gemini-4-carbon)" in err
    crossed = {"claude": "Anthropic", "codex": "OpenAI", "agy": None}[to]
    assert [line for line in err.splitlines() if "another provider" in line] == (
        ["abc: " + carry.CROSS.format(provider=crossed)] if crossed else [])
    settle_record(state)
    assert _route_of(state, S3) == to and S3 in dict(sessions(state))
    got = run(state, "recall", "findstr 5521", env={ID_VAR[to]: S3})
    assert got.returncode == 0 and "searched: findstr /s /n 5521 *" in got.stdout, got.stdout + got.stderr


@pytest.mark.parametrize("given", ["id", "none"])
@pytest.mark.parametrize("before", ["claude", "codex"])
def test_a_conversation_is_carried_on_to_agy_and_read_from_agys_shell(
        before: str, given: str, state: Path, project: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    conv = seed_record(state, project, route=before)
    orch = _target("agy", S3, project)
    code, err = _carry(monkeypatch, capsys, orch, "agy", conv if given == "id" else None)
    assert code == 0, err
    [sent] = [call.args[0] for call in orch.called("send")]
    assert sent.startswith(carry.HEAD) and DECIDED in sent
    assert "abc: " + carry.CROSS.format(provider="Google") in err
    settle_record(state)
    assert _route_of(state, S3) == "agy"
    got = run(state, "recall", QUESTION, env={"ANTIGRAVITY_CONVERSATION_ID": S3})
    assert got.returncode == 0 and "retry limit of five" in got.stdout, got.stdout + got.stderr


@pytest.mark.parametrize(("before", "to", "model", "crossed"), [
    ("codex", "agy", "claude-opus-high", "Google and Anthropic"),  # agy, on another maker's model
    ("claude", "agy", "claude-opus-high", "Google"),  # Anthropic has it already: only Google is new
    ("agy", "claude", None, None),  # the agy session ran Claude Haiku: Anthropic has it already
    ("agy", "codex", None, "OpenAI"),
], ids=["codex to agy on Claude", "claude to agy on Claude", "agy on Claude to claude", "agy on Claude to codex"])
def test_on_agy_the_model_decides_which_provider_a_carry_on_goes_to(
        before: str, to: str, model: str | None, crossed: str | None, state: Path, project: Path,
        monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """A session's model in the record (`seed_record` writes Claude Haiku), and on agy the model it runs at."""
    conv = seed_record(state, project, route=before)
    code, err = _carry(monkeypatch, capsys, _target(to, S3, project, model), to, conv)
    assert code == 0, err
    assert [line for line in err.splitlines() if "another provider" in line] == (
        ["abc: " + carry.CROSS.format(provider=crossed)] if crossed else [])


async def test_the_window_carrying_a_conversation_on_to_agy_with_no_model_named_counts_agys_model_as_new(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The window says its lines at the start, before agy has said which model it runs."""
    conv = seed_record(state, project, route="claude")
    orch = _target("agy", S3, project)
    made: list[Any] = []
    monkeypatch.setattr(cli, "textual_available", lambda: True)
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (orch, None))
    monkeypatch.setattr(cli, "saved_start", lambda *a, **k: {})  # no saved model
    monkeypatch.setattr("agent_bridge.chat.app.ChatApp.run", lambda self, *a, **k: made.append(self))
    cli.main(["--orchestrator", "agy", "--carry-on", conv])
    [app] = made
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        assert carry.CROSS.format(provider=f"Google and {record.UNKNOWN_MAKER}") in notices(app)


# --- the record given to a bridge job on another provider -------------------------------------------------------------


def _job(call: str, job: str, backend: str, model: str | None = None, state: str = "started") -> TaskUpdated:
    return TaskUpdated(call, state, kind="bridge", job_id=job, backend=backend, model=model, label="agent-bridge/run")


def _jobs(*jobs: tuple[str, str, str, str | None]) -> list[TaskUpdated]:
    """Each job started, then each finished: print mode waits for a task that never ends."""
    return [_job(*job) for job in jobs] + [_job(*job, state="finished") for job in jobs]


def _shared_lines(err: str) -> list[str]:
    return [line for line in err.splitlines() if "record goes to another provider" in line]


def test_print_mode_says_once_per_provider_when_a_bridge_job_is_first_given_the_record(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """A Claude Code session starts five jobs: two on Gemini (the bridge's default on neon), one on Claude Code, one on
    agy at a Claude model, one on Codex."""
    jobs = _jobs(("c1", "neon-00000001", "neon", None), ("c2", "neon-00000002", "neon", "neon-low"),
                 ("c3", "claude-00000003", "claude", None), ("c4", "neon-00000004", "neon", "claude-opus-high"),
                 ("c5", "codex-00000005", "codex", None))
    orch = ScriptedOrchestrator(ready(S1, project), [claude_turn(project, *jobs)])
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (orch, None))
    capsys.readouterr()
    assert cli.main(["-p", "Hand the review out."]) == 0
    err = capsys.readouterr().err
    assert _shared_lines(err) == [
        "abc: " + record.SHARED.format(who=record.SHARED_JOB.format(job="neon-00000001", route="neon"),
                                       provider="Google"),
        "abc: " + record.SHARED.format(who=record.SHARED_JOB.format(job="codex-00000005", route="codex"),
                                       provider="OpenAI")]


def test_on_agy_the_model_a_job_names_decides_the_provider_it_names(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """A Claude Code session starts a job on neon at a GPT model: it goes to OpenAI as well as Google. The backend
    alone, at the bridge's default model, would say Google only."""
    jobs = _jobs(("c1", "neon-00000001", "neon", "gpt-oss"))
    orch = ScriptedOrchestrator(ready(S1, project), [claude_turn(project, *jobs)])
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (orch, None))
    capsys.readouterr()
    assert cli.main(["-p", "Hand the review out."]) == 0
    assert _shared_lines(capsys.readouterr().err) == [
        "abc: " + record.SHARED.format(who=record.SHARED_JOB.format(job="neon-00000001", route="neon"),
                                       provider="Google and OpenAI")]


def test_with_sharing_off_no_job_is_given_the_record_and_no_line_is_said(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    jobs = _jobs(("c1", "neon-00000001", "neon", None), ("c2", "codex-00000002", "codex", None))
    orch = ScriptedOrchestrator(ready(S1, project), [claude_turn(project, *jobs)])
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (orch, None))
    capsys.readouterr()
    assert cli.main(["-p", "Hand the review out.", "--record-share", "off"]) == 0
    assert _shared_lines(capsys.readouterr().err) == []
    settle_record(state)
    assert [session for session, _ in sessions(state)] == [S1]


def test_a_provider_the_record_shows_an_earlier_job_was_on_is_not_said_again(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """An earlier run of the conversation filed a Codex job; the session reopened starts another, and one on neon."""
    conv = seed_record(state, project, S1, route="claude")
    assert record.join_conversation(state, "codex-0000000a", conv, route="codex", parent=S1)
    jobs = _jobs(("c1", "codex-0000000b", "codex", None), ("c2", "neon-0000000c", "neon", None))
    orch = ScriptedOrchestrator(ready(S1, project), [claude_turn(project, *jobs)])
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (orch, None))
    capsys.readouterr()
    assert cli.main(["-r", S1, "-p", "Hand the review out."]) == 0
    assert _shared_lines(capsys.readouterr().err) == [
        "abc: " + record.SHARED.format(who=record.SHARED_JOB.format(job="neon-0000000c", route="neon"),
                                       provider="Google")]


async def test_the_window_says_when_a_bridge_job_is_first_given_the_record_on_another_provider(
        state: Path, project: Path) -> None:
    seed_record(state, project, route="codex")
    orch = ScriptedOrchestrator(ready(S1, project, "codex"), [])
    options = SessionOptions(cwd=str(project), resume=S1)
    app = ChatApp(orch, options, tick=0.02)
    app.record = record.SessionRecord.open(state, route="codex", options=options)
    line = record.SHARED.format(who=record.SHARED_JOB.format(job="neon-0ae36c54", route="neon"), provider="Google")
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        orch.push(_job("call-1", "neon-0ae36c54", "neon"))
        await wait_until(pilot, lambda: line in notices(app))
    settle_record(state)


# --- the standing line on agy -----------------------------------------------------------------------------------------


@pytest.mark.parametrize("case", ["new", "reopened", "not shared"])
def test_agy_is_given_the_standing_line_at_the_start_of_a_new_and_a_reopened_session(
        case: str, state: Path, project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    """`_meta.antigravity.systemPrompt.append` on `session/new` and `session/load`: real agy 1.5.30 took it on both,
    and on neither `initialize` nor `session/prompt`. With `--verbose`, where print mode would show the line saying
    agy takes none, it is not there."""
    capsys.readouterr()
    if case == "reopened":
        code, log = play(monkeypatch, tmp_path, _moved_session(project), "--resume", S1, "--verbose")
    else:
        code, log = play(monkeypatch, tmp_path, reads_no_env(project), "--verbose",
                         *(["--record-share", "off"] if case == "not shared" else []))
    assert code == 0
    method = "session/load" if case == "reopened" else "session/new"
    [opened] = _received(log, method)
    want = {"antigravity": {"systemPrompt": {"append": record_cli.AGY_STANDING_LINE}}}
    assert opened["params"].get("_meta") == (None if case == "not shared" else want)
    assert not [msg for name in ("initialize", "session/prompt") for msg in _received(log, name)
                if "_meta" in msg.get("params", {})]
    assert agy_note() not in capsys.readouterr().err


def agy_note() -> str:
    from agent_bridge.chat.agy import NO_STANDING_LINE

    return NO_STANDING_LINE


def test_an_agy_that_does_not_offer_more_instructions_is_sent_none_and_the_owner_is_told(
        state: Path, project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    """`record_reads` with `_meta` taken out of agy's `initialize` reply. As on Codex when the owner's instructions
    cannot be read, the line is a notice: print mode writes it with `--verbose`."""
    steps = copy.deepcopy(reads_no_env(project))
    for step in steps:
        result = step.get("msg", {}).get("result") if step.get("dir") == "in" else None
        if isinstance(result, dict) and isinstance(result.get("agentCapabilities"), dict):
            result["agentCapabilities"].pop("_meta", None)
    capsys.readouterr()
    code, log = play(monkeypatch, tmp_path, steps, "--verbose")  # print mode shows agy's notices with --verbose
    assert code == 0
    [opened] = _received(log, "session/new")
    assert "_meta" not in opened["params"]
    assert capsys.readouterr().err.count(agy_note()) == 1

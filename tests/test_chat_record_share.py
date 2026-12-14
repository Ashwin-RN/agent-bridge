"""The work record shared with sub-agents (`record_share`): a Codex sub-agent's thread and a bridge job are filed
under the conversation, so `abc recall` run there answers from it and from no other; Claude Code's own sub-agents are
told how by abc's `SubagentStart` hook. Off, no sub-agent is told and a sub-agent's recall gets nothing. Every CLI is
a stand-in: the part 3 stand-in script on the real Claude route, the scripted orchestrator for the windows.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from test_chat_app import SIZE, started, wait_until
from test_chat_fresh_start import ASK, QUESTION, S1, S2, StandIn, project, seed_record, settle_record, state

from agent_bridge.chat import cli, record, record_cli
from agent_bridge.chat.app import ChatApp
from agent_bridge.chat.contract import Capabilities, SessionOptions, SessionReady, TaskUpdated
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.chat.settings import CLAUDE_ALL

_ = (state, project)  # the fixtures, used by name
CHILD = "55555555-5555-4555-8555-555555555555"  # a Codex sub-agent's thread
JOB = "neon-0ae36c54"  # a bridge job's id, in the shape the bridge makes (`jobs.py`)
JOBS_OWN = "77777777-7777-4777-8777-777777777777"  # the session the job's own CLI gives its shell


def _recall(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], **env: str) -> tuple[int, str]:
    for name in ("CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID", record_cli.JOB_ENV, record_cli.SHARE_ENV):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    capsys.readouterr()
    code = cli.main(["recall", QUESTION])
    return code, capsys.readouterr().out


def _filed(state: Path) -> dict[str, str | None]:
    import sqlite3

    with sqlite3.connect(record.db_path(state)) as conn:
        return dict(conn.execute("SELECT session_id, parent_session FROM sessions").fetchall())


async def _window_with_task(state: Path, project: Path, route: str, task: TaskUpdated, *, share: bool) -> None:
    """A window on `route` whose agent starts `task`, with the record shared or not; the record settled after."""
    ready = SessionReady(session_id=S1, model="m", effort="low", mode="default", cwd=str(project),
                         capabilities=Capabilities(), orchestrator=route)
    orch = ScriptedOrchestrator(ready, [])
    options = SessionOptions(cwd=str(project), resume=S1, record_share=share)
    app = ChatApp(orch, options, tick=0.02)
    app.record = record.SessionRecord.open(state, route=route, options=options)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        orch.push(task)
        await wait_until(pilot, lambda: task.task_id in app.tasks)
    settle_record(state)


# --- a Codex sub-agent ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("share", [True, False])
async def test_a_codex_sub_agent_recalls_its_parents_conversation_only_when_shared(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
        share: bool) -> None:
    seed_record(state, project, route="codex")
    await _window_with_task(state, project, "codex", TaskUpdated(CHILD, "started", kind="agent", name="explorer"),
                            share=share)
    assert (_filed(state).get(CHILD) == S1) == share  # filed under the parent, as a sub-agent, only when shared
    code, out = _recall(monkeypatch, capsys, CODEX_THREAD_ID=CHILD)
    if share:
        assert code == 0 and "retry limit of five" in out
    else:
        assert code == 1 and out.strip() == record_cli.NO_RECORD


# --- a bridge job --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("route", ["claude", "codex"])
async def test_a_bridge_job_recalls_the_conversation_that_started_it(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
        route: str) -> None:
    seed_record(state, project, route=route)
    job = TaskUpdated("call-1", "started", kind="bridge", job_id=JOB, backend="neon", label="agent-bridge/run")
    await _window_with_task(state, project, route, job, share=True)
    assert _filed(state).get(JOB) == S1
    # the job's own CLI gives its shell a session id abc never saw; the bridge gives it the job id
    for own in ("CODEX_THREAD_ID", "CLAUDE_CODE_SESSION_ID"):
        code, out = _recall(monkeypatch, capsys, **{record_cli.JOB_ENV: JOB, own: JOBS_OWN})
        assert code == 0 and "retry limit of five" in out


async def test_a_bridge_job_gets_nothing_when_the_record_is_not_shared(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    seed_record(state, project)
    job = TaskUpdated("call-1", "started", kind="bridge", job_id=JOB, backend="neon", label="agent-bridge/run")
    await _window_with_task(state, project, "claude", job, share=False)
    assert JOB not in _filed(state)
    code, out = _recall(monkeypatch, capsys, **{record_cli.JOB_ENV: JOB, "CODEX_THREAD_ID": JOBS_OWN})
    assert code == 1 and out.strip() == record_cli.NO_RECORD


@pytest.mark.parametrize("case", ["unknown job", "job of another conversation", "shared before, off now"])
async def test_recall_from_a_sub_agent_fails_closed(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
        case: str) -> None:
    seed_record(state, project)
    seed_record(state, project, S2)  # another conversation, its own session
    job = TaskUpdated("call-1", "started", kind="bridge", job_id=JOB, backend="neon", label="agent-bridge/run")
    await _window_with_task(state, project, "claude", job, share=True)
    env = {"unknown job": {record_cli.JOB_ENV: "88888888-8888-4888-8888-888888888888", "CODEX_THREAD_ID": JOBS_OWN},
           "job of another conversation": {record_cli.JOB_ENV: JOB, "CLAUDE_CODE_SESSION_ID": S2},
           "shared before, off now": {record_cli.JOB_ENV: JOB, record_cli.SHARE_ENV: "off"}}[case]
    code, out = _recall(monkeypatch, capsys, **env)
    assert code == 1 and out.strip() == record_cli.NO_RECORD


# --- Claude Code's own sub-agents ------------------------------------------------------------------------------------


def _hook_answers(stand_in: StandIn) -> list[dict[str, Any]]:
    return [line["response"] for line in stand_in.written() if line.get("type") == "control_response"]


def _initialize(stand_in: StandIn) -> dict[str, Any]:
    [init] = [line["request"] for line in stand_in.written()
              if line.get("type") == "control_request" and line["request"].get("subtype") == "initialize"]
    return init


@pytest.mark.parametrize(("saved", "argv", "share"), [
    (None, [], True),
    ({"record_share": "off"}, [], False),
    ({"record_share": "off"}, ["--record-share", "on"], True),
    (None, ["--record-share", "off"], False),
    (None, ["--record", "off"], False),  # no record, nothing shared
])
def test_claude_codes_own_sub_agents_are_told_how_to_recall_only_when_shared(
        state: Path, project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str], saved: dict[str, str] | None, argv: list[str], share: bool) -> None:
    seed_record(state, project)
    if saved is not None:
        (state / "chat").mkdir(exist_ok=True)
        (state / "chat" / "config.json").write_text(json.dumps(saved), encoding="utf-8")
    stand_in = StandIn(tmp_path, subagent=True)
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (stand_in.orchestrator(), None))
    # every part of Claude Code's own start kept (`--claude-with all`): no adviser note, so the record's line alone
    assert cli.main(["-p", "-r", S1, "--claude-with", CLAUDE_ALL, *argv, ASK]) == 0
    hooks = _initialize(stand_in).get("hooks") or {}
    told = [answer["response"]["hookSpecificOutput"]["additionalContext"] for answer in _hook_answers(stand_in)
            if "hookSpecificOutput" in answer.get("response", {})]
    if share:
        assert "SubagentStart" in hooks
        assert told == [record_cli.SUBAGENT_LINE]
        assert stand_in.shares() == ["on"]
    else:
        assert "SubagentStart" not in hooks and told == []
        assert stand_in.shares() == (["off"] if argv != ["--record", "off"] else [None])


def test_with_the_small_start_a_claude_sub_agent_gets_the_adviser_note_and_the_record_line(
        state: Path, project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_bridge.chat.claude import SUBAGENT_NOTE

    seed_record(state, project)
    stand_in = StandIn(tmp_path, subagent=True)
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (stand_in.orchestrator(), None))
    assert cli.main(["-p", "-r", S1, ASK]) == 0
    told = [answer["response"]["hookSpecificOutput"]["additionalContext"] for answer in _hook_answers(stand_in)
            if "hookSpecificOutput" in answer.get("response", {})]
    assert told == [f"{SUBAGENT_NOTE}\n\n{record_cli.SUBAGENT_LINE}"]


async def test_a_bridge_job_recorded_from_claude_code_is_filed_by_the_job_id_its_adapter_reads(
        state: Path, project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    """The landed `late` replay of Claude Code starting a real bridge job, through the Claude route's own adapter."""
    from test_chat_claude import Session, _ready as claude_ready

    from agent_bridge.chat.contract import ApprovalRequested, TurnEnded

    s = Session(tmp_path, "late")
    ready = await claude_ready(s)
    options = SessionOptions(cwd=str(project))
    work = record.SessionRecord.open(state, route="claude", options=options)
    assert work is not None
    work.event(ready)
    work.owner("Start a bridge job.")
    await s.orch.send("Start a bridge job.")
    run = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    await s.orch.answer(run.request_id, "allow")
    await s.until(lambda e: isinstance(e, TurnEnded))
    for event in s.events:
        if not isinstance(event, type(ready)):
            work.event(event)
    await s.close()
    settle_record(state)
    jobs = [e.job_id for e in s.events if isinstance(e, TaskUpdated) and e.job_id]
    assert jobs and _filed(state).get(jobs[0]) == ready.session_id
    code, out = _recall(monkeypatch, capsys, **{record_cli.JOB_ENV: jobs[0], "CLAUDE_CODE_SESSION_ID": JOBS_OWN})
    assert code == 0 and record_cli.NO_RECORD not in out


@pytest.mark.parametrize("how", ["handed off", "saved off"])
async def test_a_sub_agent_filed_while_shared_gets_nothing_once_sharing_is_off(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
        how: str) -> None:
    seed_record(state, project, route="codex")
    await _window_with_task(state, project, "codex", TaskUpdated(CHILD, "started", kind="agent", name="explorer"),
                            share=True)
    assert _recall(monkeypatch, capsys, CODEX_THREAD_ID=CHILD)[0] == 0  # shared: it answers
    env = {"CODEX_THREAD_ID": CHILD}
    if how == "handed off":  # as abc hands it to the agent it starts with `--record-share off`
        env[record_cli.SHARE_ENV] = "off"
    else:  # no value handed: the settings file's
        (state / "chat").mkdir(exist_ok=True)
        (state / "chat" / "config.json").write_text(json.dumps({"record_share": "off"}), encoding="utf-8")
    code, out = _recall(monkeypatch, capsys, **env)
    assert code == 1 and out.strip() == record_cli.NO_RECORD
    code, _out = _recall(monkeypatch, capsys, CODEX_THREAD_ID=S1, **({record_cli.SHARE_ENV: "off"}
                                                                  if how == "handed off" else {}))
    assert code == 0  # the conversation's own session still reads it


def test_a_sub_agents_work_is_kept_as_its_own_with_the_route_and_model_its_task_names(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from test_chat_app import act

    from agent_bridge.chat.contract import TaskAnswer, TurnEnded, TurnStarted

    ready = SessionReady(session_id=S1, model="gpt-6-luna", effort="low", mode="default", cwd=str(project),
                         capabilities=Capabilities(), orchestrator="codex")
    turn = [TurnStarted("t1"),
            TaskUpdated(CHILD, "started", kind="agent", backend="codex", model="gpt-6-luna-mini", name="checker",
                        activity=True),
            TaskAnswer(CHILD, "The bucket lives in eu-west-2.", name="checker"),
            TaskUpdated(CHILD, "finished", kind="agent", backend="codex", name="checker", activity=True),
            act("message", text="Done."), TurnEnded("t1")]
    orch = ScriptedOrchestrator(ready, [turn])
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (orch, None))
    assert cli.main(["--orchestrator", "codex", "-p", ASK]) == 0
    settle_record(state)
    import sqlite3

    with sqlite3.connect(record.db_path(state)) as conn:
        got = conn.execute("SELECT source, source_name, route, model FROM entries WHERE kind = 'reply' "
                           "ORDER BY id").fetchall()
    assert ("sub-agent", "checker", "codex", "gpt-6-luna-mini") in got
    assert ("model", None, "codex", "gpt-6-luna") in got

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
from test_chat_fresh_start import ASK, QUESTION, S1, StandIn, project, seed_record, settle_record, state

from agent_bridge.chat import cli, record, record_cli
from agent_bridge.chat.contract import Capabilities, SessionOptions, SessionReady, TaskUpdated
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.chat.settings import CLAUDE_ALL

CHILD = "55555555-5555-4555-8555-555555555555"  # a Codex sub-agent's thread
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


def test_a_sub_agents_work_is_kept_as_its_own_with_the_route_and_model_its_task_names(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from headless import act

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

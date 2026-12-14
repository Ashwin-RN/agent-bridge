"""A bridge job the bridge moved to a model of another maker than the one asked for (L-270).

The bridge can run a job on another model than its run asked for: agy's resolver falls back across agy's shared pool,
from a Claude model to a GPT model or back, when the run allows it. abc reads the model the job really runs on from
what the bridge reports, beside the model asked for: the job's task row keeps showing the model asked for, and the
record files the job at the model it runs on, so the line (`record.SHARED`) names that model's maker.

No real CLI starts. The Codex route plays its recordings (`test_chat_codex_jobs.py`) and the Claude route the `late`
recording (`test_chat_claude.py`), each with the bridge's reports changed to a job moved across agy's pool. A job's
stream log, where one is read, is written here with the bridge's own writer into a state folder under `tmp_path`. The
record takes the events the route sent, as the window passes them on.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest
from test_chat_agy_recall_review import _no_neon_default
from test_chat_agy_record import project, state
from test_chat_claude import Session as ClaudeSession
from test_chat_claude import _of
from test_chat_claude import _ready as claude_ready
from test_chat_claude import _steps as claude_steps
from test_chat_codex import _at, _choose, _method, _turn_answering
from test_chat_codex import _steps as codex_steps
from test_chat_codex_jobs import (IDLE_JOB, PROMPT_MANY, PROMPT_ONE, SCOUT_ONE_JOB, _in_turn, _is_task, _job2, _result,
                                  _run, _tasks, claude_init, write_log)
from test_chat_codex_jobs import Session as CodexSession

from agent_bridge.backends.registry import get_adapter_optional
from agent_bridge.chat import record
from agent_bridge.chat.contract import ApprovalRequested, SessionOptions, SessionReady, TaskUpdated, TurnEnded
from agent_bridge.status_text import SEP
from agent_bridge.stream_log import StreamLog, stream_path, utc_now_iso

_ = (state, project, _no_neon_default)  # the fixtures, used by name

# On Codex the run asks agy for a GPT model and the job is moved to a Claude one: the conversation is on OpenAI already.
ASKED, MOVED = "gpt-oss", "claude-opus-high"
# On Claude Code the other way round: the conversation is on Anthropic already.
CLAUDE_ASKED, CLAUDE_MOVED = "claude-opus-high", "gpt-oss-120b"


def _line(job: str, provider: str) -> str:
    return record.SHARED.format(who=record.SHARED_JOB.format(job=job, route="neon"), provider=provider)


def _record(state: Path, project: Path, route: str, events: list[Any]) -> record.SessionRecord:
    """A work record of a session on `route` that took `events`, each written."""
    work = record.SessionRecord(state, route=route, options=SessionOptions(cwd=str(project)))
    for event in events:
        work.event(event)
    assert work.writer.flush(5)
    return work


def _row(state: Path, job: str) -> tuple[str | None, str | None] | None:
    """The route and model on the job's row of the record."""
    conn = record.open_ro(state)
    assert conn is not None
    try:
        return conn.execute("SELECT route, model FROM sessions WHERE session_id = ?", (job,)).fetchone()
    finally:
        conn.close()


# --- the Codex route ------------------------------------------------------------------------------------------------


def _on_agy(steps: list[dict[str, Any]], label: str, model: str) -> dict[str, Any]:
    """The run call `label` asks agy (`neon`) for `model`, and its result names the same: the result's object."""
    for method in ("item/started", "item/completed"):
        steps[_run(steps, method, label)]["msg"]["params"]["item"]["arguments"].update(backend="neon", model=model)
    report = _result(steps[_run(steps, "item/completed", label)])["structuredContent"]
    report.update(backend="neon", model=model)
    return report


def _agy_log(bridge: Path, job: str, *, label: str = "scout-idle", prompt: str = PROMPT_MANY) -> StreamLog:
    """The job's stream log as the bridge starts it for an agy job: its header."""
    log = StreamLog(stream_path(bridge, job))
    log.start({"job_id": job, "backend": "neon", "cli": "agy", "model": ASKED, "effort": "low", "mode": "read_only",
               "cwd": "C:\\work\\project", "label": label, "parent_run": None, "session_id": None,
               "started_at": utc_now_iso(), "prompt": prompt})
    return log


def _agy_init(model: str) -> str:
    """agy's first stdout line, naming the model it runs."""
    return json.dumps({"event": "init", "conversation_id": "c-1", "init": {"model": model}})


async def test_codex_a_waited_runs_result_names_the_model_the_job_was_moved_to(
        state: Path, project: Path, tmp_path: Path) -> None:
    """The run's result says the job ran on a Claude model: the job is filed at it, so the line names Anthropic."""
    steps = codex_steps("bridge_run")
    _on_agy(steps, "scout-appserver", ASKED).update(model=MOVED, model_source="observed", requested_model=ASKED)
    s = CodexSession(tmp_path / "codex", steps)
    ready = await s.ready()
    events = await _turn_answering(s, "go", _choose("allow", "allow"))
    await s.close()
    tasks = _tasks(events)
    assert [t.state for t in tasks] == ["started", "finished"]
    assert {t.model for t in tasks} == {ASKED}  # the task's row shows the model asked for, as before
    job = tasks[-1].job_id
    assert job
    work = _record(state, project, "codex", [ready, *events])
    assert work.take_lines() == [_line(job, "Google and Anthropic")]
    assert _row(state, job) == ("neon", MOVED)


async def test_codex_a_jobs_result_for_a_running_job_is_told_of_with_the_jobs_next_event(
        state: Path, project: Path, tmp_path: Path) -> None:
    """A `jobs` result says the running job was moved: no event is sent for it, and the job's next one (here its end,
    from its log) files the job at the model it runs on."""
    job2 = _job2()
    turn = copy.deepcopy(job2["turn_a"])
    _on_agy(turn, "scout-idle", ASKED)
    entry = {"job_id": IDLE_JOB, "status": "running", "backend": "neon", "model": MOVED, "model_source": "requested",
             "requested_model": ASKED}
    call = copy.deepcopy(turn[_run(turn, "item/completed", "scout-idle")])
    call["msg"]["params"]["item"].update(
        id="exec-00000000-0000-7000-8000-000000000078", tool="jobs", arguments={"job_ids": [IDLE_JOB]},
        result={"content": [{"type": "text", "text": json.dumps({"jobs": [entry]})}],
                "structuredContent": {"jobs": [entry]}})
    end = _at(turn, _method("turn/completed"))
    bridge = tmp_path / "bridge"
    s = CodexSession(tmp_path / "codex", job2["start"] + turn[:end] + [call] + turn[end:], bridge_state_dir=bridge,
                     close_cancel_seconds=0.3)
    ready = await s.ready()
    events = await s.turn("start one")
    task = _tasks(events)[0].task_id
    assert [t.state for t in _tasks(events, task)] == ["started", "progress"]  # nothing sent for the jobs result
    _agy_log(bridge, IDLE_JOB).end("completed", 0)
    events += await s.until(_is_task(task, "finished"))
    await s.close()
    assert {t.model for t in _tasks(events, task)} == {ASKED}
    work = _record(state, project, "codex", [ready, *events])
    assert work.take_lines() == [_line(IDLE_JOB, "Google"), _line(IDLE_JOB, "Anthropic")]
    assert _row(state, IDLE_JOB) == ("neon", MOVED)


async def test_codex_the_model_the_jobs_own_cli_names_in_its_log_is_told_of_while_the_job_runs(
        state: Path, project: Path, tmp_path: Path) -> None:
    """agy names the model it runs at its start, in the job's log: the line comes with the job's next activity, before
    it ends, and before any result of the bridge's could say it."""
    job2 = _job2()
    turn = copy.deepcopy(job2["turn_a"])
    _on_agy(turn, "scout-idle", ASKED)
    bridge = tmp_path / "bridge"
    s = CodexSession(tmp_path / "codex", job2["start"] + turn, bridge_state_dir=bridge, close_cancel_seconds=0.3)
    ready = await s.ready()
    events = await s.turn("start one")
    task = _tasks(events)[0].task_id
    log = _agy_log(bridge, IDLE_JOB)
    log.out(_agy_init(MOVED))
    events += await s.until(_is_task(task, "progress", detail="session initialized"))
    work = _record(state, project, "codex", [ready, *events])
    assert work.take_lines() == [_line(IDLE_JOB, "Google"), _line(IDLE_JOB, "Anthropic")]  # the job still runs
    assert _row(state, IDLE_JOB) == ("neon", MOVED)
    log.end("completed", 0)
    events += await s.until(_is_task(task, "finished"))
    await s.close()
    assert {t.model for t in _tasks(events, task)} == {ASKED}


async def test_codex_the_model_a_claude_code_jobs_log_names_is_the_one_its_row_keeps(
        state: Path, project: Path, tmp_path: Path) -> None:
    """A job on Claude Code names its model in its log's `system` `init` line: its row takes it in place of the
    alias asked for (Claude Code's input goes to Anthropic whatever the model, so no line changes)."""
    bridge = tmp_path / "bridge"
    job2 = _job2()
    s = CodexSession(tmp_path / "codex", job2["start"] + job2["turn_a"], bridge_state_dir=bridge,
                     close_cancel_seconds=0.3)
    ready = await s.ready()
    events = await s.turn("start one")
    task = _tasks(events)[0].task_id
    log = write_log(bridge, IDLE_JOB, label="scout-idle", prompt=PROMPT_MANY)
    log.out(claude_init())
    events += await s.until(_is_task(task, "progress", detail="claude session started"))
    log.end("completed", 0)
    events += await s.until(_is_task(task, "finished"))
    await s.close()
    in_log = json.loads(claude_init())["model"]
    assert {t.model for t in _tasks(events, task)} == {"haiku"}  # the task's row shows the alias asked for
    _record(state, project, "codex", [ready, *events])
    assert _row(state, IDLE_JOB) == ("claude", in_log)


@pytest.mark.parametrize("named", [None, "gpt-oss-120b"])
async def test_codex_a_job_from_the_wire_does_not_keep_the_model_another_jobs_log_named(
        state: Path, project: Path, tmp_path: Path, named: str | None) -> None:
    """A waited run is matched to another job's log (the same arguments), whose agy names a Claude model, and that log
    ends the task; then Codex's result names the run's own job. That job is filed at the model its result names, or,
    when it names none (agy's default), at the model asked for: never at the model the other job's log named."""
    steps = _in_turn(gate=True)
    report = _on_agy(steps, "scout-one", ASKED)
    for key in ("model", "model_source", "requested_model"):
        report.pop(key, None)
    if named is not None:
        report.update(model=named, model_source="observed", requested_model=ASKED)
    bridge = tmp_path / "bridge"
    s = CodexSession(tmp_path / "codex", steps, bridge_state_dir=bridge, close_cancel_seconds=0.3)
    await s.ready()
    await s.orch.send("go")
    task = (await s.until(_is_task(state="started")))[-1].task_id
    other = _agy_log(bridge, "neon-0000bbbb", label="scout-one", prompt=PROMPT_ONE)
    other.out(_agy_init(MOVED))
    other.end("completed", 0)
    await s.until(_is_task(task, "finished", job_id="neon-0000bbbb"))
    await s.orch.refresh_usage()  # let Codex finish the call
    await s.until(_is_task(task, "finished", job_id=SCOUT_ONE_JOB))
    await s.until(lambda e: isinstance(e, TurnEnded))
    await s.close()
    _record(state, project, "codex", s.events)
    assert _row(state, SCOUT_ONE_JOB) == ("neon", named or ASKED)


async def test_codex_the_reply_to_abcs_own_cancel_names_the_model_the_job_was_moved_to(
        state: Path, project: Path, tmp_path: Path) -> None:
    job2 = _job2()
    turn = copy.deepcopy(job2["turn_a"])
    _on_agy(turn, "scout-idle", ASKED)
    ask, reply = copy.deepcopy(job2["cancel"])
    reply["msg"]["result"]["structuredContent"].update(backend="neon", model=MOVED, model_source="observed",
                                                       requested_model=ASKED)
    s = CodexSession(tmp_path / "codex", job2["start"] + turn + [ask, reply])
    ready = await s.ready()
    events = await s.turn("start one")
    task = _tasks(events)[0].task_id
    await s.orch.stop_task(task)
    events += await s.until(_is_task(task, "stopped"))
    await s.close()
    assert {t.model for t in _tasks(events, task)} == {ASKED}
    work = _record(state, project, "codex", [ready, *events])
    assert work.take_lines() == [_line(IDLE_JOB, "Google"), _line(IDLE_JOB, "Anthropic")]
    assert _row(state, IDLE_JOB) == ("neon", MOVED)


# --- the Claude Code route ------------------------------------------------------------------------------------------


def _late_on_agy(model: str | None, lines: dict[str, str]) -> list[dict[str, Any]]:
    """The `late` recording with its run asking agy for `model` (None: for no model), and the start of each job status
    line Claude Code passes on (`task_progress`'s summary: its backend and model) changed as `lines` says."""
    steps = claude_steps("late")
    for step in steps:
        msg = step["msg"]
        if step["dir"] != "in":
            continue
        given: list[dict[str, Any]] = []
        if msg.get("type") == "assistant":
            given = [block["input"] for block in msg["message"]["content"]
                     if block.get("type") == "tool_use" and block.get("name") == "mcp__agent-bridge__run"]
        elif msg.get("type") == "control_request" and msg["request"].get("tool_name") == "mcp__agent-bridge__run":
            given = [msg["request"]["input"]]
        for arguments in given:
            arguments["backend"] = "neon"
            arguments.pop("model", None)
            if model is not None:
                arguments["model"] = model
        if msg.get("subtype") == "task_progress":
            for old, new in lines.items():
                if msg["summary"].startswith(old + SEP):
                    msg["summary"] = new + msg["summary"][len(old):]
    return steps


async def _claude_run(tmp_path: Path, steps: list[dict[str, Any]]) -> tuple[SessionReady, list[Any]]:
    """The recording's turn, its run allowed: the session's first SessionReady, and every other event."""
    folder = tmp_path / "claude"
    folder.mkdir()
    s = ClaudeSession(folder, steps)
    ready = await claude_ready(s)
    await s.orch.send("Start a bridge job.")
    run = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    await s.orch.answer(run.request_id, "allow")
    await s.until(lambda e: isinstance(e, TurnEnded))
    await s.close()
    return ready, [event for event in s.events if not isinstance(event, SessionReady)]


async def test_claude_code_the_jobs_status_line_names_the_model_the_job_was_moved_to(
        state: Path, project: Path, tmp_path: Path) -> None:
    """The bridge's status line for the job, which Claude Code passes on while it runs, names the GPT model agy's
    resolver moved it to: the line names OpenAI as soon as it does, before the job ends."""
    steps = _late_on_agy(CLAUDE_ASKED, {f"claude{SEP}requested haiku": f"neon{SEP}requested {CLAUDE_MOVED}",
                                        f"claude{SEP}claude-haiku-5-5": f"neon{SEP}{CLAUDE_MOVED}"})
    ready, events = await _claude_run(tmp_path, steps)
    tasks = _of(events, TaskUpdated)
    assert tasks and {t.model for t in tasks} == {CLAUDE_ASKED}  # the task's row shows the model asked for
    job = next(t.job_id for t in tasks if t.job_id)
    first = next(i for i, e in enumerate(events) if isinstance(e, TaskUpdated) and CLAUDE_MOVED in (e.detail or ""))
    assert not [e for e in events[:first] if isinstance(e, TaskUpdated) and e.state == "finished"]
    work = _record(state, project, "claude", [ready, *events[:first + 1]])
    assert work.take_lines() == [_line(job, "Google"), _line(job, "OpenAI")]
    for event in events[first + 1:]:
        work.event(event)
    assert work.writer.flush(5)
    assert work.take_lines() == []
    assert _row(state, job) == ("neon", CLAUDE_MOVED)  # kept to the end, when the lines name no model


async def test_claude_code_a_status_line_that_names_no_model_is_not_read_as_one(
        state: Path, project: Path, tmp_path: Path) -> None:
    """A run on agy that asks for no model: the bridge's first line leaves the model out (its second part is the
    effort), the later ones name agy's default. Neither is a model: the job stays at the bridge's default."""
    default = get_adapter_optional("neon").default_model_label
    steps = _late_on_agy(None, {f"claude{SEP}requested haiku": "neon",
                                f"claude{SEP}claude-haiku-5-5": f"neon{SEP}{default}"})
    ready, events = await _claude_run(tmp_path, steps)
    tasks = _of(events, TaskUpdated)
    assert any(t.detail and t.detail.startswith(f"neon{SEP}low{SEP}") for t in tasks)
    assert any(t.detail and t.detail.startswith(f"neon{SEP}{default}{SEP}") for t in tasks)
    job = next(t.job_id for t in tasks if t.job_id)
    work = _record(state, project, "claude", [ready, *events])
    assert work.take_lines() == [_line(job, "Google")]
    assert _row(state, job) == ("neon", None)

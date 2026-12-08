"""Bridge jobs that Codex starts, as task rows, played against captured `codex app-server` sessions.

The captures (`bridge_job`, `bridge_job2`, `bridge_run`) are cut and spliced here as in `test_chat_codex.py`.
None holds a stream log: the logs are written here with the bridge's own writer into a state folder under
`tmp_path`, with made-up lines, after the call they belong to has started. A test that must hold Codex at a
point (a call still in progress) puts a usage read in the fixture there: the stand-in waits for the adapter to
write it, and the test writes it with `refresh_usage()` once what it waits for has come. No test sleeps for a
fixed time, and none reads the real bridge state folder.
"""

from __future__ import annotations

import asyncio
import copy
import json
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from test_chat_codex import (
    THREAD,
    WAIT,
    Session,
    _activity,
    _at,
    _choose,
    _method,
    _of,
    _steps,
    _turn_answering,
    until,
)

from agent_bridge.chat import bridge_tasks
from agent_bridge.chat import cli
from agent_bridge.chat.bridge_tasks import TASK_LABEL, activity_of, expected_header, find_headers, header_matches
from agent_bridge.chat.codex import CodexOrchestrator
from agent_bridge.chat.contract import (
    Activity,
    CallFailed,
    OrchestratorError,
    SessionEnded,
    TaskUpdated,
    TurnEnded,
    Unsupported,
)
from agent_bridge.status_text import ACTIVITY_MAX_CHARS
from agent_bridge.stream_log import StreamLog, stream_path, utc_now_iso

TOOL_CALL = "mcpServer/tool/call"
PROMPT_ONE = "Write the numbers from 1 to 250 in English words, one per line. Use no tools."
PROMPT_MANY = "Write the numbers from 1 to 1500 in English words, one per line. Use no tools."
SCOUT_ONE_JOB = "claude-cdf7aa79"  # what the late completion of scout-one names
IDLE_JOB = "claude-b8d8a17b"  # what the receipt of scout-idle names
# Holds Codex at a point of the fixture until the test calls `refresh_usage()`.
GATE = [{"dir": "out", "msg": {"id": 7001, "method": "account/rateLimits/read", "params": {}}},
        {"dir": "in", "msg": {"id": 7001, "result": {}}}]


# --- cutting the captures -------------------------------------------------------------------------


def _run(steps: list[dict[str, Any]], method: str, label: str) -> int:
    """The index of the `run` call's `item/started` or `item/completed` with this label."""
    return _at(steps, lambda m: m.get("method") == method and m["params"]["item"].get("tool") == "run"
               and m["params"]["item"]["arguments"].get("label") == label)


def _tool(steps: list[dict[str, Any]], method: str, tool: str) -> int:
    return _at(steps, lambda m: m.get("method") == method and m["params"]["item"].get("type") == "mcpToolCall"
               and m["params"]["item"].get("tool") == tool)


def _nth(steps: list[dict[str, Any]], method: str, n: int) -> int:
    return [i for i, st in enumerate(steps) if isinstance(st.get("msg"), dict) and st["msg"].get("method") == method][n]


def _job() -> dict[str, Any]:
    """`bridge_job`, by part: start-up, turn 1 (scout-one, waited, ends early), turn 2 (scout-two returns at once,
    a `jobs` wait, scout-one's late completion, a client cancel, the `jobs` result, the cancel's reply)."""
    steps = _steps("bridge_job")
    t1, t2 = _nth(steps, "turn/start", 0), _nth(steps, "turn/start", 1)
    end1 = _nth(steps, "turn/completed", 0)
    return {"steps": steps, "start": steps[:t1], "turn1": steps[t1:end1 + 1], "turn2": steps[t2:],
            "one_started": _run(steps, "item/started", "scout-one"), "t1": t1, "end1": end1,
            "one_done": steps[_run(steps, "item/completed", "scout-one")]}


def _job2() -> dict[str, Any]:
    """`bridge_job2`, by part: start-up, turn A (scout-idle returns at once), a client cancel with no turn running
    and its reply, turn B (scout-wait, waited, then `turn/interrupt` and an interrupted end)."""
    steps = _steps("bridge_job2")
    a, b = _nth(steps, "turn/start", 0), _nth(steps, "turn/start", 1)
    end_a = _nth(steps, "turn/completed", 0)
    return {"steps": steps, "start": steps[:a], "turn_a": steps[a:end_a + 1], "cancel": steps[end_a + 1:b],
            "turn_b": steps[b:]}


def _in_turn(gate: bool = False) -> list[dict[str, Any]]:
    """Start-up and turn 1 of `bridge_job` with scout-one's completion moved into its own turn, right after its
    start (with a gate between them when asked)."""
    job = _job()
    s1 = job["one_started"] - job["t1"]
    turn = job["turn1"]
    return job["start"] + turn[:s1 + 1] + (GATE if gate else []) + [copy.deepcopy(job["one_done"])] + turn[s1 + 1:]


def _result(step: dict[str, Any]) -> dict[str, Any]:
    return step["msg"]["params"]["item"]["result"]


def _tasks(events: list[Any], task_id: str | None = None) -> list[TaskUpdated]:
    return [e for e in events if isinstance(e, TaskUpdated) and (task_id is None or e.task_id == task_id)]


def _ends(events: list[Any], task_id: str | None = None) -> list[TaskUpdated]:
    return [e for e in _tasks(events, task_id) if e.state in ("finished", "failed", "stopped")]


def _is_task(task_id: str | None = None, state: str | None = None, **fields: Any):
    def pred(event: Any) -> bool:
        return (isinstance(event, TaskUpdated) and (task_id is None or event.task_id == task_id)
                and (state is None or event.state == state)
                and all(getattr(event, k) == v for k, v in fields.items()))
    return pred


def _has_job(task_id: str | None = None):
    return lambda e: isinstance(e, TaskUpdated) and e.job_id is not None and (task_id is None or e.task_id == task_id)


def write_log(state: Path, job_id: str, *, label: str | None = "scout-one", prompt: str = PROMPT_ONE,
              backend: str = "claude", model: str | None = "haiku", effort: str | None = "low",
              mode: str = "read_only", started_at: str | None = None) -> StreamLog:
    log = StreamLog(stream_path(state, job_id))
    log.start({"job_id": job_id, "backend": backend, "cli": backend, "model": model, "effort": effort, "mode": mode,
               "cwd": "C:\\work\\project", "label": label, "parent_run": None, "session_id": None,
               "started_at": started_at or utc_now_iso(), "prompt": prompt})
    return log


def _iso(seconds: float) -> str:
    """A log's `started_at`, `seconds` from now."""
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat(timespec="milliseconds")


def claude_init() -> str:
    return json.dumps({"type": "system", "subtype": "init", "session_id": "s-1", "model": "small-model"})


def claude_text(text: str, message_id: str = "m-1") -> str:
    return json.dumps({"type": "assistant", "message": {"id": message_id, "content": [{"type": "text", "text": text}]}})


def claude_tool(name: str, use_id: str) -> str:
    block = {"type": "tool_use", "id": use_id, "name": name, "input": {}}
    return json.dumps({"type": "assistant", "message": {"id": f"m-{use_id}", "content": [block]}})


# --- the task and its end, from the wire ----------------------------------------------------------


async def test_a_waited_run_is_one_task_named_after_its_label_from_start_to_finish(tmp_path: Path) -> None:
    steps = _steps("bridge_run")
    done = steps[_run(steps, "item/completed", "scout-appserver")]
    item_id = done["msg"]["params"]["item"]["id"]
    s = Session(tmp_path, steps)
    await s.ready()
    events = await _turn_answering(s, "go", _choose("allow", "allow"))
    tasks = _tasks(events)
    assert [t.state for t in tasks] == ["started", "finished"]
    started, finished = tasks
    assert (started.task_id, started.item_id, started.kind, started.label) == (item_id, item_id, "bridge", TASK_LABEL)
    assert (started.name, started.backend, started.model, started.job_id) == ("scout-appserver", "claude", "haiku", None)
    assert finished.job_id == "claude-43bf58d8" and finished.detail == f"{TASK_LABEL} completed"
    assert finished.usage == _result(done)["structuredContent"]["usage"] and finished.usage
    assert (finished.name, finished.backend, finished.model) == ("scout-appserver", "claude", "haiku")
    # The ordinary tool rows are as they were.
    assert [e.tool for e in _activity(events, "tool_result")] == ["agent-bridge.run"]
    await s.close()
    assert s.params(TOOL_CALL) == [] and s.records("mismatch") == []


async def test_codex_says_it_reports_background_tasks_and_can_stop_them(tmp_path: Path) -> None:
    s = Session(tmp_path, "stream")
    ready = await s.ready()
    assert ready.capabilities.background_tasks and ready.capabilities.stop_task
    await s.close()


async def test_a_run_that_returns_at_once_sends_its_job_id_with_progress(tmp_path: Path) -> None:
    job2 = _job2()
    s = Session(tmp_path, job2["start"] + job2["turn_a"], close_cancel_seconds=0.3)
    await s.ready()
    events = await s.turn("start one")
    tasks = _tasks(events)
    assert [(t.state, t.job_id) for t in tasks] == [("started", None), ("progress", IDLE_JOB)]
    assert (tasks[1].name, tasks[1].backend, tasks[1].model, tasks[1].kind) == ("scout-idle", "claude", "haiku", "bridge")
    assert events.index(tasks[1]) < len(events) - 1  # sent inside the turn, as soon as the receipt came
    assert s.records("mismatch") == []
    await s.close()


async def test_a_run_that_names_no_model_takes_the_one_its_result_gives(tmp_path: Path) -> None:
    job2 = _job2()
    turn_a = copy.deepcopy(job2["turn_a"])
    for method in ("item/started", "item/completed"):
        turn_a[_run(turn_a, method, "scout-idle")]["msg"]["params"]["item"]["arguments"].pop("model")
    done = turn_a[_run(turn_a, "item/completed", "scout-idle")]
    assert _result(done)["structuredContent"]["model"] == "haiku"
    s = Session(tmp_path, job2["start"] + turn_a, close_cancel_seconds=0.3)
    await s.ready()
    events = await s.turn("start one")
    assert [(t.state, t.model) for t in _tasks(events)] == [("started", None), ("progress", "haiku")]
    await s.close()


async def test_a_job_that_did_not_complete_ends_its_task_failed_or_stopped(tmp_path: Path) -> None:
    cases = [("failed", "failed", "The CLI exited with code 1."), ("timed_out", "failed", "Job timed out."),
             ("cancelled", "stopped", f"{TASK_LABEL} cancelled")]
    for n, (status, state, detail) in enumerate(cases):
        steps = _in_turn()
        done = steps[_run(steps, "item/completed", "scout-one")]
        report = _result(done)["structuredContent"]
        report.update(status=status, failure_reason=status, error=detail if state == "failed" else "Job cancelled.")
        report.pop("usage", None)
        s = Session(tmp_path / str(n), steps)
        await s.ready()
        events = await s.turn("go")
        end, = _ends(events)
        assert (end.state, end.detail, end.job_id) == (state, detail, SCOUT_ONE_JOB), status
        await s.close()


@pytest.mark.parametrize("how", ["error", "is_error", "unreadable"])
async def test_a_run_that_fails_as_a_call_ends_its_task_failed_with_the_reason(tmp_path: Path, how: str) -> None:
    steps = _in_turn()
    item = steps[_run(steps, "item/completed", "scout-one")]["msg"]["params"]["item"]
    if how == "error":
        item.update(status="failed", result=None, error={"message": "Unknown backend 'nope'."})
        reason = "Unknown backend 'nope'."
    elif how == "is_error":
        item.update(result={"content": [{"type": "text", "text": "nested_bridge: run is refused here."}],
                            "isError": True})
        reason = "nested_bridge: run is refused here."
    else:
        item.update(result={"content": [{"type": "text", "text": "not a job"}]})
        reason = "Codex's result for the run call could not be read."
    s = Session(tmp_path, steps)
    await s.ready()
    events = await s.turn("go")
    assert [t.state for t in _tasks(events)] == ["started", "failed"]
    end = _ends(events)[0]
    assert (end.detail, end.job_id) == (reason, None)
    assert [r.tool for r in _activity(events, "tool_result")] == ["agent-bridge.run"]
    await s.close()


async def test_a_late_completion_inside_a_later_turn_ends_the_earlier_task(tmp_path: Path) -> None:
    job = _job()
    turn2 = job["turn2"]
    cancel = _at(turn2, _method(TOOL_CALL))
    jobs_done = _tool(turn2, "item/completed", "jobs")
    # Turn 2 without the client cancel, its reply and the `jobs` result: only scout-one's late completion ends a task.
    turn2 = [st for i, st in enumerate(turn2) if i not in (cancel, cancel + 2, jobs_done)]
    s = Session(tmp_path, job["start"] + job["turn1"] + turn2, close_cancel_seconds=0.3)
    await s.ready()
    first = await s.turn("one")
    one = _tasks(first)[0].task_id
    assert first[-1].status == "completed" and not _ends(first)  # the turn ended with the call still open
    second = await s.turn("two")
    ended = _ends(second, one)
    assert [(e.state, e.job_id) for e in ended] == [("finished", SCOUT_ONE_JOB)]
    assert ended[0].usage == {"total_tokens": 32854}
    assert second.index(ended[0]) < len(second) - 1  # inside turn 2
    assert s.records("mismatch") == []
    await s.close()


async def test_a_late_completion_with_no_turn_open_still_ends_its_task(tmp_path: Path) -> None:
    job = _job()
    s = Session(tmp_path, job["start"] + job["turn1"] + [job["one_done"]])
    await s.ready()
    first = await s.turn("one")
    one = _tasks(first)[0].task_id
    assert not _ends(first)
    rest = await s.until(_is_task(one, "finished"))
    assert rest and rest[-1].job_id == SCOUT_ONE_JOB
    assert not [e for e in rest if isinstance(e, Activity)]  # the late tool result itself is still dropped
    await s.close()


async def test_a_jobs_result_ends_the_task_of_the_job_it_names(tmp_path: Path) -> None:
    job = _job()
    turn2 = job["turn2"]
    cancel = _at(turn2, _method(TOOL_CALL))
    turn2 = [st for i, st in enumerate(turn2) if i not in (cancel, cancel + 2)]  # no client cancel: Codex's own wait
    s = Session(tmp_path, job["start"] + job["turn1"] + turn2)
    await s.ready()
    await s.turn("one")
    events = await s.turn("two")
    two = _tasks(events, None)
    two_id = next(t.task_id for t in two if t.name == "scout-two")
    ends = _ends(events, two_id)
    assert [(e.state, e.job_id, e.detail) for e in ends] == [("stopped", "claude-0ae36c54", f"{TASK_LABEL} cancelled")]
    assert s.params(TOOL_CALL) == [] and s.records("mismatch") == []
    await s.close()


async def test_a_jobs_result_for_a_job_still_running_changes_nothing(tmp_path: Path) -> None:
    job = _job()
    turn2 = job["turn2"]
    cancel = _at(turn2, _method(TOOL_CALL))
    jobs_done = _tool(turn2, "item/completed", "jobs")
    entry = _result(turn2[jobs_done])["structuredContent"]["jobs"][0]
    entry.update(status="running", failure_reason=None, error=None)
    turn2 = [st for i, st in enumerate(turn2) if i not in (cancel, cancel + 2)]
    s = Session(tmp_path, job["start"] + job["turn1"] + turn2, close_cancel_seconds=0.3)
    await s.ready()
    await s.turn("one")
    events = await s.turn("two")
    two_id = next(t.task_id for t in _tasks(events) if t.name == "scout-two")
    assert [t.state for t in _tasks(events, two_id)] == ["started", "progress"]
    await s.close()


async def test_codexs_own_cancel_call_ends_the_task_of_the_job(tmp_path: Path) -> None:
    job2 = _job2()
    turn_a, reply = job2["turn_a"], job2["cancel"][1]
    end = _at(turn_a, _method("turn/completed"))
    call = copy.deepcopy(turn_a[_run(turn_a, "item/completed", "scout-idle")])
    item = call["msg"]["params"]["item"]
    item.update(id="exec-00000000-0000-7000-8000-000000000077", tool="cancel", arguments={"job_id": IDLE_JOB},
                result=reply["msg"]["result"])
    s = Session(tmp_path, job2["start"] + turn_a[:end] + [call] + turn_a[end:])
    await s.ready()
    events = await s.turn("start one, then cancel it")
    ends = _ends(events)
    assert [(e.state, e.job_id, e.name) for e in ends] == [("stopped", IDLE_JOB, "scout-idle")]
    await s.close()
    assert s.params(TOOL_CALL) == []


# --- stop_task ------------------------------------------------------------------------------------


async def test_stop_task_writes_the_bridges_cancel_and_its_reply_ends_the_task(tmp_path: Path) -> None:
    job2 = _job2()
    s = Session(tmp_path, job2["start"] + job2["turn_a"] + job2["cancel"])
    await s.ready()
    events = await s.turn("start one")
    task = _tasks(events)[-1]
    await s.orch.stop_task(task.task_id)
    rest = await s.until(_is_task(task.task_id, "stopped"))
    assert rest and (rest[-1].job_id, rest[-1].detail) == (IDLE_JOB, f"{TASK_LABEL} cancelled")
    assert s.params(TOOL_CALL) == [{"threadId": THREAD, "server": "agent-bridge", "tool": "cancel",
                                    "arguments": {"job_id": IDLE_JOB}}]
    after = await s.close()
    assert not _tasks(after) and len(s.params(TOOL_CALL)) == 1  # an ended job is not cancelled again at close
    assert not _of(s.events, CallFailed) and s.records("mismatch") == []


async def test_stop_task_returns_without_waiting_for_the_bridge(tmp_path: Path) -> None:
    job2 = _job2()
    s = Session(tmp_path, job2["start"] + job2["turn_a"] + job2["cancel"][:1], close_cancel_seconds=0.3)
    await s.ready()
    events = await s.turn("start one")
    task = _tasks(events)[-1]
    await asyncio.wait_for(s.orch.stop_task(task.task_id), 2)  # no reply ever comes
    await until(lambda: len(s.params(TOOL_CALL)) == 1)
    assert not await s.until(lambda e: True, timeout=0.3)  # nothing ends the task meanwhile
    await s.close()


@pytest.mark.parametrize("how", ["error", "is_error"])
async def test_a_refused_cancel_is_one_call_failed_and_the_task_runs_on(tmp_path: Path, how: str) -> None:
    job2 = _job2()
    ask, reply = copy.deepcopy(job2["cancel"])
    if how == "error":
        reply["msg"] = {"id": reply["msg"]["id"], "error": {"code": -32603, "message": "tool call failed"}}
        why = "tool call failed"
    else:
        reply["msg"]["result"] = {"content": [{"type": "text", "text": "Job claude-b8d8a17b belongs to another window."}],
                                  "isError": True}
        why = "belongs to another window"
    s = Session(tmp_path, job2["start"] + job2["turn_a"] + [ask, reply], close_cancel_seconds=0.3)
    await s.ready()
    events = await s.turn("start one")
    task = _tasks(events)[-1]
    await s.orch.stop_task(task.task_id)
    got = await s.until(lambda e: isinstance(e, CallFailed))
    failed = got[-1]
    assert failed.call == "stop_task" and why in failed.message and "scout-idle" in failed.message
    assert not _tasks(got)
    assert not await s.until(lambda e: isinstance(e, TaskUpdated), timeout=0.3)
    await s.close()


async def test_a_cancel_reply_whose_job_has_not_ended_is_one_call_failed(tmp_path: Path) -> None:
    job2 = _job2()
    ask, reply = copy.deepcopy(job2["cancel"])
    report = reply["msg"]["result"]["structuredContent"]
    report.update(status="running", failure_reason=None, provider_state="running")
    reply["msg"]["result"]["content"] = [{"type": "text", "text": json.dumps(report)}]
    s = Session(tmp_path, job2["start"] + job2["turn_a"] + [ask, reply], close_cancel_seconds=0.3)
    await s.ready()
    events = await s.turn("start one")
    task = _tasks(events)[-1]
    await s.orch.stop_task(task.task_id)
    got = await s.until(lambda e: isinstance(e, CallFailed))
    assert got and got[-1].call == "stop_task" and "running" in got[-1].message
    assert not _tasks(got)
    await s.close()


async def test_stop_task_refuses_an_unknown_task_and_one_that_has_ended(tmp_path: Path) -> None:
    s = Session(tmp_path, _in_turn())
    await s.ready()
    events = await s.turn("go")
    ended = _ends(events)[0]
    for task_id in ("x", ended.task_id):
        with pytest.raises(OrchestratorError) as raised:
            await s.orch.stop_task(task_id)
        assert not isinstance(raised.value, Unsupported)  # the route can stop tasks: this one is not stoppable
    assert s.params(TOOL_CALL) == []
    await s.close()


async def test_stop_before_the_job_id_is_known_is_refused_with_no_state_folder(tmp_path: Path) -> None:
    job = _job()
    s = Session(tmp_path, job["start"] + job["turn1"])
    await s.ready()
    events = await s.turn("one")
    task = _tasks(events)[0]
    with pytest.raises(OrchestratorError) as raised:
        await s.orch.stop_task(task.task_id)
    assert not isinstance(raised.value, Unsupported) and "not known yet" in str(raised.value)
    assert s.params(TOOL_CALL) == []
    await s.close()


async def test_stop_before_the_job_id_is_known_is_sent_once_the_log_names_the_job(tmp_path: Path) -> None:
    state = tmp_path / "state"
    job, job2 = _job(), _job2()
    s1 = job["one_started"] - job["t1"]
    reply = copy.deepcopy(job2["cancel"][1])
    report = reply["msg"]["result"]["structuredContent"]
    report.update(job_id=SCOUT_ONE_JOB, line="")
    reply["msg"]["result"]["content"] = [{"type": "text", "text": json.dumps(report)}]
    ask = copy.deepcopy(job2["cancel"][0])
    ask["msg"]["params"]["arguments"]["job_id"] = SCOUT_ONE_JOB
    turn = job["turn1"]
    s = Session(tmp_path, job["start"] + turn[:s1 + 1] + [ask, reply] + turn[s1 + 1:], bridge_state_dir=state)
    await s.ready()
    await s.orch.send("one")
    started = (await s.until(_is_task(state="started")))[-1]
    await s.orch.stop_task(started.task_id)  # no job id yet: kept until the log names the job
    assert s.params(TOOL_CALL) == []
    log = write_log(state, SCOUT_ONE_JOB)
    got = await s.until(_is_task(started.task_id, "stopped"))
    assert [(t.state, t.job_id) for t in _tasks(got)] == [("progress", SCOUT_ONE_JOB), ("stopped", SCOUT_ONE_JOB)]
    assert [p["arguments"] for p in s.params(TOOL_CALL)] == [{"job_id": SCOUT_ONE_JOB}]
    await s.until(lambda e: isinstance(e, TurnEnded))
    assert s.records("mismatch") == []
    log.end("cancelled", None)
    await s.close()


async def test_a_stop_whose_job_is_never_found_is_one_call_failed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bridge_tasks, "MATCH_SECONDS", 1.0)
    job = _job()
    s = Session(tmp_path, job["start"] + job["turn1"], bridge_state_dir=tmp_path / "state")
    await s.ready()
    await s.orch.send("one")
    task = (await s.until(_is_task(state="started")))[-1]
    await s.orch.stop_task(task.task_id)  # kept while the log is looked for
    got = await s.until(lambda e: isinstance(e, CallFailed))
    assert got and got[-1].call == "stop_task" and "scout-one" in got[-1].message
    assert s.params(TOOL_CALL) == [] and not _ends(got)
    await s.close()


# --- Stop (interrupt) during a waited run ---------------------------------------------------------


async def test_stop_during_a_waited_run_with_no_state_folder_ends_its_task_stopped(tmp_path: Path) -> None:
    job2 = _job2()
    # Turn A's job returned at once and runs on; turn B's waited run is stopped with its turn.
    s = Session(tmp_path, job2["start"] + job2["turn_a"] + job2["turn_b"], close_cancel_seconds=0.3)
    await s.ready()
    first = await s.turn("start one")
    idle = _tasks(first)[-1]
    await s.orch.send("start one and wait")
    got = await s.until(_is_task(state="started", name="scout-wait"))
    wait_id = got[-1].task_id
    await s.orch.interrupt()
    rest = await s.until(lambda e: isinstance(e, TurnEnded))
    assert rest[-1].status == "interrupted"
    assert [(e.state, e.detail, e.job_id) for e in _ends(rest)] == [("stopped", "Stopped with its turn", None)]
    assert _ends(rest)[0].task_id == wait_id
    assert not _ends(s.events, idle.task_id)  # a job whose run had returned is not touched by Stop
    assert s.records("mismatch") == []
    await s.close()


async def test_stop_leaves_a_run_left_open_by_an_earlier_turn_alone(tmp_path: Path) -> None:
    job, job2 = _job(), _job2()
    # Turn 1 of `bridge_job` ends with scout-one's call still open; turn B of `bridge_job2` is then stopped.
    s = Session(tmp_path, job["start"] + job["turn1"] + job2["turn_b"])
    await s.ready()
    first = await s.turn("one")
    one = _tasks(first)[0].task_id
    await s.orch.send("start one and wait")
    wait_id = (await s.until(_is_task(state="started", name="scout-wait")))[-1].task_id
    await s.orch.interrupt()
    rest = await s.until(lambda e: isinstance(e, TurnEnded))
    assert [e.task_id for e in _ends(rest)] == [wait_id]
    assert not _ends(s.events, one)  # its late completion may still come
    await s.close()


async def test_an_ended_task_never_changes_again(tmp_path: Path) -> None:
    job = _job()
    s = Session(tmp_path, job["start"] + job["turn1"] + job["turn2"])
    await s.ready()
    await s.turn("one")
    await s.orch.send("two")
    await s.until(_is_task(state="finished", job_id=SCOUT_ONE_JOB))  # the late completion of scout-one
    two = next(t for t in _tasks(s.events) if t.name == "scout-two" and t.job_id)
    await s.orch.stop_task(two.task_id)  # the `jobs` result ends it first, then the cancel's reply comes
    await s.until(lambda e: isinstance(e, TurnEnded))
    assert [(e.state, e.name) for e in _ends(s.events)] == [("finished", "scout-one"), ("stopped", "scout-two")]
    assert not _of(s.events, CallFailed) and s.records("mismatch") == []
    assert len(s.params(TOOL_CALL)) == 1
    await s.close()


async def test_stop_during_a_waited_run_ends_its_task_from_the_job_log(tmp_path: Path) -> None:
    state = tmp_path / "state"
    job2 = _job2()
    s = Session(tmp_path, job2["start"] + job2["turn_b"], bridge_state_dir=state)
    await s.ready()
    await s.orch.send("start one and wait")
    started = (await s.until(_is_task(state="started", name="scout-wait")))[-1]
    log = write_log(state, "claude-5e6f7a8b", label="scout-wait", prompt=PROMPT_MANY)
    got = await s.until(_has_job(started.task_id))
    assert got[-1].state == "progress" and got[-1].job_id == "claude-5e6f7a8b"  # found while the call runs
    await s.orch.interrupt()
    rest = await s.until(lambda e: isinstance(e, TurnEnded))
    assert rest[-1].status == "interrupted" and not _ends(rest)  # its log will say how it ended
    log.end("cancelled", None)
    end = (await s.until(_is_task(started.task_id, "stopped")))[-1]
    assert (end.detail, end.job_id) == (f"{TASK_LABEL} cancelled", "claude-5e6f7a8b")
    assert s.records("mismatch") == []
    await s.close()


async def test_a_stopped_turns_run_whose_log_is_never_found_ends_stopped(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bridge_tasks, "MATCH_SECONDS", 1.0)
    job2 = _job2()
    s = Session(tmp_path, job2["start"] + job2["turn_b"], bridge_state_dir=tmp_path / "state")
    await s.ready()
    await s.orch.send("start one and wait")
    started = (await s.until(_is_task(state="started", name="scout-wait")))[-1]
    await s.orch.interrupt()
    rest = await s.until(lambda e: isinstance(e, TurnEnded))
    assert not _ends(rest)  # still looked for
    end = (await s.until(_is_task(started.task_id, "stopped")))[-1]
    assert (end.detail, end.job_id) == ("Stopped with its turn", None)
    await s.close()


# --- the job's stream log -------------------------------------------------------------------------


async def test_a_waited_run_is_matched_to_its_log_while_the_call_is_open(tmp_path: Path) -> None:
    state = tmp_path / "state"
    s = Session(tmp_path, _in_turn(gate=True), bridge_state_dir=state)
    await s.ready()
    await s.orch.send("go")
    started = (await s.until(_is_task(state="started")))[-1]
    write_log(state, "claude-0000aaaa", prompt="Another prompt.")  # another job's log, started after the call
    log = write_log(state, SCOUT_ONE_JOB)
    got = await s.until(_has_job(started.task_id))
    assert (got[-1].state, got[-1].job_id) == ("progress", SCOUT_ONE_JOB)
    assert not _activity(s.events, "tool_result")  # the call is still in progress
    await s.orch.refresh_usage()  # let Codex finish the call
    rest = await s.until(lambda e: isinstance(e, TurnEnded))
    assert [(e.state, e.job_id) for e in _ends(rest)] == [("finished", SCOUT_ONE_JOB)]
    assert s.records("mismatch") == []
    log.end("completed", 0)
    await s.close()


async def test_a_job_id_from_codex_replaces_one_found_in_the_logs(tmp_path: Path) -> None:
    state = tmp_path / "state"
    s = Session(tmp_path, _in_turn(gate=True), bridge_state_dir=state)
    await s.ready()
    await s.orch.send("go")
    started = (await s.until(_is_task(state="started")))[-1]
    log = write_log(state, "claude-0000bbbb")  # the same arguments, under another id
    got = await s.until(_has_job(started.task_id))
    assert got[-1].job_id == "claude-0000bbbb"
    first_follower = s.orch._bridge.tasks[started.task_id].follower
    assert first_follower is not None
    await s.orch.refresh_usage()
    rest = await s.until(lambda e: isinstance(e, TurnEnded))
    assert [(e.state, e.job_id) for e in _ends(rest)] == [("finished", SCOUT_ONE_JOB)]
    await until(lambda: first_follower.done())
    log.end("completed", 0)
    await s.close()


async def test_two_waited_runs_with_the_same_arguments_each_get_a_log_of_their_own(tmp_path: Path) -> None:
    state = tmp_path / "state"
    job = _job()
    s1 = job["one_started"] - job["t1"]
    turn = job["turn1"]
    twin = copy.deepcopy(turn[s1])
    twin["msg"]["params"]["item"]["id"] = "exec-00000000-0000-7000-8000-000000000066"
    s = Session(tmp_path, job["start"] + turn[:s1 + 1] + [twin] + GATE + turn[s1 + 1:], bridge_state_dir=state,
                close_cancel_seconds=0.3)
    await s.ready()
    await s.orch.send("two at once")
    await s.until(_is_task("exec-00000000-0000-7000-8000-000000000066", "started"))
    logs = [write_log(state, "claude-11110001", started_at=_iso(0)), write_log(state, "claude-11110002", started_at=_iso(1))]
    found: dict[str, str] = {}
    while len(found) < 2:
        got = await s.until(_has_job())
        assert got, found
        found[got[-1].task_id] = got[-1].job_id
    # The call that started first gets the log that started first.
    assert found == {turn[s1]["msg"]["params"]["item"]["id"]: "claude-11110001",
                     "exec-00000000-0000-7000-8000-000000000066": "claude-11110002"}
    await s.orch.refresh_usage()
    await s.until(lambda e: isinstance(e, TurnEnded))
    await s.close()
    for log in logs:
        log.end("cancelled", None)


def test_only_a_log_that_started_after_the_call_with_its_arguments_matches(tmp_path: Path) -> None:
    folder = tmp_path / "streams"
    assert find_headers(folder, set(), 0.0) == {}  # no folder yet: no match, no error
    state = tmp_path
    call = time.time()
    good = write_log(state, "claude-good")
    old = write_log(state, "claude-old")
    os.utime(stream_path(state, "claude-old"), (call - 3600, call - 3600))
    (folder / "claude-half.jsonl").write_bytes(b'{"k": "header", "v": 1, "job_id": "claude-half"')  # no newline yet
    (folder / "claude-noheader.jsonl").write_text('{"k": "out", "t": 0, "line": "x"}\n', encoding="utf-8")
    found = find_headers(folder, set(), call - 1)
    assert set(found) == {"claude-good.jsonl"}
    assert find_headers(folder, {"claude-good.jsonl"}, call - 1) == {}  # a header is read once
    args = {"backend": "claude", "model": "haiku", "effort": "low", "mode": "read_only", "label": "scout-one",
            "prompt": PROMPT_ONE, "wait_seconds": 90}
    header = found["claude-good.jsonl"]
    assert header_matches(header, expected_header(args))
    for key, other in (("label", "scout-two"), ("prompt", "Other."), ("backend", "codex"), ("model", "sonnet"),
                       ("effort", "high"), ("mode", "edit")):
        assert not header_matches(header, expected_header({**args, key: other})), key
    # What the call did not give is not compared.
    assert header_matches(header, expected_header({"backend": "claude", "label": "scout-one", "prompt": PROMPT_ONE}))
    for log in (good, old):
        log.end("completed", 0)


async def test_matching_gives_up_quietly_and_the_result_gives_the_job_id(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bridge_tasks, "MATCH_SECONDS", 0.5)
    s = Session(tmp_path, _in_turn(gate=True), bridge_state_dir=tmp_path / "state")  # no streams folder at all
    await s.ready()
    await s.orch.send("go")
    started = (await s.until(_is_task(state="started")))[-1]
    await until(lambda: not s.orch._bridge.tasks[started.task_id].matching)
    assert not _tasks(s.events[s.events.index(started) + 1:])  # gave up with nothing said
    await s.orch.refresh_usage()
    rest = await s.until(lambda e: isinstance(e, TurnEnded))
    assert [(e.state, e.job_id) for e in _ends(rest)] == [("finished", SCOUT_ONE_JOB)]
    assert not _activity(rest, "notice")
    await s.close()


async def _receipt_session(tmp_path: Path, extra: list[dict[str, Any]] | None = None, **kw: Any) -> tuple[Session, TaskUpdated]:
    """Turn A of `bridge_job2`, its job followed in a state folder under `tmp_path`: the task once its id is known."""
    job2 = _job2()
    s = Session(tmp_path, job2["start"] + job2["turn_a"] + (extra or []), bridge_state_dir=tmp_path / "state", **kw)
    await s.ready()
    events = await s.turn("start one")
    return s, _tasks(events)[-1]


async def test_the_log_gives_the_jobs_activity_and_its_end_ends_the_task(tmp_path: Path) -> None:
    state = tmp_path / "state"
    s, task = await _receipt_session(tmp_path)
    log = write_log(state, IDLE_JOB, label="scout-idle", prompt=PROMPT_MANY)
    log.out(claude_init())
    got = await s.until(_is_task(task.task_id, "progress", detail="claude session started"))
    assert got and got[-1].job_id == IDLE_JOB
    log.out(claude_text("one"))
    assert (await s.until(_is_task(task.task_id, "progress", detail="writing reply")))
    log.end("completed", 0)
    end = (await s.until(_is_task(task.task_id, "finished")))[-1]
    assert (end.detail, end.job_id) == (f"{TASK_LABEL} completed", IDLE_JOB)
    after = await s.close()
    assert not _tasks(after) and s.params(TOOL_CALL) == []


async def test_activity_from_the_log_is_sent_at_most_once_a_second(tmp_path: Path) -> None:
    state = tmp_path / "state"
    s, task = await _receipt_session(tmp_path, close_cancel_seconds=0.3)
    loop = asyncio.get_running_loop()
    log = write_log(state, IDLE_JOB, label="scout-idle", prompt=PROMPT_MANY)
    log.out(claude_init())
    await s.until(_is_task(task.task_id, "progress", detail="claude session started"))
    first = loop.time()
    for n, name in enumerate(("Read", "Grep", "Glob")):
        log.out(claude_tool(name, f"u{n}"))
    got = await s.until(_is_task(task.task_id, "progress", detail="tool: Glob"))
    assert got and loop.time() - first >= 0.9
    details = [t.detail for t in _tasks(s.events, task.task_id) if t.detail]
    assert details == ["claude session started", "tool: Glob"]  # the newest waited for its turn
    log.end("completed", 0)
    await s.close()


async def test_close_stops_following_a_log_that_never_ends(tmp_path: Path) -> None:
    state = tmp_path / "state"
    s, task = await _receipt_session(tmp_path, close_cancel_seconds=0.3)  # the cancel at close gets no reply
    log = write_log(state, IDLE_JOB, label="scout-idle", prompt=PROMPT_MANY)
    log.out(claude_init())
    await s.until(_is_task(task.task_id, "progress", detail="claude session started"))
    follower = s.orch._bridge.tasks[task.task_id].follower
    assert follower is not None and not follower.done()
    await s.close()
    assert follower.done() and not s.orch._bridge._watchers()
    log.end("cancelled", None)


async def test_a_job_id_that_is_not_a_file_name_is_never_followed(tmp_path: Path) -> None:
    state = tmp_path / "state"
    job2 = _job2()
    turn_a = copy.deepcopy(job2["turn_a"])
    report = _result(turn_a[_run(turn_a, "item/completed", "scout-idle")])["structuredContent"]
    bad = "../../outside"
    report["job_id"] = bad
    outside = StreamLog(tmp_path / "outside.jsonl")  # what `state/streams/../../outside.jsonl` names
    outside.start({"job_id": "outside", "backend": "claude", "cli": "claude", "started_at": utc_now_iso(), "prompt": ""})
    outside.out(claude_init())
    s = Session(tmp_path / "run", job2["start"] + turn_a, bridge_state_dir=state, close_cancel_seconds=0.3)
    await s.ready()
    events = await s.turn("start one")
    task = _tasks(events)[-1]
    assert task.job_id == bad  # passed on as the bridge said it; the screen checks it before opening anything
    assert s.orch._bridge.tasks[task.task_id].follower is None
    outside.end("completed", 0)
    await s.close()


# --- close and the end of the process -------------------------------------------------------------


async def test_close_cancels_the_jobs_still_running_before_codex_is_stopped(tmp_path: Path) -> None:
    job2 = _job2()
    s = Session(tmp_path, job2["start"] + job2["turn_a"] + job2["cancel"])
    await s.ready()
    events = await s.turn("start one")
    task = _tasks(events)[-1]
    rest = await s.close()
    assert [type(e) for e in rest] == [TaskUpdated, SessionEnded]
    assert (rest[0].task_id, rest[0].state, rest[0].job_id) == (task.task_id, "stopped", IDLE_JOB)
    assert rest[1].reason == "closed" and rest[1].error is None
    assert s.params(TOOL_CALL) == [{"threadId": THREAD, "server": "agent-bridge", "tool": "cancel",
                                    "arguments": {"job_id": IDLE_JOB}}]
    assert s.records("mismatch") == []


@pytest.mark.parametrize("how", ["unanswered", "error"])
async def test_a_cancel_that_fails_at_close_does_not_stop_the_close(tmp_path: Path, how: str) -> None:
    job2 = _job2()
    ask, reply = copy.deepcopy(job2["cancel"])
    reply["msg"] = {"id": reply["msg"]["id"], "error": {"code": -32603, "message": "tool call failed"}}
    extra = [ask] if how == "unanswered" else [ask, reply]
    s = Session(tmp_path, job2["start"] + job2["turn_a"] + extra, close_cancel_seconds=0.5)
    await s.ready()
    await s.turn("start one")
    loop = asyncio.get_running_loop()
    began = loop.time()
    rest = await s.close()
    assert loop.time() - began < WAIT and isinstance(rest[-1], SessionEnded) and rest[-1].reason == "closed"
    failed, = _of(rest, CallFailed)
    assert failed.call == "close" and "scout-idle" in failed.message
    assert not _ends(rest)
    assert len(s.params(TOOL_CALL)) == 1


async def test_codex_dying_cancels_nothing_and_leaves_its_tasks_as_they_were(tmp_path: Path) -> None:
    job2 = _job2()
    s = Session(tmp_path, job2["start"] + job2["turn_a"] + [{"dir": "exit", "code": 3}],
                bridge_state_dir=tmp_path / "state")
    await s.ready()
    await s.orch.send("start one")
    events = await s.until(lambda e: isinstance(e, SessionEnded))
    assert events[-1].reason == "crashed"
    assert [t.state for t in _tasks(events)] == ["started", "progress"]  # left as the Claude route leaves its own
    await s.orch.close()
    assert s.params(TOOL_CALL) == [] and not s.orch._bridge._watchers()


# --- the activity line and the app ---------------------------------------------------------------


def test_the_activity_line_is_the_bridges_own() -> None:
    from agent_bridge.backends.agy import _describe_agy_step
    from agent_bridge.backends.claude import _describe_claude_event
    from agent_bridge.backends.codex import _describe_codex_event

    codex = {"type": "item.started", "item": {"type": "command_execution",
                                              "command": '"pwsh" -Command "Get-ChildItem src"'}}
    assert activity_of("codex", "codex", json.dumps(codex)) == _describe_codex_event(codex)
    assert activity_of("codex", "nvidia", json.dumps({"type": "turn.started"})) == "thinking"
    tool = json.loads(claude_tool("Read", "u1"))
    assert activity_of("claude", "claude", json.dumps(tool)) == _describe_claude_event(tool) == "tool: Read"
    step = {"step_type": "TOOL", "state": "ACTIVE", "tool_name": "run_command",
            "tool_info": {"parameters": {"CommandLine": "py -c \"print(" + "1" * 200 + ")\""}}}
    line = json.dumps({"event": "step_update", "step_update": step})
    assert activity_of("agy", "neon", line) == _describe_agy_step(step)
    assert activity_of("agy", "neon", json.dumps({"event": "init", "conversation_id": "c"})) == "session initialized"
    long_text = json.dumps({"type": "item.started", "item": {"type": "command_execution", "command": "x" * 300}})
    assert len(activity_of("codex", "codex", long_text) or "") <= ACTIVITY_MAX_CHARS
    for nothing in ("not json", "[]", json.dumps({"type": "unknown"}), None):
        assert activity_of("claude", "claude", nothing) is None


def test_abc_tells_codex_where_the_bridge_keeps_its_logs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(tmp_path))
    made, problem = cli.load_orchestrator("codex")
    assert problem is None and isinstance(made, CodexOrchestrator)
    assert made._bridge_state_dir == tmp_path
    assert not any(tmp_path.iterdir())  # nothing is read or made there before a session runs
    assert CodexOrchestrator()._bridge_state_dir is None  # built by hand, it reads nothing on disk


async def test_a_log_started_before_the_call_is_not_its_log_even_while_it_is_still_written(tmp_path: Path) -> None:
    """The same run asked for earlier (same label, prompt and model) may still be running: its log is newer
    than the call by its last write, but its header says it started before the call, so it is another job's."""
    state = tmp_path / "state"
    s = Session(tmp_path, _in_turn(gate=True), bridge_state_dir=state)
    await s.ready()
    await s.orch.send("go")
    started = (await s.until(_is_task(state="started")))[-1]
    earlier = write_log(state, "claude-0000bbbb", started_at="2020-01-01T00:00:00+00:00")
    earlier.out(claude_init())  # written after the call started
    log = write_log(state, SCOUT_ONE_JOB)
    got = await s.until(_has_job(started.task_id))
    assert (got[-1].state, got[-1].job_id) == ("progress", SCOUT_ONE_JOB)
    await s.orch.refresh_usage()  # let Codex finish the call
    await s.until(lambda e: isinstance(e, TurnEnded))
    earlier.end("completed", 0)
    log.end("completed", 0)
    await s.close()


async def test_a_run_started_by_another_thread_is_no_task_of_this_session(tmp_path: Path) -> None:
    """One of Codex's own sub-agents may call the bridge too: its run is not this session's task."""
    job2 = _job2()
    turn = copy.deepcopy(job2["turn_a"])
    for step in turn:
        msg = step["msg"]
        if msg.get("method") in ("item/started", "item/completed") and msg["params"]["item"].get("tool") == "run":
            msg["params"]["threadId"] = "00000000-0000-7000-8000-000000000099"
    s = Session(tmp_path, job2["start"] + turn, bridge_state_dir=tmp_path / "state")
    await s.ready()
    events = await s.turn("start one")
    assert _tasks(events) == []
    with pytest.raises(OrchestratorError):
        await s.orch.stop_task(next(st["msg"]["params"]["item"]["id"] for st in turn
                                    if st["msg"].get("method") == "item/started"
                                    and st["msg"]["params"]["item"].get("tool") == "run"))
    await s.close()


# --- build 8, second pass: what the bridge does to a call's arguments ------------------------------


@pytest.fixture
async def bridge_manager(tmp_path: Path) -> Any:
    """The bridge's own `JobManager` in a state folder under `tmp_path` (every CLI path points nowhere)."""
    from test_claude_backend import _make_settings

    from agent_bridge.jobs import JobManager

    manager = JobManager(_make_settings(tmp_path))
    yield manager
    await manager.shutdown()


def _bridge_header(manager: Any, args: dict[str, Any]) -> dict[str, Any]:
    """The header the bridge writes for a `run` call with `args`: `server.run`'s own two steps (a review's
    fields, then `prepare_request`), and the fields `JobManager` copies from the request into the header."""
    from agent_bridge.server import Review, _review_request

    prompt, label = args.get("prompt", ""), args.get("label")
    fields: dict[str, Any] = {"prompt": prompt, "label": label}
    if args.get("review") is not None:
        fields = _review_request(Review.model_validate(args["review"]), backend=args.get("backend"), prompt=prompt,
                                 mode=args.get("mode", "read_only"), worktree=args.get("worktree", False),
                                 resume_from=args.get("resume_from"), label=label)
    req = manager.prepare_request(backend=args.get("backend"), mode=args.get("mode", "read_only"),
                                  model=args.get("model"), effort=args.get("effort"),
                                  resume_from=args.get("resume_from"), parent_run=args.get("parent_run"), **fields)
    return {"k": "header", "v": 1, "job_id": "x", "backend": req.backend, "cli": req.backend, "model": req.model,
            "effort": req.effort, "mode": req.mode, "cwd": req.cwd, "label": req.label, "parent_run": req.parent_run,
            "session_id": req.session_id, "started_at": utc_now_iso(), "prompt": req.prompt}


async def test_a_review_runs_log_holds_the_prompt_and_the_default_label_the_bridge_gives_it(bridge_manager: Any) -> None:
    manager = bridge_manager
    args = {"backend": "claude", "review": {"scope": "base", "focus": "Look at the parser."}, "wait_seconds": 60}
    header = _bridge_header(manager, args)
    assert header["label"] == "claude-review-base" and "Look at the parser." in header["prompt"]
    assert header_matches(header, expected_header(args))
    named = {**args, "label": "my-review", "prompt": "And the tests."}
    assert header_matches(_bridge_header(manager, named), expected_header(named))
    assert not header_matches(header, expected_header(named))


async def test_a_built_in_review_with_no_focus_has_the_empty_prompt_the_bridge_gives_it(bridge_manager: Any) -> None:
    manager = bridge_manager
    args = {"backend": "codex", "review": {"scope": "uncommitted"}, "label": "check", "wait_seconds": 60}
    header = _bridge_header(manager, args)
    assert header["prompt"] == ""
    assert header_matches(header, expected_header(args))


async def test_a_resumed_run_compares_only_what_the_call_gave(bridge_manager: Any) -> None:
    from agent_bridge.models import JobRecord

    manager = bridge_manager
    manager.store.insert_job(JobRecord(job_id="claude-0000cccc", owner_id="someone", backend="claude",
                                       cwd=str(manager.settings.default_cwd), mode="read_only", requested_model="haiku", model="haiku",
                                       prompt_preview="first", effort="low", session_id="s-1", status="completed",
                                       parent_run="group-1"))
    args = {"resume_from": "claude-0000cccc", "prompt": "Go on.", "label": "again", "wait_seconds": 60}
    header = _bridge_header(manager, args)
    assert (header["backend"], header["model"], header["effort"], header["parent_run"]) == ("claude", "haiku", "low",
                                                                                            "group-1")
    assert header_matches(header, expected_header(args))
    with_backend = {**args, "backend": "claude", "effort": "high"}
    assert header_matches(_bridge_header(manager, with_backend), expected_header(with_backend))
    assert not header_matches(header, expected_header(with_backend))  # an effort the call gave is compared


async def test_a_backend_shortcut_with_no_model_is_matched_by_the_model_it_stands_for(bridge_manager: Any) -> None:
    manager = bridge_manager
    args = {"backend": "agy-claude", "prompt": PROMPT_ONE, "label": "pool", "wait_seconds": 60}
    header = _bridge_header(manager, args)
    assert header["model"] and header["backend"] != "agy-claude"
    assert header_matches(header, expected_header(args))
    assert not header_matches({**header, "model": "another-model"}, expected_header(args))


async def test_a_trimmed_label_and_the_default_mode_are_compared_as_the_bridge_writes_them(bridge_manager: Any) -> None:
    manager = bridge_manager
    args = {"backend": "claude", "prompt": PROMPT_ONE, "label": "  scout  ", "parent_run": " group-2 ",
            "wait_seconds": 60}
    header = _bridge_header(manager, args)
    assert (header["label"], header["mode"], header["parent_run"]) == ("scout", "read_only", "group-2")
    assert header_matches(header, expected_header(args))
    assert not header_matches({**header, "mode": "edit"}, expected_header(args))
    assert not header_matches({**header, "parent_run": "other"}, expected_header(args))


def test_a_call_the_bridge_refuses_is_matched_to_no_log() -> None:
    assert expected_header({"backend": "claude", "prompt": "  ", "wait_seconds": 60}) is None
    assert expected_header({"prompt": "No backend and nothing to resume.", "wait_seconds": 60}) is None
    assert expected_header({"backend": "claude", "review": {"scope": "base"}, "resume_from": "claude-0000cccc",
                            "wait_seconds": 60}) is None


# --- build 8, second pass: a job id that is corrected later ------------------------------------------


TWIN = "exec-00000000-0000-7000-8000-000000000066"


def _twins(tail: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], str]:
    """Start-up and turn 1 of `bridge_job` with a second scout-one call with the same arguments right after the
    first, then `tail`, then the rest of the turn. Also the first call's item id."""
    job = _job()
    s1 = job["one_started"] - job["t1"]
    turn = job["turn1"]
    twin = copy.deepcopy(turn[s1])
    twin["msg"]["params"]["item"]["id"] = TWIN
    return job["start"] + turn[:s1 + 1] + [twin] + tail + turn[s1 + 1:], turn[s1]["msg"]["params"]["item"]["id"]


def _done_as(job_id: str, status: str = "completed") -> dict[str, Any]:
    """scout-one's completion, naming `job_id` with `status`."""
    done = copy.deepcopy(_job()["one_done"])
    report = _result(done)["structuredContent"]
    report.update(job_id=job_id, status=status)
    _result(done)["content"] = [{"type": "text", "text": json.dumps(report)}]
    return done


def _cancel_steps(job_id: str, status: str = "cancelled") -> list[dict[str, Any]]:
    """The client's cancel of `job_id` and the bridge's reply, from `bridge_job2`."""
    ask, reply = copy.deepcopy(_job2()["cancel"])
    ask["msg"]["params"]["arguments"]["job_id"] = job_id
    report = reply["msg"]["result"]["structuredContent"]
    report.update(job_id=job_id, status=status, line="")
    reply["msg"]["result"]["content"] = [{"type": "text", "text": json.dumps(report)}]
    return [ask, reply]


async def _both_found(s: Session) -> dict[str, str]:
    found: dict[str, str] = {}
    while len(found) < 2:
        got = await s.until(_has_job())
        assert got, found
        found[got[-1].task_id] = got[-1].job_id
    return found


async def test_a_job_id_from_codex_that_another_call_holds_from_a_log_is_swapped(tmp_path: Path) -> None:
    state = tmp_path / "state"
    steps, first = _twins(GATE + [_done_as("claude-11110002")])
    s = Session(tmp_path, steps, bridge_state_dir=state, close_cancel_seconds=0.3)
    await s.ready()
    await s.orch.send("two at once")
    await s.until(_is_task(TWIN, "started"))
    logs = [write_log(state, "claude-11110001", started_at=_iso(0)), write_log(state, "claude-11110002", started_at=_iso(1))]
    assert await _both_found(s) == {first: "claude-11110001", TWIN: "claude-11110002"}
    await s.orch.refresh_usage()  # Codex says the first call's job is claude-11110002
    rest = await s.until(lambda e: isinstance(e, TurnEnded))
    assert [(e.state, e.job_id) for e in _tasks(rest, first)] == [("finished", "claude-11110002")]
    assert [(e.state, e.job_id) for e in _tasks(rest, TWIN)] == [("progress", "claude-11110001")]
    tasks = s.orch._bridge.tasks
    assert (tasks[first].job_id, tasks[TWIN].job_id) == ("claude-11110002", "claude-11110001")
    await s.close()
    for log in logs:
        log.end("cancelled", None)


async def test_a_cancel_reply_ends_the_task_that_holds_its_job_when_it_comes(tmp_path: Path) -> None:
    state = tmp_path / "state"
    ask, reply = _cancel_steps("claude-11110002")
    steps, first = _twins([ask] + GATE + [_done_as("claude-11110002", "running"), reply])
    s = Session(tmp_path, steps, bridge_state_dir=state, close_cancel_seconds=0.3)
    await s.ready()
    await s.orch.send("two at once")
    await s.until(_is_task(TWIN, "started"))
    logs = [write_log(state, "claude-11110001", started_at=_iso(0)), write_log(state, "claude-11110002", started_at=_iso(1))]
    assert (await _both_found(s))[TWIN] == "claude-11110002"
    await s.orch.stop_task(TWIN)  # the cancel of claude-11110002 is written
    await s.orch.refresh_usage()  # then Codex says that job is the first call's, and the cancel's reply comes
    await s.until(_is_task(first, "stopped"))
    rest = await s.until(lambda e: isinstance(e, TurnEnded))
    assert [(e.state, e.job_id) for e in _ends(s.events)] == [("stopped", "claude-11110002")]
    assert _ends(s.events)[0].task_id == first and not _ends(rest)
    assert s.orch._bridge.tasks[TWIN].job_id == "claude-11110001" and not s.orch._bridge.tasks[TWIN].ended
    assert not _of(s.events, CallFailed) and s.records("mismatch") == []
    await s.close()
    for log in logs:
        log.end("cancelled", None)


async def test_logs_of_calls_with_the_same_arguments_go_by_when_they_started_not_when_they_were_seen(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bridge_tasks, "MATCH_TWINS_SECONDS", WAIT)  # the second log comes well inside it
    state = tmp_path / "state"
    steps, first = _twins(GATE)
    s = Session(tmp_path, steps, bridge_state_dir=state, close_cancel_seconds=0.3)
    await s.ready()
    await s.orch.send("two at once")
    await s.until(_is_task(TWIN, "started"))
    later = write_log(state, "claude-22220001", started_at=_iso(1))  # seen first, started second
    await until(lambda: "claude-22220001.jsonl" in s.orch._bridge._headers)
    assert [t.job_id for t in s.orch._bridge.tasks.values()] == [None, None]  # one log, two calls: it waits
    earlier = write_log(state, "claude-22220009", started_at=_iso(0))
    assert await _both_found(s) == {first: "claude-22220009", TWIN: "claude-22220001"}
    await s.orch.refresh_usage()
    await s.until(lambda e: isinstance(e, TurnEnded))
    await s.close()
    for log in (later, earlier):
        log.end("cancelled", None)


# --- build 8, second pass: a log that is lost, a header that cannot be read --------------------------


def _truncate(path: Path) -> None:
    """Empties a log the bridge's writer still has open: a reader sees it replaced by a shorter file."""
    with open(path, "wb"):
        pass


async def _waited_and_found(tmp_path: Path) -> tuple[Session, TaskUpdated, StreamLog]:
    state = tmp_path / "state"
    s = Session(tmp_path, _job2()["start"] + _job2()["turn_b"], bridge_state_dir=state)
    await s.ready()
    await s.orch.send("start one and wait")
    started = (await s.until(_is_task(state="started", name="scout-wait")))[-1]
    log = write_log(state, "claude-5e6f7a8b", label="scout-wait", prompt=PROMPT_MANY)
    log.out(claude_init())
    await s.until(_is_task(started.task_id, "progress", detail="claude session started"))
    return s, started, log


async def test_a_stopped_turns_run_whose_log_is_lost_ends_stopped(tmp_path: Path) -> None:
    s, started, log = await _waited_and_found(tmp_path)
    await s.orch.interrupt()
    rest = await s.until(lambda e: isinstance(e, TurnEnded))
    assert not _ends(rest)  # its log will say how it ended
    _truncate(stream_path(tmp_path / "state", "claude-5e6f7a8b"))
    end = (await s.until(_is_task(started.task_id, "stopped")))[-1]
    assert (end.detail, end.job_id) == ("Stopped with its turn", "claude-5e6f7a8b")
    await s.close()
    log.end("cancelled", None)


async def test_a_run_whose_log_was_lost_says_so_and_ends_stopped_when_its_turn_is_stopped(tmp_path: Path) -> None:
    s, started, log = await _waited_and_found(tmp_path)
    _truncate(stream_path(tmp_path / "state", "claude-5e6f7a8b"))
    said = (await s.until(lambda e: _is_task(started.task_id, "progress")(e) and "no longer followed" in (e.detail or "")))
    assert said and not _ends(said)  # not stopped: Codex still waits on the call, and its result can end it
    await s.orch.interrupt()
    rest = await s.until(lambda e: isinstance(e, TurnEnded))
    assert [(e.state, e.detail, e.task_id) for e in _ends(rest)] == [("stopped", "Stopped with its turn",
                                                                       started.task_id)]
    await s.close()
    log.end("cancelled", None)


async def test_a_follower_stopped_when_its_job_id_changes_is_awaited_at_shut(tmp_path: Path) -> None:
    sent: list[TaskUpdated] = []
    tasks = bridge_tasks.BridgeTasks(sent.append, lambda call, message: None, lambda job_id, on_reply: None,
                                     tmp_path / "state")
    item = copy.deepcopy(_job()["steps"][_job()["one_started"]]["msg"]["params"]["item"])
    tasks.on_item("item/started", item, "turn-1")
    task = tasks.tasks[item["id"]]
    tasks._learn(task, "claude-0000aaaa", wire=False)
    old = task.follower
    assert old is not None and not old.done()
    tasks._learn(task, SCOUT_ONE_JOB, wire=True)
    assert old in tasks._watchers()  # stopped, not dropped
    tasks.shut()
    await tasks.wait_shut()
    assert old.done() and not tasks._watchers()


async def test_a_log_whose_header_cannot_be_read_is_skipped_and_the_search_goes_on(tmp_path: Path) -> None:
    state = tmp_path / "state"
    s = Session(tmp_path, _in_turn(gate=True), bridge_state_dir=state)
    await s.ready()
    await s.orch.send("go")
    started = (await s.until(_is_task(state="started")))[-1]
    bad = write_log(state, "claude-0000dddd", started_at="0001-01-01T00:00:00")  # no time on this platform
    odd = write_log(state, "claude-0000eeee", label=None, prompt=PROMPT_ONE)
    s.orch._bridge._headers["claude-0000ffff.jsonl"] = ["not", "an", "object"]  # type: ignore[assignment]
    await until(lambda: "claude-0000dddd.jsonl" in s.orch._bridge._headers)
    log = write_log(state, SCOUT_ONE_JOB)
    got = await s.until(_has_job(started.task_id))
    assert (got[-1].state, got[-1].job_id) == ("progress", SCOUT_ONE_JOB)
    await s.orch.refresh_usage()
    await s.until(lambda e: isinstance(e, TurnEnded))
    for each in (bad, odd, log):
        each.end("completed", 0)
    await s.close()


# --- build 8, second pass: a result that brings what the row did not have ----------------------------


async def test_a_run_result_that_brings_the_model_the_call_left_out_is_sent_on(tmp_path: Path) -> None:
    state = tmp_path / "state"
    steps = _in_turn(gate=True)
    for method in ("item/started", "item/completed"):
        steps[_run(steps, method, "scout-one")]["msg"]["params"]["item"]["arguments"].pop("model")
    done = steps[_run(steps, "item/completed", "scout-one")]
    _result(done)["structuredContent"]["status"] = "running"  # the wait ran out: a receipt, the job runs on
    assert _result(done)["structuredContent"]["model"]
    model = _result(done)["structuredContent"]["model"]
    s = Session(tmp_path, steps, bridge_state_dir=state, close_cancel_seconds=0.3)
    await s.ready()
    await s.orch.send("go")
    started = (await s.until(_is_task(state="started")))[-1]
    log = write_log(state, SCOUT_ONE_JOB)
    found = (await s.until(_has_job(started.task_id)))[-1]
    assert found.model is None
    await s.orch.refresh_usage()
    rest = await s.until(lambda e: isinstance(e, TurnEnded))
    assert [(e.state, e.job_id, e.model) for e in _tasks(rest, started.task_id)] == [("progress", SCOUT_ONE_JOB, model)]
    await s.close()
    log.end("cancelled", None)


# --- build 8, second pass: close -----------------------------------------------------------------------


async def test_close_reads_a_receipt_already_on_its_way_and_cancels_its_job(tmp_path: Path) -> None:
    job2 = _job2()
    turn_a = job2["turn_a"]
    receipt = _run(turn_a, "item/completed", "scout-idle")
    steps = job2["start"] + turn_a[:_run(turn_a, "item/started", "scout-idle") + 1] + GATE + [turn_a[receipt]]
    s = Session(tmp_path, steps + job2["cancel"])
    await s.ready()
    await s.orch.send("start one")
    task = (await s.until(_is_task(state="started")))[-1]
    await s.orch.refresh_usage()  # the receipt comes once this is answered: after close() has begun
    rest = await s.close()
    assert [(e.state, e.job_id) for e in _tasks(rest)] == [("progress", IDLE_JOB), ("stopped", IDLE_JOB)]
    assert _tasks(rest)[0].task_id == task.task_id
    assert s.params(TOOL_CALL) == [{"threadId": THREAD, "server": "agent-bridge", "tool": "cancel",
                                    "arguments": {"job_id": IDLE_JOB}}]
    assert not _of(rest, CallFailed) and not _activity(rest) and isinstance(rest[-1], SessionEnded)


async def test_close_cancels_a_job_whose_log_is_found_while_it_waits(tmp_path: Path) -> None:
    state = tmp_path / "state"
    job = _job()
    s1 = job["one_started"] - job["t1"]
    s = Session(tmp_path, job["start"] + job["turn1"][:s1 + 1] + _cancel_steps(SCOUT_ONE_JOB), bridge_state_dir=state)
    await s.ready()
    await s.orch.send("one")
    task = (await s.until(_is_task(state="started")))[-1]
    closing = asyncio.create_task(s.close())
    await until(lambda: s.orch._bridge.closing)
    log = write_log(state, SCOUT_ONE_JOB)
    rest = await closing
    assert [(e.state, e.job_id) for e in _tasks(rest, task.task_id)] == [("progress", SCOUT_ONE_JOB),
                                                                         ("stopped", SCOUT_ONE_JOB)]
    assert [p["arguments"] for p in s.params(TOOL_CALL)] == [{"job_id": SCOUT_ONE_JOB}]
    assert not _of(rest, CallFailed)
    log.end("cancelled", None)


async def test_a_cancel_at_close_that_codex_dies_before_answering_is_said(tmp_path: Path) -> None:
    job2 = _job2()
    s = Session(tmp_path, job2["start"] + job2["turn_a"] + job2["cancel"][:1] + [{"dir": "exit", "code": 3}])
    await s.ready()
    await s.turn("start one")
    rest = await s.close()
    failed, = _of(rest, CallFailed)
    assert failed.call == "close" and "scout-idle" in failed.message and "Codex ended" in failed.message
    assert not _ends(rest) and isinstance(rest[-1], SessionEnded)


@pytest.mark.parametrize("how", ["error", "is_error"])
async def test_a_refused_cancel_for_a_task_that_has_ended_meanwhile_says_nothing(tmp_path: Path, how: str) -> None:
    from test_chat_codex import MARK, _marked

    job2 = _job2()
    turn_a = job2["turn_a"]
    ask, reply = copy.deepcopy(job2["cancel"])
    if how == "error":
        reply["msg"] = {"id": reply["msg"]["id"], "error": {"code": -32603, "message": "tool call failed"}}
    else:
        reply["msg"]["result"] = {"content": [{"type": "text", "text": "Not this window's job."}], "isError": True}
    own = copy.deepcopy(turn_a[_run(turn_a, "item/completed", "scout-idle")])  # Codex's own cancel, between turns
    own["msg"]["params"]["item"].update(id="exec-00000000-0000-7000-8000-000000000078", tool="cancel",
                                        arguments={"job_id": IDLE_JOB}, result=job2["cancel"][1]["msg"]["result"])
    s = Session(tmp_path, job2["start"] + turn_a + [ask, own, reply, MARK], close_cancel_seconds=0.3)
    await s.ready()
    task = _tasks(await s.turn("start one"))[-1]
    await s.orch.stop_task(task.task_id)
    got = await s.until(_marked)
    assert got and _marked(got[-1])
    assert [(e.state, e.job_id) for e in _ends(got)] == [("stopped", IDLE_JOB)]
    assert not _of(got, CallFailed)
    await s.close()


# --- build 8, second pass: Stop cancels the jobs of the stopped turn -----------------------------------


def _stopped_after_receipt(after: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Start-up and turn A of `bridge_job2` up to scout-idle's receipt (the turn still running), then Stop as
    turn B captured it (its `turn/interrupt` and the interrupted end, under turn A's id), then `after`."""
    job2 = _job2()
    turn_a, turn_b = job2["turn_a"], job2["turn_b"]
    a_id = turn_a[_at(turn_a, _method("turn/started"))]["msg"]["params"]["turn"]["id"]
    b_id = turn_b[_at(turn_b, _method("turn/started"))]["msg"]["params"]["turn"]["id"]
    stop, end = _at(turn_b, _method("turn/interrupt")), _at(turn_b, _method("turn/completed"))
    tail = json.loads(json.dumps(turn_b[stop:end + 1]).replace(b_id, a_id))
    return job2["start"] + turn_a[:_run(turn_a, "item/completed", "scout-idle") + 1] + tail + after


async def test_stop_cancels_a_running_job_the_stopped_turn_started(tmp_path: Path) -> None:
    s = Session(tmp_path, _stopped_after_receipt(_job2()["cancel"]))
    await s.ready()
    await s.orch.send("start one")
    task = (await s.until(_has_job()))[-1]
    await s.orch.interrupt()
    rest = await s.until(_is_task(task.task_id, "stopped"))
    turn_end = [e for e in rest if isinstance(e, TurnEnded)]
    assert turn_end and turn_end[0].status == "interrupted"
    assert (rest[-1].job_id, rest[-1].detail) == (IDLE_JOB, f"{TASK_LABEL} cancelled")
    assert s.params(TOOL_CALL) == [{"threadId": THREAD, "server": "agent-bridge", "tool": "cancel",
                                    "arguments": {"job_id": IDLE_JOB}}]
    assert not _of(s.events, CallFailed) and s.records("mismatch") == []
    await s.close()


async def test_a_refused_cancel_at_stop_is_one_call_failed_naming_the_task(tmp_path: Path) -> None:
    ask, reply = copy.deepcopy(_job2()["cancel"])
    reply["msg"] = {"id": reply["msg"]["id"], "error": {"code": -32603, "message": "tool call failed"}}
    s = Session(tmp_path, _stopped_after_receipt([ask, reply]), close_cancel_seconds=0.3)
    await s.ready()
    await s.orch.send("start one")
    task = (await s.until(_has_job()))[-1]
    await s.orch.interrupt()
    got = await s.until(lambda e: isinstance(e, CallFailed))
    failed = got[-1]
    assert failed.call == "interrupt" and "scout-idle" in failed.message and "tool call failed" in failed.message
    assert not _ends(s.events, task.task_id)
    await s.close()


async def test_stop_leaves_the_job_of_an_earlier_turn_running(tmp_path: Path) -> None:
    job2 = _job2()
    s = Session(tmp_path, job2["start"] + job2["turn_a"] + job2["turn_b"], close_cancel_seconds=0.3)
    await s.ready()
    idle = _tasks(await s.turn("start one"))[-1]
    await s.orch.send("start one and wait")
    await s.until(_is_task(state="started", name="scout-wait"))
    await s.orch.interrupt()
    await s.until(lambda e: isinstance(e, TurnEnded))
    assert [m for d, m in s.wire if d == "out" and m.get("method") == TOOL_CALL] == []
    assert not _ends(s.events, idle.task_id)
    await s.close()


async def test_a_job_of_the_stopped_turn_found_in_the_logs_after_stop_is_cancelled_then(tmp_path: Path) -> None:
    state = tmp_path / "state"
    job2 = _job2()
    s = Session(tmp_path, job2["start"] + job2["turn_b"] + _cancel_steps("claude-5e6f7a8b"), bridge_state_dir=state)
    await s.ready()
    await s.orch.send("start one and wait")
    started = (await s.until(_is_task(state="started", name="scout-wait")))[-1]
    await s.orch.interrupt()
    rest = await s.until(lambda e: isinstance(e, TurnEnded))
    assert rest[-1].status == "interrupted" and not _ends(rest) and s.params(TOOL_CALL) == []
    log = write_log(state, "claude-5e6f7a8b", label="scout-wait", prompt=PROMPT_MANY)
    end = (await s.until(_is_task(started.task_id, "stopped")))[-1]
    assert (end.job_id, end.detail) == ("claude-5e6f7a8b", f"{TASK_LABEL} cancelled")
    assert [p["arguments"] for p in s.params(TOOL_CALL)] == [{"job_id": "claude-5e6f7a8b"}]
    assert not _of(s.events, CallFailed) and s.records("mismatch") == []
    await s.close()
    log.end("cancelled", None)


async def test_stop_with_the_plan_approval_open_cancels_the_job_the_planning_turn_started(tmp_path: Path) -> None:
    from test_chat_codex import _plan_flow, _plan_open

    p, job2 = _plan_flow(), _job2()
    turn_a = job2["turn_a"]
    run = [turn_a[_run(turn_a, "item/started", "scout-idle")], turn_a[_run(turn_a, "item/completed", "scout-idle")]]
    planning = p["A"]
    end = _at(planning, _method("turn/completed"))
    s = Session(tmp_path, p["start"] + p["enter"] + planning[:end] + run + planning[end:] + job2["cancel"])
    _, plan = await _plan_open(s)
    task = next(t for t in _tasks(s.events) if t.job_id == IDLE_JOB)
    await s.orch.interrupt()  # no Codex turn runs: the abc turn ends here
    rest = await s.until(_is_task(task.task_id, "stopped"))
    assert [e.status for e in rest if isinstance(e, TurnEnded)] == ["interrupted"]
    assert (rest[-1].job_id, rest[-1].detail) == (IDLE_JOB, f"{TASK_LABEL} cancelled")
    assert s.params(TOOL_CALL) == [{"threadId": THREAD, "server": "agent-bridge", "tool": "cancel",
                                    "arguments": {"job_id": IDLE_JOB}}]
    assert s.params("turn/interrupt") == [] and not _of(s.events, CallFailed)
    await s.close()


async def test_a_call_that_loses_its_log_to_codexs_word_with_none_to_swap_looks_again(tmp_path: Path) -> None:
    """A run that returns at once and a waited run with the same arguments: the waited one may take the other's
    log first. When the receipt names that job, the waited run has no log to take in its place: it looks again,
    says nothing meanwhile, and takes its own log when it is written."""
    state = tmp_path / "state"
    sent: list[TaskUpdated] = []
    tasks = bridge_tasks.BridgeTasks(sent.append, lambda call, message: None, lambda job_id, on_reply: None, state)
    steps = _steps("bridge_job")
    waited = copy.deepcopy(steps[_run(steps, "item/started", "scout-one")]["msg"]["params"]["item"])
    at_once = copy.deepcopy(waited)
    at_once["id"] = "exec-00000000-0000-7000-8000-000000000067"
    at_once["arguments"].pop("wait_seconds")
    tasks.on_item("item/started", waited, "turn-1")
    tasks.on_item("item/started", at_once, "turn-1")
    other = write_log(state, "claude-0000aaaa", started_at=_iso(0))  # the at-once run's job
    await until(lambda: tasks.tasks[waited["id"]].job_id == "claude-0000aaaa")
    receipt = copy.deepcopy(at_once)
    receipt.update(status="completed", result={"structuredContent": {"job_id": "claude-0000aaaa", "status": "running",
                                                                    "backend": "claude", "model": "haiku"}})
    before = len(sent)
    tasks.on_item("item/completed", receipt, "turn-1")
    waiting = tasks.tasks[waited["id"]]
    assert (waiting.job_id, waiting.matching) == (None, True)
    assert tasks.tasks[at_once["id"]].job_id == "claude-0000aaaa"
    assert [(e.task_id, e.job_id) for e in sent[before:]] == [(at_once["id"], "claude-0000aaaa")]
    own = write_log(state, SCOUT_ONE_JOB, started_at=_iso(1))
    await until(lambda: waiting.job_id is not None)
    assert waiting.job_id == SCOUT_ONE_JOB and sent[-1].task_id == waited["id"] and sent[-1].job_id == SCOUT_ONE_JOB
    tasks.shut()
    await tasks.wait_shut()
    for log in (other, own):
        log.end("completed", 0)


async def test_a_call_whose_header_cannot_be_worked_out_does_not_stop_the_search_for_the_others(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real = bridge_tasks.expected_header

    def expected(arguments: dict[str, Any]) -> dict[str, Any] | None:
        if arguments.get("label") == "broken":
            raise RuntimeError("cannot work it out")
        return real(arguments)

    monkeypatch.setattr(bridge_tasks, "expected_header", expected)
    state = tmp_path / "state"
    job = _job()
    s1 = job["one_started"] - job["t1"]
    turn = job["turn1"]
    broken = copy.deepcopy(turn[s1])
    broken["msg"]["params"]["item"].update(id="exec-00000000-0000-7000-8000-000000000068")
    broken["msg"]["params"]["item"]["arguments"]["label"] = "broken"
    s = Session(tmp_path, job["start"] + turn[:s1] + [broken] + turn[s1:s1 + 1] + GATE + turn[s1 + 1:],
                bridge_state_dir=state, close_cancel_seconds=0.3)
    await s.ready()
    await s.orch.send("two")
    good = (await s.until(_is_task(state="started", name="scout-one")))[-1]
    log = write_log(state, SCOUT_ONE_JOB)
    got = await s.until(_has_job(good.task_id))
    assert got and got[-1].job_id == SCOUT_ONE_JOB
    assert not s.orch._bridge.tasks["exec-00000000-0000-7000-8000-000000000068"].matching  # given up at once
    await s.orch.refresh_usage()
    await s.until(lambda e: isinstance(e, TurnEnded))
    await s.close()
    log.end("completed", 0)


async def test_close_does_not_wait_for_a_search_that_is_no_longer_young(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bridge_tasks, "MATCH_FAST_SECONDS", 0.0)  # every search counts as old at once
    job = _job()
    s1 = job["one_started"] - job["t1"]
    s = Session(tmp_path, job["start"] + job["turn1"][:s1 + 1], bridge_state_dir=tmp_path / "state",
                close_cancel_seconds=WAIT)
    await s.ready()
    await s.orch.send("one")
    await s.until(_is_task(state="started"))
    loop = asyncio.get_running_loop()
    began = loop.time()
    rest = await s.close()
    assert loop.time() - began < WAIT / 3 and isinstance(rest[-1], SessionEnded)
    assert s.params(TOOL_CALL) == []


async def test_close_stops_waiting_when_codex_dies_even_with_a_search_still_young(tmp_path: Path) -> None:
    job, job2 = _job(), _job2()
    s1 = job["one_started"] - job["t1"]
    turn_a = job2["turn_a"]
    at_once = [turn_a[_run(turn_a, "item/started", "scout-idle")], turn_a[_run(turn_a, "item/completed", "scout-idle")]]
    steps = job["start"] + job["turn1"][:s1 + 1] + at_once + job2["cancel"][:1] + [{"dir": "exit", "code": 3}]
    s = Session(tmp_path, steps, bridge_state_dir=tmp_path / "state", close_cancel_seconds=WAIT)
    await s.ready()
    await s.orch.send("two")
    await s.until(_has_job())
    loop = asyncio.get_running_loop()
    began = loop.time()
    rest = await s.close()
    assert loop.time() - began < WAIT / 3
    failed, = _of(rest, CallFailed)
    assert failed.call == "close" and "scout-idle" in failed.message and "Codex ended" in failed.message

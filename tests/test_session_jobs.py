"""Sub-agents and bridge jobs in the conversation behind abc's window (`session.py`, `follow.py`): stopping one, a
bridge job's log followed while its transcript is open, an answer, rows let go at a switch, and which launches start
without a question. Against `ScriptedOrchestrator`, with job logs written as the bridge writes them in a temp state
folder. These carry over what the old window's sub-agent, launch and job row tests checked of this side."""

import json

import pytest

from agent_bridge.chat import launches
from agent_bridge.chat.contract import (
    Activity, ApprovalOption, ApprovalRequested, OrchestratorError, SessionReady, TaskActivity, TaskAnswer,
    TaskUpdated)
from agent_bridge.chat.scripted import NEW, ScriptedOrchestrator
from agent_bridge.stream_log import StreamLog, stream_path
from test_session import READY, Starter, make, ready, turn, until_true  # noqa: F401 - `make` is a fixture

RUN = "mcp__agent-bridge__run"
HYDROGEN = {"backend": "neon", "model": "gemini-4-hydrogen", "prompt": "Read calc.py and explain it."}


def job_log(state, job_id):
    log = StreamLog(stream_path(state, job_id))
    log.start({"job_id": job_id, "backend": "claude", "cli": "claude", "model": "small-model", "effort": "low",
               "label": "reviewer", "prompt": "Review the diff.\nBe brief."})
    return log


def said(text, message_id):
    return json.dumps({"type": "assistant", "message": {"id": message_id, "content": [{"type": "text", "text": text}]}})


def bridge_task(task_id="k1", job_id="claude-aa11", state="started", **fields):
    values = dict(kind="bridge", label="agent-bridge/run", backend="claude", job_id=job_id, name="reviewer")
    values.update(fields)
    return TaskUpdated(task_id, state, **values)


def texts(window, task_id="k1"):
    return [getattr(e.event, "text", None) for e in window.of(TaskActivity) if e.task_id == task_id]


async def started(make, tmp_path, agent):
    one, window = await make(Starter(tmp_path, claude=[agent]))
    await window.until(SessionReady)
    return one, window


async def test_stop_goes_to_the_route_for_that_task_and_a_route_that_cannot_says_so(make, tmp_path):
    agent = ScriptedOrchestrator(ready(stop_task=True))
    one, window = await started(make, tmp_path, agent)
    agent.push(bridge_task())
    await window.until(TaskUpdated)
    await one.stop_task("k1")
    assert [c.args for c in agent.calls if c.name == "stop_task"] == [("k1",)]
    await one.close()
    other = ScriptedOrchestrator(READY)

    async def cannot(task_id):
        raise OrchestratorError("This session cannot stop a task.")

    other.stop_task = cannot
    two, window = await started(make, tmp_path, other)
    other.push(bridge_task())
    await window.until(TaskUpdated)
    with pytest.raises(OrchestratorError, match="cannot stop a task"):
        await two.stop_task("k1")
    await two.close()


async def test_an_open_running_job_with_no_log_yet_is_waited_for_and_an_ended_one_says_there_is_none(make, tmp_path):
    state = tmp_path / "state"
    agent = ScriptedOrchestrator(READY)
    one, window = await started(make, tmp_path, agent)
    agent.push(bridge_task())
    await window.until(TaskUpdated)
    await one.open_task("k1")
    await until_true(lambda: any(t and t.startswith("Waiting for the log of job claude-aa11") for t in texts(window)))
    job_log(state, "claude-aa11").out(said("Here now.", "m1"))
    await until_true(lambda: "Here now." in texts(window))
    await one.close()
    other = ScriptedOrchestrator(READY)
    two, window = await started(make, tmp_path, other)
    other.push(bridge_task(job_id="claude-cc33"), bridge_task(job_id="claude-cc33", state="finished"))
    await window.until(TaskUpdated, 2)
    await two.open_task("k1")
    await until_true(lambda: any(t and t.startswith("There is no stream log for job claude-cc33")
                                 for t in texts(window)))
    await two.close()


async def test_an_open_transcript_follows_its_row_when_the_rows_job_id_changes(make, tmp_path):
    state = tmp_path / "state"
    first, second = job_log(state, "claude-aa11"), job_log(state, "claude-bb22")
    first.out(said("The other job's words.", "m1"))
    second.out(said("This row's own words.", "m2"))
    agent = ScriptedOrchestrator(READY)
    one, window = await started(make, tmp_path, agent)
    agent.push(bridge_task(job_id="claude-aa11"))
    await window.until(TaskUpdated)
    await one.open_task("k1")
    await until_true(lambda: "The other job's words." in texts(window))
    agent.push(bridge_task(job_id="claude-bb22", state="progress"))
    await until_true(lambda: "This row's own words." in texts(window))
    first.out(said("Later words of the other job.", "m3"))
    second.out(said("Later words of this row's job.", "m4"))
    await until_true(lambda: "Later words of this row's job." in texts(window))
    assert "Later words of the other job." not in texts(window)
    await one.close()


async def test_a_sub_agents_answer_is_told_as_its_own_and_a_switch_lets_go_of_the_old_sessions_tasks(make, tmp_path):
    agent = ScriptedOrchestrator(ready(sessions=True), switches={NEW: []})
    one, window = await started(make, tmp_path, agent)
    agent.push(TaskUpdated("c1", "started", kind="agent", backend="codex", name="Einstein"),
               TaskAnswer("c1", "alpha\nsecond line", "Einstein", "alpha"),
               TaskUpdated("c1", "finished", kind="agent", backend="codex", name="Einstein"))
    answer = await window.until(TaskAnswer)
    assert answer.text == "alpha\nsecond line" and not [e for e in window.of(Activity) if "alpha" in str(e)]
    await window.until(TaskUpdated, 2)
    assert "c1" in one.tasks.known
    await one.submit("/clear")
    await window.until(SessionReady, 2)
    assert one.tasks.known == {}
    await one.close()


@pytest.mark.parametrize("more,quiet", [({}, True), ({"mode": "read_only", "cwd": "sub"}, True),
                                        ({"mode": "edit"}, False), ({"cwd": ".."}, False),
                                        ({"cwd": "//server/share"}, False), ({"extra_dirs": ["C:/other"]}, False),
                                        ({"resume_from": "codex-1"}, False), ({"something_new": True}, False)])
async def test_only_an_agent_that_just_reads_here_starts_without_a_question(make, tmp_path, more, quiet):
    options = (ApprovalOption("y", "Yes", "allow_once"), ApprovalOption("n", "No", "deny"))
    request = ApprovalRequested("r1", "mcp", "agent-bridge: Run", options, RUN, {**HYDROGEN, **more})
    agent = ScriptedOrchestrator(READY, [turn("t", request)])
    one, window = await started(make, tmp_path, agent)
    await one.submit("go")
    await until_true(lambda: window.of(ApprovalRequested) or [c for c in agent.calls if c.name == "answer"])
    assert bool(window.of(ApprovalRequested)) is not quiet
    assert [c.args[:2] for c in agent.calls if c.name == "answer"] == ([("r1", "y")] if quiet else [])
    await one.close()


async def test_a_job_that_runs_on_another_model_says_so_and_a_failed_ones_row_holds_no_raw_report(make, tmp_path):
    agent = ScriptedOrchestrator(READY)
    one, window = await started(make, tmp_path, agent)
    agent.push(bridge_task(backend="codex", model="luna", ran_on="gpt-6.3-astra"))
    row = await window.until(TaskUpdated)
    assert row.backend == launches.who("codex", "luna", "gpt-6.3-astra") and "(asked for " in row.backend
    agent.push(bridge_task(backend="codex", state="failed", detail='{"line":"codex · low", "error": "404"}'))
    failed = await window.until(TaskUpdated, 2)
    assert "{" not in (failed.detail or "") and "404" not in (failed.detail or "")
    await one.close()


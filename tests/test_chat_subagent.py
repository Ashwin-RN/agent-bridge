"""Sub-agents in the chat screen: their names, the keyboard on their rows, an open transcript, Stop.

The stream logs are written here with the bridge's own writer into a temporary state folder, with
made-up content. No test starts a real CLI, and none sleeps for a fixed time.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from test_chat_claude import Session, _of, _ready

from agent_bridge.chat.contract import ApprovalRequested, TaskUpdated
from agent_bridge.chat.job_log import JobLog, JobNote, JobPrompt, collapse
from agent_bridge.stream_events import StreamEvent, StreamGone
from agent_bridge.stream_log import StreamLog, stream_path


@pytest.fixture(autouse=True)
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "state"
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(folder))
    return folder


def job_log(state: Path, job_id: str, *, cli: str = "claude", label: str | None = "reviewer",
            prompt: str = "Review the diff.\nBe brief.") -> StreamLog:
    log = StreamLog(stream_path(state, job_id))
    log.start({"job_id": job_id, "backend": "claude", "cli": cli, "model": "small-model", "effort": "low",
               "label": label, "prompt": prompt})
    return log


def tool(name: str, use_id: str, **tool_input: object) -> str:
    block = {"type": "tool_use", "id": use_id, "name": name, "input": tool_input}
    return json.dumps({"type": "assistant", "message": {"id": f"m-{use_id}", "content": [block]}})


def result(use_id: str, text: str) -> str:
    block = {"type": "tool_result", "tool_use_id": use_id, "content": text}
    return json.dumps({"type": "user", "message": {"content": [block]}})


# --- the Claude route names the sub-agent --------------------------------------------------------


async def test_claude_bridge_task_carries_the_sub_agents_name_and_model(tmp_path: Path) -> None:
    s = Session(tmp_path, "late")
    await _ready(s)
    await s.orch.send("Start a bridge job.")
    run = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    await s.orch.answer(run.request_id, "allow")
    await s.until(lambda e: isinstance(e, TaskUpdated) and e.state == "finished")
    tasks = _of(s.events, TaskUpdated)
    assert all(t.name == "late-claude" and t.model == "haiku" for t in tasks)  # the run call's label and model
    assert tasks[0].label == "agent-bridge/run"  # the route's own word for the task is kept beside it
    await s.close()


async def test_claude_says_the_job_id_as_soon_as_the_run_result_gives_it(tmp_path: Path) -> None:
    s = Session(tmp_path, "late")
    await _ready(s)
    await s.orch.send("Start a bridge job.")
    run = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    await s.orch.answer(run.request_id, "allow")
    await s.until(lambda e: isinstance(e, TaskUpdated) and e.state == "progress" and e.detail)
    tasks = _of(s.events, TaskUpdated)
    assert tasks[0].state == "started" and tasks[0].job_id is None  # the task starts before its job id is known
    told = tasks[1]
    assert told.state == "progress" and told.job_id == "claude-0a1b2c3d" and told.detail is None  # not a progress line
    assert told.name == "late-claude" and told.item_id == tasks[0].item_id
    await s.close()


# --- reading a job's log --------------------------------------------------------------------------


def test_job_log_reads_what_the_bridge_wrote(state: Path) -> None:
    writer = job_log(state, "claude-aa11", prompt="\n".join(f"line {n}" for n in range(30)))
    reader = JobLog(state, "claude-aa11")
    first = reader.poll()
    assert isinstance(first[0], JobPrompt)
    assert first[0].text.splitlines()[0] == "line 0" and first[0].text.splitlines()[-1] == "… 18 more lines"
    facts = reader.facts
    assert (facts.backend, facts.model, facts.effort, facts.label) == ("claude", "small-model", "low", "reviewer")
    assert reader.poll() == [] and not reader.ended

    writer.out(tool("Read", "t1", file_path="a.py"))
    writer.out(result("t1", "one\ntwo"))
    writer.err("a warning from the CLI\n")
    got = reader.poll()
    assert [(e.kind, e.tool) for e in got if isinstance(e, StreamEvent)] == [("tool_call", "Read"), ("tool_result", "Read")]
    assert JobNote("stderr: a warning from the CLI") in got

    writer.end("failed", 3)
    (end,) = reader.poll()
    assert isinstance(end, JobNote) and end.error and end.text.startswith("Job ended: failed, exit code 3")
    assert reader.ended and facts.status == "failed" and facts.exit_code == 3


def test_job_log_shows_an_unknown_format_as_plain_lines(state: Path) -> None:
    writer = job_log(state, "other-1", cli="some-new-cli")
    writer.out("first raw line")
    writer.out("   ")
    reader = JobLog(state, "other-1")
    got = reader.poll()
    assert isinstance(got[0], JobPrompt) and isinstance(got[1], JobNote) and "not known here" in got[1].text
    assert got[2:] == [JobNote("first raw line")]


def test_job_log_refuses_a_name_that_is_not_a_job_id(state: Path) -> None:
    for bad in ("", "../bridge", ".hidden", "a/b", "a\\b"):
        with pytest.raises(ValueError):
            JobLog(state, bad)
    with pytest.raises(FileNotFoundError):
        JobLog(state, "claude-none").poll()


def test_job_log_says_when_the_file_goes_away(state: Path) -> None:
    writer = job_log(state, "claude-gone")
    reader = JobLog(state, "claude-gone")
    assert reader.poll()
    writer.end("completed", 0)
    stream_path(state, "claude-gone").unlink()
    with pytest.raises(StreamGone):
        reader.poll()


def test_collapse_joins_the_pieces_of_a_text() -> None:
    def ev(kind: str, text: str, item_id: str | None = None) -> StreamEvent:
        return StreamEvent(kind, text=text, item_id=item_id)

    step = StreamEvent("tool_call", tool="Read", item_id="t1")
    items = [
        ev("message_delta", "Hel", "m1"), ev("thinking_delta", "hm", "th1"), ev("message_delta", "lo", "m1"),
        ev("message", "Hello.", "m1"),  # the whole text takes the place of its pieces, where they were
        ev("message_delta", "loose "), ev("message_delta", "run"),  # no id: one run, until something else arrives
        step,
        ev("message_delta", "next"),
        ev("message", "alone", "m9"),
        JobNote("a note"),
        ev("message_delta", "still ", "m5"), ev("message_delta", "coming", "m5"),  # not finished yet
    ]
    assert collapse(items) == [
        ev("message", "Hello.", "m1"), ev("thinking_delta", "hm", "th1"),
        ev("message_delta", "loose run"),
        step,
        ev("message_delta", "next"),
        ev("message", "alone", "m9"),
        JobNote("a note"),
        ev("message_delta", "still coming", "m5"),
    ]

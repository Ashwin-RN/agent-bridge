"""A sub-agent whose route sends its work as events (contract rule 14) in the chat screen: its row, its transcript
opened in place of the conversation, its answer in the conversation, x on its row.

The events are made up here and pushed through the scripted stand-in, in the shapes the Codex route gives them.
No test starts a real CLI, and none sleeps for a fixed time.
"""

from __future__ import annotations

from pathlib import Path

from test_chat_claude import Session, _of, _ready

from agent_bridge.chat.contract import ApprovalRequested, TaskActivity, TaskAnswer, TaskUpdated

MODEL = "gpt-6.2-sol"


def agent(state: str = "started", task_id: str = "c1", **fields: object) -> TaskUpdated:
    values: dict[str, object] = dict(kind="agent", label="alpha", backend="codex", model=MODEL, activity=True)
    values.update(fields)
    return TaskUpdated(task_id, state, **values)  # type: ignore[arg-type]


async def test_a_route_that_does_not_send_a_tasks_work_marks_no_task_and_sends_none(tmp_path: Path) -> None:
    """The Claude route's bridge job (`late`): its row is the one it was, and no task's work comes as events."""
    s = Session(tmp_path, "late")
    await _ready(s)
    await s.orch.send("Start a bridge job.")
    run = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    await s.orch.answer(run.request_id, "allow")
    await s.until(lambda e: isinstance(e, TaskUpdated) and e.state == "finished")
    assert _of(s.events, TaskUpdated) and not [t for t in _of(s.events, TaskUpdated) if t.activity]
    assert not _of(s.events, TaskActivity) and not _of(s.events, TaskAnswer)
    await s.close()

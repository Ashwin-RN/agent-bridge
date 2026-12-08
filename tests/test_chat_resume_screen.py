"""The history pages recorded from sessions abc itself made, taken through `history_event` and drawn by the screen.

`test_chat_codex_resume.py` checks the adapter's event and `test_chat_app_resume.py` draws hand-built histories;
this joins the two on the real recorded pages (`resume_steer`, `resume_plan`, `resume_jobs`). No test sleeps for a
fixed time: each waits on a condition.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from test_chat_app import CAPS, SIZE, ready, rows, started, wait_until

from agent_bridge.chat.app import HISTORY_END, OLDER_TURNS, PAST_INTERRUPTED, ChatApp
from agent_bridge.chat.codex_history import PLAN_APPROVED, history_event
from agent_bridge.chat.contract import SessionHistory, SessionOptions, UserMessage
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.chat.transcript import AssistantRow, DimRow, NoticeRow, StepRow, UserRow

FIXTURES = Path(__file__).parent / "fixtures" / "chat" / "codex"
STEP_KINDS = {"command", "command_result", "tool_call", "tool_result", "file_edit"}


@pytest.fixture(autouse=True)
def _state_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    state = tmp_path / "state"
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(state))
    return state


def recorded_history(name: str) -> SessionHistory:
    """The reply Codex gave to `thread/turns/list` in the fixture, as the adapter's event."""
    steps = [json.loads(line) for line in (FIXTURES / f"{name}.jsonl").read_text(encoding="utf-8").splitlines() if line]
    call = next(s["msg"]["id"] for s in steps if s["dir"] == "out" and s["msg"].get("method") == "thread/turns/list")
    reply = next(s["msg"] for s in steps if s["dir"] == "in" and s["msg"].get("id") == call and "method" not in s["msg"])
    history = history_event(reply["result"])
    assert history is not None
    return history


def notices(app: ChatApp) -> list[str]:
    return [str(row.render()).strip().lstrip("⎿").strip() for row in rows(app, NoticeRow)]


@pytest.mark.parametrize("name", ["resume_steer", "resume_plan", "resume_jobs"])
async def test_every_entry_of_a_recorded_history_is_drawn_and_its_steps_expand(name: str) -> None:
    history = recorded_history(name)
    entries = [entry for turn in history.turns for entry in turn.entries]
    users = [e.text for e in entries if isinstance(e, UserMessage)]
    messages = [e.text for e in entries if not isinstance(e, UserMessage) and e.kind == "message"]
    step_ids = {e.item_id for e in entries if not isinstance(e, UserMessage) and e.kind in STEP_KINDS}
    app = ChatApp(ScriptedOrchestrator(ready(CAPS), [], history=history), SessionOptions(cwd="/work", resume="s1"),
                  tick=0.02)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await wait_until(pilot, lambda: any(isinstance(r, DimRow) and r.text == HISTORY_END for r in app.transcript.rows()))
        assert [row.text for row in rows(app, UserRow)] == users
        assert [row.text for row in rows(app, AssistantRow)] == messages
        steps = rows(app, StepRow)
        assert len(steps) == len(step_ids) and step_ids and all(step.state != "running" for step in steps)
        assert sum(1 for line in notices(app) if line.endswith(PAST_INTERRUPTED)) == sum(
            1 for turn in history.turns if turn.status == "interrupted")
        assert any(isinstance(r, DimRow) and r.text == OLDER_TURNS for r in app.transcript.rows()) == history.older
        assert app.tasks == {} and app.approvals == [] and not app.busy
        if name == "resume_steer":
            assert "Stop the list now. Reply with the single word: steered." in users  # the message sent into a turn
            assert any(u.startswith("Do not write the file.") for u in users)  # the note sent with a refusal
            assert [step.state for step in steps] == ["error"]  # the command Codex ran and the sandbox refused
        if name == "resume_plan":
            assert any(m.startswith("## Add a second line") for m in messages)  # the plan's text
            assert PLAN_APPROVED in notices(app) and "Implement the plan." not in users
        if name == "resume_jobs":
            assert [step.tool_name for step in steps] == ["agent-bridge.run", "agent-bridge.run"]
        assert not any(step.expanded for step in steps)
        await pilot.press("ctrl+o")
        await wait_until(pilot, lambda: all(step.expanded for step in rows(app, StepRow)))

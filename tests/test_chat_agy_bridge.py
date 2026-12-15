"""Bridge jobs agy starts, as task rows: the recorded MCP call of `tools.jsonl`, made a call of the bridge's `run`."""

from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path
from typing import Any

import pytest

from agent_bridge import stop_requests
from agent_bridge.chat import agy
from agent_bridge.chat.bridge_tasks import BridgeTasks
from agent_bridge.chat.contract import (
    Activity,
    ApprovalRequested,
    CallFailed,
    SessionEnded,
    TaskUpdated,
    TurnEnded,
    TurnStarted,
)
from test_chat_agy import AgySession, _steps
from test_chat_app import SIZE, make, plain, started, wait_until

RECEIPT = {"job_id": "codex-0a1b2c3d", "status": "running", "backend": "codex", "model": "gpt-6-luna"}
ASKED = {"backend": "codex", "prompt": "say hello", "label": "greeting"}


def _recording(result: dict[str, Any], **arguments: Any) -> list[dict[str, Any]]:
    """`tools.jsonl` with its call of the bridge's `usage` made a `run` that gives `result`."""
    steps = copy.deepcopy(_steps("tools"))
    for step in steps:
        params = step["msg"].get("params") if isinstance(step.get("msg"), dict) else None
        call = (params.get("update") or params.get("toolCall")) if isinstance(params, dict) else None
        if isinstance(call, dict) and call.get("name") == "call_mcp_tool":
            asked = {key: value for key, value in {**ASKED, **arguments}.items() if value is not None}
            given = {"Arguments": asked, "ServerName": "agent-bridge", "ToolName": "run"}
            call["args"] = call["rawInput"] = given
            if "rawOutput" in call:
                call["rawOutput"] = json.dumps(result)
                call["content"] = [{"type": "content", "content": {"type": "text", "text": json.dumps(result)}}]
    return steps


def _log(state: Path, *records: dict[str, Any]) -> None:
    folder = state / "streams"
    folder.mkdir(parents=True, exist_ok=True)
    with open(folder / f"{RECEIPT['job_id']}.jsonl", "a", encoding="utf-8") as out:
        out.writelines(json.dumps(record) + "\n" for record in records)


async def _turn(s: AgySession, choose) -> list[Any]:
    from test_chat_agy import _prompt_steps, _prompt_text

    steps = _recording(RECEIPT)
    got: list[Any] = []
    for out in _prompt_steps(steps):
        got += await s.answering(_prompt_text(steps, out), choose)
        if any(isinstance(e, TaskUpdated) for e in got) or any(
                isinstance(e, ApprovalRequested) and e.kind == "mcp" for e in got):
            break
    return got


def _allow(ask: ApprovalRequested) -> tuple[str, dict[str, Any]]:
    return ask.options[0].id, {}


async def test_a_bridge_job_agy_starts_is_a_task_with_its_job_and_ends_from_its_log(tmp_path: Path) -> None:
    state = tmp_path / "state"
    s = AgySession(tmp_path, _recording(RECEIPT), bridge_state_dir=state)
    await s.ready()
    got = await _turn(s, _allow)
    tasks = [e for e in got if isinstance(e, TaskUpdated)]
    assert tasks[0].state == "started" and (tasks[0].name, tasks[0].backend) == ("greeting", "codex")
    assert tasks[-1].job_id == RECEIPT["job_id"] and tasks[-1].state == "progress"
    asked = next(i for i, e in enumerate(got) if isinstance(e, ApprovalRequested) and e.kind == "mcp")
    assert got.index(tasks[0]) > asked  # nothing is shown of a job that is only asked about
    _log(state, {"k": "header", "v": 1, "cli": "codex", "job_id": RECEIPT["job_id"], "backend": "codex"},
         {"k": "end", "status": "completed"})
    ended = (await s.until(lambda e: isinstance(e, TaskUpdated) and e.state == "finished"))[-1]
    assert ended.task_id == tasks[0].task_id
    await s.close()


async def test_a_run_that_returns_with_its_job_done_ends_the_task(tmp_path: Path) -> None:
    done = {**RECEIPT, "status": "completed", "response": "hello"}
    s = AgySession(tmp_path, _recording(done, wait_seconds=60), bridge_state_dir=tmp_path / "state")
    await s.ready()
    tasks = [e for e in await _turn(s, _allow) if isinstance(e, TaskUpdated)]
    assert [tasks[0].state, tasks[-1].state] == ["started", "finished"]
    await s.close()


async def test_a_run_that_fails_before_it_was_allowed_shows_no_task(tmp_path: Path) -> None:
    steps = _recording(RECEIPT)
    for step in list(steps):
        params = step["msg"].get("params") if isinstance(step.get("msg"), dict) else None
        call = params.get("update") if isinstance(params, dict) else None
        if isinstance(call, dict) and call.get("name") == "call_mcp_tool":
            if call.get("status") == "completed":
                call.update(status="failed", rawOutput="denied")
            elif call.get("sessionUpdate") == "tool_call_update" and call.get("status") == "in_progress":
                steps.remove(step)
    s = AgySession(tmp_path, steps, bridge_state_dir=tmp_path / "state")
    await s.ready()
    got = await _turn(s, _allow)
    assert isinstance(got[-1], TurnEnded) and not [e for e in got if isinstance(e, TaskUpdated)]
    await s.close()


async def _running_job(tmp_path: Path, state: Path) -> tuple[AgySession, TaskUpdated]:
    s = AgySession(tmp_path, _recording(RECEIPT), bridge_state_dir=state)
    await s.ready()
    return s, [e for e in await _turn(s, _allow) if isinstance(e, TaskUpdated)][-1]


async def test_stopping_a_job_asks_the_bridge_that_runs_it_and_the_row_ends_stopped(tmp_path: Path) -> None:
    state = tmp_path / "state"
    s, task = await _running_job(tmp_path, state)
    await s.orch.stop_task(task.task_id)
    async with asyncio.timeout(5):
        while not stop_requests.take(state, [RECEIPT["job_id"]]):  # as the bridge does
            await asyncio.sleep(0.02)
    _log(state, {"k": "header", "v": 1, "cli": "codex", "job_id": RECEIPT["job_id"], "backend": "codex"},
         {"k": "end", "status": "cancelled"})
    ended = (await s.until(lambda e: isinstance(e, TaskUpdated) and e.state == "stopped"))[-1]
    assert ended.task_id == task.task_id
    await s.close()


async def test_a_stop_no_bridge_takes_is_said_and_leaves_no_request_behind(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(agy, "STOP_ASKED_SECONDS", 0.3)
    state = tmp_path / "state"
    s, task = await _running_job(tmp_path, state)
    await s.orch.stop_task(task.task_id)
    failed = (await s.until(lambda e: isinstance(e, CallFailed)))[-1]
    assert failed.call == "stop_task" and agy.STOP_NOT_TAKEN in failed.message
    assert list((state / "stops").iterdir()) == []
    await s.close()


async def test_a_run_agy_does_not_ask_about_that_waits_for_its_job_is_a_task_named_by_its_prompt(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from test_chat_agy import _prompt_steps, _prompt_text

    def asks(msg: dict[str, Any]) -> bool:
        update = (msg.get("params") or {}).get("update") or {}
        return msg.get("id") == "3" or (update.get("name") == "call_mcp_tool" and update.get("status") == "pending")

    def status(step: dict[str, Any]) -> str | None:
        update = ((step.get("msg") or {}).get("params") or {}).get("update") or {}
        return update.get("status") if update.get("name") == "call_mcp_tool" else None

    monkeypatch.setattr(agy, "RUN_BEGUN_SECONDS", 0.1)
    steps = [step for step in _recording(RECEIPT, label=None, wait_seconds=60) if not asks(step.get("msg") or {})]
    steps.insert(next(i for i, step in enumerate(steps) if status(step) == "completed"), {"dir": "sleep", "s": 0.6})
    s = AgySession(tmp_path, steps, bridge_state_dir=tmp_path / "state")
    await s.ready()
    got: list[Any] = []
    for out in _prompt_steps(steps):
        got += await s.answering(_prompt_text(steps, out), _allow)
    await s.close()
    assert not [e for e in got if isinstance(e, ApprovalRequested) and e.kind == "mcp"]
    begun = next(e for e in got if isinstance(e, TaskUpdated))
    returned = next(e for e in got if isinstance(e, Activity) and e.event.kind == "tool_result"
                    and e.event.item_id == begun.item_id)
    assert begun.state == "started" and begun.name is None and got.index(begun) < got.index(returned)  # while it waits
    turn = got[max(i for i, e in enumerate(got) if isinstance(e, TurnStarted)):]
    app, _ = make([turn])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"go", "enter")
        await wait_until(pilot, lambda: begun.task_id in app.tasks)
        assert plain(app.tasks[begun.task_id]).startswith(f"● {ASKED['prompt']} · ")


@pytest.mark.parametrize("ends", ["closed", "crashed"])
async def test_a_stop_asked_as_the_window_ends_is_let_go_and_the_close_waits_for_it(
        tmp_path: Path, ends: str) -> None:
    state = tmp_path / "state"
    exits = [{"dir": "sleep", "s": 0.5}, {"dir": "exit", "code": 3}] if ends == "crashed" else []
    s = AgySession(tmp_path, _recording(RECEIPT) + exits, bridge_state_dir=state)
    await s.ready()
    task = [e for e in await _turn(s, _allow) if isinstance(e, TaskUpdated)][-1]
    await s.orch.stop_task(task.task_id)
    async with asyncio.timeout(5):
        while not stop_requests.waiting(state, RECEIPT["job_id"]):
            await asyncio.sleep(0.02)
    loop = asyncio.get_running_loop()
    began = loop.time()
    if ends == "crashed":
        assert (await s.until(lambda e: isinstance(e, SessionEnded)))[-1].reason == "crashed"
        await s.orch.close()
    else:
        await s.close()
    assert list((state / "stops").iterdir()) == []  # nothing took it: taken back, and the close waited for that
    assert loop.time() - began < agy.STOP_ASKED_SECONDS / 2  # no longer waited for a row that no longer ends


async def test_the_count_that_comes_after_a_jobs_log_ended_its_task_is_sent(tmp_path: Path) -> None:
    sent: list[TaskUpdated] = []
    tasks = BridgeTasks(sent.append, lambda *a: None, lambda *a: None, tmp_path)
    run = {"id": "c1", "tool": "run", "arguments": ASKED}
    receipt = {"content": [{"type": "text", "text": json.dumps(RECEIPT)}]}
    tasks.on_item("item/started", run, "t", "t")
    tasks.on_item("item/completed", {**run, "status": "completed", "result": receipt}, "t", "t")
    _log(tmp_path, {"k": "header", "v": 1, "cli": "codex", "backend": "codex"}, {"k": "end", "status": "completed"})
    async with asyncio.timeout(5):
        while sent[-1].state != "finished":
            await asyncio.sleep(0.05)
    assert not sent[-1].usage
    reply = {"jobs": [{**RECEIPT, "status": "completed", "usage": {"total_tokens": 900}}]}
    tasks.on_item("item/completed", {"id": "c2", "tool": "jobs", "arguments": {}, "status": "completed", "result": {
        "content": [{"type": "text", "text": json.dumps(reply)}]}}, "t", "t")
    assert (sent[-1].state, sent[-1].usage) == ("finished", {"total_tokens": 900})
    tasks.shut()
    await tasks.wait_shut()

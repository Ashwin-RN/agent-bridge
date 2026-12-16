"""A job's runs after its first (`chat/agents/manager.py`): follow-ups, reopened sessions, steered messages, and what
a run's end gives, each on a scripted route as the window runs it. No CLI is started and no quota is spent."""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from typing import Any

import pytest

from agent_bridge.chat.agents import manager as manager_module
from agent_bridge.chat.agents import reads, replies
from agent_bridge.chat.agents.job import AgentError
from agent_bridge.chat.contract import ApprovalRequested, Call, SessionEnded, SteerReturned, TurnEnded, TurnStarted
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.stream_events import StreamEvent
from test_abc_agent_manager import (ALLOW, DENY, Routes, check_rule_14, make_manager, ready, request, resumable, settle,
                                    turn)


async def test_a_follow_up_that_fails_gives_no_answer_of_the_run_before(tmp_path: Path) -> None:
    route = ScriptedOrchestrator(ready("dontAsk"), [turn("t1", "First answer."),
                                                    [TurnStarted("t2"), TurnEnded("t2", "failed", error="overloaded")]])
    manager = make_manager(tmp_path, Routes(claude=[route]), [])
    job = await manager.start(request(tmp_path))
    await settle(manager, job.id)
    await manager.tell(job.id, "Go on.")
    text, data = replies.read(await manager.settle(job.id, 5))
    assert "run 2" in text and "ended (failed: overloaded" in text
    assert "First answer." not in text and "No answer yet." in text and data["answer_path"] is None
    await manager.close()


async def test_a_follow_up_waits_for_a_place_as_a_new_job_does(tmp_path: Path) -> None:
    one = ScriptedOrchestrator(ready("dontAsk"), [turn("t1", "One."), turn("t2", "One again.")])
    two = ScriptedOrchestrator(ready("dontAsk"), [turn("t1", "Two.")], delay=0.3)
    events: list[Any] = []
    manager = make_manager(tmp_path, Routes(claude=[one, two]), events, max_running=1)
    first = await manager.start(request(tmp_path))
    await settle(manager, first.id)
    second = await manager.start(request(tmp_path, name="other"))
    await manager._wait(second, lambda: second.turn_open, 5)
    line, went = await manager.tell(first.id, "More.")
    assert line.startswith(f"Queued for {first.id}") and not went
    assert len(one.called("send")) == 1 and first.state == "queued"
    assert "One again." in await settle(manager, first.id, 10)
    assert second.state == "ended" and [call.args[0] for call in one.called("send")][1] == "More."
    check_rule_14(events, first.id)
    await manager.close()


async def test_a_reopened_job_waits_for_a_place_as_a_new_job_does(tmp_path: Path,
                                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(manager_module, "IDLE_SECONDS", 0.1)
    first = ScriptedOrchestrator(resumable(), [turn("t1", "First.")])
    busy = ScriptedOrchestrator(ready("dontAsk"), [turn("t1", "Busy.")], delay=0.3)
    again = ScriptedOrchestrator(resumable(), [turn("t2", "Again.")])
    routes = Routes(claude=[first, busy, again])
    events: list[Any] = []
    manager = make_manager(tmp_path, routes, events, max_running=1)
    job = await manager.start(request(tmp_path))
    await manager._wait(job, lambda: job.session_over, 5)
    other = await manager.start(request(tmp_path, name="other"))
    await manager._wait(other, lambda: other.turn_open, 5)
    line, went = await manager.tell(job.id, "And the rest?")
    assert line.startswith(f"Queued for {job.id}") and not went and len(routes.made) == 2
    assert "Again." in await settle(manager, job.id, 10)
    assert other.state == "ended" and again.called("start")[0].args[0].resume == "s-1"
    check_rule_14(events, job.id)
    await manager.close()


class SlowToClose(ScriptedOrchestrator):
    """A route whose close returns while its events go on: its session is slow to end."""

    async def close(self) -> None:
        self.calls.append(Call("close"))


async def test_a_message_to_a_job_whose_idle_session_is_still_closing_is_not_sent_into_it(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(manager_module, "IDLE_SECONDS", 0.1)
    monkeypatch.setattr(manager_module, "CLOSE_SECONDS", 0.2)
    route = SlowToClose(resumable(), [turn("t1", "First."), turn("t2", "Second.")])
    manager = make_manager(tmp_path, Routes(claude=[route]), [])
    job = await manager.start(request(tmp_path))
    while not job.rested:
        await asyncio.sleep(0.02)
    with pytest.raises(AgentError, match="still closing"):
        await manager.tell(job.id, "More?")
    assert len(route.called("send")) == 1
    await manager.close()


async def test_a_question_that_closed_before_its_refusal_does_not_fail_the_job(tmp_path: Path) -> None:
    route = ScriptedOrchestrator(ready("dontAsk"), [turn("t1", "Done.")], delay=0.2)
    manager = make_manager(tmp_path, Routes(claude=[route]), [])
    job = await manager.start(request(tmp_path))
    await manager._wait(job, lambda: job.turn_open, 5)
    route.push(ApprovalRequested("q1", "command", "Run make", (ALLOW, DENY)))  # one the route holds no more
    text = await settle(manager, job.id)
    assert route.called("answer") and "ended (finished" in text and "Done." in text
    await manager.close()


class KeepsSteers(ScriptedOrchestrator):
    """A route that takes a steered message and says nothing of it until its turn is stopped, when it gives it back
    as `no_turn`."""

    kept: list[str]

    async def steer(self, message_id: str, text: str, attachments: Any = ()) -> None:
        self.calls.append(Call("steer", (message_id, text)))
        self.kept = [*getattr(self, "kept", []), message_id]

    async def interrupt(self) -> None:
        self.push(*(SteerReturned(message_id, "no_turn") for message_id in getattr(self, "kept", [])))
        await super().interrupt()


async def test_a_message_steered_into_a_session_that_ends_is_told_as_not_delivered(tmp_path: Path) -> None:
    route = KeepsSteers(ready("dontAsk", steer=True), [turn("t1", "First.")], delay=0.3)
    manager = make_manager(tmp_path, Routes(claude=[route]), [])
    job = await manager.start(request(tmp_path))
    await manager._wait(job, lambda: job.turn_open, 5)
    told = asyncio.ensure_future(manager.tell(job.id, "Also b."))
    await asyncio.sleep(0.05)
    route.push(SessionEnded("crashed", error="the CLI exited"))
    line, went = await asyncio.wait_for(told, 2)
    assert line == f"Not delivered to {job.id}: its session ended first." and not went
    await manager.close()


async def test_a_message_given_back_as_its_job_is_stopped_is_not_promised_a_next_turn(tmp_path: Path) -> None:
    route = KeepsSteers(ready("dontAsk", steer=True), [turn("t1", "First.")], delay=0.3)
    manager = make_manager(tmp_path, Routes(claude=[route]), [])
    job = await manager.start(request(tmp_path))
    await manager._wait(job, lambda: job.turn_open, 5)
    told = asyncio.ensure_future(manager.tell(job.id, "Also b."))
    await asyncio.sleep(0.05)
    await manager.stop(job.id)
    line, went = await told
    assert line.startswith(f"Not delivered to {job.id}") and not went and job.next_messages == []
    await manager.close()


async def test_the_lines_of_files_a_job_opened_are_counted_off_the_event_loop_once(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    on_loop: list[bool] = []
    real = reads.count_lines

    def counting(path: str) -> int | None:
        on_loop.append(threading.current_thread() is threading.main_thread())
        return real(path)

    monkeypatch.setattr(reads, "count_lines", counting)
    (tmp_path / "notes.txt").write_text("1\n2\n3\n", encoding="utf-8")
    route = ScriptedOrchestrator(ready("dontAsk"), [turn("t1", "Read.", StreamEvent("command", text="cat notes.txt",
                                                                                     item_id="k1"))])
    manager = make_manager(tmp_path, Routes(claude=[route]), [])
    job = await manager.start(request(tmp_path))
    assert "opened 1 file not given, 3 lines: notes.txt" in await settle(manager, job.id)
    assert "opened 1 file not given, 3 lines: notes.txt" in await settle(manager, job.id)
    assert on_loop == [False]
    await manager.close()


async def test_while_a_next_run_works_the_answer_read_is_the_last_ended_run_s_and_says_so(tmp_path: Path) -> None:
    route = ScriptedOrchestrator(ready("dontAsk"), [turn("t1", "First answer."), turn("t2", "Second.")], delay=0.3)
    manager = make_manager(tmp_path, Routes(claude=[route]), [])
    job = await manager.start(request(tmp_path))
    await settle(manager, job.id)
    await manager.tell(job.id, "Go on.")
    await manager._wait(job, lambda: job.turn_open, 5)
    text, _ = replies.read(job)
    assert "run 2" in text and "The answer of run 1, the last to end:\n\nFirst answer." in text
    assert "Second." in await settle(manager, job.id)
    await manager.close()

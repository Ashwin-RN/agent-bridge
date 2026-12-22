"""Enter while Claude Code works: the message joins the running turn. abc's own `Session` drives the Claude Code route
against `claude_steer_standin.py`, whose lines are those of Claude Code 2.1.354 (captured 2026-12-22). No test starts
the real CLI."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from agent_bridge.chat.agents.routes import parent_job
from agent_bridge.chat.claude import ClaudeOrchestrator
from agent_bridge.chat.contract import (
    Activity, CallFailed, GivenBack, Notice, SessionOptions, SessionReady, TurnEnded, TurnStarted, Unsupported, UserMessage,
    Waiting)
from agent_bridge.nesting import ENV_PARENT_JOB
from test_chat_tools_wiring import _write, places  # noqa: F401 - `places` is a fixture
from test_session import Starter, make  # noqa: F401 - `make` is a fixture

STANDIN = Path(__file__).parent / "claude_steer_standin.py"
NEW = "2.1.354"
SID = "00000000-0000-4000-8000-000000000001"

INIT = {"say": {"type": "system", "subtype": "init", "session_id": SID, "model": "claude-haiku-5-5",
                "permissionMode": "default", "tools": ["Bash"], "mcp_servers": [], "slash_commands": ["compact"]}}
TOOL = {"say": {"type": "assistant", "session_id": SID, "message": {"id": "m1", "role": "assistant", "content": [
    {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "sleep 6"}}]}}}
TOOL_DONE = {"say": {"type": "user", "session_id": SID, "message": {"role": "user", "content": [
    {"type": "tool_result", "tool_use_id": "t1", "content": "", "is_error": False}]}}}


def opening(version: str | None = NEW) -> list[dict[str, Any]]:
    facts = {"current_permission_mode": "default", "commands": [{"name": "compact"}],
             **({"claude_code_version": version} if version else {})}
    return [{"read": "initialize"},
            {"say": {"type": "control_response",
                     "response": {"subtype": "success", "request_id": "$request", "response": facts}}},
            {"read": "user"}, INIT]


def lifecycle(uuid: str, state: str) -> dict[str, Any]:
    return {"say": {"type": "command_lifecycle", "command_uuid": uuid, "state": state}}


def text(words: str, message: str = "m2") -> dict[str, Any]:
    return {"say": {"type": "assistant", "session_id": SID, "message": {
        "id": message, "role": "assistant", "content": [{"type": "text", "text": words}]}}}


def result(*answered: str, waiting: int = 0, **fields: Any) -> dict[str, Any]:
    return {"say": {"type": "result", "subtype": "success", "is_error": False, "result": "", "session_id": SID,
                    "usage": {}, "queued_turn_count": waiting, "duration_ms": 10,
                    **({"user_message_uuids": list(answered)} if answered else {}), **fields}}


class Claude:
    """The stand-in with its steps, as the agent abc's `Session` starts, and what was written to it."""

    def __init__(self, tmp_path: Path, steps: list[dict[str, Any]]) -> None:
        script, self.log = tmp_path / "steps.json", tmp_path / "standin.log"
        script.write_text(json.dumps(steps), encoding="utf-8")
        self.route = ClaudeOrchestrator(command=[sys.executable, str(STANDIN), str(script), str(self.log)],
                                        new_session_id=lambda: SID)

    def written(self) -> list[dict[str, Any]]:
        lines = self.log.read_text(encoding="utf-8").splitlines() if self.log.exists() else []
        return [json.loads(line)["msg"] for line in lines]

    def messages(self) -> list[dict[str, Any]]:
        return [msg for msg in self.written() if msg["type"] == "user"]

    def texts(self) -> list[str]:
        return [msg["message"]["content"][-1]["text"] for msg in self.messages()]

    def asked(self) -> list[str]:
        return [msg["request"]["subtype"] for msg in self.written() if msg["type"] == "control_request"]


@pytest.fixture
def opened(make, tmp_path):  # noqa: F811
    async def start(steps: list[dict[str, Any]]):
        claude = Claude(tmp_path, steps)
        one, window = await make(Starter(tmp_path, claude=[claude.route]))
        await window.until(SessionReady)
        await one.submit("first")
        return claude, one, window

    return start


def running(event: Any) -> bool:
    return isinstance(event, Activity) and event.event.kind == "command"


def shown(window: Any) -> list[str]:
    """The conversation as the window is told it: the user's messages, Claude's, and how each turn ended. (Whether a
    turn's start or its message is told first is not fixed, so the starts are only counted.)"""
    out = []
    assert len(window.of(TurnStarted)) - len(window.of(TurnEnded)) in (0, 1)
    for event in window.told:
        if isinstance(event, UserMessage):
            out.append(f"> {event.text}")
        elif isinstance(event, Activity) and event.event.kind == "message":
            out.append(event.event.text)
        elif isinstance(event, TurnEnded):
            out.append(event.status)
    return out


async def quiet(window: Any, seconds: float = 0.4) -> None:
    """Nothing more comes for this long: a second message or a second turn would have."""
    await asyncio.sleep(seconds)


async def test_enter_during_a_tool_call_joins_the_turn_and_one_answer_covers_both(opened):
    claude, one, window = await opened([
        *opening(), TOOL, {"read": "user"}, lifecycle("$1", "queued"), {"wait": 0.3}, TOOL_DONE,
        lifecycle("$1", "started"), text("Both."), lifecycle("$1", "completed"), result("$1")])
    await window.until(running)
    await one.submit("also  this\n<b>")
    await window.until(Waiting((), ("also  this\n<b>",)))
    assert "> also  this\n<b>" not in shown(window)  # it waits until Claude Code has taken it up
    await window.until(TurnEnded)
    await quiet(window)
    assert shown(window) == ["> first", "> also  this\n<b>", "Both.", "completed"]
    assert window.of(Waiting)[-1] == Waiting((), ())
    assert not [n for n in window.of(Activity) if n.event.kind == "notice"]  # its lines about the message are not shown
    _, message = claude.messages()
    assert message.pop("uuid") and message == {
        "type": "user", "priority": "next", "origin": {"kind": "human"}, "parent_tool_use_id": None,
        "message": {"role": "user", "content": [{"type": "text", "text": "also  this\n<b>"}]}}
    await one.close()


async def test_a_message_the_turn_ended_before_is_answered_by_the_turn_claude_code_starts_and_never_sent_again(opened):
    claude, one, window = await opened([
        *opening(), TOOL, TOOL_DONE, {"read": "user"}, lifecycle("$1", "queued"), text("First answer."),
        result(waiting=1), {"wait": 0.3}, lifecycle("$1", "started"), INIT, text("Second answer.", "m3"),
        result("$1"), lifecycle("$1", "completed")])
    await window.until(running)
    await one.submit("also this")
    await window.until(TurnEnded)
    await quiet(window)
    assert shown(window) == ["> first", "First answer.", "> also this", "Second answer.", "completed"]
    assert claude.texts() == ["first", "also this"]
    assert not one.busy
    await one.close()


async def test_of_two_messages_the_one_the_result_does_not_name_keeps_the_turn_open(opened):
    claude, one, window = await opened([
        *opening(), TOOL, {"read": "user"}, {"read": "user"}, TOOL_DONE, text("One."), result("$1", waiting=1),
        lifecycle("$2", "started"), INIT, text("Two.", "m3"), result("$2")])
    await window.until(running)
    await one.submit("a")
    await one.submit("b")
    await window.until(TurnEnded)
    await quiet(window)
    # no `started` line came for the first: the result that names it is the proof that it was answered
    assert shown(window) == ["> first", "One.", "> a", "> b", "Two.", "completed"]
    assert claude.texts() == ["first", "a", "b"]
    await one.close()


CANCELLED = {"say": {"type": "control_response", "response": {
    "subtype": "success", "request_id": "$request", "response": {"cancelled": True, "message_uuid": "$1"}}}}


async def test_stop_takes_back_a_message_not_taken_in(opened):
    claude, one, window = await opened([
        *opening(), TOOL, {"read": "user"}, lifecycle("$1", "queued"), {"read": "cancel_async_message"},
        lifecycle("$1", "cancelled"), CANCELLED, {"read": "interrupt"},
        result(subtype="error_during_execution", is_error=True)])
    await window.until(running)
    await one.submit("also this")
    await window.until(Waiting((), ("also this",)))
    await one.interrupt()
    await window.until(TurnEnded)
    await quiet(window)
    assert window.of(GivenBack) == [GivenBack("also this")]
    assert shown(window) == ["> first", "interrupted"]
    assert claude.texts() == ["first", "also this"] and not one.busy
    cancel = next(m["request"] for m in claude.written()
                  if m["type"] == "control_request" and m["request"]["subtype"] == "cancel_async_message")
    assert cancel["message_uuid"] == claude.messages()[1]["uuid"]
    assert claude.asked().index("cancel_async_message") < claude.asked().index("interrupt")
    await one.close()


async def test_stop_between_claude_codes_two_turns_ends_the_turn_when_the_message_was_taken_back(opened):
    _, one, window = await opened([
        *opening(), TOOL, TOOL_DONE, {"read": "user"}, text("First answer."), result(waiting=1),
        {"read": "cancel_async_message"}, CANCELLED])  # no turn runs, so no result comes after this
    await window.until(running)
    await one.submit("also this")
    await window.until(lambda e: isinstance(e, Activity) and e.event.kind == "message")
    await quiet(window, 0.2)
    assert not window.of(TurnEnded)
    await one.interrupt()
    await window.until(TurnEnded)
    assert window.of(GivenBack) == [GivenBack("also this")]
    assert shown(window) == ["> first", "First answer.", "interrupted"]
    await one.close()


async def test_stop_after_claude_code_took_the_message_in_keeps_it_in_the_conversation(opened):
    claude, one, window = await opened([
        *opening(), TOOL, {"read": "user"}, TOOL_DONE, lifecycle("$1", "started"), {"read": "interrupt"},
        result(subtype="error_during_execution", is_error=True)])
    await window.until(running)
    await one.submit("also this")
    await window.until(UserMessage("also this"))
    await one.interrupt()
    await window.until(TurnEnded)
    assert not window.of(GivenBack) and "cancel_async_message" not in claude.asked()
    assert shown(window) == ["> first", "> also this", "interrupted"]
    await one.close()


@pytest.mark.parametrize("version", ["2.1.285", None])
async def test_a_claude_code_too_old_or_not_known_keeps_the_message_for_the_next_turn(opened, version):
    claude, one, window = await opened([
        *opening(version), TOOL, {"wait": 0.5}, TOOL_DONE, result(), {"read": "user"}, INIT, text("Second."),
        result()])
    await window.until(running)
    await one.submit("also this")
    await window.until(Waiting(("also this",), ()))
    assert claude.texts() == ["first"]
    await window.until(TurnEnded, count=2)
    assert shown(window) == ["> first", "completed", "> also this", "Second.", "completed"]
    assert "priority" not in claude.messages()[1]
    await one.close()


async def test_a_command_claude_code_runs_waits_for_the_turns_end_with_what_was_typed_after_it(opened):
    claude, one, window = await opened([
        *opening(), TOOL, {"wait": 0.5}, TOOL_DONE, result(), {"read": "user"}, INIT, result(), {"read": "user"}, INIT,
        result()])
    await window.until(running)
    await one.submit("/compact")
    await one.submit("then this")
    await window.until(Waiting(("/compact", "then this"), ()))
    assert claude.texts() == ["first"]
    await window.until(TurnEnded, count=3)
    assert claude.texts() == ["first", "/compact", "then this"]
    assert not any("priority" in message for message in claude.messages())
    await one.close()


async def test_abcs_own_line_that_a_job_ended_is_not_given_to_claude_code_as_the_users_words(opened):
    claude, one, window = await opened([
        *opening(), TOOL, {"wait": 0.5}, TOOL_DONE, result(), {"read": "user"}, INIT, result()])
    await window.until(running)

    class Ended:
        id, run_open = "a1", False

        @staticmethod
        def lead_has_it() -> bool:
            return False

    one.jobs.jobs["a1"] = Ended()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("agent_bridge.chat.session.job_replies.ended", lambda jobs: "Job a1 ended.")
        one._runs_ended.append("a1")
        one._tell_lead()
        await window.until(TurnEnded, count=2)
    del one.jobs.jobs["a1"]
    assert claude.texts() == ["first", "Job a1 ended."]
    assert "origin" not in claude.messages()[1]
    assert window.of(Notice)[-1] == Notice("Job a1 ended.")
    await one.close()


async def test_a_jobs_session_goes_on_taking_messages_by_send_now(tmp_path):
    claude = Claude(tmp_path, opening())
    await claude.route.start(SessionOptions(cwd=str(tmp_path), env={ENV_PARENT_JOB: parent_job("a1")}))
    ready = await anext(claude.route.events())
    assert ready.capabilities.send_now and not ready.capabilities.steer
    with pytest.raises(Unsupported):
        await claude.route.steer("m1", "also this")
    await claude.route.close()


async def test_steer_before_the_session_has_started_is_unsupported():
    with pytest.raises(Unsupported):
        await ClaudeOrchestrator().steer("m1", "also this")


# --- how the turn ends while messages wait ---


def errors(window: Any) -> list[str]:
    return [event.event.text for event in window.of(Activity) if event.event.kind == "error"]


async def answered(window: Any, words: str) -> None:
    await window.until(lambda e: isinstance(e, Activity) and e.event.kind == "message" and e.event.text == words)


async def test_after_an_error_the_message_that_waits_is_still_answered_and_the_error_is_shown(opened):
    claude, one, window = await opened([
        *opening(), TOOL, {"read": "user"}, lifecycle("$1", "queued"),
        result(waiting=1, is_error=True, result="API Error: 400"), {"wait": 0.2}, lifecycle("$1", "started"), INIT,
        text("Answer."), result("$1")])
    await window.until(running)
    await one.submit("also this")
    await window.until(TurnEnded)
    await quiet(window)
    assert errors(window) == ["API Error: 400"]
    assert shown(window) == ["> first", "> also this", "Answer.", "completed"]
    assert claude.texts() == ["first", "also this"] and not one.busy
    await one.close()


async def test_a_failed_turn_after_which_claude_code_counts_no_message_as_waiting_ends_and_gives_it_back(opened):
    claude, one, window = await opened([
        *opening(), TOOL, {"read": "user"}, lifecycle("$1", "queued"),
        result(waiting=0, is_error=True, result="It broke.")])
    await window.until(running)
    await one.submit("also this")
    ended = await window.until(TurnEnded)
    await quiet(window)
    assert (ended.status, ended.error, ended.duration_s) == ("failed", "It broke.", 0.01)
    assert window.of(GivenBack) == [GivenBack("also this")]
    assert [e.message for e in window.of(CallFailed) if e.call == "steer"] == ["It broke."]
    assert claude.texts() == ["first", "also this"]
    await one.close()


async def test_a_message_claude_code_has_not_read_yet_at_the_result_keeps_the_turn_open(opened):
    # the count is 0 as the message was still on its way: it says nothing of it
    claude, one, window = await opened([
        *opening(), TOOL, {"read": "user"}, text("First answer."), result(waiting=0), lifecycle("$1", "queued"),
        {"wait": 0.2}, lifecycle("$1", "started"), INIT, text("Second answer.", "m3"), result("$1")])
    await window.until(running)
    await one.submit("also this")
    await window.until(TurnEnded)
    await quiet(window)
    assert shown(window) == ["> first", "First answer.", "> also this", "Second answer.", "completed"]
    assert claude.texts() == ["first", "also this"]
    await one.close()


STOPPED = result(subtype="error_during_execution", is_error=True, errors=["aborted"])
REFUSED = {"say": {"type": "control_response", "response": {
    "subtype": "success", "request_id": "$request", "response": {"cancelled": False}}}}
CANCEL_ERROR = {"say": {"type": "control_response", "response": {
    "subtype": "error", "request_id": "$request", "error": "no such message"}}}


@pytest.mark.parametrize("steps", [[REFUSED, {"read": "interrupt"}, STOPPED], [STOPPED, REFUSED],
                                   [CANCEL_ERROR, {"read": "interrupt"}, STOPPED]],
                         ids=["refused", "refused after the result", "error"])
async def test_stop_ends_the_turn_when_claude_code_cannot_take_the_message_back(opened, steps):
    claude, one, window = await opened([*opening(), TOOL, {"read": "user"}, {"read": "cancel_async_message"}, *steps])
    await window.until(running)
    await one.submit("also this")
    await one.interrupt()
    ended = await window.until(TurnEnded)  # far within the bound of a stop that is not confirmed
    assert (ended.status, ended.error, ended.duration_s) == ("interrupted", None, 0.01)
    assert window.of(GivenBack) == [GivenBack("also this")] and not window.of(CallFailed)
    assert claude.texts() == ["first", "also this"]
    await one.close()


async def test_ctrl_enter_between_claude_codes_two_turns_ends_with_the_result_that_names_both(opened):
    claude, one, window = await opened([
        *opening(), TOOL, {"read": "user"}, text("First."), result(waiting=1), {"read": "user"},
        lifecycle("$1", "started"), INIT, text("Both.", "m3"), result("$1", "$2")])
    await window.until(running)
    await one.submit("a")
    await answered(window, "First.")
    await quiet(window, 0.2)
    await one.send_now("b")
    await window.until(TurnEnded)
    await quiet(window)
    assert shown(window) == ["> first", "First.", "> a", "Both.", "> b", "completed"]
    assert claude.texts() == ["first", "a", "b"] and not one.busy
    await one.close()


async def test_enter_and_ctrl_enter_are_answered_in_a_turn_each_and_are_one_turn(opened):
    claude, one, window = await opened([  # as Claude Code 2.1.354 did it: the one of Ctrl+Enter first
        *opening(), TOOL, {"read": "user"}, {"read": "user"}, lifecycle("$1", "queued"), lifecycle("$2", "queued"),
        result(waiting=1), lifecycle("$2", "started"), INIT, text("To b."), result("$2", waiting=1),
        lifecycle("$2", "completed"), lifecycle("$1", "started"), INIT, text("To a.", "m3"), result("$1")])
    await window.until(running)
    await one.submit("a")
    await one.send_now("b")
    await window.until(TurnEnded)
    await quiet(window)
    assert shown(window) == ["> first", "> b", "To b.", "> a", "To a.", "completed"]
    assert claude.texts() == ["first", "a", "b"]
    await one.close()


async def test_the_enter_message_cancelled_between_the_turns_leaves_the_ctrl_enter_one_to_be_answered(opened):
    _, one, window = await opened([
        *opening(), TOOL, {"read": "user"}, {"read": "user"}, result(waiting=1), lifecycle("$1", "cancelled"),
        {"wait": 0.2}, INIT, text("To b."), result("$2")])
    await window.until(running)
    await one.submit("a")
    await one.send_now("b")
    await window.until(TurnEnded)
    await quiet(window)
    assert shown(window) == ["> first", "> b", "To b.", "completed"]
    assert window.of(GivenBack) == [GivenBack("a")]
    await one.close()


@pytest.mark.parametrize(("state", "after"), [("cancelled", []), ("completed", ["> a"])])
async def test_what_becomes_of_the_enter_message_does_not_end_the_turn_that_answers_the_ctrl_enter_one(
        opened, state, after):
    _, one, window = await opened([
        *opening(), TOOL, {"read": "user"}, {"read": "user"}, result(waiting=1), INIT, lifecycle("$1", state),
        {"wait": 0.2}, text("To b."), result("$2")])
    await window.until(running)
    await one.submit("a")
    await one.send_now("b")
    await window.until(TurnEnded)
    await quiet(window)
    assert shown(window) == ["> first", "> b", *after, "To b.", "completed"]
    await one.close()


async def test_a_message_completed_with_no_started_line_leaves_the_turn_to_its_result(opened):
    _, one, window = await opened([
        *opening(), TOOL, {"read": "user"}, result(waiting=1), lifecycle("$1", "completed"), {"wait": 0.2},
        result("$1", is_error=True, result="It broke.", duration_ms=70)])
    await window.until(running)
    await one.submit("also this")
    ended = await window.until(TurnEnded)
    await quiet(window)
    assert (ended.status, ended.error, ended.duration_s) == ("failed", "It broke.", 0.07)
    assert shown(window) == ["> first", "> also this", "failed"]
    await one.close()


async def test_messages_a_stop_takes_back_come_in_the_order_they_were_sent(opened):
    _, one, window = await opened([*opening(), TOOL, {"read": "interrupt"}, STOPPED])
    await window.until(running)
    await one.submit("a")
    await one.send_now("b")
    await one.submit("c")
    await one.interrupt()
    await window.until(TurnEnded)
    assert window.of(GivenBack) == [GivenBack("a"), GivenBack("b"), GivenBack("c")]
    await one.close()


async def test_a_message_typed_while_a_command_runs_stays_behind_one_queued_before_it(opened):
    claude, one, window = await opened([
        *opening(), TOOL, {"wait": 0.4}, TOOL_DONE, result(), {"read": "user"}, INIT, text("Compacting."),
        {"wait": 0.4}, result(), {"read": "user"}, INIT, result(), {"read": "user"}, INIT, result()])
    await window.until(running)
    await one.submit("/compact")
    await one.submit("a")
    await answered(window, "Compacting.")
    await one.submit("b")
    await window.until(TurnEnded, count=4)
    assert claude.texts() == ["first", "/compact", "a", "b"]
    assert not any("priority" in message for message in claude.messages())
    await one.close()


async def test_stop_between_the_turns_takes_back_an_enter_and_a_ctrl_enter_message_and_ends_the_turn(opened):
    _, one, window = await opened([
        *opening(), TOOL, {"read": "user"}, {"read": "user"}, text("First."), result(waiting=1)])  # no other result
    await window.until(running)
    await one.submit("a")
    await one.send_now("b")
    await answered(window, "First.")
    await quiet(window, 0.2)
    await one.interrupt()
    await window.until(TurnEnded)
    assert window.of(GivenBack) == [GivenBack("a"), GivenBack("b")]
    assert shown(window) == ["> first", "First.", "interrupted"]
    await one.close()


async def test_stop_between_the_turns_ends_the_turn_when_the_enter_message_was_cancelled_before(opened):
    _, one, window = await opened([
        *opening(), TOOL, {"read": "user"}, {"read": "user"}, text("First."), result(waiting=1),
        lifecycle("$1", "cancelled")])  # no other result
    await window.until(running)
    await one.submit("a")
    await one.send_now("b")
    await answered(window, "First.")
    await quiet(window, 0.2)
    await one.interrupt()
    ended = await window.until(TurnEnded)  # far within the bound of a stop that is not confirmed
    assert (ended.status, ended.error) == ("interrupted", None)
    assert window.of(GivenBack) == [GivenBack("a"), GivenBack("b")]
    await one.close()


async def test_stop_between_the_turns_takes_back_a_ctrl_enter_message_alone_and_ends_the_turn(opened):
    _, one, window = await opened([*opening(), TOOL, {"read": "user"}, text("First."), result()])  # no other result
    await window.until(running)
    await one.send_now("b")
    await answered(window, "First.")
    await quiet(window, 0.2)
    await one.interrupt()
    ended = await window.until(TurnEnded)
    assert (ended.status, ended.error) == ("interrupted", None)
    assert window.of(GivenBack) == [GivenBack("b")]
    await one.close()


async def test_stop_as_claude_code_takes_one_of_two_ctrl_enter_messages_gives_back_only_the_other(opened):
    claude, one, window = await opened([
        *opening(), TOOL, {"read": "user"}, {"read": "user"}, text("First."), result(),
        {"read": "cancel_async_message"}, CANCELLED, {"read": "cancel_async_message"}, REFUSED, INIT,
        {"read": "interrupt"}, STOPPED])
    await window.until(running)
    await one.send_now("b1")
    await one.send_now("b2")
    await answered(window, "First.")
    await quiet(window, 0.2)
    await one.interrupt()
    ended = await window.until(TurnEnded)
    assert (ended.status, ended.error) == ("interrupted", None)
    assert window.of(GivenBack) == [GivenBack("b1")]
    assert shown(window) == ["> first", "First.", "> b2", "interrupted"]
    assert claude.texts() == ["first", "b1", "b2"]
    await one.close()


async def test_a_rule_the_user_adds_while_claude_works_holds_for_the_turn_a_waiting_message_starts(
        tmp_path, places, monkeypatch):  # noqa: F811
    state, cwd = tmp_path / "state", tmp_path / "project"
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(state))
    cwd.mkdir()
    route = Claude(tmp_path, [
        *opening(), TOOL, {"read": "user"}, text("First."), result(waiting=1), {"wait": 0.2}, INIT,
        lifecycle("$1", "started"), text("Second."), {"wait": 1.5}, result("$1")]).route
    events: list[Any] = []

    async def pump() -> None:
        async for event in route.events():
            events.append(event)

    async def until(wanted) -> None:
        async with asyncio.timeout(15):
            while not any(wanted(event) for event in events):
                await asyncio.sleep(0.02)

    def denied() -> bool:
        return any("payroll.csv" in file.read_text(encoding="utf-8", errors="replace")
                   for file in state.rglob("*") if file.is_file() and file.suffix == ".json")

    task = asyncio.create_task(pump())
    await route.start(SessionOptions(cwd=str(cwd), tools_routes=frozenset({"claude"})))
    await until(lambda event: isinstance(event, SessionReady))
    await route.send("first")
    await until(running)
    _write(cwd / ".claude" / "settings.json", {"permissions": {"deny": ["Read(payroll.csv)"]}})
    assert not denied()
    await route.steer("m1", "also this")
    await until(lambda event: isinstance(event, Activity) and event.event.text == "Second.")
    async with asyncio.timeout(5):
        while not denied():
            await asyncio.sleep(0.02)
    await until(lambda event: isinstance(event, TurnEnded))
    assert len([event for event in events if isinstance(event, TurnStarted)]) == 1  # one turn to the user
    await route.close()
    await asyncio.wait_for(task, 20)

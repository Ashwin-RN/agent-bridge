"""Contract rules that both sides must keep: the scripted stand-in, the Claude adapter and the screen.

Added when the adapter and the screen were first put together: a call the agent turns down
afterwards (`CallFailed`), the user's `TurnStarted` being queued before `send()` returns, and a
repeated `SessionReady` updating the screen in place. No test starts the real CLI.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from headless import act, ready
from test_chat_claude import Session, _of, _ready, _steps

from agent_bridge.chat.contract import (
    CallFailed,
    Notice,
    PastTurn,
    SessionHistory,
    SessionOptions,
    StateChanged,
    TurnEnded,
    TurnStarted,
    UserMessage,
)
from agent_bridge.chat.scripted import ScriptedOrchestrator

# The first two steps of every fixture: the adapter's `initialize` and Claude Code's reply.
INIT = _steps("live_controls")[:2]


def _refusal(request: dict, error: str) -> list[dict]:
    return [
        {"dir": "out", "msg": {"type": "control_request", "request_id": "fx_1", "request": request}},
        {"dir": "in", "msg": {"type": "control_response",
                              "response": {"subtype": "error", "request_id": "fx_1", "error": error}}},
    ]


# --- the scripted stand-in ------------------------------------------------------------------------


async def test_scripted_turn_started_is_queued_before_send_returns() -> None:
    turn = [TurnStarted("t1"), act("message", text="slow", item_id="m1"), TurnEnded("t1")]
    orch = ScriptedOrchestrator(ready(), [turn], delay=30)
    await orch.start(SessionOptions(cwd="/work"))
    await orch.send("go")
    await orch.interrupt()  # straight after send(): the turn must still end
    await orch.close()
    got = [event async for event in orch.events()]
    assert [type(e).__name__ for e in got] == ["SessionReady", "TurnStarted", "TurnEnded", "SessionEnded"]
    assert got[2] == TurnEnded("t1", "interrupted")


async def test_scripted_plays_a_history_and_its_lines_after_session_ready_and_before_any_turn() -> None:
    """Contract rule 11: the history of a reopened session comes once, after the first `SessionReady` and before
    any `TurnStarted`; a `Notice` may come at any time after `SessionReady`."""
    history = SessionHistory((PastTurn((UserMessage("earlier"),)),))
    turn = [TurnStarted("t1"), TurnEnded("t1")]
    orch = ScriptedOrchestrator(ready(), [turn], history=history, notices=("moved",))
    await orch.start(SessionOptions(cwd="/work", resume="s1"))
    await orch.send("now")
    await asyncio.sleep(0)
    await orch.close()
    got = [event async for event in orch.events()]
    assert [type(e).__name__ for e in got] == ["SessionReady", "SessionHistory", "Notice", "TurnStarted",
                                               "TurnEnded", "SessionEnded"]
    assert got[1] == history and got[2] == Notice("moved")


# --- the Claude adapter ---------------------------------------------------------------------------


async def test_claude_turn_started_is_queued_before_claude_says_anything(tmp_path: Path) -> None:
    quiet = [{"dir": "out", "msg": {"type": "user", "message": {"role": "user", "content": []}}},
             {"dir": "sleep", "s": 6}]
    s = Session(tmp_path, INIT + quiet)
    await _ready(s, model="haiku")
    await s.orch.send("hello")
    got = await s.until(lambda e: isinstance(e, TurnStarted), timeout=2.0)  # the stand-in is silent for 6 s
    assert got and got[-1] == TurnStarted("turn-1", "user")
    await s.close()


async def test_claude_refused_model_change_between_turns_is_a_call_failed(tmp_path: Path) -> None:
    s = Session(tmp_path, INIT + _refusal({"subtype": "set_model", "model": "sonnet"}, "model not available"))
    await _ready(s, model="haiku")
    await s.orch.set_model("sonnet")
    got = await s.until(lambda e: isinstance(e, CallFailed))
    assert got and got[-1] == CallFailed("set_model", "Claude Code refused set_model: model not available")
    assert not _of(s.events, StateChanged) and not _of(s.events, TurnStarted)  # nothing changed, no turn opened
    await s.close()


async def test_claude_refused_mode_change_names_the_method(tmp_path: Path) -> None:
    s = Session(tmp_path, INIT + _refusal({"subtype": "set_permission_mode", "mode": "plan"}, "not allowed"))
    await _ready(s, model="haiku")
    await s.orch.set_mode("plan")
    got = await s.until(lambda e: isinstance(e, CallFailed))
    assert got and got[-1].call == "set_mode" and "not allowed" in got[-1].message
    await s.close()


# --- the screen -----------------------------------------------------------------------------------


# === Added after the Codex and agy reviews of the contract ========================================

from agent_bridge.chat.contract import (  # noqa: E402
    Activity,
    ApprovalClosed,
    ApprovalOption,
    ApprovalRequested,
    Question,
    QuestionOption,
    SessionEnded,
)

ALLOW_DENY = (ApprovalOption("yes", "Yes", "allow_once"), ApprovalOption("no", "No", "deny"))


# --- rule 9: a running turn is ended before the session ends --------------------------------------


async def test_scripted_close_ends_the_running_turn_and_its_approval_first() -> None:
    ask = ApprovalRequested("r1", "command", "Run it", ALLOW_DENY, detail="ls")
    orch = ScriptedOrchestrator(ready(), [[TurnStarted("t1"), ask, TurnEnded("t1")]])
    await orch.start(SessionOptions(cwd="/work"))
    await orch.send("go")
    events = orch.events()
    got = [await anext(events) for _ in range(3)]  # SessionReady, TurnStarted, the approval
    assert isinstance(got[-1], ApprovalRequested)
    await orch.close()
    rest = [event async for event in events]
    assert rest == [ApprovalClosed("r1", "cancelled"), TurnEnded("t1", "interrupted"), SessionEnded("closed", 0)]


# --- the edit text a route names -------------------------------------------------------------------


async def test_claude_names_the_command_and_the_plan_as_the_text_to_edit(tmp_path: Path) -> None:
    s = Session(tmp_path, "plan")
    await _ready(s, mode="plan")
    await s.orch.send("plan it")
    plan = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    assert plan.kind == "plan" and plan.can_edit_input and plan.edit_text == plan.detail and plan.edit_text.startswith("## Context")
    await s.orch.answer(plan.request_id, "allow", edited_input="## Plan\n1. Only this.")
    command = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    assert command.kind == "command" and command.edit_text == command.input["command"]
    await s.orch.answer(command.request_id, "allow", edited_input="echo changed")
    await s.until(lambda e: isinstance(e, TurnEnded))
    first, second = (a["response"] for a in s.answers())
    assert first["updatedInput"]["plan"] == "## Plan\n1. Only this."
    assert second["updatedInput"] == {**command.input, "command": "echo changed"}
    await s.close()


# --- questions --------------------------------------------------------------------------------------


async def test_claude_question_tool_becomes_questions_and_takes_the_answers(tmp_path: Path) -> None:
    s = Session(tmp_path, "question")
    await _ready(s)
    await s.orch.send("ask me")
    ask = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    assert ask.kind == "question" and not ask.can_edit_input
    assert [o.kind for o in ask.options] == ["allow_once", "deny"]
    colour, sizes = ask.questions
    assert colour == Question("Which colour do you prefer?", "Which colour do you prefer?", "Colour",
                              (QuestionOption("Red", "Choose red"), QuestionOption("Blue", "Choose blue")))
    assert sizes.multi_select and [o.label for o in sizes.options] == ["Small", "Medium", "Large"]
    await s.orch.answer(ask.request_id, "allow", answers={colour.id: ["Blue"], sizes.id: ["Medium", "Large"]})
    got = await s.until(lambda e: isinstance(e, TurnEnded))
    assert got[-1].status == "completed"
    assert s.answers()[0]["response"] == {
        "behavior": "allow",
        "updatedInput": {**ask.input, "answers": {colour.id: "Blue", sizes.id: "Medium, Large"}},
    }
    await s.close()


# --- an interrupt Claude Code never confirms -------------------------------------------------------


async def test_claude_late_output_of_an_unconfirmed_interrupt_opens_no_turn(tmp_path: Path) -> None:
    steps = _steps("permission")
    ask = next(i for i, st in enumerate(steps) if st["msg"].get("type") == "control_request" and st["dir"] == "in")
    late_text = next(st for st in steps[ask:] if st["dir"] == "in" and st["msg"].get("type") == "assistant")
    result = next(st for st in steps[ask:] if st["dir"] == "in" and st["msg"].get("type") == "result")
    answered = {"dir": "out", "msg": {"type": "control_response"}}  # the refusal interrupt() writes
    stop = {"dir": "out", "msg": {"type": "control_request", "request_id": "fx_9", "request": {"subtype": "interrupt"}}}
    script = steps[: ask + 1] + [answered, stop, {"dir": "sleep", "s": 1.2}, late_text, result]
    read: list[str] = []  # the type of every line the adapter has read from the stand-in
    s = Session(tmp_path, script, interrupt_grace_seconds=0.4,
                wire_log=lambda way, msg: read.append(str(msg.get("type"))) if way == "in" else None)
    await _ready(s)
    await s.orch.send("go")
    await s.until(lambda e: isinstance(e, ApprovalRequested))
    await s.orch.interrupt()
    ended = await s.until(lambda e: isinstance(e, TurnEnded), timeout=5)
    assert ended[-1].error == "Claude Code did not confirm the interrupt."
    deadline = asyncio.get_running_loop().time() + 15
    while "result" not in read:  # the late text and the late result have both been read
        assert asyncio.get_running_loop().time() < deadline, "the stand-in's late lines never arrived"
        await asyncio.sleep(0.05)
    rest = await s.close()
    assert not _of(rest, TurnStarted) and not _of(rest, Activity)  # they opened no turn and showed nothing
    assert isinstance(rest[-1], SessionEnded)

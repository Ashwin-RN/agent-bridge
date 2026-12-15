"""Contract rules that both sides must keep: the scripted stand-in, the Claude adapter and the screen.

Added when the adapter and the screen were first put together: a call the agent turns down
afterwards (`CallFailed`), the user's `TurnStarted` being queued before `send()` returns, and a
repeated `SessionReady` updating the screen in place. No test starts the real CLI.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from test_chat_app import SIZE, act, make, plain, ready, rows, screen_text, started, wait_until
from test_chat_claude import Session, _of, _ready, _steps

from agent_bridge import __version__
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
from agent_bridge.chat.transcript import AssistantRow, ErrorRow, NoticeRow, UserRow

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


async def test_screen_shows_a_call_failed_and_keeps_its_state() -> None:
    app, orch = make()
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        orch.push(CallFailed("set_model", "The agent refused set_model: not on this plan"))
        await wait_until(pilot, lambda: len(rows(app, ErrorRow)) == 1)
        assert "not on this plan" in plain(rows(app, ErrorRow)[0])
        assert app.model == "large" and app.event_errors == 0
        assert not rows(app, NoticeRow)  # shown as an error, not as an unknown event


async def test_screen_says_a_refused_usage_refresh_once_and_stops_asking() -> None:
    turns = [[TurnStarted("t1"), TurnEnded("t1")], [TurnStarted("t2"), TurnEnded("t2")]]
    app, orch = make(turns)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"one", "enter")
        await wait_until(pilot, lambda: len(orch.called("refresh_usage")) == 1 and not app.busy)
        orch.push(CallFailed("refresh_usage", "This agent reports no usage"))
        await wait_until(pilot, lambda: len(rows(app, ErrorRow)) == 1)
        await pilot.press(*"two", "enter")
        await wait_until(pilot, lambda: len(orch.called("send")) == 2 and not app.busy)
        orch.push(CallFailed("refresh_usage", "This agent reports no usage"), StateChanged(model="small"))
        await wait_until(pilot, lambda: app.model == "small")  # everything before it has been handled
        await pilot.pause()
        assert len(orch.called("refresh_usage")) == 1  # the second turn's end did not ask again
        assert len(rows(app, ErrorRow)) == 1  # and the refusal was said once


async def test_screen_updates_in_place_on_a_repeated_session_ready() -> None:
    turn = [TurnStarted("t1"), act("message", text="hello there", item_id="m1"), TurnEnded("t1")]
    app, orch = make([turn])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"hi", "enter")
        await wait_until(pilot, lambda: not app.busy and len(rows(app, AssistantRow)) == 1)
        orch.push(ready(model="medium", effort="low", mode="plan"))
        await wait_until(pilot, lambda: app.model == "medium")
        await pilot.pause()
        assert len(rows(app, UserRow)) == 1 and len(rows(app, AssistantRow)) == 1  # the transcript is kept
        assert app.effort == "low" and app.mode == "plan"
        assert "plan mode on" in plain(app.footer_left) and "Medium" in plain(app.footer_right)
        assert screen_text(app).count(f"abc v{__version__}") == 1


# === Added after the Codex and agy reviews of the contract ========================================

from agent_bridge.chat.contract import (  # noqa: E402
    Activity,
    ApprovalClosed,
    ApprovalOption,
    ApprovalRequested,
    Call,
    Question,
    QuestionOption,
    SessionEnded,
    SessionReady,
    Unsupported,
)
from agent_bridge.chat.transcript import StepRow  # noqa: E402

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


# --- rule 4: a route that sends only pieces --------------------------------------------------------


async def test_screen_closes_a_run_of_loose_pieces_when_something_else_arrives() -> None:
    turn = [
        TurnStarted("t1"),
        act("message_delta", text="First "), act("message_delta", text="part."),
        act("tool_call", tool="Read", input={"file_path": "/work/a.txt"}, item_id="c1"),
        act("tool_result", tool="Read", output="hello", item_id="c1"),
        act("message_delta", text="Second "), act("message_delta", text="part."),
        TurnEnded("t1"),
    ]
    app, orch = make([turn])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"go", "enter")
        await wait_until(pilot, lambda: len(orch.called("send")) == 1 and not app.busy)
        texts = rows(app, AssistantRow)
        assert [row.text for row in texts] == ["First part.", "Second part."]  # two texts, not one merged
        order = [type(row).__name__ for row in app.transcript.rows() if isinstance(row, (AssistantRow, StepRow))]
        assert order == ["AssistantRow", "StepRow", "AssistantRow"]
        assert not app.open_texts


# --- the edit text a route names -------------------------------------------------------------------


async def test_screen_edits_the_text_the_route_names_and_answers_with_a_string() -> None:
    ask = ApprovalRequested("r1", "command", "Run a command", ALLOW_DENY, tool="Shell",
                            input={"command": "rm -rf build", "description": "Remove the build folder"},
                            detail="rm -rf build", can_edit_input=True, edit_text="rm -rf build")
    app, orch = make([[TurnStarted("t1"), ask, TurnEnded("t1")]])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"go", "enter")
        await wait_until(pilot, lambda: app.approval.is_open)
        await pilot.press("e")
        await wait_until(pilot, lambda: app.approval.stage == "edit")
        assert app.approval.editor.text == "rm -rf build"  # the command itself, not a JSON object
        await pilot.press("end", *"/tmp", "enter")
        await wait_until(pilot, lambda: app.approval.stage == "options")
        await pilot.press("1")
        await wait_until(pilot, lambda: len(orch.called("answer")) == 1)
        call = orch.called("answer")[0]
        assert call.args == ("r1", "yes") and call.kwargs == {"edited_input": "rm -rf build/tmp", "message": None}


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


QUESTIONS = (
    Question("q-colour", "Which colour do you prefer?", "Colour",
             (QuestionOption("Red", "Choose red"), QuestionOption("Blue", "Choose blue"))),
    Question("q-sizes", "Which sizes do you want?", "Sizes",
             (QuestionOption("Small"), QuestionOption("Medium"), QuestionOption("Large")), multi_select=True),
    Question("q-name", "What should it be called?", "Name", (QuestionOption("Default"),)),
)
SEND_SKIP = (ApprovalOption("send", "Send the answers", "allow_once"), ApprovalOption("skip", "Skip", "deny"))


async def test_screen_asks_each_question_and_answers_with_the_choices() -> None:
    ask = ApprovalRequested("r1", "question", "The agent has a question", SEND_SKIP, questions=QUESTIONS)
    app, orch = make([[TurnStarted("t1"), ask, TurnEnded("t1")]])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"go", "enter")
        await wait_until(pilot, lambda: app.approval.is_open)
        shown = screen_text(app)
        for text in ("Colour: Which colour do you prefer?", "(1 of 3)", "1. Red", "Choose red", "2. Blue", "3. Type something else"):
            assert text in shown
        await pilot.press("2")  # single choice: a number picks and moves on
        await wait_until(pilot, lambda: app.approval.q_index == 1)
        assert "[ ] 1. Small" in screen_text(app)
        await pilot.press("2", "down", "space")  # tick Medium by number, Large with space
        assert "[x] 2. Medium" in screen_text(app) and "[x] 3. Large" in screen_text(app)
        assert orch.called("answer") == []  # ticking does not answer
        await pilot.press("enter")
        await wait_until(pilot, lambda: app.approval.q_index == 2)
        await pilot.press("2")  # the type-your-own row
        await wait_until(pilot, lambda: app.approval.stage == "question_text")
        await pilot.press(*"Kestrel", "enter")
        await wait_until(pilot, lambda: len(orch.called("answer")) == 1)
        call = orch.called("answer")[0]
        assert call.args == ("r1", "send")
        assert call.kwargs["answers"] == {"q-colour": ("Blue",), "q-sizes": ("Medium", "Large"), "q-name": ("Kestrel",)}
        await wait_until(pilot, lambda: not app.approval.is_open and not app.busy)


async def test_screen_escape_skips_a_question_with_the_refusing_option() -> None:
    ask = ApprovalRequested("r1", "question", "The agent has a question", SEND_SKIP, questions=QUESTIONS[:1])
    app, orch = make([[TurnStarted("t1"), ask, TurnEnded("t1")]])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"go", "enter")
        await wait_until(pilot, lambda: app.approval.is_open)
        await pilot.press("3")  # start typing an answer, then think again
        await wait_until(pilot, lambda: app.approval.stage == "question_text")
        await pilot.press("escape")
        await wait_until(pilot, lambda: app.approval.stage == "question")
        assert orch.called("answer") == [] and app.approval.is_open  # the first Esc only left the typing
        await pilot.press("escape")
        await wait_until(pilot, lambda: len(orch.called("answer")) == 1)
        call = orch.called("answer")[0]
        assert call.args == ("r1", "skip") and "answers" not in call.kwargs
        assert orch.called("interrupt") == []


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


# --- usage a route only pushes ----------------------------------------------------------------------


class PushOnlyUsage(ScriptedOrchestrator):
    async def refresh_usage(self) -> None:
        self.calls.append(Call("refresh_usage"))
        raise Unsupported("This agent sends its usage by itself.")


async def test_screen_stops_asking_for_usage_quietly_when_the_route_cannot_be_asked() -> None:
    turns = [[TurnStarted("t1"), TurnEnded("t1")], [TurnStarted("t2"), TurnEnded("t2")]]
    orch = PushOnlyUsage(ready(), turns)
    from agent_bridge.chat.app import ChatApp

    app = ChatApp(orch, SessionOptions(cwd="/work"), tick=0.02)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"one", "enter")
        await wait_until(pilot, lambda: len(orch.called("refresh_usage")) == 1 and not app.busy)
        await pilot.press(*"two", "enter")
        await wait_until(pilot, lambda: len(orch.called("send")) == 2 and not app.busy)
        orch.push(StateChanged(model="small"))
        await wait_until(pilot, lambda: app.model == "small")  # everything before it has been handled
        await pilot.pause()
        assert len(orch.called("refresh_usage")) == 1  # asked once, never again
        assert not rows(app, ErrorRow)  # and no error was shown for it


# --- rule 2: Esc straight after Enter ---------------------------------------------------------------


class InstantInterrupt(ScriptedOrchestrator):
    """interrupt() that finishes without giving the event loop a turn, as a fast route can."""

    async def interrupt(self) -> None:
        self.calls.append(Call("interrupt"))
        if self._turn_task is not None:
            self._turn_task.cancel()
        if self._turn_id is not None:
            self._queue.put_nowait(TurnEnded(self._turn_id, "interrupted"))
            self._turn_id = None


async def test_screen_interrupt_straight_after_send_ends_the_turn_once() -> None:
    orch = InstantInterrupt(ready(), [[TurnStarted("t1"), act("message", text="slow", item_id="m1"), TurnEnded("t1")]], delay=30)
    from agent_bridge.chat.app import ChatApp

    app = ChatApp(orch, SessionOptions(cwd="/work"), tick=0.02)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await app._send("go")
        await app._interrupt()  # before the screen has seen the turn's TurnStarted
        await wait_until(pilot, lambda: not app.busy and app.turn_id is None and len(orch.called("interrupt")) == 1)
        orch.push(StateChanged(model="small"))
        await wait_until(pilot, lambda: app.model == "small")
        await pilot.pause()
        assert not app.busy  # the late TurnStarted did not leave the screen busy
        assert len([row for row in rows(app, NoticeRow) if "Interrupted" in plain(row)]) == 1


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


async def test_screen_shows_a_question_without_its_raw_input() -> None:
    ask = ApprovalRequested("r1", "question", "The agent has a question", SEND_SKIP, questions=QUESTIONS[:1],
                            tool="Ask", input={"questions": [{"question": "Which colour do you prefer?", "multiSelect": False}]})
    app, orch = make([[TurnStarted("t1"), ask, TurnEnded("t1")]])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"go", "enter")
        await wait_until(pilot, lambda: app.approval.is_open)
        shown = screen_text(app)
        assert "Colour: Which colour do you prefer?" in shown and "1. Red" in shown
        assert "multiSelect" not in shown and not app.approval.detail_scroll.display

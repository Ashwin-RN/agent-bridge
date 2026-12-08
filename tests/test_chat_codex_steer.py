"""Steering on the Codex route, and a refusal that carries a message, played against captured sessions.

The `steer*` fixtures are sanitised captures of Codex 0.172.0 taking `turn/steer`. Each test drives the adapter
the way the screen does (`steer()` while a turn runs, `answer(..., message=...)` on an approval) and checks
the events the screen gets and what the adapter wrote. A variant of a fixture is built in memory: a reply
swapped for one of the errors Codex was seen to give, its `userMessage` item then left out.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

from test_chat_codex import (
    CODEX_TURN,
    THREAD,
    TURN_C,
    Session,
    _activity,
    _answers,
    _at,
    _choose,
    _interrupted_end,
    _method,
    _of,
    _plan_flow,
    _plan_open,
    _request_params,
    _steps,
    _turn_answering,
    until,
)

from agent_bridge.chat.codex_steer import NOTE_LOST, NOTE_SHOWN, STEER, TURN_ENDED_UNSHOWN, TURN_FAILED
from agent_bridge.chat.contract import (
    Activity,
    ApprovalRequested,
    CallFailed,
    ImageAttachment,
    SessionEnded,
    SteerDelivered,
    SteerReturned,
    TurnEnded,
)

NO_ACTIVE_TURN = "no active turn to steer"  # Codex's refusals, as `steer_errors` recorded them
WRONG_TURN = ("expected active turn id `00000000-0000-7000-8000-000000000003` but found "
              "`00000000-0000-7000-8000-000000000006`")


def _steer_text(steps: list[dict[str, Any]], n: int = 0) -> str:
    """The text of the `n`th steer the capture sent."""
    return _request_params(steps, STEER, n)["input"][-1]["text"]


def _start(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Everything before the first `turn/start`."""
    return steps[: _at(steps, _method("turn/start"))]


def _turn(steps: list[dict[str, Any]], n: int) -> list[dict[str, Any]]:
    """The `n`th turn (from 0), from its `turn/start` to its `turn/completed`."""
    asks = [i for i, st in enumerate(steps) if st["dir"] == "out" and st["msg"].get("method") == "turn/start"]
    ends = [i for i, st in enumerate(steps) if st["dir"] == "in" and st["msg"].get("method") == "turn/completed"]
    return steps[asks[n]: ends[n] + 1]


def _refused(steps: list[dict[str, Any]], message: str, n: int = 0) -> list[dict[str, Any]]:
    """`steps` with Codex's reply to the `n`th steer swapped for an error, and the steer's `userMessage` item
    (which Codex sends only for a steer it took) left out."""
    out = copy.deepcopy(steps)
    asked = [st for st in out if st["dir"] == "out" and st["msg"].get("method") == STEER][n]["msg"]
    reply = next(st for st in out if st["dir"] == "in" and "method" not in st["msg"]
                 and st["msg"].get("id") == asked["id"])
    reply["msg"] = {"id": asked["id"], "error": {"code": -32600, "message": message}}
    return [st for st in out if not _carries(st, asked["params"]["input"])]


def _carries(step: dict[str, Any], items: list[dict[str, Any]]) -> bool:
    """Whether `step` is a `userMessage` item holding the text of `items`."""
    msg = step.get("msg") or {}
    item = (msg.get("params") or {}).get("item") or {}
    if msg.get("method") not in ("item/started", "item/completed") or item.get("type") != "userMessage":
        return False
    texts = [c.get("text") for c in item.get("content", []) if c.get("type") == "text"]
    return texts == [i["text"] for i in items if i["type"] == "text"]


def _wrote(s: Session, method: str) -> list[dict[str, Any]]:
    """What the adapter itself wrote with `method`, as it wrote it (the stand-in may not have read it yet)."""
    return [m for d, m in s.wire if d == "out" and m.get("method") == method]


def _at_event(events: list[Any], pred: Any) -> list[int]:
    return [i for i, e in enumerate(events) if pred(e)]


def _of_item(item_id: str) -> Any:
    return lambda e: isinstance(e, Activity) and e.event.item_id == item_id


def _steer_notices(events: list[Any]) -> list[str]:
    return [a.text for a in _activity(events, "notice") if a.raw_type == STEER]


async def _first_piece(s: Session) -> None:
    await s.until(lambda e: isinstance(e, Activity) and e.event.kind == "message_delta")


# --- A steer delivered ----------------------------------------------------------------------------


async def test_a_steer_is_written_into_the_running_turn_and_delivered_when_its_user_message_comes(
        tmp_path: Path) -> None:
    """`steer`: Codex answers `{turnId}` at once, goes on with the reply it was writing, then cuts it off with
    the steer's `userMessage` item and writes a new message. The steer is delivered at the item, not the reply."""
    steps = _steps("steer")
    text = _steer_text(steps)
    s = Session(tmp_path, steps)
    ready = await s.ready()
    assert ready.capabilities.steer
    await s.orch.send("a long list")
    await _first_piece(s)
    await s.orch.steer("m1", text)
    await s.until(lambda e: isinstance(e, TurnEnded))
    events = s.events
    assert s.params(STEER) == [{"threadId": THREAD, "expectedTurnId": CODEX_TURN,
                                "input": [{"type": "text", "text": text}]}]
    assert _of(events, SteerDelivered) == [SteerDelivered("m1")] and not _of(events, SteerReturned)
    at = events.index(SteerDelivered("m1"))
    assert _at_event(events, _of_item("msg_0001"))[-1] < at < _at_event(events, _of_item("msg_0002"))[0]
    assert not [a for a in _activity(events) if a.text == text]  # Codex's echo of it is not shown
    assert events[-1].status == "completed" and _activity(events, "message")[-1].text == "steered"
    assert s.records("mismatch") == []
    await s.close()


async def test_a_steer_while_a_command_runs_is_delivered_before_the_command_ends(tmp_path: Path) -> None:
    steps = _steps("steer_command")
    s = Session(tmp_path, steps)
    await s.ready()
    await s.orch.send("run it")
    await s.until(lambda e: isinstance(e, Activity) and e.event.kind == "command")
    await s.orch.steer("m1", _steer_text(steps))
    await s.until(lambda e: isinstance(e, TurnEnded))
    events = s.events
    result, = _activity(events, "command_result")
    assert _of(events, SteerDelivered) == [SteerDelivered("m1")]
    assert events.index(SteerDelivered("m1")) < next(i for i, e in enumerate(events)
                                                    if isinstance(e, Activity) and e.event is result)
    assert result.status == "completed" and _activity(events, "message")[-1].text == "steered"
    assert events[-1].status == "completed" and s.records("mismatch") == []
    await s.close()


async def test_a_steer_while_an_approval_is_open_is_written_at_once_and_delivered_after_the_refusal(
        tmp_path: Path) -> None:
    """`steer_approval_first`: Codex takes the steer while it waits on the approval, and reads it once the
    command is declined."""
    steps = _steps("steer_approval_first")
    s = Session(tmp_path, steps)
    await s.ready()
    await s.orch.send("make a file")
    asked = await s.until(lambda e: isinstance(e, ApprovalRequested))
    await s.orch.steer("m1", _steer_text(steps))
    assert len(_wrote(s, STEER)) == 1  # not held for the approval
    await s.orch.answer(asked[-1].request_id, "deny")
    await s.until(lambda e: isinstance(e, TurnEnded))
    events = s.events
    written = s.written()
    steer = next(i for i, m in enumerate(written) if m.get("method") == STEER)
    refusal = next(i for i, m in enumerate(written) if m.get("result") == {"decision": "decline"})
    assert steer < refusal
    result, = _activity(events, "command_result")
    assert result.status == "declined"
    assert _of(events, SteerDelivered) == [SteerDelivered("m1")]
    assert events[-1].status == "completed" and _activity(events, "message")[-1].text == "steered"
    assert s.records("mismatch") == []
    await s.close()


async def test_two_steers_are_delivered_in_the_order_they_were_sent(tmp_path: Path) -> None:
    """`steer_twice`, first turn: two steers written one after the other, both taken, two items in order."""
    steps = _steps("steer_twice")
    first = steps[: _at(steps, _method("turn/completed")) + 1]
    s = Session(tmp_path, first)
    await s.ready()
    await s.orch.send("a long list")
    await _first_piece(s)
    await s.orch.steer("m1", _steer_text(steps, 0))
    await s.orch.steer("m2", _steer_text(steps, 1))
    await s.until(lambda e: isinstance(e, TurnEnded))
    events = s.events
    assert [p["input"][0]["text"] for p in s.params(STEER)] == [_steer_text(steps, 0), _steer_text(steps, 1)]
    assert _of(events, SteerDelivered) == [SteerDelivered("m1"), SteerDelivered("m2")]
    assert not _of(events, SteerReturned)
    assert events[-1].status == "completed" and _activity(events, "message")[-1].text == "twice"
    assert s.records("mismatch") == []
    await s.close()


async def test_a_steer_after_the_last_message_but_before_the_turn_ends_is_delivered_in_that_turn(
        tmp_path: Path) -> None:
    """`steer_late`, first turn: the reply is complete but the turn not yet; Codex takes the steer and the turn
    goes on with it."""
    steps = _steps("steer_late")
    s = Session(tmp_path, _start(steps) + _turn(steps, 0))
    await s.ready()
    await s.orch.send("ok")
    await s.until(lambda e: isinstance(e, Activity) and e.event.kind == "message")
    await s.orch.steer("m1", _steer_text(steps))
    await s.until(lambda e: isinstance(e, TurnEnded))
    events = s.events
    assert _of(events, SteerDelivered) == [SteerDelivered("m1")] and len(_of(events, TurnEnded)) == 1
    assert [a.text for a in _activity(events, "message")] == ["ok", "late"]
    assert events[-1].status == "completed" and s.records("mismatch") == []
    await s.close()


async def test_a_steer_with_an_image_carries_it_as_a_local_image_before_the_text(tmp_path: Path) -> None:
    """`steer_late`, third turn: a steer with a picture and a question."""
    steps = _steps("steer_late")
    picture = tmp_path / "red.png"
    picture.write_bytes(b"\x89PNG red")
    text = _steer_text(steps, 1)
    s = Session(tmp_path, _start(steps) + _turn(steps, 2))
    await s.ready()
    await s.orch.send("a long list")
    await _first_piece(s)
    await s.orch.steer("m1", text, [ImageAttachment(path=str(picture))])
    await s.until(lambda e: isinstance(e, TurnEnded))
    assert s.params(STEER)[0]["input"] == [{"type": "localImage", "path": str(picture)}, {"type": "text", "text": text}]
    assert _of(s.events, SteerDelivered) == [SteerDelivered("m1")]
    assert s.events[-1].status == "completed" and _activity(s.events, "message")[-1].text == "Red"
    await s.close()


async def test_a_steer_sent_before_codex_names_the_turn_is_held_then_written_into_it(tmp_path: Path) -> None:
    """Sent right after `send()`: no Codex turn id yet to write `expectedTurnId` with. The steer is written once
    the `turn/start` reply names the turn, and the turn's own `userMessage` item does not deliver it."""
    steps = _steps("steer")
    started = _at(steps, lambda m: "method" not in m and isinstance(m.get("result"), dict) and "turn" in m["result"])
    s = Session(tmp_path, steps[:started] + [{"dir": "sleep", "s": 0.4}] + steps[started:])
    await s.ready()
    await s.orch.send("a long list")
    await s.orch.steer("m1", _steer_text(steps))
    assert _wrote(s, STEER) == []
    await s.until(lambda e: isinstance(e, TurnEnded))
    events = s.events
    assert s.params(STEER)[0]["expectedTurnId"] == CODEX_TURN
    reply = next(i for i, (d, m) in enumerate(s.wire) if d == "in" and isinstance(m.get("result"), dict)
                 and "turn" in m["result"])
    asked = next(i for i, (d, m) in enumerate(s.wire) if d == "out" and m.get("method") == STEER)
    assert reply < asked
    assert _of(events, SteerDelivered) == [SteerDelivered("m1")]
    assert events.index(SteerDelivered("m1")) > _at_event(events, _of_item("msg_0001"))[-1]
    assert s.records("mismatch") == []
    await s.close()


# --- A steer returned -----------------------------------------------------------------------------


async def test_a_steer_with_no_turn_running_comes_back_at_once_and_nothing_is_written(tmp_path: Path) -> None:
    s = Session(tmp_path, "stream")
    await s.ready()
    await s.orch.steer("m1", "hello")
    got = await s.until(lambda e: isinstance(e, SteerReturned))
    assert got == [SteerReturned("m1", "no_turn")]
    assert _wrote(s, STEER) == []
    await s.close()


async def test_a_steer_and_then_stop_comes_back_stopped_before_the_turn_ends(tmp_path: Path) -> None:
    """`steer_twice`, second turn: a steer, then Stop at once. Codex took the steer, then dropped it with the
    interrupted turn: no `userMessage` item came."""
    steps = _steps("steer_twice")
    s = Session(tmp_path, _start(steps) + _turn(steps, 1))
    await s.ready()
    await s.orch.send("a long list")
    await _first_piece(s)
    await s.orch.steer("m1", _steer_text(steps, 2))
    await s.orch.interrupt()
    await s.until(lambda e: isinstance(e, TurnEnded))
    events = s.events
    assert [m.get("method") for m in s.written()][-2:] == [STEER, "turn/interrupt"]
    assert not _of(events, SteerDelivered)
    assert _of(events, SteerReturned) == [SteerReturned("m1", "stopped")]
    assert events.index(SteerReturned("m1", "stopped")) == len(events) - 2
    assert events[-1].status == "interrupted" and s.records("mismatch") == []
    await s.close()


async def test_a_steer_after_stop_is_not_written_and_comes_back_stopped(tmp_path: Path) -> None:
    """Codex would take a steer and then drop it with the interrupted turn: it is not sent at all."""
    steps = _steps("stream")
    first_delta = _at(steps, _method("item/agentMessage/delta"))
    tail = [{"dir": "out", "msg": {"id": 50, "method": "turn/interrupt", "params": {}}},
            {"dir": "in", "msg": {"id": 50, "result": {}}},
            {"dir": "sleep", "s": 0.3},
            _interrupted_end(steps)]
    s = Session(tmp_path, steps[: first_delta + 1] + tail)
    await s.ready()
    await s.orch.send("rivers")
    await _first_piece(s)
    await s.orch.interrupt()
    await s.orch.steer("m1", "and one more thing")
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert _wrote(s, STEER) == []
    assert events[-2:] == [SteerReturned("m1", "stopped"), events[-1]] and events[-1].status == "interrupted"
    await s.close()


async def test_a_steer_codex_refuses_as_no_active_turn_comes_back_as_no_turn(tmp_path: Path) -> None:
    """The turn ended on Codex's side before the steer reached it (Codex's words from `steer_errors`)."""
    steps = _steps("steer")
    s = Session(tmp_path, _refused(steps, NO_ACTIVE_TURN))
    await s.ready()
    await s.orch.send("a long list")
    await _first_piece(s)
    await s.orch.steer("m1", _steer_text(steps))
    await s.until(lambda e: isinstance(e, TurnEnded))
    assert _of(s.events, SteerReturned) == [SteerReturned("m1", "no_turn")]
    assert not _of(s.events, SteerDelivered) and s.records("mismatch") == []
    await s.close()


async def test_a_steer_codex_refuses_otherwise_comes_back_failed_with_codexs_words(tmp_path: Path) -> None:
    steps = _steps("steer")
    s = Session(tmp_path, _refused(steps, WRONG_TURN))
    await s.ready()
    await s.orch.send("a long list")
    await _first_piece(s)
    await s.orch.steer("m1", _steer_text(steps))
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    returned, = _of(events, SteerReturned)
    assert returned == SteerReturned("m1", "failed", f"Codex did not take the message: {WRONG_TURN}")
    assert events.index(returned) < events.index(events[-1]) and events[-1].status == "completed"
    assert len(s.params(STEER)) == 1  # not sent again
    assert not _of(s.events, SteerDelivered)
    await s.close()


async def test_a_steer_waiting_when_the_process_dies_comes_back_failed_before_the_turn_ends(tmp_path: Path) -> None:
    steps = _steps("steer")
    reply = _at(steps, lambda m: "method" not in m and m.get("result") == {"turnId": CODEX_TURN})
    s = Session(tmp_path, steps[: reply + 1] + [{"dir": "exit", "code": 3}])
    await s.ready()
    await s.orch.send("a long list")
    await _first_piece(s)
    await s.orch.steer("m1", _steer_text(steps))
    events = await s.until(lambda e: isinstance(e, SessionEnded))
    end, ended = events[-2], events[-1]
    assert isinstance(end, TurnEnded) and end.status == "failed" and ended.reason == "crashed"
    assert _of(events, SteerReturned) == [SteerReturned("m1", "failed", TURN_FAILED)]
    assert events.index(SteerReturned("m1", "failed", TURN_FAILED)) == len(events) - 3
    await s.orch.close()


async def test_a_steer_into_a_planning_turn_is_delivered_and_one_sent_while_the_plan_waits_is_held(
        tmp_path: Path) -> None:
    """`steer_plan`: a steer into the planning turn is taken like any other. With the plan approval open no Codex
    turn runs: a steer then is held, and Keep planning ends the turn with it untaken (no_turn: it goes out as
    the next message)."""
    steps = _steps("steer_plan")
    s = Session(tmp_path, steps)
    await s.ready(mode="plan")
    await s.orch.send("plan a README")
    await s.until(lambda e: isinstance(e, Activity) and e.event.kind == "message")
    await s.orch.steer("m1", _steer_text(steps))
    asked = await s.until(lambda e: isinstance(e, ApprovalRequested))
    assert asked[-1].kind == "plan" and SteerDelivered("m1") in s.events
    await s.orch.steer("m2", "and keep it short")
    assert len(_wrote(s, STEER)) == 1
    await s.orch.answer(asked[-1].request_id, "deny")
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert events[-2:] == [SteerReturned("m2", "no_turn"), events[-1]] and events[-1].status == "completed"
    assert len(_wrote(s, STEER)) == 1 and s.records("mismatch") == []
    await s.close()


async def test_a_steer_sent_while_the_plan_waits_goes_into_the_turn_that_carries_the_plan_out(tmp_path: Path) -> None:
    """No capture has this: `plan_flow` with one `turn/steer` call and its reply put into the second Codex turn
    right after its `turn/started`. The steer is written with that turn's id once Codex names it; no item comes
    for it in the capture, so it comes back `failed` when the turn completes."""
    p = _plan_flow()
    turn_c = list(p["C"])
    at = next(i for i, st in enumerate(turn_c) if st["dir"] == "in" and st["msg"].get("method") == "turn/started")
    turn_c[at + 1: at + 1] = [{"dir": "out", "msg": {"id": 900, "method": STEER, "params": {}}},
                              {"dir": "in", "msg": {"id": 900, "result": {"turnId": TURN_C}}}]
    s = Session(tmp_path, p["start"] + p["enter"] + p["A"] + p["prepare"] + p["leave"] + turn_c)
    got, request = await _plan_open(s)
    await s.orch.steer("m1", "and add a comment")
    assert _wrote(s, STEER) == []
    await s.orch.answer(request.request_id, "allow")
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert s.params(STEER) == [{"threadId": THREAD, "expectedTurnId": TURN_C,
                                "input": [{"type": "text", "text": "and add a comment"}]}]
    assert events[-2:] == [SteerReturned("m1", "failed", TURN_ENDED_UNSHOWN), events[-1]] and events[-1].status == "completed"
    assert s.records("mismatch") == []
    await s.close()


# --- A refusal with a message ---------------------------------------------------------------------


async def test_no_with_a_message_on_a_command_declines_it_then_steers_the_message_in(tmp_path: Path) -> None:
    """`steer_decline_first`: the decline, then the message as a steer. Codex reads it next. It is shown once,
    as a notice when Codex has it; nothing else is said about it."""
    steps = _steps("steer_decline_first")
    note = _steer_text(steps)
    s = Session(tmp_path, steps)
    await s.ready()
    await s.orch.send("make a file")
    asked = await s.until(lambda e: isinstance(e, ApprovalRequested))
    request = asked[-1]
    assert request.kind == "command" and request.can_add_message
    await s.orch.answer(request.request_id, "deny", message=f"  {note}\n")
    await s.until(lambda e: isinstance(e, TurnEnded))
    events = s.events
    assert _answers(s) == [{"id": 0, "result": {"decision": "decline"}}]
    assert s.params(STEER) == [{"threadId": THREAD, "expectedTurnId": CODEX_TURN,
                                "input": [{"type": "text", "text": note}]}]
    methods = [m.get("method") or "reply" for m in s.written()]
    assert methods.index("reply") < methods.index(STEER)
    assert _steer_notices(events) == [NOTE_SHOWN.format(text=note)]
    assert not _of(events, SteerDelivered) and not _of(events, SteerReturned) and not _of(events, CallFailed)
    result, = _activity(events, "command_result")
    notice = next(i for i, e in enumerate(events) if isinstance(e, Activity) and e.event.raw_type == STEER)
    assert result.status == "declined" and notice < _at_event(events, _of_item("msg_0002"))[0]
    assert events[-1].status == "completed" and _activity(events, "message")[-1].text == "steered"
    assert s.records("mismatch") == []
    await s.close()


async def test_no_with_a_message_on_an_mcp_tool_declines_it_then_steers_the_message_in(tmp_path: Path) -> None:
    """`steer_decline_tool`: the MCP tool call is declined (`action: decline`) and fails as refused by the user;
    the message follows as a steer."""
    steps = _steps("steer_decline_tool")
    note = _steer_text(steps)
    s = Session(tmp_path, steps)
    await s.ready()
    await s.orch.send("use the tool")
    asked = await s.until(lambda e: isinstance(e, ApprovalRequested))
    assert asked[-1].kind == "mcp" and asked[-1].can_add_message
    await s.orch.answer(asked[-1].request_id, "deny", message=note)
    await s.until(lambda e: isinstance(e, TurnEnded))
    events = s.events
    assert _answers(s) == [{"id": 0, "result": {"action": "decline"}}]
    assert [p["input"] for p in s.params(STEER)] == [[{"type": "text", "text": note}]]
    assert _steer_notices(events) == [NOTE_SHOWN.format(text=note)] and not _of(events, CallFailed)
    assert events[-1].status == "completed" and _activity(events, "message")[-1].text == "steered"
    assert s.records("mismatch") == []
    await s.close()


async def test_a_message_that_cannot_reach_codex_is_one_failed_answer(tmp_path: Path) -> None:
    steps = _steps("steer_decline_first")
    s = Session(tmp_path, _refused(steps, NO_ACTIVE_TURN))
    await s.ready()
    await s.orch.send("make a file")
    asked = await s.until(lambda e: isinstance(e, ApprovalRequested))
    await s.orch.answer(asked[-1].request_id, "deny", message=_steer_text(steps))
    await s.until(lambda e: isinstance(e, TurnEnded))
    events = s.events
    assert _of(events, CallFailed) == [CallFailed("answer", NOTE_LOST.format(why="the turn had ended."))]
    assert not _steer_notices(events) and not _of(events, SteerReturned)
    await s.close()


async def test_a_message_goes_with_no_on_the_sessions_own_requests_only(tmp_path: Path) -> None:
    """A file change and a command of the session's own thread can carry one; a sub-agent's cannot."""
    s = Session(tmp_path / "own", "patch")
    await s.ready()
    events = await _turn_answering(s, "go", _choose("allow", "allow", "allow"))
    assert {r.kind for r in _of(events, ApprovalRequested)} == {"command", "edit"}
    assert all(r.can_add_message for r in _of(events, ApprovalRequested))
    await s.close()
    s = Session(tmp_path / "child", "child")
    await s.ready()
    events = await _turn_answering(s, "go", _choose("allow"))
    request, = _of(events, ApprovalRequested)
    assert request.title.startswith("Sub-agent") and not request.can_add_message
    await s.close()


async def test_a_message_with_any_answer_but_no_is_not_sent(tmp_path: Path) -> None:
    s = Session(tmp_path / "allow", "approve_command")
    await s.ready()
    await s.orch.send("go")
    asked = await s.until(lambda e: isinstance(e, ApprovalRequested))
    await s.orch.answer(asked[-1].request_id, "allow", message="careful")
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert _wrote(s, STEER) == [] and not _steer_notices(events) and not _of(events, CallFailed)
    await s.close()
    s = Session(tmp_path / "stop", "cancel_command")
    await s.ready()
    await s.orch.send("go")
    asked = await s.until(lambda e: isinstance(e, ApprovalRequested))
    await s.orch.answer(asked[-1].request_id, "stop", message="never mind")
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert _wrote(s, STEER) == [] and events[-1].status == "interrupted" and not _of(events, CallFailed)
    await s.close()


async def test_a_sub_agents_request_answered_no_with_a_message_sends_no_steer(tmp_path: Path) -> None:
    steps = _steps("child")
    s = Session(tmp_path, steps)
    await s.ready()
    await s.orch.send("go")
    asked = await s.until(lambda e: isinstance(e, ApprovalRequested))
    assert asked[-1].title.startswith("Sub-agent")
    await s.orch.answer(asked[-1].request_id, "deny", message="not that")
    await until(lambda: bool(_answers(s)))
    assert _answers(s) == [{"id": 0, "result": {"decision": "decline"}}]
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert _wrote(s, STEER) == [] and not _steer_notices(events) and not _of(events, CallFailed)
    await s.close()


async def test_a_steer_codex_accepted_and_never_showed_before_the_turn_completed_is_not_sent_again(tmp_path: Path) -> None:
    """Not recorded: a turn that completes by itself with an accepted steer not yet shown. Composed from
    `steer_twice`'s second turn with the interrupt taken out and the turn's end made `completed`. What Codex
    does with such a message is not known, so it must not come back as `no_turn` (the screen would send it
    again): it comes back `failed` with a line, for the user to decide."""
    steps = _steps("steer_twice")
    turn = copy.deepcopy(_turn(steps, 1))
    stop = next(st["msg"]["id"] for st in turn if st["dir"] == "out" and st["msg"].get("method") == "turn/interrupt")
    turn = [st for st in turn
            if not (st["dir"] == "out" and st["msg"].get("method") == "turn/interrupt")
            and not (st["dir"] == "in" and st["msg"].get("id") == stop and "method" not in st["msg"])]
    assert turn[-1]["msg"]["method"] == "turn/completed"
    turn[-1]["msg"]["params"]["turn"]["status"] = "completed"
    s = Session(tmp_path, _start(steps) + turn)
    await s.ready()
    await s.orch.send("a long list")
    await _first_piece(s)
    await s.orch.steer("m1", _steer_text(steps, 2))
    await s.until(lambda e: isinstance(e, TurnEnded))
    events = s.events
    assert not _of(events, SteerDelivered)
    assert _of(events, SteerReturned) == [SteerReturned("m1", "failed", TURN_ENDED_UNSHOWN)]
    assert events.index(SteerReturned("m1", "failed", TURN_ENDED_UNSHOWN)) < len(events) - 1
    assert events[-1].status == "completed" and s.records("mismatch") == []
    await s.close()

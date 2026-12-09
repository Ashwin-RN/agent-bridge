"""abc's NVIDIA route: yes to a plan writes no `thread/prepareApprovedPlan`.

On NVIDIA's server that call breaks the session: it saves an item in the thread's history that every later request
carries and NVIDIA refuses (see `nvidia.py`). So the prompt that carries out the plan is taken at once, and the rest
of yes is the Codex route's: the leaving update, its reply, then `turn/start` with "Implement the plan.".

Every test plays `tests/fixtures/chat/nvidia/plan_approved.jsonl` (Codex 0.172.0 with abc's exact wire for this
route, sanitised: start-up, the switch into plan, a plan turn, the leaving update, the turn that carries the plan
out, a plain turn) through `tests/rpc_standin.py` and the real adapter; none starts the real CLI or calls NVIDIA.
The stand-in matches what abc writes by method only, so the tests read what abc wrote, in order, from the
stand-in's record and from abc's own wire log. The Stop test plays the recording up to the leaving update's reply.

The races of a mode switch with yes are composed from the recording's pieces (`_pieces`) with refusals written
here, since Codex refused no call in any capture; each test says what it put together. abc's calls do not yield, so
two calls made one after the other are both written before any reply is read.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

from test_chat_codex import _activity, _of, until
from test_chat_nvidia import MODEL, THREAD, NvSession, _steps

from agent_bridge.chat.codex_history import IMPLEMENT_PLAN
from agent_bridge.chat.contract import (
    Activity,
    ApprovalClosed,
    ApprovalRequested,
    CallFailed,
    StateChanged,
    TurnEnded,
    TurnStarted,
)

FIXTURE = "plan_approved"
PREPARE = "thread/prepareApprovedPlan"
SETTINGS = "thread/settings/update"
LEAVE = {"threadId": THREAD, "approvalPolicy": "never", "sandboxPolicy": {"type": "workspaceWrite"},
         "collaborationMode": {"mode": "default", "settings": {"model": MODEL, "reasoning_effort": "high",
                                                               "developer_instructions": None}}}
CARRY_OUT = {"threadId": THREAD, "input": [{"type": "text", "text": IMPLEMENT_PLAN}], "effort": "high"}
SECOND_TURN_FIRST_ITEM = "rs_0006"  # the reasoning that opens the Codex turn carrying out the plan


def _recorded(method: str) -> list[Any]:
    """The params of each `method` abc wrote in the recording, in order."""
    return [st["msg"].get("params") for st in _steps(FIXTURE)
            if st["dir"] == "out" and st["msg"].get("method") == method]


def _out(s: NvSession) -> list[dict[str, Any]]:
    """What abc wrote, in order, from its own wire log: set as each line is written."""
    return [m for d, m in s.wire if d == "out"]


def _out_methods(s: NvSession) -> list[str | None]:
    return [m.get("method") for m in _out(s)]


async def _plan_open(s: NvSession) -> tuple[list[Any], ApprovalRequested]:
    """Starts `s`, switches to plan and sends the recorded plan turn, which ends with the plan approval."""
    await s.ready()
    await s.orch.set_mode("plan")
    switched = await s.until(lambda e: isinstance(e, (StateChanged, CallFailed)))
    assert switched and switched[-1] == StateChanged(mode="plan"), switched
    await s.orch.send(_recorded("turn/start")[0]["input"][0]["text"])
    got = await s.until(lambda e: isinstance(e, (ApprovalRequested, TurnEnded)))
    assert got and isinstance(got[-1], ApprovalRequested) and got[-1].kind == "plan", got
    return got, got[-1]


async def test_yes_carries_out_the_plan_in_the_same_turn_after_the_leaving_update_with_no_prepare_call(
        tmp_path: Path) -> None:
    s = NvSession(tmp_path, FIXTURE)
    got, request = await _plan_open(s)
    await s.orch.answer(request.request_id, "allow")
    events = got + await s.until(lambda e: isinstance(e, TurnEnded))
    assert PREPARE not in _out_methods(s)
    assert PREPARE not in [m.get("method") for m in s.written()]
    # one abc turn over the two Codex turns, back in workspace before the carried-out turn's first item
    started, = _of(events, TurnStarted)
    ended, = _of(events, TurnEnded)
    assert (ended.turn_id, ended.status, ended.error) == (started.turn_id, "completed", None)
    closed, = _of(events, ApprovalClosed)
    back = [e for e in events if isinstance(e, StateChanged)]
    assert closed == ApprovalClosed(request.request_id, "answered") and back == [StateChanged(mode="workspace")]
    first = next(e for e in events if isinstance(e, Activity) and e.event.item_id == SECOND_TURN_FIRST_ITEM)
    assert events.index(closed) < events.index(back[0]) < events.index(first) < events.index(ended)
    done = [st["msg"]["params"]["item"]["text"] for st in _steps(FIXTURE) if st["dir"] == "in"
            and st["msg"].get("method") == "item/completed" and st["msg"]["params"]["item"]["type"] == "agentMessage"]
    assert _activity(events, "message")[-1].text == done[2]  # the carried-out turn's reply
    # the wire: the leaving update, its reply read, then turn/start with the prompt
    assert [m.get("method") for m in s.written()] == ["initialize", "initialized", "account/read", "model/list",
                                                       "thread/start", SETTINGS, "turn/start", SETTINGS, "turn/start"]
    assert s.params(SETTINGS)[1] == LEAVE == _recorded(SETTINGS)[1]
    assert s.params("turn/start")[1] == CARRY_OUT == _recorded("turn/start")[1]
    out = [(i, m) for i, (d, m) in enumerate(s.wire) if d == "out"]
    wrote_leave, leave = [(i, m) for i, m in out if m.get("method") == SETTINGS][1]
    wrote_carry = [i for i, m in out if m.get("method") == "turn/start"][1]
    read_reply = next(i for i, (d, m) in enumerate(s.wire) if d == "in" and "method" not in m
                      and m.get("id") == leave["id"])
    assert wrote_leave < read_reply < wrote_carry
    assert s.records("mismatch") == []
    await s.close()


async def test_a_plain_turn_after_the_approved_plan_completes(tmp_path: Path) -> None:
    """Codex sends the whole history with each request, so a turn after the approval shows the session is sound."""
    s = NvSession(tmp_path, FIXTURE)
    _, request = await _plan_open(s)
    await s.orch.answer(request.request_id, "allow")
    await s.until(lambda e: isinstance(e, TurnEnded))
    events = await s.turn(_recorded("turn/start")[2]["input"][0]["text"])
    assert PREPARE not in _out_methods(s)
    assert _of(s.events, TurnEnded)[0].status == "completed"
    assert events[-1].status == "completed" and events[-1].error is None
    assert _activity(events, "message")[-1].text == "ok"
    assert s.params("turn/start") == _recorded("turn/start")
    assert s.params("turn/start")[2]["input"] == [{"type": "text", "text": "Reply with the single word ok."}]
    assert s.records("mismatch") == []
    await s.close()


async def test_stop_right_after_yes_ends_the_turn_at_once_and_the_session_still_leaves_plan(tmp_path: Path) -> None:
    """The recording up to the leaving update's reply and what follows it, before the turn that carries the plan out.
    The prompt is taken at once, so the leaving update is already written when `answer` returns."""
    steps = _steps(FIXTURE)
    carry = [i for i, st in enumerate(steps) if st["dir"] == "out" and st["msg"].get("method") == "turn/start"][1]
    s = NvSession(tmp_path, steps[:carry])
    _, request = await _plan_open(s)
    await s.orch.answer(request.request_id, "allow")
    await s.orch.interrupt()  # nothing else runs in between: the leaving update is written, its reply not read
    events = await s.until(lambda e: isinstance(e, StateChanged) and e.mode == "workspace")
    assert PREPARE not in _out_methods(s)
    ended, = _of(s.events, TurnEnded)
    assert (ended.status, ended.error) == ("interrupted", None)
    assert events[-1] == StateChanged(mode="workspace")  # applied once Codex confirms it
    assert s.events.index(ended) < s.events.index(events[-1])
    assert _out_methods(s).count("turn/start") == 1 and _out_methods(s).count(SETTINGS) == 2
    assert "turn/interrupt" not in _out_methods(s)
    assert s.records("mismatch") == []
    await s.close()


# --- a mode switch racing yes -------------------------------------------------------------------------------------


def _pieces() -> dict[str, list[dict[str, Any]]]:
    """`plan_approved` cut at the calls abc makes: the start-up, the switch into plan, the plan turn, the leaving
    update, the turn that carries the plan out and the plain turn."""
    steps = _steps(FIXTURE)
    enter, plan, leave, carry, plain = [i for i, st in enumerate(steps) if st["dir"] == "out"
                                        and st["msg"].get("method") in (SETTINGS, "turn/start")]
    return {"start": steps[:enter], "enter": steps[enter:plan], "plan": steps[plan:leave],
            "leave": steps[leave:carry], "carry": steps[carry:plain], "plain": steps[plain:]}


def _error(call: dict[str, Any], message: str) -> dict[str, Any]:
    """The reply to the client request `call` as an error. No capture has one."""
    return {"dir": "in", "msg": {"id": call["msg"]["id"], "error": {"code": -32600, "message": message}}}


def _read_at(s: NvSession, request: dict[str, Any]) -> int:
    """Where in abc's wire log the reply to the request `request` (as abc wrote it) was read."""
    return next(i for i, (d, m) in enumerate(s.wire)
                if d == "in" and "method" not in m and m.get("id") == request["id"])


def _written_at(s: NvSession, method: str, n: int) -> tuple[int, dict[str, Any]]:
    """Where in abc's wire log its `n`th `method` call (from 0) was written, and the call."""
    return [(i, m) for i, (d, m) in enumerate(s.wire) if d == "out" and m.get("method") == method][n]


async def test_yes_with_a_switch_out_of_plan_unanswered_waits_for_it_and_leaves_plan_when_it_is_refused(
        tmp_path: Path) -> None:
    """Composed: the start-up, the switch into plan and the plan turn; a switch to ask answered with an error
    (written here); the recorded leaving update and the turn that carries the plan out. Yes comes while the switch
    is unanswered: the turn may not start until Codex has said which mode the session is in."""
    p = _pieces()
    ask = {"dir": "out", "msg": {"id": 901, "method": SETTINGS, "params": {}}}
    s = NvSession(tmp_path, p["start"] + p["enter"] + p["plan"] + [ask, _error(ask, "not now")] + p["leave"]
                  + p["carry"])
    got, request = await _plan_open(s)
    await s.orch.set_mode("ask")
    await s.orch.answer(request.request_id, "allow")  # nothing runs in between: the switch is not answered yet
    assert _out_methods(s).count("turn/start") == 1 and _out_methods(s).count(SETTINGS) == 2
    events = got + await s.until(lambda e: isinstance(e, TurnEnded))
    ended = _of(events, TurnEnded)[-1]
    assert (ended.status, ended.error) == ("completed", None)
    assert _of(events, CallFailed) == [CallFailed("set_mode", "Codex did not switch the mode to ask: not now")]
    assert [e for e in events if isinstance(e, StateChanged)] == [StateChanged(mode="workspace")]
    assert [m.get("method") for m in s.written()][-3:] == [SETTINGS, SETTINGS, "turn/start"]
    assert s.params(SETTINGS)[1]["approvalPolicy"] == "on-request"  # the user's switch
    assert s.params(SETTINGS)[2] == LEAVE and s.params("turn/start")[1] == CARRY_OUT
    asked_at, asked = _written_at(s, SETTINGS, 1)
    left_at, _ = _written_at(s, SETTINGS, 2)
    assert asked_at < _read_at(s, asked) < left_at  # the leaving update follows the refusal
    assert s.records("mismatch") == []
    await s.close()


async def test_yes_with_a_switch_out_of_plan_unanswered_waits_for_it_and_keeps_that_mode_when_it_is_confirmed(
        tmp_path: Path) -> None:
    """Composed: the start-up, the switch into plan and the plan turn; a switch to ask answered `{}` (written here);
    then the recorded turn that carries the plan out, with no leaving update before it."""
    p = _pieces()
    ask = [{"dir": "out", "msg": {"id": 901, "method": SETTINGS, "params": {}}}, {"dir": "in", "msg": {"id": 901,
                                                                                                    "result": {}}}]
    s = NvSession(tmp_path, p["start"] + p["enter"] + p["plan"] + ask + p["carry"])
    got, request = await _plan_open(s)
    await s.orch.set_mode("ask")
    await s.orch.answer(request.request_id, "allow")
    events = got + await s.until(lambda e: isinstance(e, TurnEnded))
    assert (_of(events, TurnEnded)[-1].status, _of(events, TurnEnded)[-1].error) == ("completed", None)
    assert [e.mode for e in s.events if isinstance(e, StateChanged)] == ["plan", "ask"]
    assert [m.get("method") for m in s.written()][-2:] == [SETTINGS, "turn/start"]
    assert s.params("turn/start")[1] == CARRY_OUT
    asked_at, asked = _written_at(s, SETTINGS, 1)
    assert asked_at < _read_at(s, asked) < _written_at(s, "turn/start", 1)[0]
    assert s.records("mismatch") == []
    await s.close()


async def test_a_message_sent_after_stop_while_leaving_plan_waits_for_the_update_and_a_refusal_keeps_plan(
        tmp_path: Path) -> None:
    """Composed: the start-up, the switch into plan and the plan turn; the leaving update answered with an error
    (written here); then the plan turn again, played as the turn of the message sent right after Stop (the screen
    sends a queued message as soon as the turn ends)."""
    p = _pieces()
    leave = p["leave"][0]
    queued = "Plan it again, please."
    s = NvSession(tmp_path, p["start"] + p["enter"] + p["plan"] + [leave, _error(leave, "busy")]
                  + copy.deepcopy(p["plan"]))
    _, request = await _plan_open(s)
    await s.orch.answer(request.request_id, "allow")  # the leaving update is written, its reply not read
    await s.orch.interrupt()  # ends the turn at once
    await s.orch.send(queued)
    assert _out_methods(s).count("turn/start") == 1  # its turn/start waits for the update
    events = await s.until(lambda e: isinstance(e, ApprovalRequested) or (isinstance(e, TurnEnded)
                                                                         and e.turn_id != "t1"))
    first, = [e for e in s.events if isinstance(e, TurnEnded)]
    assert (first.turn_id, first.status) == ("t1", "interrupted")
    assert TurnStarted("t2", "user") in s.events
    assert CallFailed("set_mode", "Codex did not leave plan mode: busy") in events
    assert not [e for e in s.events if isinstance(e, StateChanged) and e.mode != "plan"]  # still in plan
    # the session stayed in plan, so the turn was read as a planning one: its plan opens the approval
    asked = events[-1]
    assert isinstance(asked, ApprovalRequested) and (asked.kind, asked.request_id) == ("plan", "plan:t2")
    left_at, left = _written_at(s, SETTINGS, 1)
    started_at, started_ = _written_at(s, "turn/start", 1)
    assert left_at < _read_at(s, left) < started_at
    assert started_["params"]["input"] == [{"type": "text", "text": queued}]
    assert s.records("mismatch") == []
    await s.close()


async def test_a_refused_start_of_the_plan_s_turn_after_a_newer_mode_choice_keeps_that_choice(tmp_path: Path) -> None:
    """Composed: the start-up, the switch into plan, the plan turn and the leaving update; then the `turn/start`
    that carries the plan out and a switch to ask (written here) read together, so the switch is made while that
    `turn/start` waits for its reply; then that reply as an error and the switch's `{}` (both written here)."""
    p = _pieces()
    carry = p["carry"][0]
    ask = {"dir": "out", "msg": {"id": 951, "method": SETTINGS, "params": {}}}
    s = NvSession(tmp_path, p["start"] + p["enter"] + p["plan"] + p["leave"]
                  + [carry, ask, _error(carry, "too large"), {"dir": "in", "msg": {"id": 951, "result": {}}}])
    _, request = await _plan_open(s)
    await s.orch.answer(request.request_id, "allow")
    await until(lambda: sum(1 for d, m in s.wire if d == "out" and m.get("method") == "turn/start") == 2)
    await s.orch.set_mode("ask")  # the user's newer choice: Codex refuses the turn only once it has it
    await s.until(lambda e: isinstance(e, StateChanged) and e.mode == "ask")
    ended = _of(s.events, TurnEnded)[-1]
    assert (ended.status, ended.error) == ("failed", "Codex did not start carrying out the plan: too large")
    assert [e.mode for e in s.events if isinstance(e, StateChanged)] == ["plan", "workspace", "ask"]
    assert _out_methods(s).count(SETTINGS) == 3  # into plan, out of it, ask: nothing sends it back to plan
    assert s.params(SETTINGS)[2]["approvalPolicy"] == "on-request"
    assert s.records("mismatch") == []
    await s.close()


async def test_stop_on_a_turn_held_for_the_leaving_update_ends_it_and_nothing_starts_once_codex_answers(
        tmp_path: Path) -> None:
    """Composed as for a message sent after Stop while leaving plan, without the turn that would follow: the
    leaving update answered with an error (written here), then nothing more."""
    p = _pieces()
    leave = p["leave"][0]
    s = NvSession(tmp_path, p["start"] + p["enter"] + p["plan"] + [leave, _error(leave, "busy")])
    _, request = await _plan_open(s)
    await s.orch.answer(request.request_id, "allow")  # the leaving update is written, its reply not read
    await s.orch.interrupt()
    await s.orch.send("Plan it again, please.")  # held for the leaving update
    await s.orch.interrupt()  # ends the held turn at once: no Codex turn runs
    events = await s.until(lambda e: isinstance(e, CallFailed))
    assert events[-1] == CallFailed("set_mode", "Codex did not leave plan mode: busy")
    ended = _of(s.events, TurnEnded)
    assert [(e.turn_id, e.status) for e in ended] == [("t1", "interrupted"), ("t2", "interrupted")]
    assert len(_of(s.events, ApprovalClosed)) == 1  # the plan approval's, closed once
    await s.close()
    assert _out_methods(s).count("turn/start") == 1  # the planning turn's only: none was written for the second
    assert s.records("mismatch") == []

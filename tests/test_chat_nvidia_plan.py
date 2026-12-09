"""abc's NVIDIA route: yes to a plan writes no `thread/prepareApprovedPlan`.

On NVIDIA's server that call breaks the session: it saves an item in the thread's history that every later request
carries and NVIDIA refuses (see `nvidia.py`). So the prompt that carries out the plan is taken at once, and the rest
of yes is the Codex route's: the leaving update, its reply, then `turn/start` with "Implement the plan.".

Every test plays `tests/fixtures/chat/nvidia/plan_approved.jsonl` (Codex 0.172.0 with abc's exact wire for this
route, sanitised: start-up, the switch into plan, a plan turn, the leaving update, the turn that carries the plan
out, a plain turn) through `tests/rpc_standin.py` and the real adapter; none starts the real CLI or calls NVIDIA.
The stand-in matches what abc writes by method only, so the tests read what abc wrote, in order, from the
stand-in's record and from abc's own wire log. The Stop test plays the recording up to the leaving update's reply.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from test_chat_codex import _activity, _of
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


async def test_yes_carries_out_the_plan_in_the_same_turn_with_no_prepare_call(tmp_path: Path) -> None:
    s = NvSession(tmp_path, FIXTURE)
    got, request = await _plan_open(s)
    await s.orch.answer(request.request_id, "allow")
    events = got + await s.until(lambda e: isinstance(e, TurnEnded))
    assert PREPARE not in _out_methods(s)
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
    assert s.records("mismatch") == []
    await s.close()


async def test_yes_writes_the_leaving_update_and_reads_its_reply_before_turn_start(tmp_path: Path) -> None:
    s = NvSession(tmp_path, FIXTURE)
    _, request = await _plan_open(s)
    await s.orch.answer(request.request_id, "allow")
    await s.until(lambda e: isinstance(e, TurnEnded))
    assert PREPARE not in _out_methods(s)
    assert PREPARE not in [m.get("method") for m in s.written()]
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

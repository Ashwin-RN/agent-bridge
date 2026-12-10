"""abc's agy route: fixes from the review of its first part (G8 to G14), played against the recordings of agy in
`tests/fixtures/chat/agy/` through `tests/rpc_standin.py`, as the other agy tests are.

No test starts the real agy: `command` names the stand-in, `agy_bin` a file that does not exist, and the one test of
the bridge's configured program (G13) runs with no agy on PATH or in LOCALAPPDATA and a wrapper of the stand-in as
the configured program. Each variant of a recording is built in memory, and each test says how and why.
"""

from __future__ import annotations

import asyncio
import copy
import json
import os
import signal
import stat
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from test_chat_agy import (
    HYDROGEN,
    SESSION,
    START,
    AgySession,
    _at,
    _method,
    _prompt_steps,
    _prompt_text,
    _reply_to,
    _steps,
    _switch,
)
from test_chat_agy_sessions import S1, S2, _ask, _error, _second_new
from test_chat_agy_steer import _prompts, _wire_at
from test_chat_app import FakeClock, rows, started, wait_until
from test_chat_codex import STANDIN, WAIT, _activity, _of, until

from agent_bridge.backends.agy import resolve_agy_command
from agent_bridge.chat import cli
from agent_bridge.chat.agy import NEW_REFUSED, AgyOrchestrator, _history
from agent_bridge.chat.app import ChatApp
from agent_bridge.chat.contract import (
    ApprovalClosed,
    ApprovalRequested,
    CallFailed,
    SessionEnded,
    SessionOptions,
    SessionReady,
    StateChanged,
    SteerDelivered,
    SteerReturned,
    TurnEnded,
)
from agent_bridge.chat.transcript import AssistantRow
from agent_bridge.process_control import is_pid_alive

CANCEL = {"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": SESSION}}
BIG = 4 << 20  # characters of a steer far larger than any pipe's buffer
NEON = "gemini-4-neon"
ORCHESTRATOR = "gemini-pro-orchestrator"
PLAN = "C:/home/.gemini/antigravity-cli/brain/00000000-0000-4000-8000-000000000001/implementation_plan.md"


def _kill(*pids: int) -> None:
    """Ends processes a failed test left behind (the stand-in that stopped reading, its grandchild)."""
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass


def _steer_writes(s: AgySession, text: str) -> list[int]:
    return [i for i, (way, m) in enumerate(s.wire) if way == "out" and m.get("method") == "session/prompt"
            and m["params"]["prompt"][0]["text"] == text]


def _moved(s: AgySession, after: int, call_id: str = "call_1") -> int:
    """The first update after wire line `after` that moves `call_id` on from waiting."""
    return next(i for i, (way, m) in enumerate(s.wire) if i > after and way == "in"
                and m.get("params", {}).get("update", {}).get("toolCallId") == call_id
                and m["params"]["update"].get("status") == "in_progress")


# --- G8: Stop and close when agy does not read ---------------------------------------------------------------------


def _stuck() -> list[dict[str, Any]]:
    """`tools` up to its first command's start (step 17), a pause in which abc writes a steer of 4 MB, the command's
    pending update and request (steps 18 and 19), then a grandchild and a stand-in that stops reading: from the steer
    on nothing abc writes is read, so the pipe stays full."""
    steps = _steps("tools")
    asked = _at(steps, _method("session/request_permission"))
    assert asked == 19 and steps[17]["msg"]["params"]["update"]["status"] == "in_progress"
    return steps[:18] + [{"dir": "sleep", "s": 1.0}] + steps[18:asked + 1] + [{"dir": "child"}, {"dir": "hang"}]


async def _stuck_session(tmp_path: Path) -> tuple[AgySession, ApprovalRequested, list[int]]:
    s = AgySession(tmp_path, _stuck(), close_grace_seconds=0.5)
    await s.ready()
    await s.orch.send("go")
    await s.until(lambda e: bool(_activity([e], "command")))
    await s.orch.steer("m1", "x" * BIG)  # nothing waits yet: written at once, and never read
    request = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    await until(lambda: bool(s.records("hang")))
    pids = [s.records("start")[0]["pid"], s.records("child")[0]["pid"]]
    peer = s.orch._peer
    assert peer is not None and peer._proc is not None and peer._proc.stdin is not None
    # the pipe took a little at most (on POSIX its 64 KiB): a drain would wait
    assert peer._proc.stdin.transport.get_write_buffer_size() > BIG - (1 << 20)
    return s, request, pids


async def test_close_with_agy_not_reading_a_full_pipe_still_answers_the_approval_and_ends_the_process(
        tmp_path: Path) -> None:
    s, request, pids = await _stuck_session(tmp_path)
    began = time.monotonic()
    try:
        rest = await s.close()
    except BaseException:
        _kill(*pids)
        raise
    took = time.monotonic() - began
    assert [type(e) for e in rest] == [ApprovalClosed, SteerReturned, TurnEnded, SessionEnded]
    assert rest[0] == ApprovalClosed(request.request_id, "cancelled") and rest[1] == SteerReturned("m1", "stopped")
    assert rest[2] == TurnEnded("t1", "interrupted") and rest[3].reason == "closed"
    written = [m for way, m in s.wire if way == "out"]
    assert written[-2:] == [CANCEL, {"jsonrpc": "2.0", "id": "1", "result": {"outcome": {"outcome": "cancelled"}}}]
    assert took < 8.0, took
    await until(lambda: not any(is_pid_alive(pid) for pid in pids))


async def test_a_close_while_stop_is_on_its_way_does_not_cut_stop_off_before_it_answers_the_approval(
        tmp_path: Path) -> None:
    s, request, pids = await _stuck_session(tmp_path)
    stopping = asyncio.ensure_future(s.orch.interrupt())
    await asyncio.sleep(0.1)  # the Stop is under way: agy does not read what it writes
    try:
        rest = await s.close()
        await asyncio.wait_for(stopping, WAIT)
    except BaseException:
        _kill(*pids)
        raise
    written = [m for way, m in s.wire if way == "out"]
    assert written[-2:] == [CANCEL, {"jsonrpc": "2.0", "id": "1", "result": {"outcome": {"outcome": "cancelled"}}}]
    assert ApprovalClosed(request.request_id, "cancelled") in s.events
    assert TurnEnded("t1", "interrupted") in rest and rest[-1].reason == "closed"
    await until(lambda: not any(is_pid_alive(pid) for pid in pids))


# --- G9: a steer is delivered on evidence of its own ---------------------------------------------------------------


async def test_a_steer_agy_refuses_after_the_running_prompt_replied_is_not_delivered_and_goes_again(
        tmp_path: Path) -> None:
    """`steer_race` with the first prompt's reply (step 25) moved before agy's refusal of the steer (step 21): the
    reply says nothing of the steer, so the steer is held, written again once the call moves on, and delivered."""
    steps = _steps("steer_race")
    first, steered = _prompt_steps(steps)[:2]
    reply, refusal = _reply_to(steps, first), _at(steps, lambda m: "error" in m)
    assert (steered, refusal, reply) == (18, 21, 25)
    s = AgySession(tmp_path, steps[:refusal] + [steps[reply]] + steps[refusal:reply] + steps[reply + 1:])
    await s.ready()
    await s.orch.send(_prompt_text(steps, first))
    await s.until(lambda e: bool(_activity([e], "command")))
    await s.orch.steer("m1", _prompt_text(steps, steered))
    request = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    await until(lambda: any("error" in m for way, m in s.wire if way == "in"))
    await s.until(lambda e: False, timeout=0.3)
    assert not _of(s.events, SteerDelivered) and not _of(s.events, TurnEnded)
    await s.orch.answer(request.request_id, "allow")
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    text = _prompt_text(steps, steered)
    assert _prompts(s) == [_prompt_text(steps, first), text, text]
    assert _of(s.events, SteerDelivered) == [SteerDelivered("m1")] and not _of(s.events, SteerReturned)
    assert events[-1].status == "completed" and events[-1].error is None
    await s.close()
    assert s.records("mismatch") == []


async def test_a_refused_steer_whose_call_never_moves_on_after_the_answer_goes_again_after_a_pause(
        tmp_path: Path) -> None:
    """The replay above without the call's updates after the answer (steps 23 and 26): every prompt written has
    replied and agy never says the call moved on, so after a pause the steer is written again anyway, agy takes it
    (a piece, step 27, then its reply) and the turn ends by itself."""
    steps = _steps("steer_race")
    first, steered = _prompt_steps(steps)[:2]
    reply, refusal = _reply_to(steps, first), _at(steps, lambda m: "error" in m)
    assert [steps[i]["msg"]["params"]["update"]["status"] for i in (23, 26)] == ["in_progress", "completed"]
    s = AgySession(tmp_path, steps[:refusal] + [steps[reply]] + steps[refusal:23] + [steps[24]] + steps[27:])
    await s.ready()
    await s.orch.send(_prompt_text(steps, first))
    await s.until(lambda e: bool(_activity([e], "command")))
    text = _prompt_text(steps, steered)
    await s.orch.steer("m1", text)
    request = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    await until(lambda: any("error" in m for way, m in list(s.wire) if way == "in"))
    await s.orch.answer(request.request_id, "allow")
    answered = time.monotonic()
    await until(lambda: len(_steer_writes(s, text)) == 2)
    assert time.monotonic() - answered >= 0.8
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert _prompts(s) == [_prompt_text(steps, first), text, text]
    assert _of(s.events, SteerDelivered) == [SteerDelivered("m1")] and not _of(s.events, SteerReturned)
    assert events[-1].status == "completed" and events[-1].error is None
    await s.close()
    assert s.records("mismatch") == []


# --- G12: a refusal that comes before the pending update -----------------------------------------------------------


async def test_a_steer_refused_before_the_pending_update_waits_for_the_call_to_move_on(tmp_path: Path) -> None:
    """`steer_race` with agy's refusal (step 21) moved before the command's pending update and request (steps 19 and
    20): nothing is known to wait when the refusal comes, and the steer is written again once the call moves on."""
    steps = _steps("steer_race")
    first, steered = _prompt_steps(steps)[:2]
    s = AgySession(tmp_path, steps[:19] + [steps[21]] + steps[19:21] + steps[22:])
    await s.ready()
    await s.orch.send(_prompt_text(steps, first))
    await s.until(lambda e: bool(_activity([e], "command")))
    await s.orch.steer("m1", _prompt_text(steps, steered))
    request = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    await s.orch.answer(request.request_id, "allow")
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    text = _prompt_text(steps, steered)
    assert _prompts(s) == [_prompt_text(steps, first), text, text]
    answer = _wire_at(s, lambda way, m: way == "out" and m.get("id") == "1")
    assert answer < _moved(s, answer) < _steer_writes(s, text)[1]
    assert _of(s.events, SteerDelivered) == [SteerDelivered("m1")] and not _of(s.events, SteerReturned)
    assert events[-1].status == "completed"
    await s.close()
    assert s.records("mismatch") == []


async def test_a_steer_refused_with_nothing_waiting_and_nothing_coming_is_written_again_after_a_pause(
        tmp_path: Path) -> None:
    """`steer_race` without the approval (steps 19, 20, 22 and 23): agy refuses the steer, nothing about a
    permission follows, and abc writes the steer again once its pause is over, not at once."""
    steps = _steps("steer_race")
    first, steered = _prompt_steps(steps)[:2]
    s = AgySession(tmp_path, steps[:19] + [steps[21], steps[24]] + steps[25:])
    await s.ready()
    await s.orch.send(_prompt_text(steps, first))
    await s.until(lambda e: bool(_activity([e], "command")))
    await s.orch.steer("m1", _prompt_text(steps, steered))
    text = _prompt_text(steps, steered)
    await until(lambda: any("error" in m for way, m in list(s.wire) if way == "in"))
    refused = time.monotonic()
    await until(lambda: len(_steer_writes(s, text)) == 2)
    assert time.monotonic() - refused >= 0.8
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert _of(s.events, SteerDelivered) == [SteerDelivered("m1")] and not _of(s.events, SteerReturned)
    assert events[-1].status == "completed"
    await s.close()
    assert s.records("mismatch") == []


async def test_a_parked_steer_whose_call_waits_for_a_request_that_never_comes_goes_again_after_a_pause(
        tmp_path: Path) -> None:
    """`steer_race` with agy's refusal (step 21) and the first prompt's reply (step 25) before the command's pending
    update (step 19), and neither the request nor any later update of the call (steps 20, 23 and 26): every prompt
    written has replied, so after a pause the steer is written again (step 24), agy takes it (step 27) and the turn
    ends by itself."""
    steps = _steps("steer_race")
    first, steered = _prompt_steps(steps)[:2]
    assert steps[19]["msg"]["params"]["update"]["status"] == "pending"
    s = AgySession(tmp_path, steps[:19] + [steps[21], steps[25], steps[19], steps[24]] + steps[27:])
    await s.ready()
    await s.orch.send(_prompt_text(steps, first))
    await s.until(lambda e: bool(_activity([e], "command")))
    text = _prompt_text(steps, steered)
    await s.orch.steer("m1", text)
    await until(lambda: any(m.get("params", {}).get("update", {}).get("status") == "pending"
                            for way, m in list(s.wire) if way == "in"))
    pending = time.monotonic()
    await until(lambda: len(_steer_writes(s, text)) == 2)
    assert time.monotonic() - pending >= 0.8
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert _of(s.events, SteerDelivered) == [SteerDelivered("m1")] and not _of(s.events, SteerReturned)
    assert not _of(s.events, ApprovalRequested) and events[-1].status == "completed"
    await s.close()
    assert s.records("mismatch") == []


async def test_two_steers_waiting_behind_a_refusal_go_in_the_order_they_were_sent(tmp_path: Path) -> None:
    """`steer_race` with agy's refusal of the first steer (step 21) before the pending update and a pause after it,
    in which a second steer is sent; then the approval, both steers written (the first again), and replies built
    from the recorded ones: the first prompt's (step 25), the first steer's as the second is taken (a copy of step 25),
    and the second steer's (a copy of step 29), each after a piece of text (step 27, and a copy of it)."""
    steps = _steps("steer_race")
    first, steered = _prompt_steps(steps)[:2]
    a_again = copy.deepcopy(steps[24])
    b = copy.deepcopy(steps[24])
    b["msg"]["id"] = 8
    a_reply = copy.deepcopy(steps[25])
    a_reply["msg"]["id"] = 7
    b_piece = copy.deepcopy(steps[27])
    b_piece["msg"]["params"]["update"]["content"]["text"] = " And then some."
    b_reply = copy.deepcopy(steps[29])
    b_reply["msg"]["id"] = 8
    s = AgySession(tmp_path, steps[:19] + [steps[21], {"dir": "sleep", "s": 0.5}] + steps[19:21] + steps[22:24]
                   + [a_again, b, steps[25], steps[26], steps[27], a_reply, b_piece, steps[28], b_reply])
    await s.ready()
    await s.orch.send(_prompt_text(steps, first))
    await s.until(lambda e: bool(_activity([e], "command")))
    a_text, b_text = _prompt_text(steps, steered), "Also say: and then some."
    await s.orch.steer("m1", a_text)
    await until(lambda: any("error" in m for way, m in list(s.wire) if way == "in"))
    await s.orch.steer("m2", b_text)
    request = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    await s.orch.answer(request.request_id, "allow")
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert _prompts(s) == [_prompt_text(steps, first), a_text, a_text, b_text]
    answer = _wire_at(s, lambda way, m: way == "out" and m.get("id") == "1")
    assert answer < _moved(s, answer) < _steer_writes(s, a_text)[1] < _steer_writes(s, b_text)[0]
    assert _of(s.events, SteerDelivered) == [SteerDelivered("m1"), SteerDelivered("m2")]
    assert not _of(s.events, SteerReturned) and events[-1].status == "completed"
    await s.close()
    assert s.records("mismatch") == []


# --- G10: a start mode agy refuses holds the messages --------------------------------------------------------------


def _plan_refused() -> list[dict[str, Any]]:
    """`plan` with agy's session at auto (its `session/new` reply, step 3, changed in memory), its reply to the start's
    switch to plan (step 10) an error, then a second switch to plan written and answered (copies of steps 9 and 10)
    before the recorded turns."""
    steps = _steps("plan")
    assert steps[9]["msg"]["method"] == "session/set_mode" and steps[10]["msg"]["result"] == {}
    new = copy.deepcopy(steps[3])
    new["msg"]["result"]["modes"]["currentModeId"] = "auto"
    for option in new["msg"]["result"]["configOptions"]:
        if option["id"] == "mode":
            option["currentValue"] = "auto"
    refused = {"dir": "in", "msg": {"jsonrpc": "2.0", "id": 19, "error": {"code": -32603,
                                                                          "message": "plan mode is off today"}}}
    again, answered = copy.deepcopy(steps[9]), copy.deepcopy(steps[10])
    again["msg"]["id"] = answered["msg"]["id"] = 50
    return steps[:3] + [new] + steps[4:10] + [refused, again, answered] + steps[11:]


async def test_a_start_mode_agy_refuses_holds_messages_until_a_mode_is_picked(tmp_path: Path) -> None:
    steps = _plan_refused()
    s = AgySession(tmp_path, steps)
    await s.start(**START, mode="plan")
    got = await s.until(lambda e: isinstance(e, CallFailed))
    assert isinstance(got[0], SessionReady) and got[0].mode == "auto"
    assert got[-1] == CallFailed("set_mode", "agy refused the mode: plan mode is off today")
    await s.orch.send(_prompt_text(steps, _prompt_steps(steps)[0]))
    held = await s.until(lambda e: bool(_activity([e], "notice")))
    assert [e.text for e in _activity(held, "notice")] == [
        "agy did not switch to plan mode, so your message waits. Pick a mode with /mode."]
    await s.until(lambda e: False, timeout=0.3)
    assert s.params("session/prompt") == []
    await s.orch.set_mode("plan")
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert StateChanged(mode="plan") in events
    assert isinstance(events[-1], TurnEnded) and events[-1].status == "completed"
    mode_in = _wire_at(s, lambda way, m: way == "in" and m.get("id") == [
        m2["id"] for w2, m2 in s.wire if w2 == "out" and m2.get("method") == "session/set_mode"][-1])
    prompt_out = _wire_at(s, lambda way, m: way == "out" and m.get("method") == "session/prompt")
    assert mode_in < prompt_out  # the message went once agy was in the mode picked
    await s.close()
    assert s.records("mismatch") == []


# --- G11: switches in order ----------------------------------------------------------------------------------------


def _answer_as(reply: dict[str, Any], request_id: int, **current: str) -> dict[str, Any]:
    """A copy of a `set_config_option` reply with another id and other current values."""
    out = copy.deepcopy(reply)
    out["msg"]["id"] = request_id
    for option in out["msg"]["result"]["configOptions"]:
        if option["id"] in current:
            option["currentValue"] = current[option["id"]]
    return out


async def test_a_model_switch_and_its_level_go_together_before_the_next_switch(tmp_path: Path) -> None:
    """`switches`' start, its switch to Hydrogen (back at medium) and the level xhigh (steps 30, 31, 34 and 35), then
    a switch to Neon answered at Neon high (a copy of step 35's reply): `set_model(Neon)` comes before Hydrogen's
    reply."""
    steps = _steps("switches")
    assert steps[30]["msg"]["params"]["value"] == HYDROGEN and steps[34]["msg"]["params"]["value"] == "xhigh"
    neon = copy.deepcopy(steps[30])
    neon["msg"]["id"] = 60
    neon["msg"]["params"]["value"] = NEON
    s = AgySession(tmp_path, steps[:9] + [steps[30], steps[31], steps[34], steps[35], neon,
                                          _answer_as(steps[35], 60, model=NEON, thought_level="high")])
    await s.ready()
    await s.orch.set_model(HYDROGEN, "xhigh")
    await s.orch.set_model(NEON)
    got = await s.until(lambda e: isinstance(e, StateChanged) and e.model == NEON)
    assert s.options_written()[2:] == [("model", HYDROGEN), ("thought_level", "xhigh"), ("model", NEON)]
    assert _of(got, StateChanged) == [StateChanged(effort="medium"), StateChanged(effort="xhigh"),
                                      StateChanged(model=NEON, effort="high")]
    await s.close()
    assert s.records("mismatch") == []


async def test_a_level_waiting_behind_a_model_switch_is_checked_against_the_model_agy_confirms(
        tmp_path: Path) -> None:
    """`switches`' start, its switch to Orchestrator (Carbon) (steps 23 and 24), then a switch to Hydrogen that agy
    refuses (a copy of step 30, answered with an error): the level xhigh asked for meanwhile is offered by Hydrogen
    but not by the model agy kept, so it is not written."""
    steps = _steps("switches")
    assert steps[23]["msg"]["params"]["value"] == ORCHESTRATOR
    refused = {"dir": "in", "msg": {"jsonrpc": "2.0", "id": 9, "error": {"code": -32602,
                                                                         "message": "Hydrogen is resting"}}}
    s = AgySession(tmp_path, steps[:9] + [steps[23], steps[24], steps[30], refused])
    await s.ready()
    await _switch(s, s.orch.set_model(ORCHESTRATOR))
    await s.orch.set_model(HYDROGEN)
    await s.orch.set_effort("xhigh")  # Hydrogen offers it
    got = await s.until(lambda e: isinstance(e, CallFailed) and e.call == "set_effort")
    assert [(e.call, e.message) for e in _of(got, CallFailed)] == [
        ("set_model", "agy refused the model: Hydrogen is resting"),
        ("set_effort", "Orchestrator (Carbon) has no thinking levels.")]
    await s.until(lambda e: False, timeout=0.3)
    assert s.options_written()[2:] == [("model", ORCHESTRATOR), ("model", HYDROGEN)]
    await s.close()
    assert s.records("mismatch") == []


def _level_ask(request_id: int, session_id: str, value: str) -> dict[str, Any]:
    return _ask(request_id, "session/set_config_option", {"sessionId": session_id, "configId": "thought_level",
                                                           "value": value})


async def test_a_switch_in_line_when_a_session_switch_is_refused_goes_to_the_windows_session(tmp_path: Path) -> None:
    """`new_session` up to B's `session/new`, with the level high written to A first and the level low asked for
    after it, then `/clear`: the reply to high (a copy of A's model reply, step 5, at Hydrogen high) comes while the
    switch is on its way, then agy refuses the switch, and only then is low written, to A (answered with a copy of A's
    level reply, step 8)."""
    steps = _steps("new_session")
    new = _second_new(steps)
    assert steps[5]["msg"]["id"] == 3 and steps[8]["msg"]["id"] == 4
    s = AgySession(tmp_path, steps[:new] + [_level_ask(50, S1, "high"), steps[new], _answer_as(steps[5], 50),
                                            _error(steps[new]["msg"]["id"], -32603, "no room"),
                                            _level_ask(52, S1, "low"), _answer_as(steps[8], 52)])
    await s.ready()
    await s.turn(_prompt_text(steps, _prompt_steps(steps)[0]))
    await s.orch.set_effort("high")
    await s.orch.set_effort("low")
    await s.orch.new_session()
    got = await s.until(lambda e: isinstance(e, StateChanged) and e.effort == "low")
    written = [(p["sessionId"], p["configId"], p["value"]) for p in s.params("session/set_config_option")]
    assert written[2:] == [(S1, "thought_level", "high"), (S1, "thought_level", "low")]
    assert [e for e in got if isinstance(e, (StateChanged, CallFailed))] == [
        StateChanged(effort="high"), CallFailed("new_session", NEW_REFUSED.format(message="no room")),
        StateChanged(effort="low")]
    await s.close()
    assert s.records("mismatch") == []


async def test_switches_in_line_when_a_session_switch_goes_through_are_given_to_the_new_session_only(
        tmp_path: Path) -> None:
    """`new_session` with the level high written to A first and the level low asked for after it, then `/clear`:
    the reply to high (a copy of step 5) comes while the switch is on its way. Low is not written to A: B is set up
    with it as recorded (Hydrogen, then low). A switch asked in B afterwards is written to B (answered with a copy of
    B's model reply, step 22, at Hydrogen high)."""
    steps = _steps("new_session")
    new = _second_new(steps)
    close = _at(steps, _method("session/close"))
    assert steps[22]["msg"]["id"] == 7 and [steps[i]["msg"]["params"].get("configId") for i in (21, 23)] == [
        "model", "thought_level"]
    s = AgySession(tmp_path, steps[:new] + [_level_ask(50, S1, "high"), steps[new], _answer_as(steps[5], 50)]
                   + steps[new + 1:close + 3] + [_level_ask(53, S2, "high"), _answer_as(steps[22], 53)])
    await s.ready()
    await s.turn(_prompt_text(steps, _prompt_steps(steps)[0]))
    await s.orch.set_effort("high")
    await s.orch.set_effort("low")
    await s.orch.new_session()
    got = await s.until(lambda e: isinstance(e, SessionReady) and e.session_id == S2)
    assert (got[-1].model, got[-1].effort) == (HYDROGEN, "low")
    await s.orch.set_effort("high")
    got += await s.until(lambda e: isinstance(e, StateChanged) and e.effort == "high")
    written = [(p["sessionId"], p["configId"], p["value"]) for p in s.params("session/set_config_option")]
    assert written[2:] == [(S1, "thought_level", "high"), (S2, "model", HYDROGEN), (S2, "thought_level", "low"),
                           (S2, "thought_level", "high")]
    assert [e for e in got if isinstance(e, (StateChanged, CallFailed))] == [
        StateChanged(effort="high"), StateChanged(effort="low"), StateChanged(effort="high")]
    await s.close()
    assert s.records("mismatch") == []


# --- G13: the bridge's configured agy ------------------------------------------------------------------------------


async def test_abc_starts_the_agy_the_bridge_is_configured_with(tmp_path: Path,
                                                                monkeypatch: pytest.MonkeyPatch) -> None:
    """The normal entry point, `cli.load_orchestrator("agy")`, with no agy on PATH or in LOCALAPPDATA and
    AGENT_BRIDGE_AGY_BIN naming a wrapper of the stand-in that plays `tools`' start."""
    fixture, log = tmp_path / "fixture.jsonl", tmp_path / "standin.log"
    fixture.write_text("".join(json.dumps(st) + "\n" for st in _steps("tools")[:9]), encoding="utf-8")
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    monkeypatch.setenv("LOCALAPPDATA", str(empty))
    with pytest.raises(FileNotFoundError):
        resolve_agy_command(None)  # no agy can be found: nothing real starts, whatever the adapter does
    if os.name == "nt":
        wrapper = tmp_path / "agy-standin.cmd"
        wrapper.write_text(f'@"{sys.executable}" "{STANDIN}" "{fixture}" "{log}" %*\r\n', encoding="utf-8")
    else:
        wrapper = tmp_path / "agy-standin"
        wrapper.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{STANDIN}" "{fixture}" "{log}" "$@"\n',
                           encoding="utf-8")
        wrapper.chmod(wrapper.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("AGENT_BRIDGE_AGY_BIN", str(wrapper))
    orch, problem = cli.load_orchestrator("agy")
    assert problem is None and isinstance(orch, AgyOrchestrator)
    events = orch.events()
    await orch.start(SessionOptions(cwd=str(tmp_path), **START))
    first = await asyncio.wait_for(events.__anext__(), WAIT)
    await asyncio.wait_for(orch.close(), WAIT)
    assert isinstance(first, SessionReady), first
    records = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert [r["argv"] for r in records if r["k"] == "start"] == [["acp", "--disable-telemetry"]]


# --- G14: the plan's link ------------------------------------------------------------------------------------------


async def test_a_link_into_agys_own_folder_shows_its_path_and_other_links_stay(tmp_path: Path) -> None:
    steps = _steps("plan")
    s = AgySession(tmp_path, steps)
    await s.ready()
    await _switch(s, s.orch.set_mode("plan"))
    prompts = _prompt_steps(steps)
    planning = await s.turn(_prompt_text(steps, prompts[0]))
    message = _activity(planning, "message")[0].text
    assert message.startswith(f"I have created the implementation plan at `{PLAN}`.\n\nPlease review it")
    assert "file:" not in message
    carried = await s.turn(_prompt_text(steps, prompts[1]))
    summary = _activity(carried, "message")[-1].text
    assert "[notes.txt](file:///C:/work/project/notes.txt)" in summary  # a link into the work folder stays
    assert f"`{PLAN.replace('implementation_plan', 'walkthrough')}`" in summary
    await s.close()
    assert s.records("mismatch") == []


async def test_a_reopened_plan_turns_link_into_agys_own_folder_shows_its_path() -> None:
    steps = _steps("resume_history")
    load = _at(steps, _method("session/load"))
    replay = [st["msg"]["params"]["update"] for st in steps[load:_reply_to(steps, load)]
              if st["dir"] == "in" and st["msg"].get("method") == "session/update"]
    history = _history(replay)
    assert history is not None
    message = history.turns[-1].entries[-1]
    assert message.kind == "message"
    assert message.text.startswith("I've created `C:/home/.gemini/antigravity-cli/brain/00000000-0000-4000-8000-"
                                   "000000000002/implementation_plan.md` (you can also view it with `/artifact`).")


async def test_the_plans_path_is_on_the_screen(tmp_path: Path) -> None:
    """`plan` played through the adapter and drawn by the chat screen, started in plan mode."""
    steps = _steps("plan")
    end = _reply_to(steps, _prompt_steps(steps)[0])
    s = AgySession(tmp_path, steps[:end + 1])
    app = ChatApp(s.orch, SessionOptions(cwd=str(tmp_path), mode="plan", **START), clock=FakeClock(), tick=0.02)
    async with app.run_test(size=(160, 50)) as pilot:
        await started(pilot, app)
        await pilot.press(*"plan it", "enter")  # the stand-in plays the recorded turn whatever is typed
        await wait_until(pilot, lambda: app.turns_started == 1 and not app.busy, timeout=30.0)
        texts = [row.text for row in rows(app, AssistantRow)]
        assert len(texts) == 1 and f"`{PLAN}`" in texts[0] and "file:" not in texts[0]
    assert s.records("mismatch") == []


# --- fix round: a level asked with a model, kept through a refused session switch ---------------------------------


async def test_a_level_asked_with_a_model_whose_reply_comes_during_a_refused_switch_goes_to_the_windows_session(
        tmp_path: Path) -> None:
    """`new_session` up to B's `session/new`, with `set_model(Neon, "low")` written to A, then `/clear`: the model's
    reply (a copy of A's model reply, step 5, at Neon high) comes while the switch is on its way, then agy refuses the
    switch, and only then is low written, to A (answered with a copy of A's level reply, step 8, at Neon low)."""
    steps = _steps("new_session")
    new = _second_new(steps)
    model = _ask(50, "session/set_config_option", {"sessionId": S1, "configId": "model", "value": NEON})
    s = AgySession(tmp_path, steps[:new] + [model, steps[new], _answer_as(steps[5], 50, model=NEON),
                                            _error(steps[new]["msg"]["id"], -32603, "no room"),
                                            _level_ask(52, S1, "low"), _answer_as(steps[8], 52, model=NEON)])
    await s.ready()
    await s.turn(_prompt_text(steps, _prompt_steps(steps)[0]))
    await s.orch.set_model(NEON, "low")
    await s.orch.new_session()
    got = await s.until(lambda e: isinstance(e, StateChanged) and e.effort == "low")
    written = [(p["sessionId"], p["configId"], p["value"]) for p in s.params("session/set_config_option")]
    assert written[2:] == [(S1, "model", NEON), (S1, "thought_level", "low")]
    assert [e for e in got if isinstance(e, (StateChanged, CallFailed))] == [
        StateChanged(model=NEON, effort="high"), CallFailed("new_session", NEW_REFUSED.format(message="no room")),
        StateChanged(effort="low")]
    await s.close()
    assert s.records("mismatch") == []

"""abc's agy route: fixes from the second review of its sessions part (G4), played against the recordings of agy in
`tests/fixtures/chat/agy/` through `tests/rpc_standin.py`, as the other agy tests are.

No test starts the real agy: `command` names the stand-in and `agy_bin` a file that does not exist. The bridge's
database is always one a test makes in its own folder with the bridge's own store. Each variant of a recording is
built in memory, and each test says how and why.
"""

from __future__ import annotations

import asyncio
import copy
import json
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from test_chat_agy import (
    HYDROGEN,
    SIZE,
    START,
    AgySession,
    _allow,
    _at,
    _kind,
    _prompt_steps,
    _prompt_text,
    _reply_to,
    _steps,
)
from test_chat_agy_review import BIG, CANCEL, NEON, _answer_as, _kill
from test_chat_agy_sessions import (
    GARBAGE,
    NO_START,
    S1,
    S2,
    S3,
    _answer,
    _ask,
    _bridge,
    _continued,
    _edit,
    _error,
    _in_folder,
    _job,
    _list,
    _list_reply,
    _methods,
    _said,
    _settle,
    _snapshot,
    _user,
    _without_first_turn,
)
from test_chat_agy_steer import _prompts
from test_chat_codex import _activity, _of, until

from agent_bridge.chat import agy as agy_module
from agent_bridge.chat.agy import (
    CONTINUE_UNCHECKED,
    HELD_FOR_MODE,
    JOB_HOLDS,
    JOB_UNSETTLED,
    LIST_STALE,
    _history,
    read_bridge_jobs,
)
from agent_bridge.chat.contract import (
    ApprovalClosed,
    ApprovalRequested,
    CallFailed,
    Notice,
    SessionEnded,
    SessionHistory,
    SessionList,
    SessionReady,
    StateChanged,
    SteerDelivered,
    SteerReturned,
    TurnEnded,
    UsageUpdated,
)
from agent_bridge.models import JobRecord
from agent_bridge.process_control import is_pid_alive
from agent_bridge.storage import BridgeStore

CANCELLED = {"outcome": {"outcome": "cancelled"}}


def _notices(events: list[Any]) -> list[str]:
    return [e.text for e in _activity(events, "notice")]


def _out(msg: dict[str, Any]) -> dict[str, Any]:
    return {"dir": "out", "msg": msg}


def _cancelled_answer(wire_id: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": wire_id, "result": CANCELLED}


# --- 1. a mode the session switched to does not take holds the messages --------------------------------------------


def _switched_in_plan(why: str) -> list[dict[str, Any]]:
    """`new_session` with A switched to plan after its turn (asked and answered), then `/clear`: B's reply to its
    `session/new` (step 20) is at auto and refuses plan when abc asks for it, or does not list plan at all (then
    nothing is written for the mode); then the close of A as recorded, a `/mode` the user picks in B (plan when B
    refused it, default when B does not list plan) answered `{}`, and B's turn as recorded."""
    steps = _steps("new_session")
    reply = copy.deepcopy(steps[20])
    modes = reply["msg"]["result"]["modes"]
    if why == "refused":
        modes["currentModeId"] = "auto"
        for option in reply["msg"]["result"]["configOptions"]:
            if option["id"] == "mode":
                option["currentValue"] = "auto"
        mode_write = [_ask(51, "session/set_mode", {"sessionId": S2, "modeId": "plan"}),
                      _error(51, -32603, "plan mode is off today")]
        picked = "plan"
    else:
        modes["availableModes"] = [m for m in modes["availableModes"] if m["id"] != "plan"]
        mode_write = []
        picked = "default"
    plan_in_a = [_ask(50, "session/set_mode", {"sessionId": S1, "modeId": "plan"}), _answer(50, {})]
    pick = [_ask(52, "session/set_mode", {"sessionId": S2, "modeId": picked}), _answer(52, {})]
    return steps[:19] + plan_in_a + [steps[19], reply] + steps[21:26] + mode_write + steps[26:29] + pick + steps[29:]


@pytest.mark.parametrize("why", ["refused", "not listed"])
async def test_a_mode_the_session_switched_to_does_not_take_holds_messages_until_a_mode_is_picked(
        tmp_path: Path, why: str) -> None:
    steps = _switched_in_plan(why)
    prompts = _prompt_steps(steps)
    s = AgySession(tmp_path, steps)
    await s.ready()
    await s.turn(_prompt_text(steps, prompts[0]))
    await s.orch.set_mode("plan")
    await s.until(lambda e: isinstance(e, StateChanged) and e.mode == "plan")
    await s.orch.new_session()
    got = await s.until(lambda e: isinstance(e, CallFailed))
    ready = _of(got, SessionReady)[-1]
    assert (ready.session_id, ready.mode) == (S2, "auto" if why == "refused" else "default")
    said = "agy refused the mode: plan mode is off today" if why == "refused" else "agy has no mode plan."
    assert got[-1] == CallFailed("set_mode", said)
    await s.orch.send(_prompt_text(steps, prompts[1]))
    held = await s.until(lambda e: bool(_activity([e], "notice")))
    assert _notices(held) == [HELD_FOR_MODE.format(mode="plan")]
    await _settle(s, 0.3)
    assert len(s.params("session/prompt")) == 1  # A's only: nothing runs in B's own mode
    await s.orch.set_mode("plan" if why == "refused" else "default")
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert events[-1].status == "completed" and s.params("session/prompt")[-1]["sessionId"] == S2
    if why == "refused":
        assert StateChanged(mode="plan") in events
    picked = [m["id"] for way, m in s.wire if way == "out" and m.get("method") == "session/set_mode"][-1]
    answered = next(i for i, (way, m) in enumerate(s.wire) if way == "in" and m.get("id") == picked)
    prompt = [i for i, (way, m) in enumerate(s.wire) if way == "out" and m.get("method") == "session/prompt"][-1]
    assert answered < prompt  # the message went once agy confirmed the mode picked
    await s.close()
    assert s.records("mismatch") == []


def _held_then_cleared(b_takes_plan: bool) -> list[dict[str, Any]]:
    """`plan` with A at auto (its `session/new` reply, step 3) refusing the start's plan (step 10), then `/clear`: a
    second `session/new` (a copy of step 2) answered as B at Hydrogen low and auto (a copy of A's reply, changed), so
    only the mode is written to B, answered `{}` or refused; then the close of A. When B takes plan, the recorded
    plan turn (steps 11 to its reply) follows in B."""
    steps = _steps("plan")
    a = copy.deepcopy(steps[3])
    a["msg"]["result"]["modes"]["currentModeId"] = "auto"
    for option in a["msg"]["result"]["configOptions"]:
        if option["id"] == "mode":
            option["currentValue"] = "auto"
    b = copy.deepcopy(a)
    b["msg"]["id"] = 60
    b["msg"]["result"]["sessionId"] = S2
    for option in b["msg"]["result"]["configOptions"]:
        option["currentValue"] = {"model": HYDROGEN, "thought_level": "low"}.get(option["id"], option["currentValue"])
    new = copy.deepcopy(steps[2])
    new["msg"]["id"] = 60
    mode = [_ask(61, "session/set_mode", {"sessionId": S2, "modeId": "plan"}),
            _answer(61, {}) if b_takes_plan else _error(61, -32603, "plan mode is off today")]
    close = [_ask(62, "session/close", {"sessionId": S1}), _answer(62, {})]
    start = steps[:3] + [a] + steps[4:10] + [_error(19, -32603, "plan mode is off today")]
    turn = json.loads(json.dumps(steps[11:_reply_to(steps, 11) + 1]).replace(S1, S2))
    return start + [new, b] + mode + close + (turn if b_takes_plan else [])


@pytest.mark.parametrize("b_takes_plan", [True, False], ids=["B takes plan", "B refuses plan"])
async def test_a_hold_goes_with_a_session_switch_as_the_mode_asked_of_the_new_session(
        tmp_path: Path, b_takes_plan: bool) -> None:
    steps = _held_then_cleared(b_takes_plan)
    s = AgySession(tmp_path, steps)
    await s.start(**START, mode="plan")
    got = await s.until(lambda e: isinstance(e, CallFailed))
    assert isinstance(got[0], SessionReady) and got[0].mode == "auto"
    await s.orch.new_session()
    got = await s.until(lambda e: isinstance(e, SessionReady) and e.session_id == S2)
    assert got and got[-1].mode == ("plan" if b_takes_plan else "auto")
    assert s.params("session/set_mode")[-1] == {"sessionId": S2, "modeId": "plan"}
    text = _prompt_text(steps, _prompt_steps(steps)[0]) if b_takes_plan else "hello"
    await s.orch.send(text)
    if b_takes_plan:
        events = await s.until(lambda e: isinstance(e, TurnEnded))
        assert events and isinstance(events[-1], TurnEnded) and not _notices(events), events
        assert events[-1].status == "completed" and s.params("session/prompt")[-1]["sessionId"] == S2
    else:
        held = await s.until(lambda e: bool(_activity([e], "notice")))
        assert _notices(held) == [HELD_FOR_MODE.format(mode="plan")]
        await _settle(s, 0.3)
        assert s.params("session/prompt") == []
    await s.close()
    assert s.records("mismatch") == []


async def test_a_start_mode_agy_does_not_list_holds_messages_until_a_mode_is_picked(tmp_path: Path) -> None:
    """`plan` with plan taken out of the modes its `session/new` reply lists (step 3), so the start writes no mode
    (steps 9 and 10 go), then a `/mode default` written and answered (copies of steps 9 and 10) before the turns."""
    steps = _steps("plan")
    new = copy.deepcopy(steps[3])
    modes = new["msg"]["result"]["modes"]
    modes["availableModes"] = [m for m in modes["availableModes"] if m["id"] != "plan"]
    again, answered = copy.deepcopy(steps[9]), copy.deepcopy(steps[10])
    again["msg"]["id"] = answered["msg"]["id"] = 50
    steps = steps[:3] + [new] + steps[4:9] + [again, answered] + steps[11:]
    s = AgySession(tmp_path, steps)
    await s.start(**START, mode="plan")
    got = await s.until(lambda e: isinstance(e, CallFailed))
    assert isinstance(got[0], SessionReady) and got[0].mode == "default"
    assert got[-1] == CallFailed("set_mode", "agy has no mode plan.")
    await s.orch.send(_prompt_text(steps, _prompt_steps(steps)[0]))
    held = await s.until(lambda e: bool(_activity([e], "notice")))
    assert _notices(held) == [HELD_FOR_MODE.format(mode="plan")]
    await _settle(s, 0.3)
    assert s.params("session/prompt") == []
    await s.orch.set_mode("default")
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert events[-1].status == "completed" and len(s.params("session/prompt")) == 1
    await s.close()
    assert s.records("mismatch") == []


# --- 2. --continue and --resume check the bridge's jobs right before the load --------------------------------------


async def test_continue_when_the_bridges_jobs_cannot_be_read_starts_a_new_session_and_says_why(
        tmp_path: Path) -> None:
    """`continue_found` up to its list's reply (its sessions in this folder), then `continue_none`'s `session/new`
    and what follows it; the bridge's database is not a database."""
    state = tmp_path / "bridge"
    state.mkdir()
    (state / "bridge.db").write_bytes(GARBAGE)
    steps = _in_folder(_steps("continue_found"), tmp_path)[:4] + _steps("continue_none")[4:]
    s, got = await _continued(tmp_path, steps, bridge_state_dir=state)
    assert _methods(s) == ["initialize", "session/list", "session/new"]
    assert isinstance(got[0], SessionReady) and got[0].session_id == S1
    assert got[1] == Notice(CONTINUE_UNCHECKED)
    assert CONTINUE_UNCHECKED == "abc could not check the bridge's jobs, so this is a new session."
    await s.close()
    assert s.records("mismatch") == []


async def test_continue_checks_the_bridges_jobs_right_before_the_load(tmp_path: Path) -> None:
    """`continue_found` with a pause before its list's reply, in which a bridge job starts in S2, the newest session
    of this folder: the session loaded is S3. The stand-in answers whatever is loaded."""
    state, store = _bridge(tmp_path)
    _job(store, "neon-0", session_id=S1)  # a database with no job in this folder's sessions
    steps = _in_folder(_steps("continue_found"), tmp_path)
    steps.insert(_list_reply(steps), {"dir": "sleep", "s": 1.5})
    s = AgySession(tmp_path, steps, bridge_state_dir=state)
    await s.start(continue_last=True, **NO_START)
    await until(lambda: "session/list" in _methods(s))
    await asyncio.sleep(0.5)  # a read of the jobs started with the list would be over by now
    _job(store, "neon-1", session_id=S2, status="running")
    await s.until(lambda e: isinstance(e, (SessionReady, SessionEnded)))
    assert s.params("session/load") == [{"sessionId": S3, "cwd": str(tmp_path), "mcpServers": []}]
    await s.close()


async def test_resume_checks_the_bridges_jobs_again_right_before_the_load(tmp_path: Path) -> None:
    """`resume_history` with a pause before agy's reply to `initialize`, in which a bridge job starts in S1: the
    check before agy was started found none."""
    state, store = _bridge(tmp_path)
    _job(store, "neon-0", session_id=S3)
    steps = _in_folder(_steps("resume_history"), tmp_path)
    steps = steps[:1] + [{"dir": "sleep", "s": 1.0}] + steps[1:]
    s = AgySession(tmp_path, steps, bridge_state_dir=state)
    await s.start(resume=S1, **NO_START)
    await until(lambda: _methods(s) == ["initialize"])
    _job(store, "neon-1", session_id=S1, status="running")
    got = await s.until(lambda e: isinstance(e, SessionEnded))
    assert got == [SessionEnded("failed_to_start", None, JOB_HOLDS.format(id=S1))]
    assert _methods(s) == ["initialize"]
    await s.orch.close()


# --- 3. a session the bridge would not resume ----------------------------------------------------------------------


def _stopped_unsettled(store: BridgeStore, job_id: str, session_id: str) -> None:
    """A bridge job in `session_id` that was cancelled while agy's turn may have gone on, written as the bridge
    writes one (`finalize_job` with `provider_state` possibly_running): the bridge then blocks the session."""
    store.register_owner("someone", os.getpid())
    record = JobRecord(job_id=job_id, owner_id="someone", backend="neon", cwd="C:\\work\\project", mode="read_only",
                       requested_model=None, model=None, prompt_preview="a prompt", session_id=session_id,
                       status="running", started_at=time.time(), provider_invoked=True)
    store.insert_job(record)
    record.status, record.provider_state, record.finished_at = "cancelled", "possibly_running", time.time()
    store.finalize_job(record)
    assert store.get_session_safety_block("neon", session_id) == {"blocking_job_id": job_id,
                                                                    "provider_state": "possibly_running"}


async def test_opening_a_session_whose_stopped_jobs_turn_may_still_run_is_refused(tmp_path: Path) -> None:
    state, store = _bridge(tmp_path)
    steps = _in_folder(_steps("open_session"), tmp_path)
    s = AgySession(tmp_path, steps, bridge_state_dir=state)
    await s.ready()
    await s.turn(_prompt_text(steps, _prompt_steps(steps)[0]))
    await _list(s)
    _stopped_unsettled(store, "neon-1", S2)
    before = _snapshot(state)
    await s.orch.open_session(S2)
    got = await s.until(lambda e: isinstance(e, CallFailed))
    assert got == [CallFailed("open_session", JOB_UNSETTLED.format(job="neon-1", id=S2))]
    assert JOB_UNSETTLED.format(job="j", id="x") == ("Bridge job j was stopped, but its turn may still be running in "
                                                     "agy session x, so abc did not reopen it.")
    assert s.params("session/load") == []
    assert _snapshot(state) == before  # read from a copy, never written
    await s.close()


async def test_resume_of_a_session_whose_stopped_jobs_turn_may_still_run_never_starts_agy(tmp_path: Path) -> None:
    state, store = _bridge(tmp_path)
    _stopped_unsettled(store, "neon-1", S1)
    s = AgySession(tmp_path, "resume_history", bridge_state_dir=state)
    await s.start(resume=S1, **NO_START)
    got = await s.until(lambda e: isinstance(e, SessionEnded))
    assert got == [SessionEnded("failed_to_start", None, JOB_UNSETTLED.format(job="neon-1", id=S1))]
    assert s.records("start") == [] and s.wire == []
    await s.orch.close()


def test_a_session_whose_jobs_were_pruned_is_still_blocked_by_the_bridges_safety_row(tmp_path: Path) -> None:
    """The bridge keeps its last 500 jobs, and the safety row outlives the job it names: the job is deleted here
    from the test's own database."""
    state, store = _bridge(tmp_path)
    _stopped_unsettled(store, "neon-1", S2)
    _job(store, "neon-2", session_id=S1)
    database = sqlite3.connect(state / "bridge.db", isolation_level=None)
    try:
        database.execute("DELETE FROM jobs WHERE job_id = 'neon-1'")
    finally:
        database.close()
    assert store.get_session_safety_block("neon", S2) is not None
    jobs = read_bridge_jobs(state)
    assert (jobs[S2].running, jobs[S2].name, jobs[S2].unsettled) == (False, None, "neon-1")
    assert jobs[S1].unsettled is None
    assert agy_module._job_problem(jobs, S2) == JOB_UNSETTLED.format(job="neon-1", id=S2)


# --- 4. Stop with no prompt waiting for its reply -----------------------------------------------------------------


async def test_stop_when_every_prompt_has_replied_and_a_refused_steer_waits_ends_the_turn(tmp_path: Path) -> None:
    """`steer_race` with the first prompt's reply (step 25) moved before agy's refusal of the steer (step 21), as the
    test of G9 plays it, then Stop while the approval is open: agy is owed the cancel and the answer, and no reply of
    a prompt is on its way to end the turn."""
    steps = _steps("steer_race")
    first, steered = _prompt_steps(steps)[:2]
    reply, refusal = _reply_to(steps, first), _at(steps, lambda m: "error" in m)
    assert (refusal, reply) == (21, 25)
    s = AgySession(tmp_path, steps[:refusal] + [steps[reply], steps[refusal]]
                   + [_out(CANCEL), _out(_cancelled_answer("1"))])
    await s.ready()
    await s.orch.send(_prompt_text(steps, first))
    await s.until(lambda e: bool(_activity([e], "command")))
    await s.orch.steer("m1", _prompt_text(steps, steered))
    request = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    await until(lambda: any("error" in m for way, m in list(s.wire) if way == "in"))
    await s.until(lambda e: False, timeout=0.2)
    await asyncio.wait_for(s.orch.interrupt(), 5)
    events = await s.until(lambda e: isinstance(e, TurnEnded), timeout=3.0)
    assert events and isinstance(events[-1], TurnEnded), events
    assert (events[-1].turn_id, events[-1].status, events[-1].error) == ("t1", "interrupted", None)
    assert ApprovalClosed(request.request_id, "cancelled") in events and SteerReturned("m1", "stopped") in events
    await until(lambda: len(s.written()) >= 8)
    assert s.written()[-2:] == [CANCEL, _cancelled_answer("1")]
    await s.close()
    assert s.records("mismatch") == []


# --- 5. a steer is delivered by its own acts only ------------------------------------------------------------------


async def test_a_steer_is_not_delivered_by_an_update_of_a_call_agy_started_before_it(tmp_path: Path) -> None:
    """`steer_race` with the first prompt's reply (step 25) moved before the command's pending update (step 19):
    the update and the request are of the call agy was running before the steer, so they do not deliver it, agy's
    refusal (step 21) holds it, and it goes again once the call moves on."""
    steps = _steps("steer_race")
    first, steered = _prompt_steps(steps)[:2]
    assert steps[19]["msg"]["params"]["update"]["status"] == "pending" and "result" in steps[25]["msg"]
    s = AgySession(tmp_path, steps[:19] + [steps[25]] + steps[19:25] + steps[26:])
    await s.ready()
    await s.orch.send(_prompt_text(steps, first))
    await s.until(lambda e: bool(_activity([e], "command")))
    text = _prompt_text(steps, steered)
    await s.orch.steer("m1", text)
    request = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    await until(lambda: any("error" in m for way, m in list(s.wire) if way == "in"))
    await s.until(lambda e: False, timeout=0.3)
    assert not _of(s.events, SteerDelivered) and not _of(s.events, TurnEnded)
    await s.orch.answer(request.request_id, "allow")
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert _prompts(s) == [_prompt_text(steps, first), text, text]
    assert _of(s.events, SteerDelivered) == [SteerDelivered("m1")] and not _of(s.events, SteerReturned)
    assert events[-1].status == "completed" and events[-1].error is None
    await s.close()
    assert s.records("mismatch") == []


async def test_the_completion_of_a_call_agy_started_before_a_steer_does_not_deliver_it(tmp_path: Path) -> None:
    """`steer_held`'s first turn up to the original command's completion after the first prompt replied (steps 23
    and 24), then an error to the steer in place of its pieces and reply: agy never had the steer."""
    steps = _steps("steer_held")
    first, steered = _prompt_steps(steps)[:2]
    assert _reply_to(steps, first) == 23 and steps[24]["msg"]["params"]["update"]["status"] == "completed"
    s = AgySession(tmp_path, steps[:25] + [_error(steps[steered]["msg"]["id"], -32000, "agy lost the message")])
    await s.ready()
    await s.orch.send(_prompt_text(steps, first))
    request = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    await s.orch.steer("m1", _prompt_text(steps, steered))
    await s.orch.answer(request.request_id, "allow")
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert not _of(s.events, SteerDelivered)
    assert _of(events, SteerReturned) == [SteerReturned("m1", "failed", "agy did not take the message: agy lost the "
                                                                         "message")]
    assert events[-1].status == "completed" and events[-1].error is None
    await s.close()
    assert s.records("mismatch") == []


# --- 6. a /mode in line behind a slow model switch goes to the session switched to ---------------------------------


async def test_a_mode_in_line_behind_a_model_reply_is_given_to_the_session_switched_to(tmp_path: Path) -> None:
    """`new_session` with `set_model(Neon)` written to A after its turn and `/mode plan` asked behind it, then
    `/clear`: B's reply (step 20) is at Neon high and default, so abc writes B only the mode (answered `{}`); the
    model's reply to A (a copy of step 5 at Neon) comes after the close of A."""
    steps = _steps("new_session")
    model = _ask(50, "session/set_config_option", {"sessionId": S1, "configId": "model", "value": NEON})
    plan = [_ask(93, "session/set_mode", {"sessionId": S2, "modeId": "plan"}), _answer(93, {})]
    steps = (steps[:19] + [model, steps[19], steps[20]] + plan + steps[26:29]
             + [_answer_as(steps[5], 50, model=NEON)] + steps[29:])
    s = AgySession(tmp_path, steps)
    await s.ready()
    await s.turn(_prompt_text(steps, _prompt_steps(steps)[0]))
    await s.orch.set_model(NEON)
    await s.orch.set_mode("plan")  # in line: the model's reply is not here yet
    await s.orch.new_session()
    got = await s.until(lambda e: isinstance(e, SessionReady) and e.session_id == S2)
    assert (got[-1].model, got[-1].effort, got[-1].mode) == (NEON, "high", "plan")
    assert s.params("session/set_mode") == [{"sessionId": S2, "modeId": "plan"}]
    written = [(p["sessionId"], p["configId"], p["value"]) for p in s.params("session/set_config_option")]
    assert written[2:] == [(S1, "model", NEON)]
    asked = next(m["id"] for way, m in s.wire if way == "out" and m.get("method") == "session/set_config_option"
                 and m["params"] == {"sessionId": S1, "configId": "model", "value": NEON})
    await until(lambda: any(way == "in" and m.get("id") == asked and "method" not in m for way, m in list(s.wire)))
    assert [e for e in await _settle(s) if isinstance(e, (StateChanged, CallFailed))] == [
        StateChanged(mode="plan"), StateChanged(model=NEON)]
    events = await s.turn(_prompt_text(steps, _prompt_steps(steps)[1]))
    assert events[-1].status == "completed" and s.params("session/prompt")[-1]["sessionId"] == S2
    await s.close()
    assert s.records("mismatch") == []


async def test_a_mode_in_line_when_the_session_switch_is_refused_goes_to_the_windows_session(tmp_path: Path) -> None:
    """The same, with B's `session/new` refused: the mode stays in line and is written to A once the model's reply
    (a copy of step 5 at Neon) has come."""
    steps = _steps("new_session")
    model = _ask(50, "session/set_config_option", {"sessionId": S1, "configId": "model", "value": NEON})
    steps = (steps[:19] + [model, steps[19], _error(steps[19]["msg"]["id"], -32603, "no room"),
                           _answer_as(steps[5], 50, model=NEON),
                           _ask(51, "session/set_mode", {"sessionId": S1, "modeId": "plan"}), _answer(51, {})])
    s = AgySession(tmp_path, steps)
    await s.ready()
    await s.turn(_prompt_text(steps, _prompt_steps(steps)[0]))
    await s.orch.set_model(NEON)
    await s.orch.set_mode("plan")
    await s.orch.new_session()
    got = await s.until(lambda e: isinstance(e, StateChanged) and e.mode == "plan")
    assert [e for e in got if isinstance(e, (StateChanged, CallFailed))] == [
        CallFailed("new_session", "agy did not start a new session: no room"),
        StateChanged(model=NEON, effort="high"), StateChanged(mode="plan")]
    assert s.params("session/set_mode") == [{"sessionId": S1, "modeId": "plan"}]
    await s.close()
    assert s.records("mismatch") == []


# --- 7. a link abc cannot read as a URL ----------------------------------------------------------------------------

BAD_LINK = "[x](file://[bad/path)"


async def test_a_message_with_a_link_that_is_no_url_completes_and_keeps_the_link(tmp_path: Path) -> None:
    """`tools`' first turn with its message (step 23) given a link `urlsplit` refuses."""
    steps = _steps("tools")
    assert steps[23]["msg"]["params"]["update"]["sessionUpdate"] == "agent_message_chunk"
    steps[23]["msg"]["params"]["update"]["content"]["text"] = f"See {BAD_LINK}: hello-5531"
    s = AgySession(tmp_path, steps[:_reply_to(steps, _prompt_steps(steps)[0]) + 1])
    await s.ready()
    events = await s.answering(_prompt_text(steps, _prompt_steps(steps)[0]), _allow)
    assert isinstance(events[-1], TurnEnded) and events[-1].status == "completed"
    assert _activity(events, "message")[-1].text == f"See {BAD_LINK}: hello-5531"
    await s.close()
    assert s.records("mismatch") == []


async def test_a_reopened_session_whose_history_has_a_link_that_is_no_url_opens(tmp_path: Path) -> None:
    """`resume_history` with the last message of its replay (step 18) given a link `urlsplit` refuses."""
    steps = _in_folder(_steps("resume_history"), tmp_path)
    assert steps[18]["msg"]["params"]["update"]["sessionUpdate"] == "agent_message_chunk"
    steps[18]["msg"]["params"]["update"]["content"]["text"] = f"See {BAD_LINK}."
    s = AgySession(tmp_path, steps)
    ready = await s.ready(resume=S1, **NO_START)
    history = (await s.until(lambda e: isinstance(e, SessionHistory)))[-1]
    assert ready.session_id == S1 and history.turns[-1].entries[-1].text == f"See {BAD_LINK}."
    assert _history([_user("hi"), _said(BAD_LINK)]).turns[0].entries[-1].text == BAD_LINK  # type: ignore[union-attr]
    await s.close()


async def test_close_while_a_message_with_a_link_that_is_no_url_streams_ends_the_session(tmp_path: Path) -> None:
    """`new_session`'s first turn up to its message (step 15), given a link `urlsplit` refuses: agy is closed while
    the text still streams."""
    steps = _steps("new_session")
    assert steps[15]["msg"]["params"]["update"]["sessionUpdate"] == "agent_message_chunk"
    steps[15]["msg"]["params"]["update"]["content"]["text"] = f"noted {BAD_LINK}"
    s = AgySession(tmp_path, steps[:16], close_grace_seconds=0.5)
    await s.ready()
    await s.orch.send(_prompt_text(steps, _prompt_steps(steps)[0]))
    await s.until(lambda e: bool(_activity([e], "message_delta")))
    pid = s.records("start")[0]["pid"]
    try:
        rest = await s.close()
    except BaseException:
        _kill(pid)
        raise
    assert _activity(rest, "message")[-1].text == f"noted {BAD_LINK}"
    assert [type(e) for e in rest][-2:] == [TurnEnded, SessionEnded] and rest[-1].reason == "closed"
    await until(lambda: not is_pid_alive(pid))


# --- 8. the reader never waits on other work -----------------------------------------------------------------------


async def test_agys_lines_are_read_while_the_picker_waits_for_the_bridges_jobs(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`open_session` up to its list's reply, without its first turn, then a usage reading of A (a copy of B's first,
    step 30, given A's id); the read of the bridge's jobs is held until the reading has been shown."""
    steps = _without_first_turn(_in_folder(_steps("open_session"), tmp_path))
    usage = copy.deepcopy(steps[_at(steps, _kind("usage_update"))])
    usage["msg"]["params"]["sessionId"] = S1  # the window's session: the copy is of a reading of S2
    usage["msg"]["params"]["update"].update(used=4321, size=SIZE)
    steps = steps[:_list_reply(steps) + 1] + [usage]
    entered, release = threading.Event(), threading.Event()

    def held(_: Any) -> dict[str, Any]:
        entered.set()
        release.wait(5)
        return {}

    monkeypatch.setattr(agy_module, "_read_jobs", held)
    s = AgySession(tmp_path, steps, bridge_state_dir=tmp_path / "bridge")
    await s.ready()
    try:
        await s.orch.list_sessions()
        got = await s.until(lambda e: isinstance(e, UsageUpdated) and e.context_used == 4321, timeout=2.0)
        still_held = entered.is_set() and not release.is_set()
    finally:
        release.set()
    assert got and got[-1] == UsageUpdated(context_used=4321, context_size=SIZE) and still_held
    assert not _of(got, SessionList)
    page = (await s.until(lambda e: isinstance(e, SessionList)))[-1]
    assert [i.session_id for i in page.sessions] == [S2, S1]
    await s.close()
    assert s.records("mismatch") == []


async def test_a_list_asked_for_in_a_session_the_window_left_meanwhile_is_one_line(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`open_session` without its first turn, up to the reply to the close of A: the picker's list is answered while
    the first read of the bridge's jobs is held, and the window opens S2 meanwhile (its own read is not held)."""
    steps = _without_first_turn(_in_folder(_steps("open_session"), tmp_path))
    close = _at(steps, lambda m: m.get("method") == "session/close")
    steps = steps[:_reply_to(steps, close) + 1]
    entered, release = threading.Event(), threading.Event()

    def held(_: Any) -> dict[str, Any]:
        if not entered.is_set():
            entered.set()
            release.wait(5)
        return {}

    monkeypatch.setattr(agy_module, "_read_jobs", held)
    s = AgySession(tmp_path, steps, bridge_state_dir=tmp_path / "bridge")
    await s.ready()
    try:
        await s.orch.list_sessions()
        await until(lambda: any(way == "in" and "sessions" in (m.get("result") or {}) for way, m in list(s.wire)))
        await s.orch.open_session(S2)
        opened = await s.until(lambda e: isinstance(e, SessionReady) and e.session_id == S2)
        assert entered.is_set() and not release.is_set() and not _of(opened, (SessionList, CallFailed))
    finally:
        release.set()
    got = await s.until(lambda e: isinstance(e, (SessionList, CallFailed)))
    assert got and got[-1] == CallFailed("list_sessions", LIST_STALE)
    assert LIST_STALE == "The session changed while abc listed the sessions: open the list again."
    await s.close()
    assert s.records("mismatch") == []


def _stopped_with_agy_not_reading(late_request: bool) -> list[dict[str, Any]]:
    """`tools` up to its first command's start (step 17), a pause in which abc writes a steer of 4 MB, then the
    command's pending update and request (steps 18 and 19). With `late_request` a pause for Stop, then a request for
    another call (a copy of step 19) and both prompts' replies `cancelled`, while the stand-in still reads nothing for
    3 s; else a second request at once and a 2 s pause. Then the stand-in reads again: the steer, the cancel and the
    answers, then (without `late_request`) the replies."""
    steps = _steps("tools")
    assert steps[19]["msg"]["method"] == "session/request_permission" and steps[14]["msg"]["id"] == 5
    second = copy.deepcopy(steps[19])
    second["msg"]["id"] = "2"
    second["msg"]["params"]["toolCall"]["toolCallId"] = "call_9"
    steer = _ask(6, "session/prompt", {"sessionId": steps[14]["msg"]["params"]["sessionId"],
                                       "prompt": [{"type": "text", "text": "x" * BIG}]})
    read = [steer, _out(CANCEL), _out(_cancelled_answer("1")), _out(_cancelled_answer("2"))]
    replies = [_answer(5, {"stopReason": "cancelled"}), _answer(6, {"stopReason": "cancelled"})]
    start = steps[:18] + [{"dir": "sleep", "s": 1.0}] + steps[18:20]
    if late_request:
        return start + [{"dir": "sleep", "s": 1.0}, second] + replies + [{"dir": "sleep", "s": 3.0}] + read
    return start + [second, {"dir": "sleep", "s": 2.0}] + read + replies


async def _stuck(s: AgySession, requests: int) -> list[ApprovalRequested]:
    await s.ready()
    await s.orch.send(_prompt_text(_steps("tools"), 14))
    await s.until(lambda e: bool(_activity([e], "command")))
    await s.orch.steer("m1", "x" * BIG)  # written at once, and not read for a while
    shown: list[ApprovalRequested] = []
    while len(shown) < requests:
        shown += _of(await s.until(lambda e: isinstance(e, ApprovalRequested)), ApprovalRequested)
    peer = s.orch._peer
    assert peer is not None and peer._proc is not None and peer._proc.stdin is not None
    assert peer._proc.stdin.transport.get_write_buffer_size() > BIG - (1 << 20)  # the pipe is full
    return shown


async def test_a_late_approval_answered_cancelled_while_agy_does_not_read_holds_up_no_reply(tmp_path: Path) -> None:
    s = AgySession(tmp_path, _stopped_with_agy_not_reading(late_request=True), close_grace_seconds=0.5)
    pid: int | None = None
    try:
        await _stuck(s, 1)
        pid = s.records("start")[0]["pid"]
        stopped = time.monotonic()
        await asyncio.wait_for(s.orch.interrupt(), 5)
        events = await s.until(lambda e: isinstance(e, TurnEnded), timeout=2.5)
        took = time.monotonic() - stopped
        assert events and isinstance(events[-1], TurnEnded) and events[-1].status == "interrupted", events
        assert took < 2.5
        await until(lambda: len(s.written()) >= 9)
        assert s.written()[-3:] == [CANCEL, _cancelled_answer("1"), _cancelled_answer("2")]
        await s.close()
    except BaseException:
        if pid is not None:
            _kill(pid)
        raise
    assert s.records("mismatch") == []


# --- 10. agy receives Stop's lines in order once it reads again ----------------------------------------------------


async def test_stop_while_agy_does_not_read_reaches_agy_as_cancel_then_each_answer_in_order(tmp_path: Path) -> None:
    s = AgySession(tmp_path, _stopped_with_agy_not_reading(late_request=False), close_grace_seconds=0.5)
    pid: int | None = None
    try:
        requests = await _stuck(s, 2)
        pid = s.records("start")[0]["pid"]
        await asyncio.wait_for(s.orch.interrupt(), 5)
        events = await s.until(lambda e: isinstance(e, TurnEnded))
        received = s.written()
        assert [m.get("method") or m.get("id") for m in received[-4:]] == ["session/prompt", "session/cancel", "1",
                                                                           "2"]
        assert received[-3:] == [CANCEL, _cancelled_answer("1"), _cancelled_answer("2")]
        assert [ApprovalClosed(r.request_id, "cancelled") for r in requests] == _of(s.events, ApprovalClosed)
        assert SteerReturned("m1", "stopped") in s.events and events[-1].status == "interrupted"
        await s.close()
    except BaseException:
        if pid is not None:
            _kill(pid)
        raise
    assert s.records("mismatch") == []


# --- 9. the history builds only what it shows ----------------------------------------------------------------------


def test_the_history_builds_no_diff_of_the_newest_turn_that_its_cut_leaves_out(monkeypatch: pytest.MonkeyPatch) -> None:
    """A composed replay: one message with 400 edits, 801 entries, of which the newest 199 are shown."""
    made: list[str] = []
    real = agy_module._diffs

    def diffs(call: dict[str, Any]) -> Any:
        made.append(call["toolCallId"])
        return real(call)

    monkeypatch.setattr(agy_module, "_diffs", diffs)
    history = _history([_user("edit it all")] + [_edit(n) for n in range(400)])
    assert history is not None and len(history.turns) == 1
    entries = history.turns[0].entries
    assert made == [f"call_{n}" for n in range(300, 400)]
    assert len(entries) == 201 and entries[0].text == "edit it all"
    assert entries[1].kind == "notice" and entries[1].text == "601 earlier steps of this turn are not shown."
    assert (entries[2].kind, entries[2].item_id) == ("file_edit", "call_300") and "+new 300" in entries[2].text
    assert (entries[-1].kind, entries[-1].item_id) == ("file_edit", "call_399")
    assert history.turns[0].status == "completed"

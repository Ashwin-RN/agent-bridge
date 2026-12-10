"""The Codex route's rule for modes: abc never starts a Codex turn unless Codex has confirmed the mode it is to run in.

Mode switches go one at a time, and one gate stands before every Codex turn (a message, a held message, an approved
plan's turn, `/review`, `/compact`): the turn waits while a mode switch is unanswered, runs only in the mode it was
sent in, and while the mode is not confirmed it starts only once Codex has answered an update carrying the whole
mode. Plan mode's own calls (setting plan on a thread, `thread/prepareApprovedPlan`) are bounded like every other
wait. Each test plays a variant of a sanitised capture of Codex 0.172.0 (`plan_flow`, `switch`, `settings_switch`,
`picker`, `compact`, `review`) through `tests/rpc_standin.py` and the real adapter; none starts the real CLI. Codex
refused no call and left none unanswered in any capture, so the refusals and the replies held back are written here,
and each test says how it composed its variant. The orderings the end reviews found (sol 1 to 3, astra 1, 2a, 2b, 5
and 6) each have a test, named in its docstring. Two of them (sol 3, astra 5) were two switches whose replies came
in another order than they were written: switches now go one at a time, so that can no longer happen, and their
tests show the order abc writes them in and what the message then does. abc's calls do not yield, so what a test
reads from abc's own wire log right after a call is what that call wrote.
"""

from __future__ import annotations

import asyncio
import copy
import sys
from pathlib import Path
from typing import Any

import pytest
from test_chat_codex import (
    MARK,
    PREPARE,
    SETTINGS,
    THREAD,
    Session,
    _collaboration,
    _marked,
    _of,
    _ok,
    _plan_flow,
    _steps,
    _switch_events,
    _switching_start,
    until,
)
from test_chat_codex_mode_holds import _answer, _gate, _in_plan, _startup, _update
from test_chat_codex_resume import _read_piece
from test_chat_codex_review import _repo
from test_chat_codex_sessions import B, FRESH, SAVED, Picker, Switch, _cut, _nth, _turn_on

from agent_bridge.chat import codex as codex_adapter
from agent_bridge.chat.codex import (
    COMPACT,
    MODE_UNCONFIRMED,
    NOT_SENT_MODE,
    NOT_SENT_UNCONFIRMED,
    NOT_SENT_WAITING,
    PLAN_NOT_STARTED,
    PLAN_NOT_SWITCHED,
    PLAN_UNCONFIRMED,
    PREPARE_UNANSWERED,
    REVIEW_SESSION_CHANGED,
    START_PLAN_UNANSWERED,
    SWITCH_PLAN_UNANSWERED,
    UNSUBSCRIBE,
)
from agent_bridge.chat.codex_review import REVIEW
from agent_bridge.chat.contract import (
    ApprovalRequested,
    CallFailed,
    Notice,
    SessionEnded,
    SessionReady,
    StateChanged,
    TurnEnded,
    TurnStarted,
)

ALPHA = "Reply with the single word alpha."
# The whole of each mode as an update carries it in `plan_flow`'s session (gpt-6.2-sol at xhigh): what confirms it.
WHOLE_PLAN = {"threadId": THREAD, "approvalPolicy": "never", "sandboxPolicy": {"type": "readOnly"},
              "collaborationMode": _collaboration("plan")}
WHOLE_WORKSPACE = {"threadId": THREAD, "approvalPolicy": "never", "sandboxPolicy": {"type": "workspaceWrite"},
                   "collaborationMode": _collaboration("default")}


@pytest.fixture
def short_holds(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every wait for Codex is bounded at 1 s instead of 30 s."""
    monkeypatch.setattr(codex_adapter, "HOLD_SECONDS", 1.0, raising=False)


def _wrote(s: Session, method: str) -> list[dict[str, Any]]:
    """What abc wrote with `method`, in order, from its own wire log: set as each line is written."""
    return [m for d, m in s.wire if d == "out" and m.get("method") == method]


def _written_at(s: Session, method: str, n: int) -> int:
    """Where in abc's wire log its `n`th `method` call (from 0) was written."""
    return [i for i, (d, m) in enumerate(s.wire) if d == "out" and m.get("method") == method][n]


def _read_at(s: Session, method: str, n: int) -> int:
    """Where in abc's wire log the reply to its `n`th `method` call (from 0) was read."""
    request = _wrote(s, method)[n]
    return next(i for i, (d, m) in enumerate(s.wire) if d == "in" and "method" not in m and m.get("id") == request["id"])


def _late(fixture_id: int, seconds: float = 1.6) -> list[dict[str, Any]]:
    """The reply `{}` to the call with the fixture id, after the 1 s bound."""
    return [{"dir": "sleep", "s": seconds}, _answer(fixture_id)]


def _turns(s: Session) -> list[tuple[str, str, str | None]]:
    return [(e.turn_id, e.status, e.error) for e in _of(s.events, TurnEnded)]


# --- one mode switch at a time ----------------------------------------------------------------------------------------


async def test_a_repeated_shift_tab_before_the_reply_writes_one_switch_at_a_time_each_ending_in_one_outcome(
        tmp_path: Path) -> None:
    """Composed: `plan_flow`'s start-up, then three switches to ask, each answered `{}` (written here). Shift+Tab
    picks the mode after the one the window shows, which moves only on `StateChanged`, so presses made before the
    first reply all ask for the same mode. Each is written once the one before is answered, and each call ends in
    one outcome."""
    p = _plan_flow()
    s = Session(tmp_path, p["start"] + [_update(901), _answer(901), _update(902), _answer(902), _update(903),
                                        _answer(903), MARK])
    await s.ready()
    for _ in range(3):
        await s.orch.set_mode("ask")
    assert len(_wrote(s, SETTINGS)) == 1  # the other two wait
    events = await s.until(_marked)
    assert _switch_events(events) == [StateChanged(mode="ask")] * 3
    assert _read_at(s, SETTINGS, 0) < _written_at(s, SETTINGS, 1) < _read_at(s, SETTINGS, 1) < _written_at(s, SETTINGS, 2)
    assert s.params(SETTINGS) == [{"threadId": THREAD, "approvalPolicy": "on-request",
                                   "sandboxPolicy": {"type": "workspaceWrite"}}] * 3
    assert s.records("mismatch") == []
    await s.close()


async def test_quick_switches_to_different_modes_go_one_at_a_time_each_built_from_the_mode_confirmed_then(
        tmp_path: Path) -> None:
    """Composed: `plan_flow`'s start-up, then switches to plan (refused), workspace and ask (both `{}`), written here
    each after the reply before it. Each is built from the mode Codex confirmed when it is written: plan's refusal
    leaves workspace, so neither later switch crosses plan and neither carries a collaboration mode."""
    p = _plan_flow()
    s = Session(tmp_path, p["start"] + [_update(901), _answer(901, "not now"), _update(902), _answer(902),
                                        _update(903), _answer(903), MARK])
    await s.ready()
    for mode in ("plan", "workspace", "ask"):
        await s.orch.set_mode(mode)
    assert len(_wrote(s, SETTINGS)) == 1
    events = await s.until(_marked)
    assert _switch_events(events) == [CallFailed("set_mode", "Codex did not switch the mode to plan: not now"),
                                      StateChanged(mode="workspace"), StateChanged(mode="ask")]
    plan, workspace, ask = s.params(SETTINGS)
    assert plan == WHOLE_PLAN
    assert workspace == {"threadId": THREAD, "approvalPolicy": "never", "sandboxPolicy": {"type": "workspaceWrite"}}
    assert ask == {"threadId": THREAD, "approvalPolicy": "on-request", "sandboxPolicy": {"type": "workspaceWrite"}}
    assert s.records("mismatch") == []
    await s.close()


async def test_a_switch_queued_behind_one_never_answered_is_written_after_the_bound_with_the_whole_mode(
        tmp_path: Path, short_holds: None) -> None:
    """Composed: `switch`'s start-up on A; a switch to ask never answered; a switch to workspace answered `{}`;
    then `switch`'s turn on A (all but the turn written here). The workspace switch is written once the ask switch
    is given up on: Codex may have taken ask, so it carries the whole mode, collaboration mode included, and its
    `{}` confirms the mode; the message after it starts at once."""
    sw = Switch()
    turn = sw.start[_nth(sw.start, "turn/start", 0, "out"):]
    s = Session(tmp_path, _startup(sw.start) + [_update(901), _update(902), _answer(902)] + copy.deepcopy(turn))
    ready = await s.ready()
    await s.orch.set_mode("ask")
    await s.orch.set_mode("workspace")
    assert len(_wrote(s, SETTINGS)) == 1
    events = await s.until(lambda e: isinstance(e, StateChanged), timeout=5)
    assert _switch_events(events) == [CallFailed("set_mode", MODE_UNCONFIRMED.format(mode="ask", now="workspace")),
                                      StateChanged(mode="workspace")]
    assert s.params(SETTINGS)[1] == {"threadId": ready.session_id, "approvalPolicy": "never",
                                     "sandboxPolicy": {"type": "workspaceWrite"}, "collaborationMode": {
                                         "mode": "default", "settings": {"model": ready.model,
                                                                         "reasoning_effort": ready.effort,
                                                                         "developer_instructions": None}}}
    assert (await s.turn(ALPHA))[-1].status == "completed"
    assert len(s.params(SETTINGS)) == 2  # confirmed by the switch: no update before the turn
    assert s.records("mismatch") == []
    await s.close()


# --- the gate before a turn: the reviewers' orderings --------------------------------------------------------------


async def test_after_a_switch_out_of_plan_never_answered_no_turn_starts_until_codex_confirms_plan(
        tmp_path: Path, short_holds: None) -> None:
    """sol 1, astra 1. Composed: `plan_flow`'s start-up and its switch into plan; a switch to ask whose `{}` comes
    only after the bound (Codex took it, abc shows plan); then two updates confirming plan, both refused (all written
    here). No turn may start in ask while the window shows plan: each message writes the update first, and when Codex
    refuses it nothing is sent and one line names the way out."""
    p = _plan_flow()
    s = Session(tmp_path, p["start"] + p["enter"] + [_update(901)] + _late(901) + [MARK]
                + [_update(902), _answer(902, "not now"), _update(903), _answer(903, "not now")])
    await _in_plan(s)
    await s.orch.set_mode("ask")
    got = await s.until(_marked, timeout=5)
    assert _switch_events(got) == [CallFailed("set_mode", MODE_UNCONFIRMED.format(mode="ask", now="plan"))]
    seen = len(s.events)
    for n, text in enumerate(("Plan it.", "Plan it, please."), start=1):
        await s.orch.send(text)
        assert not _wrote(s, "turn/start")  # not while the mode is not confirmed
        ended = (await s.until(lambda e: isinstance(e, TurnEnded)))[-1]
        assert ended == TurnEnded(f"t{n}", "failed", NOT_SENT_UNCONFIRMED.format(mode="plan"))
    assert s.params(SETTINGS)[2:] == [WHOLE_PLAN, WHOLE_PLAN]
    assert not _wrote(s, "turn/start") and not _switch_events(s.events[seen:])  # abc's updates: no line
    assert s.records("mismatch") == []
    await s.close()


async def test_a_message_right_after_full_access_to_ask_does_not_run_in_full_access_when_ask_is_refused(
        tmp_path: Path) -> None:
    """astra 2a. Composed: `settings_switch`'s start-up in full access, a switch to ask refused (written here). The
    message is sent before the reply, with ask asked for: once Codex refuses ask, the session is still in full
    access, so the message is not sent."""
    s = Session(tmp_path, _switching_start(_steps("settings_switch")) + [_update(901), _answer(901, "not now"), MARK])
    ready = await s.ready(skip_permissions=True)
    assert ready.mode == "full-access"
    await s.orch.set_mode("ask")
    await s.orch.send(ALPHA)
    assert not _wrote(s, "turn/start")  # it waits for Codex's answer
    events = await s.until(_marked)
    assert _switch_events(events) == [CallFailed("set_mode", "Codex did not switch the mode to ask: not now")]
    assert _turns(s) == [("t1", "failed", NOT_SENT_MODE.format(mode="full-access", asked="ask"))]
    assert not _wrote(s, "turn/start")
    assert s.records("mismatch") == []
    await s.close()


async def test_an_approved_plan_is_not_carried_out_when_plan_was_asked_for_again_while_it_left_plan(
        tmp_path: Path) -> None:
    """astra 2b. Composed: `plan_flow`'s start-up, its switch into plan, turn A, the prepare call and the leaving
    update, whose reply comes half a second late; then a switch to plan answered `{}` (written here). The user asks
    for plan again while the plan leaves it: the leaving update's `{}` finds a newer switch waiting, so the turn that
    would carry the plan out in workspace is not started."""
    p = _plan_flow()
    leave = p["leave"][:1] + [{"dir": "sleep", "s": 0.5}] + p["leave"][1:]
    s = Session(tmp_path, p["start"] + p["enter"] + p["A"] + p["prepare"] + leave + [_update(901), _answer(901), MARK])
    await _in_plan(s)
    await s.orch.send("plan it")
    request = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    await s.orch.answer(request.request_id, "allow")
    await until(lambda: len(_wrote(s, SETTINGS)) == 2)  # the leaving update is written, its reply not read
    await s.orch.set_mode("plan")
    await s.until(_marked)
    assert len(_wrote(s, "turn/start")) == 1  # no turn carries the plan out
    assert _turns(s) == [("t1", "failed", PLAN_NOT_STARTED)]
    assert _switch_events(s.events) == [StateChanged(mode="plan"), StateChanged(mode="workspace"),
                                        StateChanged(mode="plan")]
    assert _read_at(s, SETTINGS, 1) < _written_at(s, SETTINGS, 2)  # the plan switch waited for the leaving update
    assert s.params(SETTINGS)[2] == WHOLE_PLAN
    assert s.records("mismatch") == []
    await s.close()


async def test_ask_then_plan_then_a_message_writes_plan_after_the_ask_reply_and_the_plan_is_asked_about(
        tmp_path: Path) -> None:
    """sol 3. Composed: `plan_flow`'s start-up; a switch to ask and a switch to plan, each answered `{}` (written here
    in the order abc now writes them); then turn A. The reviewers had both written at once and plan answered first:
    with one switch at a time the plan switch goes out only after ask's reply, so the replies cannot cross, and the
    message waits for both and starts in plan with the plan approval on."""
    p = _plan_flow()
    s = Session(tmp_path, p["start"] + [_update(901), _answer(901), _update(902), _answer(902)] + p["A"])
    await s.ready()
    await s.orch.set_mode("ask")
    await s.orch.set_mode("plan")
    await s.orch.send("plan it")
    assert len(_wrote(s, SETTINGS)) == 1 and not _wrote(s, "turn/start")
    got = await s.until(lambda e: isinstance(e, (ApprovalRequested, TurnEnded)))
    assert isinstance(got[-1], ApprovalRequested) and got[-1].request_id == "plan:t1"
    assert _switch_events(s.events) == [StateChanged(mode="ask"), StateChanged(mode="plan")]
    assert s.params(SETTINGS) == [{"threadId": THREAD, "approvalPolicy": "on-request",
                                   "sandboxPolicy": {"type": "workspaceWrite"}}, WHOLE_PLAN]
    assert (_read_at(s, SETTINGS, 0) < _written_at(s, SETTINGS, 1) < _read_at(s, SETTINGS, 1)
            < _written_at(s, "turn/start", 0))
    assert s.records("mismatch") == []
    await s.close()


async def test_plan_then_ask_then_a_message_with_ask_refused_sends_nothing_and_the_next_message_plans(
        tmp_path: Path) -> None:
    """astra 5. Composed: `plan_flow`'s start-up; a switch to plan answered `{}` and a switch to ask refused (written
    here, each after the reply before it); then turn A. The reviewers had ask refused before plan was confirmed,
    leaving abc in plan with workspace as the mode asked for, so a turn ran in plan with the plan approval off. Now
    ask is written only after plan's reply; the message, sent with ask asked for, is not sent once ask is refused;
    and the next message starts in plan with the approval on."""
    p = _plan_flow()
    s = Session(tmp_path, p["start"] + [_update(901), _answer(901), _update(902), _answer(902, "not now"), MARK]
                + p["A"])
    await s.ready()
    await s.orch.set_mode("plan")
    await s.orch.set_mode("ask")
    await s.orch.send("plan it")
    assert len(_wrote(s, SETTINGS)) == 1 and not _wrote(s, "turn/start")
    events = await s.until(_marked)
    assert _switch_events(events) == [StateChanged(mode="plan"),
                                      CallFailed("set_mode", "Codex did not switch the mode to ask: not now")]
    assert _turns(s) == [("t1", "failed", NOT_SENT_MODE.format(mode="plan", asked="ask"))]
    assert s.params(SETTINGS)[1]["collaborationMode"] == _collaboration("default")  # built from plan, confirmed
    await s.orch.send("plan it")
    got = await s.until(lambda e: isinstance(e, (ApprovalRequested, TurnEnded)))
    assert isinstance(got[-1], ApprovalRequested) and got[-1].request_id == "plan:t2"
    assert len(_wrote(s, SETTINGS)) == 2  # plan is confirmed: nothing more before the turn
    assert s.records("mismatch") == []
    await s.close()


async def test_a_message_waiting_behind_queued_switches_waits_one_bound_in_all(
        tmp_path: Path, short_holds: None) -> None:
    """Composed: `switch`'s start-up on A; a switch to ask and a switch to workspace, neither ever answered (written
    here). The message waits for both, within one bound in all: when the ask switch is given up on the workspace
    switch goes out, and the message is not sent once its own bound has passed, before that switch's bound does."""
    sw = Switch()
    s = Session(tmp_path, _startup(sw.start) + [_update(901), _update(902)])
    await s.ready()
    await s.orch.set_mode("ask")
    await s.orch.set_mode("workspace")
    await s.orch.send(ALPHA)
    await s.until(lambda e: isinstance(e, CallFailed) and "switch to workspace" in e.message, timeout=5)
    lines = [e for e in s.events if isinstance(e, (CallFailed, TurnEnded))]
    assert lines == [CallFailed("set_mode", MODE_UNCONFIRMED.format(mode="ask", now="workspace")),
                     TurnEnded("t1", "failed", NOT_SENT_WAITING),
                     CallFailed("set_mode", MODE_UNCONFIRMED.format(mode="workspace", now="workspace"))]
    assert not _wrote(s, "turn/start")
    assert s.records("mismatch") == []
    await s.close()


async def test_the_bound_of_a_held_message_passing_with_the_switch_it_waits_for_due_lets_that_switch_decide(
        tmp_path: Path) -> None:
    """Composed: `switch`'s start-up on A; a switch to ask answered `{}` half a second late (written here); then
    `switch`'s turn on A. On a coarse clock the message's bound and the switch's, armed a moment apart, can come due
    together and run in either order: here the message's runs first (called as its timer would). The switch was
    written before the message, so it is due too, and its own end decides: the message runs in ask."""
    sw = Switch()
    turn = sw.start[_nth(sw.start, "turn/start", 0, "out"):]
    s = Session(tmp_path, _startup(sw.start) + [_update(901), {"dir": "sleep", "s": 0.5}, _answer(901)]
                + copy.deepcopy(turn))
    await s.ready()
    await s.orch.set_mode("ask")
    await s.orch.send(ALPHA)
    held = s.orch._gated
    assert held is not None
    s.orch._gate_timed_out(held)  # the message's bound, run before the switch's
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert events[-1].status == "completed" and StateChanged(mode="ask") in events
    assert _read_at(s, SETTINGS, 0) < _written_at(s, "turn/start", 0)
    assert s.records("mismatch") == []
    await s.close()


# --- Stop while a turn is held -----------------------------------------------------------------------------------


async def test_stop_while_a_message_waits_for_a_mode_switch_ends_its_turn_and_writes_nothing(tmp_path: Path) -> None:
    """Composed: `switch`'s start-up on A; a switch to ask answered `{}` half a second late (written here). Stop ends
    the held turn at once with no `turn/interrupt` (no Codex turn runs); the switch still counts once Codex answers
    it, and nothing is started for the turn."""
    sw = Switch()
    s = Session(tmp_path, _startup(sw.start) + [_update(901), {"dir": "sleep", "s": 0.5}, _answer(901), MARK])
    await s.ready()
    await s.orch.set_mode("ask")
    await s.orch.send(ALPHA)
    assert not _wrote(s, "turn/start")
    await s.orch.interrupt()
    events = await s.until(_marked)
    assert _turns(s) == [("t1", "interrupted", None)]
    assert _switch_events(events) == [StateChanged(mode="ask")]
    assert not _wrote(s, "turn/start") and not _wrote(s, "turn/interrupt")
    assert s.records("mismatch") == []
    await s.close()


async def test_stop_while_a_message_waits_for_the_mode_to_be_confirmed_ends_its_turn_and_the_update_still_counts(
        tmp_path: Path, short_holds: None) -> None:
    """Composed: `switch`'s start-up on A; a switch to ask never answered; an update confirming workspace answered
    `{}` half a second late (written here); then `switch`'s turn on A. Stop ends the held turn at once and writes
    nothing for it; the update's `{}` still confirms the mode, so the next message starts at once."""
    sw = Switch()
    turn = sw.start[_nth(sw.start, "turn/start", 0, "out"):]
    s = Session(tmp_path, _startup(sw.start) + [_update(901), _update(902), {"dir": "sleep", "s": 0.5}, _answer(902),
                                                MARK] + copy.deepcopy(turn))
    await s.ready()
    await s.orch.set_mode("ask")
    await s.until(lambda e: isinstance(e, CallFailed), timeout=5)
    await s.orch.send(ALPHA)
    assert len(_wrote(s, SETTINGS)) == 2 and not _wrote(s, "turn/start")
    await s.orch.interrupt()
    await s.until(_marked)
    assert _turns(s) == [("t1", "interrupted", None)]
    assert not _wrote(s, "turn/start") and not _wrote(s, "turn/interrupt")
    assert (await s.turn(ALPHA))[-1].status == "completed"
    assert len(s.params(SETTINGS)) == 2  # the stopped turn's update confirmed the mode
    assert s.records("mismatch") == []
    await s.close()


async def test_stop_while_compact_waits_for_the_mode_to_be_confirmed_writes_nothing(
        tmp_path: Path, short_holds: None) -> None:
    """Composed: `compact`'s start-up; a switch to ask never answered; an update confirming workspace answered `{}`
    half a second late (both written here). Stop ends the held compaction's turn at once: neither
    `thread/compact/start` nor `turn/interrupt` is written, before or after the update's reply."""
    steps = _steps("compact")
    first_turn = _nth(steps, "turn/start", 0, "out")
    s = Session(tmp_path, copy.deepcopy(steps[:first_turn]) + [_update(901), _update(902), {"dir": "sleep", "s": 0.5},
                                                                _answer(902), MARK])
    await s.ready()
    await s.orch.set_mode("ask")
    await s.until(lambda e: isinstance(e, CallFailed), timeout=5)
    await s.orch.run_command("compact", "")
    assert len(_wrote(s, SETTINGS)) == 2 and not _wrote(s, COMPACT)
    await s.orch.interrupt()
    await s.until(_marked)
    assert _turns(s) == [("t1", "interrupted", None)]
    assert not _wrote(s, COMPACT) and not _wrote(s, "turn/interrupt")
    assert s.records("mismatch") == []
    await s.close()


async def test_a_message_sent_in_plan_after_yes_and_stop_is_not_sent_when_codex_then_leaves_plan(
        tmp_path: Path) -> None:
    """Composed: `plan_flow`'s start-up, its switch into plan, turn A, the prepare call and the leaving update, whose
    `{}` comes half a second late. Stop after yes ends the turn while the update is unanswered, and the message sent
    right after is sent in plan, the mode the window shows. Codex then leaves plan, so the message would run in
    workspace: it is not sent, and one line says so."""
    p = _plan_flow()
    leave = p["leave"][:1] + [{"dir": "sleep", "s": 0.5}] + p["leave"][1:]
    s = Session(tmp_path, p["start"] + p["enter"] + p["A"] + p["prepare"] + leave + [MARK])
    await _in_plan(s)
    await s.orch.send("plan it")
    request = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    await s.orch.answer(request.request_id, "allow")
    await until(lambda: len(_wrote(s, SETTINGS)) == 2)  # the leaving update is written, its reply not read
    await s.orch.interrupt()
    await s.orch.send("Plan it again, please.")
    await s.until(_marked)
    assert _turns(s) == [("t1", "interrupted", None),
                         ("t2", "failed", NOT_SENT_MODE.format(mode="workspace", asked="plan"))]
    assert StateChanged(mode="workspace") in s.events
    assert len(_wrote(s, "turn/start")) == 1
    assert s.records("mismatch") == []
    await s.close()


async def test_an_approved_plan_whose_mode_codex_does_not_confirm_is_not_carried_out(
        tmp_path: Path, short_holds: None) -> None:
    """Composed: `plan_flow`'s start-up, its switch into plan and turn A, with the approval left open; a switch to ask
    answered `{}` and one to workspace never answered; the recorded prepare call; then the update confirming ask,
    refused (the switches and the update written here). The user left plan for ask while the approval was open, so
    yes carries the plan out in ask; the workspace switch was given up on, so ask is not confirmed, and when Codex
    refuses the update the plan is not carried out."""
    p = _plan_flow()
    s = Session(tmp_path, p["start"] + p["enter"] + p["A"] + [_update(901), _answer(901), _update(902)] + p["prepare"]
                + [_update(903), _answer(903, "not now"), MARK])
    await _in_plan(s)
    await s.orch.send("plan it")
    request = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    await s.orch.set_mode("ask")
    await s.until(lambda e: isinstance(e, StateChanged))
    await s.orch.set_mode("workspace")
    await s.until(lambda e: isinstance(e, CallFailed), timeout=5)
    await s.orch.answer(request.request_id, "allow")
    await s.until(_marked)
    assert _turns(s) == [("t1", "failed", PLAN_UNCONFIRMED.format(mode="ask"))]
    assert "/clear" in PLAN_UNCONFIRMED  # the way out
    assert s.params(SETTINGS)[3] == {"threadId": THREAD, "approvalPolicy": "on-request",
                                     "sandboxPolicy": {"type": "workspaceWrite"},
                                     "collaborationMode": _collaboration("default")}
    assert len(_wrote(s, "turn/start")) == 1
    assert s.records("mismatch") == []
    await s.close()


# --- /compact and /review go through the gate -------------------------------------------------------------------


async def test_compact_while_the_mode_is_not_confirmed_confirms_it_first(tmp_path: Path, short_holds: None) -> None:
    """Composed: `compact`'s start-up; a switch to ask never answered; an update confirming workspace answered `{}`
    (both written here); then `compact`'s call and the compaction turn Codex runs."""
    steps = _steps("compact")
    first_turn = _nth(steps, "turn/start", 0, "out")
    compact = _nth(steps, COMPACT, 0, "out")
    s = Session(tmp_path, copy.deepcopy(steps[:first_turn]) + [_update(901), _update(902), _answer(902)]
                + copy.deepcopy(steps[compact:_nth(steps, "turn/start", 2, "out")]))
    await s.ready()
    await s.orch.set_mode("ask")
    await s.until(lambda e: isinstance(e, CallFailed), timeout=5)
    await s.orch.run_command("compact", "")
    assert not _wrote(s, COMPACT) and len(_wrote(s, SETTINGS)) == 2
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert events[0] == TurnStarted("t1", "user") and events[-1].status == "completed"
    assert _read_at(s, SETTINGS, 1) < _written_at(s, COMPACT, 0)
    assert s.params(SETTINGS)[1]["approvalPolicy"] == "never" and "collaborationMode" in s.params(SETTINGS)[1]
    assert s.records("mismatch") == []
    await s.close()


async def test_review_while_the_mode_is_not_confirmed_confirms_it_first(tmp_path: Path, short_holds: None) -> None:
    """Composed: `review`'s start-up; a switch to ask never answered; an update confirming workspace answered `{}`
    (both written here); then `review`'s call and the review turn. The folder is a Git repository made here with an
    uncommitted change, so `/review`'s check passes."""
    steps = _steps("review")
    first_turn = _nth(steps, "turn/start", 0, "out")
    review = _nth(steps, REVIEW, 0, "out")
    s = Session(tmp_path, copy.deepcopy(steps[:first_turn]) + [_update(901), _update(902), _answer(902)]
                + copy.deepcopy(steps[review:_nth(steps, "turn/start", 1, "out")]))
    await s.ready(cwd=str(_repo(tmp_path)))
    await s.orch.set_mode("ask")
    await s.until(lambda e: isinstance(e, CallFailed), timeout=5)
    await s.orch.run_command("review", "")
    assert not _wrote(s, REVIEW) and len(_wrote(s, SETTINGS)) == 2
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert events[-1].status == "completed"
    assert _read_at(s, SETTINGS, 1) < _written_at(s, REVIEW, 0)
    assert s.records("mismatch") == []
    await s.close()


# --- plan mode's own calls, bounded -------------------------------------------------------------------------------


async def test_a_start_in_plan_whose_plan_update_is_never_answered_fails_after_the_bound(
        tmp_path: Path, short_holds: None) -> None:
    """sol 2, astra 6. Composed: `plan_flow`'s start-up in plan, its update that sets plan never answered."""
    plan = _steps("plan_flow")
    s = Session(tmp_path, _cut(plan, 0, _nth(plan, SETTINGS, 0, "out") + 1))
    await s.start(mode="plan")
    got = await s.until(lambda e: isinstance(e, (SessionReady, SessionEnded)), timeout=5)
    assert got and got[-1] == SessionEnded("failed_to_start", None, START_PLAN_UNANSWERED)
    await s.close()


async def test_a_fresh_session_in_plan_whose_plan_update_is_never_answered_is_refused_and_the_window_is_free(
        tmp_path: Path, short_holds: None) -> None:
    """sol 2, astra 6. Composed: `plan_flow`'s start-up in plan; `switch`'s `thread/start` of B and its lines; B's
    update that sets plan, answered `{}` only after the bound; the unsubscribe of B (both written here); then
    `plan_flow`'s turn A on the window's own thread. The late `{}` changes nothing."""
    plan = _steps("plan_flow")
    update = _nth(plan, SETTINGS, 0, "out")
    p = _plan_flow()
    s = Session(tmp_path, _cut(plan, 0, update + 2) + Switch().fresh
                + [{"dir": "out", "msg": {"id": 931, "method": SETTINGS, "params": {}}}] + _ok(UNSUBSCRIBE, 932)
                + [_answer(931), MARK] + p["A"])
    await s.ready(mode="plan")
    await s.orch.new_session()
    got = await s.until(lambda e: isinstance(e, CallFailed), timeout=5)
    assert got and got[-1] == CallFailed("new_session", SWITCH_PLAN_UNANSWERED)
    got += await s.until(_marked)
    assert not [e for e in got if isinstance(e, (SessionReady, StateChanged))]
    assert _of(got, CallFailed) == [CallFailed("new_session", SWITCH_PLAN_UNANSWERED)]
    assert [m["params"] for m in _wrote(s, UNSUBSCRIBE)] == [{"threadId": B}]  # the thread it started is left
    await s.orch.send("plan it")  # the window is free, in its own session
    asked = (await s.until(lambda e: isinstance(e, (ApprovalRequested, TurnEnded))))[-1]
    assert isinstance(asked, ApprovalRequested) and asked.request_id == "plan:t1"
    assert s.params("turn/start")[0]["threadId"] == THREAD
    assert s.records("mismatch") == []
    await s.close()


async def test_opening_a_session_in_plan_whose_plan_update_is_never_answered_is_refused_and_the_window_is_free(
        tmp_path: Path, short_holds: None) -> None:
    """Composed: `picker`'s start-up with F; a switch to plan answered `{}`; `thread/read` (from `resume_steer`) and
    S's `thread/resume` and lines; S's update that sets plan, never answered; the unsubscribe of S (written here);
    then `switch`'s last turn, made a turn of F."""
    pk = Picker()
    s = Session(tmp_path, pk.base + _ok(SETTINGS, 801) + _read_piece(str(tmp_path)) + pk.resume
                + [{"dir": "out", "msg": {"id": 933, "method": SETTINGS, "params": {}}}] + _ok(UNSUBSCRIBE, 934)
                + _turn_on(FRESH))
    await s.ready()
    await s.orch.set_mode("plan")
    await s.until(lambda e: isinstance(e, StateChanged))
    await s.orch.open_session(SAVED)
    got = await s.until(lambda e: isinstance(e, CallFailed), timeout=5)
    assert got and got[-1] == CallFailed("open_session", SWITCH_PLAN_UNANSWERED)
    assert [m["params"] for m in _wrote(s, UNSUBSCRIBE)] == [{"threadId": SAVED}]
    assert (await s.turn(ALPHA))[-1].status == "completed"
    assert s.params("turn/start")[0]["threadId"] == FRESH
    assert s.records("mismatch") == []
    await s.close()


async def test_a_prepare_call_never_answered_ends_the_approved_turn_after_the_bound_and_a_late_reply_is_dropped(
        tmp_path: Path, short_holds: None) -> None:
    """sol 2, astra 6. Composed: `plan_flow`'s start-up, its switch into plan, turn A, the prepare call answered only
    after the bound; then turn A again."""
    p = _plan_flow()
    prepare = copy.deepcopy(p["prepare"])
    s = Session(tmp_path, p["start"] + p["enter"] + p["A"] + prepare[:1] + [{"dir": "sleep", "s": 1.6}] + prepare[1:]
                + [MARK] + copy.deepcopy(p["A"]))
    await _in_plan(s)
    await s.orch.send("plan it")
    request = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    await s.orch.answer(request.request_id, "allow")
    ended = (await s.until(lambda e: isinstance(e, TurnEnded), timeout=5))[-1]
    assert (ended.turn_id, ended.status, ended.error) == ("t1", "failed", PREPARE_UNANSWERED)
    after = await s.until(_marked)
    assert not _switch_events(after) and not _of(after, TurnEnded)
    assert len(_wrote(s, SETTINGS)) == 1 and len(_wrote(s, "turn/start")) == 1  # the late prompt went nowhere
    assert len(_wrote(s, PREPARE)) == 1
    await s.orch.send("plan it")  # the window is free, still in plan
    asked = (await s.until(lambda e: isinstance(e, (ApprovalRequested, TurnEnded))))[-1]
    assert isinstance(asked, ApprovalRequested) and asked.request_id == "plan:t2"
    assert s.records("mismatch") == []
    await s.close()


# --- the mode an approved plan and /review run in is the one asked for when the user acted (R2) ----------------------


async def test_yes_while_a_switch_to_ask_is_unanswered_does_not_carry_the_plan_out_in_full_access_when_ask_is_refused(
        tmp_path: Path) -> None:
    """sol, e9b5135 P1. Composed: `plan_flow`'s start-up, started in full access, its switch into plan and turn A,
    with the approval left open; a switch to ask, written with the recorded prepare call and refused (written here).
    Yes comes while ask is unanswered, so the plan is carried out in ask or not at all: when Codex refuses ask, no
    leaving update and no turn are written, and one line says why. The approval's own choice (full access, the mode
    before plan) is not taken in its place."""
    p = _plan_flow()
    s = Session(tmp_path, p["start"] + p["enter"] + p["A"] + [_update(901)] + p["prepare"][:1]
                + [_answer(901, "not now")] + p["prepare"][1:] + [MARK])
    await _in_plan(s, mode="full-access", skip_permissions=True)
    await s.orch.send("plan it")
    request = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    await s.orch.set_mode("ask")
    await s.orch.answer(request.request_id, "allow")
    await s.until(_marked)
    assert _turns(s) == [("t1", "failed", PLAN_NOT_SWITCHED.format(mode="ask"))]
    assert _switch_events(s.events) == [StateChanged(mode="plan"),
                                        CallFailed("set_mode", "Codex did not switch the mode to ask: not now")]
    assert len(_wrote(s, SETTINGS)) == 2 and len(_wrote(s, "turn/start")) == 1  # no leaving update, no turn
    assert s.records("mismatch") == []
    await s.close()


async def test_a_switch_asked_for_after_yes_and_confirmed_before_the_prompt_comes_is_not_used_for_the_plan(
        tmp_path: Path) -> None:
    """sol, e9b5135 P1 (superseded). Composed: `plan_flow`'s start-up, its switch into plan and turn A, with the
    approval left open; the recorded prepare call, written with a switch to ask answered `{}` before the prompt
    (written here). Yes comes with nothing unanswered, so the plan was to be carried out in workspace; ask, asked for
    after yes, is a newer choice: the plan is not carried out, in ask or in workspace."""
    p = _plan_flow()
    s = Session(tmp_path, p["start"] + p["enter"] + p["A"] + p["prepare"][:1] + [_update(901), _answer(901)]
                + p["prepare"][1:] + [MARK])
    await _in_plan(s)
    await s.orch.send("plan it")
    request = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    await s.orch.answer(request.request_id, "allow")
    await s.orch.set_mode("ask")
    await s.until(_marked)
    assert _turns(s) == [("t1", "failed", PLAN_NOT_STARTED)]
    assert _switch_events(s.events) == [StateChanged(mode="plan"), StateChanged(mode="ask")]
    assert len(_wrote(s, SETTINGS)) == 2 and len(_wrote(s, "turn/start")) == 1
    assert s.records("mismatch") == []
    await s.close()


def _held_git(tmp_path: Path) -> tuple[list[str], Path]:
    """A `git` for `/review`'s check that waits until the test makes the flag file, then runs the real git with the
    same arguments: the check is held for as long as the test needs, with nothing timed."""
    flag = tmp_path / "git-go"
    script = tmp_path / "held_git.py"
    script.write_text(
        "import pathlib, subprocess, sys, time\n"
        "flag = pathlib.Path(sys.argv[1])\n"
        "while not flag.exists():\n"
        "    time.sleep(0.02)\n"
        "done = subprocess.run(['git', *sys.argv[2:]], capture_output=True)\n"
        "sys.stdout.buffer.write(done.stdout)\n"
        "sys.stderr.buffer.write(done.stderr)\n"
        "sys.exit(done.returncode)\n", encoding="utf-8")
    return [sys.executable, str(script), str(flag)], flag


async def test_review_asked_for_with_a_switch_unanswered_is_not_sent_when_codex_refuses_it_during_the_check(
        tmp_path: Path) -> None:
    """sol, e9b5135 P1. Composed: `review`'s start-up; a switch to ask, written with a usage read, refused (both
    written here) while `/review`'s git check is held. The review is asked for with ask asked for, so it runs in ask
    or not at all: once Codex refuses ask nothing is written for it and one line says so."""
    steps = _steps("review")
    git, flag = _held_git(tmp_path)
    s = Session(tmp_path, copy.deepcopy(steps[:_nth(steps, "turn/start", 0, "out")]) + [_update(901), *_gate(902)[:1],
                _answer(901, "not now"), *_gate(902)[1:], MARK], git_command=git, git_check_seconds=60)
    await s.ready(cwd=str(_repo(tmp_path)))
    await s.orch.set_mode("ask")
    review = asyncio.create_task(s.orch.run_command("review", ""))
    await asyncio.sleep(0)  # a yield, not a wait: the check now waits on git
    assert not review.done()
    await s.orch.refresh_usage()  # the stand-in answers the switch now: refused
    await s.until(_marked)
    flag.write_text("go", encoding="utf-8")
    await asyncio.wait_for(review, 30)
    ended = await s.until(lambda e: isinstance(e, TurnEnded))
    assert ended and ended[-1] == TurnEnded("t1", "failed", NOT_SENT_MODE.format(mode="workspace", asked="ask"))
    assert not _wrote(s, REVIEW) and not _wrote(s, "turn/start")
    assert s.records("mismatch") == []
    await s.close()


async def test_review_whose_session_was_switched_during_the_check_writes_nothing_and_says_so(tmp_path: Path) -> None:
    """sol, e9b5135 P1. Composed: `switch`'s start-up on A, then B's `thread/start` and its lines and the unsubscribe
    of A, while `/review`'s git check is held. The review was asked for in A: once the window is in B nothing is
    written for it, no turn opens, and one line says so."""
    sw = Switch()
    git, flag = _held_git(tmp_path)
    s = Session(tmp_path, _startup(sw.start) + sw.fresh + sw.unsubscribe + [MARK], git_command=git,
                git_check_seconds=60)
    await s.ready(cwd=str(_repo(tmp_path)))
    review = asyncio.create_task(s.orch.run_command("review", ""))
    await asyncio.sleep(0)  # a yield, not a wait: the check now waits on git
    assert not review.done()
    await s.orch.new_session()
    await s.until(lambda e: isinstance(e, SessionReady))
    await s.until(_marked)
    flag.write_text("go", encoding="utf-8")
    await asyncio.wait_for(review, 30)
    got = await s.until(lambda e: isinstance(e, (Notice, TurnStarted)))
    assert got and got[-1] == Notice(REVIEW_SESSION_CHANGED)
    assert not _of(s.events, TurnStarted) and not _wrote(s, REVIEW)
    await s.close()


async def test_a_switch_asked_for_after_yes_and_refused_before_the_prompt_comes_still_stops_the_plan(
        tmp_path: Path) -> None:
    """sol, e9b5135 P1 (superseded). Composed as the test before, with the switch to ask refused. The session is
    still in plan, the mode the approval chose to leave from, but the user asked for another mode after yes: the plan
    is not carried out, and no leaving update is written."""
    p = _plan_flow()
    s = Session(tmp_path, p["start"] + p["enter"] + p["A"] + p["prepare"][:1] + [_update(901), _answer(901, "not now")]
                + p["prepare"][1:] + [MARK])
    await _in_plan(s)
    await s.orch.send("plan it")
    request = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    await s.orch.answer(request.request_id, "allow")
    await s.orch.set_mode("ask")
    await s.until(_marked)
    assert _turns(s) == [("t1", "failed", PLAN_NOT_STARTED)]
    assert _switch_events(s.events) == [StateChanged(mode="plan"),
                                        CallFailed("set_mode", "Codex did not switch the mode to ask: not now")]
    assert len(_wrote(s, SETTINGS)) == 2 and len(_wrote(s, "turn/start")) == 1
    assert s.records("mismatch") == []
    await s.close()


async def test_yes_while_a_switch_back_into_plan_is_unanswered_leaves_plan_for_the_mode_it_was_entered_from_last(
        tmp_path: Path) -> None:
    """Composed: `plan_flow`'s start-up, started in full access, its switch into plan and turn A, with the approval
    left open; a switch to ask answered `{}`, then a switch back to plan written with the recorded prepare call and
    answered `{}` before the prompt, then the leaving update answered `{}` (written here). Yes comes in ask with plan
    asked for again, so the approval's own choice applies, read once plan is confirmed: plan was last entered from
    ask, so the plan leaves for ask, not for full access."""
    p = _plan_flow()
    s = Session(tmp_path, p["start"] + p["enter"] + p["A"] + [_update(901), _answer(901), _update(902)]
                + p["prepare"][:1] + [_answer(902)] + p["prepare"][1:] + [_update(903), _answer(903), MARK])
    await _in_plan(s, mode="full-access", skip_permissions=True)
    await s.orch.send("plan it")
    request = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    await s.orch.set_mode("ask")
    await s.until(lambda e: isinstance(e, StateChanged))
    await s.orch.set_mode("plan")
    await s.orch.answer(request.request_id, "allow")
    await s.until(_marked)
    assert s.params(SETTINGS)[3] == {"threadId": THREAD, "approvalPolicy": "on-request",
                                     "sandboxPolicy": {"type": "workspaceWrite"},
                                     "collaborationMode": _collaboration("default")}
    assert len(_wrote(s, "turn/start")) == 2  # the plan's turn, after the leaving update's reply
    assert not [t for t in _turns(s) if t[1] == "failed"]
    await s.close()

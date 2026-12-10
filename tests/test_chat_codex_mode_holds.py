"""The Codex route's mode switches when Codex has not answered one yet: what the next switch and the next turn carry,
what holds a turn back, and how long abc waits for a reply before it goes on without one.

Every test plays a variant of `tests/fixtures/chat/codex/plan_flow` (or `switch`, `settings_switch`) through
`tests/rpc_standin.py` and the real adapter; none starts the real CLI. Codex refused no call and left none unanswered
in any capture, so the refusals and the replies held back are written here, and each test says how it composed its
variant. abc's calls do not yield, so two calls made one after the other are both written before any reply is read.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest
from test_chat_codex import (
    MARK,
    PREPARE,
    SETTINGS,
    Session,
    _collaboration,
    _marked,
    _of,
    _plan_flow,
    _switch_events,
    until,
)
from test_chat_codex_sessions import B, MODE_SWITCHING, Switch, _is_ready, _nth, _usage

from agent_bridge.chat import codex as codex_adapter
from agent_bridge.chat.contract import (
    ApprovalRequested,
    Busy,
    CallFailed,
    StateChanged,
    TurnEnded,
    TurnStarted,
)


def _update(fixture_id: int) -> dict[str, Any]:
    """A `thread/settings/update` abc is expected to write; the stand-in matches it by method."""
    return {"dir": "out", "msg": {"id": fixture_id, "method": SETTINGS, "params": {}}}


def _answer(fixture_id: int, error: str | None = None) -> dict[str, Any]:
    """The reply to the call with the fixture id: `{}`, or an error (no capture has one)."""
    if error is None:
        return {"dir": "in", "msg": {"id": fixture_id, "result": {}}}
    return {"dir": "in", "msg": {"id": fixture_id, "error": {"code": -32600, "message": error}}}


def _gate(fixture_id: int) -> list[dict[str, Any]]:
    """`usage`'s recorded usage read and its reply, given the id: the stand-in waits there until the test asks for
    the usage, so what follows comes only after the test has done what it does first."""
    piece = copy.deepcopy(_usage())
    piece[0]["msg"]["id"] = piece[1]["msg"]["id"] = fixture_id
    return piece


async def _in_plan(s: Session, **options: Any) -> None:
    await s.ready(**options)
    await s.orch.set_mode("plan")
    await s.until(lambda e: isinstance(e, (StateChanged, CallFailed)))


# --- C1: a switch written while another is unanswered ---------------------------------------------------------------


async def test_a_mode_switch_asked_for_while_another_is_unanswered_is_written_after_its_reply(tmp_path: Path) -> None:
    """Composed: `plan_flow`'s start-up and its switch into plan; then a switch to ask refused and a switch to
    workspace answered `{}`, each written here after the reply before it. The workspace switch is asked for before
    the ask switch's reply: it waits, and is written once that reply is in, built from the mode Codex confirmed then
    (plan, after the refusal), so it carries the collaboration mode that leaves plan."""
    p = _plan_flow()
    s = Session(tmp_path, p["start"] + p["enter"] + [_update(901), _answer(901, "not now"), _update(902),
                                                     _answer(902), MARK])
    await _in_plan(s)
    await s.orch.set_mode("ask")
    await s.orch.set_mode("workspace")  # before the ask switch's reply
    written = [m for d, m in s.wire if d == "out" and m.get("method") == SETTINGS]
    assert len(written) == 2  # into plan, and ask: the workspace switch waits
    events = await s.until(_marked)
    ask, workspace = s.params(SETTINGS)[1:]
    assert ask["collaborationMode"] == _collaboration("default")
    assert workspace == {"threadId": ask["threadId"], "approvalPolicy": "never",
                         "sandboxPolicy": {"type": "workspaceWrite"}, "collaborationMode": _collaboration("default")}
    asked = [m for d, m in s.wire if d == "out" and m.get("method") == SETTINGS][1]
    read_at = next(i for i, (d, m) in enumerate(s.wire) if d == "in" and "method" not in m and m.get("id") == asked["id"])
    written_at = [i for i, (d, m) in enumerate(s.wire) if d == "out" and m.get("method") == SETTINGS][2]
    assert read_at < written_at  # the workspace switch went out after the ask switch's reply
    assert _switch_events(events) == [CallFailed("set_mode", "Codex did not switch the mode to ask: not now"),
                                      StateChanged(mode="workspace")]
    assert s.records("mismatch") == []
    await s.close()


async def test_a_message_after_stop_while_a_switch_out_of_plan_is_unanswered_is_not_sent_when_it_is_refused(
        tmp_path: Path) -> None:
    """Composed: `plan_flow`'s start-up, its switch into plan and its planning turn A; a switch to ask and the
    recorded prepare call written together, the prepare call's reply, a gate (a usage read the test makes once it
    has stopped the turn and sent a message), then the ask switch's refusal. Yes waits for the ask switch
    ("settling"); Stop ends that turn; the message sent right after was sent with ask asked for, so once Codex
    refuses ask it would run in plan: it is not sent, and one line says so."""
    p = _plan_flow()
    s = Session(tmp_path, p["start"] + p["enter"] + p["A"] + [_update(901)] + p["prepare"] + _gate(9401)
                + [_answer(901, "not now"), MARK])
    await _in_plan(s)
    await s.orch.send("plan it")
    got = await s.until(lambda e: isinstance(e, (ApprovalRequested, TurnEnded)))
    request = got[-1]
    assert isinstance(request, ApprovalRequested)
    await s.orch.set_mode("ask")
    await s.orch.answer(request.request_id, "allow")
    prepare = next(m for d, m in s.wire if d == "out" and m.get("method") == PREPARE)
    await until(lambda: any(d == "in" and "method" not in m and m.get("id") == prepare["id"] for d, m in s.wire))
    await s.orch.interrupt()  # ends the turn while yes waits for the ask switch
    await s.orch.send("Plan it again, please.")
    assert len(s.params("turn/start")) == 1  # held: the ask switch is unanswered
    await s.orch.refresh_usage()
    await s.until(_marked)
    assert TurnStarted("t2", "user") in s.events
    assert CallFailed("set_mode", "Codex did not switch the mode to ask: not now") in s.events
    ended = [(e.turn_id, e.status, e.error) for e in _of(s.events, TurnEnded)]
    assert ended == [("t1", "interrupted", None),
                     ("t2", "failed", codex_adapter.NOT_SENT_MODE.format(mode="plan", asked="ask"))]
    assert not [e for e in s.events if isinstance(e, ApprovalRequested) and e.request_id != request.request_id]
    assert len([m for d, m in s.wire if d == "out" and m.get("method") == "turn/start"]) == 1  # nothing for it
    assert s.records("mismatch") == []
    await s.close()


# --- C2: a mode switch Codex never answers ---------------------------------------------------------------------------
#
# Every wait abc makes for a reply has a bound (`codex.HOLD_SECONDS`, 30 s). These tests make it 1 s.

MODE_NOT_CONFIRMED = ("Codex did not answer the switch to ask, so the mode is not confirmed. abc stays in workspace "
                      "and tells Codex so with the next turn.")
LEAVE_NOT_CONFIRMED = ("Codex did not leave plan mode: it did not answer in time, so the mode is not confirmed.")


@pytest.fixture
def short_holds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(codex_adapter, "HOLD_SECONDS", 1.0, raising=False)


def _startup(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """`steps` up to the first `turn/start`: the start-up alone."""
    return copy.deepcopy(steps[: _nth(steps, "turn/start", 0, "out")])


async def test_a_mode_switch_never_answered_stops_holding_a_switch_of_session_after_the_bound_with_one_line(
        tmp_path: Path, short_holds: None) -> None:
    """Composed: `switch`'s start-up and turn on A; a switch to ask that is never answered; then B's `thread/start`
    and the unsubscribe of A."""
    sw = Switch()
    s = Session(tmp_path, sw.start + [_update(901)] + sw.fresh + sw.unsubscribe)
    first = await s.ready()
    await s.turn("Reply with the single word alpha.")
    await s.orch.set_mode("ask")
    with pytest.raises(Busy, match=MODE_SWITCHING):
        await s.orch.new_session()
    got = await s.until(lambda e: isinstance(e, CallFailed), timeout=5)
    assert got and got[-1] == CallFailed("set_mode", MODE_NOT_CONFIRMED)
    await s.orch.new_session()
    fresh = (await s.until(_is_ready(B)))[-1]
    assert fresh.mode == first.mode == "workspace"
    started = s.params("thread/start")[1]
    assert (started["approvalPolicy"], started["sandbox"]) == ("never", "workspace-write")
    assert _switch_events(s.events) == [CallFailed("set_mode", MODE_NOT_CONFIRMED)]  # one line, and no switch
    assert s.records("mismatch") == []
    await s.close()


async def test_after_a_mode_switch_never_answered_an_update_confirms_the_mode_before_the_next_turn(
        tmp_path: Path, short_holds: None) -> None:
    """Composed: `switch`'s start-up on A; a switch to ask answered `{}` only after the bound (written here); an update
    confirming the mode, answered `{}` (written here); then `switch`'s turn on A twice. Codex may have taken the
    switch, so the next turn is not started until Codex has answered an update carrying the whole mode the window
    shows; the late `{}` changes nothing."""
    sw = Switch()
    turn = sw.start[_nth(sw.start, "turn/start", 0, "out"):]
    s = Session(tmp_path, _startup(sw.start) + [_update(901), {"dir": "sleep", "s": 1.6}, _answer(901), MARK]
                + [_update(902), _answer(902)] + copy.deepcopy(turn) + copy.deepcopy(turn))
    ready = await s.ready()
    await s.orch.set_mode("ask")
    got = await s.until(_marked, timeout=5)
    # one line, and the late `{}` is not applied: the window stays in workspace
    assert _switch_events(got) == [CallFailed("set_mode", MODE_NOT_CONFIRMED)]
    await s.orch.send("Reply with the single word alpha.")
    assert not [m for d, m in s.wire if d == "out" and m.get("method") == "turn/start"]  # it waits for Codex
    first = await s.until(lambda e: isinstance(e, TurnEnded))
    assert first[-1].status == "completed" and not _switch_events(first)  # the update is abc's own: no line
    confirm = s.params(SETTINGS)[1]
    assert confirm == {"threadId": confirm["threadId"], "approvalPolicy": "never",
                       "sandboxPolicy": {"type": "workspaceWrite"},
                       "collaborationMode": {"mode": "default", "settings": {
                           "model": ready.model, "reasoning_effort": ready.effort, "developer_instructions": None}}}
    sent = [m for d, m in s.wire if d == "out" and m.get("method") == SETTINGS][1]
    read_at = next(i for i, (d, m) in enumerate(s.wire) if d == "in" and "method" not in m and m.get("id") == sent["id"])
    started_at = next(i for i, (d, m) in enumerate(s.wire) if d == "out" and m.get("method") == "turn/start")
    assert read_at < started_at
    assert "approvalPolicy" not in s.params("turn/start")[0]  # nothing of the mode on turn/start
    await s.turn("Reply with the single word alpha.")
    assert len(s.params(SETTINGS)) == 2  # confirmed once: the next turn starts at once
    assert s.records("mismatch") == []
    await s.close()


async def test_a_leaving_update_never_answered_after_stop_has_the_held_message_confirm_plan_first(
        tmp_path: Path, short_holds: None) -> None:
    """Composed: `plan_flow`'s start-up, its switch into plan, turn A and the prepare call; the leaving update, never
    answered; an update confirming plan, answered `{}` (written here); then turn A again, played as the turn of the
    message sent right after Stop. The message was sent in plan, as the window showed: past the bound Codex may
    have left plan, so plan is confirmed before the turn starts, and its plan is asked about."""
    p = _plan_flow()
    s = Session(tmp_path, p["start"] + p["enter"] + p["A"] + p["prepare"] + [p["leave"][0]]
                + [_update(902), _answer(902)] + copy.deepcopy(p["A"]))
    await _in_plan(s)
    await s.orch.send("plan it")
    request = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    await s.orch.answer(request.request_id, "allow")
    await until(lambda: len(s.params(SETTINGS)) == 2)  # the leaving update is written
    await s.orch.interrupt()
    await s.orch.send("Plan it again, please.")
    assert len(s.params("turn/start")) == 1  # held for the leaving update
    got = await s.until(lambda e: isinstance(e, CallFailed), timeout=5)
    assert got and got[-1] == CallFailed("set_mode", LEAVE_NOT_CONFIRMED)
    asked = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    assert asked.request_id == "plan:t2"  # the turn ran in plan, as the window says
    assert s.params(SETTINGS)[2] == {"threadId": s.params(SETTINGS)[0]["threadId"], "approvalPolicy": "never",
                                     "sandboxPolicy": {"type": "readOnly"},
                                     "collaborationMode": _collaboration("plan")}
    sent = [m for d, m in s.wire if d == "out" and m.get("method") == SETTINGS][2]
    read_at = next(i for i, (d, m) in enumerate(s.wire) if d == "in" and "method" not in m and m.get("id") == sent["id"])
    started_at = [i for i, (d, m) in enumerate(s.wire) if d == "out" and m.get("method") == "turn/start"][1]
    assert read_at < started_at
    said = s.params("turn/start")[1]
    assert "approvalPolicy" not in said and said["input"] == [{"type": "text", "text": "Plan it again, please."}]
    assert s.records("mismatch") == []
    await s.close()


async def test_a_leaving_update_never_answered_ends_the_approved_turn_with_one_line(
        tmp_path: Path, short_holds: None) -> None:
    """Composed: `plan_flow`'s start-up, its switch into plan, turn A and the prepare call; the leaving update, never
    answered."""
    p = _plan_flow()
    s = Session(tmp_path, p["start"] + p["enter"] + p["A"] + p["prepare"] + [p["leave"][0]])
    await _in_plan(s)
    await s.orch.send("plan it")
    request = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    await s.orch.answer(request.request_id, "allow")
    got = await s.until(lambda e: isinstance(e, TurnEnded), timeout=5)
    assert [(e.turn_id, e.status, e.error) for e in _of(got, TurnEnded)] == [("t1", "failed", LEAVE_NOT_CONFIRMED)]
    assert not _switch_events(got)  # the turn's end says it, once
    assert len(s.params("turn/start")) == 1
    await s.close()


# --- C11: the model a fresh session was started with -----------------------------------------------------------------


async def test_a_fresh_session_started_while_a_model_switch_is_unanswered_says_the_model_it_was_started_with(
        tmp_path: Path) -> None:
    """Composed: `switch`'s start-up and turn on A; a switch to gpt-6.2-astra; B's `thread/start`, the model switch's
    refusal (written here) before Codex's reply to the `thread/start`, then the rest of B's start and the unsubscribe
    of A. The thread was started with the model asked for, so the window says that model."""
    sw = Switch()
    fresh = copy.deepcopy(sw.fresh)
    s = Session(tmp_path, sw.start + [_update(901)] + fresh[:1] + [_answer(901, "not now")] + fresh[1:]
                + sw.unsubscribe)
    await s.ready()
    await s.turn("Reply with the single word alpha.")
    await s.orch.set_model("gpt-6.2-astra")
    await s.orch.new_session()  # a model switch does not hold a switch of session back
    ready = (await s.until(_is_ready(B)))[-1]
    started = s.params("thread/start")[1]
    assert started["model"] == "gpt-6.2-astra"
    assert CallFailed("set_model", "Codex did not switch the model to gpt-6.2-astra: not now") in s.events
    assert ready.model == started["model"]
    assert s.records("mismatch") == []
    await s.close()


async def test_a_refused_update_confirming_the_mode_sends_nothing_and_the_next_message_tries_again(
        tmp_path: Path, short_holds: None) -> None:
    """Composed: `switch`'s start-up on A; a switch to ask never answered; an update confirming the mode refused
    (written here: no capture has a refused one); another, answered `{}` (written here); then `switch`'s turn on A.
    The first message is not sent and the mode stays unconfirmed; the next one confirms it first and runs."""
    sw = Switch()
    turn = sw.start[_nth(sw.start, "turn/start", 0, "out"):]
    s = Session(tmp_path, _startup(sw.start) + [_update(901), _update(902), _answer(902, "unknown field"),
                                                _update(903), _answer(903)] + copy.deepcopy(turn))
    await s.ready()
    await s.orch.set_mode("ask")
    await s.until(lambda e: isinstance(e, CallFailed), timeout=5)
    first = await s.turn("Reply with the single word alpha.")
    assert first[-1] == TurnEnded("t1", "failed", codex_adapter.NOT_SENT_UNCONFIRMED.format(mode="workspace"))
    assert "/clear" in first[-1].error  # the way out
    assert not [m for d, m in s.wire if d == "out" and m.get("method") == "turn/start"]
    second = await s.turn("Reply with the single word alpha.")
    assert second[-1].status == "completed"
    assert len(s.params(SETTINGS)) == 3 and "approvalPolicy" not in s.params("turn/start")[0]
    assert s.records("mismatch") == []
    await s.close()
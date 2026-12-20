"""The Codex route, review findings of e9b5135 (sol 3 to 7): a write Codex cannot take while its process runs, the
switches of a setting still owed an outcome when the session ends, the approved plan's wait for the modes, a switch of
session Codex leaves unanswered, and the gate's two bounds coming due together, driven through the real timers.

Each test plays a variant of a sanitised capture of Codex 0.172.0 (`switch`, `plan_flow`) through
`tests/rpc_standin.py` and the real adapter; none starts the real CLI. Codex was never seen to stop reading its input
while it ran, so that is made here by closing the adapter's end of the pipe, or by failing the pipe's drain, with the
stand-in still running; every test says how it composed its variant.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest
from test_chat_codex import MARK, PREPARE, SETTINGS, Session, _marked, _of, _plan_flow, until
from test_chat_codex_mode_gate import _read_at, _written_at
from test_chat_codex_mode_holds import _answer, _in_plan, _startup, _update
from test_chat_codex_sessions import Switch, _nth

from agent_bridge.chat import codex as codex_adapter
from agent_bridge.chat.codex import (
    MODE_UNCONFIRMED,
    NOT_SENT_MODE,
    NOT_SENT_WAITING,
    NOT_SENT_WRITE,
    PLAN_NOT_SETTLED,
    SWITCH_ENDED,
    SWITCH_UNANSWERED,
)
from agent_bridge.chat.codex_holds import MODE, SETTLE, TURN
from agent_bridge.chat.contract import (
    ApprovalRequested,
    CallFailed,
    SessionEnded,
    SessionReady,
    StateChanged,
    TurnEnded,
    TurnStarted,
)
from agent_bridge.chat.rpc import RpcClosed

ALPHA = "Reply with the single word alpha."
HANG = {"dir": "hang"}  # the stand-in stops reading and stays alive
LOST = "Codex is not reading its input: [Errno 32] Broken pipe"


@pytest.fixture
def short_holds(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every wait for Codex is bounded at 1 s instead of 30 s."""
    monkeypatch.setattr(codex_adapter, "HOLD_SECONDS", 1.0, raising=False)


def _wrote(s: Session, method: str) -> list[dict[str, Any]]:
    return [m for d, m in s.wire if d == "out" and m.get("method") == method]


def _turns(s: Session) -> list[tuple[str, str, str | None]]:
    return [(e.turn_id, e.status, e.error) for e in _of(s.events, TurnEnded)]


def _close_input(s: Session) -> None:
    """The adapter's end of Codex's input is closed while Codex runs: every write from here fails."""
    assert s.orch._peer is not None and s.orch._peer._proc is not None
    s.orch._peer._proc.stdin.close()


def _not_sent(line: str) -> bool:
    return line == NOT_SENT_WRITE


# --- a write Codex cannot take while it runs (sol 3) ----------------------------------------------------------------


async def test_a_message_whose_turn_start_cannot_be_written_ends_its_turn_and_stop_is_not_stranded(
        tmp_path: Path) -> None:
    """Composed: `switch`'s start-up on A, then the stand-in hangs (alive, reading nothing). Codex's input is closed:
    `turn/start` cannot be written, so the turn ends `failed` with one line at once and `send()` returns, rather
    than leaving a turn open that Stop could only end with a turn id that never comes."""
    s = Session(tmp_path, _startup(Switch().start) + [HANG])
    await s.ready()
    _close_input(s)
    await s.orch.send(ALPHA)
    events = await s.until(lambda e: isinstance(e, TurnEnded), timeout=5)
    assert isinstance(events[0], TurnStarted)
    (turn, status, error), = _turns(s)
    assert (turn, status) == ("t1", "failed") and error is not None and _not_sent(error)
    assert s.orch._turn_id is None and s.orch._peer is not None and s.orch._peer.running
    await s.orch.interrupt()  # nothing is left to stop
    await s.close()


async def test_a_held_message_whose_turn_start_cannot_be_written_ends_its_turn(tmp_path: Path) -> None:
    """Composed: `switch`'s start-up on A; a switch to ask answered `{}` half a second late (written here); then the
    stand-in hangs. The message waits at the gate; Codex's input is closed meanwhile, so when the switch's reply
    lets it go its `turn/start` cannot be written, and the turn ends `failed` with one line."""
    s = Session(tmp_path, _startup(Switch().start) + [_update(901), {"dir": "sleep", "s": 0.5}, _answer(901), HANG])
    await s.ready()
    await s.orch.set_mode("ask")
    await s.orch.send(ALPHA)
    assert s.orch._gated is not None
    _close_input(s)
    await s.until(lambda e: isinstance(e, TurnEnded), timeout=5)
    (turn, status, error), = _turns(s)
    assert (turn, status) == ("t1", "failed") and error is not None and _not_sent(error)
    assert StateChanged(mode="ask") in s.events and s.orch._gated is None
    await s.close()


async def test_the_update_confirming_the_mode_that_cannot_be_written_ends_the_held_turn(
        tmp_path: Path, short_holds: None) -> None:
    """Composed: `switch`'s start-up on A; a switch to ask never answered, so the mode is not confirmed; then the
    stand-in hangs. Codex's input is closed: the update that confirms the mode before the message cannot be written,
    so the message's turn ends `failed` with one line instead of waiting at the gate for good."""
    s = Session(tmp_path, _startup(Switch().start) + [_update(901), HANG])
    await s.ready()
    await s.orch.set_mode("ask")
    await s.until(lambda e: isinstance(e, CallFailed), timeout=5)
    assert s.orch._unconfirmed
    _close_input(s)
    await s.orch.send(ALPHA)
    await s.until(lambda e: isinstance(e, TurnEnded), timeout=5)
    (turn, status, error), = _turns(s)
    assert (turn, status) == ("t1", "failed") and error is not None and _not_sent(error)
    assert s.orch._gated is None
    await s.close()


TURN_START = {"dir": "out", "msg": {"id": 950, "method": "turn/start", "params": {}}}
# An MCP server's state, of no thread: Codex sends such lines whatever it does with what was written to it.
SERVER_LINE = {"dir": "in", "msg": {"method": "mcpServer/startupStatus/updated",
                                    "params": {"name": "other", "status": "ready", "error": None}}}


@pytest.mark.parametrize("when", ["at once", "after an unrelated line"])
async def test_a_turn_start_the_pipe_does_not_take_ends_its_turn_not_taken(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, when: str) -> None:
    """Composed: `switch`'s start-up on A; `turn/start` read, then (in the second case) an MCP server's state line
    (made up), then the stand-in hangs. The pipe's drain fails, as it does when Codex closes its input (made here),
    at once or only once that line was read: the line says nothing of the turn's start, so in both the turn ends
    `failed` with the write's line, as a turn Codex never took."""
    s = Session(tmp_path, _startup(Switch().start) + [TURN_START]
                + ([SERVER_LINE] if when != "at once" else []) + [HANG])
    await s.ready()
    peer = s.orch._peer
    assert peer is not None

    async def broken() -> None:
        if when != "at once":
            await until(lambda: any(d == "in" and m.get("method") == SERVER_LINE["msg"]["method"]
                                    and m["params"].get("name") == "other" for d, m in s.wire), timeout=10)
        raise RpcClosed(LOST)

    monkeypatch.setattr(peer, "_drain", broken)
    await s.orch.send(ALPHA)
    await s.until(lambda e: isinstance(e, TurnEnded), timeout=10)
    assert _turns(s) == [("t1", "failed", NOT_SENT_WRITE)]
    assert [e.taken for e in _of(s.events, TurnEnded)] == [False]
    await s.close()


# --- switches owed an outcome when the session ends (sol 4) ---------------------------------------------------------


async def test_close_with_switches_unanswered_and_queued_gives_each_one_call_failed_before_session_ended(
        tmp_path: Path) -> None:
    """Composed: `switch`'s start-up on A; a switch to ask written and never answered, a switch to workspace queued
    behind it, and a model switch written and never answered (the stand-in reads them and answers none). `close()`
    ends each of the three calls with one `CallFailed`, in the order they were asked for, before `SessionEnded`."""
    s = Session(tmp_path, _startup(Switch().start) + [_update(901), _update(902)])
    await s.ready()
    await s.orch.set_mode("ask")
    await s.orch.set_mode("workspace")
    await s.orch.set_model("gpt-other")
    rest = await s.close()
    assert [e for e in rest if isinstance(e, (CallFailed, SessionEnded))][:-1] == [
        CallFailed("set_mode", SWITCH_ENDED.format(asked="the mode to ask")),
        CallFailed("set_mode", SWITCH_ENDED.format(asked="the mode to workspace")),
        CallFailed("set_model", SWITCH_ENDED.format(asked="the model to gpt-other"))]
    assert isinstance(rest[-1], SessionEnded)


async def test_a_process_that_exits_with_a_switch_unanswered_gives_it_one_call_failed_before_session_ended(
        tmp_path: Path) -> None:
    """Composed: `switch`'s start-up on A; a switch to ask, read and never answered; the process then exits."""
    s = Session(tmp_path, _startup(Switch().start) + [_update(901), {"dir": "sleep", "s": 0.3},
                                                      {"dir": "exit", "code": 3}])
    await s.ready()
    await s.orch.set_mode("ask")
    got = await s.until(lambda e: isinstance(e, SessionEnded), timeout=10)
    assert [e for e in got if isinstance(e, (CallFailed, SessionEnded))][0] == CallFailed(
        "set_mode", SWITCH_ENDED.format(asked="the mode to ask"))
    assert isinstance(got[-1], SessionEnded)
    await s.close()


# --- an approved plan waits for the modes within one bound (sol 5) ---------------------------------------------------


async def test_stop_while_an_approved_plan_waits_for_the_modes_drops_its_wait(tmp_path: Path, short_holds: None) -> None:
    """Composed as above, with one switch to ask never answered. Stop while the plan waits for it ends the turn and
    drops the wait: nothing of it is left to run when the switch ends."""
    p = _plan_flow()
    s = Session(tmp_path, p["start"] + p["enter"] + p["A"] + [_update(901)] + copy.deepcopy(p["prepare"]))
    await _in_plan(s)
    await s.orch.send("plan it")
    request = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    await s.orch.set_mode("ask")
    await s.orch.answer(request.request_id, "allow")
    await until(lambda: s.orch._plan_stage == "settling")
    assert len(s.orch._when_settled) == 1 and s.orch._holds.held(SETTLE, "t1")
    await s.orch.interrupt()
    await s.until(lambda e: isinstance(e, TurnEnded), timeout=5)
    assert _turns(s) == [("t1", "interrupted", None)]
    assert s.orch._when_settled == [] and not s.orch._holds.held(SETTLE, "t1")
    await s.close()


# --- a switch of session Codex leaves unanswered (sol 6) -------------------------------------------------------------


async def test_a_clear_whose_thread_start_is_never_answered_is_refused_after_the_bound_and_the_late_reply_dropped(
        tmp_path: Path, short_holds: None) -> None:
    """Composed: `switch`'s start-up and turn on A; B's `thread/start` answered only after the bound, with its lines;
    then a marker and A's recorded turn again. The switch is refused with one line once the bound has passed, the
    window is free in A, and the late reply changes nothing."""
    sw = Switch()
    fresh = copy.deepcopy(sw.fresh)
    s = Session(tmp_path, sw.start + fresh[:1] + [{"dir": "sleep", "s": 1.6}] + fresh[1:] + [MARK]
                + copy.deepcopy(sw.alpha_turn))
    first = await s.ready()
    await s.turn(ALPHA)
    await s.orch.new_session()
    got = await s.until(lambda e: isinstance(e, CallFailed), timeout=5)
    assert got and got[-1] == CallFailed("new_session", SWITCH_UNANSWERED)
    assert s.orch._session_switch is None
    got += await s.until(_marked)
    assert not [e for e in got if isinstance(e, SessionReady)]
    assert (await s.turn(ALPHA))[-1].status == "completed"
    assert s.params("turn/start")[-1]["threadId"] == first.session_id
    await s.close()


# --- the gate's two bounds due together, driven through the real timers (sol 7) -------------------------------------


@pytest.mark.parametrize("switch", ["answered late", "never answered"])
async def test_the_bound_of_a_held_message_firing_with_the_switch_it_waits_for_due_lets_that_switch_decide(
        tmp_path: Path, short_holds: None, switch: str) -> None:
    """Composed: `switch`'s start-up on A; a switch to ask (written here), answered `{}` only after the message's
    bound (then `switch`'s turn on A) or never answered. The switch's bound and the message's, armed a moment apart,
    are both due when the message's fires: here its real timer fires first, from the event loop, while the switch's
    is due and has not run (its handle is held back, as on a coarse clock where both come due in one tick and the
    message's runs first). The message's bound does not end the turn: the switch's end decides. Answered, the
    message then runs in ask; never answered, the switch's own timer runs right after and the turn is not sent in a
    mode Codex did not confirm (`NOT_SENT_MODE`), and never `NOT_SENT_WAITING`."""
    sw = Switch()
    steps = _startup(sw.start) + [_update(901)]
    if switch == "answered late":
        steps += [{"dir": "sleep", "s": 1.6}, _answer(901)] + copy.deepcopy(sw.start[_nth(sw.start, "turn/start", 0,
                                                                                            "out"):])
    s = Session(tmp_path, steps)
    await s.ready()
    await s.orch.set_mode("ask")
    await s.orch.send(ALPHA)
    holds = s.orch._holds
    number, = holds.keys(MODE)
    switch_timer, turn_timer = holds._held[(MODE, number)], holds._held[(TURN, "t1")]
    assert switch_timer is not None and turn_timer is not None
    assert switch_timer.when() <= turn_timer.when()  # the switch was written before the message was held
    fire_switch = switch_timer._callback  # the switch's own timer callback, held back: it runs after the message's
    switch_timer.cancel()
    await until(lambda: not holds.held(TURN, "t1"), timeout=5)  # the message's timer fired, from the loop
    assert s.orch._gated is not None and not _of(s.events, TurnEnded)
    assert s.orch._turn_id == "t1"
    if switch == "answered late":
        events = await s.until(lambda e: isinstance(e, TurnEnded), timeout=5)
        assert events[-1].status == "completed" and StateChanged(mode="ask") in events
        assert _read_at(s, SETTINGS, 0) < _written_at(s, "turn/start", 0)
        assert s.records("mismatch") == []
    else:
        fire_switch()  # the switch's own timer, right after
        await s.until(lambda e: isinstance(e, TurnEnded), timeout=5)
        assert _turns(s) == [("t1", "failed", NOT_SENT_MODE.format(mode="workspace", asked="ask"))]
        assert CallFailed("set_mode", MODE_UNCONFIRMED.format(mode="ask", now="workspace")) in s.events
        assert not _wrote(s, "turn/start")
    assert all(e.error != NOT_SENT_WAITING for e in _of(s.events, TurnEnded))
    await s.close()


@pytest.mark.parametrize("timers", ["as they come", "the plan's first"])
async def test_yes_with_two_mode_switches_unanswered_waits_one_bound_in_all(
        tmp_path: Path, short_holds: None, timers: str) -> None:
    """Composed: `plan_flow`'s start-up, its switch into plan and turn A with the approval left open; a switch to ask
    written and never answered, and one to workspace queued behind it (written once ask is given up on, never
    answered); the prepare call answered as recorded. Yes comes with both pending: the plan waits for them within one
    bound in all, so its turn ends `failed` with one line before the workspace switch's own bound has passed.
    In the second case, as on a coarse clock (Windows: 15.6 ms) where the ask switch's bound and the plan's come due
    in one tick, the plan's real timer fires first, from the event loop, while the ask switch's is due and held back,
    and the switch's own timer runs right after: the switch still ends first with its line."""
    p = _plan_flow()
    s = Session(tmp_path, p["start"] + p["enter"] + p["A"] + [_update(901)] + copy.deepcopy(p["prepare"])
                + [_update(902)])
    await _in_plan(s)
    await s.orch.send("plan it")
    request = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    await s.orch.set_mode("ask")
    await s.orch.set_mode("workspace")
    if timers == "as they come":
        await s.orch.answer(request.request_id, "allow")
    else:
        holds = s.orch._holds
        number, = holds.keys(MODE)
        switch_timer = holds._held[(MODE, number)]
        assert switch_timer is not None
        fire_switch = switch_timer._callback  # the ask switch's own timer callback, held back
        switch_timer.cancel()
        await s.orch.answer(request.request_id, "allow")
        await until(lambda: holds.held(SETTLE, "t1"))
        assert holds.due(MODE, number) <= holds.due(SETTLE, "t1")
        await until(lambda: not holds.held(SETTLE, "t1"), timeout=5)  # the plan's timer fired, from the loop
        assert not _of(s.events, TurnEnded) and not _of(s.events, CallFailed)
        fire_switch()  # the ask switch's own timer, right after
    await s.until(lambda e: isinstance(e, CallFailed) and "workspace" in e.message, timeout=5)
    lines = [(e.call, e.message) if isinstance(e, CallFailed) else (e.turn_id, e.status, e.error)
             for e in s.events if isinstance(e, (CallFailed, TurnEnded))]
    assert lines == [("set_mode", MODE_UNCONFIRMED.format(mode="ask", now="plan")),
                     ("t1", "failed", PLAN_NOT_SETTLED),
                     ("set_mode", MODE_UNCONFIRMED.format(mode="workspace", now="plan"))]
    assert not _wrote(s, "turn/start")[1:] and s.orch._when_settled == []
    await s.close()

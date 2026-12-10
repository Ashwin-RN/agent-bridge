"""Fixes of the reviews of fix part 1 (sol xhigh and a Fable reviewer) on the Codex route.

The sub-agent tests drive `Children` directly inside an event loop, with made-up lines (each says what it plays):
the orders they need were never recorded. The adapter tests play variants of sanitised captures of Codex 0.172.0
(`switch`, `picker`, `plan_flow`, `child_two`) through `tests/rpc_standin.py`; none starts the real CLI. Each says how
its variant was composed.
"""

from __future__ import annotations

import asyncio
import copy
from pathlib import Path
from typing import Any

import pytest
from test_chat_codex import MARK, Session, _marked, _of, _plan_flow, until
from test_chat_codex_children import FIRST, _two_early, _where
from test_chat_codex_mode_holds import _answer, _gate, _in_plan, _startup, _update
from test_chat_codex_resume import _read_piece
from test_chat_codex_sessions import SAVED, Picker, Switch, _cut, _nth

from agent_bridge.chat import codex as codex_adapter
from agent_bridge.chat.codex import (
    MODE_UNCONFIRMED,
    NOT_SENT_WRITE,
    PLAN_NOT_SETTLED,
    SESSION_SWITCH_ENDED,
    SWITCH_PLAN_UNANSWERED,
    SWITCH_UNANSWERED,
    WRITE_LOST,
)
from agent_bridge.chat.codex_children import STOP_UNDECIDED, Children
from agent_bridge.chat.codex_holds import SETTLE, SETUP
from agent_bridge.chat.contract import (
    ApprovalRequested,
    CallFailed,
    Notice,
    SessionEnded,
    SessionReady,
    StateChanged,
    TaskUpdated,
    TurnEnded,
)
from agent_bridge.chat.rpc import RpcClosed

ALPHA = "Reply with the single word alpha."
BOUND = 0.2  # the sub-agent tests' bound, in seconds
UNSUBSCRIBE = "thread/unsubscribe"


@pytest.fixture
def short_holds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(codex_adapter, "HOLD_SECONDS", 1.0, raising=False)


def _wrote(s: Session, method: str) -> list[dict[str, Any]]:
    return [m for d, m in s.wire if d == "out" and m.get("method") == method]


# --- sub-agents, driven directly ------------------------------------------------------------------------------------


class Kids:
    """`Children` with made-up lines: a sub-agent K a `spawnAgent` starts, `sendInput` items, its turns' lines."""

    def __init__(self) -> None:
        self.events: list[Any] = []
        self.writes: list[tuple[str, dict[str, Any]]] = []
        self.c = Children(self.events.append, lambda call, message: self.events.append(CallFailed(call, message)),
                          lambda method, params, replied: self.writes.append((method, params)),
                          lambda child, turn: None, BOUND)

    def spawn(self, turn: str) -> None:
        self.c.on_tool_call("item/completed", {"type": "collabAgentToolCall", "id": "spawn", "tool": "spawnAgent",
                                               "status": "completed", "receiverThreadIds": ["K"], "prompt": "task",
                                               "model": "m"}, turn)

    def give(self, item: str, turn: str, method: str, status: str = "inProgress") -> None:
        self.c.on_tool_call(method, {"type": "collabAgentToolCall", "id": item, "tool": "sendInput", "status": status,
                                     "receiverThreadIds": ["K"], "prompt": "more"}, turn)

    def turn(self, method: str, turn_id: str, status: str | None = None) -> None:
        turn: dict[str, Any] = {"id": turn_id}
        if status is not None:
            turn["status"] = status
        self.c.on_line(method, {"threadId": "K", "turn": turn})

    def interrupts(self) -> list[dict[str, Any]]:
        return [params for method, params in self.writes if method == "turn/interrupt"]

    def undecided(self) -> list[Any]:
        return [e for e in self.events if isinstance(e, Notice) and e.text.endswith("Press x on its row to stop it.")]


async def test_a_deferred_stop_whose_confirmed_owner_was_stopped_is_not_sent_while_another_owner_was_not() -> None:
    """K runs for A; B gives it work (open); A is stopped; C gives it work (open) and is stopped. At the bound the
    owner may still be B, which was not stopped: nothing is sent, one line says so; B's input then settles."""
    k = Kids()
    k.spawn("A")
    k.turn("turn/started", "ct1")
    k.give("iB", "B", "item/started")
    k.c.stop_turn("A")
    k.give("iC", "C", "item/started")
    k.c.stop_turn("C")
    assert k.c.children["K"].stop_deferred and not k.interrupts()
    await asyncio.sleep(BOUND * 2)
    assert not k.interrupts() and len(k.undecided()) == 1
    k.give("iB", "B", "item/completed", "completed")
    k.give("iC", "C", "item/completed", "failed")
    assert not k.interrupts()  # B's work runs on


async def test_x_on_a_run_that_never_started_holds_for_it_when_an_input_given_later_fails() -> None:
    """K is started for A; x before its turn id is known; the bound passes (its row ends stopped); an input given
    then fails; K's `turn/started` comes late: that run is stopped as it starts."""
    k = Kids()
    k.spawn("A")
    k.c.stop("K", "A")
    await asyncio.sleep(BOUND * 2)
    assert [e.state for e in k.events if isinstance(e, TaskUpdated)][-1] == "stopped"
    k.give("i1", "A", "item/started")
    k.give("i1", "A", "item/completed", "failed")
    k.turn("turn/started", "ct1")
    assert k.interrupts() == [{"threadId": "K", "turnId": "ct1"}]


async def test_x_on_a_run_that_never_started_is_dropped_once_new_work_is_given_to_it() -> None:
    """As above, but the input given after the row ended settles: the run that starts is that work's, not stopped,
    and the stop's turn is not kept for it."""
    k = Kids()
    k.spawn("A")
    k.c.stop("K", "A")
    await asyncio.sleep(BOUND * 2)
    k.give("i1", "B", "item/started")
    k.give("i1", "B", "item/completed", "completed")
    k.turn("turn/started", "ct2")
    assert not k.interrupts()
    child = k.c.children["K"]
    assert child.running and child.stopping is None and child.tell_turn is None


async def test_a_deferred_stop_of_a_run_that_ended_does_not_judge_the_next_run() -> None:
    """K runs for A; B gives it work (open) and is stopped: its stop waits. K's run ends and another starts before
    the bound: at the bound nothing is said or sent for the new run."""
    k = Kids()
    k.spawn("A")
    k.turn("turn/started", "ct1")
    k.give("iB", "B", "item/started")
    k.c.stop_turn("B")
    assert k.c.children["K"].stop_deferred
    k.turn("turn/completed", "ct1", "completed")
    k.turn("turn/started", "ct2")
    await asyncio.sleep(BOUND * 2)
    assert not k.undecided() and not k.interrupts()


# --- a start whose write fails late, after Codex took it (sol P2) ---------------------------------------------------


async def test_a_turn_start_whose_drain_fails_after_codex_answered_does_not_end_the_turn(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Composed: `plan_flow`'s start-up, its switch into plan and turn A, which ends with a plan, its `turn/start`
    reply held behind a gate the test never opens (made here): the approval opens and Codex's turn ends, the abc
    turn open, with no reply. The pipe's drain of that `turn/start` fails only then (made here): Codex took it, so the turn is not ended
    and the approval stays open."""
    p = _plan_flow()
    turn = copy.deepcopy(p["A"])
    asked = next(i for i, st in enumerate(turn) if st["dir"] == "out" and st["msg"].get("method") == "turn/start")
    reply = next(i for i, st in enumerate(turn) if st["dir"] == "in" and "method" not in st["msg"]
                 and st["msg"].get("id") == turn[asked]["msg"]["id"])
    late_reply = turn.pop(reply)
    s = Session(tmp_path, p["start"] + p["enter"] + turn + _gate(9401) + [late_reply])
    await _in_plan(s)
    peer = s.orch._peer
    assert peer is not None

    async def late() -> None:
        await until(lambda: bool(_of(s.events, ApprovalRequested)) and any(
            d == "in" and m.get("method") == "turn/completed" for d, m in s.wire), timeout=10)
        raise RpcClosed("Codex is not running.")

    monkeypatch.setattr(peer, "_drain", late)
    await s.orch.send("plan it")
    await s.until(lambda e: isinstance(e, ApprovalRequested), timeout=10)
    await asyncio.sleep(0.3)
    assert not _of(s.events, TurnEnded) and s.orch._turn_id == "t1"
    await s.close()


# --- every accepted call ends in one outcome (sol P2, Fable 6) ------------------------------------------------------


async def test_close_while_a_clear_is_on_its_way_ends_it_in_one_call_failed_before_session_ended(
        tmp_path: Path) -> None:
    """Composed: `switch`'s start-up and turn on A; B's `thread/start`, never answered."""
    sw = Switch()
    s = Session(tmp_path, sw.start + sw.fresh[:1])
    await s.ready()
    await s.turn(ALPHA)
    await s.orch.new_session()
    rest = await s.close()
    assert [e for e in rest if isinstance(e, (CallFailed, SessionEnded))][:-1] == [
        CallFailed("new_session", SESSION_SWITCH_ENDED)]
    assert isinstance(rest[-1], SessionEnded)


async def test_a_model_switch_unanswered_at_clear_ends_once_the_fresh_session_runs_on_that_model(
        tmp_path: Path) -> None:
    """Composed: `switch`'s start-up and turn on A; a model switch, read and never answered (written here); then B's
    `thread/start` with its lines and the unsubscribe of A. The fresh session starts on the model asked for: the
    switch ends there with its `StateChanged`, and close owes it nothing more."""
    sw = Switch()
    s = Session(tmp_path, sw.start + [_update(901)] + sw.fresh + sw.unsubscribe)
    await s.ready()
    await s.turn(ALPHA)
    await s.orch.set_model("gpt-other")
    await s.orch.new_session()
    got = await s.until(lambda e: isinstance(e, StateChanged) and e.model == "gpt-other", timeout=10)
    assert got and got[-1] == StateChanged(model="gpt-other") and any(isinstance(e, SessionReady) for e in got)
    rest = await s.close()
    assert not _of(rest, CallFailed)


async def test_a_model_switch_to_the_model_in_force_ends_in_one_outcome(tmp_path: Path) -> None:
    """Composed: `switch`'s start-up on A; a model switch to the model in force, answered `{}` (written here)."""
    sw = Switch()
    s = Session(tmp_path, _startup(sw.start) + [_update(901), _answer(901), MARK])
    ready = await s.ready()
    await s.orch.set_model(ready.model)
    got = await s.until(_marked)
    assert StateChanged(model=ready.model) in got
    await s.close()


# --- an approved plan whose bound passed before a reply is read (sol P2) --------------------------------------------


async def test_a_switch_reply_read_after_the_plans_bound_passed_does_not_carry_the_plan_out(
        tmp_path: Path, short_holds: None) -> None:
    """Composed: `plan_flow`'s start-up, its switch into plan and turn A with the approval open; a switch to ask
    (written here); the prepare call answered as recorded; a gate, then the ask switch's `{}`. The plan's own timer is
    held back, as when the loop wakes late and reads the reply first; the reply is read after the bound: the plan is
    not carried out."""
    p = _plan_flow()
    s = Session(tmp_path, p["start"] + p["enter"] + p["A"] + [_update(901)] + copy.deepcopy(p["prepare"])
                + _gate(9401) + [_answer(901)])
    await _in_plan(s)
    await s.orch.send("plan it")
    request = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    await s.orch.set_mode("ask")
    await s.orch.answer(request.request_id, "allow")
    holds = s.orch._holds
    await until(lambda: holds.held(SETTLE, "t1"))
    timer = holds._held[(SETTLE, "t1")]
    assert timer is not None
    timer.cancel()  # held back
    await asyncio.sleep(1.2)  # past the plan's bound
    await s.orch.refresh_usage()  # the ask switch's reply
    ended = (await s.until(lambda e: isinstance(e, TurnEnded), timeout=5))[-1]
    assert (ended.status, ended.error) == ("failed", PLAN_NOT_SETTLED)
    assert len(_wrote(s, "turn/start")) == 1
    await s.close()


# --- an open given up on that Codex then took (sol P2) --------------------------------------------------------------


async def test_a_resume_answered_after_its_switch_was_given_up_on_is_left_again(
        tmp_path: Path, short_holds: None) -> None:
    """Composed: `picker`'s start-up with F; `thread/read` (from `resume_steer`); S's `thread/resume` answered only
    after the switch's bound, with its lines; the unsubscribe of S (written here)."""
    pk = Picker()
    resume = copy.deepcopy(pk.resume)
    s = Session(tmp_path, pk.base + _read_piece(str(tmp_path)) + resume[:1] + [{"dir": "sleep", "s": 1.6}]
                + resume[1:] + [{"dir": "out", "msg": {"id": 951, "method": UNSUBSCRIBE, "params": {}}}])
    await s.ready()
    await s.orch.open_session(SAVED)
    got = await s.until(lambda e: isinstance(e, CallFailed), timeout=5)
    assert got[-1] == CallFailed("open_session", SWITCH_UNANSWERED)
    await until(lambda: bool(_wrote(s, UNSUBSCRIBE)), timeout=5)
    assert [m["params"] for m in _wrote(s, UNSUBSCRIBE)] == [{"threadId": SAVED}]
    await s.close()


# --- a known sub-agent's line during /clear (sol P2) ----------------------------------------------------------------


async def test_a_known_sub_agents_turn_started_during_clear_is_read_at_once_whatever_comes_before_it(
        tmp_path: Path) -> None:
    """Composed: `_two_early` (alpha and beta run and finish); then `switch`'s `thread/start` of B; before its reply,
    300 status lines of a thread abc does not know (made up), then alpha's recorded `turn/started` with a turn id of
    its own (made up); then B's reply and lines. Alpha runs again, so the switch is refused."""
    steps = _two_early()
    run = copy.deepcopy(steps[_where(steps, "turn/started", FIRST)])
    run["msg"]["params"]["turn"]["id"] = "00000000-0000-7000-8000-000000000099"
    noise = [{"dir": "in", "msg": {"method": "thread/status/changed", "params": {
        "threadId": "00000000-0000-7000-8000-000000000097", "status": {"type": "idle"}}}} for _ in range(300)]
    fresh = copy.deepcopy(Switch().fresh)
    s = Session(tmp_path, steps + fresh[:1] + noise + [run] + fresh[1:])
    await s.ready()
    await s.orch.send("go")
    await s.until(lambda e: isinstance(e, TurnEnded), timeout=30)
    await until(lambda: all(not c.running for c in s.orch._children.children.values()), timeout=30)
    await s.orch.new_session()
    await s.until(lambda e: isinstance(e, TaskUpdated) and e.task_id == FIRST and e.state == "progress", timeout=10)
    got = await s.until(lambda e: isinstance(e, (CallFailed, SessionReady)), timeout=10)
    assert isinstance(got[-1], CallFailed) and got[-1].call == "new_session"
    await s.close()


# --- one bound for a switch in plan (Fable 1) -----------------------------------------------------------------------


async def test_a_clear_in_plan_whose_plan_update_is_unanswered_says_so_when_the_switchs_bound_passes_first(
        tmp_path: Path, short_holds: None) -> None:
    """Composed as `test_a_fresh_session_in_plan_whose_plan_update_is_never_answered_is_refused_and_the_window_is_free`
    (`plan_flow`'s start-up in plan; `switch`'s `thread/start` of B; B's plan update, never answered). The plan
    update's own timer is held back, as when the two bounds come due in one tick and the switch's runs first: the
    line still names plan mode."""
    plan = _steps_plan()
    s = Session(tmp_path, plan + Switch().fresh + [{"dir": "out", "msg": {"id": 931, "method": "thread/settings/update",
                                                                         "params": {}}}])
    await s.ready(mode="plan")
    await s.orch.new_session()
    holds = s.orch._holds
    await until(lambda: bool(holds.keys(SETUP)), timeout=5)
    for key in holds.keys(SETUP):
        timer = holds._held[(SETUP, key)]
        assert timer is not None
        timer.cancel()  # held back
    got = await s.until(lambda e: isinstance(e, CallFailed), timeout=5)
    assert got[-1] == CallFailed("new_session", SWITCH_PLAN_UNANSWERED)
    await s.close()


def _steps_plan() -> list[dict[str, Any]]:
    from test_chat_codex import SETTINGS, _steps
    plan = _steps("plan_flow")
    return _cut(plan, 0, _nth(plan, SETTINGS, 0, "out") + 2)


# --- a write Codex does not take: one fixed line with the next step (Fable 3) ---------------------------------------


async def test_a_mode_switch_the_pipe_does_not_take_is_refused_with_the_whole_line(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Composed: `switch`'s start-up on A, then the stand-in reads on. The switch's drain fails (made here)."""
    s = Session(tmp_path, _startup(Switch().start) + [_update(901)])
    await s.ready()
    peer = s.orch._peer
    assert peer is not None

    async def broken() -> None:
        raise RpcClosed("Codex is not running.")

    monkeypatch.setattr(peer, "_drain", broken)
    await s.orch.set_mode("ask")
    got = await s.until(lambda e: isinstance(e, CallFailed), timeout=5)
    assert got[-1] == CallFailed("set_mode", f"Codex did not switch the mode to ask: {WRITE_LOST}")
    assert WRITE_LOST == "Codex stopped reading its input. Quit abc and reopen the session with --resume."
    assert NOT_SENT_WRITE == f"Not sent: {WRITE_LOST}"
    await s.close()


async def test_a_queued_mode_switch_that_cannot_be_written_is_refused_with_the_whole_line(
        tmp_path: Path, short_holds: None) -> None:
    """Composed: `switch`'s start-up on A; a switch to ask, read and never answered; then the stand-in hangs.
    Codex's input is closed; the switch to workspace queued behind ask is written once ask is given up on, and that
    write fails."""
    s = Session(tmp_path, _startup(Switch().start) + [_update(901), {"dir": "hang"}])
    await s.ready()
    await s.orch.set_mode("ask")
    await s.orch.set_mode("workspace")
    assert s.orch._peer is not None and s.orch._peer._proc is not None
    s.orch._peer._proc.stdin.close()
    await s.until(lambda e: isinstance(e, CallFailed) and e.message.endswith("--resume."), timeout=5)
    assert [e for e in s.events if isinstance(e, CallFailed)] == [
        CallFailed("set_mode", MODE_UNCONFIRMED.format(mode="ask", now="workspace")),
        CallFailed("set_mode", f"Codex did not switch the mode to workspace: {WRITE_LOST}")]
    await s.close()


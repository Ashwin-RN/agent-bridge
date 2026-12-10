"""Codex's own sub-agents, review findings of 66a30f6 (sol 3 to 5) and two gaps: a run whose `turn/started` never
comes, a reopened sub-agent's row whose wait for its work passes its bound, x pressed while an input that later fails
is open, a deferred stop whose input never ends, and a sub-agent's `turn/started` that comes while /clear waits and is
refused.

Every test plays a variant of a recording of Codex 0.172.0 (`child`, `child_two`, and NVIDIA's `kids_more`,
`kids_reopen`, `kids_stop`) through `tests/rpc_standin.py` and the real adapter; none starts the real CLI. Each
variant is composed in memory, its test says how, and none is an order Codex was seen to play.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest
from test_chat_codex import THREAD, Session, _error_reply, _steps, until
from test_chat_codex_children import FIRST, _msg, _tasks, _thread, _two_early, _where
from test_chat_codex_children_holds import _gate
from test_chat_codex_sessions import Switch
from test_chat_nvidia import NvSession
from test_chat_nvidia import THREAD as NV_THREAD
from test_chat_nvidia import _steps as _nv_steps
from test_chat_nvidia_children import FIRST as NV_FIRST
from test_chat_nvidia_children import FIRST_TURN as NV_FIRST_TURN
from test_chat_nvidia_children import MAIN_TURN, _moved, _tool
from test_chat_nvidia_children import _where as _nv_where
from test_chat_nvidia_children_holds import _failed
from test_chat_nvidia_children_holds import _gate as _nv_gate
from test_chat_nvidia_children_inputs import _input_b, _saved_given_work_never_started
from test_chat_nvidia_children_late import LATER, SAVED, _asked, _later_turn, _stopped_main

from agent_bridge.chat import codex as codex_adapter
from agent_bridge.chat.codex_children import RUN_NOT_STARTED, STOP_UNDECIDED, WORK_NOT_TAKEN
from agent_bridge.chat.contract import CallFailed, Notice, SessionHistory, TaskUpdated, TurnEnded


@pytest.fixture
def short_holds(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every wait for Codex is bounded at 1 s instead of 30 s."""
    monkeypatch.setattr(codex_adapter, "HOLD_SECONDS", 1.0, raising=False)


def _sent(s: Any, method: str) -> list[Any]:
    return [m.get("params") for d, m in s.wire if d == "out" and m.get("method") == method]


# --- a run whose turn/started never comes (66a30f6 sol 3) -----------------------------------------------------------


def _child_without_its_run(*, then: list[dict[str, Any]] = ()) -> list[dict[str, Any]]:
    """`child` with every line of the sub-agent's own thread cut, and the main thread's tool call that waits for it:
    the item opens its row, and its `turn/started` never comes. The main turn ends as recorded; then `then`."""
    rec = _steps("child")
    spawned = _where(rec, "item/completed", THREAD, n=1)  # the subAgentActivity that starts it
    end = _where(rec, "turn/completed", THREAD)
    tail = [st for st in rec[spawned + 1: end + 1] if _thread(st) in (THREAD, None)
            and _msg(st).get("params", {}).get("item", {}).get("type") != "collabAgentToolCall"]
    return copy.deepcopy(rec[: spawned + 1] + tail) + list(then)


async def test_a_sub_agent_whose_run_never_starts_ends_its_row_after_the_bound(
        tmp_path: Path, short_holds: None) -> None:
    s = Session(tmp_path, _child_without_its_run())
    await s.ready()
    await s.turn("go")
    child = s.orch._children.children[FIRST]
    assert [t.state for t in _tasks(s.events, FIRST)] == ["started"] and child.codex_turn is None
    await s.until(lambda e: isinstance(e, TaskUpdated) and e.task_id == FIRST and e.state != "started", timeout=5)
    last = _tasks(s.events, FIRST)[-1]
    assert (last.state, last.detail) == ("failed", RUN_NOT_STARTED)
    assert not child.running
    await s.close()


async def test_x_on_a_sub_agent_whose_run_never_started_is_carried_to_the_run_that_starts_late(
        tmp_path: Path, short_holds: None) -> None:
    """As above, then a gate and the sub-agent's `turn/started` as recorded, late; abc's interrupt of it (written
    here, matched by method). x pressed while its row waits for its turn id ends the row `stopped` at the bound, and
    the run that starts after it is stopped as it starts."""
    rec = _steps("child")
    late = copy.deepcopy(rec[_where(rec, "turn/started", FIRST)])
    interrupt = {"dir": "out", "msg": {"id": 9502, "method": "turn/interrupt", "params": {}}}
    s = Session(tmp_path, _child_without_its_run(then=_gate(9501) + [late, interrupt]))
    await s.ready()
    await s.turn("go")
    await s.orch.stop_task(FIRST)  # x: no turn id to stop yet
    assert not _sent(s, "turn/interrupt")
    await s.until(lambda e: isinstance(e, TaskUpdated) and e.task_id == FIRST and e.state != "started", timeout=5)
    assert _tasks(s.events, FIRST)[-1].state == "stopped"
    await s.orch.refresh_usage()  # the run starts after all
    turn_id = late["msg"]["params"]["turn"]["id"]
    await until(lambda: bool(_sent(s, "turn/interrupt")))
    assert _sent(s, "turn/interrupt") == [{"threadId": FIRST, "turnId": turn_id}]
    await s.close()


# --- a reopened sub-agent's row whose work never starts (66a30f6 sol 4, second half) -------------------------------


async def test_a_reopened_sub_agents_waiting_row_ends_when_its_wait_passes_the_bound(
        tmp_path: Path, short_holds: None) -> None:
    """`_saved_given_work_never_started`: its row opens `started` when the work is given; past the bound it ends
    `failed` with a line, so it does not look running for good."""
    s = NvSession(tmp_path, _saved_given_work_never_started())
    await s.start(resume=NV_THREAD)
    await s.until(lambda e: isinstance(e, SessionHistory))
    await s.turn("again")
    assert [t.state for t in _tasks(s.events, SAVED)] == ["started"]
    await s.until(lambda e: isinstance(e, TaskUpdated) and e.task_id == SAVED and e.state != "started", timeout=5)
    last = _tasks(s.events, SAVED)[-1]
    assert (last.state, last.detail) == ("failed", WORK_NOT_TAKEN)
    await s.close()


async def test_x_on_a_reopened_sub_agents_waiting_row_ends_it_stopped_at_the_bound(
        tmp_path: Path, short_holds: None) -> None:
    s = NvSession(tmp_path, _saved_given_work_never_started())
    await s.start(resume=NV_THREAD)
    await s.until(lambda e: isinstance(e, SessionHistory))
    await s.turn("again")
    await s.orch.stop_task(SAVED)  # x: its run has not started
    await s.until(lambda e: isinstance(e, TaskUpdated) and e.task_id == SAVED and e.state != "started", timeout=5)
    assert _tasks(s.events, SAVED)[-1].state == "stopped"
    await s.close()


# --- x while an input that later fails is open (66a30f6 sol 5) -------------------------------------------------------


def _x_between_inputs() -> list[dict[str, Any]]:
    """`kids_more` up to input A's `item/completed` (its idle sub-agent given a second task), a gate, input B's
    `item/started`, a gate, input B's `item/completed` failed, and the main turn's end; then the sub-agent's second
    `turn/started` as recorded, the interrupt of its turn with `kids_stop`'s reply, and its interrupted end as
    `kids_stop` recorded it, given the second run's turn id."""
    more, stop = _nv_steps("kids_more"), _nv_steps("kids_stop")
    a_done = _tool(more, "item/completed", "sendInput")
    b_started, b_done = _input_b(more)
    second = more[_nv_where(more, "turn/started", NV_FIRST, n=1)]
    second_turn = second["msg"]["params"]["turn"]["id"]
    interrupt = _asked(stop, _nv_where(stop, "turn/interrupt", NV_FIRST, direction="out"), 9403)
    end = _moved(copy.deepcopy([stop[_nv_where(stop, "turn/completed", NV_FIRST)]]), NV_FIRST_TURN, second_turn)
    return (copy.deepcopy(more[: a_done + 1]) + _nv_gate(9401) + [b_started] + _nv_gate(9402) + [_failed(b_done)]
            + copy.deepcopy([more[_nv_where(more, "turn/completed", NV_THREAD)], second]) + interrupt + end)


async def test_x_pressed_while_a_later_input_is_open_holds_when_that_input_fails(tmp_path: Path) -> None:
    steps = _x_between_inputs()
    second_turn = [st for st in steps if _msg(st).get("method") == "turn/started"
                   and _thread(st) == NV_FIRST][-1]["msg"]["params"]["turn"]["id"]  # its second run's
    s = NvSession(tmp_path, steps)
    await s.ready()
    await s.orch.send("go")
    await until(lambda: any(d == "in" and m.get("method") == "item/completed"
                            and m["params"].get("item", {}).get("tool") == "sendInput" for d, m in s.wire))
    await s.orch.refresh_usage()  # input B starts
    await until(lambda: any(d == "in" and m.get("params", {}).get("item", {}).get("id") == "call-input-b"
                            for d, m in s.wire))
    await s.orch.stop_task(NV_FIRST)  # x while it waits for its run, input B open
    await s.orch.refresh_usage()  # input B fails, the main turn ends, its run starts
    await s.until(lambda e: isinstance(e, TaskUpdated) and e.task_id == NV_FIRST and e.state == "stopped",
                  timeout=10)
    assert {"threadId": NV_FIRST, "turnId": second_turn} in _sent(s, "turn/interrupt")
    await s.close()


# --- a deferred stop whose input never ends (gap a) -----------------------------------------------------------------


def _input_never_ending_after_stop() -> list[dict[str, Any]]:
    """`kids_more` up to its sub-agent's first `turn/started` and abc's `thread/read` of it; the main turn's end (the
    sub-agent outlives it); a later abc turn (Codex turn `LATER`) in which `kids_more`'s `sendInput` names the running
    sub-agent, only its `item/started`; Stop of that later turn as `kids_stop` recorded it for its main turn. The
    `sendInput`'s `item/completed` never comes."""
    more, stop = _nv_steps("kids_more"), _nv_steps("kids_stop")
    start = _nv_where(more, "turn/started", NV_FIRST)
    read = _asked(more, _nv_where(more, "thread/read", direction="out"), 9271)
    started = more[_tool(more, "item/started", "sendInput")]
    return (copy.deepcopy(more[: start + 1]) + read + copy.deepcopy([more[_nv_where(more, "turn/completed",
                                                                                     NV_THREAD)]])
            + _later_turn(more, 9272) + _moved(copy.deepcopy([started]), MAIN_TURN, LATER)
            + _moved(_stopped_main(stop, 9273), MAIN_TURN, LATER))


async def test_a_stop_deferred_for_an_input_that_never_ends_says_so_after_the_bound(
        tmp_path: Path, short_holds: None) -> None:
    s = NvSession(tmp_path, _input_never_ending_after_stop())
    await s.ready()
    await s.turn("go")
    await s.orch.send("later")
    await until(lambda: any(d == "in" and m.get("method") == "item/started"
                            and m["params"].get("item", {}).get("tool") == "sendInput" for d, m in s.wire))
    await s.orch.interrupt()
    await s.until(lambda e: isinstance(e, TurnEnded))
    child = s.orch._children.children[NV_FIRST]
    assert child.stop_deferred and child.running
    got = await s.until(lambda e: isinstance(e, Notice) and e.text.endswith("Press x on its row to stop it."),
                        timeout=5)
    title = got[-1].text.split(" is not stopped:")[0]
    assert got[-1] == Notice(STOP_UNDECIDED.format(title=title))
    assert _sent(s, "turn/interrupt") == [{"threadId": NV_THREAD, "turnId": LATER}]  # the sub-agent's was not sent
    await s.close()


# --- a sub-agent's turn/started while /clear waits, then refused (gap b) ---------------------------------------------


def _child_wakes_during_a_refused_clear() -> list[dict[str, Any]]:
    """`_two_early` (alpha and beta run and finish in one turn); then `switch`'s `thread/start` of B, refused (the
    error written here); before the refusal, alpha's recorded `turn/started` given a turn id of its own (made up):
    it runs again while the switch waits for its thread."""
    steps = _two_early()
    run = copy.deepcopy(steps[_where(steps, "turn/started", FIRST)])
    run["msg"]["params"]["turn"]["id"] = "00000000-0000-7000-8000-000000000099"
    refused = _error_reply(Switch().fresh, "not now")
    return steps + refused[:1] + [run] + refused[1:]


async def test_a_sub_agents_turn_started_while_a_clear_waits_is_kept_when_the_clear_is_refused(
        tmp_path: Path) -> None:
    s = Session(tmp_path, _child_wakes_during_a_refused_clear())
    await s.ready()
    await s.orch.send("go")
    await s.until(lambda e: isinstance(e, TurnEnded), timeout=30)
    await until(lambda: all(not c.running for c in s.orch._children.children.values()), timeout=30)
    await s.orch.new_session()
    got = await s.until(lambda e: isinstance(e, CallFailed), timeout=5)
    assert got[-1].call == "new_session"
    await s.until(lambda e: isinstance(e, TaskUpdated) and e.task_id == FIRST and e.state == "progress", timeout=5)
    assert s.orch._children.children[FIRST].running
    await s.close()

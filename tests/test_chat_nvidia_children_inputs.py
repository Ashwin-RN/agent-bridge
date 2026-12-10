"""abc's NVIDIA route: Codex's own sub-agents named with `collabAgentToolCall` items, when work is given to one and
the item that gives it fails or its run does not start, when a spawn its stopped turn left unconfirmed is confirmed
late, and a spawn that failed.

Every test plays a variant of a recording of `tests/fixtures/chat/nvidia/` through `tests/rpc_standin.py` and the
real adapter; none starts the real CLI or calls NVIDIA. Each variant is composed in memory, its test says how, and
none is an order Codex was seen to play. No recording has a failed `sendInput` or `spawnAgent`: their status `failed`
is written here.
"""

from __future__ import annotations

import asyncio
import copy
from pathlib import Path
from typing import Any

import pytest
from test_chat_codex import MARK, _marked, _of, until
from test_chat_nvidia import MODEL, THREAD, NvSession, _steps
from test_chat_nvidia_children import (
    ALPHA,
    FIRST,
    FIRST_TURN,
    MAIN_TURN,
    SECOND_TURN,
    _moved,
    _notices,
    _tasks,
    _thread,
    _tool,
    _where,
)
from test_chat_nvidia_children_holds import OTHER, _failed, _gate, _spawn_failed, _switches_refused
from test_chat_nvidia_children_late import (
    LATER,
    SAVED,
    _asked,
    _history_reply,
    _later_turn,
    _native_items,
    _reopened_and_given_work,
    _seen,
    _stopped_main,
)

from agent_bridge.chat import codex as codex_adapter
from agent_bridge.chat.codex import NOT_TOLD_NO_TURN, WORK_PENDING
from agent_bridge.chat.codex_children import WORK_NOT_STARTED, Saved
from agent_bridge.chat.codex_history import history_event, saved_sub_agents
from agent_bridge.chat.contract import CallFailed, Notice, SessionHistory, SessionReady, TaskUpdated, TurnEnded

SPAWNING = f'The sub-agent "{ALPHA}"'  # the title of `kids`' sub-agent before its nickname is known


@pytest.fixture
def short_holds(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every wait for a reply that holds a switch of session back is let go after 1 s, not 30."""
    monkeypatch.setattr(codex_adapter, "HOLD_SECONDS", 1.0, raising=False)


def _sent(s: NvSession, method: str) -> list[Any]:
    """The params of every `method` line abc wrote, read from the wire as it was written."""
    return [m.get("params") for d, m in s.wire if d == "out" and m.get("method") == method]


# --- a spawn its stopped turn left unconfirmed (finding 1) ----------------------------------------------------------


def _spawn_unconfirmed_at_stop() -> list[dict[str, Any]]:
    """`kids` up to the `spawnAgent`'s `item/started`, which names no thread yet; Stop as `kids_stop` recorded it for
    the main turn; a gate; then the `spawnAgent`'s `item/completed`, which names the sub-agent, its first
    `turn/started`, abc's `thread/read` of it and the interrupt of its turn with `kids`' and `kids_stop`'s replies,
    and its interrupted end as `kids_stop` recorded it."""
    kids, stop = _steps("kids"), _steps("kids_stop")
    read = _asked(kids, _where(kids, "thread/read", direction="out"), 9213)
    interrupt = _asked(stop, _where(stop, "turn/interrupt", FIRST, direction="out"), 9214)
    return (copy.deepcopy(kids[: _tool(kids, "item/started", "spawnAgent") + 1]) + _stopped_main(stop, 9211)
            + _gate(9401) + copy.deepcopy([kids[_tool(kids, "item/completed", "spawnAgent")],
                                           kids[_where(kids, "turn/started", FIRST)]])
            + [read[0], interrupt[0], read[1], interrupt[1]]
            + copy.deepcopy([stop[_where(stop, "turn/completed", FIRST)]]))


async def test_a_spawn_its_stopped_turn_left_unconfirmed_holds_a_switch_and_its_sub_agent_is_stopped(
        tmp_path: Path) -> None:
    s = NvSession(tmp_path, _spawn_unconfirmed_at_stop())
    await s.ready()
    await s.orch.send("go")
    await until(lambda: _seen(s, "item/started", "spawnAgent"))
    await s.orch.interrupt()
    ended = await s.until(lambda e: isinstance(e, TurnEnded))
    assert ended[-1].status == "interrupted"
    await _switches_refused(s, WORK_PENDING)  # a switch now would drop the item that names the sub-agent
    await s.orch.refresh_usage()  # the spawn is confirmed now: its sub-agent is the stopped turn's
    await s.until(lambda e: isinstance(e, TaskUpdated) and e.task_id == FIRST and e.state == "stopped")
    assert _sent(s, "turn/interrupt") == [{"threadId": THREAD, "turnId": MAIN_TURN},
                                          {"threadId": FIRST, "turnId": FIRST_TURN}]
    assert s.records("mismatch") == []
    await s.close()


def _spawn_never_confirmed() -> list[dict[str, Any]]:
    """`kids` up to the `spawnAgent`'s `item/started`, then Stop as `kids_stop` recorded it for the main turn; the
    `item/completed` never comes."""
    kids, stop = _steps("kids"), _steps("kids_stop")
    return copy.deepcopy(kids[: _tool(kids, "item/started", "spawnAgent") + 1]) + _stopped_main(stop, 9211)


async def test_a_spawn_never_confirmed_stops_holding_a_switch_after_the_bound_with_one_line(
        tmp_path: Path, short_holds: None) -> None:
    s = NvSession(tmp_path, _spawn_never_confirmed())
    await s.ready()
    await s.orch.send("go")
    await until(lambda: _seen(s, "item/started", "spawnAgent"))
    await s.orch.interrupt()
    await s.until(lambda e: isinstance(e, TurnEnded))
    await _switches_refused(s, WORK_PENDING)
    got = await s.until(lambda e: isinstance(e, Notice), timeout=5)
    assert got and got[-1] == Notice(WORK_NOT_STARTED.format(title=SPAWNING))
    await s.orch.new_session()  # no longer held back
    await until(lambda: len(_sent(s, "thread/start")) == 2)
    await s.close()


# --- a sendInput that failed gives its sub-agent back to the turn it was working for (finding 2) --------------------


def _failed_input_while_running() -> list[dict[str, Any]]:
    """`kids_more` up to its sub-agent's first `turn/started` and abc's `thread/read` of it; the main turn's end
    (the sub-agent outlives it); a later abc turn (`kids_more`'s `turn/start`, reply and `turn/started`, Codex turn
    `LATER`), in which `kids_more`'s `sendInput` names the running sub-agent and fails; Stop of that later turn as
    `kids_stop` recorded it for its main turn; then the rest of the sub-agent's first run as `kids_more` recorded
    it."""
    more, stop = _steps("kids_more"), _steps("kids_stop")
    start = _where(more, "turn/started", FIRST)
    read = _asked(more, _where(more, "thread/read", direction="out"), 9231)
    end = _where(more, "turn/completed", FIRST)
    rest = [st for st in more[start + 1: end + 1] if st["dir"] == "in" and _thread(st) == FIRST]
    given = [more[_tool(more, "item/started", "sendInput")], _failed(more[_tool(more, "item/completed", "sendInput")])]
    return (copy.deepcopy(more[: start + 1]) + read + copy.deepcopy([more[_where(more, "turn/completed", THREAD)]])
            + _later_turn(more, 9232) + _moved(copy.deepcopy(given), MAIN_TURN, LATER)
            + _moved(_stopped_main(stop, 9233), MAIN_TURN, LATER) + copy.deepcopy(rest))


async def test_stop_after_a_failed_input_leaves_the_sub_agent_running_for_the_turn_it_worked_for(
        tmp_path: Path) -> None:
    s = NvSession(tmp_path, _failed_input_while_running())
    await s.ready()
    await s.turn("go")
    await s.orch.send("later")
    await until(lambda: _seen(s, "item/completed", "sendInput"))
    await s.orch.interrupt()
    ended = await s.until(lambda e: isinstance(e, TurnEnded))
    assert ended[-1].status == "interrupted"
    await s.until(lambda e: isinstance(e, TaskUpdated) and e.task_id == FIRST and e.state == "finished")
    assert _sent(s, "turn/interrupt") == [{"threadId": THREAD, "turnId": LATER}]  # the sub-agent's own was not sent
    assert s.records("mismatch") == []
    await s.close()


# --- two inputs to one sub-agent before its run starts (finding 4) --------------------------------------------------


def _two_inputs_the_older_failing() -> list[dict[str, Any]]:
    """`kids_more` up to the `sendInput` that gives its idle sub-agent a second task, only its `item/started` (input
    A, of the first turn); the main turn's end; a later abc turn (Codex turn `LATER`) in which a copy of that
    `sendInput`, with an item id of its own, gives it more work and completes (input B); Stop of the later turn as
    `kids_stop` recorded it for its main turn; input A's `item/completed`, failed; a gate; then the sub-agent's
    second `turn/started`, and its interrupt, reply and interrupted end as `kids_stop` recorded them for its first
    sub-agent (turn id made the second run's)."""
    more, stop = _steps("kids_more"), _steps("kids_stop")
    a_started, a_done = _tool(more, "item/started", "sendInput"), _tool(more, "item/completed", "sendInput")
    given_b = copy.deepcopy([more[a_started], more[a_done]])
    for line in given_b:
        line["msg"]["params"]["item"]["id"] = "call-input-b"
    child = _where(stop, "turn/interrupt", FIRST, direction="out")
    child_stop = _asked(stop, child, 9243) + copy.deepcopy([stop[_where(stop, "turn/completed", FIRST)]])
    return (copy.deepcopy(more[: a_started + 1] + [more[_where(more, "turn/completed", THREAD)]])
            + _later_turn(more, 9241) + _moved(given_b, MAIN_TURN, LATER)
            + _moved(_stopped_main(stop, 9242), MAIN_TURN, LATER) + [_failed(more[a_done])] + _gate(9401)
            + copy.deepcopy([more[_where(more, "turn/started", FIRST, n=1)]])
            + _moved(child_stop, FIRST_TURN, SECOND_TURN))


def _failed_seen(s: NvSession) -> bool:
    return any(d == "in" and m.get("method") == "item/completed" and isinstance(m.get("params"), dict)
               and m["params"].get("item", {}).get("status") == "failed" for d, m in s.wire)


async def test_an_older_input_that_fails_leaves_the_wait_and_the_stop_of_a_newer_one(tmp_path: Path) -> None:
    s = NvSession(tmp_path, _two_inputs_the_older_failing())
    await s.ready()
    await s.turn("go")
    await s.orch.send("later")
    await until(lambda: _seen(s, "item/completed", "sendInput"))
    await s.orch.interrupt()  # the later turn, whose input B is still to start: its stop is held for that run
    await s.until(lambda e: isinstance(e, TurnEnded))
    await until(lambda: _failed_seen(s))  # input A failed
    await _switches_refused(s, WORK_PENDING)  # input B's work has still not started
    await s.orch.refresh_usage()  # its run starts, and is stopped
    await s.until(lambda e: isinstance(e, TaskUpdated) and e.task_id == FIRST and e.state == "stopped")
    assert _sent(s, "turn/interrupt") == [{"threadId": THREAD, "turnId": LATER},
                                          {"threadId": FIRST, "turnId": SECOND_TURN}]
    assert s.records("mismatch") == []
    await s.close()


# --- a saved sub-agent given work waits for its run (finding 3) -----------------------------------------------------


def _saved_given_work_never_started() -> list[dict[str, Any]]:
    """`_reopened_and_given_work` (`kids_reopen`, then a turn whose `sendInput` names the sub-agent its saved turn
    spawned) with the sub-agent's run cut: its `turn/started` never comes; then the main turn's end."""
    steps = _reopened_and_given_work()
    given = _tool(steps, "item/completed", "sendInput")
    return steps[: given + 1] + [steps[_where(steps, "turn/completed", THREAD, n=-1)]]


async def test_a_saved_sub_agent_given_work_waits_for_its_run_within_the_bound(
        tmp_path: Path, short_holds: None) -> None:
    s = NvSession(tmp_path, _saved_given_work_never_started())
    await s.start(resume=THREAD)
    await s.until(lambda e: isinstance(e, SessionHistory))
    await s.turn("again")
    assert [t.state for t in _tasks(s.events, SAVED)] == ["started"]  # its row, as soon as the work is given
    await _switches_refused(s, WORK_PENDING)  # not "running" for good
    got = await s.until(lambda e: isinstance(e, Notice), timeout=5)
    assert got and got[-1] == Notice(WORK_NOT_STARTED.format(title=SPAWNING))
    await s.orch.new_session()  # no longer held back
    await until(lambda: len(_sent(s, "thread/start")) == 1)
    await s.close()


def _saved_given_work_then_stopped() -> list[dict[str, Any]]:
    """`kids_reopen`, a later turn (Codex turn `LATER`) whose `sendInput` names the sub-agent its saved turn
    spawned, the main turn's end and a gate; then the sub-agent's second `turn/started` as `kids_more` recorded it,
    abc's `thread/read` of it and the interrupt of its turn with `kids_more`'s and `kids_stop`'s replies, and its
    interrupted end as `kids_stop` recorded it for its first sub-agent. `kids_more`'s sub-agent is made `SAVED`."""
    reopen, more, stop = _steps("kids_reopen"), _steps("kids_more"), _steps("kids_stop")
    given = copy.deepcopy([more[_tool(more, "item/started", "sendInput")], more[_tool(more, "item/completed",
                                                                                      "sendInput")]])
    read = _asked(more, _where(more, "thread/read", direction="out"), 9222)
    interrupt = _asked(stop, _where(stop, "turn/interrupt", FIRST, direction="out"), 9223)
    end = _moved(copy.deepcopy([stop[_where(stop, "turn/completed", FIRST)]]), FIRST_TURN, SECOND_TURN)
    run = copy.deepcopy([more[_where(more, "turn/started", FIRST, n=1)]]) + [read[0], interrupt[0], read[1],
                                                                              interrupt[1]] + end
    main_end = _moved(copy.deepcopy([more[_where(more, "turn/completed", THREAD)]]), MAIN_TURN, LATER)
    return (copy.deepcopy(reopen) + _later_turn(more, 9221)
            + _moved(_moved(given, MAIN_TURN, LATER) + main_end + _gate(9401) + run, FIRST, SAVED))


async def test_x_on_a_saved_sub_agent_whose_run_has_not_started_stops_that_run_as_it_starts(tmp_path: Path) -> None:
    s = NvSession(tmp_path, _saved_given_work_then_stopped())
    await s.start(resume=THREAD)
    await s.until(lambda e: isinstance(e, SessionHistory))
    await s.turn("again")
    await s.orch.stop_task(SAVED)  # x on its row: its run has not started
    await s.orch.refresh_usage()  # it starts now
    got = await s.until(lambda e: isinstance(e, Notice))
    assert _sent(s, "turn/interrupt") == [{"threadId": SAVED, "turnId": SECOND_TURN}]
    assert [t.state for t in _tasks(s.events, SAVED)][-1] == "stopped"
    name = _tasks(s.events, SAVED)[-1].name
    assert got[-1] == Notice(NOT_TOLD_NO_TURN.format(title=f"{name} ({ALPHA})" if name else f'the sub-agent "{ALPHA}"'))
    assert s.records("mismatch") == []
    await s.close()


# --- a spawn that failed, live and in a history (finding 7) ---------------------------------------------------------


async def test_a_spawn_that_failed_shows_no_step_line_live_or_in_a_reopened_history(tmp_path: Path) -> None:
    s = NvSession(tmp_path, _spawn_failed())
    await s.ready()
    await s.turn("go")
    assert not [n for n in _notices(s.events) if n.startswith("Started a sub-agent")]
    await s.close()

    page = _history_reply()  # `kids_reopen`'s page: its saved turn spawned `SAVED`
    shown = history_event(page)
    assert shown is not None and _spawn_lines(shown) == [f"Started a sub-agent: {ALPHA} ({MODEL})"]
    assert list(saved_sub_agents(page)) == [SAVED]
    failed = copy.deepcopy(page)
    for turn in failed["data"]:
        for item in turn["items"]:
            if item.get("tool") == "spawnAgent":
                item["status"] = "failed"  # its thread left in `receiverThreadIds`
    shown = history_event(failed)
    assert shown is not None and _spawn_lines(shown) == []
    assert saved_sub_agents(failed) == {}


def _spawn_lines(history: SessionHistory) -> list[str]:
    return [e.text for turn in history.turns for e in turn.entries
            if getattr(e, "kind", None) == "notice" and (e.text or "").startswith("Started a sub-agent")]


def test_a_saved_sub_agent_named_by_both_shapes_keeps_the_model_either_names_whichever_comes_first() -> None:
    """`kids_reopen`'s history page with `_native_items`' `subAgentActivity` for its saved sub-agent, its model made
    null, put after the `spawnAgent` that started it, and before it."""
    page = _history_reply()
    native = copy.deepcopy(_native_items(SAVED)[1]["msg"]["params"]["item"])
    native["model"] = None
    want = Saved("/root/first", "first", MODEL, False, True)
    for after in (True, False):
        both = copy.deepcopy(page)
        for turn in both["data"]:
            items = turn["items"]
            spawn = next((i for i, it in enumerate(items) if it.get("tool") == "spawnAgent"), None)
            if spawn is not None:
                items.insert(spawn + 1 if after else spawn, copy.deepcopy(native))
        assert saved_sub_agents(both) == {SAVED: want}, after


async def test_a_sub_agent_a_native_item_names_first_with_no_model_takes_the_spawn_s_model(tmp_path: Path) -> None:
    """`kids` with `_native_items` for its sub-agent, their model made null, put just before the `spawnAgent`'s
    `item/completed`: the row shows the model the `spawnAgent` names."""
    rec = _steps("kids")
    native = _native_items(FIRST)
    for line in native:
        line["msg"]["params"]["item"]["model"] = None
    at = _tool(rec, "item/completed", "spawnAgent")
    s = NvSession(tmp_path, copy.deepcopy(rec[:at]) + native + copy.deepcopy(rec[at:]))
    await s.ready()
    await s.turn("go")
    tasks = _tasks(s.events, FIRST)
    assert tasks[0].model is None and tasks[-1].model == MODEL
    assert s.records("mismatch") == []
    await s.close()


# --- more than one input waiting, and x held across a later input (findings 3 and 4) --------------------------------

LATE_TAIL = WORK_NOT_STARTED.split("}", 1)[1]  # the words of the line past the bound, after the title


def _late_lines(s: NvSession) -> list[str]:
    return [e.text for e in s.events if isinstance(e, Notice) and e.text.endswith(LATE_TAIL)]


def _input_b(more: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A copy of `kids_more`'s `sendInput` (its two lines) with an item id of its own: input B."""
    given = copy.deepcopy([more[_tool(more, "item/started", "sendInput")], more[_tool(more, "item/completed",
                                                                                      "sendInput")]])
    for line in given:
        line["msg"]["params"]["item"]["id"] = "call-input-b"
    return given


def _two_inputs_never_started() -> list[dict[str, Any]]:
    """`kids_more` up to the `sendInput` that gives its idle sub-agent a second task (input A), input B, and the
    main turn's end; the sub-agent's run never starts."""
    more = _steps("kids_more")
    a_done = _tool(more, "item/completed", "sendInput")
    return (copy.deepcopy(more[: a_done + 1]) + _input_b(more)
            + copy.deepcopy([more[_where(more, "turn/completed", THREAD)]]))


async def test_two_inputs_whose_run_never_starts_say_one_line_past_the_bound(
        tmp_path: Path, short_holds: None) -> None:
    s = NvSession(tmp_path, _two_inputs_never_started())
    await s.ready()
    await s.turn("go")
    await _switches_refused(s, WORK_PENDING)
    await s.until(lambda e: isinstance(e, Notice) and e.text.endswith(LATE_TAIL), timeout=5)
    await s.until(lambda e: False, timeout=1.5)  # every event until past each input's bound
    assert len(_late_lines(s)) == 1
    await s.orch.new_session()
    await until(lambda: len(_sent(s, "thread/start")) == 2)
    await s.close()


def _a_later_input_failing() -> list[dict[str, Any]]:
    """`kids_more` up to input A's `item/completed`, a gate, input B's `item/started`, a gate, input B's
    `item/completed`, failed, and the main turn's end; the sub-agent's run never starts."""
    more = _steps("kids_more")
    a_done = _tool(more, "item/completed", "sendInput")
    b_started, b_done = _input_b(more)
    return (copy.deepcopy(more[: a_done + 1]) + _gate(9401) + [b_started] + _gate(9402) + [_failed(b_done)]
            + copy.deepcopy([more[_where(more, "turn/completed", THREAD)]]))


async def test_a_later_input_that_fails_leaves_the_wait_and_the_line_of_an_earlier_one(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Bound 2 s: input A at 0 s, input B at 1 s, input B fails at 2.5 s, when A alone has had its 2 s."""
    monkeypatch.setattr(codex_adapter, "HOLD_SECONDS", 2.0, raising=False)
    s = NvSession(tmp_path, _a_later_input_failing())
    await s.ready()
    await s.orch.send("go")
    await until(lambda: _seen(s, "item/completed", "sendInput"))  # input A
    await asyncio.sleep(1.0)
    await s.orch.refresh_usage()  # input B starts
    await until(lambda: any(d == "in" and m.get("params", {}).get("item", {}).get("id") == "call-input-b"
                            for d, m in s.wire))
    await asyncio.sleep(1.5)
    await s.orch.refresh_usage()  # input B fails
    await s.until(lambda e: isinstance(e, TurnEnded))
    await _switches_refused(s, WORK_PENDING)  # input A's work has still not started
    await s.until(lambda e: isinstance(e, Notice) and e.text.endswith(LATE_TAIL), timeout=5)
    await s.until(lambda e: False, timeout=1.0)  # every event for a second more
    assert len(_late_lines(s)) == 1
    await s.close()


def _x_then_given_more() -> list[dict[str, Any]]:
    """`_saved_given_work_then_stopped` with a gate after its `sendInput`, then input B (in the same turn) before
    the main turn's end: x is pressed at the gate, so input B comes after it."""
    steps = _saved_given_work_then_stopped()
    given = _tool(steps, "item/completed", "sendInput")
    more = _moved(_moved(_input_b(_steps("kids_more")), MAIN_TURN, LATER), FIRST, SAVED)
    return steps[: given + 1] + _gate(9402) + more + steps[given + 1:]


async def test_x_on_a_sub_agent_whose_run_has_not_started_holds_when_its_turn_gives_it_more_work(
        tmp_path: Path) -> None:
    s = NvSession(tmp_path, _x_then_given_more())
    await s.start(resume=THREAD)
    await s.until(lambda e: isinstance(e, SessionHistory))
    await s.orch.send("again")
    await s.until(lambda e: isinstance(e, TaskUpdated) and e.task_id == SAVED)
    await s.orch.stop_task(SAVED)  # x on its row, in the turn: its run has not started
    await s.orch.refresh_usage()  # input B, then the main turn's end
    await s.until(lambda e: isinstance(e, TurnEnded))
    await s.orch.refresh_usage()  # its run starts
    got = await s.until(lambda e: isinstance(e, Notice))
    assert _sent(s, "turn/interrupt") == [{"threadId": SAVED, "turnId": SECOND_TURN}]
    assert [t.state for t in _tasks(s.events, SAVED)][-1] == "stopped"
    name = _tasks(s.events, SAVED)[-1].name
    # No turn is open when its run ends: nothing is sent (`NOT_TOLD_NO_TURN` is said before the turn is compared).
    assert got[-1] == Notice(NOT_TOLD_NO_TURN.format(title=f"{name} ({ALPHA})" if name else f'the sub-agent "{ALPHA}"'))
    assert s.records("mismatch") == []
    await s.close()


# --- an input whose item ends after Stop (R2, 66a30f6 P1) -----------------------------------------------------------


def _input_ending_after_stop(*, fails: bool) -> list[dict[str, Any]]:
    """`kids_more` up to its sub-agent's first `turn/started` and abc's `thread/read` of it; the main turn's end (the
    sub-agent outlives it); a later abc turn (Codex turn `LATER`) in which `kids_more`'s `sendInput` names the running
    sub-agent, only its `item/started`; Stop of that later turn as `kids_stop` recorded it for its main turn; then the
    `sendInput`'s `item/completed`, failed or as recorded. Failed, the rest of the sub-agent's first run follows as
    `kids_more` recorded it; else the interrupt of the sub-agent's turn and its interrupted end as `kids_stop`
    recorded them for its first sub-agent."""
    more, stop = _steps("kids_more"), _steps("kids_stop")
    start = _where(more, "turn/started", FIRST)
    read = _asked(more, _where(more, "thread/read", direction="out"), 9271)
    started, done = more[_tool(more, "item/started", "sendInput")], more[_tool(more, "item/completed", "sendInput")]
    if fails:
        end = _where(more, "turn/completed", FIRST)
        after = copy.deepcopy([st for st in more[start + 1: end + 1] if st["dir"] == "in" and _thread(st) == FIRST])
    else:
        after = (_asked(stop, _where(stop, "turn/interrupt", FIRST, direction="out"), 9274)
                 + copy.deepcopy([stop[_where(stop, "turn/completed", FIRST)]]))
    return (copy.deepcopy(more[: start + 1]) + read + copy.deepcopy([more[_where(more, "turn/completed", THREAD)]])
            + _later_turn(more, 9272) + _moved(copy.deepcopy([started]), MAIN_TURN, LATER)
            + _moved(_stopped_main(stop, 9273), MAIN_TURN, LATER)
            + _moved([_failed(done) if fails else copy.deepcopy(done)], MAIN_TURN, LATER) + after)


async def _stop_the_later_turn_with_its_input_open(s: NvSession) -> None:
    await s.ready()
    await s.turn("go")
    await s.orch.send("later")
    await until(lambda: _seen(s, "item/started", "sendInput"))
    await s.orch.interrupt()
    ended = await s.until(lambda e: isinstance(e, TurnEnded))
    assert ended[-1].status == "interrupted"


async def test_stop_before_an_input_fails_does_not_stop_the_sub_agent_another_turn_owns(tmp_path: Path) -> None:
    """The ordering the existing test does not play: the later turn's interrupted end comes before its input's
    failure. The sub-agent works for the first turn, which was not stopped: nothing is sent to it."""
    s = NvSession(tmp_path, _input_ending_after_stop(fails=True))
    await _stop_the_later_turn_with_its_input_open(s)
    await s.until(lambda e: isinstance(e, TaskUpdated) and e.task_id == FIRST and e.state == "finished")
    assert _sent(s, "turn/interrupt") == [{"threadId": THREAD, "turnId": LATER}]  # the sub-agent's own was not sent
    assert s.records("mismatch") == []
    await s.close()


async def test_stop_before_an_input_succeeds_stops_the_sub_agent_once_the_input_has_ended(tmp_path: Path) -> None:
    """The later turn's interrupted end comes before its input's `item/completed`, which does not fail: the sub-agent
    is the stopped turn's from then, so its turn is interrupted then, and not before."""
    s = NvSession(tmp_path, _input_ending_after_stop(fails=False))
    await _stop_the_later_turn_with_its_input_open(s)
    await s.until(lambda e: isinstance(e, TaskUpdated) and e.task_id == FIRST and e.state == "stopped")
    assert _sent(s, "turn/interrupt") == [{"threadId": THREAD, "turnId": LATER},
                                          {"threadId": FIRST, "turnId": FIRST_TURN}]
    settled = next(i for i, (d, m) in enumerate(s.wire) if d == "in" and m.get("method") == "item/completed"
                   and m["params"].get("item", {}).get("tool") == "sendInput")
    child_stop = next(i for i, (d, m) in enumerate(s.wire) if d == "out" and m.get("method") == "turn/interrupt"
                      and m["params"]["threadId"] == FIRST)
    assert settled < child_stop
    assert s.records("mismatch") == []
    await s.close()


# --- work given to a saved sub-agent while its turn is stopped and a switch is asked for (R2, 66a30f6 P1) ----------


def _saved_input_open_at_stop(done: str | None) -> list[dict[str, Any]]:
    """`kids_reopen`; a later turn (Codex turn `LATER`) whose `sendInput` names the sub-agent its saved turn spawned,
    only its `item/started`; Stop of that turn as `kids_stop` recorded it for its main turn; then, with `done`, a
    gate and the `sendInput`'s `item/completed`, `failed` or as recorded, and a marker. `kids_more`'s sub-agent is
    made `SAVED`."""
    reopen, more, stop = _steps("kids_reopen"), _steps("kids_more"), _steps("kids_stop")
    started = more[_tool(more, "item/started", "sendInput")]
    completed = more[_tool(more, "item/completed", "sendInput")]
    steps = (copy.deepcopy(reopen) + _later_turn(more, 9281)
             + _moved(_moved(copy.deepcopy([started]), MAIN_TURN, LATER), FIRST, SAVED)
             + _moved(_stopped_main(stop, 9282), MAIN_TURN, LATER))
    if done is None:
        return steps
    line = _failed(completed) if done == "failed" else copy.deepcopy(completed)
    return steps + _gate(9401) + _moved(_moved([line], MAIN_TURN, LATER), FIRST, SAVED) + [MARK]


async def _reopened_and_stopped_with_the_input_open(s: NvSession) -> None:
    await s.start(resume=THREAD)
    await s.until(lambda e: isinstance(e, SessionHistory))
    await s.orch.send("again")
    await until(lambda: _seen(s, "item/started", "sendInput"))
    await s.orch.interrupt()
    ended = await s.until(lambda e: isinstance(e, TurnEnded))
    assert ended[-1].status == "interrupted"


async def test_work_given_to_a_saved_sub_agent_holds_a_switch_from_its_item_started(tmp_path: Path) -> None:
    """The stopped turn's interrupted end comes before its input's `item/completed`: a switch is refused from the
    input's first line, with no row yet; the row comes once the input ends, and the switch waits on for its run."""
    s = NvSession(tmp_path, _saved_input_open_at_stop("done"))
    await _reopened_and_stopped_with_the_input_open(s)
    await _switches_refused(s, WORK_PENDING)
    assert _tasks(s.events, SAVED) == []  # no row until the input ends
    await s.orch.refresh_usage()  # the input ends
    await s.until(_marked)
    assert [t.state for t in _tasks(s.events, SAVED)] == ["started"]
    await _switches_refused(s, WORK_PENDING)  # its run has not started
    await s.close()


async def test_work_given_to_a_saved_sub_agent_that_fails_after_stop_holds_no_switch_back(tmp_path: Path) -> None:
    s = NvSession(tmp_path, _saved_input_open_at_stop("failed"))
    await _reopened_and_stopped_with_the_input_open(s)
    await _switches_refused(s, WORK_PENDING)
    await s.orch.refresh_usage()  # the input fails
    await s.until(_marked)
    assert _tasks(s.events, SAVED) == []
    await s.orch.new_session()  # no longer held back
    await until(lambda: len(_sent(s, "thread/start")) == 1)
    await s.close()


async def test_work_given_to_a_saved_sub_agent_whose_input_never_ends_holds_a_switch_within_the_bound(
        tmp_path: Path, short_holds: None) -> None:
    s = NvSession(tmp_path, _saved_input_open_at_stop(None))
    await _reopened_and_stopped_with_the_input_open(s)
    await _switches_refused(s, WORK_PENDING)
    got = await s.until(lambda e: isinstance(e, Notice), timeout=5)
    assert got and got[-1] == Notice(WORK_NOT_STARTED.format(title=SPAWNING))
    assert _tasks(s.events, SAVED) == []
    await s.orch.new_session()  # no longer held back
    await until(lambda: len(_sent(s, "thread/start")) == 1)
    await s.close()


def _saved_input_during_a_switch() -> list[dict[str, Any]]:
    """`kids_reopen`; a later turn (Codex turn `LATER`) and Stop of it as `kids_stop` recorded it for its main turn;
    then `kids`' `thread/start` for the fresh session, its thread made `OTHER`, with the later turn's `sendInput`
    naming the sub-agent its saved turn spawned (only its `item/started`) read before the reply; a marker.
    `kids_more`'s sub-agent is made `SAVED`."""
    reopen, more, stop, kids = _steps("kids_reopen"), _steps("kids_more"), _steps("kids_stop"), _steps("kids")
    started = more[_tool(more, "item/started", "sendInput")]
    call, reply = _asked(kids, _where(kids, "thread/start", direction="out"), 9291)
    return (copy.deepcopy(reopen) + _later_turn(more, 9292) + _moved(_stopped_main(stop, 9293), MAIN_TURN, LATER)
            + [call] + _moved(_moved(copy.deepcopy([started]), MAIN_TURN, LATER), FIRST, SAVED)
            + _moved([reply], THREAD, OTHER) + [MARK])


async def test_a_switch_whose_old_session_gets_sub_agent_work_before_it_is_done_is_refused(tmp_path: Path) -> None:
    """/clear passes its checks, and work for a saved sub-agent of the session it leaves comes before Codex has
    started the fresh one: the switch is refused with the line a switch asked for then gets, the fresh thread is
    left, and the window stays in its session."""
    s = NvSession(tmp_path, _saved_input_during_a_switch())
    await s.start(resume=THREAD)
    await s.until(lambda e: isinstance(e, SessionHistory))
    await s.orch.send("again")
    await until(lambda: any(d == "in" and m.get("method") == "turn/started" for d, m in s.wire))
    await s.orch.interrupt()
    ended = await s.until(lambda e: isinstance(e, TurnEnded))
    assert ended[-1].status == "interrupted"
    seen = len(s.events)
    await s.orch.new_session()
    await s.until(_marked)
    after = s.events[seen:]
    assert _of(after, CallFailed) == [CallFailed("new_session", WORK_PENDING)]
    assert not _of(after, SessionReady)
    assert _sent(s, "thread/unsubscribe") == [{"threadId": OTHER}]
    assert s.records("mismatch") == []
    await s.close()


def _own_input_open_at_stop() -> list[dict[str, Any]]:
    """`kids_more` up to its sub-agent's first `turn/started` and abc's `thread/read` of it, the main turn still
    running; in that turn `kids_more`'s `sendInput` names the running sub-agent, only its `item/started`; Stop of the
    main turn as `kids_stop` recorded it, then the interrupt of the sub-agent's turn and its interrupted end as
    `kids_stop` recorded them for its first sub-agent. The input's `item/completed` never comes."""
    more, stop = _steps("kids_more"), _steps("kids_stop")
    start = _where(more, "turn/started", FIRST)
    read = _asked(more, _where(more, "thread/read", direction="out"), 9301)
    child = (_asked(stop, _where(stop, "turn/interrupt", FIRST, direction="out"), 9303)
             + copy.deepcopy([stop[_where(stop, "turn/completed", FIRST)]]))
    return (copy.deepcopy(more[: start + 1]) + read + copy.deepcopy([more[_tool(more, "item/started", "sendInput")]])
            + _stopped_main(stop, 9302) + child)


async def test_stop_with_an_open_input_of_the_same_turn_stops_the_sub_agent_at_once(tmp_path: Path) -> None:
    """The sub-agent works for the stopped turn whether its input settles or fails, so its stop does not wait for an
    `item/completed` that may never come."""
    s = NvSession(tmp_path, _own_input_open_at_stop())
    await s.ready()
    await s.orch.send("go")
    await until(lambda: _seen(s, "item/started", "sendInput"))
    await s.orch.interrupt()
    ended = await s.until(lambda e: isinstance(e, TurnEnded))
    assert ended[-1].status == "interrupted"
    await s.until(lambda e: isinstance(e, TaskUpdated) and e.task_id == FIRST and e.state == "stopped")
    assert _sent(s, "turn/interrupt") == [{"threadId": THREAD, "turnId": MAIN_TURN},
                                          {"threadId": FIRST, "turnId": FIRST_TURN}]
    assert s.records("mismatch") == []
    await s.close()

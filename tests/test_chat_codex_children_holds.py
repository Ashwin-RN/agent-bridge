"""Codex's own sub-agents on the Codex route: what each stop leaves to do and how long a switch of session waits for it,
a sub-agent stopped twice, an item that names a sub-agent again after its run, and the sub-agents of a session the
window left and opened again.

Every test plays a variant of a recording of `tests/fixtures/chat/codex/` (and, for a `collabAgentToolCall`, of
`tests/fixtures/chat/nvidia/`) through `tests/rpc_standin.py` and the real adapter; none starts the real CLI. Each
variant is composed in memory, its test says how, and none is an order Codex was seen to play.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest
from test_chat_codex import THREAD, Session, _of, _steps, until
from test_chat_codex_children import (
    FIRST,
    SECOND,
    _at_naming,
    _call,
    _far,
    _msg,
    _read_call,
    _reply_at,
    _stop_all,
    _tasks,
    _thread,
    _two,
    _two_early,
    _when_running,
    _where,
    _without_probe,
)
from test_chat_codex_sessions import B, Picker, Switch, _is_ready, _usage
from test_chat_nvidia import _steps as _nv_steps

from agent_bridge.chat import codex as codex_adapter
from agent_bridge.chat.codex import NOT_TOLD_TURN_OVER
from agent_bridge.chat.codex_children import Children
from agent_bridge.chat.contract import Busy, CallFailed, Notice, TaskAnswer, TaskUpdated, TurnEnded, TurnStarted

OTHER = "00000000-0000-7000-8000-000000000098"  # a session id no recording has
MODEL = "gpt-6.2-sol"


@pytest.fixture
def short_holds(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every wait for a reply that holds a switch of session back is let go after 1 s, not 30."""
    monkeypatch.setattr(codex_adapter, "HOLD_SECONDS", 1.0, raising=False)


def _gate(ask: int) -> list[dict[str, Any]]:
    """`usage`'s recorded usage read and its reply, given the id `ask`: the stand-in waits there until the test asks
    for the usage."""
    piece = copy.deepcopy(_usage())
    piece[0]["msg"]["id"] = piece[1]["msg"]["id"] = ask
    return piece


def _moved(steps: list[dict[str, Any]], old: str, new: str) -> list[dict[str, Any]]:
    return json.loads(json.dumps(steps).replace(f'{old}"', f'{new}"'))


async def _switches_refused(s: Session, line: str) -> None:
    before = len(s.written())
    for call in (s.orch.new_session(), s.orch.open_session(OTHER)):
        with pytest.raises(Busy) as refused:
            await call
        assert str(refused.value) == line
    assert len(s.written()) == before


# --- a stopped run's commands: a switch waits for them, and not for ever --------------------------------------------


def _list_never_answered() -> list[dict[str, Any]]:
    """`child_stop_all` as `_stop_all` cuts it, up to abc's list of the stopped sub-agent's commands, which is never
    answered."""
    steps = _stop_all()
    return steps[: _where(steps, "thread/backgroundTerminals/list", direction="out") + 1]


async def test_a_stopped_sub_agents_commands_not_yet_ended_refuse_a_switch_with_their_own_line(
        tmp_path: Path) -> None:
    from agent_bridge.chat.codex import CLEANUP_PENDING  # here: the line is new

    s = Session(tmp_path, _list_never_answered())
    await s.ready()
    await s.orch.send("go")
    await _when_running(s, FIRST)
    await s.orch.interrupt()
    await s.until(lambda e: isinstance(e, TurnEnded))
    await until(lambda: bool(s.params("thread/backgroundTerminals/list")))
    await _switches_refused(s, CLEANUP_PENDING)
    assert CLEANUP_PENDING == ("abc is still ending the commands a stopped sub-agent left running. Wait for that "
                               "to finish, then try again.")
    await s.close()


async def test_a_stopped_sub_agents_commands_never_confirmed_say_they_may_run_and_stop_holding_a_switch(
        tmp_path: Path, short_holds: None) -> None:
    from agent_bridge.chat.codex_children import CLEANUP_LATE  # here: the line is new

    s = Session(tmp_path, _list_never_answered())
    await s.ready()
    await s.orch.send("go")
    await _when_running(s, FIRST)
    await s.orch.interrupt()
    await s.until(lambda e: isinstance(e, TurnEnded))
    got = await s.until(lambda e: isinstance(e, CallFailed), timeout=5)
    line = CLEANUP_LATE.format(title="the sub-agent wait")  # `child_stop_all`'s sub-agent is /root/wait
    assert got and got[-1] == CallFailed("interrupt", line)
    assert line == ("Codex did not confirm that the commands the sub-agent wait left running were ended, so they "
                    "may still be running.")
    await s.orch.new_session()  # no longer held back
    assert len(s.params("thread/start")) == 2
    await s.close()


# --- one sub-agent stopped twice ------------------------------------------------------------------------------------

LATER = "00000000-0000-7000-8000-000000000090"  # the Codex turn id of a later abc turn, made up


def _stopped_twice() -> list[dict[str, Any]]:
    """Composed from `child_stop_one`, in which x stopped the sub-agent first and Codex later gave it its task again
    (abc's `thread/read` of each sub-agent at the item naming it, first's with its recorded reply). The reply to the
    list of first's stopped commands, and the terminate after it, are held back: the run first was given again
    starts its command (its later lines are cut), the main turn ends, a later turn starts (the recorded
    `turn/start`, its reply and `turn/started`, Codex turn `LATER`), first is stopped again (the recorded interrupt
    and interrupted end, given the second run's turn id), abc lists its commands again (never answered); then a gate,
    the first list's reply and the terminate, and the later turn's end."""
    rec = _steps("child_stop_one")
    steps = _without_probe(rec)
    steps = _at_naming(steps, SECOND, [_read_call(SECOND, 9101)])
    steps = _at_naming(steps, FIRST, _call(rec, "thread/read", FIRST))
    listed = _where(steps, "thread/backgroundTerminals/list", direction="out")
    terminate = _where(steps, "thread/backgroundTerminals/terminate", direction="out")
    cleanup = copy.deepcopy([steps[_reply_at(steps, listed)], steps[terminate], steps[_reply_at(steps, terminate)]])
    interrupt = _where(steps, "turn/interrupt", FIRST, direction="out")
    first_end = steps[_where(steps, "turn/completed", FIRST)]
    first_run, again = (steps[_where(steps, "turn/started", FIRST, n=n)]["msg"]["params"]["turn"]["id"]
                        for n in (0, 1))
    command = next(i for i, st in enumerate(steps) if _thread(st) == FIRST and _msg(st).get("method") ==
                   "item/started" and _msg(st)["params"]["item"]["type"] == "commandExecution"
                   and i > _where(steps, "turn/started", FIRST, n=1))
    stopped_command = next(st["msg"]["params"]["item"]["id"] for st in steps if _thread(st) == FIRST
                           and _msg(st).get("method") == "item/started"
                           and _msg(st)["params"]["item"]["type"] == "commandExecution")
    main_end = _where(steps, "turn/completed", THREAD)
    middle = [st for i, st in enumerate(steps[terminate + 2: main_end], start=terminate + 2)
              if not (_thread(st) == FIRST and i > command)
              and not (_thread(st) == FIRST and _msg(st).get("method") == "item/completed"
                       and _msg(st)["params"]["item"].get("id") == stopped_command)]
    start = _where(steps, "turn/start", direction="out")
    later = copy.deepcopy([steps[start], steps[_reply_at(steps, start)], steps[_where(steps, "turn/started", THREAD)]])
    later[0]["msg"]["id"] = later[1]["msg"]["id"] = 9311
    codex_turn = later[2]["msg"]["params"]["turn"]["id"]
    later = _moved(later, codex_turn, LATER)
    stop_again = copy.deepcopy([steps[interrupt], {"dir": "in", "msg": {"id": 9301, "result": {}}}, first_end])
    stop_again[0]["msg"]["id"] = 9301
    stop_again = _moved(stop_again, first_run, again)
    list_again = copy.deepcopy(steps[listed])
    list_again["msg"]["id"] = 9302
    later_end = _moved(copy.deepcopy([steps[main_end]]), codex_turn, LATER)
    assert terminate == listed + 2  # the list, its reply, the terminate
    return (copy.deepcopy(steps[: listed + 1]) + copy.deepcopy(middle) + copy.deepcopy([steps[main_end]]) + later
            + stop_again + [list_again] + _gate(9401) + cleanup + later_end)


async def _stop_twice(s: Session) -> None:
    await s.ready()
    await s.orch.send("go")
    await _when_running(s, SECOND)
    await s.orch.stop_task(FIRST)  # x in the first turn
    await s.until(lambda e: isinstance(e, TurnEnded))
    assert _tasks(s.events, FIRST)[-1].state == "progress"  # given its task again, it runs
    await s.orch.send("later")
    await s.until(lambda e: e == TurnStarted("t2", "user"))
    await s.orch.stop_task(FIRST)  # x again, in the later turn, before the first stop's commands are ended
    await until(lambda: len(s.params("thread/backgroundTerminals/list")) == 2)
    await s.orch.refresh_usage()  # the first list is answered, and its command ended
    await s.until(lambda e: isinstance(e, TurnEnded))


async def test_the_first_stop_of_a_sub_agent_stopped_twice_is_told_to_the_turn_it_was_asked_in(tmp_path: Path) -> None:
    s = Session(tmp_path, _stopped_twice())
    await _stop_twice(s)
    assert _of(s.events, Notice) == [Notice(NOT_TOLD_TURN_OVER.format(title="Maxwell (first)"))]
    assert not s.params("turn/steer")  # the later turn is not told of the first stop
    assert s.params("thread/backgroundTerminals/terminate") == [{"threadId": FIRST, "processId": "59633"}]
    await s.close()


async def test_a_sub_agent_stopped_twice_holds_a_switch_until_each_stops_commands_are_ended(tmp_path: Path) -> None:
    from agent_bridge.chat.codex import CLEANUP_PENDING  # here: the line is new

    s = Session(tmp_path, _stopped_twice())
    await _stop_twice(s)
    await _switches_refused(s, CLEANUP_PENDING)  # the second stop's list is not answered
    await s.close()


# --- an item that names a sub-agent again ---------------------------------------------------------------------------


async def test_an_item_saying_a_sub_agent_started_that_comes_after_its_run_ended_starts_no_run(tmp_path: Path) -> None:
    """Composed: `child_two` with each `thread/read` where abc asks, and a copy of the main thread's
    `subAgentActivity` that started alpha, given an item id of its own, put right after alpha's run ended."""
    steps = _two_early()
    named = next(st for st in steps if _thread(st) == THREAD and _msg(st).get("method") == "item/completed"
                 and _msg(st)["params"]["item"]["type"] == "subAgentActivity"
                 and _msg(st)["params"]["item"].get("agentThreadId") == FIRST)
    late = copy.deepcopy(named)
    late["msg"]["params"]["item"]["id"] = "call_late"
    end = _where(steps, "turn/completed", FIRST)
    s = Session(tmp_path, steps[: end + 1] + [late] + steps[end + 1:])
    await s.ready()
    await s.turn("go")
    assert [t.state for t in _tasks(s.events, FIRST)][-1] == "finished"
    await s.orch.new_session()  # nothing runs: the switch goes ahead
    assert len(s.params("thread/start")) == 2
    await s.close()


def _reopened_with_saved_alpha(tmp_path: Path) -> list[dict[str, Any]]:
    """As `test_chat_codex_children`'s test of a session opened again composes it (`child_two` on A, ids moved by
    `_far`; B; A opened again; `switch`'s turn on A with `child_stop_one`'s part in which the main agent gave its
    first sub-agent work again, alpha by then), except that the history page of A has the main thread's
    `subAgentActivity` that started alpha in `child_two` in its newest turn, as a session that started it has."""
    from test_chat_codex_resume import _read_piece

    sw, pk, one, two = Switch(), Picker(), _far(_steps("child_stop_one")), _far(_two())
    alpha = _far([FIRST])[0]
    given = next(i for i, st in enumerate(one) if _msg(st).get("method") == "item/started"
                 and _msg(st)["params"]["item"].get("kind") == "interacted")
    done = _where(one, "turn/completed", alpha, n=1)
    work = [st for st in one[given: done + 1] if _thread(st) in (THREAD, alpha)
            and not (_thread(st) == THREAD and _msg(st).get("method") not in ("item/started", "item/completed"))]
    work = [st for st in work if _thread(st) == alpha or _msg(st)["params"]["item"]["type"] == "subAgentActivity"]
    started = next(st["msg"]["params"]["item"] for st in two if _thread(st) == THREAD
                   and _msg(st).get("method") == "item/completed"
                   and _msg(st)["params"]["item"]["type"] == "subAgentActivity"
                   and _msg(st)["params"]["item"].get("agentThreadId") == alpha)
    turns = copy.deepcopy(pk.turns)
    turns[1]["msg"]["result"]["data"][0]["items"].append(copy.deepcopy(started))
    turn = copy.deepcopy(sw.turn_a)
    at = _where(turn, "turn/started")
    reopen = _read_piece(str(tmp_path)) + sw.resume_a + turns + copy.deepcopy(sw.unsubscribe)
    return two + sw.fresh + sw.unsubscribe + reopen + turn[: at + 1] + work + [_read_call(alpha)] + turn[at + 1:]


async def test_a_saved_sub_agent_given_work_again_by_an_item_with_no_model_keeps_its_saved_model(
        tmp_path: Path) -> None:
    alpha = _far([FIRST])[0]
    s = Session(tmp_path, _reopened_with_saved_alpha(tmp_path))
    await s.ready()
    await s.turn("go")
    await s.orch.new_session()
    await s.until(_is_ready("00000000-0000-7000-8000-000000000005"))
    await s.orch.open_session(THREAD)
    await s.until(_is_ready(THREAD))
    reopened = len(s.events)
    await s.turn("Which single word did I ask you for earlier?")
    again = [e for e in s.events[reopened:] if isinstance(e, TaskUpdated) and e.task_id == alpha]
    assert again and again[0].state == "started"
    assert again[0].model == MODEL  # the item that gave it work again names no model; the saved turn did
    assert s.records("mismatch") == []
    await s.close()


# --- a sub-agent of a session left and opened again in the window ---------------------------------------------------

LIVE = "00000000-0000-7000-8000-000000000976"  # made up: a sub-agent id none of the recordings composed here has
LIVE_TURN = "00000000-0000-7000-8000-000000000975"
LIVE_AGAIN = "00000000-0000-7000-8000-000000000974"
NV_MAIN_TURN = "00000000-0000-7000-8000-000000000003"
NV_FIRST = "00000000-0000-7000-8000-000000000006"
NV_FIRST_TURN = "00000000-0000-7000-8000-000000000007"
NV_SECOND_TURN = "00000000-0000-7000-8000-000000000011"


def _tool_at(steps: list[dict[str, Any]], method: str, tool: str) -> int:
    return next(i for i, st in enumerate(steps) if _msg(st).get("method") == method
                and _msg(st)["params"]["item"]["type"] == "collabAgentToolCall"
                and _msg(st)["params"]["item"].get("tool") == tool)


def _asked(steps: list[dict[str, Any]], at: int, ask: int) -> list[dict[str, Any]]:
    piece = copy.deepcopy([steps[at], steps[_reply_at(steps, at)]])
    piece[0]["msg"]["id"] = piece[1]["msg"]["id"] = ask
    return piece


def _left_and_given_work_again() -> list[dict[str, Any]]:
    """Composed on the Codex route: `switch`'s start-up and turn on A, in which `kids`' `spawnAgent` starts the
    sub-agent `LIVE` and its run (abc's `thread/read` of it at its `turn/started`, with `kids`' reply) ends; a
    fresh session B; A opened again (`resume_steer`'s `thread/read`, `switch`'s `thread/resume`, `picker`'s history
    page with that `spawnAgent` in its newest turn), the unsubscribe of B; then `switch`'s turn on A, in which
    `kids_more`'s `sendInput` gives `LIVE` work again and `LIVE`'s `turn/started` comes before the `sendInput`'s
    `item/completed`; abc's `thread/read` of it, with `kids_more`'s reply, once that item has named it; then the rest
    of its run as `kids_more` recorded it."""
    from test_chat_codex_resume import _read_piece

    sw, pk, kids, more = Switch(), Picker(), _nv_steps("kids"), _nv_steps("kids_more")
    start = copy.deepcopy(sw.start)
    at = _where(start, "turn/started")
    alpha_turn = start[at]["msg"]["params"]["turn"]["id"]
    spawned = _tool_at(kids, "item/completed", "spawnAgent")
    first_run = [st for st in kids[spawned + 1: _where(kids, "turn/completed", NV_FIRST) + 1]
                 if st["dir"] == "in" and _thread(st) == NV_FIRST]
    run_start = next(i for i, st in enumerate(first_run) if _msg(st).get("method") == "turn/started")
    spawn = _moved(copy.deepcopy([kids[_tool_at(kids, "item/started", "spawnAgent")], kids[spawned]]), NV_MAIN_TURN,
                   alpha_turn)
    run = (copy.deepcopy(first_run[: run_start + 1]) + _asked(kids, _where(kids, "thread/read", direction="out"), 9241)
           + copy.deepcopy(first_run[run_start + 1:]))
    first = _moved(_moved(spawn + run, NV_FIRST, LIVE), NV_FIRST_TURN, LIVE_TURN)
    turns = copy.deepcopy(pk.turns)
    turns[1]["msg"]["result"]["data"][0]["items"].append(_moved([kids[spawned]["msg"]["params"]["item"]], NV_FIRST,
                                                                LIVE)[0])
    turn = copy.deepcopy(sw.turn_a)
    at_a = _where(turn, "turn/started")
    codex_turn = turn[at_a]["msg"]["params"]["turn"]["id"]
    given = _tool_at(more, "item/completed", "sendInput")
    again_start = _where(more, "turn/started", NV_FIRST, n=1)
    again_end = _where(more, "turn/completed", NV_FIRST, n=1)
    rest = [st for st in more[again_start + 1: again_end + 1] if st["dir"] == "in" and _thread(st) == NV_FIRST]
    work = (_moved(copy.deepcopy([more[_tool_at(more, "item/started", "sendInput")], more[again_start],
                                  more[given]]), NV_MAIN_TURN, codex_turn)
            + _asked(more, _where(more, "thread/read", direction="out"), 9242) + copy.deepcopy(rest))
    work = _moved(_moved(work, NV_FIRST, LIVE), NV_SECOND_TURN, LIVE_AGAIN)
    return (start[: at + 1] + first + start[at + 1:] + sw.fresh + sw.unsubscribe + _read_piece() + sw.resume_a
            + turns + copy.deepcopy(sw.unsubscribe) + turn[: at_a + 1] + work + turn[at_a + 1:])


async def test_a_sub_agent_of_a_session_left_and_opened_again_runs_when_its_turn_starts_before_the_item_ends(
        tmp_path: Path) -> None:
    s = Session(tmp_path, _left_and_given_work_again())
    await s.ready()
    await s.turn("Reply with the single word alpha.")
    assert [t.state for t in _tasks(s.events, LIVE)][-1] == "finished"
    await s.orch.new_session()
    await s.until(_is_ready(B))
    await s.orch.open_session(THREAD)
    await s.until(_is_ready(THREAD))
    await s.orch.send("again")
    await s.until(lambda e: isinstance(e, TurnEnded), timeout=10)
    assert [t.state for t in _tasks(s.events, LIVE)].count("finished") == 2
    assert [(a.task_id, a.text) for a in _of(s.events, TaskAnswer)] == [(LIVE, "alpha"), (LIVE, "beta")]
    assert [p["threadId"] for p in s.params("thread/read")].count(LIVE) == 2  # its nickname, in each session
    assert s.records("mismatch") == []
    await s.close()


async def test_a_tool_call_naming_several_sub_agents_returns_each_it_acted_on() -> None:
    """A `spawnAgent` whose `item/completed` names two threads (no recording has one): both are made known, and both
    are returned, so the adapter reads the lines of each."""
    shown: list[Any] = []
    children = Children(shown.append, lambda call, message: None, lambda method, params, replied: None,
                        lambda child, turn: None)
    a, b = "00000000-0000-7000-8000-000000000971", "00000000-0000-7000-8000-000000000972"
    item = {"type": "collabAgentToolCall", "id": "call_9", "tool": "spawnAgent", "status": "completed",
            "receiverThreadIds": [a, b], "prompt": "two at once", "model": MODEL}
    assert children.on_tool_call("item/completed", item, "t1") == [a, b]
    assert {e.task_id for e in shown if isinstance(e, TaskUpdated)} == {a, b}

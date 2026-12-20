"""Codex's own sub-agents on the Codex route: work an `interacted` item gives a sub-agent waits for its run, and a
stopped run's commands are still ended when Codex lists them late, or after another stop of the same sub-agent.

Every test plays a variant of a recording of `tests/fixtures/chat/codex/` through `tests/rpc_standin.py` and the
real adapter; none starts the real CLI. Each variant is composed in memory, its test says how, and none is an order
Codex was seen to play.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest
from test_chat_codex import CODEX_TURN, THREAD, Session, _steps, until
from test_chat_codex_children import (
    FIRST,
    _msg,
    _reply_at,
    _stop_all,
    _tasks,
    _thread,
    _two_early,
    _when_running,
    _where,
)
from test_chat_codex_children_holds import LATER, _gate, _moved, _stop_twice, _stopped_twice, _switches_refused

from agent_bridge.chat import codex as codex_adapter
from agent_bridge.chat.codex import NOT_TOLD_NO_TURN, NOT_TOLD_TURN_OVER, WORK_PENDING
from agent_bridge.chat.codex_children import CLEANUP_LATE, WORK_NOT_STARTED
from agent_bridge.chat.contract import CallFailed, Notice, TurnEnded


@pytest.fixture
def short_holds(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every wait for a reply that holds a switch of session back is let go after 1 s, not 30."""
    monkeypatch.setattr(codex_adapter, "HOLD_SECONDS", 1.0, raising=False)


def _sent(s: Session, method: str) -> list[Any]:
    """The params of every `method` line abc wrote, read from the wire as it was written."""
    return [m.get("params") for d, m in s.wire if d == "out" and m.get("method") == method]


# --- an interacted item gives work: the sub-agent waits for its run (finding 3) -------------------------------------


def _interacted_never_started() -> list[dict[str, Any]]:
    """`child_two` with each `thread/read` where abc asks (alpha and beta run and finish); a later abc turn
    (`child_two`'s `turn/start`, reply and `turn/started`, Codex turn `LATER`) in which `child_stop_one`'s
    `subAgentActivity` of kind `interacted` gives alpha more work; then that turn's end. Alpha's run never starts."""
    steps = _two_early()
    one = _steps("child_stop_one")
    given = copy.deepcopy([st for st in one if _msg(st).get("method") in ("item/started", "item/completed")
                           and _msg(st)["params"]["item"]["type"] == "subAgentActivity"
                           and _msg(st)["params"]["item"].get("kind") == "interacted"])
    assert len(given) == 2 and all(_msg(st)["params"]["item"]["agentThreadId"] == FIRST for st in given)
    start = _where(steps, "turn/start", direction="out")
    later = copy.deepcopy([steps[start], steps[_reply_at(steps, start)], steps[_where(steps, "turn/started", THREAD)]])
    later[0]["msg"]["id"] = later[1]["msg"]["id"] = 9311
    end = copy.deepcopy([steps[_where(steps, "turn/completed", THREAD)]])
    return steps + _moved(later + given + end, CODEX_TURN, LATER)


async def test_work_an_interacted_item_gives_waits_for_the_run_within_the_bound(
        tmp_path: Path, short_holds: None) -> None:
    s = Session(tmp_path, _interacted_never_started())
    await s.ready()
    await s.turn("go")
    await s.turn("again")
    assert [t.state for t in _tasks(s.events, FIRST)][-1] == "finished"  # no run until its turn starts
    await _switches_refused(s, WORK_PENDING)  # not "running" for good
    got = await s.until(lambda e: isinstance(e, Notice), timeout=5)
    assert got and got[-1] == Notice(WORK_NOT_STARTED.format(title="Einstein (alpha)"))
    await s.orch.new_session()  # no longer held back
    await until(lambda: len(_sent(s, "thread/start")) == 2)
    await s.close()


# --- a stopped run's commands listed after the bound (finding 5) ----------------------------------------------------


def _list_answered_late() -> list[dict[str, Any]]:
    """`child_stop_all` as `_stop_all` cuts it, with a gate between abc's list of the stopped sub-agent's commands
    and its recorded reply; then the terminate and its reply as recorded."""
    steps = _stop_all()
    listed = _where(steps, "thread/backgroundTerminals/list", direction="out")
    terminate = _where(steps, "thread/backgroundTerminals/terminate", direction="out")
    assert terminate == _reply_at(steps, listed) + 1
    return (copy.deepcopy(steps[: listed + 1]) + _gate(9401)
            + copy.deepcopy([steps[_reply_at(steps, listed)], steps[terminate], steps[_reply_at(steps, terminate)]]))


async def test_a_list_that_comes_after_the_bound_still_ends_the_stopped_runs_command(
        tmp_path: Path, short_holds: None) -> None:
    s = Session(tmp_path, _list_answered_late())
    await s.ready()
    await s.orch.send("go")
    await _when_running(s, FIRST)
    await s.orch.interrupt()
    await s.until(lambda e: isinstance(e, TurnEnded))
    got = await s.until(lambda e: isinstance(e, CallFailed), timeout=5)
    assert got and got[-1] == CallFailed("interrupt", CLEANUP_LATE.format(title="the sub-agent wait"))
    await s.orch.refresh_usage()  # the list comes now, past the bound
    await until(lambda: bool(_sent(s, "thread/backgroundTerminals/terminate")))
    assert _sent(s, "thread/backgroundTerminals/terminate") == [{"threadId": FIRST, "processId": "20110"}]
    await until(lambda: len(s.params("thread/backgroundTerminals/terminate")) == 1)
    assert not [e for e in s.events if isinstance(e, CallFailed) and e is not got[-1]]  # the line was said once
    assert s.records("mismatch") == []
    await s.close()


# --- one sub-agent stopped twice, both cleanups answered (finding 5) ------------------------------------------------


def _stopped_twice_both_answered() -> list[dict[str, Any]]:
    """`_stopped_twice` with the later turn's end moved before the second list's reply, and that reply written: the
    command the second run left open, which abc then terminates, answered as the first terminate was."""
    steps = _stopped_twice()
    end = steps.pop()  # the later turn's end
    assert _msg(end).get("method") == "turn/completed" and _thread(end) == THREAD
    second_list = next(st for st in steps if st["dir"] == "out" and _msg(st).get("id") == 9302)
    assert second_list["msg"]["method"] == "thread/backgroundTerminals/list"
    second_run = max(i for i, st in enumerate(steps) if _msg(st).get("method") == "turn/started"
                     and _thread(st) == FIRST)
    command = next(st["msg"]["params"]["item"] for st in steps[second_run:] if _thread(st) == FIRST
                   and _msg(st).get("method") == "item/started"
                   and _msg(st)["params"]["item"]["type"] == "commandExecution")
    first_reply = next(st for st in steps if st["dir"] == "in" and "method" not in _msg(st)
                       and isinstance(_msg(st).get("result"), dict) and "data" in _msg(st)["result"])
    reply = copy.deepcopy(first_reply)
    reply["msg"]["id"] = 9302
    reply["msg"]["result"]["data"][0].update({"itemId": command["id"], "processId": "59634"})
    terminate = {"dir": "out", "msg": {"id": 9303, "method": "thread/backgroundTerminals/terminate",
                                       "params": {"threadId": FIRST, "processId": "59634"}}}
    return steps + [end, reply, terminate, {"dir": "in", "msg": {"id": 9303, "result": {"terminated": True}}}]


async def test_a_sub_agent_stopped_twice_lets_a_switch_go_once_both_cleanups_are_answered(tmp_path: Path) -> None:
    s = Session(tmp_path, _stopped_twice_both_answered())
    await _stop_twice(s)
    await s.until(lambda e: isinstance(e, Notice) and sum(isinstance(n, Notice) for n in s.events) == 2)
    assert _sent(s, "thread/backgroundTerminals/terminate") == [{"threadId": FIRST, "processId": "59633"},
                                                               {"threadId": FIRST, "processId": "59634"}]
    assert [e.text for e in s.events if isinstance(e, Notice)] == [  # each stop told once, after its own cleanup
        NOT_TOLD_TURN_OVER.format(title="Maxwell (first)"), NOT_TOLD_NO_TURN.format(title="Maxwell (first)")]
    assert not _sent(s, "turn/steer")  # neither stop is told to a turn it was not asked in
    await s.orch.new_session()  # nothing is held back any more
    await until(lambda: len(_sent(s, "thread/start")) == 2)
    assert s.records("mismatch") == []
    await s.close()

"""Codex's own sub-agents on the Codex route: what a stop leaves to do after the sub-agent's run has ended (listing
and ending the commands it left open, then telling the main agent), when the window moves on before it is done.

Every test plays a variant of a recording of `tests/fixtures/chat/codex/` (`child_stop_all`, `child_stop_told`)
through `tests/rpc_standin.py` and the real adapter; none starts the real CLI. The variants hold a reply back until
the test has done something, with a recorded usage read (`usage`) as the gate where the stand-in waits, or move it
after a later turn's start. Each says how; none is an order Codex was seen to play.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest
from test_chat_codex import THREAD, Session, _of, _steps, until
from test_chat_codex_children import FIRST, SECOND, _stop_all, _stop_told, _when_running, _where
from test_chat_codex_sessions import _usage

from agent_bridge.chat.codex import CLEANUP_PENDING
from agent_bridge.chat.contract import Busy, Notice, TaskUpdated, TurnEnded

OTHER = "00000000-0000-7000-8000-000000000098"  # a session id no recording has


def _gate(ask: int) -> list[dict[str, Any]]:
    """`usage`'s recorded usage read and its reply, given the id `ask`: the stand-in waits there until the test
    asks for the usage."""
    piece = copy.deepcopy(_usage())
    piece[0]["msg"]["id"] = piece[1]["msg"]["id"] = ask
    return piece


def _cleanup_held() -> list[dict[str, Any]]:
    """`child_stop_all` as `_stop_all` cuts it, with a gate right after abc's list of the stopped sub-agent's
    commands, one right after its terminate of the one listed, and one at the end: each reply waits for its gate."""
    steps = _stop_all()
    terminate = _where(steps, "thread/backgroundTerminals/terminate", direction="out")
    steps = steps[: terminate + 1] + _gate(9402) + steps[terminate + 1:] + _gate(9403)
    listed = _where(steps, "thread/backgroundTerminals/list", direction="out")
    return steps[: listed + 1] + _gate(9401) + steps[listed + 1:]


def _usage_replies(s: Session) -> int:
    """How many replies to abc's usage reads abc has read."""
    asks = {m.get("id") for d, m in s.wire if d == "out" and m.get("method") == "account/rateLimits/read"}
    return sum(1 for d, m in s.wire if d == "in" and "method" not in m and m.get("id") in asks)


async def _refused(s: Session) -> None:
    before = len(s.written())
    for call in (s.orch.new_session(), s.orch.open_session(OTHER)):
        with pytest.raises(Busy) as refused:
            await call
        assert str(refused.value) == CLEANUP_PENDING
    assert len(s.written()) == before


async def test_a_switch_waits_until_a_stopped_sub_agents_commands_are_listed_and_ended(tmp_path: Path) -> None:
    s = Session(tmp_path, _cleanup_held())
    await s.ready()
    await s.orch.send("go")
    await _when_running(s, FIRST)
    await s.orch.interrupt()
    await s.until(lambda e: isinstance(e, TurnEnded))
    await s.until(lambda e: isinstance(e, TaskUpdated) and e.task_id == FIRST and e.state == "stopped")
    await until(lambda: bool(s.params("thread/backgroundTerminals/list")))
    await _refused(s)  # the list is not answered yet
    await s.orch.refresh_usage()
    await until(lambda: bool(s.params("thread/backgroundTerminals/terminate")))
    await _refused(s)  # the terminate is not answered yet
    await s.orch.refresh_usage()
    await s.orch.refresh_usage()
    await until(lambda: _usage_replies(s) == 3)  # read in order: the terminate's reply was handled before
    await s.orch.new_session()  # all answered: the switch goes ahead
    assert s.params("thread/start")[-1]["cwd"] == str(tmp_path)
    assert s.params("thread/backgroundTerminals/terminate") == [{"threadId": FIRST, "processId": "20110"}]
    assert s.records("mismatch") == []
    await s.close()


def _terminate_after_a_later_turn_starts() -> list[dict[str, Any]]:
    """`child_stop_told` as `_stop_told` cuts it, up to abc's terminate of the command x left running; then the main
    turn's end, a later turn (the recorded `turn/start`, its reply and `turn/started`, Codex turn ...90), and only
    then the terminate's reply, and the later turn's end. The main turn's other lines after the terminate (the second
    sub-agent's run, the line abc wrote and the main agent's reply) are left out, so the second sub-agent runs on."""
    steps = _stop_told()
    later = "00000000-0000-7000-8000-000000000090"
    terminate = _where(steps, "thread/backgroundTerminals/terminate", direction="out")
    reply = next(st for st in steps[terminate:] if st["dir"] == "in" and "method" not in st["msg"]
                 and st["msg"].get("id") == steps[terminate]["msg"]["id"])
    end = steps[_where(steps, "turn/completed", THREAD)]
    start = _where(steps, "turn/start", direction="out")
    turn = copy.deepcopy([steps[start],
                          next(st for st in steps[start:] if st["dir"] == "in" and "method" not in st["msg"]
                               and st["msg"].get("id") == steps[start]["msg"]["id"]),
                          steps[_where(steps, "turn/started", THREAD)]])
    turn[0]["msg"]["id"] = turn[1]["msg"]["id"] = 9411
    old = steps[_where(steps, "turn/started", THREAD)]["msg"]["params"]["turn"]["id"]
    moved = json.loads(json.dumps(turn + [end]).replace(f'{old}"', f'{later}"'))
    return copy.deepcopy(steps[: terminate + 1]) + [copy.deepcopy(end)] + moved[:3] + [copy.deepcopy(reply)] + moved[3:]


async def test_x_whose_cleanup_ends_in_a_later_turn_tells_that_turn_nothing(tmp_path: Path) -> None:
    s = Session(tmp_path, _terminate_after_a_later_turn_starts())
    await s.ready()
    await s.orch.send("go")
    await _when_running(s, SECOND)
    await s.orch.stop_task(FIRST)
    first = await s.until(lambda e: isinstance(e, TurnEnded))
    assert first[-1].status == "completed"
    await s.orch.send("second")
    later = await s.until(lambda e: isinstance(e, TurnEnded))
    assert later[-1].status == "completed"
    assert not s.params("turn/steer")  # nothing reached the later turn
    from agent_bridge.chat.codex import NOT_TOLD_TURN_OVER  # here: the line is new

    assert Notice(NOT_TOLD_TURN_OVER.format(title="the sub-agent first")) in _of(s.events, Notice)
    assert NOT_TOLD_TURN_OVER.format(title="the sub-agent first") == (
        "Stopped the sub-agent first. The turn it was stopped in has ended, so nothing was sent to Codex.")
    assert s.records("mismatch") == []
    await s.close()

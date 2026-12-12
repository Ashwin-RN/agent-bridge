"""An approved plan whose mode switch Codex never answers, on the Codex route.

Yes came while the user's switch out of plan was unanswered. The switch has its own bound and the plan's wait has
one too, both `HOLD_SECONDS`: the switch's passes first, by as much as the user took to say yes, which can be less
than one tick of the clock. The line the turn ends with must not depend on that: never answered is one line, refused
is another. The tests play variants of the sanitised capture `plan_flow` of Codex 0.172.0 through
`tests/rpc_standin.py`; none starts the real CLI. Each says how its variant was composed.
"""

from __future__ import annotations

import asyncio
import copy
from pathlib import Path

import pytest
from test_chat_codex import MARK, Session, _marked, _of, _plan_flow
from test_chat_codex_mode_holds import _answer, _in_plan, _update

from agent_bridge.chat import codex as codex_adapter
from agent_bridge.chat.codex import MODE_UNCONFIRMED, PLAN_NOT_SETTLED, PLAN_NOT_SWITCHED
from agent_bridge.chat.codex_holds import MODE, SETTLE
from agent_bridge.chat.contract import ApprovalRequested, CallFailed, StateChanged, TurnEnded


@pytest.fixture
def short_holds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(codex_adapter, "HOLD_SECONDS", 1.0, raising=False)


def _lines(s: Session) -> list[tuple[str, ...]]:
    return [(e.call, e.message) if isinstance(e, CallFailed) else (e.turn_id, e.status, str(e.error))
            for e in s.events if isinstance(e, (CallFailed, TurnEnded))]


async def test_a_switch_given_up_on_well_before_the_plans_bound_ends_the_plan_with_the_unanswered_line(
        tmp_path: Path, short_holds: None) -> None:
    """Composed: `plan_flow`'s start-up, its switch into plan and turn A with the approval open; a switch to ask
    (written here) that is never answered; the prepare call answered as recorded. Yes comes 0.4 s after the switch,
    so the switch is given up on that long before the plan's own bound would pass: the turn ends then, with the line
    for a switch Codex did not answer, after the switch's own line."""
    p = _plan_flow()
    s = Session(tmp_path, p["start"] + p["enter"] + p["A"] + [_update(901)] + copy.deepcopy(p["prepare"]))
    await _in_plan(s)
    await s.orch.send("plan it")
    request = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    await s.orch.set_mode("ask")
    await asyncio.sleep(0.4)
    await s.orch.answer(request.request_id, "allow")
    holds = s.orch._holds
    number, = holds.keys(MODE)
    ended = (await s.until(lambda e: isinstance(e, TurnEnded), timeout=5))[-1]
    assert (ended.status, ended.error) == ("failed", PLAN_NOT_SETTLED)
    assert _lines(s) == [("set_mode", MODE_UNCONFIRMED.format(mode="ask", now="plan")),
                         ("t1", "failed", PLAN_NOT_SETTLED)]
    assert s.orch._mode_given_up == number and not holds.held(SETTLE, "t1")
    assert len([m for d, m in s.wire if d == "out" and m.get("method") == "turn/start"]) == 1  # the plan's turn only
    await s.close()


async def test_a_switch_refused_after_an_earlier_one_was_given_up_on_ends_the_plan_with_the_refused_line(
        tmp_path: Path, short_holds: None) -> None:
    """Composed: as above, with the first switch to ask never answered and given up on before yes; then a second
    switch to ask, written with the recorded prepare call and refused (written here). The plan was to be carried out
    in the second switch's mode, and Codex answered that one: the line names the switch that did not go through,
    though an earlier switch went unanswered."""
    p = _plan_flow()
    s = Session(tmp_path, p["start"] + p["enter"] + p["A"] + [_update(901), _update(902)] + p["prepare"][:1]
                + [_answer(902, "not now")] + p["prepare"][1:] + [MARK])
    await _in_plan(s)
    await s.orch.send("plan it")
    request = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    await s.orch.set_mode("ask")
    await s.until(lambda e: isinstance(e, CallFailed), timeout=5)  # given up on
    await s.orch.set_mode("ask")
    await s.orch.answer(request.request_id, "allow")
    await s.until(_marked)
    assert [(e.status, e.error) for e in _of(s.events, TurnEnded)] == [("failed", PLAN_NOT_SWITCHED.format(mode="ask"))]
    assert _lines(s) == [("set_mode", MODE_UNCONFIRMED.format(mode="ask", now="plan")),
                         ("set_mode", "Codex did not switch the mode to ask: not now"),
                         ("t1", "failed", PLAN_NOT_SWITCHED.format(mode="ask"))]
    await s.close()


async def test_a_second_switch_given_up_on_after_the_first_left_plan_ends_the_plan_with_the_unanswered_line(
        tmp_path: Path, short_holds: None) -> None:
    """Composed: as the first test, with a switch to ask answered `{}` (written here) before a switch to workspace
    that is never answered. Yes comes 0.4 s after it. The session has left plan for ask, but the plan was to be
    carried out in workspace, which Codex never answered: the line says that, not that the mode was switched again
    after yes, whichever bound passes first."""
    p = _plan_flow()
    s = Session(tmp_path, p["start"] + p["enter"] + p["A"] + [_update(901), _answer(901), _update(902)]
                + copy.deepcopy(p["prepare"]))
    await _in_plan(s)
    await s.orch.send("plan it")
    request = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    await s.orch.set_mode("ask")
    await s.until(lambda e: e == StateChanged(mode="ask"))
    await s.orch.set_mode("workspace")
    await asyncio.sleep(0.4)
    await s.orch.answer(request.request_id, "allow")
    ended = (await s.until(lambda e: isinstance(e, TurnEnded), timeout=5))[-1]
    assert (ended.status, ended.error) == ("failed", PLAN_NOT_SETTLED)
    assert _lines(s) == [("set_mode", MODE_UNCONFIRMED.format(mode="workspace", now="ask")),
                         ("t1", "failed", PLAN_NOT_SETTLED)]
    assert len([m for d, m in s.wire if d == "out" and m.get("method") == "turn/start"]) == 1  # the plan's turn only
    await s.close()

"""Fixes of sol's and a Fable review of 7ea12cf on the Codex route: a start given up on is settled by a review's root
turn id too, and blocks new turns only for a second bound; a late turn of it is still stopped and never taken; a
`/rename` answered after its bound is not confirmed, and a late success still shows the name.

The adapter tests play made-up lines (the orders were never recorded) after sanitised captures of Codex 0.172.0's
start-up, through `tests/rpc_standin.py`; none starts the real CLI. The ids of a review's turn follow
`review_stop.jsonl`: its `turn/started` names the turn (which `turn/interrupt` takes) and its root, and its
`turn/completed` names the root.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from test_chat_codex import MARK, Session, _marked, _of, until
from test_chat_codex_mode_holds import _startup
from test_chat_codex_review import _repo
from test_chat_codex_sessions import A, Switch

from agent_bridge.chat import codex as codex_adapter
from agent_bridge.chat.codex import RENAME, RENAME_UNCONFIRMED, START_UNANSWERED, STRAY_GIVEN_UP
from agent_bridge.chat.codex_review import REVIEW
from agent_bridge.chat.contract import CallFailed, Notice, SessionReady, TurnEnded


@pytest.fixture
def short_holds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(codex_adapter, "HOLD_SECONDS", 1.0, raising=False)


def _out(rid: int, method: str) -> dict[str, Any]:
    return {"dir": "out", "msg": {"id": rid, "method": method, "params": {}}}


def _in(msg: dict[str, Any]) -> dict[str, Any]:
    return {"dir": "in", "msg": msg}


def _turn_line(method: str, turn: str, status: str, root: str | None = None) -> dict[str, Any]:
    return _in({"method": method, "params": {"threadId": A, "turn": {"id": turn, "rootTurnId": root or turn,
                                                                    "status": status}}})


def _wrote(s: Session, method: str) -> list[dict[str, Any]]:
    return [m for d, m in s.wire if d == "out" and m.get("method") == method]


def _then_turn_b(rid: int = 952) -> list[dict[str, Any]]:
    return [_out(rid, "turn/start"), _in({"id": rid, "result": {"turn": {"id": "tb"}}}),
            _turn_line("turn/started", "tb", "inProgress"), _turn_line("turn/completed", "tb", "completed"),
            {"dir": "hang"}]


async def test_a_review_given_up_on_is_settled_when_its_root_turn_completes(tmp_path: Path, short_holds: None) -> None:
    """`switch`'s start-up; `/review` with its `review/start` answered only after the bound, its `turn/started`
    naming the turn `rv` and the root `rr`, the stop of `rv`, then `turn/completed` naming `rr`; then turn B."""
    s = Session(tmp_path, _startup(Switch().start) + [
        _out(950, REVIEW), {"dir": "sleep", "s": 1.5},
        _turn_line("turn/started", "rv", "inProgress", root="rr"), _in({"id": 950, "result": {}}),
        _out(951, "turn/interrupt"), _in({"id": 951, "result": {}}),
        _turn_line("turn/completed", "rr", "interrupted")] + _then_turn_b())
    await s.ready(cwd=str(_repo(tmp_path)))
    await s.orch.run_command("review", "")
    ended = (await s.until(lambda e: isinstance(e, TurnEnded), timeout=10))[-1]
    assert ended.error == START_UNANSWERED
    await until(lambda: any(d == "in" and m.get("method") == "turn/completed" for d, m in s.wire), timeout=10)
    assert [m["params"] for m in _wrote(s, "turn/interrupt")] == [{"threadId": A, "turnId": "rv"}]
    await s.orch.send("second")  # settled within its bound: turns start again
    second = (await s.until(lambda e: isinstance(e, TurnEnded), timeout=10))[-1]
    assert (second.turn_id, second.status) == ("t2", "completed")
    assert Notice(STRAY_GIVEN_UP) not in s.events
    await s.close()


async def test_a_start_never_settled_stops_blocking_at_its_bound_and_its_late_turn_is_still_stopped(
        tmp_path: Path, short_holds: None) -> None:
    """`switch`'s start-up; turn A's `turn/start`, never answered; past both bounds turn B's `turn/start`; then A's
    `turn/started` comes before B's reply, A is stopped, and B runs on its own lines."""
    s = Session(tmp_path, _startup(Switch().start) + [
        _out(950, "turn/start"), _out(952, "turn/start"),
        _turn_line("turn/started", "ta", "inProgress"), _out(951, "turn/interrupt"), _in({"id": 951, "result": {}}),
        _in({"id": 952, "result": {"turn": {"id": "tb"}}}), _turn_line("turn/started", "tb", "inProgress"),
        _turn_line("turn/completed", "ta", "interrupted"), _turn_line("turn/completed", "tb", "completed"),
        {"dir": "hang"}])
    await s.ready()
    await s.orch.send("first")
    await s.until(lambda e: isinstance(e, TurnEnded), timeout=5)
    await s.until(lambda e: e == Notice(STRAY_GIVEN_UP), timeout=5)
    await s.orch.send("second")
    second = (await s.until(lambda e: isinstance(e, TurnEnded), timeout=10))[-1]
    assert (second.turn_id, second.status) == ("t2", "completed")
    assert [m["params"] for m in _wrote(s, "turn/interrupt")] == [{"threadId": A, "turnId": "ta"}]
    await s.close()


async def test_a_rename_answered_after_its_bound_is_not_confirmed_then_shows_the_name_with_no_second_outcome(
        tmp_path: Path, short_holds: None) -> None:
    """`switch`'s start-up; `thread/name/set` answered `{}` only after its bound (made up)."""
    s = Session(tmp_path, _startup(Switch().start) + [_out(960, RENAME), {"dir": "sleep", "s": 1.6},
                                                     _in({"id": 960, "result": {}}), MARK])
    await s.ready()
    await s.orch.run_command("rename", "river")
    got = await s.until(_marked, timeout=5)
    assert _of(s.events, CallFailed) == [CallFailed("run_command", RENAME_UNCONFIRMED.format(name="river"))]
    late = [e for e in got if isinstance(e, SessionReady)]
    assert late and late[-1].name == "river"
    assert not [e for e in s.events if isinstance(e, Notice) and e.command == "rename"]
    await s.close()

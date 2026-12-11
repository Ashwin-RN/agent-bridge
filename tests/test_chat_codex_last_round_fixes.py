"""Fixes of the reviews of 6f14494 on the Codex route: a start given up on is settled before any turn starts again,
picker pages and `/rename` each end in one outcome whatever comes first, and a command's own line names it.

The adapter tests play variants of sanitised captures of Codex 0.172.0 through `tests/rpc_standin.py`; none starts
the real CLI. Lines marked "made up" were never recorded: the orders they play were not captured. A test that sets
`_closing` itself plays a reply or a bound that comes while `close()` runs, a window too short to hit from outside.
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Any

import pytest
from test_chat_codex import MARK, Session, _marked, _of, until
from test_chat_codex_mode_gate import _held_git
from test_chat_codex_mode_holds import _startup
from test_chat_codex_review import _repo
from test_chat_codex_sessions import A, Picker, Switch

from agent_bridge.chat import codex as codex_adapter
from agent_bridge.chat.codex import (
    LIST_ENDED,
    LIST_UNANSWERED,
    NAMED,
    RENAME,
    RENAME_ENDED,
    RENAME_LEFT,
    RENAME_UNCONFIRMED,
    START_UNANSWERED,
    STRAY_WAIT,
)
from agent_bridge.chat.codex_review import REVIEW_SESSION_CHANGED
from agent_bridge.chat.contract import (
    CallFailed,
    Notice,
    NotNow,
    SessionList,
    SessionReady,
    TurnEnded,
    TurnStarted,
)
from agent_bridge.chat.rpc import Reply


@pytest.fixture
def short_holds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(codex_adapter, "HOLD_SECONDS", 1.0, raising=False)


def _out(rid: int, method: str) -> dict[str, Any]:
    return {"dir": "out", "msg": {"id": rid, "method": method, "params": {}}}


def _in(msg: dict[str, Any]) -> dict[str, Any]:
    return {"dir": "in", "msg": msg}


def _turn_line(method: str, turn: str, status: str) -> dict[str, Any]:
    return _in({"method": method, "params": {"threadId": A, "turn": {"id": turn, "status": status}}})


def _wrote(s: Session, method: str) -> list[dict[str, Any]]:
    return [m for d, m in s.wire if d == "out" and m.get("method") == method]


# --- 1. a start given up on is never taken for a later turn ---------------------------------------------------------


async def test_a_start_codex_takes_after_its_bound_is_stopped_and_never_taken_for_the_next_turn(
        tmp_path: Path, short_holds: None) -> None:
    """Composed: `switch`'s start-up on A; turn A's `turn/start`, answered only after its bound with its
    `turn/started` and reply (made up); its `turn/interrupt` and `turn/completed` (interrupted); then turn B's
    `turn/start`, reply and lines (made up)."""
    s = Session(tmp_path, _startup(Switch().start) + [
        _out(950, "turn/start"), {"dir": "sleep", "s": 2.5},
        _turn_line("turn/started", "ta", "inProgress"), _in({"id": 950, "result": {"turn": {"id": "ta"}}}),
        _out(951, "turn/interrupt"), _in({"id": 951, "result": {}}), _turn_line("turn/completed", "ta", "interrupted"),
        _out(952, "turn/start"), _in({"id": 952, "result": {"turn": {"id": "tb"}}}),
        _turn_line("turn/started", "tb", "inProgress"), _turn_line("turn/completed", "tb", "completed"),
        {"dir": "hang"}])
    await s.ready()
    await s.orch.send("first")
    first = (await s.until(lambda e: isinstance(e, TurnEnded), timeout=5))[-1]
    assert (first.status, first.error, first.taken) == ("failed", START_UNANSWERED, False)
    with pytest.raises(NotNow, match=re.escape(STRAY_WAIT)):
        await s.orch.send("second")
    await until(lambda: any(d == "in" and m.get("method") == "turn/completed" for d, m in s.wire), timeout=10)
    assert [m["params"] for m in _wrote(s, "turn/interrupt")] == [{"threadId": A, "turnId": "ta"}]
    await s.orch.send("second")
    second = (await s.until(lambda e: isinstance(e, TurnEnded), timeout=10))[-1]
    assert (second.turn_id, second.status, second.taken) == ("t2", "completed", True)
    await s.close()


@pytest.mark.parametrize("settles", ["reply", "turn_started"])
async def test_a_start_given_up_on_is_settled_by_its_reply_or_its_turn_started_alone(
        tmp_path: Path, short_holds: None, settles: str) -> None:
    """As above, with only one of the two late lines that name turn A (made up): its reply, or its `turn/started`
    (its reply then never comes). Either alone is enough to stop turn A and start turns again."""
    named = ([_in({"id": 950, "result": {"turn": {"id": "ta"}}})] if settles == "reply"
             else [_turn_line("turn/started", "ta", "inProgress")])
    s = Session(tmp_path, _startup(Switch().start) + [_out(950, "turn/start"), {"dir": "sleep", "s": 2.0}] + named + [
        _out(951, "turn/interrupt"), _in({"id": 951, "result": {}}), _turn_line("turn/completed", "ta", "interrupted"),
        _out(952, "turn/start"), _in({"id": 952, "result": {"turn": {"id": "tb"}}}),
        _turn_line("turn/started", "tb", "inProgress"), _turn_line("turn/completed", "tb", "completed"),
        {"dir": "hang"}])
    await s.ready()
    await s.orch.send("first")
    await s.until(lambda e: isinstance(e, TurnEnded), timeout=5)
    await until(lambda: any(d == "in" and m.get("method") == "turn/completed" for d, m in s.wire), timeout=10)
    assert [m["params"] for m in _wrote(s, "turn/interrupt")] == [{"threadId": A, "turnId": "ta"}]
    await s.orch.send("second")
    second = (await s.until(lambda e: isinstance(e, TurnEnded), timeout=10))[-1]
    assert (second.turn_id, second.status) == ("t2", "completed")
    await s.close()


# --- 2 and 5. a picker page: whatever comes first, one outcome ------------------------------------------------------


def _picker_pending(s: Session) -> Any:
    peer = s.orch._peer
    assert peer is not None
    return next(p for p in peer._pending.values() if p.method == "thread/list")


async def test_a_picker_page_answered_while_closing_still_ends_in_one_call_failed(tmp_path: Path) -> None:
    """Composed: `picker`'s start-up with F; its first `thread/list` read and never answered; its reply played
    here while `close()` runs."""
    pk = Picker()
    s = Session(tmp_path, pk.base + pk.list_first[:1])
    await s.ready()
    await s.orch.list_sessions()
    await until(lambda: bool(_wrote(s, "thread/list")))
    pending = _picker_pending(s)
    s.orch._closing = True
    pending.on_reply(Reply(result={"data": [], "nextCursor": None}))
    s.orch._closing = False
    rest = await s.close()
    assert _of(rest, CallFailed) == [CallFailed("list_sessions", LIST_ENDED)] and not _of(rest, SessionList)


async def test_a_picker_pages_bound_passing_while_closing_still_ends_it_in_one_call_failed(
        tmp_path: Path, short_holds: None) -> None:
    """Composed: `picker`'s start-up with F; its first `thread/list` read and never answered; its bound passes
    while `close()` runs (set here)."""
    pk = Picker()
    s = Session(tmp_path, pk.base + pk.list_first[:1])
    await s.ready()
    await s.orch.list_sessions()
    s.orch._closing = True
    await asyncio.sleep(1.4)
    s.orch._closing = False
    rest = await s.close()
    assert _of(s.events, CallFailed) == [CallFailed("list_sessions", LIST_ENDED)]
    assert _of(rest, CallFailed) == [CallFailed("list_sessions", LIST_ENDED)]


async def test_a_picker_page_that_comes_after_its_bound_is_dropped(tmp_path: Path, short_holds: None) -> None:
    """Composed: `picker`'s start-up with F; its first `thread/list` answered as recorded, after the bound."""
    pk = Picker()
    s = Session(tmp_path, pk.base + pk.list_first[:1] + [{"dir": "sleep", "s": 1.6}] + pk.list_first[1:] + [MARK])
    await s.ready()
    await s.orch.list_sessions()
    await s.until(_marked, timeout=5)
    assert _of(s.events, CallFailed) == [CallFailed("list_sessions", LIST_UNANSWERED)]
    assert not _of(s.events, SessionList)
    await s.close()


# --- 3. /rename: one outcome whatever comes first; the command's lines name it --------------------------------------


async def test_a_rename_codex_never_answers_is_refused_at_the_bound(tmp_path: Path, short_holds: None) -> None:
    """Composed: `switch`'s start-up on A; `thread/name/set` read and never answered."""
    s = Session(tmp_path, _startup(Switch().start) + [_out(960, RENAME), {"dir": "hang"}])
    await s.ready()
    await s.orch.run_command("rename", "river")
    got = await s.until(lambda e: isinstance(e, CallFailed), timeout=5)
    assert got[-1] == CallFailed("run_command", RENAME_UNCONFIRMED.format(name="river"))
    await s.close()


async def test_close_while_a_rename_is_on_its_way_refuses_it_once(tmp_path: Path) -> None:
    """Composed: `switch`'s start-up on A; `thread/name/set` read and never answered."""
    s = Session(tmp_path, _startup(Switch().start) + [_out(960, RENAME)])
    await s.ready()
    await s.orch.run_command("rename", "river")
    rest = await s.close()
    assert _of(rest, CallFailed) == [CallFailed("run_command", RENAME_ENDED)]


async def test_a_rename_unanswered_when_the_window_moves_to_another_session_is_refused_once(tmp_path: Path) -> None:
    """Composed: `switch`'s start-up and turn on A; `thread/name/set` read and never answered; then B's
    `thread/start` with its lines and the unsubscribe of A."""
    sw = Switch()
    s = Session(tmp_path, sw.start + [_out(960, RENAME)] + sw.fresh + sw.unsubscribe)
    await s.ready()
    await s.turn("Reply with the single word alpha.")
    await s.orch.run_command("rename", "river")
    await until(lambda: bool(_wrote(s, RENAME)))
    await s.orch.new_session()
    await s.until(lambda e: isinstance(e, SessionReady) and e.session_id != A, timeout=10)
    assert _of(s.events, CallFailed) == [CallFailed("run_command", RENAME_LEFT)]
    rest = await s.close()
    assert not _of(rest, CallFailed)


async def test_the_rename_line_names_its_command(tmp_path: Path) -> None:
    """`rename`: the first `thread/name/set`, answered `{}`."""
    s = Session(tmp_path, "rename")
    await s.ready()
    await s.orch.run_command("rename", "river notes")
    said = (await s.until(lambda e: isinstance(e, Notice)))[-1]
    assert said == Notice(NAMED.format(name="river notes")) and said.command == "rename"
    await s.close()


async def test_the_line_of_a_review_whose_session_changed_names_its_command(tmp_path: Path) -> None:
    """As `test_review_whose_session_was_switched_during_the_check_writes_nothing_and_says_so`: `switch`'s start-up
    on A, then B's `thread/start`, its lines and the unsubscribe of A, while `/review`'s git check is held."""
    sw = Switch()
    git, flag = _held_git(tmp_path)
    s = Session(tmp_path, _startup(sw.start) + sw.fresh + sw.unsubscribe + [MARK], git_command=git,
                git_check_seconds=60)
    await s.ready(cwd=str(_repo(tmp_path)))
    review = asyncio.create_task(s.orch.run_command("review", ""))
    await asyncio.sleep(0)
    await s.orch.new_session()
    await s.until(lambda e: isinstance(e, SessionReady))
    await s.until(_marked)
    flag.write_text("go", encoding="utf-8")
    await asyncio.wait_for(review, 30)
    said = (await s.until(lambda e: isinstance(e, (Notice, TurnStarted))))[-1]
    assert said == Notice(REVIEW_SESSION_CHANGED) and said.command == "review"
    await s.close()

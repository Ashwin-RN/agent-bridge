"""Fixes of the reviews of 6f14494 on the Codex route: picker pages and `/rename` each end in one outcome whatever
comes first.

The adapter tests play variants of sanitised captures of Codex 0.172.0 through `tests/rpc_standin.py`; none starts
the real CLI. Lines marked "made up" were never recorded: the orders they play were not captured. A test that sets
`_closing` itself plays a reply or a bound that comes while `close()` runs, a window too short to hit from outside.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from test_chat_codex import MARK, Session, _marked, _of, until
from test_chat_codex_mode_holds import _startup
from test_chat_codex_sessions import A, Picker, Switch

from agent_bridge.chat import codex as codex_adapter
from agent_bridge.chat.codex import (
    LIST_ENDED,
    LIST_UNANSWERED,
    RENAME,
    RENAME_ENDED,
    RENAME_LEFT,
)
from agent_bridge.chat.contract import (
    CallFailed,
    SessionEnded,
    SessionList,
    SessionReady,
)
from agent_bridge.chat.rpc import Reply


@pytest.fixture
def short_holds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(codex_adapter, "HOLD_SECONDS", 1.0, raising=False)


def _out(rid: int, method: str) -> dict[str, Any]:
    return {"dir": "out", "msg": {"id": rid, "method": method, "params": {}}}


def _wrote(s: Session, method: str) -> list[dict[str, Any]]:
    return [m for d, m in s.wire if d == "out" and m.get("method") == method]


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


async def test_close_while_a_picker_page_is_on_its_way_ends_it_in_one_call_failed_before_session_ended(
        tmp_path: Path) -> None:
    """Composed: `picker`'s start-up with F; its first `thread/list` read and never answered."""
    pk = Picker()
    s = Session(tmp_path, pk.base + pk.list_first[:1])
    await s.ready()
    await s.orch.list_sessions()
    rest = await s.close()
    assert [e for e in rest if isinstance(e, (CallFailed, SessionEnded))][:-1] == [
        CallFailed("list_sessions", LIST_ENDED)]
    assert isinstance(rest[-1], SessionEnded)



# --- 3. /rename: one outcome whatever comes first ------------------------------------------------------------------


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

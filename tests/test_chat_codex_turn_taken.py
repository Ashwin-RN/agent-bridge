"""`TurnEnded.taken` on the Codex route: False for a turn whose start Codex never took (its write lost), True for one
Codex took. Plays sanitised captures of Codex 0.172.0 through `tests/rpc_standin.py`; no real CLI starts."""

from __future__ import annotations

from pathlib import Path

import pytest
from test_chat_codex import RIVERS, Session, _of
from test_chat_codex_mode_holds import _startup
from test_chat_codex_sessions import Switch

from agent_bridge.chat.contract import TurnEnded
from agent_bridge.chat.rpc import RpcClosed

TURN_START = {"dir": "out", "msg": {"id": 950, "method": "turn/start", "params": {}}}


async def test_a_turn_whose_start_was_lost_was_not_taken(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Composed: `switch`'s start-up; the `turn/start` read, then nothing. The pipe reports the write lost (made
    here)."""
    s = Session(tmp_path, _startup(Switch().start) + [TURN_START, {"dir": "hang"}])
    await s.ready()
    peer = s.orch._peer
    assert peer is not None

    async def lost() -> None:
        raise RpcClosed("Codex is not reading its input: [Errno 32] Broken pipe")

    monkeypatch.setattr(peer, "_drain", lost)
    await s.orch.send("hi")
    ended = (await s.until(lambda e: isinstance(e, TurnEnded), timeout=10))[-1]
    assert (ended.status, ended.taken) == ("failed", False)
    await s.close()


async def test_a_turn_codex_took_was_taken(tmp_path: Path) -> None:
    """`stream`: one recorded turn."""
    s = Session(tmp_path, "stream")
    await s.ready()
    events = await s.turn(RIVERS)
    assert [e.taken for e in _of(events, TurnEnded)] == [True]
    await s.close()

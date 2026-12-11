"""A fix of sol's review of 7ea12cf on the Codex route: a `/rename` answered after its bound is not confirmed, and a
late success still shows the name.

The test plays a made-up reply (the order was never recorded) after sanitised captures of Codex 0.172.0's start-up,
through `tests/rpc_standin.py`; it starts no real CLI.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from test_chat_codex import MARK, Session, _marked, _of
from test_chat_codex_mode_holds import _startup
from test_chat_codex_sessions import Switch

from agent_bridge.chat import codex as codex_adapter
from agent_bridge.chat.codex import RENAME, RENAME_UNCONFIRMED
from agent_bridge.chat.contract import CallFailed, Notice, SessionReady


@pytest.fixture
def short_holds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(codex_adapter, "HOLD_SECONDS", 1.0, raising=False)


def _out(rid: int, method: str) -> dict[str, Any]:
    return {"dir": "out", "msg": {"id": rid, "method": method, "params": {}}}


def _in(msg: dict[str, Any]) -> dict[str, Any]:
    return {"dir": "in", "msg": msg}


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

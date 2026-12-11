"""Codex route: `read_limits()` (contract rule 15) over `account/rateLimits/read`.

Composed from the recordings of Codex 0.172.0: the start-up of `usage` (everything before its turn), then its
`account/rateLimits/read` call and reply, altered where a test says so; the switch test puts that call around the
fresh session `switch` starts, as `test_chat_codex_sessions` cuts it. The stand-in matches lines by method only.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest
from test_chat_codex import Session, _at, _method, _of, _steps
from test_chat_codex_resume import _call
from test_chat_codex_sessions import B, Switch, _is_ready

from agent_bridge.chat.codex import LIMITS_BUSY, LIMITS_ENDED, LIMITS_REFUSED, LIMITS_UNANSWERED
from agent_bridge.chat.contract import Busy, CallFailed, RateLimit, SessionEnded, SessionReady, UsageUpdated

READ = "account/rateLimits/read"
LABELLED = (RateLimit("5h", 12.0, "2027-01-15T08:00:00+00:00", label="5-hour window"),
            RateLimit("weekly", 34.0, "2027-01-21T02:53:20+00:00", label="Week"))


def _start() -> list[dict[str, Any]]:
    """`usage` up to its first `turn/start`: the handshake, the thread and its servers."""
    steps = _steps("usage")
    return copy.deepcopy(steps[:_at(steps, _method("turn/start"))])


def _read() -> list[dict[str, Any]]:
    """The recorded `account/rateLimits/read` call and its reply, as two steps."""
    return _call(_steps("usage"), READ)


def _marked(event: Any) -> bool:
    return isinstance(event, UsageUpdated) and event.answers == "read_limits"


async def test_the_read_answers_with_every_window_labelled_and_marked(tmp_path: Path) -> None:
    s = Session(tmp_path, _start() + _read())
    await s.ready()
    await s.orch.read_limits()
    got = await s.until(_marked)
    assert got and _marked(got[-1]), got
    assert s.params(READ) == [{}]
    assert got[-1] == UsageUpdated(limits=LABELLED)  # the context is not folded in: the limits alone
    assert [limit.label for limit in got[-1].limits] == ["5-hour window", "Week"]
    assert s.records("mismatch") == []
    await s.close()


async def test_a_provider_with_no_windows_answers_with_none(tmp_path: Path) -> None:
    ask, reply = _read()
    reply["msg"]["result"] = {"rateLimits": None}
    s = Session(tmp_path, _start() + [ask, reply])
    await s.ready()
    await s.orch.read_limits()
    got = await s.until(_marked)
    assert got and _marked(got[-1]) and got[-1].limits == ()
    await s.close()


async def test_an_error_reply_is_the_reads_call_failed(tmp_path: Path) -> None:
    ask, reply = _read()
    reply["msg"] = {"id": reply["msg"]["id"], "error": {
        "code": -32600, "message": "codex account authentication required to read rate limits"}}
    s = Session(tmp_path, _start() + [ask, reply])
    await s.ready()
    await s.orch.read_limits()
    got = await s.until(lambda e: isinstance(e, CallFailed))
    assert got[-1] == CallFailed("read_limits", LIMITS_REFUSED.format(
        message="codex account authentication required to read rate limits"))
    assert not [e for e in got if _marked(e)]
    await s.close()


async def test_a_reply_that_does_not_come_within_the_bound_fails_the_read_once(tmp_path: Path) -> None:
    ask, reply = _read()
    s = Session(tmp_path, _start() + [ask, {"dir": "sleep", "s": 2.5}, reply], hold_seconds=1.0)
    await s.ready()
    await s.orch.read_limits()
    got = await s.until(lambda e: isinstance(e, CallFailed))
    assert got[-1] == CallFailed("read_limits", LIMITS_UNANSWERED.format(seconds=1.0))
    late = await s.until(_marked, timeout=3.0)  # the reply that comes later is not a second outcome
    assert not [e for e in late if _marked(e) or isinstance(e, CallFailed)]
    await s.close()


async def test_a_read_on_its_way_at_close_fails_before_session_ended(tmp_path: Path) -> None:
    s = Session(tmp_path, _start() + _read()[:1])
    await s.ready()
    await s.orch.read_limits()
    rest = await s.close()
    ends = [e for e in rest if isinstance(e, (CallFailed, SessionEnded)) or _marked(e)]
    assert ends == [CallFailed("read_limits", LIMITS_ENDED), rest[-1]] and isinstance(rest[-1], SessionEnded)


async def test_a_read_on_its_way_when_codex_exits_fails_before_session_ended(tmp_path: Path) -> None:
    s = Session(tmp_path, _start() + _read()[:1] + [{"dir": "exit", "code": 3}])
    await s.ready()
    await s.orch.read_limits()
    got = await s.until(lambda e: isinstance(e, SessionEnded))
    ends = [e for e in got if isinstance(e, (CallFailed, SessionEnded)) or _marked(e)]
    assert ends == [CallFailed("read_limits", LIMITS_ENDED), got[-1]] and got[-1].reason == "crashed"
    await s.close()


async def test_a_second_read_while_one_is_on_its_way_is_busy(tmp_path: Path) -> None:
    ask, reply = _read()
    s = Session(tmp_path, _start() + [ask, {"dir": "sleep", "s": 0.5}, reply])
    await s.ready()
    await s.orch.read_limits()
    with pytest.raises(Busy, match=LIMITS_BUSY):
        await s.orch.read_limits()
    got = await s.until(_marked)
    assert got and _marked(got[-1])
    assert len(s.params(READ)) == 1
    await s.close()


async def test_a_switch_of_session_neither_cancels_the_read_nor_drops_its_answer(tmp_path: Path) -> None:
    """Composed: `switch` start-up and turn on A; the read written, then B's `thread/start` and its lines, the
    unsubscribe of A, and only then the read's reply."""
    sw = Switch()
    ask, reply = _read()
    s = Session(tmp_path, sw.start + [ask] + sw.fresh + sw.unsubscribe + [reply])
    await s.ready()
    await s.turn("Reply with the single word alpha.")
    await s.orch.read_limits()
    await s.orch.new_session()
    switched = await s.until(_is_ready(B))
    assert switched and isinstance(switched[-1], SessionReady) and not [e for e in switched if _marked(e)]
    got = await s.until(_marked)
    assert got and _marked(got[-1]) and got[-1].limits == LABELLED
    assert not _of(got, CallFailed)
    await s.close()

"""`/usage` after its reviews: an outcome goes to the panel of the call it belongs to, Claude Code's read has its
bound from before its line is written and one outcome whatever the reply holds, and Codex's windows are labelled by
the length Codex reports. The agy cases are in `test_chat_agy_limits.py`, beside the stand-in they use.
"""

from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path
from typing import Any

import pytest
from test_chat_agy_limits import ANSWER as AGY_ANSWER
from test_chat_claude import Session as ClaudeSession
from test_chat_claude import _ready
from test_chat_claude_limits import ROWS, _body, _reply, _steps_with
from test_chat_codex import Session as CodexSession
from test_chat_codex_limits import _read, _start

import agent_bridge.chat.claude as claude_module
from agent_bridge.chat.agy import agy_limits
from agent_bridge.chat.claude import LIMITS_BUSY, LIMITS_UNANSWERED, LIMITS_UNREADABLE
from agent_bridge.chat.codex import LIMITS_REFUSED
from agent_bridge.chat.codex import LIMITS_UNREADABLE as CODEX_UNREADABLE
from agent_bridge.chat.contract import Busy, CallFailed, Notice, RateLimit, TurnEnded, UsageUpdated


def _marked(event: Any) -> bool:
    return isinstance(event, UsageUpdated) and event.answers == "read_limits"


# --- agy ------------------------------------------------------------------------------------------------------------


def test_agy_buckets_with_no_id_stay_apart_by_their_group() -> None:
    answer = copy.deepcopy(AGY_ANSWER)
    for group in answer["command"]["data"]["groups"]:
        for bucket in group["buckets"]:
            del bucket["id"]
    outcome = agy_limits(json.dumps(answer))
    assert isinstance(outcome, UsageUpdated)
    names = [limit.name for limit in outcome.limits]
    assert len(names) == 3 and len(set(names)) == 3, names
    assert all(limit.label == limit.name for limit in outcome.limits)
    assert {name.split(":")[0] for name in names} == {"Gemini Models", "Claude and GPT models"}


# --- Claude Code ----------------------------------------------------------------------------------------------------


async def test_claudes_read_has_its_bound_while_its_line_is_still_being_written(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A Claude Code that has stopped reading its input holds the write (here: a write that never returns). The
    call still gets its one outcome at the bound, and the next read is not Busy for good."""
    s = ClaudeSession(tmp_path, _steps_with(), limits_seconds=0.3)
    await _ready(s)
    real, held = s.orch._write, asyncio.Event()

    async def never(obj: dict[str, Any]) -> None:
        await held.wait()

    monkeypatch.setattr(s.orch, "_write", never)
    call = asyncio.ensure_future(s.orch.read_limits())
    got = await s.until(lambda e: isinstance(e, CallFailed))
    assert got[-1] == CallFailed("read_limits", LIMITS_UNANSWERED.format(seconds=0.3))
    assert not call.done()  # the write is still held
    call.cancel()
    await asyncio.gather(call, return_exceptions=True)
    monkeypatch.setattr(s.orch, "_write", real)
    await s.orch.read_limits()  # not Busy: nothing was left waiting
    with pytest.raises(Busy, match=LIMITS_BUSY):
        await s.orch.read_limits()
    await s.close()


async def test_a_write_given_up_before_the_bound_leaves_nothing_waiting(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    s = ClaudeSession(tmp_path, _steps_with(), limits_seconds=30.0)
    await _ready(s)
    real, held = s.orch._write, asyncio.Event()

    async def never(obj: dict[str, Any]) -> None:
        await held.wait()

    monkeypatch.setattr(s.orch, "_write", never)
    call = asyncio.ensure_future(s.orch.read_limits())
    await asyncio.sleep(0.05)
    call.cancel()
    await asyncio.gather(call, return_exceptions=True)
    monkeypatch.setattr(s.orch, "_write", real)
    await s.orch.read_limits()  # not Busy
    assert s.orch._limits_timer is not None  # the second read's own bound, not a leftover of the first
    await s.close()


async def test_a_claude_reply_abc_cannot_read_is_the_reads_one_outcome(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(body: Any) -> tuple[RateLimit, ...]:
        raise ValueError("a shape nobody saw")

    monkeypatch.setattr(claude_module, "claude_limits", broken)
    s = ClaudeSession(tmp_path, _steps_with(_reply(_body(ROWS))))
    await _ready(s)
    await s.orch.read_limits()
    got = await s.until(lambda e: isinstance(e, CallFailed) or _marked(e))
    assert got[-1] == CallFailed("read_limits", LIMITS_UNREADABLE)
    await s.orch.read_limits()  # and the next read is taken
    await s.close()


@pytest.mark.parametrize("response", [
    None, [], "usage", {"rate_limits": []}, {"rate_limits": {"limits": "none"}},
    {"rate_limits_available": True, "rate_limits": {"limits": [5, "x", None, [], {"kind": "session"}]}},
], ids=["null", "list", "text", "limits_a_list", "rows_a_text", "rows_of_anything"])
async def test_a_claude_reply_of_any_shape_is_exactly_one_outcome(tmp_path: Path, response: Any) -> None:
    """Whatever Claude Code answers with, the read ends once, and the next one is taken."""
    s = ClaudeSession(tmp_path, _steps_with(_reply(response)))
    await _ready(s)
    await s.orch.read_limits()
    await s.until(lambda e: isinstance(e, CallFailed) or _marked(e))
    await s.orch.read_limits()  # not Busy: the first was settled
    await asyncio.sleep(0.2)
    outcomes = [e for e in s.events if isinstance(e, CallFailed) or _marked(e)]
    assert len(outcomes) == 1 and _marked(outcomes[0]) and outcomes[0].limits == ()
    await s.close()


async def test_a_number_or_a_time_no_window_can_have_is_left_out_and_the_rest_is_read(tmp_path: Path) -> None:
    rows = [
        {"kind": "session", "percent": 10 ** 400, "severity": "normal", "resets_at": None},  # too large for a float
        {"kind": "weekly_scoped", "percent": float("inf"), "severity": "normal",
         "scope": {"model": {"display_name": "Opus"}}},
        {"kind": "weekly_all", "percent": 41, "severity": "normal", "resets_at": "9999-12-31T23:59:59-23:59"},
    ]
    s = ClaudeSession(tmp_path, _steps_with(_reply(_body(rows))))
    await _ready(s)
    await s.orch.read_limits()
    got = await s.until(lambda e: isinstance(e, CallFailed) or _marked(e))
    assert _marked(got[-1])
    assert got[-1].limits == (RateLimit("seven_day", 41.0, None, None, "Week, all models"),)
    await s.close()


# --- Codex ----------------------------------------------------------------------------------------------------------


async def test_codex_windows_are_labelled_by_the_length_codex_reports(tmp_path: Path) -> None:
    """The recorded reply, its windows given other lengths: an hour is not called a 5-hour window."""
    ask, reply = _read()
    limits = reply["msg"]["result"]["rateLimits"]
    limits["primary"]["windowDurationMins"] = 60
    limits["secondary"]["windowDurationMins"] = 43200  # 30 days
    reply["msg"]["result"]["rateLimitsByLimitId"] = {"codex": dict(limits)}
    s = CodexSession(tmp_path, _start() + [ask, reply])
    await s.ready()
    await s.orch.read_limits()
    got = await s.until(_marked)
    assert [limit.label for limit in got[-1].limits] == ["1-hour window", "30-day window"]
    await s.close()


async def test_a_codex_reply_abc_cannot_read_is_the_reads_one_outcome(tmp_path: Path) -> None:
    ask, reply = _read()
    reply["msg"]["result"]["rateLimits"]["primary"]["usedPercent"] = 10 ** 400  # no float can hold it
    s = CodexSession(tmp_path, _start() + [ask, reply])
    await s.ready()
    await s.orch.read_limits()
    got = await s.until(lambda e: isinstance(e, CallFailed) or _marked(e))
    assert got[-1] == CallFailed("read_limits", LIMITS_REFUSED.format(message=CODEX_UNREADABLE))
    assert got[-1].message == "Codex did not report the limits: its answer was in a form abc cannot read"
    assert not [e for e in s.events if isinstance(e, Notice) and "could not read" in e.text]
    await s.close()


async def test_a_limit_under_another_id_is_shown_with_its_own_name(tmp_path: Path) -> None:
    ask, reply = _read()
    result = reply["msg"]["result"]
    result["rateLimitsByLimitId"]["codex_other"] = {
        "limitId": "codex_other", "limitName": "Other model",
        "primary": {"usedPercent": 50, "windowDurationMins": 300, "resetsAt": 1800000000}, "secondary": None}
    s = CodexSession(tmp_path, _start() + [ask, reply])
    await s.ready()
    await s.orch.read_limits()
    got = await s.until(_marked)
    assert [(limit.name, limit.label, limit.used_percent) for limit in got[-1].limits] == [
        ("5h", "5-hour window", 12.0), ("weekly", "Week", 34.0),
        ("Other model:5h", "Other model: 5-hour window", 50.0)]
    await s.close()


async def test_a_turn_of_several_requests_reports_the_turns_counts_not_its_last_requests(tmp_path: Path) -> None:
    """The recording `bridge_run`: one turn, three model requests. Codex's `last` is the third request alone; the
    turn used what the thread's `total` grew by."""
    from test_chat_codex import _choose, _steps, _turn_answering

    s = CodexSession(tmp_path, _steps("bridge_run"))
    await s.ready()
    events = await _turn_answering(s, "go", _choose("allow", "allow"))
    end = events[-1]
    assert isinstance(end, TurnEnded) and end.status == "completed"
    tokens = [e.tokens for e in events if isinstance(e, UsageUpdated) and e.tokens]
    assert [t["outputTokens"] for t in tokens] == [117, 231, 247]  # the turn so far, at each request
    assert tokens[-1] == {"totalTokens": 58576, "inputTokens": 58329, "cachedInputTokens": 37504,
                          "cacheWriteInputTokens": 0, "outputTokens": 247, "reasoningOutputTokens": 0}
    assert end.usage["outputTokens"] == 16  # the last request's, as before
    assert {e.context_used for e in events if isinstance(e, UsageUpdated) and e.tokens} == {17473, 20352, 20751}
    await s.close()

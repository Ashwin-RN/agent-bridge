"""Claude Code route: `read_limits()` (contract rule 15) over `get_usage`, and the labels of the windows Claude Code
pushes itself.

Played over `tests/chat_standin.py`. The `get_usage` reply is hand-composed in the shape the brief gives from a real
Claude Code 2.1.345 session (made-up numbers and times), after the `initialize` exchange of the `stream` recording;
no real Claude Code is started.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest
from test_chat_claude import Session, _of, _ready, _steps

from agent_bridge.chat.claude import LIMITS_BUSY, LIMITS_ENDED, LIMITS_UNANSWERED
from agent_bridge.chat.contract import Busy, CallFailed, RateLimit, SessionEnded, UsageUpdated

ASK = {"type": "control_request", "request_id": "probe_9", "request": {"subtype": "get_usage", "skip_behaviors": True}}
RESETS = "2027-01-16T19:02:17.123456+00:00"
ROWS = [
    {"kind": "session", "group": "session", "percent": 12, "percent_precise": 12.4, "severity": "normal",
     "resets_at": "2027-01-15T08:00:00.000000+00:00", "scope": None, "is_active": True},
    {"kind": "weekly_all", "group": "weekly", "percent": 41, "percent_precise": 41.37, "severity": "normal",
     "resets_at": RESETS, "scope": None, "is_active": True},
    {"kind": "weekly_scoped", "group": "weekly", "percent": 63, "percent_precise": 63.02, "severity": "warning",
     "resets_at": RESETS, "scope": {"model": {"id": None, "display_name": "Opus"}, "surface": None},
     "is_active": False},
    {"kind": "weekly_scoped", "group": "weekly", "percent": 5, "severity": "normal", "resets_at": None,
     "scope": {"model": {"id": None, "display_name": "Sonnet 5.5"}, "surface": None}},
    {"kind": "monthly_spend", "group": "spend", "percent": 7, "severity": "normal", "resets_at": None},
    {"kind": "weekly_scoped", "group": "weekly", "percent": None, "percent_precise": None, "severity": "normal"},
]


def _body(rows: list[dict[str, Any]], *, available: bool = True) -> dict[str, Any]:
    return {"session": {"total_cost_usd": 0.0421, "total_api_duration_ms": 5120, "total_duration_ms": 30110,
                        "total_lines_added": 0, "total_lines_removed": 0, "model_usage": {}},
            "subscription_type": "max", "rate_limits_available": available,
            "rate_limits": {"five_hour": None, "seven_day": {"utilization": 41, "utilization_precise": 41.37,
                                                             "resets_at": RESETS},
                            "seven_day_opus": None, "seven_day_sonnet": None, "extra_usage": {"is_enabled": False},
                            "limits": rows, "model_scoped": []}}


def _reply(body: dict[str, Any] | None = None, *, error: str | None = None) -> dict[str, Any]:
    response: dict[str, Any] = ({"subtype": "error", "request_id": "probe_9", "error": error} if error is not None
                                else {"subtype": "success", "request_id": "probe_9", "response": body})
    return {"dir": "in", "msg": {"type": "control_response", "response": response}}


def _steps_with(*after: dict[str, Any]) -> list[dict[str, Any]]:
    """The `initialize` exchange of `stream`, then the `get_usage` request and what follows it."""
    return [*copy.deepcopy(_steps("stream")[:2]), {"dir": "out", "msg": ASK}, *after]


def _marked(event: Any) -> bool:
    return isinstance(event, UsageUpdated) and event.answers == "read_limits"


async def test_get_usage_rows_become_the_windows_with_their_names_and_labels(tmp_path: Path) -> None:
    s = Session(tmp_path, _steps_with(_reply(_body(ROWS))))
    await _ready(s)
    await s.orch.read_limits()
    got = await s.until(_marked)
    assert got and _marked(got[-1]), got
    assert s.requests("get_usage") == [{"subtype": "get_usage", "skip_behaviors": True}]
    assert got[-1].limits == (
        RateLimit("five_hour", 12.4, "2027-01-15T08:00:00+00:00", None, "5-hour session"),
        RateLimit("seven_day", 41.37, "2027-01-16T19:02:17+00:00", None, "Week, all models"),
        RateLimit("seven_day_opus", 63.02, "2027-01-16T19:02:17+00:00", "warning", "Week, Opus"),
        RateLimit("seven_day_sonnet_5_5", 5.0, None, None, "Week, Sonnet 5.5"),
        RateLimit("monthly_spend", 7.0, None, None, "monthly spend"),
    )  # the row with no percent is left out
    assert s.records("mismatch") == []
    await s.close()


@pytest.mark.parametrize("body", [_body(ROWS, available=False), _body([ROWS[-1]])], ids=["not_available", "no_row"])
async def test_limits_not_available_or_no_usable_row_is_an_answer_with_no_window(tmp_path: Path,
                                                                                  body: dict[str, Any]) -> None:
    s = Session(tmp_path, _steps_with(_reply(body)))
    await _ready(s)
    await s.orch.read_limits()
    got = await s.until(_marked)
    assert got and _marked(got[-1]) and got[-1].limits == ()
    await s.close()


async def test_an_error_reply_is_the_reads_call_failed(tmp_path: Path) -> None:
    s = Session(tmp_path, _steps_with(_reply(error="not now")))
    await _ready(s)
    await s.orch.read_limits()
    got = await s.until(lambda e: isinstance(e, CallFailed))
    assert got[-1] == CallFailed("read_limits", "Claude Code refused get_usage: not now")
    assert not [e for e in got if _marked(e)]
    await s.close()


async def test_a_reply_that_does_not_come_within_the_bound_fails_the_read_once(tmp_path: Path) -> None:
    s = Session(tmp_path, _steps_with({"dir": "sleep", "s": 1.0}, _reply(_body(ROWS))), limits_seconds=0.3)
    await _ready(s)
    await s.orch.read_limits()
    got = await s.until(lambda e: isinstance(e, CallFailed))
    assert got[-1] == CallFailed("read_limits", LIMITS_UNANSWERED.format(seconds=0.3))
    late = await s.until(_marked, timeout=1.5)  # the reply that comes later is not a second outcome
    assert not [e for e in late if _marked(e) or isinstance(e, CallFailed)]
    await s.close()


async def test_a_read_on_its_way_at_close_fails_before_session_ended(tmp_path: Path) -> None:
    s = Session(tmp_path, _steps_with())
    await _ready(s)
    await s.orch.read_limits()
    rest = await s.close()
    assert [e for e in rest if isinstance(e, (CallFailed, SessionEnded))][-2:] == [
        CallFailed("read_limits", LIMITS_ENDED), rest[-1]]
    assert isinstance(rest[-1], SessionEnded)


async def test_a_second_read_while_one_is_on_its_way_is_busy(tmp_path: Path) -> None:
    s = Session(tmp_path, _steps_with({"dir": "sleep", "s": 0.5}, _reply(_body(ROWS))))
    await _ready(s)
    await s.orch.read_limits()
    with pytest.raises(Busy, match=LIMITS_BUSY):
        await s.orch.read_limits()
    got = await s.until(_marked)
    assert got and _marked(got[-1])
    assert len(s.requests("get_usage")) == 1
    await s.close()


async def test_pushed_windows_carry_labels_for_the_ids_abc_knows(tmp_path: Path) -> None:
    steps = _steps("stream")
    event = next(st for st in steps if st["dir"] == "in" and st["msg"].get("type") == "rate_limit_event")
    unified = event["msg"]["rate_limit_info"]["unifiedWindows"]
    unified["seven_day_opus"] = {"utilization": 0.6, "resetsAt": 1796990400, "status": "allowed"}
    unified["monthly_extra"] = {"utilization": 0.1, "resetsAt": 1796990400, "status": "allowed"}
    s = Session(tmp_path, steps)
    await _ready(s)
    events = await s.turn("one paragraph")
    pushed = [e for e in _of(events, UsageUpdated) if e.limits][0]
    assert pushed.answers is None
    assert {limit.name: limit.label for limit in pushed.limits} == {
        "seven_day": "Week, all models", "seven_day_opus": "Week, Opus", "monthly_extra": None}
    await s.close()

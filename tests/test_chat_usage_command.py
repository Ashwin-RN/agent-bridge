"""`/usage` on the screen (contract rule 15), driven headless against `ScriptedOrchestrator`: one panel added at once
and filled in place as the answers come, the limits read on request, a read's answer replacing the windows known and
a pushed update merging by name, the last turn's tokens and cost kept for the session, and a session that has ended.
No test sleeps for a fixed time: each waits on a condition.
"""

from __future__ import annotations

import dataclasses
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from test_chat_app import CAPS, SIZE, plain, ready, rows, started, wait_until

from agent_bridge.chat.app import (
    BAR_CELLS,
    USAGE_ENDED,
    USAGE_NO_TURN,
    USAGE_NONE,
    USAGE_NOT_YET,
    USAGE_READING,
    ChatApp,
    readable_key,
    resets_text,
    usage_bar,
)
from agent_bridge.chat.contract import (
    Busy,
    CallFailed,
    Capabilities,
    RateLimit,
    SessionEnded,
    SessionOptions,
    SlashCommand,
    TurnEnded,
    TurnStarted,
    Unsupported,
    UsageUpdated,
)
from agent_bridge.chat.demo import demo_orchestrator
from agent_bridge.chat.scripted import LIMITS_ENDED, READING_LIMITS, ScriptedOrchestrator
from agent_bridge.chat.transcript import ErrorRow, NoticeRow, UsageRow

NOW = datetime(2027, 1, 15, 6, 0, tzinfo=timezone.utc).timestamp()
SOON = "2027-01-15T08:14:00+00:00"  # 2h 14m after NOW
LATER = "2027-01-18T10:00:00Z"
FIVE = RateLimit("five_hour", 12.4, SOON, label="5-hour session")
WEEK = RateLimit("seven_day", 63.0, LATER, status="warning", label="Week, all models")
ANSWER = UsageUpdated(limits=(FIVE, WEEK), answers="read_limits")
SESSIONS = dataclasses.replace(CAPS, sessions=True)


@pytest.fixture(autouse=True)
def _state_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    state = tmp_path / "state"
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(state))
    return state


def _app(caps: Capabilities = CAPS, turns: list | None = None, commands: tuple[SlashCommand, ...] = (),
         **scripted: object) -> tuple[ChatApp, ScriptedOrchestrator]:
    orch = ScriptedOrchestrator(ready(caps, commands), turns or [], **scripted)  # type: ignore[arg-type]
    app = ChatApp(orch, SessionOptions(cwd="/work"), tick=0.02)
    app.wall_clock = lambda: NOW
    return app, orch


def _panels(app: ChatApp) -> list[UsageRow]:
    return rows(app, UsageRow)


def _line(panel: UsageRow, key: str) -> str:
    """The value of the panel's line that starts with `key`."""
    for line in panel.text.splitlines()[1:]:
        if line.strip().startswith(key):
            return line.strip()[len(key):].strip()
    raise AssertionError(f"no line {key!r} in {panel.text!r}")


async def _usage(pilot, app: ChatApp, count: int = 1) -> UsageRow:
    await pilot.press(*"/usage", "enter")
    await wait_until(pilot, lambda: len(_panels(app)) == count)
    return _panels(app)[-1]


# --- the stand-in and the demo ------------------------------------------------------------------------------------


async def test_the_stand_in_keeps_one_read_at_a_time_and_ends_a_read_on_its_way_before_session_ended() -> None:
    orch = ScriptedOrchestrator(ready(), limits=[])
    await orch.start(SessionOptions(cwd="/work"))
    await orch.read_limits()
    with pytest.raises(Busy, match=READING_LIMITS):
        await orch.read_limits()
    await orch.close()
    events = [event async for event in orch.events()]
    assert events[-2:] == [CallFailed("read_limits", LIMITS_ENDED), SessionEnded("closed", 0)]
    with pytest.raises(Unsupported):
        await ScriptedOrchestrator(ready()).read_limits()  # no `limits`: a route whose agent reports none


async def test_the_demo_answers_usage_with_two_windows() -> None:
    orch = demo_orchestrator("/work", delay=0)
    await orch.read_limits()
    answer = orch._queue.get_nowait()
    while not isinstance(answer, UsageUpdated) or answer.answers != "read_limits":
        answer = orch._queue.get_nowait()
    assert [limit.label for limit in answer.limits] == ["5-hour window", "Week"]


# --- what the panel's lines say -----------------------------------------------------------------------------------


def test_reset_times_read_as_a_countdown_with_the_clock_or_the_date() -> None:
    utc = timezone.utc
    assert resets_text(SOON, NOW, utc) == "resets in 2h 14m (08:14)"
    assert resets_text("2027-01-15T06:40:30.123456Z", NOW, utc) == "resets in 40m (06:40)"
    assert resets_text(LATER, NOW, utc) == "resets in 3d 4h (18 Jan 10:00)"
    assert resets_text("2027-01-15T06:00:20+00:00", NOW, utc) == "resets in under a minute (06:00)"
    assert resets_text("2027-01-15T05:00:00+00:00", NOW, utc) == "reset time passed (05:00)"
    india = timezone(timedelta(hours=5, minutes=30))
    assert resets_text(SOON, NOW, india) == "resets in 2h 14m (13:44)"
    assert resets_text(None, NOW, utc) is None and resets_text("soon", NOW, utc) is None


def test_a_bar_is_twenty_cells_and_token_names_read_as_words() -> None:
    assert usage_bar(50.0) == "█" * 10 + "░" * 10 and len(usage_bar(12.4)) == BAR_CELLS
    assert usage_bar(None) == "░" * BAR_CELLS and usage_bar(140.0) == "█" * BAR_CELLS
    assert readable_key("cachedInputTokens") == "cached input tokens"
    assert readable_key("cache_read_input_tokens") == "cache read input tokens"


async def test_usage_adds_one_panel_at_once_and_fills_it_in_place_with_every_line() -> None:
    app, orch = _app(limits=[], usage=UsageUpdated(context_used=17_575, context_size=258_400))
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        orch.push(UsageUpdated(tokens={"inputTokens": 1234, "outputTokens": 56}, cost_usd=0.0421))
        await wait_until(pilot, lambda: app.last_cost == 0.0421)
        panel = await _usage(pilot, app)
        assert panel.text.splitlines()[0] == "Usage · scripted"
        assert _line(panel, "Limits") == USAGE_READING
        await wait_until(pilot, lambda: "17,575" in panel.text)  # the context, asked for as after a turn
        assert len(orch.called("read_limits")) == 1 and len(orch.called("refresh_usage")) == 1
        orch.push(ANSWER)
        await wait_until(pilot, lambda: "Limits" not in panel.text)
        assert _panels(app) == [panel]  # the same row, filled in place
        assert _line(panel, "Context") == "17,575 of 258,400 tokens used · 93% left"
        bar = usage_bar(12.4)
        assert _line(panel, "5-hour session") == f"{bar} 12.4% used · {resets_text(SOON, NOW)}"
        assert _line(panel, "Week, all models") == f"{usage_bar(63.0)} 63% used · {resets_text(LATER, NOW)} · warning"
        assert _line(panel, "Last turn") == "input tokens 1,234 · output tokens 56"
        assert _line(panel, "Session cost") == "$0.0421"
        assert not rows(app, ErrorRow) and orch.called("send") == []


async def test_a_session_with_nothing_reported_says_so_on_each_line() -> None:
    app, orch = _app(caps=Capabilities(), limits=[UsageUpdated(answers="read_limits")])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        panel = await _usage(pilot, app)
        await wait_until(pilot, lambda: USAGE_NONE in panel.text)
        assert _line(panel, "Context") == USAGE_NOT_YET
        assert _line(panel, "Limits") == USAGE_NONE
        assert _line(panel, "Last turn") == USAGE_NO_TURN
        assert "Cost" not in panel.text
        assert orch.called("refresh_usage") == []  # no context meter: nothing to ask


async def test_a_refusal_at_the_call_is_the_limits_line_and_no_error() -> None:
    app, orch = _app(limits=Unsupported("This agent reports no limits."))
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        panel = await _usage(pilot, app)
        await wait_until(pilot, lambda: "reports no limits" in panel.text)
        assert _line(panel, "Limits") == "This agent reports no limits."
        assert not rows(app, ErrorRow)


async def test_a_call_failed_for_the_read_is_shown_in_its_panel() -> None:
    app, orch = _app(limits=[CallFailed("read_limits", "The limits were not read.")])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        panel = await _usage(pilot, app)
        await wait_until(pilot, lambda: "were not read" in panel.text)
        assert _line(panel, "Limits") == "The limits were not read."
        assert not rows(app, ErrorRow)


async def test_a_second_usage_while_the_first_reads_shows_busy_and_both_get_the_answer() -> None:
    app, orch = _app(limits=[])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        first = await _usage(pilot, app)
        second = await _usage(pilot, app, 2)
        await wait_until(pilot, lambda: READING_LIMITS in second.text)
        assert _line(second, "Limits") == READING_LIMITS
        orch.push(ANSWER)
        await wait_until(pilot, lambda: "5-hour session" in first.text)
        assert _line(first, "5-hour session").startswith(usage_bar(12.4))
        # the read it was told about is on its way: its answer is this panel's too
        await wait_until(pilot, lambda: "5-hour session" in second.text)
        assert _line(second, "5-hour session").startswith(usage_bar(12.4)) and READING_LIMITS not in second.text


async def test_a_read_answer_replaces_the_windows_and_a_pushed_update_merges_by_name() -> None:
    old = RateLimit("seven_day_opus", 80.0)
    app, orch = _app(limits=[])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        orch.push(UsageUpdated(limits=(old,)))
        await wait_until(pilot, lambda: "seven_day_opus" in app.limits)
        panel = await _usage(pilot, app)
        orch.push(ANSWER)
        await wait_until(pilot, lambda: "five_hour" in app.limits)
        assert list(app.limits) == ["five_hour", "seven_day"]  # the window the answer does not name is forgotten
        assert "seven_day_opus" not in panel.text
        orch.push(UsageUpdated(limits=(RateLimit("five_hour", 20.0, SOON), old)))  # pushed: merged by name
        await wait_until(pilot, lambda: "seven_day_opus" in app.limits)
        assert list(app.limits) == ["five_hour", "seven_day", "seven_day_opus"]
        assert app.limits["five_hour"].used_percent == 20.0
        assert app.limits["five_hour"].label == "5-hour session"  # a push with no label keeps the read's
        await wait_until(pilot, lambda: "20% used" in panel.text)  # the newest panel follows
        status = await _status(pilot, app)
        assert "Limit 5-hour session" in status and "Limit seven_day_opus" in status


async def _status(pilot, app: ChatApp) -> str:
    before = len(rows(app, NoticeRow))
    await pilot.press(*"/status", "enter")
    await wait_until(pilot, lambda: len(rows(app, NoticeRow)) > before)
    return plain(rows(app, NoticeRow)[-1])


async def test_the_last_turns_tokens_and_the_cost_are_kept_and_go_with_a_switch_while_the_limits_stay() -> None:
    turn = [TurnStarted("t1"), TurnEnded("t1", usage={"input_tokens": 900, "output_tokens": 12})]
    app, orch = _app(caps=SESSIONS, turns=[turn], limits=[ANSWER])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"hello", "enter")
        await wait_until(pilot, lambda: app.last_tokens == {"input_tokens": 900, "output_tokens": 12})
        orch.push(UsageUpdated(cost_usd=1.5))
        await wait_until(pilot, lambda: app.last_cost == 1.5)
        panel = await _usage(pilot, app)
        await wait_until(pilot, lambda: "5-hour session" in panel.text)
        assert _line(panel, "Last turn") == "input tokens 900 · output tokens 12"
        assert _line(panel, "Session cost") == "$1.50"
        await pilot.press(*"/clear", "enter")
        await wait_until(pilot, lambda: app.ready is not None and app.ready.session_id == "new-1")
        assert app.last_tokens is None and app.last_cost is None
        assert list(app.limits) == ["five_hour", "seven_day"]  # the account's: kept before any new read
        fresh = await _usage(pilot, app)
        await wait_until(pilot, lambda: "5-hour session" in fresh.text)
        assert _line(fresh, "Last turn") == USAGE_NO_TURN and "Cost" not in fresh.text
        assert list(app.limits) == ["five_hour", "seven_day"]


async def test_a_read_on_its_way_across_a_switch_still_answers_into_the_limits() -> None:
    app, orch = _app(caps=SESSIONS, limits=[])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        orch.push(UsageUpdated(limits=(RateLimit("seven_day_opus", 80.0),)))
        await wait_until(pilot, lambda: "seven_day_opus" in app.limits)
        await _usage(pilot, app)
        await pilot.press(*"/clear", "enter")
        await wait_until(pilot, lambda: app.ready is not None and app.ready.session_id == "new-1")
        assert _panels(app) == []
        orch.push(ANSWER)
        await wait_until(pilot, lambda: "five_hour" in app.limits)
        assert list(app.limits) == ["five_hour", "seven_day"]  # still the read's whole list, not merged
        assert not rows(app, ErrorRow)


async def test_usage_after_the_session_ended_shows_what_is_known_and_asks_nothing() -> None:
    app, orch = _app(limits=[ANSWER])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        orch.push(UsageUpdated(limits=(FIVE,), context_used=1000, context_size=10_000), SessionEnded("exited", 0))
        await wait_until(pilot, lambda: app.ended)
        panel = await _usage(pilot, app)
        assert panel.text.splitlines()[-1].strip() == USAGE_ENDED
        assert _line(panel, "5-hour session").startswith(usage_bar(12.4))
        assert _line(panel, "Context") == "1,000 of 10,000 tokens used · 90% left"
        assert orch.called("read_limits") == [] and orch.called("refresh_usage") == []


async def test_abcs_usage_wins_over_a_session_command_of_the_same_name() -> None:
    app, orch = _app(commands=(SlashCommand("usage", "the agent's own"),), limits=[ANSWER])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        panel = await _usage(pilot, app)
        await wait_until(pilot, lambda: "5-hour session" in panel.text)
        await pilot.press(*"/usa")
        await wait_until(pilot, lambda: app.menu.is_open)
        assert [(item.name, item.source) for item in app.menu.items] == [("usage", "app")]
        assert orch.called("send") == [] and orch.called("run_command") == []

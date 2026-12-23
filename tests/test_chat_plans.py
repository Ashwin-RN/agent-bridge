"""What is left of every plan, for `/usage` (`chat/plans.py`): through the bridge's own readers, with what the CLIs say
played. No CLI is started."""

import asyncio
import dataclasses
import sys
from datetime import datetime, timedelta, timezone

import pytest

from agent_bridge.backends import agy, claude, codex
from agent_bridge.chat.contract import PlanLimits, SessionReady
from agent_bridge.chat.plans import FIVE_HOUR, NO_FIGURE, NO_LIMITS, NOT_HERE, NOTHING_NEWER, SIGNED_OUT, WEEK, Plans, Unread
from agent_bridge.storage import BridgeStore
from test_session import make  # noqa: F401 - a fixture
from test_surface import _settings


def at(**ahead):
    return (datetime.now(timezone.utc) + timedelta(**ahead)).isoformat(timespec="seconds")


def codex_says(used, week=30.0, **more):
    windows = [{"window": name, "used_percent": part, "remaining_percent": 100.0 - part, "reset_time": at(hours=ends)}
               for name, part, ends in (("5h", used, 2), ("weekly", week, 90))]
    return {"backend": "codex", "pool": "codex", "status": "ok", "fetched_at": at(), "windows": windows, **more}


@pytest.fixture
def here(tmp_path, monkeypatch):
    """A PC with Codex and Claude Code and no agy. `says` is what each answers now, or the event it waits for first."""
    class Here:
        state = tmp_path / "state"
        settings = dataclasses.replace(_settings(tmp_path), codex_bin=sys.executable, claude_bin=sys.executable)
        says = {"codex": codex_says(12.0), "claude": {}}
        waits = asyncio.Event()

    async def fetch_codex(cmd, **_):
        await Here.waits.wait()
        return Here.says["codex"]

    async def read_claude(cmd, **_):
        return Here.says["claude"]

    async def never(*_, **__):
        raise AssertionError("agy is not on this PC: nothing is to be asked of it")

    Here.waits.set()
    monkeypatch.setattr(codex, "fetch_codex_quota", fetch_codex)
    monkeypatch.setattr(claude, "read_claude_plan", read_claude)
    monkeypatch.setattr(agy, "fetch_neon_quota", never)
    Here.plans = Plans(Here.state, lambda: Here.settings)
    return Here


def of(told, plan):
    return [one for one in told if one.plan == plan]


async def test_every_other_plan_has_its_line_and_one_that_cannot_be_read_says_why(here):
    told: list[PlanLimits] = []
    await here.plans.show(told.append, but="codex")
    assert not of(told, "codex")  # the agent in use is shown by its own session
    last = {one.plan: one for one in told}
    assert {"agy_gemini", "agy_claude_gpt", "claude", "nvidia", "openrouter"} <= set(last)
    assert (last["agy_gemini"].title, last["agy_gemini"].note) == ("Antigravity", NOT_HERE)
    assert last["agy_claude_gpt"].note is None  # agy is missing once, not once for each of its plans
    assert last["claude"].note == NO_FIGURE and last["nvidia"].note == NO_LIMITS
    assert not any(one.reading or one.limits for one in last.values())
    first = told[:len(last)]
    assert all(one.reading for one in first) and len({one.plan for one in first}) == len(last)


async def test_the_last_known_figure_comes_first_with_its_age_and_the_new_one_in_its_place(here):
    old = codex_says(70.0, fetched_at=at(hours=-3))
    store = BridgeStore(here.state)
    store.set_cached_quota("codex", old)
    with store._tx(write=True) as cur:  # kept three hours ago
        cur.execute("UPDATE quota_cache SET fetched_at = fetched_at - 10800")
    here.waits.clear()
    told: list[PlanLimits] = []
    showing = asyncio.create_task(here.plans.show(told.append, but="claude"))
    async with asyncio.timeout(5):
        while not any(not one.reading for one in of(told, "nvidia")):  # the others do not wait for Codex
            await asyncio.sleep(0.01)
    known, = of(told, "codex")
    assert known.reading and known.read_at == old["fetched_at"]
    assert [round(limit.used_percent) for limit in known.limits] == [70, 30]
    here.waits.set()
    await showing
    now = of(told, "codex")[-1]
    assert not now.reading and [round(limit.used_percent) for limit in now.limits] == [12, 30]
    assert now.limits[0].resets_at and now.read_at != known.read_at
    assert store.get_cached_quota("codex", 60.0)["windows"][0]["used_percent"] == 12.0  # kept for the bridge's picks too


async def test_a_read_that_fails_keeps_the_old_figure_and_says_so(here):
    store = BridgeStore(here.state)
    store.set_cached_quota("codex", codex_says(70.0))
    with store._tx(write=True) as cur:
        cur.execute("UPDATE quota_cache SET fetched_at = fetched_at - 10800")
    here.says["codex"] = {"backend": "codex", "status": "unknown", "error": "not signed in"}
    told: list[PlanLimits] = []
    await here.plans.show(told.append, but="claude")
    last = of(told, "codex")[-1]
    assert "not signed in" in last.note and round(last.limits[0].used_percent) == 70 and not last.reading


async def test_figures_kept_from_before_are_never_taken_for_new_ones(here):
    """Claude's reader gives what was kept when Claude Code does not answer, as if it had been read."""
    here.says["codex"] = codex_says(100.0, fetched_at=at(hours=-1))
    told: list[PlanLimits] = []
    await here.plans.show(told.append, but="claude")
    last = of(told, "codex")[-1]
    assert last.limits and last.note == NOTHING_NEWER
    with pytest.raises(Unread):
        await here.plans.out("codex", "gpt-6-luna")


async def test_a_signed_out_codex_says_so(here):
    here.says["codex"] = {"backend": "codex", "status": "unknown",
                          "error": "codex account authentication required to read rate limits"}  # Codex 0.179's words
    told: list[PlanLimits] = []
    await here.plans.show(told.append, but="claude")
    assert of(told, "codex")[-1].note == SIGNED_OUT


async def test_the_allowance_that_ran_out_is_the_one_that_resets_last(here):
    here.says["codex"] = codex_says(100.0)
    out = await here.plans.out("codex", "gpt-6-luna")
    assert out.five_hour and 1.9 < (out.resets - datetime.now(timezone.utc)).total_seconds() / 3600 < 2.1
    here.says["codex"] = codex_says(100.0, week=99.0)  # a little of the week is left: it goes on in two hours
    assert (await here.plans.out("codex", "gpt-6-luna")).five_hour
    here.says["codex"] = codex_says(3.0, week=99.0)
    assert await here.plans.out("codex", "gpt-6-luna", FIVE_HOUR) is None  # and does, once those have passed
    here.says["codex"] = codex_says(100.0, week=100.0)
    assert (await here.plans.out("codex", "gpt-6-luna")).name == WEEK
    here.says["codex"]["windows"][1]["reset_time"] = at(hours=1)  # the week is out, also when it is back first
    out = await here.plans.out("codex", "gpt-6-luna")
    assert out.name == WEEK and (out.resets - datetime.now(timezone.utc)).total_seconds() / 3600 > 1.9
    here.says["codex"] = codex_says(60.0)
    assert await here.plans.out("codex", "gpt-6-luna") is None
    assert await here.plans.out("nvidia", "any") is None


async def test_a_week_of_one_model_stops_that_model_alone(here):
    week = {"kind": "weekly_scoped", "group": "weekly", "percent": 100, "resets_at": at(hours=40),
            "scope": {"model": {"display_name": "Fable"}}}
    whole = {"kind": "weekly_all", "group": "weekly", "percent": 78, "resets_at": at(hours=40), "scope": None}
    here.says["claude"] = {"usage": {"rate_limits_available": True, "rate_limits": {"limits": [whole, week]}}}
    assert "Fable" in (await here.plans.out("claude", "claude-fable-5-2")).name
    assert await here.plans.out("claude", "claude-opus-5-6") is None


async def test_a_reading_older_than_the_reset_is_no_answer(here):
    here.says["codex"] = codex_says(100.0)
    here.says["codex"]["windows"][0]["reset_time"] = at(seconds=-5)
    with pytest.raises(Unread):
        await here.plans.out("codex", "gpt-6-luna")


async def test_the_window_asks_and_is_told_beside_the_session(make, here, monkeypatch):  # noqa: F811
    session, window = await make()
    await window.until(SessionReady)
    session.jobs._settings = here.settings
    await session.read_plans()
    await window.until(lambda e: isinstance(e, PlanLimits) and e.plan == "codex" and not e.reading)
    assert not [e for e in window.of(PlanLimits) if e.plan == "claude"]
    here.waits.clear()
    await session.read_plans()
    first = session._showing
    await session.read_plans()  # asked again before the first was done: that one tells nothing more
    here.waits.set()
    await asyncio.wait([first, session._showing], timeout=5)
    assert first.cancelled() and len([e for e in window.of(PlanLimits) if e.plan == "codex" and not e.reading]) <= 2
    await session.close()

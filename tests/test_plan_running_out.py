"""A job on a plan that is nearly used up says so when it starts, and one that hit the limit says where it can go on."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from agent_bridge import pick
from agent_bridge.models import RunResult
from agent_bridge.nesting import NOT_NESTED
from agent_bridge.server import create_server
from test_pick import Runner, ask, world  # noqa: F401 - `world` is a fixture
from test_surface import _data


def _reading(backend: str, five: float, week: float, hours: float = 2) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    return {"backend": backend, "status": "ok", "fetched_at": now.isoformat(), "windows": [
        {"window": "5h", "remaining_percent": five, "reset_time": (now + timedelta(hours=hours)).isoformat()},
        {"window": "weekly", "remaining_percent": week, "reset_time": (now + timedelta(days=4)).isoformat()}]}


@pytest.fixture
async def bridge(world: Any) -> Any:  # noqa: F811
    """The `run` tool of a bridge whose jobs all end well at once."""
    manager, folder = world
    for name in ("codex", "claude", "neon"):
        manager._runners[name] = Runner(RunResult(status="completed", response="ok", session_id="s-1"))
    mcp, _ = create_server(settings=manager.settings, manager=manager, nesting=NOT_NESTED)

    async def run(**given: Any) -> dict[str, Any]:
        return _data(await mcp.call_tool("run", {"prompt": "x", "cwd": str(folder), **given}))

    run.manager = manager  # type: ignore[attr-defined]
    yield run
    await manager.shutdown()


async def test_a_job_on_a_plan_nearly_used_up_says_so_as_it_starts(
    bridge: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    keep = bridge.manager.store.set_cached_quota
    assert "warning" not in await bridge(backend="codex")  # nothing known of the plan
    keep("codex", _reading("codex", 60, 50))
    assert "warning" not in await bridge(backend="codex")
    keep("codex", _reading("codex", 4, 50))
    told = (await bridge(backend="codex"))["warning"]
    assert "4%" in told and "5-hour" in told and "`kind`" in told and "week" not in told
    assert "warning" not in await bridge(backend="codex", wait_seconds=20)  # it has ended: nothing to warn of
    assert "warning" not in await bridge(backend="claude")  # another plan
    going_on = (await bridge(resume_from="s-1", backend="codex"))["warning"]
    assert "4%" in going_on and "`kind`" not in going_on  # a session cannot move to another plan
    codex_only = [c for c in pick.candidates(bridge.manager.settings.state_dir) if c.backend == "codex"]
    monkeypatch.setattr(pick, "candidates", lambda *_: codex_only)
    keep("codex", _reading("codex", 4, 50))
    picked = await bridge(kind="look-up")
    assert picked["backend"] == "codex" and "`kind`" not in picked["warning"]  # that is what the caller did
    keep("codex", _reading("codex", 90, 6))
    assert "6%" in (told := (await bridge(backend="codex"))["warning"]) and "week" in told
    keep("codex", _reading("codex", 4, 50, hours=-1))
    assert "warning" not in await bridge(backend="codex")  # that five hours has ended since
    keep("codex", {"backend": "codex", "status": "ok", "windows": 42})
    assert (await bridge(backend="codex"))["job_id"]  # a damaged reading stops no job


async def test_a_job_that_hit_the_limit_names_the_plan_it_can_go_on_with(
    world: Any, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    manager, folder = world
    limit = RunResult(status="failed", error="limit", failure_reason="quota_exceeded", retry_guidance="Limit reached.")
    manager._runners["codex"] = Runner(limit)
    named = await manager.run(ask(manager, folder, backend="codex", kind="look-up"), wait_seconds=20)
    other = ask(manager, folder, kind="look-up")
    assert other.backend != "codex"
    guidance = manager.store.get_job(named.job_id).retry_guidance
    assert guidance.startswith("Limit reached.") and f"{other.backend} ({other.model}" in guidance
    assert "kind='look-up'" in guidance
    plain = await manager.run(ask(manager, folder, backend="codex"), wait_seconds=20)
    assert "`kind`" in plain.retry_guidance and "backend" in plain.retry_guidance
    monkeypatch.setattr(pick, "candidates", lambda *_: [])  # nowhere to go: it does not say there is
    alone = await manager.run(ask(manager, folder, backend="codex", kind="look-up"), wait_seconds=20)
    assert alone.retry_guidance == "Limit reached."
    manager._runners["nvidia"] = Runner(limit)
    free = await manager.run(ask(manager, folder, backend="nvidia"), wait_seconds=20)
    assert free.retry_guidance == "Limit reached."  # a free tier is no plan, and has words of its own
    await manager.shutdown()


async def test_a_cancel_as_the_limit_is_hit_does_not_lose_the_end_of_the_job(
    world: Any, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    manager, folder = world
    manager._runners["codex"] = Runner(RunResult(status="failed", error="limit", failure_reason="quota_exceeded"))
    loop, real = asyncio.get_running_loop(), manager._go_on_elsewhere

    def cancelled_meanwhile(record: Any) -> str:
        loop.call_soon_threadsafe(manager._tasks[record.job_id].cancel)
        return real(record)

    monkeypatch.setattr(manager, "_go_on_elsewhere", cancelled_meanwhile)
    job = await manager.run(ask(manager, folder, backend="codex"), wait_seconds=0)
    async with asyncio.timeout(10):
        while (kept := manager.store.get_job(job.job_id)).status != "failed":
            await asyncio.sleep(0.05)
    assert kept.failure_reason == "quota_exceeded"
    await manager.shutdown()

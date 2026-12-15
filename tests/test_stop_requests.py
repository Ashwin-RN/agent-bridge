"""A stop request left by another window for the bridge process that runs the job."""

from __future__ import annotations

import asyncio
from pathlib import Path

from agent_bridge import stop_requests
from agent_bridge.jobs import JobManager
from test_runners_and_jobs import StubCodexRunner, _make_settings


async def test_a_request_stops_the_job_it_names_and_no_other(tmp_path: Path) -> None:
    script = tmp_path / "stand_in.py"
    script.write_text("import time\ntime.sleep(60)\n", encoding="utf-8")
    settings = _make_settings(tmp_path)
    manager = JobManager(settings, codex_runner=StubCodexRunner(settings, script))
    try:
        asked, other = [await manager.start_async(manager.prepare_request(backend="codex", prompt=p)) for p in "ab"]
        stop_requests.ask(settings.state_dir, asked.job_id)
        done = await manager.wait_for([asked.job_id], wait_seconds=15, wait_mode="all")
        assert done[0].status == "cancelled"
        assert not (await manager.get_async(other.job_id)).is_terminal
        assert list((settings.state_dir / "stops").iterdir()) == []
        # a job started once every other has ended is watched too
        await manager.cancel(other.job_id)
        async with asyncio.timeout(10):
            while manager._stop_watch is not None and not manager._stop_watch.done():
                await asyncio.sleep(0.02)
        later = await manager.start_async(manager.prepare_request(backend="codex", prompt="c"))
        stop_requests.ask(settings.state_dir, later.job_id)
        assert (await manager.wait_for([later.job_id], wait_seconds=15, wait_mode="all"))[0].status == "cancelled"
    finally:
        await manager.shutdown()

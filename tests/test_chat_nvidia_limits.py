"""NVIDIA route: `read_limits()` (contract rule 15) raises `Unsupported` with its own line and writes nothing, since
NVIDIA reports no limits (its recordings have `account/rateLimits/read` refused). Played over the `turns` recording.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from test_chat_codex import _of
from test_chat_nvidia import NvSession

from agent_bridge.chat.contract import CallFailed, Orchestrator, Unsupported, UsageUpdated
from agent_bridge.chat.nvidia import NO_LIMITS, NvidiaOrchestrator


async def test_nvidia_reports_no_limits_and_nothing_is_written(tmp_path: Path) -> None:
    assert isinstance(NvidiaOrchestrator(), Orchestrator)
    s = NvSession(tmp_path, "turns")
    await s.ready()
    written = len([d for d, _ in s.wire if d == "out"])
    with pytest.raises(Unsupported) as refused:
        await s.orch.read_limits()
    assert str(refused.value) == NO_LIMITS == "NVIDIA reports no limits."
    got = await s.until(lambda e: False, timeout=0.3)
    assert not _of(got, CallFailed) and not _of(got, UsageUpdated)
    assert len([d for d, _ in s.wire if d == "out"]) == written
    assert s.params("account/rateLimits/read") == []
    await s.close()

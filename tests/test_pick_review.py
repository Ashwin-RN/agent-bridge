"""Faults a review found in the pick and the paid block, each through the path a real job takes."""

from __future__ import annotations

import dataclasses
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from agent_bridge import paid, runners
from agent_bridge.backends.codex import CodexRunner
from agent_bridge.chat import guess
from agent_bridge.models import RunResult
from test_pick import Runner, ask, world  # noqa: F401 - `world` is a fixture

CODEX = r'''
import json, sys
said = sys.stdin.read()
for event in ({"type": "thread.started", "thread_id": "t-1"},
              {"type": "item.completed", "item": {"type": "agent_message", "text": json.dumps(said)}},
              {"type": "turn.completed", "usage": {"input_tokens": 1, "output_tokens": 1}}):
    print(json.dumps(event), flush=True)
'''


async def test_a_codex_job_is_sent_the_line_that_it_can_read(world: Any) -> None:  # noqa: F811
    manager, folder = world
    script = folder / "codex.py"
    script.write_text(CODEX, encoding="utf-8")

    class StandIn(CodexRunner):
        def resolve_command(self) -> list[str]:
            return [sys.executable, str(script)]

    manager.codex_runner = StandIn(manager.settings)

    async def sent(**given: Any) -> str:
        record = await manager.run(ask(manager, folder, **{"backend": "codex", "model": "gpt-6-luna", "prompt": "count", **given}), wait_seconds=30)
        assert record.status == "completed", record.error
        return json.loads(record.response)

    first = await sent()
    assert first.startswith("count\n") and "files can be read" in first
    assert await sent(mode="edit") == "count"
    assert await sent(resume_from="t-1") == "count"  # said once
    assert await sent(model="gpt-7-astra") == "count"
    await manager.shutdown()


def test_the_guess_goes_to_no_host_that_bills(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("NVIDIA_API_KEY", "nvapi-stand-in")
    assert guess.endpoint() is not None
    monkeypatch.setenv("AGENT_BRIDGE_NVIDIA_BASE_URL", "https://openrouter.ai/api/v1")
    assert guess.endpoint() is None


async def test_a_model_named_without_its_backend_goes_to_the_plan_that_lists_it(world: Any) -> None:  # noqa: F811
    manager, folder = world
    found = ask(manager, folder, kind="look-up", model="Neon 4")
    assert (found.backend, found.model) == ("neon", "gemini-4-neon") and "why" not in (found.pick or {})
    with pytest.raises(ValueError, match="backend is required"):
        ask(manager, folder, kind="look-up", model="unheard-of")
    await manager.shutdown()


async def test_a_passing_rate_limit_rests_no_plan_and_with_all_resting_one_is_tried(world: Any) -> None:  # noqa: F811
    manager, folder = world
    for reason in ("rate_limit", "transient_service"):
        manager.codex_runner = Runner(RunResult(status="failed", error="429", failure_reason=reason))
        await manager.run(ask(manager, folder, kind="look-up"), wait_seconds=20)
        assert ask(manager, folder, kind="look-up").backend == "codex"
    manager.codex_runner = Runner(RunResult(status="failed", error="limit", failure_reason="quota_exceeded"))
    await manager.run(ask(manager, folder, kind="look-up"), wait_seconds=20)
    assert ask(manager, folder, kind="look-up").backend != "codex"
    assert ask(manager, folder, kind="look-up", backend="codex").model == "gpt-6-luna"
    await manager.shutdown()


async def test_the_plans_questions_carry_no_api_key(world: Any) -> None:  # noqa: F811
    manager, _ = world
    base = {"ANTHROPIC_API_KEY": "k", "ANTHROPIC_AUTH_TOKEN": "k", "PATH": "x"}
    assert not {"ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"} & set(runners.probe_env(manager.settings, base=base))
    by_key = dataclasses.replace(manager.settings, claude_auth="inherit")
    assert "ANTHROPIC_API_KEY" in runners.probe_env(by_key, base=base)
    await manager.shutdown()


async def test_a_codex_key_that_would_reach_the_job_bills_by_use(world: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    manager, _ = world
    monkeypatch.setenv("CODEX_API_KEY", "k")
    assert paid.refusal("codex", manager.settings) is None  # dropped from every job by default
    kept = dataclasses.replace(manager.settings, child_env_keep=frozenset({"CODEX_API_KEY"}))
    assert "CODEX_API_KEY" in (paid.refusal("codex", kept) or "")
    await manager.shutdown()

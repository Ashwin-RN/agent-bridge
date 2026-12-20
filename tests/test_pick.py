"""A job given by its kind: which model takes it, what is never picked, and what is kept of it."""

from __future__ import annotations

import asyncio
import dataclasses
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from agent_bridge import model_names, paid, pick
from agent_bridge.backends.codex import build_codex_args, codex_family_model, job_prompt
from agent_bridge.chat import launches
from agent_bridge.jobs import JobManager
from agent_bridge.models import RunRequest, RunResult
from test_surface import _settings

NOW = datetime.now(timezone.utc)
CODEX = [{"id": "gpt-7-astra", "label": "GPT-7-Astra", "efforts": ["high", "xhigh"]},
         {"id": "gpt-6.3-astra", "label": "GPT-6.3-Astra", "efforts": ["high", "xhigh"]},
         {"id": "gpt-6-luna", "label": "GPT-6-Luna", "efforts": ["low", "medium", "xhigh"]},
         {"id": "gpt-9-brandnew", "label": "GPT-9-Brandnew", "efforts": ["low"]}]
AGY = [{"id": "gemini-4-neon", "label": "Gemini 4 Neon", "efforts": ["high", "xhigh"]}]
CLAUDE = [{"id": "fable", "label": "Fable 5.2", "efforts": ["xhigh"]},
          {"id": "opus", "label": "Opus 5.5", "efforts": ["high", "xhigh"]}]


def reading(backend: str, left: float, hours: float) -> dict[str, Any]:
    return {"backend": backend, "pool": backend, "status": "ok", "windows": [
        {"id": "weekly", "window": "weekly", "used_percent": 100 - left, "remaining_percent": left,
         "reset_time": (NOW + timedelta(hours=hours)).isoformat()}]}


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """A manager whose three CLIs exist (a Python that is never started here) and whose plans list the above."""
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex-home"))
    settings = dataclasses.replace(_settings(tmp_path), codex_bin=sys.executable, agy_bin=sys.executable,
                                   claude_bin=sys.executable)
    path = model_names.models_path(settings.state_dir)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"codex": {"models": CODEX}, "agy": {"models": AGY}, "claude": {"models": CLAUDE}}),
                    encoding="utf-8")
    return JobManager(settings), tmp_path


def ask(manager: JobManager, folder: Path, **given: Any) -> RunRequest:
    return manager.prepare_request(**{"backend": None, "prompt": "x", "cwd": str(folder), **given})


async def test_light_work_goes_to_a_light_model_and_hard_work_to_a_strong_one(world: Any) -> None:
    manager, folder = world
    light, hard = ask(manager, folder, kind="look-up"), ask(manager, folder, kind="hard", size="large")
    assert (light.backend, light.model, light.effort) == ("codex", "gpt-6-luna", "low")
    # the newest Astra, in the place of the one the table knows; the older one is not a candidate
    assert (hard.backend, hard.model) == ("codex", "gpt-7-astra")
    labels = {c.label for c in pick.candidates(manager.settings.state_dir)}
    assert labels == {"GPT-7-Astra", "GPT-6-Luna", "Gemini 4 Neon", "Opus 5.5"}
    for kind in pick.KINDS:
        for size in pick.SIZES:
            chosen = ask(manager, folder, kind=kind, size=size).model
            assert chosen not in ("gpt-9-brandnew", "fable", "gpt-6.3-astra")
    await manager.shutdown()


async def test_a_named_model_or_backend_wins_and_a_level_given_stays(world: Any) -> None:
    manager, folder = world
    named = ask(manager, folder, backend="codex", model="Astra 6.3", kind="look-up")
    assert named.model == "gpt-6.3-astra" and named.pick == {"kind": "look-up", "size": "normal"}
    assert ask(manager, folder, backend="neon", kind="look-up").backend == "neon"
    assert "opus" in (ask(manager, folder, backend="agy-opus", kind="look-up").model or "")
    assert ask(manager, folder, kind="look-up", effort="medium").effort == "medium"
    with pytest.raises(ValueError, match="backend is required"):
        ask(manager, folder)
    with pytest.raises(ValueError, match="look-up"):
        ask(manager, folder, kind="cooking")
    await manager.shutdown()


async def test_a_plan_running_out_gives_its_work_to_another(world: Any) -> None:
    manager, folder = world
    manager.store.set_cached_quota("codex", reading("codex", 60, 100))
    assert ask(manager, folder, kind="look-up").backend == "codex"
    manager.store.set_cached_quota("codex", reading("codex", 4, 100))
    assert ask(manager, folder, kind="look-up").backend != "codex"
    manager.store.set_cached_quota("codex", reading("codex", 4, -1))  # its week has started again since
    assert ask(manager, folder, kind="look-up").backend == "codex"
    await manager.shutdown()


def test_the_pace_of_a_plan_moves_its_cost() -> None:
    def week(left: float, hours: float) -> dict[str, Any]:
        return {"weekly": {"left_percent": left, "reset_time": (NOW + timedelta(hours=hours)).isoformat()}}

    even, fast, plenty = (pick.weight("codex", week(*w), NOW) for w in ((50, 84), (20, 84), (80, 24)))
    assert even == pytest.approx(1) and fast is not None and plenty is not None and plenty < 1 < fast
    assert pick.weight("codex", None, NOW) == 1 and pick.weight("codex", week(5, 84), NOW) is None
    claude = pick.weight("claude", week(50, 84), NOW)
    assert claude is not None and claude > 1  # the owner's own plan is kept back


async def test_what_cannot_do_the_job_is_not_picked(world: Any) -> None:
    manager, folder = world
    for kind in ("look-up", "hard"):
        assert ask(manager, folder, kind=kind, mode="edit", worktree=True).backend != "neon"
        assert ask(manager, folder, kind=kind, fast=True).backend == "codex"
    gone = JobManager(dataclasses.replace(manager.settings, codex_bin=str(folder / "none.exe")))
    assert ask(gone, folder, kind="look-up").backend != "codex"
    await gone.shutdown()
    await manager.shutdown()


async def test_a_backend_that_bills_by_use_is_refused_until_the_owner_allows_it(world: Any) -> None:
    manager, folder = world
    home = folder / "codex-home"
    home.mkdir()
    (home / "auth.json").write_text(json.dumps({"auth_mode": "chatgpt", "tokens": {}}), encoding="utf-8")
    assert ask(manager, folder, backend="codex", model="luna").backend == "codex"
    (home / "auth.json").write_text(json.dumps({"auth_mode": "apikey", "OPENAI_API_KEY": "k"}), encoding="utf-8")
    with pytest.raises(ValueError, match="bills by use"):
        ask(manager, folder, backend="codex", model="luna")  # named, and still refused
    assert ask(manager, folder, kind="look-up").backend != "codex"
    config = manager.settings.state_dir / "chat" / "config.json"
    config.write_text(json.dumps({"paid": ["codex"]}), encoding="utf-8")
    assert ask(manager, folder, backend="codex", model="luna").backend == "codex"
    elsewhere = dataclasses.replace(manager.settings, nvidia_base_url="https://openrouter.ai/api/v1")
    assert paid.refusal("nvidia", elsewhere) and paid.refusal("nvidia", manager.settings) is None
    assert paid.refusal("nvidia", dataclasses.replace(elsewhere, nvidia_base_url="http://127.0.0.1:8000/v1")) is None
    await manager.shutdown()


async def test_nvidia_is_picked_only_once_the_record_says_its_model_works(tmp_path: Path,
                                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    """NVIDIA runs on the Codex CLI, which is here; Codex's own plan bills by use (an API key in its home), so it is
    never picked, and agy and Claude Code are not on this PC: NVIDIA is the one that could take the job. Its model is
    listed under a name the score table knows."""
    from agent_bridge.backends import model_health

    home = tmp_path / "codex-home"
    home.mkdir()
    (home / "auth.json").write_text(json.dumps({"auth_mode": "apikey", "OPENAI_API_KEY": "k"}), encoding="utf-8")
    monkeypatch.setenv("CODEX_HOME", str(home))
    monkeypatch.setenv("NVIDIA_API_KEY", "nvapi-made-up-for-the-pick-tests")
    monkeypatch.delenv("AGENT_BRIDGE_NVIDIA_KEY_ENV", raising=False)
    settings = dataclasses.replace(_settings(tmp_path), codex_bin=sys.executable)
    model = "nvidia/nemotron-3-ultra-550b-a55b"
    path = model_names.models_path(settings.state_dir)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"nvidia": {"models": [{"id": model, "label": "Nemotron 3 Ultra"}]}}), encoding="utf-8")
    manager = JobManager(settings)
    for known in (None, "down"):
        if known:
            model_health.note(settings.state_dir, "nvidia", model, known, "refused as DEGRADED")
        with pytest.raises(ValueError, match="No model could be picked"):
            ask(manager, tmp_path, kind="look-up")
    model_health.note(settings.state_dir, "nvidia", model, "works", "a job completed")
    picked = ask(manager, tmp_path, kind="look-up")
    assert (picked.backend, picked.model) == ("nvidia", model)
    await manager.shutdown()


class Runner:
    """Plays the CLI: ends as told, or runs until it is stopped."""

    def __init__(self, result: RunResult | None) -> None:
        self.result = result

    async def run(self, *args: Any, **kwargs: Any) -> RunResult:
        if self.result is None:
            await asyncio.sleep(60)
        assert self.result is not None
        return self.result


async def test_the_kind_and_why_are_kept_however_the_job_ends(world: Any) -> None:
    manager, folder = world
    ends = {"completed": RunResult(status="completed", response="ok", provider_metrics={"x": 1}),
            "failed": RunResult(status="failed", error="no", failure_reason="cli_error", provider_metrics={"x": 1}),
            "cancelled": None}
    for status, result in ends.items():
        manager.codex_runner = Runner(result)
        record = await manager.run(ask(manager, folder, kind="look-up"), wait_seconds=0 if result is None else 20)
        receipt = record.to_receipt(timeout_seconds=1, next_call="")
        assert "look-up" in receipt["picked"]
        if result is None:
            await asyncio.sleep(0.2)
            await manager.cancel(record.job_id)
        kept = await asyncio.to_thread(manager.store.get_job, record.job_id)
        assert kept is not None and kept.status == status
        assert (kept.provider_metrics or {})["pick"]["kind"] == "look-up" and "look-up" in kept.to_detail()["picked"]
        if result is not None:
            assert (kept.provider_metrics or {})["x"] == 1
    await manager.shutdown()


async def test_a_plan_that_refused_a_job_rests(world: Any) -> None:
    manager, folder = world
    manager.codex_runner = Runner(RunResult(status="failed", error="limit", failure_reason="quota_exceeded"))
    await manager.run(ask(manager, folder, kind="look-up"), wait_seconds=20)
    assert ask(manager, folder, kind="look-up").backend != "codex"
    assert ask(manager, folder, backend="codex", model="luna").backend == "codex"  # named: asked all the same
    await manager.shutdown()


def test_codex_takes_a_family_with_its_version(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    listed = [{"slug": s, "visibility": "list"} for s in ("gpt-6.3-astra", "gpt-6.2-astra")]
    (tmp_path / "models_cache.json").write_text(json.dumps({"models": listed}), encoding="utf-8")
    assert [codex_family_model(a) for a in ("astra", "Astra 6.2", "Astra 5", "gpt-6.2-astra")] == [
        "gpt-6.3-astra", "gpt-6.2-astra", "Astra 5", "gpt-6.2-astra"]


def test_the_window_says_whose_model_was_picked() -> None:
    assert launches.who(None, None, "gpt-6-luna") == "Codex · Luna"
    assert launches.who(None, None, "gemini-4-neon") == "Antigravity · Neon"
    launch = launches.read({"prompt": "look", "kind": "look-up", "size": "small"})
    assert launch is not None and "picks" in launch.who and launch.more == ()


async def test_a_read_only_codex_job_is_told_that_it_can_read(world: Any) -> None:
    manager, folder = world

    def sent(**given: Any) -> str:
        request = ask(manager, folder, backend="codex", prompt="count the files", **given)
        _argv, use_stdin = build_codex_args(request, base=["codex"], effective_model=None, effective_effort=None)
        return job_prompt(request, request.model) if use_stdin else ""

    assert sent(model="gpt-6-luna").startswith("count the files\n") and "can be read" in sent(model="gpt-6-luna")
    assert sent(mode="edit") == "count the files"
    await manager.shutdown()

"""`inherit`, `cli` and the like, asked for as a model, mean the default on every route and are never sent as a name.

Each route is run with a stand-in program that only says how it was started. The words are read from the code, so one
added there is held to the same."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from agent_bridge.backends.claude import ClaudeRunner
from agent_bridge.backends.codex import CodexRunner
from agent_bridge.backends.nvidia import NvidiaRunner
from agent_bridge.config import Settings
from agent_bridge.model_homes import DEFAULT_WORDS
from agent_bridge.model_resolver import NeonModelCatalog
from agent_bridge.models import RunRequest

STAND_IN = """
import json, os, sys
open(os.environ["STARTED_AS"], "a", encoding="utf-8").write(json.dumps(sys.argv[1:]) + "\\n")
"""
ROUTES = {"codex": CodexRunner, "claude": ClaudeRunner, "nvidia": NvidiaRunner}


@pytest.mark.parametrize("backend", ROUTES)
async def test_a_word_for_the_default_is_never_sent_as_a_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, backend: str,
) -> None:
    script, started = tmp_path / "stand_in.py", tmp_path / "started.jsonl"
    script.write_text(STAND_IN, encoding="utf-8")
    monkeypatch.setenv("STARTED_AS", str(started))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex-home"))
    monkeypatch.setenv("NVIDIA_API_KEY", "made-up")
    monkeypatch.setenv("AGENT_BRIDGE_NVIDIA_CODEX_HOME", str(tmp_path / "codex-nvidia"))
    monkeypatch.setenv("AGENT_BRIDGE_NVIDIA_BASE_URL", "https://nvidia.example.invalid/v1")
    for name in ("AGY", "CODEX", "CLAUDE"):
        monkeypatch.setenv(f"AGENT_BRIDGE_{name}_BIN", str(tmp_path / f"no-such-{name.lower()}.exe"))
    runner = ROUTES[backend](Settings.from_env())
    monkeypatch.setattr(runner, "resolve_command", lambda: [sys.executable, str(script)])

    async def sent(model: str) -> list[str]:
        started.unlink(missing_ok=True)
        await runner.run(RunRequest(backend=backend, prompt="hi", cwd=str(tmp_path), model=model))
        return json.loads(started.read_text(encoding="utf-8").splitlines()[0])

    assert "maker/made-up" in " ".join(await sent("maker/made-up"))
    first, *others = sorted(DEFAULT_WORDS)
    usual = await sent(first)
    assert first not in usual
    for word in others:
        assert await sent(word) == usual, word


async def test_agy_resolves_each_word_for_the_default_alike(tmp_path: Path) -> None:
    async def fetch() -> list[dict[str, str]]:
        return [{"id": f"gemini-4-neon-{tier}", "label": f"Gemini 4 Neon ({tier.title()})"} for tier in ("high", "low")]

    catalog = NeonModelCatalog(fetcher=fetch, cache_path=tmp_path / "models.json")
    usual = await catalog.resolve(None)
    for word in DEFAULT_WORDS:
        found = await catalog.resolve(word)
        assert (found.resolved, found.notice) == (usual.resolved, usual.notice), word

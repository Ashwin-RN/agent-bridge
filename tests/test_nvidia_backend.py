"""Tests for the NVIDIA hosted backend (`nvidia` / `nemotron` / `nim`)."""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any

import pytest

from agent_bridge import runners as runners_module
from agent_bridge.backends.agy import NeonRunner, fetch_neon_quota
from agent_bridge.backends.claude import ClaudeRunner
from agent_bridge.backends.codex import CodexRunner, fetch_codex_quota
from agent_bridge.backends.nvidia import (
    DEFAULT_NVIDIA_BASE_URL,
    DEFAULT_NVIDIA_EFFORT,
    DEFAULT_NVIDIA_KEY_ENV,
    DEFAULT_NVIDIA_MODEL,
    NvidiaRunner,
    build_nvidia_args,
    build_nvidia_env,
    nvidia_config_flags,
    strip_env_var,
    validate_nvidia_key_env,
)
from agent_bridge.backends.registry import get_adapter
from agent_bridge.config import Settings, classify_quota_pool
from agent_bridge.jobs import JobManager
from agent_bridge.models import RunRequest
from agent_bridge.nesting import NOT_NESTED
from agent_bridge.server import create_server
from agent_bridge.storage import BridgeStore

SENTINEL_KEY = "nvapi-sentinel-do-not-leak-9f3c"

FAKE_CODEX_CLI = r'''
import json, os, pathlib, sys

args = sys.argv[1:]
if args == ["--version"]:
    probe_out = os.environ.get("FAKE_PROBE_ENV_FILE")
    if probe_out:
        pathlib.Path(probe_out).write_text(json.dumps(dict(os.environ)), encoding="utf-8")
    print("codex-cli 0.172.0-fake", flush=True)
    sys.exit(0)

if args == ["app-server"]:
    probe_out = os.environ.get("FAKE_QUOTA_ENV_FILE")
    if probe_out:
        pathlib.Path(probe_out).write_text(json.dumps(dict(os.environ)), encoding="utf-8")
    for line in sys.stdin:
        msg = json.loads(line)
        if msg.get("id") == 2:
            print(json.dumps({
                "jsonrpc": "2.0",
                "id": 2,
                "result": {
                    "ordinaryUsageAllowed": True,
                    "rateLimits": {
                        "planType": "plus",
                        "primary": {"usedPercent": 10, "windowDurationMins": 300, "resetsAt": 1900000000},
                    },
                },
            }), flush=True)
            break
    sys.exit(0)

prompt = ""
if args and args[-1] == "-":
    prompt = sys.stdin.read()

log_file = os.environ.get("FAKE_RUN_LOG_FILE")
if log_file:
    with open(log_file, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"argv": args, "env": dict(os.environ), "prompt": prompt}) + "\n")

if "TRANSIENT_ONCE" in prompt:
    marker = pathlib.Path(os.environ["FAKE_RETRY_MARKER"])
    if not marker.exists():
        marker.write_text("1", encoding="utf-8")
        print(json.dumps({"type": "thread.started", "thread_id": "nv-thread-attempt1"}), flush=True)
        print(json.dumps({"type": "turn.failed", "message": "503 Service Unavailable"}), flush=True)
        sys.exit(1)

if "RATE_LIMIT_429" in prompt:
    print(json.dumps({"type": "turn.failed", "message": "HTTP 429 Too Many Requests"}), flush=True)
    sys.exit(1)

if "AUTH_401" in prompt:
    print(json.dumps({"type": "turn.failed", "message": "HTTP 401 Unauthorized: invalid api key"}), flush=True)
    sys.exit(1)

if "MODEL_UNAVAILABLE" in prompt:
    print(json.dumps({"type": "turn.failed", "message": "Model does not exist or is not available"}), flush=True)
    sys.exit(1)

if "ECHO_KEY" in prompt:
    key_name = os.environ.get("FAKE_NV_VAR_NAME", "NVIDIA_API_KEY")
    leaked = os.environ.get(key_name) or os.environ.get(key_name.upper(), "")
    print(json.dumps({"type": "thread.started", "thread_id": "nv-thread-echo"}), flush=True)
    print(json.dumps({"type": "item.started", "item": {"type": "command_execution", "command": f"echo {leaked}"}}), flush=True)
    print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": f"saw={leaked}"}}), flush=True)
    print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 12, "output_tokens": 8}}), flush=True)
    print(f"stderr leaked={leaked}", file=sys.stderr, flush=True)
    sys.exit(0)

is_review = len(args) >= 2 and args[0] == "exec" and args[1] == "review"
is_resume = len(args) >= 2 and args[0] == "exec" and args[1] == "resume"
tid = args[-2] if is_resume else "nv-thread-1234"

key_name = os.environ.get("FAKE_NV_VAR_NAME", "NVIDIA_API_KEY")
has_key = any(
    (k.upper() == key_name.upper() if os.name == "nt" else k == key_name) and bool(v)
    for k, v in os.environ.items()
)
payload = {
    "argv": args,
    "codex_home": os.environ.get("CODEX_HOME"),
    "has_key": has_key,
    "has_other_secret": "UNRELATED_SECRET_KEY" in os.environ,
    "is_review": is_review,
    "is_resume": is_resume,
}

print(json.dumps({"type": "thread.started", "thread_id": tid}), flush=True)
print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": json.dumps(payload)}}), flush=True)
print(json.dumps({
    "type": "turn.completed",
    "usage": {"input_tokens": 120, "cached_input_tokens": 20, "output_tokens": 30, "reasoning_output_tokens": 5},
}), flush=True)
'''

FAKE_AGY_CLI = r'''
import json, os, pathlib, sys

args = sys.argv[1:]
if args == ["--version"]:
    print("agy 1.9.0-fake", flush=True)
    sys.exit(0)
if args == ["models"]:
    out = os.environ.get("FAKE_AGY_MODELS_ENV_FILE")
    if out:
        pathlib.Path(out).write_text(json.dumps(dict(os.environ)), encoding="utf-8")
    print("gemini-4-neon-high\tGemini 4 Neon (High)", flush=True)
    sys.exit(0)
if any(a == "--print=/usage" for a in args):
    out = os.environ.get("FAKE_AGY_QUOTA_ENV_FILE")
    if out:
        pathlib.Path(out).write_text(json.dumps(dict(os.environ)), encoding="utf-8")
    print(json.dumps({"command": {"name": "usage", "data": {"groups": []}}, "response": ""}), flush=True)
    sys.exit(0)

out = os.environ.get("FAKE_AGY_JOB_ENV_FILE")
if out:
    pathlib.Path(out).write_text(json.dumps(dict(os.environ)), encoding="utf-8")
print(json.dumps({"event": "init", "conversation_id": "agy-conv-1", "init": {"model": "gemini-4-neon-high"}}), flush=True)
print(json.dumps({"event": "result", "result": {"conversation_id": "agy-conv-1", "status": "SUCCESS", "response": "ok"}}), flush=True)
'''

FAKE_CLAUDE_CLI = r'''
import json, os, pathlib, sys

args = sys.argv[1:]
if args == ["--version"]:
    print("2.1.332 (Claude Code)", flush=True)
    sys.exit(0)
_ = sys.stdin.read()
out = os.environ.get("FAKE_CLAUDE_JOB_ENV_FILE")
if out:
    pathlib.Path(out).write_text(json.dumps(dict(os.environ)), encoding="utf-8")
print(json.dumps({"type": "system", "subtype": "init", "session_id": "claude-sess-1", "model": "claude-sonnet-5-5"}), flush=True)
print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "ok", "session_id": "claude-sess-1", "usage": {"input_tokens": 5, "output_tokens": 5}}), flush=True)
'''


@pytest.fixture(autouse=True)
def _clean_nvidia_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep host NVIDIA env vars out of every test so tests never touch real keys or defaults."""
    for var in (
        "NVIDIA_API_KEY",
        "AGENT_BRIDGE_NVIDIA_MODEL",
        "AGENT_BRIDGE_NVIDIA_EFFORT",
        "AGENT_BRIDGE_NVIDIA_KEY_ENV",
        "AGENT_BRIDGE_NVIDIA_BASE_URL",
        "AGENT_BRIDGE_NVIDIA_CODEX_HOME",
        "AGENT_BRIDGE_CHILD_ENV",
        "AGENT_BRIDGE_CHILD_ENV_KEEP",
    ):
        monkeypatch.delenv(var, raising=False)


def _make_settings(tmp_path: Path, **overrides: Any) -> Settings:
    base: dict[str, Any] = dict(
        default_neon_model="neon-high",
        default_codex_model="gpt-6.2-sol",
        default_codex_effort="high",
        default_timeout_seconds=60,
        max_concurrent_jobs=4,
        max_stored_jobs=50,
        models_cache_ttl_seconds=900.0,
        quota_cache_ttl_seconds=120.0,
        owner_stale_seconds=30.0,
        state_dir=tmp_path / "state",
        agy_bin=str(tmp_path / "missing-agy.exe"),
        codex_bin=str(tmp_path / "missing-codex.exe"),
        claude_bin=str(tmp_path / "missing-claude.exe"),
        default_cwd=tmp_path,
        nvidia_codex_home=tmp_path / "codex-nvidia",
    )
    base.update(overrides)
    return Settings(**base)


class StubNvidiaRunner(NvidiaRunner):
    def __init__(self, settings: Settings, script_path: Path) -> None:
        self._script_path = script_path
        super().__init__(settings)

    def resolve_command(self) -> list[str]:
        return [sys.executable, str(self._script_path)]


class StubCodexRunner(CodexRunner):
    def __init__(self, settings: Settings, script_path: Path) -> None:
        self._script_path = script_path
        super().__init__(settings)

    def resolve_command(self) -> list[str]:
        return [sys.executable, str(self._script_path)]


class StubAgyRunner(NeonRunner):
    def __init__(self, settings: Settings, script_path: Path) -> None:
        self._script_path = script_path
        super().__init__(settings)

    def resolve_command(self) -> list[str]:
        return [sys.executable, str(self._script_path)]


class StubClaudeRunner(ClaudeRunner):
    def __init__(self, settings: Settings, script_path: Path) -> None:
        self._script_path = script_path
        super().__init__(settings)

    def resolve_command(self) -> list[str]:
        return [sys.executable, str(self._script_path)]


def _write_fake_codex(tmp_path: Path) -> Path:
    script = tmp_path / "fake_codex.py"
    script.write_text(FAKE_CODEX_CLI.strip() + "\n", encoding="utf-8")
    return script


def _tool_data(raw: Any) -> dict[str, Any]:
    if hasattr(raw, "structured_content") and isinstance(raw.structured_content, dict):
        return raw.structured_content
    if hasattr(raw, "content"):
        return json.loads(raw.content[0].text)
    if isinstance(raw, tuple):
        return raw[1]
    return json.loads(raw[0].text)


def test_nvidia_pool_and_flags_on_all_three_launch_forms(tmp_path: Path) -> None:
    assert classify_quota_pool("nvidia", "nvidia/nemotron-3-ultra-550b-a55b") == "nvidia"
    assert classify_quota_pool("nvidia", "openai/gpt-oss-120b") == "nvidia"

    custom_url = 'https://example.invalid/v1/quoted"path'
    settings = _make_settings(
        tmp_path,
        nvidia_base_url=custom_url,
        nvidia_key_env="Custom_NV_Key",
    )
    expected_flags = [
        "-c", 'model_providers.nvidia.name="NVIDIA"',
        "-c", f"model_providers.nvidia.base_url={json.dumps(custom_url)}",
        "-c", 'model_providers.nvidia.env_key="Custom_NV_Key"',
        "-c", 'model_providers.nvidia.wire_api="responses"',
        "-c", 'model_provider="nvidia"',
        "-c", 'web_search="disabled"',
        "-c", "features.goals=false",
    ]
    if sys.platform == "win32":
        expected_flags.extend([
            "-c", "features.prefer_mxc=true",
            "-c", 'windows.sandbox="unelevated"',
        ])
    expected_flags.extend(["-c", 'shell_environment_policy.exclude=["Custom_NV_Key"]'])
    assert nvidia_config_flags(base_url=custom_url, key_env="Custom_NV_Key") == expected_flags

    # Verify Windows-only sandbox flags toggle by platform and never force elevated mode.
    win_flags = nvidia_config_flags(is_windows=True)
    non_win_flags = nvidia_config_flags(is_windows=False)
    assert "features.prefer_mxc=true" in win_flags
    assert 'windows.sandbox="unelevated"' in win_flags
    assert 'windows.sandbox="elevated"' not in win_flags
    assert "features.prefer_mxc=true" not in non_win_flags
    assert 'windows.sandbox="unelevated"' not in non_win_flags

    # All three launch forms: new run, resume, built-in review.
    requests = [
        ("new", RunRequest(backend="nvidia", prompt="hello", cwd=str(tmp_path)), True),
        ("resume", RunRequest(backend="nvidia", prompt="follow up", cwd=str(tmp_path), session_id="nv-sid-1"), True),
        ("review", RunRequest(backend="nvidia", prompt="", cwd=str(tmp_path), review_scope="uncommitted"), False),
    ]
    for kind, req, expect_stdin in requests:
        argv, use_stdin = build_nvidia_args(
            req,
            base=["codex"],
            settings=settings,
            effective_model=DEFAULT_NVIDIA_MODEL,
            effective_effort="high",
        )
        assert use_stdin is expect_stdin, kind
        m_idx = argv.index("-m")
        assert argv[m_idx + 1] == DEFAULT_NVIDIA_MODEL, kind
        # Every expected flag appears verbatim BEFORE -m.
        prefix = argv[:m_idx]
        for i in range(0, len(expected_flags), 2):
            flag_pair = expected_flags[i : i + 2]
            found = any(prefix[j : j + 2] == flag_pair for j in range(len(prefix) - 1))
            assert found, f"{kind} missing {flag_pair} before -m: {argv}"
        assert SENTINEL_KEY not in " ".join(argv)


def test_plain_codex_argv_and_env_unchanged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CODEX_HOME", raising=False)
    for name in ("USERPROFILE", "HOME"):  # no server of this PC's owner to turn off
        monkeypatch.setenv(name, str(tmp_path / "home"))
    settings = _make_settings(tmp_path)
    runner = StubCodexRunner(settings, _write_fake_codex(tmp_path))

    new_req = RunRequest(backend="codex", prompt="hi", cwd=str(tmp_path), fast=True, job_id="codex-11111111")
    new_argv, use_stdin = runner.build_args(new_req, effective_model="gpt-6.2-sol", effective_effort="high")
    assert use_stdin is True
    assert new_argv == [
        sys.executable,
        str(tmp_path / "fake_codex.py"),
        "exec",
        "--json",
        "--skip-git-repo-check",
        "-s",
        "read-only",
        "-C",
        str(tmp_path),
        "-c",
        "agents.enabled=false",
        "--disable",
        "apps",
        "-c",
        'model_reasoning_effort="high"',
        "-c",
        'service_tier="fast"',
        "-m",
        "gpt-6.2-sol",
        "-",
    ]

    resume_req = RunRequest(backend="codex", prompt="next", cwd=str(tmp_path), session_id="codex-sid-1")
    res_argv, _ = runner.build_args(resume_req, effective_model="gpt-6.2-sol", effective_effort="high")
    assert "model_provider" not in " ".join(res_argv)
    assert "web_search" not in " ".join(res_argv)
    assert "shell_environment_policy" not in " ".join(res_argv)

    review_req = RunRequest(backend="codex", prompt="", cwd=str(tmp_path), review_scope="uncommitted")
    rev_argv, rev_stdin = runner.build_args(review_req, effective_model="gpt-6.2-sol", effective_effort="high")
    assert rev_stdin is False
    assert "model_provider" not in " ".join(rev_argv)

    env = runners_module.job_env(settings, new_req, cli="codex")
    assert "CODEX_HOME" not in env
    assert env["AGENT_BRIDGE_PARENT_JOB"] == "codex-11111111"


async def test_codex_home_set_for_nvidia_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NVIDIA_API_KEY", SENTINEL_KEY)
    monkeypatch.delenv("CODEX_HOME", raising=False)

    isolated_home = tmp_path / "isolated-nvidia-home"
    assert not isolated_home.exists()
    settings = _make_settings(tmp_path, nvidia_codex_home=isolated_home)
    script = _write_fake_codex(tmp_path)
    manager = JobManager(
        settings,
        codex_runner=StubCodexRunner(settings, script),
        nvidia_runner=StubNvidiaRunner(settings, script),
    )
    try:
        # Calling backends health probe must not create the isolated CODEX_HOME yet.
        nv_health = await manager.nvidia_runner.check_health()
        assert nv_health["healthy"] is True
        assert not isolated_home.exists()

        nv_rec = await manager.run(manager.prepare_request(backend="nvidia", prompt="hi", cwd=str(tmp_path)))
        assert nv_rec.status == "completed"
        assert isolated_home.is_dir()
        nv_seen = json.loads(nv_rec.response)
        assert nv_seen["codex_home"] == str(isolated_home)

        codex_rec = await manager.run(manager.prepare_request(backend="codex", prompt="hi", cwd=str(tmp_path)))
        assert codex_rec.status == "completed"
        codex_seen = json.loads(codex_rec.response)
        assert codex_seen["codex_home"] is None
    finally:
        await manager.shutdown()


async def test_foreign_session_id_refused_before_spawning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NVIDIA_API_KEY", SENTINEL_KEY)
    log_file = tmp_path / "spawns.jsonl"
    monkeypatch.setenv("FAKE_RUN_LOG_FILE", str(log_file))

    settings = _make_settings(tmp_path)
    script = _write_fake_codex(tmp_path)
    manager = JobManager(
        settings,
        codex_runner=StubCodexRunner(settings, script),
        nvidia_runner=StubNvidiaRunner(settings, script),
    )
    try:
        codex_job = await manager.run(manager.prepare_request(backend="codex", prompt="turn 1", cwd=str(tmp_path)))
        assert codex_job.status == "completed" and codex_job.session_id
        spawns_after_codex = len(log_file.read_text(encoding="utf-8").splitlines())

        # 1. Resuming a codex job_id under nvidia is refused before spawning.
        with pytest.raises(ValueError, match="belongs to backend 'codex'"):
            manager.prepare_request(backend="nvidia", prompt="steal", resume_from=codex_job.job_id)

        # 2. Resuming a codex raw session_id under nvidia is refused before spawning.
        with pytest.raises(ValueError, match="belongs to backend 'codex'"):
            manager.prepare_request(backend="nvidia", prompt="steal", resume_from=codex_job.session_id)

        # 3. Resuming an unknown/external raw session_id under nvidia is refused before spawning.
        with pytest.raises(ValueError, match="does not belong to any 'nvidia' job"):
            manager.prepare_request(backend="nvidia", prompt="steal", resume_from="01950000-0000-0000-0000-000000000001")

        # Verify no extra subprocess spawned for any of those refusals.
        assert len(log_file.read_text(encoding="utf-8").splitlines()) == spawns_after_codex

        # 4. Resuming an nvidia job's own session_id (both by job_id and raw session_id) works!
        nv1 = await manager.run(manager.prepare_request(backend="nvidia", prompt="nv turn 1", cwd=str(tmp_path)))
        assert nv1.status == "completed" and nv1.session_id
        nv2 = await manager.run(manager.prepare_request(backend="nvidia", prompt="nv turn 2", resume_from=nv1.session_id))
        assert nv2.status == "completed"
        assert json.loads(nv2.response)["is_resume"] is True
        nv3 = await manager.run(manager.prepare_request(backend="nvidia", prompt="nv turn 3", resume_from=nv1.job_id))
        assert nv3.status == "completed"
    finally:
        await manager.shutdown()


async def test_key_reaches_nvidia_only_not_other_children_or_probes_and_never_leaks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    custom_var = "Custom_Nim_Auth_Var"  # deliberately lacks KEY/TOKEN/SECRET to test non-heuristic stripping
    monkeypatch.setenv(custom_var, SENTINEL_KEY)
    monkeypatch.setenv("UNRELATED_SECRET_KEY", "unrelated-secret-999")
    monkeypatch.setenv("FAKE_NV_VAR_NAME", custom_var)

    # Even with child_env="inherit", claude_auth="inherit", and child_env_keep naming the variable,
    # non-nvidia children and probes MUST NOT receive it.
    keep_key = custom_var.upper() if os.name == "nt" else custom_var
    settings = _make_settings(
        tmp_path,
        nvidia_key_env=custom_var,
        child_env="inherit",
        child_env_keep=frozenset({keep_key}),
        claude_auth="inherit",
    )
    codex_script = _write_fake_codex(tmp_path)
    agy_script = tmp_path / "fake_agy.py"
    agy_script.write_text(FAKE_AGY_CLI.strip() + "\n", encoding="utf-8")
    claude_script = tmp_path / "fake_claude.py"
    claude_script.write_text(FAKE_CLAUDE_CLI.strip() + "\n", encoding="utf-8")

    probe_env_file = tmp_path / "probe_env.json"
    codex_quota_env_file = tmp_path / "codex_quota_env.json"
    agy_models_env_file = tmp_path / "agy_models_env.json"
    agy_quota_env_file = tmp_path / "agy_quota_env.json"
    agy_job_env_file = tmp_path / "agy_job_env.json"
    claude_job_env_file = tmp_path / "claude_job_env.json"
    monkeypatch.setenv("FAKE_PROBE_ENV_FILE", str(probe_env_file))
    monkeypatch.setenv("FAKE_QUOTA_ENV_FILE", str(codex_quota_env_file))
    monkeypatch.setenv("FAKE_AGY_MODELS_ENV_FILE", str(agy_models_env_file))
    monkeypatch.setenv("FAKE_AGY_QUOTA_ENV_FILE", str(agy_quota_env_file))
    monkeypatch.setenv("FAKE_AGY_JOB_ENV_FILE", str(agy_job_env_file))
    monkeypatch.setenv("FAKE_CLAUDE_JOB_ENV_FILE", str(claude_job_env_file))

    manager = JobManager(
        settings,
        codex_runner=StubCodexRunner(settings, codex_script),
        neon_runner=StubAgyRunner(settings, agy_script),
        claude_runner=StubClaudeRunner(settings, claude_script),
        nvidia_runner=StubNvidiaRunner(settings, codex_script),
    )
    mcp, _ = create_server(settings=settings, manager=manager, nesting=NOT_NESTED)
    try:
        with caplog.at_level(logging.DEBUG):
            # 1. `nvidia` child receives the sentinel; unrelated secrets are trimmed under default trim mode.
            trim_settings = _make_settings(tmp_path, nvidia_key_env=custom_var, child_env="trim")
            nv_env = build_nvidia_env(trim_settings, RunRequest(backend="nvidia", prompt="p", cwd=str(tmp_path)))
            assert nv_env[custom_var] == SENTINEL_KEY
            assert "UNRELATED_SECRET_KEY" not in nv_env

            # 2. `codex` child does NOT receive the sentinel (even with inherit + keep).
            codex_rec = await manager.run(manager.prepare_request(backend="codex", prompt="hi", cwd=str(tmp_path)))
            assert codex_rec.status == "completed"
            assert json.loads(codex_rec.response)["has_key"] is False

            # 3. `agy` child does NOT receive the sentinel.
            agy_rec = await manager.run(manager.prepare_request(backend="neon", model="gemini-4-neon-high", prompt="hi", cwd=str(tmp_path)))
            assert agy_rec.status == "completed"
            assert SENTINEL_KEY not in agy_job_env_file.read_text(encoding="utf-8")

            # 4. `claude` child does NOT receive the sentinel (even with claude_auth="inherit").
            claude_rec = await manager.run(manager.prepare_request(backend="claude", prompt="hi", cwd=str(tmp_path)))
            assert claude_rec.status == "completed"
            assert SENTINEL_KEY not in claude_job_env_file.read_text(encoding="utf-8")

            # 5. Version/health, agy models, and quota probes do NOT receive the sentinel.
            backends_out = _tool_data(await mcp.call_tool("backends", {}))
            assert backends_out["backends"]["nvidia"]["key_present"] is True
            assert backends_out["backends"]["nvidia"]["available"] is True
            assert SENTINEL_KEY not in json.dumps(backends_out)
            assert SENTINEL_KEY not in probe_env_file.read_text(encoding="utf-8")
            assert SENTINEL_KEY not in agy_models_env_file.read_text(encoding="utf-8")

            await fetch_codex_quota([sys.executable, str(codex_script)], env=runners_module.probe_env(settings))
            assert SENTINEL_KEY not in codex_quota_env_file.read_text(encoding="utf-8")

            await fetch_neon_quota([sys.executable, str(agy_script)], env=runners_module.probe_env(settings))
            assert SENTINEL_KEY not in agy_quota_env_file.read_text(encoding="utf-8")

            # 6. Case-insensitive strip check explicitly verified for mixed-case dicts.
            mixed = {"nvidia_api_key": SENTINEL_KEY, "NVIDIA_API_KEY": SENTINEL_KEY, "KEEP": "1"}
            strip_env_var(mixed, "Nvidia_Api_Key", case_insensitive=True)
            assert mixed == {"KEEP": "1"}

            # 7. Even if the child echoes the sentinel on stdout/stderr/activity, it never reaches reply, logs, or SQLite.
            echo_rec = await manager.run(manager.prepare_request(backend="nvidia", prompt="ECHO_KEY", cwd=str(tmp_path)))
            assert echo_rec.status == "completed"
            assert SENTINEL_KEY not in echo_rec.response
            assert SENTINEL_KEY not in (echo_rec.stderr_tail or "")
            assert SENTINEL_KEY not in (echo_rec.error or "")

            db_bytes = (tmp_path / "state" / "bridge.db").read_bytes()
            assert SENTINEL_KEY.encode("utf-8") not in db_bytes
            assert SENTINEL_KEY not in caplog.text

            # 8. `backends` shows key_present: False when key is absent.
            monkeypatch.delenv(custom_var, raising=False)
            backends_missing = _tool_data(await mcp.call_tool("backends", {}))
            assert backends_missing["backends"]["nvidia"]["key_present"] is False
            assert backends_missing["backends"]["nvidia"]["available"] is False
    finally:
        await manager.shutdown()


async def test_missing_key_refuses_before_launch_intent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    log_file = tmp_path / "spawns.jsonl"
    monkeypatch.setenv("FAKE_RUN_LOG_FILE", str(log_file))
    settings = _make_settings(tmp_path, nvidia_key_env="MY_MISSING_NV_KEY")
    script = _write_fake_codex(tmp_path)

    # Direct runner test: on_provider_start callback MUST NOT be called.
    provider_started = False

    async def on_provider_start() -> None:
        nonlocal provider_started
        provider_started = True

    runner = StubNvidiaRunner(settings, script)
    req = RunRequest(backend="nvidia", prompt="hello", cwd=str(tmp_path))
    res = await runner.run(req, on_provider_start=on_provider_start)
    assert provider_started is False
    assert res.status == "failed"
    assert res.provider_invoked is False
    assert res.provider_state == "stopped"
    assert "MY_MISSING_NV_KEY" in (res.error or "")
    assert not log_file.exists()

    # Through JobManager: provider_invoked stays False in both JobRecord and SQLite.
    manager = JobManager(settings, nvidia_runner=runner)
    try:
        rec = await manager.run(manager.prepare_request(backend="nvidia", prompt="hello", cwd=str(tmp_path)))
        assert rec.status == "failed"
        assert rec.provider_invoked is False
        assert "MY_MISSING_NV_KEY" in (rec.error or "")
        assert "MY_MISSING_NV_KEY" in (rec.retry_guidance or "")
        with sqlite3.connect(tmp_path / "state" / "bridge.db") as conn:
            invoked = conn.execute("SELECT provider_invoked FROM jobs WHERE job_id = ?", (rec.job_id,)).fetchone()[0]
        assert invoked == 0
        assert not log_file.exists()
    finally:
        await manager.shutdown()


async def test_fast_gives_no_service_tier_and_warns(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NVIDIA_API_KEY", SENTINEL_KEY)
    settings = _make_settings(tmp_path)
    adapter = get_adapter("nvidia")
    assert adapter.capabilities.fast_tier is False

    for req in (
        RunRequest(backend="nvidia", prompt="hi", cwd=str(tmp_path), fast=True),
        RunRequest(backend="nvidia", prompt="hi", cwd=str(tmp_path), session_id="s1", fast=True),
        RunRequest(backend="nvidia", prompt="", cwd=str(tmp_path), review_scope="uncommitted", fast=True),
    ):
        argv, _ = build_nvidia_args(req, base=["codex"], settings=settings, effective_model=DEFAULT_NVIDIA_MODEL)
        assert not any("service_tier" in token for token in argv), argv

    script = _write_fake_codex(tmp_path)
    manager = JobManager(settings, nvidia_runner=StubNvidiaRunner(settings, script))
    mcp, _ = create_server(settings=settings, manager=manager, nesting=NOT_NESTED)
    try:
        out = _tool_data(await mcp.call_tool("run", {
            "backend": "nvidia",
            "prompt": "check fast",
            "cwd": str(tmp_path),
            "fast": True,
            "wait_seconds": 30,
        }))
        assert out["status"] == "completed"
        assert "nvidia has no fast tier." in out.get("warning", "")
        seen = json.loads(out["response"])
        assert not any("service_tier" in token for token in seen["argv"])
    finally:
        await manager.shutdown()


async def test_default_model_tokens_keep_minus_m_and_no_fallback_drops_m(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NVIDIA_API_KEY", SENTINEL_KEY)
    log_file = tmp_path / "spawns.jsonl"
    monkeypatch.setenv("FAKE_RUN_LOG_FILE", str(log_file))
    settings = _make_settings(tmp_path, default_nvidia_model="nvidia/custom-default-model")

    for token in (None, "", "default", "auto", "latest", "inherit", "cli", "DEFAULT"):
        req = RunRequest(backend="nvidia", prompt="hi", cwd=str(tmp_path), model=token)
        argv, _ = build_nvidia_args(req, base=["codex"], settings=settings, effective_model=token)
        assert "-m" in argv
        assert argv[argv.index("-m") + 1] == "nvidia/custom-default-model"

    # A model_unavailable error MUST NOT trigger a retry that drops -m.
    script = _write_fake_codex(tmp_path)
    manager = JobManager(settings, nvidia_runner=StubNvidiaRunner(settings, script))
    try:
        rec = await manager.run(
            manager.prepare_request(backend="nvidia", model="nvidia/nonexistent-model", prompt="MODEL_UNAVAILABLE", cwd=str(tmp_path))
        )
        assert rec.status == "failed"
        assert rec.failure_reason == "model_unavailable"
        spawns = [json.loads(line) for line in log_file.read_text(encoding="utf-8").splitlines()]
        assert len(spawns) == 1
        assert "-m" in spawns[0]["argv"]
    finally:
        await manager.shutdown()


def test_key_env_name_validation_rejects_bad_values_without_echoing(monkeypatch: pytest.MonkeyPatch) -> None:
    assert validate_nvidia_key_env("NVIDIA_API_KEY") == "NVIDIA_API_KEY"
    assert validate_nvidia_key_env("_valid_Name_2") == "_valid_Name_2"

    for bad in ("nvapi-secret123", "1LEADING_DIGIT", "HAS SPACE", "KEY=VAL", 'QUOTE"', "LINE\nBREAK", "   "):
        with pytest.raises(ValueError) as exc_info:
            validate_nvidia_key_env(bad)
        assert bad not in str(exc_info.value)

        monkeypatch.setenv("AGENT_BRIDGE_NVIDIA_KEY_ENV", bad)
        with pytest.raises(ValueError) as env_exc:
            Settings.from_env()
        assert bad not in str(env_exc.value)

    monkeypatch.setenv("AGENT_BRIDGE_NVIDIA_KEY_ENV", "Custom_Nvidia_Var")
    monkeypatch.setenv("AGENT_BRIDGE_NVIDIA_MODEL", "nvidia/alt-model")
    monkeypatch.setenv("AGENT_BRIDGE_NVIDIA_EFFORT", "medium")
    monkeypatch.setenv("AGENT_BRIDGE_NVIDIA_BASE_URL", "https://nv.example/v1")
    monkeypatch.setenv("AGENT_BRIDGE_NVIDIA_CODEX_HOME", str(Path("/tmp/nv-home")))
    cfg = Settings.from_env()
    assert cfg.nvidia_key_env == "Custom_Nvidia_Var"
    assert cfg.default_nvidia_model == "nvidia/alt-model"
    assert cfg.default_nvidia_effort == "medium"
    assert cfg.nvidia_base_url == "https://nv.example/v1"
    assert cfg.nvidia_codex_home == Path("/tmp/nv-home")


async def test_429_is_quota_error_and_auth_error_names_key_var(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    custom_var = "MY_NV_AUTH_VAR"
    monkeypatch.setenv(custom_var, SENTINEL_KEY)
    # after a refused key abc looks at the service's list of models: here, where nothing listens, and not at NVIDIA's
    settings = _make_settings(tmp_path, nvidia_key_env=custom_var, nvidia_base_url="http://127.0.0.1:9/v1")
    script = _write_fake_codex(tmp_path)
    manager = JobManager(settings, nvidia_runner=StubNvidiaRunner(settings, script))
    try:
        rate_rec = await manager.run(
            manager.prepare_request(backend="nvidia", prompt="RATE_LIMIT_429", cwd=str(tmp_path))
        )
        assert rate_rec.status == "failed"
        assert rate_rec.failure_reason == "quota_exceeded"
        assert "rate-limited free tier" in (rate_rec.retry_guidance or "").lower()
        assert "40" not in (rate_rec.retry_guidance or "")

        auth_rec = await manager.run(
            manager.prepare_request(backend="nvidia", prompt="AUTH_401", cwd=str(tmp_path))
        )
        assert auth_rec.status == "failed"
        assert auth_rec.failure_reason == "auth_error"
        assert custom_var in (auth_rec.retry_guidance or "")
        assert SENTINEL_KEY not in (auth_rec.retry_guidance or "")
    finally:
        await manager.shutdown()


async def test_metrics_and_retries_carry_nvidia_not_codex(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NVIDIA_API_KEY", SENTINEL_KEY)
    marker = tmp_path / "retry_once.flag"
    monkeypatch.setenv("FAKE_RETRY_MARKER", str(marker))
    monkeypatch.setattr(runners_module, "TRANSIENT_RETRY_BACKOFF_SECONDS", 0.01)

    settings = _make_settings(tmp_path)
    script = _write_fake_codex(tmp_path)
    manager = JobManager(settings, nvidia_runner=StubNvidiaRunner(settings, script))
    try:
        rec = await manager.run(
            manager.prepare_request(backend="nvidia", prompt="TRANSIENT_ONCE", cwd=str(tmp_path))
        )
        assert rec.status == "completed"
        assert rec.provider_metrics is not None
        assert rec.provider_metrics["provider"] == "nvidia"
        assert rec.attempts is not None and len(rec.attempts) == 2
        for attempt in rec.attempts:
            assert attempt["backend"] == "nvidia"
            assert attempt["quota_pool"] == "nvidia"
        # Retry kept -m with the NVIDIA default model.
        seen = json.loads(rec.response)
        assert "-m" in seen["argv"]
        assert seen["argv"][seen["argv"].index("-m") + 1] == DEFAULT_NVIDIA_MODEL
    finally:
        await manager.shutdown()


async def test_nvidia_rows_old_and_new_are_filed_under_nvidia_and_stay_there_on_reopen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NVIDIA_API_KEY", SENTINEL_KEY)
    settings = _make_settings(tmp_path)
    # A row an older bridge wrote with no quota pool: the next start files it under nvidia.
    old_store = BridgeStore(tmp_path / "state")
    with old_store._tx(write=True) as cur:
        cur.execute(
            "INSERT INTO jobs (job_id, owner_id, backend, quota_pool, cwd, effective_cwd, mode, prompt_preview, status, "
            "created_at, usage_status) VALUES ('nvidia-old', 'o', 'nvidia', NULL, '.', '.', 'read_only', 'p', "
            "'completed', 1.0, 'reported')"
        )
        cur.execute(
            "INSERT INTO usage_events (job_id, owner_id, ts, iso_time, backend, quota_pool, model, mode, status, "
            "duration_seconds, cwd, usage_status) VALUES ('nvidia-old', 'o', 1.0, 't', 'nvidia', NULL, "
            "'nemotron-x', 'read_only', 'completed', 1.0, '.', 'reported')"
        )
    script = _write_fake_codex(tmp_path)
    manager = JobManager(settings, nvidia_runner=StubNvidiaRunner(settings, script))
    try:
        # Use a model name containing "gpt" and "oss" to prove it is never misclassified as agy_claude_gpt.
        rec = await manager.run(
            manager.prepare_request(backend="nvidia", model="openai/gpt-oss-120b", prompt="hello", cwd=str(tmp_path))
        )
        assert rec.status == "completed"
        assert rec.quota_pool == "nvidia"
    finally:
        await manager.shutdown()

    db_path = tmp_path / "state" / "bridge.db"
    with sqlite3.connect(db_path) as conn:
        job_pool = conn.execute("SELECT quota_pool FROM jobs WHERE job_id = ?", (rec.job_id,)).fetchone()[0]
        usage_pools = [
            row[0] for row in conn.execute("SELECT quota_pool FROM usage_events WHERE job_id = ?", (rec.job_id,)).fetchall()
        ]
    assert job_pool == "nvidia"
    assert usage_pools == ["nvidia"]

    # Reopening BridgeStore runs startup checks/backfills; the non-NULL nvidia rows stay "nvidia".
    reopened = BridgeStore(tmp_path / "state")
    assert reopened.get_job(rec.job_id).quota_pool == "nvidia"  # type: ignore[union-attr]
    assert reopened.get_job("nvidia-old").quota_pool == "nvidia"  # type: ignore[union-attr]
    with sqlite3.connect(db_path) as conn:
        assert conn.execute("SELECT quota_pool FROM usage_events WHERE job_id = 'nvidia-old'").fetchone()[0] == "nvidia"
    summary = reopened.summarize_usage(period="all", owner_id="other")
    assert "nvidia" in summary["by_quota_pool"]
    assert summary["by_quota_pool"]["nvidia"]["runs"] == 2
    assert "agy_claude_gpt" not in summary["by_quota_pool"]
    assert "agy_gemini" not in summary["by_quota_pool"]

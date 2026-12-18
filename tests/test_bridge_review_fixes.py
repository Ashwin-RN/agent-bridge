"""The bridge's fixes after the outside review: a Claude job's environment, a configured Codex shim, the quota-pool
backfill, a start that finds the schema current, a long line in the Codex quota answer, the locks kept per repo, what
a job is started with, saying each thing once to the host, a status line that loads no backend, the stream log's
flushing, the readers' lines and the age limit on a job's files. No real CLI is started."""

from __future__ import annotations

import asyncio
import gc
import json
import os
import sqlite3
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from agent_bridge import runners, stream_log
from agent_bridge.backends.base import stdout_reader
from agent_bridge.backends.claude import ClaudeRunner, build_claude_args
from agent_bridge.backends.codex import build_codex_args, fetch_codex_quota, resolve_codex_command
from agent_bridge.config import Settings
from agent_bridge.models import JobRecord, RunRequest
from agent_bridge.nesting import NOT_NESTED
from agent_bridge.server import create_server
from agent_bridge.storage import JOB_FILES_MAX_AGE_SECONDS, REPLIES, BridgeStore


def _settings(tmp_path: Path, **overrides: Any) -> Settings:
    settings = Settings(
        default_neon_model="neon-high",
        default_codex_model=None,
        default_codex_effort=None,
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
    )
    return replace(settings, **overrides)


def _request(tmp_path: Path, **fields: Any) -> RunRequest:
    return RunRequest(**{"backend": "claude", "prompt": "hi", "cwd": str(tmp_path), "job_id": "claude-1", **fields})


# --- A Claude job's environment ---


@pytest.mark.parametrize("auth", ["plan", "inherit"])
def test_a_claude_job_gets_no_credential_but_its_plan_sign_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, auth: str
) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "gh-not-real")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-not-real")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "plan-sign-in")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-not-real")
    monkeypatch.setenv("CLAUDECODE", "1")
    env = ClaudeRunner(_settings(tmp_path, claude_auth=auth)).build_env(_request(tmp_path))
    assert "GITHUB_TOKEN" not in env and "OPENAI_API_KEY" not in env and "CLAUDECODE" not in env
    assert env["CLAUDE_CODE_OAUTH_TOKEN"] == "plan-sign-in"
    assert ("ANTHROPIC_API_KEY" in env) is (auth == "inherit")
    assert env["AGENT_BRIDGE_PARENT_JOB"] == "claude-1"


def test_a_claude_job_starts_small_unless_the_user_said_otherwise(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_bridge.chat.claude import CONNECTORS_ENV, CONNECTORS_OFF, LEFT_OUT_TOOLS

    monkeypatch.delenv(CONNECTORS_ENV, raising=False)
    runner = ClaudeRunner(_settings(tmp_path))
    assert runner.build_env(_request(tmp_path))[CONNECTORS_ENV] == CONNECTORS_OFF
    monkeypatch.setenv(CONNECTORS_ENV, "true")
    assert runner.build_env(_request(tmp_path))[CONNECTORS_ENV] == "true"
    for mode in ("read_only", "edit"):
        args = build_claude_args(_request(tmp_path, mode=mode), base=["claude"], effective_model=None,
                                 effective_effort=None)
        denied = args[args.index("--disallowedTools") + 1:]
        assert all(tool in denied for tools in LEFT_OUT_TOOLS.values() for tool in tools), (mode, args)


# --- Codex: a configured shim, its own sub-agents, a long line in the quota answer ---


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows starts a .cmd through cmd.exe")
def test_a_configured_codex_cmd_is_started_through_the_program_behind_it(tmp_path: Path) -> None:
    from agent_bridge.backends.codex import _find_windows_native_codex

    shim = tmp_path / "npm" / "codex.cmd"
    shim.parent.mkdir()
    shim.write_text("@echo off\r\n", encoding="utf-8")
    for pkg, triple in (("codex-win32-x64", "x86_64-pc-windows-msvc"), ("codex-win32-arm64", "aarch64-pc-windows-msvc")):
        exe = shim.parent / "node_modules" / "@openai" / pkg / "vendor" / triple / "bin" / "codex.exe"
        exe.parent.mkdir(parents=True)
        exe.write_bytes(b"")
    native = _find_windows_native_codex(shim.parent)
    assert native is not None
    assert resolve_codex_command(str(shim)) == [str(native)]


def test_a_codex_job_runs_without_codex_s_own_sub_agents(tmp_path: Path) -> None:
    from agent_bridge.chat.codex import NO_OWN_AGENTS

    for fields in ({}, {"session_id": "thread-1"}, {"review_scope": "uncommitted", "prompt": ""}):
        args, _ = build_codex_args(_request(tmp_path, backend="codex", **fields), base=["codex"],
                                   effective_model=None, effective_effort=None)
        assert ["-c", NO_OWN_AGENTS] == args[args.index(NO_OWN_AGENTS) - 1:args.index(NO_OWN_AGENTS) + 1], fields


CODEX_QUOTA = r'''
import json, sys
for line in sys.stdin:
    msg = json.loads(line)
    if msg.get("id") == 2:
        print(json.dumps({"method": "noise", "params": {"text": "x" * 200000}}), flush=True)
        print(json.dumps({"id": 2, "result": {"rateLimits": {"planType": "plus", "primary": {
            "usedPercent": 25, "windowDurationMins": 300, "resetsAt": 4102444800}}}}), flush=True)
        break
'''


async def test_a_long_line_before_the_codex_quota_answer_is_read_past(tmp_path: Path) -> None:
    script = tmp_path / "codex_quota.py"
    script.write_text(CODEX_QUOTA, encoding="utf-8")
    reading = await fetch_codex_quota([sys.executable, str(script)], timeout_seconds=20)
    assert reading["status"] == "ok", reading
    assert reading["windows"][0]["used_percent"] == 25


# --- The database ---


def test_old_nvidia_rows_are_filed_under_nvidia(tmp_path: Path) -> None:
    store = BridgeStore(tmp_path)
    with store._tx(write=True) as cur:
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
    BridgeStore(tmp_path)  # as the next start
    with store._tx(write=False) as cur:
        assert cur.execute("SELECT quota_pool FROM jobs WHERE job_id = 'nvidia-old'").fetchone()[0] == "nvidia"
        assert cur.execute("SELECT quota_pool FROM usage_events WHERE job_id = 'nvidia-old'").fetchone()[0] == "nvidia"


def test_a_start_that_finds_the_schema_current_waits_for_no_writer(tmp_path: Path) -> None:
    BridgeStore(tmp_path)
    writer = sqlite3.connect(tmp_path / "bridge.db", isolation_level=None)
    try:
        writer.execute("BEGIN IMMEDIATE")  # another bridge in the middle of a write
        began = time.monotonic()
        BridgeStore(tmp_path)
        assert time.monotonic() - began < 0.5
    finally:
        writer.execute("ROLLBACK")
        writer.close()


# --- The locks kept per repo ---


def test_a_repo_s_worktree_lock_goes_when_no_job_holds_it() -> None:
    lock = runners._repo_worktree_lock("repo-a")
    assert runners._repo_worktree_lock("repo-a") is lock
    del lock
    gc.collect()
    assert "repo-a" not in runners._WORKTREE_REPO_LOCKS


# --- What the host is told ---


async def test_each_thing_is_said_once_and_the_models_where_a_job_is_started(tmp_path: Path) -> None:
    mcp, manager = create_server(settings=_settings(tmp_path), nesting=NOT_NESTED)
    try:
        tools = {tool.name: tool.description or "" for tool in await mcp.list_tools()}
    finally:
        await manager.shutdown()
    texts = [mcp.instructions or "", *tools.values()]
    for said in ("`kind`", "in parallel", "max 300", "`resume_from`", "`completed`", "before a fan-out",
                 "dashboard", "Models:"):
        assert sum(said in text for text in texts) == 1, said
    assert "Models:" in tools["run"]


# --- The status line ---


def test_a_status_line_loads_no_backend(tmp_path: Path) -> None:
    script = (
        "import sys, json\n"
        "from agent_bridge.status_text import format_job_line\n"
        "job = {'backend': 'codex', 'requested_model': 'codex-default', 'status': 'running', 'created_at': 0}\n"
        "line = format_job_line(job, now=5)\n"
        "print(json.dumps([line, sorted(m for m in sys.modules if m.startswith('agent_bridge.backends'))]))\n"
    )
    out = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, check=True, timeout=60)
    line, loaded = json.loads(out.stdout)
    assert loaded == []
    assert "Codex's default model" in line


# --- The stream log and the readers ---


async def test_a_line_reaches_the_stream_file_soon_while_the_job_runs(tmp_path: Path) -> None:
    path = tmp_path / "job.jsonl"
    log = stream_log.StreamLog(path)
    log.start({"job_id": "job"})
    log.out("first")
    await asyncio.sleep(stream_log.FLUSH_SECONDS * 5)
    kinds = [json.loads(line)["k"] for line in path.read_text(encoding="utf-8").splitlines()]
    assert kinds == ["header", "out"]
    log.end("completed", 0)


class _Chunks:
    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = list(chunks)

    async def read(self, _n: int) -> bytes:
        return self._chunks.pop(0) if self._chunks else b""


async def test_the_reader_hands_on_each_line_whole_however_the_chunks_fall() -> None:
    class _Proc:
        stdout = _Chunks([b"one\ntw", b"o", b"\r\nthree\nfo", b"ur"])

    lines: list[str] = []
    await stdout_reader(_Proc(), lines.append)()
    assert lines == ["one\n", "two\r\n", "three\n", "four"]


# --- The age limit on a job's stream log and saved reply ---


def _job_files(state: Path, job_id: str, *, age: float) -> list[Path]:
    """`job_id`'s stream log and saved reply, last written `age` seconds ago."""
    paths = [stream_log.streams_dir(state) / f"{job_id}{stream_log.SUFFIX}", state / REPLIES / f"{job_id}.md"]
    for path in paths:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("prompt and output", encoding="utf-8")
        then = time.time() - age
        os.utime(path, (then, then))
    return paths


def _row(store: BridgeStore, job_id: str, status: str = "running") -> JobRecord:
    """A row as a job starts (`status` queued or running); returned as it ends, completed."""
    record = JobRecord(job_id=job_id, owner_id="owner-1", backend="codex", cwd=".", mode="read_only",
                       requested_model=None, model=None, prompt_preview="x", status=status,
                       started_at=time.time())
    store.insert_job(record)
    return replace(record, status="completed", finished_at=time.time())


def test_a_finished_jobs_old_files_go_when_a_job_ends_and_the_rows_stay(tmp_path: Path) -> None:
    state = tmp_path / "state"
    store = BridgeStore(state)
    store.finalize_job(_row(store, "codex-00000a1d"))
    month = JOB_FILES_MAX_AGE_SECONDS + 3600
    gone = _job_files(state, "codex-00000a1d", age=month) + _job_files(state, "codex-00000b2e", age=month)
    kept = _job_files(state, "codex-00000c3f", age=3600)
    store.finalize_job(_row(store, "codex-00000d40"))
    assert [p.exists() for p in gone] == [False] * len(gone)
    assert [p.exists() for p in kept] == [True] * len(kept)
    assert store.get_job("codex-00000a1d") is not None  # the row, and its usage, stay


def test_a_queued_or_running_jobs_files_are_never_touched_however_old(tmp_path: Path) -> None:
    state = tmp_path / "state"
    store = BridgeStore(state)
    _row(store, "codex-00000e51", "queued")
    _row(store, "codex-00000f62", "running")
    month = JOB_FILES_MAX_AGE_SECONDS + 3600
    kept = _job_files(state, "codex-00000e51", age=month) + _job_files(state, "codex-00000f62", age=month)
    store.finalize_job(_row(store, "codex-00000d40"))
    assert [p.exists() for p in kept] == [True] * len(kept)


def test_a_server_applies_the_age_limit_once_at_its_start(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    paths = _job_files(settings.state_dir, "codex-00000a1d", age=JOB_FILES_MAX_AGE_SECONDS + 3600)
    _server, manager = create_server(settings=settings, nesting=NOT_NESTED)
    assert not any(p.exists() for p in paths)
    asyncio.run(manager.shutdown())


def test_the_age_limit_never_raises(tmp_path: Path) -> None:
    state = tmp_path / "state"
    store = BridgeStore(state)
    _job_files(state, "codex-00000a1d", age=JOB_FILES_MAX_AGE_SECONDS + 3600)
    store.db_path = tmp_path / "no-such-folder" / "bridge.db"  # the rows cannot be read
    assert store.remove_old_job_files() == 0

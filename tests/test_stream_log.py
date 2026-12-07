"""The per-job stream log (`<state_dir>/streams/<job_id>.jsonl`) and the activity text it sits beside."""

from __future__ import annotations

import asyncio
import errno
import json
import os
import sys
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from agent_bridge import stream_log
from agent_bridge.backends.agy import NeonRunner
from agent_bridge.backends.claude import ClaudeRunner
from agent_bridge.backends.codex import CodexRunner, _describe_codex_event
from agent_bridge.backends.nvidia import NvidiaRunner
from agent_bridge.config import Settings
from agent_bridge.jobs import JobManager
from agent_bridge.models import JobRecord, RunRequest
from agent_bridge.storage import BridgeStore

FAKE_CODEX = r'''
import json, os, sys, time

args = sys.argv[1:]
prompt = sys.stdin.read()

def emit(obj):
    print(json.dumps(obj), flush=True)

if "SLEEP" in prompt:
    emit({"type": "thread.started", "thread_id": "thr-sleep"})
    emit({"type": "turn.started"})
    time.sleep(60)
    sys.exit(0)
if "FAIL" in prompt:
    emit({"type": "thread.started", "thread_id": "thr-fail"})
    emit({"type": "turn.failed", "message": "the model refused"})
    sys.exit(1)
if "LEAK" in prompt:
    key = os.environ.get("NVIDIA_API_KEY", "")
    emit({"type": "thread.started", "thread_id": "thr-leak"})
    emit({"type": "item.started", "item": {"type": "command_execution", "command": "echo " + key}})
    emit({"type": "item.completed", "item": {"type": "agent_message", "text": "saw " + key}})
    emit({"type": "turn.completed", "usage": {"input_tokens": 1, "output_tokens": 1}})
    print("stderr saw " + key, file=sys.stderr, flush=True)
    sys.exit(0)
if "MANY" in prompt:
    emit({"type": "thread.started", "thread_id": "thr-many"})
    for i in range(400):
        emit({"type": "item.completed", "item": {"type": "reasoning", "text": "r" * 100 + str(i)}})
    emit({"type": "item.completed", "item": {"type": "agent_message", "text": "many done"}})
    emit({"type": "turn.completed", "usage": {"input_tokens": 1, "output_tokens": 1}})
    sys.exit(0)

emit({"type": "thread.started", "thread_id": "thr-1"})
print("not json at all", flush=True)
emit({"type": "turn.started"})
emit({"type": "item.completed", "item": {"type": "agent_message", "text": "caf\u00e9 reply"}})
sys.stderr.write("warn one\nwarn two\npartial tail")
sys.stderr.flush()
emit({"type": "turn.completed", "usage": {"input_tokens": 3, "output_tokens": 2}})
'''

FAKE_AGY = r'''
import json, sys

args = sys.argv[1:]
if args and args[0] == "models":
    print("gemini-4-neon-high\tGemini 4 Neon (High)")
    sys.exit(0)
cid = "conv-tools"
def step(**kw):
    kw.setdefault("conversation_id", cid)
    print(json.dumps({"event": "step_update", "step_update": kw}), flush=True)
print(json.dumps({"event": "init", "conversation_id": cid, "init": {"model": "gemini-4-neon-high"}}), flush=True)
step(step_index=1, state="ACTIVE", step_type="tool", tool_name="run_command",
     tool_info={"name": "run_command", "parameters": {"CommandLine": "py -c \"print(6*7)\""}})
step(step_index=2, state="ACTIVE", step_type="tool", tool_name="read_file",
     tool_info={"name": "read_file", "parameters": {"Path": "notes.txt"}})
step(step_index=3, state="ACTIVE", step_type="tool", tool_name="run_command",
     tool_info={"name": "run_command", "parameters": {"CommandLine": "py -c \"" + "x" * 200 + "\""}})
step(step_index=4, state="DONE", step_type="agent_response", text_delta="ok")
print(json.dumps({"event": "result", "result": {"conversation_id": cid, "status": "SUCCESS", "response": "ok"}}), flush=True)
'''

FAKE_CLAUDE = r'''
import json, sys

_ = sys.stdin.read()
print(json.dumps({"type": "system", "subtype": "init", "session_id": "claude-sess-1", "model": "claude-sonnet-5-5"}), flush=True)
print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "ok", "session_id": "claude-sess-1", "usage": {"input_tokens": 5, "output_tokens": 5}}), flush=True)
'''

SENTINEL_KEY = "nvapi-stream-log-sentinel-7c1d"


def _settings(tmp_path: Path, **overrides: Any) -> Settings:
    base: dict[str, Any] = dict(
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
        nvidia_codex_home=tmp_path / "codex-nvidia",
    )
    base.update(overrides)
    return Settings(**base)


def _stub(cls: type, settings: Settings, script: Path) -> Any:
    class _Stub(cls):  # type: ignore[misc, valid-type]
        read_only_guard = ""

        def resolve_command(self) -> list[str]:
            return [sys.executable, str(script)]

    return _Stub(settings)


def _script(tmp_path: Path, name: str, body: str) -> Path:
    path = tmp_path / name
    path.write_text(body.strip() + "\n", encoding="utf-8")
    return path


def _manager(tmp_path: Path, **overrides: Any) -> JobManager:
    settings = _settings(tmp_path, **overrides)
    codex = _script(tmp_path, "fake_codex.py", FAKE_CODEX)
    return JobManager(
        settings,
        codex_runner=_stub(CodexRunner, settings, codex),
        nvidia_runner=_stub(NvidiaRunner, settings, codex),
        neon_runner=_stub(NeonRunner, settings, _script(tmp_path, "fake_agy.py", FAKE_AGY)),
        claude_runner=_stub(ClaudeRunner, settings, _script(tmp_path, "fake_claude.py", FAKE_CLAUDE)),
    )


def _records(manager: JobManager, job_id: str) -> list[dict[str, Any]]:
    path = stream_log.stream_path(manager.settings.state_dir, job_id)
    raw = path.read_bytes().decode("utf-8")
    assert raw.endswith("\n")
    return [json.loads(line) for line in raw.splitlines()]


async def _run(manager: JobManager, **kwargs: Any) -> Any:
    kwargs.setdefault("backend", "codex")
    return await manager.run(manager.prepare_request(**kwargs))


async def test_header_carries_full_prompt_and_job_fields(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    try:
        prompt = "Summarise this. " + ("long prompt \u00e9 " * 400) + "THE END"
        job = await _run(
            manager, prompt=prompt, effort="low", label="my label", parent_run="run-7", model="gpt-test",
        )
        assert job.status == "completed"
        header = _records(manager, job.job_id)[0]
        assert header["k"] == "header" and header["v"] == 1
        assert header["prompt"] == prompt
        assert len(job.prompt_preview) <= 120 < len(prompt)
        assert header["job_id"] == job.job_id
        assert header["backend"] == "codex"
        assert header["cli"] == "codex"
        assert header["model"] == "gpt-test"
        assert header["effort"] == "low"
        assert header["mode"] == "read_only"
        assert header["cwd"] == str(tmp_path)
        assert header["label"] == "my label"
        assert header["parent_run"] == "run-7"
        assert header["session_id"] is None
        started = header["started_at"]
        assert started.endswith("+00:00")
        from datetime import datetime

        assert abs(datetime.fromisoformat(started).timestamp() - time.time()) < 120
    finally:
        await manager.shutdown()


async def test_each_stdout_line_is_one_out_record_in_order(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    try:
        job = await _run(manager, prompt="plain run")
        assert job.status == "completed"
        assert job.response == "caf\u00e9 reply"
        records = _records(manager, job.job_id)
        outs = [r for r in records if r["k"] == "out"]
        assert [json.loads(r["line"])["type"] if r["line"].startswith("{") else r["line"] for r in outs] == [
            "thread.started", "not json at all", "turn.started", "item.completed", "turn.completed",
        ]
        assert json.loads(outs[3]["line"])["item"]["text"] == "caf\u00e9 reply"
        assert all(not r["line"].endswith(("\n", "\r")) for r in outs)
        times = [r["t"] for r in records if "t" in r]
        assert all(isinstance(t, float) and t >= 0 for t in times)
        assert times == sorted(times)
        assert records[0]["k"] == "header" and records[-1]["k"] == "end"
    finally:
        await manager.shutdown()


async def test_stderr_lines_become_err_records(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    try:
        job = await _run(manager, prompt="plain run")
        assert job.status == "completed"
        errs = [r["line"] for r in _records(manager, job.job_id) if r["k"] == "err"]
        assert errs == ["warn one", "warn two", "partial tail"]
    finally:
        await manager.shutdown()


@pytest.mark.parametrize("ending", ["completed", "failed", "cancelled", "timed_out"])
async def test_end_record_written_however_the_job_ends(tmp_path: Path, ending: str) -> None:
    manager = _manager(tmp_path)
    try:
        if ending in {"completed", "failed"}:
            job = await _run(manager, prompt="plain run" if ending == "completed" else "FAIL please")
        else:
            request = manager.prepare_request(backend="codex", prompt="SLEEP please")
            if ending == "timed_out":
                request.timeout_seconds = 2
            started = await manager.start_async(request)
            if ending == "cancelled":
                async with asyncio.timeout(15):
                    while manager._local_jobs[started.job_id].last_activity != "thinking":
                        await asyncio.sleep(0.02)
                await manager.cancel(started.job_id)
            [job] = await manager.wait_for([started.job_id], wait_seconds=30)
        assert job.status == ending
        records = _records(manager, job.job_id)
        assert [r["k"] for r in records].count("end") == 1
        end = records[-1]
        assert end["k"] == "end"
        assert end["status"] == ending
        assert end["exit_code"] == job.exit_code
        assert end["exit_code"] is None or isinstance(end["exit_code"], int)
        if ending == "completed":
            assert end["exit_code"] == 0
        if ending == "failed":
            assert end["exit_code"] == 1
        assert any(r["k"] == "out" for r in records)
    finally:
        await manager.shutdown()


class _FullDisk:
    """A file that takes the header, then fails every write as a full disk would."""

    def __init__(self) -> None:
        self.writes = 0

    def write(self, data: bytes) -> int:
        self.writes += 1
        if self.writes > 1:
            raise OSError(errno.ENOSPC, "No space left on device")
        return len(data)

    def flush(self) -> None:
        pass

    def close(self) -> None:
        pass


@pytest.mark.parametrize("failure", ["open", "write"])
async def test_stream_log_error_does_not_change_the_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str,
) -> None:
    manager = _manager(tmp_path)
    try:
        if failure == "open":
            # A file where the streams folder should be: the log cannot be opened at all.
            stream_log.streams_dir(manager.settings.state_dir).write_text("in the way", encoding="utf-8")
        else:
            monkeypatch.setattr(stream_log, "_open_file", lambda path: _FullDisk())
        job = await _run(manager, prompt="plain run")
        assert job.status == "completed"
        assert job.response == "caf\u00e9 reply"
        assert job.last_activity == "completed"
        assert job.usage is not None and job.usage["total_tokens"] == 5
    finally:
        await manager.shutdown()


async def test_redaction_applied_to_prompt_lines_and_stderr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NVIDIA_API_KEY", SENTINEL_KEY)
    manager = _manager(tmp_path)
    try:
        job = await _run(manager, backend="nvidia", prompt=f"LEAK and the key is {SENTINEL_KEY}")
        assert job.status == "completed"
        assert SENTINEL_KEY not in (job.response or "")
        path = stream_log.stream_path(manager.settings.state_dir, job.job_id)
        raw = path.read_text(encoding="utf-8")
        assert SENTINEL_KEY not in raw
        records = _records(manager, job.job_id)
        assert records[0]["prompt"] == "LEAK and the key is [REDACTED]"
        assert any(r["k"] == "out" and "echo [REDACTED]" in r["line"] for r in records)
        assert any(r["k"] == "err" and r["line"] == "stderr saw [REDACTED]" for r in records)
    finally:
        await manager.shutdown()


async def test_size_cap_writes_one_truncated_record(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stream_log, "MAX_BYTES", 8_000)
    manager = _manager(tmp_path)
    try:
        job = await _run(manager, prompt="MANY lines")
        assert job.status == "completed"
        assert job.response == "many done"
        records = _records(manager, job.job_id)
        kinds = [r["k"] for r in records]
        assert kinds.count("truncated") == 1
        cut = kinds.index("truncated")
        assert records[cut]["limit_bytes"] == 8_000
        assert all(k not in {"out", "err"} for k in kinds[cut + 1 :])
        assert kinds[-1] == "end" and records[-1]["status"] == "completed"
        before_cut = sum(len((json.dumps(r, ensure_ascii=False) + "\n").encode()) for r in records[:cut])
        assert before_cut <= 8_000
        assert kinds.count("out") > 10
    finally:
        await manager.shutdown()


@pytest.mark.parametrize(
    "backend,cli",
    [("codex", "codex"), ("nvidia", "codex"), ("neon", "agy"), ("claude", "claude")],
)
async def test_header_cli_names_the_stream_format(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, backend: str, cli: str,
) -> None:
    monkeypatch.setenv("NVIDIA_API_KEY", SENTINEL_KEY)
    manager = _manager(tmp_path)
    try:
        job = await _run(manager, backend=backend, prompt="plain run")
        assert job.status == "completed"
        records = _records(manager, job.job_id)
        assert records[0]["backend"] == backend
        assert records[0]["cli"] == cli
        assert any(r["k"] == "out" for r in records)
    finally:
        await manager.shutdown()


def _finished(job_id: str, ts: float, owner: str, cwd: Path) -> JobRecord:
    return JobRecord(
        job_id=job_id,
        owner_id=owner,
        backend="codex",
        cwd=str(cwd),
        mode="read_only",
        requested_model=None,
        model="gpt-test",
        prompt_preview="filler",
        status="completed",
        created_at=ts,
        started_at=ts,
        finished_at=ts + 0.1,
        duration_seconds=0.1,
        provider_state="stopped",
        provider_invoked=True,
    )


def test_prune_removes_stream_files_and_survives_a_locked_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = tmp_path / "state"
    store = BridgeStore(state, max_stored_jobs=20)
    owner = "owner-prune"
    store.register_owner(owner, os.getpid())
    base = time.time() - 1000.0

    def add(i: int) -> str:
        job_id = f"codex-p{i:04d}"
        record = _finished(job_id, base + i, owner, tmp_path)
        store.insert_job(replace(record, status="running", finished_at=None, duration_seconds=None))
        path = stream_log.stream_path(state, job_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{"k":"header"}\n', encoding="utf-8")
        store.finalize_job(record, touched_provider=True)
        return job_id

    ids = [add(i) for i in range(20)]
    orphan = stream_log.stream_path(state, "codex-norow000")
    orphan.write_text("{}\n", encoding="utf-8")
    assert all(stream_log.stream_path(state, j).exists() for j in ids)

    # The oldest job's file is held open, as a reader tailing it would: its delete fails.
    locked_path = stream_log.stream_path(state, ids[0])
    handle = open(locked_path, "rb")  # noqa: SIM115
    real_delete = stream_log._delete_file
    if os.name != "nt":
        def refuse_locked(path: Path) -> None:
            if Path(path) == locked_path and not handle.closed:
                raise PermissionError(errno.EACCES, "The process cannot access the file", str(path))
            real_delete(path)

        monkeypatch.setattr(stream_log, "_delete_file", refuse_locked)
    try:
        ids.append(add(20))  # prunes ids[0]
        assert store.get_job(ids[0]) is None
        assert locked_path.exists(), "a held file is left for a later prune"
        assert not orphan.exists(), "a file with no job row goes"
        assert all(stream_log.stream_path(state, j).exists() for j in ids[1:])
    finally:
        handle.close()

    ids.append(add(21))  # prunes ids[1], and retries ids[0]
    assert not locked_path.exists()
    assert not stream_log.stream_path(state, ids[1]).exists()
    assert all(stream_log.stream_path(state, j).exists() for j in ids[2:])


@pytest.mark.parametrize(
    "command,shown",
    [
        (
            '"C:\\\\WINDOWS\\\\System32\\\\WindowsPowerShell\\\\v1.0\\\\powershell.exe" -Command '
            "'Get-Content -LiteralPath notes.txt'",
            "Get-Content -LiteralPath notes.txt",
        ),
        (
            '"C:\\\\WINDOWS\\\\System32\\\\WindowsPowerShell\\\\v1.0\\\\powershell.exe" -NoProfile -Command '
            "'python -c \"print(6*7)\"'",
            'python -c "print(6*7)"',
        ),
        (
            '"C:\\\\Program Files\\\\PowerShell\\\\7\\\\pwsh.exe" -Command '
            "'function python { & py @args }\npython -c 1\nexit $LASTEXITCODE'",
            "function python { & py @args }; python -c 1; exit $LASTEXITCODE",
        ),
        ("/bin/bash -lc 'ls -la && git status'", "ls -la && git status"),
        ("bash -lc \"rg -n 'def run' src\"", "rg -n 'def run' src"),
        ("/bin/sh -c 'echo hi'", "echo hi"),
        ("git status --short", "git status --short"),
        ("bash script.sh arg", "bash script.sh arg"),
    ],
)
def test_codex_activity_shows_the_inner_command(command: str, shown: str) -> None:
    event = {"type": "item.started", "item": {"type": "command_execution", "command": command}}
    assert _describe_codex_event(event) == f"running command: {shown}"[: len("running command: ") + 80]


async def test_agy_activity_names_the_tool_and_command(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    runner = _stub(NeonRunner, settings, _script(tmp_path, "fake_agy.py", FAKE_AGY))
    activities: list[str] = []
    result = await runner.run(
        RunRequest(backend="neon", prompt="tools", cwd=str(tmp_path), model="neon-high"),
        on_activity=activities.append,
    )
    assert result.status == "completed"
    assert 'run_command: py -c "print(6*7)"' in activities
    assert "read_file (ACTIVE)" in activities
    long_one = [a for a in activities if a.startswith('run_command: py -c "xxx')]
    assert long_one and all(len(a) <= 60 and a.endswith("\u2026") for a in long_one)
    assert "agent_response (DONE)" in activities

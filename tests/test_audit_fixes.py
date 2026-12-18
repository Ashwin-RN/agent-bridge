"""Fixes from the audit of main at 7feeac6: a quota refusal agy ends with exit code 3, a progress line that cannot
be stored, a cancel whose read of the job fails, and the read-only instruction to agy."""

from __future__ import annotations

import asyncio
import re
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

from agent_bridge import file_changes
from agent_bridge.backends.agy import agy_quota_reset
from agent_bridge.config import Settings
from agent_bridge.jobs import JobManager
from agent_bridge.process_control import is_pid_alive
from agent_bridge.backends.agy import NeonRunner
from agent_bridge.backends.codex import CodexRunner


def _settings(tmp_path: Path, **overrides: object) -> Settings:
    base = dict(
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
    base.update(overrides)
    return Settings(**base)  # type: ignore[arg-type]


class StubCodexRunner(CodexRunner):
    def __init__(self, settings: Settings, script_path: Path) -> None:
        self._script_path = script_path
        super().__init__(settings)

    def resolve_command(self) -> list[str]:
        return [sys.executable, str(self._script_path)]


class StubAgyRunner(NeonRunner):
    """The real runner, read-only instruction included, with a stand-in for the CLI."""

    def __init__(self, settings: Settings, script_path: Path) -> None:
        self._script_path = script_path
        super().__init__(settings)

    def resolve_command(self) -> list[str]:
        return [sys.executable, str(self._script_path)]


AGY_HEAD = (
    "import json, sys, time\n"
    "from pathlib import Path\n"
    "if 'models' in sys.argv:\n"
    "    print('gemini-4-neon-high\\tGemini 4 Neon (High)')\n"
    "    sys.exit(0)\n"
)
# The text of the two jobs in the real job history that were filed as still running.
QUOTA_TEXT = ("5-hour third-party usage limit reached. Switch to Gemini models or wait for your limit to reset. "
              "Resets in 4h56m3s.")


# agy's own two error lines, as the jobs' stderr has them.
AGY_REFUSAL = (
    f"error: {QUOTA_TEXT}\n"
    'AGY_ERROR: {"short_error":"RESOURCE_EXHAUSTED (code 429): ' + QUOTA_TEXT + '","status":"RESOURCE_EXHAUSTED",'
    '"error_code":429,"code_kind":"http","retryable":true,"error_id":"00000000-0000-4000-8000-000000000000-1"}\n'
)


def _agy_refused(tmp_path: Path, *, also: str = "") -> Path:
    script = tmp_path / "agy_refused.py"
    script.write_text(
        AGY_HEAD
        + "print(json.dumps({'event': 'init', 'conversation_id': 'conv-refused', "
        "'init': {'model': 'gemini-4-neon-high'}}), flush=True)\n"
        + f"sys.stderr.write({AGY_REFUSAL!r})\n"
        + (f"sys.stderr.write({also + chr(10)!r})\n" if also else "")
        + "sys.exit(3)\n",
        encoding="utf-8",
    )
    return script


# --- L-278 ---


async def test_an_agy_quota_refusal_that_ends_with_exit_code_3_is_a_quota_failure_with_its_reset_time(
    tmp_path: Path,
) -> None:
    settings = _settings(tmp_path)
    manager = JobManager(settings, neon_runner=StubAgyRunner(settings, _agy_refused(tmp_path)))
    try:
        job = await manager.run(manager.prepare_request(backend="neon", prompt="go"))
        assert (job.status, job.failure_reason, job.provider_state) == ("failed", "quota_exceeded", "stopped")
        assert job.exit_code == 3 and QUOTA_TEXT in (job.error or "")
        # the reset, which agy gives as a length of time, is given as a time of day as well
        guidance = job.retry_guidance or ""
        assert "4h56m3s" in guidance
        stamp = re.search(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}Z", guidance)
        assert stamp is not None, guidance
        at = datetime.strptime(stamp.group(), "%Y-%m-%dT%H:%MZ").replace(tzinfo=timezone.utc).timestamp()
        assert job.finished_at is not None
        assert abs(at - (job.finished_at + 4 * 3600 + 56 * 60 + 3)) < 120
        # nothing says a turn goes on, so the session is not blocked: it is resumed with no confirmation
        assert manager.store.get_session_safety_block("neon", "conv-refused") is None
        again = await manager.run(manager.prepare_request(backend="neon", prompt="again", resume_from=job.job_id))
        assert again.failure_reason == "quota_exceeded"
    finally:
        await manager.shutdown()


async def test_an_agy_quota_refusal_beside_its_own_word_that_the_turn_goes_on_keeps_the_session_blocked(
    tmp_path: Path,
) -> None:
    settings = _settings(tmp_path)
    script = _agy_refused(tmp_path, also="print timeout elapsed while turn is still in progress")
    manager = JobManager(settings, neon_runner=StubAgyRunner(settings, script))
    try:
        job = await manager.run(manager.prepare_request(backend="neon", prompt="go"))
        assert (job.status, job.failure_reason, job.provider_state) == (
            "timed_out", "provider_timeout_still_running", "possibly_running",
        )
        assert manager.store.get_session_safety_block("neon", "conv-refused") is not None
        assert QUOTA_TEXT in (job.error or "") + (job.stderr_tail or "")
    finally:
        await manager.shutdown()


async def test_an_agy_reply_that_talks_of_quota_and_ends_with_exit_code_3_still_keeps_the_session_blocked(
    tmp_path: Path,
) -> None:
    # agy's own error lines are what says a turn was refused: the model's words about a quota are not
    script = tmp_path / "agy_talks.py"
    script.write_text(
        AGY_HEAD
        + "cid = 'conv-talks'\n"
        "print(json.dumps({'event': 'init', 'conversation_id': cid, 'init': {'model': 'gemini-4-neon-high'}}), "
        "flush=True)\n"
        "print(json.dumps({'event': 'step_update', 'step_update': {'conversation_id': cid, 'step_index': 1, "
        "'state': 'ACTIVE', 'step_type': 'agent_response', 'text_delta': 'The usage limit reached its quota of 429 "
        "requests, so the rate limit code'}}), flush=True)\n"
        "sys.exit(3)\n",
        encoding="utf-8",
    )
    settings = _settings(tmp_path)
    manager = JobManager(settings, neon_runner=StubAgyRunner(settings, script))
    try:
        job = await manager.run(manager.prepare_request(backend="neon", prompt="go"))
        assert (job.status, job.failure_reason, job.provider_state) == (
            "timed_out", "provider_timeout_still_running", "possibly_running",
        )
        assert manager.store.get_session_safety_block("neon", "conv-talks") is not None
    finally:
        await manager.shutdown()


# --- L-279 ---


def _codex_two_steps(tmp_path: Path) -> Path:
    script = tmp_path / "codex_steps.py"
    script.write_text(
        "import json, sys, time\n"
        "prompt = sys.stdin.read().strip()\n"
        "print(json.dumps({'type': 'thread.started', 'thread_id': 'thr-steps'}), flush=True)\n"
        "for n in (1, 2, 3):\n"
        "    print(json.dumps({'type': 'item.started', 'item': {'id': f'c{n}', 'type': 'command_execution', "
        "'command': f'echo {n}'}}), flush=True)\n"
        "    time.sleep(0.3)\n"
        "    print(json.dumps({'type': 'item.completed', 'item': {'id': f'c{n}', 'type': 'command_execution', "
        "'command': f'echo {n}', 'exit_code': 0, 'aggregated_output': str(n)}}), flush=True)\n"
        "print(json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message', 'text': 'OK:' + prompt}}), "
        "flush=True)\n"
        "print(json.dumps({'type': 'turn.completed', 'usage': {'input_tokens': 5, 'output_tokens': 2}}), flush=True)\n",
        encoding="utf-8",
    )
    return script


async def test_a_progress_line_that_cannot_be_stored_leaves_the_job_its_answer_and_is_said_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    settings = _settings(tmp_path)
    manager = JobManager(settings, codex_runner=StubCodexRunner(settings, _codex_two_steps(tmp_path)))
    real_update = manager.store.update_job_progress
    refused: list[dict[str, object]] = []

    def update_job_progress(job_id: str, **kwargs: object) -> None:
        if "last_activity" in kwargs and "status" not in kwargs:
            refused.append(kwargs)
            raise sqlite3.OperationalError("disk I/O error")
        real_update(job_id, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(manager.store, "update_job_progress", update_job_progress)
    try:
        with caplog.at_level("WARNING", logger="agent_bridge.jobs"):
            job = await manager.run(manager.prepare_request(backend="codex", prompt="A"))
        assert len(refused) >= 2, "the stand-in gave too few activity lines for the write to fail more than once"
        assert (job.status, job.response) == ("completed", "OK:A")
        stored = manager.store.get_job(job.job_id)
        assert stored is not None and (stored.status, stored.response) == ("completed", "OK:A")
        said = [r for r in caplog.records if "progress" in r.getMessage() and job.job_id in r.getMessage()]
        assert len(said) == 1
        detail = stored.to_detail()
        assert "disk I/O error" in detail["model_notice"] and detail["model_notice"].count("disk I/O error") == 1
    finally:
        await manager.shutdown()


# --- L-280 ---


async def test_cancel_stops_a_job_this_window_runs_when_the_job_cannot_be_read_from_the_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    script = tmp_path / "codex_hold.py"
    script.write_text(
        "import json, os, sys, time\n"
        "from pathlib import Path\n"
        f"Path({str(tmp_path)!r}, 'pid-held').write_text(str(os.getpid()))\n"
        "print(json.dumps({'type': 'thread.started', 'thread_id': 'thr-held'}), flush=True)\n"
        "time.sleep(60)\n",
        encoding="utf-8",
    )
    settings = _settings(tmp_path)
    manager = JobManager(settings, codex_runner=StubCodexRunner(settings, script))
    try:
        job = await manager.start_async(manager.prepare_request(backend="codex", prompt="hold"))
        async with asyncio.timeout(15):
            while manager.store.get_job(job.job_id).session_id != "thr-held":
                await asyncio.sleep(0.05)
        pid = int((tmp_path / "pid-held").read_text())
        real_get = manager.store.get_job

        def get_job(job_id: str) -> object:
            raise sqlite3.OperationalError("disk I/O error")

        monkeypatch.setattr(manager.store, "get_job", get_job)
        cancelled = await manager.cancel(job.job_id)
        assert cancelled.status == "cancelled" and cancelled.provider_state == "stopped"
        assert not is_pid_alive(pid)
        monkeypatch.setattr(manager.store, "get_job", real_get)
        stored = manager.store.get_job(job.job_id)
        assert stored is not None and stored.status == "cancelled"
    finally:
        await manager.shutdown()


# --- L-281 ---


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], cwd=cwd, check=True,
                   capture_output=True)


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / "kept.txt").write_text("kept\n", encoding="utf-8")
    (repo / "dirty.txt").write_text("one\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "start")
    (repo / "dirty.txt").write_text("changed before the job\n", encoding="utf-8")  # the owner's own, before the job
    return repo


def _agy_answers(tmp_path: Path, *, writes: str = "") -> Path:
    """An agy stand-in that keeps the prompt it was given, runs `writes` in its folder, then answers `{"ok": true}`."""
    script = tmp_path / "agy_answers.py"
    script.write_text(
        AGY_HEAD
        + "prompt = [a for a in sys.argv[1:] if a.startswith('--print=')][0][len('--print='):]\n"
        + f"Path({str(tmp_path / 'prompt-seen')!r}).write_text(prompt, encoding='utf-8')\n"
        + writes
        + "cid = 'conv-read-only'\n"
        "print(json.dumps({'event': 'init', 'conversation_id': cid, 'init': {'model': 'gemini-4-neon-high'}}), "
        "flush=True)\n"
        "print(json.dumps({'event': 'result', 'result': {'conversation_id': cid, 'status': 'SUCCESS', "
        "'response': '{\"ok\": true}', 'num_turns': 1, 'usage': {'input_tokens': 20, 'output_tokens': 5, "
        "'total_tokens': 25}}}), flush=True)\n",
        encoding="utf-8",
    )
    return script


async def test_a_read_only_agy_job_is_not_asked_for_a_last_line_and_its_result_lists_no_changed_file(
    tmp_path: Path,
) -> None:
    repo = _repo(tmp_path)
    settings = _settings(tmp_path)
    manager = JobManager(settings, neon_runner=StubAgyRunner(settings, _agy_answers(tmp_path)))
    try:
        job = await manager.run(manager.prepare_request(
            backend="neon", prompt="Answer with JSON and nothing else.", cwd=str(repo)))
        assert job.status == "completed", job.error
        sent = (tmp_path / "prompt-seen").read_text(encoding="utf-8")
        assert sent.endswith("Answer with JSON and nothing else.") and "read-only" in sent
        assert "one line" not in sent and "whether you changed" not in sent
        stored = manager.store.get_job(job.job_id)
        assert stored is not None
        detail = stored.to_detail()
        assert detail["response"] == '{"ok": true}'
        assert detail["files_changed"] == []
    finally:
        await manager.shutdown()


async def test_a_read_only_agy_job_that_changed_files_has_them_listed_in_its_result(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    writes = (
        "Path('new.txt').write_text('new')\n"
        "Path('kept.txt').write_text('edited')\n"
        "Path('dirty.txt').write_text('changed again, by the job')\n"
    )
    settings = _settings(tmp_path)
    manager = JobManager(settings, neon_runner=StubAgyRunner(settings, _agy_answers(tmp_path, writes=writes)))
    try:
        job = await manager.run(manager.prepare_request(backend="neon", prompt="look", cwd=str(repo)))
        assert job.status == "completed", job.error
        stored = manager.store.get_job(job.job_id)
        assert stored is not None
        assert sorted(stored.to_detail()["files_changed"]) == ["dirty.txt", "kept.txt", "new.txt"]
    finally:
        await manager.shutdown()


async def test_a_read_only_agy_job_outside_a_git_repository_says_nothing_about_changed_files(tmp_path: Path) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    settings = _settings(tmp_path)
    manager = JobManager(settings, neon_runner=StubAgyRunner(settings, _agy_answers(tmp_path)))
    try:
        job = await manager.run(manager.prepare_request(backend="neon", prompt="look", cwd=str(plain)))
        assert job.status == "completed", job.error
        stored = manager.store.get_job(job.job_id)
        assert stored is not None and "files_changed" not in stored.to_detail()
    finally:
        await manager.shutdown()


async def test_a_read_only_agy_job_stopped_after_it_changed_a_file_still_has_it_listed(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    script = tmp_path / "agy_writes_then_holds.py"
    script.write_text(
        AGY_HEAD
        + "Path('new.txt').write_text('new')\n"
        "print(json.dumps({'event': 'init', 'conversation_id': 'conv-held', "
        "'init': {'model': 'gemini-4-neon-high'}}), flush=True)\n"
        "time.sleep(60)\n",
        encoding="utf-8",
    )
    settings = _settings(tmp_path)
    manager = JobManager(settings, neon_runner=StubAgyRunner(settings, script))
    try:
        job = await manager.start_async(manager.prepare_request(backend="neon", prompt="look", cwd=str(repo)))
        async with asyncio.timeout(15):
            while manager.store.get_job(job.job_id).session_id != "conv-held":
                await asyncio.sleep(0.05)
        cancelled = await manager.cancel(job.job_id)
        assert cancelled.status == "cancelled"
        stored = manager.store.get_job(job.job_id)
        assert stored is not None and stored.to_detail()["files_changed"] == ["new.txt"]
    finally:
        await manager.shutdown()


async def test_a_first_commit_made_during_a_read_only_agy_job_is_listed(tmp_path: Path) -> None:
    repo = tmp_path / "fresh"
    repo.mkdir()
    _git(repo, "init", "-q")
    writes = (
        "import subprocess\n"
        "Path('first.txt').write_text('first')\n"
        "subprocess.run(['git', 'add', '.'], check=True)\n"
        "subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', 'commit', '-q', '-m', "
        "'first'], check=True)\n"
    )
    settings = _settings(tmp_path)
    manager = JobManager(settings, neon_runner=StubAgyRunner(settings, _agy_answers(tmp_path, writes=writes)))
    try:
        job = await manager.run(manager.prepare_request(backend="neon", prompt="look", cwd=str(repo)))
        assert job.status == "completed", job.error
        stored = manager.store.get_job(job.job_id)
        assert stored is not None and stored.to_detail()["files_changed"] == ["first.txt"]
    finally:
        await manager.shutdown()


async def test_a_file_moved_with_git_during_a_read_only_agy_job_is_listed_under_both_names(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    writes = "import subprocess\nsubprocess.run(['git', 'mv', 'kept.txt', 'moved.txt'], check=True)\n"
    settings = _settings(tmp_path)
    manager = JobManager(settings, neon_runner=StubAgyRunner(settings, _agy_answers(tmp_path, writes=writes)))
    try:
        job = await manager.run(manager.prepare_request(backend="neon", prompt="look", cwd=str(repo)))
        assert job.status == "completed", job.error
        stored = manager.store.get_job(job.job_id)
        assert stored is not None and stored.to_detail()["files_changed"] == ["kept.txt", "moved.txt"]
    finally:
        await manager.shutdown()


async def test_a_stop_that_comes_while_git_is_read_after_the_job_keeps_what_the_job_ended_with(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # agy says its turn goes on at the server and ends; the stop comes while the bridge reads Git after it
    repo = _repo(tmp_path)
    script = tmp_path / "agy_exit3.py"
    script.write_text(
        AGY_HEAD
        + "print(json.dumps({'event': 'init', 'conversation_id': 'conv-late-stop', "
        "'init': {'model': 'gemini-4-neon-high'}}), flush=True)\n"
        "sys.stderr.write('print timeout elapsed while turn is still in progress\\n')\n"
        "sys.exit(3)\n",
        encoding="utf-8",
    )
    reading = asyncio.Event()

    async def changed_since(before: object) -> list[str]:
        reading.set()
        await asyncio.sleep(30)
        return []

    monkeypatch.setattr(file_changes, "changed_since", changed_since)
    settings = _settings(tmp_path)
    manager = JobManager(settings, neon_runner=StubAgyRunner(settings, script))
    try:
        job = await manager.start_async(manager.prepare_request(backend="neon", prompt="go", cwd=str(repo)))
        async with asyncio.timeout(20):
            await reading.wait()
        await manager.cancel(job.job_id)
        stored = manager.store.get_job(job.job_id)
        assert stored is not None and stored.status == "cancelled"
        assert stored.provider_state == "possibly_running" and stored.session_id == "conv-late-stop"
        assert manager.store.get_session_safety_block("neon", "conv-late-stop") is not None
    finally:
        await manager.shutdown()


@pytest.mark.parametrize(("text", "span", "seconds"), [
    ("Resets in 4h56m3s.", "4h56m3s", 4 * 3600 + 56 * 60 + 3),
    ("resets in 2d 3h", "2d3h", 2 * 86400 + 3 * 3600),
    ("Resets in 500ms.", None, None),      # not a length in days, hours, minutes and seconds
    ("Resets in 2 months.", None, None),
    ("The limit resets soon.", None, None),
])
def test_agys_reset_length_is_read_only_in_the_units_it_is_written_in(
    text: str, span: str | None, seconds: int | None,
) -> None:
    got = agy_quota_reset(text, now=0.0)
    if span is None:
        assert got is None
        return
    assert got is not None and got[0] == span
    at = datetime.strptime(got[1], "%Y-%m-%dT%H:%MZ").replace(tzinfo=timezone.utc).timestamp()
    assert at == seconds - seconds % 60

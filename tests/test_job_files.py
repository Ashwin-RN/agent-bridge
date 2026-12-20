"""The age limit on a job's stream log and saved reply: which files a job's end deletes, which it never touches, and
that a server applies it once at its start and that it never raises. The rows, and their usage, always stay."""

from __future__ import annotations

import asyncio
import os
import time
from dataclasses import replace
from pathlib import Path

from test_surface import _settings

from agent_bridge import stream_log
from agent_bridge.models import JobRecord
from agent_bridge.nesting import NOT_NESTED
from agent_bridge.server import create_server
from agent_bridge.storage import JOB_FILES_MAX_AGE_SECONDS, REPLIES, BridgeStore

MONTH = JOB_FILES_MAX_AGE_SECONDS + 3600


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


def test_a_job_s_end_deletes_exactly_the_old_files_of_jobs_not_running_and_the_rows_stay(tmp_path: Path) -> None:
    state = tmp_path / "state"
    store = BridgeStore(state)
    store.finalize_job(_row(store, "codex-00000a1d"))
    _row(store, "codex-00000e51", "queued")
    _row(store, "codex-00000f62", "running")
    # old files of a finished job, and of a job with no row
    gone = _job_files(state, "codex-00000a1d", age=MONTH) + _job_files(state, "codex-00000b2e", age=MONTH)
    kept = (
        _job_files(state, "codex-00000c3f", age=3600)  # recent
        + _job_files(state, "codex-00000e51", age=MONTH) + _job_files(state, "codex-00000f62", age=MONTH)  # queued, running
        + _job_files(state, "notes", age=MONTH) + _job_files(state, "my-plan-for-next-year", age=MONTH)  # not a job's
    )
    store.finalize_job(_row(store, "codex-00000d40"))
    assert [p.exists() for p in gone] == [False] * len(gone)
    assert [p.exists() for p in kept] == [True] * len(kept)
    assert store.get_job("codex-00000a1d") is not None  # the row, and its usage, stay


def test_the_age_limit_leaves_a_folder_that_is_a_link_alone(tmp_path: Path) -> None:
    state, elsewhere = tmp_path / "state", tmp_path / "elsewhere"
    store = BridgeStore(state)
    elsewhere.mkdir()
    old = elsewhere / "codex-0123abcd.md"
    old.write_text("someone else's", encoding="utf-8")
    os.utime(old, (time.time() - MONTH,) * 2)
    link = state / REPLIES
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(elsewhere), str(link))
    else:
        link.symlink_to(elsewhere, target_is_directory=True)
    store.finalize_job(_row(store, "codex-89abcdef"))
    assert old.exists()


def test_a_server_applies_the_age_limit_once_at_its_start(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    paths = _job_files(settings.state_dir, "codex-00000a1d", age=MONTH)
    _server, manager = create_server(settings=settings, nesting=NOT_NESTED)
    assert not any(p.exists() for p in paths)
    asyncio.run(manager.shutdown())


def test_the_age_limit_never_raises(tmp_path: Path) -> None:
    state = tmp_path / "state"
    store = BridgeStore(state)
    _job_files(state, "codex-00000a1d", age=MONTH)
    store.db_path = tmp_path / "no-such-folder" / "bridge.db"  # the rows cannot be read
    assert store.remove_old_job_files() == 0

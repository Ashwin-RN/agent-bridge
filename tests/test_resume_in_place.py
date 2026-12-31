"""A resumed job goes on where its session was: in that project, and on the model that answered."""

from __future__ import annotations

import dataclasses
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from agent_bridge.jobs import JobManager
from test_surface import _settings

CODEX = """
import json, sys
sys.stdin.read()
print(json.dumps({"type": "thread.started", "thread_id": "t-1"}), flush=True)
if sys.argv[1] == "gpt-refused":
    print(json.dumps({"type": "turn.failed", "error": {"message": "The model gpt-refused does not exist"}}), flush=True)
    sys.exit(1)
print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": sys.argv[1]}}), flush=True)
print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 1, "output_tokens": 1}}), flush=True)
"""


def _project(path: Path) -> Path:
    path.mkdir()
    (path / "name.txt").write_text(path.name, encoding="utf-8")
    for args in (["init", "-q"], ["add", "."], ["-c", "user.name=x", "-c", "user.email=x@x", "commit", "-qm", "x"]):
        subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True)
    return path


@pytest.fixture
async def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """A bridge whose own default folder is another Git project, with a stand-in for Codex that says its model."""
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex-home"))
    script = tmp_path / "codex.py"
    script.write_text(CODEX, encoding="utf-8")
    monkeypatch.setattr("agent_bridge.backends.codex.build_codex_args", lambda *_, effective_model=None, **__: (
        [sys.executable, str(script), effective_model or "gpt-default"], True))
    manager = JobManager(dataclasses.replace(
        _settings(tmp_path), codex_bin=sys.executable, default_cwd=_project(tmp_path / "other")))
    yield manager, _project(tmp_path / "mine")
    await manager.shutdown()


async def _run(manager: JobManager, **given: Any) -> Any:
    return await manager.run(manager.prepare_request(**{"backend": "codex", "prompt": "x", **given}), wait_seconds=30)


@pytest.mark.parametrize("by", ["job_id", "session_id"])
async def test_a_new_worktree_for_a_session_is_made_of_its_own_project(world: Any, by: str) -> None:
    manager, mine = world
    job = await _run(manager, cwd=str(mine), mode="edit", worktree=True)
    # a second turn ran inside the worktree, so the last job's own folder is gone with it
    job = await _run(manager, resume_from=job.job_id, mode="edit")
    with sqlite3.connect(manager.store.db_path) as db:  # as one queued by session id while the first still ran is kept
        db.execute("UPDATE jobs SET cwd = ? WHERE job_id = ?", (str(manager.settings.default_cwd), job.job_id))
    subprocess.run(["git", "-C", str(mine), "worktree", "remove", "--force", job.worktree_path], check=True)
    again = {"resume_from": getattr(job, by), "mode": "edit", "worktree": True}
    fresh = await _run(manager, **again)
    assert fresh.status == "completed" and fresh.worktree_path != job.worktree_path
    assert (Path(fresh.worktree_path) / "name.txt").read_text(encoding="utf-8") == "mine"

    subprocess.run(["git", "-C", str(mine), "worktree", "remove", "--force", fresh.worktree_path], check=True)
    mine.rename(mine.with_name("moved"))
    with pytest.raises(ValueError, match="cwd"):  # its project is gone: the caller says where, the bridge does not guess
        manager.prepare_request(backend="codex", prompt="x", **again)
    named = manager.prepare_request(backend="codex", prompt="x", cwd=str(mine.with_name("moved")), **again)
    assert Path(named.cwd).name == "moved"


async def test_a_worktree_removed_before_the_job_starts_is_made_anew_of_its_project(world: Any) -> None:
    manager, mine = world
    job = await _run(manager, cwd=str(mine), mode="edit", worktree=True)
    waiting = manager.prepare_request(backend="codex", prompt="x", resume_from=job.job_id, mode="edit", worktree=True)
    waiting.cwd = str(manager.settings.default_cwd)  # as when the session was not yet known
    subprocess.run(["git", "-C", str(mine), "worktree", "remove", "--force", job.worktree_path], check=True)
    fresh = await manager.run(waiting, wait_seconds=30)
    assert (Path(fresh.worktree_path) / "name.txt").read_text(encoding="utf-8") == "mine"


async def test_a_resumed_job_asks_for_the_model_that_answered_and_not_the_one_refused(world: Any) -> None:
    manager, mine = world
    first = await _run(manager, cwd=str(mine), model="gpt-refused")
    assert (first.status, first.requested_model, first.response) == ("completed", "gpt-refused", "gpt-default")
    for token in (first.job_id, first.session_id):
        second = await _run(manager, resume_from=token)
        assert second.status == "completed" and not second.attempts and second.requested_model != "gpt-refused"
    named = manager.prepare_request(backend="codex", prompt="x", resume_from=first.job_id, model="gpt-refused")
    assert named.model == "gpt-refused"  # asked for by name, it is tried again


async def test_a_model_that_was_not_refused_is_asked_for_again(world: Any) -> None:
    manager, mine = world
    first = await _run(manager, cwd=str(mine), model="gpt-fine")
    assert (await _run(manager, resume_from=first.job_id)).response == "gpt-fine"

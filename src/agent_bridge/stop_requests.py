"""A request to stop a job, left for the bridge process that runs it.

`cancel` works only in the process that runs the job. A window that shows the job but cannot call that process's tools
(abc on agy) leaves an empty file named after the job in `<state_dir>/stops`. The process looks there while it runs
jobs, takes the file away and cancels the job as its own `cancel` does. The one who asked takes the file back when
nothing took it."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

STOPS_DIRNAME = "stops"
WATCH_SECONDS = 0.5  # how often a process that runs jobs looks


def valid_job_id(job_id: str) -> bool:
    """Whether `job_id` can be a job's id, and so name a file of its own."""
    return bool(job_id) and all(c.isalnum() or c in "-_." for c in job_id) and not job_id.startswith(".")


def _path(state_dir: Path, job_id: str) -> Path:
    if not valid_job_id(job_id):
        raise ValueError(f"{job_id!r} is not a job id")
    return Path(state_dir) / STOPS_DIRNAME / job_id


def ask(state_dir: Path, job_id: str) -> None:
    path = _path(state_dir, job_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()


def waiting(state_dir: Path, job_id: str) -> bool:
    """Whether the request for `job_id` is still there: nothing has taken it yet."""
    return _path(state_dir, job_id).exists()


def take(state_dir: Path, job_ids: Iterable[str]) -> list[str]:
    """Those of `job_ids` with a request, each request taken away. One that cannot be taken is left for the next look."""
    taken = []
    for job_id in job_ids:
        try:
            _path(state_dir, job_id).unlink()
        except (OSError, ValueError):
            continue
        taken.append(job_id)
    return taken

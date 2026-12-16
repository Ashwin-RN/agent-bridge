"""The tasks of the session in abc's window (`Tasks`), and a bridge job's work read from its stream log
(`job_log.JobLog`) while the window has the job open: what the job was asked as a `UserMessage`, the notes about the
job as `notice` and `error` steps, and its own steps as they are."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Collection, Coroutine
from dataclasses import fields, replace
from pathlib import Path
from typing import Any

from agent_bridge.chat import launches
from agent_bridge.chat.contract import OrchestratorError, TaskActivity, TaskUpdated, UserMessage
from agent_bridge.chat.job_log import JobItem, JobLog, JobNote, JobPrompt, collapse, valid_job_id
from agent_bridge.stream_events import StreamEvent, StreamGone

POLL_SECONDS = 0.25  # how often an open job's log is read
TAIL = 500  # a log that already holds more than this many steps opens on its newest part
WAITING = "Waiting for the log of job {job} in {folder}"
NO_LOG = "There is no stream log for job {job} in {folder}"
GONE = "This job's stream log was removed while it was open."
UNREAD = "This job's stream log could not be read: {error}"
LEFT_OUT = "The first {count} events of this job are not shown here. `agent-bridge watch {job}` prints the whole log."


def _event(task_id: str, item: JobItem) -> TaskActivity:
    if isinstance(item, JobPrompt):
        return TaskActivity(task_id, UserMessage(item.text))  # type: ignore[arg-type]
    if isinstance(item, JobNote):
        return TaskActivity(task_id, StreamEvent("error" if item.error else "notice", text=item.text))
    return TaskActivity(task_id, item)


async def follow(state_dir: Path, task_id: str, job_id: str, running: Callable[[], bool],
                 tell: Callable[[TaskActivity], None]) -> None:
    """Tells the job's work from its start until its log ends or the log cannot be read; cancelled to stop sooner.
    Raises ValueError for a job id that names no log."""
    log = JobLog(state_dir, job_id)
    first, waiting = True, False

    def note(text: str, error: bool = False) -> None:
        tell(_event(task_id, JobNote(text, error)))

    while True:
        try:
            items = await asyncio.to_thread(log.poll)
        except FileNotFoundError:
            if not running():
                note(NO_LOG.format(job=job_id, folder=log.path.parent), error=True)
                return
            if not waiting:
                waiting = True
                note(WAITING.format(job=job_id, folder=log.path.parent))
            items = []
        except StreamGone:
            note(GONE, error=True)
            return
        except OSError as exc:
            note(UNREAD.format(error=exc), error=True)
            return
        if items and first:
            items = collapse(items)
            asked = [item for item in items[:1] if isinstance(item, JobPrompt)]
            if len(items) > TAIL + len(asked):
                left_out = JobNote(LEFT_OUT.format(count=len(items) - TAIL - len(asked), job=job_id))
                items = [*asked, left_out, *items[-TAIL:]]
        first = first and not items
        for item in items:
            tell(_event(task_id, item))
        if log.ended:
            return
        await asyncio.sleep(POLL_SECONDS)


RUNNING = ("started", "progress")
NAME_CHARS = 40  # of an unnamed bridge job's prompt, as its name
NO_TASK = "That task is gone."
ONLY_JOBS = "No transcript to open for {name}: only a bridge job has one."
NOT_A_JOB = "No transcript to open for {name}: {job!r} is not a job id."


class Tasks:
    """The tasks of the session the window shows, as the route last told them, the steps that started agents, and the
    bridge jobs whose transcripts the window has open. Steps that start an agent, and a bridge job's row, are put in the
    window's words (`launches.py`)."""

    def __init__(self, state_dir: Path, tell: Callable[[Any], None],
                 spawn: Callable[[Coroutine[Any, Any, Any]], asyncio.Task[Any]]) -> None:
        self.state_dir, self.tell, self.spawn = state_dir, tell, spawn
        self.known: dict[str, TaskUpdated] = {}
        self._launched: dict[tuple[str, str | None], tuple[tuple[str, str, str], Any]] = {}
        self._following: dict[str, asyncio.Task[Any]] = {}

    def running(self, but: Collection[str] = ()) -> bool:
        """Whether a task runs, those named in `but` aside."""
        return any(task.state in RUNNING for task_id, task in self.known.items() if task_id not in but)

    def clear(self) -> None:
        """The session is left: its tasks and what was followed of them go."""
        for task in self._following.values():
            task.cancel()
        self._following.clear()
        self.known.clear()
        self._launched.clear()

    def worded(self, step: StreamEvent, scope: str = "") -> StreamEvent:
        """A step that starts an agent, and its result, as the window shows them: tool "Agent", with what it was asked
        and who does it. `scope`: the task whose step it is ("": the conversation's)."""
        if step.kind == "tool_call" and (words := launches.step_words(step.tool or "", step.input)) is not None:
            self._launched[(scope, step.item_id)] = (words, step.input)
        elif step.kind != "tool_result" or (scope, step.item_id) not in self._launched:
            return step
        words = self._launched[(scope, step.item_id)][0]
        return replace(step, tool=words[0], input={"description": words[1], "who": words[2]})

    def update(self, event: TaskUpdated) -> TaskUpdated:
        """Keeps what the event says of its task, and gives it as the window is told it: a bridge job by who runs it
        and by its name, or the first line of what it was asked."""
        old = self.known.get(event.task_id)
        merged = event if old is None else replace(old, **{  # what it says now, over what was said before
            f.name: value for f in fields(event) if (value := getattr(event, f.name)) not in (None, "", False)})
        self.known[event.task_id] = merged
        if old is not None and event.job_id and old.job_id and event.job_id != old.job_id \
                and event.task_id in self._following:
            self._follow(merged)  # the route corrected the job: the open transcript follows the new one
        if merged.kind != "bridge":
            return event
        name = merged.name
        if not name and (launch := self._launched.get(("", merged.item_id))) is not None:
            asked = launch[1].get("prompt") if isinstance(launch[1], dict) else None
            line = asked.strip().splitlines()[0] if isinstance(asked, str) and asked.strip() else ""
            name = line if len(line) <= NAME_CHARS else line[:NAME_CHARS - 1].rstrip() + "…"
        detail = event.detail and launches.tidy(event.detail, (merged.name, merged.label, merged.backend),
                                                merged.ran_on or merged.model)
        return replace(event, backend=launches.who(merged.backend, merged.model, merged.ran_on) or None,
                       name=name or None, detail=detail)

    def open(self, task_id: str) -> None:
        task = self.known.get(task_id)
        if task is None:
            raise OrchestratorError(NO_TASK)
        name = task.name or task.label or task_id
        if not task.job_id:
            if task.activity:
                return  # its work came all along
            raise OrchestratorError(ONLY_JOBS.format(name=name))
        if not valid_job_id(task.job_id):
            raise OrchestratorError(NOT_A_JOB.format(name=name, job=task.job_id))
        self._follow(task)

    def _follow(self, task: TaskUpdated) -> None:
        self.close(task.task_id)
        running = lambda: (t := self.known.get(task.task_id)) is not None and t.state in RUNNING  # noqa: E731
        self._following[task.task_id] = self.spawn(follow(self.state_dir, task.task_id, task.job_id or "", running,
                                                          self.tell))

    def close(self, task_id: str) -> None:
        if (task := self._following.pop(task_id, None)) is not None:
            task.cancel()

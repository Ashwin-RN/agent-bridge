"""Bridge jobs that Codex starts, as task rows: one `TaskUpdated` task per `agent-bridge` `run` call.

Codex passes on no progress of a tool call, so all it says about a bridge job is the `run` call's own
`item/started` and `item/completed`, and the results of the `jobs` and `cancel` calls. Everything else comes
from the job's stream log, `<state_dir>/streams/<job_id>.jsonl`, and only when the adapter was given a state
folder. Nothing here writes, creates or deletes anything under it.

- The task's id and `item_id` are the call's item id. `name`, `backend` and `model` are the call's `label`,
  `backend` and `model` arguments (a backend or model the call left out is taken from its result, and sent on
  as `progress` when it comes), `label` is `agent-bridge/run` (the word the Claude route's tasks carry),
  `kind` is `bridge`. `detail` is the job's activity while it runs, and at its end the same words the Claude
  route ends with (`agent-bridge/run completed`), or the reason a job failed. `usage` is the job's token
  counts, when a result carries them.
- `ran_on` is the model the job runs on as the bridge last said it: the `model` of a `run`, `jobs` or `cancel`
  result naming the job, or the model the job's own CLI names as it starts, in its log (agy's `init` event, Claude
  Code's `system` `init`: where the bridge reads it). It goes with the task's next event and never with one of its
  own, so a result for a job still running changes nothing until then, and one that comes after the task ended is
  not sent (unless it names another job, whose end is then said again). A task given another job forgets it.
- `started` at the call's `item/started`; `progress` with the job id as soon as it is known; `progress` with
  a new `detail` when the job's activity changes, at most once per `PROGRESS_SECONDS`; one end state:
  `finished`, `failed` or `stopped`. An ended task never changes again.
- The end comes from whichever is first: the call's own result when its job has ended (also a result that
  arrives late, in a later turn or with no turn open), a `jobs` or `cancel` result naming the job, the reply
  to a cancel this adapter sent, or the log's `end` record.
- A waited run (`wait_seconds`) keeps its job id off the wire until it returns. With a state folder the
  log is found by its header (`expected_header`, `header_matches`), each log given to one call at most. Calls
  with the same expected header are given their logs together, in the order the calls started (see
  `_assign`). The search gives up after `MATCH_SECONDS`, and the call's result is the fallback. A job id from
  the wire is the truth: it replaces one found in the logs, and no two tasks ever hold the same job id.
- A job's log is followed off the event loop (`LogFollower` reads in a worker thread) until its `end`
  record, until the task ends another way, or until `shut()`. The activity line is made by the bridge's own
  code: each backend adapter's `describe_event`, and for agy the runner's step description.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from agent_bridge.chat.contract import OrchestratorError, TaskUpdated
from agent_bridge.chat.rpc import RpcClosed
from agent_bridge.chat.subagent import valid_job_id
from agent_bridge.stream_events import STREAM_SUFFIX, StreamGone, StreamLogReader, read_header, stream_path, streams_dir

TASK_LABEL = "agent-bridge/run"  # the Claude route's word for the same task, so both rows read the same
RUN, JOBS, CANCEL = "run", "jobs", "cancel"
STOPPED_WITH_TURN = "Stopped with its turn"

# A queued job writes its log only once it has a concurrency slot (and its worktree, if any), so a waited run
# is looked for this long; the call's own result gives the job id in the end anyway.
MATCH_SECONDS = 120.0
MATCH_POLL_FIRST = 0.25  # the log appeared within a quarter second of the call in every capture
MATCH_FAST_SECONDS = 5.0  # polled every MATCH_POLL_FIRST this long after the newest call, then MATCH_POLL_MAX
MATCH_POLL_MAX = 2.0
MATCH_SLACK_SECONDS = 2.0  # a header's `started_at` may be this much older than the call and still count
# Calls with the same arguments wait this long, from when the first of their logs was seen, for as many logs as
# there are calls before the logs are given out; past it, the logs seen go to the earliest calls.
MATCH_TWINS_SECONDS = 2.0
FOLLOW_POLL_SECONDS = 0.25
PROGRESS_SECONDS = 1.0
CLOSE_POLL_SECONDS = 0.1  # at close, how often to look again for a job id learned while waiting

END_STATE = {"completed": "finished", "failed": "failed", "timed_out": "failed", "cancelled": "stopped"}

Emit = Callable[[TaskUpdated], None]
Failed = Callable[[str, str], None]  # (the Orchestrator method, a message): a CallFailed
Cancel = Callable[[str, Callable[[Any], None]], "asyncio.Future[Any]"]  # (job id, on_reply) -> its future


@dataclass
class BridgeTask:
    task_id: str
    arguments: dict[str, Any]
    since: float  # wall-clock seconds the call started: its job's log cannot be older
    seen_at: float  # monotonic seconds the call was seen, for how long its log is looked for
    turn: str | None  # Codex's turn id the call started in
    waited: bool
    seq: int = 0  # the order the calls were seen in, for calls that started in the same millisecond
    abc_turn: str | None = None  # the abc turn the call started in, for Stop
    name: str | None = None
    backend: str | None = None
    model: str | None = None
    job_id: str | None = None
    from_log: bool = False  # the job id was found in the logs, not given by the wire
    ended: str | None = None
    call_open: bool = True  # no `item/completed` yet, and one may still come
    interrupted: bool = False  # its turn was stopped while the call was open
    matching: bool = False  # looked for among the logs
    stop_call: str | None = None  # "stop_task" or "interrupt": a stop asked for before the job id was known
    detail: str | None = None  # the last detail sent
    detail_at: float | None = None
    usage: dict[str, int] | None = None
    ran_on: str | None = None  # the model the job runs on, as the bridge last said it (`TaskUpdated.ran_on`)
    expected: dict[str, Any] | None = None  # the header fields its log must hold
    expected_read: bool = False  # `expected` was worked out (None then means no log can be its own)
    follower: asyncio.Task[None] | None = None

    @property
    def title(self) -> str:
        return self.name or (f"job {self.job_id}" if self.job_id else "the bridge job")


class BridgeTasks:
    """The bridge tasks of one Codex session. Every method runs on the event loop; none blocks on disk.

    `emit` sends a `TaskUpdated`, `failed` a `CallFailed`. `cancel(job_id, on_reply)` writes the bridge's
    `cancel` tool call and returns its future; it raises `OrchestratorError` when it cannot be written.
    """

    def __init__(self, emit: Emit, failed: Failed, cancel: Cancel, state_dir: Path | None) -> None:
        self._emit = emit
        self._failed = failed
        self._cancel = cancel
        self.state_dir = Path(state_dir) if state_dir is not None else None
        self.match_seconds = MATCH_SECONDS
        self.tasks: dict[str, BridgeTask] = {}
        self._seq = 0
        self._wire_ids: set[str] = set()  # job ids the wire gave: never given to another call from a log
        self._cancelling: dict[str, asyncio.Future[Any]] = {}  # job id: the cancel sent for it, not answered yet
        self._headers: dict[str, dict[str, Any]] = {}  # log file name: its header, read once
        self._first_seen: dict[str, float] = {}  # log file name: monotonic seconds its header was first read
        self._matcher: asyncio.Task[None] | None = None
        self._retired: list[asyncio.Task[None]] = []  # followers stopped because their task's job id changed
        self._close_sent: dict[str, asyncio.Future[Any]] | None = None  # while `cancel_all` waits
        self._close_dead = False  # at close, Codex could no longer be written to
        self._shut = False

    def running(self) -> int:
        """How many tasks have not ended: jobs started and not yet known to have stopped, whatever the turn."""
        return sum(1 for task in self.tasks.values() if not task.ended)

    @property
    def closing(self) -> bool:
        """`cancel_all` is waiting: the bridge's item lines are still wanted."""
        return self._close_sent is not None and not self._shut

    # --- what Codex sends -------------------------------------------------------------------------

    def on_item(self, method: str, item: dict[str, Any], turn: str | None, abc_turn: str | None = None) -> None:
        """One `item/started` or `item/completed` of an `agent-bridge` tool call of the session's own thread.
        `turn` is Codex's turn id on the line, `abc_turn` the abc turn open when it came."""
        if self._shut:
            return
        tool = item.get("tool")
        item_id = _str(item.get("id"))
        if tool == RUN and item_id:
            task = self.tasks.get(item_id) or self._start(item_id, item, turn, abc_turn)
            if method == "item/completed":
                self._run_completed(task, item)
        elif tool in (JOBS, CANCEL) and method == "item/completed" and not _call_failed(item):
            self._reports(_structured(item.get("result")))

    def turn_ended(self, turn: str | None, interrupted: bool) -> None:
        """A Codex turn of the session ended. A turn stopped with a run call still open gets no `item/completed`
        for it, and the bridge cancels the job itself. Such a task ends `stopped` now when nothing else can end
        it: no job id and no log being looked for, or a job id whose log is not being followed (it was lost or
        cannot be read). With its log followed it ends from the log, and while its log is looked for it ends
        from the log or `stopped` when the search gives up. A call still open in a turn that ended any other
        way is left for its late completion."""
        if not interrupted or self._shut:
            return
        for task in list(self.tasks.values()):
            if not task.call_open or task.ended or (task.turn is not None and turn is not None and task.turn != turn):
                continue
            task.call_open = False
            task.interrupted = True
            if (task.job_id is None and not task.matching) or (task.job_id is not None and not _following(task)):
                self._end(task, "stopped", STOPPED_WITH_TURN)

    # --- stop and close ---------------------------------------------------------------------------

    def stop(self, task_id: str) -> None:
        """stop_task. Writes the bridge's `cancel` for the task's job and returns at once; the reply ends the task.

        An unknown task or one that already ended raises `OrchestratorError`. A task whose job id is not known
        yet but is being looked for in the logs is stopped the moment the id is found. One whose id can come
        only with the call's result (no state folder) raises: Codex returns a waited call when its job ends."""
        task = self.tasks.get(task_id)
        if task is None:
            raise OrchestratorError(f"There is no task {task_id}.")
        if task.ended:
            raise OrchestratorError(f"{task.title} has already ended.")
        if task.job_id is None:
            if task.matching:
                task.stop_call = "stop_task"
                return
            raise OrchestratorError(f"The job id of {task.title} is not known yet, so it cannot be stopped. Stop "
                                    f"(Esc) cancels a job Codex is still waiting for.")
        if task.job_id not in self._cancelling:
            self._send_cancel(task, "stop_task")

    def stop_turn(self, abc_turn: str | None) -> None:
        """Stop ended the abc turn `abc_turn`: cancels every job a `run` call of it started that has not ended,
        without waiting. A job whose log is still looked for is cancelled the moment it is found. A waited run
        with no job id and no log looked for was ended `stopped` with its turn (the bridge cancels the job
        Codex was waiting on itself). A refusal is one `CallFailed("interrupt", ...)`."""
        if abc_turn is None or self._shut:
            return
        for task in list(self.tasks.values()):
            if task.abc_turn != abc_turn or task.ended:
                continue
            if task.job_id is not None:
                if task.job_id not in self._cancelling:
                    self._send_cancel(task, "interrupt")
            elif task.matching and task.stop_call is None:
                task.stop_call = "interrupt"

    async def cancel_all(self, seconds: float) -> None:
        """At close: cancels every job of this session that is known and has not ended, and waits for the replies
        for `seconds` in all. While it waits, a job whose id is learned (a run's receipt, a log found) is
        cancelled too, and it waits on as long as a run call that returns at once is still open or a young
        search for a log goes on (see `_close_may_learn`); it stops at once when Codex is gone. A job whose
        id was never learned cannot be cancelled. A job not confirmed (no reply in time, or Codex gone before
        it answered) is one `CallFailed("close", ...)`. Nothing is raised."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + seconds
        self._close_sent = {}
        self._close_dead = False
        try:
            for task in list(self.tasks.values()):
                self._close_one(task)
            while not self._close_dead and not self._shut:
                if any(_closed(future) for future in self._close_sent.values()):
                    break  # Codex is gone: no reply and no line will come
                pending = [future for future in self._close_sent.values() if not future.done()]
                if not pending and not self._close_may_learn():
                    break
                left = deadline - loop.time()
                if left <= 0:
                    break
                if pending:
                    await asyncio.wait(pending, timeout=min(left, CLOSE_POLL_SECONDS),
                                       return_when=asyncio.FIRST_COMPLETED)
                else:
                    await asyncio.sleep(min(left, CLOSE_POLL_SECONDS))
            self._close_report()
        finally:
            self._close_sent = None

    def _close_one(self, task: BridgeTask) -> None:
        """At close: the cancel of one task's job, or the one already sent for it."""
        sent = self._close_sent
        if sent is None or self._close_dead or task.ended or task.job_id is None or task.job_id in sent:
            return
        future = self._cancelling.get(task.job_id)
        if future is None:
            try:
                future = self._send_cancel(task, "close", raise_errors=True)
            except OrchestratorError:
                self._close_dead = True  # Codex is gone: nothing more can be written
                return
        sent[task.job_id] = future

    def _close_may_learn(self) -> bool:
        """At close, whether a job id may still come in time: a run that returns at once whose receipt has not
        been read, or a waited run whose log is still looked for and was called less than `MATCH_FAST_SECONDS`
        ago (a log comes within a quarter second; one not found by then is a queued job's, or the bridge keeps
        its logs in another folder, and waiting would only hold up the close)."""
        now = time.monotonic()
        return any(not t.ended and t.job_id is None
                   and ((t.matching and now - t.seen_at < MATCH_FAST_SECONDS) or (t.call_open and not t.waited))
                   for t in self.tasks.values())

    def _close_report(self) -> None:
        sent = self._close_sent or {}
        missing: list[str] = []
        for job_id, future in sent.items():
            task = self._task_of(job_id)
            if task is None or task.ended:
                continue
            if not future.done():
                missing.append(f"{task.title} (no answer in time)")
            elif _closed(future):
                missing.append(f"{task.title} (Codex ended before it answered)")
            # an error reply was said by the reply itself
        for task in self.tasks.values():
            if not task.ended and task.job_id is not None and task.job_id not in sent:
                missing.append(f"{task.title} (Codex ended before the cancel could be sent)")
        if missing and not self._shut:
            self._failed("close", f"The bridge did not confirm that {_listed(missing)} stopped; "
                                  f"{'it' if len(missing) == 1 else 'they'} may still be running.")

    def shut(self) -> None:
        """Stops the search and every follower. Nothing is sent after this."""
        self._shut = True
        for job in self._watchers():
            job.cancel()

    @property
    def is_shut(self) -> bool:
        """`shut` was called: no task here changes any more."""
        return self._shut

    async def wait_shut(self) -> None:
        """Awaits the search and every follower, the ones stopped when their task's job id changed too. A file
        read already running in a worker thread cannot be stopped: it ends by itself and its result is dropped."""
        for job in self._watchers():
            try:
                await job
            except BaseException:
                pass

    def _watchers(self) -> list[asyncio.Task[None]]:
        found = [task.follower for task in self.tasks.values() if task.follower is not None]
        found += self._retired
        if self._matcher is not None:
            found.append(self._matcher)
        self._retired = [job for job in self._retired if not job.done()]
        return [job for job in found if not job.done()]

    # --- the task's life --------------------------------------------------------------------------

    def _start(self, item_id: str, item: dict[str, Any], turn: str | None, abc_turn: str | None) -> BridgeTask:
        args = _arguments(item.get("arguments"))
        started = item.get("startedAtMs")
        now = time.time()
        since = min(started / 1000, now) if isinstance(started, (int, float)) and not isinstance(started, bool) else now
        wait = args.get("wait_seconds")
        self._seq += 1
        task = BridgeTask(task_id=item_id, arguments=args, since=since, seen_at=time.monotonic(), turn=turn,
                          waited=isinstance(wait, (int, float)) and not isinstance(wait, bool) and wait > 0,
                          seq=self._seq, abc_turn=abc_turn, name=_text(args.get("label")),
                          backend=_text(args.get("backend")), model=_text(args.get("model")))
        self.tasks[item_id] = task
        self._send(task, "started")
        if task.waited and self.state_dir is not None:
            task.matching = True
            self._ensure_matcher()
        return task

    def _run_completed(self, task: BridgeTask, item: dict[str, Any]) -> None:
        task.call_open = False
        if task.ended:
            # Ended by a log found for it, and Codex names another job: the wire is the truth, and the end is said
            # again with the job it was, so that nothing goes on taking the wrong job for this call's.
            report = None if _call_failed(item) else _structured(item.get("result"))
            job_id = _text(report.get("job_id")) if report else None
            if job_id is not None and job_id != task.job_id and self._learn(task, job_id, wire=True):
                _ran_on(task, report)
                self._send(task, task.ended)
            self._late_usage(task, report)
            return
        result = item.get("result")
        if _call_failed(item):
            if task.job_id is None:
                task.matching = False  # a call that failed started no job to find
                self._end(task, "failed", _failure(item) or "The run call failed.")
            return  # a job found in the logs runs on: its log or a later result ends it
        report = _structured(result)
        job_id = _text(report.get("job_id")) if report else None
        if job_id is None and task.job_id is None:
            task.matching = False
            self._end(task, "failed", "Codex's result for the run call could not be read.")
            return
        if report is None:
            return  # a job found in the logs runs on: its log or a later result ends it
        before = (task.backend, task.model)
        task.backend = task.backend or _text(report.get("backend"))
        task.model = task.model or _text(report.get("model"))  # a call that named no model: the one the job got
        changed = job_id is not None and self._learn(task, job_id, wire=True)
        _ran_on(task, report)
        state = END_STATE.get(str(report.get("status")))
        if state is not None:
            self._end(task, state, _end_detail(state, report), _counts(report.get("usage")))
        elif changed or (task.backend, task.model) != before:
            self._send(task, "progress")
        self._after_job_known(task)

    def _reports(self, report: dict[str, Any] | None) -> None:
        """A `jobs` result (`{"jobs": [...]}`) or a `cancel` result (one job): each job that has ended ends its
        task; one still running sends nothing, and the model it runs on goes with its task's next event."""
        if report is None:
            return
        entries = report.get("jobs") if isinstance(report.get("jobs"), list) else [report]
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            job_id = _text(entry.get("job_id"))
            state = END_STATE.get(str(entry.get("status")))
            task = self._task_of(job_id)
            if task is not None and not task.ended:
                _ran_on(task, entry)
            if task is not None and state is not None:
                self._late_usage(task, entry)
                self._end(task, state, _end_detail(state, entry), _counts(entry.get("usage")))

    def _late_usage(self, task: BridgeTask, report: dict[str, Any] | None) -> None:
        """A job's log says it ended but not what it used: the first report with the count after that sends the task's
        end again with it."""
        usage = _counts(report.get("usage")) if report else None
        if task.ended and usage and not task.usage:
            task.usage = usage
            self._send(task, task.ended)

    def _learn(self, task: BridgeTask, job_id: str, *, wire: bool) -> bool:
        """Gives `task` its job id. One from the wire is the truth: it replaces one found in the logs, and a task
        that held it from a log loses it (see `_lose_job`). True when the task's id changed."""
        if wire:
            self._wire_ids.add(job_id)
        if task.job_id == job_id:
            task.from_log = task.from_log and not wire
            return False
        if task.job_id is not None and not wire:
            return False
        before = task.job_id if task.from_log else None
        holder = self._task_of(job_id)
        self._set_job(task, job_id, from_log=not wire)
        if holder is not None and holder is not task:
            self._lose_job(holder, before)
        return True

    def _set_job(self, task: BridgeTask, job_id: str | None, *, from_log: bool) -> None:
        """Sets the task's job id and follows its log: the follower of the id before is stopped. The model another job
        was said to run on is not this one's."""
        if job_id != task.job_id:
            task.ran_on = None
        if task.follower is not None:
            if not task.follower.done():
                task.follower.cancel()
                self._retired.append(task.follower)  # awaited at shut, like the others
            task.follower = None
        task.job_id = job_id
        task.from_log = from_log and job_id is not None
        task.matching = False
        if (job_id is not None and self.state_dir is not None and not task.ended and not self._shut
                and valid_job_id(job_id)):
            task.follower = asyncio.create_task(self._follow(task, job_id))

    def _lose_job(self, task: BridgeTask, other: str | None) -> None:
        """The wire gave the job `task` held from a log to another call, whose own log match was `other`. Two
        calls whose logs can be taken for each other have the same arguments, so `other` is `task`'s log when
        it fits `task`: the two are swapped. Else `task` goes back to looking for its log (its row keeps
        showing the old id until a new one is found or the call returns: `TaskUpdated` cannot say "no id")."""
        if task.ended:
            return
        if other is not None and other not in self._held() and self._fits(task, other):
            self._set_job(task, other, from_log=True)
            self._send(task, "progress")
            self._after_job_known(task)
            return
        self._set_job(task, None, from_log=False)
        if task.waited and self.state_dir is not None and (task.call_open or task.interrupted):
            task.matching = True
            self._ensure_matcher()
        elif task.interrupted:
            self._end(task, "stopped", STOPPED_WITH_TURN)

    def _after_job_known(self, task: BridgeTask) -> None:
        if task.ended or task.job_id is None:
            return
        if task.stop_call is not None:
            call, task.stop_call = task.stop_call, None
            if task.job_id not in self._cancelling:
                self._send_cancel(task, call)
        if self._close_sent is not None:
            self._close_one(task)

    def _end(self, task: BridgeTask, state: str, detail: str | None, usage: dict[str, int] | None = None) -> None:
        if task.ended or self._shut:
            return
        task.ended = state
        task.matching = False
        task.stop_call = None
        if usage:
            task.usage = usage
        follower = task.follower
        if follower is not None and follower is not asyncio.current_task():
            follower.cancel()
        self._send(task, state, detail)

    def _send(self, task: BridgeTask, state: str, detail: str | None = None) -> None:
        if self._shut:
            return
        self._emit(TaskUpdated(task_id=task.task_id, state=state, kind="bridge",  # type: ignore[arg-type]
                               label=TASK_LABEL, detail=detail, job_id=task.job_id, backend=task.backend,
                               usage=task.usage if state in ("finished", "failed", "stopped") else None,
                               item_id=task.task_id, name=task.name, model=task.model, ran_on=task.ran_on))

    def _task_of(self, job_id: str | None) -> BridgeTask | None:
        if not job_id:
            return None
        return next((t for t in self.tasks.values() if t.job_id == job_id), None)

    def _held(self) -> set[str]:
        """Job ids no log match may give: those a task holds, and those the wire gave."""
        return {t.job_id for t in self.tasks.values() if t.job_id is not None} | self._wire_ids

    # --- cancelling ---------------------------------------------------------------------------------

    def _send_cancel(self, task: BridgeTask, call: str, *, raise_errors: bool = False) -> asyncio.Future[Any]:
        """Writes the cancel of the task's job. Its reply is applied to whichever task holds that job id when the
        reply comes (see `_cancel_replied`)."""
        job_id = task.job_id
        assert job_id is not None

        def replied(reply: Any) -> None:
            if self._cancelling.get(job_id) is future:
                del self._cancelling[job_id]
            if not self._shut:
                self._cancel_replied(job_id, call, reply)

        try:
            future = self._cancel(job_id, replied)
        except OrchestratorError as exc:
            if raise_errors:
                raise
            self._failed(call, f"Could not cancel {task.title}: {exc}")
            done: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
            done.set_result(None)
            return done
        self._cancelling[job_id] = future
        return future

    def _cancel_replied(self, job_id: str, call: str, reply: Any) -> None:
        """The bridge's answer to the cancel of `job_id`, for the task that holds that id now, if any: the job's
        status ends it (`cancelled` is `stopped`; a job that had already ended keeps or gets that end). An error
        reply, `isError`, or a job that has not ended is one `CallFailed` while the task runs, and nothing once
        it has ended."""
        task = self._task_of(job_id)
        if task is None:
            return
        error = getattr(reply, "error", None)
        result = getattr(reply, "result", None)
        if error is not None:
            if not task.ended:
                self._failed(call, f"The bridge did not cancel {task.title}: {error.message or 'no reason given'}")
            return
        if isinstance(result, dict) and result.get("isError") is True:
            if not task.ended:
                why = _content_text(result) or "no reason given"
                self._failed(call, f"The bridge did not cancel {task.title}: {why}")
            return
        report = _structured(result)
        status = str(report.get("status")) if report else None
        state = END_STATE.get(status or "")
        if state is None:
            if not task.ended:
                self._failed(call, f"The bridge did not cancel {task.title}: it says the job is {status or 'unknown'}.")
            return
        if not task.ended:
            _ran_on(task, report)
        self._end(task, state, _end_detail(state, report or {}), _counts((report or {}).get("usage")))

    # --- finding a waited run's log ---------------------------------------------------------------

    def _ensure_matcher(self) -> None:
        if self._shut or self.state_dir is None:
            return
        if self._matcher is None or self._matcher.done():
            self._matcher = asyncio.create_task(self._match())

    async def _match(self) -> None:
        """Gives each waited run with no job id a log of its own (see `_assign`), until every one has an id, has
        ended, or has been looked for `match_seconds`. A log whose header cannot be read is skipped."""
        assert self.state_dir is not None
        folder = streams_dir(self.state_dir)
        while not self._shut:
            waiting = [t for t in self.tasks.values() if t.matching and not t.ended]
            if not waiting:
                return
            for task in waiting:
                if not task.expected_read:
                    try:
                        task.expected = await asyncio.to_thread(expected_header, task.arguments)
                    except Exception:  # noqa: BLE001 - never a reason to stop looking for the others
                        task.expected = None
                    task.expected_read = True
                    if task.expected is None and task.matching:
                        self._gave_up(task)  # the bridge refuses such a call: no job, so no log
            waiting = [t for t in waiting if t.matching and not t.ended]
            if not waiting:
                continue
            since = min(t.since for t in waiting) - MATCH_SLACK_SECONDS
            try:
                found = await asyncio.to_thread(find_headers, folder, set(self._headers), since)
            except Exception:  # noqa: BLE001 - a folder that cannot be read is no match, never an error
                found = {}
            now = time.monotonic()
            for name in found:
                self._first_seen.setdefault(name, now)
            self._headers.update(found)
            self._assign(now)
            for task in waiting:
                if task.matching and not task.ended and now - task.seen_at > self.match_seconds:
                    self._gave_up(task)
            # Quick while a call is new (its log comes within a quarter second), then slower for a queued job.
            youngest = max(t.seen_at for t in waiting)
            await asyncio.sleep(MATCH_POLL_FIRST if now - youngest < MATCH_FAST_SECONDS else MATCH_POLL_MAX)

    def _assign(self, now: float) -> None:
        """Gives out the logs found. Calls are grouped by the header their log must hold: a log can be told
        from another of the same group only by when it started. A group's logs are given out once there are
        as many as calls, or `MATCH_TWINS_SECONDS` after the first of them was seen (a queued job writes its log
        only when it starts, so the rest may be long in coming): the earliest call gets the earliest log it can
        have, and so on. This takes the jobs to start in the order they were asked for. The bridge writes a
        log's header after its concurrency slot (an `asyncio.Semaphore`, which wakes its waiters in order) and
        after a worktree, a session claim and database calls, any of which can let a later job start first."""
        groups: dict[str, list[BridgeTask]] = {}
        for task in self.tasks.values():
            if task.matching and not task.ended and task.expected is not None:
                groups.setdefault(json.dumps(task.expected, sort_keys=True, default=str), []).append(task)
        held = self._held()
        for calls in groups.values():
            calls.sort(key=lambda t: (t.since, t.seq))
            floor = min(t.since for t in calls) - MATCH_SLACK_SECONDS
            logs = sorted(self._candidates(calls[0].expected or {}, floor, held))
            if not logs:
                continue
            if len(logs) < len(calls) and now - min(self._first_seen.get(n, now) for _, n in logs) < MATCH_TWINS_SECONDS:
                continue
            for task in calls:
                pick = next(((started, name) for started, name in logs
                             if started >= task.since - MATCH_SLACK_SECONDS), None)
                if pick is None:
                    continue
                logs.remove(pick)
                job_id = pick[1].removesuffix(STREAM_SUFFIX)  # the file followed is the one found
                held.add(job_id)
                if self._learn(task, job_id, wire=False):
                    self._send(task, "progress")
                    self._after_job_known(task)

    def _candidates(self, expected: dict[str, Any], floor: float, held: set[str]) -> Iterator[tuple[float, str]]:
        """(started, file name) of each log not held by any call that started no earlier than `floor` and holds
        `expected`. One whose header cannot be read as such is skipped."""
        for name, header in list(self._headers.items()):
            if name.removesuffix(STREAM_SUFFIX) in held:
                continue
            try:
                started = _log_started(header)
                if started is None or started < floor or not header_matches(header, expected):
                    continue
            except Exception:  # noqa: BLE001 - one bad header never stops the search
                continue
            yield started, name

    def _fits(self, task: BridgeTask, job_id: str) -> bool:
        """Whether the log of `job_id`, seen by the search, could be `task`'s own."""
        header = self._headers.get(job_id + STREAM_SUFFIX)
        if header is None or task.expected is None:
            return False
        try:
            started = _log_started(header)
            return (started is not None and started >= task.since - MATCH_SLACK_SECONDS
                    and header_matches(header, task.expected))
        except Exception:  # noqa: BLE001
            return False

    def _gave_up(self, task: BridgeTask) -> None:
        task.matching = False
        if task.ended:
            return
        call, task.stop_call = task.stop_call, None
        if task.interrupted and task.job_id is None:
            self._end(task, "stopped", STOPPED_WITH_TURN)
        elif call == "stop_task":
            self._failed("stop_task", f"{task.title} could not be stopped: its job was not found.")

    # --- following a job's log --------------------------------------------------------------------

    async def _follow(self, task: BridgeTask, job_id: str) -> None:
        assert self.state_dir is not None
        follow = LogFollower(stream_path(self.state_dir, job_id), task.backend)
        while not (task.ended or self._shut) and task.job_id == job_id:
            try:
                await asyncio.to_thread(follow.poll)
            except FileNotFoundError:
                pass  # not written yet: a queued job writes it once it starts
            except (StreamGone, OSError) as exc:
                if not (task.ended or self._shut) and task.job_id == job_id:
                    self._log_lost(task, exc)
                return
            if task.ended or self._shut or task.job_id != job_id:
                return
            if follow.model is not None:
                task.ran_on, follow.model = follow.model, None
            if follow.end is not None:
                status = str(follow.end.get("status") or "")
                state = END_STATE.get(status, "failed")
                task.follower = None  # ending from here: nothing to cancel
                self._end(task, state, _log_end_detail(state, follow.end))
                return
            now = time.monotonic()
            due = task.detail_at is None or now - task.detail_at >= PROGRESS_SECONDS
            if follow.activity and follow.activity != task.detail and due:
                # The newest activity waits for its turn rather than being dropped: it is sent on a later poll.
                task.detail, task.detail_at = follow.activity, now
                self._send(task, "progress", follow.activity)
            await asyncio.sleep(FOLLOW_POLL_SECONDS)

    def _log_lost(self, task: BridgeTask, exc: BaseException) -> None:
        """The job's log went or cannot be read. A task whose turn was stopped while Codex waited on it gets no
        `item/completed` (recorded fact 8) and its log was all that could end it: it ends `stopped`. Any other
        says so once in its `detail` and runs on: its end can still come from the wire (its call's result, a
        `jobs` or `cancel` result), or from Stop if its turn is stopped later (see `turn_ended`)."""
        if task.interrupted:
            self._end(task, "stopped", STOPPED_WITH_TURN)
            return
        why = "it was removed" if isinstance(exc, StreamGone) else f"it could not be read ({exc})"
        task.detail, task.detail_at = f"The job's log is no longer followed: {why}", time.monotonic()
        self._send(task, "progress", task.detail)


class LogFollower:
    """One job's stream log, read a poll at a time in a worker thread: its latest activity, the model its CLI last
    named (`model`, until taken), and its end record."""

    def __init__(self, path: Path, backend: str | None) -> None:
        self._reader = StreamLogReader(path)
        self._cli: str | None = None
        self._backend = backend
        self.activity: str | None = None
        self.model: str | None = None
        self.end: dict[str, Any] | None = None

    def poll(self) -> None:
        """Raises FileNotFoundError while the file is not there yet, StreamGone when it goes after a read."""
        for rec in self._reader.poll():
            kind = rec.get("k")
            if kind == "header":
                self._cli = _text(rec.get("cli"))
                self._backend = _text(rec.get("backend")) or self._backend
            elif kind == "out":
                line = rec.get("line")
                activity = activity_of(self._cli, self._backend, line)
                if activity:
                    self.activity = activity
                self.model = model_of(self._cli, line) or self.model
            elif kind == "end":
                self.end = rec
                return


def activity_of(cli: str | None, backend: str | None, line: Any) -> str | None:
    """The bridge's activity for one stdout line of a job, as its runner makes it for the status line: the
    backend adapter's `describe_event` (Codex, Claude, nvidia), or for agy the step description its runner
    uses. Sanitised and cut the way the status line cuts it. None when the line says nothing new."""
    if not isinstance(line, str) or not line.lstrip().startswith("{"):
        return None
    try:
        obj = json.loads(line)
    except ValueError:
        return None
    if not isinstance(obj, dict):
        return None
    text: str | None = None
    if cli == "agy":
        from agent_bridge.backends.agy import _describe_agy_step

        step = obj.get("step_update")
        if obj.get("event") == "init":
            text = "session initialized"  # what the agy runner reports for this line
        elif obj.get("event") == "step_update" and isinstance(step, dict) and isinstance(step.get("step_type"), str):
            text = _describe_agy_step(step)
    else:
        from agent_bridge.backends.registry import get_adapter_optional

        adapter = get_adapter_optional(backend) or get_adapter_optional(cli)
        text = adapter.describe_event(obj) if adapter is not None else None
    if not text:
        return None
    from agent_bridge.status_text import activity_part

    return activity_part({"last_activity": text}, now=0.0) or None


def model_of(cli: str | None, line: Any) -> str | None:
    """The model a job's CLI names in one stdout line of its log, read where the bridge reads the model a job runs on
    (`on_model(..., "observed")`): agy's `init` event and Claude Code's `system` `init`. Codex and NVIDIA name none
    there (the bridge reports their model as asked). None when the line names none."""
    if cli not in ("agy", "claude") or not isinstance(line, str) or '"init"' not in line:
        return None
    try:
        obj = json.loads(line)
    except ValueError:
        return None
    if not isinstance(obj, dict):
        return None
    if cli == "agy":
        init = obj.get("init") if obj.get("event") == "init" else None
        return _text(init.get("model")) if isinstance(init, dict) else None
    return _text(obj.get("model")) if obj.get("type") == "system" and obj.get("subtype") == "init" else None


def _ran_on(task: BridgeTask, report: dict[str, Any] | None) -> None:
    """The model a bridge result says the task's job runs on (`model`, the one it was moved to when it was), kept for
    the task's next event. A result that names none changes nothing."""
    model = _text(report.get("model")) if isinstance(report, dict) else None
    if model is not None:
        task.ran_on = model


def expected_header(arguments: dict[str, Any]) -> dict[str, Any] | None:
    """The header fields the log of a `run` call with these arguments holds, worked out along the bridge's own
    path from a call to its log's header (`server.run`, then `JobManager.prepare_request`), with its own code
    where it can be imported without starting anything. None when the bridge refuses such a call: it starts
    no job, so no log is its own.

    - `review`: the prompt and the default label `<backend>-review-<scope>` are the bridge's
      (`server._review_request`, which builds the prompt, or leaves it empty for a backend with a built-in
      review and no focus). Without `review`, the prompt is the call's, as it is.
    - The label is trimmed, and none is none.
    - A backend shortcut is rewritten (`agy-claude` is `agy`), and the model it implies when `model` is left
      out is the model (`resolve_backend_and_model_hint`). The model is trimmed.
    - `resume_from`: the backend may be left out, and the model, effort and `parent_run` the call leaves out
      are the resumed job's, so they are not compared. Without it, what the call leaves out is not compared
      either: a call matches a log that holds more than it asked for.
    - The effort is normalised; the mode is normalised and is `read_only` when left out (it is never inherited).
    - Not mirrored: the redaction of a key a backend's log applies to the prompt (the nvidia key)."""
    from agent_bridge.config import normalize_effort, normalize_mode, resolve_backend_and_model_hint

    raw_prompt, raw_label, raw_backend = arguments.get("prompt"), arguments.get("label"), arguments.get("backend")
    prompt = raw_prompt if isinstance(raw_prompt, str) else ""
    label = raw_label if isinstance(raw_label, str) else None
    resumed = _text(arguments.get("resume_from")) is not None
    review = arguments.get("review")
    try:
        if review is not None:
            from agent_bridge.server import Review, _review_request

            mode_arg = arguments.get("mode")
            fields = _review_request(Review.model_validate(review),
                                     backend=raw_backend if isinstance(raw_backend, str) else None,
                                     prompt=prompt, mode=mode_arg if isinstance(mode_arg, str) else "read_only",
                                     worktree=arguments.get("worktree") is True,
                                     resume_from=_text(arguments.get("resume_from")), label=label)
            prompt, label = fields["prompt"], fields["label"]
        elif not prompt.strip():
            return None  # "Prompt must be non-empty."
        want: dict[str, Any] = {"prompt": prompt, "label": _text(label)}
        backend, model = _text(raw_backend), _text(arguments.get("model"))
        if backend:
            backend, model = resolve_backend_and_model_hint(backend, model)
            want["backend"] = backend
        elif not resumed:
            return None  # "backend is required"
        if model:
            want["model"] = model
        effort = _text(arguments.get("effort"))
        if effort:
            want["effort"] = normalize_effort(effort)
        mode = arguments.get("mode")
        want["mode"] = normalize_mode(mode if isinstance(mode, str) else None)
        parent = _text(arguments.get("parent_run"))
        if parent:
            want["parent_run"] = parent
    except Exception:  # noqa: BLE001 - the bridge refuses the call: its result ends the task
        return None
    return want


def header_matches(header: Any, expected: dict[str, Any]) -> bool:
    if not isinstance(header, dict):
        return False
    prompt = header.get("prompt")
    if (prompt if isinstance(prompt, str) else "") != expected.get("prompt", ""):
        return False
    return all(_text(header.get(key)) == value for key, value in expected.items() if key != "prompt")


def find_headers(folder: Path, known: set[str], since: float) -> dict[str, dict[str, Any]]:
    """The headers of the logs in `folder` not in `known` that may have started after `since`, read from their
    first line only. A missing folder, a file that goes, a first line not yet whole and a file that cannot be
    read are no match, and are looked at again next time."""
    found: dict[str, dict[str, Any]] = {}
    try:
        entries = list(os.scandir(folder))
    except OSError:
        return found
    for entry in entries:
        try:
            if not entry.name.endswith(STREAM_SUFFIX) or entry.name in known:
                continue
            if entry.stat().st_mtime < since:
                continue  # the file was last written before the call: it is not its log
            header = read_header(Path(entry.path))
        except Exception:  # noqa: BLE001 - one file never stops the search
            continue
        if isinstance(header, dict):
            found[entry.name] = header
    return found


# --- helpers ------------------------------------------------------------------------------------


def _closed(future: asyncio.Future[Any]) -> bool:
    """A cancel's future failed because Codex is gone (it ended, or was closed) before it answered."""
    return future.done() and not future.cancelled() and isinstance(future.exception(), RpcClosed)


def _following(task: BridgeTask) -> bool:
    return task.follower is not None and not task.follower.done()


def _listed(names: list[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def _end_detail(state: str, report: dict[str, Any]) -> str:
    if state == "failed":
        return _text(report.get("error")) or _text(report.get("failure_reason")) or f"{TASK_LABEL} {report.get('status')}"
    return f"{TASK_LABEL} {report.get('status')}"


def _log_end_detail(state: str, end: dict[str, Any]) -> str:
    status = _text(end.get("status")) or "ended"
    code = end.get("exit_code")
    if state == "failed" and isinstance(code, int) and not isinstance(code, bool):
        return f"{status.replace('_', ' ')}, exit code {code}"
    if state == "failed":
        return status.replace("_", " ")
    return f"{TASK_LABEL} {status}"


def _call_failed(item: dict[str, Any]) -> bool:
    result = item.get("result")
    return (item.get("status") == "failed" or bool(item.get("error"))
            or (isinstance(result, dict) and result.get("isError") is True))


def _failure(item: dict[str, Any]) -> str | None:
    error = item.get("error")
    if isinstance(error, dict) and error.get("message"):
        return str(error["message"])
    if isinstance(error, str) and error:
        return error
    return _content_text(item.get("result"))


def _structured(result: Any) -> dict[str, Any] | None:
    """A bridge tool result's object: `structuredContent`, else the JSON its text content holds."""
    if not isinstance(result, dict):
        return None
    report = result.get("structuredContent")
    if isinstance(report, dict):
        return report
    text = _content_text(result)
    if text:
        try:
            parsed = json.loads(text)
        except ValueError:
            return None
        return parsed if isinstance(parsed, dict) else None
    return None


def _content_text(result: Any) -> str | None:
    content = result.get("content") if isinstance(result, dict) else None
    if not isinstance(content, list):
        return None
    texts = [c["text"] for c in content if isinstance(c, dict) and isinstance(c.get("text"), str)]
    return "\n".join(texts).strip() or None


def _arguments(raw: Any) -> dict[str, Any]:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return {}
    return raw if isinstance(raw, dict) else {}


def _log_started(header: Any) -> float | None:
    """When a log's job started, by its header's `started_at`. May raise for a time this platform cannot turn
    into seconds; the callers skip such a log."""
    return _timestamp(header.get("started_at")) if isinstance(header, dict) else None


def _timestamp(raw: Any) -> float | None:
    if not isinstance(raw, str) or not raw:
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None


def _str(value: Any) -> str | None:
    if value is None:
        return None
    return value if isinstance(value, str) else str(value)


def _counts(raw: Any) -> dict[str, int] | None:
    if not isinstance(raw, dict):
        return None
    out = {str(k): v for k, v in raw.items() if isinstance(v, int) and not isinstance(v, bool)}
    return out or None

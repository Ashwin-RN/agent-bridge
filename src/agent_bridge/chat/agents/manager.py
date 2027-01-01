"""The jobs of one abc window: abc's own sub-agents, each on a live session of its own.

`AgentManager` lives on the window's asyncio loop. `start()` counts a job's files (`scope.py`, which leaves out any
file that may hold secrets, by where it leads too: whatever let the command through, this is judged again before
anything is read or briefed), refuses a load over the limit unless the whole of it is asked for, chooses the model
(`choose.py`), and runs the job on an `Orchestrator` of the chosen route, started with the job's own options
(`routes.job_options`); the brief goes once the session is ready in the mode asked for. The window gets the job's events through `emit`, by contract rule 14:
`TaskUpdated` (kind `agent`, with `activity`) opens and ends each run, `TaskActivity` carries each step, and a run with
an answer gives one `TaskAnswer` before its end. The job's own sub-agents' task events are not passed on.

An approval a job asks for is not the window's: a read job's is refused here; an edit job's goes to the host's
`on_approval(job_id, event)` and is answered with `answer()`, or is refused when the host gave none.

Each message a job is sent (the brief, the lead's, the owner's from the window) is a `TaskActivity` with a
`UserMessage` in its run, so an opened job reads as a conversation. `on_ended(job)` is called when a run ends, for
the lead to be told (`session.py`).

`tell()` puts a message into the running turn (`steer`, else `send_now`), else keeps it for when the turn ends; to an
ended run it is a follow-up on the same session. An ended job's session is closed once it has sat idle for
`IDLE_SECONDS`, or when more than `MAX_IDLE` sit idle; a message to it then reopens it by `resume` where the route
can. Every run waits for a place among `max_running`, a follow-up's and a reopened session's as a first start's.
`stop()` and `close()` leave no process behind.

Each run's answer is kept in `<state>/chat/agents/<window>/<job>-<run>.md`, with what the job was given and how much
of it the job had before it (`reads.py`), for `KEEP_DAYS`.

The window's session: `AgentManager(emit=..., cwd=..., on_approval=..., on_ended=...)`, `await open()`, `lead_env(route)`
into each lead's `SessionOptions.env` (the only way the address and token reach a lead), `base_options` set to the
lead's, `forget()` when its conversation is left, and `await close()`.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import os
import re
import secrets
import subprocess
import time
from collections.abc import Callable, Coroutine, Sequence
from pathlib import Path
from typing import Any, cast

from agent_bridge import pick
from agent_bridge.chat import skills
from agent_bridge.chat.agents import catalog, copies, replies, routes, scope as scoping, tally, wire
from agent_bridge.chat.agents.choose import ChooseError, Chosen, choose
from agent_bridge.chat.agents.job import (ENDED, QUEUED, RUNNING, STARTING, WAITING, AgentError, Job, StartRequest,
                                          one_line, step_line)
from agent_bridge.chat.agents.plain import inside, let_read, let_through
from agent_bridge.chat.agents.reads import ReadRecord
from agent_bridge.chat.contract import (
    Activity,
    ApprovalClosed,
    ApprovalRequested,
    Busy,
    Notice,
    OrchestratorError,
    SendsNow,
    SessionEnded,
    SessionOptions,
    SessionReady,
    SteerDelivered,
    SteerReturned,
    TaskActivity,
    TaskAnswer,
    TaskUpdated,
    TurnEnded,
    TurnStarted,
    UsageUpdated,
    UserMessage,
)
from agent_bridge.chat.kept import drop_old
from agent_bridge.chat.tools import servers
from agent_bridge.chat.trace import SessionTrace
from agent_bridge.config import Settings, classify_quota_pool
from agent_bridge.pick import REST_SECONDS
from agent_bridge.stream_events import StreamEvent

MAX_RUNNING = 4  # jobs whose sessions start at once; more wait their turn
CHANGE_WAIT = 90.0  # for the owner's answer to a take, in one command: an agent's shell ends one after two minutes
CHANGE_NAMED = 30  # files named in that question
CLOSE_SECONDS = 5.0  # for each session to close, and for its events to end after
TELL_WAIT = 3.0  # how long `tell` waits to say whether a message went into the running turn
START_TRIES = 3  # models tried for a job whose picked model's route did not start
FILES_TOLD_MOST = 200  # files listed under the brief
# Goes with the refusal: agy ends its turn at a bare one, and the job would end with no answer.
READS_ONLY = ("This job only reads, so that was refused. Of commands it may run only `abc skill` and `abc tool`, alone on their line. "
              "Go on with your tools for reading files, and give your whole answer.")
NAME_MOST = 60
FRESHEN_WAIT = 12.0  # seconds `abc agent models` waits for the plans to be read again
REASON_MOST, ROW_REASON = 200, 40  # characters of why the lead chose a model: kept, and on the job's row
IDLE_SECONDS = 600.0  # an ended job's session is closed after sitting idle this long
MAX_IDLE = 3  # ended jobs whose sessions stay open; past it the one idle longest is closed
KEEP_DAYS = 7  # saved answers older than this are deleted when a window opens
ANSWER_NAME = re.compile(r".+\.md")
RUN_END = {"completed": "finished", "interrupted": "stopped", "failed": "failed"}


def _default_make(route: str) -> Any:
    from agent_bridge.chat.cli import load_orchestrator

    orchestrator, problem = load_orchestrator(route)
    if orchestrator is None:
        raise AgentError(problem or f"abc agent: abc cannot start {route}.")
    return orchestrator


def _folder(job: Job) -> str:
    return os.path.normcase(os.path.abspath(job.cwd))


class AgentManager:
    def __init__(
        self,
        emit: Callable[[Any], None],
        *,
        cwd: str,
        base_options: SessionOptions | None = None,
        make_orchestrator: Callable[[str], Any] = _default_make,
        routes_run: Sequence[str] | None = None,
        state_dir: Path | None = None,
        settings: Settings | None = None,
        on_approval: Callable[[str, ApprovalRequested | ApprovalClosed], None] | None = None,
        on_ended: Callable[[Job], None] | None = None,
        lead_session: Callable[[], str | None] = lambda: None,
        freshen: Callable[[], Coroutine[Any, Any, None]] | None = None,
        line_limit: int = scoping.LINE_LIMIT,
        max_running: int = MAX_RUNNING,
    ) -> None:
        if routes_run is None:
            from agent_bridge.chat.cli import ORCHESTRATORS

            routes_run = tuple(ORCHESTRATORS)
        if state_dir is None:
            from agent_bridge.config import state_dir_from_env

            state_dir = state_dir_from_env()
        self.emit = emit
        self.cwd = cwd
        self.base_options = base_options
        self.make = make_orchestrator
        self.routes = tuple(routes_run)
        self.state_dir = Path(state_dir)
        self._settings = settings
        self.on_approval, self.on_ended, self.lead_session = on_approval, on_ended, lead_session
        self.freshen = freshen  # reads the plans again when their readings are old (`plans.Plans.freshen`)
        self._fresh: asyncio.Task[None] | None = None
        self.line_limit = line_limit
        self.max_running = max_running
        self.window_id = f"{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}"
        self.jobs: dict[str, Job] = {}
        self._count = 0
        self.kept: list[str] = []  # a line for each worktree left behind, also for the terminal once the window is gone
        self._changes: dict[tuple[str, bool], asyncio.Task[str]] = {}  # takes and undos the owner is asked about, by job
        self._talks = 0  # how many conversations were left
        self._applying = asyncio.Lock()  # all copies write back to the same folder
        self._resting: dict[str, float] = {}  # pools that refused a job for their limits, and until when none is picked
        self.traces: list[SessionTrace] = []  # the counts of each job's sessions, for the lead's `/usage`
        self._left: list[Job] = []  # the jobs of conversations left (`forget`), stopped
        self._closed = False
        self._server: Any = None
        self.tools: Any = None  # the owner's MCP servers (`tools.calls.Tools`), which `abc tool` asks for; the session's
        self._tasks: set[asyncio.Task[None]] = set()  # idle sessions being closed, queued messages being sent

    @property
    def settings(self) -> Settings:
        if self._settings is None:
            self._settings = Settings.from_env()
        return self._settings

    @property
    def _counted(self) -> bool:
        """Whether abc keeps its counts (the `tracing` setting)."""
        return self.base_options is None or self.base_options.tracing

    def job_key(self, job: Job) -> str:
        """The job's id among every window's: what its environment carries (`routes.job_env`)."""
        return f"{self.window_id}-{job.id}"

    def pages(self) -> Path:
        """Where this window keeps the pages `abc page` read (`pages/answer.py`)."""
        return self.state_dir / "chat" / "pages" / self.window_id

    def answers_root(self) -> Path:
        return self.state_dir / "chat" / "agents"

    async def open(self) -> None:
        """Delete answers older than `KEEP_DAYS`, then start the server the command talks to (`server.py`)."""
        from agent_bridge.chat.agents.server import AgentServer

        await asyncio.to_thread(drop_old, self.answers_root(), KEEP_DAYS, ANSWER_NAME)
        if self._server is None:
            self._server = AgentServer(self, Path(self.cwd) / wire.DROP_FOLDER)
            await self._server.start()

    def lead_env(self, route: str) -> dict[str, str]:
        """How a lead on `route` reaches the window, for its `SessionOptions.env`. Empty before `open()`."""
        return self._server.env(by_files=route in routes.BY_FILES) if self._server is not None else {}

    # --- starting ---

    def _rests(self) -> list[str]:
        now = time.monotonic()
        return [pool for pool, until in dict(self._resting).items() if until > now]

    def _freshen(self) -> asyncio.Task[None] | None:
        if self.freshen is not None and not self._closed and (self._fresh is None or self._fresh.done()):
            self._fresh = asyncio.get_running_loop().create_task(self.freshen())
        return self._fresh

    async def models(self) -> tuple[str, dict[str, Any]]:
        """The models a job can run on now (`abc agent models`), by the plans as they are, when they say so in time."""
        if (reading := self._freshen()) is not None:
            await asyncio.wait({reading}, timeout=FRESHEN_WAIT)
        return await asyncio.to_thread(catalog.models, self.state_dir, self.settings, self.routes, self._rests())

    def _choose(self, kind: str, size: str, model: str | None, reason: str = "", exclude: Sequence[str] = ()) -> Chosen:
        try:
            return choose(kind, size, model=model, reason=reason, state_dir=self.state_dir, settings=self.settings,
                          routes=self.routes, exclude=exclude, resting=self._rests())
        except ChooseError as exc:
            raise AgentError(str(exc)) from exc

    async def start(self, request: StartRequest) -> Job:
        if self._closed:
            raise AgentError("abc agent: the window is closing; no job starts now.")
        name = " ".join(request.name.split())[:NAME_MOST]
        if not name:
            raise AgentError("abc agent: give the job a short --name.", 2)
        if not request.brief.strip():
            raise AgentError("abc agent: the brief is empty.", 2)
        if request.mode not in (routes.READ, routes.EDIT):
            raise AgentError("abc agent: --mode is read or edit.", 2)
        if request.worktree and request.mode != routes.EDIT:
            raise AgentError("abc agent: --worktree needs --mode edit.", 2)
        cwd = request.cwd or self.cwd
        if not inside(cwd, self.cwd):  # what names files from elsewhere was not seen as that when it was let through
            raise AgentError(f"abc agent: start a job from the window's folder ({self.cwd}) or one inside it. A file "
                             "elsewhere is named by its whole path.")
        given = scoping.Scope()
        if request.files:
            given = await asyncio.to_thread(scoping.count, list(request.files), cwd)
            if not given.files and not given.others:
                raise AgentError(f"abc agent: none of the files given could be read ({given.words()}).")
            refusal = None if request.whole else scoping.over_limit(given, self.line_limit)
            if refusal:
                raise AgentError(refusal)
        reason = one_line("".join(c if c.isprintable() else " " for c in request.why), REASON_MOST)
        chosen = await asyncio.to_thread(self._choose, request.kind, request.size, request.model, reason)
        self._freshen()  # for the next pick: no job waits for it
        self._count += 1
        job_id = f"a{self._count}"
        copy = None
        if request.worktree:
            talk = self._talks
            async with self._applying:  # not in the middle of a take
                copy, cwd = await copies.prepare(f"{self.window_id}-{job_id}", cwd, self.state_dir)
            if self._closed or talk != self._talks:
                await asyncio.to_thread(copy.remove_if_taken)
                raise AgentError("abc agent: the conversation was left, so the job was not started.")
            if request.files:
                given = await asyncio.to_thread(scoping.in_copy, given, copy.lead, copy.path, cwd)
        reads = await asyncio.to_thread(ReadRecord, given, cwd)
        job = Job(job_id, name, request.kind, request.size, request.mode, request.brief, cwd, given,
                  chosen, reads, self.lead_session(), copy=copy)
        before = [one for one in self.jobs.values() if (one.name, one.kind, one.state) == (name, job.kind, ENDED)]
        if before and self._counted:
            tally.again(self.state_dir, before[-1])
        self.jobs[job.id] = job
        job.detail = QUEUED
        self._emit_task(job, "started")
        self._launch_waiting()
        return job

    def _launch_waiting(self) -> None:
        """Give each free place to the next queued run, in the order the jobs were started: a job's first, one on a
        session to reopen, or a message to its open session. Every run starts here, so `max_running` holds for all. A
        folder has only one editor at a time. A worktree has its own folder."""
        busy = [job for job in self.jobs.values() if job.state in (STARTING, RUNNING, WAITING)]
        running, editing = len(busy), {_folder(job) for job in busy if job.mode == routes.EDIT}
        for job in self.jobs.values():
            if self._closed or running >= self.max_running:
                return
            if job.state != QUEUED or job.stopping or job.mode == routes.EDIT and _folder(job) in editing:
                continue
            running += 1
            if job.mode == routes.EDIT:
                editing.add(_folder(job))
            if job.pump is None or job.pump.done():
                job.state, job.detail = STARTING, "reopening its session" if job.reopen else "starting"
                self._emit_task(job, "progress")
                self._launch(job)
            else:
                job.state, job.detail = RUNNING, "sent a message"
                self._emit_task(job, "progress")
                self._keep(self._send_queued(job))

    def _launch(self, job: Job) -> None:
        job.pump = asyncio.get_running_loop().create_task(self._run(job), name=f"abc-agent-{job.id}")

    def _keep(self, work: Coroutine[Any, Any, None]) -> None:
        task = asyncio.get_running_loop().create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _brief(self, job: Job) -> str:
        chosen = routes.route_mode(job.chosen.route, job.mode)
        text = (chosen.guard if chosen is not None else "") + job.brief.rstrip()
        if job.scope.files:
            files = job.scope.files
            listed = "\n".join(f"- {one.named} ({scoping.plural(one.lines, 'line')})" for one in files[:FILES_TOLD_MOST])
            more = len(files) - FILES_TOLD_MOST
            text += (f"\n\nThe files you were given ({job.scope.words()}):\n{listed}"
                     + (f"\n- and {more:,} more" if more > 0 else ""))
        if others := job.scope.others:
            text += ("\n\nAlso given, and not text:\n" + "\n".join(f"- {scoping.shown_path(one, job.cwd)}" for one in others[:FILES_TOLD_MOST])
                     + (f"\n- and {len(others) - FILES_TOLD_MOST:,} more" if len(others) > FILES_TOLD_MOST else ""))
        if "abc page" in job.brief and not routes.runs_page(job.chosen.route, job.mode):
            text += f"\n\n{routes.NO_PAGE_NOTE}"
        return text

    # --- one job's session ---

    async def _run(self, job: Job) -> None:
        """The job's task: its session, and the next model's when a picked one does not start. A fault of abc's own
        ends here, as a failed job that names it."""
        why = "the job's session ended"
        try:
            while (failure := await self._session(job)) is not None and not job.stopping:
                job.tried.append(job.chosen.route)
                before = job.chosen
                if job.reopen:
                    why = f"{job.route_name()} could not reopen its session: {failure}"
                    break
                if before.named or len(job.tried) >= START_TRIES:
                    why = f"{job.route_name()} did not start: {failure}"
                    break
                try:
                    job.chosen = await asyncio.to_thread(self._choose, job.kind, job.size, None, "", job.tried)
                except AgentError as exc:
                    why = f"{job.route_name()} did not start ({failure}), and no other model could be picked: {exc}"
                    break
                job.notes.append(f"{before.label} did not start ({failure}); {job.chosen.label} took the job.")
                job.orchestrator, job.detail = None, f"trying {job.chosen.label}"
                self._emit_task(job, "progress")
        except Exception as exc:  # noqa: BLE001 - abc's own fault: the job fails, saying what it was
            await self._fault(job, exc)
        finally:
            job.session_over, job.reopen = True, False
            for message_id in job.steering:  # a session that ended without settling a steer (contract rule 10)
                job.steer_outcome[message_id] = "its session ended first"
            job.steering.clear()
            self._end_run(job, "stopped" if job.stopping else "failed", None if job.stopping else why)
            self._touch(job)
            self._launch_waiting()

    async def _fault(self, job: Job, exc: Exception) -> None:
        await self._close(job)
        if not job.run_open:  # the fault came between runs, or as one ended: it is told as a run of its own
            self._open_run(job, "abc's own fault")
        job.session_over = True
        job.texts, job.last_text = {}, ""  # an answer whose keeping may be what failed is not kept again
        self._end_run(job, "failed", f"abc could not run the job: {type(exc).__name__}: {exc}")

    async def _session(self, job: Job) -> str | None:
        """Run the job's session until it ends. A line saying why when it did not start. A job stopped before its
        route is made never makes it; one stopped while its route starts is closed once the start returns."""
        if job.stopping or self._closed:
            return None
        try:
            job.orchestrator = self.make(job.chosen.route)
        except AgentError as exc:
            return str(exc)
        options = routes.job_options(self.base_options, route=job.chosen.route, mode=job.mode, cwd=job.cwd,
                                     model=job.chosen.model, effort=job.chosen.effort, job_id=self.job_key(job),
                                     settings=self.settings, resume=job.session_id if job.reopen else None)
        options = self._with_tools(job, skills.reach(options, job.chosen.route, self.state_dir))
        trace = SessionTrace.open(self.state_dir, route=job.chosen.route, options=options,
                                  parent=job.lead_session) if options.tracing else None
        if trace is not None:
            trace.attach(job.orchestrator)
            self.traces.append(trace)
        try:
            await job.orchestrator.start(options)
        except OrchestratorError as exc:
            await self._close(job)
            return str(exc) or type(exc).__name__
        except asyncio.CancelledError:
            await asyncio.shield(self._close(job))
            raise
        if job.stopping or self._closed:
            await self._close(job)  # its events still run to SessionEnded below
        stream = job.orchestrator.events()
        try:
            async for event in stream:
                if trace is not None:
                    trace.event(event)
                if isinstance(event, SessionEnded):
                    if job.ready is None and event.reason == "failed_to_start":
                        return event.error or "it failed to start"
                    await asyncio.to_thread(job.reads.catch_up)  # for what it read, kept with the answer
                    job.session_over = True
                    if not job.stopping:
                        self._end_run(job, "failed", event.error or f"the session ended ({event.reason})")
                    break
                if isinstance(event, SessionReady):
                    for shown in (options.skills, options.tools):
                        if shown is not None:
                            shown.keep(event.session_id)
                await self._handle(job, event)
                self._touch(job)
        except asyncio.CancelledError:
            await asyncio.shield(self._close(job))
            raise
        finally:
            aclose = getattr(stream, "aclose", None)  # an async generator's; a plain iterator has none
            if aclose is not None:
                await aclose()
            if trace is not None:
                await trace.finish()
        return None

    def _with_tools(self, job: Job, options: SessionOptions) -> SessionOptions:
        """A job's options with the owner's MCP servers in reach: a pass good for `abc tool` alone, and the line that tells
        of them. Not on a route whose shell reaches the window by files only when it may write none."""
        by_files = job.chosen.route in routes.BY_FILES
        if self._server is None or self.tools is None or by_files and job.mode == routes.READ:
            return options
        if job.asker is None:
            from agent_bridge.chat.tools.calls import Asker

            job.asker = Asker(lambda event: self._tool_asks(job, event), helper=True,
                              asks=job.mode == routes.EDIT and self.on_approval is not None)
        options = servers.reach(options, job.chosen.route, self.state_dir, helper=job.mode)
        return dataclasses.replace(options, env={**(options.env or {}), **self._server.job_env(job, by_files)})

    async def use_tool(self, job: Job | None, args: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        """One `abc tool` request, of the lead or of a job at work."""
        if self.tools is None:
            raise AgentError("abc tool: this window has no MCP servers.")
        if job is not None and (job.stopping or not job.run_open):
            raise AgentError("abc tool: this job is not at work any more, so nothing was called.")
        return await self.tools.answer(args, job.asker if job is not None else None)

    async def use_key(self, job: Job | None, args: dict[str, Any], cwd: str) -> tuple[str, dict[str, Any]]:
        """One `abc key` request, of the lead or of a job at work."""
        if self.tools is None:
            raise AgentError("abc key: this window keeps no keys.")
        if job is not None and (job.stopping or not job.run_open):
            raise AgentError("abc key: this job is not at work any more, so nothing was run.")
        return await self.tools.key(args, cwd, job.asker if job is not None else None)

    def _tool_asks(self, job: Job, event: ApprovalRequested | ApprovalClosed) -> None:
        if isinstance(event, ApprovalRequested):
            self._ask_owner(job, event)
        else:
            self._closed_question(job, event)

    async def _handle(self, job: Job, event: Any) -> None:
        if isinstance(event, SessionReady):
            first = job.ready is None
            job.ready, job.session_id, job.can_resume = event, event.session_id, event.capabilities.resume
            if first:
                await self._ready(job, event)
        elif isinstance(event, TurnStarted):
            job.turn_open = True
            if not job.run_open:  # a turn the job's agent started by itself after its run ended
                self._open_run(job, "working on its own")
        elif isinstance(event, Activity):
            self._step(job, event.event)
        elif isinstance(event, Notice):  # what its session says of itself (agy: it keeps its own sub-agents)
            self._step(job, StreamEvent("notice", text=event.text, raw_type="session"))
        elif isinstance(event, ApprovalRequested):
            await self._approval(job, event)
        elif isinstance(event, ApprovalClosed):
            self._closed_question(job, event)
        elif isinstance(event, UsageUpdated):
            if event.tokens:
                job.run_tokens = dict(event.tokens)
        elif isinstance(event, SteerDelivered):
            if (text := job.steering.pop(event.message_id, None)) is not None:
                job.steer_outcome[event.message_id] = "delivered"
                self._said(job, text)
        elif isinstance(event, SteerReturned):
            text = job.steering.pop(event.message_id, None)
            if text is None:
                return
            if event.reason == "no_turn" and not job.stopping:  # a stopped job takes no next message
                job.next_messages.append(text)
                job.steer_outcome[event.message_id] = "queued"
                if not job.turn_open and not job.run_open:
                    self._send_next(job)
            else:
                reason = "stopped" if job.stopping else event.reason
                job.steer_outcome[event.message_id] = f"returned ({reason}" + (
                    f": {event.error})" if event.error else ")")
        elif isinstance(event, TurnEnded):
            job.turn_open = False
            if not job.run_tokens and event.usage:
                job.run_tokens = dict(event.usage)
            await asyncio.to_thread(job.reads.catch_up)  # for what it read, kept with the answer
            if event.limited:
                pool = classify_quota_pool(pick.AGENTS.get(job.chosen.route, job.chosen.route), job.chosen.model)
                self._resting[pool] = time.monotonic() + REST_SECONDS
            self._end_run(job, RUN_END.get(event.status, "failed"), event.error)
            if not job.stopping:
                self._send_next(job)

    async def _ready(self, job: Job, ready: SessionReady) -> None:
        if job.stopping or self._closed:
            return  # stopped while its session started: it is being closed, and gets nothing
        wanted = routes.route_mode(job.chosen.route, job.mode)
        if wanted is not None and ready.mode is not None and ready.mode != wanted.mode:
            await self._close(job)
            self._end_run(job, "failed", f"the session runs in {ready.mode!r}, not in {wanted.mode!r} as a "
                                         f"{job.mode} job must, so nothing was sent")
            return
        job.state = WAITING if job.approvals else RUNNING
        if job.reopen:
            job.reopen = False
            await self._send(job, job.next_messages.pop(0))
            return
        job.detail = "sent the brief"
        self._emit_task(job, "progress")
        await self._send(job, self._brief(job), shown=job.brief)

    def _step(self, job: Job, event: StreamEvent) -> None:
        if not job.run_open:
            return  # contract rule 14: a task's steps only inside a run
        self.emit(TaskActivity(job.id, event))
        job.reads.note(event)
        kind = event.kind
        if kind in ("tool_call", "command", "file_edit", "tool_result", "command_result"):
            job.texts, job.piece = {}, None  # the answer is what comes after the last step
        elif kind == "message_delta" and event.text is not None:
            key = event.item_id
            if key is None:
                if job.piece is None:
                    job.pieces += 1
                    job.piece = f"piece-{job.pieces}"
                key = job.piece
            job.texts[key] = job.texts.get(key, "") + event.text
            job.last_text = job.texts[key]
        elif kind == "message" and event.text is not None:
            if event.item_id is None:
                job.pieces += 1
            job.texts[event.item_id or f"whole-{job.pieces}"] = event.text
            if event.text.strip():
                job.last_text = event.text
        if kind != "message_delta":
            job.piece = None
        line = step_line(event)
        if line and line != job.detail and job.state != WAITING:
            job.detail = line
            self._emit_task(job, "progress")

    def _ask_owner(self, job: Job, event: ApprovalRequested) -> None:
        assert self.on_approval is not None
        job.approvals[event.request_id] = event
        job.state, job.detail = WAITING, one_line(f"waiting for an answer: {event.title or event.kind}")
        self._emit_task(job, "progress")
        self.on_approval(job.id, event)
        self._touch(job)  # for a `read --wait`

    def _closed_question(self, job: Job, event: ApprovalClosed) -> None:
        if job.approvals.pop(event.request_id, None) is not None and self.on_approval is not None:
            self.on_approval(job.id, event)
        if not job.approvals and job.state == WAITING:
            job.state = RUNNING

    async def _approval(self, job: Job, event: ApprovalRequested) -> None:
        if (yes := let_through(event, job.cwd) or let_read(event, job.scope)) is not None and not job.stopping:
            with contextlib.suppress(OrchestratorError):  # closed meanwhile: it asks nothing any more
                await job.orchestrator.answer(event.request_id, yes)
            return
        if job.mode == routes.EDIT and self.on_approval is not None and not job.stopping:
            self._ask_owner(job, event)
            return
        title = event.title or event.kind
        deny = next((option for option in event.options if option.kind == "deny"), None)
        if deny is None:
            job.refused.append(f"{title} (could not be refused, so the turn was stopped)")
        else:
            job.refused.append(title)
            why = ("a read job asks for nothing" if job.mode == routes.READ
                   else "no one can answer a job's question here")
            job.notes.append(f"refused: {title} ({why})")
        try:
            if deny is None:
                await job.orchestrator.interrupt()
            else:
                await job.orchestrator.answer(event.request_id, deny.id,
                                              message=READS_ONLY if job.mode == routes.READ else None)
        except OrchestratorError:
            pass  # the question closed before the refusal reached it: it asks nothing any more

    def _send_next(self, job: Job) -> None:
        """The next message kept for the job goes as a run of its own, queued as any start (`_launch_waiting`)."""
        if job.next_messages and not job.session_over and job.ready is not None:
            self._queue_run(job)

    def _queue_run(self, job: Job) -> None:
        if self._counted:
            tally.again(self.state_dir, job)
        self._open_run(job, QUEUED)
        job.state = QUEUED
        self._launch_waiting()

    async def _send_queued(self, job: Job) -> None:
        if job.stopping or job.session_over or not job.next_messages:
            return  # stopped, or its session ended, while it waited for this
        try:
            await self._send(job, job.next_messages.pop(0))
        except Exception as exc:  # noqa: BLE001 - abc's own fault, which `_run` does not see here
            await self._fault(job, exc)

    def _with_named(self, job: Job, text: str) -> str:
        """`text` with the skills it names, on the routes that do not open one by themselves (`skills.with_named`), and how to
        use a key it names, for a job that may (`Tools.key_hint`)."""
        whole = skills.with_named(text, job.cwd, os.environ, owner=False)[0] if job.chosen.route in routes.BY_FILES else text
        return whole + self.tools.key_hint(text) if self.tools is not None and job.mode == routes.EDIT else whole

    async def _send(self, job: Job, text: str, shown: str | None = None) -> None:
        try:
            await job.orchestrator.send(self._with_named(job, text))
        except Busy:
            job.next_messages.insert(0, text)  # a turn of the agent's own is running: it goes when that ends
        except OrchestratorError as exc:
            self._end_run(job, "failed", f"the message could not be sent: {exc}")
        else:
            self._said(job, shown or text)

    def _said(self, job: Job, text: str) -> None:
        if job.run_open:  # contract rule 14
            self.emit(TaskActivity(job.id, UserMessage(text)))

    def _open_run(self, job: Job, detail: str) -> None:
        """The job's next run (contract rule 14: a `started` after an end), on the same session."""
        if job.idle_timer is not None:
            job.idle_timer.cancel()
            job.idle_timer = None
        job.run += 1
        job.run_open, job.state, job.outcome, job.error, job.ended_at = True, RUNNING, None, None, None
        job.texts, job.piece, job.last_text, job.detail = {}, None, "", detail
        self._emit_task(job, "started")

    def _end_run(self, job: Job, outcome: str, error: str | None = None) -> None:
        if not job.run_open:
            return
        job.run_open = False
        answer = "\n\n".join(part.strip() for part in job.texts.values() if part.strip()) or job.last_text.strip()
        job.state, job.outcome, job.error, job.ended_at = ENDED, outcome, error, time.monotonic()
        if self._counted:
            tally.ended(self.state_dir, job, job.run_tokens)
        for key, value in job.run_tokens.items():
            job.past_tokens[key] = job.past_tokens.get(key, 0) + value
        job.run_tokens = {}
        for request_id in job.approvals:  # only an edit job's are kept, so there is one to tell
            self.on_approval(job.id, ApprovalClosed(request_id, "cancelled"))
        job.approvals.clear()
        if job.asker is not None:
            self.tools.let_go(job.asker)
        job.answer = answer or None  # the last ended run's, and none when that run gave none
        job.answer_path = self._save(job, answer) if answer else None
        if answer:
            self.emit(TaskAnswer(job.id, answer, name=job.name, label=self._label(job)))
        job.detail = outcome + (f": {one_line(error, 80)}" if error else "")
        self._emit_task(job, outcome)
        self._touch(job)
        self._launch_waiting()  # a job whose run ended no longer holds a place
        if self.on_ended is not None:
            self.on_ended(job)
        if not job.session_over:
            job.idle_timer = asyncio.get_running_loop().call_later(IDLE_SECONDS, self._rest_if_idle, job)
            idle = sorted((one for one in self.jobs.values() if one.idle()), key=lambda one: one.ended_at or 0.0)
            for one in idle[: max(0, len(idle) - MAX_IDLE)]:
                self._rest(one)

    def _rest_if_idle(self, job: Job) -> None:
        job.idle_timer = None
        if job.idle():
            self._rest(job)

    def _rest(self, job: Job) -> None:
        """Close an idle job's session; a message reopens it by resume (`tell`)."""
        if job.idle_timer is not None:
            job.idle_timer.cancel()
            job.idle_timer = None
        job.rested = True
        self._keep(self._close(job))

    def _save(self, job: Job, answer: str) -> str | None:
        folder = self.answers_root() / self.window_id
        path = folder / f"{job.id}-{job.run}.md"
        head = (f"# {job.id} {job.name}, run {job.run}: {job.outcome}\n\n{replies.model_words(job)}\n\n"
                f"What it read: {job.reads.summary()}\n\n")
        try:
            folder.mkdir(parents=True, exist_ok=True)
            path.write_text(head + answer + "\n", encoding="utf-8")
        except OSError:
            return None  # `read` still gives the answer
        return str(path)

    async def _close(self, job: Job) -> None:
        if job.orchestrator is None:
            return
        try:
            await asyncio.wait_for(job.orchestrator.close(), CLOSE_SECONDS)
        except (OrchestratorError, OSError, TimeoutError):
            if job.copy:
                job.copy.uncertain = True

    # --- events to the window ---

    @staticmethod
    def _label(job: Job) -> str:
        return f"{job.kind}, edits files" if job.mode == routes.EDIT else job.kind

    def _emit_task(self, job: Job, state: Any) -> None:
        chosen = job.chosen  # who chose the model, for the owner to see: also when a lead says they named it
        label = self._label(job) + (f", lead's choice: {one_line(chosen.reason, ROW_REASON)}" if chosen.reason else
                                    ", a model you named" if chosen.named else "")
        self.emit(TaskUpdated(task_id=job.id, state=state, kind="agent", label=label,
                              detail=job.detail or None, backend=job.chosen.route, usage=job.tokens() or None,
                              name=job.name, model=job.chosen.label, activity=True, messages=job.takes_messages()))

    @staticmethod
    def _touch(job: Job) -> None:
        changed, job.changed = job.changed, asyncio.Event()
        changed.set()

    @staticmethod
    async def _wait(job: Job, done: Callable[[], bool], seconds: float) -> bool:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(0.0, seconds)
        while not done():
            left = deadline - loop.time()
            if left <= 0:
                return False
            try:
                await asyncio.wait_for(job.changed.wait(), left)
            except TimeoutError:
                return done()
        return True

    # --- what the command asks ---

    def job(self, job_id: str) -> Job:
        job = self.jobs.get(job_id.strip())
        if job is None:
            raise AgentError(f"abc agent: this window has no job {job_id!r} (its jobs: {', '.join(self.jobs) or 'none yet'}).")
        return job

    async def settle(self, job_id: str, seconds: float) -> Job:
        """The job for `read`, once its run has ended or it waits for the owner, or after `seconds`. A run whose end
        is read, or waited for, is not told to the lead again (`Job.lead_has_it`)."""
        job = self.job(job_id)
        job.reading += 1
        try:
            await self._wait(job, lambda: job.state in (ENDED, WAITING), seconds)
        finally:
            job.reading -= 1
        if job.state == ENDED:
            job.read_run = job.run
        await asyncio.to_thread(job.reads.catch_up)
        return job

    async def ended(self, job: Job) -> None:
        """Waits for the end of the job's run, however long the owner takes to answer it. Nobody else is told of that end."""
        while not await self._wait(job, lambda: job.state == ENDED, 3600.0):
            pass
        job.read_run = job.run

    async def change(self, job_id: str, *, undo: bool) -> str:
        """`take` or `undo` for the lead, once the owner said yes to the files it changes. The same command again waits on
        for an answer that has not come."""
        job, key = self.job(job_id), (job_id, undo)
        task = self._changes.get(key)
        if task is None or task.done() and (task.cancelled() or task.exception()):  # a no, or a turn that ended: asked anew
            if self.tools is None:
                raise AgentError("abc agent: the owner cannot be asked here, so nothing was changed.")
            task = self._changes[key] = asyncio.create_task(self._ask_to_change(job, undo))
        done, _ = await asyncio.wait({task}, timeout=CHANGE_WAIT)
        if not done:
            return "The owner has not answered yet, and nothing is changed. Run the same command again to wait on."
        if self._changes.get(key) is task:
            del self._changes[key]
        return task.result()

    async def _ask_to_change(self, job: Job, undo: bool) -> str:
        self._can_change(job)
        try:
            async with self._applying:
                target, names = await asyncio.to_thread(job.copy.plan, undo)  # type: ignore[union-attr]
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            raise AgentError(f"abc agent: {exc}") from exc
        if names:
            listed = "\n".join(names[:CHANGE_NAMED]) + (f"\nand {len(names) - CHANGE_NAMED} more" if len(names) > CHANGE_NAMED else "")
            await self.tools.agree_to_change(
                f"{'Take back out' if undo else 'Bring over'} the changes of {job.id} ({job.name})", listed,
                "These files of yours are put back as they were before the last take." if undo
                else "These files of yours are changed. `abc agent undo` takes it back out.")
        return await self._change(job, undo, target)

    def _can_change(self, job: Job) -> None:
        if not job.copy:
            raise AgentError(f"abc agent: {job.id} has no worktree.")
        if job.state != ENDED or job.copy.busy or self._closed:
            raise AgentError(f"abc agent: {job.id} is still running or busy.")

    async def take(self, job_id: str) -> str:
        return await self._change(self.job(job_id), False)

    async def undo(self, job_id: str) -> str:
        return await self._change(self.job(job_id), True)

    async def _change(self, job: Job, undo: bool, agreed: str | None = None) -> str:
        self._can_change(job)
        copy = cast(copies.Copy, job.copy)
        copy.busy = True
        try:
            async with self._applying:
                if self._closed or self.jobs.get(job.id) is not job:
                    raise AgentError(f"abc agent: {job.id} is closing.")
                work = asyncio.create_task(asyncio.to_thread(copy.change, undo, agreed))
                try:
                    return await asyncio.shield(work)
                except asyncio.CancelledError:
                    copy.uncertain = True
                    await asyncio.gather(work, return_exceptions=True)  # to its end: never a change cut off half way
                    copy.uncertain = False
                    raise
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            raise AgentError(f"abc agent: check {copy.path}. {exc}") from exc
        finally:
            copy.busy = False

    async def tell(self, job_id: str, text: str) -> tuple[str, bool]:
        """Send a job a message: the line that says what happened to it, and whether it simply went (into the running
        turn, or as a follow-up)."""
        job = self.job(job_id)
        if job.copy and job.copy.busy:
            raise AgentError(f"abc agent: {job.id} is busy applying changes.")
        if not text.strip():
            raise AgentError("abc agent: the message is empty.", 2)
        if job.rested:
            if job.pump is not None:
                closed, _ = await asyncio.wait([job.pump], timeout=CLOSE_SECONDS)  # its idle close may be under way
                if not closed:
                    raise AgentError(f"abc agent: {job.id}'s session is still closing after sitting idle; send the "
                                     "message again in a moment.")
                if not job.rested:
                    return await self.tell(job_id, text)  # another message reopened it meanwhile
            if job.copy and job.copy.busy:
                raise AgentError(f"abc agent: {job.id} is busy applying changes.")
            if not (job.can_resume and job.session_id):
                raise AgentError(f"abc agent: {job.id}'s session was closed after sitting idle, and "
                                 f"{job.route_name()} cannot reopen it. Start a new job.")
            job.rested, job.session_over, job.reopen, job.ready = False, False, True, None
            job.next_messages.insert(0, text)
            self._queue_run(job)
            if job.state == QUEUED:
                return self._queued(job), False
            return (f"{job.id}'s session was closed after sitting idle: abc reopens it ({job.route_name()} resume) "
                    f"and sends the message as run {job.run}."), False
        if job.session_over:
            raise AgentError(f"abc agent: {job.id} has ended and its session is closed, so it takes no more "
                             "messages. Start a new job.")
        if job.ready is None or job.state in (QUEUED, STARTING):
            job.next_messages.append(text)
            return f"{job.id} has not started its run yet: the message goes after what it was given first.", False
        if not job.turn_open and not job.run_open:
            job.next_messages.insert(0, text)
            self._send_next(job)
            if job.state == QUEUED:
                return self._queued(job), False
            return f"Sent to {job.id} as a follow-up on the same session (run {job.run}).", True
        if not job.turn_open:
            job.next_messages.append(text)
            return f"Kept for {job.id}: it goes as the next message when its turn ends.", False
        caps = job.ready.capabilities
        job.messages += 1
        message_id = f"{job.id}-m{job.messages}"
        try:
            if caps.steer:
                job.steering[message_id] = text
                await job.orchestrator.steer(message_id, self._with_named(job, text))
            elif caps.send_now:
                job.steering[message_id] = text
                await cast(SendsNow, job.orchestrator).send_now(message_id, self._with_named(job, text))
        except OrchestratorError:
            job.steering.pop(message_id, None)
        if message_id not in job.steering and message_id not in job.steer_outcome:
            job.next_messages.append(text)
            return (f"Kept for {job.id}: {job.route_name()} cannot take a message into a running turn, so it goes as "
                    "the next message when this turn ends."), False
        await self._wait(job, lambda: message_id in job.steer_outcome, TELL_WAIT)
        outcome = job.steer_outcome.get(message_id)
        if outcome == "delivered":
            return f"Delivered to {job.id} in its running turn: the agent reads it at its next step.", True
        if outcome == "queued":
            return (f"Kept for {job.id}: its turn ended before the message went in, so it goes as the next "
                    "message."), False
        if outcome is not None:
            raise AgentError(f"abc agent: not delivered to {job.id}: {outcome}.")
        return (f"Sent into {job.id}'s running turn; not yet confirmed. If the turn ends before it goes in, it goes as "
                "the next message."), False

    def _queued(self, job: Job) -> str:
        return f"Queued for {job.id}: the message goes as run {job.run} {replies.queued(self.max_running)}."

    async def stop(self, job_id: str) -> str:
        job = self.job(job_id)
        if job.session_over and not job.run_open:
            return f"{job.id} had already ended ({job.outcome})."
        self._stopping(job)
        await self._stop(job)
        return f"Stopped {job.id}: {job.outcome or 'stopped'}; its session is closed."

    def _stopping(self, job: Job) -> None:
        """The job is being stopped, which may take its session a while: no call of its `abc tool` is made from now."""
        job.stopping = True
        if job.asker is not None:
            self.tools.let_go(job.asker)

    async def _stop(self, job: Job) -> None:
        job.rested = False  # stopped by name: a message does not reopen it
        if job.pump is None:
            job.session_over = True
            self._end_run(job, "stopped")
            return
        if job.turn_open and job.orchestrator is not None:
            try:
                await asyncio.wait_for(job.orchestrator.interrupt(), CLOSE_SECONDS)
            except (OrchestratorError, TimeoutError):
                pass  # the close below ends the turn too
        await self._close(job)
        done, _ = await asyncio.wait([job.pump], timeout=CLOSE_SECONDS)
        if not done:
            job.pump.cancel()  # its own close of what it made runs as it ends
            await asyncio.wait([job.pump], timeout=CLOSE_SECONDS)
            await self._close(job)
        job.session_over = True
        self._end_run(job, "stopped")

    async def answer(self, job_id: str, request_id: str, option_id: str, **kwargs: Any) -> None:
        """The owner's answer to what an edit job asked (`on_approval`)."""
        job = self.job(job_id)
        if request_id not in job.approvals:
            raise AgentError(f"abc agent: {job.id} has no open question {request_id!r}.")
        if self.tools is not None and self.tools.answered(request_id, option_id, kwargs.get("message")):
            return
        await job.orchestrator.answer(request_id, option_id, **kwargs)

    def forget(self) -> Coroutine[Any, Any, list[BaseException | None]]:
        """The conversation the jobs belong to is left: the list starts again empty at once, and each job is stopped
        by what this gives, to be awaited."""
        left = list(self.jobs.values())
        for job in left:
            self._stopping(job)
        self.jobs.clear()
        self._talks += 1
        for task in self._changes.values():
            task.cancel()
        self._changes.clear()
        self.traces = []
        self._left += left
        return self._stop_left(left)

    async def _stop_left(self, left: list[Job]) -> list[BaseException | None]:
        try:
            return await self._stop_all(left)
        finally:
            self._left = [job for job in self._left if not job.session_over]

    async def _stop_all(self, jobs: list[Job]) -> list[BaseException | None]:
        for job in jobs:
            self._stopping(job)
            if job.idle_timer is not None:
                job.idle_timer.cancel()
        faults = await asyncio.gather(*(self._stop(job) for job in jobs if not job.session_over),
                                      return_exceptions=True)
        await asyncio.gather(*(self._drop_copy(job) for job in jobs))
        return faults

    async def _drop_copy(self, job: Job) -> None:
        """Remove a job's worktree when all in it was taken; else keep it and say where it is."""
        copy, job.copy = job.copy, None
        if copy is None:
            return
        try:
            await asyncio.wait_for(self._applying.acquire(), CLOSE_SECONDS)  # a take under way ends first
        except TimeoutError:
            gone = False
        else:
            try:
                gone = (not copy.busy and job.session_over and not (job.pump and not job.pump.done())
                        and await asyncio.to_thread(copy.remove_if_taken))
            finally:
                self._applying.release()
        if not gone:
            self.kept.append(f"{job.id} ({job.name}) has work that was not taken. It is kept at {copy.path}")
            self.emit(Notice(self.kept[-1]))

    async def close(self) -> None:
        """Close the server and every job's session, each within a bound. Safe to call twice."""
        if self._closed:
            return
        self._closed = True
        if self._fresh is not None:
            self._fresh.cancel()
            await asyncio.wait({self._fresh}, timeout=CLOSE_SECONDS)
        if self._server is not None:
            await self._server.close()
        for task in self._changes.values():
            task.cancel()
        stopped = await self._stop_all([*self.jobs.values(), *self._left])
        if self._tasks:
            await asyncio.wait(self._tasks, timeout=CLOSE_SECONDS)
        for fault in stopped:
            if isinstance(fault, BaseException):
                raise fault

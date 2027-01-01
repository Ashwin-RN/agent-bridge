"""The conversation behind abc's window: one `Session` keeps it, whichever agent runs it, and the window
(`window.py`, the program in `window/`) only draws and takes keys.

The window calls the `WindowCalls` of `contract.py` and is told `WindowEvent`s, in order, from `events()`. A session
holds one agent at a time (`Agent`, made by the command line's `Starter`): its events are fed to abc's records, put in
the window's words and passed on, and every message, command and switch goes through here. Its state is few values:
`busy` from a message sent until its turn ends, the `queue` of messages waiting for that end, the messages `steering`
into the running turn, and the `switching` call on its way. A fault in this code ends the window and is raised then;
only a refusal the user can act on (`OrchestratorError`) goes back to the window as a line.

The session holds abc's own sub-agents for its life (`jobs`, an `agents.manager.AgentManager`): every lead is given
its address, its jobs' events go out as the lead's tasks do, what an edit job asks comes to the window as an approval
named for the job, and the lead is told when a job's run ends (`_job_ended`): into its running turn where the route
steers (not on Claude Code, which takes a steered message for the owner's words), else in a turn of its own once the
owner's queued messages have gone, as a `Notice`, never as the owner's words. The jobs go on when the window moves to
another agent, and are stopped when the conversation is left (/clear, another session)."""

from __future__ import annotations

import asyncio
import bisect
import dataclasses
import os
import re
import time
from collections.abc import AsyncIterator, Callable, Coroutine, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

import agent_bridge
from agent_bridge.backends import model_health
from agent_bridge.chat import carry as carrying
from agent_bridge.chat import clipboard, handing, handover, images, job_commands, launches, mcp_edit, models_seen
from agent_bridge.chat import kept, owner_shell, skills
from agent_bridge.chat import trace as tracing
from agent_bridge.chat.agents import replies as job_replies
from agent_bridge.chat.agents.plain import unasked as job_commands_unasked
from agent_bridge.chat.agents.routes import BY_FILES, parent_job
from agent_bridge.chat.agents.job import AgentError, Job
from agent_bridge.chat.agents.manager import AgentManager
from agent_bridge.chat.contract import (
    Activity, AgentColumn, ApprovalClosed, ApprovalRequested, Busy, CallFailed, Choice, Cleared, GivenBack, Hello,
    ImageAttachment, KeysKept, McpChanged, McpChangeReady, MessageGuess, Notice, OrchestratorError, RateLimit,
    SessionEnded, SessionHistory, SessionInfo, SessionList, SessionOptions, SessionReady, StateChanged,
    SteerDelivered, SteerReturned, TaskActivity, TaskUpdated, TurnEnded, TurnStarted, Unsupported, UsageUpdated,
    UserMessage, Waiting, WindowEvent, Working)
from agent_bridge.chat.follow import Tasks
from agent_bridge.chat.fresh import plan_words
from agent_bridge.chat.mcp_ask import McpAsk
from agent_bridge.chat.guess import Asked, Guesser
from agent_bridge.chat.history import History
from agent_bridge.chat.limit_wait import CONTINUE, LimitWait
from agent_bridge.chat.plans import Plans
from agent_bridge.chat.stages import hosts
from agent_bridge.chat.tools.calls import ASK_ROW, Poll, Tools
from agent_bridge.chat.remote import Remote
from agent_bridge.stream_events import StreamEvent

TITLES = {**carrying.ROUTE_NAMES, "nvidia": "Open models",  # the agents' names, in the picker's order
          "openrouter": "OpenRouter (free)"}
CLOSE_SECONDS, FINISH_SECONDS = 10.0, 1.0  # an agent's close; then its records' last rows
TOLD_GATHER = 0.3  # jobs whose runs end within this of each other are told to the lead in one line
REFRESH_WAIT = 5.0  # seconds `/model` or `/jobs` waits for the other agents' lists the first time it is opened

STARTING = "The session is starting: send it once it is ready."
PICK_FIRST = "Pick a session to reopen, or press Esc for a new one."
ENDED = "The session has ended."
NOT_SENT_YET = "Stopped before it was sent."
SKILLS_GIVEN = "Sent with your skill: {names}."
SWITCHING = "Switching sessions. Send it again once the new one is ready."
NO_SWITCH = "A turn is running: wait for it, or stop it, then switch sessions."
ALREADY_HERE = "This window is in session {id} already."
NO_SESSION_LIST = ("This agent keeps no list of saved sessions abc can show: this is a new session. "
                   "Give an id with -r ID, or reopen the last one with -c.")
NO_SESSIONS_START = "There is no saved session in this folder yet, so this is a new session."
ASK_HOW = "Give the question with it: /ask Which cases does this miss? @src/parser.py. Four free models of different makers answer it."
PRIVATE = ("Nothing was sent. A key goes in on a screen of its own: type /private alone in abc's window, or run abc key add NAME in "
           "a terminal.")
CLEAR_LATER = "A turn is running: /clear once it ends."
SHELL_RUNNING = "A shell command is running: Esc stops it."
NO_MOVE_STARTING = "The session is starting"
NO_MOVE_TURN = "A turn is running: wait for it, or stop it, then pick another agent"
NO_MOVE_TASKS = "A sub-agent or a bridge job is running, and it would end with this session: wait for it, or stop it"
NOT_MOVED = "This conversation was not moved to {title}. {why}"
NO_SWITCH_MODELS, NO_MODELS = "This session cannot switch models", "This session lists no models to pick from"
CANNOT = "This session cannot switch {what}."
STALE_EFFORT = "Removed the saved effort {effort}: {model} does not have it."
SAVED_REFUSED = "The {what} {value} came from the settings file. /config changes it."
SAVED_TURN_FAILED = ("This session started with the saved {values}. /model and /effort change them for this session, "
                     "/config the saved ones.")
UNREAD_SESSIONS = "The saved sessions could not be read ({error}), so a new session starts."
LOST = "The agent stopped without a word."
NO_FAST, FAST_STARTING = "This session has no faster tier.", "The session is starting. Switch the faster tier once it is ready."
FAST_TAKES = "/fast takes on or off, or nothing to switch it."
MCP_SWITCHING = "The window is switching sessions. Add or remove the server once it is done."
_NOT_SETTINGS = ("path", "problem", "record_unknown", "record_share_unknown", "updates_unknown", "discord_user",
                 "discord_name")


@dataclass
class Agent:
    """One agent's session as the command line made it: its route, the options it starts with, abc's own records of
    it, the conversation it carries on, the values the start took from the settings file, and the lines it opens with."""

    name: str
    orchestrator: Any
    options: SessionOptions
    trace: Any = None
    trace_off: str | None = None  # why there is no `trace`, for /usage
    record: Any = None
    carry: Any = None  # `carry.Carry`: the first message goes with its handover
    saved: dict[str, str] = field(default_factory=dict)
    notices: tuple[str, ...] = ()
    failed_note: str | None = None  # said when it does not start and the settings file chose it
    ready: SessionReady | None = None  # its session's facts, once it has them
    ended: bool = False
    # What the part of the conversation set aside has given the session `asked` so far (`handover.earlier`: the
    # entries' numbers); None when nothing was set aside for it.
    given: set[int] | None = None
    asked: str | None = None
    # The session and the wall time a message was handed to it, and the same for the latest such message the agent
    # then made a model call for (its usage came): a fresh start cannot be due while that is newer than the cache's life.
    handed: tuple[str, float] | None = None
    called: tuple[str, float] | None = None


class Starter(Protocol):
    """The command line's side of a start (`cli.py`)."""

    cwd: str
    names: tuple[str, ...]  # the agents abc has
    chosen: bool  # the user chose the first agent: one that does not start goes back to them

    def open(self, agent: str, *, moved: bool = False, model: str | None = None, effort: str | None = None,
             mode: str | None = None, carry_session: str | None = None) -> Agent:
        """A start on `agent` as the command line asked, or, `moved`, one the window picked, with what is given
        (`carry_session`: the session whose conversation it goes on with). Raises `OrchestratorError` with the line to show
        when it cannot be made."""

    def again(self, failed: Agent, error: str | None) -> Agent:
        """`failed`'s start once more without what it took from the settings file; raises as `open`."""

    def next_best(self, failed: Sequence[tuple[str, str | None]]) -> tuple[str, str] | None:
        """The agent to start when nobody chose one and those `failed` did not start, with the line that says so."""


def _mcp_kind(text: str) -> str | None:
    """The kind of `/mcp` change a line asks for, image marks in front of it or not."""
    return mcp_edit.mcp_kind(text) or mcp_edit.mcp_kind(images.without_marks(text))


def _no_key(text: str) -> None:
    """Refuses a text with a `/private` line, wherever it is for: the window opens the screen for keys by itself."""
    if mcp_edit.private_line(text) or mcp_edit.private_line(images.without_marks(text)):
        raise OrchestratorError(PRIVATE)


def settings_dict(settings: Any) -> dict[str, Any]:
    """abc's saved settings by their names in the file, what is not saved left out."""
    return {f.name: getattr(settings, f.name) for f in dataclasses.fields(settings)
            if f.name not in _NOT_SETTINGS and getattr(settings, f.name) not in (None, {}, [])}


class Session:
    def __init__(self, starter: Starter, agent: str, settings: Any, history: History, state_dir: Path, *,
                 refresher: Any = None, message: str | None = None, pick: bool = False, hold: bool = False,
                 clipboard_reader: Callable[[], ImageAttachment | None] = clipboard.read_image) -> None:
        self.starter, self.settings, self.history, self.state_dir = starter, settings, history, Path(state_dir)
        self.refresher, self.clipboard_reader, self._first_agent = refresher, clipboard_reader, agent
        self.remote: Remote | None = None  # `/rc`
        self.chats = 0  # those left here so far: the number of the one that is open
        message = message if message and message.strip() else None
        self.held = message if hold or pick else None  # waits in the prompt box (`Hello.prompt`)
        self.first = None if hold or pick else message  # sent once the session is open and its history shown
        self.pick = pick
        self._chosen = starter.chosen  # the user chose the agent: one that does not start goes back to them
        self._unread: asyncio.Queue[WindowEvent | BaseException] | None = asyncio.Queue()  # until its reader comes
        self._readers = [self._unread]  # each hears all that is told: the window, and the phone (`discord/`)
        self._tasks: set[asyncio.Task[Any]] = set()
        self.agent: Agent | None = None  # the agent whose session the window shows
        self._coming: Agent | None = None  # one being moved to, until its session is ready
        self._agents: list[Agent] = []  # those started and not left behind, each closed at the end
        self._closing: set[asyncio.Task[Any]] = set()  # the closes of those left behind, until each is over
        self.picked: list[SessionInfo] | None = None  # the saved sessions offered before the start
        self.busy, self._shown_working = False, False
        self._preparing = self._stopped = False  # a message being made ready to go, and whether Esc came meanwhile
        self.turn: str | None = None
        self.queue: list[str] = []
        self._front: list[int] = []  # the numbers of the messages steering gave back to the queue's front
        self.steering: dict[str, tuple[int, str]] = {}
        self._steered = 0
        self.notes: list[str] = []  # what `!` commands gave: they go with the next message
        self._steer_notes: dict[str, list[str]] = {}
        self._steer_skills: dict[str, list[str]] = {}  # those that went with it, told of once it is delivered
        self._steer_errors: set[str] = set()
        self.switching: str | None = None
        self.fresh: handover.Clearing | None = None
        self._after_history = False
        self.reopenable = self._reopenable_before = False
        self.tasks = Tasks(self.state_dir, self.tell, self._spawn)
        self.mcp = McpAsk(self.tell)
        self.shell: asyncio.Task[Any] | None = None
        self._shells = 0
        self._left = 0  # counts the conversations left: a `!` command gives nothing to a later one
        self.limits: dict[str, RateLimit] = {}
        self._asked: set[str] = set()  # of model, effort and mode: those the user asked for here
        self._saved_said: set[str] = set()
        self._turns_ended = 0
        self._refresh_usage = True
        self._refreshing = False
        self.guesser: Guesser | None = None
        self.failed: list[tuple[str, str | None]] = []
        self.update_wanted: tuple[Any, ...] = ()
        self.images = images.ImageStore(first=images.first_number(history.entries), recalled=lambda: history.entries)
        self.jobs = AgentManager(self._job_event, cwd=starter.cwd, state_dir=self.state_dir, on_approval=self._job_asks,
                                 on_ended=self._job_ended, lead_session=self._lead_session,
                                 freshen=(lambda: self.plans.freshen()) if refresher is not None else None)
        self.tools = Tools(self.tell, state_dir=self.state_dir, cwd=starter.cwd, window=lambda: self.jobs.window_id)
        self.jobs.tools, self.tools.row = self.tools, self._task
        self._keys_lock = asyncio.Lock()
        self._private: Any = None  # `private_chat.talk.Talk`, once `/private` was talked to
        self.runs: hosts.InWindow | None = None  # of an `abc.md`, once one was asked for
        self._asks: dict[str, tuple[str, str]] = {}  # an edit job's question, as the window has it: (job, its id)
        self._runs_ended: list[str] = []  # jobs whose runs ended, to tell the lead of
        self._telling: asyncio.TimerHandle | None = None
        self.plans = Plans(self.state_dir, lambda: self.jobs.settings)
        self._showing: asyncio.Task[Any] | None = None  # what is left of the plans, being read for `/usage`
        self.limit = LimitWait(self.plans, self.tell, self._spawn, self._carry_on, self._not_a_limit,
                               self._give_queue_back,
                               lambda: self.busy or self.switching is not None or self._coming is not None)
        self._lead_notes: list[str] = []  # of these, the jobs whose line waits for its turn to end or for it to be idle
        self._note_steers: dict[str, tuple[str, list[str]]] = {}  # lines steered into its turn, and their jobs

    # --- the link ---

    def hello(self) -> Hello:
        path = self.settings.path
        return Hello(agent_bridge.__version__, self.starter.cwd, str(Path.home()), settings_dict(self.settings),
                     str(path) if path else None, tuple(Choice(n, TITLES.get(n, n)) for n in self._names()),
                     tuple(self.history.entries), self.held or "", self.pick)

    def events(self) -> AsyncIterator[WindowEvent]:
        """All that is told, for one reader: the first hears it from the session's making, each further one from now."""
        queue, self._unread = self._unread, None
        if queue is None:
            self._readers.append(queue := asyncio.Queue())
        return self._read(queue)

    async def _read(self, queue: asyncio.Queue[WindowEvent | BaseException]) -> AsyncIterator[WindowEvent]:
        try:
            while True:
                event = await queue.get()
                if isinstance(event, BaseException):
                    raise event
                yield event
        finally:
            self._readers.remove(queue)  # nothing more is kept for one that is gone

    def tell(self, event: WindowEvent | BaseException) -> None:
        for queue in self._readers:
            queue.put_nowait(event)

    def _spawn(self, work: Coroutine[Any, Any, Any]) -> asyncio.Task[Any]:
        task = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._done)
        return task

    def _done(self, task: asyncio.Task[Any]) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and (fault := task.exception()) is not None:
            self.tell(fault)

    # --- start, and the agents' events ---

    def _drop_old_results(self) -> None:
        kept.drop_old(self.state_dir / "results", kept.RESULT_DAYS, kept.RESULT_NAME)
        self.tools.drop_old()

    async def start(self) -> None:
        await self.jobs.open()
        # Old big results go while the first agent's start is made (`Starter.open`), and are gone before it runs.
        dropping = asyncio.get_running_loop().run_in_executor(  # handed over now, not at the first wait below
            None, self._drop_old_results)
        try:
            agent = await self._open(self._first_agent)
        finally:
            await dropping
        if agent is None:
            return
        reader = getattr(agent.orchestrator, "saved_sessions", None)
        if self.pick and reader is not None:  # `abc -r` on a route that lists its sessions only before it starts
            self.pick = False
            self._take(agent)
            try:
                sessions = list(await reader(agent.options))
            except OSError as exc:
                self.tell(Notice(UNREAD_SESSIONS.format(error=exc)))
                await self._run(agent)
                return
            if sessions:
                self.picked = sessions
                self.tell(SessionList(tuple(sessions)))
                return
            self.tell(Notice(NO_SESSIONS_START))
        await self._run(agent)

    async def _open(self, name: str, notice: str | None = None) -> Agent | None:
        try:
            agent = self.starter.open(name)
        except OrchestratorError as exc:
            await self._not_started(name, str(exc), None)
            return None
        if notice:
            agent.notices = (*agent.notices, notice)
        return agent

    async def _run(self, agent: Agent, *, coming: bool = False) -> None:
        self._agents.append(agent)
        if (record := agent.record) is not None:
            loop = asyncio.get_running_loop()
            record.on_lines = lambda: loop.call_soon_threadsafe(self._record_lines, record)
        if coming:
            self._coming = agent
        elif agent is not self.agent:
            self._take(agent)
        agent.options = dataclasses.replace(agent.options, env={**(agent.options.env or {}), **self.jobs.lead_env(agent.name)})
        if not coming:
            self.jobs.base_options = agent.options
        try:
            await agent.orchestrator.start(agent.options)
        except OrchestratorError as exc:
            agent.ended = True
            await self._not_started(agent.name, str(exc), agent)
            return
        self._spawn(self._pump(agent))

    def _take(self, agent: Agent) -> None:
        """`agent` is the window's from now: what was the old session's goes."""
        if self.agent is not None and self.agent is not agent:
            self.tools.left()  # what the owner allowed was allowed to the other agent
        self.agent, self.guesser = agent, Guesser.for_window(agent.orchestrator, agent.options)
        self._leave_session()
        self.mcp.gone(ended=False)
        self.limits.clear()
        self.reopenable = bool(agent.options.resume)

    async def _not_started(self, name: str, error: str | None, agent: Agent | None) -> None:
        """A start that ended before its session was ready: once more without the saved values it took, then, when
        nobody chose the agent, the next best one; else the window is told, and the user picks."""
        if agent is not None and agent.saved:
            try:
                again = self.starter.again(agent, error)
            except OrchestratorError as exc:
                error = str(exc)
            else:
                await self._run(again, coming=agent is self._coming)
                return
        if agent is not None and agent is self._coming:
            self._coming = None
            self.tell(CallFailed("move", NOT_MOVED.format(title=TITLES.get(name, name), why=error or "It did not start.")))
            if not self.busy:
                self._go()  # what was typed meanwhile goes to the agent still here
            return
        if not self._chosen:
            self.failed.append((name, error))
            found = self.starter.next_best(self.failed)
            if found is not None:
                self._give_first_back()  # it was for the agent asked for
                if (agent := await self._open(*found)) is not None:
                    await self._run(agent)
                return
        for line in ((agent.failed_note,) if agent and agent.failed_note else ()) + (agent.notices if agent else ()):
            self.tell(Notice(line))
        self._give_first_back()
        self.tell(SessionEnded("failed_to_start", error=error))

    async def _pump(self, agent: Agent) -> None:
        early: list[Any] = []  # what an agent being moved to says before its session is ready
        async for event in agent.orchestrator.events():
            if agent.trace is not None:
                agent.trace.event(event)
            if agent.record is not None:
                agent.record.event(event)
            if agent is self._coming:
                if isinstance(event, SessionEnded):
                    agent.ended = True
                    await self._not_started(agent.name, event.error, agent)
                    continue
                if not isinstance(event, SessionReady):
                    early.append(event)
                    continue
                old = self.agent
                self._coming = None
                self._take(agent)
                self.jobs.base_options = agent.options
                for said in early:
                    await self._heard(agent, said)
                early.clear()
                if old is not None:
                    self._agents.remove(old)
                    closing = asyncio.create_task(self._finish(old))  # waited for at the close
                    self._closing.add(closing)
                    closing.add_done_callback(self._closing.discard)
            if agent is self.agent:  # else an agent left behind: its records still get its events
                await self._heard(agent, event)
        if agent.ended:
            return
        if agent is self._coming:
            agent.ended = True
            await self._not_started(agent.name, LOST, agent)
        elif agent is self.agent:
            await self._heard(agent, SessionEnded("failed_to_start" if agent.ready is None else "exited", error=LOST))

    async def _heard(self, agent: Agent, event: Any) -> None:
        asked = self._guess_from(event)
        await self._on(agent, event)
        if asked is not None and not self.busy and not self.queue:
            self.guesser.start(asked, self._guessed)  # type: ignore[union-attr]

    def _guess_from(self, event: Any) -> Asked | None:
        """What to ask for a guess after `event`, the lead's or a job's. A guess that stands is taken back when the turn
        it was made from has since read what no guess is made from."""
        if self.guesser is None:
            return None
        before = self.guesser.generation
        asked = self.guesser.event(event)
        if self.guesser.generation != before and not self.busy:
            self.tell(MessageGuess(""))
        return asked

    def _record_lines(self, record: Any) -> None:
        for line in record.take_lines():
            self.tell(Notice(line))

    def _guessed(self, text: str) -> None:
        if not self.busy and not self.queue:
            self.tell(MessageGuess(text))

    async def _on(self, agent: Agent, event: Any) -> None:
        clearing = self.fresh
        if clearing is not None:  # abc's own `/clear` of a fresh start: its turn is never shown
            if isinstance(event, SessionReady) and event.session_id != clearing.old_session:
                clearing.new_session = event.session_id
            if isinstance(event, (TurnStarted, Activity, TurnEnded)):
                if isinstance(event, TurnEnded):
                    clearing.ended.set()
                return
        after_history = self._after_history and not isinstance(event, SessionReady)
        if isinstance(event, SessionReady):
            self._ready(agent, event)
        elif isinstance(event, TurnStarted):
            self.turn, self._reopenable_before, self.reopenable = event.turn_id, self.reopenable, True
            self.busy = True
            self._working()
            self.tell(event)
        elif isinstance(event, TurnEnded):
            self._turn_ended(agent, event)
        elif isinstance(event, Activity):
            self.tell(Activity(self.tasks.worded(event.event)))
        elif isinstance(event, (TaskActivity, TaskUpdated)):
            self._task(event)
        elif isinstance(event, SessionHistory):
            self.tell(dataclasses.replace(event, turns=tuple(dataclasses.replace(turn, entries=tuple(
                self.tasks.worded(e) if isinstance(e, StreamEvent) else e for e in turn.entries)) for turn in event.turns)))
        elif isinstance(event, ApprovalRequested):
            yes = launches.unasked(event, self._cwd()) or job_commands_unasked(event, self._cwd(), self.jobs.pages())
            if yes is None:
                self.tell(launches.asked(event))
            else:
                self._spawn(self._quietly("answer", agent.orchestrator.answer(event.request_id, yes)))
        elif isinstance(event, UsageUpdated):
            if event.tokens and any(count > 0 for count in event.tokens.values()):
                agent.called = agent.handed  # a model call was made for the message handed last
            if event.answers == "read_limits":
                self.limits.clear()  # a read's answer is the whole list (contract rule 15)
            self.limits.update((limit.name, limit) for limit in event.limits)
            self.tell(event)
        elif isinstance(event, StateChanged):
            facts = {k: v for k in ("model", "effort", "mode", "fast") if (v := getattr(event, k)) is not None}
            before = agent.ready
            agent.ready = dataclasses.replace(agent.ready, **facts) if agent.ready else None
            self.tell(event)
            if before is not None and agent.ready.model != before.model:  # type: ignore[union-attr]
                self.limit.switched(agent.ready.model)  # type: ignore[union-attr]
        elif isinstance(event, CallFailed):
            self._call_failed(agent, event)
        elif isinstance(event, (McpChangeReady, McpChanged)):
            if (said := self.mcp.on(event)) is not None:
                self.tell(said)
        elif isinstance(event, SteerDelivered):
            if (note := self._note_steers.pop(event.message_id, None)) is not None:
                self.tell(Notice(note[0]))
            elif (entry := self.steering.pop(event.message_id, None)) is not None:
                self._steer_notes.pop(event.message_id, None)
                self._waiting()
                self.tell(UserMessage(entry[1]))
                self._tell_skills(self._steer_skills.pop(event.message_id, []))
        elif isinstance(event, SteerReturned):
            self._steer_returned(event)
        elif isinstance(event, MessageGuess):
            self._guessed(event.text)
        elif isinstance(event, SessionEnded):
            self._ended(agent, event)
            if event.reason == "failed_to_start" and agent.ready is None:
                await self._not_started(agent.name, event.error, agent)
                return
            self.tell(event)
        else:
            self.tell(event)
        if after_history:  # the event behind the opening `SessionReady` is shown: the message from the command line goes
            self._after_history = False
            self._spawn(self._send_first())

    def _ready(self, agent: Agent, ready: SessionReady) -> None:
        if hosts.here("", ready.cwd or self.starter.cwd):
            ready = dataclasses.replace(ready, slash_commands=(hosts.COMMAND, *(one for one in ready.slash_commands if one.name.lower() != "run")))
        first = agent.ready is None
        moved = not first and ready.session_id != agent.ready.session_id  # type: ignore[union-attr]
        agent.ready = ready
        for shown in (agent.options.skills, agent.options.tools):
            if shown is not None:
                shown.keep(ready.session_id)
        if moved:
            agent.carry = None  # the handover was for the first session only
            if self.fresh is None:
                self._drop_notes()
                self.tools.left()  # also when the agent changed it by itself, as Claude Code's `/resume ID` does
            if self.switching is not None:
                self.reopenable = self.switching == "open_session"
                self.switching = None
                self._cleared()
            self.mcp.gone(ended=False)
        self.tell(ready)
        self.tools.look_ahead()
        if agent.name in self._names():
            models_seen.remember(self.state_dir, agent.name, ready.capabilities.models, ready.capabilities.efforts,
                                 ready.model, ready.effort, plan_words(tuple(self.limits.values())))
        if not first:
            return
        for line in agent.notices:
            self.tell(Notice(line))
        if self.refresher is not None and not self._refreshing:
            self._refreshing = True
            self._spawn(self.refresher.run(self._say, *self._refresh_on()))
        if self.pick:  # `abc -r` on a route that lists its sessions while it runs
            self.pick = False
            if ready.capabilities.sessions:
                self._spawn(self._quietly("list_sessions", agent.orchestrator.list_sessions(None)))
            else:
                self.tell(Notice(NO_SESSION_LIST))
        elif self.first is not None:
            if ready.fresh_instead:
                self._give_first_back()  # it was meant for the session that was not found
            elif ready.history_follows:
                self._after_history = True
            else:
                self._spawn(self._send_first())
        elif (self.queue or self._lead_notes) and not self.busy:
            self._go()  # what waited for a move goes to the agent moved to

    async def _say(self, line: str) -> None:
        self.tell(Notice(line))

    def _leave_session(self) -> None:
        """What belonged to the session left: its tasks (abc's jobs, which go on with the next agent, aside), the
        transcripts followed and the turn. What waits stays: after a move it goes to the agent moved to."""
        jobs = {task_id: task for task_id, task in self.tasks.known.items() if task_id in self.jobs.jobs}
        self.tasks.clear()
        self.tasks.known.update(jobs)
        self.limit.over()
        self.busy, self.turn = False, None
        self._working()

    def _cleared(self) -> None:
        """A conversation left in the same agent (`/clear`, another session): its jobs, its session's rows and what
        waited for it go, and the window clears."""
        self._forget_jobs()
        self._leave_session()
        self._drop_notes()
        self._give_queue_back()
        self.chats += 1
        self.tell(Cleared())

    def _drop_notes(self) -> None:
        """What `!` commands gave was for the conversation left, and so is what one still running will give."""
        self.notes.clear()
        self._left += 1

    def _give_queue_back(self, *before: str) -> None:
        if before or self.queue:
            self.tell(GivenBack("\n".join([*before, *self.queue])))
        self.queue.clear()
        self._front.clear()
        self._waiting()

    def _turn_ended(self, agent: Agent, event: TurnEnded) -> None:
        self.turn = None
        self.tools.let_go()
        if event.status == "interrupted":
            self.tools.end_runs()
        if not event.taken:
            self.reopenable = self._reopenable_before  # the agent never took it: no conversation came of it
        if event.limited:
            self.limit.stopped(agent.name, agent.ready.model if agent.ready else None)
        elif event.status == "completed":
            self.limit.went_through()
        self._steer_errors.clear()
        self.tell(event)
        saved = [f"{key} {agent.saved[key]}" for key in ("model", "effort")
                 if key in agent.saved and key not in self._asked | self._saved_said]
        if event.status == "failed" and saved and not self._turns_ended and not event.limited:
            self._saved_said.update(("model", "effort"))  # an agent may take a saved value it lacks and refuse the turn
            self.tell(Notice(SAVED_TURN_FAILED.format(values=" and ".join(saved))))
        self._turns_ended += 1
        if agent.ready and agent.ready.capabilities.context_meter and self._refresh_usage:
            self._spawn(self._refresh(agent))
        self._next()

    async def _refresh(self, agent: Agent) -> None:
        try:
            await agent.orchestrator.refresh_usage()
        except Unsupported:
            self._refresh_usage = False  # a route that only pushes its usage
        except OrchestratorError as exc:
            if not agent.ended:  # one that ended under it has no usage to read
                self._call_failed(agent, CallFailed("refresh_usage", str(exc)))

    def _call_failed(self, agent: Agent, event: CallFailed) -> None:
        if event.call in (mcp_edit.PREPARE, mcp_edit.APPLY):
            if self.mcp.on(event) is None:
                return  # the outcome of a change dropped already
        elif event.call == "refresh_usage":
            if not self._refresh_usage:
                return
            self._refresh_usage = False  # asked after every turn: said once, then not asked
        elif event.call in ("new_session", "open_session") and self.switching is not None:
            self.switching = None
            if agent.record is not None:
                agent.record.opening(None)
        self.tell(event)
        key = event.call.removeprefix("set_")
        if key in agent.saved and key in ("model", "effort", "mode") and key not in self._asked | self._saved_said:
            self._saved_said.add(key)
            self.tell(Notice(SAVED_REFUSED.format(what=key, value=agent.saved[key])))

    def _steer_returned(self, event: SteerReturned) -> None:
        if (note := self._note_steers.pop(event.message_id, None)) is not None:
            self._lead_notes[:0] = note[1]  # they go in a turn of their own
            if not self.busy:
                self._go()
            return
        entry = self.steering.pop(event.message_id, None)
        if entry is None:
            return
        number, text = entry
        self._steer_skills.pop(event.message_id, None)
        self.notes[:0] = self._steer_notes.pop(event.message_id, [])  # they go with the message when it goes
        if event.reason == "no_turn" and self.agent is not None and not self.agent.ended:
            at = bisect.bisect(self._front, number)  # among those that came back, in sending order
            self._front.insert(at, number)
            self.queue.insert(at, text)
            self._waiting()
            if not self.busy:
                self._go()
            return
        self._waiting()
        self.tell(GivenBack(text))
        line = event.error or "The message did not reach the agent."
        if event.reason == "failed" and line not in self._steer_errors:  # several that failed with their turn: once
            self._steer_errors.add(line)
            self.tell(CallFailed("steer", line))

    def _ended(self, agent: Agent, event: SessionEnded) -> None:
        agent.ended = True
        self.tools.let_go()
        self.tools.end_runs()
        if self.fresh is not None:
            self.fresh.lost = True
            self.fresh.ended.set()
        if agent.ready is None:
            return
        self.mcp.gone(ended=True)
        self.limit.over()
        self._give_first_back()
        for _, text in self.steering.values():  # rule 10 returns each before this; any a route left goes back too
            self.tell(GivenBack(text))
        self.steering.clear()
        self._give_queue_back()
        self.busy, self.turn = False, None
        self._working()

    async def _quietly(self, call: str, work: Coroutine[Any, Any, Any]) -> None:
        """A call abc makes by itself: a refusal is one line."""
        try:
            await work
        except OrchestratorError as exc:
            self.tell(CallFailed(call, str(exc)))

    # --- what waits, and what the window shows of it ---

    def _working(self) -> None:
        on = self.busy or self.shell is not None
        if on != self._shown_working:
            self._shown_working = on
            self.tell(Working(on))

    def _waiting(self) -> None:
        self.tell(Waiting(tuple(self.queue), tuple(text for _, text in self.steering.values())))

    def _next(self) -> None:
        """The turn is over: the next queued message goes, else a line for the lead, else the window is at rest."""
        live = (self.agent is not None and not self.agent.ended and self.switching is None and self._coming is None
                and not self.limit.holds)
        if self.queue and live:
            self._spawn(self._send_queued(self.queue.pop(0)))
        elif live and self.fresh is None and self._untold():
            self._spawn(self._send_note())
        else:
            self.busy = False
            self._working()

    def _go(self) -> None:
        """At rest: what waits goes now."""
        self.busy = True
        self._working()
        self._next()

    async def _carry_on(self, why: str) -> None:
        """The plan that stopped the conversation gives again: the lead goes on, in this conversation alone. abc's jobs
        and the agent's own sub-agents are started by nobody but the lead. Never a fresh start, however long the wait
        was: what is to be gone on with is the turn that was cut off, and a handover does not hold it."""
        self.tell(Notice(why))
        try:
            await self._send(CONTINUE, fresh=False)
        except OrchestratorError as exc:
            self.tell(CallFailed("send", str(exc)))

    def _not_a_limit(self) -> None:
        """No allowance of the plan had run out: what waits goes on, as after any turn that failed."""
        if not self.busy and (self.queue or self._untold()):
            self._go()

    async def _send_queued(self, text: str) -> None:
        if self._front:
            self._front.pop(0)
        self._waiting()
        try:
            await self._send(text)
        except OrchestratorError as exc:  # it and those behind it go back to the prompt, unsent
            self._give_queue_back(text)
            self.tell(CallFailed("send", str(exc)))
            self._next()

    async def _send_note(self) -> None:
        jobs = self._untold()
        self._lead_notes.clear()
        if not jobs:
            return self._next()
        try:
            await self._send(job_replies.ended(jobs), ended=[job.id for job in jobs])
        except OrchestratorError as exc:
            self.tell(CallFailed("send", str(exc)))
            self._next()

    def _give_first_back(self) -> None:
        if self.first is not None:
            self.tell(GivenBack(self.first))
        self.first, self._after_history = None, False

    async def _send_first(self) -> None:
        text, self.first = self.first, None
        if text is None:
            return
        try:
            if await self._message(text) is False:
                return
        except OrchestratorError as exc:
            self.tell(GivenBack(text))
            self.tell(CallFailed("send", str(exc)))

    # --- the window's calls: messages ---

    def _live(self) -> Agent:
        agent = self.agent
        if self.picked is not None:
            raise OrchestratorError(PICK_FIRST)
        if agent is None or agent.ready is None and not agent.ended:
            raise OrchestratorError(STARTING)
        if agent.ended:
            raise OrchestratorError(ENDED)
        return agent

    def _cwd(self) -> str:
        ready = self.agent.ready if self.agent else None
        return (ready.cwd if ready else "") or self.starter.cwd

    def _taking(self) -> Agent:
        """The agent, when a message can be given to it now."""
        agent = self._live()
        if self.switching is not None:
            raise OrchestratorError(SWITCHING)
        return agent

    async def submit(self, text: str) -> bool:
        if text.startswith("!") and text[1:].strip():
            self.history.add(text)
            self._shell(text[1:].strip())
            return True
        return await self._message(text)

    async def _message(self, text: str) -> bool:
        """A message typed, or given on the command line: a command, or the agent's now, later or while it works."""
        if (kind := _mcp_kind(text)) is not None:
            await self._mcp_line(text, kind)  # never kept, queued, steered or sent: it may hold secret values
            return False
        _no_key(text)
        self.history.add(text)
        if text.startswith("/") and await self._command(text):
            return True
        self._taking()
        self.limit.heard()
        waited = self.limit.pending
        if not self.busy:
            self.limit.over()
        if not self.busy and self._coming is None and self.queue:  # held for a limit until now: they go in their order
            self.queue.append(text)
            self._waiting()
            self._go()
        elif not self.busy and self._coming is None:
            try:
                await self._send(text)
            except OrchestratorError:  # it did not go (an image it names is gone, say): what was waited for still is
                if waited and self.agent is not None and self.agent.ready is not None:
                    self.limit.stopped(self.agent.name, self.agent.ready.model)
                raise
        elif self.turn is not None and self.fresh is None and self._joins_turn(text):
            await self._steer(text)
        else:
            self.queue.append(text)
            self._waiting()
        return True

    def _joins_turn(self, text: str) -> bool:
        """Whether `text` goes into the running turn. A command the agent runs from a message (`slash_passthrough`) needs
        a turn of its own, and there what is typed stays behind all that is queued."""
        caps = self.agent.ready.capabilities  # type: ignore[union-attr]
        return caps.steer and not (caps.slash_passthrough and (self.queue or text.lstrip().startswith("/")))

    async def send_now(self, text: str) -> bool:
        """`text` (if any) and what is queued, into the running turn now; where the route takes nothing into a turn, the
        turn is stopped and they go when it has ended. Outside a turn it is a message as `submit` takes it."""
        _no_key(text)
        if (not self.busy or self.turn is None or self.fresh is not None or text.startswith(("/", "!"))
                or _mcp_kind(text) is not None):
            if text.strip():
                return await self.submit(text)
            if not self.busy and self._coming is None and self.queue:  # held for a limit: the owner sends them now
                self._taking()
                self.limit.heard()
                self.limit.over()
                self._go()
            return True
        agent = self._taking()
        self.limit.heard()
        caps = agent.ready.capabilities  # type: ignore[union-attr]
        if text.strip():
            self.history.add(text)
            self.queue.append(text)
        if not self.queue:
            return True  # nothing to send: the turn goes on
        if not (caps.send_now or caps.steer):
            self._waiting()
            try:
                await agent.orchestrator.interrupt()  # they go when the stopped turn has ended
            except OrchestratorError:
                if text.strip() and self.queue[-1:] == [text]:
                    self.queue.pop()  # the window keeps it, with the refusal
                    self._waiting()
                raise
            return True
        waiting, self.queue = self.queue, []
        self._front.clear()
        for one in waiting:
            try:
                await self._steer(one, now=caps.send_now)
            except OrchestratorError as exc:
                self.tell(GivenBack(one))
                self.tell(CallFailed("send_now", str(exc)))
        self._waiting()
        return True

    def _with_skills(self, agent: Agent, text: str, sent: str) -> tuple[str, list[str]]:
        """`sent` with the skills the owner's `text` names after it, on the agents that do not open one by themselves
        (`skills.with_named`), and their names."""
        if agent.name not in BY_FILES:
            return sent, []
        whole, names = skills.with_named(text, self._cwd(), os.environ, owner=True)
        return sent + whole.removeprefix(text), names

    def _key_hint(self, text: str) -> str:
        return "" if text.lstrip().startswith("/") else self.tools.key_hint(text)

    def _tell_skills(self, names: Sequence[str]) -> None:
        if names:
            self.tell(Notice(SKILLS_GIVEN.format(names=", ".join(names))))

    async def _send(self, text: str, *, shown: bool = True, ended: Sequence[str] = (), fresh: bool = True) -> None:
        """`text` as the next turn: the owner's message, or, with `ended`, abc's line for the lead that those jobs ended
        (shown as a `Notice`, never kept as the owner's words, and nothing of the owner's goes with it)."""
        own = not ended
        agent = self._live()
        carried = images.for_message(self.images, text, agent.ready.capabilities.images)  # type: ignore[union-attr]
        if carried.refused:
            raise OrchestratorError(carried.line or images.NOT_SENT)
        self.busy = True
        self._preparing, self._stopped = True, False
        before = agent.given if agent.given is None else set(agent.given), agent.asked

        def take_back() -> None:  # what was found for the message did not go with it
            if agent.asked == before[1]:
                agent.given = before[0]
            elif agent.given is not None:  # the session began, or was first looked at, for this message
                agent.given = set()

        self._working()  # before anything slow
        carrying = own and agent.carry is not None and not text.lstrip().startswith("/")
        try:
            sent = text
            if carrying:
                sent = await handing.carried(agent, text, self.tell)
            elif own and fresh and self._fresh_due(agent, text):
                sent = await handing.fresh_start(agent, text, self.tell, self._hold_clear)
            elif own:
                sent = await handing.with_earlier(agent, text)
            sent, given = self._with_skills(agent, text, sent) if own else (sent, [])
            sent += self._key_hint(text) if own else ""
            sent, notes = self._with_notes(sent) if own else (sent, 0)
            await handing.lines_before_send(agent, self.tell)
            self._preparing = False
            if self._stopped:
                raise OrchestratorError(NOT_SENT_YET)
            owner = agent.record.owner(text) if agent.record is not None and own else None  # before its turn
            guessed = self.guesser.owner(text) if self.guesser is not None and own else None
            handed = time.time()  # before the send: the agent's first call for it begins after
            try:
                await agent.orchestrator.send(sent, carried.attachments)
                if agent.ready is not None and not sent.lstrip().startswith("/"):
                    agent.handed = (agent.ready.session_id, handed)
            except BaseException:
                if agent.record is not None:
                    agent.record.withdraw(owner)
                if self.guesser is not None:
                    self.guesser.withdraw(guessed)
                raise
        except Busy:
            take_back()
            if self.turn is not None:  # a turn the route started that this side has not seen: it waits behind it
                if own:
                    self.queue.insert(0, text)
                    self._waiting()
                else:
                    self._lead_notes[:0] = ended
                return
            self.busy = False
            self._working()
            raise
        except BaseException:
            take_back()
            self._preparing = False
            self.busy = self.turn is not None
            self._working()
            raise
        del self.notes[:notes]
        if carrying:
            agent.carry = None
        if not own:
            self.tell(Notice(text))
        elif shown:
            self.tell(UserMessage(text))
        self._tell_skills(given)
        if carried.line:
            self.tell(Notice(carried.line))

    async def _steer(self, text: str, *, now: bool = False) -> None:
        agent = self._live()
        carried = images.for_message(self.images, text, agent.ready.capabilities.images)  # type: ignore[union-attr]
        if carried.refused:
            raise OrchestratorError(carried.line or images.NOT_SENT)
        self._steered += 1
        message_id = f"steer-{self._steered}"
        self.steering[message_id] = (self._steered, text)
        self._waiting()
        if agent.record is not None:
            agent.record.steer(message_id, text)  # kept once the agent has it
        if self.guesser is not None:
            self.guesser.steer(message_id, text)
        sent, self._steer_skills[message_id] = self._with_skills(agent, text, text)
        sent += self._key_hint(text)
        sent, notes = self._with_notes(sent)
        self._steer_notes[message_id], self.notes[:notes] = self.notes[:notes], []
        send = agent.orchestrator.send_now if now else agent.orchestrator.steer
        try:
            await send(message_id, sent, carried.attachments)
        except OrchestratorError:
            self.notes[:0] = self._steer_notes.pop(message_id, [])
            self._steer_skills.pop(message_id, None)
            if agent.record is not None:
                agent.record.steer_dropped(message_id)
            if self.guesser is not None:
                self.guesser.steer_dropped(message_id)
            if self.steering.pop(message_id, None) is not None:
                self._waiting()
                raise
            return
        if carried.line:
            self.tell(Notice(carried.line))

    def _fresh_due(self, agent: Agent, text: str) -> bool:
        """Claude Code's session may be started again before this message (`handover.py`): nothing else is waiting, and
        what the window holds does not already rule it out. With the warm rule off, a session that made a model call
        for a message handed to it less than the cache's life ago has gone on from a call that began after that, so
        its cache is not cold: nothing is flushed or read for it. Anything not known here leaves it to the records."""
        ready, called = agent.ready, agent.called
        if (ready is not None and called is not None and called[0] == ready.session_id
                and not agent.options.fresh_start_warm and time.time() - called[1] < handover.CACHE_LIFE_SECONDS):
            return False
        return (ready is not None and agent.trace is not None and agent.record is not None
                and agent.options.fresh_start and ready.orchestrator == handover.ROUTE
                and not text.lstrip().startswith("/") and not (self.queue or self.steering or self.switching)
                and self.mcp.stage is None and not self.tasks.running())

    def _hold_clear(self, clearing: handover.Clearing | None) -> None:
        """The fresh start's `/clear`, held while it is on its way; refused when Esc came while the handover was read,
        so the session is not cleared for a message that is not going."""
        if clearing is not None and self._stopped:
            raise OrchestratorError(NOT_SENT_YET)
        self.fresh = clearing

    def _with_notes(self, sent: str) -> tuple[str, int]:
        """The message with what `!` commands gave before it, and how many of them went in."""
        if not self.notes or sent.lstrip().startswith("/"):
            return sent, 0
        return "\n\n".join([*self.notes, sent]), len(self.notes)

    def _shell(self, command: str) -> None:
        if self.shell is not None:
            raise OrchestratorError(SHELL_RUNNING)
        self._shells += 1
        item = f"shell-{self._shells}"
        self.tell(Activity(StreamEvent("command", text=command, tool="Shell", item_id=item)))
        self.shell = self._spawn(self._run_shell(command, item, self._left))
        self._working()

    async def _run_shell(self, command: str, item: str, left: int) -> None:
        """`!`: the owner's own command, in the session's folder with no agent asked. What it gave is shown at once and
        goes to the agent with the next message, unless the conversation it was typed in (`left`) was left since."""
        def result(output: str, status: str, code: int | None = None) -> None:
            self.tell(Activity(StreamEvent("command_result", text=command, tool="Shell", output=output,
                                           exit_code=code, item_id=item, status=status)))
        try:
            ran = await owner_shell.run_shell(command, self._cwd())
        except asyncio.CancelledError:
            result("Stopped", "stopped")
            raise
        except OSError as exc:  # no shell, or the folder is gone
            result(f"Could not run it: {exc}", "failed")
            return
        finally:
            self.shell = None
            self._working()
        result(ran.output, "failed" if ran.stopped or ran.exit_code != 0 else "completed", ran.exit_code)
        if left == self._left:
            self.notes.append(owner_shell.note(command, ran))

    async def interrupt(self) -> None:
        if self.shell is not None:
            self.shell.cancel()
        elif self._preparing and self.fresh is not None:  # the fresh start's `/clear` is on its way
            self.fresh.stop.set()  # the wait for it ends, its turn is stopped and the message goes (`handing.py`)
        elif self._preparing:  # the agent has nothing to stop yet
            self._stopped = True
        elif self.limit.waiting and not self.busy:
            self.limit.cancel()
        elif self.agent is not None and self.agent.ready is not None and not self.agent.ended:
            await self.agent.orchestrator.interrupt()

    async def answer(self, request_id: str, option_id: str, edited_input: dict[str, Any] | str | None = None,
                     message: str | None = None, answers: Mapping[str, Sequence[str]] | None = None) -> None:
        if (self.limit.answer(request_id, option_id) or self.tools.answered(request_id, option_id, message)
                or self.runs is not None and self.runs.answered(request_id, option_id, message)):
            return
        extra = {"answers": answers} if answers is not None else {}
        if (asked := self._asks.get(request_id)) is not None:  # an edit job's
            await self.jobs.answer(*asked, option_id, edited_input=edited_input, message=message, **extra)
            return
        if ":tool:" in request_id:
            return  # a job's about a tool, over already
        await self._live().orchestrator.answer(request_id, option_id, edited_input=edited_input, message=message,
                                               **extra)

    # --- commands typed with their words ---

    async def _command(self, text: str) -> bool:
        """A command abc runs, or the agent's own: True when it was one. Anything else goes as a message."""
        name, _, rest = text[1:].partition(" ")
        name, arg = name.strip().lower(), rest.strip()
        if name == "jobs" and self.refresher is not None:
            await self._refreshed()
            self.tell(Notice(await asyncio.to_thread(job_commands.jobs, self.refresher, self.settings, arg.lower())))
            return True
        if name in ("update", "install") and self.refresher is not None:
            line, wanted = job_commands.update(self.refresher, self.settings, arg.lower())
            self.update_wanted = self.update_wanted if wanted is None else wanted
            self.tell(Notice(line))
            return True
        if name == "run" and (self.runs is not None and self.runs.going or await asyncio.to_thread(hosts.here, rest, self._cwd())):
            if self.runs is None:
                self.runs = hosts.InWindow(self.jobs, self.state_dir, self.tell, self._task, self._run_ended)
            self.runs.command(rest, self._cwd())
            return True
        if name == "ask":
            await self._ask_several(rest.strip())
            return True
        if name == "rc" and self.remote is not None:
            self.tell(Notice(await self.remote.turn(arg, folder=self._cwd(), working=lambda: self._shown_working)))
            return True
        if name == "fast" and await self._fast(arg.lower()):
            return True
        agent = self._live()
        caps = agent.ready.capabilities  # type: ignore[union-attr]
        if name in ("model", "effort", "mode") and arg:
            await getattr(self, f"set_{name}")(arg)
            return True
        if name == "clear":
            if caps.sessions:
                await self._switch("new_session")  # the rows go once the fresh session is confirmed
            elif self.busy:
                raise OrchestratorError(CLEAR_LATER)
            else:
                self._cleared()
                if caps.slash_passthrough:
                    await self._send(text, shown=False)
            return True
        if name == "resume" and caps.sessions and arg:
            await self.open_session(arg)
            return True
        command = next((c for c in agent.ready.slash_commands if c.name.lower() == name), None)  # type: ignore[union-attr]
        if command is not None and caps.run_command:
            await agent.orchestrator.run_command(command.name, rest)  # as typed (contract rule 12)
            return True
        if command is not None and not caps.slash_passthrough:
            raise OrchestratorError(f"This session cannot run /{name} from here.")
        return False

    async def _fast(self, word: str) -> bool:
        """`/fast` switches the agent's faster tier, `/fast on` and `/fast off` set it; False where the session offers
        none and lists a command of that name, which is its own."""
        agent = self.agent
        ready = agent.ready if agent else None
        if ready is None or agent.ended:  # type: ignore[union-attr]
            if agent is not None and agent.ended:
                raise OrchestratorError(ENDED)
            raise OrchestratorError(FAST_STARTING)
        if ready.capabilities.fast is None and not ready.fast:
            if any(c.name.lower() == "fast" for c in ready.slash_commands):
                return False
            raise OrchestratorError(NO_FAST)
        if word not in ("", "on", "off"):
            raise OrchestratorError(FAST_TAKES)
        if ready.capabilities.fast is None and word == "on":
            raise OrchestratorError(NO_FAST)  # one still on from a model that had it can only be turned off
        await agent.orchestrator.set_fast(not ready.fast if not word else word == "on")  # type: ignore[union-attr]
        return True

    def updates_to_install(self) -> tuple[Any, ...]:
        """What the command line installs once the window has closed."""
        found = self.refresher.outdated if self.refresher is not None else ()
        return tuple(found) if self.settings.updates == "always" else self.update_wanted

    async def _mcp_line(self, text: str, kind: str) -> None:
        agent = self._live()
        refusal = mcp_edit.MCP_TURN if self.busy else MCP_SWITCHING if self.switching is not None else None
        await self.mcp.prepare(agent.orchestrator, agent.ready.capabilities, text, kind, refusal)  # type: ignore[union-attr]

    async def apply_mcp_change(self, change_id: str) -> None:
        await self.mcp.apply(self._live().orchestrator, change_id)

    async def drop_mcp_change(self, change_id: str) -> None:
        self.mcp.drop(change_id)

    # --- the owner's keys (`/private`) ---

    async def keys(self) -> KeysKept:
        return await self._keys(lambda _: "")

    async def keep_keys(self, text: str, name: str = "") -> KeysKept:
        def keep(private: Any) -> str:
            given = private.parsed(text, name)
            short = private.too_short(private.keep(self.state_dir, given))
            return " ".join(filter(None, (f"Kept {', '.join(given)}.", short)))

        return await self._keys(keep)

    async def remove_key(self, name: str) -> KeysKept:
        def remove(private: Any) -> str:
            private.remove(self.state_dir, name)
            return f"{name} is out of abc. At the service it is from, it works until you end it there."

        return await self._keys(remove)

    async def give_key(self, request_id: str, text: str) -> str:
        try:
            return await self.tools.given(request_id, text)
        except AgentError as exc:
            raise OrchestratorError(str(exc)) from exc

    async def _keys(self, change: Callable[[Any], str]) -> KeysKept:
        from agent_bridge.chat.tools import private  # here, as what it needs takes a while to load

        def done() -> KeysKept:
            note = change(private)
            return KeysKept(tuple(private.names(self.state_dir)), note)

        try:
            async with self._keys_lock:  # one after the other, so that the last answer has the last names
                return await asyncio.to_thread(done)
        except private.KeysError as exc:
            raise OrchestratorError(str(exc)) from exc

    # --- the private chat (`/private`) ---

    def _talk(self) -> Any:
        if self._private is None:
            from agent_bridge.chat.private_chat import MODEL
            from agent_bridge.chat.private_chat.server import Server
            from agent_bridge.chat.private_chat.talk import Talk

            self._private = Talk(Server(self.settings.private_model or MODEL), self.starter.cwd, self.state_dir)
        return self._private

    async def private_ready(self) -> str:
        from agent_bridge.chat.private_chat.server import ModelError

        try:
            await self._talk().ready()
        except ModelError as exc:
            raise OrchestratorError(str(exc)) from exc
        return self._talk().server.model

    async def private_say(self, text: str) -> None:
        from agent_bridge.chat.private_chat.server import ModelError

        try:
            self._talk().say(text)
        except ModelError as exc:
            raise OrchestratorError(str(exc)) from exc

    async def private_next(self) -> tuple[dict[str, Any], ...]:
        return tuple(await self._talk().next())

    async def private_answer(self, asked: int, yes: bool) -> None:
        self._talk().answer(asked, yes)

    async def private_stop(self) -> None:
        self._talk().stop()

    async def private_clear(self) -> None:
        self._talk().clear()

    # --- settings of the session ---

    async def _set(self, what: str, flag: str, *args: Any) -> None:
        agent = self._live()
        if not getattr(agent.ready.capabilities, flag):  # type: ignore[union-attr]
            raise OrchestratorError(CANNOT.format(what=what))
        await getattr(agent.orchestrator, f"set_{what}")(*args)

    async def set_model(self, model: str, effort: str | None = None) -> None:
        self._asked.update(("model", "effort") if effort is not None else ("model",))
        await self._set("model", "switch_model", model, effort)

    async def set_effort(self, effort: str) -> None:
        self._asked.add("effort")
        await self._set("effort", "switch_effort", effort)

    async def set_mode(self, mode: str) -> None:
        self._asked.add("mode")
        await self._set("mode", "switch_mode", mode)

    async def read_limits(self) -> None:
        await self._live().orchestrator.read_limits()

    async def read_plans(self) -> None:
        agent = self.agent
        here = agent.name if agent is not None and agent.ready is not None and not agent.ended else None
        if self._showing is not None:
            self._showing.cancel()  # what it still reads may be of the agent in use now
        self._showing = self._spawn(self.plans.show(self.tell, but=here))

    async def counts(self) -> tuple[str, ...]:
        agent = self.agent
        if agent is None or agent.trace is None:
            return tuple(tracing.usage_lines(None, None, (), off=agent.trace_off if agent else None))
        trace = agent.trace
        jobs = [row for one in self.jobs.traces for row in one.pending_rows()]
        return tuple(await asyncio.to_thread(tracing.usage_lines, trace.state_dir, trace.session_id,
                                             trace.pending_rows(), jobs=jobs, fold_first=True,
                                             also=(trace.results_session,)))

    async def save(self, key: Sequence[str], value: str | bool | None) -> dict[str, Any]:
        key = tuple(key)
        try:
            problem = self.settings.save(key, value)
        except ValueError as exc:
            raise OrchestratorError(str(exc)) from exc
        if key == ("guess_nvidia",) and value != "on":
            self.guesser = None  # nothing more goes to NVIDIA from this window
        if problem:
            self.tell(Notice(problem))
        elif key[0] == "agents" and key[2] == "model" and isinstance(value, str):
            effort, offered = self.settings.agent(key[1]).get("effort"), self._efforts_of(key[1], value)
            if effort and offered is not None and effort not in offered:  # the next start is not refused for it
                self.tell(Notice(self.settings.save((*key[:2], "effort"), None)
                                 or STALE_EFFORT.format(effort=effort, model=value)))
        return settings_dict(self.settings)

    def _efforts_of(self, agent: str, model: str) -> tuple[str, ...] | None:
        """The efforts `agent` lists for `model`, as it was last seen; None when it lists no such model."""
        here = self.agent is not None and self.agent.name == agent and self.agent.ready is not None
        caps = self.agent.ready.capabilities if here else None  # type: ignore[union-attr]
        models, efforts = (caps.models, caps.efforts) if caps else (
            (seen := models_seen.seen(self.state_dir, agent))["models"], seen["efforts"])
        return next(((m.efforts or efforts) for m in models if m.id == model), None)

    # --- sessions in this window, and other agents ---

    async def _switch(self, call: str, *args: Any) -> None:
        agent = self._live()
        if self.busy:
            raise OrchestratorError(NO_SWITCH)
        if self.switching is not None or self._coming is not None:
            raise OrchestratorError(SWITCHING)
        self._give_first_back()  # never sent into a session it was not given for
        self.switching = call
        if call == "open_session" and agent.record is not None:
            agent.record.opening(args[0])  # it goes on in that session's work record
        try:
            await getattr(agent.orchestrator, call)(*args)
        except OrchestratorError:
            self.switching = None
            if agent.record is not None:
                agent.record.opening(None)
            raise

    async def list_sessions(self, cursor: str | None = None) -> None:
        if self.picked is not None:
            self.tell(SessionList(tuple(self.picked)))
            return
        await self._live().orchestrator.list_sessions(cursor)

    async def open_session(self, session_id: str | None) -> None:
        if self.picked is not None:  # the pick before the start
            agent, picked = self.agent, self.picked
            if session_id is not None:
                refusal = await agent.orchestrator.refusal_to_reopen(session_id)  # type: ignore[union-attr]
                if refusal:
                    raise OrchestratorError(refusal)
                # a picked session goes on with its own model and effort: the saved ones are for a new session
                own = {key: None for key in ("model", "effort") if agent.saved.pop(key, None) is not None}  # type: ignore[union-attr]
                agent.options = dataclasses.replace(agent.options, resume=session_id, continue_last=False, **own)  # type: ignore[union-attr]
                self.reopenable = True
                if agent.record is not None:  # type: ignore[union-attr]
                    agent.record.opening(session_id)  # type: ignore[union-attr]
                if agent.trace is not None:  # type: ignore[union-attr]
                    agent.trace.resumed = True  # type: ignore[union-attr]
            if self.picked is picked:
                self.picked = None
                await self._run(agent)  # type: ignore[arg-type]
            return
        if session_id is None:
            return  # a new session is the one running
        ready = self._live().ready
        if session_id == ready.session_id:  # type: ignore[union-attr]
            self.tell(Notice(ALREADY_HERE.format(id=session_id)))
            return
        await self._switch("open_session", session_id)

    def _names(self) -> list[str]:
        order = list(TITLES)
        return sorted(self.starter.names, key=lambda n: order.index(n) if n in order else len(order))

    def _no_move(self) -> str:
        agent = self.agent
        if (self.picked is not None or self.switching or self._coming is not None
                or agent is not None and agent.ready is None and not agent.ended):
            return NO_MOVE_STARTING
        if self.busy or self.queue and not self.limit.holds or self.steering:  # held, it goes to the agent moved to
            return NO_MOVE_TURN
        return NO_MOVE_TASKS if self.tasks.running(but=self.jobs.jobs) else ""

    def _refresh_on(self) -> tuple[Callable[[], str], Callable[[], bool]]:
        """What the refresher asks each round: the agent the window is on, and whether updates go in unasked."""
        return lambda: self.agent.name if self.agent else "", lambda: self.settings.updates == "always"

    async def _refreshed(self, wait: float = REFRESH_WAIT) -> bool:
        """The refresher's round of every agent and the scores, which its first round leaves for later, asked the
        first time something needs it, and waited for up to `wait` seconds: True when it was."""
        return self.refresher is not None and await self.refresher.rest(self._say, *self._refresh_on(), wait=wait)

    async def agents(self) -> tuple[AgentColumn, ...]:
        """The picker's columns. Opened before the other agents were asked, it asks them, and waits for them only
        when one has no list kept to show."""
        columns = await self._columns()
        empty = any(not column.models for column in columns if not column.here)
        if await self._refreshed(REFRESH_WAIT if empty else 0.0):
            columns = await self._columns()
        return columns

    async def _columns(self) -> tuple[AgentColumn, ...]:
        agent, why, columns = self.agent, self._no_move(), []
        for name in self._names():
            title = TITLES.get(name, name)
            ready = agent.ready if agent is not None and agent.name == name and not agent.ended else None
            if ready is not None:
                caps = ready.capabilities
                models = caps.models if name not in model_health.PROVIDERS else await asyncio.to_thread(
                    models_seen.by_health, self.state_dir, name, caps.models)  # the record may have moved since
                columns.append(AgentColumn(name, title, models, caps.efforts, ready.model, ready.effort,
                                           plan_words(tuple(self.limits.values())), here=True,
                                           refused="" if caps.switch_model and caps.models else
                                           NO_SWITCH_MODELS if caps.models else NO_MODELS))
            else:
                seen = await asyncio.to_thread(models_seen.seen, self.state_dir, name)
                columns.append(AgentColumn(name, title, seen["models"], seen["efforts"], seen["model"],
                                           seen["effort"], seen["plan"], refused=why))
        return tuple(columns)

    async def move(self, agent: str, model: str | None = None, effort: str | None = None) -> None:
        """Another agent in this window: its session starts behind this one, which ends once the new one is ready.
        The conversation goes with it when it can be carried on."""
        here, title = self.agent, TITLES.get(agent, agent)
        if why := self._no_move():
            raise OrchestratorError(NOT_MOVED.format(title=title, why=why))
        live = here is not None and here.ready is not None and not here.ended
        carry_on = mode = None
        if live:
            ready = here.ready  # type: ignore[union-attr]
            if ready.session_id and self.reopenable and {here.name, agent} <= set(carrying.ROUTES):  # type: ignore[union-attr]
                self.switching = "move"  # until then a message is refused: it is for the agent moved to
                try:
                    if here.record is not None:  # type: ignore[union-attr]
                        await asyncio.to_thread(here.record.writer.flush, handover.JOIN_WAIT_SECONDS)  # type: ignore[union-attr]
                    await asyncio.to_thread(carrying.resolve, self.state_dir, ready.session_id, here.options.cwd,  # type: ignore[union-attr]
                                            agent, record_on=here.options.record, model=model)  # type: ignore[union-attr]
                except carrying.Refused as exc:
                    raise OrchestratorError(NOT_MOVED.format(title=title, why=exc)) from exc
                finally:
                    self.switching = None
                carry_on = ready.session_id
            if ready.mode in models_seen.ASKING and self.settings.agent(agent).get("mode") not in models_seen.ASKING:
                mode = models_seen.ASK_MODE.get(agent)  # the window asked: so does the agent it goes to
        opened = self.starter.open(agent, moved=True, model=model, effort=effort, mode=mode, carry_session=carry_on)
        self._chosen = True
        await self._run(opened, coming=live)

    def reopen(self) -> tuple[str, str] | None:
        """The agent and session for the line printed after abc exits: one with a conversation that can be reopened."""
        agent = self.agent
        ready = agent.ready if agent else None
        if ready is None or not ready.session_id or not ready.capabilities.resume or not self.reopenable:
            return None
        return agent.name, ready.session_id  # type: ignore[union-attr]

    # --- files, images, tasks ---

    async def files(self) -> tuple[str, ...]:
        return tuple(await asyncio.to_thread(owner_shell.files_in, self._cwd()))

    def _takes_images(self) -> None:
        agent = self.agent
        if agent is None or agent.ready is None:
            raise OrchestratorError(images.NOT_READY)
        if not agent.ready.capabilities.images:
            raise OrchestratorError(images.NO_IMAGES)

    async def paste_image(self, draft: str) -> str | None:
        self._takes_images()
        try:
            image = await asyncio.to_thread(self.clipboard_reader)
            if image is not None and image.data is None:  # a copied image file
                path = image.path or ""
                if (image := await asyncio.to_thread(images.read_file, path)) is None:
                    raise images.ImageError(images.GONE.format(path=path))
            elif image is not None:
                images.check(image.data, images.FROM_CLIPBOARD)  # type: ignore[arg-type]
        except (clipboard.ClipboardError, images.ImageError) as exc:
            raise OrchestratorError(str(exc)) from exc
        return None if image is None else self._hold(image, draft)

    async def attach_image(self, path: str, draft: str) -> str | None:
        named = images.pasted_path(path)
        if named is None:
            return None
        try:
            image = await asyncio.to_thread(images.read_file, named)
        except images.ImageError as exc:
            raise OrchestratorError(str(exc)) from exc
        if image is None:
            return None
        self._takes_images()
        return self._hold(image, draft)

    def _hold(self, image: ImageAttachment, draft: str) -> str:
        waiting = [draft, *self.queue, *(text for _, text in self.steering.values()), self.first or ""]
        number = self.images.add(image, waiting)
        if number is None:
            raise OrchestratorError(images.NO_ROOM)
        return images.mark(number)

    async def open_task(self, task_id: str) -> None:
        self.tasks.open(task_id)

    async def close_task(self, task_id: str) -> None:
        self.tasks.close(task_id)

    async def stop_task(self, task_id: str) -> None:
        if task_id in self.jobs.jobs:
            await self.jobs.stop(task_id)
            return
        if task_id.startswith(hosts.ROW) and self.runs is not None:
            self.runs.stop()
            return
        if task_id.startswith(ASK_ROW):
            self.tools.stop_asking(task_id)
            return
        await self._live().orchestrator.stop_task(task_id)

    async def tell_task(self, task_id: str, text: str) -> None:
        _no_key(text)
        self.history.add(text)
        line, went = await self.jobs.tell(task_id, text)
        if not went:
            self.tell(Notice(line))

    # --- abc's own sub-agents ---

    def _job_event(self, event: Any) -> None:
        if isinstance(event, Notice):
            self.tell(event)
        elif event.task_id in self.jobs.jobs:  # not one of a conversation left, being stopped: its row is gone
            self._task(event)
            self._file_job(event)

    def _lead_session(self) -> str | None:
        return self.agent.ready.session_id if self.agent is not None and self.agent.ready is not None else None

    def _file_job(self, event: Any) -> None:
        """A job's work in the lead's work record, as a sub-agent's: its steps and answer, and its row told as a bridge
        job's, by the marker its processes carry (`routes.parent_job`), so that its shell's `abc recall` reads the
        lead's conversation."""
        if isinstance(event, TaskActivity) and not isinstance(event.event, StreamEvent):
            return  # the brief and the user's messages to the job are not its work
        if isinstance(event, TaskUpdated):
            job = self.jobs.jobs[event.task_id]
            event = dataclasses.replace(event, kind="bridge", job_id=parent_job(self.jobs.job_key(job)),
                                        backend=job.chosen.route, model=job.chosen.model)
        if self.agent is not None and self.agent.record is not None:
            self.agent.record.event(event)
        self._guess_from(event)

    def _task(self, event: Any) -> None:
        """A task's event, the lead's or a job's, as the window is told it."""
        if isinstance(event, TaskUpdated):
            self.tell(self.tasks.update(event))
        elif isinstance(event, TaskActivity) and isinstance(event.event, StreamEvent):
            self.tell(TaskActivity(event.task_id, self.tasks.worded(event.event, event.task_id)))
        else:
            self.tell(event)

    def _job_asks(self, job_id: str, event: ApprovalRequested | ApprovalClosed) -> None:
        """What an edit job asks, as the window's approval: named for the job, its id the job's and its own."""
        request_id = f"{job_id}:{event.request_id}"
        if isinstance(event, ApprovalClosed):
            if self._asks.pop(request_id, None) is not None:  # else its conversation was left, and the window told
                self.tell(dataclasses.replace(event, request_id=request_id))
            return
        self._asks[request_id] = (job_id, event.request_id)
        name = self.jobs.jobs[job_id].name
        self.tell(dataclasses.replace(event, request_id=request_id, task_id=job_id,
                                      heading=f"{name} ({job_id}): {event.heading or event.title}"))

    def _run_ended(self, line: str) -> None:
        self.notes.append(f"[Not a message to you: the owner had abc go through the stages in {hosts.MAP}. {line}]")  # goes with their next message

    async def _ask_several(self, text: str) -> None:
        """`/ask QUESTION @FILE...`: a word that begins with @ and names a file goes with the question as that file."""
        if not text:
            raise OrchestratorError(ASK_HOW)
        cwd = self._cwd()
        named = [quoted or bare.rstrip(".,;:?!)") for quoted, bare in re.findall(r'(?<!\S)@(?:"([^"]+)"|(\S+))', text)]
        files = await asyncio.to_thread(lambda: [name for name in named if os.path.isfile(os.path.join(cwd, name))])
        try:
            await self.tools.ask_for_owner(text, files, cwd, self._asked_several)
        except AgentError as exc:
            raise OrchestratorError(str(exc)) from exc

    def _asked_several(self, poll: Poll) -> None:
        if poll.failed:
            self.tell(Notice(poll.text))
            return
        self.tell(Notice("Your agent gets these answers with your next message."))
        self.notes.append(f"The owner asked several other models this: {poll.asked.text}\n\n{self.tools.answers(poll)}")

    def _job_ended(self, job: Job) -> None:
        self._runs_ended.append(job.id)
        if self._telling is None:
            self._telling = asyncio.get_running_loop().call_later(TOLD_GATHER, self._tell_lead)

    def _tell_lead(self) -> None:
        """The jobs whose runs ended, in one line for the lead, unless it is reading them already."""
        self._telling = None
        if not self._untold():
            return
        agent = self.agent
        if (agent is None or agent.ready is None or agent.ended or self.switching is not None or self.fresh is not None
                or self._coming is not None or self.limit.holds):
            return  # it goes once the lead can take it (`_next`, or the agent moved to once it is ready)
        if not self.busy:
            self._go()
        elif (self.turn is not None and not self._preparing and agent.ready.capabilities.steer
                and agent.ready.orchestrator != handover.ROUTE):  # Claude Code is told a steered message is the user's
            self._spawn(self._steer_note(agent))

    def _untold(self) -> list[Job]:
        """The jobs whose line waits, as things stand now: one the lead has read since, or is reading, needs none, and
        one at work again is told when that run ends. Those still being gathered are among them, so none is told twice."""
        self._lead_notes += self._runs_ended
        self._runs_ended.clear()
        jobs = [job for i in dict.fromkeys(self._lead_notes) if (job := self.jobs.jobs.get(i)) is not None
                and not job.run_open and not job.lead_has_it()]
        self._lead_notes = [job.id for job in jobs]
        return jobs

    async def _steer_note(self, agent: Agent) -> None:
        jobs = self._untold()
        self._lead_notes.clear()
        if not jobs:
            return
        self._steered += 1
        message_id, text = f"note-{self._steered}", job_replies.ended(jobs)
        self._note_steers[message_id] = (text, [job.id for job in jobs])
        try:
            await agent.orchestrator.steer(message_id, text)
        except OrchestratorError:
            if (note := self._note_steers.pop(message_id, None)) is not None:
                self._lead_notes[:0] = note[1]  # they go when the turn ends, or now when it has
                if not self.busy:
                    self._go()

    def _forget_jobs(self) -> None:
        """The conversation is left: its jobs are stopped, a run's with it, and their rows and what waited to be told of them go."""
        if self.runs is not None:
            self.runs.stop()
        for task_id in self.jobs.jobs:
            self.tasks.known.pop(task_id, None)
        self._runs_ended.clear()
        self._lead_notes.clear()
        for request_id in self._asks:
            self.tell(ApprovalClosed(request_id, "cancelled"))
        self._asks.clear()
        self.tools.left()
        self._spawn(self.jobs.forget())

    # --- the end ---

    async def close(self) -> None:
        """Nothing left running: every task of this side and every job, then each agent's session and its records'
        last rows."""
        if self._telling is not None:
            self._telling.cancel()
        if self.runs is not None and (run := self.runs.stop()) is not None:
            await asyncio.gather(run, return_exceptions=True)
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)  # a shell's own clean-up, and a refused call's line
        away = [self.remote.close()] if self.remote is not None else []
        if self._private is not None:
            away.append(self._private.close())
        faults = await asyncio.gather(self.jobs.close(), self.tools.close(), *away, *self._closing, *(self._finish(a) for a in self._agents),
                                      return_exceptions=True)
        self.images.clear()
        for fault in faults:
            if isinstance(fault, BaseException):
                raise fault  # once every one was closed

    @staticmethod
    async def _finish(agent: Agent) -> None:
        try:
            await asyncio.wait_for(agent.orchestrator.close(), CLOSE_SECONDS)
        except TimeoutError:
            pass  # leaving anyway: the route ends its process at its own close
        for record in (agent.trace, agent.record):
            if record is not None:
                try:
                    await asyncio.wait_for(record.finish(), FINISH_SECONDS)
                except TimeoutError:
                    pass

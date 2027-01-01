"""One job of a window: what was asked, where it stands, and the one line of the step it is on."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from agent_bridge.chat.agents import routes
from agent_bridge.chat.agents.choose import Chosen
from agent_bridge.chat.agents.reads import ReadRecord
from agent_bridge.chat.agents.scope import Scope
from agent_bridge.chat.contract import ApprovalRequested, OrchestratorError, SessionReady
from agent_bridge.stream_events import StreamEvent

if TYPE_CHECKING:
    from agent_bridge.chat.agents.copies import Copy

DETAIL_MOST = 100
ROUTE_NAMES = {"claude": "Claude Code", "codex": "Codex", "agy": "agy", "nvidia": "NVIDIA", "openrouter": "OpenRouter"}
QUEUED, STARTING, RUNNING, WAITING, ENDED = "queued", "starting", "running", "waiting for an answer", "ended"


class AgentError(OrchestratorError):
    """A request abc refuses or cannot carry out. The message is fit to show; `code` is the command's exit code."""

    def __init__(self, message: str, code: int = 1) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class StartRequest:
    kind: str
    size: str
    name: str
    brief: str
    files: tuple[str, ...] = ()
    mode: str = routes.READ
    model: str | None = None
    why: str = ""  # the lead's reason, when the model is its own choice
    whole: bool = False
    cwd: str = ""
    worktree: bool = False


@dataclass(eq=False)
class Job:
    id: str
    name: str
    kind: str
    size: str
    mode: str
    brief: str
    cwd: str
    scope: Scope
    chosen: Chosen
    reads: ReadRecord
    lead_session: str | None = None  # the session it was started from: what it uses is counted under it
    created: float = field(default_factory=time.monotonic)
    state: str = QUEUED
    outcome: str | None = None  # how the last run ended: finished, failed, stopped
    error: str | None = None
    ended_at: float | None = None
    run: int = 1
    run_open: bool = True  # the first TaskUpdated opens the first run
    detail: str = ""
    run_tokens: dict[str, int] = field(default_factory=dict)
    past_tokens: dict[str, int] = field(default_factory=dict)
    answer: str | None = None
    answer_path: str | None = None
    orchestrator: Any = None
    pump: asyncio.Task[None] | None = None
    ready: SessionReady | None = None
    session_id: str | None = None
    can_resume: bool = False
    turn_open: bool = False
    session_over: bool = False
    stopping: bool = False
    rested: bool = False  # its session was closed while idle (`AgentManager._rest`)
    reopen: bool = False  # its session is being reopened by resume
    idle_timer: asyncio.TimerHandle | None = None
    next_messages: list[str] = field(default_factory=list)
    approvals: dict[str, ApprovalRequested] = field(default_factory=dict)
    asker: Any = None  # as the user of the owner's MCP servers (`tools.calls.Asker`)
    texts: dict[str, str] = field(default_factory=dict)  # the run's messages since its last step, by item
    last_text: str = ""
    piece: str | None = None  # the key of a run of pieces with no item id (contract rule 4)
    pieces: int = 0
    refused: list[str] = field(default_factory=list)
    steering: dict[str, str] = field(default_factory=dict)  # message id -> text, waiting for its outcome
    steer_outcome: dict[str, str] = field(default_factory=dict)
    messages: int = 0
    reading: int = 0  # `read --wait` calls waiting on it now
    read_run: int = 0  # the last run whose end a `read` gave
    tried: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    changed: asyncio.Event = field(default_factory=asyncio.Event)
    copy: Copy | None = None

    def seconds(self) -> float:
        return (self.ended_at if self.state == ENDED and self.ended_at is not None else time.monotonic()) - self.created

    def tokens(self) -> dict[str, int]:
        out = dict(self.past_tokens)
        for key, value in self.run_tokens.items():
            out[key] = out.get(key, 0) + value
        return out

    def route_name(self) -> str:
        return ROUTE_NAMES.get(self.chosen.route, self.chosen.route)

    def takes_messages(self) -> bool:
        return not self.session_over or (self.rested and self.can_resume and self.session_id is not None)

    def lead_has_it(self) -> bool:
        """The lead is reading this run's end already, or has read it."""
        return self.reading > 0 or (self.state == ENDED and self.read_run == self.run)

    def idle(self) -> bool:
        """Its run ended and its session is open with nothing to do."""
        return (self.state == ENDED and self.ready is not None and not self.session_over and not self.turn_open
                and not self.next_messages and not self.stopping and not self.rested)


def one_line(text: str, most: int = DETAIL_MOST) -> str:
    line = " ".join(text.split())
    return line if len(line) <= most else line[: most - 1] + "…"


def step_line(event: StreamEvent) -> str | None:
    """The one line of the step a job is on, or None for a step that changes nothing of it."""
    kind = event.kind
    if kind == "tool_call":
        given = event.input if isinstance(event.input, dict) else {}
        target = event.path or next((str(given[k]) for k in ("file_path", "path", "pattern", "command", "query",
                                                               "AbsolutePath", "CommandLine") if given.get(k)), "")
        return one_line(f"{event.tool or 'tool'} {target}".strip())
    if kind == "command" and (event.text or isinstance(event.input, str)):
        return one_line(f"$ {event.text or event.input}")
    if kind == "file_edit" and event.path:
        return one_line(f"edit {event.path}")
    if kind in ("thinking", "thinking_delta"):
        return "thinking"
    if kind in ("message", "message_delta"):
        return "writing"
    return None

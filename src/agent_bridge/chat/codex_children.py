"""Codex's own sub-agents on the Codex and NVIDIA routes: the child threads Codex starts by itself inside a turn.

`CodexOrchestrator` owns one `Children` per session. It gives it the `subAgentActivity` and `collabAgentToolCall`
items of the session's own thread and every line of a thread that is neither the session's nor one the window has
left, and it sends what comes back. What Codex 0.172.0 was seen to do is in the "Sub-agents" part of `codex.py`'s
docstring, in the Codex section of `docs/internals.md` and, for the NVIDIA route, in `nvidia.py`'s docstring; what
is built here:

- A sub-agent is known by its thread id, which is also its task id. The main thread's `subAgentActivity` item
  (`started`, or `interacted` for one not known yet) makes it known: one `TaskUpdated` with `activity` set, the
  label (the last part of `agentPath`), the model, `kind` `agent` and `backend` `codex`. A thread whose lines come
  before any item names it is held, a few lines at most, and read once one does; one no item ever names is never
  shown. A thread already known is not made known again, whichever item names it. When a `subAgentActivity` names
  one a `spawnAgent` made known, its path, label and model replace those of the `spawnAgent` and it is no longer
  `collab` (its nickname is asked for then).
- `abc_turn`, given with each item, is the abc turn that holds the item's Codex turn (`codex.py`), which may have
  ended: a sub-agent made known or given work by a turn that was stopped (`stop_turn`) is stopped at once, or, when
  its run has not started yet, as it starts (`Child.held_stop`).
- A reopened session's saved turns are read for the sub-agents they started (`remember`, `Saved`): one of them
  that a `sendInput` names is made known at its `item/completed`, with its saved label and model, its row
  `started`, and waits for its run as one given work does (below). From the input's `item/started` a switch of
  session waits, with no row yet, within the bound (`_hold_saved_input`); its `item/completed` lets that go. A
  `subAgentActivity` makes one known with its own metadata, and the saved model where its own is null (an
  `interacted` names none); one of kind `interacted` makes it known waiting for its run in the same way.
- An `interacted` gives a known sub-agent work: the abc turn of the item becomes its owner, and its own
  `turn/started` opens the run. A `started` that comes again after its run ended opens none.
- The older collaboration items are read too: Codex names its sub-agents with them on the NVIDIA route
  (`nvidia.py`), and never with `subAgentActivity` there. A `collabAgentToolCall` of `spawnAgent` whose
  `item/completed` has a thread in `receiverThreadIds` makes it known as a `started` does, the label the first
  line of its task (`prompt`, `task_label`) and the model the item's. Its `item/started` names no thread yet: from
  it to its `item/completed`, keyed by the abc turn and the item id, a switch of session waits (`waiting()`), so
  a spawn that Stop leaves unconfirmed is still read in this session and its sub-agent stopped. A `sendInput`
  naming a known thread is what an `interacted` is: the abc turn that gave the work becomes the sub-agent's, and
  its next `turn/started` opens a new run; until then it is `waiting`, and a stop asked meanwhile is held for that
  run. A `sendInput` naming a thread abc neither knows nor remembers makes nothing known; a `wait` and any other
  tool do nothing. Each item's two lines are read once. A `spawnAgent` or `sendInput` whose `item/completed` has
  the status `failed` makes nothing known and gives no work (written by hand: no recording has one): a failed
  `spawnAgent` names no thread (`spawn_threads`, which the step line, live and in a history, and the saved
  sub-agents read too). `on_tool_call` returns every thread it acted on.
- Each input (a `sendInput` or an `interacted`) is kept per item until its `item/completed` (`Child.given`): the
  owner it set is provisional until then. Each keeps the owner and held stop it replaced; one that fails puts
  them back when no later input has replaced them since, and else hands them to the next input, so a failed
  input never leaves a turn it did not work for as the owner Stop acts on. A running sub-agent whose owner is a
  stopped turn but which an open input could yet hand back to a turn that was not stopped (`_owners`) is not
  stopped until that input ends (`Child.stop_deferred`): settled, it is stopped then; failed, nothing is sent,
  since `turn/interrupt` cannot be taken back. An `interacted` never fails: its owner stands from its first line.
  Each input given while no run is open is kept until the run starts (`Child.pending`, one entry per item), and a
  switch waits while any is: one that fails takes away only its own.
  Such a sub-agent carries `Child.collab`, and only these differ for it: its nickname is asked for at its first
  `turn/started`, a message with `phase` null counts as its run's answer as a `final_answer` does
  (`Child.null_answers`, which stays when a `subAgentActivity` later names it: NVIDIA's model still writes its
  answer that way), it is `the sub-agent "{label}"` in the stop lines until its nickname is known, and the main
  agent is told of a stop with its thread id (`codex.py`).
- Each run of it is one turn of its thread: its `turn/started` opens a run (a sub-agent that had ended runs again,
  as does one the main agent `interacted` with) and its `turn/completed` ends it, `finished`, `stopped` or `failed`.
  Its items and their pieces become `TaskActivity` events in the shapes `item_events` gives the session's own,
  never `Activity`. The row's `detail` follows the command it runs and the message it writes. A run that completes
  with a message of phase `final_answer` (or, for a `collab` one, of phase null) has the last such text sent as
  one `TaskAnswer` before its end. Lines that come for a run that has ended are dropped, and so are the late lines
  of a command a run left open, whichever run is open.
- Its usage, status and servers are not read: they never move the conversation's context meter.
- Its nickname exists only in `thread/read` (`thread.agentNickname`). It is asked for once, as soon as the item
  makes the sub-agent known: Codex gives it then, before the sub-agent's turn has started (read by hand; `child`
  holds the call and a reply cut from that later capture). For a `collab` one it is asked for at its first
  `turn/started` instead: on NVIDIA Codex refused it at the `spawnAgent` item and gave it at that point.
  When the reply comes the row gets the name with one `TaskUpdated` in the state it is in then; a `TaskAnswer`
  sent after the reply carries the name, one sent before it the label alone (the screen then names it on that
  answer too, by its task id), and `Child.title` (the stop lines) uses the name once known. A failed or missing
  reply changes nothing else and is not asked again.
- Stop (`stop_turn`): each sub-agent the stopped turn started or last gave work to that still runs is sent
  `turn/interrupt` with its own thread and turn ids (held until its turn id is known). At the end of its run,
  `thread/backgroundTerminals/list` of its thread, and `terminate` of each listed terminal whose item is one of the
  commands the run left open. `stop(task_id)` (x on its row) does the same for one sub-agent, then, when its run
  ended `stopped`, calls `tell`, so the adapter can tell the main agent; one that ended by itself first is told
  nothing about. x on a sub-agent given work whose run has not started is held for that run, as Stop's is. The
  abc turn open when x was pressed is kept with that stop (`Child.tell_turn`, taken at the run's end): the adapter
  tells only that turn, even when the sub-agent is given work and stopped again before the first stop's commands
  are dealt with. A failure is one `CallFailed` (`interrupt` or `stop_task`).
- What holds a switch of session back is counted in `codex_holds.Holds`: each stopped run's command calls until
  all are answered (`cleaning()`, per run), each sub-agent given work whose run has not started (one wait per
  sub-agent, while any of its inputs waits), each `spawnAgent` not yet confirmed and each input to a saved
  sub-agent whose item has not ended (`waiting()`, which holds a stop asked meanwhile). Both are waits for Codex,
  each bounded: past the bound the cleanup says in one `CallFailed` that the commands may still be running
  (`CLEANUP_LATE`) and then tells as if answered, and the waiting work says in one `Notice` per sub-agent that
  /clear and /resume no longer wait for it (`WORK_NOT_STARTED`). A reply that comes later is still read while the
  window is in the session: a run that starts is read and stopped as asked, and a list of a stopped run's commands
  still ends those of them that are open, with no further line. A run itself (`running()`) is work, not a wait,
  and has no bound.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from agent_bridge.chat.codex_holds import CLEANUP, DEFERRED, SECONDS, STARTING, WAITING, Holds
from agent_bridge.chat.contract import ChatEvent, Notice, OrchestratorError, TaskActivity, TaskAnswer, TaskUpdated
from agent_bridge.chat.rpc import Reply, RpcClosed
from agent_bridge.stream_events import StreamEvent, unwrap_shell_command

KIND = "agent"  # TaskUpdated.kind: one of the agent's own sub-agents
BACKEND = "codex"
PENDING_THREADS = 8  # at most this many threads no item has named yet are held, the oldest dropped first
PENDING_LINES = 200  # and at most this many lines of each
DETAIL_CHARS = 120
LABEL_CHARS = 60  # a `collab` sub-agent's label: the first line of its task, at most this long
STOPPED = {"interrupted": "stopped", "completed": "finished", "failed": "failed"}
# Past the bound (`codex_holds.py`): a stopped run's command calls with no reply, and work given that never started.
CLEANUP_LATE = ("Codex did not confirm that the commands {title} left running were ended, so they may still be "
                "running.")
WORK_NOT_STARTED = "{title} has not started the work it was given, so /clear and /resume no longer wait for it."
# The row's end, as its detail, when a wait for Codex passes its bound: a run an item opened whose own `turn/started`
# never came, and work given to a sub-agent whose row shows it waiting (a reopened session's) that never started.
RUN_NOT_STARTED = "Codex did not start its run in time"
WORK_NOT_TAKEN = "it did not start the work it was given in time"
STOP_UNDECIDED = ("{title} is not stopped: Codex did not say in time whether the turn you stopped gave it its work. "
                  "Press x on its row to stop it.")

Emit = Callable[[ChatEvent], None]
Failed = Callable[[str, str], None]  # (call, message): one CallFailed
Write = Callable[[str, dict[str, Any], Callable[[Reply], None]], None]  # writes a request; raises RpcClosed


def label_of(path: Any) -> str:
    """The task label of a sub-agent: the last part of its `agentPath` ("/root/alpha" is "alpha")."""
    text = path if isinstance(path, str) else ""
    parts = [part for part in text.split("/") if part]
    return parts[-1] if parts else (text or "sub-agent")


def spawn_threads(item: dict[str, Any]) -> tuple[str, list[str]] | None:
    """The threads an item says were started, with the item's shape: `native` for a `subAgentActivity` of kind
    `started`, `collab` for a `collabAgentToolCall` of `spawnAgent`. None for any other item. A `spawnAgent` whose
    status is `failed` started none, whatever its `receiverThreadIds` say. The one test of a started sub-agent: the
    live rows, the step line live and in a history (`codex.item_events`) and the saved sub-agents all read it."""
    if item.get("type") == "subAgentActivity" and item.get("kind") == "started":
        thread = _str(item.get("agentThreadId"))
        return "native", [thread] if thread else []
    if item.get("type") == "collabAgentToolCall" and item.get("tool") == "spawnAgent":
        if item.get("status") == "failed":
            return "collab", []
        receivers = item.get("receiverThreadIds")
        return "collab", [t for t in receivers if isinstance(t, str) and t] if isinstance(receivers, list) else []
    return None


def spawn_line_shown(shown: dict[str, str], item: dict[str, Any]) -> bool:
    """Whether the step line of an item that started a sub-agent is shown, live and in a history alike: not when
    every thread it names had its line already from an item of the other shape (a `spawnAgent` and a
    `subAgentActivity` for one sub-agent), so the first line stands. Two items of one shape are left as they are.
    `shown` keeps each thread's shape across calls."""
    named = spawn_threads(item)
    if named is None or not named[1]:
        return True
    shape, threads = named
    if all(shown.get(thread, shape) != shape for thread in threads):
        return False
    for thread in threads:
        shown.setdefault(thread, shape)
    return True


def task_label(prompt: Any) -> str:
    """The task label of a sub-agent a `spawnAgent` started: the first non-empty line of its task, cut to
    `LABEL_CHARS` characters with "…"."""
    text = prompt if isinstance(prompt, str) else ""
    line = next((part.strip() for part in text.splitlines() if part.strip()), "")
    if not line:
        return "sub-agent"
    return line if len(line) <= LABEL_CHARS else line[: LABEL_CHARS - 1] + "…"


@dataclass
class Given:
    """One input given to a sub-agent (a `sendInput` or an `interacted`) whose item has not ended: its key in
    `Children._items`, and the owner and held stop it replaced, put back if it fails while it is the latest."""

    key: str
    before: tuple[str | None, str | None]  # (`Child.abc_turn`, `Child.held_stop`) before it; x's stop is apart
    turn: str | None = None  # the abc turn it gave work from: the owner it set
    settled: bool = False  # its item ended and did not fail


@dataclass
class Child:
    """One sub-agent of the session."""

    thread_id: str
    path: str  # its `agentPath`, as the main agent names it
    label: str
    model: str | None = None
    nickname: str | None = None
    abc_turn: str | None = None  # the abc turn that started it or last gave it work
    codex_turn: str | None = None  # its running turn's id, once known
    running: bool = False
    state: str = "started"  # the state last sent
    answer: str | None = None  # the run's last `final_answer` message
    detail: str | None = None  # the activity line last sent
    commands: dict[str, str] = field(default_factory=dict)  # the run's open command items: id to command line
    outlived: set[str] = field(default_factory=set)  # command items a run left open: their late lines are dropped
    stopping: str | None = None  # "interrupt" (Stop) or "stop_task" (x on its row): a stop asked for this run
    interrupt_sent: bool = False
    nickname_asked: bool = False
    collab: bool = False  # made known by a `collabAgentToolCall`, not a `subAgentActivity` (see the module docstring)
    null_answers: bool = False  # a message with phase null is its run's answer: made known by a `collabAgentToolCall`
    pending: set[str] = field(default_factory=set)  # inputs given while no run was open, whose run has not started
    given: list[Given] = field(default_factory=list)  # inputs whose item has not ended, oldest first
    held_stop: str | None = None  # Stop of the turn that gave it work, asked while it waited: its next run is stopped
    held_x: bool = False  # x on its row while it waited: its next run is stopped as it starts, whatever input fails
    # A stop asked for a run whose `turn/started` never came within the bound (`_no_turn_id`): (run, call). Kept for
    # that run alone, apart from any input's rollback: taken if it starts late, dropped once new work is given.
    late_stop: tuple[int, str] | None = None
    tell_turn: str | None = None  # the abc turn open when x was pressed on its row in this run: the one told
    runs: int = 0  # how many runs it has had: a stopped run's cleanup is counted by it
    stop_deferred: bool = False  # a stop of its run waits for an input's item to end (`_stop_if_turn_stopped`)

    @property
    def waiting(self) -> bool:
        """Work was given to it while no run was open, and that run has not started yet."""
        return bool(self.pending)

    @property
    def title(self) -> str:
        if self.nickname:
            return f"{self.nickname} ({self.label})"
        return f'the sub-agent "{self.label}"' if self.collab else f"the sub-agent {self.label}"


@dataclass(frozen=True)
class Saved:
    """A sub-agent a saved turn of a reopened session started, as the history page names it: what its row gets if
    the main agent gives it work again (see the module docstring)."""

    path: str
    label: str
    model: str | None
    collab: bool
    null_answers: bool = False  # a `spawnAgent` named it too: its message with phase null is its answer


class Children:
    """The sub-agents of one Codex session. `tell(child, turn)` is called once a sub-agent stopped with `stop` has
    ended and its commands have been dealt with, `turn` the abc turn open when that stop was asked for. `seconds`
    bounds each wait for Codex that holds a switch of session back (`codex_holds.py`)."""

    def __init__(self, emit: Emit, failed: Failed, write: Write, tell: Callable[[Child, str | None], None],
                 seconds: float = SECONDS) -> None:
        self._emit = emit
        self._failed = failed
        self._write = write
        self._tell = tell
        self._holds = Holds(seconds)
        self.children: dict[str, Child] = {}
        self._pending: dict[str, list[tuple[str, dict[str, Any]]]] = {}
        self._items: set[str] = set()  # the main thread's items already read (two lines each)
        self._stopped_turns: set[str] = set()  # the abc turns Stop ended: work they give later is stopped too
        self._saved: dict[str, Saved] = {}  # the sub-agents a reopened session's history page names
        self._shut = False

    def running(self) -> int:
        """The sub-agents that run: they hold a switch of session back until they end or are stopped."""
        return sum(1 for child in self.children.values() if child.running)

    def cleaning(self) -> int:
        """The stopped runs whose commands are still being listed or ended, within the bound: a switch would drop
        the replies, and the commands would run on."""
        return self._holds.count(CLEANUP)

    def waiting(self) -> int:
        """The sub-agents given work whose run has not started, within the bound: a switch would drop the stop held
        for that run, and the run would go unseen."""
        return self._holds.count(WAITING)

    def remember(self, saved: dict[str, Saved]) -> None:
        """The sub-agents a reopened session's history page names (`codex_history.saved_sub_agents`). One of them
        given work again gets its row then, as one just started would."""
        self._saved.update(saved)

    def threads(self) -> set[str]:
        return set(self.children)

    def shut(self) -> None:
        """Nothing more is read or sent: the session ended or the window left it. Rows are left as they are."""
        self._shut = True
        self._pending.clear()
        self._holds.clear()

    # --- what Codex sends -------------------------------------------------------------------------

    def on_main_item(self, method: str, item: dict[str, Any], abc_turn: str | None) -> str | None:
        """A `subAgentActivity` item of the session's own thread. Returns the thread it names, if any."""
        thread = _str(item.get("agentThreadId"))
        if self._shut or not thread:
            return thread
        kind = item.get("kind")
        # The item's two lines are read once. Its id alone is not enough to know it by: an id seen in one turn may
        # come again in another (the recordings' ids are numbered per process).
        key = f"{item.get('id')}|{kind}|{thread}"
        if key in self._items:
            known = self.children.get(thread)
            if known is not None and method == "item/completed":
                self._settle(known, key)  # an `interacted` never fails: the owner it set stands
            return thread  # the item's other line
        self._items.add(key)
        if kind not in ("started", "interacted"):
            return thread  # `completed`: the end comes with the sub-agent's own `turn/completed`
        child = self.children.get(thread)
        if child is None:
            path = _str(item.get("agentPath")) or ""
            saved = self._saved.pop(thread, None)  # one of a reopened session's saved turns: its model if none given
            child = Child(thread, path or (saved.path if saved else ""),
                          label_of(path) if path or saved is None else saved.label,
                          model=_str(item.get("model")) or (saved.model if saved else None),
                          null_answers=(saved.collab or saved.null_answers) if saved else False)
            self.children[thread] = child
            child.abc_turn = abc_turn
            if kind == "interacted":
                self._update(child, "started")  # given work: its row now, its run once its own turn starts
                self._wait(child, key)
            else:
                self._run(child, "started")
            self._ask_nickname(child)  # at once: Codex has given it one by the time the item names it
            self._stop_if_turn_stopped(child)
            for line in self._pending.pop(thread, []):
                self._line(child, *line)
            return thread
        native = child.collab and bool(_str(item.get("agentPath")))
        if native:
            # A `spawnAgent` made it known and now a `subAgentActivity` names it: the native item's metadata wins
            # (its path, the label and model from it), and it is read as one named that way from here.
            child.collab = False
            child.path = _str(item.get("agentPath")) or ""
            child.label = label_of(child.path)
            child.model = _str(item.get("model")) or child.model
        if kind == "started":
            # Named as started again: no new work (a late copy after its run ended opens no run).
            if native and child.running:
                self._update(child, "progress")
        else:
            self._give(child, key, abc_turn)  # its run opens at its own `turn/started`
            self._settle(child, key)  # an `interacted` never fails: the owner it set stands from its first line
            if native:
                self._update(child, "progress" if child.running else child.state)
        if native:
            self._ask_nickname(child)
        self._stop_if_turn_stopped(child)
        return thread

    def on_tool_call(self, method: str, item: dict[str, Any], abc_turn: str | None) -> list[str]:
        """A `collabAgentToolCall` item of the session's own thread. Returns every thread it acted on."""
        tool = item.get("tool")
        if self._shut or tool not in ("spawnAgent", "sendInput"):
            return []  # `wait`, and any other tool: the rows show what runs
        if tool == "spawnAgent":
            self._spawn_item(method, item, abc_turn)
            named = spawn_threads(item)
            threads = named[1] if named is not None else []  # none for a failed one: no sub-agent was started
        else:
            receivers = item.get("receiverThreadIds")
            threads = [t for t in receivers if isinstance(t, str) and t] if isinstance(receivers, list) else []
        failed = method == "item/completed" and item.get("status") == "failed"
        acted: list[str] = []
        for thread in threads:
            key = f"{item.get('id')}|{tool}|{thread}"
            seen = key in self._items  # the item's other line
            child = self.children.get(thread)
            if tool == "sendInput" and method == "item/completed":
                self._holds.release(WAITING, ("saved", key))  # a saved sub-agent's input, held from its first line
            if tool == "spawnAgent":
                if seen or method != "item/completed":
                    continue
                self._items.add(key)
                acted.append(thread)
                model = _str(item.get("model")) or None
                if child is not None:  # one sub-agent, one task
                    if model and not child.model:  # a `subAgentActivity` named it first, with no model
                        child.model = model
                        self._update(child, "progress" if child.running else child.state)
                    continue
                self._make_known(Saved("", task_label(item.get("prompt")), model, True), thread, abc_turn)
            elif child is not None:  # `sendInput`: its next turn opens a new run
                if seen:
                    if method == "item/completed":
                        if failed:
                            self._not_given(child, key)
                        else:
                            self._settle(child, key)
                    continue
                self._items.add(key)
                acted.append(thread)
                if failed:
                    continue
                self._give(child, key, abc_turn)
                if method == "item/completed":
                    self._settle(child, key)
            elif thread in self._saved and method == "item/started":
                if not seen:
                    self._hold_saved_input(key, self._saved[thread])
            elif thread in self._saved and method == "item/completed":
                if seen:
                    continue
                self._items.add(key)
                if failed:
                    continue  # no work was given: it stays remembered
                # One a saved turn of this reopened session started, given work again: its row starts now.
                acted.append(thread)
                self._make_known(self._saved.pop(thread), thread, abc_turn, waits=key)
        return acted

    def _spawn_item(self, method: str, item: dict[str, Any], abc_turn: str | None) -> None:
        """A `spawnAgent`'s two lines. Its `item/started` names no thread yet: until its `item/completed`, a switch of
        session waits for it, within the bound (`waiting()`), keyed by the abc turn and the item id. After Stop it
        can end after its turn: a switch before then would drop the line that names the sub-agent, and the
        sub-agent would run on with no row and no stop. Read in this session, it is stopped as that turn's."""
        key = ("spawn", abc_turn, _str(item.get("id")))
        line = f"{item.get('id')}|spawnAgent|{abc_turn}|{method}"
        if line in self._items:
            return
        self._items.add(line)
        if method == "item/completed":
            self._holds.release(WAITING, key)
            return
        if method != "item/started" or f"{item.get('id')}|spawnAgent|{abc_turn}|item/completed" in self._items:
            return
        title = _capital(f'the sub-agent "{task_label(item.get("prompt"))}"')

        def late() -> None:
            if not self._shut:
                self._emit(Notice(WORK_NOT_STARTED.format(title=title)))

        self._holds.hold(WAITING, key, late)

    def _hold_saved_input(self, key: str, saved: Saved) -> None:
        """The `item/started` of a `sendInput` naming one of a reopened session's saved sub-agents: a switch of session
        waits from here (`waiting()`), within the bound, keyed by the input, with no row yet. Its `item/completed`
        lets it go: one that does not fail makes the sub-agent known, waiting for its run (`_make_known`), and one
        that fails gives no work. A switch before then would leave the session with the work unseen, even when the
        input's turn was stopped and has ended. Past the bound, one line, as for a spawn not yet confirmed."""
        title = _capital(f'the sub-agent "{saved.label}"' if saved.collab else f"the sub-agent {saved.label}")

        def late() -> None:
            if not self._shut:
                self._emit(Notice(WORK_NOT_STARTED.format(title=title)))

        self._holds.hold(WAITING, ("saved", key), late)

    def _give(self, child: Child, key: str, abc_turn: str | None) -> None:
        """The input `key` (a `sendInput` or an `interacted`) gave `child` work from the abc turn `abc_turn`: that
        turn owns its work from here, provisionally until the item ends (`Child.given`); a stop held for an earlier
        owner's run is dropped, x's kept. With no run open, a switch of session waits for its run (`_wait`)."""
        if abc_turn is not None:
            child.given.append(Given(key, (child.abc_turn, child.held_stop), abc_turn))
            child.abc_turn = abc_turn
            child.held_stop = None  # its work is that turn's now; x's stop (`held_x`) is kept
        if not child.running:
            self._wait(child, key)
        self._stop_if_turn_stopped(child)

    def _settle(self, child: Child, key: str) -> None:
        """The input `key`'s item ended and did not fail: the owner it set stands. A stop that waited for it is
        decided now (`_stop_if_turn_stopped`)."""
        for given in child.given:
            if given.key == key:
                given.settled = True
        if child.late_stop is not None and not child.running:
            # Work given after the row of a run that never started ended: that run's stop is not this work's. An input
            # that fails gives no work and leaves it.
            child.late_stop = None
            if not child.held_x:
                child.tell_turn = None
        self._prune(child)
        if child.stop_deferred:
            self._stop_if_turn_stopped(child)

    @staticmethod
    def _owners(child: Child) -> set[str | None]:
        """Every abc turn the running `child` may turn out to work for once its inputs whose items have not ended
        settle or fail: the owner the last settled one set (or the one before any input still open), and the turn of
        each input still open after it. One turn alone when no input is open."""
        if not child.given or child.given[-1].settled:
            return {child.abc_turn}
        start = max((n + 1 for n, given in enumerate(child.given) if given.settled), default=0)
        return {child.given[start].before[0]} | {given.turn for given in child.given[start:]}

    @staticmethod
    def _prune(child: Child) -> None:
        """Inputs settled with none still open before them can no longer change the owner: they are let go."""
        while child.given and child.given[0].settled:
            child.given.pop(0)

    def _wait(self, child: Child, key: str) -> None:
        """The input `key` gave `child` work while no run was open: it is kept until the run starts
        (`Child.pending`), and a switch of session waits while any input of `child` is kept, within the bound, which
        each input starts again. Past the bound, one line for the sub-agent."""
        child.pending.add(key)

        def late() -> None:
            if not self._shut and child.waiting and not child.running:
                self._emit(Notice(WORK_NOT_STARTED.format(title=_capital(child.title))))
                if child.state in ("started", "progress"):
                    # Its row shows it waiting for that run (one of a reopened session's): it ends here, so it does not
                    # look running for good. A run that starts later opens again, and a stop held is still taken.
                    stopped = child.held_x or child.held_stop is not None
                    self._update(child, "stopped" if stopped else "failed", None if stopped else WORK_NOT_TAKEN)

        self._holds.hold(WAITING, child.thread_id, late)

    def _not_given(self, child: Child, key: str) -> None:
        """The input `key` failed: it gave no work. It is no longer waited for, and the switch waits on while
        another input of the sub-agent is. The owner and the held stop it replaced come back when no later input has
        replaced them since; else the next input takes them over, to put back should it fail too. With no run waited
        for, no stop is held for one."""
        if key in child.pending:
            child.pending.discard(key)
            if not child.pending:
                self._holds.release(WAITING, child.thread_id)
        at = next((n for n, given in enumerate(child.given) if given.key == key), None)
        if at is not None:
            gone = child.given.pop(at)
            if at < len(child.given):
                child.given[at].before = gone.before
            else:
                child.abc_turn, child.held_stop = gone.before
            self._prune(child)
        if not child.pending:
            child.held_stop = None  # no run is waited for: no stop is held for one, x's neither
            child.held_x = False
        self._stop_if_turn_stopped(child)

    def _make_known(self, saved: Saved, thread: str, abc_turn: str | None, waits: str | None = None) -> None:
        """A sub-agent a `spawnAgent` started, running, or one of a saved turn given work again by the input `waits`,
        waiting for its run (`_wait`): its row, with the lines its thread sent before the item named it."""
        child = Child(thread, saved.path, saved.label, model=saved.model, collab=saved.collab,
                      null_answers=saved.collab or saved.null_answers)
        self.children[thread] = child
        child.abc_turn = abc_turn
        if waits is None:
            self._run(child, "started")
        else:
            self._update(child, "started")
            self._wait(child, waits)
        if not child.collab:
            self._ask_nickname(child)
        self._stop_if_turn_stopped(child)
        for line in self._pending.pop(thread, []):
            self._line(child, *line)

    def on_line(self, method: str, params: dict[str, Any]) -> None:
        """A line of another thread than the session's, not one the window left."""
        thread = _str(params.get("threadId"))
        if self._shut or not thread:
            return
        child = self.children.get(thread)
        if child is not None:
            self._line(child, method, params)
            return
        held = self._pending.get(thread)
        if held is None:
            if len(self._pending) >= PENDING_THREADS:
                self._pending.pop(next(iter(self._pending)))
            held = self._pending[thread] = []
        if len(held) < PENDING_LINES:
            held.append((method, params))

    def _line(self, child: Child, method: str, params: dict[str, Any]) -> None:
        if method == "turn/started":
            turn = params.get("turn") if isinstance(params.get("turn"), dict) else {}
            if not child.running:
                self._run(child, "progress")  # it runs again: its turn came before the main thread's item
            if child.collab:
                self._ask_nickname(child)  # at its first turn: on NVIDIA Codex refused it at the item
            child.codex_turn = _str(turn.get("id")) or child.codex_turn
            if child.codex_turn:
                self._holds.release(STARTING, (child.thread_id, child.runs))
            if child.stopping is not None and not child.interrupt_sent:
                self._send_interrupt(child)
            return
        if method == "turn/completed":
            turn = params.get("turn") if isinstance(params.get("turn"), dict) else {}
            turn_id = _str(turn.get("id"))
            if not child.running or (child.codex_turn and turn_id and turn_id != child.codex_turn):
                return
            error = turn.get("error") if isinstance(turn.get("error"), dict) else {}
            self._end_run(child, str(turn.get("status")), _str(error.get("message")))
            return
        if not method.startswith("item/"):
            return  # its status, usage and servers are its own
        item = params.get("item") if isinstance(params.get("item"), dict) else None
        item_id = _str(item.get("id")) if item is not None else _str(params.get("itemId"))
        if item_id is not None and item_id in child.outlived:
            if method == "item/completed":
                child.outlived.discard(item_id)
            return
        if not child.running:
            return
        from agent_bridge.chat.codex import DELTAS, delta_event  # codex.py imports this module

        if method in DELTAS:
            event = delta_event(method, params)
            if event is not None:
                self._step(child, event)
        elif method in ("item/started", "item/completed") and item is not None:
            self._item(child, method, item)

    def _item(self, child: Child, method: str, item: dict[str, Any]) -> None:
        from agent_bridge.chat.codex import item_events  # codex.py imports this module

        itype = item.get("type")
        item_id = _str(item.get("id"))
        completed = method == "item/completed"
        detail: str | None = None
        if itype == "commandExecution" and item_id:
            line = unwrap_shell_command(_str(item.get("command")) or "")
            if completed:
                child.commands.pop(item_id, None)
            else:
                child.commands[item_id] = line
                detail = line
        elif itype == "agentMessage" and completed:
            text = _str(item.get("text")) or ""
            answer = item.get("phase") == "final_answer" or (child.null_answers and item.get("phase") is None)
            if answer and text.strip():
                child.answer = text
            detail = _first_line(text)
        for event in item_events(method, item):
            self._step(child, event)
        if detail and detail != child.detail:
            child.detail = detail
            self._update(child, "progress", detail)

    def _step(self, child: Child, event: StreamEvent) -> None:
        self._emit(TaskActivity(child.thread_id, event))

    # --- runs ---------------------------------------------------------------------------------------

    def _run(self, child: Child, state: str) -> None:
        child.running = True
        child.runs += 1
        self._holds.release(WAITING, child.thread_id)  # every input it waited for: the run has started
        child.pending.clear()
        child.codex_turn = None
        child.answer = None
        # A stop asked for while it waited holds for this run: x's first, as its line goes to the main agent. A stop of
        # a run that never started (`late_stop`) holds for that run, should this be it starting late.
        late = child.late_stop[1] if child.late_stop is not None else None
        child.stopping = "stop_task" if child.held_x or late == "stop_task" else (child.held_stop or late)
        child.held_stop, child.held_x, child.late_stop = None, False, None
        child.interrupt_sent = False
        self._update(child, state)
        run = child.runs
        # Stop and x need its turn id, which only its own `turn/started` gives: the wait for it is bounded.
        self._holds.hold(STARTING, (child.thread_id, run), lambda: self._no_turn_id(child, run))

    def _no_turn_id(self, child: Child, run: int) -> None:
        """A run an item opened whose `turn/started` did not come within the bound: Stop and x could never reach it,
        and it would hold a switch of session back and keep `abc -p` waiting for good. Its row ends `failed` with a
        line, or `stopped` when a stop was asked for it; that stop is carried (`held_x`, `held_stop`), so a run that
        starts later after all is stopped as it starts. A run that starts later opens again on its row."""
        if self._shut or child.runs != run or not child.running or child.codex_turn is not None:
            return
        child.running = False
        self._holds.release(DEFERRED, child.thread_id)
        stopping, child.stopping = child.stopping, None
        if stopping is not None:
            child.late_stop = (run, stopping)  # its `tell_turn` stays with it; no input's rollback reaches it
        self._update(child, "stopped" if stopping else "failed", None if stopping else RUN_NOT_STARTED)

    def _end_run(self, child: Child, status: str, error: str | None) -> None:
        state = STOPPED.get(status, "failed" if error else "finished")
        self._holds.release(STARTING, (child.thread_id, child.runs))
        self._holds.release(DEFERRED, child.thread_id)  # a stop deferred for this run does not judge the next
        child.stop_deferred = False
        left = dict(child.commands)
        child.outlived.update(left)
        child.commands.clear()
        child.running = False
        stopping, child.stopping = child.stopping, None
        tell_turn, child.tell_turn = child.tell_turn, None  # this stop's: a stop of a later run keeps its own
        if state == "finished" and child.answer:
            self._emit(TaskAnswer(child.thread_id, child.answer, child.nickname, child.label))
        self._update(child, state, error if state == "failed" else None)
        if stopping is not None and state == "stopped":
            # first, as recorded: its commands are still running
            self._end_commands(child, left, stopping, tell_turn, child.runs)
        # A run that ended by itself before the stop reached it was not stopped: the main agent is told nothing.

    def _update(self, child: Child, state: str, detail: str | None = None) -> None:
        child.state = state
        self._emit(TaskUpdated(child.thread_id, state, kind=KIND, label=child.label,  # type: ignore[arg-type]
                               detail=detail, backend=BACKEND, name=child.nickname, model=child.model,
                               activity=True))

    def _ask_nickname(self, child: Child) -> None:
        if child.nickname_asked:
            return
        child.nickname_asked = True

        def replied(reply: Reply) -> None:
            if self._shut or reply.error is not None or not isinstance(reply.result, dict):
                return
            thread = reply.result.get("thread")
            nickname = _str(thread.get("agentNickname")) if isinstance(thread, dict) else None
            if nickname and nickname != child.nickname:
                child.nickname = nickname
                self._update(child, "progress" if child.running else child.state)

        try:
            self._write("thread/read", {"threadId": child.thread_id, "includeTurns": False}, replied)
        except RpcClosed:
            pass  # the process is gone

    # --- stop ---------------------------------------------------------------------------------------

    def stop_turn(self, abc_turn: str | None) -> None:
        """Stop ended the abc turn `abc_turn`: every sub-agent it started or last gave work to that still runs is
        stopped, with the commands its run left open. Nothing is told to the main agent: its turn has ended."""
        if abc_turn is None or self._shut:
            return
        self._stopped_turns.add(abc_turn)
        for child in self.children.values():
            if child.abc_turn == abc_turn:
                self._stop_if_turn_stopped(child)

    def _stop_if_turn_stopped(self, child: Child) -> None:
        """A sub-agent whose work comes from an abc turn Stop ended is stopped: at once while it runs, else as its
        waiting run starts. So is one that work reaches after that turn's end, as an item can come late: the
        adapter names the turn by the item's own Codex turn id (`codex.py`). While it runs with an input still open
        that may yet hand it back to a turn that was not stopped (`_owners`), its stop waits for that input's end."""
        child.stop_deferred = False
        if child.abc_turn is None or child.abc_turn not in self._stopped_turns:
            self._holds.release(DEFERRED, child.thread_id)
            return
        if child.running:
            if not all(owner is not None and owner in self._stopped_turns for owner in self._owners(child)):
                # Its owner is provisional: an input whose item has not ended gave it that turn's work, and should
                # the input fail the run is another turn's, which was not stopped. `turn/interrupt` cannot be taken
                # back, so the stop waits for the input: settled, the run is stopped then; failed, nothing is sent.
                # The wait is bounded, from the first time it waits (`_deferred_expired`).
                child.stop_deferred = True
                if not self._holds.held(DEFERRED, child.thread_id):
                    run = child.runs
                    self._holds.hold(DEFERRED, child.thread_id, lambda: self._deferred_expired(child, run))
                return
            self._holds.release(DEFERRED, child.thread_id)
            if child.stopping is None:
                self._stop(child, "interrupt")
            return
        self._holds.release(DEFERRED, child.thread_id)
        if child.waiting and child.held_stop is None:
            child.held_stop = "interrupt"

    def _deferred_expired(self, child: Child, run: int) -> None:
        """A stop of the run `run` that waited for an input whose item did not end within the bound. The run is
        stopped only when every turn it may work for was stopped (`_owners`); while any of them was not, the stop
        cannot be taken back once sent, so nothing is sent and one line says so. Should an open input settle later,
        its owner decides then, as before (`_settle`)."""
        if (self._shut or child.runs != run or not child.stop_deferred or not child.running
                or child.stopping is not None):
            return
        if all(owner is not None and owner in self._stopped_turns for owner in self._owners(child)):
            child.stop_deferred = False
            self._stop(child, "interrupt")
            return
        self._emit(Notice(STOP_UNDECIDED.format(title=_capital(child.title))))

    def stop(self, task_id: str, abc_turn: str | None = None) -> None:
        """stop_task: stops one sub-agent and the commands its run left open, then `tell`. `abc_turn` is the abc turn
        open when it was asked for, the only one the main agent may be told in. One given work whose run has not
        started is stopped as that run starts. Returns at once; an unknown task or one that has ended raises
        `OrchestratorError`."""
        child = self.children.get(task_id)
        if child is None or self._shut:
            raise OrchestratorError(f"There is no task {task_id}.")
        if not child.running and child.waiting:
            if not child.held_x:
                child.held_x = True  # taken by `_run`; no input that fails takes it back
                child.tell_turn = abc_turn
            return
        if not child.running:
            raise OrchestratorError(f"{_capital(child.title)} has already ended.")
        if child.stopping == "stop_task":
            return
        child.tell_turn = abc_turn
        self._stop(child, "stop_task")

    def _stop(self, child: Child, call: str) -> None:
        child.stopping = call
        if child.codex_turn is not None and not child.interrupt_sent:
            self._send_interrupt(child)

    def _send_interrupt(self, child: Child) -> None:
        child.interrupt_sent = True
        turn = child.codex_turn

        def replied(reply: Reply) -> None:
            if self._shut or reply.error is None:
                return
            if child.running and child.codex_turn == turn and child.stopping is not None:
                call, child.stopping = child.stopping, None
                child.interrupt_sent = False
                self._failed(call, f"Codex did not stop {child.title}: {reply.error.message or 'no reason given'}")

        try:
            self._write("turn/interrupt", {"threadId": child.thread_id, "turnId": turn}, replied)
        except RpcClosed:
            pass

    def _end_commands(self, child: Child, commands: dict[str, str], call: str, tell_turn: str | None,
                      run: int) -> None:
        """The stopped run's open commands: `thread/backgroundTerminals/list` of its thread, then `terminate` of each
        listed one of them, none awaited. Then, for x on its row, `tell` with the turn of that stop. Until every
        reply has come, within the bound, the run's cleanup holds a switch of session back (`cleaning`). Past the
        bound the switch is let go on time, but replies that come later are still acted on while the window is in
        the session: each listed command that is still one of the run's open ones is ended, with no further line
        and no second `tell`."""
        thread = child.thread_id
        if not commands:
            self._stopped(child, call, tell_turn)
            return
        key = (thread, run)

        def finish() -> None:
            if self._holds.release(CLEANUP, key):
                self._stopped(child, call, tell_turn)

        def late() -> None:
            if not self._shut:
                self._failed(call, CLEANUP_LATE.format(title=child.title))
                self._stopped(child, call, tell_turn)

        self._holds.hold(CLEANUP, key, late)

        def listed(reply: Reply) -> None:
            if self._shut:
                return
            late = not self._holds.held(CLEANUP, key)  # past the bound: its line was said, its commands still ended
            data = reply.result.get("data") if isinstance(reply.result, dict) else None
            if reply.error is not None or not isinstance(data, list):
                if late:
                    return
                why = reply.error.message if reply.error is not None else "its reply had no list"
                self._failed(call, f"Codex could not list the commands {child.title} left running, so they may "
                                   f"still be running: {why}")
                finish()
                return
            targets: list[tuple[str, Any, str]] = []
            for terminal in data:
                item_id = _str(terminal.get("itemId")) if isinstance(terminal, dict) else None
                if item_id is None or item_id not in commands or item_id not in child.outlived:
                    continue  # not one of the stopped run's commands, or it has ended by itself since
                process = terminal.get("processId")
                if process is None:
                    if not late:
                        self._failed(call, f"Codex listed a command {child.title} left running with no process "
                                           f"to stop, so it may still be running: {commands[item_id]}")
                    continue
                targets.append((item_id, process, commands[item_id]))
            left = [len(targets)]
            if not targets:
                finish()
                return
            for item_id, process, text in targets:
                self._terminate(child, item_id, process, text, call, left, key, finish)

        try:
            self._write("thread/backgroundTerminals/list", {"threadId": thread}, listed)
        except RpcClosed:
            self._holds.release(CLEANUP, key)  # the process is gone

    def _terminate(self, child: Child, item_id: str, process: Any, text: str, call: str, left: list[int],
                   key: tuple[str, int], finish: Callable[[], None]) -> None:
        def done(reply: Reply) -> None:
            if self._shut:
                return
            ok = reply.error is None and isinstance(reply.result, dict) and reply.result.get("terminated") is True
            if not ok and item_id in child.outlived and self._holds.held(CLEANUP, key):  # past the bound: said
                why = reply.error.message if reply.error is not None else "Codex said it was not stopped"
                self._failed(call, f"Codex could not stop a command {child.title} left running ({text}): {why}")
            left[0] -= 1
            if left[0] == 0:
                finish()

        try:
            self._write("thread/backgroundTerminals/terminate", {"threadId": child.thread_id, "processId": process},
                        done)
        except RpcClosed:
            self._holds.release(CLEANUP, key)  # the process is gone

    def _stopped(self, child: Child, call: str, tell_turn: str | None) -> None:
        if call == "stop_task" and not self._shut:
            self._tell(child, tell_turn)


def _first_line(text: str) -> str | None:
    line = next((part.strip() for part in text.splitlines() if part.strip()), "")
    if not line:
        return None
    return line if len(line) <= DETAIL_CHARS else line[: DETAIL_CHARS - 1] + "…"


def _capital(text: str) -> str:
    return text[:1].upper() + text[1:]


def _str(value: Any) -> str | None:
    if value is None:
        return None
    return value if isinstance(value, str) else str(value)

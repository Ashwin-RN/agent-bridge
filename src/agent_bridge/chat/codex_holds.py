"""What holds the user back on the Codex and NVIDIA routes while abc waits for Codex, counted per cause, each wait
bounded.

`CodexOrchestrator` (`codex.py`) refuses `/clear` and `/resume` while something of the session it would leave is
not settled, holds a turn until Codex has confirmed its mode, and waits on Codex while it sets up plan mode or an
approved plan; `Children` (`codex_children.py`) says which of Codex's own sub-agents hold a switch back. Both count
what holds the user here, one entry per cause and key:

- `mode`: a `thread/settings/update` carrying a mode, until its reply (keyed by the switch's number). An approved
  plan's leaving update is one of them, and so is the update that confirms the mode before a turn. One is written at
  a time: a mode switch asked for meanwhile waits in `CodexOrchestrator`'s queue, not here.
- `turn`: a turn waiting for an unanswered mode switch before it starts (keyed by the abc turn). One bound for the
  whole wait, however many switches are queued; the update that confirms the mode after it has its own.
- `setup`: the `thread/settings/update` that sets plan mode on a thread being started or opened, at start-up or by
  a switch of session (keyed by the call).
- `prepare`: an approved plan's `thread/prepareApprovedPlan` (keyed by the abc turn).
- `settle`: an approved plan waiting, once its prompt has come, for the mode switches still unanswered or queued
  (keyed by the abc turn). One bound for the whole wait, however many switches are queued.
- `switch`: a switch of session (`/clear`, `/resume`) from the call until it is done or refused (keyed by the
  switch). One bound for the whole switch, whichever of its calls Codex leaves unanswered.
- `waiting`: a sub-agent given work whose run has not started yet (keyed by its thread, held while any input
  given to it waits, its bound started again by each input), and each `spawnAgent` whose `item/completed` has not
  named its sub-agent yet (keyed by `"spawn"`, the abc turn and the item id), and each `sendInput` naming a
  reopened session's saved sub-agent until its `item/completed` (keyed by `"saved"` and the input). A stop asked
  for meanwhile is held for that run.
- `cleanup`: one stopped run's `thread/backgroundTerminals/list` and `terminate` calls, until they are all answered
  (keyed by the thread and the run's number), so a second stop of a sub-agent used again is counted on its own.
- `starting`: a sub-agent's run that an item opened, until its own `turn/started` gives the turn id Stop and x need
  (keyed by the thread and the run's number).
- `deferred`: a sub-agent's stop that waits for an input whose item has not ended (keyed by the thread).
- `start`: the call that starts a Codex turn (`turn/start`, `review/start`, `thread/compact/start`), until its reply
  or the main thread's `turn/started` says Codex took it (keyed by the call's number). Past the bound the abc turn
  ends `failed`, as one whose write was lost does.
- `stray`: a start given up on at that bound, until Codex settles it (its reply refusing it, or the turn it started
  stopped and ended; keyed by the call's number). No turn starts meanwhile. Past the bound turns start again, with
  one line; a turn of it that comes later is still stopped and never taken for another.

A sub-agent's run also holds a switch back (`Children.running`), but it is work, not a wait for Codex: it is not
counted here and has no bound; the user stops it or waits for it. Every entry here is a wait for Codex, and each has
a bound: `seconds` after it began, an entry still held is
let go and its `expired` callback says so in one line. A reply that comes after that finds nothing held
(`release` returns False): it no longer holds anything back, and its caller says nothing more for it. The bound is
the owner's (`codex.HOLD_SECONDS`, 30 s by default):
every reply abc waits on here came within a second in every recording, the slowest seen (four steer replies under
load) within a few seconds, so 30 s is far past a slow reply and a lost one costs the user half a minute, not the
session.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Hashable

MODE = "mode"
TURN = "turn"
SETUP = "setup"
PREPARE = "prepare"
WAITING = "waiting"
CLEANUP = "cleanup"
SETTLE = "settle"
SWITCH = "switch"
STARTING = "starting"
DEFERRED = "deferred"
START = "start"
STRAY = "stray"
SECONDS = 30.0  # the bound, unless the owner gives another (`codex.HOLD_SECONDS`)


class Holds:
    """The waits of one owner, by cause and key. Every method is called on the event loop's thread."""

    def __init__(self, seconds: float) -> None:
        self.seconds = seconds
        self._held: dict[tuple[str, Hashable], asyncio.TimerHandle | None] = {}

    def hold(self, cause: str, key: Hashable, expired: Callable[[], None] | None = None) -> None:
        """Counts one entry. With `expired`, it is let go after `seconds` if still held, and then `expired` is called
        once. Holding a key already held starts its bound again."""
        self._cancel(self._held.pop((cause, key), None))
        handle = None
        if expired is not None:
            def fire() -> None:
                if self._held.get((cause, key)) is handle:
                    del self._held[(cause, key)]
                    expired()

            handle = asyncio.get_running_loop().call_later(self.seconds, fire)
        self._held[(cause, key)] = handle

    def release(self, cause: str, key: Hashable) -> bool:
        """Ends one entry. True when it was still held: False when it had expired, or was never held."""
        if (cause, key) not in self._held:
            return False
        self._cancel(self._held.pop((cause, key)))
        return True

    def held(self, cause: str, key: Hashable) -> bool:
        return (cause, key) in self._held

    def due(self, cause: str, key: Hashable) -> float | None:
        """When a held entry with a bound is let go, on the event loop's clock; None when it is not held or has none."""
        handle = self._held.get((cause, key))
        return handle.when() if handle is not None else None

    def keys(self, *causes: str) -> set[Hashable]:
        """The keys held for any of `causes`."""
        return {key for cause, key in self._held if cause in causes}

    def count(self, cause: str) -> int:
        return sum(1 for held, _ in self._held if held == cause)

    def clear(self) -> None:
        """Lets everything go with no line: the session ended, or the window left it."""
        for handle in self._held.values():
            self._cancel(handle)
        self._held.clear()

    @staticmethod
    def _cancel(handle: asyncio.TimerHandle | None) -> None:
        if handle is not None:
            handle.cancel()

"""Steering on the Codex route: messages sent into the running turn with `turn/steer`.

`CodexOrchestrator` owns one `Steers`. It knows nothing of the wire: the adapter gives it a way to write a
steer and tells it what Codex said and when turns end, and it sends each steer's one outcome (see the
"Steering" part of `codex.py`'s docstring for what Codex was seen to do).

A steer is in one of three states while it waits for its outcome: held (not written, because no Codex turn
of its abc turn has an id it can be written against), written (`turn/steer` sent, no reply yet) or accepted
(Codex replied with its turn id). Its outcome is the first of:

- delivered: Codex's `userMessage` item for it came. In each Codex turn the first `userMessage` item is the
  turn's own input; each later one is the next steer written into that turn that Codex has not refused, in
  the order they were written. Codex echoes no id of ours, so order is all there is to match on.
- returned: Codex refused it, or no Codex turn can take it any more (the one it was written into ended, or
  the abc turn ended with it still held), or the session ended.

A reply or an item that comes after the outcome changes nothing. A `userMessage` item that no waiting steer
explains (the turn's own input aside) is not shown: there is nothing on the screen for it to become.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from agent_bridge.chat.contract import CallFailed, ChatEvent, SteerDelivered, SteerReturned
from agent_bridge.chat.rpc import Reply, RpcClosed

STEER = "turn/steer"
NO_ACTIVE_TURN = "no active turn"  # Codex's refusal when no turn runs: "no active turn to steer"
TURN_FAILED = "The turn failed before Codex took the message."
TURN_ENDED_UNSHOWN = "Codex accepted the message, but the turn ended before it showed it."
SESSION_ENDED = "The session ended before Codex took the message."
NOTE_SHOWN = "Your note with the refusal: {text}"
NOTE_LOST = "The refusal was sent, but its note did not reach Codex: {why}"


@dataclass(eq=False)
class Steer:
    """One message sent into a running turn."""

    message_id: str | None  # the caller's own id; None for the adapter's own (the note of a refusal, a line)
    text: str
    items: list[dict[str, Any]]  # Codex's input items, as `send()` builds them
    abc_turn: str  # the abc turn it was sent into
    codex_turn: str | None = None  # the Codex turn it was written into (`expectedTurnId`); None while held
    accepted: bool = False
    # The adapter's own steer that is not the note of a refusal (the line that a sub-agent was stopped) says
    # its outcome itself: `delivered()` once Codex has it, `lost(why)` when it can no longer reach Codex.
    delivered: Callable[[], None] | None = None
    lost: Callable[[str], None] | None = None


def returned_for(status: str, accepted: bool = False) -> tuple[str, str | None]:
    """The reason (and line) a steer comes back with when its turn ends with `status` before Codex took it.

    Stopped: the user pressed Stop (or closed the session), and Codex drops a steer it accepted when it is
    interrupted, so the message goes back to the user. Completed: the turn ended by itself before the message
    could go in, which is the same as no turn running. Failed: the turn's own error is already shown, and the
    message goes back to the user rather than out again on its own.

    One Codex had accepted (`accepted`) when its turn completed by itself is not sent again on its own: no
    recording shows what Codex does with it then, and if Codex kept it the message would go in twice. It
    goes back to the user with a line saying so."""
    if status == "interrupted":
        return "stopped", None
    if status == "completed":
        return ("failed", TURN_ENDED_UNSHOWN) if accepted else ("no_turn", None)
    return "failed", TURN_FAILED


class Steers:
    def __init__(
        self,
        emit: Callable[[ChatEvent], None],
        notice: Callable[[str], None],
        write: Callable[[Steer, Callable[[Reply], None]], None],
    ) -> None:
        self._emit = emit
        self._notice = notice
        self._write_wire = write
        self.waiting: list[Steer] = []  # in the order sent: held, written and accepted alike
        self._inputs: set[str] = set()  # the Codex turns whose own input item has come
        self._items: set[str] = set()  # `userMessage` item ids already counted (started and completed both come)

    # --- what the adapter asks for ---

    def add(self, steer: Steer, codex_turn: str | None) -> None:
        """Takes a steer, and writes it at once into `codex_turn` when there is one to write it into; with
        none it is held. Raises `RpcClosed` when it cannot be written, and is then not kept."""
        self.waiting.append(steer)
        if codex_turn is None:
            return
        try:
            self._write(steer, codex_turn)
        except RpcClosed:
            self.waiting.remove(steer)
            raise

    def write_held(self, abc_turn: str, codex_turn: str) -> None:
        """A Codex turn of `abc_turn` has its id: the steers held for it are written, in order. A write that
        fails leaves the rest held; the process is gone, and the session's end returns them."""
        for steer in list(self.waiting):
            if steer.abc_turn == abc_turn and steer.codex_turn is None:
                try:
                    self._write(steer, codex_turn)
                except RpcClosed:
                    return

    def user_message(self, codex_turn: str | None, item_id: str | None) -> None:
        """A `userMessage` item of the session's thread came."""
        if item_id is not None:
            if item_id in self._items:
                return  # the item's other line
            self._items.add(item_id)
        if codex_turn is None:
            return
        if codex_turn not in self._inputs:
            self._inputs.add(codex_turn)  # the turn's own input
            return
        steer = next((s for s in self.waiting if s.codex_turn == codex_turn), None)
        if steer is not None:
            self._deliver(steer)

    def codex_turn_over(self, abc_turn: str | None, status: str) -> None:
        """A Codex turn of `abc_turn` ended and the abc turn goes on (the plan approval opens). What was written
        into it and not taken can no longer be: it is returned. Held steers stay for the next Codex turn."""
        for steer in list(self.waiting):
            if steer.abc_turn == abc_turn and steer.codex_turn is not None:
                self._return(steer, *returned_for(status, steer.accepted))
        self._inputs.clear()
        self._items.clear()

    def turn_over(self, abc_turn: str, status: str) -> None:
        """The abc turn ended with `status`: every steer sent into it that has no outcome yet is returned."""
        for steer in list(self.waiting):
            if steer.abc_turn == abc_turn:
                self._return(steer, *returned_for(status, steer.accepted))
        self._inputs.clear()
        self._items.clear()

    def session_over(self) -> None:
        """The session is ending: whatever still waits is returned, before `SessionEnded`."""
        for steer in list(self.waiting):
            self._return(steer, "failed", SESSION_ENDED)

    # --- the outcomes ---

    def _write(self, steer: Steer, codex_turn: str) -> None:
        steer.codex_turn = codex_turn
        try:
            self._write_wire(steer, lambda reply: self._replied(steer, reply))
        except RpcClosed:
            steer.codex_turn = None
            raise

    def _replied(self, steer: Steer, reply: Reply) -> None:
        if steer not in self.waiting:
            return  # its outcome came first
        if reply.error is None:
            steer.accepted = True  # Codex has it; it is delivered only when its item comes
            return
        message = reply.error.message or "no reason given"
        if NO_ACTIVE_TURN in message.lower():
            self._return(steer, "no_turn", None)
        else:
            self._return(steer, "failed", f"Codex did not take the message: {message}")

    def _deliver(self, steer: Steer) -> None:
        self.waiting.remove(steer)
        if steer.message_id is not None:
            self._emit(SteerDelivered(steer.message_id))
        elif steer.delivered is not None:
            steer.delivered()
        else:
            self._notice(NOTE_SHOWN.format(text=steer.text))  # shown once, now that Codex has it

    def _return(self, steer: Steer, reason: str, error: str | None) -> None:
        self.waiting.remove(steer)
        if steer.message_id is not None:
            self._emit(SteerReturned(steer.message_id, reason, error))  # type: ignore[arg-type]
            return
        why = {"no_turn": "the turn had ended.", "stopped": "the turn was stopped."}.get(reason, error or "")
        if steer.lost is not None:
            steer.lost(why)
            return
        self._emit(CallFailed("answer", NOTE_LOST.format(why=why)))

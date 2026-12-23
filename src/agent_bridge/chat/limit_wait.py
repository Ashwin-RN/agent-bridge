"""What abc does when the plan under the main conversation runs out (`TurnEnded.limited`): it asks the plan which
allowance it was. The 5-hour one: abc waits for its reset and sends "continue" itself, once; the window shows when
(`Resuming`), and Esc cancels it. Any other (the week's), or the 5-hour one again with no message of the owner's in
between: abc asks the owner, and waits only on their yes.

Until then abc sends nothing by itself (`holds`): the messages queued and the lines about jobs that ended would each
be refused too. They go once the conversation goes on, or, when the owner cancels, back to the prompt. A message of
the owner's always goes, and ends all of this, as another agent or another session in the window does. Only the main
conversation is carried on: a job of abc's own that its plan stopped stays ended (`agents/manager.py`).

The reset is awaited by the clock on the wall, looked at every `LOOK` seconds, so a PC that slept through it goes on
soon after it wakes; and the plan is asked again before "continue" goes, so a clock that is off, or a reset that
moved, does not spend the one try."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Coroutine
from datetime import datetime, timedelta, timezone
from typing import Any

from agent_bridge.chat.contract import ApprovalClosed, ApprovalOption, ApprovalRequested, Notice, Resuming, WindowEvent
from agent_bridge.chat.plans import Out, Plans, Unread

CONTINUE = "continue"
AFTER = 10.0  # seconds after the reset at which abc goes on
LOOK = 30.0
BUSY_LOOK = 1.0
# how often a plan that does not answer is asked, and the seconds between: when it refused, and once its reset has passed
TRIES, TRY_AGAIN = 3, 5.0
TRIES_AFTER, TRY_AGAIN_AFTER = 6, 20.0

WENT_ON = "The {name} has reset, so abc sent \"continue\"."
ASKING = "The plan has not said which limit it was, so abc is asking it again."
CANCELLED = "abc will not carry on by itself. Send a message to go on."
UNKNOWN = ("The plan refused this for its limit but did not say which one or when it resets, so abc does not carry on by "
           "itself. /usage shows the plans, and /model moves the conversation to another agent.")
TITLE = "The {name} ran out"
AGAIN = "It ran out again after abc carried on by itself once."
RESETS = "It resets {at}."
ELSE = "/model moves this conversation to another agent."
QUESTION = "Carry on when it resets?"
YES, NO = "Yes, send \"continue\" {at}", "No, stay stopped"
WAIT, STAY = "wait", "stay"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def clock(at: datetime) -> str:
    """ "at 14:30", with the day when it is not today."""
    here = at.astimezone()
    return "at " + here.strftime("%H:%M" if here.date() == datetime.now().astimezone().date() else "%H:%M on %a %d %b")


class LimitWait:
    """`go_on` sends "continue" to the lead, with the line that says why; `not_a_limit` lets what was held go; `give_back` returns the queue."""

    def __init__(self, plans: Plans, tell: Callable[[WindowEvent], None],
                 spawn: Callable[[Coroutine[Any, Any, Any]], asyncio.Task[Any]], go_on: Callable[[str], Awaitable[None]],
                 not_a_limit: Callable[[], None], give_back: Callable[[], None], busy: Callable[[], bool]) -> None:
        self._plans, self._tell, self._spawn = plans, tell, spawn
        self._go_on, self._not_a_limit, self._give_back = go_on, not_a_limit, give_back
        self._busy = busy  # whether the conversation is at work, or being left
        self.holds = False  # the plan is out: abc sends nothing by itself
        self._until: datetime | None = None
        self._task: asyncio.Task[Any] | None = None
        self._declined = False  # the owner said no, or nothing can be waited for: nothing more until they write
        self._went = False  # abc carried on by itself, and the owner has said nothing since
        self._asked = 0
        self._question: str | None = None  # the open question's id
        self._of: tuple[str, str | None] = ("", None)  # the route and the model that ran out

    @property
    def waiting(self) -> bool:
        return self._until is not None

    @property
    def pending(self) -> bool:
        """abc is waiting, or asking the plan or the owner."""
        return self._task is not None or self._question is not None

    def stopped(self, route: str, model: str | None) -> None:
        """The plan refused a turn of the conversation."""
        self.holds = True
        if self.pending or self._declined:
            return  # a turn the agent started by itself meanwhile
        self._of = (route, model)
        self._task = self._spawn(self._run(agreed=False))

    def switched(self, model: str | None) -> None:
        """The conversation goes on with another model: what is waited or asked for may not be its plan's."""
        if self.pending:
            self.over()
            self.stopped(self._of[0], model)

    def went_through(self) -> None:
        """A turn was completed. During the wait it is one the agent started by itself, and what the limit cut off is
        still to be gone on with."""
        if not self.pending:
            self.over()

    def heard(self) -> None:
        """The owner wrote something, also into a running turn: abc may carry on by itself once more."""
        self._went = False

    def over(self) -> None:
        """The conversation goes on without this: the owner sent a message, or it was left."""
        if self._task is not None:
            self._task.cancel()
            self._task = None
        self._show(None)
        if self._question is not None:
            question, self._question = self._question, None
            self._tell(ApprovalClosed(question, "cancelled"))
        self.holds = self._declined = False

    def cancel(self) -> None:
        """Esc, or no to the question: abc goes on sending nothing by itself until the owner does."""
        if self._task is not None:
            self._task.cancel()
            self._task = None
        self._show(None)
        self._stay(CANCELLED)

    def answer(self, request_id: str, option_id: str) -> bool:
        """The owner's answer, when the question was this one's."""
        if request_id != self._question:
            return False
        self._question = None
        self._tell(ApprovalClosed(request_id, "answered"))
        if option_id == WAIT:
            self._task = self._spawn(self._run(agreed=True))
        else:
            self._stay(CANCELLED)
        return True

    def _stay(self, line: str) -> None:
        self._declined = True
        self._give_back()
        self._tell(Notice(line))

    def _show(self, until: datetime | None) -> None:
        if until != self._until:
            self._until = until
            self._tell(Resuming(until.isoformat(timespec="seconds") if until else None))

    async def _run(self, *, agreed: bool) -> None:
        """From the refusal, or the owner's yes, to "continue" sent, a question, or nothing to wait for."""
        last: Out | None = None  # the allowance waited for
        while True:
            try:
                out = await self._out(last.name if last is not None else None)
            except Unread:
                if last is None:
                    self._task = None
                    self._stay(UNKNOWN)
                    return
                out = None  # its reset has passed: tried
            if out is None:
                if not self._busy():
                    break
                while self._busy():
                    await asyncio.sleep(BUSY_LOOK)
                continue  # the plan may have run out again meanwhile
            if out.resets is None or not (agreed or out.five_hour and not self._went):
                self._task = None
                self._show(None)
                self._ask(out)
                return
            last = out
            self._show(out.resets + timedelta(seconds=AFTER))
            while (left := (self._until - _now()).total_seconds()) > 0:  # type: ignore[operator]
                await asyncio.sleep(min(LOOK, left))
        # from here Esc is for the turn, not for this
        self._task, self.holds = None, False
        self._show(None)
        if last is None and not agreed:
            self._not_a_limit()
            return
        self._went = True
        await self._go_on(WENT_ON.format(name=last.name if last is not None else "limit"))

    async def _out(self, waited: str | None) -> Out | None:
        tries, again = (TRIES_AFTER, TRY_AGAIN_AFTER) if waited else (TRIES, TRY_AGAIN)
        for more in range(tries - 1, -1, -1):
            try:
                return await self._plans.out(*self._of, waited)
            except Unread:
                if not more:
                    raise
                if not waited and more == tries - 1:
                    self._tell(Notice(ASKING))
                await asyncio.sleep(again)
        return None

    def _ask(self, out: Out) -> None:
        self._asked += 1
        self._question = f"limit-{self._asked}"
        at = clock(out.resets + timedelta(seconds=AFTER)) if out.resets else ""
        detail = [AGAIN] if out.five_hour and self._went else []
        detail += [RESETS.format(at=clock(out.resets))] if out.resets else []
        yes = (ApprovalOption(WAIT, YES.format(at=at), "allow_once"),) if out.resets else ()
        self._tell(ApprovalRequested(self._question, "other", TITLE.format(name=out.name),
                                     (*yes, ApprovalOption(STAY, NO, "deny")), detail=" ".join([*detail, ELSE]),
                                     question=QUESTION if out.resets else ""))

"""One chat on Discord, from `/rc` to `/rc off` (`chat/remote.py`): a second client of `session.Session`, beside the
window.

It has a thread of its own there. What the owner writes in it goes in as if typed in the window (no `/` and no `!`:
those are the window's); a turn's answer, a job's end and whatever the agent asks come out, with a ping, and the
answers to what it asks are buttons. abc's session decides everything else: the phone asks no more, and allows no
more, than the window. Only the owner's own user ID is heard, and only in this chat's thread.

Taken off, the thread is deleted with all that is in it: the conversation is on the PC. One that could not be deleted
(no network, a window that died) is deleted by the next `/rc` of any window.

A fault here, or Discord out of reach, never touches the conversation: it is said in one line, and the window goes on.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from agent_bridge.chat.contract import (Activity, ApprovalClosed, ApprovalOption, ApprovalRequested, Cleared, GivenBack,
                                        Notice, OrchestratorError, Question, Resuming, SessionEnded, TaskUpdated,
                                        TurnEnded, TurnStarted, UserMessage, Working)
from agent_bridge.chat.discord import words
from agent_bridge.chat.discord.wire import Discord, Refused
from agent_bridge.chat.models_seen import write_json
from agent_bridge.chat.remote import LEFT
from agent_bridge.chat.settings import locked
from agent_bridge.nesting import process_identity
from agent_bridge.process_control import is_pid_alive

FILE_NAME = "discord.json"  # in the state folder's `chat`: the threads there are, and the window each belongs to
SILENT = 1 << 12  # a message that makes no sound: all but those with a ping
ONLY_YOU = 1 << 6
TEXT = 0  # Discord's channel type of a server's text channel
HIDE_AFTER = 1440  # minutes without a message after which Discord puts a thread out of the list; the next brings it back
GONE = 404
NO_CHANNEL, HAS_THREAD = 10003, 160004  # Discord's own codes: the thread is not there; the message has its thread
SERVER_WAIT = 15.0  # seconds after the start in which Discord tells of the bot's servers
AGAIN = 10.0  # seconds before what could not be sent is tried again
CLOSE_WAIT = 4.0  # seconds the thread's deletion may take
LOOK = 5.0  # seconds between two looks whether Discord is still on for abc
GREEN, RED, GREY = 3, 4, 2
QUOTED = 300  # characters of a message written on the PC that are repeated in the thread
FILES_MOST = 20  # files of an edit that are named
PAGE = 100  # messages Discord gives at once
MENUS = 4  # of the five rows a message can hold: the last is for the buttons

NO_SERVER = "the bot is in no server of yours yet. Invite it (docs/abc.md, \"From your phone\"), then type /rc again."
MANY = "the bot is in {n} servers. Remove it from all but your own, then type /rc again."
NO_ANSWER = "it cannot be reached. Type /rc again when you are online."
ON = "This chat is on Discord now, in the thread \"{name}\". /rc off takes it off again."
TROUBLE = "Discord: {said}"
NOT_TAKEN = "{said}. So something of this chat is missing there: look here."
STOPPED = "Discord stopped ({fault}); the chat goes on here. /rc puts it there again."
TURNED_OFF = "Discord was turned off for abc, so this chat is off it."
DELETED = "Its thread was deleted on Discord, so this chat is off it. /rc puts it there again."
STARTER = "abc: `{name}`"
OPENED = "This chat is open on {pc}, in `{folder}`. What you write here goes to the agent."
NOT_READ = "Something went wrong between abc and Discord. What you write here is not read any more."
WRITTEN = (0, 19)  # a message and a reply, of the types of message there are: a thread's new name and a pin come as one too
TEXT_ONLY = "Pictures, files and voice notes are not taken from here yet: only the words of a message are."
NO_COMMANDS = "Commands (`/` and `!`) work only in the window."
NOT_SENT = "Not sent, and back in the prompt on the PC:"
MISSED = "Discord: what you wrote there while the connection was gone could not be read. Write it again."
STOPPED_PRESS = "Discord: a button did not work ({fault})."
NO_LONGER = "This is no longer asked."
CHOOSE = "That is not one of the answers. Pick one above, or write it as it stands there."


@dataclass
class Ask:
    """One thing the agent asks, and the message that shows it."""

    event: ApprovalRequested
    number: int
    text: str
    message: str | None = None  # by its id, and its words
    shown: str = ""
    given: dict[str, list[str]] = field(default_factory=dict)  # the answers to its questions so far
    said: str = ""  # what the owner pressed here


class Phone:
    def __init__(self, session: Any, wire: Discord, owner: str, state_dir: Path, secrets: tuple[str, ...] = (), *,
                 folder: str, name: str = "", pc: str = "", working: Callable[[], bool] = lambda: False,
                 allowed: Callable[[], bool] = lambda: True) -> None:
        """`folder`: where the chat works. `name`: the thread's, else the folder's and the next message. `pc`: what the
        owner calls this one, with several of them. `working`: whether a turn runs. `allowed`: whether the owner still has Discord on (`abc discord off`)."""
        self.session, self.wire, self.owner, self._secrets = session, wire, owner, secrets
        self._file = Path(state_dir) / "chat" / FILE_NAME
        self._folder, self._name, self._at_work, self.allowed = Path(folder).name or folder, name, working, allowed
        self._pc = pc
        self.over = False  # it stopped as the chat was left or its thread deleted: nothing of it is wanted any more
        self._mark = os.urandom(4).hex()  # this phone's buttons: one of an earlier one means nothing here
        self._todo: asyncio.Queue[Callable[[], Awaitable[None]]] = asyncio.Queue()  # what goes out, in its order
        self._typed: asyncio.Queue[tuple[int, str]] = asyncio.Queue()  # what the owner wrote, in its order, by its id
        self._presses: set[asyncio.Task[None]] = set()
        self._count = 0
        self._trouble = ""
        # the thread: its id is that of the message in the channel it hangs on
        self._server = asyncio.Event()
        self._online = False
        self._channel = ""
        self._thread: str | None = None
        self._opening: asyncio.Task[None] | None = None
        self._last = 0  # the latest message of the owner's that was read
        # what is on the phone now
        self._mine: list[str] = []  # messages sent from here that have not gone in yet
        self._asks: dict[str, Ask] = {}
        self._working: str | None = None  # the message that says it works; the number its Stop has while it does, else 0
        self._stop = 0
        self._waiting: str | None = None  # the message that says when abc carries on, and its button's number, else 0
        self._wait = 0
        self._answer = self._pieces = ""  # the agent's latest message in this turn; one that comes in pieces alone
        self._jobs: set[str] = set()  # those at work

    async def run(self) -> str:
        """Until the chat is left, its thread is deleted there, or it cannot go on: the line that says why."""
        told = self.session.events()  # from here on, before anything is waited for
        self._opening = asyncio.create_task(self._open())
        if self._at_work():
            self._works(True)
        tasks = [asyncio.create_task(work) for work in (self._follow(told), self._listen(), self._send(), self._type(),
                                                        self._watch())]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            line = next(iter(done)).result()
            self.over = True
            return line
        except Exception as exc:  # noqa: BLE001 - whatever it is, the window and the conversation go on
            self.over = not self._opening.done() or self._opening.exception() is not None  # it never came to be
            if not self.over:
                with contextlib.suppress(Exception):
                    async with asyncio.timeout(CLOSE_WAIT):
                        await self._post(NOT_READ, self._tag(), ping=True)
            return TROUBLE.format(said=exc) if isinstance(exc, Refused) else STOPPED.format(fault=type(exc).__name__)
        finally:
            for task in (*tasks, *self._presses):
                task.cancel()
            await asyncio.gather(*tasks, *self._presses, return_exceptions=True)
            await told.aclose()  # nothing is kept for a reader that is gone

    async def close(self) -> bool:
        """Takes the thread off Discord, once `run` is over: whether it is gone."""
        if self._opening is not None:
            if self._server.is_set():
                await asyncio.wait({self._opening}, timeout=CLOSE_WAIT)  # else a thread just being made would stay
            self._opening.cancel()
            await asyncio.gather(self._opening, return_exceptions=True)
        if self._thread is None:
            return True
        with contextlib.suppress(Refused, OSError, TimeoutError):
            async with asyncio.timeout(CLOSE_WAIT):
                await self._remove(self._thread, self._channel)
                return True
        with contextlib.suppress(OSError):  # it stands there as this window's, whose end leaves it to the next `/rc` too
            self._note_down(self._thread, {"channel": self._channel})  # nobody's now: the next `/rc` deletes it
        return False

    async def _watch(self) -> str:
        """`abc discord off` in a terminal reaches the chats that are there."""
        while self.allowed():
            await asyncio.sleep(LOOK)
        return TURNED_OFF

    def _note(self, line: str) -> None:
        if line != self._trouble:
            self._trouble = line
            self.session.tell(Notice(line))

    # --- what the conversation tells ---

    async def _follow(self, told: Any) -> str:
        async for event in told:
            if isinstance(event, Cleared):
                return LEFT
            self._heard(event)
        raise RuntimeError("nothing more is told")

    def _heard(self, event: Any) -> None:
        if isinstance(event, UserMessage):
            if event.text in self._mine:
                self._mine.remove(event.text)
            else:
                self._say(event.text, quoted=True)
            if not self._name:
                self._name = f"{self._folder}: {self._fit(event.text)}"  # by itself: a diff is told by how its lines begin
                self._do(self._rename)
        elif isinstance(event, Working):
            self._works(event.on)
        elif isinstance(event, TurnStarted):
            self._answer = self._pieces = ""
        elif isinstance(event, Activity):
            self._step(event.event)
        elif isinstance(event, TurnEnded):
            self._ended(event)
        elif isinstance(event, ApprovalRequested):
            self._asked(event)
        elif isinstance(event, ApprovalClosed):
            if (ask := self._asks.pop(event.request_id, None)) is not None:
                said = ask.said or ("answered on the PC" if event.reason == "answered" else "no longer asked")
                self._do(lambda: self._settle(ask, said))
        elif isinstance(event, TaskUpdated):
            self._job(event)
        elif isinstance(event, Resuming):
            self._resuming(event.at)
        elif isinstance(event, GivenBack):
            back = f"\n{event.text}\n"  # one or several, each on lines of its own
            for text in list(self._mine):
                if f"\n{text}\n" in back:
                    back = back.replace(f"\n{text}\n", "\n", 1)
                    self._mine.remove(text)
                    self._say(text, quoted=True, head=NOT_SENT)
        elif isinstance(event, SessionEnded) and event.reason != "closed":
            self._say(f"The agent's session ended. {event.error or ''}".strip(), ping=True)

    def _step(self, step: Any) -> None:
        if step.kind == "message_delta" and not step.item_id and not step.parent_id:  # no whole text follows these
            self._pieces += step.text or ""
            self._answer = self._pieces
            return
        self._pieces = ""
        if step.kind == "message" and not step.parent_id and (step.text or "").strip():
            self._answer = step.text or ""

    def _works(self, on: bool) -> None:
        tag = self._tag()
        number = self._stop = self._count if on else 0

        async def show() -> None:
            if self._stop == number:  # it may be over already
                self._working = await self._post("Working…", tag, rows=[_row([_button("Stop", self._id("stop", number), RED)])])

        async def idle() -> None:
            if self._working is not None:
                await self._delete(self._working)  # tried again when Discord is out of reach
                self._working = None

        self._do(show if on else idle)

    def _ended(self, event: TurnEnded) -> None:
        answer, self._answer = self._answer, ""
        if event.status == "interrupted":
            self._say(f"{answer}\n\n*Stopped.*".strip())
        elif event.status == "failed":
            self._say(f"{answer}\n\nIt ended with an error: {event.error or 'none given'}".strip(), ping=True)
        else:
            self._say(answer or "Done, with nothing said.", ping=True)

    def _job(self, event: TaskUpdated) -> None:
        if event.kind == "shell":
            return
        if event.state in ("started", "progress"):
            self._jobs.add(event.task_id)
        elif event.task_id in self._jobs:
            self._jobs.discard(event.task_id)
            how = {"finished": "is done", "failed": "failed", "stopped": "was stopped"}[event.state]
            self._say(f"The job \"{event.name or event.label or event.task_id}\" {how}.", ping=True)

    def _resuming(self, at: str | None) -> None:
        tag = self._tag()
        number = self._wait = self._count if at is not None else 0

        async def show() -> None:
            if self._waiting is not None:
                await self._delete(self._waiting)
                self._waiting = None
            if at is not None and self._wait == number:
                when = int(datetime.fromisoformat(at).timestamp())
                self._waiting = await self._post(
                    f"The plan's limit is used up. abc carries on by itself: <t:{when}:f>.", tag,
                    rows=[_row([_button("Do not", self._id("wait", number), GREY)])])

        self._do(show)

    # --- what the agent asks ---

    def _asked(self, event: ApprovalRequested) -> None:
        tag = self._tag()
        ask = self._asks[event.request_id] = Ask(event, self._count, self._fit(_ask_text(event)))
        if event.questions:
            rows = [_row([self._menu(ask, n)]) for n in _with_menus(event)]
            skip = [option for option in event.options if option.kind == "deny"]
            rows += [_row([self._choice(ask, option) for option in skip])] if skip else []
        else:
            # a key is given at the PC and never here: from here it can be refused
            offered = [option for option in event.options if event.kind != "key" or option.kind == "deny"]
            shown = [self._choice(ask, option) for option in offered[:25]]
            rows = [_row(shown[n:n + 5]) for n in range(0, len(shown), 5)]

        async def show() -> None:
            if event.request_id in self._asks:  # it may be over already
                ask.message, ask.shown = await self._parts(ask.text, tag, ping=True, rows=rows)

        self._do(show)

    def _choice(self, ask: Ask, option: ApprovalOption) -> dict[str, Any]:
        colour = {"allow_once": GREEN, "allow_always": GREEN, "deny": RED}.get(option.kind, GREY)
        return _button(self._fit(option.wording or option.label),
                       self._id("ask", ask.number, ask.event.options.index(option)), colour)

    def _menu(self, ask: Ask, number: int) -> dict[str, Any]:
        question = ask.event.questions[number]
        options = [{"label": _cut(self._fit(o.label), 100), "value": str(n),
                    **({"description": _cut(self._fit(o.description), 100)} if o.description else {})}
                   for n, o in enumerate(question.options[:25])]
        return {"type": 3, "custom_id": self._id("menu", ask.number, number), "options": options,
                "placeholder": _cut(self._fit(question.header or question.text), 150),
                "max_values": len(options) if question.multi_select else 1}

    async def _settle(self, ask: Ask, said: str) -> None:
        if ask.message is not None:
            await self.wire.request("PATCH", f"/channels/{self._thread}/messages/{ask.message}", {
                "content": f"{ask.shown}\n**{_cut(self._fit(said), 80)}**", "components": [], "allowed_mentions": {"parse": []}})

    async def _give(self, ask: Ask, question: Question, values: list[str]) -> None:
        """An answer to one of its questions: they go in together, once each has one."""
        ask.given[question.id] = values
        if all(question.id in ask.given for question in ask.event.questions):
            yes = next((o for o in ask.event.options if o.kind == "allow_once"), ask.event.options[0])
            await self._answered(ask, yes.id, "; ".join(", ".join(value) for value in ask.given.values()), answers=ask.given)

    async def _answered(self, ask: Ask, option_id: str, said: str, **more: Any) -> None:
        ask.said = said
        try:
            await self.session.answer(ask.event.request_id, option_id, **more)
        except OrchestratorError:
            ask.said = ""  # it stands open
            raise

    # --- what the owner does on the phone ---

    async def _listen(self) -> str:
        async for name, data in self.wire.events():
            if name == "READY":
                if self._online and not await self._missed():
                    return DELETED
                if not self._online and len(data.get("guilds") or ()) > 1:  # one of them may have others in it
                    raise Refused(MANY.format(n=len(data["guilds"])))
                self._online = True
            elif name == "GUILD_CREATE":
                self._guild(data)
            elif name == "MESSAGE_CREATE":
                self._message(data)
            elif name == "INTERACTION_CREATE":
                press = asyncio.create_task(self._pressed(data))
                self._presses.add(press)
                press.add_done_callback(self._presses.discard)
            elif name == "THREAD_DELETE" and data.get("id") == self._thread:
                return DELETED
        raise RuntimeError("nothing more is told")

    def _guild(self, data: dict[str, Any]) -> None:
        texts = sorted((c for c in data.get("channels") or () if c.get("type") == TEXT), key=lambda c: c.get("position", 0))
        if data.get("owner_id") == self.owner and texts and not self._server.is_set():
            self._channel = texts[0]["id"]
            self._server.set()

    async def _missed(self) -> bool:
        """What was written while the connection was gone, oldest first: whether the thread is still there."""
        after, thread = self._last, self._thread
        while thread is not None and after:  # 0: it is just being opened, and what is in it is from before
            try:
                found = await self.wire.request("GET", f"/channels/{thread}/messages?after={after}&limit={PAGE}")
            except (Refused, OSError) as exc:
                if isinstance(exc, Refused) and exc.code == NO_CHANNEL:
                    return False
                self._note(MISSED)
                return True
            for message in sorted(found or (), key=lambda m: int(m["id"])):
                after = int(message["id"])
                self._message({"channel_id": thread, **message})
            if len(found or ()) < PAGE:
                break
        return True

    def _message(self, data: dict[str, Any]) -> None:
        if (data.get("channel_id") != self._thread or (data.get("author") or {}).get("id") != self.owner
                or data.get("webhook_id") or data.get("type", 0) not in WRITTEN or int(data["id"]) <= self._last):
            return
        self._last = int(data["id"])
        text = str(data.get("content") or "")
        if data.get("attachments") or not text.strip():
            self._say(TEXT_ONLY)
        if not text.strip():
            return
        if text.lstrip().startswith(("/", "!")):
            self._say(NO_COMMANDS)
        else:
            self._typed.put_nowait((self._last, text))

    async def _type(self) -> None:
        while True:
            number, text = await self._typed.get()
            try:
                await self._put(number, text)
            except OrchestratorError as exc:
                if text in self._mine:
                    self._mine.remove(text)
                self._say(f"Not sent: {exc}")

    async def _put(self, number: int, text: str) -> None:
        """A message, or the answer to the first question that is open and stood there when it was written."""
        for ask in self._asks.values():
            if ask.message is None or int(ask.message) > number:  # Discord's ids go up with the time
                continue
            for question in ask.event.questions:
                if question.id not in ask.given:
                    chosen = next((o.label for o in question.options if o.label.casefold() == text.strip().casefold()), None)
                    if chosen is None and not question.allow_text:
                        self._say(CHOOSE)
                    else:
                        await _whole(self._give(ask, question, [chosen or text]))
                    return
        self._mine.append(text)
        await _whole(self.session.submit(text))

    async def _pressed(self, data: dict[str, Any]) -> None:
        who = (data.get("member") or data).get("user") or {}
        if data.get("channel_id") != self._thread or who.get("id") != self.owner:
            return
        chosen = data.get("data") or {}
        mark, _, rest = str(chosen.get("custom_id") or "").partition(":")
        what, *numbers = rest.split(":")
        act = self._act(what, [int(n) for n in numbers], chosen.get("values") or []) if mark == self._mark else None
        reply = {"type": 6} if act is not None else {"type": 4, "data": {"content": NO_LONGER, "flags": ONLY_YOU}}
        told = self.wire.request("POST", f"/interactions/{data['id']}/{data['token']}/callback", reply, tries=1)
        # Side by side: a Stop does not wait for Discord, and Discord waits three seconds at most.
        done = await asyncio.gather(told, *([_whole(act)] if act is not None else []), return_exceptions=True)
        for fault in done:
            if isinstance(fault, OrchestratorError):
                self._say(str(fault))
            elif isinstance(fault, Exception) and not isinstance(fault, (Refused, OSError)):
                self._note(STOPPED_PRESS.format(fault=type(fault).__name__))

    def _act(self, what: str, numbers: list[int], values: list[str]) -> Awaitable[None] | None:
        if what in ("stop", "wait"):
            return self.session.interrupt() if numbers == [self._stop if what == "stop" else self._wait] else None
        ask = next((ask for ask in self._asks.values() if ask.number == numbers[0]), None)
        if ask is None or ask.said:
            return None
        if what == "menu":
            question = ask.event.questions[numbers[1]]
            return self._give(ask, question, [question.options[int(n)].label for n in values])
        option = ask.event.options[numbers[1]]
        return self._answered(ask, option.id, option.wording or option.label)

    # --- what goes out ---

    def _id(self, what: str, *numbers: int) -> str:
        return ":".join([self._mark, what, *map(str, numbers)])

    def _fit(self, text: str) -> str:
        return words.fit(text, self._secrets)

    def _do(self, work: Callable[[], Awaitable[None]]) -> None:
        self._todo.put_nowait(work)

    def _say(self, text: str, *, ping: bool = False, quoted: bool = False, head: str = "") -> None:
        """`quoted`: the owner's own words, their beginning."""
        tag = self._tag()
        said = self._fit(text)
        if quoted:
            said = "\n".join(f"> {line}" for line in (said if len(said) <= QUOTED else said[:QUOTED] + "…").strip().split("\n"))
        self._do(lambda: self._parts(f"{head}\n{said}" if head else said, tag, ping=ping))

    async def _send(self) -> str:
        await asyncio.shield(self._opening)  # type: ignore[arg-type]
        self.session.tell(Notice(ON.format(name=self._called())))
        self._do(self._tidy)
        while True:
            work = await self._todo.get()
            while True:
                try:
                    await work()
                    break
                except Refused as exc:
                    if exc.code == NO_CHANNEL:
                        return DELETED
                    if exc.status != GONE:  # a message the owner deleted there
                        self._note(NOT_TAKEN.format(said=exc))
                    break  # this one cannot go; the next may
                except OSError:
                    await asyncio.sleep(AGAIN)

    def _tag(self) -> str:
        """One message's own mark, the same each time it is tried: Discord then keeps it once."""
        self._count += 1
        return f"{self._mark}{self._count}"

    async def _parts(self, text: str, tag: str, *, ping: bool = False,
                     rows: list[Any] | None = None) -> tuple[str, str]:
        """`text` in as many messages as it takes, or its beginning with all of it attached; the ping and the buttons
        are the last one's. That one's id and words."""
        pieces = words.parts(text) or ["(empty)"]
        file = None
        if len(pieces) > words.PARTS:
            pieces, file = [f"{pieces[0]}\n*The rest is in the file.*"], ("answer.md", text)
        for n, piece in enumerate(pieces[:-1]):
            await self._post(piece, f"{tag}.{n}")
        return await self._post(pieces[-1], tag, ping=ping, rows=rows, file=file), pieces[-1]

    async def _post(self, text: str, tag: str, *, ping: bool = False, rows: list[Any] | None = None,
                    file: tuple[str, str] | None = None) -> str:
        body = {"content": f"{text}\n<@{self.owner}>" if ping else text, "flags": 0 if ping else SILENT,
                "allowed_mentions": {"users": [self.owner]} if ping else {"parse": []},
                "components": rows or [], "nonce": tag, "enforce_nonce": True}
        return (await self.wire.request("POST", f"/channels/{self._thread}/messages", body, file))["id"]

    async def _delete(self, message: str) -> None:
        with contextlib.suppress(Refused):  # gone already
            await self.wire.request("DELETE", f"/channels/{self._thread}/messages/{message}")

    # --- the thread ---

    async def _open(self) -> None:
        """Makes the thread, with the owner in it. Broken off, it goes on where it was. Raises `Refused` when there can
        be none."""
        try:
            async with asyncio.timeout(SERVER_WAIT):
                await self._server.wait()
        except TimeoutError:
            raise Refused(NO_SERVER if self._online else NO_ANSWER) from None
        name, starter, opened = self._called(), self._tag(), self._tag()
        while True:
            try:
                if self._thread is None:
                    made = await self.wire.request("POST", f"/channels/{self._channel}/messages", {
                        "content": STARTER.format(name=name), "flags": SILENT,
                        "allowed_mentions": {"parse": []}, "nonce": starter, "enforce_nonce": True})
                    self._thread = made["id"]
                    self._note_down(self._thread, {"channel": self._channel, "pid": os.getpid(),
                                                   "process": process_identity(os.getpid())})
                try:
                    await self.wire.request("POST", f"/channels/{self._channel}/messages/{self._thread}/threads", {
                        "name": name, "auto_archive_duration": HIDE_AFTER})
                except Refused as exc:
                    if exc.code != HAS_THREAD:  # the last try made it, and its answer was lost
                        raise
                await self.wire.request("PUT", f"/channels/{self._thread}/thread-members/{self.owner}")
                first = await self._post(OPENED.format(pc=self._pc or "the PC", folder=self._fit(self._folder)), opened, ping=True)
                break
            except OSError:
                await asyncio.sleep(AGAIN)
        self._last = max(self._last, int(first))  # which may have moved meanwhile

    def _called(self) -> str:
        """The thread's name."""
        name = self._fit(self._name or self._folder)
        return _cut(f"{self._pc} · {name}" if self._pc else name, 100)

    async def _rename(self) -> None:
        with contextlib.suppress(OSError):
            try:
                await self.wire.request("PATCH", f"/channels/{self._thread}", {"name": self._called()}, tries=1)
            except Refused as exc:  # Discord allows few of these: one that is refused is left
                if exc.code == NO_CHANNEL:
                    raise

    async def _remove(self, thread: str, channel: str) -> None:
        """The thread goes, and the message it hung on."""
        for path in (f"/channels/{thread}", f"/channels/{channel}/messages/{thread}"):
            try:
                await self.wire.request("DELETE", path)
            except Refused as exc:
                if exc.status != GONE:
                    raise
        self._note_down(thread, None)

    async def _tidy(self) -> None:
        """Deletes the threads whose window is gone, and those that could not be deleted in their time."""
        with contextlib.suppress(OSError):
            for thread, of in _threads(self._file).items():
                if not _open_still(of):
                    with contextlib.suppress(Refused, OSError):  # the next `/rc` tries again
                        await self._remove(thread, str(of.get("channel")))

    def _note_down(self, thread: str, of: dict[str, Any] | None) -> None:
        def held() -> dict[str, Any]:  # a file that is there and cannot be read now is not written over
            kept = {name: window for name, window in _threads(self._file).items() if name != thread}
            return {**kept, thread: of} if of is not None else kept

        with locked(self._file):  # read and written under one lock: two windows' threads both stay
            write_json(self._file, held)


def _threads(path: Path) -> dict[str, dict[str, Any]]:
    """The threads there are, by their ids. Raises `OSError` when they cannot be read just now."""
    try:
        kept = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}
    return {k: v for k, v in kept.items() if k.isdigit() and isinstance(v, dict)} if isinstance(kept, dict) else {}


def _open_still(of: dict[str, Any]) -> bool:
    """Whether the window a thread belongs to runs: the process itself, not a later one of its number."""
    pid = of.get("pid")
    if not isinstance(pid, int) or not is_pid_alive(pid):
        return False
    now = process_identity(pid)
    return now is None or of.get("process") is None or now == of["process"]


_AT_IT: set[asyncio.Task[Any]] = set()


async def _whole(work: Awaitable[Any]) -> None:
    """What is asked of the conversation is done to its end, also when the phone is taken off meanwhile: broken off
    half-way it could leave the chat between two sessions, or a message lost."""
    async def run() -> None:
        await work

    task = asyncio.create_task(run())
    _AT_IT.add(task)
    task.add_done_callback(_AT_IT.discard)
    task.add_done_callback(lambda done: done.cancelled() or done.exception())  # with the phone gone nobody asks for it
    await asyncio.shield(task)


def _cut(text: str, most: int) -> str:
    text = " ".join(text.split()) or "-"
    if words.size(text) <= most:
        return text
    text = text[:most - 1]  # at once: a paste is long, and the window waits meanwhile
    while words.size(text) >= most:
        text = text[:-1]
    return text + "…"


def _button(label: str, custom_id: str, style: int) -> dict[str, Any]:
    return {"type": 2, "style": style, "label": _cut(label, 80), "custom_id": custom_id}


def _row(parts: list[dict[str, Any]]) -> dict[str, Any]:
    return {"type": 1, "components": parts}


def _block(text: str) -> str:
    return "```\n" + text.replace("```", "'''") + "\n```"


def _with_menus(event: ApprovalRequested) -> list[int]:
    """The questions that get a menu, by their numbers; the rest are answered in writing."""
    return [n for n, question in enumerate(event.questions) if question.options][:MENUS]


def _files(event: ApprovalRequested) -> list[str]:
    """The files an edit is about, where its words do not name them."""
    given = event.input if isinstance(event.input, dict) else {}
    changes = given.get("changes")
    paths = [c.get("path") for c in changes if isinstance(c, dict)] if isinstance(changes, list) else []
    named = [str(path) for path in (*paths, given.get("file_path"), given.get("notebook_path"), given.get("grantRoot")) if path]
    said = " ".join((event.heading or event.title, event.about, event.question))
    lines = [f"`{path}`" for path in dict.fromkeys(named) if path not in said]
    return lines[:FILES_MOST] + ([f"and {len(lines) - FILES_MOST} more"] if len(lines) > FILES_MOST else [])


def _ask_text(event: ApprovalRequested) -> str:
    """What is asked, in words: a command whole, an edit by its files alone."""
    head = f"**{event.heading or event.title}**"
    if event.questions:
        menus, lines = _with_menus(event), [head]
        for n, question in enumerate(event.questions):
            lines += ["", question.text, *(f"- **{o.label}**" + (f": {o.description}" if o.description else "")
                                           for o in question.options)]
            if question.allow_text or n not in menus:
                lines.append("*Or write your answer.*" if n in menus else "*Write your answer.*")
        return "\n".join(lines)
    said = [head, event.about]
    if event.kind == "plan":
        said.append(event.detail or "")
    elif event.kind == "command":
        said.append(_block(event.detail or event.title))
    elif event.kind == "edit":
        said += _files(event)
    elif event.detail:
        said.append(_block(event.detail))  # whole: the yes is for all of it
    if event.kind == "key":
        said.append("*Paste it at the PC, never here. From here you can only refuse it.*")
    return "\n".join(line for line in (*said, event.question) if line)

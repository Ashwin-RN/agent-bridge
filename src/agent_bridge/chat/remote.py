"""`/rc`: the chat of this window on the owner's phone, from when they ask for it until they take it off (`discord/`).

It belongs to one chat: `/clear`, another session or the window's end take it off, and the next chat is not there until it
is asked for. Nothing of Discord is loaded before the first `/rc`."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

from agent_bridge.chat.contract import Notice, OrchestratorError

GOING = "Putting this chat on Discord."
OFF = "This chat is off Discord, and its thread there is deleted."
STAYS = "This chat is off Discord, but its thread there could not be deleted now. The next /rc deletes it."
IS_ON = "This chat is on Discord. /rc off takes it off and deletes its thread there."
IS_OFF = "This chat is not on Discord. /rc puts it there."
LEFT = "Another chat is open here now, so the last one is off Discord. /rc puts this one there."


class Remote:
    def __init__(self, session: Any, make: Callable[..., Any]) -> None:
        """`make` gives a `discord.phone.Phone` for the chat (`folder`, `name`, and whether a turn runs, `working`), or
        raises `OrchestratorError` with the line that says why there can be none."""
        self._session, self._make = session, make
        self._phone: Any = None
        self._running: asyncio.Task[None] | None = None
        self._live = False  # the phone hears and tells: False once it stopped by a fault, with its thread still there
        self._one = asyncio.Lock()

    async def turn(self, word: str, *, folder: str, working: Callable[[], bool]) -> str:
        """`/rc`, `/rc NAME` or `/rc off`: the line that says what came of it."""
        chat = self._session.chats  # the one it was typed in
        async with self._one:
            if word.lower() == "off":
                if self._phone is None:
                    raise OrchestratorError(IS_OFF)
                return OFF if await self.close() else STAYS
            if self._phone is not None and self._live:
                raise OrchestratorError(IS_ON)
            await self.close()  # one that stopped by itself
            phone = self._make(folder=folder, name="" if word.lower() == "on" else word, working=working)
            self._phone, self._live, self._running = phone, True, asyncio.create_task(self._run(phone, chat))
            return GOING

    async def _run(self, phone: Any, chat: int) -> None:
        if self._session.chats != chat:  # it was left before this began; from here on the phone hears of it itself
            self._phone = None
            self._session.tell(Notice(LEFT))
            return
        line = await phone.run()
        self._live = False
        self._session.tell(Notice(line))
        if not phone.over:
            await self._left(chat)  # its thread says that it stopped, and goes when the chat is left
        self._phone = None
        await phone.close()

    async def _left(self, chat: int) -> None:
        told = self._session.events()
        try:
            while self._session.chats == chat:
                await anext(told)
        finally:
            await told.aclose()

    async def close(self) -> bool:
        """Takes the chat off Discord: whether its thread there is gone."""
        phone, running, self._phone, self._running = self._phone, self._running, None, None
        if running is not None:
            if phone is not None:
                running.cancel()  # else it is over, and taking its thread away
            await asyncio.gather(running, return_exceptions=True)
        return phone is None or await phone.close()

"""The two places a run is shown: abc's window (`/run`, held by its session) and a terminal (`abc run`)."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import os
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from agent_bridge.chat.agents.plain import inside
from agent_bridge.chat.contract import (ApprovalClosed, ApprovalRequested, Notice, OrchestratorError, SlashCommand,
                                        TaskUpdated)
from agent_bridge.chat.stages.plan import MAP, split
from agent_bridge.chat.stages.runner import AGAIN, FAILED, ROW, Run, Wish, wished

COMMAND = SlashCommand("run", f"go through the stages in {MAP}", "[look | from STAGE | only STAGE | anew | stop]", "abc")
__all__ = ["MAP", "ROW", "InTerminal", "InWindow", "here", "main", "taken"]
GOING = "A run is at work already. /run stop ends it."


def here(text: str, cwd: str) -> bool:
    """Whether `/run` with this text is abc's: the folder it is for has a map. Else it is the agent's own command."""
    given = split(text)
    return (Path(cwd) / MAP).is_file() or bool(given) and (Path(cwd) / given[0] / MAP).is_file()


class InWindow:
    """The runs of one window, one at a time. `tell` takes the window's events, `row` those of its rows of tasks."""

    def __init__(self, manager: Any, state_dir: Path, tell: Callable[[Any], None], row: Callable[[TaskUpdated], None], ended: Callable[[str], None]) -> None:
        self.manager, self.state_dir, self._tell, self.row, self._ended = manager, state_dir, tell, row, ended
        self._asks: dict[str, asyncio.Future[tuple[str, str]]] = {}
        self._going: asyncio.Task[None] | None = None

    @property
    def going(self) -> bool:
        return self._going is not None and not self._going.done()

    def command(self, text: str, cwd: str) -> None:
        """`/run` as typed."""
        if text.strip().lower() == "stop":
            if not self.going:
                raise OrchestratorError("No run is at work.")
            self.stop()
            return
        if text.strip() and not split(text):
            raise OrchestratorError("A quote is not closed.")
        wish = wished(split(text))
        if self.going and not wish.look:
            raise OrchestratorError(GOING)
        if not inside(wish.folder, cwd):
            raise OrchestratorError(f"{Path(cwd) / wish.folder} is not in this window's folder. Start abc there, or type abc run {wish.folder} in a terminal.")
        going = asyncio.create_task(self._run(wish, cwd))
        if not wish.look:
            self._going = going

    async def _run(self, wish: Wish, cwd: str) -> None:
        try:
            _, line = await Run(self, wish, cwd).go()
        except asyncio.CancelledError:
            self.tell("The run was stopped. /run goes on from the stage it was at.")
            return
        except OrchestratorError as exc:
            line = str(exc)
        except Exception as exc:  # noqa: BLE001 - abc's own fault, which must not end the window
            line = f"The run ended by a fault of abc's own: {type(exc).__name__}: {exc}"
        self.tell(line)
        if not wish.look:
            self._ended(line)

    def stop(self) -> asyncio.Task[None] | None:
        """Stops the run that is at work, and gives what ends once it has."""
        if self.going:
            self._going.cancel()  # type: ignore[union-attr]
        return self._going

    def tell(self, line: str) -> None:
        self._tell(Notice(line))

    async def ask(self, question: ApprovalRequested) -> tuple[str, str]:
        self._asks[question.request_id] = answer = asyncio.get_running_loop().create_future()
        self._tell(question)
        try:
            return await answer
        finally:
            del self._asks[question.request_id]
            self._tell(ApprovalClosed(question.request_id, "answered" if answer.done() and not answer.cancelled() else "cancelled"))

    def answered(self, request_id: str, option_id: str, message: str | None) -> bool:
        """The owner's answer, when it is to a question of a run's."""
        if (answer := self._asks.get(request_id)) is None:
            return False
        if not answer.done():
            answer.set_result((option_id, message or ""))
        return True


class InTerminal:
    """A run in a terminal, with a set of jobs of its own. Where nobody can answer, each question has no answer."""

    def __init__(self, cwd: str, state_dir: Path, *, out: Any = None, read: Callable[[str], str] | None = None, make: Any = None) -> None:
        from agent_bridge.chat.agents.manager import AgentManager
        from agent_bridge.chat.record_cli import terminal
        from agent_bridge.chat.tools.calls import Tools

        self.out = sys.stdout if out is None else out
        self.state_dir, self._read = state_dir, read or (input if terminal() else None)
        self.manager = AgentManager(self._event, cwd=cwd, state_dir=state_dir, on_approval=self._job_asks, **({"make_orchestrator": make} if make else {}))
        self.manager.tools = self.tools = Tools(lambda event: None, state_dir=state_dir, cwd=cwd, window=lambda: self.manager.window_id)
        self._cwd, self._one, self._tasks = cwd, asyncio.Lock(), set()
        self._shown, self._gone = "", set()  # the question on the screen, and those of agents that no longer wait
        self._began: dict[str, float] = {}
        self._state: dict[str, str] = {}

    async def go(self, wish: Wish) -> int:
        try:
            await self.manager.open()
            code, line = await Run(self, wish, self._cwd).go()
        except OrchestratorError as exc:
            code, line = FAILED, str(exc)
        finally:
            for task in self._tasks:
                task.cancel()
            await asyncio.gather(self.manager.close(), self.tools.close(), return_exceptions=True)
        self.tell(line)
        return code

    def tell(self, line: str) -> None:
        print(line, file=self.out, flush=True)

    def row(self, event: TaskUpdated) -> None:
        if event.state == "started":
            self._began[event.task_id] = time.monotonic()
            self.tell(f"{event.name}: {event.detail if event.kind == 'shell' else event.model or 'an agent'} …")
        elif event.state != "progress":
            self.tell(f"{event.name}: {event.state} after {time.monotonic() - self._began.pop(event.task_id, time.monotonic()):.0f} s"
                      + (f" ({event.detail})" if event.kind != "shell" and event.state != "finished" and event.detail else ""))

    def _event(self, event: Any) -> None:
        if isinstance(event, TaskUpdated) and (event.state == "started" or event.state != "progress"):
            self.row(event)

    def _job_asks(self, job_id: str, event: ApprovalRequested | ApprovalClosed) -> None:
        if isinstance(event, ApprovalRequested):
            task = asyncio.get_running_loop().create_task(self._answer_job(job_id, event))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        else:
            self._gone.add(f"{job_id} {event.request_id}")
            if self._shown == f"{job_id} {event.request_id}":
                self.tell("\n(Its agent no longer waits for this answer. Press Enter to go on.)")

    async def _answer_job(self, job_id: str, event: ApprovalRequested) -> None:
        chosen, message = await self.ask(dataclasses.replace(event, request_id=(mine := f"{job_id} {event.request_id}")))
        if mine in self._gone:
            return
        refuse = next((option.id for option in event.options if option.kind == "deny"), "")
        with contextlib.suppress(OrchestratorError):  # closed meanwhile
            if chosen or refuse:
                await self.manager.answer(job_id, event.request_id, chosen or refuse, **({"message": message} if message else {}))
            else:
                await self.manager.stop(job_id)

    async def ask(self, question: ApprovalRequested) -> tuple[str, str]:
        async with self._one:  # one question on the screen at a time
            if question.request_id in self._gone:
                return "", ""
            lines = ["", question.heading or question.title, *([question.about] if question.about else []), "", question.diff or question.detail or ""]
            self.tell("\n".join(lines).rstrip() + "\n")
            if self._read is None or question.questions:
                return "", ""
            for number, option in enumerate(question.options, 1):
                self.tell(f"  {number}  {option.wording or option.label}")
            while self._read is not None:
                self._shown = question.request_id
                typed = (await self._typed(f"{question.question or 'Your answer'} ")).strip()
                self._shown = ""
                if question.request_id in self._gone:
                    break
                if typed.isdigit() and 0 < int(typed) <= len(question.options):
                    option = question.options[int(typed) - 1]
                    message = (await self._typed("What should be different (Enter for nothing)? ")).strip() if option.id == AGAIN and question.can_add_message else ""
                    return option.id, message
                if self._read is not None:
                    self.tell(f"Type a number from 1 to {len(question.options)}.")
            return "", ""

    async def _typed(self, prompt: str) -> str:
        try:
            return await asyncio.to_thread(self._read, prompt)  # type: ignore[arg-type]
        except (EOFError, OSError, ValueError):  # the input ended or broke: from here on nobody can answer
            self._read = None
            return ""


def taken(argv: list[str], cwd: str | None = None) -> bool:
    """Whether `abc run ...` is this command, and not a message that begins with run."""
    try:
        wish = wished(argv[1:])
    except OrchestratorError:
        return False
    return len(argv) == 1 or (Path(cwd or os.getcwd()) / wish.folder / MAP).is_file()


def main(argv: list[str]) -> int:
    from agent_bridge.config import state_dir_from_env

    cwd = os.getcwd()
    with contextlib.suppress(Exception):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    try:
        return asyncio.run(_main(wished(argv), cwd, state_dir_from_env()))
    except (KeyboardInterrupt, asyncio.CancelledError):
        print("Stopped. abc run goes on from the stage it was at.", file=sys.stderr)
        return 130


async def _main(wish: Wish, cwd: str, state_dir: Path) -> int:
    return await InTerminal(os.path.abspath(os.path.join(cwd, wish.folder)), state_dir).go(dataclasses.replace(wish, folder="."))  # its jobs' folder is the map's

"""`abc -p` after D's final review: a command ends only on its own outcome, and the reopen line is offered only for a
session with a conversation. Every test drives the scripted stand-in; no agent CLI starts."""

from __future__ import annotations

import asyncio
import io

from test_chat_print import LIMIT, act, go, ready, turn

from agent_bridge.chat.contract import (
    CallFailed,
    Capabilities,
    Notice,
    SessionOptions,
    SlashCommand,
    TurnEnded,
    TurnStarted,
)
from agent_bridge.chat.printmode import PrintResult, run_print
from agent_bridge.chat.scripted import Call, ScriptedOrchestrator

RENAME_REFUSED = "Codex did not rename the session: the name is taken"
BRIDGE_LINE = "The agent-bridge server did not start: it exited."


class WarnsFirst(ScriptedOrchestrator):
    """A route whose server warning (a `Notice` of no command, which may come at any time) comes between a command
    and the command's refusal."""

    async def run_command(self, name: str, argument: str = "") -> None:
        self.calls.append(Call("run_command", (name, argument)))
        self._queue.put_nowait(Notice(BRIDGE_LINE))
        self._queue.put_nowait(CallFailed("run_command", RENAME_REFUSED))


async def test_a_notice_of_no_command_does_not_end_the_command_its_refusal_does() -> None:
    orch = WarnsFirst(ready(Capabilities(run_command=True), slash_commands=(SlashCommand("rename"),)))
    result, out, err = await go(orch, "/rename river")
    assert result.code == 1 and out == ""
    assert RENAME_REFUSED in err


async def _run(orch: ScriptedOrchestrator, message: str, **options: object) -> PrintResult:
    out, err = io.StringIO(), io.StringIO()
    return await asyncio.wait_for(run_print(orch, SessionOptions(cwd="/work", **options), message, out=out, err=err,
                                            settle=0.05), LIMIT)


async def test_no_session_to_reopen_when_nothing_was_sent_to_a_new_one() -> None:
    screen_command = await _run(ScriptedOrchestrator(ready()), "/model other")
    found_none = await _run(ScriptedOrchestrator(ready(fresh_instead=True), notices=["none found"]), "hi",
                            continue_last=True)
    assert (screen_command.code, screen_command.session_id) == (1, None)
    assert (found_none.code, found_none.session_id) == (1, None)


async def test_a_session_to_reopen_when_a_turn_started_or_an_earlier_one_was_opened() -> None:
    turned = await _run(ScriptedOrchestrator(ready(), [turn("t1", act("message", text="ok"))]), "hi")
    resumed = await _run(ScriptedOrchestrator(ready()), "/model other", resume="s-1")
    continued = await _run(ScriptedOrchestrator(ready()), "/model other", continue_last=True)
    assert [r.session_id for r in (turned, resumed, continued)] == ["s-1", "s-1", "s-1"]
    assert turned.code == 0


async def test_no_session_to_reopen_when_the_only_turn_ended_before_the_agent_took_it() -> None:
    """A new session whose first message's write was lost: the turn started on this side only (`taken=False`)."""
    lost = [TurnStarted("t1"), TurnEnded("t1", "failed", "Not sent: the agent stopped reading.", taken=False)]
    result = await _run(ScriptedOrchestrator(ready(), [lost]), "hi")
    assert (result.code, result.session_id) == (1, None)

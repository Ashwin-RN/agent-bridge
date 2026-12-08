"""Steering in the contract: the Codex adapter's bookkeeping on its own, the scripted stand-in, and Claude
Code saying it cannot."""

from __future__ import annotations

import asyncio
import dataclasses
from pathlib import Path
from typing import Any

import pytest
from test_chat_app import CAPS, ready
from test_chat_claude import Session as ClaudeSession
from test_chat_claude import _ready as claude_ready

from agent_bridge.chat.claude import ClaudeOrchestrator
from agent_bridge.chat.codex_steer import SESSION_ENDED, Steer, Steers
from agent_bridge.chat.contract import (
    ChatEvent,
    SteerDelivered,
    SteerReturned,
    TurnEnded,
    TurnStarted,
    Unsupported,
)
from agent_bridge.chat.rpc import Reply, RpcClosed, RpcError
from agent_bridge.chat.scripted import ScriptedOrchestrator

STEERING = dataclasses.replace(CAPS, steer=True)


class Wire:
    """Stands in for the adapter around `Steers`: what it emits, and the steers it was asked to write."""

    def __init__(self) -> None:
        self.events: list[ChatEvent] = []
        self.notices: list[str] = []
        self.written: list[tuple[Steer, Any]] = []
        self.closed = False
        self.steers = Steers(self.events.append, self.notices.append, self.write)

    def write(self, steer: Steer, on_reply: Any) -> None:
        if self.closed:
            raise RpcClosed("gone")
        self.written.append((steer, on_reply))

    def reply(self, n: int, error: str | None = None) -> None:
        steer, on_reply = self.written[n]
        if error is None:
            on_reply(Reply(result={"turnId": steer.codex_turn}))
        else:
            on_reply(Reply(error=RpcError(-32600, error)))


def _steer(message_id: str | None, abc_turn: str = "t1") -> Steer:
    return Steer(message_id, message_id or "note", [{"type": "text", "text": message_id or "note"}], abc_turn)


def test_user_messages_after_the_turns_own_input_deliver_the_steers_in_order_once_each() -> None:
    w = Wire()
    w.steers.add(_steer("m1"), "c1")
    w.steers.add(_steer("m2"), "c1")
    w.reply(0)
    w.reply(1)
    w.steers.user_message("c1", "input")  # the turn's own input
    w.steers.user_message("c1", "input")  # its other line
    assert w.events == []
    w.steers.user_message("c1", "i1")
    w.steers.user_message("c1", "i1")  # started, then completed: one item
    assert w.events == [SteerDelivered("m1")]
    w.steers.user_message("c1", "i2")
    assert w.events == [SteerDelivered("m1"), SteerDelivered("m2")]
    w.steers.turn_over("t1", "completed")
    assert w.events == [SteerDelivered("m1"), SteerDelivered("m2")]  # one outcome each, no more


def test_a_held_steer_is_written_when_the_codex_turn_is_named_and_returned_if_the_turn_ends_first() -> None:
    w = Wire()
    w.steers.add(_steer("m1"), None)
    assert w.written == []
    w.steers.write_held("t1", "c1")
    assert [(s.message_id, s.codex_turn) for s, _ in w.written] == [("m1", "c1")]
    w.steers.add(_steer("m2", "t2"), None)
    w.steers.turn_over("t2", "interrupted")
    assert w.events == [SteerReturned("m2", "stopped")]


def test_a_reply_or_item_after_the_outcome_changes_nothing() -> None:
    w = Wire()
    w.steers.add(_steer("m1"), "c1")
    w.steers.turn_over("t1", "failed")
    w.reply(0, "no active turn to steer")
    w.steers.user_message("c1", "input")
    w.steers.user_message("c1", "i1")
    assert len(w.events) == 1 and isinstance(w.events[0], SteerReturned) and w.events[0].reason == "failed"


def test_what_still_waits_when_the_session_ends_comes_back_failed() -> None:
    w = Wire()
    w.steers.add(_steer("m1"), "c1")
    w.steers.add(_steer("m2"), None)
    w.steers.session_over()
    assert w.events == [SteerReturned("m1", "failed", SESSION_ENDED), SteerReturned("m2", "failed", SESSION_ENDED)]


def test_a_steer_that_cannot_be_written_is_not_kept() -> None:
    w = Wire()
    w.closed = True
    with pytest.raises(RpcClosed):
        w.steers.add(_steer("m1"), "c1")
    assert w.steers.waiting == []
    w.steers.session_over()
    assert w.events == []


# --- The scripted stand-in -------------------------------------------------------------------------


async def _next(orch: ScriptedOrchestrator, events: Any) -> ChatEvent:
    return await asyncio.wait_for(events.__anext__(), 5)


async def test_the_scripted_stand_in_keeps_rule_10() -> None:
    orch = ScriptedOrchestrator(ready(STEERING), [[TurnStarted("t1"), TurnEnded("t1")],
                                                 [TurnStarted("t2"), TurnEnded("t2")]], delay=30)
    events = orch.events()
    await orch.start(None)  # type: ignore[arg-type]
    await _next(orch, events)
    await orch.steer("m0", "nothing runs")
    assert await _next(orch, events) == SteerReturned("m0", "no_turn")
    await orch.send("go")
    assert await _next(orch, events) == TurnStarted("t1")
    await orch.steer("m1", "one")
    await orch.steer("m2", "two")
    orch.push(SteerDelivered("m1"))
    assert await _next(orch, events) == SteerDelivered("m1")
    await orch.interrupt()
    assert [await _next(orch, events) for _ in range(2)] == [SteerReturned("m2", "stopped"),
                                                             TurnEnded("t1", "interrupted")]
    orch.delay = 0
    await orch.send("again")
    assert await _next(orch, events) == TurnStarted("t2")
    await orch.steer("m3", "three")
    assert [await _next(orch, events) for _ in range(2)] == [SteerReturned("m3", "no_turn"), TurnEnded("t2")]


async def test_the_scripted_stand_in_cannot_steer_unless_its_capabilities_say_so() -> None:
    orch = ScriptedOrchestrator(ready(CAPS), [])
    assert not CAPS.steer
    with pytest.raises(Unsupported):
        await orch.steer("m1", "hello")


# --- Claude Code ------------------------------------------------------------------------------------


async def test_claude_code_cannot_steer_and_says_so(tmp_path: Path) -> None:
    with pytest.raises(Unsupported):
        await ClaudeOrchestrator().steer("m1", "hello")
    s = ClaudeSession(tmp_path, "permission")
    caps = (await claude_ready(s)).capabilities
    assert not caps.steer
    await s.close()

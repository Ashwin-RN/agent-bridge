"""What goes to the agent in place of the owner's message, in abc's window: the handover of a conversation carried on
from another session (`carry.py`), or Claude Code's session started again from a short handover (`handover.py`). Each
says in one line what happened; the message always goes."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from typing import Any

from agent_bridge.chat import carry, handover
from agent_bridge.chat.contract import CallFailed, Notice, OrchestratorError


def _tell_for(agent: Any, session: str | None) -> Any:
    return agent.record.tell_for(session) if agent.record is not None and session else None


def record_lines(agent: Any, tell: Callable[[Any], None]) -> None:
    """The work record's lines for the owner (a provider the conversation has never been on), each once."""
    for line in agent.record.take_lines() if agent.record is not None else ():
        tell(Notice(line))


async def lines_before_send(agent: Any, tell: Callable[[Any], None]) -> None:
    """A line the work record still owes comes before the message."""
    if agent.record is not None and agent.record.pending_lines():
        await asyncio.to_thread(agent.record.writer.flush, handover.JOIN_WAIT_SECONDS)
        record_lines(agent, tell)


async def carried(agent: Any, text: str, tell: Callable[[Any], None]) -> str:
    """The handover and the first message of a conversation carried on, once this session is filed under it in the
    work record; when it cannot be, the same, and one line says so."""
    filed, ready = False, agent.ready
    if agent.record is not None:
        try:
            filed = await asyncio.to_thread(
                handover.ensure_joined, agent.record.state_dir, ready.session_id, agent.carry.conversation,
                writer=agent.record.writer, model=ready.model, route=agent.carry.to_route,
                tell=_tell_for(agent, ready.session_id))
        except Exception:  # noqa: BLE001 - not filed is said below, and the message still goes
            filed = False
    if not filed:
        tell(Notice(carry.NOT_FILED))
    record_lines(agent, tell)
    return agent.carry.message(text, await _earlier(agent, ready.session_id, text) if filed else None)


async def _earlier(agent: Any, session: str, text: str) -> str | None:
    """What was set aside and matches the message, for a session that started from a handover now."""
    agent.given, agent.asked = set(), session
    return await _found(agent, session, text)


async def _found(agent: Any, session: str, text: str) -> str | None:
    """What matches the message and is not in the session yet. It is in it once the message went (`Agent.found`)."""
    agent.found = set(agent.given)
    return await asyncio.to_thread(handover.earlier, agent.record.state_dir, session, text, agent.found)


async def with_earlier(agent: Any, text: str) -> str:
    """A later message of the owner's, with what matches it of the part of the conversation that was set aside."""
    session = agent.ready.session_id
    if agent.record is None or not session:
        return text
    if agent.asked != session:  # one reopened may have started from a handover in an earlier window
        agent.asked, agent.given = session, None
        if agent.trace is not None and await asyncio.to_thread(handover.was_set_aside, agent.trace.state_dir, session):
            agent.given = set()
    if agent.given is None:
        return text
    return handover.marked(text, await _found(agent, session, text))


async def fresh_start(agent: Any, text: str, tell: Callable[[Any], None],
                      hold: Callable[[handover.Clearing | None], None]) -> str:
    """The message as typed, or, when the handover's decision says so, the handover and the message after Claude Code's
    session was started again with `/clear`. `hold` is given the clear while it is on its way, so its turn is never
    shown, and None once it is over. The model, effort and mode stay."""
    ready, trace, work = agent.ready, agent.trace, agent.record
    try:
        await asyncio.gather(asyncio.to_thread(trace.writer.flush, handover.JOIN_WAIT_SECONDS),
                             asyncio.to_thread(work.writer.flush, handover.JOIN_WAIT_SECONDS))
        plan = await asyncio.to_thread(
            handover.plan, work.state_dir, trace.state_dir, ready.session_id, text, route=handover.ROUTE,
            setting=True, record_on=True, tracing_on=True, now=time.time(), cwd=agent.options.cwd,
            warm=agent.options.fresh_start_warm)
    except handover.Unreadable:
        tell(Notice(handover.NOT_READ))
        return text
    except Exception:  # noqa: BLE001 - no fresh start is ever a reason not to send: it goes as typed
        return text
    if plan is None:
        return await with_earlier(agent, text)
    clearing = handover.Clearing(plan.old_session)
    hold(clearing)
    try:
        try:
            await agent.orchestrator.send(handover.CLEAR)
        except OrchestratorError as exc:
            tell(Notice(handover.NO_CLEAR.format(why=str(exc) or type(exc).__name__)))
            return text
        # Sent before the clear's turn ends, the message would go into the new session with no handover, or be
        # refused while that turn runs: it waits, for a bound, or until Esc; then the clear's turn is stopped.
        if not await _clear_ended(clearing, handover.CLEAR_WAIT_SECONDS) and not clearing.stop.is_set():
            tell(Notice(handover.CLEAR_LATE.format(seconds=round(handover.CLEAR_WAIT_SECONDS))))
            await _clear_ended(clearing, handover.CLEAR_LATE_SECONDS)
        given_up = not clearing.ended.is_set()
        if given_up:
            try:
                await agent.orchestrator.interrupt()
            except OrchestratorError:
                pass  # the send below says what is wrong
            # Claude Code ends a stopped turn itself after its own bound (`stop_bound`): waited past, so the
            # message is not sent into a turn that is still running.
            bound = getattr(agent.orchestrator, "stop_bound", 0.0) + handover.CLEAR_STOP_SECONDS
            await _clear_ended(clearing, max(handover.CLEAR_STOP_SECONDS, bound), esc=False)
        if agent.ended or clearing.lost:
            return text  # the session ended meanwhile, and the send says so
        if clearing.new_session is None or not clearing.ended.is_set():  # the second: its turn would not even stop
            why = handover.CLEAR_GIVEN_UP if given_up else "Claude Code started no new session"
            tell(Notice(handover.NO_CLEAR.format(why=why)))
            return text
        filed = await asyncio.to_thread(handover.ensure_joined, work.state_dir, clearing.new_session, plan.conversation,
                                        writer=work.writer, model=ready.model,
                                        tell=_tell_for(agent, clearing.new_session))
        for what, value in (("model", ready.model), ("effort", ready.effort), ("mode", ready.mode)):
            if value and getattr(agent.ready, what) != value:  # each on its own: one refused leaves the others put back
                try:
                    await getattr(agent.orchestrator, f"set_{what}")(value)
                except OrchestratorError as exc:
                    tell(CallFailed(f"set_{what}", str(exc)))
        trace.fresh_start(plan.set_aside, len(plan.handover))
        tell(Notice(plan.notice(filed)))
        return plan.message(text, await _earlier(agent, clearing.new_session, text) if filed else None)
    finally:
        hold(None)


async def _clear_ended(clearing: handover.Clearing, seconds: float, *, esc: bool = True) -> bool:
    """Whether the clear's turn ended within `seconds`; with `esc`, the wait ends at once when Esc gave it up."""
    waits = [asyncio.ensure_future(clearing.ended.wait())]
    if esc:
        waits.append(asyncio.ensure_future(clearing.stop.wait()))
    try:
        await asyncio.wait(waits, timeout=seconds, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for wait in waits:
            wait.cancel()
    return clearing.ended.is_set()

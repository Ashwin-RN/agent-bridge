"""What must not cross from one conversation to the next, be taken for sent when it was not, or stop abc's start."""

import asyncio
import dataclasses
import sys

import pytest

from agent_bridge.chat import handover
from agent_bridge.chat.contract import Activity, Cleared, OrchestratorError, SessionReady, TurnEnded
from agent_bridge.chat.history import History
from agent_bridge.chat.scripted import ScriptedOrchestrator
from test_session import Starter, make, ready, sent, turn  # noqa: F401 - `make` is a fixture
from test_session_fresh_start import (  # noqa: F401 - `state` and `project` are fixtures
    ASK, S1, Recorded, claude_ready, cold, clear_turn, idle, opened, project, said, seed_record, state)

LATER = "What was the retry limit of the uploader for the slow bucket?"


async def test_a_damaged_character_in_the_history_costs_that_line_alone(tmp_path):
    path = tmp_path / "history.jsonl"
    path.write_bytes(b'{"text": "before"}\n{"text": "da\xffmaged"}\n{"text": "after"}\n')
    history = History(path)
    assert history.entries[0] == "before" and history.entries[-1] == "after"
    history.add("one more")
    assert History(path).entries[-1] == "one more"


@pytest.mark.parametrize("sessions", [True, False])  # whether the route starts a session of its own for it
async def test_a_shell_command_still_running_at_a_clear_gives_nothing_to_the_new_conversation(
    make, tmp_path, sessions,  # noqa: F811
):
    first = dataclasses.replace(ready(sessions=sessions), cwd=str(tmp_path))
    agent = ScriptedOrchestrator(first, [turn(), turn()])
    one, window = await make(Starter(tmp_path, claude=[agent]))
    await window.until(SessionReady)
    (tmp_path / "late.py").write_text("import time; time.sleep(1.5); print('said-late')", encoding="utf-8")
    await one.submit(f'!{"& " if sys.platform == "win32" else ""}"{sys.executable}" late.py')
    await one.submit("/clear")
    await window.until(Cleared)
    assert one.shell is not None  # it runs on: only what it says is of the conversation left
    late = await window.until(lambda e: isinstance(e, Activity) and e.event.kind == "command_result")
    assert "said-late" in late.event.output
    await one.submit("hello")
    await window.until(TurnEnded)
    assert sent(agent)[-1] == "hello"
    await one.close()


async def test_what_was_found_for_a_message_that_did_not_go_is_found_for_the_next_try(state, project, tmp_path):  # noqa: F811
    seed_record(state, project)
    cold(state)
    agent = ScriptedOrchestrator(claude_ready(S1, project), [clear_turn(project), *(said("ok", f"t{n}") for n in range(3))])
    one, window = await opened(tmp_path, Recorded(state, project, agent))
    await one.submit(ASK)
    await idle(one, agent, 2)
    one.agent.given = set()  # nothing of the earlier session is in this one yet
    real, tried = agent.send, []

    async def refuses_once(text, attachments=()):
        tried.append(text)
        if len(tried) == 1:
            raise OrchestratorError("not now")
        await real(text, attachments)

    agent.send = refuses_once
    try:
        await one.submit(LATER)
    except OrchestratorError:
        pass
    await one.submit(LATER)
    await idle(one, agent, 3)
    assert handover.EARLIER in tried[0] and tried[1] == tried[0]
    await one.submit(LATER + " Again?")
    await until_sent(tried, 3)
    assert handover.EARLIER not in tried[2]  # and once it went, it is not given twice
    await one.close()


async def test_a_message_that_fails_right_after_a_fresh_start_leaves_the_new_session_open_to_what_was_set_aside(
        state, project, tmp_path):  # noqa: F811
    seed_record(state, project)
    cold(state)
    agent = ScriptedOrchestrator(claude_ready(S1, project), [clear_turn(project), *(said("ok", f"t{n}") for n in range(3))])
    one, window = await opened(tmp_path, Recorded(state, project, agent))
    real, tried = agent.send, []

    async def refuses_once(text, attachments=()):
        if not text.startswith("/clear"):
            tried.append(text)
            if len(tried) == 1:
                raise OrchestratorError("not now")
        await real(text, attachments)

    agent.send = refuses_once
    try:
        await one.submit(ASK)
    except OrchestratorError:
        pass
    await until_sent(tried, 1)
    assert one.agent.asked != S1 and one.agent.given == set()
    await one.submit(LATER)
    await until_sent(tried, 2)
    assert handover.EARLIER in tried[1]
    await one.close()


async def until_sent(tried, count):
    async with asyncio.timeout(8):
        while len(tried) < count:
            await asyncio.sleep(0.02)

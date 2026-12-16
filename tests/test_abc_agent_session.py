"""abc's own sub-agents in the window's conversation (`session.py` with `chat/agents/`): a lead on `ScriptedOrchestrator`
and its jobs on scripted routes. What the window is told, what the lead is sent, and how a lead is started. No real
CLI is started."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any

import pytest
from test_abc_agent_manager import ALLOW, DENY, Routes, request
from test_abc_agent_manager import ready as job_ready
from test_abc_agent_manager import turn as job_turn
from test_session import READY, Starter, Window, ready, sent, turn
from test_surface import _settings

from agent_bridge.chat import cli, record_cli
from agent_bridge.chat.agents import replies, wire
from agent_bridge.chat.agents.routes import LEAD_NOTE
from agent_bridge.chat.contract import (
    ApprovalRequested, Notice, OrchestratorError, SessionOptions, SessionReady, SteerDelivered, TaskActivity,
    TaskUpdated, TurnEnded, TurnStarted, UserMessage)
from agent_bridge.chat.history import History
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.chat.session import TOLD_GATHER, Session
from agent_bridge.chat.settings import Settings


@pytest.fixture
def make(tmp_path):
    made = []

    async def start(starter, **asked):
        one = Session(starter, "claude", Settings(path=None), History(tmp_path / "history.jsonl"), tmp_path / "state",
                      **asked)
        window = Window(one)
        await one.start()
        made.append(one)
        return one, window

    return start


def jobs_on(one: Session, tmp_path: Path, **scripts: list[Any]) -> Routes:
    """The session's jobs run on these scripted routes."""
    routes = Routes(**scripts)
    one.jobs.make, one.jobs.routes, one.jobs._settings = routes, ("claude", "codex"), _settings(tmp_path)
    return routes


def job_route(answer: str = "Found it.", *, steer: bool = False, delay: float = 0.0) -> ScriptedOrchestrator:
    return ScriptedOrchestrator(job_ready("dontAsk", steer=steer), [job_turn("t1", answer)], delay=delay)


async def until(test, seconds: float = 3.0) -> None:
    for _ in range(int(seconds / 0.01)):
        if test():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("never came")


# --- the lead and the window ---


async def test_the_lead_gets_the_windows_address_and_it_answers_until_the_session_closes(make, tmp_path):
    lead = ScriptedOrchestrator(READY)
    one, window = await make(Starter(tmp_path, claude=[lead]))
    await window.until(SessionReady)
    env = lead.calls[0].args[0].env
    reply = await asyncio.to_thread(wire.request, env[wire.ADDR_ENV], env[wire.TOKEN_ENV], "list", {}, cwd=str(tmp_path),
                                    timeout=5)
    assert reply["ok"] and "No jobs" in reply["text"]
    await one.close()
    with pytest.raises(wire.WireError):
        await asyncio.to_thread(wire.request, env[wire.ADDR_ENV], env[wire.TOKEN_ENV], "list", {}, cwd=str(tmp_path),
                                timeout=5)


async def test_a_jobs_events_reach_the_window_worded_with_its_brief_as_a_message_and_stop_task_stops_it(
        make, tmp_path):
    one, window = await make(Starter(tmp_path, claude=[ScriptedOrchestrator(READY)]))
    await window.until(SessionReady)
    slow = job_route(delay=5.0)
    jobs_on(one, tmp_path, claude=[slow])
    job = await one.jobs.start(request(tmp_path))
    await window.until(TaskActivity(job.id, UserMessage("Review it.")))
    rows = [e for e in window.of(TaskUpdated) if e.task_id == job.id]
    assert rows[0].kind == "agent" and rows[-1].messages
    await one.stop_task(job.id)
    await window.until(lambda e: isinstance(e, TaskUpdated) and e.task_id == job.id and e.state == "stopped")
    assert "interrupt" in [c.name for c in slow.calls] or "close" in [c.name for c in slow.calls]
    await one.close()


async def test_what_an_edit_job_asks_reaches_the_window_named_for_it_and_the_answer_goes_back(make, tmp_path):
    ask = ApprovalRequested("q1", "command", "Run make", (ALLOW, DENY), heading="Run make?")
    route = ScriptedOrchestrator(job_ready("acceptEdits"), [[TurnStarted("t1"), ask, TurnEnded("t1")]])
    one, window = await make(Starter(tmp_path, claude=[ScriptedOrchestrator(READY)]))
    await window.until(SessionReady)
    jobs_on(one, tmp_path, claude=[route])
    job = await one.jobs.start(request(tmp_path, mode="edit", kind="build", name="builder"))
    asked = await window.until(ApprovalRequested)
    assert asked.request_id == f"{job.id}:q1" and asked.heading == f"builder ({job.id}): Run make?"
    await one.answer(asked.request_id, "yes")
    await until(lambda: [c.args for c in route.calls if c.name == "answer"] == [("q1", "yes")])
    await one.close()


async def test_a_message_to_a_job_shows_in_its_conversation_and_only_one_that_did_not_simply_go_says_so(
        make, tmp_path):
    lead = ScriptedOrchestrator(READY, [turn("a"), turn("b"), turn("c")])
    one, window = await make(Starter(tmp_path, claude=[lead]))
    await window.until(SessionReady)
    route = ScriptedOrchestrator(job_ready("dontAsk"), [job_turn("t1", "One."), job_turn("t2", "Two."),
                                                        job_turn("t3", "Three.")])
    jobs_on(one, tmp_path, claude=[route])
    job = await one.jobs.start(request(tmp_path))
    await one.tell_task(job.id, "Too soon.")
    said = await window.until(Notice)
    assert "has not started its run yet" in said.text
    await window.until(TaskActivity(job.id, UserMessage("Too soon.")))
    await until(lambda: one.jobs.jobs[job.id].state == "ended" and not one.jobs.jobs[job.id].run_open)
    notices = len(window.of(Notice))
    await one.tell_task(job.id, "Look at b.py too.")
    await window.until(TaskActivity(job.id, UserMessage("Look at b.py too.")))
    assert [n for n in window.of(Notice)[notices:] if not n.text.startswith("abc agent:")] == []  # the lead's aside
    assert "Look at b.py too." in one.history.entries
    await one.close()


# --- the lead is told when a job's run ends ---


async def test_an_idle_lead_is_told_in_a_turn_of_its_own_once_for_jobs_that_end_together(make, tmp_path):
    lead = ScriptedOrchestrator(READY, [turn("told")])
    one, window = await make(Starter(tmp_path, claude=[lead]))
    await window.until(SessionReady)
    jobs_on(one, tmp_path, claude=[job_route(), job_route("Also.")])
    first = await one.jobs.start(request(tmp_path, name="one"))
    second = await one.jobs.start(request(tmp_path, name="two"))
    await window.until(TurnEnded)
    [line] = sent(lead)
    assert line.startswith("abc agent: jobs ended:") and first.id in line and second.id in line
    assert Notice(line) in window.told and UserMessage(line) not in window.told
    assert line not in one.history.entries
    await one.close()


async def test_a_lead_in_a_turn_that_takes_steering_is_told_in_it(make, tmp_path):
    lead = ScriptedOrchestrator(ready(steer=True), [turn("busy")], delay=1.0)
    one, window = await make(Starter(tmp_path, claude=[lead]))
    await window.until(SessionReady)
    await one.submit("Work on it.")
    await window.until(TurnStarted)
    jobs_on(one, tmp_path, claude=[job_route()])
    job = await one.jobs.start(request(tmp_path))
    await until(lambda: [c for c in lead.calls if c.name == "steer"])
    [steer] = [c for c in lead.calls if c.name == "steer"]
    assert steer.args[1] == replies.ended([one.jobs.jobs[job.id]])
    lead.push(SteerDelivered(steer.args[0]))
    await window.until(Notice(steer.args[1]))
    assert sent(lead) == ["Work on it."]
    await one.close()


async def test_a_lead_that_waits_for_the_job_or_has_read_it_is_not_told(make, tmp_path):
    lead = ScriptedOrchestrator(READY, [turn("told")])
    one, window = await make(Starter(tmp_path, claude=[lead]))
    await window.until(SessionReady)
    jobs_on(one, tmp_path, claude=[job_route()])
    job = await one.jobs.start(request(tmp_path))
    await one.jobs.settle(job.id, 5)  # `abc agent read --wait`
    await asyncio.sleep(TOLD_GATHER * 3)
    assert sent(lead) == []
    await one.close()


async def test_the_users_own_queued_message_goes_before_the_line_for_the_lead(make, tmp_path):
    lead = ScriptedOrchestrator(READY, [turn("a"), turn("b"), turn("c")], delay=0.6)
    one, window = await make(Starter(tmp_path, claude=[lead]))
    await window.until(SessionReady)
    await one.submit("first")
    jobs_on(one, tmp_path, claude=[job_route()])
    job = await one.jobs.start(request(tmp_path))
    await one.submit("mine")
    await window.until(TurnEnded, 3, seconds=8)
    assert sent(lead) == ["first", "mine", replies.ended([one.jobs.jobs[job.id]])]
    await one.close()


# --- conversations left ---


async def test_clear_stops_the_conversations_jobs_and_a_move_keeps_them_for_the_new_lead(make, tmp_path):
    claude, codex = ScriptedOrchestrator(ready(sessions=True)), ScriptedOrchestrator(READY)
    one, window = await make(Starter(tmp_path, claude=[claude], codex=[codex]))
    await window.until(SessionReady)
    left, kept = job_route(delay=5.0), job_route(delay=5.0)
    jobs_on(one, tmp_path, claude=[left, kept])
    gone = await one.jobs.start(request(tmp_path, name="gone"))
    await window.until(TaskActivity(gone.id, UserMessage("Review it.")))
    await one.submit("/clear")
    await until(lambda: not one.jobs.jobs and "close" in [c.name for c in left.calls])
    stays = await one.jobs.start(request(tmp_path, name="stays"))
    await window.until(TaskActivity(stays.id, UserMessage("Review it.")))
    await one.move("codex")
    await until(lambda: one.agent.name == "codex")
    assert list(one.jobs.jobs) == [stays.id] and stays.id in one.tasks.known
    assert "close" not in [c.name for c in kept.calls]
    assert codex.calls[0].args[0].env[wire.ADDR_ENV] == claude.calls[0].args[0].env[wire.ADDR_ENV]
    await one.close()


# --- how a lead is started ---


def test_a_lead_of_the_window_reaches_abc_agent_and_its_other_ways_to_start_sub_agents_are_off(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(tmp_path / "state"))
    options = cli.lead_options(SessionOptions(cwd=".", env={"PATH": "elsewhere"}))
    assert not options.bridge_server and not options.own_agents and options.agents_note == LEAD_NOTE
    first = options.env["PATH"].split(os.pathsep)[0]
    assert Path(first) == (tmp_path / "state" / record_cli.BIN).resolve() and (Path(first) / "abc.cmd").is_file()


def test_claude_code_as_a_lead_is_told_of_abc_agent_and_has_neither_its_agent_tool_nor_the_bridges_tools():
    from agent_bridge.chat import claude

    args = claude.build_args(SessionOptions(cwd=".", bridge_server=False, own_agents=False, agents_note="NOTE"))
    denied = [word for word in args if word.startswith("--disallowedTools")]
    words = (denied[0].partition("=")[2] or args[args.index(denied[0]) + 1]).split(",")
    assert claude.AGENT_TOOL in words and claude.BRIDGE_TOOLS in words
    assert args[args.index(claude.APPEND_SYSTEM_PROMPT_FLAG) + 1] == "NOTE"
    plain = claude.build_args(SessionOptions(cwd="."))
    assert claude.AGENT_TOOL not in " ".join(plain) and "NOTE" not in plain


async def test_codex_as_a_lead_is_told_of_abc_agent_after_the_owners_instructions_and_has_no_agents_of_its_own(
        tmp_path):
    from test_chat_codex import Session as CodexSession
    from test_chat_codex import _steps
    from test_chat_step4_round2 import config, with_config_read

    from agent_bridge.chat.codex import NO_OWN_AGENTS

    s = CodexSession(tmp_path, with_config_read(_steps("stream"), result=config("Mine.")))
    await s.ready(own_agents=False, agents_note="NOTE")
    argv = s.records("start")[0]["argv"]
    assert NO_OWN_AGENTS in [value for flag, value in zip(argv, argv[1:]) if flag == "-c"]
    [start] = s.params("thread/start")
    assert start["developerInstructions"] == "Mine.\n\nNOTE"
    await s.close()


async def test_agy_as_a_lead_is_told_of_abc_agent_in_its_sessions_instructions(tmp_path):
    from test_chat_agy import AgySession

    s = AgySession(tmp_path, "new_session")
    await s.ready(agents_note="NOTE", share_note=False)
    [opened] = s.params("session/new")
    assert opened["_meta"]["antigravity"]["systemPrompt"]["append"] == "NOTE"
    await s.close()


async def test_a_lead_kept_off_the_loopback_reaches_the_window_through_files_in_its_working_folder(make, tmp_path):
    lead = ScriptedOrchestrator(READY)
    one, window = await make(Starter(tmp_path, claude=[lead]))
    await window.until(SessionReady)
    env = lead.calls[0].args[0].env
    drop = Path(env[wire.DROP_ENV])
    assert drop.parent == tmp_path and (drop / ".gitignore").read_text(encoding="utf-8") == "*\n"
    reply = await asyncio.to_thread(wire.request, "tcp:127.0.0.1:1", env[wire.TOKEN_ENV], "list", {}, cwd=str(tmp_path),
                                    timeout=5, drop=str(drop))
    assert reply["ok"] and "No jobs" in reply["text"] and list(drop.iterdir()) == [drop / ".gitignore"]
    await one.close()
    assert not drop.exists()

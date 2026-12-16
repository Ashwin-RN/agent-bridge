"""Usage, `/jobs`, `/update` and moves to another agent in the conversation behind abc's window (`session.py`): the
limits a read and a push leave, `/usage`'s lines about abc's own record (`Session.counts`), and when a conversation goes
with a move. Against `ScriptedOrchestrator`; the record and trace are real, in a temp state folder. These carry over
what the old window's usage, trace, scores and agent-switch tests checked of this side."""

import asyncio
import dataclasses
import types

import pytest

from agent_bridge.chat import carry, fresh, session as session_mod, trace
from agent_bridge.chat.contract import (
    CallFailed, Notice, OrchestratorError, RateLimit, SessionEnded, SessionOptions, SessionReady, TaskUpdated,
    TurnEnded, TurnStarted, UsageUpdated)
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.chat.settings import load_settings
from test_session import READY, Starter, make, ready, sent, turn, until_true  # noqa: F401 - `make` is a fixture

FIVE, WEEK = RateLimit("five_hour", 12.4, label="5-hour session"), RateLimit("seven_day", 3.0, label="weekly")
ANSWER = UsageUpdated(limits=(FIVE, WEEK), answers="read_limits")


async def started(make, tmp_path, agent, **asked):
    one, window = await make(Starter(tmp_path, claude=[agent]), **asked)
    await window.until(SessionReady)
    return one, window


def calls(agent, name):
    return [call.args for call in agent.calls if call.name == name]


# --- the limits ---


async def test_a_limits_read_refused_at_the_call_or_failed_later_is_said_with_the_routes_line(make, tmp_path):
    agent = ScriptedOrchestrator(READY)  # its `limits` None: the route reports none
    one, window = await started(make, tmp_path, agent)
    with pytest.raises(OrchestratorError, match="This session reports no limits."):
        await one.read_limits()
    await one.close()
    failing = ScriptedOrchestrator(READY, limits=[CallFailed("read_limits", "The limits were not read.")])
    two, window = await started(make, tmp_path, failing)
    await two.read_limits()
    assert await window.until(CallFailed) == CallFailed("read_limits", "The limits were not read.")
    await two.close()


async def test_a_second_read_while_the_first_is_out_is_refused_as_busy_and_the_answer_comes_once(make, tmp_path):
    agent = ScriptedOrchestrator(READY, limits=[])
    one, window = await started(make, tmp_path, agent)
    await one.read_limits()
    with pytest.raises(OrchestratorError, match="being read already"):
        await one.read_limits()
    agent.push(ANSWER)
    assert await window.until(UsageUpdated) == ANSWER
    await one.close()


async def test_a_read_answer_replaces_the_limits_and_a_push_merges_by_name_also_across_a_clear(make, tmp_path):
    old = RateLimit("seven_day_opus", 80.0)
    agent = ScriptedOrchestrator(ready(sessions=True), limits=[])
    one, window = await started(make, tmp_path, agent)
    agent.push(UsageUpdated(limits=(old,)))
    await window.until(UsageUpdated)
    await one.read_limits()
    await one.submit("/clear")  # the read is still out
    await window.until(SessionReady, 2)
    assert list(one.limits) == ["seven_day_opus"]  # the account's: kept over a clear
    agent.push(ANSWER)
    await window.until(UsageUpdated, 2)
    assert list(one.limits) == ["five_hour", "seven_day"]  # the read's whole list, the window it does not name gone
    agent.push(UsageUpdated(limits=(RateLimit("five_hour", 20.0), old)))
    await window.until(UsageUpdated, 3)
    assert list(one.limits) == ["five_hour", "seven_day", "seven_day_opus"]
    assert one.limits["five_hour"].used_percent == 20.0
    await one.close()


async def test_after_the_session_ended_nothing_is_asked_for_the_limits(make, tmp_path):
    agent = ScriptedOrchestrator(ready(context_meter=True), limits=[ANSWER])
    one, window = await started(make, tmp_path, agent)
    agent.push(UsageUpdated(limits=(FIVE,), context_used=1000, context_size=10_000), SessionEnded("exited", 0))
    await window.until(SessionEnded)
    with pytest.raises(OrchestratorError, match=session_mod.ENDED):
        await one.read_limits()
    assert calls(agent, "read_limits") == [] and calls(agent, "refresh_usage") == []
    await one.close()


# --- /usage's lines about abc's own record ---


class Traced(Starter):
    """The command line's side, with abc's trace of the session as `cli.session_trace` attaches it, or the line that
    says why there is none."""

    def __init__(self, *args, state=None, off=None, **kw):
        super().__init__(*args, **kw)
        self.state, self.off = state, off

    def open(self, agent, **asked):
        made = super().open(agent, **asked)
        if self.state is not None:
            made.trace = trace.SessionTrace(self.state, route="agy", options=SessionOptions(cwd=self.cwd))
            made.trace.attach(made.orchestrator)
        made.trace_off = self.off
        return made


async def test_usage_counts_this_sessions_model_calls_from_abcs_own_record(make, tmp_path, monkeypatch):
    from agent_bridge.chat import cli

    state = tmp_path / "state"
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(state))
    assert cli.main(["migrate", "--apply"]) == 0 and trace.recording(state)
    done = [TurnStarted("t1"), TurnEnded("t1", usage={"input_tokens": 900, "output_tokens": 12})]
    agent = ScriptedOrchestrator(dataclasses.replace(READY, orchestrator="agy"), [done])
    one, window = await make(Traced(tmp_path, state=state, claude=[agent]))
    await window.until(SessionReady)
    await one.submit("hello")
    await window.until(TurnEnded)
    await until_true(lambda: one.agent.trace.rows and one.agent.trace.rows[-1].kind == "usage")
    text = " ".join(" ".join(await one.counts()).split())
    assert "Tracing this session, counts only; savings are estimates" in text
    assert "Model calls: 1" in text and "900 new input" in text and "12 written" in text
    assert max(len(line) for line in await one.counts()) <= trace.WIDTH
    await one.close()


async def test_usage_says_in_one_line_that_tracing_is_not_recording_or_is_off_by_its_setting(make, tmp_path):
    from agent_bridge.chat import cli

    one, window = await make(Traced(tmp_path, claude=[ScriptedOrchestrator(READY)]))
    await window.until(SessionReady)
    assert await one.counts() == (f"  Tracing  {trace.NOT_RECORDING}",)
    await one.close()
    off = cli.trace_off_line(SessionOptions(cwd=str(tmp_path), tracing=False))
    two, window = await make(Traced(tmp_path, off=off, claude=[ScriptedOrchestrator(READY)]))
    await window.until(SessionReady)
    (line,) = await two.counts()
    assert "off" in line and "--tracing on" in line and '"tracing": "on"' in line
    assert "not recording" not in line and "Model calls" not in line
    await two.close()


# --- /jobs and /update ---


async def test_jobs_shows_where_each_kind_goes_and_gives_one_another_model_and_back(make, tmp_path):
    from agent_bridge import pick
    from test_scores import refresher

    (tmp_path / "chat").mkdir()
    settings = load_settings(tmp_path / "chat" / "config.json")
    found = refresher(tmp_path, None)
    await found.once()
    found.run = lambda *_: asyncio.sleep(0)
    one, window = await make(Starter(tmp_path, claude=[ScriptedOrchestrator(READY)]), settings=settings,
                             refresher=found)
    await window.until(SessionReady)

    async def said(line):
        count = len(window.of(Notice))
        await one.submit(line)
        return (await window.until(Notice, count + 1)).text

    shown = await said("/jobs")
    assert "look-up" in shown and "Luna 6 low" in shown
    assert "Saved" in await said("/jobs edit carbon high")
    assert pick.fixed(tmp_path, "edit") == ("neon", "gemini-4-carbon", "high")
    assert "your choice" in await said("/jobs")
    assert "Nothing is changed" in await said("/jobs edit unheard-of")
    assert "KIND" in await said("/jobs cooking luna")
    await said("/jobs edit auto")
    assert pick.fixed(tmp_path, "edit") is None and load_settings(tmp_path / "chat" / "config.json").problem is None
    await one.close()


async def test_update_always_installs_what_is_found_without_asking_and_is_saved(make, tmp_path):
    new = fresh.Outdated("codex", "0.9.0", "0.10.0")
    found = types.SimpleNamespace(outdated=(new,), run=lambda *_: asyncio.sleep(0), check_versions=True)
    settings = load_settings(tmp_path / "config.json")
    one, window = await make(Starter(tmp_path, claude=[ScriptedOrchestrator(READY)]), settings=settings,
                             refresher=found)
    await window.until(SessionReady)
    assert one.updates_to_install() == ()  # found, said, not done
    await one.submit("/update always")
    await window.until(lambda e: isinstance(e, Notice) and "Saved" in e.text)
    assert [u.agent for u in one.updates_to_install()] == ["codex"]
    assert load_settings(tmp_path / "config.json").updates == "always"
    await one.close()


# --- moves to another agent ---


async def test_a_conversation_goes_with_a_move_only_when_it_can_be_carried_on(make, tmp_path, monkeypatch):
    asked = []

    def resolve(state_dir, given, cwd, route, **facts):
        asked.append((given, route, facts["model"]))
        if len(asked) == 1:
            raise carry.Refused("The record is off.")

    monkeypatch.setattr(session_mod.carrying, "resolve", resolve)
    old = ScriptedOrchestrator(ready(resume=True), [turn()])
    starter = Starter(tmp_path, claude=[old], codex=[ScriptedOrchestrator(READY)])
    one, window = await make(starter)
    await window.until(SessionReady)
    await one.submit("hello")
    await window.until(TurnEnded)
    with pytest.raises(OrchestratorError, match="not moved to Codex. The record is off."):
        await one.move("codex", "sol")
    assert len(starter.opened) == 1 and "close" not in [c.name for c in old.calls]  # nothing was closed
    await one.move("codex", "sol")
    await window.until(SessionReady, 2)
    assert starter.opened[-1][1]["carry_session"] == "s1" and asked == [("s1", "codex", "sol")] * 2
    await one.close()


async def test_a_move_from_a_window_that_asks_asks_too_and_a_new_chat_carries_nothing(make, tmp_path):
    here = dataclasses.replace(READY, mode="default")
    starter = Starter(tmp_path, claude=[ScriptedOrchestrator(here)], codex=[ScriptedOrchestrator(READY)])
    one, window = await make(starter)
    await window.until(SessionReady)
    await one.move("codex", "sol", "high")
    await window.until(SessionReady, 2)
    agent, asked = starter.opened[-1]
    assert (agent, asked["model"], asked["effort"], asked["carry_session"]) == ("codex", "sol", "high", None)
    assert asked["mode"] == session_mod.models_seen.ASK_MODE.get("codex")
    await one.close()


async def test_no_move_while_a_job_runs(make, tmp_path):
    agent = ScriptedOrchestrator(ready(background_tasks=True))
    starter = Starter(tmp_path, claude=[agent], codex=[ScriptedOrchestrator(READY)])
    one, window = await make(starter)
    await window.until(SessionReady)
    agent.push(TaskUpdated("j1", "started", kind="bridge", label="scout"))
    await window.until(TaskUpdated)
    with pytest.raises(OrchestratorError, match=session_mod.NO_MOVE_TASKS):
        await one.move("codex")
    assert len(starter.opened) == 1
    await one.close()

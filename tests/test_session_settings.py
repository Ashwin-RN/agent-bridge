"""Settings in the conversation behind abc's window (`session.py`): `/fast`, the values a start took from the settings
file and the lines about them, saving a setting, and the command line's starts (`cli._Starter`). Against
`ScriptedOrchestrator`. These carry over what the old window's fast, settings and config tests checked of this side."""

import asyncio
import dataclasses

import pytest

from agent_bridge.chat import session as session_mod, settings as settings_mod
from agent_bridge.chat.contract import (
    CallFailed, Choice, ModelChoice, Notice, OrchestratorError, SessionEnded, SessionList,
    SessionOptions, SessionReady, SlashCommand, StateChanged, TurnEnded, TurnStarted, Unsupported)
from agent_bridge.chat.scripted import NEW, ScriptedOrchestrator
from agent_bridge.chat.settings import Settings
from test_session import READY, Starter, failing, make, ready, sent, turn, until_true  # noqa: F401 - `make` is a fixture

TIER = Choice("priority", "Fast", "2x speed, increased usage")


def with_fast(fast=False, tier=TIER, **caps):
    return dataclasses.replace(ready(fast=tier, **caps), fast=fast)


def calls(agent, name):
    return [call.args for call in agent.calls if call.name == name]


async def started(make, tmp_path, agent, **asked):
    one, window = await make(Starter(tmp_path, claude=[agent]), **asked)
    await window.until(SessionReady)
    return one, window


async def quiet(seconds=0.1):
    await asyncio.sleep(seconds)


# --- /fast ---


async def test_fast_alone_switches_the_tier_and_on_and_off_set_it_whatever_it_is(make, tmp_path):
    agent = ScriptedOrchestrator(with_fast(False))
    one, window = await started(make, tmp_path, agent)
    await one.submit("/fast")
    await window.until(StateChanged(fast=True))
    await one.submit("/fast")
    await window.until(StateChanged(fast=False), 1)
    await one.submit("/fast on")
    await one.submit("/fast OFF")
    assert calls(agent, "set_fast") == [(True,), (False,), (True,), (False,)] and sent(agent) == []
    await one.close()


async def test_fast_where_the_session_has_no_tier_says_so_and_calls_nothing(make, tmp_path):
    agent = ScriptedOrchestrator(with_fast(None, tier=None))
    one, window = await started(make, tmp_path, agent)
    for line in ("/fast", "/fast on"):
        with pytest.raises(OrchestratorError, match=session_mod.NO_FAST):
            await one.submit(line)
    assert calls(agent, "set_fast") == []
    await one.close()


async def test_a_tier_still_on_where_none_is_offered_can_be_turned_off_and_not_on(make, tmp_path):
    agent = ScriptedOrchestrator(with_fast(True, tier=None))
    one, window = await started(make, tmp_path, agent)
    with pytest.raises(OrchestratorError, match=session_mod.NO_FAST):
        await one.submit("/fast on")
    await one.submit("/fast")
    await window.until(StateChanged(fast=False))
    with pytest.raises(OrchestratorError, match=session_mod.NO_FAST):  # off now, and none offered
        await one.submit("/fast")
    assert calls(agent, "set_fast") == [(False,)] and not window.of(CallFailed)
    await one.close()


async def test_where_abc_has_no_tier_the_sessions_own_fast_command_is_run_as_its_other_commands_are(make, tmp_path):
    commands = (SlashCommand("fast", "The agent's own fast mode"),)
    agent = ScriptedOrchestrator(dataclasses.replace(with_fast(None, tier=None, run_command=True),
                                                     slash_commands=commands))
    one, window = await started(make, tmp_path, agent)
    await one.submit("/fast on")
    await until_true(lambda: calls(agent, "run_command") or sent(agent), seconds=1.0)
    assert calls(agent, "run_command") == [("fast", "on")] and sent(agent) == [] and not calls(agent, "set_fast")
    await one.close()


async def test_abcs_fast_wins_over_a_session_command_of_that_name_where_a_tier_is_offered(make, tmp_path):
    commands = (SlashCommand("fast", "The agent's own fast mode"),)
    agent = ScriptedOrchestrator(dataclasses.replace(with_fast(False, run_command=True), slash_commands=commands))
    one, window = await started(make, tmp_path, agent)
    await one.submit("/fast on")
    assert calls(agent, "set_fast") == [(True,)] and not calls(agent, "run_command")
    await one.close()


async def test_fast_with_another_word_is_refused_and_calls_nothing(make, tmp_path):
    agent = ScriptedOrchestrator(with_fast(False))
    one, window = await started(make, tmp_path, agent)
    with pytest.raises(OrchestratorError, match=session_mod.FAST_TAKES):
        await one.submit("/fast now")
    assert calls(agent, "set_fast") == []
    await one.close()


async def test_a_refused_switch_is_told_or_raised_and_the_tier_stays(make, tmp_path):
    agent = ScriptedOrchestrator(with_fast(False), fast_fails="Codex did not turn the faster tier on: not on this plan")
    one, window = await started(make, tmp_path, agent)
    await one.submit("/fast")
    await window.until(CallFailed("set_fast", "Codex did not turn the faster tier on: not on this plan"))
    assert one.agent.ready.fast is False and not window.of(StateChanged)
    await one.close()
    line = "Fast is off. Codex is on its flex service tier, which /fast leaves as it is."
    other = ScriptedOrchestrator(with_fast(False))

    async def refuse(on):
        raise Unsupported(line)

    other.set_fast = refuse
    two, window = await started(make, tmp_path, other)
    with pytest.raises(OrchestratorError) as refused:
        await two.submit("/fast off")
    assert str(refused.value) == line and two.agent.ready.fast is False
    await two.close()


async def test_a_tier_the_agent_changed_by_itself_or_a_new_session_sets_is_the_one_switched_from(make, tmp_path):
    agent = ScriptedOrchestrator(with_fast(True, sessions=True))
    one, window = await started(make, tmp_path, agent)
    agent.push(StateChanged(fast=False))
    await window.until(StateChanged(fast=False))
    assert one.agent.ready.fast is False
    await one.submit("/fast")
    assert calls(agent, "set_fast") == [(True,)]
    agent.switches[NEW] = [dataclasses.replace(with_fast(False, sessions=True), session_id="s2")]
    await one.submit("/clear")
    await window.until(lambda e: isinstance(e, SessionReady) and e.session_id == "s2")
    await one.submit("/fast")
    assert calls(agent, "set_fast")[-1] == (True,)
    await one.close()


async def test_fast_before_the_session_is_ready_says_it_is_starting_and_calls_nothing(make, tmp_path):
    from agent_bridge.chat.history import History
    from agent_bridge.chat.session import Session
    from test_session import Window

    gate = asyncio.Event()
    agent = ScriptedOrchestrator(with_fast(False))
    start = agent.start

    async def later(options):
        await gate.wait()
        await start(options)

    agent.start = later
    one = Session(Starter(tmp_path, claude=[agent]), "claude", Settings(path=None), History(tmp_path / "h.jsonl"),
                  tmp_path / "state")
    Window(one)
    starting = asyncio.create_task(one.start())
    await quiet(0.05)
    for line in ("/fast", "/fast on"):
        with pytest.raises(OrchestratorError, match=session_mod.FAST_STARTING):
            await one.submit(line)
    assert calls(agent, "set_fast") == []
    gate.set()
    await starting
    await one.close()


# --- values the start took from the settings file ---


class Saving(Starter):
    """The command line's side, with the saved values in the options it starts with, as `cli._Starter` puts them."""

    def open(self, agent, **asked):
        saved = dict(self.saved.get(agent, {}))
        made = super().open(agent, **asked)
        made.options = SessionOptions(cwd=self.cwd, **saved)
        return made


async def test_a_saved_value_the_agent_refuses_is_said_once_to_come_from_the_settings_file(make, tmp_path):
    for call, key, value in (("set_model", "model", "m1"), ("set_effort", "effort", "e1"), ("set_mode", "mode", "plan")):
        agent = ScriptedOrchestrator(READY)
        one, window = await make(Starter(tmp_path, saved={"claude": {key: value}}, claude=[agent]))
        await window.until(SessionReady)
        agent.push(CallFailed(call, f"no {key} {value}"), CallFailed(call, f"no {key} {value}"), Notice("after"))
        await window.until(Notice("after"))
        line = session_mod.SAVED_REFUSED.format(what=key, value=value)
        assert window.of(Notice).count(Notice(line)) == 1 and len(window.of(CallFailed)) == 2, key
        await one.close()


async def test_a_model_the_owner_picked_in_the_window_is_not_said_to_come_from_the_settings_file(make, tmp_path):
    agent = ScriptedOrchestrator(READY)
    one, window = await make(Starter(tmp_path, saved={"claude": {"model": "m1"}}, claude=[agent]))
    await window.until(SessionReady)
    await one.submit("/model small")
    agent.push(CallFailed("set_model", "no model small"), Notice("after"))
    await window.until(Notice("after"))
    assert not [n for n in window.of(Notice) if "settings file" in n.text]
    await one.close()


async def test_only_a_first_turn_that_fails_with_saved_values_says_so_and_once(make, tmp_path):
    fails = [TurnStarted("t1"), TurnEnded("t1", "failed", "no such model")]
    again = [TurnStarted("t2"), TurnEnded("t2", "failed", "still no")]
    line = session_mod.SAVED_TURN_FAILED.format(values="model m1 and effort e1")
    for saved, turns, said in (({"model": "m1", "effort": "e1", "mode": "plan"}, [fails, again], 1),
                               ({"model": "m1", "effort": "e1"}, [turn("t1"), again], 0),
                               ({}, [fails, again], 0)):
        agent = ScriptedOrchestrator(READY, turns)
        one, window = await make(Starter(tmp_path, saved={"claude": saved}, claude=[agent]))
        await window.until(SessionReady)
        await one.submit("go")
        await window.until(TurnEnded)
        await one.submit("again")
        await window.until(TurnEnded, 2)
        assert window.of(Notice).count(Notice(line)) == said, saved
        assert not [n for n in window.of(Notice) if "saved" in n.text and n.text != line], saved
        await one.close()


async def test_a_failed_start_shows_the_line_about_the_saved_agent_and_the_lines_handed_over(make, tmp_path):
    class Noting(Starter):
        def open(self, agent, **asked):
            made = super().open(agent, **asked)
            made.failed_note = "abc started codex because it is the default agent saved."
            made.notices = ("a line from the start",)
            return made

    one, window = await make(Noting(tmp_path, claude=[failing("no model m1")]))
    await window.until(SessionEnded)
    assert window.of(Notice) == [Notice("abc started codex because it is the default agent saved."),
                                 Notice("a line from the start")]
    await one.close()
    agent = ScriptedOrchestrator(READY)
    two, window = await make(Noting(tmp_path, claude=[agent]))
    await window.until(SessionReady)
    await window.until(Notice("a line from the start"))  # handed over lines show once the session is ready
    agent.push(SessionEnded("failed_to_start", None, "it went away"))
    await window.until(SessionEnded)
    assert window.of(Notice) == [Notice("a line from the start")]
    await two.close()


async def test_a_session_picked_before_the_start_keeps_its_own_model_and_effort_and_a_new_one_takes_the_saved(
        make, tmp_path):
    from test_session_start import PICK_PAGE, saving, starts

    saved = {"model": "m1", "effort": "e1", "mode": "plan"}
    for pick, wanted in (("bbbb-2222", ("bbbb-2222", None, None, "plan")), (None, (None, "m1", "e1", "plan"))):
        agent = saving(dataclasses.replace(READY, session_id=pick or "new"), PICK_PAGE)
        one, window = await make(Saving(tmp_path, saved={"claude": saved}, claude=[agent]), pick=True)
        await window.until(SessionList)
        await one.open_session(pick)
        await window.until(SessionReady)
        (options,) = starts(agent)
        assert (options.resume, options.model, options.effort, options.mode) == wanted
        if pick:
            assert one.agent.saved == {"mode": "plan"}
        await one.close()


# --- saving a setting ---


async def test_a_saved_model_keeps_a_saved_effort_it_has_and_the_session_is_not_touched(make, tmp_path):
    settings = Settings(path=None)
    settings.save(("agents", "claude", "effort"), "high")
    agent = ScriptedOrchestrator(READY)
    one, window = await make(Starter(tmp_path, claude=[agent]), settings=settings)
    await window.until(SessionReady)
    assert await one.save(("agents", "claude", "model"), "m") == {"agents": {"claude": {"model": "m", "effort": "high"}}}
    await quiet()
    assert not window.of(Notice) and calls(agent, "set_model") == [] and one.agent.ready.model == "m"
    assert await one.save(("agents", "claude", "effort"), None) == {"agents": {"claude": {"model": "m"}}}
    await one.close()


async def test_a_save_that_cannot_be_written_holds_for_the_window_with_one_line(make, tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    settings = settings_mod.load_settings(path)
    one, window = await make(settings=settings)
    await window.until(SessionReady)

    def refuse(src, dst):
        raise PermissionError("read-only")

    monkeypatch.setattr(settings_mod.os, "replace", refuse)
    held = await one.save(("agents", "claude", "model"), "m")
    await window.until(Notice(settings_mod.NOT_WRITTEN.format(path=path)))
    assert held == {"agents": {"claude": {"model": "m"}}} and not path.exists()
    await one.close()


# --- the command line's starts ---


def test_a_move_to_a_model_with_no_levels_takes_no_saved_level(monkeypatch, tmp_path):
    from agent_bridge.chat import cli

    caps_ready = dataclasses.replace(READY, capabilities=dataclasses.replace(
        READY.capabilities, models=(ModelChoice("luna", "GPT-6-Luna"),), efforts=()))
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (ScriptedOrchestrator(caps_ready), None))
    monkeypatch.setattr(cli, "record_reach", lambda options, agent: options)
    monkeypatch.setattr(cli, "session_trace", lambda *a: None)
    monkeypatch.setattr(cli, "session_record", lambda *a: None)
    monkeypatch.setattr(cli, "trace_off_line", lambda options: "off")
    saved = Settings(path=None)
    saved.save(("agents", "codex", "effort"), "high")
    starter = cli._Starter(cli.build_parser().parse_args([]), saved, [], False)
    moved = starter.open("codex", moved=True, model="luna")
    assert (moved.options.model, moved.options.effort) == ("luna", None) and "effort" not in moved.saved

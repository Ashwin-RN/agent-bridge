"""The next-message guess in the conversation behind abc's window (`session.py`): abc's own guess by NVIDIA
(`guess.Guesser`, asked after a turn, dropped when stale) and a guess the route sends. Against `ScriptedOrchestrator`,
with a stand-in for the call to NVIDIA. These carry over what the old window's guess tests checked of this side."""

import asyncio
import dataclasses
import threading

from agent_bridge.chat import guess
from agent_bridge.chat.contract import (
    Activity, MessageGuess, SessionReady, TaskActivity, TaskUpdated, TurnEnded, TurnStarted)
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.chat.settings import load_settings
from agent_bridge.stream_events import StreamEvent
from test_abc_agent_manager import ready as job_ready, request
from test_abc_agent_session import jobs_on
from test_session import READY, Starter, make, ready, sent, until_true  # noqa: F401 - `make` is a fixture

ASKED = "add a retry to the upload"
GUESS = "now add a test"


def turn(n, reply="Done: three tries on a 503.", *steps):
    return [TurnStarted(f"t{n}"), *steps, Activity(StreamEvent("message", text=reply)), TurnEnded(f"t{n}")]


class Stand:
    """NVIDIA's model, played: each call is written down and answered with the next of `answers`."""

    def __init__(self, *answers, gate=None, fails=None, then=None):
        self.answers, self.gate, self.fails, self.then = list(answers) or [GUESS], gate, fails, then
        self.calls = []

    def __call__(self, base_url, key, message, reply, *, timeout):
        self.calls.append((message, reply))
        if self.gate is not None:
            self.gate.wait(5)
        if self.then is not None:
            self.then()
        if self.fails is not None:
            raise self.fails
        return self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


async def guessing(make, tmp_path, turns, stand, *, clock=None, endpoint=lambda: ("https://nv.example", "key"),
                   caps=None, **asked):
    """A window on Codex whose guess goes to `stand`, as `Guesser.for_window` makes it with the setting on."""
    here = dataclasses.replace(ready(**(caps or {"steer": True})), orchestrator="codex")
    agent = ScriptedOrchestrator(here, turns)
    one, window = await make(Starter(tmp_path, claude=[agent]), **asked)
    await window.until(SessionReady)
    one.guesser = guess.Guesser("codex", one.agent.options, ask=stand, endpoint=endpoint,
                                clock=clock or Clock())
    one.guesser.event(window.of(SessionReady)[0])
    return one, window, agent


async def settled(one, stand, count=1):
    await until_true(lambda: len(stand.calls) >= count and not one.busy and one.turn is None)
    await asyncio.sleep(0.2)


def guesses(window):
    return [event.text for event in window.of(MessageGuess)]


async def test_a_guess_is_asked_after_a_turn_and_told_and_one_that_comes_after_the_wait_is_dropped(make, tmp_path):
    stand = Stand()
    one, window, _ = await guessing(make, tmp_path, [turn(1)], stand)
    await one.submit(ASKED)
    await window.until(MessageGuess(GUESS))
    assert stand.calls == [(ASKED, "Done: three tries on a 503.")]
    await one.close()
    clock = Clock()
    late = Stand(then=lambda: setattr(clock, "now", clock.now + guess.WAIT_SECONDS + 1))
    two, window, _ = await guessing(make, tmp_path, [turn(1)], late, clock=clock)
    await two.submit(ASKED)
    await settled(two, late)
    assert late.calls and guesses(window) == []
    await two.close()


async def test_a_guess_that_comes_after_the_next_message_went_is_dropped(make, tmp_path):
    gate = threading.Event()
    stand = Stand("old guess", "", gate=gate)
    one, window, agent = await guessing(make, tmp_path, [turn(1), turn(2)], stand)
    await one.submit(ASKED)
    await until_true(lambda: stand.calls)
    await one.submit("again")
    await until_true(lambda: len(sent(agent)) == 2)
    gate.set()
    await settled(one, stand, 2)
    assert "old guess" not in guesses(window)
    await one.close()


async def test_nothing_is_asked_while_a_message_waits_to_be_sent(make, tmp_path):
    stand = Stand()
    one, window, agent = await guessing(make, tmp_path, [[TurnStarted("t1")], turn(2, "Second reply.")], stand,
                                        caps={"steer": False})
    await one.submit(ASKED)
    await window.until(TurnStarted)
    await one.submit("next")
    assert one.queue == ["next"]
    agent.push(Activity(StreamEvent("message", text="First reply.")), TurnEnded("t1"))
    await settled(one, stand)
    assert stand.calls == [("next", "Second reply.")]
    await one.close()


async def test_no_key_and_a_failed_call_tell_nothing_and_a_rate_limit_pauses_the_guess(make, tmp_path):
    for stand, endpoint in ((Stand(), lambda: None), (Stand(fails=ValueError("HTTP 500")), None)):
        one, window, _ = await guessing(make, tmp_path, [turn(1)], stand,
                                        **({"endpoint": endpoint} if endpoint else {}))
        await one.submit(ASKED)
        await window.until(TurnEnded)
        await asyncio.sleep(0.3)
        assert guesses(window) == [] and len(stand.calls) == (0 if endpoint else 1)
        await one.close()
    limited = Stand(fails=guess.RateLimited())
    one, window, agent = await guessing(make, tmp_path, [turn(1), turn(2)], limited)
    await one.submit(ASKED)
    await settled(one, limited)
    assert one.guesser.paused_until > 0
    await one.submit("again")
    await window.until(TurnEnded, 2)
    await asyncio.sleep(0.2)
    assert len(limited.calls) == 1 and guesses(window) == []
    await one.close()


async def test_a_guess_told_is_taken_back_when_a_sub_agent_of_its_turn_later_reads_a_secrets_file(make, tmp_path):
    stand = Stand()
    task = TaskUpdated("c1", "started", kind="agent", backend="codex", name="m", activity=True)
    one, window, agent = await guessing(make, tmp_path, [turn(1, "Done.", task)], stand)
    await one.submit(ASKED)
    await window.until(MessageGuess(GUESS))
    agent.push(TaskActivity("c1", StreamEvent("tool_call", tool="Read", input={"file_path": ".env"}, item_id="r")))
    await window.until(TaskActivity)
    await asyncio.sleep(0.2)
    # the window shows the last guess it was told until it is told another: one with no words takes it away
    assert guesses(window)[-1] == ""
    await one.close()


async def test_a_guess_is_taken_back_when_abcs_own_job_of_its_turn_reads_a_secrets_file(make, tmp_path):
    stand = Stand()
    one, window, agent = await guessing(make, tmp_path, [[TurnStarted("t1")]], stand)
    secret = Activity(StreamEvent("tool_call", tool="Read", input={"file_path": ".env"}, item_id="r"))
    route = ScriptedOrchestrator(job_ready("dontAsk"), [[TurnStarted("j1")]])
    jobs_on(one, tmp_path, claude=[route])
    await one.submit(ASKED)
    await window.until(TurnStarted)
    await one.jobs.start(request(tmp_path))
    await until_true(lambda: "send" in [c.name for c in route.calls])
    agent.push(Activity(StreamEvent("message", text="Done.")), TurnEnded("t1"))
    await window.until(MessageGuess(GUESS))
    route.push(secret)
    await until_true(lambda: guesses(window)[-1] == "")
    await one.close()


async def test_the_guess_setting_turned_off_stops_the_guess_at_once(make, tmp_path):
    path = tmp_path / "config.json"
    path.write_text('{"guess_nvidia": "on"}', encoding="utf-8")
    stand = Stand()
    one, window, _ = await guessing(make, tmp_path, [turn(1)], stand, settings=load_settings(path))
    await one.save(("guess_nvidia",), "off")
    assert one.guesser is None
    await one.submit(ASKED)
    await window.until(TurnEnded)
    await asyncio.sleep(0.2)
    assert stand.calls == [] and guesses(window) == []
    assert load_settings(path).guess_nvidia is False or '"off"' in path.read_text(encoding="utf-8")
    await one.close()


async def test_a_routes_guess_is_told_at_rest_and_one_that_comes_in_a_turn_is_not(make, tmp_path):
    agent = ScriptedOrchestrator(READY)
    one, window = await make(Starter(tmp_path, claude=[agent]))
    await window.until(SessionReady)
    agent.push(MessageGuess("fix the empty list"))
    await window.until(MessageGuess("fix the empty list"))
    agent.push(TurnStarted("t1", origin="agent"), MessageGuess("another"))
    await window.until(TurnStarted)
    await asyncio.sleep(0.2)
    assert guesses(window) == ["fix the empty list"] and one.busy
    await one.close()

"""The Python side of abc's window, against a stand-in for the window's program: what goes over the link each way."""

import asyncio
import collections.abc
import dataclasses
import json
import os
import subprocess
import sys
import types
import typing
from pathlib import Path

import pytest

from agent_bridge.chat import window
from agent_bridge.chat.contract import (
    Activity, Busy, Capabilities, ModelChoice, PastTurn, SessionHistory, SessionOptions, SessionReady, TurnEnded,
    TurnStarted, UserMessage, WindowEvent)
from agent_bridge.chat.history import History
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.chat.session import Agent, Session
from agent_bridge.chat.settings import Settings
from agent_bridge.stream_events import StreamEvent

EVENTS = Path(__file__).parents[1] / "window" / "tests" / "events.jsonl"  # read by the window's own test as well

# Reads lines into `heard` until one holds the word, and says things to abc.
STAND_IN = """
import json, sys
heard = open(sys.argv[1], "w", encoding="utf-8")
def until(word):
    for line in sys.stdin.buffer:
        heard.write(line.decode("utf-8")); heard.flush()
        if word in line.decode("utf-8"):
            return
def say(id, method, **params):
    sys.stdout.write(json.dumps({"id": id, "method": method, "params": params}) + "\\n"); sys.stdout.flush()
"""
READY = SessionReady("s", "m", None, None, "C:/work", Capabilities(models=(ModelChoice("m", "Model"),)), orchestrator="x")


class Starter:
    def __init__(self, cwd, orchestrator):
        self.cwd, self.names, self.chosen, self.orchestrator = cwd, ("claude",), True, orchestrator

    def open(self, agent, **asked):
        return Agent(agent, self.orchestrator, SessionOptions(cwd=self.cwd))


@pytest.fixture
def play(tmp_path, monkeypatch):
    """Runs the window with `script` as its program; gives back what the program heard."""

    def run(script, orchestrator, **saved):
        program, heard = tmp_path / "window.py", tmp_path / "heard"
        program.write_text(STAND_IN + script, encoding="utf-8")
        monkeypatch.setattr(window, "program", lambda: [sys.executable, str(program), str(heard)])
        settings = Settings(path=None)
        for name, value in saved.items():
            setattr(settings, name, value)
        session = Session(Starter(str(tmp_path), orchestrator), "claude", settings, History(None), tmp_path / "state")
        window.Window(session).run()
        return [json.loads(line) for line in heard.read_text(encoding="utf-8").splitlines()]

    return run


def test_a_message_goes_to_the_agent_and_its_answer_to_the_window(play, tmp_path):
    answer = Activity(StreamEvent(kind="message", text="später ✓", item_id="a"))
    agent = ScriptedOrchestrator(READY, [[TurnStarted("t"), answer, TurnEnded("t")]])
    heard = play('until("SessionReady")\nsay(1, "submit", text="grüße")\nuntil("TurnEnded")\n', agent, scene="desert")
    assert [call.args[0] for call in agent.calls if call.name == "send"] == ["grüße"]
    assert heard[0]["method"] == "Hello"
    assert heard[0]["params"]["cwd"] == str(tmp_path) and heard[0]["params"]["settings"]["scene"] == "desert"
    events = [line for line in heard[1:] if "method" in line]
    names = [event["method"] for event in events]
    assert [name for name in names if name in ("SessionReady", "TurnStarted", "Activity", "TurnEnded")] == [
        "SessionReady", "TurnStarted", "Activity", "TurnEnded"]
    assert {"method": "UserMessage", "params": {"text": "grüße"}} in events
    assert names.index("Working") < names.index("UserMessage")
    assert events[0]["params"]["capabilities"]["models"] == [{"id": "m", "label": "Model", "description": ""}]
    assert [e["params"] for e in events if e["method"] == "Activity"] == [
        {"event": {"kind": "message", "text": "später ✓", "item_id": "a"}}]
    assert {"id": 1, "result": True} in heard


def test_a_refused_call_is_answered_with_its_reason_and_the_window_goes_on(play):
    class Full(ScriptedOrchestrator):
        async def send(self, text, attachments=()):
            raise Busy("A turn is running.")

    script = 'until("SessionReady")\nsay(1, "submit", text="x")\nuntil("running")\nsay(2, "interrupt")\nuntil("result")\n'
    heard = play(script, Full(READY, []))
    assert [line for line in heard if line.get("id") == 1][0]["error"]["message"] == "A turn is running."
    assert heard[-1] == {"id": 2, "result": None}


def test_esc_is_answered_while_a_message_is_still_on_its_way(play):
    class Slow(ScriptedOrchestrator):
        gate: asyncio.Event

        async def send(self, text, attachments=()):
            self.gate = asyncio.Event()
            await asyncio.wait_for(self.gate.wait(), 5)  # until Esc: never, when Esc waits behind this
            await super().send(text, attachments)

        async def interrupt(self):
            await super().interrupt()
            self.gate.set()

    script = ('until("SessionReady")\nsay(1, "submit", text="x")\nuntil("Working")\nsay(2, "interrupt")\n'
              'until(\'"id": 1\')\n')
    heard = play(script, Slow(READY, [[TurnStarted("t"), TurnEnded("t")]]))
    answers = [line["id"] for line in heard if "id" in line]
    assert answers == [2, 1]


def test_a_call_that_gives_something_is_answered_with_it(play):
    heard = play('until("SessionReady")\nsay(1, "agents")\nuntil(\'"id": 1\')\n', ScriptedOrchestrator(READY, []))
    columns = [line for line in heard if line.get("id") == 1][0]["result"]
    assert [(column["agent"], column["here"]) for column in columns] == [("claude", True)]


def test_past_turns_go_whole_with_the_users_messages_among_the_steps(play):
    past = PastTurn((UserMessage("before"), StreamEvent(kind="message", text="then")))
    ready = SessionReady("s", "m", None, None, "C:/work", Capabilities(), history_follows=True)
    heard = play('until("SessionHistory")\n', ScriptedOrchestrator(ready, [], history=SessionHistory((past,))))
    assert heard[-1]["params"]["turns"][0]["entries"] == [{"text": "before"}, {"kind": "message", "text": "then"}]


def test_a_window_that_breaks_says_why_once_it_is_gone(play):
    with pytest.raises(SystemExit, match="no such colour"):
        play('until("Hello")\nsys.exit("no such colour")\n', ScriptedOrchestrator(READY, []))


def test_a_fault_on_this_side_is_not_hidden_behind_an_open_window(play):
    class Broken(ScriptedOrchestrator):
        async def start(self, options):
            raise ZeroDivisionError

    with pytest.raises(ZeroDivisionError):
        play('until("never")\n', Broken(READY, []))


def test_the_window_needs_no_textual():
    code = "import sys, agent_bridge.chat.window; sys.exit('textual' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", code]).returncode == 0


# --- every event, as the window's own test reads it ---


def _example(kind, name):
    """A value of the annotated type, with something in it."""
    origin, args = typing.get_origin(kind), typing.get_args(kind)
    if origin in (typing.Union, types.UnionType):
        return _example(next(arg for arg in args if arg is not type(None)), name)
    if dataclasses.is_dataclass(kind):
        return _filled(kind)
    if origin in (tuple, collections.abc.Sequence):
        return (_example(args[0], name),)
    if origin in (dict, collections.abc.Mapping):
        return {"one": _example(args[1], name)}
    if origin is typing.Literal:
        return args[0]
    if kind is typing.Any or kind is str:
        return name
    return {bool: True, int: 7, float: 1.5}[kind]


def _filled(cls):
    hints = typing.get_type_hints(cls)
    return cls(**{f.name: _example(hints[f.name], f.name) for f in dataclasses.fields(cls) if f.init})


def every_event_line():
    events = [_filled(cls) for cls in typing.get_args(WindowEvent)]
    return "".join(json.dumps({"method": type(e).__name__, "params": window.wire(e)}, ensure_ascii=False) + "\n"
                    for e in events)


def test_the_window_is_given_an_example_of_every_event_with_every_field():
    if os.environ.get("ABC_WRITE_EVENTS") == "1":  # after a change to the events: writes the file anew
        EVENTS.write_text(every_event_line(), encoding="utf-8", newline="\n")
    assert EVENTS.read_text(encoding="utf-8") == every_event_line()

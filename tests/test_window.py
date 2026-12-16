"""The Python side of abc's window, against a stand-in for the window's program: what goes over the link each way."""

import json
import subprocess
import sys

import pytest

from agent_bridge.chat import window
from agent_bridge.chat.contract import (
    Activity, Busy, Capabilities, ModelChoice, PastTurn, SessionHistory, SessionOptions, SessionReady, TurnEnded,
    TurnStarted, UserMessage)
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.chat.settings import Settings
from agent_bridge.stream_events import StreamEvent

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
        window.Window(orchestrator, SessionOptions(cwd=str(tmp_path)), settings).run()
        return [json.loads(line) for line in heard.read_text(encoding="utf-8").splitlines()]

    return run


def test_a_message_goes_to_the_agent_and_its_answer_to_the_window(play, tmp_path):
    answer = Activity(StreamEvent(kind="message", text="später ✓", item_id="a"))
    agent = ScriptedOrchestrator(READY, [[TurnStarted("t"), answer, TurnEnded("t")]])
    heard = play('until("SessionReady")\nsay(1, "send", text="grüße")\nuntil("TurnEnded")\n', agent, scene="desert")
    assert [call.args[0] for call in agent.calls if call.name == "send"] == ["grüße"]
    assert heard[0]["method"] == "Hello"
    assert heard[0]["params"]["cwd"] == str(tmp_path) and heard[0]["params"]["settings"]["scene"] == "desert"
    events = [line for line in heard[1:] if "method" in line]
    assert [event["method"] for event in events] == ["SessionReady", "TurnStarted", "Activity", "TurnEnded"]
    assert events[0]["params"]["capabilities"]["models"] == [{"id": "m", "label": "Model", "description": ""}]
    assert events[2]["params"] == {"event": {"kind": "message", "text": "später ✓", "item_id": "a"}}
    assert {"id": 1, "result": None} in heard


def test_a_refused_call_is_answered_with_its_reason_and_the_window_goes_on(play):
    class Full(ScriptedOrchestrator):
        async def send(self, text, attachments=()):
            raise Busy("A turn is running.")

    script = 'until("SessionReady")\nsay(1, "send", text="x")\nuntil("running")\nsay(2, "interrupt")\nuntil("result")\n'
    heard = play(script, Full(READY, []))
    assert [line for line in heard if line.get("id") == 1][0]["error"]["message"] == "A turn is running."
    assert heard[-1] == {"id": 2, "result": None}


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

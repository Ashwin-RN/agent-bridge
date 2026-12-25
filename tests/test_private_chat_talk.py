"""The private chat's conversation and its model's server (`chat/private_chat/talk.py`, `server.py`), with a stand-in for
Ollama that runs as a program of its own, answers from a list and writes down what it was started with and asked."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from agent_bridge import process_control
from agent_bridge.chat.private_chat import does
from agent_bridge.chat.private_chat import server as serving
from agent_bridge.chat.private_chat.server import ModelError, Server
from agent_bridge.chat.private_chat.talk import Talk

KEY = "sk_made_up_51Mz9QpLkV0aXr7TnBd2HsYw8JcEf"
STANDIN = r'''
import json, os, sys, time
from http.server import BaseHTTPRequestHandler, HTTPServer
folder = sys.argv[1]
def note(name, what):
    with open(os.path.join(folder, name), "a", encoding="utf-8") as out:
        out.write(json.dumps(what) + "\n")
note("started.jsonl", {"pid": os.getpid(), **{k: v for k, v in os.environ.items() if k.upper().startswith("OLLAMA_")}})
class Answer(BaseHTTPRequestHandler):
    def log_message(self, *given): pass
    def give(self, *pieces):
        self.send_response(200); self.end_headers()
        for piece in pieces:
            if "sleep" in piece: time.sleep(piece.pop("sleep"))
            self.wfile.write(json.dumps(piece).encode() + b"\n"); self.wfile.flush()
    def do_GET(self):
        self.give(json.load(open(os.path.join(folder, "tags.json"), encoding="utf-8")))
    def do_POST(self):
        asked = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        note("asked.jsonl", asked)
        left = json.load(open(os.path.join(folder, "answers.json"), encoding="utf-8"))
        if len(asked["messages"]) == 2 and asked["messages"][1]["content"] == "Hello":
            return self.give({"message": {"content": "Hi."}}, {"done": True})
        json.dump(left[1:], open(os.path.join(folder, "answers.json"), "w", encoding="utf-8"))
        self.give(*left[0], {"message": {"content": ""}, "done": True})
host, port = os.environ["OLLAMA_HOST"].split(":")
HTTPServer((host, int(port)), Answer).serve_forever()
'''


class Ollama:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.models({"name": "small:4b"})

    def models(self, *models: dict[str, Any]) -> None:
        (self.folder / "tags.json").write_text(json.dumps({"models": models}), encoding="utf-8")

    def will(self, *answers: list[dict[str, Any]]) -> None:
        (self.folder / "answers.json").write_text(json.dumps(answers), encoding="utf-8")

    def lines(self, name: str) -> list[dict[str, Any]]:
        file = self.folder / name
        return [json.loads(line) for line in file.read_text(encoding="utf-8").splitlines()] if file.exists() else []


def says(*parts: str) -> list[dict[str, Any]]:
    return [{"message": {"content": part}} for part in parts]


def calls(name: str, /, **given: str) -> list[dict[str, Any]]:
    return [{"message": {"content": "", "tool_calls": [{"function": {"name": name, "arguments": given}}]}}]


@pytest.fixture
def ollama(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Ollama:
    script = tmp_path / "standin.py"
    script.write_text(STANDIN, encoding="utf-8")
    (tmp_path / "ollama").mkdir()
    (tmp_path / "shop").mkdir()
    monkeypatch.setattr(serving, "command", lambda: [sys.executable, str(script), str(tmp_path / "ollama")])
    return Ollama(tmp_path / "ollama")


@pytest.fixture
async def talk(tmp_path: Path, ollama: Ollama) -> AsyncIterator[Talk]:
    server = Server("small:4b")
    held = Talk(server, str(tmp_path / "shop"), tmp_path / "state")
    yield held
    await held.close()


async def turn(talk: Talk, text: str, *yes: bool) -> list[dict[str, Any]]:
    """All that comes of a message, each change answered in turn."""
    talk.say(text)
    return await rest(talk, *yes)


async def rest(talk: Talk, *yes: bool) -> list[dict[str, Any]]:
    pieces: list[dict[str, Any]] = []
    answers = iter(yes)
    while not pieces or pieces[-1]["kind"] != "end":
        for piece in await asyncio.wait_for(talk.next(), 20):
            pieces.append(piece)
            if piece["kind"] == "ask":
                talk.answer(piece["id"], next(answers))
    return pieces


def alive(pid: int) -> bool:
    from agent_bridge.process_control import is_pid_alive

    return is_pid_alive(pid)


async def test_a_change_is_made_after_the_yes_and_the_model_hears_that_it_was(talk: Talk, ollama: Ollama, tmp_path: Path) -> None:
    ollama.will(calls("put_in_env", path=".env", name="API_KEY", value=KEY), says("It is ", "in."))
    pieces = await turn(talk, f"Put {KEY} in .env as API_KEY", True)
    assert [piece["kind"] for piece in pieces] == ["ask", "did", "text", "text", "end"]
    assert pieces[0]["title"] == "Make .env" and KEY not in json.dumps(pieces)
    assert (tmp_path / "shop" / ".env").read_text(encoding="utf-8") == f"API_KEY={KEY}\n"
    heard = ollama.lines("asked.jsonl")[-1]["messages"][-1]
    assert heard["role"] == "tool" and heard["content"].startswith("Done.")


async def test_after_a_no_nothing_is_changed_and_the_model_is_told(talk: Talk, ollama: Ollama, tmp_path: Path) -> None:
    ollama.will(calls("new_file", path="a.txt", text="x"), says("What then?"))
    pieces = await turn(talk, "Make a.txt", False)
    assert {"kind": "did", "text": "Not changed."} in pieces
    assert not (tmp_path / "shop" / "a.txt").exists()
    assert "said no" in ollama.lines("asked.jsonl")[-1]["messages"][-1]["content"]


async def test_stopped_at_a_question_it_changes_nothing_and_goes_on_with_the_next_message(talk: Talk, ollama: Ollama,
                                                                                          tmp_path: Path) -> None:
    ollama.will(calls("new_file", path="a.txt", text="x"), says("Yes?"))
    talk.say("Make a.txt")
    asked = (await asyncio.wait_for(talk.next(), 20))[0]
    talk.stop()
    assert (await rest(talk))[-1]["text"] == "Stopped."
    talk.answer(asked["id"], True)
    assert {"kind": "text", "text": "Yes?"} in await turn(talk, "And now?")
    assert not (tmp_path / "shop" / "a.txt").exists()


async def slow_change(talk: Talk, ollama: Ollama, monkeypatch: pytest.MonkeyPatch, fails: Exception | None = None) -> list[dict[str, Any]]:
    """Stops it after the yes, while the change is made. What came of it."""
    making, go_on = threading.Event(), threading.Event()
    write = does._write

    def slowly(*given: Any) -> None:
        making.set()
        go_on.wait(10)
        if fails is not None:
            raise fails
        write(*given)

    monkeypatch.setattr(does, "_write", slowly)
    ollama.will(calls("new_file", path="a.txt", text="x"), says("Yes."))
    talk.say("Make a.txt")
    talk.answer((await asyncio.wait_for(talk.next(), 20))[0]["id"], True)
    assert await asyncio.to_thread(making.wait, 10)
    talk.stop()
    await asyncio.sleep(0.05)
    go_on.set()
    pieces = await rest(talk)
    await turn(talk, "Well?")
    return pieces


async def test_stopped_after_the_yes_the_change_is_made_and_both_hear_of_it(talk: Talk, ollama: Ollama, tmp_path: Path,
                                                                            monkeypatch: pytest.MonkeyPatch) -> None:
    pieces = await slow_change(talk, ollama, monkeypatch)
    assert "a.txt is made" in pieces[0]["text"] and pieces[-1]["text"] == "Stopped."
    assert (tmp_path / "shop" / "a.txt").exists()
    heard, = [one["content"] for one in ollama.lines("asked.jsonl")[-1]["messages"] if one["role"] == "tool"]
    assert heard.startswith("Done.")


async def test_stopped_after_the_yes_a_change_that_fails_is_said_to_and_it_does_not_go_on(talk: Talk, ollama: Ollama,
                                                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    pieces = await slow_change(talk, ollama, monkeypatch, OSError("disk full"))
    assert [piece["text"] for piece in pieces] == ["Not done: disk full", "Stopped."]


async def test_a_fault_nobody_foresaw_is_said_and_the_chat_goes_on(talk: Talk, ollama: Ollama, monkeypatch: pytest.MonkeyPatch) -> None:
    def fault(*given: Any) -> None:
        raise ZeroDivisionError

    monkeypatch.setattr(does, "_write", fault)
    ollama.will(calls("new_file", path="a.txt", text="x"), says("Here."))
    assert "ZeroDivisionError" in (await turn(talk, "Make a.txt", True))[-1]["text"]
    assert {"kind": "text", "text": "Here."} in await turn(talk, "Are you there?")
    assert "cannot tell" in json.dumps(ollama.lines("asked.jsonl")[-1]["messages"])


async def test_nothing_in_a_question_changes_how_its_lines_are_read(talk: Talk, ollama: Ollama) -> None:
    ollama.will(calls("new_file", path="a.txt", text="safe\u202egnihton\u200b"), says("Well."))
    asked = (await turn(talk, "Make a.txt", False))[0]
    assert asked["lines"] == ["+ safe gnihton "]


async def test_a_tool_that_cannot_do_it_tells_the_model_why_and_one_that_never_ends_is_stopped(talk: Talk, ollama: Ollama) -> None:
    ollama.will(calls("read_file", path="none.txt"), calls("rm", path="."), *[calls("calculate", expression="1+1")] * 20)
    pieces = await turn(talk, "Read none.txt")
    assert "stopped" in pieces[-1]["text"]
    told = [one["content"] for one in ollama.lines("asked.jsonl")[-1]["messages"] if one["role"] == "tool"]
    assert "no file none.txt" in told[0] and "no tool rm" in told[1] and told[2] == "2"


async def test_the_server_is_abcs_own_for_this_pc_alone_and_ends_with_the_chat(talk: Talk, ollama: Ollama,
                                                                               monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OLLAMA_HOST", "0.0.0.0:1")
    monkeypatch.setenv("OLLAMA_DEBUG_LOG_REQUESTS", "1")
    monkeypatch.setenv("OLLAMA_REMOTES", "example.com")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    ollama.will(says("Hi."), says("Hi again."))
    await turn(talk, "One")
    await turn(talk, "Two")
    started, = ollama.lines("started.jsonl")
    assert started["OLLAMA_HOST"].startswith("127.0.0.1:") and started["OLLAMA_NO_CLOUD"] == "1"
    assert started["OLLAMA_DEBUG_LOG_REQUESTS"] == "0" and "OLLAMA_REMOTES" not in started
    assert alive(started["pid"])
    await talk.server.close()
    assert not alive(started["pid"])


async def test_the_server_ends_when_nothing_was_asked_for_a_while_and_starts_again_with_the_next_question(
        talk: Talk, ollama: Ollama, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(serving, "IDLE", 0.2)
    ollama.will(says("Hi."), says("Hi again."))
    await turn(talk, "One")
    for _ in range(100):
        if not alive(ollama.lines("started.jsonl")[0]["pid"]):
            break
        await asyncio.sleep(0.05)
    assert not alive(ollama.lines("started.jsonl")[0]["pid"])
    assert {"kind": "text", "text": "Hi again."} in await turn(talk, "Two")
    asked = [[one["content"] for one in line["messages"][1:]] for line in ollama.lines("asked.jsonl")]
    assert asked == [["Hello"], ["Hello", "Hi.", "One"], ["Hello"], ["Hello", "Hi.", "One", "Hi.", "Two"]]  # read ahead again


async def test_the_server_ends_also_when_it_was_started_and_nothing_was_asked(talk: Talk, ollama: Ollama, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(serving, "IDLE", 0.2)
    await talk.server.start()
    pid = ollama.lines("started.jsonl")[0]["pid"]
    for _ in range(100):
        if not alive(pid):
            break
        await asyncio.sleep(0.05)
    assert not alive(pid)


async def test_the_quiet_time_does_not_end_a_server_that_is_answering_or_was_just_asked(talk: Talk, ollama: Ollama,
                                                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    ollama.will([{"message": {"content": "One "}}, {"sleep": 0.6, "message": {"content": "two."}}], says("Three."))
    await talk.ready()
    monkeypatch.setattr(serving, "IDLE", 0.1)
    talk.server._rest()
    async with talk.server._lock:  # its time is over while something else holds the server
        await asyncio.sleep(0.3)
        talk.say("Count")
        await asyncio.sleep(0.1)
    said = "".join(piece["text"] for piece in await rest(talk) if piece["kind"] == "text")
    assert said == "One two." and len(ollama.lines("started.jsonl")) == 1


async def test_a_server_that_takes_a_call_and_never_answers_is_given_up(talk: Talk, ollama: Ollama, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(serving, "START_SECONDS", 1.5)
    (ollama.folder / "tags.json").write_text(json.dumps({"sleep": 60, "models": []}), encoding="utf-8")
    with pytest.raises(ModelError, match="did not start"):
        await asyncio.wait_for(talk.ready(), 15)


async def test_what_keeps_the_model_from_starting_is_said_whatever_it_is(talk: Talk, ollama: Ollama, tmp_path: Path,
                                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    async def not_held(*given: Any, **more: Any) -> None:
        raise process_control.ProcessContainmentError("no job object")

    with monkeypatch.context() as during:
        during.setattr(process_control, "spawn_managed_process", not_held)
        with pytest.raises(ModelError, match="no job object"):
            await talk.ready()
    (tmp_path / "shop").rmdir()
    with pytest.raises(ModelError, match="could not be looked into"):
        await talk.ready()


async def test_the_model_knows_the_folder_before_the_first_question(talk: Talk, ollama: Ollama, tmp_path: Path) -> None:
    (tmp_path / "shop" / ".env").write_text(f"PAY_KEY={KEY}\n", encoding="utf-8")
    ollama.will()
    await talk.ready()
    told = ollama.lines("asked.jsonl")[0]["messages"][0]["content"]
    assert "Variables in .env: PAY_KEY" in told and KEY not in told


async def test_the_rules_are_read_ahead_once_and_the_conversation_goes_on_from_there(talk: Talk, ollama: Ollama) -> None:
    ollama.will(says("Yes."))
    ahead = asyncio.ensure_future(talk.ready())
    await turn(talk, "One")  # written while it still reads
    await ahead
    ahead, first = ollama.lines("asked.jsonl")
    assert first["messages"] == [*ahead["messages"], {"role": "assistant", "content": "Hi."}, {"role": "user", "content": "One"}]
    assert first["tools"] == ahead["tools"]


@pytest.mark.parametrize(("models", "why"), [([], "ollama pull small:4b"), ([{"name": "small:4b", "remote_host": "https://ollama.com"}], "cloud model")])
async def test_a_model_that_is_not_on_this_pc_is_not_asked(talk: Talk, ollama: Ollama, models: list[dict[str, Any]], why: str) -> None:
    ollama.models(*models)
    assert why in (await turn(talk, KEY))[-1]["text"]
    assert not ollama.lines("asked.jsonl")
    assert not alive(ollama.lines("started.jsonl")[0]["pid"])


async def test_without_ollama_it_says_where_to_get_it(talk: Talk, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.undo()
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    with pytest.raises(ModelError, match="ollama.com/download"):
        await talk.ready()


async def test_a_long_conversation_is_sent_from_a_message_of_the_owners_on_and_a_new_one_has_nothing_of_it(
        talk: Talk, ollama: Ollama) -> None:
    ollama.will(*[says("word " * 1500)] * 4, says("New."))
    for number in range(4):
        await turn(talk, f"Question {number}")
    sent = [one["content"] for one in ollama.lines("asked.jsonl")[-1]["messages"] if one["role"] == "user"]
    assert sent[-1] == "Question 3" and "Question 0" not in sent
    talk.clear()
    await turn(talk, "Another matter")
    assert "Question" not in json.dumps(ollama.lines("asked.jsonl")[-1]["messages"])


async def test_a_model_that_says_nothing_is_said_to_have_said_nothing(talk: Talk, ollama: Ollama) -> None:
    ollama.will([], says("Now."))
    assert "no answer" in (await turn(talk, "One"))[-1]["text"]
    assert (await turn(talk, "Again"))[-1] == {"kind": "end", "text": ""}


async def test_nothing_of_the_conversation_is_on_the_disk(talk: Talk, ollama: Ollama, tmp_path: Path) -> None:
    ollama.will(says(f"You wrote {KEY}."))
    await turn(talk, f"What did I write? {KEY}")
    held = [file for file in tmp_path.rglob("*") if file.is_file() and file.parent != ollama.folder and KEY.encode() in file.read_bytes()]
    assert not held and not os.path.exists(tmp_path / "state")

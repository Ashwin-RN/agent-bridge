"""abc's own guess of the next message on Codex, agy and NVIDIA (`guess.py`): off unless asked, what is sent, when
nothing is sent, and what the window does with the answer. No test reaches the network: a stand-in for the call, or a
server on this PC."""

from __future__ import annotations

import json
import threading
import time
import types
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest

from agent_bridge.chat import guess
from agent_bridge.chat.app import CONFIG, CONFIG_ROW, GUESS_NVIDIA_ON, GUESS_NVIDIA_ROW, PROMPT_HINT, ChatApp
from agent_bridge.chat.cli import build_parser, session_options
from agent_bridge.chat.contract import (
    Activity,
    SessionOptions,
    TaskActivity,
    TaskUpdated,
    TurnEnded,
    TurnStarted,
)
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.chat.settings import load_settings
from agent_bridge.chat.transcript import ErrorRow
from agent_bridge.stream_events import StreamEvent
from test_chat_app import CAPS, SIZE, act, ready, rows, started, wait_until

ASKED = "add a retry to the upload"
SECRET = "sk-" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6"


class Stand:
    """The call to NVIDIA, played: what it was given, and what it answers, once `gate` is open (at once without one).
    `answered` is set when a call has returned."""

    def __init__(self, *answers: str, gate: threading.Event | None = None, fails: Exception | None = None,
                 then: Any = None) -> None:
        self.answers, self.gate, self.fails, self.then = list(answers or ["now add a test"]), gate, fails, then
        self.calls: list[tuple[str, str]] = []
        self.answered = threading.Event()

    def __call__(self, base_url: str, key: str, message: str, reply: str, *, timeout: float) -> str:
        self.calls.append((message, reply))
        answer = self.answers[min(len(self.calls), len(self.answers)) - 1]
        if self.gate is not None:
            self.gate.wait(10)
        if self.then is not None:
            self.then()
        try:
            if self.fails is not None:
                raise self.fails
            return answer
        finally:
            self.answered.set()


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def turn(n: int, reply: str = "Done: three tries on a 503.", *steps: Any, status: str = "completed") -> list[Any]:
    return [TurnStarted(f"t{n}"), *steps, act("message", text=reply), TurnEnded(f"t{n}", status=status)]  # type: ignore[arg-type]


def window(turns: list[list[Any]], stand: Stand, *, caps: Any = CAPS, clock: Any = time.monotonic,
           endpoint: Any = lambda: ("http://127.0.0.1:9", "key"), **kw: Any) -> tuple[ChatApp, Any]:
    orch = ScriptedOrchestrator(ready(caps, orchestrator="codex"), turns)
    orch.name = "codex"  # type: ignore[misc]
    options = SessionOptions(cwd="/work", guess_nvidia=True)
    app = ChatApp(orch, options, tick=0.02, **kw)
    assert app.guesser is not None
    app.guesser = guess.Guesser("codex", options, ask=stand, endpoint=endpoint, clock=clock)
    return app, orch


async def _settled(pilot: Any, app: ChatApp, stand: Stand) -> None:
    """The window idle once the stand-in has answered, and its answer through the event loop."""
    await wait_until(pilot, lambda: stand.answered.is_set() and not app.busy and app.turn_id is None)
    await pilot.pause(0.2)


# --- off unless asked --------------------------------------------------------------------------------------------


def test_the_guess_by_nvidia_is_off_unless_the_setting_is_on_and_never_in_print_mode_or_on_claude(
        tmp_path: Path) -> None:
    def options(*argv: str) -> SessionOptions:
        return session_options(build_parser().parse_args(argv), str(tmp_path), load_settings(tmp_path / "c.json"))

    def guesser(name: str, opts: SessionOptions) -> Any:
        orch = ScriptedOrchestrator(ready(CAPS))
        orch.name = name  # type: ignore[misc]
        return ChatApp(orch, opts).guesser

    assert not options().guess_nvidia and guesser("codex", options()) is None
    assert load_settings(tmp_path / "c.json").save(("guess_nvidia",), "on") is None
    assert options().guess_nvidia and not options("-p", "hello").guess_nvidia
    for route in ("codex", "agy", "nvidia"):
        assert isinstance(guesser(route, options()), guess.Guesser)
    assert guesser("claude", options()) is None and guesser("scripted", options()) is None


# --- what is sent, and when nothing is ------------------------------------------------------------------------------


def _fed(*events: Any, message: str = ASKED, route: str = "codex", cwd: str = "/work") -> list[Any]:
    guesser = guess.Guesser(route, SessionOptions(cwd=cwd))
    guesser.event(ready(CAPS, orchestrator=route, cwd=cwd))
    guesser.owner(message)
    return [guesser.event(event) for event in events]


def test_after_a_turn_only_the_last_message_and_the_end_of_the_reply_go_capped_and_scrubbed() -> None:
    reply = "x" * 5000 + f" the key is {SECRET}. Want a test?"
    asked = _fed(*turn(1, reply), message=f"use {SECRET} " + "y" * 3000)[-1]
    assert isinstance(asked, guess.Asked)
    assert SECRET not in asked.message and SECRET not in asked.reply
    assert asked.message.startswith("use [removed]") and len(asked.message) < guess.MESSAGE_MOST + 80
    assert asked.reply.endswith("Want a test?") and len(asked.reply) == guess.REPLY_MOST


@pytest.mark.parametrize("why", ["secrets file read", "secrets file by a command", "connector", "interrupted",
                                 "failed"])
def test_nothing_is_asked_after_a_turn_the_record_cuts_or_one_that_did_not_end_well(why: str, tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("TOKEN=x\n", encoding="utf-8")
    steps = {"secrets file read": [act("tool_call", tool="Read", input={"file_path": ".env"}, item_id="x1")],
             "secrets file by a command": [act("command", text="type .env", tool="PowerShell", item_id="x1")],
             "connector": [act("tool_call", tool="codex_apps.gmail_search", input={}, item_id="x1")]}.get(why, [])
    status = why if why in ("interrupted", "failed") else "completed"
    assert _fed(*turn(1, "Done.", *steps, status=status), cwd=str(tmp_path))[-1] is None


def test_a_sub_agents_later_secrets_read_makes_the_guess_of_its_turn_stale(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("TOKEN=x\n", encoding="utf-8")
    guesser = guess.Guesser("codex", SessionOptions(cwd=str(tmp_path)))
    guesser.event(ready(CAPS, orchestrator="codex", cwd=str(tmp_path)))
    guesser.owner(ASKED)
    started_task = TaskUpdated("c1", "started", kind="agent", backend="codex", name="m", activity=True)
    asked = [guesser.event(e) for e in turn(1, "Done.", started_task)][-1]
    assert asked is not None and asked.generation == guesser.generation
    guesser.event(TaskActivity("c1", StreamEvent("tool_call", tool="Read", input={"file_path": ".env"}, item_id="r")))
    assert asked.generation != guesser.generation


def test_on_agy_nothing_is_asked_while_the_sessions_folder_is_not_known(tmp_path: Path) -> None:
    def last(known: str | None) -> Any:
        agy = types.SimpleNamespace(name="agy", known_folder=lambda sid: known)  # as agy's route tells the record
        guesser = guess.Guesser.for_window(agy, SessionOptions(cwd=str(tmp_path), guess_nvidia=True))
        assert guesser is not None
        guesser.event(ready(CAPS, orchestrator="agy", cwd=str(tmp_path),
                            session_id="0b6f9c2e-3d4a-4f5b-8c6d-7e8f9a0b1c2d"))  # the record files only an id like it
        guesser.owner(ASKED)
        return [guesser.event(e) for e in turn(1, "Done.")][-1]

    assert last(None) is None and isinstance(last(str(tmp_path)), guess.Asked)


# --- the call itself ----------------------------------------------------------------------------------------------


class _Server:
    def __init__(self, status: int, body: dict[str, Any] | None, location: str | None = None) -> None:
        got: list[tuple[str, dict[str, str], dict[str, Any]]] = []
        self.got = got

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length") or 0)
                sent = json.loads(self.rfile.read(length)) if length else {}
                got.append((self.path, dict(self.headers), sent))
                payload = json.dumps(body or {}).encode()
                self.send_response(status)
                if location:
                    self.send_header("Location", location)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            do_GET = do_POST  # noqa: N815 - a redirect followed comes as a GET

            def log_message(self, *args: Any) -> None:
                pass

        self.http = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.http.server_port}/v1"
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.http.shutdown()
        self.http.server_close()


def _answer(content: Any) -> dict[str, Any]:
    return {"choices": [{"message": {"role": "assistant", "content": content}}]}


def test_the_call_sends_the_two_texts_to_the_model_with_the_key_and_gives_one_line() -> None:
    server = _Server(200, _answer('"now add\n a test"'))
    try:
        assert guess.ask(server.url, "the-key", ASKED, "Done.") == "now add a test"
        path, headers, sent = server.got[0]
    finally:
        server.close()
    assert path == "/v1/chat/completions" and headers["Authorization"] == "Bearer the-key"
    assert sent["model"] == guess.MODEL and all(sent[k] == v for k, v in guess.MODEL_EXTRA.items())
    assert ASKED in sent["messages"][-1]["content"] and "Done." in sent["messages"][-1]["content"]


def test_the_call_gives_nothing_for_no_content_says_a_rate_limit_and_follows_no_redirect() -> None:
    elsewhere = _Server(200, _answer("followed"))
    try:
        for status, body, location, outcome in ((200, _answer(None), None, ""), (429, {}, None, guess.RateLimited),
                                                (302, {}, elsewhere.url + "/chat/completions", ValueError)):
            server = _Server(status, body, location)
            try:
                if isinstance(outcome, str):
                    assert guess.ask(server.url, "k", ASKED, "Done.") == outcome
                else:
                    with pytest.raises(outcome) as raised:
                        guess.ask(server.url, "the-key", ASKED, "Done.")
                    assert "the-key" not in str(raised.value)
                assert len(server.got) == 1
            finally:
                server.close()
        assert elsewhere.got == []
    finally:
        elsewhere.close()


def test_the_key_is_read_from_the_environment_as_the_bridge_reads_it(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGENT_BRIDGE_NVIDIA_KEY_ENV", raising=False)
    monkeypatch.delenv("NVIDIA_API_KEY", raising=False)
    monkeypatch.setenv("AGENT_BRIDGE_NVIDIA_BASE_URL", "http://127.0.0.1:9/v1")
    assert guess.endpoint() is None
    monkeypatch.setenv("NVIDIA_API_KEY", "the-key")
    assert guess.endpoint() == ("http://127.0.0.1:9/v1", "the-key")


# --- the window ---------------------------------------------------------------------------------------------------


async def test_the_guess_shows_dim_after_a_reply_and_right_fills_it_in() -> None:
    stand = Stand()
    app, orch = window([turn(1)], stand)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*ASKED, "enter")
        await wait_until(pilot, lambda: app.guess == "now add a test")
        assert "now add a test" in app.prompt.placeholder and stand.calls == [(ASKED, "Done: three tries on a 503.")]
        await pilot.press("right")
        assert app.prompt.text == "now add a test" and len(orch.called("send")) == 1


async def test_an_answer_after_the_wait_is_dropped() -> None:
    clock = Clock()
    stand = Stand(then=lambda: setattr(clock, "now", clock.now + guess.WAIT_SECONDS + 1))
    app, _ = window([turn(1)], stand, clock=clock)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*ASKED, "enter")
        await _settled(pilot, app, stand)
        assert stand.calls and app.guess == "" and app.prompt.placeholder == PROMPT_HINT


async def test_an_answer_that_comes_while_the_owner_types_is_dropped() -> None:
    gate = threading.Event()
    stand = Stand(gate=gate)
    app, _ = window([turn(1)], stand)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*ASKED, "enter")
        await wait_until(pilot, lambda: stand.calls)
        await pilot.press("x")
        gate.set()
        await _settled(pilot, app, stand)
        assert app.guess == ""


async def test_an_answer_that_comes_after_the_next_message_went_is_dropped() -> None:
    gate = threading.Event()
    stand = Stand("old guess", "", gate=gate)
    app, _ = window([turn(1), turn(2)], stand)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*ASKED, "enter")
        await wait_until(pilot, lambda: stand.calls)
        await pilot.press(*"again", "enter")
        await wait_until(pilot, lambda: len(stand.calls) == 2 or (not app.busy and app.turn_id is None
                                                                   and len(app.orchestrator.called("send")) == 2))
        gate.set()
        await _settled(pilot, app, stand)
        assert app.guess == ""


async def test_nothing_is_asked_while_a_message_waits_to_be_sent() -> None:
    import dataclasses

    stand = Stand()
    app, orch = window([[TurnStarted("t1")], turn(2, "Second reply.")], stand,
                       caps=dataclasses.replace(CAPS, steer=False))
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*ASKED, "enter")
        await wait_until(pilot, lambda: app.turn_id == "t1")
        await pilot.press(*"next", "enter")
        await wait_until(pilot, lambda: app.queue == ["next"])
        orch.push(act("message", text="First reply."), TurnEnded("t1"))
        await _settled(pilot, app, stand)
        assert stand.calls == [("next", "Second reply.")]


@pytest.mark.filterwarnings("error::pytest.PytestUnhandledThreadExceptionWarning")  # nothing said, not even on stderr
async def test_no_key_and_a_failed_call_show_nothing_and_a_rate_limit_pauses_the_guess() -> None:
    for stand, endpoint in ((Stand(), lambda: None), (Stand(fails=ValueError("HTTP 500")), None)):
        app, _ = window([turn(1)], stand, **({"endpoint": endpoint} if endpoint else {}))
        async with app.run_test(size=SIZE) as pilot:
            await started(pilot, app)
            await pilot.press(*ASKED, "enter")
            await wait_until(pilot, lambda: not app.busy and app.turn_id is None)
            await pilot.pause(0.3)
            assert app.guess == "" and app.prompt.placeholder == PROMPT_HINT and not rows(app, ErrorRow)
            assert len(stand.calls) == (0 if endpoint else 1)
    limited = Stand(fails=guess.RateLimited())
    app, _ = window([turn(1), turn(2)], limited)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*ASKED, "enter")
        await _settled(pilot, app, limited)
        assert app.guesser is not None and app.guesser.paused_until > 0
        await pilot.press(*"again", "enter")
        await wait_until(pilot, lambda: len(app.orchestrator.called("send")) == 2 and not app.busy
                         and app.turn_id is None)
        await pilot.pause(0.2)
        assert len(limited.calls) == 1 and app.guess == "" and not rows(app, ErrorRow)


async def test_a_guess_shown_goes_when_a_sub_agent_of_its_turn_later_reads_a_secrets_file() -> None:
    stand = Stand()
    task = TaskUpdated("c1", "started", kind="agent", backend="codex", name="m", activity=True)
    app, orch = window([turn(1, "Done.", task)], stand)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*ASKED, "enter")
        await wait_until(pilot, lambda: app.guess == "now add a test")
        orch.push(TaskActivity("c1", StreamEvent("tool_call", tool="Read", input={"file_path": ".env"}, item_id="r")))
        await wait_until(pilot, lambda: app.guess == "" and app.prompt.placeholder == PROMPT_HINT)


async def test_the_config_row_says_what_goes_to_nvidia_and_off_stops_it_at_once(tmp_path: Path) -> None:
    stand = Stand()
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"guess_nvidia": "on"}), encoding="utf-8")
    app, _ = window([turn(1)], stand, settings=load_settings(path), agent_names=("codex",))
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"/config", "enter")
        await wait_until(pilot, lambda: app.choice.is_open and app.choice.purpose == CONFIG)
        labels = [item.label for item in app.choice.items]
        number = next(n for n, label in enumerate(labels, 1) if label.startswith("Next-message guess by NVIDIA"))
        await pilot.press(str(number))
        await wait_until(pilot, lambda: app.choice.purpose == CONFIG_ROW + GUESS_NVIDIA_ROW)
        assert any(item.description == GUESS_NVIDIA_ON and "NVIDIA" in item.description for item in app.choice.items)
        off = next(n for n, item in enumerate(app.choice.items, 1) if item.id == "off")
        await pilot.press(str(off))
        await wait_until(pilot, lambda: app.guesser is None)
        await pilot.press("escape", "escape")
        await pilot.press(*ASKED, "enter")
        await wait_until(pilot, lambda: not app.busy and app.turn_id is None)
        await pilot.pause(0.2)
        assert stand.calls == [] and json.loads(path.read_text(encoding="utf-8"))["guess_nvidia"] == "off"

"""The Codex chat adapter, played against captured `codex app-server` sessions. No test starts the real CLI.

`tests/rpc_standin.py` stands in for `codex app-server --stdio`: it plays one fixture from
`tests/fixtures/chat/codex/`, matching what the adapter writes by method only, and logs every line it
reads, so each test checks both the events the screen gets and the params the adapter wrote. The
fixtures are sanitised captures of Codex 0.172.0. A variant of a fixture is built in memory: an
inserted `exit` step, a line copied with another thread id, a reply swapped for an error.
"""

from __future__ import annotations

import asyncio
import copy
import json
import os
import sys
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import pytest

from agent_bridge import __version__
from agent_bridge.chat import cli
from agent_bridge.chat import codex as codex_adapter
from agent_bridge.chat.codex import (
    BRIDGE_TOOLS,
    DEFAULT_MODE,
    NOT_LOGGED_IN,
    UNHANDLED_NOTICE,
    CodexOrchestrator,
    item_events,
    mode_after_plan,
    mode_problem,
)
from agent_bridge.chat.contract import (
    Activity,
    ApprovalClosed,
    ApprovalRequested,
    Busy,
    CallFailed,
    ImageAttachment,
    McpServer,
    Orchestrator,
    OrchestratorError,
    Question,
    QuestionOption,
    RateLimit,
    SessionEnded,
    SessionOptions,
    SessionReady,
    StateChanged,
    TurnEnded,
    TurnStarted,
    Unsupported,
    UsageUpdated,
)
from agent_bridge.process_control import is_pid_alive

FIXTURES = Path(__file__).parent / "fixtures" / "chat" / "codex"
STANDIN = Path(__file__).parent / "rpc_standin.py"
WAIT = 15.0
THREAD = "00000000-0000-7000-8000-000000000002"
CODEX_TURN = "00000000-0000-7000-8000-000000000003"
CHILD = "00000000-0000-7000-8000-000000000099"
RIVERS = "Write about 70 words on why rivers bend. Use no tools."
BRIDGE_CONFIG = {"mcp_servers": {"agent-bridge": {"tools": {
    name: {"approval_mode": "approve"} for name in ("run", "jobs", "cancel", "usage", "backends")}}}}
# What `thread/start` carries in the default mode, besides `cwd` and `model`.
DEFAULT_THREAD = {"approvalPolicy": "never", "sandbox": "workspace-write", "config": BRIDGE_CONFIG}


def _steps(name: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in (FIXTURES / f"{name}.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()]


def _at(steps: list[dict[str, Any]], pred: Callable[[dict[str, Any]], bool]) -> int:
    """The index of the first step whose message matches."""
    return next(i for i, st in enumerate(steps) if isinstance(st.get("msg"), dict) and pred(st["msg"]))


def _method(name: str) -> Callable[[dict[str, Any]], bool]:
    return lambda msg: msg.get("method") == name


def _item(method: str, item_type: str) -> Callable[[dict[str, Any]], bool]:
    return lambda msg: msg.get("method") == method and msg["params"]["item"]["type"] == item_type


def _reply_to(steps: list[dict[str, Any]], method: str) -> int:
    """The index of the `in` reply to the client request `method`."""
    ask = steps[_at(steps, lambda m: m.get("method") == method and m.get("id") is not None)]["msg"]["id"]
    return _at(steps, lambda m: "method" not in m and m.get("id") == ask)


def _interrupted_end(steps: list[dict[str, Any]]) -> dict[str, Any]:
    end = copy.deepcopy(steps[_at(steps, _method("turn/completed"))])
    end["msg"]["params"]["turn"].update({"status": "interrupted", "items": [], "error": None, "durationMs": 900})
    return end


async def until(pred: Callable[[], bool], timeout: float = WAIT) -> None:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not pred():
        if loop.time() > end:
            raise AssertionError("the condition did not hold in time")
        await asyncio.sleep(0.01)


class Session:
    """One adapter driving the stand-in through a fixture, with every event kept in order."""

    def __init__(self, tmp_path: Path, fixture: str | list[dict[str, Any]], **kwargs: Any) -> None:
        steps = _steps(fixture) if isinstance(fixture, str) else fixture
        tmp_path.mkdir(parents=True, exist_ok=True)
        path = tmp_path / "fixture.jsonl"
        path.write_text("".join(json.dumps(s, ensure_ascii=False) + "\n" for s in steps), encoding="utf-8")
        self.tmp_path = tmp_path
        self.log = tmp_path / "standin.log"
        self.wire: list[tuple[str, dict[str, Any]]] = []
        kwargs.setdefault("command", [sys.executable, str(STANDIN), str(path), str(self.log)])
        kwargs.setdefault("wire_log", lambda direction, obj: self.wire.append((direction, obj)))
        self.orch = CodexOrchestrator(**kwargs)
        self.events: list[Any] = []
        self._queue: asyncio.Queue[Any] = asyncio.Queue()
        self._pump: asyncio.Task[None] | None = None

    async def start(self, **options: Any) -> None:
        options.setdefault("cwd", str(self.tmp_path))
        self._pump = asyncio.create_task(self._run_pump())
        await self.orch.start(SessionOptions(**options))

    async def _run_pump(self) -> None:
        async for event in self.orch.events():
            await self._queue.put(event)

    async def until(self, pred: Callable[[Any], bool], timeout: float = WAIT) -> list[Any]:
        """Events up to and including the first that matches; on a timeout, what came (the caller's assert fails)."""
        got: list[Any] = []
        loop = asyncio.get_running_loop()
        end = loop.time() + timeout
        while loop.time() < end:
            try:
                event = await asyncio.wait_for(self._queue.get(), end - loop.time())
            except (TimeoutError, asyncio.TimeoutError):
                break
            got.append(event)
            self.events.append(event)
            if pred(event):
                break
        return got

    async def ready(self, **options: Any) -> SessionReady:
        await self.start(**options)
        got = await self.until(lambda e: isinstance(e, (SessionReady, SessionEnded)))
        assert got and isinstance(got[-1], SessionReady), got
        return got[-1]

    async def turn(self, text: str, **kw: Any) -> list[Any]:
        await self.orch.send(text, **kw)
        return await self.until(lambda e: isinstance(e, TurnEnded))

    async def close(self) -> list[Any]:
        await asyncio.wait_for(self.orch.close(), WAIT)
        rest = await self.until(lambda e: isinstance(e, SessionEnded))
        if self._pump is not None:
            await asyncio.wait_for(self._pump, WAIT)
        return rest

    def records(self, kind: str) -> list[dict[str, Any]]:
        if not self.log.exists():
            return []
        rows = [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines() if line.strip()]
        return [r for r in rows if r["k"] == kind]

    def written(self) -> list[dict[str, Any]]:
        return [r["msg"] for r in self.records("recv")]

    def params(self, method: str) -> list[Any]:
        return [m.get("params") for m in self.written() if m.get("method") == method]


def _of(events: list[Any], cls: type) -> list[Any]:
    return [e for e in events if isinstance(e, cls)]


def _activity(events: list[Any], kind: str | None = None) -> list[Any]:
    return [e.event for e in events if isinstance(e, Activity) and (kind is None or e.event.kind == kind)]


def _next_if_queued(gen: AsyncIterator[Any]) -> Any:
    """The next event when it is already queued, else None. No other task runs in between."""
    step = gen.__anext__()
    try:
        step.send(None)  # type: ignore[attr-defined]
    except StopIteration as stop:
        return stop.value
    step.close()  # type: ignore[attr-defined]
    return None


# --- Start-up -----------------------------------------------------------------------------------


async def test_it_is_an_orchestrator() -> None:
    assert isinstance(CodexOrchestrator(), Orchestrator)


async def test_start_up_writes_exactly_the_handshake_and_session_ready_comes_first(tmp_path: Path) -> None:
    s = Session(tmp_path, "stream")
    await s.start()
    first = await s.until(lambda e: True)
    ready = first[0]
    assert isinstance(ready, SessionReady), first
    written = s.written()
    assert [m.get("method") for m in written] == ["initialize", "initialized", "account/read", "model/list",
                                                   "thread/start"]
    assert all("jsonrpc" not in m for m in written)
    assert written[0]["params"] == {"clientInfo": {"name": "abc", "title": "abc", "version": __version__},
                                    "capabilities": {"experimentalApi": True}}
    assert written[1] == {"method": "initialized"}
    assert written[2]["params"] == {} and written[3]["params"] == {}
    assert written[4]["params"] == {"cwd": str(tmp_path), **DEFAULT_THREAD}
    assert s.records("mismatch") == []
    assert s.records("start")[0]["argv"] == ["app-server", "--stdio"]

    assert (ready.orchestrator, ready.version, ready.session_id) == ("codex", "0.172.0", THREAD)
    assert (ready.model, ready.effort, ready.mode, ready.cwd) == ("gpt-6.2-sol", "xhigh", "workspace", str(tmp_path))
    caps = ready.capabilities
    assert [m.id for m in caps.modes] == ["workspace", "ask", "plan"]
    assert [m.id for m in caps.models] == ["gpt-6.2-sol", "gpt-6.2-astra", "gpt-6.1-terra"]
    sol = caps.models[0]
    assert sol.label == "GPT-6.2-Sol" and sol.description == "Fast, go-to model for coding and everyday work."
    assert sol.efforts == ("low", "medium", "high", "xhigh", "max", "ultra") and sol.default_effort == "low"
    assert caps.images and caps.interrupt and caps.context_meter
    assert not (caps.resume or caps.slash_passthrough or caps.background_tasks or caps.stop_task)
    await s.close()


async def test_hidden_models_are_not_offered(tmp_path: Path) -> None:
    steps = _steps("stream")
    models = steps[_reply_to(steps, "model/list")]["msg"]["result"]["data"]
    models[1]["hidden"] = True
    s = Session(tmp_path, steps)
    ready = await s.ready()
    assert [m.id for m in ready.capabilities.models] == ["gpt-6.2-sol", "gpt-6.1-terra"]
    await s.close()


async def test_a_model_and_effort_asked_for_go_to_thread_start_and_every_turn_start(tmp_path: Path) -> None:
    s = Session(tmp_path, "stream")
    ready = await s.ready(model="gpt-6.2-astra", effort="medium")
    assert s.params("thread/start") == [{"cwd": str(tmp_path), "model": "gpt-6.2-astra", **DEFAULT_THREAD}]
    assert ready.effort == "medium"
    await s.turn(RIVERS)
    assert s.params("turn/start") == [{"threadId": THREAD, "input": [{"type": "text", "text": RIVERS}],
                                       "effort": "medium"}]
    await s.close()


async def test_config_overrides_and_extra_args_follow_the_route_arguments(tmp_path: Path) -> None:
    s = Session(tmp_path, "stream", config_overrides=['model_provider="nvidia"', "model_reasoning_effort=low"])
    await s.ready(extra_args=("--some-flag",))
    assert s.records("start")[0]["argv"] == ["app-server", "--stdio", "-c", 'model_provider="nvidia"',
                                             "-c", "model_reasoning_effort=low", "--some-flag"]
    await s.close()


async def test_the_child_environment_drops_the_bridge_markers_and_adds_the_session_env(tmp_path: Path) -> None:
    base = dict(os.environ)
    base.update({"AGENT_BRIDGE_PARENT_JOB": "codex-1", "AGENT_BRIDGE_PARENT_OWNER": "owner",
                 "CHAT_TEST_KEEP": "kept", "CLAUDECODE": "1"})
    s = Session(tmp_path, "stream", base_env=base)
    await s.ready(env={"CHAT_TEST_EXTRA": "added"})
    await s.close()
    names = {n.upper() for n in s.records("start")[0]["env_names"]}
    expected = {k.upper() for k in base} - {"AGENT_BRIDGE_PARENT_JOB", "AGENT_BRIDGE_PARENT_OWNER"}
    assert names == expected | {"CHAT_TEST_EXTRA"}


async def test_unsupported_options_end_the_session_before_any_process_starts(tmp_path: Path) -> None:
    cases = {"resume": ({"resume": "x"}, "--resume"), "continue": ({"continue_last": True}, "--continue")}
    for name, (options, flag) in cases.items():
        s = Session(tmp_path / name, "stream")
        await s.start(**options)
        got = await s.until(lambda e: isinstance(e, SessionEnded))
        assert got == [SessionEnded("failed_to_start", None, f"{flag} is not supported on Codex yet.")]
        assert s.records("start") == [] and not s.log.exists()
        await asyncio.wait_for(s._pump, WAIT)  # type: ignore[arg-type]
        await s.orch.close()


async def test_not_logged_in_is_one_failed_start_and_leaves_no_process(tmp_path: Path) -> None:
    s = Session(tmp_path, "logged_out")
    await s.start()
    got = await s.until(lambda e: isinstance(e, SessionEnded))
    assert got == [SessionEnded("failed_to_start", None, NOT_LOGGED_IN)]
    assert NOT_LOGGED_IN == "Codex is not logged in. Run `codex login` in a terminal, then start abc again."
    await asyncio.wait_for(s._pump, WAIT)  # type: ignore[arg-type]
    pid = s.records("start")[0]["pid"]
    await until(lambda: not is_pid_alive(pid))
    assert "thread/start" not in [m.get("method") for m in s.written()]
    await s.orch.close()
    assert not await s.until(lambda e: True, timeout=0.3)


async def test_an_api_key_account_starts_normally(tmp_path: Path) -> None:
    s = Session(tmp_path, "reasoning")
    ready = await s.ready()
    assert ready.session_id == THREAD and ready.model == "nvidia/nemotron-3-ultra-550b-a55b"
    await s.close()


async def test_an_error_reply_during_start_up_is_one_failed_start(tmp_path: Path) -> None:
    steps = _steps("stream")
    at = _reply_to(steps, "thread/start")
    steps[at]["msg"] = {"id": steps[at]["msg"]["id"], "error": {"code": -32600, "message": "no such folder"}}
    s = Session(tmp_path, steps[: at + 1])
    await s.start()
    got = await s.until(lambda e: isinstance(e, SessionEnded))
    assert got == [SessionEnded("failed_to_start", None, "Codex refused thread/start: no such folder")]
    pid = s.records("start")[0]["pid"]
    await until(lambda: not is_pid_alive(pid))
    await s.orch.close()


async def test_a_process_that_exits_during_start_up_is_one_failed_start(tmp_path: Path) -> None:
    steps = _steps("stream")[:2] + [{"dir": "stderr", "line": "bad config"}, {"dir": "exit", "code": 2}]
    s = Session(tmp_path, steps)
    await s.start()
    got = await s.until(lambda e: isinstance(e, SessionEnded))
    assert len(got) == 1 and got[0].reason == "failed_to_start" and got[0].exit_code == 2
    assert "Codex exited with code 2" in (got[0].error or "") and "bad config" in (got[0].error or "")
    await s.orch.close()


async def test_a_missing_binary_is_a_failed_start(tmp_path: Path) -> None:
    missing = str(tmp_path / "no-such-codex.exe")
    s = Session(tmp_path, "stream", command=[missing])
    await s.start()
    got = await s.until(lambda e: isinstance(e, SessionEnded))
    assert len(got) == 1 and got[0].reason == "failed_to_start" and missing in (got[0].error or "")
    await s.orch.close()


async def test_usage_and_servers_that_come_before_session_ready_are_sent_after_it(tmp_path: Path) -> None:
    steps = _steps("stream")
    early = [copy.deepcopy(steps[_at(steps, _method("account/rateLimits/updated"))]),
             copy.deepcopy(steps[_at(steps, _method("mcpServer/startupStatus/updated"))])]
    early[1]["msg"]["params"]["status"] = "ready"
    ask = _at(steps, lambda m: m.get("method") == "thread/start")
    s = Session(tmp_path, steps[:ask] + early + steps[ask: _reply_to(steps, "thread/start") + 1])
    await s.start()
    got = await s.until(lambda e: isinstance(e, UsageUpdated))
    assert [type(e) for e in got] == [SessionReady, UsageUpdated]
    assert got[0].mcp_servers == (McpServer("server-b", "ready"),)
    assert got[1] == UsageUpdated(limits=(RateLimit("5h", 12.0, "2027-01-15T08:00:00+00:00"),
                                          RateLimit("weekly", 34.0, "2027-01-21T02:53:20+00:00")))
    await s.close()


async def test_mcp_servers_send_session_ready_again_once_they_have_settled(tmp_path: Path) -> None:
    s = Session(tmp_path, "decline_command")
    first = await s.ready()
    assert first.mcp_servers == ()
    await _turn_answering(s, "Run this exact command and tell me what happened: py -c \"print(7*7)\"", lambda _: "deny")
    await s.close()
    readies = _of(s.events, SessionReady)
    assert len(readies) == 2  # starting, ready and ready again: six lines per server set, one repeat
    assert readies[1].mcp_servers == (McpServer("server-b", "ready"), McpServer("server-c", "ready"),
                                      McpServer("agent-bridge", "ready"))
    assert readies[1].session_id == first.session_id


# --- A turn -------------------------------------------------------------------------------------


async def test_turn_started_is_queued_before_send_returns(tmp_path: Path) -> None:
    s = Session(tmp_path, "stream")
    gen = s.orch.events()
    await s.orch.start(SessionOptions(cwd=str(tmp_path)))
    assert isinstance(await asyncio.wait_for(gen.__anext__(), WAIT), SessionReady)
    await s.orch.send(RIVERS)
    started = _next_if_queued(gen)
    assert started == TurnStarted("t1", "user")
    rest: list[Any] = []
    while not rest or not isinstance(rest[-1], TurnEnded):
        rest.append(await asyncio.wait_for(gen.__anext__(), WAIT))
    assert rest[-1].turn_id == "t1"
    await s.orch.close()
    while not isinstance(rest[-1], SessionEnded):
        rest.append(await asyncio.wait_for(gen.__anext__(), WAIT))


async def test_a_streamed_reply_is_pieces_then_the_whole_message_and_the_turn_ends_completed(tmp_path: Path) -> None:
    s = Session(tmp_path, "stream")
    await s.ready()
    events = await s.turn(RIVERS)
    assert s.params("turn/start") == [{"threadId": THREAD, "input": [{"type": "text", "text": RIVERS}]}]
    pieces = _activity(events, "message_delta")
    messages = _activity(events, "message")
    assert len(pieces) == 86 and len(messages) == 1
    assert {p.item_id for p in pieces} == {messages[0].item_id} == {"msg_0001"}
    assert "".join(p.text for p in pieces) == messages[0].text and messages[0].text.startswith("Rivers bend")
    assert messages[0].raw_type == "item/completed:agentMessage" and pieces[0].raw_type == "item/agentMessage/delta"
    end = events[-1]
    assert isinstance(end, TurnEnded) and (end.turn_id, end.status, end.error) == ("t1", "completed", None)
    assert end.usage == {"totalTokens": 17229, "inputTokens": 17139, "cachedInputTokens": 13952,
                         "cacheWriteInputTokens": 0, "outputTokens": 90, "reasoningOutputTokens": 0}
    assert end.duration_s == 5.875
    await s.close()


async def test_token_usage_and_rate_limits_become_usage_updated(tmp_path: Path) -> None:
    s = Session(tmp_path, "stream")
    await s.ready()
    events = await s.turn(RIVERS)
    usage = _of(events, UsageUpdated)
    context = [u for u in usage if u.context_used is not None]
    assert len(context) == 1
    assert (context[0].context_used, context[0].context_size) == (17229, 475000)
    assert context[0].tokens == {"totalTokens": 17229, "inputTokens": 17139, "cachedInputTokens": 13952,
                                 "cacheWriteInputTokens": 0, "outputTokens": 90, "reasoningOutputTokens": 0}
    limits = [u.limits for u in usage if u.limits]
    assert limits == [(RateLimit("5h", 12.0, "2027-01-15T08:00:00+00:00"),
                       RateLimit("weekly", 34.0, "2027-01-21T02:53:20+00:00"))]
    await s.close()


async def test_refresh_usage_asks_for_rate_limits_and_reports_them_with_the_context(tmp_path: Path) -> None:
    s = Session(tmp_path, "usage")
    await s.ready()
    await s.turn(RIVERS)
    await s.orch.refresh_usage()
    got = await s.until(lambda e: isinstance(e, UsageUpdated))
    assert s.params("account/rateLimits/read") == [{}]
    assert got[-1] == UsageUpdated(context_used=17229, context_size=475000,
                                   limits=(RateLimit("5h", 12.0, "2027-01-15T08:00:00+00:00"),
                                           RateLimit("weekly", 34.0, "2027-01-21T02:53:20+00:00")))
    await s.close()


async def test_a_refused_rate_limit_read_reports_only_the_context(tmp_path: Path) -> None:
    steps = _steps("usage")
    at = _reply_to(steps, "account/rateLimits/read")
    steps[at]["msg"] = {"id": steps[at]["msg"]["id"], "error": {
        "code": -32600, "message": "codex account authentication required to read rate limits"}}
    s = Session(tmp_path, steps)
    await s.ready()
    await s.turn(RIVERS)
    await s.orch.refresh_usage()
    got = await s.until(lambda e: isinstance(e, UsageUpdated))
    assert got[-1] == UsageUpdated(context_used=17229, context_size=475000)
    rest = await s.close()
    assert not _of(got + rest, CallFailed)


async def test_a_command_is_a_command_row_then_its_result(tmp_path: Path) -> None:
    steps = _steps("command")
    started = steps[_at(steps, lambda m: m.get("method") == "item/started"
                        and m["params"]["item"]["type"] == "commandExecution")]["msg"]["params"]["item"]
    s = Session(tmp_path, steps)
    await s.ready()
    events = await s.turn('Run this exact command and tell me what it printed: py -c "print(6*7)"')
    command, = _activity(events, "command")
    result, = _activity(events, "command_result")
    assert command.text == started["commandActions"][0]["command"] == 'py -c "print(6*7)"'
    assert command.input == started["command"] and command.item_id == started["id"]
    assert command.status == "inProgress" and command.raw_type == "item/started:commandExecution"
    assert (result.output, result.exit_code, result.status) == ("42\r\n", 0, "completed")
    assert result.item_id == command.item_id and result.text == command.text
    assert result.raw_type == "item/completed:commandExecution"
    assert events[-1].status == "completed"
    await s.close()


async def test_reasoning_streams_as_thinking_pieces_then_the_whole_text(tmp_path: Path) -> None:
    s = Session(tmp_path, "reasoning")
    await s.ready()
    events = await s.turn("Reply with the single word: ok")
    pieces = _activity(events, "thinking_delta")
    thinking, = _activity(events, "thinking")
    assert len(pieces) == 5 and {p.item_id for p in pieces} == {thinking.item_id} == {"rs_0001"}
    assert thinking.text == 'The user is asking me to reply with the single word "ok". This is a simple request.'
    assert "".join(p.text for p in pieces) == thinking.text
    assert [m.text for m in _activity(events, "message")] == ["ok"]
    await s.close()


async def test_a_warning_inside_a_turn_is_a_notice(tmp_path: Path) -> None:
    s = Session(tmp_path, "reasoning")
    await s.ready()
    events = await s.turn("Reply with the single word: ok")
    warnings = [n for n in _activity(events, "notice") if n.raw_type == "warning"]
    assert [w.text for w in warnings] == ["Model metadata for `nvidia/nemotron-3-ultra-550b-a55b` not found. "
                                          "Defaulting to fallback metadata; this can degrade performance and cause "
                                          "issues."]
    assert not [u for u in _of(events, UsageUpdated) if u.limits]  # an API-key provider has no windows
    await s.close()


async def test_lines_with_no_turn_open_are_dropped(tmp_path: Path) -> None:
    steps = _steps("stream")
    end = _at(steps, _method("turn/completed"))
    item = copy.deepcopy(steps[_at(steps, lambda m: m.get("method") == "item/completed"
                                   and m["params"]["item"]["type"] == "agentMessage")])
    late = [
        {"dir": "in", "msg": {"method": "warning", "params": {"threadId": THREAD, "message": "late warning"}}},
        item,
        {"dir": "raw", "line": "not json between turns"},
        {"dir": "in", "msg": {"method": "account/rateLimits/updated", "params": {"rateLimits": {
            "primary": {"usedPercent": 50, "windowDurationMins": 300, "resetsAt": 1800000000}}}}},
    ]
    s = Session(tmp_path, steps[: end + 1] + late)
    await s.ready()
    await s.turn(RIVERS)
    after = await s.until(lambda e: isinstance(e, UsageUpdated) and e.limits and e.limits[0].used_percent == 50.0)
    assert after and not _of(after, Activity) and not _of(after, TurnStarted)
    await s.close()


async def test_a_failed_turn_carries_its_message_on_turn_ended_only(tmp_path: Path) -> None:
    s = Session(tmp_path, "failed_turn")
    await s.ready()
    events = await s.turn("Say ok.")
    message = "The 'no-such-model-zz' model is not supported when using Codex with a ChatGPT account."
    ends = _of(events, TurnEnded)
    assert len(ends) == 1 and (ends[0].status, ends[0].error, ends[0].duration_s) == ("failed", message, 2.33)
    assert not _activity(events, "error")
    assert all(message not in (a.text or "") for a in _activity(events))
    await s.close()


async def test_retries_are_notices_and_the_final_failure_is_on_turn_ended_only(tmp_path: Path) -> None:
    s = Session(tmp_path, "unauthorized_turn")
    await s.ready()
    events = await s.turn("Say ok.")
    retries = [n.text for n in _activity(events, "notice") if n.raw_type == "error"]
    assert retries == [f"Reconnecting... {n}/5" for n in (2, 3, 4, 5, 1, 2, 3, 4, 5)]
    assert len([n for n in _activity(events, "notice") if n.raw_type == "warning"]) == 1
    end = events[-1]
    assert end.status == "failed" and (end.error or "").startswith("unexpected status 401 Unauthorized")
    assert all(end.error not in (a.text or "") for a in _activity(events))
    await s.close()


async def test_an_error_reply_to_turn_start_fails_the_turn(tmp_path: Path) -> None:
    steps = _steps("stream")
    at = _reply_to(steps, "turn/start")
    steps[at]["msg"] = {"id": steps[at]["msg"]["id"], "error": {"code": -32600, "message": "input too large"}}
    s = Session(tmp_path, steps[: at + 1])
    await s.ready()
    events = await s.turn(RIVERS)
    assert events[-1] == TurnEnded("t1", "failed", "input too large")
    await s.close()


async def test_a_server_request_that_is_not_an_approval_gets_an_error_reply(tmp_path: Path) -> None:
    steps = _steps("stream")
    end = _at(steps, _method("turn/completed"))
    ask = [{"dir": "in", "msg": {"id": 50, "method": "item/tool/call",
                                 "params": {"threadId": THREAD}}},
           {"dir": "out", "msg": {"id": 50, "error": {"code": -32601, "message": "any"}}}]
    s = Session(tmp_path, steps[:end] + ask + steps[end:])
    await s.ready()
    await s.turn(RIVERS)
    answers = [m for m in s.written() if "method" not in m]
    assert len(answers) == 1 and answers[0]["id"] == 50 and answers[0]["error"]["code"] == -32601
    assert "result" not in answers[0]
    await s.close()


async def test_another_threads_lines_are_ignored(tmp_path: Path) -> None:
    steps = _steps("stream")
    plain = Session(tmp_path / "plain", steps)
    await plain.ready()
    baseline = await plain.turn(RIVERS)
    await plain.close()

    def child(index: int) -> dict[str, Any]:
        line = copy.deepcopy(steps[index])
        line["msg"]["params"]["threadId"] = CHILD
        return line

    picks = [_at(steps, _method("turn/started")),
             _at(steps, _item("item/started", "agentMessage")),
             _at(steps, _method("item/agentMessage/delta")),
             _at(steps, _item("item/completed", "agentMessage")),
             _at(steps, _method("thread/tokenUsage/updated")),
             _at(steps, _method("turn/completed"))]
    first_delta = picks[2]
    mixed = steps[:first_delta] + [child(i) for i in picks] + steps[first_delta:]
    s = Session(tmp_path / "mixed", mixed)
    await s.ready()
    events = await s.turn(RIVERS)
    assert _activity(events) == _activity(baseline)
    assert [type(e) for e in events if not isinstance(e, Activity)] == [
        type(e) for e in baseline if not isinstance(e, Activity)]
    assert len(_of(events, TurnEnded)) == 1 and events[-1] == baseline[-1]
    assert not await s.until(lambda e: True, timeout=0.3)
    await s.close()


async def test_send_while_a_turn_runs_raises_busy(tmp_path: Path) -> None:
    s = Session(tmp_path, "stream")
    await s.ready()
    await s.orch.send(RIVERS)
    with pytest.raises(Busy):
        await s.orch.send("again")
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert len(_of(events, TurnStarted)) == 1 and len(s.params("turn/start")) == 1
    await s.close()


async def test_interrupt_writes_turn_interrupt_with_codex_turn_id(tmp_path: Path) -> None:
    steps = _steps("stream")
    first_delta = _at(steps, _method("item/agentMessage/delta"))
    tail = [{"dir": "out", "msg": {"id": 50, "method": "turn/interrupt", "params": {}}},
            {"dir": "in", "msg": {"id": 50, "result": {}}},
            _interrupted_end(steps)]
    s = Session(tmp_path, steps[: first_delta + 1] + tail)
    await s.ready()
    await s.orch.send(RIVERS)
    await s.until(lambda e: isinstance(e, Activity) and e.event.kind == "message_delta")
    await s.orch.interrupt()
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert events[-1] == TurnEnded("t1", "interrupted", None, None, 0.9)
    await s.close()
    assert s.params("turn/interrupt") == [{"threadId": THREAD, "turnId": CODEX_TURN}]


async def test_an_interrupt_before_the_turn_start_reply_is_sent_once_the_id_is_known(tmp_path: Path) -> None:
    steps = _steps("stream")
    ask = _at(steps, lambda m: m.get("method") == "turn/start")
    started = _at(steps, _method("turn/started"))
    tail = [{"dir": "out", "msg": {"id": 50, "method": "turn/interrupt", "params": {}}},
            {"dir": "in", "msg": {"id": 50, "result": {}}},
            _interrupted_end(steps)]
    s = Session(tmp_path, steps[: ask + 1] + [{"dir": "sleep", "s": 0.4}] + steps[ask + 1: started + 1] + tail)
    await s.ready()
    await s.orch.send(RIVERS)
    await s.orch.interrupt()
    assert not [m for d, m in s.wire if d == "out" and m.get("method") == "turn/interrupt"]
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert events[-1].status == "interrupted"
    await s.close()
    assert s.params("turn/interrupt") == [{"threadId": THREAD, "turnId": CODEX_TURN}]
    reply = next(i for i, (d, m) in enumerate(s.wire) if d == "in" and isinstance(m.get("result"), dict)
                 and "turn" in m["result"])
    asked = next(i for i, (d, m) in enumerate(s.wire) if d == "out" and m.get("method") == "turn/interrupt")
    assert reply < asked


async def test_interrupt_between_turns_does_nothing(tmp_path: Path) -> None:
    s = Session(tmp_path, "stream")
    await s.ready()
    await s.orch.interrupt()
    await s.turn(RIVERS)
    await s.orch.interrupt()
    await s.close()
    assert s.params("turn/interrupt") == []


async def test_images_go_in_as_local_image_items_before_the_text(tmp_path: Path) -> None:
    picture = tmp_path / "picture.png"
    picture.write_bytes(b"\x89PNG on disk")
    pasted = b"\x89PNG pasted"
    s = Session(tmp_path, "stream")
    await s.ready()
    await s.orch.send(RIVERS, [ImageAttachment(path=str(picture)), ImageAttachment(data=pasted)])
    await until(lambda: len(s.params("turn/start")) == 1)
    items = s.params("turn/start")[0]["input"]
    assert items[0] == {"type": "localImage", "path": str(picture)}
    assert items[1]["type"] == "localImage" and items[2] == {"type": "text", "text": RIVERS} and len(items) == 3
    written = Path(items[1]["path"])
    assert written.read_bytes() == pasted and written.suffix == ".png"
    await s.until(lambda e: isinstance(e, TurnEnded))
    assert written.exists()
    await s.close()
    assert not written.exists() and picture.exists()


async def test_the_methods_not_built_yet_say_so(tmp_path: Path) -> None:
    s = Session(tmp_path, "stream")
    await s.ready()
    with pytest.raises(Unsupported):
        await s.orch.stop_task("x")
    with pytest.raises(OrchestratorError):
        await s.orch.answer("1", "allow")
    await s.close()


# --- The end ------------------------------------------------------------------------------------


async def test_a_process_that_dies_mid_turn_fails_the_turn_then_crashes_the_session(tmp_path: Path) -> None:
    steps = _steps("stream")
    first_delta = _at(steps, _method("item/agentMessage/delta"))
    s = Session(tmp_path, steps[: first_delta + 1] + [{"dir": "stderr", "line": "boom"}, {"dir": "exit", "code": 3}])
    await s.ready()
    await s.orch.send(RIVERS)
    events = await s.until(lambda e: isinstance(e, SessionEnded))
    end, ended = events[-2], events[-1]
    assert isinstance(end, TurnEnded) and end.status == "failed" and "code 3" in (end.error or "")
    assert (ended.reason, ended.exit_code) == ("crashed", 3)
    assert (ended.error or "").startswith("Codex exited with code 3: ") and "boom" in ended.error
    await asyncio.wait_for(s._pump, WAIT)  # type: ignore[arg-type]
    await s.orch.close()
    assert not await s.until(lambda e: True, timeout=0.3)


async def test_a_process_that_exits_between_turns_with_code_0_ends_the_session_as_exited(tmp_path: Path) -> None:
    steps = _steps("stream")
    end = _at(steps, _method("turn/completed"))
    s = Session(tmp_path, steps[: end + 1] + [{"dir": "sleep", "s": 0.3}, {"dir": "exit", "code": 0}])
    await s.ready()
    await s.turn(RIVERS)
    events = await s.until(lambda e: isinstance(e, SessionEnded))
    assert events[-1] == SessionEnded("exited", 0, None)
    await s.orch.close()


async def test_an_unreadable_line_in_a_turn_is_a_notice_and_reading_goes_on(tmp_path: Path) -> None:
    steps = _steps("stream")
    first_delta = _at(steps, _method("item/agentMessage/delta"))
    s = Session(tmp_path, steps[:first_delta] + [{"dir": "raw", "line": "this is not json"}] + steps[first_delta:])
    await s.ready()
    events = await s.turn(RIVERS)
    notices = [n.text for n in _activity(events, "notice")]
    assert any("this is not json" in (n or "") for n in notices)
    assert events[-1].status == "completed" and len(_activity(events, "message_delta")) == 86
    await s.close()


async def test_close_during_a_turn_ends_it_first_and_leaves_no_process(tmp_path: Path) -> None:
    steps = _steps("stream")
    first_delta = _at(steps, _method("item/agentMessage/delta"))
    s = Session(tmp_path, steps[: first_delta + 5] + [{"dir": "child"}, {"dir": "hang"}], close_grace_seconds=0.5)
    await s.ready()
    await s.orch.send(RIVERS)
    got = await s.until(lambda e: isinstance(e, Activity) and e.event.text == " small")
    assert len(_activity(got, "message_delta")) == 5  # every line before the hang is in
    await until(lambda: bool(s.records("hang")))
    child = s.records("child")[0]["pid"]
    leader = s.records("start")[0]["pid"]
    assert is_pid_alive(child) and is_pid_alive(leader)
    rest = await s.close()
    assert [type(e) for e in rest] == [TurnEnded, SessionEnded]
    assert rest[0] == TurnEnded("t1", "interrupted") and rest[1].reason == "closed" and rest[1].error is None
    await until(lambda: not is_pid_alive(leader) and not is_pid_alive(child))
    await s.orch.close()
    assert not await s.until(lambda e: True, timeout=0.3)
    with pytest.raises(OrchestratorError):
        await s.orch.send("after close")


# --- Items no capture has -----------------------------------------------------------------------


def test_an_mcp_tool_call_is_a_tool_call_then_its_result() -> None:
    item = {"type": "mcpToolCall", "id": "call_1", "server": "notes", "tool": "search", "status": "inProgress",
            "arguments": {"q": "rivers"}}
    call, = item_events("item/started", item)
    done = dict(item, status="completed", result={"content": [{"type": "text", "text": "two notes"}]})
    result, = item_events("item/completed", done)
    assert (call.kind, call.tool, call.input, call.item_id) == ("tool_call", "notes.search", {"q": "rivers"}, "call_1")
    assert (result.kind, result.output, result.status) == ("tool_result", "two notes", "completed")
    failed, = item_events("item/completed", dict(item, status="failed", error={"message": "server gone"}))
    assert failed.output == "server gone" and failed.raw_type == "item/completed:mcpToolCall"


def test_a_file_change_is_one_file_edit_row_per_file() -> None:
    item = {"type": "fileChange", "id": "patch_1", "status": "completed", "changes": [
        {"path": "a.txt", "kind": {"type": "add"}, "diff": "@@ -0,0 +1 @@\n+ok\n"},
        {"path": "b.txt", "kind": {"type": "update"}, "diff": "@@ -1 +1 @@\n-old\n+new\n"}]}
    assert item_events("item/started", item) == []
    edits = item_events("item/completed", item)
    assert [(e.kind, e.path, e.text, e.item_id) for e in edits] == [
        ("file_edit", "a.txt", "@@ -0,0 +1 @@\n+ok\n", "patch_1:1"),
        ("file_edit", "b.txt", "@@ -1 +1 @@\n-old\n+new\n", "patch_1:2")]
    one, = item_events("item/completed", dict(item, changes=item["changes"][:1]))
    assert one.item_id == "patch_1" and one.status == "completed"


def test_a_web_search_is_a_web_search_tool_call() -> None:
    item = {"type": "webSearch", "id": "ws_1", "query": "why rivers bend"}
    call, = item_events("item/started", item)
    result, = item_events("item/completed", item)
    assert (call.kind, call.tool, call.input) == ("tool_call", "web_search", "why rivers bend")
    assert (result.kind, result.tool, result.item_id) == ("tool_result", "web_search", "ws_1")


def test_reasoning_prefers_its_summary_and_an_empty_one_gives_nothing() -> None:
    item = {"type": "reasoning", "id": "rs_1", "summary": ["First part.", "Second part."], "content": ["raw"]}
    thinking, = item_events("item/completed", item)
    assert thinking.text == "First part.\n\nSecond part."
    assert item_events("item/completed", dict(item, summary=[], content=[])) == []
    assert item_events("item/started", item) == []


def test_compaction_and_unknown_items_are_one_notice_at_completion() -> None:
    assert item_events("item/started", {"type": "contextCompaction", "id": "c1"}) == []
    compacted, = item_events("item/completed", {"type": "contextCompaction", "id": "c1"})
    assert compacted.kind == "notice" and compacted.text
    unknown, = item_events("item/completed", {"type": "imageView", "id": "i1"})
    assert unknown.kind == "notice" and "imageView" in (unknown.text or "")
    assert item_events("item/started", {"type": "imageView", "id": "i1"}) == []
    assert item_events("item/completed", {"type": "userMessage", "id": "u1"}) == []


# --- abc ----------------------------------------------------------------------------------------


def test_abc_orchestrator_codex_loads_this_adapter() -> None:
    assert cli.build_parser().parse_args(["--orchestrator", "codex"]).orchestrator == "codex"
    made, problem = cli.load_orchestrator("codex")
    assert problem is None and isinstance(made, CodexOrchestrator) and made.name == "codex"


# --- Modes --------------------------------------------------------------------------------------

REFUSED_CONFIG = "failed to load configuration: invalid transport\nin `mcp_servers.agent-bridge`\n"
COMMAND_APPROVAL = "item/commandExecution/requestApproval"
FILE_APPROVAL = "item/fileChange/requestApproval"
ELICITATION = "mcpServer/elicitation/request"
OPTION_IDS = ["allow", "allow_session", "deny", "stop"]


async def test_the_default_mode_never_asks_stays_in_the_workspace_and_approves_the_bridge_tools(tmp_path: Path) -> None:
    s = Session(tmp_path, "stream")
    ready = await s.ready()
    assert DEFAULT_MODE == "workspace"
    assert s.params("thread/start") == [{"cwd": str(tmp_path), "approvalPolicy": "never", "sandbox": "workspace-write",
                                         "config": BRIDGE_CONFIG}]
    assert ready.mode == "workspace"
    assert [(m.id, m.label) for m in ready.capabilities.modes] == [("workspace", "Never ask, stay in the project"),
                                                                    ("ask", "Ask before leaving the project"),
                                                                    ("plan", "Plan, change nothing")]
    await s.turn(RIVERS)
    assert s.params("turn/start") == [{"threadId": THREAD, "input": [{"type": "text", "text": RIVERS}]}]
    await s.close()


async def test_ask_mode_asks_on_request_inside_the_workspace_with_the_bridge_tools_approved(tmp_path: Path) -> None:
    s = Session(tmp_path, "stream")
    ready = await s.ready(mode="ask")
    assert s.params("thread/start") == [{"cwd": str(tmp_path), "approvalPolicy": "on-request",
                                         "sandbox": "workspace-write", "config": BRIDGE_CONFIG}]
    assert ready.mode == "ask" and [m.id for m in ready.capabilities.modes] == ["workspace", "ask", "plan"]
    await s.close()


async def test_skip_permissions_starts_full_access_with_no_sandbox_whatever_the_mode(tmp_path: Path) -> None:
    s = Session(tmp_path, "stream")
    ready = await s.ready(mode="ask", skip_permissions=True)
    assert s.params("thread/start") == [{"cwd": str(tmp_path), "approvalPolicy": "never",
                                         "sandbox": "danger-full-access", "config": BRIDGE_CONFIG}]
    assert ready.mode == "full-access"
    assert [(m.id, m.label) for m in ready.capabilities.modes] == [
        ("workspace", "Never ask, stay in the project"), ("ask", "Ask before leaving the project"),
        ("plan", "Plan, change nothing"), ("full-access", "Never ask, no sandbox")]
    await s.close()


async def test_full_access_without_the_flag_or_an_unknown_mode_is_one_failed_start_with_no_process(
        tmp_path: Path) -> None:
    for mode in ("full-access", "yolo"):
        s = Session(tmp_path / mode, "stream")
        await s.start(mode=mode)
        got = await s.until(lambda e: isinstance(e, SessionEnded))
        assert got == [SessionEnded("failed_to_start", None, mode_problem(mode))]
        line = got[0].error or ""
        assert "workspace" in line and "ask" in line and "--dangerously-skip-permissions" in line and "\n" not in line
        assert s.records("start") == [] and not s.log.exists()
        await asyncio.wait_for(s._pump, WAIT)  # type: ignore[arg-type]
        await s.orch.close()


def _refused_thread_start(second: dict[str, Any] | None) -> list[dict[str, Any]]:
    """`stream` with its `thread/start` refused for the config, a second `thread/start`, and `second` as its
    reply (the captured reply when None)."""
    steps = _steps("stream")
    ask = _at(steps, lambda m: m.get("method") == "thread/start")
    reply = _reply_to(steps, "thread/start")
    first_id = steps[ask]["msg"]["id"]
    refused = {"dir": "in", "msg": {"id": first_id, "error": {"code": -32600, "message": REFUSED_CONFIG}}}
    again = copy.deepcopy(steps[ask])
    again["msg"]["id"] = 7001
    answered = copy.deepcopy(steps[reply])
    answered["msg"]["id"] = 7001
    if second is not None:
        return steps[: ask + 1] + [refused, again, {"dir": "in", "msg": {"id": 7001, **second}}]
    return steps[: ask + 1] + [refused, again] + steps[ask + 1: reply] + [answered] + steps[reply + 1:]


async def test_the_bridge_env_goes_in_the_thread_config_in_every_mode(tmp_path: Path) -> None:
    """Codex drops a launch override for a server the thread's own config names, so the environment for the
    bridge's server has to be in that config, beside the approved tools, in the mode that asks too."""
    env = {"AGENT_BRIDGE_STATE_DIR": "C:\\work\\state"}
    s = Session(tmp_path / "default", "stream", bridge_env=env)
    await s.ready()
    server = s.params("thread/start")[0]["config"]["mcp_servers"]["agent-bridge"]
    assert server == {**BRIDGE_CONFIG["mcp_servers"]["agent-bridge"], "env": env}
    assert s.records("start")[0]["argv"] == ["app-server", "--stdio"]  # nothing about it at launch
    await s.close()

    s = Session(tmp_path / "ask", "stream", bridge_env=env)
    await s.ready(mode="ask")
    server = s.params("thread/start")[0]["config"]["mcp_servers"]["agent-bridge"]
    assert server == {**BRIDGE_CONFIG["mcp_servers"]["agent-bridge"], "env": env}
    await s.close()


async def test_a_thread_start_refused_with_the_config_is_sent_again_without_it(tmp_path: Path) -> None:
    s = Session(tmp_path, _refused_thread_start(None))
    ready = await s.ready()
    plain = {"cwd": str(tmp_path), "approvalPolicy": "never", "sandbox": "workspace-write"}
    assert s.params("thread/start") == [{**plain, "config": BRIDGE_CONFIG}, plain]
    assert ready.session_id == THREAD and ready.mode == "workspace"
    assert s.records("mismatch") == []
    await s.close()


async def test_a_thread_start_refused_twice_is_one_failed_start(tmp_path: Path) -> None:
    s = Session(tmp_path, _refused_thread_start({"error": {"code": -32600, "message": "no such folder"}}))
    await s.start()
    got = await s.until(lambda e: isinstance(e, SessionEnded))
    assert got == [SessionEnded("failed_to_start", None, "Codex refused thread/start: no such folder")]
    assert len(s.params("thread/start")) == 2
    pid = s.records("start")[0]["pid"]
    await until(lambda: not is_pid_alive(pid))
    await s.orch.close()


async def test_the_bridge_tools_are_the_tools_the_bridge_server_registers(tmp_path: Path) -> None:
    from agent_bridge.nesting import NOT_NESTED
    from agent_bridge.server import create_server

    from test_surface import _settings

    mcp, manager = create_server(settings=_settings(tmp_path), nesting=NOT_NESTED)
    try:
        names = [tool.name for tool in await mcp.list_tools()]
    finally:
        await manager.shutdown()
    assert sorted(BRIDGE_TOOLS) == sorted(names) and len(BRIDGE_TOOLS) == len(names)


# --- Approvals ----------------------------------------------------------------------------------


def _answers(s: Session) -> list[dict[str, Any]]:
    """The responses the adapter wrote, in order."""
    return [m for m in s.written() if "method" not in m]


def _choose(*option_ids: str) -> Callable[[ApprovalRequested], str]:
    """Answers each approval with the next of `option_ids`."""
    left = list(option_ids)
    return lambda request: left.pop(0)


async def _turn_answering(s: Session, text: str, choose: Callable[[ApprovalRequested], str | None]) -> list[Any]:
    """One turn, answering each approval as it arrives with `choose`'s option (None: leave it open)."""
    await s.orch.send(text)
    got: list[Any] = []
    while True:
        part = await s.until(lambda e: isinstance(e, (ApprovalRequested, TurnEnded)))
        got += part
        if not part or not isinstance(part[-1], ApprovalRequested):
            return got
        option = choose(part[-1])
        if option is not None:
            await s.orch.answer(part[-1].request_id, option)


def _request_params(steps: list[dict[str, Any]], method: str, n: int = 0) -> dict[str, Any]:
    found = [st["msg"]["params"] for st in steps
             if isinstance(st.get("msg"), dict) and st["msg"].get("method") == method and st["msg"].get("id") is not None]
    return found[n]


def _first_turn(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return steps[: _at(steps, _method("turn/completed")) + 1]


async def test_a_command_approval_shows_the_command_and_allow_accepts_it(tmp_path: Path) -> None:
    steps = _steps("approve_command")
    asked = _request_params(steps, COMMAND_APPROVAL)
    s = Session(tmp_path, steps)
    await s.ready()
    events = await _turn_answering(s, "go", _choose("allow"))
    request, = _of(events, ApprovalRequested)
    assert request.request_id == "0" and request.kind == "command"
    assert request.title == "Run this command?" and request.detail == 'py -c "print(6*7)"'
    assert request.input == {"command": asked["command"], "cwd": "C:\\work\\project"}
    assert request.item_id == asked["itemId"] and request.tool is None
    assert not request.can_edit_input and not request.can_add_message and not request.questions
    assert [(o.id, o.label, o.kind) for o in request.options] == [
        ("allow", "Yes", "allow_once"), ("allow_session", "Yes, for this session", "allow_always"),
        ("deny", "No", "deny"), ("stop", "No, and stop the turn", "other")]
    session = request.options[1].description
    assert "this command" in session and "session" in session
    at = events.index(request)
    assert events[at + 1] == ApprovalClosed("0", "answered")
    assert _answers(s) == [{"id": 0, "result": {"decision": "accept"}}] and type(_answers(s)[0]["id"]) is int
    assert s.records("mismatch") == []
    result, = _activity(events, "command_result")
    assert (result.status, result.output) == ("completed", "42\r\n")
    assert events[-1].status == "completed"
    await s.close()


async def test_allow_for_the_session_sends_accept_for_session(tmp_path: Path) -> None:
    s = Session(tmp_path, "session_accept")
    await s.ready()
    first = await _turn_answering(s, "go", _choose("allow_session"))
    second = await _turn_answering(s, "again", _choose())
    assert len(_of(first, ApprovalRequested)) == 1 and not _of(second, ApprovalRequested)
    assert _answers(s) == [{"id": 0, "result": {"decision": "acceptForSession"}}]
    assert s.records("mismatch") == []
    assert first[-1].status == second[-1].status == "completed"
    await s.close()


async def test_deny_declines_the_command_and_the_turn_goes_on(tmp_path: Path) -> None:
    s = Session(tmp_path, "decline_command")
    await s.ready()
    events = await _turn_answering(s, "go", _choose("deny"))
    assert _answers(s) == [{"id": 1, "result": {"decision": "decline"}}] and type(_answers(s)[0]["id"]) is int
    assert s.records("mismatch") == []
    result, = _activity(events, "command_result")
    assert result.status == "declined"
    assert not [n for n in _activity(events, "notice") if n.raw_type == COMMAND_APPROVAL]
    assert events[-1].status == "completed"
    assert _activity(events, "message")[-1].text.startswith("The approval prompt was declined")
    await s.close()


async def test_stop_on_a_command_cancels_it_and_the_turn_ends_interrupted(tmp_path: Path) -> None:
    s = Session(tmp_path, "cancel_command")
    await s.ready()
    events = await _turn_answering(s, "go", _choose("stop"))
    assert _answers(s) == [{"id": 0, "result": {"decision": "cancel"}}]
    assert s.records("mismatch") == [] and s.params("turn/interrupt") == []
    assert events[-1] == TurnEnded("t1", "interrupted", None, events[-1].usage, 5.664)
    await s.close()


async def test_a_request_with_a_reason_shows_the_reason_as_its_title(tmp_path: Path) -> None:
    s = Session(tmp_path, "escalate_accept")
    await s.ready(mode="ask")
    events = await _turn_answering(s, "go", _choose("allow"))
    request, = _of(events, ApprovalRequested)
    assert request.title == "May I write the single letter y to x.txt outside the workspace?"
    assert _answers(s) == [{"id": 0, "result": {"decision": "accept"}}]
    assert events[-1].status == "completed" and _activity(events, "message")[-1].text == "done"
    await s.close()


async def test_a_file_change_shows_the_diff_of_its_item_and_allow_and_deny_answer_it(tmp_path: Path) -> None:
    s = Session(tmp_path, "patch")
    await s.ready()
    first = await _turn_answering(s, "go", _choose("allow", "allow", "allow"))
    second = await _turn_answering(s, "again", _choose("deny"))
    edit = [r for r in _of(first, ApprovalRequested) if r.kind == "edit"]
    assert len(edit) == 1
    path = "C:\\work\\project\\notes.txt"
    assert edit[0].detail == "@@ -1 +1,2 @@\n walnut\r\n+done\r\n"
    assert edit[0].title == f"Change {path}?" and edit[0].request_id == "1"
    assert edit[0].input == {"changes": [{"path": path, "kind": {"type": "update", "move_path": None},
                                          "diff": "@@ -1 +1,2 @@\n walnut\r\n+done\r\n"}]}
    assert edit[0].item_id == "exec-00000000-0000-7000-8000-000000000006"
    assert [o.id for o in edit[0].options] == OPTION_IDS and "these files" in edit[0].options[1].description
    refused, = _of(second, ApprovalRequested)
    assert refused.kind == "edit" and refused.detail == "@@ -2 +2,2 @@\n done\r\n+more\r\n"
    assert _answers(s) == [{"id": n, "result": {"decision": d}} for n, d in
                           ((0, "accept"), (1, "accept"), (2, "accept"), (3, "decline"))]
    assert s.records("mismatch") == []
    assert [e.status for e in _activity(second, "file_edit")] == ["declined"]
    await s.close()


async def test_a_change_to_several_files_shows_each_diff_under_its_path(tmp_path: Path) -> None:
    steps = _first_turn(_steps("patch"))
    started = steps[_at(steps, _item("item/started", "fileChange"))]["msg"]["params"]["item"]
    started["changes"].append({"path": "C:\\work\\project\\more.txt", "kind": {"type": "add"},
                               "diff": "@@ -0,0 +1 @@\n+new\n"})
    s = Session(tmp_path, steps)
    await s.ready()
    events = await _turn_answering(s, "go", _choose("allow", "allow", "allow"))
    edit, = [r for r in _of(events, ApprovalRequested) if r.kind == "edit"]
    assert edit.title == "Change 2 files?"
    assert edit.detail == ("C:\\work\\project\\notes.txt\n@@ -1 +1,2 @@\n walnut\r\n+done\n\n"
                           "C:\\work\\project\\more.txt\n@@ -0,0 +1 @@\n+new")
    await s.close()


async def test_allow_for_the_session_on_a_file_change_sends_accept_for_session(tmp_path: Path) -> None:
    s = Session(tmp_path, "patch_session")
    await s.ready()
    first = await _turn_answering(s, "go", _choose("allow", "allow_session", "allow"))
    second = await _turn_answering(s, "again", _choose("allow"))
    assert [r.kind for r in _of(first, ApprovalRequested)] == ["command", "edit", "command"]
    assert [r.kind for r in _of(second, ApprovalRequested)] == ["command"]
    assert _answers(s) == [{"id": n, "result": {"decision": d}} for n, d in
                           ((0, "accept"), (1, "acceptForSession"), (2, "accept"), (3, "accept"))]
    assert s.records("mismatch") == []
    await s.close()


async def test_an_mcp_tool_approval_shows_the_tool_and_its_parameters_and_allow_accepts_it(tmp_path: Path) -> None:
    steps = _steps("bridge_run")
    asked = _request_params(steps, ELICITATION)
    s = Session(tmp_path, steps)
    await s.ready()
    events = await _turn_answering(s, "go", _choose("allow", "allow"))
    command, tool = _of(events, ApprovalRequested)
    assert command.kind == "command" and tool.kind == "mcp" and tool.request_id == "1"
    params = asked["_meta"]["tool_params"]
    assert tool.tool == "agent-bridge.run" and tool.title == 'Allow the agent-bridge MCP server to run tool "run"?'
    assert tool.input == params and tool.detail == json.dumps(params, indent=2, ensure_ascii=False)
    assert tool.item_id is None and not tool.can_edit_input and not tool.can_add_message
    assert [o.id for o in tool.options] == OPTION_IDS and "this tool" in tool.options[1].description
    assert _answers(s) == [{"id": 0, "result": {"decision": "accept"}},
                           {"id": 1, "result": {"action": "accept", "content": {}}}]
    assert s.records("mismatch") == []
    result, = _activity(events, "tool_result")
    assert result.tool == "agent-bridge.run" and result.status == "completed"
    assert events[-1].status == "completed"
    await s.close()


async def test_allow_for_the_session_on_an_mcp_tool_persists_it_for_the_session_only(tmp_path: Path) -> None:
    s = Session(tmp_path, "mcp_session")
    await s.ready()
    first = await _turn_answering(s, "go", _choose("allow_session"))
    second = await _turn_answering(s, "again", _choose())
    assert len(_of(first, ApprovalRequested)) == 1 and not _of(second, ApprovalRequested)
    assert _answers(s) == [{"id": 0, "result": {"action": "accept", "content": {}, "_meta": {"persist": "session"}}}]
    assert s.records("mismatch") == []
    assert [r.status for r in _activity(second, "tool_result")] == ["completed"]
    await s.close()


async def test_deny_on_an_mcp_tool_declines_it_and_the_turn_goes_on(tmp_path: Path) -> None:
    s = Session(tmp_path, _first_turn(_steps("mcp_decline")))
    await s.ready()
    events = await _turn_answering(s, "go", _choose("allow", "deny"))
    assert _answers(s) == [{"id": 0, "result": {"decision": "accept"}}, {"id": 1, "result": {"action": "decline"}}]
    assert s.records("mismatch") == [] and s.params("turn/interrupt") == []
    result, = _activity(events, "tool_result")
    assert (result.status, result.output) == ("failed", "user rejected MCP tool call")
    assert events[-1].status == "completed"
    await s.close()


async def test_stop_on_an_mcp_tool_declines_it_then_interrupts_the_turn(tmp_path: Path) -> None:
    steps = _first_turn(_steps("mcp_decline"))
    answer = _at(steps, lambda m: "method" not in m and m.get("result") == {"action": "decline"})
    tail = steps[answer + 1:]
    tail[-1] = _interrupted_end(steps)
    s = Session(tmp_path, steps[:answer + 1] + [
        {"dir": "out", "msg": {"id": 8000, "method": "turn/interrupt", "params": {}}},
        {"dir": "in", "msg": {"id": 8000, "result": {}}}] + tail)
    await s.ready()
    events = await _turn_answering(s, "go", _choose("allow", "stop"))
    written = s.written()
    decline = written.index({"id": 1, "result": {"action": "decline"}})
    interrupt = next(i for i, m in enumerate(written) if m.get("method") == "turn/interrupt")
    assert decline < interrupt
    assert s.params("turn/interrupt") == [{"threadId": THREAD, "turnId": CODEX_TURN}]
    assert _of(events, ApprovalClosed)[-1] == ApprovalClosed("1", "answered")
    assert events[-1].status == "interrupted"
    await s.close()


async def test_no_session_answer_is_offered_for_an_mcp_tool_when_codex_offers_none(tmp_path: Path) -> None:
    steps = _steps("mcp_session")
    _request_params(steps, ELICITATION)["_meta"]["persist"] = ["always"]
    s = Session(tmp_path, _first_turn(steps))
    await s.ready()
    events = await _turn_answering(s, "go", _choose("allow"))
    request, = _of(events, ApprovalRequested)
    assert [o.id for o in request.options] == ["allow", "deny", "stop"]
    assert _answers(s) == [{"id": 0, "result": {"action": "accept", "content": {}}}]
    await s.close()


async def test_answer_refuses_an_unknown_request_a_closed_one_and_an_option_not_offered(tmp_path: Path) -> None:
    steps = _steps("mcp_session")
    _request_params(steps, ELICITATION)["_meta"]["persist"] = ["always"]
    s = Session(tmp_path, _first_turn(steps))
    await s.ready()
    await s.orch.send("go")
    got = await s.until(lambda e: isinstance(e, ApprovalRequested))
    request = got[-1]
    for request_id, option in (("99", "allow"), (request.request_id, "nope"), (request.request_id, "allow_session")):
        with pytest.raises(OrchestratorError):
            await s.orch.answer(request_id, option)
    await s.orch.answer(request.request_id, "allow")
    with pytest.raises(OrchestratorError):
        await s.orch.answer(request.request_id, "allow")
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert _answers(s) == [{"id": 0, "result": {"action": "accept", "content": {}}}]
    assert _of(events, ApprovalClosed) == [ApprovalClosed(request.request_id, "answered")]
    await s.close()


async def test_codex_resolving_an_open_request_closes_it_as_cancelled(tmp_path: Path) -> None:
    steps = _steps("approve_command")
    answer = _at(steps, lambda m: "method" not in m and m.get("result") == {"decision": "accept"})
    s = Session(tmp_path, steps[:answer] + steps[answer + 1:])
    await s.ready()
    events = await _turn_answering(s, "go", lambda request: None)
    request, = _of(events, ApprovalRequested)
    closed, = _of(events, ApprovalClosed)
    assert closed == ApprovalClosed(request.request_id, "cancelled")
    result = next(i for i, e in enumerate(events) if isinstance(e, Activity) and e.event.kind == "command_result")
    assert events.index(request) < events.index(closed) < result
    assert _answers(s) == []
    with pytest.raises(OrchestratorError):
        await s.orch.answer(request.request_id, "allow")
    await s.close()


async def test_a_resolved_line_for_an_answered_request_adds_nothing(tmp_path: Path) -> None:
    s = Session(tmp_path, "approve_command")
    await s.ready()
    events = await _turn_answering(s, "go", _choose("allow"))
    rest = await s.close()
    assert _of(events + rest, ApprovalClosed) == [ApprovalClosed("0", "answered")]
    assert _answers(s) == [{"id": 0, "result": {"decision": "accept"}}]


async def test_interrupt_with_an_approval_open_closes_it_before_the_turn_ends(tmp_path: Path) -> None:
    steps = _steps("interrupt_pending")
    end = _at(steps, _method("turn/completed"))
    s = Session(tmp_path, steps[:end] + [{"dir": "sleep", "s": 1.5}] + steps[end:])  # Codex is slow to stop
    await s.ready()
    await s.orch.send("go")
    got = await s.until(lambda e: isinstance(e, ApprovalRequested))
    request = got[-1]
    await s.orch.interrupt()
    closed = await s.until(lambda e: isinstance(e, ApprovalClosed), timeout=0.75)
    assert closed and closed[-1] == ApprovalClosed(request.request_id, "cancelled")  # at once, not at Codex's end
    assert not _of(closed, TurnEnded)
    events = closed + await s.until(lambda e: isinstance(e, TurnEnded))
    assert [e for e in events if isinstance(e, (ApprovalClosed, TurnEnded))] == [
        ApprovalClosed(request.request_id, "cancelled"), TurnEnded("t1", "interrupted", None, events[-1].usage, 6.692)]
    after = await s.turn("again")
    assert not _of(after, ApprovalClosed) and after[-1].status == "completed"
    assert _answers(s) == [] and s.records("mismatch") == []
    assert s.params("turn/interrupt") == [{"threadId": THREAD, "turnId": CODEX_TURN}]
    await s.close()


async def test_the_process_dying_with_an_approval_open_closes_it_before_the_turn_ends(tmp_path: Path) -> None:
    steps = _steps("approve_command")
    asked = _at(steps, _method(COMMAND_APPROVAL))
    s = Session(tmp_path, steps[: asked + 1] + [{"dir": "sleep", "s": 0.3}, {"dir": "exit", "code": 3}])
    await s.ready()
    await s.orch.send("go")
    events = await s.until(lambda e: isinstance(e, SessionEnded))
    kinds = [type(e) for e in events if isinstance(e, (ApprovalRequested, ApprovalClosed, TurnEnded, SessionEnded))]
    assert kinds == [ApprovalRequested, ApprovalClosed, TurnEnded, SessionEnded]
    assert _of(events, ApprovalClosed) == [ApprovalClosed("0", "cancelled")]
    assert _of(events, TurnEnded)[0].status == "failed" and events[-1].reason == "crashed"
    await s.orch.close()


async def test_close_with_an_approval_open_closes_it_before_the_turn_ends(tmp_path: Path) -> None:
    steps = _steps("approve_command")
    s = Session(tmp_path, steps[: _at(steps, _method(COMMAND_APPROVAL)) + 1])
    await s.ready()
    await s.orch.send("go")
    await s.until(lambda e: isinstance(e, ApprovalRequested))
    rest = await s.close()
    assert rest == [ApprovalClosed("0", "cancelled"), TurnEnded("t1", "interrupted"), rest[-1]]
    assert isinstance(rest[-1], SessionEnded) and rest[-1].reason == "closed"
    assert _answers(s) == []


async def test_a_sub_agents_request_is_shown_marked_and_answered_with_its_id(tmp_path: Path) -> None:
    s = Session(tmp_path, "child")
    await s.ready()
    events = await _turn_answering(s, "go", _choose("allow"))
    request, = _of(events, ApprovalRequested)
    assert request.title == "Sub-agent: Run this command?" and request.kind == "command"
    assert request.detail == "Get-Content -LiteralPath 'notes.txt' -TotalCount 1"
    assert _answers(s) == [{"id": 0, "result": {"decision": "accept"}}] and s.records("mismatch") == []
    assert _of(events, ApprovalClosed) == [ApprovalClosed("0", "answered")]
    assert events[-1].status == "completed" and _activity(events, "message")[-1].text == "walnut"
    assert not [c for c in _activity(events, "command_result")]  # the sub-agent's own work is not shown
    await s.close()


async def test_a_sub_agents_request_still_open_when_the_turn_ends_is_refused_and_closed(tmp_path: Path) -> None:
    steps = _steps("child")
    asked = _at(steps, _method(COMMAND_APPROVAL))
    ends = [st for st in steps if isinstance(st.get("msg"), dict) and st["msg"].get("method") == "turn/completed"
            and st["msg"]["params"]["threadId"] == THREAD]
    s = Session(tmp_path, steps[: asked + 1] + [{"dir": "sleep", "s": 0.2}] + ends)
    await s.ready()
    events = await _turn_answering(s, "go", lambda request: None)
    request, = _of(events, ApprovalRequested)
    assert [e for e in events if isinstance(e, (ApprovalClosed, TurnEnded))][0] == ApprovalClosed("0", "cancelled")
    assert events[-1].status == "completed"
    await until(lambda: bool(_answers(s)))
    assert _answers(s) == [{"id": 0, "result": {"decision": "decline"}}] and type(_answers(s)[0]["id"]) is int
    await s.close()


async def test_a_sub_agents_request_with_no_turn_open_is_refused_at_once_and_not_shown(tmp_path: Path) -> None:
    steps = _steps("stream")
    end = _at(steps, _method("turn/completed"))
    late = [{"dir": "sleep", "s": 0.2},
            {"dir": "in", "msg": {"id": 0, "method": ELICITATION, "params": {
                "threadId": CHILD, "turnId": "child-turn", "serverName": "agent-bridge", "mode": "form",
                "message": "Allow?", "_meta": {"codex_approval_kind": "mcp_tool_call", "persist": ["session"],
                                               "tool_name": "usage", "tool_params": {}}}}}]
    s = Session(tmp_path, steps[: end + 1] + late)
    await s.ready()
    events = await s.turn(RIVERS)
    await until(lambda: bool(_answers(s)))
    assert _answers(s) == [{"id": 0, "result": {"action": "decline"}}]
    assert not await s.until(lambda e: True, timeout=0.3)
    assert not _of(events + s.events, ApprovalRequested)
    await s.close()


async def test_never_ask_shows_no_approval_and_a_refused_mcp_call_is_a_failed_tool_result(tmp_path: Path) -> None:
    s = Session(tmp_path, "never_ask")
    await s.ready()
    events = await s.turn("go")
    assert not _of(events, ApprovalRequested) and _answers(s) == []
    result, = _activity(events, "tool_result")
    assert (result.tool, result.status) == ("agent-bridge.usage", "failed")
    assert result.output == "MCP tool call requires approval, but approval policy is never"
    assert [r.status for r in _activity(events, "command_result")] == ["completed"] * 3
    assert events[-1].status == "completed"
    await s.close()


async def test_never_ask_with_the_bridge_tools_approved_runs_them_without_asking(tmp_path: Path) -> None:
    s = Session(tmp_path, "never_ask_bridge")
    await s.ready()
    events = await s.turn("go")
    assert s.params("thread/start")[0]["config"] == BRIDGE_CONFIG
    assert not _of(events, ApprovalRequested) and _answers(s) == []
    result, = _activity(events, "tool_result")
    assert (result.tool, result.status) == ("agent-bridge.usage", "completed")
    assert events[-1].status == "completed"
    await s.close()


async def test_an_elicitation_that_is_not_a_tool_approval_is_refused_with_a_notice(tmp_path: Path) -> None:
    steps = _steps("stream")
    end = _at(steps, _method("turn/completed"))
    ask = [{"dir": "in", "msg": {"id": 60, "method": ELICITATION, "params": {
               "threadId": THREAD, "turnId": CODEX_TURN, "serverName": "notes", "mode": "form",
               "message": "Your name?", "requestedSchema": {"type": "object", "properties": {}}}}},
           {"dir": "out", "msg": {"id": 60, "error": {"code": -32601, "message": "any"}}}]
    s = Session(tmp_path, steps[:end] + ask + steps[end:])
    await s.ready()
    events = await s.turn(RIVERS)
    answer, = _answers(s)
    assert answer["id"] == 60 and answer["error"]["code"] == -32601 and "result" not in answer
    assert not _of(events, ApprovalRequested)
    notices = [n.text for n in _activity(events, "notice") if n.raw_type == ELICITATION]
    assert notices == [UNHANDLED_NOTICE.format(method=ELICITATION)] and ELICITATION in notices[0]
    await s.close()


async def test_a_permissions_request_is_still_declined_with_a_notice(tmp_path: Path) -> None:
    steps = _steps("stream")
    end = _at(steps, _method("turn/completed"))
    method = "item/permissions/requestApproval"
    ask = [{"dir": "in", "msg": {"id": 61, "method": method, "params": {"threadId": THREAD, "turnId": CODEX_TURN}}},
           {"dir": "out", "msg": {"id": 61, "result": {"decision": "decline"}}}]
    s = Session(tmp_path, steps[:end] + ask + steps[end:])
    await s.ready()
    events = await s.turn(RIVERS)
    assert _answers(s) == [{"id": 61, "result": {"decision": "decline"}}]
    assert not _of(events, ApprovalRequested)
    notices = [n.text or "" for n in _activity(events, "notice") if n.raw_type == method]
    assert len(notices) == 1 and method in notices[0] and "declined" in notices[0]
    await s.close()


# --- Stop: the commands a stopped turn left running ---------------------------------------------

EXEC = "exec-00000000-0000-7000-8000-000000000005"
SLEEPER = 'py -c "import time; print(1, flush=True); time.sleep(97.31)"'
LIST = "thread/backgroundTerminals/list"
TERMINATE = "thread/backgroundTerminals/terminate"
# A usage line appended after the lines a test wants handled first: lines are handled in order.
MARK = {"dir": "in", "msg": {"method": "account/rateLimits/updated", "params": {"rateLimits": {
    "primary": {"usedPercent": 50, "windowDurationMins": 300, "resetsAt": 1800000000}}}}}


def _marked(event: Any) -> bool:
    return isinstance(event, UsageUpdated) and bool(event.limits) and event.limits[0].used_percent == 50.0


def _out(steps: list[dict[str, Any]], method: str, after: int = 0) -> int:
    """The index of the first client request `method` at or after `after`."""
    return next(i for i in range(after, len(steps)) if steps[i]["dir"] == "out"
                and steps[i]["msg"].get("method") == method)


def _late_completed(steps: list[dict[str, Any]]) -> int:
    return _at(steps, lambda m: m.get("method") == "item/completed" and m["params"]["item"]["id"] == EXEC)


def _running() -> list[dict[str, Any]]:
    """`interrupt_running` as the adapter plays it: it lists once after the stopped turn, not a second time."""
    steps = _steps("interrupt_running")
    return steps[: _out(steps, LIST, _out(steps, LIST) + 1)]


def _another_turn() -> list[dict[str, Any]]:
    """The second turn of `interrupt_running_two_turns`, from its `turn/start` to its `turn/completed`."""
    two = _steps("interrupt_running_two_turns")
    ask = _out(two, "turn/start", _at(two, _method("turn/completed")))
    end = next(i for i in range(ask, len(two)) if two[i]["msg"].get("method") == "turn/completed")
    return two[ask: end + 1]


def _stopped_then_another_turn(late: bool) -> list[dict[str, Any]]:
    """Two turns spliced from `interrupt_running_two_turns`: the first is stopped during its command, and the
    second is sent while `list` is unanswered (the stand-in reads both lines before it replies). Codex answers
    `terminate` in the middle of the second turn; with `late`, the stopped command's last output and its
    `item/completed` arrive there too, carrying the first turn's id."""
    two = _steps("interrupt_running_two_turns")
    end = _at(two, _method("turn/completed"))
    listed = _out(two, LIST, end)
    ask = _out(two, "turn/start", end)
    second_end = next(i for i in range(ask, len(two)) if two[i]["msg"].get("method") == "turn/completed")
    terminate = _out(two, TERMINATE, second_end)
    middle = _at(two, lambda m: m.get("method") == "item/started" and m["params"]["item"]["id"] == "msg_0002")
    natural = _steps("interrupt_natural")
    late_output = natural[next(i for i in range(_at(natural, _method("turn/completed")), len(natural))
                               if natural[i]["msg"].get("method") == "item/commandExecution/outputDelta")]
    late_lines = [late_output, two[_late_completed(two)]] if late else []
    return (two[: end + 1] + [two[listed], two[ask], two[listed + 1], two[terminate]] + two[ask + 1: middle + 1]
            + [two[terminate + 1]] + late_lines + two[middle + 1: second_end + 1])


async def _stop_during_command(s: Session, text: str = f"Run this exact command: {SLEEPER}") -> list[Any]:
    """Sends a turn, stops it once its command row is up, and returns its events up to `TurnEnded`."""
    await s.orch.send(text)
    got = await s.until(lambda e: isinstance(e, Activity) and e.event.kind == "command")
    await s.orch.interrupt()
    return got + await s.until(lambda e: isinstance(e, TurnEnded))


async def test_stop_makes_up_no_result_for_the_running_command(tmp_path: Path) -> None:
    """The screen closes the rows a turn leaves open itself, as interrupted; a result from here would be drawn
    as a command that ran to its end."""
    s = Session(tmp_path, _running())
    await s.ready()
    events = await _stop_during_command(s)
    command, = _activity(events, "command")
    assert command.item_id == EXEC
    assert _activity(events, "command_result") == []
    assert events[-1] == TurnEnded("t1", "interrupted", None, events[-1].usage, events[-1].duration_s)
    await s.close()


async def test_stop_ends_the_command_the_turn_left_running(tmp_path: Path) -> None:
    s = Session(tmp_path, _running() + [MARK])
    await s.ready()
    await _stop_during_command(s)
    after = await s.until(_marked)
    assert s.params(LIST) == [{"threadId": THREAD}]
    assert s.params(TERMINATE) == [{"threadId": THREAD, "processId": "55054"}]
    assert not _of(after, CallFailed) and s.records("mismatch") == []
    ended = next(i for i, (d, m) in enumerate(s.wire) if d == "in" and m.get("method") == "turn/completed")
    asked = next(i for i, (d, m) in enumerate(s.wire) if d == "out" and m.get("method") == LIST)
    assert ended < asked
    await s.close()


EARLIER = "exec-00000000-0000-7000-8000-000000000071"


def _after_a_turn_that_left_a_command_open() -> list[dict[str, Any]]:
    """`stream`'s turn with a command that starts and never completes, so it outlives a turn that completed,
    then `_running()`'s turn, its request ids moved so that the two turns share none."""
    first = _steps("stream")
    end = _at(first, _method("turn/completed"))
    started = copy.deepcopy(first[_at(first, _item("item/started", "agentMessage"))])
    started["msg"]["params"]["item"] = {"type": "commandExecution", "id": EARLIER, "command": "py -m http.server",
                                        "status": "inProgress", "processId": "61001"}
    run = _running()
    second = copy.deepcopy(run[_out(run, "turn/start"):])
    for st in second:
        msg = st.get("msg")
        if isinstance(msg, dict) and "id" in msg and (st["dir"] == "out" or "method" not in msg):
            msg["id"] += 100
    return first[:end] + [started, first[end]] + second


async def test_stop_terminates_only_the_stopped_turns_commands(tmp_path: Path) -> None:
    steps = _after_a_turn_that_left_a_command_open()
    reply = steps[_reply_to(steps, LIST)]["msg"]["result"]
    ours = reply["data"][0]
    reply["data"] = [dict(ours, itemId=EARLIER, processId="61001", command="py -m http.server"),
                     ours,
                     dict(ours, itemId="exec-00000000-0000-7000-8000-000000000072", processId="61002",
                          command='py -c "print(1)"'),
                     dict(ours, itemId=None, processId="61003", command="a terminal of no item")]
    s = Session(tmp_path, steps + [MARK])
    await s.ready()
    first = await s.turn(RIVERS)
    assert first[-1].status == "completed" and [c.item_id for c in _activity(first, "command")] == [EARLIER]
    await _stop_during_command(s)
    after = await s.until(_marked)
    assert after and _marked(after[-1]) and not _of(after, CallFailed)
    await s.close()
    assert s.params(TERMINATE) == [{"threadId": THREAD, "processId": "55054"}]
    assert s.records("mismatch") == []


async def test_stop_ends_a_command_the_user_approved(tmp_path: Path) -> None:
    steps = _steps("approve_command")
    output = _at(steps, _method("item/commandExecution/outputDelta"))
    late = copy.deepcopy(steps[_late_completed(steps)])
    late["msg"]["params"]["item"].update({"status": "failed", "exitCode": -1})
    terminal = {"itemId": EXEC, "processId": "71111", "command": 'py -c "print(6*7)"', "cwd": "C:\\work\\project",
                "osPid": None, "cpuPercent": None, "rssKb": None}
    tail = [{"dir": "out", "msg": {"id": 50, "method": "turn/interrupt", "params": {}}},
            {"dir": "in", "msg": {"id": 50, "result": {}}},
            _interrupted_end(steps),
            {"dir": "out", "msg": {"id": 51, "method": LIST, "params": {}}},
            {"dir": "in", "msg": {"id": 51, "result": {"data": [terminal], "nextCursor": None}}},
            {"dir": "out", "msg": {"id": 52, "method": TERMINATE, "params": {}}},
            {"dir": "in", "msg": {"id": 52, "result": {"terminated": True}}},
            late, MARK]
    s = Session(tmp_path, steps[: output + 1] + tail)
    await s.ready()
    await s.orch.send("go")
    asked = await s.until(lambda e: isinstance(e, ApprovalRequested))
    await s.orch.answer(asked[-1].request_id, "allow")
    await s.orch.interrupt()
    events = asked + await s.until(lambda e: isinstance(e, TurnEnded))
    after = await s.until(_marked)
    assert _activity(events, "command_result") == [] and events[-1].status == "interrupted"
    assert s.params(TERMINATE) == [{"threadId": THREAD, "processId": "71111"}]
    assert not _of(after, Activity) and not _of(after, CallFailed) and s.records("mismatch") == []
    await s.close()


async def test_stop_with_a_command_still_waiting_for_its_approval_ends_nothing(tmp_path: Path) -> None:
    steps = _steps("interrupt_pending")
    resolved = _at(steps, _method("serverRequest/resolved"))
    s = Session(tmp_path, steps[: resolved + 1] + [MARK])
    await s.ready()
    await s.orch.send("go")
    asked = await s.until(lambda e: isinstance(e, ApprovalRequested))
    await s.orch.interrupt()
    events = asked + await s.until(lambda e: isinstance(e, TurnEnded))
    await s.until(_marked)
    assert asked[-1].item_id == EXEC and _activity(events, "command_result") == []
    assert [type(e) for e in events if isinstance(e, (ApprovalClosed, TurnEnded))] == [ApprovalClosed, TurnEnded]
    await s.close()
    assert s.params(LIST) == [] and s.params(TERMINATE) == []


async def test_late_lines_of_a_terminated_command_are_not_shown_between_turns(tmp_path: Path) -> None:
    steps = _running()
    assert _late_completed(steps) > _at(steps, _method("turn/completed"))
    s = Session(tmp_path, steps + [MARK])
    await s.ready()
    await _stop_during_command(s)
    after = await s.until(_marked)
    assert after and _marked(after[-1])
    assert not _of(after, Activity) and not _of(after, TurnStarted)
    await s.close()


def _natural(listed: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """`interrupt_natural` (the stopped command ends by itself after the turn: its last output and its
    `item/completed`), then the adapter's `list` and a reply naming `listed`."""
    steps = _steps("interrupt_natural")
    assert [st["msg"].get("method") for st in steps[_at(steps, _method("turn/completed")) + 1:]] == [
        "item/commandExecution/outputDelta", "item/completed"]
    return steps + [{"dir": "out", "msg": {"id": 7, "method": LIST, "params": {}}},
                    {"dir": "in", "msg": {"id": 7, "result": {"data": listed, "nextCursor": None}}}, MARK]


async def test_late_lines_of_a_command_that_ends_by_itself_are_not_shown_between_turns(tmp_path: Path) -> None:
    s = Session(tmp_path, _natural([]))
    await s.ready()
    await _stop_during_command(s)
    after = await s.until(_marked)
    assert after and _marked(after[-1])
    assert not _of(after, Activity) and not _of(after, TurnStarted) and not _of(after, CallFailed)
    await s.close()
    assert s.params(TERMINATE) == [] and s.records("mismatch") == []


async def test_a_command_that_ended_before_the_list_came_back_is_not_terminated(tmp_path: Path) -> None:
    terminal = _running()[_reply_to(_running(), LIST)]["msg"]["result"]["data"][0]
    s = Session(tmp_path, _natural([terminal]))  # a list that still names it, as a slow one might
    await s.ready()
    await _stop_during_command(s)
    after = await s.until(_marked)
    assert after and not _of(after, CallFailed)
    await s.close()
    assert s.params(LIST) == [{"threadId": THREAD}] and s.params(TERMINATE) == []


async def test_a_command_that_ends_before_terminate_answers_is_no_failure(tmp_path: Path) -> None:
    steps = _running()
    at = _reply_to(steps, TERMINATE)
    natural = _steps("interrupt_natural")
    ended = natural[_late_completed(natural)]
    s = Session(tmp_path, steps[:at] + [ended, {"dir": "in", "msg": {"id": steps[at]["msg"]["id"],
                                                                     "result": {"terminated": False}}}, MARK])
    await s.ready()
    await _stop_during_command(s)
    after = await s.until(_marked)
    assert after and _marked(after[-1])
    assert not _of(after, CallFailed) and not _of(after, Activity)
    assert s.params(TERMINATE) == [{"threadId": THREAD, "processId": "55054"}]
    await s.close()


async def test_late_lines_inside_a_later_turn_are_not_shown_and_leave_it_unchanged(tmp_path: Path) -> None:
    runs: dict[bool, list[Any]] = {}
    for late in (False, True):
        s = Session(tmp_path / str(late), _stopped_then_another_turn(late))
        await s.ready()
        await _stop_during_command(s)
        await s.orch.send(RIVERS)
        runs[late] = await s.until(lambda e: isinstance(e, TurnEnded))
        assert s.records("mismatch") == []
        read = [m for d, m in s.wire if d == "in"]
        started, ended = [i for i, m in enumerate(read) if m.get("method") in {"turn/started", "turn/completed"}][-2:]
        played = [m for m in read[started:ended] if EXEC in json.dumps(m)]
        assert len(played) == (2 if late else 0)  # the late lines were read inside the second turn
        await s.close()
    assert runs[False][-1].status == "completed" and _activity(runs[False], "message")
    assert runs[True] == runs[False]
    assert not [a for a in _activity(runs[True]) if a.item_id == EXEC]


async def test_a_turn_can_start_while_stop_is_still_ending_the_command(tmp_path: Path) -> None:
    s = Session(tmp_path, _stopped_then_another_turn(late=True))
    await s.ready()
    first = await _stop_during_command(s)
    assert first[-1].status == "interrupted"
    await s.orch.send(RIVERS)  # `list` is still unanswered: Codex replies only once it has read this turn/start
    second = await s.until(lambda e: isinstance(e, TurnEnded))
    assert _of(second, TurnStarted) == [TurnStarted("t2", "user")]
    assert second[-1].turn_id == "t2" and second[-1].status == "completed"
    assert s.params(LIST) == [{"threadId": THREAD}]
    assert s.params(TERMINATE) == [{"threadId": THREAD, "processId": "55054"}]
    assert s.records("mismatch") == [] and not _of(second, CallFailed)
    asked = [i for i, (d, m) in enumerate(s.wire) if d == "out" and m.get("method") == "turn/start"][1]
    list_id = next(m["id"] for d, m in s.wire if d == "out" and m.get("method") == LIST)
    listed = next(i for i, (d, m) in enumerate(s.wire) if d == "in" and "method" not in m and m.get("id") == list_id)
    assert asked < listed
    await s.close()


async def test_a_refused_list_is_one_call_failed_and_the_session_goes_on(tmp_path: Path) -> None:
    steps = _running()
    at = _reply_to(steps, LIST)
    refused = {"dir": "in", "msg": {"id": steps[at]["msg"]["id"],
                                    "error": {"code": -32600, "message": "no such thread"}}}
    s = Session(tmp_path, steps[:at] + [refused] + _another_turn())
    await s.ready()
    await _stop_during_command(s)
    got = await s.until(lambda e: isinstance(e, CallFailed))
    failed, = _of(got, CallFailed)
    assert failed.call == "interrupt"
    assert "no such thread" in failed.message and "may still be running" in failed.message
    after = await s.turn(RIVERS)
    assert after[-1].status == "completed" and not _of(after, CallFailed)
    assert s.params(TERMINATE) == [] and s.records("mismatch") == []
    await s.close()


async def test_a_listed_command_with_no_process_is_one_call_failed_and_nothing_is_terminated(tmp_path: Path) -> None:
    steps = _running()
    at = _reply_to(steps, LIST)
    steps[at]["msg"]["result"]["data"][0]["processId"] = None
    s = Session(tmp_path, steps[: at + 1] + _another_turn())
    await s.ready()
    await _stop_during_command(s)
    got = await s.until(lambda e: isinstance(e, CallFailed))
    failed, = _of(got, CallFailed)
    assert failed.call == "interrupt" and SLEEPER in failed.message and "may still be running" in failed.message
    after = await s.turn(RIVERS)
    assert after[-1].status == "completed" and not _of(after, CallFailed)
    assert s.params(TERMINATE) == [] and s.records("mismatch") == []
    await s.close()


async def test_a_terminate_that_fails_is_one_call_failed_and_the_session_goes_on(tmp_path: Path) -> None:
    for name, answer in (("refused", {"error": {"code": -32600, "message": "no such process"}}),
                         ("not_terminated", {"result": {"terminated": False}})):
        steps = _running()
        at = _reply_to(steps, TERMINATE)
        answered = {"dir": "in", "msg": {"id": steps[at]["msg"]["id"], **answer}}  # and no item/completed follows
        s = Session(tmp_path / name, steps[:at] + [answered] + _another_turn())
        await s.ready()
        await _stop_during_command(s)
        got = await s.until(lambda e: isinstance(e, CallFailed))
        failed, = _of(got, CallFailed)
        assert failed.call == "interrupt" and SLEEPER in failed.message
        if name == "refused":
            assert "no such process" in failed.message
        after = await s.turn(RIVERS)
        assert after[-1].status == "completed" and not _of(after, CallFailed)
        assert s.records("mismatch") == []
        await s.close()


async def test_with_stop_ends_commands_off_nothing_is_ended_and_late_lines_still_drop(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(codex_adapter, "STOP_ENDS_COMMANDS", False)
    steps = _steps("interrupt_running")
    end = _at(steps, _method("turn/completed"))
    s = Session(tmp_path, steps[: end + 1] + [steps[_late_completed(steps)], MARK])
    await s.ready()
    events = await _stop_during_command(s)
    after = await s.until(_marked)
    assert _activity(events, "command_result") == [] and isinstance(events[-1], TurnEnded)
    assert after and _marked(after[-1]) and not _of(after, Activity)
    await s.close()
    assert s.params(LIST) == [] and s.params(TERMINATE) == []


async def test_no_activity_and_no_approval_is_shown_with_no_turn_open(tmp_path: Path) -> None:
    steps = _steps("stream")
    end = _at(steps, _method("turn/completed"))

    def line(method: str, **params: Any) -> dict[str, Any]:
        return {"dir": "in", "msg": {"method": method, "params": {"threadId": THREAD, "turnId": CODEX_TURN, **params}}}

    command = {"type": "commandExecution", "id": "exec-late", "command": 'py -c "print(1)"', "status": "inProgress"}
    late = [
        line("item/agentMessage/delta", itemId="msg_late", delta="late text"),
        line("item/reasoning/textDelta", itemId="rs_late", delta="late thought"),
        line("item/reasoning/summaryTextDelta", itemId="rs_late", delta="late summary"),
        line("error", error={"message": "Reconnecting... 1/5"}, willRetry=True),
        line("item/started", item=command),
        line("item/commandExecution/outputDelta", itemId="exec-late", delta="1\n"),
        line("item/completed", item=dict(command, status="completed", exitCode=0, aggregatedOutput="1\n")),
        line("item/started", item={"type": "mcpToolCall", "id": "call_late", "server": "notes", "tool": "search",
                                   "status": "inProgress", "arguments": {}}),
        line("item/started", item={"type": "webSearch", "id": "ws_late", "query": "late"}),
        {"dir": "in", "msg": {"id": 62, "method": "item/tool/call",
                              "params": {"threadId": THREAD}}},
        {"dir": "out", "msg": {"id": 62, "error": {"code": -32601, "message": "any"}}},
        {"dir": "in", "msg": {"id": 63, "method": "item/permissions/requestApproval",
                              "params": {"threadId": THREAD, "turnId": CODEX_TURN}}},
        {"dir": "out", "msg": {"id": 63, "result": {"decision": "decline"}}},
        {"dir": "in", "msg": {"id": 64, "method": COMMAND_APPROVAL, "params": {
            "threadId": THREAD, "turnId": CODEX_TURN, "itemId": "exec-late-2", "command": 'py -c "print(2)"'}}},
        {"dir": "out", "msg": {"id": 64, "result": {"decision": "decline"}}},
        MARK,
    ]
    s = Session(tmp_path, steps[: end + 1] + late)
    await s.ready()
    await s.turn(RIVERS)
    after = await s.until(_marked)
    assert after and _marked(after[-1])
    assert not _of(after, Activity) and not _of(after, ApprovalRequested) and not _of(after, TurnStarted)
    assert [(a["id"], "error" in a) for a in _answers(s)] == [(62, True), (63, False), (64, False)]
    assert _answers(s)[1:] == [{"id": 63, "result": {"decision": "decline"}},
                               {"id": 64, "result": {"decision": "decline"}}]
    assert s.records("mismatch") == []
    await s.close()


# --- Switching the model, effort and mode -------------------------------------------------------
#
# `settings_switch` is one session with eight `thread/settings/update` calls and three turns. The tests cut it
# into the start-up, single updates (the call, its reply and Codex's `thread/settings/updated`) and turns, and
# splice those in the order each test makes the adapter call. Its thread starts on gpt-6.2-sol at effort xhigh,
# in the default mode; every listed model offers low, medium, high, xhigh, max and ultra.

SETTINGS = "thread/settings/update"
SOL, ASTRA = "gpt-6.2-sol", "gpt-6.2-astra"


def _switching_start(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The handshake, `thread/start` and the MCP servers starting: everything before the first update."""
    return steps[: _out(steps, SETTINGS)]


def _update(steps: list[dict[str, Any]], n: int) -> list[dict[str, Any]]:
    """The `n`th settings update (from 0): the call, its reply `{}` and Codex's `thread/settings/updated`."""
    at = [i for i, st in enumerate(steps) if st["dir"] == "out" and st["msg"].get("method") == SETTINGS][n]
    return steps[at: at + 3]


def _refused(update: list[dict[str, Any]], message: str) -> list[dict[str, Any]]:
    """An update answered with an error and no notification. No capture has one: Codex accepted everything sent."""
    return [update[0], {"dir": "in", "msg": {"id": update[0]["msg"]["id"],
                                             "error": {"code": -32600, "message": message}}}]


def _switching_turn(steps: list[dict[str, Any]], n: int) -> list[dict[str, Any]]:
    """The `n`th turn (from 0), from its `turn/start` to its `turn/completed`."""
    asks = [i for i, st in enumerate(steps) if st["dir"] == "out" and st["msg"].get("method") == "turn/start"]
    ends = [i for i, st in enumerate(steps) if st["dir"] == "in" and st["msg"].get("method") == "turn/completed"]
    return steps[asks[n]: ends[n] + 1]


def _settled(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The MCP servers' `ready` lines before the first turn: once they are all in, `SessionReady` is sent again."""
    return [st for st in steps[: _out(steps, "turn/start")] if st["dir"] == "in"
            and st["msg"].get("method") == "mcpServer/startupStatus/updated" and st["msg"]["params"]["status"] == "ready"]


def _with_astra_efforts(steps: list[dict[str, Any]], efforts: list[str], default: str) -> list[dict[str, Any]]:
    """`steps` with gpt-6.2-astra offering only `efforts`, `default` first, in the model list."""
    models = steps[_reply_to(steps, "model/list")]["msg"]["result"]["data"]
    astra = next(m for m in models if m["id"] == ASTRA)
    astra["supportedReasoningEfforts"] = [{"reasoningEffort": e, "description": e} for e in efforts]
    astra["defaultReasoningEffort"] = default
    return steps


def _switch_events(events: list[Any]) -> list[Any]:
    return [e for e in events if isinstance(e, (StateChanged, CallFailed))]


async def test_switching_the_model_effort_and_mode_is_offered(tmp_path: Path) -> None:
    s = Session(tmp_path, "stream")
    caps = (await s.ready()).capabilities
    assert caps.switch_model and caps.switch_effort and caps.switch_mode
    await s.close()


async def test_set_effort_writes_a_settings_update_and_its_reply_changes_the_effort(tmp_path: Path) -> None:
    steps = _steps("settings_switch")
    s = Session(tmp_path, _switching_start(steps) + _update(steps, 0) + [MARK])
    ready = await s.ready()
    assert ready.effort == "xhigh"
    await s.orch.set_effort("low")
    got = await s.until(lambda e: isinstance(e, StateChanged))
    assert got == [StateChanged(effort="low")]
    assert s.params(SETTINGS) == [{"threadId": THREAD, "effort": "low"}]
    after = await s.until(_marked)  # Codex's own thread/settings/updated, read before the mark, adds nothing
    assert len(after) == 1 and _marked(after[0])
    assert s.records("mismatch") == []
    await s.close()


async def test_an_effort_the_model_does_not_offer_is_refused_before_anything_is_written(tmp_path: Path) -> None:
    steps = _steps("settings_switch")
    s = Session(tmp_path, _switching_start(steps))
    await s.ready()
    with pytest.raises(Unsupported) as refused:
        await s.orch.set_effort("enormous")
    assert str(refused.value) == ("Effort 'enormous' is not offered by gpt-6.2-sol; "
                                  "choose one of low, medium, high, xhigh, max, ultra.")
    with pytest.raises(Unsupported):
        await s.orch.set_model(ASTRA, "enormous")
    await s.close()
    assert s.params(SETTINGS) == [] and not _switch_events(s.events)


async def test_any_effort_is_sent_for_a_model_the_list_does_not_have(tmp_path: Path) -> None:
    """A provider with an API key serves a model the list does not name, so nothing is known to check against."""
    steps = _steps("reasoning")
    update = [{"dir": "out", "msg": {"id": 801, "method": SETTINGS, "params": {}}},
              {"dir": "in", "msg": {"id": 801, "result": {}}}]
    s = Session(tmp_path, steps[: _reply_to(steps, "thread/start") + 1] + update)
    ready = await s.ready()
    assert ready.model not in {m.id for m in ready.capabilities.models}
    await s.orch.set_effort("enormous")
    got = await s.until(lambda e: isinstance(e, (StateChanged, CallFailed)))
    assert got[-1] == StateChanged(effort="enormous")
    assert s.params(SETTINGS) == [{"threadId": THREAD, "effort": "enormous"}]
    await s.close()


async def test_set_model_sends_a_model_the_list_does_not_have(tmp_path: Path) -> None:
    steps = _steps("settings_switch")
    s = Session(tmp_path, _switching_start(steps) + _update(steps, 7))
    await s.ready()
    await s.orch.set_model("my-own-model")
    got = await s.until(lambda e: isinstance(e, (StateChanged, CallFailed)))
    assert got[-1] == StateChanged(model="my-own-model")
    assert s.params(SETTINGS) == [{"threadId": THREAD, "model": "my-own-model"}]
    await s.close()


async def test_set_model_sends_only_the_model_when_the_effort_in_force_is_offered(tmp_path: Path) -> None:
    steps = _steps("settings_switch")
    s = Session(tmp_path, _switching_start(steps) + _update(steps, 3))
    await s.ready()
    await s.orch.set_model(ASTRA)
    got = await s.until(lambda e: isinstance(e, (StateChanged, CallFailed)))
    assert got[-1] == StateChanged(model=ASTRA)
    assert s.params(SETTINGS) == [{"threadId": THREAD, "model": ASTRA}]
    await s.close()


async def test_set_model_brings_the_new_models_default_effort_when_the_effort_in_force_is_not_offered(
        tmp_path: Path) -> None:
    steps = _with_astra_efforts(_steps("settings_switch"), ["low", "medium", "high"], "medium")
    s = Session(tmp_path, _switching_start(steps) + _update(steps, 3))
    ready = await s.ready()
    assert ready.effort == "xhigh"
    await s.orch.set_model(ASTRA)
    got = await s.until(lambda e: isinstance(e, (StateChanged, CallFailed)))
    assert got[-1] == StateChanged(model=ASTRA, effort="medium")
    assert s.params(SETTINGS) == [{"threadId": THREAD, "model": ASTRA, "effort": "medium"}]
    await s.close()


async def test_an_effort_given_with_a_model_is_checked_against_that_model(tmp_path: Path) -> None:
    steps = _with_astra_efforts(_steps("settings_switch"), ["low", "medium", "high"], "medium")
    s = Session(tmp_path, _switching_start(steps) + _update(steps, 3))
    await s.ready()
    with pytest.raises(Unsupported) as refused:
        await s.orch.set_model(ASTRA, "xhigh")  # offered by the model in force, not by the new one
    assert ASTRA in str(refused.value) and "low, medium, high" in str(refused.value)
    assert s.params(SETTINGS) == []
    await s.orch.set_model(ASTRA, "high")
    got = await s.until(lambda e: isinstance(e, (StateChanged, CallFailed)))
    assert got[-1] == StateChanged(model=ASTRA, effort="high")
    assert s.params(SETTINGS) == [{"threadId": THREAD, "model": ASTRA, "effort": "high"}]
    await s.close()


async def test_set_mode_writes_the_approval_policy_and_the_sandbox_policy_together(tmp_path: Path) -> None:
    steps = _steps("settings_switch")
    s = Session(tmp_path, _switching_start(steps) + _update(steps, 1) + _update(steps, 2))
    ready = await s.ready()
    assert ready.mode == "workspace"
    await s.orch.set_mode("ask")
    first = await s.until(lambda e: isinstance(e, (StateChanged, CallFailed)))
    await s.orch.set_mode("workspace")
    second = await s.until(lambda e: isinstance(e, (StateChanged, CallFailed)))
    assert [first[-1], second[-1]] == [StateChanged(mode="ask"), StateChanged(mode="workspace")]
    assert s.params(SETTINGS) == [
        {"threadId": THREAD, "approvalPolicy": "on-request", "sandboxPolicy": {"type": "workspaceWrite"}},
        {"threadId": THREAD, "approvalPolicy": "never", "sandboxPolicy": {"type": "workspaceWrite"}}]
    await s.close()


async def test_an_unknown_mode_or_full_access_without_the_flag_is_refused_before_anything_is_written(
        tmp_path: Path) -> None:
    steps = _steps("settings_switch")
    s = Session(tmp_path, _switching_start(steps))
    await s.ready()
    for mode in ("yolo", "full-access"):
        with pytest.raises(Unsupported) as refused:
            await s.orch.set_mode(mode)
        assert str(refused.value) == mode_problem(mode)
    await s.close()
    assert s.params(SETTINGS) == [] and not _switch_events(s.events)


async def test_a_session_started_with_skip_permissions_switches_among_all_three_modes(tmp_path: Path) -> None:
    steps = _steps("settings_switch")
    s = Session(tmp_path, _switching_start(steps) + _update(steps, 5) + _update(steps, 1) + _update(steps, 4))
    ready = await s.ready(skip_permissions=True)
    assert ready.mode == "full-access"
    got = []
    for mode in ("workspace", "ask", "full-access"):
        await s.orch.set_mode(mode)
        got += _switch_events(await s.until(lambda e: isinstance(e, (StateChanged, CallFailed))))
    assert got == [StateChanged(mode="workspace"), StateChanged(mode="ask"), StateChanged(mode="full-access")]
    assert s.params(SETTINGS) == [
        {"threadId": THREAD, "approvalPolicy": "never", "sandboxPolicy": {"type": "workspaceWrite"}},
        {"threadId": THREAD, "approvalPolicy": "on-request", "sandboxPolicy": {"type": "workspaceWrite"}},
        {"threadId": THREAD, "approvalPolicy": "never", "sandboxPolicy": {"type": "dangerFullAccess"}}]
    await s.close()


async def test_an_error_reply_is_one_call_failed_and_changes_nothing(tmp_path: Path) -> None:
    steps = _steps("settings_switch")
    refused = (_refused(_update(steps, 0), "effort refused") + _refused(_update(steps, 3), "model refused")
               + _refused(_update(steps, 1), "mode refused"))
    s = Session(tmp_path, _switching_start(steps) + refused + _settled(steps))
    first = await s.ready()
    failed = []
    for call in (lambda: s.orch.set_effort("low"), lambda: s.orch.set_model(ASTRA), lambda: s.orch.set_mode("ask")):
        await call()
        failed += await s.until(lambda e: isinstance(e, (StateChanged, CallFailed)))
    assert failed == [CallFailed("set_effort", "Codex did not switch the effort to low: effort refused"),
                      CallFailed("set_model", f"Codex did not switch the model to {ASTRA}: model refused"),
                      CallFailed("set_mode", "Codex did not switch the mode to ask: mode refused")]
    again = await s.until(lambda e: isinstance(e, SessionReady))
    assert isinstance(again[-1], SessionReady) and not _of(again, StateChanged)
    assert (again[-1].model, again[-1].effort, again[-1].mode) == (first.model, first.effort, first.mode)
    await s.close()


async def test_a_reply_that_changes_nothing_sends_no_state_changed(tmp_path: Path) -> None:
    steps = _steps("settings_switch")
    s = Session(tmp_path, _switching_start(steps) + _update(steps, 0) + [MARK])
    await s.ready()
    await s.orch.set_effort("xhigh")  # the effort already in force
    got = await s.until(_marked)
    assert got and _marked(got[-1]) and not _switch_events(got)
    assert s.params(SETTINGS) == [{"threadId": THREAD, "effort": "xhigh"}]
    await s.close()


async def test_turn_start_after_an_effort_switch_carries_the_new_effort(tmp_path: Path) -> None:
    """A `turn/start` with an effort sets the thread's own, so the start-up effort sent after a switch would undo
    it. `send()` follows at once: the reply to the switch is not in yet when `turn/start` is written."""
    steps = _steps("settings_switch")
    s = Session(tmp_path, _switching_start(steps) + _update(steps, 0) + _switching_turn(steps, 2))
    await s.ready(effort="medium")
    await s.orch.set_effort("high")
    events = await s.turn(RIVERS)
    assert [p.get("effort") for p in s.params("turn/start")] == ["high"]
    assert _switch_events(events) == [StateChanged(effort="high")] and events[-1].status == "completed"
    assert [m.get("method") for m in s.written()][-2:] == [SETTINGS, "turn/start"]
    await s.close()


async def test_a_refused_effort_switch_leaves_turn_start_on_the_effort_in_force(tmp_path: Path) -> None:
    steps = _steps("settings_switch")
    s = Session(tmp_path, _switching_start(steps) + _refused(_update(steps, 0), "no") + _switching_turn(steps, 2))
    await s.ready(effort="medium")
    await s.orch.set_effort("high")
    got = await s.until(lambda e: isinstance(e, (StateChanged, CallFailed)))
    assert isinstance(got[-1], CallFailed)
    await s.turn(RIVERS)
    assert [p.get("effort") for p in s.params("turn/start")] == ["medium"]
    await s.close()


async def test_session_ready_sent_again_carries_the_switched_model_effort_and_mode(tmp_path: Path) -> None:
    steps = _steps("settings_switch")
    s = Session(tmp_path, _switching_start(steps) + _update(steps, 0) + _update(steps, 3) + _update(steps, 1)
                + _settled(steps))
    first = await s.ready()
    assert (first.model, first.effort, first.mode) == (SOL, "xhigh", "workspace")
    for call in (lambda: s.orch.set_effort("low"), lambda: s.orch.set_model(ASTRA), lambda: s.orch.set_mode("ask")):
        await call()
        await s.until(lambda e: isinstance(e, (StateChanged, CallFailed)))
    again = await s.until(lambda e: isinstance(e, SessionReady))
    assert isinstance(again[-1], SessionReady) and again[-1].session_id == first.session_id
    assert (again[-1].model, again[-1].effort, again[-1].mode) == (ASTRA, "low", "ask")
    assert not _of(s.events, CallFailed)
    await s.close()


async def test_quick_switches_are_written_in_order_and_each_answered_by_its_own_reply(tmp_path: Path) -> None:
    """Three calls with no wait between them. The stand-in reads all three before it answers any, so a call
    that waited for an earlier reply would never be read; the middle one is refused."""
    steps = _steps("settings_switch")
    effort, mode, model = _update(steps, 0), _refused(_update(steps, 1), "mode refused"), _update(steps, 3)
    calls = [effort[0], mode[0], model[0]]
    replies = [effort[1], mode[1], model[1]]
    s = Session(tmp_path, _switching_start(steps) + calls + replies)
    await s.ready()
    await s.orch.set_effort("low")
    await s.orch.set_mode("ask")
    await s.orch.set_model(ASTRA, "medium")
    got: list[Any] = []
    while len(got) < 3:
        part = _switch_events(await s.until(lambda e: isinstance(e, (StateChanged, CallFailed))))
        assert part, "a switch was not answered"
        got += part
    assert got == [StateChanged(effort="low"),
                   CallFailed("set_mode", "Codex did not switch the mode to ask: mode refused"),
                   StateChanged(model=ASTRA, effort="medium")]
    assert s.params(SETTINGS) == [
        {"threadId": THREAD, "effort": "low"},
        {"threadId": THREAD, "approvalPolicy": "on-request", "sandboxPolicy": {"type": "workspaceWrite"}},
        {"threadId": THREAD, "model": ASTRA, "effort": "medium"}]
    assert s.records("mismatch") == []
    await s.close()


async def test_a_switch_in_the_middle_of_a_turn_is_written_at_once(tmp_path: Path) -> None:
    """In the capture the switch went in while the turn's command ran; Codex answered it inside the turn. The
    stand-in plays nothing more of the turn until it has read the switch."""
    steps = _steps("settings_switch")
    s = Session(tmp_path, _switching_start(steps) + _switching_turn(steps, 1))
    await s.ready()
    await s.orch.send(RIVERS)
    before = await s.until(lambda e: isinstance(e, Activity) and e.event.kind == "command")
    assert not _of(before, TurnEnded)
    await s.orch.set_model(ASTRA, "medium")
    rest = await s.until(lambda e: isinstance(e, TurnEnded))
    assert isinstance(rest[-1], TurnEnded) and rest[-1].status == "completed"
    assert _switch_events(rest) == [StateChanged(model=ASTRA, effort="medium")]
    assert [m.get("method") for m in s.written()][-2:] == ["turn/start", SETTINGS]
    assert s.records("mismatch") == []
    await s.close()


async def test_a_switch_before_the_session_is_ready_or_after_it_ended_raises(tmp_path: Path) -> None:
    steps = _steps("settings_switch")
    s = Session(tmp_path, _switching_start(steps))
    calls: list[Callable[[], Any]] = [lambda: s.orch.set_effort("low"), lambda: s.orch.set_model(ASTRA),
                                      lambda: s.orch.set_mode("ask")]
    for call in calls:
        with pytest.raises(OrchestratorError, match="not running"):
            await call()
    await s.start()  # the handshake has begun; its replies are not read yet
    for call in calls:
        with pytest.raises(OrchestratorError, match="still starting"):
            await call()
    await s.until(lambda e: isinstance(e, SessionReady))
    await s.close()
    for call in calls:
        with pytest.raises(OrchestratorError, match="not running"):
            await call()
    assert s.params(SETTINGS) == [] and not _switch_events(s.events)


async def test_thread_settings_updated_lines_are_not_turned_into_state_changed(tmp_path: Path) -> None:
    """Codex sends `thread/settings/updated` for a `turn/start` with an effort as well, and older captures hold
    such lines with settings other than their thread's: only the adapter's own switches change the state."""
    steps = _steps("settings_switch")
    turn = _switching_turn(steps, 2)
    assert any(st["msg"].get("method") == "thread/settings/updated" for st in turn)  # inside the turn
    between = _update(steps, 3)[2]  # model gpt-6.2-astra at effort medium, with no switch asked for
    s = Session(tmp_path, _switching_start(steps) + turn + [between, MARK])
    await s.ready()
    events = await s.turn(RIVERS)
    after = await s.until(_marked)
    assert events[-1].status == "completed" and after and _marked(after[-1])
    assert not _of(s.events, StateChanged)
    await s.close()


# --- Plan mode ----------------------------------------------------------------------------------
#
# `plan_flow` is one session: plan mode switched on, turn A with a plan, turn B with a revised plan, turn B2
# with no plan, `thread/prepareApprovedPlan`, plan mode switched off, and turn C that carries the plan out. The
# tests cut it into the start-up, the two updates, the four turns and the prepare call, and splice them in the
# order each test makes the adapter call. Its thread starts on gpt-6.2-sol at effort xhigh.

PREPARE = "thread/prepareApprovedPlan"
TURN_C = "00000000-0000-7000-8000-000000000013"
PLAN_ITEM_A = "00000000-0000-7000-8000-000000000007"


def _plan_flow() -> dict[str, Any]:
    steps = _steps("plan_flow")
    prepare = _out(steps, PREPARE)
    return {"start": _switching_start(steps), "enter": _update(steps, 0), "leave": _update(steps, 1),
            "A": _switching_turn(steps, 0), "B": _switching_turn(steps, 1), "B2": _switching_turn(steps, 2),
            "C": _switching_turn(steps, 3), "prepare": steps[prepare: prepare + 2]}


def _plans(steps: list[dict[str, Any]]) -> list[str]:
    """The texts of the plan items completed in `steps`."""
    return [st["msg"]["params"]["item"]["text"] for st in steps if st["dir"] == "in"
            and st["msg"].get("method") == "item/completed" and st["msg"]["params"]["item"]["type"] == "plan"]


def _last_tokens(steps: list[dict[str, Any]]) -> dict[str, int]:
    rows = [st["msg"]["params"]["tokenUsage"]["last"] for st in steps if st["dir"] == "in"
            and st["msg"].get("method") == "thread/tokenUsage/updated"]
    return {k: v for k, v in rows[-1].items() if isinstance(v, int) and not isinstance(v, bool)}


def _ok(method: str, fixture_id: int) -> list[dict[str, Any]]:
    """A client request `method` answered with `{}`."""
    return [{"dir": "out", "msg": {"id": fixture_id, "method": method, "params": {}}},
            {"dir": "in", "msg": {"id": fixture_id, "result": {}}}]


def _error_reply(call: list[dict[str, Any]], message: str) -> list[dict[str, Any]]:
    """The first step of `call` (a client request), answered with an error. No capture has one."""
    return [call[0], {"dir": "in", "msg": {"id": call[0]["msg"]["id"], "error": {"code": -32600, "message": message}}}]


def _collaboration(mode: str, effort: str = "xhigh") -> dict[str, Any]:
    return {"mode": mode, "settings": {"model": SOL, "reasoning_effort": effort, "developer_instructions": None}}


async def _plan_open(s: Session, *, started: bool = False, **options: Any) -> tuple[list[Any], ApprovalRequested]:
    """Starts `s` (unless `started`), switches to plan (unless it starts there) and sends one turn that ends with
    a plan."""
    if not started:
        await s.ready(**options)
    if options.get("mode") != "plan":
        await s.orch.set_mode("plan")
        await s.until(lambda e: isinstance(e, (StateChanged, CallFailed)))
    await s.orch.send("plan it")
    got = await s.until(lambda e: isinstance(e, (ApprovalRequested, TurnEnded)))
    assert got and isinstance(got[-1], ApprovalRequested), got
    return got, got[-1]


def test_a_plan_item_is_one_message_at_its_completion() -> None:
    item = {"type": "plan", "id": "p1", "text": ""}
    assert item_events("item/started", item) == []
    whole, = item_events("item/completed", dict(item, text="## Plan\n\nOne step.\n"))
    assert (whole.kind, whole.text, whole.item_id) == ("message", "## Plan\n\nOne step.\n", "p1")
    assert item_events("item/completed", item) == []


async def test_plan_is_offered_after_ask_as_the_plan_mode(tmp_path: Path) -> None:
    s = Session(tmp_path / "plain", "stream")
    ready = await s.ready()
    caps = ready.capabilities
    assert [m.id for m in caps.modes] == ["workspace", "ask", "plan"] and caps.plan_mode_id == "plan"
    plan = caps.modes[2]
    assert plan.label == "Plan, change nothing" and "changes nothing" in plan.description
    await s.close()
    s = Session(tmp_path / "skip", "stream")
    ready = await s.ready(skip_permissions=True)
    assert [m.id for m in ready.capabilities.modes] == ["workspace", "ask", "plan", "full-access"]
    await s.close()
    assert "workspace, ask, plan" in mode_problem("yolo") and "workspace, ask, plan" in mode_problem("full-access")


async def test_switching_into_plan_carries_the_plan_collaboration_mode_and_the_read_only_sandbox(
        tmp_path: Path) -> None:
    p = _plan_flow()
    s = Session(tmp_path, p["start"] + p["enter"])
    await s.ready()
    await s.orch.set_mode("plan")
    got = await s.until(lambda e: isinstance(e, (StateChanged, CallFailed)))
    assert got[-1] == StateChanged(mode="plan")
    assert s.params(SETTINGS) == [{"threadId": THREAD, "approvalPolicy": "never", "sandboxPolicy": {"type": "readOnly"},
                                   "collaborationMode": _collaboration("plan")}]
    assert s.records("mismatch") == []
    await s.close()


async def test_switching_out_of_plan_carries_the_default_collaboration_mode(tmp_path: Path) -> None:
    p = _plan_flow()
    s = Session(tmp_path, p["start"] + p["enter"] + p["leave"])
    await s.ready()
    for mode in ("plan", "ask"):
        await s.orch.set_mode(mode)
        await s.until(lambda e: isinstance(e, (StateChanged, CallFailed)))
    assert _switch_events(s.events) == [StateChanged(mode="plan"), StateChanged(mode="ask")]
    assert s.params(SETTINGS)[1] == {"threadId": THREAD, "approvalPolicy": "on-request",
                                     "sandboxPolicy": {"type": "workspaceWrite"},
                                     "collaborationMode": _collaboration("default")}
    await s.close()


async def test_a_switch_into_plan_carries_the_effort_last_asked_for_and_keeps_it(tmp_path: Path) -> None:
    p = _plan_flow()
    s = Session(tmp_path, p["start"] + _ok(SETTINGS, 801) + p["enter"] + p["B2"])
    await s.ready(effort="xhigh")
    await s.orch.set_effort("low")
    await s.orch.set_mode("plan")  # before the effort's reply: it carries the effort asked for, not the one in force
    got = await s.until(lambda e: isinstance(e, StateChanged) and e.mode is not None)
    assert _switch_events(got) == [StateChanged(effort="low"), StateChanged(mode="plan")]
    assert s.params(SETTINGS)[1]["collaborationMode"] == _collaboration("plan", "low")
    events = await s.turn("What is 2+2?")
    assert events[-1].status == "completed"
    assert s.params("turn/start")[0]["effort"] == "low"
    await s.close()


async def test_a_session_started_in_plan_enters_it_with_one_update_before_session_ready(tmp_path: Path) -> None:
    p = _plan_flow()
    s = Session(tmp_path, p["start"] + p["enter"])
    await s.start(mode="plan")
    first = await s.until(lambda e: True)
    ready = first[0]
    assert isinstance(ready, SessionReady) and ready.mode == "plan"
    assert [m.get("method") for m in s.written()] == ["initialize", "initialized", "account/read", "model/list",
                                                       "thread/start", SETTINGS]
    assert s.params("thread/start") == [{"cwd": str(tmp_path), "approvalPolicy": "never", "sandbox": "read-only",
                                         "config": BRIDGE_CONFIG}]
    assert s.params(SETTINGS) == [{"threadId": THREAD, "collaborationMode": _collaboration("plan")}]
    await s.close()


async def test_a_start_in_plan_refused_by_codex_is_one_failed_start(tmp_path: Path) -> None:
    p = _plan_flow()
    s = Session(tmp_path, p["start"] + _error_reply(p["enter"], "no plan mode here"))
    await s.start(mode="plan")
    got = await s.until(lambda e: isinstance(e, SessionEnded))
    assert got == [SessionEnded("failed_to_start", None, "Codex refused thread/settings/update: no plan mode here")]
    await s.orch.close()


async def test_a_plan_streams_into_the_transcript_and_is_shown_there_once(tmp_path: Path) -> None:
    p = _plan_flow()
    s = Session(tmp_path, p["start"] + p["enter"] + p["A"])
    got, request = await _plan_open(s)
    plan, = _plans(p["A"])
    pieces = [a for a in _activity(got, "message_delta") if a.item_id == PLAN_ITEM_A]
    assert len(pieces) > 1 and "".join(a.text or "" for a in pieces) == plan
    assert [a.text for a in _activity(got, "message") if a.item_id == PLAN_ITEM_A] == [plan]
    assert not [a for a in _activity(got, "notice") if "plan" in (a.text or "")]
    assert request.detail == plan and request.item_id == PLAN_ITEM_A
    await s.close()


async def test_a_plan_turn_opens_the_plan_approval_and_keeps_the_turn_open(tmp_path: Path) -> None:
    p = _plan_flow()
    s = Session(tmp_path, p["start"] + p["enter"] + p["A"])
    got, request = await _plan_open(s)
    plan, = _plans(p["A"])
    assert not _of(got, TurnEnded)
    assert (request.request_id, request.kind, request.title) == ("plan:t1", "plan", "Approve the plan")
    assert [(o.id, o.label, o.kind) for o in request.options] == [("allow", "Approve the plan", "allow_once"),
                                                                  ("deny", "Keep planning", "deny")]
    assert "workspace" in request.options[0].description
    assert request.detail == plan and request.input == {"plan": plan}
    assert not request.can_edit_input and request.edit_text is None and not request.can_add_message
    assert not await s.until(lambda e: isinstance(e, TurnEnded), timeout=0.3)
    await s.close()


async def test_yes_carries_out_the_plan_in_the_same_turn_and_goes_back_to_the_mode_before_plan(
        tmp_path: Path) -> None:
    p = _plan_flow()
    s = Session(tmp_path, p["start"] + p["enter"] + p["A"] + p["prepare"] + p["leave"] + p["C"])
    got, request = await _plan_open(s)
    plan, = _plans(p["A"])
    await s.orch.answer(request.request_id, "allow")
    events = got + await s.until(lambda e: isinstance(e, TurnEnded))
    assert len(_of(events, TurnStarted)) == 1
    assert _of(events, TurnEnded) == [TurnEnded("t1", "completed", None, _last_tokens(p["C"]), 19.041)]
    closed, = _of(events, ApprovalClosed)
    back, = [e for e in events if isinstance(e, StateChanged) and e.mode != "plan"]
    first_c = next(a for a in events if isinstance(a, Activity) and a.event.item_id == "msg_0004")
    assert closed == ApprovalClosed("plan:t1", "answered") and back == StateChanged(mode="workspace")
    assert events.index(closed) < events.index(back) < events.index(first_c)
    written = [m.get("method") for m in s.written()]
    assert written[written.index(PREPARE) - 1:] == ["turn/start", PREPARE, SETTINGS, "turn/start"]
    assert s.params(PREPARE) == [{"threadId": THREAD, "markdown": plan}]
    assert s.params(SETTINGS)[1] == {"threadId": THREAD, "approvalPolicy": "never",
                                     "sandboxPolicy": {"type": "workspaceWrite"},
                                     "collaborationMode": _collaboration("default")}
    assert s.params("turn/start")[1] == {"threadId": THREAD, "input": [{"type": "text", "text": "Implement the plan."}]}
    assert s.records("mismatch") == []
    await s.close()


async def test_yes_goes_back_to_the_mode_in_force_when_plan_was_entered(tmp_path: Path) -> None:
    p = _plan_flow()
    s = Session(tmp_path, p["start"] + _ok(SETTINGS, 801) + p["enter"] + p["A"] + p["prepare"] + p["leave"] + p["C"])
    await s.ready()
    await s.orch.set_mode("ask")
    await s.until(lambda e: isinstance(e, StateChanged))
    got, request = await _plan_open(s, started=True)
    assert "ask" in request.options[0].description
    await s.orch.answer(request.request_id, "allow")
    events = got + await s.until(lambda e: isinstance(e, TurnEnded))
    assert events[-1].status == "completed"
    assert _switch_events(s.events)[-1] == StateChanged(mode="ask")
    assert s.params(SETTINGS)[2]["approvalPolicy"] == "on-request"
    assert s.params(SETTINGS)[2]["collaborationMode"] == _collaboration("default")
    await s.close()


def test_the_mode_after_a_plan_is_the_one_before_it_or_the_default() -> None:
    assert [mode_after_plan(m) for m in ("ask", "workspace", "full-access", None, "plan")] == [
        "ask", "workspace", "full-access", DEFAULT_MODE, DEFAULT_MODE]


async def test_a_session_started_in_plan_carries_out_the_plan_in_the_default_mode(tmp_path: Path) -> None:
    p = _plan_flow()
    s = Session(tmp_path, p["start"] + p["enter"] + p["A"] + p["prepare"] + p["leave"] + p["C"])
    got, request = await _plan_open(s, mode="plan")
    await s.orch.answer(request.request_id, "allow")
    events = got + await s.until(lambda e: isinstance(e, TurnEnded))
    assert events[-1].status == "completed"
    assert _switch_events(events) == [StateChanged(mode=DEFAULT_MODE)]
    assert s.params(SETTINGS)[1] == {"threadId": THREAD, "approvalPolicy": "never",
                                     "sandboxPolicy": {"type": "workspaceWrite"},
                                     "collaborationMode": _collaboration("default")}
    await s.close()


async def test_no_ends_the_turn_completed_and_the_session_stays_in_plan(tmp_path: Path) -> None:
    p = _plan_flow()
    s = Session(tmp_path, p["start"] + p["enter"] + p["A"] + p["B"])
    got, request = await _plan_open(s)
    await s.orch.answer(request.request_id, "deny")
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert [e for e in events if isinstance(e, (ApprovalClosed, TurnEnded))] == [
        ApprovalClosed("plan:t1", "answered"), TurnEnded("t1", "completed", None, _last_tokens(p["A"]), 10.595)]
    again = await _asked(s, "change it")
    revised, = _of(again, ApprovalRequested)
    assert revised.request_id == "plan:t2" and revised.detail == _plans(p["B"])[0]
    assert PREPARE not in [m.get("method") for m in s.written()] and len(s.params(SETTINGS)) == 1
    assert not [e for e in s.events if isinstance(e, StateChanged) and e.mode != "plan"]
    await s.close()


async def test_send_while_the_plan_approval_is_open_raises_busy(tmp_path: Path) -> None:
    p = _plan_flow()
    s = Session(tmp_path, p["start"] + p["enter"] + p["A"])
    await _plan_open(s)
    with pytest.raises(Busy):
        await s.orch.send("something else")
    assert len(s.params("turn/start")) == 1
    await s.close()


async def test_stop_with_the_plan_approval_open_ends_the_turn_and_writes_no_turn_interrupt(tmp_path: Path) -> None:
    p = _plan_flow()
    s = Session(tmp_path, p["start"] + p["enter"] + p["A"])
    _, request = await _plan_open(s)
    await s.orch.interrupt()
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert [e for e in events if isinstance(e, (ApprovalClosed, TurnEnded))] == [
        ApprovalClosed(request.request_id, "cancelled"),
        TurnEnded("t1", "interrupted", None, _last_tokens(p["A"]), 10.595)]
    await s.close()
    assert s.params("turn/interrupt") == [] and PREPARE not in [m.get("method") for m in s.written()]


async def test_stop_after_yes_before_codex_answers_ends_the_turn_once_and_goes_no_further(tmp_path: Path) -> None:
    p = _plan_flow()
    s = Session(tmp_path, p["start"] + p["enter"] + p["A"] + p["prepare"] + [MARK])
    _, request = await _plan_open(s)
    await s.orch.answer(request.request_id, "allow")
    await s.orch.interrupt()  # nothing else runs in between: the prepare call is written, its reply not read
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert [e for e in events if isinstance(e, (ApprovalClosed, TurnEnded))] == [
        ApprovalClosed(request.request_id, "answered"),
        TurnEnded("t1", "interrupted", None, _last_tokens(p["A"]), 10.595)]
    after = await s.until(_marked)  # the prepare reply came before the mark and was let go
    assert after and _marked(after[-1]) and not _of(after, TurnEnded) and not _switch_events(after)
    written = [m.get("method") for m in s.written()]
    assert written.count(PREPARE) == 1 and written.count(SETTINGS) == 1 and written.count("turn/start") == 1
    assert "turn/interrupt" not in written
    await s.close()


async def test_stop_once_the_plan_is_being_carried_out_interrupts_codexs_second_turn(tmp_path: Path) -> None:
    p = _plan_flow()
    head = p["C"][: _at(p["C"], _method("turn/started")) + 1]
    stop = [{"dir": "out", "msg": {"id": 811, "method": "turn/interrupt", "params": {}}},
            {"dir": "in", "msg": {"id": 811, "result": {}}}, _interrupted_end(p["C"])]
    s = Session(tmp_path, p["start"] + p["enter"] + p["A"] + p["prepare"] + p["leave"] + head + stop)
    _, request = await _plan_open(s)
    await s.orch.answer(request.request_id, "allow")
    await s.until(lambda e: isinstance(e, StateChanged) and e.mode == "workspace")
    await s.orch.interrupt()
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert _of(s.events, TurnEnded) == [TurnEnded("t1", "interrupted", None, _last_tokens(p["A"]), 11.495)]
    assert s.params("turn/interrupt") == [{"threadId": THREAD, "turnId": TURN_C}]
    assert not await s.until(lambda e: isinstance(e, TurnEnded), timeout=0.3) and events
    await s.close()


async def test_stop_while_leaving_plan_ends_the_turn_at_once_and_the_switch_still_counts(tmp_path: Path) -> None:
    p = _plan_flow()
    leave = p["leave"][:1] + [{"dir": "sleep", "s": 1.0}] + p["leave"][1:]  # Codex is slow to answer it
    s = Session(tmp_path, p["start"] + p["enter"] + p["A"] + p["prepare"] + leave + [MARK])
    _, request = await _plan_open(s)
    await s.orch.answer(request.request_id, "allow")
    await until(lambda: len(s.params(SETTINGS)) == 2)
    await s.orch.interrupt()
    events = await s.until(_marked)
    ends = _of(events, TurnEnded)
    assert ends == [TurnEnded("t1", "interrupted", None, _last_tokens(p["A"]), 10.595)]
    assert events.index(ends[0]) < events.index(StateChanged(mode="workspace"))  # applied once Codex confirms it
    assert len(s.params("turn/start")) == 1 and s.params("turn/interrupt") == []
    await s.close()


async def test_a_prepare_reply_with_no_prompt_ends_the_turn_failed(tmp_path: Path) -> None:
    p = _plan_flow()
    prepare = copy.deepcopy(p["prepare"])
    prepare[1]["msg"]["result"] = {}
    s = Session(tmp_path, p["start"] + p["enter"] + p["A"] + prepare + [MARK])
    _, request = await _plan_open(s)
    await s.orch.answer(request.request_id, "allow")
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert events[-1] == TurnEnded("t1", "failed", "Codex gave no prompt to carry out the plan.",
                                   _last_tokens(p["A"]), 10.595)
    await s.until(_marked)
    assert len(s.params(SETTINGS)) == 1 and len(s.params("turn/start")) == 1
    await s.close()


async def test_a_switch_into_plan_with_no_known_effort_sends_a_null_effort(tmp_path: Path) -> None:
    p = _plan_flow()
    start = copy.deepcopy(p["start"])
    reply = start[_reply_to(start, "thread/start")]["msg"]["result"]
    reply["reasoningEffort"] = reply["thread"]["reasoningEffort"] = None
    s = Session(tmp_path, start + p["enter"])
    ready = await s.ready()
    assert ready.effort is None
    await s.orch.set_mode("plan")
    got = await s.until(lambda e: isinstance(e, (StateChanged, CallFailed)))
    assert got[-1] == StateChanged(mode="plan")
    assert s.params(SETTINGS)[0]["collaborationMode"] == _collaboration("plan", None)  # type: ignore[arg-type]
    await s.close()


async def test_a_refused_prepare_ends_the_turn_failed_and_the_session_stays_in_plan(tmp_path: Path) -> None:
    p = _plan_flow()
    s = Session(tmp_path, p["start"] + p["enter"] + p["A"] + _error_reply(p["prepare"], "no such plan") + [MARK])
    _, request = await _plan_open(s)
    await s.orch.answer(request.request_id, "allow")
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert events[-1] == TurnEnded("t1", "failed", "Codex did not take the plan: no such plan",
                                   _last_tokens(p["A"]), 10.595)
    after = await s.until(_marked)
    assert not _switch_events(after) and len(s.params(SETTINGS)) == 1 and len(s.params("turn/start")) == 1
    await s.close()


async def test_a_refused_update_leaving_plan_ends_the_turn_failed_and_the_session_stays_in_plan(
        tmp_path: Path) -> None:
    p = _plan_flow()
    s = Session(tmp_path, p["start"] + p["enter"] + p["A"] + p["prepare"] + _error_reply(p["leave"], "busy")
                + [MARK])
    _, request = await _plan_open(s)
    await s.orch.answer(request.request_id, "allow")
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert events[-1] == TurnEnded("t1", "failed", "Codex did not leave plan mode: busy", _last_tokens(p["A"]), 10.595)
    assert not _switch_events(events)  # no CallFailed: the turn's end says it
    after = await s.until(_marked)
    assert not _switch_events(after) and len(s.params("turn/start")) == 1
    await s.close()


async def test_a_refused_second_turn_start_ends_the_turn_failed_and_goes_back_to_plan(tmp_path: Path) -> None:
    p = _plan_flow()
    refused = _error_reply(p["C"], "input too large")
    s = Session(tmp_path, p["start"] + p["enter"] + p["A"] + p["prepare"] + p["leave"] + refused + _ok(SETTINGS, 821))
    _, request = await _plan_open(s)
    await s.orch.answer(request.request_id, "allow")
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert events[-1] == TurnEnded("t1", "failed", "Codex did not start carrying out the plan: input too large",
                                   _last_tokens(p["A"]), 10.595)
    after = await s.until(lambda e: isinstance(e, (StateChanged, CallFailed)))
    assert _switch_events(events) == [StateChanged(mode="workspace")] and after[-1] == StateChanged(mode="plan")
    assert s.params(SETTINGS)[2] == {"threadId": THREAD, "approvalPolicy": "never",
                                     "sandboxPolicy": {"type": "readOnly"}, "collaborationMode": _collaboration("plan")}
    await s.close()


async def test_yes_after_the_user_left_plan_while_the_approval_was_open_keeps_their_mode(tmp_path: Path) -> None:
    p = _plan_flow()
    s = Session(tmp_path, p["start"] + p["enter"] + p["A"] + p["leave"] + p["prepare"] + p["C"])
    _, request = await _plan_open(s)
    await s.orch.set_mode("ask")
    await s.until(lambda e: isinstance(e, StateChanged) and e.mode == "ask")
    await s.orch.answer(request.request_id, "allow")
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert events[-1].status == "completed"
    written = [m.get("method") for m in s.written()]
    assert written[written.index(PREPARE):] == [PREPARE, "turn/start"] and len(s.params(SETTINGS)) == 2
    assert _switch_events(s.events)[-1] == StateChanged(mode="ask")
    await s.close()


async def test_close_with_the_plan_approval_open_closes_it_before_the_turn_ends(tmp_path: Path) -> None:
    p = _plan_flow()
    s = Session(tmp_path, p["start"] + p["enter"] + p["A"])
    _, request = await _plan_open(s)
    rest = await s.close()
    assert rest == [ApprovalClosed(request.request_id, "cancelled"), TurnEnded("t1", "interrupted"), rest[-1]]
    assert isinstance(rest[-1], SessionEnded) and rest[-1].reason == "closed"


async def test_the_process_dying_with_the_plan_approval_open_closes_it_before_the_turn_ends(tmp_path: Path) -> None:
    p = _plan_flow()
    s = Session(tmp_path, p["start"] + p["enter"] + p["A"] + [{"dir": "sleep", "s": 0.3}, {"dir": "exit", "code": 3}])
    _, request = await _plan_open(s)
    events = await s.until(lambda e: isinstance(e, SessionEnded))
    assert [type(e) for e in events if isinstance(e, (ApprovalClosed, TurnEnded, SessionEnded))] == [
        ApprovalClosed, TurnEnded, SessionEnded]
    assert _of(events, ApprovalClosed) == [ApprovalClosed(request.request_id, "cancelled")]
    assert _of(events, TurnEnded)[0].status == "failed" and events[-1].reason == "crashed"
    await s.orch.close()


async def test_stop_that_comes_too_late_for_a_planning_turn_opens_no_plan_approval(tmp_path: Path) -> None:
    """Codex may complete a turn that Stop came too late to interrupt. The user asked to stop, so the plan it
    ended with is not asked about and the turn ends there."""
    p = _plan_flow()
    started = _at(p["A"], _method("turn/started"))
    stop = [{"dir": "out", "msg": {"id": 812, "method": "turn/interrupt", "params": {}}},
            {"dir": "in", "msg": {"id": 812, "result": {}}}]
    s = Session(tmp_path, p["start"] + p["enter"] + p["A"][: started + 1] + stop + p["A"][started + 1:] + [MARK])
    await s.ready()
    await s.orch.set_mode("plan")
    await s.until(lambda e: isinstance(e, StateChanged))
    await s.orch.send("plan it")
    await s.until(lambda e: isinstance(e, TurnStarted))
    await s.orch.interrupt()
    events = await s.until(_marked)
    assert events and _marked(events[-1]) and _plans(p["A"])
    assert not _of(events, ApprovalRequested)
    assert _of(events, TurnEnded) == [TurnEnded("t1", "completed", None, _last_tokens(p["A"]), 10.595)]
    assert len(s.params("turn/interrupt")) == 1 and s.records("mismatch") == []
    await s.close()


async def test_a_plan_mode_turn_with_no_plan_ends_as_any_turn(tmp_path: Path) -> None:
    p = _plan_flow()
    s = Session(tmp_path, p["start"] + p["enter"] + p["B2"])
    await s.ready()
    await s.orch.set_mode("plan")
    await s.until(lambda e: isinstance(e, StateChanged))
    events = await s.turn("What is 2+2?")
    assert not _of(events, ApprovalRequested) and events[-1] == TurnEnded("t1", "completed", None,
                                                                         _last_tokens(p["B2"]), 2.595)
    await s.close()


async def test_a_plan_item_in_a_turn_not_in_plan_mode_opens_no_approval(tmp_path: Path) -> None:
    p = _plan_flow()
    s = Session(tmp_path, p["start"] + p["A"])
    await s.ready()
    events = await s.turn("plan it")
    assert not _of(events, ApprovalRequested) and events[-1].status == "completed"
    assert [a.text for a in _activity(events, "message") if a.item_id == PLAN_ITEM_A] == _plans(p["A"])
    await s.close()


async def test_the_last_plan_of_a_turn_is_the_one_asked_about(tmp_path: Path) -> None:
    p = _plan_flow()
    turn = p["A"]
    end = _at(turn, _method("turn/completed"))
    second = copy.deepcopy(turn[_at(turn, _item("item/completed", "plan"))])
    second["msg"]["params"]["item"].update(id="plan-second", text="## The second plan\n")
    s = Session(tmp_path, p["start"] + p["enter"] + turn[:end] + [second] + turn[end:])
    _, request = await _plan_open(s)
    assert request.detail == "## The second plan\n" and request.item_id == "plan-second"
    await s.close()


# --- Questions ----------------------------------------------------------------------------------
#
# `question_forms` is one session: plan mode, turn 1 with a question answered with typed text, turn 2 with a
# question answered with `{"answers": {}}`, plan mode off, turn 3 with no question and a `sleep` item.

QUESTION = "item/tool/requestUserInput"
FILE_CHOICE = Question(
    id="file_choice", text="Which file should be changed?", header="File choice",
    options=(QuestionOption("notes.txt (Recommended)", "Change the existing notes.txt file."),
             QuestionOption("A new file", "Create a separate file for the change.")),
    multi_select=False, allow_text=True)
TYPED = "a third file called extra.txt"


def _question_turns() -> list[list[dict[str, Any]]]:
    steps = _steps("question_forms")
    return [_switching_turn(steps, n) for n in range(3)]


def _question_start() -> list[dict[str, Any]]:
    return _switching_start(_steps("question_forms"))


def _ask_steps(questions: list[dict[str, Any]], *, thread: str = THREAD, fixture_id: int = 50) -> list[dict[str, Any]]:
    """A question request of the captured shape with `questions`, and the reply the adapter is to write."""
    params = {"threadId": thread, "turnId": CODEX_TURN, "itemId": "call_late", "questions": questions,
              "isBlocking": True, "autoResolutionMs": None}
    return [{"dir": "in", "msg": {"id": fixture_id, "method": QUESTION, "params": params}},
            {"dir": "out", "msg": {"id": fixture_id, "result": {"answers": {}}}}]


def _captured_questions() -> list[dict[str, Any]]:
    return copy.deepcopy(_request_params(_steps("question_forms"), QUESTION)["questions"])


async def _asked(s: Session, text: str) -> list[Any]:
    """Sends `text` and returns the events up to the first approval (or the turn's end), which stays open."""
    await s.orch.send(text)
    got = await s.until(lambda e: isinstance(e, (ApprovalRequested, TurnEnded)))
    assert got and isinstance(got[-1], ApprovalRequested), got
    return got


async def test_a_question_is_shown_with_its_options_and_a_typed_answer_is_sent(tmp_path: Path) -> None:
    s = Session(tmp_path, _question_start() + _question_turns()[0])
    await s.ready()
    events = await _asked(s, "ask me")
    request = events[-1]
    assert (request.request_id, request.kind, request.title) == ("0", "question", "Codex has a question")
    assert request.questions == (FILE_CHOICE,) and request.item_id == "call_0002"
    assert [(o.id, o.kind) for o in request.options] == [("allow", "allow_once"), ("deny", "deny")]
    assert not request.can_edit_input and not request.can_add_message
    await s.orch.answer("0", "allow", answers={"file_choice": [TYPED]})
    events += await s.until(lambda e: isinstance(e, TurnEnded))
    assert _answers(s) == [{"id": 0, "result": {"answers": {"file_choice": {"answers": [TYPED]}}}}]
    assert _of(events, ApprovalClosed) == [ApprovalClosed("0", "answered")]  # Codex's resolved line adds nothing
    assert events[-1].status == "completed" and s.records("mismatch") == []
    await s.close()


async def test_a_question_takes_typed_text_only_when_codex_allows_it(tmp_path: Path) -> None:
    turn = _question_turns()[0]
    asked = _at(turn, _method(QUESTION))
    turn[asked]["msg"]["params"]["questions"][0]["isOther"] = False
    s = Session(tmp_path, _question_start() + turn)
    await s.ready()
    events = await _turn_answering(s, "ask me", _choose("deny"))
    request, = _of(events, ApprovalRequested)
    assert request.questions[0].allow_text is False
    await s.close()


async def test_skipping_a_question_sends_no_answer_and_the_turn_goes_on(tmp_path: Path) -> None:
    s = Session(tmp_path, _question_start() + _question_turns()[1])
    await s.ready()
    events = await _turn_answering(s, "ask me", _choose("deny"))
    assert _answers(s) == [{"id": 1, "result": {"answers": {}}}]
    assert _of(events, ApprovalClosed) == [ApprovalClosed("1", "answered")]
    assert events[-1].status == "completed" and _activity(events, "message")[-1].text == "I received no answer."
    await s.close()


async def test_an_answer_to_some_of_the_questions_sends_those(tmp_path: Path) -> None:
    turn = _question_turns()[0]
    asked = _at(turn, _method(QUESTION))
    turn[asked]["msg"]["params"]["questions"].append(
        {"id": "colour", "header": "Colour", "question": "Which colour?", "isOther": False, "isSecret": False,
         "options": [{"label": "Red", "description": ""}, {"label": "Blue", "description": ""}]})
    s = Session(tmp_path, _question_start() + turn)
    await s.ready()
    request = (await _asked(s, "ask me"))[-1]
    assert [q.id for q in request.questions] == ["file_choice", "colour"]
    await s.orch.answer(request.request_id, "allow", answers={"colour": ["Blue"]})
    await s.until(lambda e: isinstance(e, TurnEnded))
    assert _answers(s) == [{"id": 0, "result": {"answers": {"colour": {"answers": ["Blue"]}}}}]
    await s.close()


async def test_codex_resolving_an_open_question_closes_it_as_cancelled(tmp_path: Path) -> None:
    turn = _question_turns()[0]
    reply = _at(turn, lambda m: "method" not in m and "answers" in (m.get("result") or {}))
    s = Session(tmp_path, _question_start() + turn[:reply] + turn[reply + 1:])
    await s.ready()
    events = await _turn_answering(s, "ask me", lambda request: None)
    assert _of(events, ApprovalClosed) == [ApprovalClosed("0", "cancelled")] and events[-1].status == "completed"
    assert _answers(s) == []
    with pytest.raises(OrchestratorError):
        await s.orch.answer("0", "deny")
    await s.close()


async def test_stop_with_a_question_open_closes_it_before_the_turn_ends(tmp_path: Path) -> None:
    turn = _question_turns()[0]
    asked = _at(turn, _method(QUESTION))
    stop = [{"dir": "out", "msg": {"id": 811, "method": "turn/interrupt", "params": {}}},
            {"dir": "in", "msg": {"id": 811, "result": {}}}, _interrupted_end(turn)]
    s = Session(tmp_path, _question_start() + turn[: asked + 1] + stop)
    await s.ready()
    events = await _asked(s, "ask me")
    await s.orch.interrupt()
    events += await s.until(lambda e: isinstance(e, TurnEnded))
    assert [e for e in events if isinstance(e, (ApprovalClosed, TurnEnded))] == [
        ApprovalClosed("0", "cancelled"), TurnEnded("t1", "interrupted", None, events[-1].usage, 0.9)]
    assert s.params("turn/interrupt") == [{"threadId": THREAD, "turnId": CODEX_TURN}]
    assert _answers(s) == []  # Codex resolves the question itself once the turn is stopped
    await s.close()


async def test_close_with_a_question_open_closes_it_before_the_turn_ends(tmp_path: Path) -> None:
    turn = _question_turns()[0]
    s = Session(tmp_path, _question_start() + turn[: _at(turn, _method(QUESTION)) + 1])
    await s.ready()
    await _asked(s, "ask me")
    rest = await s.close()
    assert rest == [ApprovalClosed("0", "cancelled"), TurnEnded("t1", "interrupted"), rest[-1]]


async def test_a_question_with_no_turn_open_is_sent_no_answer_and_not_shown(tmp_path: Path) -> None:
    steps = _steps("stream")
    end = _at(steps, _method("turn/completed"))
    s = Session(tmp_path, steps[: end + 1] + [{"dir": "sleep", "s": 0.2}] + _ask_steps(_captured_questions()) + [MARK])
    await s.ready()
    events = await s.turn(RIVERS)
    after = await s.until(_marked)
    assert _answers(s) == [{"id": 50, "result": {"answers": {}}}] and s.records("mismatch") == []
    assert not _of(events + after, ApprovalRequested) and not _of(after, Activity)
    await s.close()


async def test_a_sub_agents_question_is_sent_no_answer_and_not_shown(tmp_path: Path) -> None:
    steps = _steps("stream")
    end = _at(steps, _method("turn/completed"))
    s = Session(tmp_path, steps[:end] + _ask_steps(_captured_questions(), thread=CHILD) + steps[end:])
    await s.ready()
    events = await s.turn(RIVERS)
    assert _answers(s) == [{"id": 50, "result": {"answers": {}}}] and s.records("mismatch") == []
    assert not _of(events, ApprovalRequested) and events[-1].status == "completed"
    assert any("sub-agents asked a question" in (a.text or "") for a in _activity(events, "notice"))
    await s.close()


async def test_a_question_with_nothing_to_ask_is_sent_no_answer(tmp_path: Path) -> None:
    steps = _steps("stream")
    end = _at(steps, _method("turn/completed"))
    s = Session(tmp_path, steps[:end] + _ask_steps([]) + steps[end:])
    await s.ready()
    events = await s.turn(RIVERS)
    assert _answers(s) == [{"id": 50, "result": {"answers": {}}}] and s.records("mismatch") == []
    assert not _of(events, ApprovalRequested) and events[-1].status == "completed"
    assert any("nothing to answer" in (a.text or "") for a in _activity(events, "notice"))
    await s.close()


async def test_sending_the_answers_with_none_given_sends_no_answer(tmp_path: Path) -> None:
    """The dialog's yes with nothing chosen is the reply Codex was seen to take as no answer."""
    s = Session(tmp_path, _question_start() + _question_turns()[1])
    await s.ready()
    events = await _asked(s, "ask me")
    request = events[-1]
    await s.orch.answer(request.request_id, "allow")
    events += await s.until(lambda e: isinstance(e, TurnEnded))
    assert _answers(s) == [{"id": json.loads(request.request_id), "result": {"answers": {}}}]
    assert events[-1].status == "completed" and s.records("mismatch") == []
    await s.close()


async def test_a_question_that_names_no_thread_is_shown_as_the_sessions_own(tmp_path: Path) -> None:
    turn = _question_turns()[0]
    del turn[_at(turn, _method(QUESTION))]["msg"]["params"]["threadId"]
    s = Session(tmp_path, _question_start() + turn)
    await s.ready()
    events = await _turn_answering(s, "ask me", _choose("deny"))
    request, = _of(events, ApprovalRequested)
    assert request.kind == "question" and request.questions == (FILE_CHOICE,)
    await s.close()


async def test_a_question_while_the_plan_approval_is_open_is_sent_no_answer_and_not_shown(tmp_path: Path) -> None:
    """No Codex turn runs while the plan approval is open, so a question then has no turn to belong to."""
    p = _plan_flow()
    s = Session(tmp_path, p["start"] + p["enter"] + p["A"] + _ask_steps(_captured_questions()) + [MARK])
    _, request = await _plan_open(s)
    after = await s.until(_marked)
    assert after and _marked(after[-1])
    assert _answers(s) == [{"id": 50, "result": {"answers": {}}}] and s.records("mismatch") == []
    assert not _of(after, ApprovalRequested) and not _of(after, ApprovalClosed) and not _of(after, TurnEnded)
    await s.orch.answer(request.request_id, "deny")  # the plan approval is still the open one
    assert (await s.until(lambda e: isinstance(e, TurnEnded)))[-1].status == "completed"
    await s.close()


async def test_a_switch_into_plan_after_a_refused_effort_switch_carries_the_effort_still_in_force(tmp_path: Path) -> None:
    p = _plan_flow()
    s = Session(tmp_path, p["start"] + _refused(p["enter"], "effort refused") + p["enter"])
    await s.ready(effort="xhigh")
    await s.orch.set_effort("low")
    failed = await s.until(lambda e: isinstance(e, (StateChanged, CallFailed)))
    assert _of(failed, CallFailed) and not _of(failed, StateChanged)
    await s.orch.set_mode("plan")
    got = await s.until(lambda e: isinstance(e, (StateChanged, CallFailed)))
    assert got[-1] == StateChanged(mode="plan")
    assert s.params(SETTINGS)[1]["collaborationMode"] == _collaboration("plan", "xhigh")
    await s.close()


# --- A running command's output -------------------------------------------------------------------

OUTPUT_DELTA = "item/commandExecution/outputDelta"


def _output_pieces(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [st["msg"]["params"] for st in steps if isinstance(st.get("msg"), dict)
            and st["msg"].get("method") == OUTPUT_DELTA]


async def test_a_running_commands_output_comes_piece_by_piece_between_its_row_and_its_result(tmp_path: Path) -> None:
    """`loud_output`: a command printing 600 lines and then a few odd ones. Every piece Codex sent is passed on
    as it came, in order, none joined or held back; the result that follows still carries the whole output,
    which the pieces were not (fact 3 of build 7: they are lossy under load)."""
    steps = _steps("loud_output")
    pieces = _output_pieces(steps)
    assert len(pieces) == 582 and {p["itemId"] for p in pieces} == {EXEC}
    s = Session(tmp_path, steps)
    await s.ready()
    events = await s.turn("Run this exact command once and wait for it to finish, then reply done: py -u loud.py")
    assert events[-1].status == "completed" and s.records("mismatch") == []
    mine = [e for e in _activity(events) if e.item_id == EXEC]
    assert [e.kind for e in mine] == ["command"] + ["command_output"] * len(pieces) + ["command_result"]
    assert [e.text for e in mine[1:-1]] == [p["delta"] for p in pieces]
    assert {e.raw_type for e in mine[1:-1]} == {OUTPUT_DELTA}
    assert len(mine[-1].output) == 42577 > len("".join(p["delta"] for p in pieces))
    await s.close()


async def test_an_empty_output_piece_sends_nothing(tmp_path: Path) -> None:
    steps = _steps("command")
    at = _at(steps, _method(OUTPUT_DELTA))
    empty = copy.deepcopy(steps[at])
    empty["msg"]["params"]["delta"] = ""
    s = Session(tmp_path, steps[:at] + [empty] + steps[at:])
    await s.ready()
    events = await s.turn('Run this exact command and tell me what it printed: py -c "print(6*7)"')
    assert [e.text for e in _activity(events, "command_output")] == [steps[at]["msg"]["params"]["delta"]] == ["42\r\n"]
    await s.close()


async def test_output_of_a_command_of_another_thread_is_not_sent(tmp_path: Path) -> None:
    """`child`: one of Codex's own sub-agents runs a command, inside the session's turn, on a thread of its own."""
    steps = _steps("child")
    pieces = _output_pieces(steps)
    assert pieces and THREAD not in {p["threadId"] for p in pieces}
    s = Session(tmp_path, steps)
    await s.ready()
    events = await _turn_answering(s, "go", _choose("allow"))
    assert events[-1].status == "completed"
    assert _activity(events, "command_output") == []
    await s.close()


@pytest.mark.parametrize("how", ["keep planning", "stop"])
async def test_a_sub_agents_request_open_with_the_plan_approval_is_refused_when_the_turn_ends_there(
        tmp_path: Path, how: str) -> None:
    """Keep planning and Stop end the turn outside a line from Codex: the sub-agent's refusal is written then,
    with no further line from Codex to carry it."""
    p = _plan_flow()
    asked = copy.deepcopy(_steps("child")[_at(_steps("child"), _method(COMMAND_APPROVAL))])
    asked["msg"]["id"] = 61
    asked["msg"]["params"]["threadId"] = CHILD
    s = Session(tmp_path, p["start"] + p["enter"] + p["A"] + [asked])
    _, plan = await _plan_open(s)
    child = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    assert child.title.startswith("Sub-agent:") and _answers(s) == []
    if how == "stop":
        await s.orch.interrupt()
    else:
        await s.orch.answer(plan.request_id, "deny")
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert ApprovalClosed(child.request_id, "cancelled") in events
    await until(lambda: bool(_answers(s)), timeout=5)
    assert _answers(s) == [{"id": 61, "result": {"decision": "decline"}}]
    await s.close()

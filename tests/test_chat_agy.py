"""abc's agy route, first part: `AgyOrchestrator` over ACP, played against recordings of agy 1.5.26.

`tests/rpc_standin.py` stands in for `agy acp`: it plays one recording of `tests/fixtures/chat/agy/` (sanitised: the
session id below, tool call ids `call_1` and on, the work folder `C:\\work\\project`), matching what the adapter
writes by kind and method only, and logs its arguments, its environment's names and every line it reads. No test
starts the real agy: `command` always names the stand-in, and `agy_bin` a file that does not exist. The recordings'
start-up always set model `gemini-4-hydrogen` and then a level, so each test starts the session that way. A variant
of a recording is built in memory, and each test says how and why.
"""

from __future__ import annotations

import asyncio
import copy
import json
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from test_chat_app import FakeClock, rows, screen_text, started, wait_until
from test_chat_codex import STANDIN, WAIT, Session, _activity, _next_if_queued, _of, until

from agent_bridge import __version__
from agent_bridge.chat import cli
from agent_bridge.chat.agy import (
    NO_REOPEN,
    SKIPPING,
    AgyOrchestrator,
)
from agent_bridge.chat.app import ChatApp
from agent_bridge.chat.contract import (
    Activity,
    ApprovalClosed,
    ApprovalOption,
    ApprovalRequested,
    Busy,
    CallFailed,
    ImageAttachment,
    Notice,
    Orchestrator,
    OrchestratorError,
    SessionEnded,
    SessionOptions,
    SessionReady,
    StateChanged,
    TurnEnded,
    TurnStarted,
    Unsupported,
    UsageUpdated,
)
from agent_bridge.chat.transcript import AssistantRow, StepRow
from agent_bridge.process_control import is_pid_alive

FIXTURES = Path(__file__).parent / "fixtures" / "chat" / "agy"
SESSION = "00000000-0000-4000-8000-000000000001"
HYDROGEN = "gemini-4-hydrogen"
START = {"model": HYDROGEN, "effort": "low"}
SIZE = 1048576


@pytest.fixture(autouse=True)
def _state_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A state folder of the test's own: the screen keeps its prompt history there, and nothing may reach the
    bridge's real one."""
    state = tmp_path / "state"
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(state))
    return state


def _steps(name: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in (FIXTURES / f"{name}.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()]


def _update(msg: dict[str, Any]) -> dict[str, Any]:
    if msg.get("method") != "session/update":
        return {}
    update = msg.get("params", {}).get("update")
    return update if isinstance(update, dict) else {}


def _at(steps: list[dict[str, Any]], pred: Callable[[dict[str, Any]], bool], start: int = 0) -> int:
    """The index of the first step from `start` whose message matches."""
    return next(i for i in range(start, len(steps)) if isinstance(steps[i].get("msg"), dict) and pred(steps[i]["msg"]))


def _kind(kind: str, status: str | None = None) -> Callable[[dict[str, Any]], bool]:
    return lambda msg: (_update(msg).get("sessionUpdate") == kind
                        and (status is None or _update(msg).get("status") == status))


def _method(name: str) -> Callable[[dict[str, Any]], bool]:
    return lambda msg: msg.get("method") == name


def _prompt_steps(steps: list[dict[str, Any]]) -> list[int]:
    return [i for i, st in enumerate(steps) if st["dir"] == "out" and st["msg"].get("method") == "session/prompt"]


def _reply_to(steps: list[dict[str, Any]], out: int) -> int:
    """The index of the `in` reply to the client request at step `out`."""
    ask = steps[out]["msg"]["id"]
    return _at(steps, lambda m: "method" not in m and m.get("id") == ask, out + 1)


def _prompt_text(steps: list[dict[str, Any]], out: int) -> str:
    return steps[out]["msg"]["params"]["prompt"][0]["text"]


def _clean_env() -> dict[str, str]:
    return {name: value for name, value in os.environ.items() if not name.upper().startswith("AGENT_BRIDGE_")}


class AgySession(Session):
    """`Session` of the Codex route's tests, driving `AgyOrchestrator` through a recording of this folder."""

    def __init__(self, tmp_path: Path, fixture: str | list[dict[str, Any]], **kwargs: Any) -> None:
        steps = _steps(fixture) if isinstance(fixture, str) else fixture
        tmp_path.mkdir(parents=True, exist_ok=True)
        path = tmp_path / "fixture.jsonl"
        path.write_text("".join(json.dumps(s, ensure_ascii=False) + "\n" for s in steps), encoding="utf-8")
        self.tmp_path = tmp_path
        self.log = tmp_path / "standin.log"
        self.wire: list[tuple[str, dict[str, Any]]] = []
        kwargs.setdefault("command", [sys.executable, str(STANDIN), str(path), str(self.log)])
        kwargs.setdefault("agy_bin", str(tmp_path / "missing-agy.exe"))
        kwargs.setdefault("base_env", _clean_env())
        kwargs.setdefault("wire_log", lambda direction, obj: self.wire.append((direction, obj)))
        self.orch = AgyOrchestrator(**kwargs)
        self.events: list[Any] = []
        self._queue: asyncio.Queue[Any] = asyncio.Queue()
        self._pump: asyncio.Task[None] | None = None

    async def ready(self, **options: Any) -> SessionReady:
        for key, value in START.items():
            options.setdefault(key, value)
        return await super().ready(**options)

    async def answering(self, text: str, choose: Callable[[ApprovalRequested], tuple[str, dict[str, Any]]]) -> list[Any]:
        """One turn, each approval answered as `choose` says: the events up to its `TurnEnded`."""
        await self.orch.send(text)
        got: list[Any] = []
        while True:
            part = await self.until(lambda e: isinstance(e, (ApprovalRequested, TurnEnded)))
            got += part
            if not part or not isinstance(part[-1], ApprovalRequested):
                return got
            option, kwargs = choose(part[-1])
            await self.orch.answer(part[-1].request_id, option, **kwargs)

    def options_written(self) -> list[tuple[str, str]]:
        return [(p["configId"], p["value"]) for p in self.params("session/set_config_option")]


def _allow(_: ApprovalRequested) -> tuple[str, dict[str, Any]]:
    return "allow", {}


def _deny(_: ApprovalRequested) -> tuple[str, dict[str, Any]]:
    return "deny", {}


async def _tools(tmp_path: Path) -> tuple[AgySession, list[list[Any]]]:
    """The whole `tools` recording: a command allowed, one refused, a read and an edit, the bridge's `usage` tool
    allowed. The events of each turn."""
    steps = _steps("tools")
    s = AgySession(tmp_path, steps)
    await s.ready()
    turns = []
    for out, choose in zip(_prompt_steps(steps), (_allow, _deny, _allow, _allow)):
        turns.append(await s.answering(_prompt_text(steps, out), choose))
    await s.close()
    assert s.records("mismatch") == []
    return s, turns


# --- start-up -----------------------------------------------------------------------------------------------------


async def test_it_is_an_orchestrator_and_building_it_reads_and_starts_nothing(tmp_path: Path) -> None:
    orch = AgyOrchestrator(agy_bin=str(tmp_path / "missing-agy.exe"))
    assert isinstance(orch, Orchestrator) and orch.name == "agy"
    assert list(tmp_path.iterdir()) == []
    with pytest.raises(OrchestratorError):
        await orch.send("before start")


async def test_start_up_writes_the_handshake_then_the_start_options_and_session_ready_comes_first(
        tmp_path: Path) -> None:
    s = AgySession(tmp_path, "tools")
    await s.start(**START)
    first = await s.until(lambda e: isinstance(e, UsageUpdated))
    assert [type(e) for e in first] == [SessionReady, UsageUpdated], first
    ready = first[0]
    written = s.written()
    assert [m.get("method") for m in written] == ["initialize", "session/new", "session/set_config_option",
                                                   "session/set_config_option"]
    assert all(m.get("jsonrpc") == "2.0" for m in written)
    assert written[0]["params"] == {
        "protocolVersion": 1,
        "clientCapabilities": {"fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False},
        "clientInfo": {"name": "abc", "title": "abc", "version": __version__},
    }
    assert written[1]["params"] == {"cwd": str(tmp_path), "mcpServers": []}
    assert s.options_written() == [("model", HYDROGEN), ("thought_level", "low")]
    assert all(p["sessionId"] == SESSION for p in s.params("session/set_config_option"))
    assert s.records("start")[0]["argv"] == ["acp", "--disable-telemetry"]
    assert (ready.session_id, ready.orchestrator, ready.version) == (SESSION, "agy", "1.5.26")
    assert (ready.model, ready.effort, ready.mode, ready.cwd, ready.name) == (HYDROGEN, "low", "default", str(tmp_path),
                                                                              None)
    assert first[1] == UsageUpdated(context_used=0, context_size=SIZE)
    assert s.records("mismatch") == []
    await s.close()


async def test_the_models_take_their_levels_from_the_flat_ids_and_the_modes_are_agys(tmp_path: Path) -> None:
    """The recorded `availableModels` give Gemini 4 Carbon no xhigh, so it offers three levels."""
    s = AgySession(tmp_path, "tools")
    caps = (await s.ready()).capabilities
    gemini, claude = ("low", "medium", "high", "xhigh"), ("low", "medium", "high")
    assert [(m.id, m.label, m.efforts, m.default_effort) for m in caps.models] == [
        ("gemini-4-neon", "Gemini 4 Neon", gemini, None),
        ("gemini-4-carbon", "Gemini 4 Carbon", claude, None),
        ("gemini-4-hydrogen", "Gemini 4 Hydrogen", gemini, None),
        ("gemini-pro-orchestrator-neon", "Orchestrator (Neon)", (), None),
        ("gemini-pro-orchestrator", "Orchestrator (Carbon)", (), None),
        ("gemini-pro-orchestrator-argon", "Orchestrator (Argon)", (), None),
        ("claude-opus-5-5", "Claude Opus 5.5", claude, None),
        ("claude-sonnet-5-5", "Claude Sonnet 5.5", claude, None),
    ]
    assert caps.efforts == ()
    assert [(m.id, m.label) for m in caps.modes] == [("default", "Default"), ("accept-edits", "Accept edits"),
                                                     ("auto", "Auto"), ("plan", "Plan")]
    assert caps.modes[3].description == "Plan carefully before executing a task." and caps.plan_mode_id == "plan"
    assert caps.switch_model and caps.switch_effort and caps.switch_mode and caps.steer and caps.context_meter
    assert caps.interrupt
    assert not (caps.images or caps.resume or caps.slash_passthrough or caps.run_command or caps.sessions
                or caps.background_tasks or caps.stop_task)
    await s.close()


async def test_agy_args_and_extra_args_follow_the_route_flags_and_the_env_drops_the_bridge_markers(
        tmp_path: Path) -> None:
    base = _clean_env()
    base.update({"AGENT_BRIDGE_PARENT_JOB": "job-1", "AGENT_BRIDGE_PARENT_OWNER": "owner", "CHAT_TEST_KEEP": "kept"})
    s = AgySession(tmp_path, "tools", base_env=base, agy_args=["--gemini-dir", str(tmp_path / "gemini")])
    await s.ready(extra_args=("--extra-flag",), env={"CHAT_TEST_EXTRA": "added"})
    await s.close()
    start = s.records("start")[0]
    assert start["argv"] == ["acp", "--disable-telemetry", "--gemini-dir", str(tmp_path / "gemini"), "--extra-flag"]
    names = {n.upper() for n in start["env_names"]}
    assert names == {k.upper() for k in base} - {"AGENT_BRIDGE_PARENT_JOB", "AGENT_BRIDGE_PARENT_OWNER"} | {
        "CHAT_TEST_EXTRA"}


async def test_skip_permissions_passes_agys_flag_says_so_once_and_a_command_runs_unasked(tmp_path: Path) -> None:
    steps = _steps("skip_permissions")
    s = AgySession(tmp_path, steps, agy_args=["--gemini-dir", "g"])
    ready = await s.ready(skip_permissions=True)
    assert s.records("start")[0]["argv"] == ["acp", "--disable-telemetry", "--dangerously-skip-permissions",
                                             "--gemini-dir", "g"]
    assert ready.mode == "default"  # agy reports default whatever the flag
    events = await s.turn(_prompt_text(steps, _prompt_steps(steps)[0]))
    assert _of(s.events, Notice) == [Notice(SKIPPING)]
    assert SKIPPING == "agy runs every tool without asking (--dangerously-skip-permissions)."
    after_ready = s.events[s.events.index(ready) + 1:]
    assert isinstance(next(e for e in after_ready if not isinstance(e, UsageUpdated)), Notice)
    assert not _of(events, ApprovalRequested)
    assert [e.kind for e in _activity(events) if e.kind in ("command", "command_result")] == ["command",
                                                                                            "command_result"]
    assert _activity(events, "command_result")[0].output.startswith("skip-8812")
    assert events[-1].status == "completed"
    await s.close()
    assert s.records("mismatch") == []


async def test_a_flat_model_id_at_start_is_its_base_model_and_its_level(tmp_path: Path) -> None:
    s = AgySession(tmp_path, "tools")
    ready = await s.ready(model="gemini-4-hydrogen-low", effort=None)
    assert s.options_written() == [("model", HYDROGEN), ("thought_level", "low")]
    assert (ready.model, ready.effort) == (HYDROGEN, "low")
    await s.close()


async def test_start_values_agy_does_not_offer_are_not_written_and_each_is_one_call_failed(tmp_path: Path) -> None:
    """`tools` without the start's two switches (steps 4 to 8): abc writes neither."""
    steps = _steps("tools")
    assert [st["msg"].get("method") for st in steps[4:7:2]] == ["session/set_config_option"] * 2
    s = AgySession(tmp_path, steps[:4] + steps[9:])
    await s.start(model="gemini-5-nowhere", effort="ultra", mode="yolo")
    got = await s.until(lambda e: isinstance(e, CallFailed) and e.call == "set_mode")
    ready = got[0]
    assert isinstance(ready, SessionReady) and (ready.model, ready.effort, ready.mode) == ("gemini-4-neon", "high",
                                                                                           "default")
    assert [(e.call, e.message) for e in got[1:]] == [
        ("set_model", "agy offers no model gemini-5-nowhere."),
        ("set_effort", "Gemini 4 Neon offers no thinking level ultra."),
        ("set_mode", "agy has no mode yolo."),
    ]
    assert [m.get("method") for m in s.written()] == ["initialize", "session/new"]
    await s.close()
    assert s.records("mismatch") == []


async def test_a_start_value_agy_refuses_is_left_as_agy_has_it_and_the_start_goes_on(tmp_path: Path) -> None:
    """`tools` with the reply to the level (step 8) swapped for an error."""
    steps = _steps("tools")
    assert steps[6]["msg"]["params"]["configId"] == "thought_level" and steps[8]["msg"]["id"] == 4
    steps[8]["msg"] = {"jsonrpc": "2.0", "id": 4, "error": {"code": -32602, "message": "no such level today"}}
    s = AgySession(tmp_path, steps)
    await s.start(**START)
    got = await s.until(lambda e: isinstance(e, CallFailed))
    assert isinstance(got[0], SessionReady) and (got[0].model, got[0].effort) == (HYDROGEN, "high")
    assert got[-1].call == "set_effort" and "no such level today" in got[-1].message
    await s.close()


async def test_usage_and_a_name_that_come_before_session_ready_are_applied_and_sent_after_it(tmp_path: Path) -> None:
    """`tools` with a usage reading and a title copied in before the reply to the level (step 8)."""
    steps = _steps("tools")
    usage = copy.deepcopy(steps[_at(steps, _kind("usage_update"))])
    usage["msg"]["params"]["update"].update(used=5, size=99)
    title = copy.deepcopy(steps[_at(steps, _kind("session_info_update"))])
    s = AgySession(tmp_path, steps[:8] + [usage, title] + steps[8:])
    await s.start(**START)
    got = await s.until(lambda e: isinstance(e, UsageUpdated))
    assert [type(e) for e in got] == [SessionReady, UsageUpdated]
    assert got[0].name == "Run Shell Command Hello-5531" and got[1] == UsageUpdated(context_used=5, context_size=99)
    await s.close()


@pytest.mark.parametrize("option", [{"resume": SESSION}, {"continue_last": True}])
async def test_resume_and_continue_end_the_start_before_agy_is_started(tmp_path: Path, option: dict[str, Any]) -> None:
    s = AgySession(tmp_path, "tools")
    await s.start(**option)
    got = await s.until(lambda e: isinstance(e, SessionEnded))
    assert got == [SessionEnded("failed_to_start", None, NO_REOPEN)]
    assert NO_REOPEN == "abc cannot reopen an agy session yet: --resume and --continue come in a later part."
    assert not s.log.exists()
    await s.orch.close()


async def test_a_missing_agy_is_a_failed_start(tmp_path: Path) -> None:
    missing = str(tmp_path / "no-such-agy.exe")
    s = AgySession(tmp_path, "tools", command=None, agy_bin=missing)
    await s.start()
    got = await s.until(lambda e: isinstance(e, SessionEnded))
    assert len(got) == 1 and got[0].reason == "failed_to_start" and missing in (got[0].error or "")
    await s.orch.close()


async def test_another_protocol_version_is_a_failed_start_and_leaves_no_process(tmp_path: Path) -> None:
    steps = _steps("tools")
    steps[1]["msg"]["result"]["protocolVersion"] = 2
    s = AgySession(tmp_path, steps)
    await s.start(**START)
    got = await s.until(lambda e: isinstance(e, SessionEnded))
    assert got == [SessionEnded("failed_to_start", None,
                                "agy speaks version 2 of the Agent Client Protocol; abc speaks version 1.")]
    assert [m.get("method") for m in s.written()] == ["initialize"]
    pid = s.records("start")[0]["pid"]
    await until(lambda: not is_pid_alive(pid))
    await s.orch.close()


async def test_a_refused_session_new_is_a_failed_start_with_agys_message(tmp_path: Path) -> None:
    steps = _steps("tools")[:4]
    steps[3]["msg"] = {"jsonrpc": "2.0", "id": 2, "error": {"code": -32603, "message": "not logged in"}}
    s = AgySession(tmp_path, steps)
    await s.start(**START)
    got = await s.until(lambda e: isinstance(e, SessionEnded))
    assert got == [SessionEnded("failed_to_start", None, "agy could not start a session: not logged in")]
    pid = s.records("start")[0]["pid"]
    await until(lambda: not is_pid_alive(pid))
    await s.orch.close()


async def test_agy_exiting_during_start_up_is_a_failed_start_with_its_code_and_stderr(tmp_path: Path) -> None:
    steps = _steps("tools")[:2] + [{"dir": "stderr", "line": "no credentials"}, {"dir": "exit", "code": 3}]
    s = AgySession(tmp_path, steps)
    await s.start(**START)
    got = await s.until(lambda e: isinstance(e, SessionEnded))
    assert len(got) == 1 and (got[0].reason, got[0].exit_code) == ("failed_to_start", 3)
    assert (got[0].error or "").startswith("agy exited with code 3") and "no credentials" in got[0].error
    await s.orch.close()


# --- turns --------------------------------------------------------------------------------------------------------


async def test_turn_started_is_queued_before_send_returns_and_the_prompt_is_the_text(tmp_path: Path) -> None:
    """`tools` up to the end of its first turn, with its approval cut (steps 18 to 21: the pending update, the
    request, abc's answer and the update after it), so the turn runs with no answer."""
    steps = _steps("tools")
    end = _reply_to(steps, _prompt_steps(steps)[0])
    s = AgySession(tmp_path, steps[:18] + steps[22:end + 1])
    gen = s.orch.events()
    await s.orch.start(SessionOptions(cwd=str(tmp_path), **START))
    assert isinstance(await asyncio.wait_for(gen.__anext__(), WAIT), SessionReady)
    await s.orch.send("say it")
    assert _next_if_queued(gen) == TurnStarted("t1", "user")
    rest: list[Any] = []
    while not rest or not isinstance(rest[-1], TurnEnded):
        rest.append(await asyncio.wait_for(gen.__anext__(), WAIT))
    assert s.params("session/prompt") == [{"sessionId": SESSION, "prompt": [{"type": "text", "text": "say it"}]}]
    assert rest[-1].turn_id == "t1" and rest[-1].status == "completed"
    await s.orch.close()


async def test_text_is_pieces_with_one_item_id_then_the_whole_text_and_usage_is_the_replys_counts(
        tmp_path: Path) -> None:
    _, turns = await _tools(tmp_path)
    edit_turn = turns[2]
    pieces, whole = _activity(edit_turn, "message_delta"), _activity(edit_turn, "message")
    assert len(pieces) == 4 and len(whole) == 1 and len({p.item_id for p in pieces} | {whole[0].item_id}) == 1
    assert whole[0].text == "".join(p.text for p in pieces) == (
        "Added `edited 4410` as the second line in [notes.txt](file:///C:/work/project/notes.txt).")
    assert edit_turn[-1] == TurnEnded("t3", "completed", None, {
        "inputTokens": 6742, "outputTokens": 303, "cachedReadTokens": 27291, "cachedWriteTokens": 0,
        "thoughtTokens": 100, "totalTokens": 34336})
    item_ids = [m.item_id for t in turns for m in _activity(t, "message")]
    assert len(item_ids) == len(set(item_ids)) == 3  # each text has an id of its own; the refusal's turn has none
    usage = [e for t in turns for e in t if isinstance(e, UsageUpdated)]
    assert usage[0] == UsageUpdated(context_used=0, context_size=SIZE)  # read before the first turn opened
    assert usage[1] == UsageUpdated(context_used=10775, context_size=SIZE)


async def test_agys_title_names_the_session_with_session_ready_again(tmp_path: Path) -> None:
    _, turns = await _tools(tmp_path)
    again = _of(turns[0], SessionReady)
    assert len(again) == 1 and again[0].name == "Run Shell Command Hello-5531"
    assert (again[0].model, again[0].effort, again[0].mode, again[0].session_id) == (HYDROGEN, "low", "default",
                                                                                      SESSION)
    assert not any(_of(t, SessionReady) for t in turns[1:])


async def test_a_command_approval_offers_agys_options_and_abcs_stop_and_yes_selects_allow(tmp_path: Path) -> None:
    s, turns = await _tools(tmp_path)
    first = turns[0]
    request = _of(first, ApprovalRequested)[0]
    assert (request.kind, request.title, request.detail, request.tool) == ("command", "Run this command?",
                                                                            "echo hello-5531", "run_command")
    assert request.input == {"CommandLine": "echo hello-5531", "WaitMsBeforeAsync": 5000,
                             "toolSummary": "Echo hello-5531"}
    assert request.options == (ApprovalOption("allow", "Yes", "allow_once"), ApprovalOption("deny", "No", "deny"),
                               ApprovalOption("stop", "No, and stop the turn", "other"))
    assert (request.item_id, request.can_add_message, request.can_edit_input) == ("call_1", True, False)
    assert _of(first, ApprovalClosed) == [ApprovalClosed(request.request_id, "answered")]
    answers = [m for m in s.written() if "method" not in m]
    assert answers[0] == {"jsonrpc": "2.0", "id": "1",
                          "result": {"outcome": {"outcome": "selected", "optionId": "allow"}}}
    command, result = _activity(first, "command")[0], _activity(first, "command_result")[0]
    assert (command.text, command.tool, command.input, command.item_id) == ("echo hello-5531", "run_command",
                                                                            request.input, "call_1")
    assert (result.output, result.exit_code, result.status, result.item_id) == ("hello-5531\r\n", 0, "completed",
                                                                                "call_1")
    assert first.index(request) < first.index(next(e for e in first if isinstance(e, ApprovalClosed)))


async def test_a_refused_command_shows_agys_denial_as_its_output(tmp_path: Path) -> None:
    s, turns = await _tools(tmp_path)
    answers = [m for m in s.written() if "method" not in m]
    assert answers[1]["result"] == {"outcome": {"outcome": "selected", "optionId": "deny"}}
    result = _activity(turns[1], "command_result")[0]
    assert result.status == "failed" and result.exit_code is None
    assert result.output.startswith('permission check failed for unsandboxed "echo second-7720": user denied')


async def test_a_read_and_an_edit_are_a_tool_call_and_a_file_edit_with_a_unified_diff(tmp_path: Path) -> None:
    _, turns = await _tools(tmp_path)
    steps = [e for e in _activity(turns[2]) if e.kind in ("tool_call", "tool_result", "file_edit")]
    assert [(e.kind, e.tool, e.item_id) for e in steps] == [
        ("tool_call", "read_file", "call_3"), ("tool_result", "read_file", "call_3"),
        ("tool_call", "edit_file", "call_4"), ("file_edit", "edit_file", "call_4")]
    assert steps[0].input == {"Path": "C:\\work\\project\\notes.txt"}
    assert steps[1].output == "Showing lines 1-1 of 1\n1: first line\r"
    edit = steps[3]
    assert edit.path == "C:/work/project/notes.txt" and edit.status == "completed"
    assert edit.text == "\n".join(["--- C:/work/project/notes.txt", "+++ C:/work/project/notes.txt", "@@ -1 +1,2 @@",
                                   " first line", "+edited 4410"])


async def test_an_mcp_tool_is_asked_as_mcp_and_shown_as_server_dot_tool(tmp_path: Path) -> None:
    _, turns = await _tools(tmp_path)
    last = turns[3]
    request = _of(last, ApprovalRequested)[0]
    assert (request.kind, request.title, request.tool, request.input, request.detail) == (
        "mcp", "Allow the agent-bridge MCP server to run tool 'usage'?", "agent-bridge.usage", {}, "{}")
    call, result = _activity(last, "tool_call")[0], _activity(last, "tool_result")[0]
    assert (call.tool, call.input, call.item_id) == ("agent-bridge.usage", {}, "call_5")
    assert result.tool == "agent-bridge.usage" and json.loads(result.output)["totals"]["runs"] == 0
    assert _activity(last, "message")[0].text == "done"


async def test_a_new_file_is_a_diff_against_nothing(tmp_path: Path) -> None:
    steps = _steps("new_file")
    s = AgySession(tmp_path, steps)
    await s.ready()
    events = await s.turn(_prompt_text(steps, _prompt_steps(steps)[0]))
    call, edit = _activity(events, "tool_call")[0], _activity(events, "file_edit")[0]
    assert (call.tool, call.item_id) == ("write_file", "call_1")
    assert (edit.path, edit.item_id) == ("C:/work/elsewhere/outside.txt", "call_1")
    assert edit.text == "\n".join(["--- /dev/null", "+++ C:/work/elsewhere/outside.txt", "@@ -0,0 +1 @@",
                                   "+outside 5012"])
    assert not _of(events, ApprovalRequested) and events[-1].status == "completed"
    await s.close()
    assert s.records("mismatch") == []


async def test_a_long_commands_output_is_what_follows_command_output(tmp_path: Path) -> None:
    """`switch_during_turn` with the level switch it recorded during the turn cut (steps 16 to 18)."""
    steps = _steps("switch_during_turn")
    assert steps[16]["msg"]["method"] == "session/set_config_option"
    s = AgySession(tmp_path, steps[:16] + steps[19:])
    await s.ready()
    events = await s.answering(_prompt_text(steps, _prompt_steps(steps)[0]), _allow)
    result = _activity(events, "command_result")[0]
    assert result.exit_code == 0
    assert result.output.startswith("\r\nPinging 127.0.0.1 with 32 bytes of data:")
    assert "Duration" not in result.output and "Command exited" not in result.output
    await s.close()
    assert s.records("mismatch") == []


async def test_an_error_reply_to_the_prompt_fails_the_turn_with_agys_message(tmp_path: Path) -> None:
    s = AgySession(tmp_path, "prompt_error")
    await s.ready()
    events = await s.turn("hi")
    assert events[-1] == TurnEnded("t1", "failed", "Session not found: no-such-session", None)
    await s.close()


async def test_another_stop_reason_completes_the_turn_with_a_notice_naming_it(tmp_path: Path) -> None:
    """`skip_permissions` with its prompt's reply saying `max_tokens`."""
    steps = _steps("skip_permissions")
    end = _reply_to(steps, _prompt_steps(steps)[0])
    steps[end]["msg"]["result"]["stopReason"] = "max_tokens"
    s = AgySession(tmp_path, steps)
    await s.ready()
    events = await s.turn("go")
    assert [e.text for e in _activity(events, "notice")] == ["agy ended the turn: max_tokens."]
    assert events[-1].status == "completed"
    assert _activity(events)[-1].kind == "notice" and _activity(events)[-2].kind == "message"
    await s.close()


async def test_a_permission_request_with_no_turn_open_is_answered_cancelled_at_once(tmp_path: Path) -> None:
    """`tools` up to the end of its first turn, then a copy of its first request coming with no turn open, and the
    answer abc gives to it."""
    steps = _steps("tools")
    end = _reply_to(steps, _prompt_steps(steps)[0])
    late = copy.deepcopy(steps[_at(steps, _method("session/request_permission"))])
    late["msg"]["id"] = "9"
    answer = {"dir": "out", "msg": {"jsonrpc": "2.0", "id": "9", "result": {"outcome": {"outcome": "cancelled"}}}}
    s = AgySession(tmp_path, steps[:end + 1] + [{"dir": "sleep", "s": 0.3}, late, answer])
    await s.ready()
    await s.answering("go", _allow)
    await until(lambda: any(m.get("id") == "9" for m in s.written()))
    assert [m for m in s.written() if m.get("id") == "9"] == [answer["msg"]]
    assert not await s.until(lambda e: True, timeout=0.3)
    await s.close()
    assert s.records("mismatch") == []


async def test_updates_with_no_turn_open_change_usage_and_name_and_show_nothing_else(tmp_path: Path) -> None:
    """`tools` up to the end of its first turn, then copies of a text piece, a tool step, a usage reading and a
    title with no turn open."""
    steps = _steps("tools")
    end = _reply_to(steps, _prompt_steps(steps)[0])
    late = [copy.deepcopy(steps[_at(steps, _kind(kind))]) for kind in
            ("agent_message_chunk", "tool_call", "usage_update", "session_info_update")]
    late[2]["msg"]["params"]["update"]["used"] = 777
    late[3]["msg"]["params"]["update"]["title"] = "Renamed Later"
    s = AgySession(tmp_path, steps[:end + 1] + late)
    await s.ready()
    await s.answering("go", _allow)
    got = await s.until(lambda e: isinstance(e, SessionReady))
    assert [type(e) for e in got] == [UsageUpdated, SessionReady]
    assert got[0].context_used == 777 and got[1].name == "Renamed Later"
    assert not await s.until(lambda e: True, timeout=0.3)
    await s.close()


# --- Stop, close and exit -----------------------------------------------------------------------------------------


async def test_stop_while_a_command_runs_cancels_and_the_turn_ends_interrupted(tmp_path: Path) -> None:
    steps = _steps("stop_command")
    s = AgySession(tmp_path, steps)
    await s.ready()
    await s.orch.send(_prompt_text(steps, _prompt_steps(steps)[0]))
    got = await s.until(lambda e: isinstance(e, ApprovalRequested))
    await s.orch.answer(got[-1].request_id, "allow")
    await until(lambda: any(m.get("id") == "1" for m in s.written()))
    await s.orch.interrupt()
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert s.params("session/cancel") == [{"sessionId": SESSION}]
    result = _activity(events, "command_result")[0]
    assert (result.status, result.exit_code) == ("failed", -1)
    assert result.output.startswith("\r\nPinging 127.0.0.1") and "terminated" not in result.output
    assert events[-1].status == "interrupted" and events[-1].usage["totalTokens"] == 10902
    await s.orch.interrupt()  # nothing more is written
    await s.close()
    assert s.params("session/cancel") == [{"sessionId": SESSION}] and s.records("mismatch") == []


async def test_stop_with_an_approval_open_cancels_then_answers_it_cancelled(tmp_path: Path) -> None:
    steps = _steps("stop_approval")
    s = AgySession(tmp_path, steps)
    await s.ready(effort="medium")
    await s.orch.send(_prompt_text(steps, _prompt_steps(steps)[0]))
    got = await s.until(lambda e: isinstance(e, ApprovalRequested))
    request = got[-1]
    await s.orch.interrupt()
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    after = [m for m in s.written() if m.get("method") == "session/cancel" or m.get("id") == "2"]
    assert after == [{"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": SESSION}},
                     {"jsonrpc": "2.0", "id": "2", "result": {"outcome": {"outcome": "cancelled"}}}]
    assert _of(events, ApprovalClosed) == [ApprovalClosed(request.request_id, "cancelled")]
    assert events.index(_of(events, ApprovalClosed)[0]) < len(events) - 1
    assert events[-1].status == "interrupted"
    with pytest.raises(OrchestratorError):
        await s.orch.answer(request.request_id, "allow")
    await s.close()
    assert s.records("mismatch") == []


async def test_no_and_stop_the_turn_closes_the_approval_as_answered_and_stops_as_stop_does(tmp_path: Path) -> None:
    steps = _steps("stop_approval")
    s = AgySession(tmp_path, steps)
    await s.ready(effort="medium")
    events = await s.answering(_prompt_text(steps, _prompt_steps(steps)[0]), lambda r: ("stop", {}))
    request = _of(events, ApprovalRequested)[0]
    assert _of(events, ApprovalClosed) == [ApprovalClosed(request.request_id, "answered")]
    after = [m for m in s.written() if m.get("method") == "session/cancel" or m.get("id") == "2"]
    assert [m.get("method", m.get("result")) for m in after] == ["session/cancel", {"outcome": {"outcome": "cancelled"}}]
    assert events[-1].status == "interrupted"
    await s.close()
    assert s.records("mismatch") == []


async def test_interrupt_between_turns_does_nothing(tmp_path: Path) -> None:
    s = AgySession(tmp_path, "tools")
    await s.ready()
    await s.orch.interrupt()
    assert all(isinstance(e, UsageUpdated) for e in await s.until(lambda e: False, timeout=0.3))
    await s.close()
    assert s.params("session/cancel") == []


async def test_close_during_a_turn_cancels_ends_the_turn_and_leaves_no_process(tmp_path: Path) -> None:
    """`tools` cut after its first approval request, then a grandchild and a stand-in that stops reading."""
    steps = _steps("tools")
    asked = _at(steps, _method("session/request_permission"))
    s = AgySession(tmp_path, steps[:asked + 1] + [{"dir": "child"}, {"dir": "hang"}], close_grace_seconds=0.5)
    await s.ready()
    await s.orch.send("go")
    got = await s.until(lambda e: isinstance(e, ApprovalRequested))
    await until(lambda: bool(s.records("hang")))
    child, leader = s.records("child")[0]["pid"], s.records("start")[0]["pid"]
    assert is_pid_alive(child) and is_pid_alive(leader)
    rest = await s.close()
    assert [type(e) for e in rest] == [ApprovalClosed, TurnEnded, SessionEnded]
    assert rest[0] == ApprovalClosed(got[-1].request_id, "cancelled")
    assert rest[1] == TurnEnded("t1", "interrupted") and rest[2].reason == "closed"
    assert ("out", {"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": SESSION}}) in s.wire
    await until(lambda: not is_pid_alive(leader) and not is_pid_alive(child))
    await s.orch.close()
    with pytest.raises(OrchestratorError):
        await s.orch.send("after close")


async def test_agy_dying_mid_turn_fails_the_turn_then_crashes_the_session(tmp_path: Path) -> None:
    steps = _steps("tools")
    title = _at(steps, _kind("session_info_update"))
    s = AgySession(tmp_path, steps[:title + 1] + [{"dir": "stderr", "line": "panic"}, {"dir": "exit", "code": 3}])
    await s.ready()
    await s.orch.send("go")
    events = await s.until(lambda e: isinstance(e, SessionEnded))
    end, ended = events[-2], events[-1]
    assert isinstance(end, TurnEnded) and end.status == "failed" and "code 3" in (end.error or "")
    assert (ended.reason, ended.exit_code) == ("crashed", 3) and "panic" in (ended.error or "")
    await s.orch.close()


async def test_agy_exiting_between_turns_with_code_0_ends_the_session_as_exited(tmp_path: Path) -> None:
    steps = _steps("skip_permissions")
    end = _reply_to(steps, _prompt_steps(steps)[0])
    s = AgySession(tmp_path, steps[:end + 1] + [{"dir": "sleep", "s": 0.3}, {"dir": "exit", "code": 0}])
    await s.ready(skip_permissions=True)
    await s.turn("go")
    events = await s.until(lambda e: isinstance(e, SessionEnded))
    assert (events[-1].reason, events[-1].exit_code) == ("exited", 0)
    assert not _of(events, TurnEnded)
    await s.orch.close()


# --- switches -----------------------------------------------------------------------------------------------------


def _state(e: Any) -> tuple[Any, ...]:
    if isinstance(e, StateChanged):
        return ("state", e.model, e.effort, e.mode)
    if isinstance(e, SessionReady):
        return ("ready", e.model, e.effort, e.mode)
    return ("failed", e.call, e.message)


async def _switch(s: AgySession, call: Any) -> Any:
    await call
    got = await s.until(lambda e: isinstance(e, (StateChanged, SessionReady, CallFailed)))
    return got[-1]


async def test_switches_follow_the_replies_and_never_agys_late_pushes(tmp_path: Path) -> None:
    """`switches` without steps 28 and 29: abc raises for a level on an Orchestrator and writes nothing, and the
    stand-in matches by method only, so the recorded refusal left in would answer the next switch."""
    steps = _steps("switches")
    assert steps[28]["msg"]["params"]["configId"] == "thought_level" and "error" in steps[29]["msg"]
    s = AgySession(tmp_path, steps[:28] + steps[30:])
    await s.ready()
    o = s.orch
    seen = [await _switch(s, o.set_effort("xhigh")), await _switch(s, o.set_model("claude-opus-5-5")),
            await _switch(s, o.set_model("gemini-pro-orchestrator"))]
    with pytest.raises(OrchestratorError, match="Orchestrator \\(Carbon\\) has no thinking levels"):
        await o.set_effort("low")
    seen += [await _switch(s, o.set_model(HYDROGEN)), await _switch(s, o.set_effort("xhigh")),
             await _switch(s, o.set_model("claude-sonnet-5-5")), await _switch(s, o.set_model(HYDROGEN)),
             await _switch(s, o.set_effort("low"))]
    assert [_state(e) for e in seen] == [
        ("state", None, "xhigh", None),
        ("state", "claude-opus-5-5", "high", None),  # agy picked the level itself
        ("ready", "gemini-pro-orchestrator", None, "default"),  # no level: StateChanged cannot say so
        ("state", HYDROGEN, "medium", None),
        ("state", None, "xhigh", None),
        ("state", "claude-sonnet-5-5", "high", None),
        ("state", HYDROGEN, None, None),  # back at high, as before
        ("state", None, "low", None),
    ]
    assert len(_of(s.events, StateChanged)) + len(_of(s.events, SessionReady)) == 9  # nothing from the pushes
    assert s.options_written()[2:] == [
        ("thought_level", "xhigh"), ("model", "claude-opus-5-5"), ("model", "gemini-pro-orchestrator"),
        ("model", HYDROGEN), ("thought_level", "xhigh"), ("model", "claude-sonnet-5-5"), ("model", HYDROGEN),
        ("thought_level", "low")]
    await s.close()
    assert s.records("mismatch") == []


async def test_a_switch_agy_refuses_is_one_call_failed_and_changes_nothing(tmp_path: Path) -> None:
    """`switches` without steps 23 to 27, so that the recorded -32602 (steps 28 and 29) answers `set_effort("low")`
    written on Claude Opus, which abc rightly believes offered: agy's refusal path, whatever its words."""
    steps = _steps("switches")
    assert steps[23]["msg"]["params"]["value"] == "gemini-pro-orchestrator"
    s = AgySession(tmp_path, steps[:23] + steps[28:30])
    await s.ready()
    await _switch(s, s.orch.set_effort("xhigh"))
    await _switch(s, s.orch.set_model("claude-opus-5-5"))
    failed = await _switch(s, s.orch.set_effort("low"))
    assert failed == CallFailed("set_effort", 'agy refused the thinking level: Thinking level "low" is not offered '
                                              'for model "Orchestrator (Carbon)"')
    assert not await s.until(lambda e: True, timeout=0.3)
    await s.close()
    assert s.records("mismatch") == []


async def test_values_abc_can_tell_are_not_offered_raise_and_write_nothing(tmp_path: Path) -> None:
    s = AgySession(tmp_path, "tools")
    await s.ready()
    with pytest.raises(OrchestratorError, match="agy offers no model gemini-9"):
        await s.orch.set_model("gemini-9")
    with pytest.raises(OrchestratorError, match="Claude Opus 5.5 offers no thinking level xhigh"):
        await s.orch.set_model("claude-opus-5-5", "xhigh")
    with pytest.raises(OrchestratorError, match="agy offers no model claude-sonnet-5-5-xhigh"):
        await s.orch.set_model("claude-sonnet-5-5-xhigh")  # not one of agy's flat ids
    with pytest.raises(OrchestratorError, match="Gemini 4 Hydrogen offers no thinking level max"):
        await s.orch.set_effort("max")
    with pytest.raises(OrchestratorError, match="agy has no mode bypass"):
        await s.orch.set_mode("bypass")
    await s.close()
    assert s.options_written() == [("model", HYDROGEN), ("thought_level", "low")]
    assert s.params("session/set_mode") == []


async def test_set_model_with_an_effort_writes_the_effort_once_the_model_is_answered(tmp_path: Path) -> None:
    """`switches`' start, then only its switch to Hydrogen (back at medium) and the level xhigh (steps 30 to 36)."""
    steps = _steps("switches")
    assert steps[30]["msg"]["params"]["value"] == HYDROGEN and steps[34]["msg"]["params"]["value"] == "xhigh"
    s = AgySession(tmp_path, steps[:9] + steps[30:37])
    await s.ready()
    first = await _switch(s, s.orch.set_model(HYDROGEN, "xhigh"))
    second = await s.until(lambda e: isinstance(e, StateChanged))
    assert (first, second[-1]) == (StateChanged(effort="medium"), StateChanged(effort="xhigh"))
    def written_at(config_id: str) -> int:
        return max(i for i, (way, m) in enumerate(s.wire) if way == "out" and m.get("method") ==
                   "session/set_config_option" and m["params"]["configId"] == config_id)

    model_out, level_out = written_at("model"), written_at("thought_level")
    model_in = next(i for i, (way, m) in enumerate(s.wire) if way == "in" and m.get("id") == s.wire[model_out][1]["id"])
    assert model_out < model_in < level_out  # the level was written only once the model's reply was in
    await s.close()
    assert s.records("mismatch") == []


async def test_plan_is_a_mode_switch_and_a_plan_turn_is_shown_as_any_turn(tmp_path: Path) -> None:
    steps = _steps("plan")
    s = AgySession(tmp_path, steps)
    await s.ready()
    changed = await _switch(s, s.orch.set_mode("plan"))
    assert changed == StateChanged(mode="plan")
    assert s.params("session/set_mode") == [{"sessionId": SESSION, "modeId": "plan"}]
    prompts = _prompt_steps(steps)
    planning = await s.turn(_prompt_text(steps, prompts[0]))
    thinking = _activity(planning, "thinking")
    assert len(thinking) == 1 and thinking[0].text.startswith("Target file contains existing text.")
    assert [p.item_id for p in _activity(planning, "thinking_delta")] == [thinking[0].item_id]
    plan = _activity(planning, "file_edit")[0]
    assert plan.path.endswith("brain/00000000-0000-4000-8000-000000000001/implementation_plan.md")
    assert plan.path.startswith("C:/home/.gemini/") and plan.text.startswith("--- /dev/null")
    assert "reply to approve" in _activity(planning, "message")[0].text
    assert not _of(planning, ApprovalRequested) and planning[-1].status == "completed"
    carried = await s.turn(_prompt_text(steps, prompts[1]))
    edits = [e.path for e in _activity(carried, "file_edit")]
    assert edits[0] == "C:/work/project/notes.txt" and edits[1].endswith("walkthrough.md")
    assert carried[-1].status == "completed"
    assert not _of(planning + carried, StateChanged)  # agy's mode echo changes nothing
    await s.close()
    assert s.records("mismatch") == []


async def test_a_switch_during_a_turn_is_answered_at_once_and_the_turn_goes_on(tmp_path: Path) -> None:
    steps = _steps("switch_during_turn")
    s = AgySession(tmp_path, steps)
    await s.ready()
    await s.orch.send(_prompt_text(steps, _prompt_steps(steps)[0]))
    got = await s.until(lambda e: isinstance(e, ApprovalRequested))
    await s.orch.answer(got[-1].request_id, "allow")
    await s.orch.set_effort("medium")
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    changed = _of(events, StateChanged)
    assert changed == [StateChanged(effort="medium")]
    result_at = next(i for i, e in enumerate(events) if isinstance(e, Activity) and e.event.kind == "command_result")
    assert events.index(changed[0]) < result_at  # while the command still ran
    assert events[-1].status == "completed" and _activity(events, "message")[-1].text.endswith("pinged")
    await s.close()
    assert s.records("mismatch") == []


# --- the rest of the surface --------------------------------------------------------------------------------------


async def test_send_while_a_turn_runs_is_busy_and_before_the_session_is_ready_an_error(tmp_path: Path) -> None:
    steps = _steps("stop_command")
    s = AgySession(tmp_path, steps)
    await s.start(**START)
    with pytest.raises(OrchestratorError, match="still starting"):
        await s.orch.send("too soon")
    await s.until(lambda e: isinstance(e, SessionReady))
    await s.orch.send(_prompt_text(steps, _prompt_steps(steps)[0]))
    with pytest.raises(Busy):
        await s.orch.send("again")
    await s.close()


async def test_images_and_the_later_parts_raise_unsupported(tmp_path: Path) -> None:
    s = AgySession(tmp_path, "tools")
    await s.ready()
    image = ImageAttachment(data=b"png", media_type="image/png")
    with pytest.raises(Unsupported):
        await s.orch.send("look", [image])
    with pytest.raises(Unsupported):
        await s.orch.steer("m1", "look", [image])
    for call in (s.orch.refresh_usage(), s.orch.stop_task("x"), s.orch.run_command("goal"), s.orch.new_session(),
                 s.orch.list_sessions(), s.orch.open_session("x")):
        with pytest.raises(Unsupported):
            await call
    await s.close()
    assert s.params("session/prompt") == []


async def test_abc_offers_the_agy_route_and_builds_it_with_nothing(tmp_path: Path) -> None:
    assert cli.build_parser().parse_args(["--orchestrator", "agy"]).orchestrator == "agy"
    orch, problem = cli.load_orchestrator("agy")
    assert problem is None and isinstance(orch, AgyOrchestrator) and orch.name == "agy"
    assert cli._orchestrator_options("agy") == {}


# --- on the screen ------------------------------------------------------------------------------------------------


async def test_a_command_approval_on_the_screen_over_the_adapter(tmp_path: Path) -> None:
    """`tools`' first turn played through the adapter and the stand-in and drawn by the chat screen itself: the
    dialog with agy's options and abc's, Yes, the command's row and the reply."""
    steps = _steps("tools")
    end = _reply_to(steps, _prompt_steps(steps)[0])
    s = AgySession(tmp_path, steps[:end + 1])
    app = ChatApp(s.orch, SessionOptions(cwd=str(tmp_path), **START), clock=FakeClock(), tick=0.02)
    async with app.run_test(size=(120, 40)) as pilot:
        await started(pilot, app)
        await pilot.press(*"say hello", "enter")  # the stand-in plays the recorded turn whatever is typed
        await wait_until(pilot, lambda: app.approval.is_open)
        await wait_until(pilot, lambda: "Esc to cancel" in screen_text(app))
        shown = screen_text(app)
        for text in ("Run this command?", "echo hello-5531", "❯ 1. Yes", "2. No", "3. No, and stop the turn"):
            assert text in shown, text
        await pilot.press("1")
        await wait_until(pilot, lambda: app.turns_started == 1 and not app.busy, timeout=30.0)
        assert [row.text for row in rows(app, AssistantRow)] == ["hello-5531"]
        step = next(row for row in rows(app, StepRow) if row.item_id == "call_1")
        assert (step.tool_name, step.args, step.state) == ("run_command", "echo hello-5531", "ok")
        assert "hello-5531" in (step.output or "")
    answers = [m for m in s.written() if "method" not in m]
    assert answers == [{"jsonrpc": "2.0", "id": "1",
                        "result": {"outcome": {"outcome": "selected", "optionId": "allow"}}}]
    assert s.records("mismatch") == []
    assert (tmp_path / "state" / "chat" / "history.jsonl").read_text(encoding="utf-8") == '{"text": "say hello"}\n'

"""The Claude Code chat adapter, played against captured sessions. No test starts the real CLI.

`tests/chat_standin.py` stands in for `claude`: it plays one fixture from `tests/fixtures/chat/`,
reading what the adapter writes at each `out` step and logging it, so every test can check both the
events the screen gets and the lines the adapter wrote to Claude Code. The fixtures are sanitised
captures of Claude Code 2.1.337 on this route (the `live_*` ones from the hand-run live check).
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from agent_bridge.chat.claude import ClaudeOrchestrator, host_env
from agent_bridge.chat.contract import (
    Activity,
    ApprovalClosed,
    ApprovalRequested,
    Busy,
    ImageAttachment,
    Orchestrator,
    SessionEnded,
    SessionOptions,
    SessionReady,
    StateChanged,
    TaskUpdated,
    TurnEnded,
    TurnStarted,
    Unsupported,
    UsageUpdated,
)
from agent_bridge.process_control import is_pid_alive

FIXTURES = Path(__file__).parent / "fixtures" / "chat"
STANDIN = Path(__file__).parent / "chat_standin.py"
WAIT = 15.0


def _steps(name: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in (FIXTURES / f"{name}.jsonl").read_text(encoding="utf-8").splitlines()]


def _first_session_id(steps: list[dict[str, Any]]) -> str:
    return next(s["msg"]["session_id"] for s in steps if s["dir"] == "in" and s["msg"].get("subtype") == "init")


class Session:
    """One adapter driving the stand-in through a fixture, with every event kept in order."""

    def __init__(self, tmp_path: Path, fixture: str | list[dict[str, Any]], **kwargs: Any) -> None:
        steps = _steps(fixture) if isinstance(fixture, str) else fixture
        path = tmp_path / "fixture.jsonl"
        path.write_text("".join(json.dumps(s) + "\n" for s in steps), encoding="utf-8")
        self.tmp_path = tmp_path
        self.log = tmp_path / "standin.log"
        session_id = next((s["msg"]["session_id"] for s in steps
                           if s["dir"] == "in" and s["msg"].get("subtype") == "init"), "no-init")
        kwargs.setdefault("command", [sys.executable, str(STANDIN), str(path), str(self.log)])
        kwargs.setdefault("new_session_id", lambda: session_id)
        self.orch = ClaudeOrchestrator(**kwargs)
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

    async def turn(self, text: str, **kw: Any) -> list[Any]:
        await self.orch.send(text, **kw)
        return await self.until(lambda e: isinstance(e, TurnEnded))

    async def close(self) -> list[Any]:
        await self.orch.close()
        rest = await self.until(lambda e: isinstance(e, SessionEnded))
        if self._pump is not None:
            await asyncio.wait_for(self._pump, WAIT)
        return rest

    def records(self, kind: str) -> list[dict[str, Any]]:
        if not self.log.exists():
            return []
        rows = [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]
        return [r for r in rows if r["k"] == kind]

    def written(self) -> list[dict[str, Any]]:
        return [r["msg"] for r in self.records("recv")]

    def requests(self, subtype: str) -> list[dict[str, Any]]:
        return [m["request"] for m in self.written()
                if m.get("type") == "control_request" and m["request"].get("subtype") == subtype]

    def answers(self) -> list[dict[str, Any]]:
        return [m["response"] for m in self.written() if m.get("type") == "control_response"]


def _of(events: list[Any], cls: type) -> list[Any]:
    return [e for e in events if isinstance(e, cls)]


def _activity(events: list[Any], kind: str) -> list[Any]:
    return [e.event for e in events if isinstance(e, Activity) and e.event.kind == kind]


async def _ready(s: Session, **options: Any) -> SessionReady:
    await s.start(**options)
    got = await s.until(lambda e: isinstance(e, (SessionReady, SessionEnded)))
    assert got and isinstance(got[-1], SessionReady), got
    return got[-1]


# --- Session start ------------------------------------------------------------------------------


async def test_it_is_an_orchestrator() -> None:
    assert isinstance(ClaudeOrchestrator(), Orchestrator)


async def test_session_ready_comes_first_from_the_initialize_reply(tmp_path: Path) -> None:
    s = Session(tmp_path, "permission")
    await s.start(model="haiku", effort="low", mode="default")
    first = await s.until(lambda e: True)
    ready = first[0]
    assert isinstance(ready, SessionReady)
    caps = ready.capabilities
    assert ready.orchestrator == "claude" and ready.version == "2.1.337"
    assert (ready.model, ready.effort, ready.mode, ready.cwd) == ("haiku", "low", "default", str(tmp_path))
    haiku = next(m for m in caps.models if m.id == "haiku")
    assert haiku.label == "Haiku 5.5" and haiku.efforts == ("low", "medium", "high", "xhigh")
    assert next(m for m in caps.models if m.id == "claude-haiku-4-5-20251001").efforts == ()
    assert [m.id for m in caps.modes] == ["default", "acceptEdits", "plan", "auto"] and caps.plan_mode_id == "plan"
    assert caps.switch_model and caps.switch_effort and caps.switch_mode and caps.stop_task
    assert caps.images and caps.interrupt and caps.resume and caps.context_meter
    assert caps.slash_passthrough and caps.background_tasks
    commands = {c.name: c for c in ready.slash_commands}
    assert commands["compact"].source == "builtin"
    assert commands["tidy-notes"].source == "skill" and commands["tidy-notes"].description == "Tidy the notes folder"
    assert commands["release-check"].argument_hint == "[version]"
    assert s.written()[0] == {"type": "control_request", "request_id": "chat_1",
                              "request": {"subtype": "initialize", "hooks": None}}
    await s.close()


async def test_bypass_mode_is_offered_only_when_the_session_allows_it(tmp_path: Path) -> None:
    (tmp_path / "plain").mkdir()
    plain = Session(tmp_path / "plain", "permission")
    ready = await _ready(plain)
    await plain.close()
    assert ready.mode == "default" and "bypassPermissions" not in [m.id for m in ready.capabilities.modes]

    (tmp_path / "allowed").mkdir()
    allowed = Session(tmp_path / "allowed", "permission")
    ready = await _ready(allowed, skip_permissions=True)
    await allowed.close()
    assert ready.mode == "default" and [m.id for m in ready.capabilities.modes][-1] == "bypassPermissions"


async def test_first_init_line_sends_session_ready_again_with_tools_and_mcp_servers(tmp_path: Path) -> None:
    s = Session(tmp_path, "late")
    first = await _ready(s)
    assert first.tools == () and first.mcp_servers == ()
    await s.orch.send("Start a bridge job.")
    got = await s.until(lambda e: isinstance(e, SessionReady))
    again = got[-1]
    assert isinstance(again, SessionReady) and again.session_id == first.session_id
    assert "mcp__agent-bridge__run" in again.tools and "Bash" in again.tools
    assert [(m.name, m.status) for m in again.mcp_servers] == [("agent-bridge", "connected"), ("notes-server", "pending")]
    assert again.model == "haiku" and again.mode == "default"
    await s.until(lambda e: isinstance(e, TurnEnded))
    await s.close()


async def test_session_options_become_flags(tmp_path: Path) -> None:
    (tmp_path / "new").mkdir()
    new = Session(tmp_path / "new", "permission", new_session_id=lambda: "11111111-2222-4333-8444-555555555555")
    await _ready(new, model="sonnet", effort="high", mode="default", chrome=True, extra_args=("--strict-mcp-config",))
    await new.close()
    assert new.records("start")[0]["argv"] == [
        "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
        "--include-partial-messages", "--permission-prompt-tool", "stdio",
        "--model", "sonnet", "--effort", "high", "--permission-mode", "manual",
        "--session-id", "11111111-2222-4333-8444-555555555555", "--chrome", "--strict-mcp-config",
    ]

    (tmp_path / "old").mkdir()
    old = Session(tmp_path / "old", "permission")
    ready = await _ready(old, mode="plan", skip_permissions=True, resume="aaaaaaaa-0000-4000-8000-000000000000")
    await old.close()
    assert old.records("start")[0]["argv"][9:] == [
        "--permission-mode", "plan", "--dangerously-skip-permissions", "--resume", "aaaaaaaa-0000-4000-8000-000000000000",
    ]
    assert ready.session_id == "aaaaaaaa-0000-4000-8000-000000000000"

    (tmp_path / "last").mkdir()
    last = Session(tmp_path / "last", "permission")
    ready = await _ready(last, continue_last=True)
    await last.close()
    assert last.records("start")[0]["argv"][9:] == ["--continue"] and ready.session_id is None


async def test_the_child_is_a_host_not_a_nested_session_or_a_bridge_job(tmp_path: Path) -> None:
    base = dict(os.environ)
    base.update({
        "CLAUDECODE": "1", "CLAUDE_PID": "7", "CLAUDE_EFFORT": "high", "CLAUDE_CODE_SESSION_ID": "x",
        "CLAUDE_CODE_ENTRYPOINT": "cli", "CLAUDE_CODE_BRIDGE_SESSION_ID": "y", "CLAUDE_CODE_GIT_BASH_PATH": "C:\\git\\bash.exe",
        "AGENT_BRIDGE_PARENT_JOB": "claude-1", "AGENT_BRIDGE_PARENT_OWNER": "owner", "CHAT_TEST_KEEP": "kept",
    })
    s = Session(tmp_path, "permission", base_env=base)
    await _ready(s, env={"CHAT_TEST_EXTRA": "added"})
    await s.close()
    start = s.records("start")[0]
    names = set(start["env_names"])
    gone = {"CLAUDECODE", "CLAUDE_PID", "CLAUDE_EFFORT", "CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_ENTRYPOINT",
            "CLAUDE_CODE_BRIDGE_SESSION_ID", "AGENT_BRIDGE_PARENT_JOB", "AGENT_BRIDGE_PARENT_OWNER"}
    assert not (gone & names)
    assert "CLAUDE_CODE_GIT_BASH_PATH" in names and "PATH" in names
    assert start["env"] == {"CLAUDE_AUTO_BACKGROUND_TASKS": "1", "MCP_PROTOCOL_NEGOTIATION": "auto",
                            "CHAT_TEST_EXTRA": "added", "CHAT_TEST_KEEP": "kept"}
    assert host_env({"PATH": "p"}, {"X": "1"}) == {"PATH": "p", "CLAUDE_AUTO_BACKGROUND_TASKS": "1",
                                                   "MCP_PROTOCOL_NEGOTIATION": "auto", "X": "1"}


async def test_the_owners_own_claude_code_settings_reach_claude_code(tmp_path: Path) -> None:
    own = {"CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "Claude_Code_Client_Cert": "C:\\own\\cert.pem",
           "CLAUDE_CODE_ENABLE_TELEMETRY": "0"}
    marks = {"CLAUDE_CODE_SESSION_ID": "x", "CLAUDE_CODE_ENTRYPOINT": "cli"}
    abcs = {"CLAUDE_CODE_EFFORT_LEVEL": "low"}  # it would overrule abc's /effort without a word
    base = {k: v for k, v in os.environ.items() if not k.upper().startswith("CLAUDE")}
    names = {}
    for where, extra in (("terminal", {}), ("session", {"CLAUDECODE": "1", "CLAUDE_CODE_SOME_NEW_MARK": "1"})):
        (tmp_path / where).mkdir()
        s = Session(tmp_path / where, "permission", base_env={**base, **own, **marks, **abcs, **extra})
        await _ready(s)
        await s.close()
        names[where] = {n.upper() for n in s.records("start")[0]["env_names"]}
    assert {n.upper() for n in own} <= names["terminal"]
    # Started inside a Claude Code session, a variable abc does not know may be that session's; a switch that turns a
    # thing off is the owner's all the same.
    assert "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC" in names["session"]
    assert "CLAUDE_CODE_SOME_NEW_MARK" not in names["session"]
    for got in names.values():
        assert not (got & {*marks, *abcs, "CLAUDECODE"})


async def test_a_missing_binary_ends_the_session_as_failed_to_start(tmp_path: Path) -> None:
    s = Session(tmp_path, "permission", command=[str(tmp_path / "no-such-claude.exe")])
    await s.start()
    got = await s.until(lambda e: isinstance(e, SessionEnded))
    assert len(got) == 1 and got[0].reason == "failed_to_start"
    assert (got[0].error or "").startswith(f"could not start {tmp_path / 'no-such-claude.exe'}: FileNotFoundError")
    await s.orch.close()


# --- Turns and streamed text --------------------------------------------------------------------


async def test_streamed_text_arrives_as_message_delta_pieces_of_the_whole_message(tmp_path: Path) -> None:
    s = Session(tmp_path, "stream")
    await _ready(s, mode="dontAsk")
    events = await s.turn("Write one paragraph of about 120 words on walnut trees.")
    assert isinstance(events[0], TurnStarted) and events[0].origin == "user"
    message = _activity(events, "message")[0]
    pieces = _activity(events, "message_delta")
    assert len(pieces) == 80 and {p.item_id for p in pieces} == {message.item_id}
    assert "".join(p.text for p in pieces) == message.text
    assert s.written()[1] == {"type": "user", "message": {"role": "user", "content": [
        {"type": "text", "text": "Write one paragraph of about 120 words on walnut trees."}]}}
    await s.close()


async def test_result_ends_the_turn_with_its_usage_and_updates_usage(tmp_path: Path) -> None:
    s = Session(tmp_path, "stream")
    await _ready(s)
    events = await s.turn("one paragraph")
    end = events[-1]
    assert isinstance(end, TurnEnded) and end.turn_id == events[0].turn_id and end.status == "completed"
    assert end.usage == {"input_tokens": 2, "cache_creation_input_tokens": 13733, "cache_read_input_tokens": 17592,
                         "output_tokens": 416}
    assert end.duration_s == 3.067
    assert not _activity(events, "usage") and not _activity(events, "done") and not _activity(events, "session")
    after = await s.until(lambda e: isinstance(e, UsageUpdated))
    assert after[-1].tokens == end.usage and after[-1].cost_usd == 0.00313072
    await s.close()


async def test_rate_limit_event_fills_the_limits(tmp_path: Path) -> None:
    s = Session(tmp_path, "stream")
    await _ready(s)
    events = await s.turn("one paragraph")
    limits = [e for e in _of(events, UsageUpdated) if e.limits]
    assert limits[0].limits[0].name == "seven_day" and limits[0].limits[0].used_percent == 55.0
    assert limits[0].limits[0].resets_at == "2026-12-11T12:00:00+00:00" and limits[0].limits[0].status == "allowed"
    await s.close()


async def test_tool_calls_results_commands_and_file_edits_come_from_the_parser(tmp_path: Path) -> None:
    s = Session(tmp_path, "permission")
    await _ready(s)
    await s.orch.send("Create probe.txt, then run a command.")
    for answer in ("allow", "deny"):
        got = await s.until(lambda e: isinstance(e, ApprovalRequested))
        await s.orch.answer(got[-1].request_id, answer)
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    every = s.events
    assert [e.tool for e in _activity(every, "tool_call")] == ["Write"]
    assert _activity(every, "file_edit")[0].path == "C:\\work\\demo\\probe.txt"
    command = _activity(every, "command")[0]
    result = _activity(every, "command_result")[0]
    assert command.text == 'python -c "print(1)"' and result.item_id == command.item_id and result.status == "error"
    assert events[-1].status == "completed"
    await s.close()


async def test_a_turn_claude_starts_by_itself_is_an_agent_turn(tmp_path: Path) -> None:
    s = Session(tmp_path, "late")
    await _ready(s)
    await s.orch.send("Start a bridge job and end your turn.")
    got = await s.until(lambda e: isinstance(e, ApprovalRequested))
    await s.orch.answer(got[-1].request_id, "allow")
    first = await s.until(lambda e: isinstance(e, TurnEnded))
    later = await s.until(lambda e: isinstance(e, TurnEnded))
    starts = _of(later, TurnStarted)
    assert len(starts) == 1 and starts[0].origin == "agent" and starts[0].turn_id != first[-1].turn_id
    assert later[-1].turn_id == starts[0].turn_id and later[-1].status == "completed"
    assert _activity(later, "message")[-1].text.startswith("The `late-claude` job (claude-0a1b2c3d) completed.")
    # Task lines between the turns are never Activity.
    between = later[: later.index(starts[0])]
    assert between and not _of(between, Activity)
    await s.close()


async def test_send_while_a_turn_runs_raises_busy(tmp_path: Path) -> None:
    s = Session(tmp_path, "permission")
    await _ready(s)
    await s.orch.send("first")
    await s.until(lambda e: isinstance(e, ApprovalRequested))
    with pytest.raises(Busy):
        await s.orch.send("second")
    assert [m for m in s.written() if m["type"] == "user"] == [
        {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": "first"}]}}]
    await s.close()


async def test_a_slash_command_is_sent_as_a_message_and_a_model_it_changes_is_state_changed(tmp_path: Path) -> None:
    s = Session(tmp_path, "slash")
    await _ready(s)
    for text in ("Reply with the single word: ok", "/context", "/recap", "/compact", "/model sonnet"):
        assert _of(await s.turn(text), TurnEnded)
    events = await s.turn("What model are you?")
    assert [e.model for e in _of(events, StateChanged) if e.model] == ["sonnet"]
    assert [m["message"]["content"][0]["text"] for m in s.written() if m["type"] == "user"][1:5] == [
        "/context", "/recap", "/compact", "/model sonnet"]
    await s.close()


async def test_an_image_goes_in_as_a_base64_block_before_the_text(tmp_path: Path) -> None:
    sent = next(s["msg"] for s in _steps("image") if s["dir"] == "out" and s["msg"]["type"] == "user")
    png = __import__("base64").b64decode(sent["message"]["content"][0]["source"]["data"])
    s = Session(tmp_path, "image")
    await _ready(s)
    events = await s.turn("What single colour fills this image? Reply with one word.", attachments=[ImageAttachment(data=png)])
    assert _activity(events, "message")[-1].text == "Red"
    assert [m for m in s.written() if m["type"] == "user"][0] == sent
    (tmp_path / "red.png").write_bytes(png)
    await s.close()
    with pytest.raises(Exception):
        await s.orch.send("again", attachments=[ImageAttachment(path=str(tmp_path / "missing.png"))])


# --- Approvals ----------------------------------------------------------------------------------


async def test_a_command_approval_offers_what_claude_offers_and_a_refusal_carries_its_message(tmp_path: Path) -> None:
    s = Session(tmp_path, "permission")
    await _ready(s)
    await s.orch.send("go")
    write = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    await s.orch.answer(write.request_id, "allow")
    got = await s.until(lambda e: isinstance(e, ApprovalRequested))
    bash = got[-1]
    assert bash.kind == "command" and bash.tool == "Bash" and bash.detail == 'python -c "print(1)"'
    assert bash.title == "Run python one-liner that prints 1" and bash.item_id == "toolu_demo0002"
    assert [(o.id, o.kind) for o in bash.options] == [("allow", "allow_once"), ("allow_always", "allow_always"),
                                                      ("deny", "deny")]
    assert bash.can_edit_input and bash.can_add_message
    await s.orch.answer(bash.request_id, "deny", message="The user said no to this command.")
    closed = await s.until(lambda e: isinstance(e, ApprovalClosed))
    assert closed[-1] == ApprovalClosed(bash.request_id, "answered")
    await s.until(lambda e: isinstance(e, TurnEnded))
    assert s.answers()[-1] == {"subtype": "success", "request_id": bash.request_id, "response": {
        "behavior": "deny", "message": "The user said no to this command."}}
    await s.close()


async def test_a_file_write_approval_is_an_edit_and_allow_sends_the_input_back(tmp_path: Path) -> None:
    s = Session(tmp_path, "permission")
    await _ready(s)
    await s.orch.send("go")
    write = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    assert write.kind == "edit" and write.tool == "Write" and write.title == "Write C:\\work\\demo\\probe.txt"
    assert write.detail == "C:\\work\\demo\\probe.txt\nok\n"
    assert "acceptEdits" in write.options[1].description
    await s.orch.answer(write.request_id, "allow")
    bash = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    await s.orch.answer(bash.request_id, "deny")
    await s.until(lambda e: isinstance(e, TurnEnded))
    assert s.answers()[0] == {"subtype": "success", "request_id": write.request_id, "response": {
        "behavior": "allow", "updatedInput": {"file_path": "C:\\work\\demo\\probe.txt", "content": "ok\n"}}}
    assert s.answers()[1]["response"] == {"behavior": "deny", "message": "The user refused this."}
    await s.close()


async def test_allow_always_sends_claudes_suggestions_and_the_mode_it_sets_is_state_changed(tmp_path: Path) -> None:
    s = Session(tmp_path, "live_allow_always")
    await _ready(s)
    await s.orch.send("Create a.txt, then run a command.")
    write = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    await s.orch.answer(write.request_id, "allow_always")
    got = await s.until(lambda e: isinstance(e, StateChanged))
    assert got[-1] == StateChanged(mode="acceptEdits")
    bash = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    await s.orch.answer(bash.request_id, "deny", message="Not now, thanks.")
    await s.until(lambda e: isinstance(e, TurnEnded))
    asked = next(st["msg"]["request"] for st in _steps("live_allow_always")
                 if st["dir"] == "in" and st["msg"].get("type") == "control_request")
    assert asked["input"] == {"file_path": "C:\\work\\demo\\a.txt", "content": "ok"}
    assert s.answers()[0]["response"] == {
        "behavior": "allow", "updatedInput": asked["input"],
        "updatedPermissions": [{"type": "setMode", "mode": "acceptEdits", "destination": "session"}]}
    await s.close()


async def test_a_plan_approval_carries_the_markdown_and_takes_an_edited_plan(tmp_path: Path) -> None:
    s = Session(tmp_path, "plan")
    await _ready(s, mode="plan")
    await s.orch.send("Plan, then do it.")
    plan = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    assert plan.kind == "plan" and plan.tool == "ExitPlanMode" and plan.can_edit_input
    assert plan.detail.startswith("## Context\nnotes.txt currently holds one line")
    assert [(o.id, o.label, o.kind) for o in plan.options] == [("allow", "Approve the plan", "allow_once"),
                                                               ("deny", "Keep planning", "deny")]
    await s.orch.answer(plan.request_id, "allow", edited_input="## Plan\n1. Append `planned`.\n")
    mode = await s.until(lambda e: isinstance(e, StateChanged))
    assert mode[-1] == StateChanged(mode="default")
    bash = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    await s.orch.answer(bash.request_id, "allow")
    await s.until(lambda e: isinstance(e, TurnEnded))
    assert s.answers()[0]["response"] == {"behavior": "allow", "updatedInput": {
        "plan": "## Plan\n1. Append `planned`.\n", "planFilePath": "C:\\Users\\user\\.claude\\plans\\plan-demo.md"}}
    await s.close()


async def test_an_mcp_tool_approval_is_kind_mcp(tmp_path: Path) -> None:
    s = Session(tmp_path, "late")
    await _ready(s)
    await s.orch.send("Start a bridge job.")
    run = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    assert run.kind == "mcp" and run.tool == "mcp__agent-bridge__run" and run.title == "agent-bridge: Run"
    assert json.loads(run.detail)["label"] == "late-claude"
    await s.orch.answer(run.request_id, "allow")
    await s.until(lambda e: isinstance(e, TurnEnded))
    await s.close()


async def test_a_request_claude_cancels_closes_its_approval(tmp_path: Path) -> None:
    steps = _steps("permission")
    ask = next(i for i, st in enumerate(steps) if st["msg"].get("type") == "control_request" and st["dir"] == "in")
    request_id = steps[ask]["msg"]["request_id"]
    steps = steps[: ask + 1] + [{"dir": "in", "msg": {"type": "control_cancel_request", "request_id": request_id}}]
    s = Session(tmp_path, steps)
    await _ready(s)
    await s.orch.send("go")
    got = await s.until(lambda e: isinstance(e, ApprovalClosed))
    assert got[-1] == ApprovalClosed(request_id, "cancelled")
    await s.close()


async def test_a_control_request_this_host_does_not_handle_is_answered_with_an_error(tmp_path: Path) -> None:
    steps = _steps("permission")[:2] + [
        {"dir": "in", "msg": {"type": "control_request", "request_id": "hook-1", "request": {"subtype": "hook_callback"}}},
        {"dir": "out", "msg": {"type": "control_response"}},
    ]
    s = Session(tmp_path, steps)
    await _ready(s)
    for _ in range(100):
        if s.answers():
            break
        await asyncio.sleep(0.05)
    assert s.answers() == [{"subtype": "error", "request_id": "hook-1",
                            "error": "This chat host does not handle 'hook_callback' requests."}]
    await s.close()


# --- Interrupt ----------------------------------------------------------------------------------


async def test_interrupt_sends_the_request_and_ends_the_turn_as_interrupted(tmp_path: Path) -> None:
    s = Session(tmp_path, "interrupt")
    await _ready(s, skip_permissions=True)
    await s.orch.send("Run a 90 second command.")
    await s.until(lambda e: isinstance(e, TaskUpdated))
    await s.orch.interrupt()
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert events[-1].status == "interrupted" and events[-1].error is None
    assert not _activity(s.events, "error")
    assert [t.state for t in _of(s.events, TaskUpdated)] == ["started", "stopped"]
    assert s.requests("interrupt") == [{"subtype": "interrupt"}]
    after = await s.turn("Reply with the single word: alive")
    assert after[-1].status == "completed" and _activity(after, "message")[-1].text == "alive"
    await s.close()


async def test_interrupt_closes_open_approvals_as_cancelled_before_the_turn_ends(tmp_path: Path) -> None:
    s = Session(tmp_path, "live_interrupt_approval")
    await _ready(s)
    await s.orch.send("Run a 90 second command and wait for it.")
    ask = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    await s.orch.interrupt()
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    closed = _of(events, ApprovalClosed)
    assert closed == [ApprovalClosed(ask.request_id, "cancelled")]
    assert events.index(closed[0]) < len(events) - 1 and events[-1].status == "interrupted"
    written = s.written()
    assert written[-2] == {"type": "control_response", "response": {"subtype": "success", "request_id": ask.request_id,
                           "response": {"behavior": "deny", "message": "The user interrupted the turn.", "interrupt": True}}}
    assert written[-1]["request"] == {"subtype": "interrupt"}
    with pytest.raises(Exception):
        await s.orch.answer(ask.request_id, "allow")
    after = await s.turn("Reply with the single word: alive")
    assert after[-1].status == "completed"
    await s.close()


async def test_an_interrupt_claude_never_confirms_still_ends_the_turn(tmp_path: Path) -> None:
    steps = _steps("permission")
    ask = next(i for i, st in enumerate(steps) if st["msg"].get("type") == "control_request" and st["dir"] == "in")
    s = Session(tmp_path, steps[: ask + 1], interrupt_grace_seconds=0.5)
    await _ready(s)
    await s.orch.send("go")
    request = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    await s.orch.interrupt()
    events = await s.until(lambda e: isinstance(e, TurnEnded), timeout=5)
    assert events[0] == ApprovalClosed(request.request_id, "cancelled")
    assert isinstance(events[-1], TurnEnded) and events[-1].status == "interrupted"
    assert events[-1].error == "Claude Code did not confirm the interrupt."
    await s.close()


async def test_interrupt_between_turns_does_nothing(tmp_path: Path) -> None:
    s = Session(tmp_path, "stream")
    await _ready(s)
    await s.turn("one paragraph")
    before = len(s.written())
    await s.orch.interrupt()
    await asyncio.sleep(0.3)
    assert len(s.written()) == before and not s.requests("interrupt")
    await s.close()


# --- Model, effort, mode, usage, tasks ----------------------------------------------------------


async def test_set_model_writes_the_request_and_reports_the_model_by_its_alias(tmp_path: Path) -> None:
    s = Session(tmp_path, "live_controls")
    await _ready(s, model="haiku")
    await s.orch.set_mode("default")
    await s.orch.set_model("sonnet")
    got = await s.until(lambda e: isinstance(e, StateChanged) and e.model)
    assert got[-1] == StateChanged(model="sonnet")
    await s.orch.set_model("haiku")
    got = await s.until(lambda e: isinstance(e, StateChanged) and e.model)
    assert got[-1] == StateChanged(model="haiku")
    assert s.requests("set_model") == [{"subtype": "set_model", "model": "sonnet"}, {"subtype": "set_model", "model": "haiku"}]
    # Claude Code echoes each switch as a local command's output between turns: that opens no turn.
    assert not _of(s.events, TurnStarted)
    await s.close()


async def test_set_mode_writes_the_request_and_reports_the_change(tmp_path: Path) -> None:
    s = Session(tmp_path, "stream")
    await _ready(s, mode="dontAsk")
    await s.turn("one paragraph")
    await s.orch.set_model("haiku")
    await s.orch.refresh_usage()
    await s.until(lambda e: isinstance(e, UsageUpdated) and e.context_used is not None)
    await s.turn("What word?")
    await s.orch.set_mode("plan")
    got = await s.until(lambda e: isinstance(e, StateChanged))
    assert got[-1] == StateChanged(mode="plan")
    assert s.requests("set_permission_mode") == [{"subtype": "set_permission_mode", "mode": "plan"}]
    await asyncio.sleep(0.2)
    assert not _of(await s.until(lambda e: isinstance(e, StateChanged), timeout=0.3), StateChanged)
    await s.close()


async def test_set_effort_writes_the_flag_setting_and_a_level_it_cannot_set_is_unsupported(tmp_path: Path) -> None:
    s = Session(tmp_path, "live_controls")
    await _ready(s, effort="low")
    with pytest.raises(Unsupported):
        await s.orch.set_effort("max")
    await s.orch.set_mode("default")
    await s.orch.set_model("sonnet")
    await s.orch.set_model("haiku")
    await s.orch.set_effort("medium")
    got = await s.until(lambda e: isinstance(e, StateChanged) and e.effort)
    assert got[-1] == StateChanged(effort="medium")
    assert s.requests("apply_flag_settings") == [{"subtype": "apply_flag_settings", "settings": {"effortLevel": "medium"}}]
    await s.close()


async def test_refresh_usage_asks_for_the_context_and_reports_it(tmp_path: Path) -> None:
    s = Session(tmp_path, "live_controls")
    await _ready(s)
    await s.orch.set_mode("default")
    await s.orch.set_model("sonnet")
    await s.orch.set_model("haiku")
    await s.orch.set_effort("medium")
    await s.orch.set_effort("low")
    await s.orch.refresh_usage()
    got = await s.until(lambda e: isinstance(e, UsageUpdated) and e.context_used is not None)
    assert got[-1] == UsageUpdated(context_used=33602, context_size=400000)
    assert s.requests("get_context_usage") == [{"subtype": "get_context_usage"}]
    await s.close()


async def test_stop_task_writes_the_request_and_the_task_ends_stopped(tmp_path: Path) -> None:
    s = Session(tmp_path, "live_stop_task")
    await _ready(s)
    await s.orch.send("Start a background command.")
    ask = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    await s.orch.answer(ask.request_id, "allow")
    started = [e for e in await s.until(lambda e: isinstance(e, TaskUpdated)) if isinstance(e, TaskUpdated)][-1]
    assert (started.task_id, started.state, started.kind) == ("bdemo0002", "started", "shell")
    assert started.item_id == ask.item_id and started.label == "Run 120-second sleep in background"
    await s.until(lambda e: isinstance(e, TurnEnded))
    await s.orch.stop_task("bdemo0002")
    got = await s.until(lambda e: isinstance(e, TaskUpdated) and e.detail)
    assert got[-1].state == "stopped" and got[-1].task_id == "bdemo0002"
    assert s.requests("stop_task") == [{"subtype": "stop_task", "task_id": "bdemo0002"}]
    await s.close()


async def test_bridge_job_tasks_carry_the_job_id_and_backend(tmp_path: Path) -> None:
    s = Session(tmp_path, "late")
    await _ready(s)
    await s.orch.send("Start a bridge job.")
    run = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    await s.orch.answer(run.request_id, "allow")
    await s.until(lambda e: isinstance(e, TaskUpdated) and e.state == "finished" and e.detail)
    tasks = _of(s.events, TaskUpdated)
    assert tasks[0].state == "started" and tasks[0].kind == "bridge" and tasks[0].backend == "claude"
    assert tasks[0].label == "agent-bridge/run" and tasks[0].item_id == run.item_id
    progress = [t for t in tasks if t.state == "progress"]
    assert progress and all(t.job_id == "claude-0a1b2c3d" for t in progress)
    assert progress[-1].detail.startswith("claude \u00b7 claude-haiku-5-5 \u00b7 low \u00b7 completed")
    assert tasks[-1].job_id == "claude-0a1b2c3d" and tasks[-1].detail == "agent-bridge/run completed"
    assert [t.detail for t in tasks if t.state == "finished"] == [None, "agent-bridge/run completed"]
    await s.until(lambda e: isinstance(e, TurnEnded))
    await s.close()


async def test_a_sub_agent_is_an_agent_task_and_its_steps_name_their_parent(tmp_path: Path) -> None:
    s = Session(tmp_path, "subagent")
    await _ready(s, mode="dontAsk")
    events = await s.turn("Use the Explore agent to count the files.")
    agent_call = next(e for e in _activity(events, "tool_call") if e.tool == "Agent")
    nested = [e.event for e in events if isinstance(e, Activity) and e.event.parent_id == agent_call.item_id]
    assert {"command", "command_result", "message"} <= {e.kind for e in nested}
    tasks = _of(events, TaskUpdated)
    assert tasks[0].kind == "agent" and tasks[0].item_id == agent_call.item_id
    assert tasks[-1].state == "finished" and tasks[-1].detail == "2 files: notes.txt, probe.txt"
    await s.close()


async def test_a_task_end_said_twice_is_sent_once_unless_the_second_brings_a_summary(tmp_path: Path) -> None:
    steps = _steps("permission")[:2] + [
        {"dir": "in", "msg": {"type": "system", "subtype": "task_started", "task_id": "t1", "task_type": "local_bash",
                              "description": "sleep"}},
        {"dir": "in", "msg": {"type": "system", "subtype": "task_updated", "task_id": "t1", "patch": {"status": "completed"}}},
        {"dir": "in", "msg": {"type": "system", "subtype": "task_updated", "task_id": "t1", "patch": {"status": "completed"}}},
        {"dir": "in", "msg": {"type": "system", "subtype": "task_notification", "task_id": "t1", "status": "completed",
                              "summary": "slept"}},
    ]
    s = Session(tmp_path, steps)
    await _ready(s)
    await s.until(lambda e: isinstance(e, TaskUpdated) and e.detail == "slept")
    await s.until(lambda e: False, timeout=0.3)
    assert [(t.state, t.detail) for t in _of(s.events, TaskUpdated)] == [
        ("started", "sleep"), ("finished", None), ("finished", "slept")]
    await s.close()


# --- Failure and shutdown -----------------------------------------------------------------------


async def test_a_process_that_dies_mid_turn_fails_the_turn_then_crashes_the_session(tmp_path: Path) -> None:
    steps = _steps("permission")[:5] + [{"dir": "stderr", "line": "boom"}, {"dir": "exit", "code": 3}]
    s = Session(tmp_path, steps)
    await _ready(s)
    await s.orch.send("go")
    events = await s.until(lambda e: isinstance(e, SessionEnded))
    end, ended = events[-2], events[-1]
    assert isinstance(end, TurnEnded) and end.status == "failed" and "code 3" in (end.error or "")
    assert ended.reason == "crashed" and ended.exit_code == 3 and "boom" in (ended.error or "")
    await s.orch.close()
    assert not _of(await s.until(lambda e: True, timeout=0.3), SessionEnded)


async def test_lines_that_are_not_json_or_of_an_unknown_type_never_stop_the_reader(tmp_path: Path) -> None:
    steps = _steps("stream")
    user = next(i for i, st in enumerate(steps) if st["dir"] == "out" and st["msg"]["type"] == "user")
    bad = [
        {"dir": "raw", "line": "this is not json"},
        {"dir": "raw", "line": "[1, 2]"},
        {"dir": "in", "msg": {"type": "brand_new_line"}},
        {"dir": "in", "msg": {"type": "system", "subtype": "task_started"}},
        {"dir": "in", "msg": {"type": "control_response", "response": "nonsense"}},
        {"dir": "in", "msg": {"type": "assistant", "message": "not a dict"}},
        {"dir": "in", "msg": {"type": "system", "subtype": "init", "session_id": "x", "tools": 5}},
    ]
    s = Session(tmp_path, steps[: user + 2] + bad + steps[user + 2:])
    await _ready(s)
    events = await s.turn("one paragraph")
    assert events[-1].status == "completed" and _activity(events, "message")
    notices = [e.text for e in _activity(events, "notice")]
    assert "this is not json" in notices and "[1, 2]" in notices
    assert "unrecognised claude event 'brand_new_line'" in notices
    assert any(n.startswith("unreadable line from Claude Code: ") for n in notices)
    await s.close()


async def test_a_line_longer_than_64_kib_is_read_whole(tmp_path: Path) -> None:
    steps = _steps("stream")
    result = next(i for i, st in enumerate(steps) if st["msg"].get("type") == "result")
    long_text = "walnut " * 30000
    big = {"dir": "in", "msg": {"type": "assistant", "message": {"id": "msg_big", "content": [{"type": "text", "text": long_text}]}}}
    s = Session(tmp_path, steps[:result] + [big] + steps[result:])
    await _ready(s)
    events = await s.turn("one paragraph")
    assert _activity(events, "message")[-1].text == long_text
    await s.close()


async def test_close_leaves_no_process_behind_and_is_safe_twice(tmp_path: Path) -> None:
    steps = _steps("permission")[:2] + [{"dir": "child"}, {"dir": "hang"}]
    s = Session(tmp_path, steps, close_grace_seconds=0.5)
    await _ready(s)
    for _ in range(100):
        if s.records("child"):
            break
        await asyncio.sleep(0.05)
    child = s.records("child")[0]["pid"]
    leader = s.records("start")[0]["pid"]
    assert is_pid_alive(child) and is_pid_alive(leader)
    rest = await s.close()
    assert rest[-1] == SessionEnded("closed", rest[-1].exit_code, None)
    assert not is_pid_alive(leader) and not is_pid_alive(child)
    await s.orch.close()
    assert not await s.until(lambda e: True, timeout=0.3)
    with pytest.raises(Exception):
        await s.orch.send("after close")


async def test_close_during_a_turn_ends_it_before_the_session(tmp_path: Path) -> None:
    s = Session(tmp_path, "permission")
    await _ready(s)
    await s.orch.send("go")
    ask = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    rest = await s.close()
    assert [type(e) for e in rest] == [ApprovalClosed, TurnEnded, SessionEnded]
    assert rest[0] == ApprovalClosed(ask.request_id, "cancelled") and rest[1].status == "interrupted"

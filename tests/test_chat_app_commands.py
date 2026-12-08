"""The screen's `/status` and `/mcp`, a route's own commands (contract rule 12), and the session to reopen,
driven headless against `ScriptedOrchestrator`. No test sleeps for a fixed time: each waits on a condition.
"""

from __future__ import annotations

import asyncio
import dataclasses
from pathlib import Path

import pytest
from test_chat_app import ASK, CAPS, SIZE, make, plain, ready, rows, started, wait_until

from agent_bridge.chat.app import NO_MCP, ChatApp
from agent_bridge.chat.contract import (
    Busy,
    Capabilities,
    McpServer,
    Notice,
    Orchestrator,
    PastTurn,
    RateLimit,
    SessionHistory,
    SessionOptions,
    SlashCommand,
    TurnEnded,
    TurnStarted,
    Unsupported,
    UsageUpdated,
    UserMessage,
)
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.chat.transcript import DimRow, ErrorRow, NoticeRow, UserRow

OWN = (SlashCommand("compact", "Compact the conversation"), SlashCommand("rename", "Name the session", "<name>"))
RUNS = Capabilities(run_command=True, steer=True, resume=True, context_meter=True)  # a route like Codex
RUNNING = [TurnStarted("t1"), TurnEnded("t1")]  # with delay=30 the turn runs until the test ends


@pytest.fixture(autouse=True)
def _state_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    state = tmp_path / "state"
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(state))
    return state


def _notices(app: ChatApp) -> list[str]:
    return [plain(row) for row in rows(app, NoticeRow)]


async def _command(pilot, app: ChatApp, text: str, before: int) -> str:
    """Types `text`, sends it, and gives the text of the notice row it adds."""
    await pilot.press(*text, "enter")
    await wait_until(pilot, lambda: len(rows(app, NoticeRow)) > before)
    return _notices(app)[-1]


def _orch(caps: Capabilities, commands: dict, turns: list | None = None, delay: float = 0.0) -> ScriptedOrchestrator:
    return ScriptedOrchestrator(ready(caps, OWN), turns or [], commands=commands, delay=delay)


# --- the contract and the stand-in ------------------------------------------------------------------


async def test_a_command_that_starts_a_turn_queues_its_turn_started_before_run_command_returns() -> None:
    assert Capabilities().run_command is False
    assert "run_command" in dir(Orchestrator)
    orch = _orch(RUNS, {"compact": [TurnStarted("c1"), Notice("compacting"), TurnEnded("c1")]})
    await orch.start(SessionOptions(cwd="/work"))
    events = orch.events()
    assert (await events.__anext__()).session_id == "s1"
    await orch.run_command("compact", "")
    assert orch._queue.get_nowait() == TurnStarted("c1")  # queued before the call returned (rules 2 and 12)
    with pytest.raises(Busy):
        await orch.send("while it runs")
    assert await asyncio.wait_for(events.__anext__(), 5) == Notice("compacting")
    assert await asyncio.wait_for(events.__anext__(), 5) == TurnEnded("c1")
    assert orch.called("run_command")[0].args == ("compact", "")


async def test_every_command_that_did_not_raise_has_an_outcome_and_one_not_run_here_raises() -> None:
    orch = _orch(RUNS, {})
    await orch.start(SessionOptions(cwd="/work"))
    await orch.run_command("rename", "river")
    assert orch._queue.get_nowait().session_id == "s1"
    assert orch._queue.get_nowait() == Notice("Ran /rename.")  # unscripted: still one outcome
    with pytest.raises(Unsupported):
        await orch.run_command("review", "")  # not listed
    plain_route = _orch(dataclasses.replace(RUNS, run_command=False), {})
    await plain_route.start(SessionOptions(cwd="/work"))
    with pytest.raises(Unsupported):
        await plain_route.run_command("compact", "")  # no flag


async def test_the_claude_code_route_runs_no_command_itself() -> None:
    from agent_bridge.chat.claude import ClaudeOrchestrator

    claude = ClaudeOrchestrator()
    assert isinstance(claude, Orchestrator)
    with pytest.raises(Unsupported):
        await claude.run_command("compact", "")


# --- a route's own commands on the screen -----------------------------------------------------------


async def test_a_route_command_goes_to_run_command_with_its_argument_as_typed_and_is_in_the_menu() -> None:
    orch = _orch(RUNS, {"rename": [Notice("This session is now named river notes.")]})
    app = ChatApp(orch, SessionOptions(cwd="/work"), tick=0.02)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"/re")
        await wait_until(pilot, lambda: app.menu.is_open)
        assert [item.name for item in app.menu.items] == ["rename"]
        app.prompt.set_text("")
        await pilot.press(*"/rename river notes", "enter")
        named = "This session is now named river notes."
        await wait_until(pilot, lambda: any(r.text == named for r in rows(app, DimRow)))
        assert orch.called("run_command")[0].args == ("rename", "river notes")
        app.prompt.set_text("/rename   ")
        await pilot.press("end", "enter")
        await wait_until(pilot, lambda: len(orch.called("run_command")) == 2)
        assert orch.called("run_command")[1].args == ("rename", "  ")  # as typed after the name and its space
        app.prompt.set_text("/compact")
        await pilot.press("end", "enter")
        await wait_until(pilot, lambda: len(orch.called("run_command")) == 3)
        assert orch.called("run_command")[2].args == ("compact", "")
        assert orch.called("send") == [] and not rows(app, ErrorRow)
        help_text = await _command(pilot, app, "/help", len(rows(app, NoticeRow)))
        assert "/rename <name>: Name the session" in help_text and "/compact: Compact the conversation" in help_text


async def test_a_command_that_must_wait_for_the_turn_says_so_in_a_plain_line() -> None:
    orch = _orch(RUNS, {"compact": [TurnStarted("c1"), TurnEnded("c1")]}, turns=[RUNNING], delay=30)
    app = ChatApp(orch, SessionOptions(cwd="/work"), tick=0.02)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"first", "enter")
        await wait_until(pilot, lambda: app.busy)
        line = await _command(pilot, app, "/compact", len(rows(app, NoticeRow)))
        assert "A turn is still running." in line
        assert not rows(app, ErrorRow)
        assert orch.called("run_command")[0].args == ("compact", "")


async def test_a_message_typed_during_a_command_turn_comes_back_and_goes_out_when_that_turn_ends() -> None:
    """A command's turn takes no messages (contract rule 10): the stand-in returns a steer `no_turn` at once,
    as the Codex route does during a compaction. The approval only holds the turn open while the test types."""
    orch = _orch(RUNS, {"compact": [TurnStarted("c1"), ASK, TurnEnded("c1")]},
                 turns=[[TurnStarted("t1"), TurnEnded("t1")]])
    app = ChatApp(orch, SessionOptions(cwd="/work"), tick=0.02)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"/compact", "enter")
        await wait_until(pilot, lambda: app.approval.is_open)
        app.approval.close()  # put the prompt back to type while the command's turn waits
        app._restore_prompt()
        await pilot.press(*"after", "enter")
        await wait_until(pilot, lambda: len(orch.called("steer")) == 1)
        await wait_until(pilot, lambda: app.queue == ["after"])  # returned while the turn still runs
        assert app.busy and orch.called("send") == []
        await orch.answer("r1", "yes")
        await wait_until(pilot, lambda: len(orch.called("send")) == 1)
        assert orch.called("send")[0].args[0] == "after"
        await wait_until(pilot, lambda: not app.busy)
        assert not rows(app, ErrorRow) and [row.text for row in rows(app, UserRow)] == ["after"]


async def test_a_route_without_the_flag_still_refuses_its_commands_as_before() -> None:
    app, orch = make(caps=Capabilities(), commands=OWN)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"/rename river", "enter")
        await wait_until(pilot, lambda: bool(rows(app, ErrorRow)))
        assert rows(app, ErrorRow)[0].text == "This session cannot run /rename from here."
        assert orch.called("run_command") == [] and orch.called("send") == []


# --- /status and /mcp ------------------------------------------------------------------------------


async def test_status_holds_each_fact_before_and_after_usage_and_the_name_once_it_changes() -> None:
    servers = (McpServer("files", "ready"), McpServer("notes", "starting"))
    app, orch = make(version="1.2.3", mcp_servers=servers)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        before = await _command(pilot, app, "/status", 0)
        for fact in ("Route", "scripted 1.2.3", "Session", "s1", "Folder", "/work", "Model", "Large (large)",
                     "Effort", "high", "Mode", "Default (default)", "Context", "not reported yet", "Limits",
                     "none reported yet", "MCP servers", "2 (/mcp lists them)"):
            assert fact in before, fact
        assert "Name" not in before

        orch.push(UsageUpdated(limits=(RateLimit("5h", 12.0, "2027-01-15T08:00:00+00:00"),
                                       RateLimit("weekly", 34.0, "2027-01-21T02:53:20+00:00"))),
                  UsageUpdated(context_used=17575, context_size=258400))
        await wait_until(pilot, lambda: app.context_left == 93)
        after = await _command(pilot, app, "/status", 1)
        assert "17,575 of 258,400 tokens used · 93% left" in after
        assert "Limit 5h" in after and "12% used, resets 2027-01-15T08:00:00+00:00" in after
        assert "Limit weekly" in after and "34% used" in after  # a context-only update keeps the windows
        assert "not reported yet" not in after

        orch.push(dataclasses.replace(orch.ready, name="river notes"))
        await wait_until(pilot, lambda: app.ready is not None and app.ready.name == "river notes")
        named = await _command(pilot, app, "/status", 2)
        assert "Name" in named and "river notes" in named
        assert orch.called("send") == []


async def test_mcp_lists_the_servers_and_their_states_or_says_there_are_none() -> None:
    servers = (McpServer("files", "ready"), McpServer("notes", "failed"))
    app, orch = make(mcp_servers=servers)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        shown = await _command(pilot, app, "/mcp", 0)
        lines = shown.splitlines()
        assert "MCP servers" in lines[0]
        assert [line.split() for line in lines[1:]] == [["files", "ready"], ["notes", "failed"]]
    bare, _ = make()
    async with bare.run_test(size=SIZE) as pilot:
        await started(pilot, bare)
        assert NO_MCP in await _command(pilot, bare, "/mcp", 0)


async def test_on_a_route_that_passes_commands_through_status_and_mcp_are_the_screens_own() -> None:
    """Claude Code (`slash_passthrough`) lists no `/status` or `/mcp` on its stream-json route; the screen's own
    run, and win even over a route command of the same name. Nothing is sent to the agent."""
    app, orch = make(caps=CAPS, commands=(SlashCommand("status", "the agent's own"), SlashCommand("review")))
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        assert "Session" in await _command(pilot, app, "/status", 0)
        assert NO_MCP in await _command(pilot, app, "/mcp", 1)
        await pilot.press(*"/stat")
        await wait_until(pilot, lambda: app.menu.is_open)
        assert [(item.name, item.source) for item in app.menu.items] == [("status", "app")]
        assert orch.called("send") == [] and orch.called("run_command") == []


# --- the session to reopen ---------------------------------------------------------------------------


async def test_the_session_to_reopen_is_one_with_a_conversation_on_a_route_that_can_reopen() -> None:
    caps = dataclasses.replace(CAPS, resume=True)
    app, orch = make([RUNNING], caps=caps)
    async with app.run_test(size=SIZE) as pilot:
        assert app.session_to_reopen() is None  # not started
        await started(pilot, app)
        assert app.session_to_reopen() is None  # no turn yet: nothing saved to reopen
        await pilot.press(*"hello", "enter")
        await wait_until(pilot, lambda: app.turns_started == 1 and not app.busy)
        assert app.session_to_reopen() == "s1"

    asked = ChatApp(ScriptedOrchestrator(ready(caps)), SessionOptions(cwd="/work", resume="s1"), tick=0.02)
    async with asked.run_test(size=SIZE) as pilot:
        await started(pilot, asked)
        assert asked.session_to_reopen() == "s1"  # reopened by id: it exists

    found = ScriptedOrchestrator(ready(caps), history=SessionHistory((PastTurn((UserMessage("earlier"),)),)))
    shown = ChatApp(found, SessionOptions(cwd="/work", continue_last=True), tick=0.02)
    async with shown.run_test(size=SIZE) as pilot:
        await started(pilot, shown)
        await wait_until(pilot, lambda: shown.history_shown)
        assert shown.turns_started == 0 and shown.session_to_reopen() == "s1"  # found and shown: it exists

    cannot, _ = make([RUNNING], caps=dataclasses.replace(CAPS, resume=False))
    async with cannot.run_test(size=SIZE) as pilot:
        await started(pilot, cannot)
        await pilot.press(*"hello", "enter")
        await wait_until(pilot, lambda: cannot.turns_started == 1 and not cannot.busy)
        assert cannot.session_to_reopen() is None

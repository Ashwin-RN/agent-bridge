"""The screen's `/mcp add` and `/mcp remove` (contract rule 16), and print mode's refusal of them. Driven headless
with Textual's pilot against `ScriptedOrchestrator`; no agent CLI starts and no test sleeps for a fixed time.

The typed line may hold secret values: every path is checked against the history file's bytes and the scripted
route's calls, so it is never saved, queued, drawn or sent."""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest
from test_chat_app import ASK, CAPS, SIZE, plain, ready, rows, started, wait_until
from test_chat_print import go, turn
from test_chat_print import ready as print_ready

from agent_bridge.chat import mcp_edit, theme
from agent_bridge.chat.app import (
    MCP_APPROVAL,
    MCP_CHANGE,
    MCP_ENDED,
    MCP_GONE,
    MCP_NO_EDIT,
    MCP_NOT_DONE,
    MCP_ONE_PLACE,
    MCP_REPLACES,
    MCP_STARTING,
    ChatApp,
)
from agent_bridge.chat.contract import (
    CallFailed,
    Capabilities,
    Choice,
    McpChange,
    McpChanged,
    McpChangeReady,
    SessionEnded,
    SessionOptions,
    TurnEnded,
    TurnStarted,
)
from agent_bridge.chat.printmode import MCP_EDIT_REFUSED
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.chat.transcript import ErrorRow, NoticeRow, UserRow

SECRET = "s3cret-value"
ADD = f"/mcp add --env TOKEN={SECRET} probe npx -y pkg"
SCOPES = (Choice("user", "User"), Choice("project", "Project"))
EDIT = dataclasses.replace(CAPS, mcp_edit=True, mcp_scopes=SCOPES)


@pytest.fixture(autouse=True)
def _state_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    state = tmp_path / "state"
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(state))
    return state


def _history(state: Path) -> bytes:
    path = state / "chat" / "history.jsonl"
    return path.read_bytes() if path.exists() else b""


def _make(turns=None, *, caps: Capabilities = EDIT, first_message: str | None = None,
          **kw) -> tuple[ChatApp, ScriptedOrchestrator]:
    orch = ScriptedOrchestrator(ready(caps), turns or [], **kw)
    app = ChatApp(orch, SessionOptions(cwd="/work"), tick=0.02, first_message=first_message)
    return app, orch


def _notices(app: ChatApp) -> list[str]:
    return [plain(row).split(f"{theme.RESULT}  ", 1)[-1] for row in rows(app, NoticeRow)]


def _errors(app: ChatApp) -> list[str]:
    return [plain(row) for row in rows(app, ErrorRow)]


def _never_sent(app: ChatApp, orch: ScriptedOrchestrator, state: Path) -> None:
    """The typed line went nowhere: not to the agent, the history, the queue or a row."""
    assert not orch.called("send") and not orch.called("steer") and not orch.called("run_command")
    assert SECRET.encode() not in _history(state)
    assert not any(SECRET in item for item in app.queue)
    assert not any(SECRET in row.text for row in rows(app, UserRow))
    for kind in (NoticeRow, ErrorRow):
        assert not any(SECRET in plain(row) for row in rows(app, kind))


async def _type(pilot, text: str) -> None:
    await pilot.press(*text, "enter")


async def _asked(pilot, app: ChatApp) -> None:
    await wait_until(pilot, lambda: app.choice.is_open and app.choice.purpose == MCP_CHANGE)


# --- the question ---------------------------------------------------------------------------------------------------


async def test_add_asks_with_no_first_and_enter_on_no_changes_nothing(_state_dir: Path) -> None:
    app, orch = _make(mcp_replaces=True)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await _type(pilot, ADD)
        await _asked(pilot, app)
        (call,) = orch.called("prepare_mcp_change")
        assert call.args[0] == McpChange("add", "probe", command="npx", args=("-y", "pkg"), env=(("TOKEN", SECRET),))
        assert [item.label for item in app.choice.items] == ["No", "Yes, do it"] and app.choice.selected == 0
        assert _notices(app)[-1].splitlines()[-1] == MCP_REPLACES
        assert app.prompt.text == ""
        await pilot.press("enter")
        await wait_until(pilot, lambda: MCP_NOT_DONE in _notices(app))
        assert not orch.called("apply_mcp_change") and not app.choice.is_open
        _never_sent(app, orch, _state_dir)


async def test_yes_applies_once_and_shows_the_outcome(_state_dir: Path) -> None:
    app, orch = _make(mcp_done=("Added stdio MCP server probe to user config", "It loads in the next session."))
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await _type(pilot, ADD)
        await _asked(pilot, app)
        assert MCP_REPLACES not in "\n".join(_notices(app))  # the route did not say it replaces one
        await pilot.press("down", "enter", "enter")
        await wait_until(pilot, lambda: any("Added stdio MCP server probe" in n for n in _notices(app)))
        assert [c.args[0] for c in orch.called("apply_mcp_change")] == ["mcp-1"]
        _never_sent(app, orch, _state_dir)


async def test_a_digit_picks_nothing_and_esc_is_no(_state_dir: Path) -> None:
    app, orch = _make()
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await _type(pilot, "/mcp remove probe")
        await _asked(pilot, app)
        await pilot.press("2", "1")
        assert app.choice.is_open and not orch.called("apply_mcp_change")
        await pilot.press("escape")
        await wait_until(pilot, lambda: MCP_NOT_DONE in _notices(app))
        assert not orch.called("apply_mcp_change") and not orch.called("interrupt")


async def test_a_second_apply_of_one_id_is_refused_by_the_route() -> None:
    orch = ScriptedOrchestrator(ready(EDIT), [])
    await orch.start(SessionOptions(cwd="/work"))
    await orch.prepare_mcp_change(McpChange("remove", "probe"))
    await orch.apply_mcp_change("mcp-1")
    with pytest.raises(Exception, match="no longer waiting"):
        await orch.apply_mcp_change("mcp-1")


# --- every path keeps the line --------------------------------------------------------------------------------------


async def test_while_a_turn_runs_it_is_refused_and_left_in_the_box(_state_dir: Path) -> None:
    app, orch = _make([[TurnStarted("t1"), ASK, TurnEnded("t1")]])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await _type(pilot, "go")
        await wait_until(pilot, lambda: app.approval.is_open)
        app.approval.close()
        app._restore_prompt()
        await _type(pilot, ADD)
        await wait_until(pilot, lambda: mcp_edit.MCP_TURN in _notices(app))
        assert app.prompt.text == ADD and app.queue == []
        assert not orch.called("prepare_mcp_change")
        assert [c.args[0] for c in orch.called("send")] == ["go"]
        assert SECRET.encode() not in _history(_state_dir)


async def test_the_message_from_the_command_line_is_never_saved_or_sent(_state_dir: Path) -> None:
    app, orch = _make(first_message=ADD)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await _asked(pilot, app)
        assert orch.called("prepare_mcp_change")
        _never_sent(app, orch, _state_dir)


async def test_a_line_that_does_not_parse_shows_the_usage(_state_dir: Path) -> None:
    app, orch = _make()
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await _type(pilot, f"/mcp add --env TOKEN={SECRET} probe")
        await wait_until(pilot, lambda: mcp_edit.USAGE in _notices(app))
        assert len(mcp_edit.USAGE.splitlines()) == 2
        assert not orch.called("prepare_mcp_change")
        _never_sent(app, orch, _state_dir)


async def test_any_case_and_spacing_is_kept_from_the_agent(_state_dir: Path) -> None:
    app, orch = _make()
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await _type(pilot, f"  /MCP   Add --env TOKEN={SECRET} probe npx")
        await _asked(pilot, app)
        _never_sent(app, orch, _state_dir)


async def test_a_route_without_the_capability_refuses_with_one_line(_state_dir: Path) -> None:
    app, orch = _make(caps=CAPS)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await _type(pilot, ADD)
        await wait_until(pilot, lambda: any(MCP_NO_EDIT in e for e in _errors(app)))
        assert not orch.called("prepare_mcp_change")
        _never_sent(app, orch, _state_dir)


async def test_scopes_are_checked_with_the_routes_words() -> None:
    app, orch = _make()
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await _type(pilot, "/mcp remove --scope global probe")
        await wait_until(pilot, lambda: "--scope takes one of: user, project." in _notices(app))
        await _type(pilot, "/mcp remove --scope project probe")
        await _asked(pilot, app)
        assert orch.called("prepare_mcp_change")[0].args[0].scope == "project"
    app, orch = _make(caps=dataclasses.replace(EDIT, mcp_scopes=()))
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await _type(pilot, "/mcp remove --scope user probe")
        await wait_until(pilot, lambda: MCP_ONE_PLACE in _notices(app))
        assert not orch.called("prepare_mcp_change")


async def test_before_the_session_is_ready_it_is_refused(_state_dir: Path) -> None:
    app, orch = _make()
    async with app.run_test(size=SIZE) as pilot:
        app.ready = None  # as before the first SessionReady
        app.post_message(app.prompt.Submitted(app.prompt, ADD))
        await wait_until(pilot, lambda: MCP_STARTING in _notices(app))
        assert not orch.called("prepare_mcp_change")
        assert SECRET.encode() not in _history(_state_dir)


# --- refusals and outcomes ------------------------------------------------------------------------------------------


async def test_a_refused_prepare_and_a_refused_apply_show_their_lines() -> None:
    app, orch = _make(mcp_prepare_fails="MCP server probe already exists in user config")
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await _type(pilot, ADD)
        await wait_until(pilot, lambda: any("already exists" in e for e in _errors(app)))
        assert not app.choice.is_open
    app, orch = _make(mcp_apply_fails="No MCP server named \"probe\" in user scope")
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await _type(pilot, "/mcp remove probe")
        await _asked(pilot, app)
        await pilot.press("down", "enter")
        await wait_until(pilot, lambda: any("No MCP server named" in e for e in _errors(app)))


async def test_a_reserved_name_is_refused_with_its_line() -> None:
    app, orch = _make()
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await _type(pilot, "/mcp remove agent-bridge")
        await wait_until(pilot, lambda: any(mcp_edit.RESERVED in e for e in _errors(app)))
        assert not app.choice.is_open


async def test_a_switch_while_asking_closes_the_box_and_a_late_outcome_shows_nothing() -> None:
    app, orch = _make(mcp_hold=True)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await _type(pilot, ADD)
        await wait_until(pilot, lambda: orch.called("prepare_mcp_change"))
        orch.push(McpChangeReady("mcp-1", ("line",)))
        await _asked(pilot, app)
        orch.push(dataclasses.replace(orch.ready, session_id="s2"))
        await wait_until(pilot, lambda: MCP_GONE in _notices(app))
        assert not app.choice.is_open
        count = len(_notices(app))
        orch.push(McpChanged("mcp-1", ("late",)), CallFailed(mcp_edit.APPLY, "late failure"))
        orch.push(McpChangeReady("mcp-1", ("late ready",)))
        await pilot.pause(0.2)
        assert len(_notices(app)) == count and not _errors(app) and not app.choice.is_open
        assert not orch.called("apply_mcp_change")


async def test_the_session_ending_while_asking_closes_the_box() -> None:
    app, orch = _make(mcp_hold=True)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await _type(pilot, "/mcp remove probe")
        await wait_until(pilot, lambda: orch.called("prepare_mcp_change"))
        orch.push(McpChangeReady("mcp-1", ("line",)))
        await _asked(pilot, app)
        orch.push(SessionEnded("crashed", 1, "gone"))
        await wait_until(pilot, lambda: MCP_ENDED in _notices(app))
        assert not app.choice.is_open


async def test_an_approval_takes_the_box_s_place_and_the_change_is_not_made() -> None:
    app, orch = _make(mcp_hold=True)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await _type(pilot, "/mcp remove probe")
        await wait_until(pilot, lambda: orch.called("prepare_mcp_change"))
        orch.push(McpChangeReady("mcp-1", ("line",)))
        await _asked(pilot, app)
        orch.push(ASK)
        await wait_until(pilot, lambda: MCP_APPROVAL in _notices(app))
        assert app.approval.is_open and not orch.called("apply_mcp_change")


async def test_a_call_failed_of_another_call_is_not_taken_for_the_mcp_change() -> None:
    app, orch = _make(mcp_hold=True)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await _type(pilot, "/mcp remove probe")
        await wait_until(pilot, lambda: orch.called("prepare_mcp_change"))
        orch.push(CallFailed(mcp_edit.APPLY, "not this one"))  # no apply is on its way: nothing shown
        orch.push(CallFailed(mcp_edit.PREPARE, "Claude Code did not list its MCP servers in time."))
        await wait_until(pilot, lambda: any("did not list" in e for e in _errors(app)))
        assert not any("not this one" in e for e in _errors(app))


async def test_help_lists_the_two_forms() -> None:
    app, _ = _make()
    text = app._help_text()
    assert "/mcp add [--env KEY=VALUE]..." in text and "/mcp remove [--scope WORD] NAME" in text


# --- print mode -----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("message", [ADD, "  /MCP remove probe"])
async def test_print_mode_refuses_and_sends_nothing(message: str) -> None:
    orch = ScriptedOrchestrator(print_ready(Capabilities(mcp_edit=True)), [turn("t1")])
    result, out, err = await go(orch, message)
    assert result.code == 1 and out == ""
    assert MCP_EDIT_REFUSED in err and SECRET not in err
    assert not orch.called("send") and not orch.called("prepare_mcp_change")


async def test_print_mode_takes_the_new_events_quietly() -> None:
    orch = ScriptedOrchestrator(print_ready(), [turn("t1")])
    orch.push(McpChangeReady("mcp-9", ("x",)), McpChanged("mcp-9", ("y",)))
    result, out, err = await go(orch, "fix it")
    assert result.code == 0 and "mcp-9" not in err


async def test_while_a_switch_is_on_its_way_it_is_refused_and_left_in_the_box(_state_dir: Path) -> None:
    from agent_bridge.chat.app import MCP_SWITCHING
    from agent_bridge.chat.contract import Notice
    from agent_bridge.chat.scripted import NEW

    app, orch = _make(caps=dataclasses.replace(EDIT, sessions=True), switches={NEW: [Notice("on its way")]})
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await _type(pilot, "/clear")
        await wait_until(pilot, lambda: orch.called("new_session") and app._switching is not None)
        await _type(pilot, ADD)
        await wait_until(pilot, lambda: MCP_SWITCHING in _notices(app))
        assert app.prompt.text == ADD and not orch.called("prepare_mcp_change")
        _never_sent(app, orch, _state_dir)


async def test_a_list_opened_while_the_agent_works_out_the_change_is_never_answered_by_it() -> None:
    from agent_bridge.chat.app import MCP_PICKER

    app, orch = _make(mcp_hold=True)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await _type(pilot, "/mcp remove probe")
        await wait_until(pilot, lambda: orch.called("prepare_mcp_change"))
        await _type(pilot, "/model")
        await wait_until(pilot, lambda: app.choice.is_open)
        purpose = app.choice.purpose
        orch.push(McpChangeReady("mcp-1", ("line",)))
        await wait_until(pilot, lambda: MCP_PICKER in _notices(app))
        assert app.choice.is_open and app.choice.purpose == purpose != MCP_CHANGE
        assert not orch.called("apply_mcp_change")


async def test_the_demo_answers_with_its_own_lines() -> None:
    from agent_bridge.chat.demo import MCP_DONE, MCP_LINES, demo_orchestrator

    orch = demo_orchestrator("/work")
    await orch.start(SessionOptions(cwd="/work"))
    assert orch.ready.capabilities.mcp_edit and [c.id for c in orch.ready.capabilities.mcp_scopes] == ["user",
                                                                                                        "project"]
    await orch.prepare_mcp_change(McpChange("remove", "probe"))
    await orch.apply_mcp_change("mcp-1")
    events = []
    async for event in orch.events():
        events.append(event)
        if isinstance(event, McpChanged):
            break
    ready = next(e for e in events if isinstance(e, McpChangeReady))
    assert len(ready.lines) == 2 and ready.lines == MCP_LINES
    assert events[-1].lines == MCP_DONE and len(MCP_DONE) == 1
    await orch.close()

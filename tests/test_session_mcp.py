"""`/mcp add` and `/mcp remove` in the conversation behind abc's window (`session.py`, `mcp_ask.py`): asked of the agent,
put to the owner, carried out or dropped, and a line that holds one never kept, queued, steered or sent. Against
`ScriptedOrchestrator`. These carry over what the old window's MCP tests checked of this side."""

import asyncio
import dataclasses
import json

import pytest

from agent_bridge.chat import mcp_ask, mcp_edit, session as session_mod
from agent_bridge.chat.contract import (
    ApprovalOption, ApprovalRequested, Call, CallFailed, Choice, GivenBack, McpChange, McpChanged, McpChangeReady, Notice,
    OrchestratorError, SessionEnded, SessionReady, SteerReturned, TurnEnded, TurnStarted, UserMessage)
from agent_bridge.chat.history import History
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.chat.session import Session
from agent_bridge.chat.settings import Settings
from test_session import Starter, Window, make, ready, sent, turn  # noqa: F401 - `make` is a fixture

SECRET = "s3cret-value"
ADD = f"/mcp add --env TOKEN={SECRET} probe npx -y pkg"
MIXED = f"please look\n{ADD}"
BROKEN = f"/mcp\nadd --env TOKEN={SECRET} probe npx -y pkg"  # a line break between the command and its word
SCOPES = (Choice("user", "User"), Choice("project", "Project"))
OPTIONS = (ApprovalOption("yes", "Yes", "allow_once"), ApprovalOption("no", "No", "reject_once"))
ASK = ApprovalRequested("r1", "tool", "Run", OPTIONS, tool="Bash", input={"command": "ls"})


def editing(**caps):
    return ready(**{"mcp_edit": True, "mcp_scopes": SCOPES, **caps})


def calls(agent, name):
    return [call.args for call in agent.calls if call.name == name]


def never_kept(one, agent, tmp_path):
    """Nothing of the line was kept, queued, steered, sent or shown as a message."""
    assert sent(agent) == [] and not calls(agent, "steer") and one.queue == []
    assert not [e for e in one.history.entries if SECRET in e]
    path = tmp_path / "history.jsonl"
    assert not path.exists() or SECRET not in path.read_text(encoding="utf-8")


async def started(make, tmp_path, agent, **asked):
    one, window = await make(Starter(tmp_path, claude=[agent]), **asked)
    await window.until(SessionReady)
    return one, window


async def refused(one, text):
    with pytest.raises(OrchestratorError) as caught:
        await one.submit(text)
    return str(caught.value)


# --- a change asked, then made or not ---


async def test_add_is_asked_with_its_title_and_no_changes_nothing(make, tmp_path):
    agent = ScriptedOrchestrator(editing(), mcp_replaces=True)
    one, window = await started(make, tmp_path, agent)
    assert await one.submit(ADD) is False
    asked = await window.until(McpChangeReady)
    (change,), = calls(agent, "prepare_mcp_change")
    assert change == McpChange("add", "probe", command="npx", args=("-y", "pkg"), env=(("TOKEN", SECRET),))
    assert asked.lines[0] == mcp_ask.TITLE["add"].format(name="probe") and asked.lines[-1] == mcp_ask.REPLACES
    await one.drop_mcp_change(asked.change_id)
    await window.until(Notice(mcp_ask.NOT_DONE))
    assert not calls(agent, "apply_mcp_change")
    never_kept(one, agent, tmp_path)
    await one.close()


async def test_yes_applies_once_and_the_outcome_is_told(make, tmp_path):
    done = ("Added stdio MCP server probe to user config", "It loads in the next session.")
    agent = ScriptedOrchestrator(editing(), mcp_done=done)
    one, window = await started(make, tmp_path, agent)
    await one.submit(ADD)
    asked = await window.until(McpChangeReady)
    assert mcp_ask.REPLACES not in asked.lines  # the route did not say it replaces one
    await one.apply_mcp_change(asked.change_id)
    assert (await window.until(McpChanged)).lines == done
    with pytest.raises(OrchestratorError, match=mcp_ask.NOT_ASKED):
        await one.apply_mcp_change(asked.change_id)
    assert calls(agent, "apply_mcp_change") == [(asked.change_id,)]
    never_kept(one, agent, tmp_path)
    await one.close()


async def test_any_case_and_spacing_is_taken_and_a_scope_is_checked_with_the_routes_words(make, tmp_path):
    agent = ScriptedOrchestrator(editing())
    one, window = await started(make, tmp_path, agent)
    assert await refused(one, "/mcp remove --scope global probe") == mcp_ask.SCOPES.format(scopes="user, project")
    assert not calls(agent, "prepare_mcp_change")
    await one.submit(f"  /MCP   Add --env TOKEN={SECRET} probe npx")
    asked = await window.until(McpChangeReady)
    await one.drop_mcp_change(asked.change_id)
    await one.submit("/mcp remove --scope project probe")
    await window.until(McpChangeReady, 2)
    assert [args[0].scope for args in calls(agent, "prepare_mcp_change")] == [None, "project"]
    never_kept(one, agent, tmp_path)
    await one.close()
    one_place = ScriptedOrchestrator(editing(mcp_scopes=()))
    two, window = await started(make, tmp_path, one_place)
    assert await refused(two, "/mcp remove --scope user probe") == mcp_ask.ONE_PLACE
    assert not calls(one_place, "prepare_mcp_change")
    await two.close()


@pytest.mark.parametrize("text, line", [
    (f"/mcp add --env TOKEN={SECRET} probe", None),  # no command: the parser's own line, then the usage
    (f"/mcp add --token{SECRET} probe npx", f"{mcp_edit.UNKNOWN_OPTION}\n{mcp_edit.USAGE}"),
    ("/mcp add web https://user:Ab9/xYz+Qw==@h.example/mcp", f"{mcp_edit.URL_AT}\n{mcp_edit.USAGE}"),
])
async def test_a_line_that_cannot_be_a_change_says_why_and_shows_none_of_its_words(make, tmp_path, text, line):
    agent = ScriptedOrchestrator(editing())
    one, window = await started(make, tmp_path, agent)
    said = await refused(one, text)
    if line is None:
        assert said.endswith(mcp_edit.USAGE) and len(said.splitlines()) > len(mcp_edit.USAGE.splitlines())
    else:
        assert line in said
    assert SECRET not in said and "Ab9" not in said
    assert not calls(agent, "prepare_mcp_change") and one.history.entries == []
    never_kept(one, agent, tmp_path)
    await one.close()


async def test_a_reserved_name_is_refused_with_its_line_and_nothing_is_asked(make, tmp_path):
    agent = ScriptedOrchestrator(editing())
    one, window = await started(make, tmp_path, agent)
    assert mcp_edit.RESERVED in await refused(one, "/mcp remove agent-bridge")  # the route's check (rule 16)
    assert not window.of(McpChangeReady) and one.mcp.stage is None
    await one.close()


@pytest.mark.parametrize("text", ["/mcp/server.py crashes on start, why?", "/mcp.json has two servers of one name",
                                  f"/mcp ad --env TOKEN={SECRET} probe npx"])
async def test_another_word_after_mcp_is_refused_with_the_usage_alone_and_nothing_goes(make, tmp_path, text):
    agent = ScriptedOrchestrator(editing(), [turn()])
    one, window = await started(make, tmp_path, agent)
    assert await refused(one, text) == mcp_edit.USAGE  # the window keeps the text for the owner to put right
    assert not calls(agent, "prepare_mcp_change") and one.history.entries == [] and not window.of(UserMessage)
    never_kept(one, agent, tmp_path)
    await one.close()


@pytest.mark.parametrize("text", [MIXED, BROKEN])
async def test_a_message_that_holds_an_mcp_line_among_others_is_refused_and_never_goes(make, tmp_path, text):
    agent = ScriptedOrchestrator(editing())
    one, window = await started(make, tmp_path, agent)
    assert await refused(one, text) == mcp_edit.MCP_IN_MESSAGE
    assert not calls(agent, "prepare_mcp_change")
    never_kept(one, agent, tmp_path)
    await one.close()


async def test_a_route_without_the_capability_refuses_with_one_line(make, tmp_path):
    agent = ScriptedOrchestrator(ready())
    one, window = await started(make, tmp_path, agent)
    assert await refused(one, ADD) == mcp_ask.NO_EDIT
    assert not calls(agent, "prepare_mcp_change")
    never_kept(one, agent, tmp_path)
    await one.close()


async def test_a_refused_prepare_and_a_refused_apply_are_told(make, tmp_path):
    agent = ScriptedOrchestrator(editing(), mcp_prepare_fails="MCP server probe already exists in user config")
    one, window = await started(make, tmp_path, agent)
    await one.submit(ADD)
    assert (await window.until(CallFailed)).message == "MCP server probe already exists in user config"
    assert not window.of(McpChangeReady) and one.mcp.stage is None
    await one.close()
    agent = ScriptedOrchestrator(editing(), mcp_apply_fails='No MCP server named "probe" in user scope')
    two, window = await started(make, tmp_path, agent)
    await two.submit("/mcp remove probe")
    asked = await window.until(McpChangeReady)
    await two.apply_mcp_change(asked.change_id)
    assert (await window.until(CallFailed)) == CallFailed(mcp_edit.APPLY, 'No MCP server named "probe" in user scope')
    await two.close()


async def test_a_call_failed_of_the_other_step_is_not_taken_for_the_change(make, tmp_path):
    agent = ScriptedOrchestrator(editing(), mcp_hold=True)
    one, window = await started(make, tmp_path, agent)
    await one.submit("/mcp remove probe")
    agent.push(CallFailed(mcp_edit.APPLY, "not this one"))  # no apply is on its way: nothing shown
    agent.push(CallFailed(mcp_edit.PREPARE, "Claude Code did not list its MCP servers in time."))
    await window.until(CallFailed)
    assert window.of(CallFailed) == [CallFailed(mcp_edit.PREPARE, "Claude Code did not list its MCP servers in time.")]
    await one.close()


# --- when it cannot be asked now ---


async def test_before_the_session_is_ready_it_is_refused(make, tmp_path):
    agent = ScriptedOrchestrator(editing())
    gate = asyncio.Event()
    start = agent.start

    async def later(options):
        await gate.wait()
        await start(options)

    agent.start = later
    one = Session(Starter(tmp_path, claude=[agent]), "claude", Settings(path=None), History(tmp_path / "history.jsonl"),
                  tmp_path / "state")
    Window(one)
    starting = asyncio.create_task(one.start())
    await asyncio.sleep(0.05)
    assert await refused(one, ADD) == session_mod.STARTING
    assert not calls(agent, "prepare_mcp_change")
    never_kept(one, agent, tmp_path)
    gate.set()
    await starting
    await one.close()


async def test_while_a_turn_runs_it_is_refused_never_steered_nor_queued(make, tmp_path):
    agent = ScriptedOrchestrator(editing(steer=True), [[TurnStarted("t1"), ASK, TurnEnded("t1")]])
    one, window = await started(make, tmp_path, agent)
    await one.submit("go")
    await window.until(ApprovalRequested)
    assert await refused(one, ADD) == mcp_edit.MCP_TURN
    assert await refused(one, MIXED) == mcp_edit.MCP_IN_MESSAGE
    await one.submit("one")  # steered, then given back as the owner types the line below it
    (message_id, *_), = calls(agent, "steer")
    agent.push(SteerReturned(message_id, "stopped"))
    await window.until(GivenBack("one"))
    assert await refused(one, f"one\n{ADD}") == mcp_edit.MCP_IN_MESSAGE
    assert len(calls(agent, "steer")) == 1 and sent(agent) == ["go"] and one.queue == []
    assert not calls(agent, "prepare_mcp_change")
    assert not [e for e in one.history.entries if SECRET in e]
    await one.close()


async def test_while_a_switch_is_on_its_way_it_is_refused(make, tmp_path):
    agent = ScriptedOrchestrator(editing(sessions=True))

    async def new_session():  # the new session comes later
        agent.calls.append(Call("new_session", ()))

    agent.new_session = new_session
    one, window = await started(make, tmp_path, agent)
    await one.submit("/clear")
    assert await refused(one, ADD) == session_mod.MCP_SWITCHING
    assert not calls(agent, "prepare_mcp_change")
    never_kept(one, agent, tmp_path)
    await one.close()


async def test_clear_while_a_change_is_written_is_refused_with_the_routes_line(make, tmp_path):
    agent = ScriptedOrchestrator(editing(sessions=True), mcp_hold=True)
    one, window = await started(make, tmp_path, agent)
    await one.submit("/mcp add probe node")
    agent.push(McpChangeReady("mcp-1", ("x",)))
    agent.mcp_settled()
    asked = await window.until(McpChangeReady)
    await one.apply_mcp_change(asked.change_id)
    with pytest.raises(OrchestratorError):
        await one.submit("/clear")
    assert one.switching is None
    await one.close()


# --- a change left by the session ---


async def test_a_switch_while_asking_drops_the_change_once_and_a_late_outcome_shows_nothing(make, tmp_path):
    agent = ScriptedOrchestrator(editing(), mcp_hold=True)
    one, window = await started(make, tmp_path, agent)
    await one.submit(ADD)
    agent.push(McpChangeReady("mcp-1", ("line",)))
    await window.until(McpChangeReady)
    agent.push(dataclasses.replace(agent.ready, session_id="s2"))
    await window.until(Notice(mcp_ask.GONE))
    agent.push(McpChanged("mcp-1", ("late",)), CallFailed(mcp_edit.APPLY, "late failure"),
               McpChangeReady("mcp-1", ("late ready",)), Notice("after them"))
    await window.until(Notice("after them"))
    assert len(window.of(McpChangeReady)) == 1 and not window.of(McpChanged) and not window.of(CallFailed)
    with pytest.raises(OrchestratorError, match=mcp_ask.NOT_ASKED):
        await one.apply_mcp_change("mcp-1")
    assert not calls(agent, "apply_mcp_change")
    await one.close()


async def test_the_session_ending_while_asking_drops_the_change(make, tmp_path):
    agent = ScriptedOrchestrator(editing(), mcp_hold=True)
    one, window = await started(make, tmp_path, agent)
    await one.submit("/mcp remove probe")
    agent.push(McpChangeReady("mcp-1", ("line",)))
    await window.until(McpChangeReady)
    agent.push(SessionEnded("crashed", 1, "gone"))
    await window.until(Notice(mcp_ask.ENDED))
    assert one.mcp.stage is None
    await one.close()


# --- the message from the command line, and the history ---


async def test_a_change_given_on_the_command_line_is_asked_and_never_kept_or_sent(make, tmp_path):
    agent = ScriptedOrchestrator(editing())
    one, window = await started(make, tmp_path, agent, message=ADD)
    await window.until(McpChangeReady)
    assert calls(agent, "prepare_mcp_change")
    never_kept(one, agent, tmp_path)
    await one.close()


@pytest.mark.parametrize("text, line", [(MIXED, mcp_edit.MCP_IN_MESSAGE), (BROKEN, mcp_edit.MCP_IN_MESSAGE),
                                        ("/mcp/server.py crashes on start, why?", mcp_edit.USAGE)])
async def test_a_command_line_message_that_holds_an_mcp_line_otherwise_comes_back_unsent_with_why(
        make, tmp_path, text, line):
    agent = ScriptedOrchestrator(editing(), [turn()])
    one, window = await started(make, tmp_path, agent, message=text)
    await window.until(GivenBack(text))
    assert (await window.until(CallFailed)).message == line
    assert not calls(agent, "prepare_mcp_change")
    never_kept(one, agent, tmp_path)
    await one.close()


async def test_the_history_never_offers_a_line_an_older_abc_saved_and_leaves_its_file_alone(make, tmp_path):
    path = tmp_path / "history.jsonl"
    path.write_text("".join(json.dumps({"text": t}) + "\n" for t in ("hello", MIXED, ADD)), encoding="utf-8")
    before = path.read_bytes()
    agent = ScriptedOrchestrator(editing(), [turn()])
    one, window = await started(make, tmp_path, agent)
    assert one.hello().history == ("hello",)
    await one.submit("hello")  # recalled
    await window.until(TurnEnded)
    assert SECRET not in repr(agent.calls) and path.read_bytes() == before
    await one.close()

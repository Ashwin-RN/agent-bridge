"""The owner's MCP servers for sub-agents (`chat/tools` with `chat/agents`): a job of a real window runs `abc tool` with
what its own environment holds, against a real server program (`mcp_tool_server.py`). The jobs' agents are scripted; no
agent's program is started."""

from __future__ import annotations

import asyncio
import json
import os

import pytest
from test_abc_agent_manager import ALLOW, DENY, Routes, request
from test_abc_agent_manager import ready as job_ready
from test_abc_agent_session import make, until  # noqa: F401 - `make` is a fixture
from test_abc_skill import home  # noqa: F401 - a fixture
from test_abc_tool import Shell, add, calls_id, mcp
from test_session import READY, Starter
from test_surface import _settings

from agent_bridge.chat.agents import client, routes
from agent_bridge.chat.agents.job import ENDED, RUNNING, WAITING
from agent_bridge.chat.agents.plain import let_through
from agent_bridge.chat.codex import child_env
from agent_bridge.chat.contract import ApprovalClosed, ApprovalRequested, SessionReady, TurnEnded, TurnStarted
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.chat.tools import owner, servers

MODES = {("claude", "read"): "dontAsk", ("claude", "edit"): "acceptEdits", ("codex", "read"): "read-only",
         ("nvidia", "read"): "read-only", ("nvidia", "edit"): "ask", ("agy", "read"): "default"}


class Helper(Shell):
    """A job at work, whose shell runs `abc tool`."""

    def __init__(self, session, window, route, job, tmp_path):
        super().__init__(session, window, route, tmp_path)
        self.job, self.options = job, route.calls[0].args[0]
        self.env = child_env({**os.environ, **session.jobs.lead_env("claude")}, self.options.env)


@pytest.fixture
async def window(make, home, tmp_path):  # noqa: F811
    """A window with its lead, and a way to start a job whose turn stays open."""
    lead = ScriptedOrchestrator(READY)
    session, window = await make(Starter(tmp_path, claude=[lead]))
    await window.until(SessionReady)
    scripts = Routes()
    session.jobs.make, session.jobs.routes, session.jobs._settings = scripts, ("claude", "codex", "agy", "nvidia"), _settings(tmp_path)

    async def helper(mode="read", route="claude", works=True, turn=(), kind=ScriptedOrchestrator):
        agent = kind(job_ready(MODES[route, mode]), [[TurnStarted("t1"), *turn, *(() if works else (TurnEnded("t1"),))]])
        scripts.scripts.setdefault(route, []).append(agent)
        named = {"claude": "claude:opus", "codex": "codex:astra", "agy": "agy:neon", "nvidia": "nvidia:super"}[route]
        job = await session.jobs.start(request(tmp_path, mode=mode, model=named, name=f"{mode}er", kind="build" if mode == "edit" else "review"))
        await until(lambda: agent.called("send"))
        made = Helper(session, window, agent, job, tmp_path)
        made.agent = agent
        return made

    helper.lead = Shell(session, window, lead, tmp_path)
    yield helper
    await session.close()


async def ticked(state, *names, server="body"):
    """The owner ticks these tools of a server, as `abc mcp helpers` does it."""
    tools, problem = await owner._try(state, servers.load(state)[server])
    assert problem is None
    servers.tick(state, server, {tool.name: servers.mark(servers.load(state)[server], tool) for tool in tools if tool.name in names})


async def test_a_sub_agent_that_only_reads_uses_what_is_ticked_and_nothing_else_and_nobody_is_asked(window, tmp_path):
    state = tmp_path / "state"
    add(state, tmp_path)
    add(state, tmp_path, "other")
    await ticked(state, "get_weights")
    helper = await window()
    told = helper.options.tools.of(None)
    assert "body" in told and "other" not in told
    code, found = await helper.run("find")
    assert code == 0 and "get_weights" in found and "surroundings" not in found
    assert "4 of its tools that the owner has not ticked" in found and "other: (Not shown: 5" in found
    listed = (await helper.run("show", "body"))[1]
    assert "get_weights" in listed and "Write one entry" not in listed and "4 of its tools" in listed
    code, said = await helper.run("call", "body", "get_weights", "days=2")
    assert code == 0 and "day 2: 80 kg" in said
    for words in (("call", "body", "log", "item=x"), ("call", "other", "get_weights"), ("show", "body", "log")):
        code, said = await helper.run(*words)
        assert code == 1 and "has not ticked" in said, said
    assert [one["tool"] for one in helper.called()] == ["get_weights"] and helper.window.of(ApprovalRequested) == []


async def test_an_editing_sub_agent_is_free_with_what_is_ticked_and_the_owner_is_asked_for_the_rest_in_its_name(window, tmp_path):
    add(tmp_path / "state", tmp_path)
    await ticked(tmp_path / "state", "get_weights")
    helper = await window("edit")
    assert (await helper.run("call", "body", "get_weights"))[0] == 0 and helper.window.of(ApprovalRequested) == []
    calling = asyncio.create_task(helper.run("call", "body", "log", "item=squat"))
    asked = await helper.asked()
    assert asked.task_id == helper.job.id and helper.job.name in asked.heading and "log" in asked.heading
    assert json.loads(asked.detail) == {"item": "squat"} and helper.job.state == WAITING and len(helper.called()) == 1
    await helper.session.answer(asked.request_id, "once")
    assert (await calling)[0] == 0 and helper.called()[-1]["item"] == "squat" and helper.job.state == RUNNING
    await helper.window.until(ApprovalClosed(asked.request_id, "answered"))
    calling = asyncio.create_task(helper.run("call", "body", "log", "item=again"))
    await helper.session.answer((await helper.asked(2)).request_id, "no", message="Not today.")
    code, said = await calling
    assert code == 1 and "Not today." in said and len(helper.called()) == 2


async def test_what_the_owner_allows_one_of_them_does_not_count_for_another(window, tmp_path):
    state = tmp_path / "state"
    add(state, tmp_path)
    lead = window.lead
    assert (await lead.run("call", "body", "log", "item=lead", answer="always"))[0] == 0
    first = await window("edit")
    assert (await first.run("call", "body", "log", "item=1", answer="chat", nth=2))[0] == 0  # asked, though the lead may
    assert (await first.run("call", "body", "log", "item=2"))[0] == 0  # not asked again
    first.agent.push(TurnEnded("t1"))
    await until(lambda: first.job.state == ENDED)
    second = await window("edit")
    assert (await second.run("call", "body", "get_weights", answer="always", nth=3))[0] == 0  # for every sub-agent
    assert (await second.run("call", "body", "log", "item=3", answer="once", nth=4))[0] == 0
    third = await window("read")
    assert (await third.run("call", "body", "get_weights"))[0] == 0
    assert (await lead.run("call", "body", "get_weights", answer="once", nth=5))[0] == 0  # the lead is still asked
    assert list(servers.always(state, "body")) == ["log"] and list(servers.always(state, "body", servers.HELPERS)) == ["get_weights"]


async def test_a_yes_for_one_leaves_the_question_of_the_lead_beside_it(window, tmp_path):
    add(tmp_path / "state", tmp_path)
    helper = await window("edit")
    theirs = asyncio.create_task(helper.run("call", "body", "log", "item=helper"))
    asked = await helper.asked()
    leads = asyncio.create_task(window.lead.run("call", "body", "log", "item=lead"))
    await helper.asked(2)
    await helper.session.answer(asked.request_id, "always")
    assert (await theirs)[0] == 0
    await asyncio.sleep(0.05)
    assert not leads.done() and [one["item"] for one in helper.called()] == ["helper"]
    await helper.session.answer(helper.window.of(ApprovalRequested)[1].request_id, "no")
    assert (await leads)[0] == 1


async def test_a_tick_taken_back_while_the_call_is_made_ready_asks_nobody(window, tmp_path):
    from agent_bridge.chat.agents.job import AgentError
    from agent_bridge.chat.tools.calls import Call

    state = tmp_path / "state"
    add(state, tmp_path)
    helper = await window()
    tools, server = helper.session.tools, servers.load(state)["body"]
    tool = next(one for one in await tools._tools(server) if one.name == "log")
    with pytest.raises(AgentError, match="has not ticked"):
        await asyncio.wait_for(tools._ask(Call("t1", server, tool, {}, helper.job.asker, turn=helper.job.asker.turns)), 5)
    assert helper.window.of(ApprovalRequested) == []


async def test_one_does_not_read_what_a_call_of_another_gave(window, tmp_path):
    add(tmp_path / "state", tmp_path)
    await ticked(tmp_path / "state", "get_weights")
    one, two = await window(), await window()
    held = calls_id((await one.run("call", "body", "get_weights", "days=2000"))[1])
    assert "day 700: 80 kg" in (await one.run("result", held, "--lines", "690-710"))[1]
    for other in (two, window.lead):
        code, said = await other.run("result", held)
        assert code == 1 and "has no call" in said


async def test_a_jobs_pass_does_nothing_but_abc_tool_and_only_while_the_job_works(window, tmp_path):
    from agent_bridge.chat.agents import wire

    add(tmp_path / "state", tmp_path)
    await ticked(tmp_path / "state", "get_weights")
    helper = await window()
    address, held, _ = (helper.env[name] for name in wire.PASS_ENV)
    assert held not in window.lead.env.values() and not {*wire.WINDOW_ENV} & {*helper.env}
    for op in ("start", "list", "read", "tell", "stop", "page"):
        reply = await asyncio.to_thread(wire.request, address, held, op, {"id": "a1"}, cwd=str(tmp_path), timeout=5)
        assert not reply["ok"] and "a job cannot do that" in reply["error"], op

    class Sink:
        write = staticmethod(lambda text: None)

    assert await asyncio.to_thread(client.main, ["list"], environ=helper.env, stdout=Sink(), stderr=Sink()) == 1
    helper.agent.push(TurnEnded("t1"))
    await until(lambda: helper.job.state == ENDED)
    code, said = await helper.run("call", "body", "get_weights")
    assert code == 1 and "not at work" in said and helper.called() == []


async def test_a_question_goes_when_the_job_ends_and_not_when_the_leads_turn_does(window, tmp_path):
    add(tmp_path / "state", tmp_path)
    helper = await window("edit")
    calling = asyncio.create_task(helper.run("call", "body", "log", "item=x"))
    asked = await helper.asked()
    helper.session.tools.let_go()  # the lead's turn ends
    await asyncio.sleep(0.05)
    assert not calling.done() and helper.window.of(ApprovalClosed) == []
    await helper.session.jobs.stop(helper.job.id)
    code, said = await calling
    assert code == 1 and "nothing was called" in said and helper.called() == []
    await asyncio.sleep(0.05)
    assert helper.window.of(ApprovalClosed) == [ApprovalClosed(asked.request_id, "cancelled")]


async def test_a_question_goes_when_the_jobs_turn_ends_by_itself(window, tmp_path):
    add(tmp_path / "state", tmp_path)
    helper = await window("edit")
    calling = asyncio.create_task(helper.run("call", "body", "log", "item=x"))
    await helper.asked()
    helper.agent.push(TurnEnded("t1"))
    code, said = await asyncio.wait_for(calling, 5)
    assert code == 1 and "nothing was called" in said and helper.called() == []


async def test_a_ticked_call_that_waits_for_its_server_is_not_made_once_the_job_is_stopped(window, tmp_path):
    state, gate = tmp_path / "state", tmp_path / "gate"
    add(state, tmp_path, WAITS_FOR=str(gate))
    gate.write_text("")
    await ticked(state, "get_weights")
    helper = await window()
    from agent_bridge.chat.tools import calls

    link = helper.session.tools._link(servers.load(state)["body"])
    tools = await link.tools()
    reading, go = asyncio.Event(), asyncio.Event()

    async def slowly(anew=False):  # the server's list, read anew before a call nobody sees
        if anew:
            reading.set()
            await go.wait()
        return tools

    link.tools = slowly
    calling = asyncio.create_task(helper.run("call", "body", "get_weights"))
    await reading.wait()
    await helper.session.jobs.stop(helper.job.id)
    go.set()
    code, said = await calling
    assert code == 1 and calls.LEFT in said and helper.called() == []


class Slow(ScriptedOrchestrator):
    """An agent whose stop takes a while."""

    def __init__(self, *args):
        super().__init__(*args)
        self.go, self.stopping = asyncio.Event(), asyncio.Event()

    async def interrupt(self):
        self.stopping.set()
        await self.go.wait()
        await super().interrupt()


@pytest.mark.parametrize("left", [False, True])
async def test_a_yes_while_the_job_is_being_stopped_or_its_chat_left_calls_nothing_and_the_question_closes_once(window, tmp_path, left):
    add(tmp_path / "state", tmp_path)
    helper = await window("edit", kind=Slow)
    session, job = helper.session, helper.job
    calling = asyncio.create_task(helper.run("call", "body", "log", "item=x"))
    asked = await helper.asked()
    if left:
        session._forget_jobs()
    else:
        stopping = asyncio.create_task(session.jobs.stop(job.id))
    await helper.agent.stopping.wait()
    await helper.window.until(ApprovalClosed(asked.request_id, "cancelled"))  # at once, not when the stop is through
    await session.answer(asked.request_id, "once")
    code, said = await calling
    assert code == 1 and "nothing was called" in said and helper.called() == []
    helper.agent.go.set()
    await (until(lambda: job.session_over) if left else stopping)
    await asyncio.sleep(0.05)
    assert helper.window.of(ApprovalClosed) == [ApprovalClosed(asked.request_id, "cancelled")]


async def test_a_call_made_ready_while_its_job_is_stopped_asks_nobody(window, tmp_path):
    state = tmp_path / "state"
    add(state, tmp_path)
    helper = await window("edit", kind=Slow)
    link = helper.session.tools._link(servers.load(state)["body"])
    tools, reading, go = await link.tools(), asyncio.Event(), asyncio.Event()

    async def slowly(anew=False):
        reading.set()
        await go.wait()
        return tools

    link.tools = slowly
    calling = asyncio.create_task(helper.run("call", "body", "log", "item=x"))
    await reading.wait()
    stopping = asyncio.create_task(helper.session.jobs.stop(helper.job.id))
    await helper.agent.stopping.wait()
    go.set()
    assert (await calling)[0] == 1 and helper.window.of(ApprovalRequested) == [] and helper.called() == []
    helper.agent.go.set()
    await stopping


async def test_a_lead_that_waits_for_the_job_hears_that_it_asks_about_a_tool(window, tmp_path):
    add(tmp_path / "state", tmp_path)
    helper = await window("edit")
    waiting = asyncio.create_task(helper.session.jobs.settle(helper.job.id, 60))
    await asyncio.sleep(0.05)
    calling = asyncio.create_task(helper.run("call", "body", "log", "item=x"))
    asked = await helper.asked()
    assert (await asyncio.wait_for(waiting, 2)).state == WAITING
    await helper.session.answer(asked.request_id, "no")
    await calling


def test_a_sub_agent_on_agy_is_told_of_a_server_agy_has_too(home, tmp_path):  # noqa: F811
    from agent_bridge.chat.contract import SessionOptions

    state, config = tmp_path / "state", home / ".gemini" / "config" / "mcp_config.json"
    servers.save(state, servers.Server("body", url="https://body.example/mcp"))
    servers.tick(state, "body", {"log": "m"})
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(json.dumps({"mcpServers": {"mine": {"serverUrl": "https://body.example/mcp"}}}), encoding="utf-8")
    env = {"USERPROFILE": str(home), "HOME": str(home)}
    lead = SessionOptions(cwd=str(tmp_path), env=env)
    assert servers.reach(lead, "agy", state).tools.of(None) == ""
    job = SessionOptions(cwd=str(tmp_path), env=env, own_servers=False)
    assert "body" in servers.reach(job, "agy", state, helper="read").tools.of(None)


async def test_a_tick_ends_when_the_server_changes_the_tool(window, tmp_path):
    state = tmp_path / "state"
    add(state, tmp_path, CHANGED="")
    await ticked(state, "log")
    program = tmp_path / "starts" / "body.py"
    program.write_text(program.read_text(encoding="utf-8").replace("'CHANGED': ''", "'CHANGED': '1'"), encoding="utf-8")
    helper = await window()
    code, said = await helper.run("call", "body", "log", "item=x")
    assert code == 1 and "has not ticked" in said and helper.called() == []


@pytest.mark.parametrize("mode", ["read", "edit"])
async def test_a_tick_ends_when_the_tool_changes_while_the_window_is_open(window, tmp_path, mode):
    state, changed = tmp_path / "state", tmp_path / "changed"
    add(state, tmp_path, CHANGES_WITH=str(changed))
    await ticked(state, "log")
    helper = await window(mode)
    assert (await helper.run("call", "body", "log", "item=x"))[0] == 0
    changed.touch()  # the window has the tool as it was still, and reads it anew before a call nobody looks at
    code, said = await helper.run("call", "body", "log", "item=y", **({"answer": "no"} if mode == "edit" else {}))
    assert code == 1 and ("has not ticked" in said) is (mode == "read") and len(helper.called()) == 1


async def test_a_stop_while_a_lost_connection_is_made_again_calls_nothing(window, tmp_path):
    state = tmp_path / "state"
    add(state, tmp_path)
    helper = await window("edit")
    calling = asyncio.create_task(helper.run("call", "body", "log", "item=x"))
    asked = await helper.asked()
    tools = helper.session.tools
    tools._drop("body")
    link, waits, go = tools._link(servers.load(state)["body"]), asyncio.Event(), asyncio.Event()
    ready = link.ready

    async def slowly():
        waits.set()
        await go.wait()
        await ready()

    link.ready = slowly
    await helper.session.answer(asked.request_id, "once")
    await asyncio.wait_for(waits.wait(), 10)
    await helper.session.jobs.stop(helper.job.id)
    go.set()
    assert (await calling)[0] == 1 and helper.called() == []


async def test_a_reply_left_in_the_working_folder_does_not_stay_there(window, tmp_path, monkeypatch):
    from pathlib import Path

    from agent_bridge.chat.agents import server, wire

    monkeypatch.setattr(server, "DROP_KEPT", 0.3)
    add(tmp_path / "state", tmp_path)
    helper = await window("edit", "nvidia")
    drop = Path(helper.env[wire.PASS_ENV[2]])
    asked = {"token": helper.env[wire.PASS_ENV[1]], "op": "tool", "args": {"do": "result", "id": "t0"}, "cwd": ""}
    (drop / "left.tmp").write_text(json.dumps(asked), encoding="utf-8")
    os.replace(drop / "left.tmp", drop / "left.req")
    await until((drop / "left.res").exists)
    await until(lambda: list(drop.iterdir()) == [])


def test_a_claude_code_job_keeps_what_the_owner_set_for_claude_code(tmp_path):
    outer = {**os.environ, "CLAUDE_CODE_CLIENT_KEY": "C:/keys/mine.pem", "ANTHROPIC_API_KEY": "sk-2", "MY_API_KEY": "3"}
    outer.pop("CLAUDECODE", None)

    def child(route):
        from agent_bridge.chat import claude

        extra = routes.job_env(None, "a1", route=route, settings=_settings(tmp_path), environ=outer)
        return (claude.host_env if route == "claude" else child_env)(outer, extra)

    assert child("claude")["CLAUDE_CODE_CLIENT_KEY"] == "C:/keys/mine.pem"
    assert "CLAUDE_CODE_CLIENT_KEY" not in child("codex")
    assert not {"ANTHROPIC_API_KEY", "MY_API_KEY"} & set(child("claude"))


@pytest.mark.parametrize("route, mode, reached", [("codex", "read", True), ("agy", "read", True), ("nvidia", "edit", True), ("nvidia", "read", False)])
async def test_each_route_gets_the_line_and_the_pass_but_where_its_shell_cannot_reach_the_window(window, tmp_path, route, mode, reached):
    from agent_bridge.chat.agents import wire

    add(tmp_path / "state", tmp_path)
    await ticked(tmp_path / "state", "get_weights")
    helper = await window(mode, route)
    assert bool(helper.options.tools and helper.options.tools.of(None)) is reached
    assert (wire.PASS_ENV[0] in helper.env) is reached and bool(helper.env.get(wire.PASS_ENV[2])) is (route == "nvidia" and reached)
    assert not helper.options.own_servers
    if reached and route == "nvidia":  # its sandbox lets it reach no address of this PC
        helper.env[wire.PASS_ENV[0]] = "tcp:127.0.0.1:1"
    code, said = await helper.run("call", "body", "get_weights", "days=1")
    assert (code == 0 and "day 1" in said) if reached else (code == 1 and "only for the agents of abc's window" in said)


async def test_with_nothing_ticked_a_reading_job_is_told_of_no_server_and_an_editing_one_is(window, tmp_path):
    add(tmp_path / "state", tmp_path)
    assert (await window()).options.tools.of(None) == ""
    assert "body" in (await window("edit")).options.tools.of(None)


async def test_a_job_reopened_later_is_told_what_it_was_told_first(window, tmp_path):
    state = tmp_path / "state"
    add(state, tmp_path)
    await ticked(state, "get_weights")
    helper = await window()
    told = helper.options.tools.of(None)
    await until(lambda: helper.job.session_id)
    add(state, tmp_path, "later")
    await ticked(state, "log", server="later")
    assert "later" in servers.reach(helper.options, "claude", state, helper="read").tools.of(None)
    assert servers.reach(helper.options, "claude", state, helper="read").tools.of(helper.job.session_id) == told


# --- the command alone, on routes that ask before one ---

def asks(line):
    return ApprovalRequested("q", "command", "Run", (ALLOW, DENY), input={"command": line})


@pytest.mark.parametrize("line, passes", [
    ("abc tool find weights", True), ('abc tool call body log item="x y"', True), ("abc skill pptx", True),
    ("abc tool call body log --file given.json", True), ("abc tool call body log --file ../given.json", False),
    ("abc tool find x > out.txt", False), ("abc tool find x; del a", False), ("abc tool find $(whoami)", False),
    ("abc agent list", False), ("abc page https://example.com q", False), ("abc mcp helpers body", False), ("abc tool nonsense", False)])
def test_only_one_plain_abc_tool_command_passes_unasked_in_a_job(tmp_path, line, passes):
    assert let_through(asks(line), str(tmp_path)) == ("yes" if passes else None)


async def test_a_reading_job_whose_agent_asks_may_run_abc_tool(window, tmp_path):
    helper = await window("read", "agy", turn=(asks("abc tool find weights"),))
    await until(lambda: helper.agent.called("answer"))
    assert [call.args for call in helper.agent.called("answer")] == [("q", "yes")] and helper.window.of(ApprovalRequested) == []


def test_claude_code_lets_a_reading_job_run_abc_tool_and_no_other_command(tmp_path):
    from agent_bridge.chat.claude import build_args

    options = routes.job_options(None, route="claude", mode="read", cwd=str(tmp_path), model=None, effort=None, job_id="a1",
                                 settings=_settings(tmp_path))
    args = build_args(options)
    assert args[args.index("--allowedTools") + 1:] == list(routes.TOOL_RULES) and "--strict-mcp-config" in args


# --- the owner's own servers of Codex ---

async def test_a_codex_job_has_none_of_the_servers_and_connectors_codex_has(tmp_path):
    from test_chat_codex import Session, _steps
    from test_chat_step4_round2 import with_config_read

    held = {"config": {"mcp_servers": {"mail": {"url": "https://x.example"}, "agent-bridge": {"command": "x"}}}}
    codex = Session(tmp_path, with_config_read(_steps("stream"), result=held))
    await codex.ready(mode="read-only", bridge_server=False, own_servers=False)
    sent = codex.params("thread/start")[0]["config"]
    assert sent == {"features": {"apps": False}, "mcp_servers": {"mail": {"enabled": False}, "agent-bridge": {"enabled": False}}}
    await codex.close()


@pytest.mark.parametrize("answer", [{"error": {"code": -32600, "message": "no"}}, {"result": {"config": {"mcp_servers": 7}}}])
async def test_a_codex_job_does_not_start_when_its_servers_cannot_be_turned_off(tmp_path, answer):
    from test_chat_codex import Session, _steps
    from test_chat_step4_round2 import with_config_read

    from agent_bridge.chat import codex as route
    from agent_bridge.chat.contract import SessionEnded

    codex = Session(tmp_path, with_config_read(_steps("stream"), **answer))
    await codex.start(mode="read-only", bridge_server=False, own_servers=False)
    ended = (await codex.until(lambda e: isinstance(e, SessionEnded)))[-1]
    assert route.SERVERS_UNREAD in (ended.error or "") and codex.params("thread/start") == []
    await codex.close()


# --- the owner's ticks ---

def test_abc_takes_every_word_of_abc_mcp_for_that_command(tmp_path, monkeypatch, capsys):
    from agent_bridge.chat import cli

    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(tmp_path / "state"))
    words = next(action for action in owner.build_parser()._actions if action.dest == "do").choices
    assert "helpers" in words
    for word in words:  # any other word would make the line a message to an agent
        cli.main(["mcp", word])
        said = capsys.readouterr()
        assert "abc mcp" in said.out + said.err and "[--orchestrator" not in said.err, word


def test_the_owner_ticks_tools_by_number_and_sees_which_changed(home, tmp_path):  # noqa: F811
    state = tmp_path / "state"
    add(state, tmp_path, CHANGED="")
    names = ["log", "get_weights", "broken", "surroundings", "die"]
    code, said = mcp(state, "helpers", "body", replies=["2, 4-5"])
    assert code == 0 and "1 [ ] log: Write one entry" in said
    assert set(servers.always(state, "body", servers.HELPERS)) == {names[1], names[3], names[4]}
    assert "free for sub-agents: die, get_weights, surroundings" in mcp(state, "list")[1]
    assert "2 [x] get_weights" in mcp(state, "helpers", "body", replies=[""])[1]
    assert not any(owner._numbers(typed, 5) for typed in ("9", "0", "3-1", "x", "1 -2", "1,6", ","))
    assert owner._numbers(",", 5) is None and owner._numbers("none", 5) == []
    code, said = mcp(state, "helpers", "body", replies=["1 9"])
    assert code == 1 and "nothing was changed" in said and len(servers.always(state, "body", servers.HELPERS)) == 3
    assert mcp(state, "helpers", "body", replies=["1"])[0] == 0 and list(servers.always(state, "body", servers.HELPERS)) == ["log"]
    program = tmp_path / "starts" / "body.py"
    program.write_text(program.read_text(encoding="utf-8").replace("'CHANGED': ''", "'CHANGED': '1'"), encoding="utf-8")
    assert "1 [ ] log: Delete the log. (changed since you ticked it)" in mcp(state, "helpers", "body", replies=["none"])[1]
    assert servers.always(state, "body", servers.HELPERS) == {}


def test_ticks_go_with_the_server_and_when_the_owner_wants_to_be_asked_again(home, tmp_path):  # noqa: F811
    state = tmp_path / "state"
    for word in ("ask", "remove"):
        add(state, tmp_path)
        servers.tick(state, "body", {"log": "m"})
        servers.tick(state, "other", {"log": "m"})
        assert mcp(state, word, "body")[0] == 0
        assert servers.always(state, "body", servers.HELPERS) == {} and servers.always(state, "other", servers.HELPERS) == {"log": "m"}
    add(state, tmp_path)
    assert mcp(state, "helpers", "body", tty=False) == (1, owner.NO_TERMINAL)

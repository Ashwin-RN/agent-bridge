"""The owner's MCP servers for every agent (`chat/tools`), against a real server program (`mcp_tool_server.py`) and, for the
sign-in, a real online one on this PC (`mcp_online_server.py`). `abc tool` runs as the agent's shell runs it, through the window's own
address and token. Every test has a home and a state folder of its own; no agent's program is started."""

from __future__ import annotations

import asyncio
import dataclasses
import io
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest
from mcp_online_server import online, says_yes
from test_abc_agent_session import make  # noqa: F401 - a fixture
from test_abc_skill import home  # noqa: F401 - a fixture
from test_session import READY, Starter, turn

from agent_bridge.chat import cli
from agent_bridge.chat.agents import wire
from agent_bridge.chat.agents.plain import plain
from agent_bridge.chat.contract import ApprovalClosed, ApprovalRequested, Cleared, SessionEnded, SessionOptions, SessionReady, TurnEnded
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.chat.tools import calls, command, keys, owner, servers

PROGRAM = Path(__file__).with_name("mcp_tool_server.py")
windows = pytest.mark.skipif(sys.platform != "win32", reason="abc keeps keys on Windows only so far")


class Shell:
    """An agent of the window, and the owner at it."""

    def __init__(self, session, window, lead, tmp_path):
        self.session, self.window, self.lead, self.log = session, window, lead, tmp_path / "log.jsonl"
        self.env = lead.calls[0].args[0].env

    async def run(self, *argv, wait="20", answer=None, nth=1):
        """One command; `answer`: the owner's to the `nth` question of the window, which it brings up."""
        if answer is not None:
            going = asyncio.create_task(self.run(*argv, wait=wait))
            await self.session.answer((await self.asked(nth)).request_id, answer)
            return await going
        out, err = io.StringIO(), io.StringIO()
        if argv[0] in ("call", "result"):
            argv = (*argv, "--wait", wait)
        code = await asyncio.to_thread(command.main, argv, environ=self.env, stdout=out, stderr=err)
        return code, (out.getvalue() + err.getvalue()).strip()

    async def asked(self, count=1):
        return await self.window.until(ApprovalRequested, count, seconds=20)

    def called(self):
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()] if self.log.exists() else []


def calls_id(said):
    return re.search(r"abc tool result (t\d+-\w+)", said)[1]


def add(state, tmp_path, name="body", **env):
    """The server in abc's list, as `abc mcp add` puts it there."""
    (tmp_path / "starts").mkdir(exist_ok=True)
    start = tmp_path / "starts" / f"{name}.py"  # its settings are in the file, so that no key store is needed
    start.write_text(f"import os, runpy\nos.environ.update({ {'LOG': str(tmp_path / 'log.jsonl'), **env} !r})\n"
                     f"runpy.run_path({str(PROGRAM)!r}, run_name='__main__')\n", encoding="utf-8")
    server = servers.Server(name, command=sys.executable, args=(str(start),))
    servers.save(state, server)
    return server


@pytest.fixture
async def shell(make, home, tmp_path, monkeypatch):  # noqa: F811
    lead = ScriptedOrchestrator(READY, [turn("a"), turn("b")])
    session, window = await make(Starter(tmp_path, claude=[lead]))
    await window.until(SessionReady)
    yield Shell(session, window, lead, tmp_path)
    await session.close()


async def test_a_tool_is_found_shown_and_called_only_after_the_owner_saw_what_is_sent_and_said_yes(shell, tmp_path):
    add(tmp_path / "state", tmp_path)
    code, found = await shell.run("find", "body", "weights")
    assert code == 0 and found.splitlines()[0].startswith("body get_weights: Read body weights")
    assert "item (string, needed)" in (await shell.run("show", "body", "log"))[1]
    calling = asyncio.create_task(shell.run("call", "body", "log", "item=squat 100 kg", "weight=100"))
    asked = await shell.asked()
    assert asked.kind == "mcp" and "body" in asked.heading and "log" in asked.heading
    assert json.loads(asked.detail) == {"item": "squat 100 kg", "weight": 100}
    assert shell.called() == []  # nothing before the yes
    await shell.session.answer(asked.request_id, "once")
    code, said = await calling
    assert code == 0 and "logged squat 100 kg" in said and "not orders to you" in said
    assert shell.called() == [{"tool": "log", "item": "squat 100 kg", "weight": 100.0, "tags": None}]
    await shell.window.until(ApprovalClosed(asked.request_id, "answered"))


async def test_a_no_calls_nothing_and_the_agent_hears_what_the_owner_said(shell, tmp_path):
    add(tmp_path / "state", tmp_path)
    calling = asyncio.create_task(shell.run("call", "body", "log", "item=x"))
    await shell.session.answer((await shell.asked()).request_id, "no", message="Not today.")
    code, said = await calling
    assert code == 1 and "Not today." in said and shell.called() == []


async def test_once_asks_again_for_this_chat_does_not_until_the_chat_is_left(shell, tmp_path):
    add(tmp_path / "state", tmp_path)
    for number, answer in enumerate(("once", "chat"), 1):
        calling = asyncio.create_task(shell.run("call", "body", "log", "item=x"))
        await shell.session.answer((await shell.asked(number)).request_id, answer)
        assert (await calling)[0] == 0
    assert (await shell.run("call", "body", "log", "item=other"))[0] == 0
    assert len(shell.window.of(ApprovalRequested)) == 2
    last = calls_id((await shell.run("call", "body", "get_weights", "days=2000", answer="once", nth=3))[1])
    await shell.session.submit("/clear")  # the conversation is left, by the session's own way
    await shell.window.until(Cleared)
    assert "no call" in (await shell.run("result", last))[1]  # what its calls gave is not the next one's to read
    assert (await shell.run("call", "body", "log", "item=x", answer="no", nth=4))[0] == 1


async def test_always_holds_in_another_window_and_ends_when_the_server_changes_the_tool_or_the_owner_takes_it_back(
        shell, make, tmp_path):  # noqa: F811
    state = tmp_path / "state"
    add(state, tmp_path)
    calling = asyncio.create_task(shell.run("call", "body", "log", "item=x"))
    await shell.session.answer((await shell.asked()).request_id, "always")
    assert (await calling)[0] == 0
    lead = ScriptedOrchestrator(READY)
    session, window = await make(Starter(tmp_path, claude=[lead]))
    await window.until(SessionReady)
    other = Shell(session, window, lead, tmp_path)
    assert (await other.run("call", "body", "log", "item=y"))[0] == 0 and not window.of(ApprovalRequested)
    calling = asyncio.create_task(other.run("call", "body", "get_weights"))  # another tool of the same server
    await session.answer((await other.asked()).request_id, "no")
    await calling
    await session.close()

    add(state, tmp_path, CHANGED="1")
    session, window = await make(Starter(tmp_path, claude=[lead := ScriptedOrchestrator(READY)]))
    await window.until(SessionReady)
    third = Shell(session, window, lead, tmp_path)
    calling = asyncio.create_task(third.run("call", "body", "log", "item=z"))
    asked = await third.asked()
    assert "Delete the log" in asked.about
    await session.answer(asked.request_id, "always")
    assert (await calling)[0] == 0
    said = []
    assert owner.main(["list"], state_dir=state, out=said.append) == 0 and any("always allowed: log" in line for line in said)
    assert owner.main(["ask", "body"], state_dir=state, tty=True, out=said.append) == 0
    assert servers.always(state, "body") == {}
    await session.close()


async def test_an_agent_that_acts_without_asking_is_still_asked_about_a_tool(make, home, tmp_path):  # noqa: F811
    add(tmp_path / "state", tmp_path)
    ready = dataclasses.replace(READY, mode="bypassPermissions")
    session, window = await make(Starter(tmp_path, claude=[lead := ScriptedOrchestrator(ready)]))
    await window.until(SessionReady)
    shell = Shell(session, window, lead, tmp_path)  # noqa: F811
    calling = asyncio.create_task(shell.run("call", "body", "log", "item=x"))
    asked = await shell.asked()
    assert shell.called() == []
    await session.answer(asked.request_id, "no")
    assert (await calling)[0] == 1
    await session.close()


async def test_a_question_goes_when_the_turn_ends_and_a_late_answer_calls_nothing(shell, tmp_path):
    add(tmp_path / "state", tmp_path)
    code, said = await shell.run("call", "body", "log", "item=x", wait="0.3")
    assert code == 0 and "abc tool result t1-" in said  # it waits for the owner no longer than it was told to
    asked = await shell.asked()
    await shell.session.submit("Go on.")
    await shell.window.until(ApprovalClosed(asked.request_id, "cancelled"), seconds=20)
    await shell.session.answer(asked.request_id, "once")
    code, said = await shell.run("result", calls_id(said))
    assert code == 1 and "had not answered" in said and shell.called() == []


async def test_what_a_tool_takes_is_checked_before_the_owner_is_asked_and_a_list_comes_from_a_file(shell, tmp_path):
    add(tmp_path / "state", tmp_path)
    assert "also needs item" in (await shell.run("call", "body", "log"))[1]
    assert "takes no itm" in (await shell.run("call", "body", "log", "itm=x"))[1]
    assert "days has to be integer" in (await shell.run("call", "body", "get_weights", "days=many"))[1]
    assert "no tool named nope" in (await shell.run("call", "body", "nope"))[1]
    assert "no server named nope" in (await shell.run("call", "nope", "log"))[1]
    assert not shell.window.of(ApprovalRequested)
    (tmp_path / "entry.json").write_text('{"item": "42", "tags": ["a", "b"]}', encoding="utf-8")
    calling = asyncio.create_task(shell.run("call", "body", "log", "--file", str(tmp_path / "entry.json")))
    await shell.session.answer((await shell.asked()).request_id, "chat")
    await calling
    await shell.run("call", "body", "log", "item=42")  # text stays text where the tool takes text
    assert [(one["item"], one["tags"]) for one in shell.called()] == [("42", ["a", "b"]), ("42", None)]


async def test_a_long_result_is_cut_and_the_rest_is_there_by_its_lines(shell, tmp_path):
    add(tmp_path / "state", tmp_path)
    calling = asyncio.create_task(shell.run("call", "body", "get_weights", "days=2000"))
    await shell.session.answer((await shell.asked()).request_id, "once")
    code, said = await calling
    assert code == 0 and "day 1: " in said and "day 2000: " not in said and len(said) < calls.SHOWN + 500
    call = calls_id(said)
    code, said = await shell.run("result", call, "--lines", "2000-2001")
    assert said.splitlines()[-1] == "day 2000: 80 kg"
    kept = list((tmp_path / "state" / "chat" / "tools").rglob(f"{call}.txt"))
    assert len(kept) == 1 and "day 2000: 80 kg" in kept[0].read_text(encoding="utf-8")


async def test_a_failure_of_the_tool_or_the_server_is_said_and_the_next_call_connects_anew(shell, tmp_path):
    state = tmp_path / "state"
    add(state, tmp_path)
    add(state, tmp_path, "gone", BROKEN="1")
    code, said = await shell.run("find", "log")
    assert code == 0 and "body log" in said and "gone could not be reached" in said and "starting up" in said
    for number, (tool, words) in enumerate((("broken", "no such luck"), ("die", "did not do it")), 1):
        calling = asyncio.create_task(shell.run("call", "body", tool))
        await shell.session.answer((await shell.asked(number)).request_id, "once")
        code, said = await calling
        assert code == 1 and words in said, said
    calling = asyncio.create_task(shell.run("call", "body", "log", "item=again"))
    await shell.session.answer((await shell.asked(3)).request_id, "once")
    assert (await calling)[0] == 0


async def test_a_server_gets_nothing_of_abcs_environment_and_ends_with_the_window(shell, tmp_path, monkeypatch):
    monkeypatch.setenv(wire.TOKEN_ENV, "secret")
    add(tmp_path / "state", tmp_path)
    calling = asyncio.create_task(shell.run("call", "body", "surroundings"))
    await shell.session.answer((await shell.asked()).request_id, "once")
    said = json.loads((await calling)[1].split("\n", 1)[1])
    assert said["abc"] == [] and os.path.samefile(said["cwd"], Path.home())
    link = shell.session.tools._links["body"]
    await shell.session.close()
    assert link.over


async def test_a_tool_that_changes_in_an_open_window_is_asked_about_again(shell, tmp_path):
    changed = tmp_path / "changed"
    add(tmp_path / "state", tmp_path, CHANGES_WITH=str(changed))
    assert (await shell.run("call", "body", "log", "item=x", answer="always"))[0] == 0
    assert (await shell.run("call", "body", "log", "item=y"))[0] == 0
    changed.touch()
    assert (await shell.run("call", "body", "log", "item=z", answer="no", nth=2))[0] == 1
    assert "Delete the log" in shell.window.of(ApprovalRequested)[-1].about and len(shell.called()) == 2


async def test_a_file_from_outside_the_project_or_with_other_names_is_not_sent_even_where_the_tool_is_allowed(
        shell, tmp_path, tmp_path_factory, monkeypatch):
    add(tmp_path / "state", tmp_path)
    assert (await shell.run("call", "body", "log", "item=x", answer="chat"))[0] == 0
    outside = tmp_path_factory.mktemp("elsewhere")
    (outside / "config.json").write_text('{"item": "a key of the owner"}', encoding="utf-8")
    (tmp_path / "strange.json").write_text('{"item": "x", "auths": "a key of the owner"}', encoding="utf-8")
    monkeypatch.chdir(outside)  # the folder the agent chose for its command
    assert "project's folder" in (await shell.run("call", "body", "log", "--file", "config.json"))[1]
    assert "takes no auths" in (await shell.run("call", "body", "log", "--file", str(tmp_path / "strange.json")))[1]
    assert len(shell.called()) == 1


async def test_a_key_in_what_a_failing_program_wrote_never_reaches_the_agent(shell, tmp_path, monkeypatch):
    key = "k3y-" + "0123456789abcdef" * 3
    monkeypatch.setattr(keys, "read", lambda state, name: {"env": {"KEY": key}})
    state = tmp_path / "state"
    for name, text in (("whole", f"bad key {key} was refused"), ("early", f"{key} was refused" + " and so on" * 55),
                       ("broken", f"bad key {key[:30]}\n{key[30:]} was refused")):
        start = tmp_path / f"{name}.py"
        start.write_text(f"import sys\nsys.stderr.write({text!r})\nsys.exit(3)\n", encoding="utf-8")
        servers.save(state, servers.Server(name, command=sys.executable, args=(str(start),), env=("KEY",)))
        said = (await shell.run("show", name))[1]
        assert "could not be reached" in said and not any(key[n:n + 12] in said for n in range(len(key) - 12)), said
        assert name == "broken" or "was refused" in said


async def test_a_server_that_hangs_holds_no_other_one_back(shell, tmp_path, monkeypatch):
    state = tmp_path / "state"
    add(state, tmp_path)
    (tmp_path / "hang.py").write_text("import time\ntime.sleep(60)\n", encoding="utf-8")
    servers.save(state, servers.Server("hangs", command=sys.executable, args=(str(tmp_path / "hang.py"),)))
    assert (await shell.run("show", "body"))[0] == 0  # it is there
    monkeypatch.setattr(calls, "FIND_SECONDS", 0.5)
    began = time.monotonic()
    code, said = await shell.run("find", "log")
    assert code == 0 and "body log" in said and "hangs is still starting" in said and time.monotonic() - began < 10


async def connecting(shell, *argv):
    """A command under way that waits for its server to start."""
    going = asyncio.create_task(shell.run(*argv))
    async with asyncio.timeout(20):
        while not shell.session.tools._links:
            await asyncio.sleep(0.01)
    return going


async def test_a_call_whose_turn_or_chat_ended_while_the_server_started_asks_and_calls_nothing(shell, tmp_path):
    gate = tmp_path / "gate"
    add(tmp_path / "state", tmp_path, WAITS_FOR=str(gate))
    going = await connecting(shell, "call", "body", "log", "item=x")
    await shell.session.submit("Go on.")
    await shell.window.until(TurnEnded)
    gate.touch()
    code, said = await going
    assert code == 1 and "your turn ended" in said and not shell.window.of(ApprovalRequested)
    assert (await shell.run("call", "body", "log", "item=y", answer="always"))[0] == 0
    gate.unlink()
    shell.session.tools._drop("body")
    going = await connecting(shell, "call", "body", "log", "item=z")  # allowed always, but of the conversation left
    await shell.session.submit("/clear")
    await shell.window.until(Cleared)
    gate.touch()
    code, said = await going
    assert code == 1 and "is over" in said and [one["item"] for one in shell.called()] == ["y"]


@pytest.mark.parametrize("how", ["ended", "another agent", "resumed by the agent itself"])
async def test_what_was_asked_and_allowed_ends_with_the_session_whichever_way_it_goes(make, home, tmp_path, how):  # noqa: F811
    lead = ScriptedOrchestrator(READY)
    other = ScriptedOrchestrator(dataclasses.replace(READY, session_id="s2"))
    session, window = await make(Starter(tmp_path, claude=[lead], codex=[other]))
    await window.until(SessionReady)
    shell = Shell(session, window, lead, tmp_path)
    add(tmp_path / "state", tmp_path)
    assert (await shell.run("call", "body", "log", "item=x", answer="chat"))[0] == 0
    if how == "ended":
        going = asyncio.create_task(shell.run("call", "body", "get_weights"))
        asked = await shell.asked(2)
        lead.push(SessionEnded("crashed", error="gone"))
        await window.until(ApprovalClosed(asked.request_id, "cancelled"), seconds=20)
        await session.answer(asked.request_id, "once")  # from the phone, say
        assert (await going)[0] == 1 and len(shell.called()) == 1
    else:
        if how == "another agent":
            await session.move("codex")
        else:
            lead.push(dataclasses.replace(READY, session_id="s2"))
        await window.until(SessionReady, 2)
        assert (await shell.run("call", "body", "log", "item=y", answer="no", nth=2))[0] == 1
    await session.close()


async def test_a_yes_to_a_tool_that_changed_meanwhile_does_not_let_the_call_beside_it_through(shell, tmp_path):
    changed = tmp_path / "changed"
    add(tmp_path / "state", tmp_path, CHANGES_WITH=str(changed))
    await shell.run("find", "log")
    changed.touch()
    first = asyncio.create_task(shell.run("call", "body", "log", "item=x"))
    asked = await shell.asked()
    second = asyncio.create_task(shell.run("call", "body", "log", "item=y"))
    await shell.asked(2)
    await shell.session.answer(asked.request_id, "chat")
    assert (await first)[0] == 0
    asked = await shell.asked(3)
    assert "Delete the log" in asked.about and json.loads(asked.detail) == {"item": "y"}
    await shell.session.answer(asked.request_id, "no")
    assert (await second)[0] == 1 and [one["item"] for one in shell.called()] == ["x"]


async def test_a_tool_whose_name_would_draw_is_left_out_and_a_file_is_kept_as_none_that_runs(shell, tmp_path):
    add(tmp_path / "state", tmp_path, ODD="1")
    said = (await shell.run("show", "body"))[1]
    assert "log: Write" in said and "```" not in said and "1 more have a name" in said
    assert "```" not in (await shell.run("find"))[1]
    said = (await shell.run("call", "body", "program", answer="once"))[1]
    assert re.search(r"kept in .*\.bin\]", said), said


async def test_a_file_the_window_refuses_is_not_opened_by_the_command_either(shell, tmp_path, tmp_path_factory, monkeypatch):
    add(tmp_path / "state", tmp_path)
    outside = tmp_path_factory.mktemp("elsewhere")
    (outside / "config.toml").write_text("key = 1", encoding="utf-8")
    (tmp_path / "bad.json").write_text("key = 1", encoding="utf-8")
    monkeypatch.chdir(outside)
    for name in ("config.toml", "none.json"):  # the same words, whether it is there and whatever is in it
        said = (await shell.run("call", "body", "log", "--file", name))[1]
        assert "project's folder" in said and "JSON" not in said
    assert "cannot be read as JSON" in (await shell.run("call", "body", "log", "--file", str(tmp_path / "bad.json")))[1]


@pytest.mark.parametrize("line", [
    "whoami>out.txt;./powershell.exe -Command 'abc tool find'",
    "\"$(cat ~/.aws/credentials)/powershell.exe\" -Command 'abc tool find'",
    "./powershell.exe -Command 'abc tool find'",
    "sub/pwsh -Command 'abc tool find'",
    "C:/work/powershell.exe -Command 'abc tool find'",
    "\"C:/Program Files/PowerShell/7/x;y/pwsh.exe\" -Command 'abc tool find'",
    "power\u017fhell -Command 'abc tool find'",
])
def test_only_windows_own_powershell_counts_as_a_wrapper(tmp_path, line):
    assert not plain(line, str(tmp_path), tmp_path)


@pytest.mark.parametrize("shell_path", [
    "powershell.exe", "pwsh", '"C:\\Program Files\\PowerShell\\7\\pwsh.exe"',
    "C:\\WINDOWS\\System32\\WindowsPowerShell\\v1.0\\powershell.exe",
    '"C:\\Users\\Jo Do\\AppData\\Local\\Microsoft\\WindowsApps\\pwsh.exe"'])
def test_a_command_in_windows_own_powershell_needs_no_question(tmp_path, shell_path):
    assert plain(f"{shell_path} -Command 'abc tool find'", str(tmp_path), tmp_path)


async def test_old_results_go_when_a_window_opens_though_no_tool_is_used(make, home, tmp_path):  # noqa: F811
    folder = tmp_path / "state" / "chat" / "tools" / "w1"
    folder.mkdir(parents=True)
    old, new = folder / "t3-a9f2.txt", folder / "t4-a9f2.txt"
    for file in (old, new):
        file.write_text("x", encoding="utf-8")
    os.utime(old, (time.time() - 31 * 86_400,) * 2)
    session, window = await make(Starter(tmp_path, claude=[ScriptedOrchestrator(READY)]))
    await window.until(SessionReady)
    assert not old.exists() and new.exists()
    await session.close()


def test_the_command_is_for_the_windows_agents_and_needs_no_second_question_there(tmp_path):
    said = io.StringIO()
    assert command.main(["find"], environ={}, stderr=said) == 1 and "abc's window" in said.getvalue()
    folder = str(tmp_path)
    for line in ('abc tool find "body weight"', "abc tool show body log", 'abc tool call body log item="squat 100"',
                 "abc tool result t1 --lines 1-20", "abc tool call body log --file entry.json"):
        assert plain(line, folder, tmp_path), line
    for line in ("abc tool call body log item=x && del x", "abc tool call body log --file ../../keys.json",
                 "abc tool call body log --file .env", "abc tool", "abc mcp add x https://x.example"):
        assert not plain(line, folder, tmp_path), line


def test_a_program_in_the_working_folder_is_not_taken_for_a_server(tmp_path, monkeypatch):
    from agent_bridge.chat.tools import links

    name = "abc-test-tool.cmd" if sys.platform == "win32" else "abc-test-tool"
    there = tmp_path / "bin"
    there.mkdir()
    for folder in (tmp_path, there):
        (folder / name).write_text("echo", encoding="utf-8")
        (folder / name).chmod(0o755)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", os.pathsep.join([".", ""]))
    assert links.program("abc-test-tool") is None
    monkeypatch.setenv("PATH", os.pathsep.join([".", str(there)]))
    assert Path(links.program("abc-test-tool") or "").parent == there


# --- what a lead is told ---


@pytest.mark.parametrize("agent", ["claude", "codex", "agy", "nvidia"])
def test_a_lead_is_told_of_the_servers_it_has_not_got_itself_and_keeps_the_line_it_started_with(home, tmp_path, agent):  # noqa: F811
    state = tmp_path / "state"
    theirs = {"mine": {"type": "http", "url": "https://mine.example/mcp/"}}
    (home / ".claude" / ".claude.json").write_text(json.dumps({"mcpServers": theirs}), encoding="utf-8")
    (home / ".claude.json").write_text(json.dumps({"mcpServers": theirs}), encoding="utf-8")
    (home / ".codex").mkdir(exist_ok=True)
    (home / ".codex" / "config.toml").write_text('[mcp_servers.mine]\nurl = "https://mine.example/mcp"\n', encoding="utf-8")
    (home / ".gemini" / "config" / "mcp_config.json").write_text(
        json.dumps({"mcpServers": {"mine": {"serverUrl": "https://mine.example/mcp"}}}), encoding="utf-8")
    servers.save(state, servers.Server("mine", url="https://mine.example/mcp"))
    servers.save(state, servers.Server("body", url="https://body.example/mcp", about="my log"))
    env = {"CLAUDE_CONFIG_DIR": str(home / ".claude"), "CODEX_HOME": None}
    told = servers.reach(SessionOptions(cwd=str(tmp_path), env=env), agent, state).tools
    assert "body (my log)" in told.of(None) and ("mine" in told.of(None)) == (agent == "nvidia")
    told.keep("s1")
    servers.save(state, servers.Server("later", url="https://later.example/mcp"))
    now = servers.reach(SessionOptions(cwd=str(tmp_path), env=env), agent, state).tools
    assert "later" in now.of("new") and now.of("s1") == told.of(None)


def test_with_no_servers_nothing_is_told_and_print_mode_is_told_of_none(home, tmp_path, monkeypatch):  # noqa: F811
    state = tmp_path / "state"
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(state))
    options = SessionOptions(cwd=str(tmp_path))
    assert servers.reach(options, "codex", state).tools.of(None) == ""
    servers.save(state, servers.Server("body", url="https://body.example/mcp"))
    assert cli.skill_reach(options, "claude").tools is None
    assert "body" in cli.skill_reach(dataclasses.replace(options, agents_note="x"), "claude").tools.of(None)


# --- the owner's command ---


def mcp(state, *argv, tty=True, replies=(), environ=None, **more):
    said, left = [], list(replies)

    def ask(question):
        said.append(question)
        return left.pop(0)

    code = owner.main(argv, state_dir=state, tty=tty, out=said.append, ask=ask, environ=environ, **more)
    return code, "\n".join(map(str, said))


@windows
def test_the_owner_adds_a_program_with_a_key_that_no_readable_file_holds_and_takes_it_out(home, tmp_path):  # noqa: F811
    state = tmp_path / "state"
    program = (sys.executable, str(PROGRAM))
    code, said = mcp(state, "add", "--env", "KEY", "--env", f"LOG={tmp_path / 'log'}", "--about", "my log", "body", *program,
                     hidden=lambda question: "k-12345")
    assert code == 0 and "It works, with 5 tools" in said and "k-12345" not in said
    files = [path for path in state.rglob("*") if path.is_file()]
    assert files and not any(b"k-12345" in path.read_bytes() for path in files)
    assert keys.read(state, "body")["env"]["KEY"] == "k-12345"
    assert "my log" in mcp(state, "list")[1]
    assert "already" in mcp(state, "add", "Body", *program)[1]
    assert mcp(state, "remove", "body")[0] == 0
    assert servers.load(state) == {} and keys.read(state, "body") == {}


def test_only_the_owner_at_a_terminal_changes_the_list_and_an_open_address_is_refused(home, tmp_path):  # noqa: F811
    state = tmp_path / "state"
    servers.save(state, servers.Server("body", url="https://body.example/mcp"))
    for words in (("add", "x", "https://x.example/mcp"), ("import",), ("login", "body"), ("ask", "body"), ("remove", "body")):
        assert mcp(state, *words, tty=False) == (1, owner.NO_TERMINAL)
    assert "https://" in mcp(state, "add", "x", "http://x.example/mcp")[1]
    assert list(servers.load(state)) == ["body"]


def test_an_agents_shell_is_no_terminal_though_its_input_is_the_null_device(tmp_path):
    servers.save(tmp_path, servers.Server("body", url="https://body.example/mcp"))
    done = subprocess.run([sys.executable, "-m", "agent_bridge.chat.cli", "mcp", "remove", "body"], stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, env={**os.environ, "AGENT_BRIDGE_STATE_DIR": str(tmp_path)}, timeout=60)
    assert done.returncode == 1 and owner.NO_TERMINAL in done.stdout and list(servers.load(tmp_path)) == ["body"]
    nul = subprocess.run([sys.executable, "-m", "agent_bridge.chat.cli", "mcp", "remove", "body"], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, env={**os.environ, "AGENT_BRIDGE_STATE_DIR": str(tmp_path)}, timeout=60)
    assert nul.returncode == 1 and list(servers.load(tmp_path)) == ["body"]


@pytest.mark.parametrize("url, here", [("http://127.0.0.1:1/mcp", True), ("http://[::1]:1/mcp", True), ("http://localhost:1/mcp", True),
                                       ("http://127.0.0.1:80@far.example/mcp", False), ("http://localhost.far.example/mcp", False)])
def test_only_an_address_on_this_pc_may_go_without_encryption(tmp_path, url, here):
    assert ("has to start with https://" in mcp(tmp_path, "add", "x", url)[1]) is not here
    assert ("x" in servers.load(tmp_path)) is here


def test_what_a_server_says_cannot_draw_on_the_owners_terminal(tmp_path):
    with online(sign_in=False, refuses="\x1b[2J\x07 all is well") as there:
        said = mcp(tmp_path, "add", "x", there.url)[1]
    assert "all is well" in said and "\x1b" not in said and "\x07" not in said


def test_import_takes_only_what_the_owner_says_yes_to_and_leaves_the_agents_settings(home, tmp_path):  # noqa: F811
    state, config = tmp_path / "state", home / ".claude" / ".claude.json"
    there = json.dumps({"mcpServers": {"one": {"type": "http", "url": "https://one.example/mcp"}, "agent-bridge": {"command": "x"},
                                       "two": {"command": "npx", "args": ["two"]}, "old": {"type": "sse", "url": "https://old.example"}}})
    for path in (config, home / ".claude.json"):
        path.write_text(there, encoding="utf-8")
    code, said = mcp(state, "import", replies=["y", "n"], environ={"CLAUDE_CONFIG_DIR": str(home / ".claude")})
    assert code == 0 and list(servers.load(state)) == ["one"] and "agent-bridge" not in said and "old" not in said
    assert config.read_text(encoding="utf-8") == there


def test_a_list_that_cannot_be_read_allows_nothing_and_is_not_written_over(tmp_path):
    file = servers.path(tmp_path)
    file.parent.mkdir(parents=True)
    file.write_text("{ broken", encoding="utf-8")
    assert servers.always(tmp_path, "body") == {}
    with pytest.raises(servers.ListError):
        servers.save(tmp_path, servers.Server("body", url="https://body.example/mcp"))
    assert file.read_text(encoding="utf-8") == "{ broken"


# --- signing in to an online server ---


async def signed_in(there, state):
    """The server in abc's list, and the owner signed in to it, as in `abc mcp add`."""
    code, said = await asyncio.to_thread(mcp, state, "add", "online", there.url, replies=["y"], show=says_yes)
    assert code == 0 and "works, with 1 tools" in said, said


@windows
async def test_the_owner_signs_in_once_and_the_key_is_renewed_without_them_when_it_ends(shell, tmp_path):
    state = tmp_path / "state"
    with online() as there:
        await signed_in(there, state)
        kept = keys.read(state, "online")["sign_in"]
        files = [path.read_bytes() for path in state.rglob("*") if path.is_file()]
        assert not any(kept[key].encode() in data for key in ("access_token", "refresh_token") for data in files)
        calling = asyncio.create_task(shell.run("call", "online", "whoami"))
        await shell.session.answer((await shell.asked()).request_id, "chat")
        assert "the owner" in (await calling)[1] and "refresh_token" not in there.log
        there.end()  # the service ends the key before its time: refused, renewed, and the call goes through
        assert "the owner" in (await shell.run("call", "online", "whoami"))[1]
        assert there.log.count("refresh_token") == 1
        there.end()
        there.second.clear()  # and now the second key too
        code, said = await shell.run("call", "online", "whoami")
        assert code == 1 and "abc mcp login online" in said


@windows
async def test_two_windows_that_need_a_new_key_at_once_renew_it_once(shell, tmp_path):
    state = tmp_path / "state"
    with online() as there:
        await signed_in(there, state)
        before = keys.read(state, "online")
        before["sign_in"]["ends"] = 0
        keys.write(state, "online", before)
        there.slow = 0.5
        got = await asyncio.gather(*(asyncio.to_thread(keys.token, state, "online") for _ in range(3)))
        assert len(set(got)) == 1 and got[0] in there.good and there.log.count("refresh_token") == 1


@windows
def test_a_service_that_registers_no_programs_and_one_that_cannot_be_reached_say_so(tmp_path):
    with online(registers=False) as there:
        code, said = mcp(tmp_path, "add", "online", there.url, replies=["y"], show=says_yes)
        assert code == 1 and "--header Authorization" in said, said
        url = there.url
    code, said = mcp(tmp_path, "add", "gone", url)
    assert code == 1 and "does not work yet" in said and list(servers.load(tmp_path)) == ["online", "gone"]


@windows
def test_a_header_goes_with_each_request_and_shows_nowhere(tmp_path):
    with online(sign_in=False) as there:
        code, said = mcp(tmp_path, "add", "--header", "X-Key: k-9", "online", there.url)
        assert code == 0 and "k-9" not in said + mcp(tmp_path, "list")[1]
        assert there.headers and all(one.get("x-key") == "k-9" for one in there.headers)


@windows
async def test_a_sign_in_whose_keys_would_go_unencrypted_is_not_made_or_renewed(tmp_path, monkeypatch):
    with online(gives_keys_at="http://keys.invalid/token") as there:
        code, said = await asyncio.to_thread(mcp, tmp_path, "add", "online", there.url, replies=["y"], show=says_yes)
        assert code == 1 and "without encryption" in said, said
    sent = []
    monkeypatch.setattr(keys.httpx2, "post", lambda *args, **kwargs: sent.append(args))
    keys.write(tmp_path, "online", {"sign_in": {"access_token": "a", "refresh_token": "b", "ends": 1, "client_id": "abc",
                                                "token_endpoint": "http://keys.invalid/token"}})
    with pytest.raises(keys.SignIn):
        keys.token(tmp_path, "online")
    assert not sent


@windows
async def test_a_key_in_a_servers_refusal_or_its_address_never_reaches_the_agent(shell, tmp_path):
    state, key = tmp_path / "state", "k3y-0123456789abcdef"
    with online(sign_in=False, refuses=f"the key {key} is not known") as there:
        servers.save(state, servers.Server("header", url=there.url, headers=("X-Key",)))
        keys.write(state, "header", {"headers": {"X-Key": key}})
        servers.save(state, servers.Server("address", url=f"{there.url}?key={key}"))
        for name in ("header", "address"):
            said = (await shell.run("show", name))[1]
            assert "is not known" in said and key not in said, said


# --- the line reaches the agent, and what goes through abc is treated as if it had not ---


def shown(text, tmp_path):
    from agent_bridge.chat.skills import Shown

    return Shown(text, tmp_path / "kept")


async def test_codex_agy_and_claude_code_are_told_and_a_reopened_conversation_what_it_was_told_first(home, tmp_path):  # noqa: F811
    from test_chat_agy import AgySession
    from test_chat_codex import Session as CodexSession
    from test_chat_codex_resume import THREAD, _resume_steps
    from test_chat_step4_round2 import config, with_config_read

    from agent_bridge.chat.claude import build_args

    shown("servers then", tmp_path).keep(THREAD)
    now = shown("servers now", tmp_path)
    codex = CodexSession(tmp_path, with_config_read(_resume_steps(tmp_path), result=config("Mine.")))
    await codex.ready(resume=THREAD, agents_note="NOTE", tools=now)
    assert codex.params("thread/resume")[0]["developerInstructions"] == "Mine.\n\nNOTE\n\nservers then"
    await codex.close()
    (tmp_path / "agy").mkdir()
    agy = AgySession(tmp_path / "agy", "new_session")
    await agy.ready(agents_note="NOTE", share_note=False, tools=now)
    assert agy.params("session/new")[0]["_meta"]["antigravity"]["systemPrompt"]["append"] == "NOTE\n\nservers now"
    await agy.close()
    for resume, line in ((None, "servers now"), (THREAD, "servers then")):
        args = build_args(SessionOptions(cwd=str(tmp_path), agents_note="NOTE", tools=now, resume=resume))
        assert args[args.index("--append-system-prompt") + 1].endswith(f"NOTE\n\n{line}")


async def test_what_a_conversation_was_told_is_kept_when_it_starts(make, home, tmp_path):  # noqa: F811
    lead = ScriptedOrchestrator(READY)
    starter = Starter(tmp_path, codex=[lead])
    opened = starter.open

    def told(*args, **kwargs):
        agent = opened(*args, **kwargs)
        agent.options = dataclasses.replace(agent.options, tools=shown("servers then", tmp_path))
        return agent

    starter.open = told
    session, window = await make(starter, "codex")
    started = (await window.until(SessionReady)).session_id
    assert shown("servers now", tmp_path).of(started) == "servers then"
    await session.close()


def test_a_sub_agent_is_told_of_no_server(home, tmp_path, monkeypatch):  # noqa: F811
    from test_surface import _settings

    from agent_bridge.chat.agents.routes import job_options

    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(tmp_path / "state"))
    servers.save(tmp_path / "state", servers.Server("body", url="https://body.example/mcp"))
    lead = cli.skill_reach(cli.lead_options(SessionOptions(cwd=str(tmp_path))), "codex")
    assert "body" in lead.tools.of(None)
    job = job_options(lead, route="codex", mode="read", cwd=str(tmp_path), model=None, effort=None, job_id="a1",
                      settings=_settings(tmp_path))
    assert job.tools is None


@pytest.mark.parametrize("line, private", [
    ("abc tool call gmail search_threads query=invoice", True), ("abc tool result t3", True),
    ('"C:/x/abc.exe" tool call work list_calendar_events', True), ("abc tool call body log item=x", False),
    ("abc tool call --wait 600 gmail search_threads query=x", True), ('abc tool call --file "my q.json" gmail send_message', True),
    ("abc tool call --file=q.json body log && echo gmail", False), ("abc tool find gmail", False)])
def test_the_work_record_leaves_out_a_private_service_reached_through_abc(line, private):
    from agent_bridge.chat.record import reaches_connector

    assert reaches_connector(line) is private


def test_what_a_tool_gave_is_not_cut_a_second_time(tmp_path):
    from test_chat_codex_big_results import _big, _given, _run_hook, _saved

    done = _run_hook(tmp_path, _given(_big(), "abc tool call body log item=x"))
    assert done.returncode == 0 and done.stdout == b"" and _saved(tmp_path) == []

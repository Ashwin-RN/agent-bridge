"""abc's own sub-agents in the window's conversation (`session.py` with `chat/agents/`): a lead on `ScriptedOrchestrator`
and its jobs on scripted routes. What the window is told, what the lead is sent, and how a lead is started. No real
CLI is started."""

from __future__ import annotations

import asyncio
import dataclasses
import os
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from test_abc_agent_manager import ALLOW, DENY, Routes, request
from test_abc_agent_manager import ready as job_ready
from test_abc_agent_manager import turn as job_turn
from test_session import READY, Starter, Window, ready, sent, turn
from test_surface import _settings

from agent_bridge.chat import cli, record_cli, trace
from agent_bridge.chat.agents import replies, wire
from agent_bridge.chat.agents.routes import LEAD_NOTE
from agent_bridge.chat.contract import (ApprovalClosed, ApprovalRequested, Notice, SessionOptions, SessionReady,
    SteerDelivered, SteerReturned, TaskActivity, TaskUpdated, TurnEnded, TurnStarted, UserMessage)
from agent_bridge.chat.history import History
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.chat.session import TOLD_GATHER, Session
from agent_bridge.chat.settings import Settings


@pytest.fixture
def make(tmp_path):
    made = []

    async def start(starter, agent="claude", **asked):
        one = Session(starter, agent, Settings(path=None), History(tmp_path / "history.jsonl"), tmp_path / "state",
                      **asked)
        window = Window(one)
        await one.start()
        made.append(one)
        return one, window

    return start


def jobs_on(one: Session, tmp_path: Path, **scripts: list[Any]) -> Routes:
    """The session's jobs run on these scripted routes."""
    routes = Routes(**scripts)
    one.jobs.make, one.jobs.routes, one.jobs._settings = routes, ("claude", "codex"), _settings(tmp_path)
    return routes


def job_route(answer: str = "Found it.", *, steer: bool = False, delay: float = 0.0) -> ScriptedOrchestrator:
    return ScriptedOrchestrator(job_ready("dontAsk", steer=steer), [job_turn("t1", answer)], delay=delay)


async def until(test, seconds: float = 3.0) -> None:
    for _ in range(int(seconds / 0.01)):
        if test():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("never came")


# --- the lead and the window ---


async def test_the_lead_gets_the_windows_address_and_it_answers_until_the_session_closes(make, tmp_path):
    lead = ScriptedOrchestrator(READY)
    one, window = await make(Starter(tmp_path, nvidia=[lead]), "nvidia")
    await window.until(SessionReady)
    env = lead.calls[0].args[0].env
    reply = await asyncio.to_thread(wire.request, env[wire.ADDR_ENV], env[wire.TOKEN_ENV], "list", {}, cwd=str(tmp_path),
                                    timeout=5)
    assert reply["ok"] and "No jobs" in reply["text"]
    await one.close()
    with pytest.raises(wire.WireError):
        await asyncio.to_thread(wire.request, env[wire.ADDR_ENV], env[wire.TOKEN_ENV], "list", {}, cwd=str(tmp_path),
                                timeout=5)


async def test_a_jobs_events_reach_the_window_worded_with_its_brief_as_a_message_and_stop_task_stops_it(
        make, tmp_path):
    one, window = await make(Starter(tmp_path, claude=[ScriptedOrchestrator(READY)]))
    await window.until(SessionReady)
    slow = job_route(delay=5.0)
    jobs_on(one, tmp_path, claude=[slow])
    job = await one.jobs.start(request(tmp_path))
    await window.until(TaskActivity(job.id, UserMessage("Review it.")))
    rows = [e for e in window.of(TaskUpdated) if e.task_id == job.id]
    assert rows[0].kind == "agent" and rows[-1].messages
    await one.stop_task(job.id)
    await window.until(lambda e: isinstance(e, TaskUpdated) and e.task_id == job.id and e.state == "stopped")
    assert "interrupt" in [c.name for c in slow.calls] or "close" in [c.name for c in slow.calls]
    await one.close()


async def test_what_an_edit_job_asks_reaches_the_window_named_for_it_and_the_answer_goes_back(make, tmp_path):
    ask = ApprovalRequested("q1", "command", "Run make", (ALLOW, DENY), heading="Run make?")
    route = ScriptedOrchestrator(job_ready("acceptEdits"), [[TurnStarted("t1"), ask, TurnEnded("t1")]])
    one, window = await make(Starter(tmp_path, claude=[ScriptedOrchestrator(READY)]))
    await window.until(SessionReady)
    jobs_on(one, tmp_path, claude=[route])
    job = await one.jobs.start(request(tmp_path, mode="edit", kind="build", name="builder"))
    asked = await window.until(ApprovalRequested)
    assert asked.request_id == f"{job.id}:q1" and asked.heading == f"builder ({job.id}): Run make?"
    await one.answer(asked.request_id, "yes")
    await until(lambda: [c.args for c in route.calls if c.name == "answer"] == [("q1", "yes")])
    await one.close()


async def test_a_message_to_a_job_shows_in_its_conversation_and_only_one_that_did_not_simply_go_says_so(
        make, tmp_path):
    lead = ScriptedOrchestrator(READY, [turn("a"), turn("b"), turn("c")])
    one, window = await make(Starter(tmp_path, claude=[lead]))
    await window.until(SessionReady)
    route = ScriptedOrchestrator(job_ready("dontAsk"), [job_turn("t1", "One."), job_turn("t2", "Two."),
                                                        job_turn("t3", "Three.")])
    jobs_on(one, tmp_path, claude=[route])
    job = await one.jobs.start(request(tmp_path))
    await one.tell_task(job.id, "Too soon.")
    said = await window.until(Notice)
    assert "has not started its run yet" in said.text
    await window.until(TaskActivity(job.id, UserMessage("Too soon.")))
    await until(lambda: one.jobs.jobs[job.id].state == "ended" and not one.jobs.jobs[job.id].run_open)
    notices = len(window.of(Notice))
    await one.tell_task(job.id, "Look at b.py too.")
    await window.until(TaskActivity(job.id, UserMessage("Look at b.py too.")))
    assert [n for n in window.of(Notice)[notices:] if not n.text.startswith("abc agent:")] == []  # the lead's aside
    assert "Look at b.py too." in one.history.entries
    await one.close()


# --- the lead is told when a job's run ends ---


async def test_an_idle_lead_is_told_in_a_turn_of_its_own_once_for_jobs_that_end_together(make, tmp_path):
    lead = ScriptedOrchestrator(READY, [turn("told")])
    one, window = await make(Starter(tmp_path, claude=[lead]))
    await window.until(SessionReady)
    jobs_on(one, tmp_path, claude=[job_route(), job_route("Also.")])
    first = await one.jobs.start(request(tmp_path, name="one"))
    second = await one.jobs.start(request(tmp_path, name="two"))
    await window.until(TurnEnded)
    [line] = sent(lead)
    assert line.startswith("abc agent: jobs ended:") and first.id in line and second.id in line
    assert Notice(line) in window.told and UserMessage(line) not in window.told
    assert line not in one.history.entries
    await one.close()


async def test_a_lead_in_a_turn_that_takes_steering_is_told_in_it(make, tmp_path):
    lead = ScriptedOrchestrator(ready(steer=True), [turn("busy")], delay=1.0)
    one, window = await make(Starter(tmp_path, claude=[lead]))
    await window.until(SessionReady)
    await one.submit("Work on it.")
    await window.until(TurnStarted)
    jobs_on(one, tmp_path, claude=[job_route()])
    job = await one.jobs.start(request(tmp_path))
    await until(lambda: [c for c in lead.calls if c.name == "steer"])
    [steer] = [c for c in lead.calls if c.name == "steer"]
    assert steer.args[1] == replies.ended([one.jobs.jobs[job.id]])
    lead.push(SteerDelivered(steer.args[0]))
    await window.until(Notice(steer.args[1]))
    assert sent(lead) == ["Work on it."]
    await one.close()


async def test_a_lead_that_waits_for_the_job_or_has_read_it_is_not_told(make, tmp_path):
    lead = ScriptedOrchestrator(READY, [turn("told")])
    one, window = await make(Starter(tmp_path, claude=[lead]))
    await window.until(SessionReady)
    jobs_on(one, tmp_path, claude=[job_route()])
    job = await one.jobs.start(request(tmp_path))
    await one.jobs.settle(job.id, 5)  # `abc agent read --wait`
    await asyncio.sleep(TOLD_GATHER * 3)
    assert sent(lead) == []
    await one.close()


async def test_a_lead_that_reads_a_job_after_it_ended_is_not_told_of_it_when_its_turn_ends(make, tmp_path):
    lead = ScriptedOrchestrator(READY, [turn("busy"), turn("told")], delay=0.6)
    one, window = await make(Starter(tmp_path, claude=[lead]))
    await window.until(SessionReady)
    await one.submit("Work on it.")
    await window.until(TurnStarted)
    jobs_on(one, tmp_path, claude=[job_route(), job_route("Also.")])
    read = await one.jobs.start(request(tmp_path, name="one"))
    other = await one.jobs.start(request(tmp_path, name="two"))
    await until(lambda: one._lead_notes)  # both ended while the lead works: their line waits for its turn's end
    await one.jobs.settle(read.id, 0)  # `abc agent read`
    await window.until(TurnEnded, 2, seconds=8)
    assert sent(lead) == ["Work on it.", replies.ended([one.jobs.jobs[other.id]])]  # the unread one alone
    await one.close()


async def test_a_lead_that_has_read_every_job_when_its_turn_ends_is_left_at_rest(make, tmp_path):
    lead = ScriptedOrchestrator(READY, [turn("busy"), turn("told")], delay=0.6)
    one, window = await make(Starter(tmp_path, claude=[lead]))
    await window.until(SessionReady)
    await one.submit("Work on it.")
    await window.until(TurnStarted)
    jobs_on(one, tmp_path, claude=[job_route()])
    job = await one.jobs.start(request(tmp_path))
    await until(lambda: one._lead_notes)
    await one.jobs.settle(job.id, 0)
    await window.until(TurnEnded, seconds=8)
    await asyncio.sleep(TOLD_GATHER * 3)
    assert sent(lead) == ["Work on it."] and not window.of(Notice) and not one.busy
    await one.close()


async def test_a_job_that_ends_twice_before_the_leads_turn_does_is_told_of_once(make, tmp_path, monkeypatch):
    lead = ScriptedOrchestrator(READY, [turn("busy"), turn("told"), turn("again")], delay=1.5)
    one, window = await make(Starter(tmp_path, claude=[lead]))
    await window.until(SessionReady)
    await one.submit("Work on it.")
    await window.until(TurnStarted)
    jobs_on(one, tmp_path, claude=[ScriptedOrchestrator(job_ready("dontAsk"), [job_turn("t1", "Found it."), job_turn("t2", "More.")])])
    job = await one.jobs.start(request(tmp_path))
    await until(lambda: one._lead_notes)  # the first run's line waits for the turn's end
    monkeypatch.setattr("agent_bridge.chat.session.TOLD_GATHER", 2.0)  # the second's is still being gathered then
    await one.jobs.tell(job.id, "Look again.")
    await until(lambda: one._runs_ended)
    await window.until(TurnEnded, 2, seconds=8)
    await asyncio.sleep(1.5)
    assert sent(lead) == ["Work on it.", replies.ended([one.jobs.jobs[job.id]])]
    await one.close()


async def test_a_line_that_missed_the_turn_goes_next_only_for_the_jobs_still_unread(make, tmp_path):
    lead = ScriptedOrchestrator(ready(steer=True), [turn("busy"), turn("told")], delay=1.0)
    one, window = await make(Starter(tmp_path, claude=[lead]))
    await window.until(SessionReady)
    await one.submit("Work on it.")
    await window.until(TurnStarted)
    jobs_on(one, tmp_path, claude=[job_route(), job_route("Also.")])
    read = await one.jobs.start(request(tmp_path, name="one"))
    other = await one.jobs.start(request(tmp_path, name="two"))
    await until(lambda: [c for c in lead.calls if c.name == "steer"])
    [steer] = [c for c in lead.calls if c.name == "steer"]
    assert read.id in steer.args[1] and other.id in steer.args[1]
    await one.jobs.settle(read.id, 0)
    lead.push(SteerReturned(steer.args[0], "no_turn"))
    await window.until(TurnEnded, 2, seconds=8)
    assert sent(lead) == ["Work on it.", replies.ended([one.jobs.jobs[other.id]])]
    await one.close()


async def test_the_users_own_queued_message_goes_before_the_line_for_the_lead(make, tmp_path):
    lead = ScriptedOrchestrator(READY, [turn("a"), turn("b"), turn("c")], delay=0.6)
    one, window = await make(Starter(tmp_path, claude=[lead]))
    await window.until(SessionReady)
    await one.submit("first")
    jobs_on(one, tmp_path, claude=[job_route()])
    job = await one.jobs.start(request(tmp_path))
    await one.submit("mine")
    await window.until(TurnEnded, 3, seconds=8)
    assert sent(lead) == ["first", "mine", replies.ended([one.jobs.jobs[job.id]])]
    await one.close()


# --- conversations left ---


async def test_clear_stops_the_conversations_jobs_and_a_move_keeps_them_for_the_new_lead(make, tmp_path):
    claude, codex = ScriptedOrchestrator(ready(sessions=True)), ScriptedOrchestrator(READY)
    one, window = await make(Starter(tmp_path, claude=[claude], codex=[codex]))
    await window.until(SessionReady)
    left, kept = job_route(delay=5.0), job_route(delay=5.0)
    jobs_on(one, tmp_path, claude=[left, kept])
    gone = await one.jobs.start(request(tmp_path, name="gone"))
    await window.until(TaskActivity(gone.id, UserMessage("Review it.")))
    await one.submit("/clear")
    await until(lambda: not one.jobs.jobs and "close" in [c.name for c in left.calls])
    stays = await one.jobs.start(request(tmp_path, name="stays"))
    await window.until(TaskActivity(stays.id, UserMessage("Review it.")))
    await one.move("codex")
    await until(lambda: one.agent.name == "codex")
    assert list(one.jobs.jobs) == [stays.id] and stays.id in one.tasks.known
    assert "close" not in [c.name for c in kept.calls]
    assert codex.calls[0].args[0].env[wire.ADDR_ENV] == claude.calls[0].args[0].env[wire.ADDR_ENV]
    await one.close()


# --- how a lead is started ---


def test_a_lead_of_the_window_reaches_abc_agent_and_its_other_ways_to_start_sub_agents_are_off(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(tmp_path / "state"))
    options = cli.lead_options(SessionOptions(cwd=".", env={"PATH": "elsewhere"}))
    assert not options.bridge_server and not options.own_agents and options.agents_note == LEAD_NOTE
    first = options.env["PATH"].split(os.pathsep)[0]
    assert Path(first) == (tmp_path / "state" / record_cli.BIN).resolve() and (Path(first) / "abc").is_file() and not (Path(first) / "abc.cmd").exists()


def test_claude_code_as_a_lead_is_told_of_abc_agent_and_has_neither_its_agent_tool_nor_the_bridges_tools():
    from agent_bridge.chat import claude

    args = claude.build_args(SessionOptions(cwd=".", bridge_server=False, own_agents=False, agents_note="NOTE"))
    denied = [word for word in args if word.startswith("--disallowedTools")]
    words = (denied[0].partition("=")[2] or args[args.index(denied[0]) + 1]).split(",")
    assert claude.AGENT_TOOL in words and claude.BRIDGE_TOOLS in words
    assert args[args.index(claude.APPEND_SYSTEM_PROMPT_FLAG) + 1] == "NOTE"
    plain = claude.build_args(SessionOptions(cwd="."))
    assert claude.AGENT_TOOL not in " ".join(plain) and "NOTE" not in plain


async def test_codex_as_a_lead_is_told_of_abc_agent_after_the_owners_instructions_and_has_no_agents_of_its_own(
        tmp_path):
    from test_chat_codex import Session as CodexSession
    from test_chat_codex import _steps
    from test_chat_step4_round2 import config, with_config_read

    from agent_bridge.chat.codex import NO_OWN_AGENTS

    s = CodexSession(tmp_path, with_config_read(_steps("stream"), result=config("Mine.")))
    await s.ready(own_agents=False, agents_note="NOTE")
    argv = s.records("start")[0]["argv"]
    assert NO_OWN_AGENTS in [value for flag, value in zip(argv, argv[1:]) if flag == "-c"]
    [start] = s.params("thread/start")
    assert start["developerInstructions"] == "Mine.\n\nNOTE"
    await s.close()


async def test_agy_as_a_lead_is_told_of_abc_agent_in_its_sessions_instructions(tmp_path):
    from test_chat_agy import AgySession

    s = AgySession(tmp_path, "new_session")
    await s.ready(agents_note="NOTE", share_note=False)
    [opened] = s.params("session/new")
    assert opened["_meta"]["antigravity"]["systemPrompt"]["append"] == "NOTE"
    await s.close()


async def test_a_lead_kept_off_the_loopback_reaches_the_window_through_files_in_its_working_folder(make, tmp_path):
    lead = ScriptedOrchestrator(READY)
    one, window = await make(Starter(tmp_path, nvidia=[lead]), "nvidia")
    await window.until(SessionReady)
    env = lead.calls[0].args[0].env
    drop = Path(env[wire.DROP_ENV])
    assert drop.parent == tmp_path / ".abc-agent" and (drop.parent / ".gitignore").read_text(encoding="utf-8") == "*\n"
    reply = await asyncio.to_thread(wire.request, "tcp:127.0.0.1:1", env[wire.TOKEN_ENV], "list", {}, cwd=str(tmp_path),
                                    timeout=5, drop=str(drop))
    assert reply["ok"] and "No jobs" in reply["text"] and list(drop.iterdir()) == []
    await one.close()
    assert not drop.parent.exists()  # the last window in the folder leaves nothing


# --- the lead's own commands that need no question ---


@pytest.mark.parametrize(("line", "unasked"), [
    ("abc agent list", True),
    ("abc agent read a1 --wait 300", True),
    ('abc agent tell a1 --text "Look at b.py too, it\'s short."', True),
    ("abc agent stop a1", True),
    ("abc agent --help", True),
    ("abc agent start --help", True),
    ('abc agent start --kind look-up --size small --name n --files a.py sub/b.py --brief "Find X (and Y)."', True),
    ('abc agent start --kind look-up --size small --name n --brief="two words"', True),
    ('"C:\\WINDOWS\\System32\\WindowsPowerShell\\v1.0\\powershell.exe" -Command \'abc agent list\'', True),
    ("/bin/bash -lc 'abc agent stop a1'", True),
    ('abc agent start --kind look-up --size small --name n --files "sub\\b.py" "sub\\\\c.py" --brief "x"', True),
    ('abc agent start --kind look-up --size small --name n --files sub\\b.py --brief "x"', False),  # Bash drops it
    ('abc agent tell a1 --text "ends in a backslash\\" --text "x"', False),  # Bash reads \" as a quote
    ('abc agent start --kind build --size small --name n --mode edit --brief "x"', False),
    ('abc agent start --kind build --size small --name n --mo edit --brief "x"', False),  # argparse's abbreviation
    ('abc agent start --kind look-up --size small --name n --brief "x" -- --mode edit', False),
    ('abc agent start --kind look-up --size small --name n --files ../elsewhere.py --brief "x"', False),
    ('abc agent start --kind look-up --size small --name n --files .env --brief "x"', False),
    ("abc agent start --kind look-up --size small --name n --brief-file C:/Users/me/.ssh/id_rsa", False),
    ("abc agent tell a1 --text 'single quotes: cmd splits them'", False),
    ('abc agent tell a1 --text "$HOME"', False),
    ('abc agent tell a1 --text "a`b"', False),
    ('abc agent tell a1 --text "%PATH%"', False),
    ("abc agent list; rm -rf build", False),
    ("abc agent list && del x", False),
    ("abc agent list | more", False),
    ("abc agent list > out.txt", False),
    ("abc agent list\nrm x", False),
    ("abc agent read $(whoami)", False),
    ("abc agent read a*", False),
    ("cmd /c abc agent list", False),
    ("abc agent page x", False),
    ('abc agent start --kind look-up --size small --name n --files ".e*" --brief "x"', False),  # a pattern: .env
    ("abc agent list" + " " * 5000 + ";", False),  # read once over: no line takes long
    ('abc agent start --kind look-up --size small --name n --files .env:1-50 --brief "x"', False),
    ('abc agent start --kind look-up --size small --name n --files C:secret.txt --brief "x"', False),
    ('abc agent start --kind look-up --size small --name n --files a.py:1-50 --brief "x"', True),
    ("abc page https://example.org/guide \"how are retries limited\"", False),  # out to the network
])
def test_the_leads_plain_abc_agent_commands_need_no_question_and_anything_else_is_asked(tmp_path, line, unasked):
    from agent_bridge.chat.agents.plain import plain

    assert plain(line, str(tmp_path), tmp_path / "pages") is unasked


def test_abc_page_of_a_page_the_window_has_kept_needs_no_question(tmp_path):
    from agent_bridge.chat.agents.plain import plain
    from agent_bridge.chat.pages.store import place_file

    pages = tmp_path / "pages"
    line = 'abc page https://example.org/guide "how are retries limited"'
    assert not plain(line, str(tmp_path), pages)
    pages.mkdir()
    place_file(pages, "https://example.org/guide").write_bytes(b"")
    assert plain(line, str(tmp_path), pages) and plain("abc page https://example.org/guide --outline", str(tmp_path),
                                                       pages)


async def test_the_window_answers_a_leads_plain_command_itself_and_asks_the_user_of_any_other(make, tmp_path):
    lead = ScriptedOrchestrator(dataclasses.replace(READY, cwd=str(tmp_path)))
    one, window = await make(Starter(tmp_path, claude=[lead]))
    await window.until(SessionReady)
    options = (ALLOW, DENY)
    lead.push(ApprovalRequested("q1", "command", "Run it?", options, tool="Bash", input={"command": "abc agent list"}))
    await until(lambda: [c.args[:2] for c in lead.calls if c.name == "answer"] == [("q1", "yes")])
    asked = ApprovalRequested("q2", "command", "Run it?", options, tool="PowerShell",
                              input={"command": "abc agent list; Remove-Item x"})
    lead.push(asked)
    assert (await window.until(ApprovalRequested)).request_id == "q2"
    assert not [e for e in window.of(ApprovalRequested) if e.request_id == "q1"]
    await one.close()


# --- the drop folder of a window that ended without its close ---


async def test_a_window_clears_the_drop_folders_of_windows_that_ended_and_leaves_a_live_ones(make, tmp_path):
    root = tmp_path / ".abc-agent"
    dead, live = root / "999999999", root / str(os.getppid())  # no such process; the test's parent, running
    for folder in (dead, live):
        folder.mkdir(parents=True)
        (folder / "x.req").write_text("{}", encoding="utf-8")
    lead = ScriptedOrchestrator(READY)
    one, window = await make(Starter(tmp_path, nvidia=[lead]), "nvidia")
    await window.until(SessionReady)
    mine = Path(lead.calls[0].args[0].env[wire.DROP_ENV])
    assert not dead.exists() and live.exists() and mine.parent == root and mine.is_dir()
    await one.close()
    assert not mine.exists() and live.exists() and (root / ".gitignore").exists()


# --- jobs that edit ---


async def test_jobs_that_edit_one_folder_run_one_at_a_time(tmp_path):
    from test_abc_agent_manager import make_manager

    class Starts(list):
        """The state of the first job as each other job starts."""

        def append(self, event):
            if isinstance(event, TaskUpdated) and event.detail == "starting" and event.task_id != "a1":
                super().append((event.task_id, manager.jobs["a1"].state))

    routes = [ScriptedOrchestrator(job_ready("acceptEdits"), [job_turn("t1", "Done.")], delay=0.3), job_route(),
              ScriptedOrchestrator(job_ready("acceptEdits"), [job_turn("t1", "Done.")])]  # in the order they start
    starts = Starts()
    manager = make_manager(tmp_path, Routes(claude=routes), starts)
    one = await manager.start(request(tmp_path, mode="edit", kind="build", name="one"))
    two = await manager.start(request(tmp_path, mode="edit", kind="build", name="two"))
    three = await manager.start(request(tmp_path, name="reads"))
    await until(lambda: all(manager.jobs[job.id].state == "ended" for job in (one, two, three)), seconds=8)
    assert [manager.jobs[job.id].outcome for job in (one, two, three)] == ["finished"] * 3
    assert sorted(starts) == [(two.id, "ended"), (three.id, "running")]  # one that only reads does not wait
    await manager.close()


# --- the work record ---


async def test_a_jobs_shell_recalls_the_conversation_of_the_lead_that_started_it(tmp_path, monkeypatch, capsys):
    from test_chat_fresh_start import S1, seed_record, settle_record
    from test_chat_record_share import JOBS_OWN, _recall

    from agent_bridge.chat import record
    from agent_bridge.nesting import ENV_PARENT_JOB

    state = tmp_path / "state"
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(state))
    assert cli.main(["migrate", "--apply"]) == 0
    folder = tmp_path / "project"
    folder.mkdir()
    seed_record(state, folder)
    lead = ScriptedOrchestrator(dataclasses.replace(READY, session_id=S1, cwd=str(folder)))
    one = Session(Starter(folder, claude=[lead]), "claude", Settings(path=None), History(tmp_path / "h.jsonl"), state)
    window = Window(one)
    await one.start()
    await window.until(SessionReady)
    work = record.SessionRecord.open(state, route="claude",
                                     options=SessionOptions(cwd=str(folder), resume=S1, record_share=True))
    work.event(window.of(SessionReady)[0])
    one.agent.record = work
    route = job_route()
    jobs_on(one, tmp_path, claude=[route])
    job = await one.jobs.start(request(folder))
    await until(lambda: one.jobs.jobs[job.id].state == "ended")
    settle_record(state)
    marker = route.calls[0].args[0].env[ENV_PARENT_JOB]  # what the job's processes carry
    code, out = _recall(monkeypatch, capsys, **{record_cli.JOB_ENV: marker, "CLAUDE_CODE_SESSION_ID": JOBS_OWN})
    assert code == 0 and "retry limit of five" in out
    await one.close()


# --- abc page ---


async def test_a_leads_abc_page_is_read_by_the_window(make, tmp_path):
    (tmp_path / "guide.md").write_text("# Retries\n\nRetries are limited to five, then the upload stops.\n",
                                       encoding="utf-8")
    lead = ScriptedOrchestrator(READY)
    one, window = await make(Starter(tmp_path, nvidia=[lead]), "nvidia")
    await window.until(SessionReady)
    env = lead.calls[0].args[0].env
    sent = {"source": str(tmp_path / "guide.md"), "question": "how are retries limited", "outline": False,
            "lines": None}
    reply = await asyncio.to_thread(wire.request, env[wire.ADDR_ENV], env[wire.TOKEN_ENV], "page", sent,
                                    cwd=str(tmp_path), timeout=60)
    assert reply["ok"] and "limited to five" in reply["text"]
    await one.close()


def test_a_lead_and_the_jobs_that_can_reach_the_network_are_told_of_abc_page(tmp_path):
    from agent_bridge.chat.agents import routes

    assert routes.PAGE_NOTE in LEAD_NOTE
    told = {(route, mode) for route in ("claude", "agy", "codex", "nvidia") for mode in ("read", "edit")
            if routes.job_options(None, route=route, mode=mode, cwd=str(tmp_path), model=None, effort=None,
                                  job_id="a1", settings=_settings(tmp_path)).agents_note == routes.PAGE_NOTE}
    assert told == {("claude", "edit"), ("agy", "edit")}


async def test_agy_that_takes_no_standing_lines_says_a_lead_is_not_told_of_abc_agent(tmp_path):
    from test_chat_agy import AgySession, _steps

    from agent_bridge.chat.agy import NO_LEAD_LINE

    steps = _steps("new_session")
    for step in steps:
        result = step.get("msg", {}).get("result") if step.get("dir") == "in" else None
        if isinstance(result, dict) and isinstance(result.get("agentCapabilities"), dict):
            result["agentCapabilities"].pop("_meta", None)
    s = AgySession(tmp_path, steps)
    await s.ready(agents_note="NOTE", share_note=False)
    said = await s.until(lambda e: isinstance(e, Notice))
    assert said[-1] == Notice(NO_LEAD_LINE.format(recall=""))
    await s.close()


async def test_a_window_whose_agent_reaches_the_loopback_leaves_no_folder_in_the_project(make, tmp_path):
    one, window = await make(Starter(tmp_path, claude=[ScriptedOrchestrator(READY)]))
    await window.until(SessionReady)
    assert not (tmp_path / wire.DROP_FOLDER).exists()
    await one.close()


async def test_a_run_whose_follow_up_has_started_is_told_when_that_one_ends(make, tmp_path):
    job = ScriptedOrchestrator(job_ready("dontAsk"), [job_turn("t1", "One."), job_turn("t2", "Two.")], delay=0.02)
    one, window = await make(Starter(tmp_path, claude=[ScriptedOrchestrator(READY)]))
    await window.until(SessionReady)
    jobs_on(one, tmp_path, claude=[job])
    started = await one.jobs.start(request(tmp_path))
    one.jobs.on_ended = lambda ended: one._runs_ended.append(ended.id)  # its line is asked for by hand below
    await until(lambda: started.turn_open)
    await one.jobs.tell(started.id, "And two?")
    await until(lambda: started.run == 2 and started.run_open)
    one._tell_lead()
    assert one._lead_notes == [] and not window.of(Notice)
    await one.close()


async def waiting_edit_job(make, tmp_path):
    """A window with a job that edits, waiting for the user's answer."""
    job = ScriptedOrchestrator(job_ready("acceptEdits"), [[TurnStarted("t1")]], delay=0.02)
    one, window = await make(Starter(tmp_path, claude=[ScriptedOrchestrator(ready(sessions=True))]))
    await window.until(SessionReady)
    jobs_on(one, tmp_path, claude=[job])
    started = await one.jobs.start(request(tmp_path, mode="edit", kind="build"))
    await until(lambda: started.turn_open)
    job.push(ApprovalRequested("q1", "command", "Run make", (ALLOW, DENY)))
    await window.until(ApprovalRequested)
    return one, window, started


async def test_a_question_of_a_job_that_is_stopped_goes_from_the_window(make, tmp_path):
    one, window, job = await waiting_edit_job(make, tmp_path)
    await one.jobs.stop(job.id)
    assert (await window.until(ApprovalClosed)).request_id == f"{job.id}:q1" and not one._asks
    await one.close()


async def test_a_question_of_a_job_left_behind_by_clear_goes_at_once_and_a_later_one_is_not_asked(make, tmp_path):
    one, window, job = await waiting_edit_job(make, tmp_path)
    one._forget_jobs()
    await one.jobs._approval(job, ApprovalRequested("q2", "command", "Run more", (ALLOW, DENY)))  # asked as it is stopped
    assert (await window.until(ApprovalClosed)).request_id == f"{job.id}:q1"
    await asyncio.sleep(0.1)
    assert len(window.of(ApprovalRequested)) == 1 and not window.reader.done()
    await one.close()


async def test_a_job_started_after_a_move_that_failed_has_the_options_of_the_agent_still_here(make, tmp_path):
    from test_session import failing

    one, window = await make(Starter(tmp_path, claude=[ScriptedOrchestrator(READY)], codex=[failing("no")]))
    await window.until(SessionReady)
    before = one.jobs.base_options
    await one.move("codex")
    await until(lambda: one._coming is None)
    assert one.jobs.base_options is before
    await one.close()


async def test_a_job_that_waited_for_its_turn_is_still_its_first_leads(make, tmp_path):
    one, window = await make(Starter(tmp_path, claude=[ScriptedOrchestrator(READY)]))
    await window.until(SessionReady)
    jobs_on(one, tmp_path, claude=[job_route(delay=5.0)])
    one.jobs.max_running = 0  # no place free yet
    job = await one.jobs.start(request(tmp_path))
    one.agent.ready = dataclasses.replace(READY, session_id="another")
    assert job.lead_session == READY.session_id
    await one.close()


async def test_what_a_job_used_is_counted_under_its_lead_and_usage_says_it(make, tmp_path):
    state = tmp_path / "state"
    trace.apply_migrations(state)
    lead_id, job_id = (f"{n}" * 8 + f"-{n}{n}{n}{n}" * 3 + "-" + f"{n}" * 12 for n in (1, 2))
    lead = ScriptedOrchestrator(dataclasses.replace(READY, session_id=lead_id))
    starter = Starter(tmp_path, claude=[lead])
    opened = starter.open

    def traced(agent, **asked):
        got = opened(agent, **asked)
        got.trace = trace.SessionTrace.open(state, route=agent, options=got.options)
        got.trace.attach(got.orchestrator)
        return got

    starter.open = traced
    one, window = await make(starter)
    await window.until(SessionReady)
    used = {"inputTokens": 900, "cachedReadTokens": 5000, "outputTokens": 12}
    route = ScriptedOrchestrator(dataclasses.replace(job_ready("default"), session_id=job_id), [[TurnStarted("t1"), TurnEnded("t1", usage=used)]])
    jobs_on(one, tmp_path, agy=[route])
    one.jobs.routes = ("agy",)
    job = await one.jobs.start(request(tmp_path, model="agy:gemini-4-hydrogen"))
    await window.until(lambda e: isinstance(e, TaskUpdated) and e.task_id == job.id and e.state == "finished")
    said = " ".join(" ".join(await one.counts()).split())
    assert "Sub-agents abc started: agy 1; 1 model call, 900 tokens in, 5,000 read from cache, 12 written" in said
    await one.close()
    with sqlite3.connect(state / "bridge.db") as conn:
        rows = conn.execute("SELECT session_id, route, kind, name FROM trace_events WHERE parent_session_id = ?",
                            (lead_id,)).fetchall()
    assert (job_id, "agy", "usage", "turn") in rows and (job_id, "agy", "session", "end") in rows


async def test_agy_says_plainly_that_a_lead_keeps_its_mcp_servers_and_its_own_sub_agents(tmp_path):
    from test_chat_agy import AgySession, _steps

    from agent_bridge.chat.agy import KEEPS_ITS_OWN

    lead = AgySession(tmp_path / "lead", _steps("new_session"))
    await lead.ready(bridge_server=False, own_agents=False)
    assert (await lead.until(lambda e: isinstance(e, Notice)))[-1:] == [Notice(KEEPS_ITS_OWN)]
    await lead.close()
    plain = AgySession(tmp_path / "plain", _steps("new_session"))
    await plain.ready()
    assert Notice(KEEPS_ITS_OWN) not in await plain.until(lambda e: isinstance(e, Notice), 1.0)
    await plain.close()

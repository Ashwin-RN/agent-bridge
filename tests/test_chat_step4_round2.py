"""The second review of step 4: each finding (R1 to R11) shown by the run it is about, in a temp state folder.

No real CLI starts: the three CLIs' paths name files that do not exist (the `state` fixture of `test_chat_fresh_start`),
Codex's route runs on the JSON-RPC stand-in of `test_chat_codex`, and the window on `ScriptedOrchestrator`.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from test_chat_fresh_start import ASK, S1, S2, _ready, _turn, cold, project, seed_record, state  # noqa: F401
from test_chat_step4_review import _kinds_after, settle_record_now

from agent_bridge.chat import cli, record, record_cli
from agent_bridge.chat.contract import SessionOptions
from agent_bridge.chat.scripted import ScriptedOrchestrator

OPENS = ("thread/start", "thread/resume", "thread/read", "thread/list")
OWN = "Answer in French. Keep every reply under ten lines."


def with_config_read(steps: list[dict[str, Any]], *, result: Any = None, error: Any = None) -> list[dict[str, Any]]:
    """`steps` with Codex's answer to `config/read` played before the first call that opens a thread."""
    at = next(i for i, step in enumerate(steps) if step["dir"] == "out" and step["msg"].get("method") in OPENS)
    reply: dict[str, Any] = {"id": 950, "error": error} if error is not None else {"id": 950, "result": result}
    return [*steps[:at], {"dir": "out", "msg": {"id": 950, "method": "config/read", "params": {}}},
            {"dir": "in", "msg": reply}, *steps[at:]]


def config(instructions: str | None) -> dict[str, Any]:
    return {"config": {"model": "gpt-6-luna", "developer_instructions": instructions}, "origins": {}}


# --- R3. the owner's own start-up text ----------------------------------------------------------------------------------


async def test_codex_keeps_the_owners_developer_instructions_and_adds_the_standing_line_after_them(
        tmp_path: Path) -> None:
    from test_chat_codex import Session, _steps

    s = Session(tmp_path, with_config_read(_steps("stream"), result=config(OWN)))
    await s.ready(share_note=True)
    [read] = s.params("config/read")
    assert read.get("cwd") == str(tmp_path)  # the effective config as seen from the session's folder
    [start] = s.params("thread/start")
    assert start["developerInstructions"] == f"{OWN}\n\n{record_cli.STANDING_LINE}"
    await s.close()
    assert s.records("mismatch") == []


async def test_a_codex_thread_reopened_keeps_the_owners_developer_instructions_too(tmp_path: Path) -> None:
    from test_chat_codex import Session
    from test_chat_codex_resume import THREAD, _here, _settled, _steps

    s = Session(tmp_path, with_config_read(_here(_steps("resume_steer"), tmp_path), result=config(OWN)))
    await s.ready(resume=THREAD, share_note=True)
    await _settled(s)
    [resumed] = s.params("thread/resume")
    assert resumed["developerInstructions"] == f"{OWN}\n\n{record_cli.STANDING_LINE}"
    await s.close()


@pytest.mark.parametrize("answer", [{"error": {"code": -32600, "message": "no"}}, {"result": {"layers": []}},
                                    {"result": {"config": {"developer_instructions": 7}}}])
async def test_codex_sends_no_developer_instructions_when_it_cannot_read_the_owners(
        tmp_path: Path, answer: dict[str, Any]) -> None:
    from test_chat_codex import Session, _steps

    from agent_bridge.chat import codex
    from agent_bridge.chat.contract import Notice

    s = Session(tmp_path, with_config_read(_steps("stream"), **answer))
    await s.ready(share_note=True)
    [start] = s.params("thread/start")
    assert "developerInstructions" not in start  # nothing of the owner's is replaced
    await s.until(lambda e: isinstance(e, Notice) and e.text == codex.INSTRUCTIONS_UNREAD)
    await s.close()


async def test_codex_is_asked_for_nothing_more_when_the_record_is_not_shared(tmp_path: Path) -> None:
    from test_chat_codex import Session

    s = Session(tmp_path, "stream")
    await s.ready(share_note=False)
    assert s.params("config/read") == [] and "developerInstructions" not in s.params("thread/start")[0]
    await s.close()
    assert s.records("mismatch") == []


@pytest.mark.parametrize("theirs", [["--append-system-prompt", "Be brief."], ["--append-system-prompt=Be brief."],
                                    ["--append-system-prompt", "-be brief-"]])
def test_claude_code_gets_the_owners_appended_prompt_and_the_standing_line_in_one_flag(theirs: list[str]) -> None:
    from agent_bridge.chat import claude

    own = theirs[-1].partition("=")[2] or theirs[-1]
    args = claude.build_args(SessionOptions(cwd=".", share_note=True, extra_args=(*theirs, "--verbose")))
    flags = [word for word in args if word.startswith(claude.APPEND_SYSTEM_PROMPT_FLAG)]
    assert flags == [claude.APPEND_SYSTEM_PROMPT_FLAG]
    assert args[args.index(claude.APPEND_SYSTEM_PROMPT_FLAG) + 1] == f"{own}\n\n{record_cli.STANDING_LINE}"
    assert "--verbose" in args


def test_claude_code_given_the_owners_prompt_file_is_sent_no_line_of_abcs() -> None:
    from agent_bridge.chat import claude

    theirs = ("--append-system-prompt-file", "mine.txt")
    args = claude.build_args(SessionOptions(cwd=".", share_note=True, extra_args=theirs))
    assert claude.APPEND_SYSTEM_PROMPT_FLAG not in args and record_cli.STANDING_LINE not in args
    assert args[-2:] == list(theirs)


# --- R1. sharing fails closed at the start -----------------------------------------------------------------------------


@pytest.mark.parametrize(("saved", "argv"), [('{"record_share": "maybe"}', []),
                                             ('{"record_share": "off",', ["--record", "on"])])
async def test_a_start_whose_settings_do_not_say_the_record_is_shared_shares_nothing(
        state: Path, project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str], saved: str, argv: list[str]) -> None:
    from test_chat_codex import Session
    from test_chat_record_share import CHILD, _recall, _window_with_task

    from agent_bridge.chat.contract import TaskUpdated

    seed_record(state, project, route="codex")
    await _window_with_task(state, project, "codex", TaskUpdated(CHILD, "started", kind="agent", name="explorer"),
                            share=True)  # a child filed while the record was shared
    (state / "chat").mkdir(parents=True, exist_ok=True)
    (state / "chat" / "config.json").write_text(saved, encoding="utf-8")
    args = cli.build_parser().parse_args(["--orchestrator", "codex", *argv])
    options = cli.record_reach(cli.session_options(args, saved=cli.load_saved()), "codex")
    # what the agent's shell and its sub-agents get from this start
    code, out = _recall(monkeypatch, capsys, CODEX_THREAD_ID=CHILD, **{
        name: value for name, value in (options.env or {}).items() if name == record_cli.SHARE_ENV})
    assert code == 1 and out.strip() == record_cli.NO_RECORD
    s = Session(tmp_path / "run", "stream", **cli._orchestrator_options("codex"))
    await s.ready(env=dict(options.env or {}), share_note=options.share_note, record=options.record,
                  record_share=options.record_share)
    assert s.params("config/read") == [] and "developerInstructions" not in s.params("thread/start")[0]
    await s.close()


def test_a_start_given_record_share_on_over_an_unreadable_setting_shares(
        state: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (state / "chat").mkdir(parents=True, exist_ok=True)
    (state / "chat" / "config.json").write_text('{"record_share": "maybe"}', encoding="utf-8")
    args = cli.build_parser().parse_args(["--orchestrator", "codex", "--record-share", "on"])
    options = cli.record_reach(cli.session_options(args, saved=cli.load_saved()), "codex")
    assert options.share_note and options.env[record_cli.SHARE_ENV] == "on"


# --- R2. bridge job ids corrected by the wire ----------------------------------------------------------------------------


def _filed_from(state: Path, project: Path, events: list[Any]) -> dict[str, str | None]:
    """What the record files under the session, fed the Codex adapter's own events."""
    from test_chat_record_share import _filed

    rec = record.SessionRecord.open(state, route="codex", options=SessionOptions(cwd=str(project), record_share=True))
    assert rec is not None
    for event in events:
        rec.event(event)
    settle_record_now(state)
    return _filed(state)


async def test_two_calls_whose_log_matches_are_swapped_keep_both_jobs_filed(
        state: Path, project: Path, tmp_path: Path) -> None:
    from test_chat_codex import Session
    from test_chat_codex_jobs import GATE, TWIN, _both_found, _done_as, _iso, _twins, write_log

    from agent_bridge.chat.contract import TurnEnded

    logs_at = tmp_path / "bridge"
    steps, first = _twins(GATE + [_done_as("claude-11110002")])
    s = Session(tmp_path / "run", steps, bridge_state_dir=logs_at, close_cancel_seconds=0.3)
    await s.ready()
    await s.orch.send("two at once")
    logs = [write_log(logs_at, "claude-11110001", started_at=_iso(0)),
            write_log(logs_at, "claude-11110002", started_at=_iso(1))]
    assert await _both_found(s) == {first: "claude-11110001", TWIN: "claude-11110002"}
    await s.orch.refresh_usage()  # Codex says the first call's job is claude-11110002: the two are swapped
    await s.until(lambda e: isinstance(e, TurnEnded))
    session = s.orch._thread_id
    await s.close()
    for log in logs:
        log.end("cancelled", None)
    filed = _filed_from(state, project, s.events)
    assert filed.get("claude-11110001") == session and filed.get("claude-11110002") == session


async def test_a_wrong_job_whose_log_ended_first_loses_the_record_when_the_wire_names_the_right_one(
        state: Path, project: Path, tmp_path: Path) -> None:
    from test_chat_codex import Session
    from test_chat_codex_jobs import SCOUT_ONE_JOB, _has_job, _in_turn, _is_task, write_log

    from agent_bridge.chat.contract import TurnEnded

    logs_at = tmp_path / "bridge"
    s = Session(tmp_path / "run", _in_turn(gate=True), bridge_state_dir=logs_at)
    await s.ready()
    await s.orch.send("go")
    started = (await s.until(_is_task(state="started")))[-1]
    log = write_log(logs_at, "claude-0000bbbb")  # another job with the same arguments
    assert (await s.until(_has_job(started.task_id)))[-1].job_id == "claude-0000bbbb"
    log.end("completed", 0)  # it ends before Codex gives the call's own job id
    await s.until(_is_task(started.task_id, "finished"))
    await s.orch.refresh_usage()
    await s.until(lambda e: isinstance(e, TurnEnded))
    session = s.orch._thread_id
    await s.close()
    filed = _filed_from(state, project, s.events)
    assert filed.get(SCOUT_ONE_JOB) == session and "claude-0000bbbb" not in filed


# --- R4. a queued message on its way -------------------------------------------------------------------------------------


def _window(orch: ScriptedOrchestrator, project: Path) -> Any:
    from agent_bridge.chat.app import ChatApp

    return ChatApp(orch, SessionOptions(cwd=str(project)), tick=0.02)


async def test_a_queued_message_never_goes_after_the_session_ended_and_returns_to_the_box(project: Path) -> None:
    from test_chat_app import SIZE, started, wait_until

    from agent_bridge.chat.contract import SessionEnded, TurnEnded, TurnStarted

    orch = ScriptedOrchestrator(_ready(S1, project), [[TurnStarted("t1")], _turn("t2", "late")])
    app = _window(orch, project)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await app.submit("first")
        await wait_until(pilot, lambda: app.turn_id == "t1")
        await app.submit("queued")
        assert app.queue == ["queued"]
        orch.push(TurnEnded("t1"), SessionEnded("exited", 0))  # the session ends right behind the turn
        await wait_until(pilot, lambda: app.ended)
        for _ in range(10):
            await pilot.pause(0.02)
        assert [call.args[0] for call in orch.called("send")] == ["first"]
        assert app.queue == ["queued"]  # unsent, as a message still queued when a session ends is


@pytest.mark.parametrize("switch", [f"/resume {S2}", "/clear"])
async def test_a_queued_message_on_its_way_never_goes_into_a_session_switched_to(project: Path, switch: str) -> None:
    from test_chat_app import SIZE, started, wait_until

    from agent_bridge.chat.contract import Capabilities, SessionInfo, SessionReady, TurnStarted

    ready = SessionReady(session_id=S1, model="m", effort="low", mode="default", cwd=str(project),
                         capabilities=Capabilities(sessions=True), orchestrator="codex")
    orch = ScriptedOrchestrator(ready, [[TurnStarted("q")]], sessions=[[SessionInfo(S2, name="other")]])
    app = _window(orch, project)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        app.queue.append("queued")  # a message queued behind a turn that has just ended
        await app._send_queued()  # the turn's end sends it on its way ...
        await app.submit(switch)  # ... and the owner switches before it has gone
        await wait_until(pilot, lambda: not app._switching and (orch.called("send") or "queued" in app.prompt.text))
        names = [call.name for call in orch.calls]
        if orch.called("send"):  # it went first, to the session it was queued in
            assert [call.args[0] for call in orch.called("send")] == ["queued"]
            switched = [i for i, name in enumerate(names) if name in ("open_session", "new_session")]
            assert all(names.index("send") < i for i in switched)
        else:
            assert app.prompt.text.splitlines()[0] == "queued"


# --- R11. the handover after the record has the turn just ended ------------------------------------------------------


async def test_a_queued_fresh_starts_handover_has_the_turn_that_just_ended(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import threading

    from test_chat_app import SIZE, started, wait_until
    from test_chat_fresh_start import _scripted_window

    from agent_bridge.chat import handover

    seed_record(state, project)
    last = "The retry limit is now seven, set in uploader.py."
    write, read, flush = record.Writer._do, handover.handover_text, record.Writer.flush
    go = threading.Event()

    def slow(self: record.Writer, job: str, value: Any) -> None:
        if job == "batch" and any(entry.text == last for entry in value.entries):
            # the record's writer is slow to take the turn that has just ended: until the handover has been read,
            # or the window waits for it
            go.wait(10)
        write(self, job, value)

    def reading(*args: Any, **kwargs: Any) -> Any:
        try:
            return read(*args, **kwargs)
        finally:
            go.set()

    def waited(self: record.Writer, *args: Any) -> bool:
        go.set()
        return flush(self, *args)

    monkeypatch.setattr(record.Writer, "_do", slow)
    monkeypatch.setattr(record.Writer, "flush", waited)
    monkeypatch.setattr(handover, "handover_text", reading)
    orch = ScriptedOrchestrator(_ready(S1, project), [_turn("t0", last), _clear_step(project), _turn("t1", "first")],
                                delay=0.2)
    app = _scripted_window(orch, project, state)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await app.submit("first message")
        await wait_until(pilot, lambda: app.busy and app.turn_id is not None)
        cold(state)
        await app.submit(ASK)  # queued behind the running turn: it starts the session again
        await wait_until(pilot, lambda: len(orch.called("send")) >= 3 and not app.busy and not app.queue, timeout=15)
        sent = [call.args[0] for call in orch.called("send")]
        assert sent[1] == handover.CLEAR
        assert sent[2].startswith(handover.HEAD) and last in sent[2]


def _clear_step(project: Path) -> list[Any]:
    from agent_bridge.chat.contract import TurnEnded, TurnStarted

    return [TurnStarted("c"), _ready(S2, project), TurnEnded("c")]


# --- R5, R6, R7, R9. what keeps a turn out of the record ----------------------------------------------------------------


@pytest.mark.parametrize("command", ['bash -c "cd sub && cat .env"', "sh -c 'cd sub; cat .env'",
                                     'powershell -Command "Set-Location sub; Get-Content .env"'])
def test_a_folder_change_inside_a_quoted_command_keeps_a_secrets_files_turn_out(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch, command: str) -> None:
    from test_chat_record import act

    (project / "sub").mkdir()
    (project / "sub" / ".env").write_text("COLOR=blue\n", encoding="utf-8")
    steps = [act("command", text=command, tool="Bash", item_id="s1"),
             act("command_result", text=command, tool="Bash", output="COLOR=blue", exit_code=0, item_id="s1")]
    assert _kinds_after(state, monkeypatch, project, *steps) == ["owner"]


@pytest.mark.parametrize("command", ["cat ../config.toml", "cd .. && cd sub && cat ../config.toml"])
def test_a_secrets_store_file_reached_through_dot_dot_keeps_the_turn_out(
        state: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str) -> None:
    from test_chat_record import act

    store = tmp_path / "home" / ".codex"
    (store / "sub").mkdir(parents=True)
    (store / "config.toml").write_text("[mcp_servers.x]\n", encoding="utf-8")
    monkeypatch.chdir(store / "sub")
    steps = [act("command", text=command, tool="Bash", item_id="s1"),
             act("command_result", text=command, tool="Bash", output="[mcp_servers.x]", exit_code=0, item_id="s1")]
    assert _kinds_after(state, monkeypatch, store / "sub", *steps) == ["owner"]


def test_a_sub_agents_search_result_that_comes_after_its_parent_turn_ended_keeps_that_turn_out(
        state: Path, project: Path) -> None:
    from test_chat_record import act, entries, ready

    from agent_bridge.chat.contract import TaskActivity, TaskAnswer, TaskUpdated, TurnEnded, TurnStarted
    from agent_bridge.stream_events import StreamEvent

    (project / "sub").mkdir()
    (project / "sub" / ".env").write_text("COLOR=blue\n", encoding="utf-8")
    rec = record.SessionRecord.open(state, route="claude", options=SessionOptions(cwd=str(project)))
    assert rec is not None
    rec.event(ready(S1, project, "claude"))
    rec.owner(ASK)
    for event in [TurnStarted("t1"), TaskUpdated("agent-1", "started", kind="agent", name="finder"),
                  TaskActivity("agent-1", StreamEvent("tool_call", tool="Grep", input={"pattern": "COLOR",
                                                                                      "path": "sub"}, item_id="g1")),
                  act("message", text="The finder is looking."), TurnEnded("t1"),
                  # the parent turn has ended; the search's result comes now
                  TaskActivity("agent-1", StreamEvent("tool_result", output=".env:COLOR=blue", item_id="g1",
                                                      status="ok")),
                  TaskAnswer("agent-1", "COLOR is blue.", name="finder"),
                  TaskUpdated("agent-1", "finished", kind="agent", name="finder")]:
        rec.event(event)
    settle_record_now(state)
    texts = [row["text"] for row in entries(state) if row["session_id"] == S1]
    assert not [text for text in texts if "blue" in text or "finder is looking" in text], texts


@pytest.mark.parametrize("text", ['{"Authorization":" Basic ' + "ZXhhbXBsZTpzZWNyZXQ" + '"}',
                                  "Authorization: Negotiate " + "ZXhhbXBsZTpzZWNyZXQ",
                                  "authorization = ' Bearer " + "ZXhhbXBsZTpzZWNyZXQ" + "'"])
def test_an_authorization_value_spaced_in_its_quotes_or_of_any_scheme_never_reaches_the_file(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch, text: str) -> None:
    assert "reply" in _kinds_after(state, monkeypatch, project, reply="The header was " + text)
    data = b"".join(path.read_bytes() for path in state.iterdir() if path.name.startswith(record.DB_NAME))
    assert b"ZXhhbXBsZTpzZWNyZXQ" not in data and record.REMOVED.encode() in data


# --- R8. a folder named like a scrubbed one -----------------------------------------------------------------------------


def test_a_folder_whose_name_holds_the_scrub_mark_is_never_taken_for_a_scrubbed_one(
        state: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    one, marked = tmp_path / "token=one", tmp_path / f"token={record.REMOVED}"
    one.mkdir()
    marked.mkdir()
    conv = seed_record(state, one)
    monkeypatch.chdir(marked)
    started: list[str] = []
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: started.append(name) or (None, "started"))
    assert cli.main(["-p", ASK, "--carry-on", conv]) == 2
    assert not started


# --- R10. abc recall --id with a very long number -------------------------------------------------------------------------


def test_recall_by_an_id_of_thousands_of_digits_answers_with_a_short_line(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    seed_record(state, project)
    for name in (*record_cli.SESSION_ENV, record_cli.JOB_ENV, record_cli.SHARE_ENV):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", S1)
    capsys.readouterr()
    assert cli.main(["recall", "--id", "9" * 5000]) == 1
    out = capsys.readouterr().out
    assert out.startswith("abc recall: no entry") and len(out) < 200


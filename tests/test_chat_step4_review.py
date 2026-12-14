"""The end-of-step review of step 4: each finding shown by the run it is about, in a temp state folder.

The record (`record.db`) and the counts (`trace_events`) are seeded through abc's own writers, as earlier sessions
would have left them (`test_chat_fresh_start`'s helpers). No real CLI starts: the three CLIs' paths name files that do
not exist, and Claude Code's route runs on the stand-in of `test_chat_fresh_start` where a real route is needed.
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

import pytest
from test_chat_agy_sessions import _bridge, _job
from test_chat_fresh_start import (ASK, S1, S2, StandIn, _ready, _turn, cold, project, seed_counts,  # noqa: F401
                                   seed_record, state)

from agent_bridge.chat import cli, handover, record, trace
from agent_bridge.chat.claude import JOB_RUNNING, ClaudeOrchestrator
from agent_bridge.chat.scripted import ScriptedOrchestrator

S3 = "33333333-3333-4333-8333-333333333333"


def _scripted(monkeypatch: pytest.MonkeyPatch, project: Path, session: str = S1) -> ScriptedOrchestrator:
    orch = ScriptedOrchestrator(_ready(session, project), [_turn("t1", "done")])
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (orch, None))
    return orch


def _went_as_asked(orch: ScriptedOrchestrator, session: str = S1) -> None:
    """The session asked for was reopened and given the message as typed: no fresh start."""
    [start] = orch.called("start")
    assert start.args[0].resume == session
    assert [call.args[0] for call in orch.called("send")] == [ASK]


# --- 1. a conversation with no Claude Code session -------------------------------------------------------------------


def test_print_mode_never_starts_a_codex_conversation_again_on_claude_code(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seed_record(state, project, route="codex")
    seed_counts(state, calls=3, context=20_000 + handover.COLD_ABOVE, start=20_000,
                last_call=time.time() - handover.CACHE_LIFE_SECONDS - 60, route="codex")
    orch = _scripted(monkeypatch, project)
    assert cli.main(["-p", "-r", S1, ASK]) == 0  # Claude Code's route, with a Codex session's id
    _went_as_asked(orch)


# --- 2. print mode: the folder, a held session, the model and effort --------------------------------------------------


def test_print_mode_never_starts_again_a_conversation_of_another_folder(
        state: Path, project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    seed_record(state, elsewhere)
    cold(state)
    orch = _scripted(monkeypatch, project)
    assert cli.main(["-p", "-r", S1, ASK]) == 0  # run in `project`
    _went_as_asked(orch)


def test_print_mode_keeps_claude_codes_refusal_of_a_session_a_bridge_job_holds(
        state: Path, project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    seed_record(state, project)
    cold(state)
    bridge, store = _bridge(tmp_path)
    _job(store, "claude-1", session_id=S1, status="running", backend="claude")
    stand_in = StandIn(tmp_path)
    orch = ClaudeOrchestrator(command=stand_in.command, new_session_id=lambda: S2, bridge_state_dir=bridge)
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (orch, None))
    code = cli.main(["-p", "-r", S1, ASK])
    _out, err = capsys.readouterr()
    assert code != 0
    assert JOB_RUNNING.format(id=S1) in err
    assert not stand_in.log.exists()  # nothing was started: no new session beside the job's


def _counts_with(state: Path, session: str, *, model: str, effort: str) -> None:
    """Cold counts whose rows name the model and effort the session ran at, as `SessionTrace` writes them."""
    common = {"session_id": session, "route": "claude", "model": model, "effort": effort}
    last = time.time() - handover.CACHE_LIFE_SECONDS - 60
    assert trace.write(state, [
        trace.Row("session", "start", {"resumed": 0, "run": 1}, ts=last - 500, **common),
        trace.Row("usage", "call", {"calls": 1, "run": 1}, ts=last - 400, **common),
        trace.Row("usage", "turn", {"cached_read": 20_000, "run": 1}, ts=last - 399, **common),
        trace.Row("usage", "call", {"calls": 1, "run": 1}, ts=last, **common),
        trace.Row("usage", "turn", {"cached_read": 20_000 + handover.COLD_ABOVE, "run": 1}, ts=last + 1, **common)])


def test_print_mode_starts_the_new_session_at_the_old_ones_model_and_effort(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seed_record(state, project)
    _counts_with(state, S1, model="claude-opus-4-6", effort="high")
    orch = _scripted(monkeypatch, project, S2)
    assert cli.main(["-p", "-r", S1, ASK]) == 0
    [start] = orch.called("start")
    assert start.args[0].resume is None  # a fresh start
    assert (start.args[0].model, start.args[0].effort) == ("claude-opus-4-6", "high")


def test_print_mode_fresh_start_takes_a_model_and_effort_given_on_the_command_line(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seed_record(state, project)
    _counts_with(state, S1, model="claude-opus-4-6", effort="high")
    orch = _scripted(monkeypatch, project, S2)
    assert cli.main(["-p", "--model", "claude-haiku-5-5", "--effort", "low", "-r", S1, ASK]) == 0
    [start] = orch.called("start")
    assert start.args[0].resume is None
    assert (start.args[0].model, start.args[0].effort) == ("claude-haiku-5-5", "low")


# --- 17. the counts ---------------------------------------------------------------------------------------------------


def _rows(*turns: tuple[int, float]) -> list[trace.Row]:
    """A start, then turns of (calls, tokens) each."""
    rows, at = [trace.Row("session", "start", {"resumed": 0, "run": 1}, ts=1.0)], 2.0
    for calls, tokens in turns:
        for _ in range(calls):
            rows.append(trace.Row("usage", "call", {"calls": 1, "run": 1}, ts=at))
            at += 1
        rows.append(trace.Row("usage", "turn", {"cached_read": tokens, "run": 1} if tokens else {"run": 1}, ts=at))
        at += 1
    return rows


def test_a_turn_with_calls_and_no_tokens_is_passed_over_by_the_counts() -> None:
    first = handover.counts_from_rows(_rows((1, 0), (1, 45_000), (1, 65_000)))
    assert first is not None and (first.start, first.context) == (45_000, 65_000)
    last = handover.counts_from_rows(_rows((1, 20_000), (1, 150_000), (1, 0)))
    assert last is not None and (last.start, last.context) == (20_000, 150_000)


def test_the_counts_are_the_reopened_sessions_own_not_a_newer_sibling_sessions(state: Path, project: Path) -> None:
    conv = seed_record(state, project)
    cold(state)  # S1: cold, well above its start
    assert record.join_conversation(state, S2, conv, route="claude")
    seed_counts(state, S2, calls=2, context=16_000, start=15_000, last_call=time.time() - 30)  # newer and small
    now = time.time()

    def plan(session: str) -> handover.Plan | None:
        return handover.plan(state, state, session, ASK, route="claude", setting=True, record_on=True,
                             tracing_on=True, now=now, cwd=str(project))

    got = plan(S1)
    assert got is not None and got.trigger == "cold" and got.set_aside == handover.COLD_ABOVE
    assert plan(S2) is None


# --- 3. a carry-on's handover and a switch of session ----------------------------------------------------------------


def _carrying_window(state: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, ScriptedOrchestrator]:
    """`abc --orchestrator codex --carry-on A` (A: S1's conversation), its window kept rather than run; the route can
    switch sessions, and S2 (of another conversation) is listed."""
    from agent_bridge.chat.contract import Capabilities, SessionInfo, SessionReady

    conv = seed_record(state, project)
    seed_record(state, project, S2, route="codex",
                entries=[record.Entry("owner", "Another conversation's work.", "owner", turn=1, ts=9.0)])
    ready = SessionReady(session_id=S3, model="gpt-6-luna", effort="low", mode="default", cwd=str(project),
                         capabilities=Capabilities(sessions=True), orchestrator="codex")
    orch = ScriptedOrchestrator(ready, [_turn("t1", "done")], sessions=[[SessionInfo(S2, name="other")]])
    made: list[Any] = []
    monkeypatch.setattr(cli, "textual_available", lambda: True)
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (orch, None))
    monkeypatch.setattr("agent_bridge.chat.app.ChatApp.run", lambda self, *a, **k: made.append(self))
    cli.main(["--orchestrator", "codex", "--carry-on", conv])
    [app] = made
    return app, orch


@pytest.mark.parametrize("switch", [f"/resume {S2}", "/clear"])
async def test_a_carry_ons_handover_never_goes_to_a_session_switched_to_before_the_first_message(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch, switch: str) -> None:
    from test_chat_app import SIZE, started, wait_until

    app, orch = _carrying_window(state, project, monkeypatch)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await app.submit(switch)
        await wait_until(pilot, lambda: app.ready is not None and app.ready.session_id != S3)
        await app.submit(ASK)
        await wait_until(pilot, lambda: orch.called("send") and not app.busy)
        assert [call.args[0] for call in orch.called("send")] == [ASK]


# --- 4. a bridge job's id found from a log, then corrected -----------------------------------------------------------


async def test_a_bridge_job_id_corrected_by_the_wire_leaves_the_wrong_job_unfiled(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    from test_chat_app import SIZE, started, wait_until
    from test_chat_record_share import _filed, _recall

    from agent_bridge.chat import record_cli
    from agent_bridge.chat.app import ChatApp
    from agent_bridge.chat.contract import Capabilities, SessionOptions, SessionReady, TaskUpdated

    wrong, right = "codex-0aaaaaaa", "codex-0bbbbbbb"
    seed_record(state, project, route="codex")
    ready = SessionReady(session_id=S1, model="m", effort="low", mode="default", cwd=str(project),
                         capabilities=Capabilities(), orchestrator="codex")
    orch = ScriptedOrchestrator(ready, [])
    options = SessionOptions(cwd=str(project), resume=S1)
    app = ChatApp(orch, options, tick=0.02)
    app.record = record.SessionRecord.open(state, route="codex", options=options)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        # the call's job found in the bridge's logs first (another window's job with the same arguments), then the
        # job id the call's reply gives
        orch.push(TaskUpdated("call-1", "started", kind="bridge", job_id=wrong, backend="codex"))
        await wait_until(pilot, lambda: "call-1" in app.tasks)
        orch.push(TaskUpdated("call-1", "progress", kind="bridge", job_id=right, backend="codex"))
        await wait_until(pilot, lambda: app.tasks["call-1"].job_id == right)
    settle_record_now(state)
    filed = _filed(state)
    assert filed.get(right) == S1 and wrong not in filed
    code, out = _recall(monkeypatch, capsys, **{record_cli.JOB_ENV: wrong, "CODEX_THREAD_ID": S3})
    assert code == 1 and out.strip() == record_cli.NO_RECORD


def settle_record_now(state: Path) -> None:
    assert record.writer_for(state).flush(5)


# --- 5. sharing fails closed ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("saved", ['{"record": "off"}', '{"record_share": "maybe"}', '{"record_share": "off",',
                                   '{"record": "maybe"}'])
async def test_a_sub_agents_recall_gets_nothing_when_the_settings_do_not_say_the_record_is_shared(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
        saved: str) -> None:
    from test_chat_record_share import CHILD, _recall, _window_with_task

    from agent_bridge.chat import record_cli
    from agent_bridge.chat.contract import TaskUpdated

    seed_record(state, project, route="codex")
    await _window_with_task(state, project, "codex", TaskUpdated(CHILD, "started", kind="agent", name="explorer"),
                            share=True)
    code, out = _recall(monkeypatch, capsys, CODEX_THREAD_ID=CHILD)
    assert code == 0 and "retry limit of five" in out  # shared, with no settings file: the default
    (state / "chat").mkdir(parents=True, exist_ok=True)
    (state / "chat" / "config.json").write_text(saved, encoding="utf-8")
    code, out = _recall(monkeypatch, capsys, CODEX_THREAD_ID=CHILD)
    assert code == 1 and out.strip() == record_cli.NO_RECORD


async def test_record_share_on_given_over_a_saved_off_reaches_codexs_bridge_server(
        state: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from test_chat_codex import Session, _steps
    from test_chat_step4_round2 import config, with_config_read

    from agent_bridge.chat import record_cli

    (state / "chat").mkdir(parents=True, exist_ok=True)
    (state / "chat" / "config.json").write_text('{"record_share": "off"}', encoding="utf-8")
    args = cli.build_parser().parse_args(["--orchestrator", "codex", "--record-share", "on"])
    saved = cli.load_saved()
    options = cli.record_reach(cli.session_options(args, saved=saved), "codex")
    assert options.env[record_cli.SHARE_ENV] == "on"
    # Codex is asked for the owner's own developer instructions first (none set here)
    s = Session(tmp_path / "run", with_config_read(_steps("stream"), result=config(None)),
                **cli._orchestrator_options("codex"))
    await s.ready(env=dict(options.env), share_note=options.share_note)
    server = s.params("thread/start")[0]["config"]["mcp_servers"]["agent-bridge"]
    assert server["env"][record_cli.SHARE_ENV] == "on"
    await s.close()


# --- 6 to 10. what keeps a turn out of the record ---------------------------------------------------------------------


def _kinds_after(state: Path, monkeypatch: pytest.MonkeyPatch, project: Path, *steps: Any,
                 route: str = "claude", reply: str | None = None) -> list[str]:
    """The kinds of what one `abc -p` turn on `route`, with `steps` before its reply, left in the record."""
    from test_chat_record import REPLY, claude_turn, entries, play, ready

    orch = ScriptedOrchestrator(ready(S1, project, route), [claude_turn(project, *steps, reply=reply or REPLY)])
    argv = (["--orchestrator", route] if route != "claude" else []) + ["-p", ASK]
    assert play(monkeypatch, orch, *argv) == 0
    return [row["kind"] for row in entries(state)]


def test_a_search_hit_with_no_line_number_from_a_secrets_file_keeps_the_turn_out(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from test_chat_record import act

    (project / ".env").write_text("COLOR=blue\n", encoding="utf-8")
    steps = [act("command", text="grep -r COLOR .", tool="Bash", item_id="s1"),
             act("command_result", text="grep -r COLOR .", tool="Bash", output="./.env:COLOR=blue", exit_code=0,
                 item_id="s1")]
    assert _kinds_after(state, monkeypatch, project, *steps) == ["owner"]


def test_a_search_tools_hit_in_a_secrets_file_under_its_own_path_keeps_the_turn_out(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from test_chat_record import act

    (project / "sub").mkdir()
    (project / "sub" / ".env").write_text("SECRET=1\n", encoding="utf-8")
    steps = [act("tool_call", tool="Grep", input={"pattern": "SECRET", "path": "sub"}, item_id="s1"),
             act("tool_result", tool="Grep", output=".env:1:SECRET=1", item_id="s1", status="ok")]
    assert _kinds_after(state, monkeypatch, project, *steps) == ["owner"]


@pytest.mark.parametrize("command", ['cat "my folder/.env"', 'cd "my folder" && cat .env', "cd -- sub && cat .env",
                                     "cd -P sub && cat .env", "quoted store"])
def test_a_secrets_file_named_in_quotes_or_after_cd_options_keeps_the_turn_out(
        state: Path, project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str) -> None:
    from test_chat_record import act

    for folder in ("my folder", "sub"):
        (project / folder).mkdir()
        (project / folder / ".env").write_text("X=1\n", encoding="utf-8")
    if command == "quoted store":
        store = tmp_path / "home" / "GitHub CLI"
        store.mkdir(parents=True)
        (store / "hosts.yml").write_text("oauth_token: x\n", encoding="utf-8")
        command = f'type "{store / "hosts.yml"}"'
    steps = [act("command", text=command, tool="Bash", item_id="s1"),
             act("command_result", text=command, tool="Bash", output="X=1", exit_code=0, item_id="s1")]
    assert _kinds_after(state, monkeypatch, project, *steps) == ["owner"]


def test_a_file_tool_given_a_relative_path_in_a_secrets_folder_keeps_the_turn_out(
        state: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from test_chat_record import act

    home = tmp_path / "home" / ".codex"  # Codex's own folder, as the session's: its config.toml can hold a token
    home.mkdir(parents=True)
    (home / "config.toml").write_text("[mcp_servers.x]\n", encoding="utf-8")
    monkeypatch.chdir(home)
    steps = [act("tool_call", tool="Read", input={"file_path": "config.toml"}, item_id="s1"),
             act("tool_result", tool="Read", output="[mcp_servers.x]", item_id="s1", status="ok")]
    assert _kinds_after(state, monkeypatch, home, *steps) == ["owner"]


@pytest.mark.parametrize("text", ['{"Authorization": "Basic ' + "dXNlcjpwYXNzd29yZDEyMw" + '"}',
                                  'Authorization: "Basic ' + "dXNlcjpwYXNzd29yZDEyMw" + '"',
                                  "'authorization': 'Bearer " + "tokA1b2C3d4E5f6G7h8" + "'"])
def test_an_authorization_value_in_json_or_quotes_never_reaches_the_file(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch, text: str) -> None:
    assert "reply" in _kinds_after(state, monkeypatch, project, reply="The header was " + text)
    data = b"".join(path.read_bytes() for path in state.iterdir() if path.name.startswith(record.DB_NAME))
    assert b"dXNlcjpwYXNzd29yZDEyMw" not in data and b"tokA1b2C3d4E5f6G7h8" not in data
    assert record.REMOVED.encode() in data


async def test_a_codex_sub_agent_that_used_a_connector_once_does_not_keep_a_later_turns_reply_out(
        state: Path, project: Path) -> None:
    from test_chat_record import CHILD, REPLY, act, entries, ready

    from agent_bridge.chat.contract import SessionOptions, TaskActivity, TaskAnswer, TaskUpdated, TurnEnded, TurnStarted
    from agent_bridge.stream_events import StreamEvent

    options = SessionOptions(cwd=str(project))
    rec = record.SessionRecord.open(state, route="codex", options=options)
    assert rec is not None
    rec.event(ready(S1, project, "codex", "gpt-6-luna"))

    def turn(name: str, ask: str, child: list[Any], reply: str) -> None:
        rec.owner(ask)
        for event in [TurnStarted(name), TaskUpdated(CHILD, "started", kind="agent", name="mailer"), *child,
                      TaskUpdated(CHILD, "finished", kind="agent", name="mailer"), act("message", text=reply),
                      TurnEnded(name)]:
            rec.event(event)

    turn("t1", "Read my mail about the bucket.",
         [TaskActivity(CHILD, StreamEvent("tool_call", tool="codex_apps.gmail_search", input={"q": "bucket"},
                                          item_id="m1")),
          TaskAnswer(CHILD, "The mail says nothing new.", name="mailer")], "Nothing new in the mail.")
    turn("t2", ASK, [TaskActivity(CHILD, StreamEvent("command", text="cat uploader.py", item_id="c1")),
                     TaskAnswer(CHILD, "RETRIES is 5.", name="mailer")], REPLY)
    assert record.writer_for(state).flush(5)
    replies = [row["text"] for row in entries(state) if row["kind"] == "reply" and row["source"] == "model"]
    assert replies == [REPLY]  # the first turn's reply left out, the later one kept


# --- 11. the folder check on scrubbed paths ---------------------------------------------------------------------------


def test_a_conversation_of_a_folder_that_only_scrubs_the_same_is_not_carried_on_here(
        state: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    from agent_bridge.chat import carry

    one, two = tmp_path / "token=one", tmp_path / "token=two"
    one.mkdir()
    two.mkdir()
    conv = seed_record(state, one)
    monkeypatch.chdir(two)
    started: list[str] = []
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: started.append(name) or (None, "started"))
    assert cli.main(["-p", ASK, "--carry-on", conv]) == 2
    assert not started
    assert carry.ELSEWHERE.format(conversation=conv, project=record.scrub(str(one))) in capsys.readouterr().err


# --- 12 and 13. the window while a fresh start is under way ----------------------------------------------------------


def _clear_turn(project: Path) -> list[Any]:
    from agent_bridge.chat.contract import TurnEnded, TurnStarted

    return [TurnStarted("c"), _ready(S2, project), TurnEnded("c")]


async def test_a_message_sent_while_the_new_session_is_filed_waits_behind_the_handover(
        state: Path, project: Path) -> None:
    import asyncio
    import sqlite3

    from test_chat_app import SIZE, started, wait_until
    from test_chat_fresh_start import _scripted_window

    seed_record(state, project)
    cold(state)
    orch = ScriptedOrchestrator(_ready(S1, project), [_clear_turn(project), _turn("t1", "first"),
                                                       _turn("t2", "second")], delay=0.05)
    app = _scripted_window(orch, project, state)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        holder = sqlite3.connect(record.db_path(state), isolation_level=None)
        holder.execute("BEGIN IMMEDIATE")  # the record is slow to take the new session: the fresh start waits
        try:
            asyncio.get_running_loop().create_task(app.submit(ASK))
            # the clear's turn has ended, and the fresh start is still filing the new session
            await wait_until(pilot, lambda: app._fresh is not None and app._fresh.ended.is_set())
            await app.submit("typed meanwhile")
        finally:
            holder.execute("ROLLBACK")
            holder.close()
        await wait_until(pilot, lambda: len(orch.called("send")) >= 3 and not app.busy and not app.queue,
                         timeout=15)
        sent = [call.args[0] for call in orch.called("send")]
        assert sent[0] == handover.CLEAR
        assert sent[1].startswith(handover.HEAD) and sent[1].endswith(ASK)
        assert sent[2:] == ["typed meanwhile"]


async def test_a_queued_message_that_starts_the_session_again_goes_with_its_handover(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from test_chat_app import SIZE, started, wait_until
    from test_chat_fresh_start import _scripted_window, notices

    seed_record(state, project)
    monkeypatch.setattr(handover, "CLEAR_WAIT_SECONDS", 2.0)
    orch = ScriptedOrchestrator(_ready(S1, project), [_turn("t0", "zero"), _clear_turn(project),
                                                       _turn("t1", "first")], delay=0.2)
    app = _scripted_window(orch, project, state)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await app.submit("first message")  # nothing on record above the start yet: sent as typed
        await wait_until(pilot, lambda: app.busy and app.turn_id is not None)
        cold(state)  # the turn running takes the conversation past the line
        await app.submit(ASK)  # queued behind it
        assert app.queue == [ASK]
        await wait_until(pilot, lambda: len(orch.called("send")) >= 3 and not app.busy and not app.queue,
                         timeout=15)
        sent = [call.args[0] for call in orch.called("send")]
        assert sent[:2] == ["first message", handover.CLEAR]
        assert sent[2].startswith(handover.HEAD) and sent[2].endswith(ASK)
        assert not [text for text in notices(app) if text == handover.CLEAR_LATE.format(seconds=2)]


# --- 14. the other CLI's session id in the child's environment --------------------------------------------------------


@pytest.mark.parametrize("route", ["claude", "codex"])
def test_abc_started_from_the_other_clis_shell_leaves_its_session_id_out_of_the_agents_shell(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
        route: str) -> None:
    from test_chat_fresh_start import QUESTION

    from agent_bridge.chat import claude, codex, record_cli

    seed_record(state, project, route=route)
    other, own = ("CODEX_THREAD_ID", "CLAUDE_CODE_SESSION_ID") if route == "claude" else \
        ("CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID")
    monkeypatch.setenv(other, S3)  # abc started from a shell of the other CLI's session
    cli.drop_outer_session_ids(os.environ)  # what `cli.main` does before it starts a session
    env = claude.host_env() if route == "claude" else codex.child_env()
    env[own] = S1  # what the agent's CLI sets for its own shell
    for name in (*record_cli.SESSION_ENV, record_cli.JOB_ENV, record_cli.SHARE_ENV):
        monkeypatch.delenv(name, raising=False)
    for name in (*record_cli.SESSION_ENV, record_cli.JOB_ENV):
        if name in env:
            monkeypatch.setenv(name, env[name])
    capsys.readouterr()
    assert cli.main(["recall", QUESTION]) == 0
    assert "retry limit of five" in capsys.readouterr().out


def test_abc_takes_an_outer_sessions_ids_out_of_its_environment_before_it_starts_a_session(
        monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """Through `cli.main` itself: a start that gets past the recall and record commands (here it ends at the parser's
    own refusal of `--output-format` without `-p`) has dropped both ids; `abc recall` has not, since it reads them."""
    from agent_bridge.chat import record_cli

    for name in record_cli.SESSION_ENV:
        monkeypatch.setenv(name, S3)
    assert cli.main(["recall"]) != 0  # no question: usage, and the ids are still there for a real lookup
    assert all(os.environ.get(name) == S3 for name in record_cli.SESSION_ENV)
    with pytest.raises(SystemExit):
        cli.main(["--output-format", "json", "hello"])
    capsys.readouterr()
    assert not [name for name in record_cli.SESSION_ENV if name in os.environ]


# --- 15. --carry-on with no id ----------------------------------------------------------------------------------------


def test_carry_on_with_no_id_passes_over_a_newer_conversation_with_nothing_on_record(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    from test_chat_carry_on import _codex
    from test_chat_fresh_start import GOAL

    from agent_bridge.chat.contract import SessionOptions

    conv = seed_record(state, project)
    time.sleep(0.01)
    empty = record.SessionRecord.open(state, route="claude", options=SessionOptions(cwd=str(project)))
    assert empty is not None
    empty.event(_ready(S2, project))  # a session that was opened and left with no message: its conversation is made
    assert record.writer_for(state).flush(5)
    orch = _codex("44444444-4444-4444-8444-444444444444", project)
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (orch, None))
    assert cli.main(["-p", ASK, "--orchestrator", "codex", "--carry-on"]) == 0
    [sent] = [call.args[0] for call in orch.called("send")]
    assert GOAL in sent
    assert f"Carrying on conversation {conv} " in capsys.readouterr().err


def test_carry_on_of_a_conversation_with_nothing_on_record_never_says_a_handover_goes(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    from test_chat_carry_on import _codex

    from agent_bridge.chat import carry
    from agent_bridge.chat.contract import SessionOptions

    empty = record.SessionRecord.open(state, route="claude", options=SessionOptions(cwd=str(project)))
    assert empty is not None
    empty.event(_ready(S2, project))
    assert record.writer_for(state).flush(5)
    orch = _codex("44444444-4444-4444-8444-444444444444", project)
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (orch, None))
    assert cli.main(["-p", ASK, "--orchestrator", "codex", "--carry-on", S2]) == 0
    assert [call.args[0] for call in orch.called("send")] == [ASK]
    err = capsys.readouterr().err
    assert "short handover" not in err and carry.EMPTY.split("{")[0] in err


# --- 16. a session picked before the start --------------------------------------------------------------------------


async def test_a_session_picked_before_the_start_is_counted_as_reopened(state: Path, project: Path) -> None:
    from test_chat_app import SIZE, started, wait_until
    from test_chat_claude_pick import _Saved

    from agent_bridge.chat.app import ChatApp
    from agent_bridge.chat.contract import SessionInfo, SessionOptions

    seed_record(state, project)
    cold(state)
    orch = _Saved(_ready(S1, project), [], saved=[SessionInfo(S1, preview="the uploader", used_at=1.0)])
    given = SessionOptions(cwd=str(project))  # `abc -r` with no id
    app = ChatApp(orch, given, tick=0.02, history_path=None, pick_session=True)
    app.trace = trace.SessionTrace.open(state, route="claude", options=given)
    async with app.run_test(size=SIZE) as pilot:
        await wait_until(pilot, lambda: app.choice.is_open and app.focused is app.choice)
        await pilot.press("1")
        await started(pilot, app)
    assert trace.writer_for(state).flush(5)
    rows = trace.session_rows(state, [S1]) or []
    starts = [row.counts.get("resumed") for row in rows if (row.kind, row.name) == ("session", "start")]
    assert starts[-1] == 1  # the picked session's own start: reopened
    counts = handover.counts_from_rows(rows)
    assert counts is not None and counts.context - counts.start == handover.COLD_ABOVE  # its earlier turns still count


# --- 18. the settings put back after a fresh start --------------------------------------------------------------------


class _NoEffort(ScriptedOrchestrator):
    async def set_effort(self, effort: str) -> None:
        from agent_bridge.chat.contract import Unsupported

        self.calls.append(type(self.calls[0])("set_effort", (effort,)))
        raise Unsupported("this effort cannot be set in a running session")


async def test_a_refused_effort_after_a_fresh_start_still_puts_the_mode_back(state: Path, project: Path) -> None:
    import dataclasses

    from test_chat_app import SIZE, started, wait_until
    from test_chat_fresh_start import _scripted_window

    from agent_bridge.chat.contract import TurnEnded, TurnStarted

    seed_record(state, project)
    cold(state)
    after = dataclasses.replace(_ready(S2, project), effort="high")  # the new session comes back at another effort
    orch = _NoEffort(_ready(S1, project, mode="acceptEdits"),
                     [[TurnStarted("c"), after, TurnEnded("c")], _turn("t1", "done")])
    app = _scripted_window(orch, project, state)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await app.submit(ASK)
        await wait_until(pilot, lambda: len(orch.called("send")) == 2 and not app.busy and app.turn_id is None)
        assert [call.args for call in orch.called("set_effort")] == [("low",)]
        assert [call.args for call in orch.called("set_mode")] == [("acceptEdits",)]


# --- 19. a file read again by a sub-agent ----------------------------------------------------------------------------


def test_a_file_read_again_by_a_sub_agent_keeps_the_sub_agents_own_route_and_model(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from test_chat_record import CHILD, REPLY, act, entries, play, ready

    from agent_bridge.chat.contract import TaskActivity, TaskUpdated, TurnEnded, TurnStarted
    from agent_bridge.stream_events import StreamEvent

    read = "cat uploader.py"
    turn = [TurnStarted("t1"),
            act("command", text=read, item_id="c1"),
            act("command_result", text=read, output="RETRIES = 5", exit_code=0, item_id="c1"),
            TaskUpdated(CHILD, "started", kind="agent", backend="nvidia", model="nemotron-mini", name="checker"),
            TaskActivity(CHILD, StreamEvent("command", text=read, item_id="c2")),
            TaskUpdated(CHILD, "finished", kind="agent", backend="nvidia", model="nemotron-mini", name="checker"),
            act("message", text=REPLY),
            TurnEnded("t1")]
    orch = ScriptedOrchestrator(ready(S1, project, "codex", "gpt-6-luna"), [turn])
    assert play(monkeypatch, orch, "--orchestrator", "codex", "-p", ASK) == 0
    [looked] = [row for row in entries(state) if row["kind"] == "looked"]
    assert (looked["source"], looked["route"], looked["model"]) == ("sub-agent", "nvidia", "nemotron-mini")


# --- 20. abc recall --id ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("given", "code"), [("\u00b2", 2), ("\u0663", 2), ("9" * 30, 1)])
def test_recall_by_an_id_that_is_no_plain_number_or_too_big_answers_with_a_line(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
        given: str, code: int) -> None:
    from agent_bridge.chat import record_cli

    seed_record(state, project)
    for name in (*record_cli.SESSION_ENV, record_cli.JOB_ENV, record_cli.SHARE_ENV):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", S1)
    capsys.readouterr()
    assert cli.main(["recall", "--id", given]) == code
    out = capsys.readouterr().out
    assert (record_cli.RECALL_USAGE in out) if code == 2 else (f"no entry {given}" in out)


# --- the standing line ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("argv", "given"), [([], True), (["--record-share", "off"], False),
                                             (["--record", "off"], False)])
def test_claude_code_is_started_with_the_standing_line_only_when_the_record_is_on_and_shared(
        state: Path, project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, argv: list[str],
        given: bool) -> None:
    from agent_bridge.chat import record_cli

    stand_in = StandIn(tmp_path)
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (stand_in.orchestrator(), None))
    assert cli.main([*argv, "-p", ASK]) == 0
    seed_record(state, project)  # and a session reopened: the same line again, at its start
    assert cli.main([*argv, "-p", "-r", S1, ASK]) == 0
    starts = stand_in.starts()
    assert len(starts) == 2
    for start in starts:
        if given:
            at = start.index("--append-system-prompt")
            assert start[at + 1] == record_cli.STANDING_LINE
        else:
            assert "--append-system-prompt" not in start


@pytest.mark.parametrize(("argv", "given"), [([], True), (["--record-share", "off"], False),
                                             (["--record", "off"], False)])
async def test_codex_threads_get_the_standing_line_only_when_the_record_is_on_and_shared(
        state: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, argv: list[str], given: bool) -> None:
    from test_chat_codex import Session, _steps
    from test_chat_step4_round2 import config, with_config_read

    from agent_bridge.chat import record_cli

    args = cli.build_parser().parse_args(["--orchestrator", "codex", *argv])
    options = cli.record_reach(cli.session_options(args, saved=cli.load_saved()), "codex")
    # with the line to send, Codex is asked for the owner's own developer instructions first (none set here)
    steps = with_config_read(_steps("stream"), result=config(None)) if options.share_note else _steps("stream")
    s = Session(tmp_path / "run", steps, **cli._orchestrator_options("codex"))
    await s.ready(env=dict(options.env or {}), share_note=options.share_note, record=options.record,
                  record_share=options.record_share)
    [start] = s.params("thread/start")
    assert start.get("developerInstructions") == (record_cli.STANDING_LINE if given else None)
    await s.close()


async def test_a_codex_thread_reopened_gets_the_same_standing_line(tmp_path: Path) -> None:
    from test_chat_codex import Session
    from test_chat_codex_resume import THREAD, _here, _settled, _steps
    from test_chat_step4_round2 import config, with_config_read

    from agent_bridge.chat import record_cli

    s = Session(tmp_path, with_config_read(_here(_steps("resume_steer"), tmp_path), result=config(None)))
    await s.ready(resume=THREAD, share_note=True)
    await _settled(s)
    [resumed] = s.params("thread/resume")
    assert resumed["developerInstructions"] == record_cli.STANDING_LINE
    await s.close()

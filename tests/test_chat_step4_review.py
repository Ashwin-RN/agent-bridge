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


# --- 4. a bridge job's id found from a log, then corrected -----------------------------------------------------------


def settle_record_now(state: Path) -> None:
    assert record.writer_for(state).flush(5)


# --- 5. sharing fails closed ------------------------------------------------------------------------------------------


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


def _command(command: str, output: str) -> tuple[Any, ...]:
    from test_chat_record import act

    return (act("command", text=command, tool="Bash", item_id="s1"),
            act("command_result", text=command, tool="Bash", output=output, exit_code=0, item_id="s1"))


def _tool(tool: str, given: dict[str, Any], output: str) -> tuple[Any, ...]:
    from test_chat_record import act

    return (act("tool_call", tool=tool, input=given, item_id="s1"),
            act("tool_result", tool=tool, output=output, item_id="s1", status="ok"))


ENV_IN_TWO = {"project/my folder/.env": "X=1\n", "project/sub/.env": "X=1\n"}
BLUE_IN_SUB = {"project/sub/.env": "COLOR=blue\n"}
CODEX_CONFIG = {"home/.codex/config.toml": "[mcp_servers.x]\n"}  # Codex's own folder: its config.toml can hold a token


# Each case: the files written under the test's folder, the folder the turn runs in (the project when None), and the
# steps of the turn ({hosts} in a command is the path of the GitHub CLI's store written here). A file of None is a
# folder.
@pytest.mark.parametrize(("files", "cwd", "steps"), [
    pytest.param({"project/.env": "COLOR=blue\n"}, None, ("command", "grep -r COLOR .", "./.env:COLOR=blue"),
                 id="a search hit with no line number"),
    pytest.param({"project/sub/.env": "SECRET=1\n"}, None,
                 ("tool", "Grep", {"pattern": "SECRET", "path": "sub"}, ".env:1:SECRET=1"),
                 id="a search tool's hit under its own path"),
    *[pytest.param(ENV_IN_TWO, None, ("command", command, "X=1"), id=f"named in quotes or after cd options: {command}")
      for command in ('cat "my folder/.env"', 'cd "my folder" && cat .env', "cd -- sub && cat .env",
                      "cd -P sub && cat .env")],
    pytest.param({**ENV_IN_TWO, "home/GitHub CLI/hosts.yml": "oauth_token: x\n"}, None,
                 ("command", 'type "{hosts}"', "X=1"), id="a store in quotes"),
    pytest.param(CODEX_CONFIG, "home/.codex", ("tool", "Read", {"file_path": "config.toml"}, "[mcp_servers.x]"),
                 id="a file tool given a relative path in a secrets folder"),
    *[pytest.param(BLUE_IN_SUB, None, ("command", command, "COLOR=blue"), id=f"a folder change inside: {command}")
      for command in ('bash -c "cd sub && cat .env"', "sh -c 'cd sub; cat .env'",
                      'powershell -Command "Set-Location sub; Get-Content .env"')],
    *[pytest.param({**CODEX_CONFIG, "home/.codex/sub": None}, "home/.codex/sub",
                   ("command", command, "[mcp_servers.x]"), id=f"a store reached through dot dot: {command}")
      for command in ("cat ../config.toml", "cd .. && cd sub && cat ../config.toml")],
])
def test_a_turn_that_reads_a_secrets_file_is_kept_out_of_the_record(
        state: Path, project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, files: dict[str, str | None],
        cwd: str | None, steps: tuple[Any, ...]) -> None:
    for rel, content in files.items():
        if content is None:
            (tmp_path / rel).mkdir(parents=True)
            continue
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(content, encoding="utf-8")
    where = project if cwd is None else tmp_path / cwd
    monkeypatch.chdir(where)
    kind, *rest = steps
    if kind == "command":
        made = _command(rest[0].replace("{hosts}", str(tmp_path / "home" / "GitHub CLI" / "hosts.yml")), rest[1])
    else:
        made = _tool(*rest)
    assert _kinds_after(state, monkeypatch, where, *made) == ["owner"]


VALUES = ("dXNlcjpwYXNzd29yZDEyMw", "tokA1b2C3d4E5f6G7h8", "ZXhhbXBsZTpzZWNyZXQ")


@pytest.mark.parametrize("text", ['{"Authorization": "Basic ' + VALUES[0] + '"}',
                                  'Authorization: "Basic ' + VALUES[0] + '"',
                                  "'authorization': 'Bearer " + VALUES[1] + "'",
                                  '{"Authorization":" Basic ' + VALUES[2] + '"}',
                                  "Authorization: Negotiate " + VALUES[2],
                                  "authorization = ' Bearer " + VALUES[2] + "'"])
def test_an_authorization_value_of_any_scheme_in_json_or_quotes_spaced_or_not_never_reaches_the_file(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch, text: str) -> None:
    assert "reply" in _kinds_after(state, monkeypatch, project, reply="The header was " + text)
    data = b"".join(path.read_bytes() for path in state.iterdir() if path.name.startswith(record.DB_NAME))
    assert not [value for value in VALUES if value.encode() in data]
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


@pytest.mark.parametrize(("given", "code"), [("\u00b2", 2), ("\u0663", 2), ("9" * 30, 1), ("9" * 5000, 1)])
def test_recall_by_an_id_that_is_no_plain_number_or_too_big_answers_with_a_short_line(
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
    if code == 2:
        assert record_cli.RECALL_USAGE in out
    else:  # the id is named in full only when it is short enough to read
        assert out.startswith("abc recall: no entry") and len(out) < 200
        assert len(given) > 100 or f"no entry {given}" in out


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

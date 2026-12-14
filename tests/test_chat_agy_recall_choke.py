"""The second review of part A2: every write that gives a session's row its route or model goes through one decision in
the record (`record._row`), which says the line when the write puts the conversation on a provider it has never been
on. Each test is a fault the review found, seen failing before its fix or with that behaviour broken on purpose.

The line is a safety matter: a row must never hold a provider the owner was not shown a line for. A line said twice is
acceptable, a line missed is not.

Claude Code, Codex and agy are the scripted orchestrator here: only what abc does with their events counts. No real CLI
starts. `AGENT_BRIDGE_NEON_MODEL` is taken out of the environment for every test (`test_chat_agy_recall_review.py`).
"""

from __future__ import annotations

import copy
import os
import stat
from pathlib import Path
from typing import Any

import pytest
from test_chat_agy_recall import ASK, S3, _job, _jobs, _shared_lines, _target
from test_chat_agy_recall_review import _job_line, _no_neon_default, _run, _seed, _session
from test_chat_agy_record import S1, S2, project, state
from test_chat_app import SIZE, started, wait_until
from test_chat_fresh_start import notices, seed_record, settle_record
from test_chat_record import ready

from agent_bridge.chat import carry, cli, record
from agent_bridge.chat.app import ChatApp
from agent_bridge.chat.contract import (CallFailed, Capabilities, Notice, SessionOptions, SessionReady, SlashCommand,
                                        TurnEnded, TurnStarted)
from agent_bridge.chat.scripted import ScriptedOrchestrator

_ = (state, project, _no_neon_default)  # the fixtures, used by name


def _anthropic(lines: list[str]) -> list[str]:
    return [line for line in lines if "record goes to another provider" in line and line.endswith("goes to Anthropic.")]


# --- A. agy's model as agy says it, also in a repeated SessionReady ---------------------------------------------------


async def test_a_switch_agy_says_with_a_repeated_session_ready_to_another_maker_says_so_once(
        state: Path, project: Path) -> None:
    """agy says a model switch that leaves no thinking level with SessionReady again, not StateChanged (`agy.py`)."""
    _seed(state, project, S1, "agy", "gemini-4-neon")
    orch = ScriptedOrchestrator(ready(S1, project, "agy", "gemini-4-neon"), [])
    options = SessionOptions(cwd=str(project), resume=S1)
    app = ChatApp(orch, options, tick=0.02)
    app.record = record.SessionRecord.open(state, route="agy", options=options)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        orch.push(ready(S1, project, "agy", "claude-opus-high"))
        await wait_until(pilot, lambda: len(_anthropic(notices(app))) == 1)
        assert "claude-opus-high" in _anthropic(notices(app))[0]
        orch.push(ready(S1, project, "agy", "claude-sonnet-high"))
        await wait_until(pilot, lambda: app.ready is not None and app.ready.model == "claude-sonnet-high")
        assert app.record.writer.flush(5)
        await pilot.pause(0.2)
        assert len(_anthropic(notices(app))) == 1  # Anthropic has had it in this conversation already
    settle_record(state)


def test_a_reopened_agy_session_that_names_no_model_is_on_a_maker_abc_does_not_know(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """Reopened with Gemini asked for, agy names no model: the model asked for is not the one it runs."""
    _seed(state, project, S1, "agy", "gemini-4-neon")
    orch = ScriptedOrchestrator(SessionReady(session_id=S1, model=None, effort=None, mode="default", cwd=str(project),
                                             capabilities=Capabilities(), orchestrator="agy"),
                                [[TurnStarted("t1"), TurnEnded("t1")]])
    lines = _shared_lines(_run(monkeypatch, capsys, orch, "--orchestrator", "agy", "-r", S1, "--model",
                               "gemini-4-neon"))
    assert lines == ["abc: " + record.SHARED.format(who=record.SHARED_AGY, provider=record.UNKNOWN_MAKER)]


# --- B. the carry-on's line for the model agy runs, as the session is filed -------------------------------------------


async def test_the_window_says_the_maker_of_the_model_agy_runs_as_soon_as_the_carried_session_is_filed(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Asked for Gemini, agy runs a GPT model. The session's row puts the conversation on OpenAI as soon as it is filed,
    so the line comes then, before any message, and whether or not one is ever sent."""
    conv = seed_record(state, project, S1, route="claude")
    orch = _target("agy", S3, project, "gpt-oss")
    made: list[Any] = []
    monkeypatch.setattr(cli, "textual_available", lambda: True)
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (orch, None))
    monkeypatch.setattr(cli, "saved_start", lambda *a, **k: {})
    monkeypatch.setattr("agent_bridge.chat.app.ChatApp.run", lambda self, *a, **k: made.append(self))
    cli.main(["--orchestrator", "agy", "--model", "gemini-4-neon", "--carry-on", conv])
    [app] = made
    openai = carry.CROSS.format(provider="OpenAI")
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await wait_until(pilot, lambda: openai in notices(app))
        assert orch.called("send") == []
        assert carry.CROSS.format(provider="Google") in notices(app)  # the start's line, at the model asked for
        assert notices(app).count(openai) == 1
    settle_record(state)


# --- C. /clear after a session reopened from another folder -----------------------------------------------------------


def test_clear_after_an_agy_session_reopened_from_another_folder_says_nothing_of_the_old_conversation(
        state: Path, project: Path, tmp_path: Path) -> None:
    """The new session starts a conversation of its own (a conversation keeps one folder): the old one is not put on
    its maker, so there is nothing to say."""
    old = _seed(state, project, S1, "agy", "gemini-4-neon")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    folders = {S1: str(project), S2: str(elsewhere)}
    work = record.SessionRecord(state, route="agy", options=SessionOptions(cwd=str(elsewhere), resume=S1),
                                folder=folders.get)
    work.event(ready(S1, elsewhere, "agy", "gemini-4-neon"))  # reopened here: agy names its own folder
    work.event(ready(S2, elsewhere, "agy", "claude-opus-high"))  # `/clear`, at a Claude model
    assert work.writer.flush(5)
    assert work.take_lines() == []
    conn = record.open_ro(state)
    assert conn is not None
    try:
        new = record._conversation_of(conn, S2)
        assert new is not None and new != old
        assert record.conversation_providers(conn, old) == {"Google"}
    finally:
        conn.close()


# --- D. a job's backend named only later ------------------------------------------------------------------------------


def test_a_jobs_backend_named_only_later_is_kept_for_a_later_run(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """A Claude Code session's job is found before its backend is known, then names agy. In a later run of the same
    conversation another job on agy gets no line: the record kept the backend as well as the model."""
    unnamed = _job("c1", "neon-0000000a", None)  # type: ignore[arg-type]
    events = [unnamed, _job("c1", "neon-0000000a", "neon", None, "progress"),
              _job("c1", "neon-0000000a", "neon", None, "finished")]
    first = _shared_lines(_run(monkeypatch, capsys, _session("claude", S1, project, "claude-haiku-5-5", *events)))
    assert first == [_job_line("neon-0000000a", None, "an unknown provider"),
                     _job_line("neon-0000000a", "neon", "Google")]
    later = _session("claude", S1, project, "claude-haiku-5-5", *_jobs(("c1", "neon-0000000b", "neon", None)))
    assert _shared_lines(_run(monkeypatch, capsys, later, "-r", S1)) == []


# --- F. print mode under --carry-on: a command typed, a start refused -------------------------------------------------


def test_a_command_typed_under_carry_on_says_the_line_before_it_goes(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """`/compact` goes as typed, with no handover, into a session already filed under the conversation: its agent can
    run `abc recall` at once, so the line is said before it goes."""
    conv = seed_record(state, project, S1, route="claude")
    orch = ScriptedOrchestrator(SessionReady(session_id=S3, model="gpt-6-luna", effort="low", mode="default",
                                             cwd=str(project), capabilities=Capabilities(slash_passthrough=True),
                                             orchestrator="codex"), [[TurnStarted("t1"), TurnEnded("t1")]])
    before: list[str] = []
    send = orch.send

    async def sending(text: str, *more: Any) -> Any:
        before.append(capsys.readouterr().err)  # stderr up to the send
        return await send(text, *more)

    monkeypatch.setattr(orch, "send", sending)
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (orch, None))
    capsys.readouterr()
    assert cli.main(["-p", "--orchestrator", "codex", "--carry-on", conv, "/compact"]) == 0
    after = capsys.readouterr().err
    crossed = "abc: " + carry.CROSS.format(provider="OpenAI")
    assert [call.args[0] for call in orch.called("send")] == ["/compact"]
    assert crossed in before[0] and (before[0] + after).count(crossed) == 1


def test_a_route_command_typed_under_carry_on_says_the_line_before_it_runs(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """A command the route runs itself (contract rule 12) goes with no handover, in a session already filed under the
    conversation: the line is said before it runs."""
    conv = seed_record(state, project, S1, route="claude")
    orch = ScriptedOrchestrator(SessionReady(session_id=S3, model="gpt-6-luna", effort="low", mode="default",
                                             cwd=str(project), capabilities=Capabilities(run_command=True),
                                             orchestrator="codex", slash_commands=(SlashCommand("compact"),)),
                                commands={"compact": [Notice("The conversation was compacted.")]})
    before: list[str] = []
    run_command = orch.run_command

    async def running(name: str, argument: str = "") -> Any:
        before.append(capsys.readouterr().err)  # stderr up to the command
        return await run_command(name, argument)

    monkeypatch.setattr(orch, "run_command", running)
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (orch, None))
    capsys.readouterr()
    assert cli.main(["-p", "--orchestrator", "codex", "--carry-on", conv, "/compact"]) == 0
    after = capsys.readouterr().err
    crossed = "abc: " + carry.CROSS.format(provider="OpenAI")
    assert [call.args for call in orch.called("run_command")] == [("compact", "")]
    assert crossed in before[0] and (before[0] + after).count(crossed) == 1


class _RefusesItsMode(ScriptedOrchestrator):
    async def start(self, options: SessionOptions) -> None:
        await super().start(options)
        self._queue.put_nowait(CallFailed("set_mode", "codex refused the mode"))


def test_a_carry_on_whose_start_is_refused_after_the_session_is_ready_still_says_the_line(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """The new session was filed under the conversation when it was ready; the run ends before anything is sent."""
    conv = seed_record(state, project, S1, route="claude")
    orch = _RefusesItsMode(ready(S3, project, "codex", "gpt-6-luna"), [[TurnStarted("t1"), TurnEnded("t1")]])
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (orch, None))
    monkeypatch.setattr(cli, "saved_start", lambda *a, **k: {})
    capsys.readouterr()
    code = cli.main(["-p", ASK, "--orchestrator", "codex", "--carry-on", conv])
    err = capsys.readouterr().err
    assert code != 0 and orch.called("send") == []
    assert err.count("abc: " + carry.CROSS.format(provider="OpenAI")) == 1


# --- H. a record that can be read but not written ---------------------------------------------------------------------


def test_a_record_that_cannot_be_written_still_tells_of_a_job_naming_another_maker(state: Path, project: Path) -> None:
    """The job was filed; its row cannot take the GPT model it names later, but `abc recall` still reads the record
    for it, so the line is said all the same."""
    seed_record(state, project, S1, route="claude")
    work = record.SessionRecord(state, route="claude", options=SessionOptions(cwd=str(project), resume=S1))
    work.event(ready(S1, project))
    work.event(_job("c1", "neon-0000000a", "neon", "claude-opus-high"))
    assert work.writer.flush(5)
    assert work.take_lines() == [record.SHARED.format(
        who=record.SHARED_JOB.format(job="neon-0000000a", route="neon"), provider="Google")]
    path = record.db_path(state)
    os.chmod(path, stat.S_IREAD)
    try:
        work.event(_job("c1", "neon-0000000a", "neon", "gpt-oss", "progress"))
        assert work.writer.flush(5)
        later = work.take_lines()
    finally:
        os.chmod(path, stat.S_IREAD | stat.S_IWRITE)
    assert later == [record.SHARED.format(who=record.SHARED_JOB.format(job="neon-0000000a", route="neon"),
                                          provider="OpenAI")]


# --- I. a backend shortcut that stands for a model --------------------------------------------------------------------


def test_a_job_on_a_shortcut_names_the_maker_of_the_model_the_shortcut_stands_for(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """A Claude Code session: `agy-gpt` with no model is agy at a GPT model, so Google and OpenAI are both new; an agy
    session on Gemini: `agy-claude` with no model is agy at a Claude model, so Anthropic is."""
    claude = _session("claude", S1, project, "claude-haiku-5-5", *_jobs(("c1", "neon-0000000a", "agy-gpt", None)))
    assert _shared_lines(_run(monkeypatch, capsys, claude)) == [
        _job_line("neon-0000000a", "agy-gpt", "Google and OpenAI")]
    agy = _session("agy", S2, project, "gemini-4-neon", *_jobs(("c1", "neon-0000000b", "agy-claude", None)))
    assert _shared_lines(_run(monkeypatch, capsys, agy, "--orchestrator", "agy")) == [
        _job_line("neon-0000000b", "agy-claude", "Anthropic")]


# --- the one decision: a job seen again in a later run ----------------------------------------------------------------


def test_a_job_seen_again_in_a_later_run_at_another_makers_model_is_told_of(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """The job was filed in an earlier run at a Claude model; a later run of the conversation sees it at a GPT model.
    Its row takes that model, and the line is said, as for any other change of a row's model."""
    first = _session("claude", S1, project, "claude-haiku-5-5", *_jobs(("c1", "neon-0000000a", "neon",
                                                                        "claude-opus-high")))
    assert _shared_lines(_run(monkeypatch, capsys, first)) == [_job_line("neon-0000000a", "neon", "Google")]
    later = _session("claude", S1, project, "claude-haiku-5-5", *_jobs(("c1", "neon-0000000a", "neon", "gpt-oss")))
    assert _shared_lines(_run(monkeypatch, capsys, later, "-r", S1)) == [_job_line("neon-0000000a", "neon", "OpenAI")]


# --- I. a job's model as the Codex route reads it from the bridge -----------------------------------------------------


async def test_a_job_that_names_no_model_is_told_of_by_the_model_its_result_gives_on_codex(
        state: Path, project: Path, tmp_path: Path) -> None:
    """Through the Codex route's own reading of the bridge (`bridge_tasks`), from a recording: the run call names agy
    and no model, and its result names a Claude model. The record gets the job with that model, so the line names
    Anthropic as well as Google."""
    from test_chat_codex_jobs import Session, _job2, _result
    from test_chat_codex_jobs import _run as _run_call

    job2 = _job2()
    turn = copy.deepcopy(job2["turn_a"])
    for method in ("item/started", "item/completed"):
        arguments = turn[_run_call(turn, method, "scout-idle")]["msg"]["params"]["item"]["arguments"]
        arguments.pop("model")
        arguments["backend"] = "neon"
    report = _result(turn[_run_call(turn, "item/completed", "scout-idle")])["structuredContent"]
    report.update(backend="neon", model="claude-opus-high")
    codex = Session(tmp_path / "codex", job2["start"] + turn, close_cancel_seconds=0.3)
    ready_event = await codex.ready()
    events = await codex.turn("start one")
    await codex.close()
    work = record.SessionRecord(state, route="codex", options=SessionOptions(cwd=str(project)))
    for event in [ready_event, *events]:
        work.event(event)
    assert work.writer.flush(5)
    [job] = {event.job_id for event in events if getattr(event, "job_id", None)}
    assert work.take_lines() == [record.SHARED.format(who=record.SHARED_JOB.format(job=job, route="neon"),
                                                      provider="Google and Anthropic")]

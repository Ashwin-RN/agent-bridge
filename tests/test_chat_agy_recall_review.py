"""The review of part A2 (`abc recall` on agy, carrying on to and from agy, the line the first time the record goes to
another provider): each test is a fault the review found, seen failing before its fix.

The line is a safety matter: the owner is told before a provider that has never seen the conversation gets its record.
Where abc cannot be sure, it says it again; a line said twice is acceptable, a line missed is not.

Claude Code, Codex and agy are the scripted orchestrator here: only what abc does with their events counts (agy's own
route shows abc no bridge job; it is played by the scripted orchestrator where a job of an agy session is needed). No
real CLI starts. `AGENT_BRIDGE_NEON_MODEL` is taken out of the environment for every test, and set where a test needs
it, so no test depends on the caller's own.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from test_chat_agy_recall import ASK, S3, _carry, _job, _jobs, _shared_lines, _target
from test_chat_agy_record import S1, S2, project, state
from test_chat_app import SIZE, started, wait_until
from test_chat_fresh_start import notices, seed_record, settle_record
from test_chat_record import ready

from agent_bridge.chat import carry, cli, record
from agent_bridge.chat.app import ChatApp
from agent_bridge.chat.contract import (Activity, Capabilities, SessionOptions, SessionReady, StateChanged, TaskUpdated,
                                        TurnEnded, TurnStarted)
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.stream_events import StreamEvent

_ = (state, project)  # the fixtures, used by name
NEON_ENV = "AGENT_BRIDGE_NEON_MODEL"


@pytest.fixture(autouse=True)
def _no_neon_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(NEON_ENV, raising=False)


def _job_line(job: str, route: str | None, provider: str) -> str:
    return "abc: " + record.SHARED.format(who=record.SHARED_JOB.format(job=job, route=route or "an unknown backend"),
                                         provider=provider)


def _run(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], orch: ScriptedOrchestrator,
         *argv: str) -> str:
    """`abc -p` on `orch`: its stderr."""
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (orch, None))
    capsys.readouterr()
    assert cli.main([*argv, "-p", "Hand the work out."]) == 0
    return capsys.readouterr().err


def _session(route: str, session: str, project: Path, model: str, *events: Any) -> ScriptedOrchestrator:
    """A session on `route` at `model`: one turn with `events` in it, ending in a reply."""
    turn = [TurnStarted("t1"), *events, Activity(StreamEvent("message", text="Handed out.")), TurnEnded("t1")]
    return ScriptedOrchestrator(ready(session, project, route, model), [turn])


def _seed(state: Path, project: Path, session: str, route: str, model: str) -> str:
    """An earlier session's record on `route` at `model`: one message and its reply. Its conversation's id."""
    conn = record.open_rw(state)
    assert conn is not None
    try:
        record.write_batch(conn, record.Batch(session, route, model, str(project), [
            record.Entry("owner", "Look at the uploader.", "owner", turn=1, ts=1.0),
            record.Entry("reply", "The uploader retries three times.", "model", turn=1, ts=2.0)]))
        return record._conversation_of(conn, session)  # type: ignore[return-value]
    finally:
        conn.close()


# --- 1. a job's model, and a row with none ----------------------------------------------------------------------------


def test_an_old_job_on_agy_with_no_model_counts_as_google_only_whatever_the_default_is_now(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """A job filed with no model (as every job was before its model was kept), read when the bridge's default is a GPT
    model: that default is today's, not the job's, so it must not count as OpenAI having seen the conversation."""
    conv = seed_record(state, project, S1, route="claude")
    assert record.join_conversation(state, "neon-0000000a", conv, route="neon", parent=S1)
    monkeypatch.setenv(NEON_ENV, "gpt-oss")
    code, err = _carry(monkeypatch, capsys, _target("codex", S3, project), "codex", conv)
    assert code == 0, err
    assert [line for line in err.splitlines() if "another provider" in line] == [
        "abc: " + carry.CROSS.format(provider="OpenAI")]


def test_a_jobs_model_is_kept_so_a_later_run_knows_which_maker_has_seen_the_conversation(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """An agy session on Gemini starts a job on agy at a Claude model. In a later run of the same conversation a
    second job at a Claude model gets no line; one at a GPT model does."""
    first = _session("agy", S1, project, "gemini-4-neon", *_jobs(("c1", "neon-0000000a", "neon", "claude-opus-high")))
    assert _shared_lines(_run(monkeypatch, capsys, first, "--orchestrator", "agy")) == [
        _job_line("neon-0000000a", "neon", "Anthropic")]
    later = _session("agy", S1, project, "gemini-4-neon", *_jobs(("c1", "neon-0000000b", "neon", "claude-sonnet-high"),
                                                                ("c2", "neon-0000000c", "neon", "gpt-oss")))
    assert _shared_lines(_run(monkeypatch, capsys, later, "--orchestrator", "agy", "-r", S1)) == [
        _job_line("neon-0000000c", "neon", "OpenAI")]


# --- 2. what was told, by conversation -------------------------------------------------------------------------------


async def test_after_resume_into_another_conversation_a_provider_told_in_the_first_is_told_again(
        state: Path, project: Path) -> None:
    seed_record(state, project, S1, route="codex")
    seed_record(state, project, S2, route="codex")
    caps = Capabilities(sessions=True)
    here = SessionReady(session_id=S1, model="gpt-6-luna", effort=None, mode="default", cwd=str(project),
                        capabilities=caps, orchestrator="codex")
    there = SessionReady(session_id=S2, model="gpt-6-luna", effort=None, mode="default", cwd=str(project),
                         capabilities=caps, orchestrator="codex")
    orch = ScriptedOrchestrator(here, [], switches={S2: [there]})
    options = SessionOptions(cwd=str(project), resume=S1)
    app = ChatApp(orch, options, tick=0.02)
    app.record = record.SessionRecord.open(state, route="codex", options=options)
    told = [record.SHARED.format(who=record.SHARED_JOB.format(job=job, route="neon"), provider="Google")
            for job in ("neon-0000000a", "neon-0000000b")]
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        orch.push(_job("call-1", "neon-0000000a", "neon"), _job("call-1", "neon-0000000a", "neon", state="finished"))
        await wait_until(pilot, lambda: told[0] in notices(app))
        await pilot.press(*f"/resume {S2}", "enter")
        await wait_until(pilot, lambda: app.ready is not None and app.ready.session_id == S2)
        orch.push(_job("call-2", "neon-0000000b", "neon"))
        await wait_until(pilot, lambda: told[1] in notices(app))
    settle_record(state)


def test_a_job_taken_out_again_leaves_its_provider_to_be_told_for_the_next(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """The job first found for a call in the bridge's logs was another's: the wire names the call's own job, the first
    is taken out of the conversation, and the one it really was is told of as the first time."""
    events = [_job("c1", "neon-0000000a", "neon"), _job("c1", "neon-0000000b", "neon", state="progress"),
              _job("c1", "neon-0000000b", "neon", state="finished")]
    err = _run(monkeypatch, capsys, _session("claude", S1, project, "claude-haiku-5-5", *events))
    assert _shared_lines(err) == [_job_line("neon-0000000a", "neon", "Google"),
                                  _job_line("neon-0000000b", "neon", "Google")]


# --- 3. the window's carry-on line from the model the session really has ----------------------------------------------


@pytest.mark.parametrize("case", ["agy started on another model", "switched before the first message"])
async def test_the_window_names_the_maker_of_the_model_agy_really_runs_when_the_handover_goes(
        case: str, state: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Asked for Gemini; agy runs a Claude model when the first message goes. The line at the start named Google
    only; the handover goes to Anthropic as well, so a line says so."""
    conv = seed_record(state, project, S1, route="codex")
    orch = _target("agy", S3, project, "claude-opus-high" if case == "agy started on another model" else
                   "gemini-4-neon")
    made: list[Any] = []
    monkeypatch.setattr(cli, "textual_available", lambda: True)
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (orch, None))
    monkeypatch.setattr(cli, "saved_start", lambda *a, **k: {})
    monkeypatch.setattr("agent_bridge.chat.app.ChatApp.run", lambda self, *a, **k: made.append(self))
    cli.main(["--orchestrator", "agy", "--model", "gemini-4-neon", "--carry-on", conv])
    [app] = made
    anthropic = carry.CROSS.format(provider="Anthropic")
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        assert carry.CROSS.format(provider="Google") in notices(app)  # the start's line, at the model asked for
        if case == "switched before the first message":
            orch.push(StateChanged(model="claude-opus-high"))
            await wait_until(pilot, lambda: app.model == "claude-opus-high")
        await app.submit(ASK)
        await wait_until(pilot, lambda: len(orch.called("send")) == 1)
        assert notices(app).count(anthropic) == 1  # said by the time the handover went, once
    settle_record(state)


def test_the_window_started_again_without_the_saved_model_works_its_carry_on_line_out_again(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The saved model (Gemini) did not start, and the window starts again with none: agy picks its model, so the
    line names the maker of agy's model, not Google alone."""
    conv = seed_record(state, project, S1, route="codex")
    made: list[Any] = []
    monkeypatch.setattr(cli, "textual_available", lambda: True)
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (_target("agy", S3, project), None))
    monkeypatch.setattr(cli, "saved_start", lambda *a, **k: {"model": "gemini-4-neon"})

    def run(app: Any, *_: Any, **__: Any) -> None:
        app.start_failed = not made  # the first start fails before its session is ready
        made.append(app)

    monkeypatch.setattr("agent_bridge.chat.app.ChatApp.run", run)
    cli.main(["--orchestrator", "agy", "--carry-on", conv])
    first, again = made
    assert carry.CROSS.format(provider="Google") in first.start_notices
    assert carry.CROSS.format(provider=f"Google and {record.UNKNOWN_MAKER}") in again.start_notices


def test_print_mode_does_not_take_the_model_asked_for_as_the_one_agy_runs(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """Asked for Gemini, agy says no model when it is ready: the handover's line names the maker of agy's model as
    well, not Google alone."""
    conv = seed_record(state, project, S1, route="codex")
    turn = [TurnStarted("t1"), Activity(StreamEvent("message", text="done")), TurnEnded("t1")]
    orch = ScriptedOrchestrator(SessionReady(session_id=S3, model=None, effort=None, mode="default", cwd=str(project),
                                             capabilities=Capabilities(), orchestrator="agy"), [turn])
    code, err = _carry(monkeypatch, capsys, orch, "agy", conv, "--model", "gemini-4-neon")
    assert code == 0, err
    assert [line for line in err.splitlines() if "another provider" in line] == [
        "abc: " + carry.CROSS.format(provider=f"Google and {record.UNKNOWN_MAKER}")]


# --- 4. agy on another maker's model, by a switch or a reopen ----------------------------------------------------------


def test_reopening_an_agy_session_on_another_makers_model_says_so_the_first_time(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """The conversation was on Gemini; reopened at a Claude model, its record goes to Anthropic. Reopened so again,
    nothing more is said."""
    _seed(state, project, S1, "agy", "gemini-4-neon")
    lines = _shared_lines(_run(monkeypatch, capsys, _session("agy", S1, project, "claude-opus-high"),
                               "--orchestrator", "agy", "-r", S1))
    assert len(lines) == 1 and lines[0].endswith("goes to Anthropic.") and "claude-opus-high" in lines[0]
    assert _shared_lines(_run(monkeypatch, capsys, _session("agy", S1, project, "claude-opus-high"),
                              "--orchestrator", "agy", "-r", S1)) == []


async def test_a_model_switch_on_agy_to_another_maker_says_so_once(state: Path, project: Path) -> None:
    _seed(state, project, S1, "agy", "gemini-4-neon")
    orch = ScriptedOrchestrator(ready(S1, project, "agy", "gemini-4-neon"), [])
    options = SessionOptions(cwd=str(project), resume=S1)
    app = ChatApp(orch, options, tick=0.02)
    app.record = record.SessionRecord.open(state, route="agy", options=options)

    def anthropic() -> list[str]:
        return [line for line in notices(app) if "record goes to another provider" in line
                and line.endswith("goes to Anthropic.")]

    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        orch.push(StateChanged(model="claude-opus-high"))
        await wait_until(pilot, lambda: len(anthropic()) == 1)
        assert "claude-opus-high" in anthropic()[0]
        orch.push(StateChanged(model="gemini-4-neon"), StateChanged(model="claude-sonnet-high"))
        await wait_until(pilot, lambda: app.model == "claude-sonnet-high")
        assert app.record.writer.flush(5)
        await pilot.pause(0.2)
        assert len(anthropic()) == 1  # Anthropic has had it in this conversation already
    settle_record(state)


@pytest.mark.parametrize("case", ["reopened at a Claude model", "switched to one while it waits"])
async def test_an_agy_session_whose_folder_agy_never_names_still_says_so(
        case: str, state: Path, project: Path, tmp_path: Path) -> None:
    """A reopened agy session waits for agy to name its folder, and agy never does: nothing of it is written, but it
    is on record from before, so its shell's `abc recall` reads the conversation all the same."""
    _seed(state, project, S1, "agy", "gemini-4-neon")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    work = record.SessionRecord(state, route="agy", options=SessionOptions(cwd=str(elsewhere), resume=S1),
                                folder=lambda session: None)
    work.opening(S1)
    work.event(ready(S1, elsewhere, "agy", "claude-opus-high" if case == "reopened at a Claude model"
                     else "gemini-4-neon"))
    if case == "switched to one while it waits":
        work.event(StateChanged(model="claude-opus-high"))
    assert work.writer.flush(5)
    lines = work.take_lines()
    await work.finish()
    assert len(lines) == 1 and lines[0].endswith("goes to Anthropic.") and "claude-opus-high" in lines[0]


# --- 5. a filed job that names its model later -------------------------------------------------------------------------


@pytest.mark.parametrize("first", [None, "claude-opus-high"], ids=["no model first", "another model first"])
def test_a_filed_job_that_names_a_model_of_another_maker_later_is_told_of(
        first: str | None, state: Path, project: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    """A job found in the bridge's logs before its model is known (or one the resolver moved from Claude to GPT in
    their shared pool) reports a GPT model later."""
    events = [_job("c1", "neon-0000000a", "neon", first), _job("c1", "neon-0000000a", "neon", "gpt-oss", "progress"),
              _job("c1", "neon-0000000a", "neon", "gpt-oss", "finished")]
    err = _run(monkeypatch, capsys, _session("claude", S1, project, "claude-haiku-5-5", *events))
    assert _shared_lines(err) == [_job_line("neon-0000000a", "neon", "Google"),
                                  _job_line("neon-0000000a", "neon", "OpenAI")]


def test_a_model_a_job_names_later_is_kept_for_a_later_run(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """An agy session on Gemini: its job is found with no model, then names a Claude model. In a later run of the same
    conversation a job at a Claude model gets no line: the record kept the model the job named."""
    events = [_job("c1", "neon-0000000a", "neon"), _job("c1", "neon-0000000a", "neon", "claude-opus-high", "progress"),
              _job("c1", "neon-0000000a", "neon", "claude-opus-high", "finished")]
    assert _shared_lines(_run(monkeypatch, capsys, _session("agy", S1, project, "gemini-4-neon", *events),
                              "--orchestrator", "agy")) == [_job_line("neon-0000000a", "neon", "Anthropic")]
    later = _session("agy", S1, project, "gemini-4-neon", *_jobs(("c1", "neon-0000000b", "neon", "claude-sonnet-high")))
    assert _shared_lines(_run(monkeypatch, capsys, later, "--orchestrator", "agy", "-r", S1)) == []


# --- 6. the bridge's own spellings of a backend ----------------------------------------------------------------------


def test_each_spelling_the_bridge_takes_for_a_backend_names_its_provider(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """A Claude Code session: `claude-code` is Anthropic, already there; `openai` and `gpt` are Codex, OpenAI once;
    `nim` is NVIDIA; `agy-gpt` is agy at a GPT model, so only Google is new."""
    jobs = _jobs(("c1", "claude-0000000a", "claude-code", None), ("c2", "codex-0000000b", "openai", None),
                 ("c3", "codex-0000000c", "gpt", None), ("c4", "nvidia-0000000d", "nim", None),
                 ("c5", "neon-0000000e", "agy-gpt", None))
    err = _run(monkeypatch, capsys, _session("claude", S1, project, "claude-haiku-5-5", *jobs))
    assert _shared_lines(err) == [_job_line("codex-0000000b", "openai", "OpenAI"),
                                  _job_line("nvidia-0000000d", "nim", "NVIDIA"),
                                  _job_line("neon-0000000e", "agy-gpt", "Google")]


def test_a_job_whose_provider_is_not_known_is_told_of_every_time(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    jobs = [TaskUpdated(call, "started", kind="bridge", job_id=job, label="agent-bridge/run")
            for call, job in (("c1", "job-0000000a"), ("c2", "job-0000000b"))]
    jobs += [TaskUpdated(call, "finished", kind="bridge", job_id=job, label="agent-bridge/run")
             for call, job in (("c1", "job-0000000a"), ("c2", "job-0000000b"))]
    err = _run(monkeypatch, capsys, _session("claude", S1, project, "claude-haiku-5-5", *jobs))
    assert _shared_lines(err) == [_job_line("job-0000000a", None, "an unknown provider"),
                                  _job_line("job-0000000b", None, "an unknown provider")]

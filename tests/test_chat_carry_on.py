"""Carrying a conversation on (`carry.py`, `abc --carry-on`): a recorded conversation goes on in a new session, on
Claude Code or Codex, in print mode and in the window. Every CLI is a stand-in: Claude Code is the part 3 stand-in
script on the real Claude route (it runs `abc recall` as its model would), Codex is the scripted orchestrator.
"""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from test_chat_app import SIZE, rows, started, wait_until
from test_chat_fresh_start import (ASK, DECIDED, GOAL, QUESTION, S1, S2, StandIn, conversation, entries, notices,
                                   project, seed_record, settle_record, state)

from agent_bridge.chat import carry, cli, handover, record
from agent_bridge.chat.contract import (Activity, Capabilities, SessionReady, TurnEnded, TurnStarted)
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.chat.transcript import AssistantRow, UserRow
from agent_bridge.stream_events import StreamEvent

_ = (state, project)  # the fixtures, used by name
S3 = "33333333-3333-4333-8333-333333333333"
LATER = "Use the new bucket client from now on."


def _codex(session: str, project: Path) -> ScriptedOrchestrator:
    ready = SessionReady(session_id=session, model="gpt-6-luna", effort="low", mode="default", cwd=str(project),
                         capabilities=Capabilities(), orchestrator="codex")
    return ScriptedOrchestrator(ready, [[TurnStarted("t1"), Activity(StreamEvent("message", text="done")),
                                         TurnEnded("t1")]])


def _recall(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], **env: str) -> tuple[int, str]:
    for name in ("CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID", "AGENT_BRIDGE_PARENT_JOB"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    capsys.readouterr()
    code = cli.main(["recall", QUESTION])
    return code, capsys.readouterr().out


def _sessions(state: Path, conv: str) -> list[tuple[str, str | None, str | None]]:
    with sqlite3.connect(record.db_path(state)) as conn:
        return conn.execute("SELECT session_id, route, parent_session FROM sessions WHERE conversation = ? "
                            "ORDER BY created, rowid", (conv,)).fetchall()


# --- print mode, each direction ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(("before", "after"), [("claude", "codex"), ("codex", "codex")])
def test_print_mode_carries_a_conversation_on_to_codex_in_a_new_session(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
        before: str, after: str) -> None:
    conv = seed_record(state, project, route=before)
    orch = _codex(S3, project)
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (orch, None))
    assert cli.main(["-p", "--orchestrator", after, "--carry-on", conv, ASK]) == 0
    _out, err = capsys.readouterr()
    [start] = orch.called("start")
    assert start.args[0].resume is None and not start.args[0].continue_last  # a new session
    [sent] = [call.args[0] for call in orch.called("send")]
    assert sent.startswith(carry.HEAD) and sent.endswith(f"\n\n{handover.OWNER_MARK}\n{ASK}")
    assert GOAL in sent and DECIDED in sent
    route = "Claude Code" if before == "claude" else "Codex"
    assert f"abc: Carrying on conversation {conv} (last on {route}, claude-haiku-5-5)" in err
    crossed = "abc: " + carry.CROSS.format(provider="OpenAI")
    assert (crossed in err) == (before != after)  # said once, only when it goes to the other provider
    assert S3 in err.splitlines()[-1] and "--orchestrator codex" in err.splitlines()[-1]  # the new id, as usual
    settle_record(state)
    assert _sessions(state, conv) == [(S1, before, None), (S3, "codex", None)]
    owners = [(row["text"], row["session_id"]) for row in entries(state) if row["kind"] == "owner"]
    assert owners == [(GOAL, S1), (ASK, S3)]  # the owner's words only, never the handover
    code, out = _recall(monkeypatch, capsys, CODEX_THREAD_ID=S3)
    assert code == 0 and "retry limit of five" in out  # the new session reads the old one's record


@pytest.mark.parametrize("before", ["claude", "codex"])
def test_print_mode_carries_a_conversation_on_to_claude_code_whose_model_recalls_it_at_once(
        state: Path, project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str], before: str) -> None:
    conv = seed_record(state, project, route=before)
    stand_in = StandIn(tmp_path)
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (stand_in.orchestrator(), None))
    assert cli.main(["-p", "--orchestrator", "claude", "--carry-on", conv, ASK]) == 0
    out, err = capsys.readouterr()
    [argv] = stand_in.starts()
    assert "--resume" not in argv and argv[argv.index("--session-id") + 1] == S2
    [sent] = stand_in.messages()
    assert sent.startswith(carry.HEAD) and sent.endswith(f"\n\n{handover.OWNER_MARK}\n{ASK}")
    # the stand-in ran `abc recall` as its first step: the new session was filed before the message went
    assert "retry limit of five" in out and "no record" not in out
    assert (carry.CROSS.format(provider="Anthropic") in err) == (before == "codex")
    assert S2 in err.splitlines()[-1]
    settle_record(state)
    assert _sessions(state, conv) == [(S1, before, None), (S2, "claude", None)]
    owners = [(row["text"], row["session_id"]) for row in entries(state) if row["kind"] == "owner"]
    assert owners == [(GOAL, S1), (ASK, S2)]


def test_with_no_id_the_conversation_last_used_in_this_folder_is_carried_on(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    seed_record(state, project)
    later = seed_record(state, project, S2, entries=[record.Entry("owner", LATER, "owner", turn=1, ts=9.0)])
    elsewhere = project.parent / "other"
    elsewhere.mkdir()
    seed_record(state, elsewhere, S3, entries=[record.Entry("owner", "Another folder's work.", "owner", turn=1,
                                                            ts=10.0)])
    orch = _codex("44444444-4444-4444-8444-444444444444", project)
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (orch, None))
    assert cli.main(["-p", ASK, "--orchestrator", "codex", "--carry-on"]) == 0  # a word after it would be the id
    [sent] = [call.args[0] for call in orch.called("send")]
    assert LATER in sent and "Another folder" not in sent
    assert f"Carrying on conversation {later} " in capsys.readouterr().err


# --- the refusals ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("case", ["record off", "unknown", "several", "none here", "other folder", "nvidia",
                                  "with resume"])
def test_a_carry_on_that_cannot_be_made_is_refused_with_one_line_and_starts_nothing(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
        case: str) -> None:
    started: list[str] = []
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: started.append(name) or (None, "started"))
    monkeypatch.setattr(cli, "textual_available", lambda: True)
    monkeypatch.setattr("agent_bridge.chat.app.ChatApp.run", lambda self, *a, **k: started.append("window"))
    conv = None
    if case not in ("none here", "several"):
        conv = seed_record(state, project, route="claude")
    if case == "other folder":
        elsewhere = project.parent / "other"
        elsewhere.mkdir()
        conv = seed_record(state, elsewhere, S3)
    if case == "several":
        conn = record.open_rw(state)
        assert conn is not None
        with conn:
            for tail in ("1", "2"):
                conn.execute("INSERT INTO conversations (id, project, created, last_used) VALUES (?, ?, 1, 1)",
                             (f"abcdef12-0000-4000-8000-00000000000{tail}", str(project)))
        conn.close()
    argv = {"record off": ["--record", "off", "--carry-on", conv],
            "unknown": ["--carry-on", "99999999-9999-4999-8999-999999999999"],
            "several": ["--carry-on", "abcdef12"],
            "none here": ["--carry-on"],
            "other folder": ["--carry-on", conv],
            "nvidia": ["--orchestrator", "nvidia", "--carry-on", conv],
            "with resume": ["-r", S1, "--carry-on", conv]}[case]
    expected = {"record off": carry.OFF, "unknown": carry.UNKNOWN.format(given=argv[-1]),
                "several": carry.SEVERAL.format(given="abcdef12"), "none here": carry.NONE_HERE,
                "other folder": carry.ELSEWHERE.format(conversation=conv, project=str(project.parent / "other")),
                "nvidia": carry.OTHER_ROUTE, "with resume": carry.WITH_RESUME}[case]
    for mode in (["-p"], []):  # print mode and the window alike
        code = cli.main([*mode, ASK, *[a for a in argv if a is not None]])
        err = capsys.readouterr().err
        assert code == 2
        assert expected in err and err.count("Nothing was started") == 1
    assert started == []


# --- the window ------------------------------------------------------------------------------------------------------


def _window_app(orch: Any, project: Path, conv: str, monkeypatch: pytest.MonkeyPatch) -> Any:
    """The window abc's command line makes for `abc --orchestrator codex --carry-on CONV`, kept rather than run."""
    made: list[Any] = []
    monkeypatch.setattr(cli, "textual_available", lambda: True)
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (orch, None))
    monkeypatch.setattr("agent_bridge.chat.app.ChatApp.run", lambda self, *a, **k: made.append(self))
    cli.main(["--orchestrator", "codex", "--carry-on", conv])
    [app] = made
    return app


async def test_the_window_gives_the_first_message_the_handover_and_says_so_in_its_lines(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    conv = seed_record(state, project, route="claude")
    ready = SessionReady(session_id=S3, model="gpt-6-luna", effort="low", mode="default", cwd=str(project),
                         capabilities=Capabilities(), orchestrator="codex")
    turn = [[TurnStarted(f"t{n}"), Activity(StreamEvent("message", text=f"done {n}")), TurnEnded(f"t{n}")]
            for n in (1, 2)]
    orch = ScriptedOrchestrator(ready, turn)
    app = _window_app(orch, project, conv, monkeypatch)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        assert notices(app)[-2:] == [
            carry.LINE.format(conversation=conv, route="Claude Code", model=", claude-haiku-5-5"),
            carry.CROSS.format(provider="OpenAI")]
        await app.submit(ASK)
        await wait_until(pilot, lambda: any("done 1" in row.text for row in rows(app, AssistantRow)))
        await wait_until(pilot, lambda: not app.busy)
        await app.submit(LATER)
        await wait_until(pilot, lambda: any("done 2" in row.text for row in rows(app, AssistantRow)))
        first, second = [call.args[0] for call in orch.called("send")]
        assert first.startswith(carry.HEAD) and first.endswith(f"\n\n{handover.OWNER_MARK}\n{ASK}")
        assert second == LATER  # only the first message goes with the handover
        assert [row.text for row in rows(app, UserRow)] == [ASK, LATER]  # the owner's words, as typed
    settle_record(state)
    assert conversation(state, S3) == conv
    owners = [(row["text"], row["session_id"]) for row in entries(state) if row["kind"] == "owner"]
    assert owners == [(GOAL, S1), (ASK, S3), (LATER, S3)]


def test_print_mode_says_so_when_the_new_session_cannot_be_filed_and_still_sends_the_handover(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    conv = seed_record(state, project, route="claude")
    orch = _codex(S3, project)
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (orch, None))
    holder = sqlite3.connect(record.db_path(state), isolation_level=None)
    holder.execute("BEGIN IMMEDIATE")  # another writer holds the record: it can be read, not written
    try:
        assert cli.main(["-p", "--orchestrator", "codex", "--carry-on", conv, ASK]) == 0
    finally:
        holder.execute("ROLLBACK")
        holder.close()
    err = capsys.readouterr().err
    [sent] = [call.args[0] for call in orch.called("send")]
    assert sent.startswith(carry.HEAD) and sent.endswith(ASK)
    assert err.count("abc: " + carry.NOT_FILED) == 1


def test_print_mode_sends_a_slash_command_as_typed_under_carry_on(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    conv = seed_record(state, project, route="claude")
    ready = SessionReady(session_id=S3, model="gpt-6-luna", effort="low", mode="default", cwd=str(project),
                         capabilities=Capabilities(slash_passthrough=True), orchestrator="codex")
    orch = ScriptedOrchestrator(ready, [[TurnStarted("t1"), TurnEnded("t1")]])
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (orch, None))
    cli.main(["-p", "--orchestrator", "codex", "--carry-on", conv, "/compact"])
    assert [call.args[0] for call in orch.called("send")] == ["/compact"]

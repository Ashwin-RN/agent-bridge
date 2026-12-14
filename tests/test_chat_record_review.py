"""abc's work record (`record.py`, `record_cli.py`): what the reviews of the first build found, each played on a real
record file. Some sessions are played through `abc -p` on a scripted route, some by feeding one window's record
(`SessionRecord`) the contract's events in the order a route gives them; either way the test reads back what the
file holds. No real CLI starts.
"""

from __future__ import annotations

import asyncio
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from test_chat_record import ASK, CHILD, REPLY, S1, S2, act, claude_turn, conversations, entries, migrate, play, ready
from test_chat_record_cli import recall, run

from agent_bridge.chat import cli, record, record_cli
from agent_bridge.chat.contract import (CallFailed, SessionOptions, SessionReady, SteerDelivered, SteerReturned,
                                        TaskActivity, TaskAnswer, TaskUpdated, TurnEnded, TurnStarted)
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.stream_events import StreamEvent
from test_chat_record import project, state  # noqa: F401 - fixtures

S3 = "55555555-5555-4555-8555-555555555555"
UNKNOWN = "44444444-4444-4444-8444-444444444444"


def recorder(state: Path, project: Path, route: str = "claude", **options: Any) -> record.SessionRecord:
    """One window's record, as the screen or `abc -p` makes it, with a writer of its own."""
    return record.SessionRecord(state, route=route, options=SessionOptions(cwd=str(project), **options),
                                writer=record.Writer(state))


def feed(rec: record.SessionRecord, *steps: Any) -> None:
    """The events in order; ("owner", text) is the owner's message as the screen sends it."""
    for step in steps:
        if isinstance(step, tuple) and step and step[0] == "owner":
            rec.owner(step[1])
        else:
            rec.event(step)


def close(rec: record.SessionRecord) -> None:
    asyncio.run(rec.finish())
    assert rec.writer.flush(5)


def file_bytes(state: Path) -> bytes:
    return b"".join(path.read_bytes() for path in state.iterdir()
                    if path.name.startswith(record.DB_NAME) and path.is_file())


def write(state: Path, session: str, *texts: str, kind: str = "reply", turn: int | None = 1,
          project: Path | None = None, ts: float | None = None, files: tuple[str, ...] = ()) -> None:
    """Entries written as the writer thread writes a turn's batch."""
    conn = record.open_rw(state)
    assert conn is not None
    try:
        batch = record.Batch(session, "claude", "m", str(project) if project else None)
        batch.entries = [record.Entry(kind, text, "model", ts=ts or time.time(), turn=turn, files=files)
                         for text in texts]
        record.write_batch(conn, batch)
    finally:
        conn.close()


def conversation_of(state: Path, session: str) -> str | None:
    with sqlite3.connect(record.db_path(state)) as conn:
        got = conn.execute("SELECT conversation FROM sessions WHERE session_id = ?", (session,)).fetchone()
    return got[0] if got else None


# --- 1. deleted text leaves no trace --------------------------------------------------------------------------------


def test_deleted_and_pruned_text_is_gone_from_the_files_bytes(state: Path, project: Path,
                                                              capsys: pytest.CaptureFixture[str]) -> None:
    migrate()
    write(state, S1, *[f"kept entry number {n} about the uploader and its retry limit" for n in range(40)])
    write(state, S2, "the zqxjvlorbamund vault", "more zqxjvlorbamund notes", "last zqxjvlorbamund line")
    write(state, S3, "the pwkhtelmanoquist vault", "more pwkhtelmanoquist notes", "last pwkhtelmanoquist line")
    assert b"lorbamund" in file_bytes(state) and b"telmanoquist" in file_bytes(state)
    assert cli.main(["record", "delete", conversation_of(state, S2) or "", "--yes"]) == 0
    assert b"lorbamund" not in file_bytes(state)
    with sqlite3.connect(record.db_path(state)) as conn:  # not used for a hundred days: the next writer prunes it
        conn.execute("UPDATE conversations SET last_used = ? WHERE id = ?",
                     (time.time() - 100 * 86400, conversation_of(state, S3)))
    writer = record.Writer(state)
    writer.session(record.Batch(UNKNOWN, "claude", "m", str(project)))
    assert writer.flush(5)
    assert conversation_of(state, S3) is None
    assert b"telmanoquist" not in file_bytes(state)
    assert b"kept entry number" in file_bytes(state)


def test_an_sqlite_that_cannot_remove_deleted_text_from_the_index_makes_no_record(
        state: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """An SQLite older than FTS5's secure delete refuses the option as it refuses any it does not know."""
    monkeypatch.setattr(record, "FTS_SECURE_DELETE",
                        "INSERT INTO entries_fts(entries_fts, rank) VALUES('no-such-option', 1)")
    assert cli.main(["migrate", "--apply"]) == 1
    said = capsys.readouterr().out
    assert "record.db" in said and "search index" in said
    assert not record.db_path(state).exists()


# --- 2. paths are scrubbed -------------------------------------------------------------------------------------------


def test_a_path_with_a_secret_in_it_is_scrubbed_in_every_place_it_is_stored(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    migrate()
    secret = "live_" + "8c1d2e3f9a"
    folder = project / f"api_key={secret}"
    folder.mkdir()
    (folder / "x.py").write_text("X = 1\n", encoding="utf-8")
    read = act("tool_call", tool="Read", input={"file_path": str(folder / "x.py")}, item_id="r9")
    orch = ScriptedOrchestrator(ready(S1, project), [claude_turn(project, read)])
    assert play(monkeypatch, orch, "-p", ASK) == 0
    assert "reply" in {row["kind"] for row in entries(state)}
    assert secret.encode() not in file_bytes(state)


# --- 3. a settings file that cannot be read --------------------------------------------------------------------------


@pytest.mark.parametrize("text", ['{"record": "off",', '{"record": "of"}'], ids=["unreadable", "bad value"])
def test_a_settings_file_whose_record_value_cannot_be_read_turns_the_record_off_for_the_start(
        text: str, state: Path, project: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    migrate()
    settings = state / "chat" / "config.json"
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(text, encoding="utf-8")
    capsys.readouterr()
    orch = ScriptedOrchestrator(ready(S1, project), [claude_turn(project)])
    assert play(monkeypatch, orch, "-p", ASK) == 0
    assert entries(state) == []
    assert "work record is off" in capsys.readouterr().err
    orch = ScriptedOrchestrator(ready(S1, project), [claude_turn(project)])
    assert play(monkeypatch, orch, "--record", "on", "-p", ASK) == 0  # the flag still decides
    assert "reply" in {row["kind"] for row in entries(state)}


# --- 4. a sub-agent's work that comes after its turn -----------------------------------------------------------------


def _child_started() -> TaskUpdated:
    return TaskUpdated(CHILD, "started", kind="agent", backend="codex", name="mailer", activity=True)


def test_a_late_connector_step_drops_its_own_turn_not_the_next(state: Path, project: Path) -> None:
    migrate()
    rec = recorder(state, project, "codex")
    feed(rec, ready(S1, project, "codex"),
         ("owner", "first question"), TurnStarted("t1"), _child_started(),
         act("message", text="First reply, about the uploader."), TurnEnded("t1"),
         TaskActivity(CHILD, StreamEvent("tool_call", tool="codex_apps.gmail_search", input={}, item_id="x1")),
         ("owner", "second question"), TurnStarted("t2"),
         act("message", text="Second reply, about the bucket."), TurnEnded("t2"))
    close(rec)
    kept = [(row["kind"], row["text"]) for row in entries(state)]
    assert ("reply", "Second reply, about the bucket.") in kept
    assert "First reply, about the uploader." not in [text for _, text in kept]
    assert ("owner", "first question") in kept and ("owner", "second question") in kept


def test_a_late_answer_is_written_at_once_under_the_turn_that_started_it(state: Path, project: Path) -> None:
    migrate()
    rec = recorder(state, project, "codex")
    feed(rec, ready(S1, project, "codex"),
         ("owner", "first question"), TurnStarted("t1"), _child_started(),
         act("message", text="First reply."), TurnEnded("t1"),
         TaskAnswer(CHILD, "The late answer: the bucket is in eu-west-2.", name="mailer"))
    assert rec.writer.flush(5)  # no next turn, no close: written all the same
    answer = next(row for row in entries(state) if "eu-west-2" in row["text"])
    reply = next(row for row in entries(state) if row["text"] == "First reply.")
    assert (answer["kind"], answer["source"], answer["turn"]) == ("reply", "sub-agent", reply["turn"])
    close(rec)


# --- 5. a turn the agent never took ----------------------------------------------------------------------------------


def test_a_message_whose_turn_the_agent_never_took_is_not_kept(state: Path, project: Path) -> None:
    migrate()
    rec = recorder(state, project)
    feed(rec, ready(S1, project), ("owner", "never reached the agent"), TurnStarted("t1"),
         TurnEnded("t1", status="failed", taken=False), ("owner", "this one did"), TurnStarted("t2"),
         act("message", text="Got it."), TurnEnded("t2"))
    close(rec)
    assert [row["text"] for row in entries(state) if row["kind"] == "owner"] == ["this one did"]


# --- 6. retention, and a join that meets a lock ----------------------------------------------------------------------


def _old(state: Path, conv: str) -> None:
    with sqlite3.connect(record.db_path(state)) as conn:
        conn.execute("INSERT INTO conversations (id, project, created, last_used) VALUES (?, 'p', 0, 0)", (conv,))


def test_pruning_is_tried_again_after_a_lock_and_runs_again_a_day_later(state: Path, project: Path) -> None:
    migrate()
    _old(state, "old-1")
    now = [time.time()]
    writer = record.Writer(state, clock=lambda: now[0])
    hold = sqlite3.connect(record.db_path(state), isolation_level=None, check_same_thread=False)
    hold.execute("BEGIN EXCLUSIVE")
    try:
        writer.session(record.Batch(S1, "claude", "m", str(project)))
        assert writer.flush(10)
    finally:
        hold.execute("COMMIT")
        hold.close()
    writer.session(record.Batch(S2, "claude", "m", str(project)))
    assert writer.flush(5)
    assert "old-1" not in conversations(state)
    _old(state, "old-2")
    now[0] += 3600
    writer.session(record.Batch(S3, "claude", "m", str(project)))
    assert writer.flush(5)
    assert "old-2" in conversations(state)  # pruned an hour ago: not again yet
    now[0] += 86400
    writer.session(record.Batch(UNKNOWN, "claude", "m", str(project)))
    assert writer.flush(5)
    assert "old-2" not in conversations(state)


def test_a_join_lost_to_a_lock_is_made_with_the_sessions_first_batch(state: Path, project: Path) -> None:
    migrate()
    write(state, S1, "the first session's reply")
    writer = record.Writer(state)
    hold = sqlite3.connect(record.db_path(state), isolation_level=None, check_same_thread=False)
    hold.execute("BEGIN EXCLUSIVE")
    try:
        writer.session(record.Batch(S2, "claude", "m", str(project), joins=S1))
        assert writer.flush(10)
    finally:
        hold.execute("COMMIT")
        hold.close()
    batch = record.Batch(S2, "claude", "m", str(project), [record.Entry("owner", "and now?", "owner", turn=1)],
                         joins=S1)
    writer.batch(batch)
    assert writer.flush(5)
    assert conversation_of(state, S2) == conversation_of(state, S1)


def test_a_batch_that_meets_a_lock_is_tried_again_and_the_turn_goes_on(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """Another abc holds the file while the whole run ends: the run ends as usual, and the turn's entries are
    written once the file is let go."""
    migrate()
    hold = sqlite3.connect(record.db_path(state), isolation_level=None, check_same_thread=False)
    hold.execute("BEGIN EXCLUSIVE")
    try:
        orch = ScriptedOrchestrator(ready(S1, project), [claude_turn(project)])
        assert play(monkeypatch, orch, "-p", ASK) == 0
    finally:
        hold.execute("COMMIT")
        hold.close()
    assert REPLY in capsys.readouterr().out
    assert record.writer_for(state).flush(5)
    assert "reply" in {row["kind"] for row in entries(state)}


# --- 7. a record.db abc did not make -------------------------------------------------------------------------------


def _side_files(state: Path) -> list[str]:
    return sorted(path.name for path in state.iterdir() if path.name != record.DB_NAME and "record" in path.name)


def test_a_foreign_wal_mode_record_db_gets_no_file_made_beside_it(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    state.mkdir(parents=True)
    with sqlite3.connect(record.db_path(state)) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE notes (x)")
    conn.close()
    before = record.db_path(state).read_bytes()
    assert _side_files(state) == []
    assert record.state(state) == "other"
    assert "did not make it" in record.doctor_line(state)
    done = recall(state, "anything")
    assert (done.returncode, done.stdout.strip()) == (1, record_cli.NO_RECORD)
    assert cli.main(["record"]) == 0
    orch = ScriptedOrchestrator(ready(S1, project), [claude_turn(project)])
    assert play(monkeypatch, orch, "-p", ASK) == 0
    assert not record.join_conversation(state, S2, "x")
    assert _side_files(state) == [] and record.db_path(state).read_bytes() == before


def test_a_record_db_that_cannot_be_read_is_said_so_and_never_written(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    record.db_path(state).mkdir(parents=True)  # a folder where the file would be
    assert record.state(state) == "unreadable"
    assert "could not be read" in record.doctor_line(state)
    done = recall(state, "anything")
    assert (done.returncode, done.stdout.strip()) == (1, record_cli.NO_RECORD)
    orch = ScriptedOrchestrator(ready(S1, project), [claude_turn(project)])
    assert play(monkeypatch, orch, "-p", ASK) == 0
    assert list(record.db_path(state).iterdir()) == []


# --- 8 is in test_chat_codex_state_folder.py ------------------------------------------------------------------------
# --- 9. every session id given must be known ---------------------------------------------------------------------------


def test_recall_refuses_when_one_of_the_ids_given_is_unknown(state: Path, project: Path,
                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    migrate()
    orch = ScriptedOrchestrator(ready(S1, project), [claude_turn(project)])
    assert play(monkeypatch, orch, "-p", ASK) == 0
    done = run(state, "recall", "retry limit", env={"CLAUDE_CODE_SESSION_ID": S1, "CODEX_THREAD_ID": UNKNOWN})
    assert (done.returncode, done.stdout.strip()) == (1, record_cli.NO_RECORD)
    done = run(state, "recall", "retry limit", env={"CLAUDE_CODE_SESSION_ID": S1})
    assert done.returncode == 0 and "retry limit of five" in done.stdout


# --- 10. an id that is not an id ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("given", ["%%%%%%%%", "________", "%" * 4 + "_" * 4, "........"])
def test_record_delete_with_wildcards_deletes_nothing(given: str, state: Path, project: Path,
                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    migrate()
    orch = ScriptedOrchestrator(ready(S1, project), [claude_turn(project)])
    assert play(monkeypatch, orch, "-p", ASK) == 0
    done = run(state, "record", "delete", given, "--yes")
    assert done.returncode == 1
    assert len(conversations(state)) == 1 and entries(state)


# --- 11. what counts as a secrets file --------------------------------------------------------------------------------


@pytest.mark.parametrize("command", ["pytest -k credentials", "python -c 'item.key = 4'",
                                     "python -c 'import secrets; print(secrets.token_hex(8))'",
                                     "git status; echo see .git folder"])
def test_commands_that_only_mention_a_secret_name_keep_the_turn(command: str, state: Path, project: Path,
                                                                monkeypatch: pytest.MonkeyPatch) -> None:
    migrate()
    (project / ".git").mkdir()
    (project / ".git" / "config").write_text("[core]\n", encoding="utf-8")
    steps = [act("command", text=command, item_id="k1"),
             act("command_result", text=command, output="ok", exit_code=0, item_id="k1")]
    orch = ScriptedOrchestrator(ready(S1, project, "codex"), [claude_turn(project, *steps)])
    assert play(monkeypatch, orch, "--orchestrator", "codex", "-p", ASK) == 0
    assert "reply" in {row["kind"] for row in entries(state)}


def test_a_search_whose_matched_text_names_a_secret_file_keeps_the_turn(state: Path, project: Path,
                                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    migrate()
    steps = [act("tool_call", tool="Grep", input={"pattern": "credentials"}, item_id="g9"),
             act("tool_result", tool="Grep", output="uploader.py:3:open('credentials.json')  # see .env", item_id="g9"),
             act("command", text="rg -n token", item_id="k9"),
             act("command_result", text="rg -n token", output="uploader.py:4:secrets.token_hex()", exit_code=0,
                 item_id="k9")]
    orch = ScriptedOrchestrator(ready(S1, project), [claude_turn(project, *steps)])
    assert play(monkeypatch, orch, "-p", ASK) == 0
    assert "reply" in {row["kind"] for row in entries(state)}


@pytest.mark.parametrize("case", ["cat .env", "cat .git/config", "search hit in .env", "grep -l lists .env"])
def test_reading_a_secrets_file_that_is_there_still_keeps_only_the_message(case: str, state: Path, project: Path,
                                                                           monkeypatch: pytest.MonkeyPatch) -> None:
    migrate()
    (project / ".env").write_text("X=1\n", encoding="utf-8")
    (project / ".git").mkdir()
    (project / ".git" / "config").write_text("[core]\n", encoding="utf-8")
    steps = {
        "cat .env": [act("command", text="cat .env", item_id="k1"),
                     act("command_result", text="cat .env", output="X=1", exit_code=0, item_id="k1")],
        "cat .git/config": [act("command", text="cat .git/config", item_id="k1"),
                            act("command_result", text="cat .git/config", output="[core]", exit_code=0,
                                item_id="k1")],
        "search hit in .env": [act("tool_call", tool="Grep", input={"pattern": "X"}, item_id="g1"),
                               act("tool_result", tool="Grep", output=f"{project / '.env'}:1:X=1", item_id="g1")],
        "grep -l lists .env": [act("command", text="grep -rl X .", item_id="k1"),
                               act("command_result", text="grep -rl X .", output="./uploader.py\n./.env", exit_code=0,
                                   item_id="k1")],
    }[case]
    orch = ScriptedOrchestrator(ready(S1, project, "codex"), [claude_turn(project, *steps)])
    assert play(monkeypatch, orch, "--orchestrator", "codex", "-p", ASK) == 0
    assert [row["kind"] for row in entries(state)] == ["owner"]


# --- 12. work on the screen's loop is capped ---------------------------------------------------------------------------


def test_a_megabyte_message_output_and_reply_cost_little(state: Path, project: Path,
                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    migrate()
    big = ("the uploader retries the slow bucket; " * 30000)[:1_000_000]
    listing = "".join(f"src/module_{n}.py:{n}:value = {n}\n" for n in range(40000))[:1_000_000]
    seen: list[int] = []
    real_scrub = record.scrub
    monkeypatch.setattr(record, "scrub", lambda text: (seen.append(len(text)), real_scrub(text))[1])
    rec = recorder(state, project)
    feed(rec, ready(S1, project))
    started = time.perf_counter()
    feed(rec, ("owner", big), TurnStarted("t1"),
         act("command", text="rg -n value src", item_id="c1"),
         act("command_result", text="rg -n value src", output=listing, exit_code=1, item_id="c1"),
         act("tool_call", tool="Grep", input={"pattern": "value"}, item_id="g1"),
         act("tool_result", tool="Grep", output=listing, item_id="g1"),
         act("command", text="deploy " + big, item_id="c2"),
         act("command_result", text="deploy " + big, output=big, exit_code=2, item_id="c2"),
         act("message", text=big), TurnEnded("t1"))
    spent = time.perf_counter() - started
    close(rec)
    assert max(seen) <= 64 * 1024, max(seen)  # no text is scrubbed whole
    # the work is bounded, whatever the load on the machine: of some 5 MB given, under 200 KB is scrubbed
    assert sum(seen) <= 200_000, sum(seen)
    assert spent < 5, spent  # and nothing runs away
    assert {"owner", "reply", "tried"} <= {row["kind"] for row in entries(state)}


# --- 13. sessions in one window ----------------------------------------------------------------------------------------


def test_claude_codes_own_clear_goes_on_in_the_same_conversation(state: Path, project: Path) -> None:
    """Claude Code's `/clear` gives a new session id in the middle of the next turn: that turn is the new session's,
    in the conversation of the one before, and the turns are counted on."""
    migrate()
    rec = recorder(state, project)
    feed(rec, ready(S1, project), ("owner", "first question"), TurnStarted("t1"), act("message", text="First."),
         TurnEnded("t1"),
         ("owner", "after the clear"), TurnStarted("t2"), ready(S2, project), act("message", text="Second."),
         TurnEnded("t2"))
    close(rec)
    got = {row["text"]: row for row in entries(state)}
    assert got["after the clear"]["session_id"] == got["Second."]["session_id"] == S2
    assert got["after the clear"]["turn"] == got["Second."]["turn"] == 2
    assert conversation_of(state, S2) == conversation_of(state, S1)
    assert len(conversations(state)) == 1


def test_a_session_id_given_late_keeps_the_turn_it_came_in(state: Path, project: Path) -> None:
    """`-c` and `--resume NAME` on Claude Code: the session's id comes with the first turn."""
    migrate()
    rec = recorder(state, project, continue_last=True)
    feed(rec, SessionReady(session_id=None, model="m", effort=None, mode="default", cwd=str(project),
                           capabilities=ready(S1, project).capabilities, orchestrator="claude"),
         ("owner", "go on"), TurnStarted("t1"), ready(S1, project), act("message", text="Going on."),
         TurnEnded("t1"))
    close(rec)
    got = {row["text"]: row for row in entries(state)}
    assert got["go on"]["session_id"] == got["Going on."]["session_id"] == S1
    assert got["go on"]["turn"] == got["Going on."]["turn"] == 1


async def test_a_session_opened_in_the_window_that_comes_back_under_a_new_id_joins_its_conversation(
        state: Path, project: Path) -> None:
    from test_chat_app import SIZE, started, wait_until

    from agent_bridge.chat.app import ChatApp
    from agent_bridge.chat.contract import Capabilities

    migrate()
    write(state, S1, "the first session's reply about the uploader")
    caps = Capabilities(sessions=True)
    here = SessionReady(session_id=S2, model="m", effort=None, mode="default", cwd=str(project), capabilities=caps,
                        orchestrator="codex")
    back = SessionReady(session_id=S3, model="m", effort=None, mode="default", cwd=str(project), capabilities=caps,
                        orchestrator="codex")
    turn = [TurnStarted("t1"), act("message", text="Back in the old one."), TurnEnded("t1")]
    orch = ScriptedOrchestrator(here, [turn], switches={S1: [back]})
    options = SessionOptions(cwd=str(project))
    app = ChatApp(orch, options, tick=0.02)
    app.record = record.SessionRecord.open(state, route="codex", options=options)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*f"/resume {S1}", "enter")
        await wait_until(pilot, lambda: app.ready is not None and app.ready.session_id == S3)
        await pilot.press(*"hello again", "enter")
        await wait_until(pilot, lambda: not app.busy and len(orch.called("send")) == 1)
        assert app.record.writer.flush(5)
    assert conversation_of(state, S3) == conversation_of(state, S1)


def test_a_switch_that_was_refused_leaves_nothing_behind(state: Path, project: Path) -> None:
    migrate()
    write(state, S1, "the first session's reply")
    rec = recorder(state, project, "codex")
    feed(rec, ready(S2, project, "codex"))
    rec.opening(S1)
    feed(rec, CallFailed("open_session", "no such session"), ready(S3, project, "codex"))
    close(rec)
    assert conversation_of(state, S3) == conversation_of(state, S2) != conversation_of(state, S1)


# --- 14, 15, 16. what the tools did --------------------------------------------------------------------------------


def test_an_edit_that_failed_is_not_recorded_as_a_change(state: Path, project: Path,
                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    migrate()
    path = str(project / "uploader.py")
    steps = [act("file_edit", path=path, tool="Edit", status="ok", item_id="e1"),
             act("file_edit", path=path, status="failed", item_id="e2"),
             act("file_edit", path=path, status="declined", item_id="e3")]
    orch = ScriptedOrchestrator(ready(S1, project), [claude_turn(project, *steps)])
    assert play(monkeypatch, orch, "-p", ASK) == 0
    assert [row["status"] for row in entries(state) if row["kind"] == "changed"] == ["current"]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows paths: one file has many spellings")
def test_one_windows_file_spelled_two_ways_is_one_file(state: Path, project: Path,
                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    migrate()
    path = str(project / "uploader.py")
    other = path[0].swapcase() + path[1:].upper()
    steps = [act("tool_call", tool="Read", input={"file_path": other}, item_id="r2"),
             act("file_edit", path=path, tool="Edit", status="ok", item_id="e1"),
             act("file_edit", path=other, tool="Edit", status="ok", item_id="e2")]
    orch = ScriptedOrchestrator(ready(S1, project), [claude_turn(project, *steps)])
    assert play(monkeypatch, orch, "-p", ASK) == 0
    got = entries(state)
    assert len([row for row in got if row["kind"] == "looked" and not row["path"].startswith("search:")]) == 1
    assert [row["status"] for row in got if row["kind"] == "changed"] == ["replaced", "current"]


@pytest.mark.parametrize("command", ["bash -lc 'cat uploader.py'",
                                     "powershell.exe -Command 'Get-Content -TotalCount 50 uploader.py'"])
def test_a_file_read_inside_a_shell_wrapper_is_seen_and_option_values_are_not_files(
        command: str, state: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    migrate()
    turn = [TurnStarted("t1"), act("command", text=command, item_id="c1"),
            act("command_result", text=command, output="RETRIES = 5", exit_code=0, item_id="c1"),
            act("message", text=REPLY), TurnEnded("t1")]
    orch = ScriptedOrchestrator(ready(S1, project, "codex"), [turn])
    assert play(monkeypatch, orch, "--orchestrator", "codex", "-p", ASK) == 0
    assert [row["path"] for row in entries(state) if row["kind"] == "looked"] == [str(project / "uploader.py")]


# --- 17. what recall prints --------------------------------------------------------------------------------------------


def test_an_unsure_note_is_shown_unless_its_own_reply_is(state: Path, project: Path,
                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    migrate()
    write(state, S1, "The uploader retry limit is five.", turn=None, ts=time.time() - 10)
    conn = record.open_rw(state)
    assert conn is not None
    try:
        batch = record.Batch(S1, "claude", "m", None)
        now = time.time()
        batch.entries = [record.Entry("reply", "Lunch is at noon.", "model", ts=now, turn=None),
                         record.Entry("unsure", "I did not verify the retry limit of the uploader.", "model", ts=now,
                                      turn=None)]
        record.write_batch(conn, batch)
    finally:
        conn.close()
    done = recall(state, "retry limit uploader")
    assert "I did not verify the retry limit" in done.stdout, done.stdout


def test_a_cut_line_keeps_its_source_and_its_changed_file_note(state: Path, project: Path,
                                                               monkeypatch: pytest.MonkeyPatch) -> None:
    migrate()
    target = project / "uploader.py"
    long = " ".join(["the retry limit for the uploader stays at five"] * 30)
    for n in range(8):
        write(state, S1, f"{n} {long}", files=(str(target),), project=project)
    target.write_text("RETRIES = 7\n", encoding="utf-8")
    done = recall(state, "retry limit uploader")
    lines = [line for line in done.stdout.splitlines() if line.startswith("[")]
    assert len(lines) >= 3
    for line in lines:
        assert "(from: model, claude/m, " in line and line.endswith("(the file uploader.py has changed since)"), line


@pytest.mark.parametrize("question,shown", [("retry", "retries"), ("id", " id ")])
def test_a_long_entry_is_cut_around_the_word_that_matched(question: str, shown: str, state: Path, project: Path,
                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    migrate()
    filler = " ".join(["the middle of a long note about lunch"] * 30)
    write(state, S1, f"{filler} and at the end the uploader retries five times, keyed by its id here.")
    done = recall(state, question)
    line = next(line for line in done.stdout.splitlines() if line.startswith("[reply"))
    assert shown in line, line


# --- 18. unsure ------------------------------------------------------------------------------------------------------


def test_a_reply_that_says_what_it_did_not_check_is_marked_unsure(state: Path, project: Path,
                                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    migrate()
    doubt = ("I haven't read the test file, so that cause is the message's claim, not something I checked.")
    reply = f"The tests pass on main.\n\n{doubt}\n\nThe limit is five, read from uploader.py."
    orch = ScriptedOrchestrator(ready(S1, project), [claude_turn(project, reply=reply)])
    assert play(monkeypatch, orch, "-p", ASK) == 0
    assert [row["text"] for row in entries(state) if row["kind"] == "unsure"] == [doubt]


# --- 19. migrate names the file it could not change ------------------------------------------------------------------


@pytest.mark.skipif(sys.platform != "win32", reason="the folder is made read-only with icacls")
def test_migrate_names_record_db_when_it_is_the_one_that_failed(state: Path,
                                                                capsys: pytest.CaptureFixture[str]) -> None:
    from agent_bridge.chat import trace

    trace.apply_migrations(state)
    user = os.environ.get("USERNAME", "")
    deny = subprocess.run(["icacls", str(state), "/deny", f"{user}:(OI)(CI)(WD,AD,WEA,WA,DC)"], capture_output=True)
    assert deny.returncode == 0
    try:
        code = cli.main(["migrate", "--apply"])
    finally:
        subprocess.run(["icacls", str(state), "/remove:d", user], capture_output=True)
    said = capsys.readouterr().out
    assert code == 1
    assert "record.db" in said and "bridge.db" not in said, said


# --- 21. steers, keep, delete -------------------------------------------------------------------------------------------


def test_a_steer_is_kept_once_delivered_and_a_withdrawn_message_never(state: Path, project: Path) -> None:
    migrate()
    rec = recorder(state, project)
    feed(rec, ready(S1, project))
    lost = rec.owner("this send failed")
    rec.withdraw(lost)
    feed(rec, ("owner", "first question"), TurnStarted("t1"))
    rec.steer("m1", "also check the bucket")
    rec.steer("m2", "never mind")
    rec.steer("m3", "dropped at the call")
    rec.steer_dropped("m3")
    feed(rec, SteerDelivered("m1"), SteerReturned("m2", "no_turn"), act("message", text="Done."), TurnEnded("t1"))
    close(rec)
    assert [row["text"] for row in entries(state) if row["kind"] == "owner"] == [
        "first question", "also check the bucket"]


def test_keep_holds_a_conversation_past_retention_until_it_is_let_go(state: Path, project: Path) -> None:
    migrate()
    write(state, S1, "an old decision")
    conv = conversation_of(state, S1)
    assert conv is not None
    with sqlite3.connect(record.db_path(state)) as conn:
        conn.execute("UPDATE conversations SET last_used = 0 WHERE id = ?", (conv,))
    assert record.keep(state, conv, time.time() + 86400)
    writer = record.Writer(state)
    writer.session(record.Batch(S2, "claude", "m", str(project)))
    assert writer.flush(5)
    assert conv in conversations(state)
    assert record.keep(state, conv, None)
    writer = record.Writer(state)
    writer.session(record.Batch(S3, "claude", "m", str(project)))
    assert writer.flush(5)
    assert conv not in conversations(state)
    assert not record.keep(state, "no-such-conversation", None)


def test_record_delete_asks_and_refuses_a_prefix_two_ids_share(state: Path, project: Path,
                                                                capsys: pytest.CaptureFixture[str]) -> None:
    migrate()
    for conv in ("abcdef01-0000-4000-8000-000000000001", "abcdef01-0000-4000-8000-000000000002"):
        with sqlite3.connect(record.db_path(state)) as conn:
            conn.execute("INSERT INTO conversations (id, project, created, last_used) VALUES (?, 'p', ?, ?)",
                         (conv, time.time(), time.time()))
    assert record_cli.record_main(["delete", "abcdef01", "--yes"]) == 1
    assert "more than one" in capsys.readouterr().out
    assert record_cli.record_main(["delete", "abcdef01-0000-4000-8000-000000000001"], tty=True,
                                  ask=lambda prompt: "n") == 1
    assert len(conversations(state)) == 2
    asked: list[str] = []
    assert record_cli.record_main(["delete", "abcdef01-0000-4000-8000-000000000001"], tty=True,
                                  ask=lambda prompt: (asked.append(prompt), "y")[1]) == 0
    assert conversations(state) == ["abcdef01-0000-4000-8000-000000000002"]
    assert asked and "Delete conversation abcdef01-0000-4000-8000-000000000001" in asked[0]


def test_recall_by_id_says_when_an_entry_was_replaced(state: Path, project: Path,
                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    migrate()
    edit = act("file_edit", path=str(project / "uploader.py"), tool="Edit", status="ok", item_id="e1")
    for argv in (["-p", ASK], ["-r", S1, "-p", ASK]):
        orch = ScriptedOrchestrator(ready(S1, project), [claude_turn(project, edit)])
        assert play(monkeypatch, orch, *argv) == 0
    old = next(row["id"] for row in entries(state) if row["kind"] == "changed" and row["status"] == "replaced")
    done = recall(state, "--id", str(old))
    assert done.returncode == 0 and "(replaced by a later entry)" in done.stdout


def test_a_write_that_meets_a_lock_is_tried_again_once_it_is_let_go(state: Path, project: Path) -> None:
    migrate()
    writer = record.Writer(state)
    hold = sqlite3.connect(record.db_path(state), isolation_level=None, check_same_thread=False)
    hold.execute("BEGIN EXCLUSIVE")
    try:
        writer.batch(record.Batch(S1, "claude", "m", str(project), [record.Entry("owner", "kept", "owner", turn=1)]))
        time.sleep(0.8)  # the first try has met the lock by now
    finally:
        hold.execute("COMMIT")
        hold.close()
    assert writer.flush(5)
    assert [row["text"] for row in entries(state)] == ["kept"]


async def test_clear_in_a_codex_window_goes_on_in_the_same_conversation(state: Path, project: Path) -> None:
    """On Codex `/clear` starts a fresh thread (`new_session`): its work is the same conversation's."""
    from test_chat_app import SIZE, started, wait_until

    from agent_bridge.chat.app import ChatApp
    from agent_bridge.chat.contract import Capabilities
    from agent_bridge.chat.scripted import NEW

    migrate()
    caps = Capabilities(sessions=True)
    here = SessionReady(session_id=S2, model="m", effort=None, mode="default", cwd=str(project), capabilities=caps,
                        orchestrator="codex")
    fresh = SessionReady(session_id=S3, model="m", effort=None, mode="default", cwd=str(project), capabilities=caps,
                         orchestrator="codex")
    turns = [[TurnStarted(f"t{n}"), act("message", text=f"Reply {n}."), TurnEnded(f"t{n}")] for n in (1, 2)]
    orch = ScriptedOrchestrator(here, turns, switches={NEW: [fresh]})
    options = SessionOptions(cwd=str(project))
    app = ChatApp(orch, options, tick=0.02)
    app.record = record.SessionRecord.open(state, route="codex", options=options)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"before the clear", "enter")
        await wait_until(pilot, lambda: not app.busy and len(orch.called("send")) == 1)
        await pilot.press(*"/clear", "enter")
        await wait_until(pilot, lambda: app.ready is not None and app.ready.session_id == S3)
        await pilot.press(*"after the clear", "enter")
        await wait_until(pilot, lambda: not app.busy and len(orch.called("send")) == 2)
        assert app.record.writer.flush(5)
    assert conversation_of(state, S3) == conversation_of(state, S2)
    assert {row["text"] for row in entries(state) if row["kind"] == "owner"} == {"before the clear", "after the clear"}


# --- round two -------------------------------------------------------------------------------------------------------


def test_a_task_given_new_work_in_a_later_turn_belongs_to_that_turn(state: Path, project: Path) -> None:
    """A Codex sub-agent runs again (contract rule 14): its second run is the second turn's, so its connector drops
    that turn, not the first."""
    migrate()
    rec = recorder(state, project, "codex")
    finished = TaskUpdated(CHILD, "finished", kind="agent", backend="codex", name="mailer", activity=True)
    feed(rec, ready(S1, project, "codex"),
         ("owner", "first question"), TurnStarted("t1"), _child_started(), finished,
         act("message", text="First reply, about the uploader."), TurnEnded("t1"),
         ("owner", "second question"), TurnStarted("t2"), _child_started(),
         TaskActivity(CHILD, StreamEvent("tool_call", tool="codex_apps.gmail_search", input={}, item_id="x2")),
         TaskAnswer(CHILD, "The invoice is from Bob.", name="mailer"), finished,
         act("message", text="Second reply, from the mail."), TurnEnded("t2"))
    close(rec)
    texts = [row["text"] for row in entries(state)]
    assert "First reply, about the uploader." in texts
    assert "Second reply, from the mail." not in texts and "The invoice is from Bob." not in texts


def test_a_session_opened_by_id_that_the_record_never_saw_starts_its_own_conversation(
        state: Path, project: Path) -> None:
    migrate()
    rec = recorder(state, project, "codex")
    feed(rec, ready(S2, project, "codex"), ("owner", "in the second"), TurnStarted("t1"),
         act("message", text="Second."), TurnEnded("t1"))
    rec.opening(S1)  # made before the record, or with it off: the record has no conversation for it
    feed(rec, ready(S1, project, "codex"), ("owner", "in the first"), TurnStarted("t2"),
         act("message", text="First."), TurnEnded("t2"))
    close(rec)
    assert conversation_of(state, S1) is not None
    assert conversation_of(state, S1) != conversation_of(state, S2)


def _three_edits(state: Path, project: Path) -> list[int]:
    path = str(project / "uploader.py")
    for turn in (1, 2, 3):
        conn = record.open_rw(state)
        assert conn is not None
        try:
            batch = record.Batch(S1, "claude", "m", str(project))
            batch.entries = [record.Entry("changed", f"changed {path}", "tool", path=path, files=(path,),
                                          ts=1000.0 + turn, turn=turn)]
            record.write_batch(conn, batch)
        finally:
            conn.close()
    return [row["id"] for row in entries(state) if row["kind"] == "changed"]


@pytest.mark.parametrize("dropped", [2, 3], ids=["middle", "last"])
def test_dropping_a_turn_keeps_the_history_of_a_files_edits_whole(dropped: int, state: Path, project: Path) -> None:
    migrate()
    first, second, third = _three_edits(state, project)
    conn = record.open_rw(state)
    assert conn is not None
    try:
        record.drop_turn(conn, S1, dropped, 0.0)
    finally:
        conn.close()
    got = {row["id"]: row for row in entries(state) if row["kind"] == "changed"}
    if dropped == 2:
        assert set(got) == {first, third}
        assert (got[first]["status"], got[third]["status"], got[third]["replaces"]) == ("replaced", "current", first)
    else:
        assert set(got) == {first, second}
        assert (got[first]["status"], got[second]["status"], got[second]["replaces"]) == ("replaced", "current",
                                                                                         first)


@pytest.mark.parametrize("command,taints", [
    ("cd sub && cat .env", True),
    ("Set-Location sub; Get-Content .env", True),
    ("git -C sub show HEAD:.env", True),
    ("cd $HOME && cat .env", True),
    ("pytest -k credentials", False),
    ("cd src && pytest -k credentials", False),
])
def test_a_secrets_file_read_after_changing_folder_is_seen(command: str, taints: bool, state: Path, project: Path,
                                                           monkeypatch: pytest.MonkeyPatch) -> None:
    migrate()
    (project / "sub").mkdir()
    (project / "sub" / ".env").write_text("X=1\n", encoding="utf-8")
    (project / "src").mkdir()
    steps = [act("command", text=command, item_id="k1"),
             act("command_result", text=command, output="X=1", exit_code=0, item_id="k1")]
    orch = ScriptedOrchestrator(ready(S1, project, "codex"), [claude_turn(project, *steps)])
    assert play(monkeypatch, orch, "--orchestrator", "codex", "-p", ASK) == 0
    assert ([row["kind"] for row in entries(state)] == ["owner"]) is taints


@pytest.mark.parametrize("command", ["rg -l X", "cd sub && rg -l X"])
def test_a_search_that_lists_a_secrets_file_by_its_name_alone_keeps_only_the_message(
        command: str, state: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    migrate()
    (project / "sub").mkdir()
    (project / "sub" / ".env").write_text("X=1\n", encoding="utf-8")
    listed = "uploader.py\nsub/.env" if command.startswith("rg") else ".env"
    steps = [act("command", text=command, item_id="k1"),
             act("command_result", text=command, output=listed, exit_code=0, item_id="k1")]
    orch = ScriptedOrchestrator(ready(S1, project, "codex"), [claude_turn(project, *steps)])
    assert play(monkeypatch, orch, "--orchestrator", "codex", "-p", ASK) == 0
    assert [row["kind"] for row in entries(state)] == ["owner"]


def test_a_project_folder_with_a_secret_in_its_name_is_stored_scrubbed(state: Path, project: Path,
                                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    migrate()
    secret = "live_" + "77aa88bb99"
    folder = project / f"api_key={secret}"
    folder.mkdir()
    monkeypatch.chdir(folder)
    turn = [TurnStarted("t1"), act("message", text=REPLY), TurnEnded("t1")]
    orch = ScriptedOrchestrator(ready(S1, folder), [turn])
    assert play(monkeypatch, orch, "-p", ASK) == 0
    assert "reply" in {row["kind"] for row in entries(state)}
    assert secret.encode() not in file_bytes(state)


def test_an_entry_resting_on_many_changed_files_is_still_given(state: Path, project: Path) -> None:
    migrate()
    files = []
    for n in range(20):
        path = project / f"a_rather_long_module_name_for_the_uploader_part_{n:02}.py"
        path.write_text("A = 1\n", encoding="utf-8")
        files.append(str(path))
    write(state, S1, "The uploader retry limit is five.", files=tuple(files), project=project)
    for path in files:
        Path(path).write_text("A = 2\n", encoding="utf-8")
    done = recall(state, "retry limit uploader")
    line = next((line for line in done.stdout.splitlines() if line.startswith("[reply")), "")
    assert "The uploader retry limit is five." in line, done.stdout
    assert "and 17 more files have changed since" in line


def test_migrate_with_a_trace_table_abc_did_not_make_changes_nothing(state: Path,
                                                                     capsys: pytest.CaptureFixture[str]) -> None:
    from agent_bridge.chat import trace

    state.mkdir(parents=True)
    with sqlite3.connect(trace.db_path(state)) as conn:
        conn.execute(f"CREATE TABLE {trace.TABLE} (other TEXT)")
    conn.close()
    assert cli.main(["migrate", "--apply"]) == 1
    said = capsys.readouterr().out
    assert f"has a table {trace.TABLE} already" in said and "Nothing was changed" in said
    assert not record.db_path(state).exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell 5.1")
def test_recall_runs_from_windows_powershell(state: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import shutil

    from test_chat_record_cli import _plain_env

    migrate()
    orch = ScriptedOrchestrator(ready(S1, project), [claude_turn(project)])
    assert play(monkeypatch, orch, "-p", ASK) == 0
    env = orch.called("start")[0].args[0].env
    [key] = [name for name in env if name.upper() == "PATH"]
    powershell = shutil.which("powershell")
    assert powershell
    done = subprocess.run([powershell, "-NoProfile", "-Command", "abc recall what retry limit did we settle on"],
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
                          stdin=subprocess.DEVNULL, env={**_plain_env(state), "PATH": env[key],
                                                         "CLAUDE_CODE_SESSION_ID": S1})
    assert done.returncode == 0 and "retry limit of five" in done.stdout, done.stdout + done.stderr

"""abc's work record (`record.py`): what a conversation worked out, kept in `record.db` on this PC.

The sessions are run as `abc -p` (`cli.main`) on a scripted route (`ScriptedOrchestrator`) playing Claude Code's or
Codex's events, and once on Claude Code's own route started on the tracing tests' stand-in. The tests read what was
written back from the file. Each test has its own state folder; no real CLI starts.
"""

from __future__ import annotations

import json
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from test_chat_trace import Claude, _turn

from agent_bridge.chat import cli, record
from agent_bridge.chat.contract import (Activity, Capabilities, SessionReady, TaskActivity, TaskAnswer, TaskUpdated,
                                        TurnEnded, TurnStarted)
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.stream_events import StreamEvent

S1 = "11111111-1111-4111-8111-111111111111"
S2 = "22222222-2222-4222-8222-222222222222"
CHILD = "33333333-3333-4333-8333-333333333333"
CLAUDE_SESSION = "00000000-0000-4000-8000-000000000001"  # the tracing tests' stand-in session
ASK = "Which retry limit should the uploader use?"
REPLY = "We settled on a retry limit of five for the uploader: three was too few for the slow bucket."


class _Stdin:
    def isatty(self) -> bool:
        return True


@pytest.fixture
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    state = tmp_path / "state"
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(state))
    monkeypatch.setattr(cli, "textual_available", lambda: False)
    monkeypatch.setattr(sys, "stdin", _Stdin())
    return state


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "project"
    folder.mkdir()
    (folder / "uploader.py").write_text("RETRIES = 5\n", encoding="utf-8")
    monkeypatch.chdir(folder)
    return folder


def migrate() -> None:
    assert cli.main(["migrate", "--apply"]) == 0


def ready(session: str, project: Path, route: str = "claude", model: str = "claude-haiku-5-5") -> SessionReady:
    return SessionReady(session_id=session, model=model, effort=None, mode="default", cwd=str(project),
                        capabilities=Capabilities(), orchestrator=route)


def act(kind: str, **fields: Any) -> Activity:
    return Activity(StreamEvent(kind, **fields))


def play(monkeypatch: pytest.MonkeyPatch, orch: ScriptedOrchestrator, *argv: str) -> int:
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (orch, None))
    return cli.main(list(argv))


def entries(state: Path) -> list[dict[str, Any]]:
    path = record.db_path(state)
    if not path.exists():
        return []
    with sqlite3.connect(path) as conn:
        conn.row_factory = sqlite3.Row
        got = conn.execute("SELECT e.*, s.conversation AS session_conversation FROM entries e "
                           "LEFT JOIN sessions s ON s.session_id = e.session_id ORDER BY e.id").fetchall()
    return [dict(row) for row in got]


def conversations(state: Path) -> list[str]:
    with sqlite3.connect(record.db_path(state)) as conn:
        return [row[0] for row in conn.execute("SELECT id FROM conversations ORDER BY created")]


def claude_turn(project: Path, *extra: Any, reply: str = REPLY) -> list[Any]:
    """A Claude Code turn: a file read, a search, a command that failed, then the reply."""
    return [TurnStarted("t1"),
            act("tool_call", tool="Read", input={"file_path": str(project / "uploader.py")}, item_id="r1"),
            act("tool_result", tool="Read", output="RETRIES = 5", item_id="r1", status="ok"),
            act("tool_call", tool="Grep", input={"pattern": "RETRIES", "path": "src"}, item_id="g1"),
            act("tool_result", tool="Grep", output="uploader.py:1:RETRIES = 5", item_id="g1", status="ok"),
            act("command", text="pytest -q tests/test_upload.py", tool="Bash",
                input={"command": "pytest -q tests/test_upload.py"}, item_id="c1"),
            act("command_result", text="pytest -q tests/test_upload.py", tool="Bash", item_id="c1", status="error",
                output="collected 3 items\nFAILED tests/test_upload.py::test_retry - assert 3 == 5"),
            *extra,
            act("message", text=reply),
            TurnEnded("t1")]


# --- the migration --------------------------------------------------------------------------------------------------


def test_migrate_lists_the_record_and_makes_it_only_with_apply(state: Path,
                                                               capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["migrate"]) == 0
    said = capsys.readouterr().out
    assert record.MIGRATION_ID in said and "record.db" in said and "Nothing was changed" in said
    assert not record.db_path(state).exists()
    assert cli.main(["migrate", "--apply"]) == 0
    said = capsys.readouterr().out
    assert f"Applied {record.MIGRATION_ID}" in said
    assert record.state(state) == "ours"
    assert record.db_path(state).read_bytes()[18] == 1  # rollback-journal mode: a reader makes no file beside it
    assert cli.main(["migrate"]) == 0
    assert "Nothing to do" in capsys.readouterr().out


def test_without_the_file_a_session_and_every_writer_call_create_nothing(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    orch = ScriptedOrchestrator(ready(S1, project), [claude_turn(project)])
    assert play(monkeypatch, orch, "-p", ASK) == 0
    writer = record.Writer(state)
    writer.session(record.Batch(S1, "claude", "m", str(project)))
    writer.batch(record.Batch(S1, "claude", "m", str(project), [record.Entry("owner", "x", "owner")]))
    writer.join(CHILD, S1, "codex")
    assert writer.flush(2)
    assert not record.join_conversation(state, CHILD, "nope")
    assert not record.db_path(state).exists()
    assert not (state / "bin").exists()  # no launcher either


# --- a played session -----------------------------------------------------------------------------------------------


def test_a_claude_code_session_writes_the_message_the_reply_a_failed_command_and_a_file_looked_at(
        tmp_path: Path, state: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Claude Code's own route, on a stand-in that plays its lines: the record is fed what the route parsed."""
    migrate()
    init, played = _turn()
    system_init = next(line for line in played if line.get("type") == "system" and line.get("subtype") == "init")
    result = dict(played[-1], result=REPLY)

    def line(content: list[dict[str, Any]], kind: str = "assistant", mid: str = "") -> dict[str, Any]:
        if kind == "user":
            return {"type": "user", "parent_tool_use_id": None, "session_id": CLAUDE_SESSION,
                    "message": {"role": "user", "content": content}}
        return {"type": "assistant", "parent_tool_use_id": None, "session_id": CLAUDE_SESSION,
                "message": {"id": mid, "model": "claude-haiku-5-5", "role": "assistant", "type": "message",
                            "content": content, "usage": {"input_tokens": 1, "output_tokens": 1}}}

    target = str(project / "uploader.py")
    turn = [system_init,
            line([{"type": "tool_use", "id": "toolu_read", "name": "Read", "input": {"file_path": target}}], mid="m1"),
            line([{"type": "tool_result", "tool_use_id": "toolu_read", "content": "RETRIES = 5"}], "user"),
            line([{"type": "tool_use", "id": "toolu_cmd", "name": "Bash",
                   "input": {"command": "pytest -q tests/test_upload.py"}}], mid="m2"),
            line([{"type": "tool_result", "tool_use_id": "toolu_cmd", "is_error": True,
                   "content": "Exit code 1\nFAILED tests/test_upload.py::test_retry"}], "user"),
            line([{"type": "text", "text": REPLY}], mid="m3"),
            result]
    stand_in = Claude(tmp_path, played=(init, turn))
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (stand_in.orchestrator(), None))
    assert cli.main(["-p", ASK]) == 0
    got = entries(state)
    kinds = {row["kind"]: row for row in got}
    assert set(kinds) >= {"owner", "reply", "tried", "looked"}
    assert kinds["owner"]["text"] == ASK
    assert kinds["reply"]["text"] == REPLY
    assert "pytest -q tests/test_upload.py" in kinds["tried"]["text"]
    assert "FAILED tests/test_upload.py::test_retry" in kinds["tried"]["text"]
    assert kinds["looked"]["path"] == target
    [conversation] = conversations(state)
    for row in got:
        assert row["conversation"] == conversation == row["session_conversation"]
        assert (row["session_id"], row["route"]) == (CLAUDE_SESSION, "claude")
        assert row["model"]
    assert json.loads(kinds["reply"]["files_json"])[0]["path"] == target  # the reply rests on the file read


def test_a_codex_session_writes_its_commands_and_a_sub_agents_answer(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    migrate()
    turn = [TurnStarted("t1"),
            act("command", text="cat uploader.py", input="bash -lc 'cat uploader.py'", item_id="c1"),
            act("command_result", text="cat uploader.py", output="RETRIES = 5", exit_code=0, item_id="c1"),
            act("command", text="rg -n retry src", item_id="c2"),
            act("command_result", text="rg -n retry src", output="", exit_code=1, item_id="c2"),
            TaskUpdated(CHILD, "started", kind="agent", backend="codex", name="checker", activity=True),
            TaskAnswer(CHILD, "The bucket lives in eu-west-2.", name="checker"),
            TaskUpdated(CHILD, "finished", kind="agent", backend="codex", name="checker", activity=True),
            act("message", text=REPLY),
            TurnEnded("t1")]
    orch = ScriptedOrchestrator(ready(S1, project, "codex", "gpt-6-luna"), [turn])
    assert play(monkeypatch, orch, "--orchestrator", "codex", "-p", ASK) == 0
    got = entries(state)
    looked = [row for row in got if row["kind"] == "looked"]
    assert {row["path"] for row in looked} == {str(project / "uploader.py"), "search:rg -n retry src"}
    [tried] = [row for row in got if row["kind"] == "tried"]
    assert "rg -n retry src" in tried["text"] and "exit code: 1" in tried["text"]
    answer = next(row for row in got if row["kind"] == "reply" and row["source"] == "sub-agent")
    assert answer["source_name"] == "checker" and "eu-west-2" in answer["text"]
    assert {row["route"] for row in got} == {"codex"} and {row["model"] for row in got} == {"gpt-6-luna"}
    with sqlite3.connect(record.db_path(state)) as conn:  # the sub-agent's thread reads its parent's conversation
        assert conn.execute("SELECT conversation, parent_session FROM sessions WHERE session_id = ?",
                            (CHILD,)).fetchone() == (conversations(state)[0], S1)


def test_a_file_looked_at_twice_is_one_entry_and_an_edit_replaces_the_one_before(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    migrate()
    edit = act("file_edit", path=str(project / "uploader.py"), tool="Edit", status="ok", item_id="e1")
    for argv in (["-p", ASK], ["-r", S1, "-p", ASK]):
        orch = ScriptedOrchestrator(ready(S1, project), [claude_turn(project, edit)])
        assert play(monkeypatch, orch, *argv) == 0
    got = entries(state)
    assert len([row for row in got if row["kind"] == "looked" and row["path"] == str(project / "uploader.py")]) == 1
    changed = [row for row in got if row["kind"] == "changed"]
    assert [row["status"] for row in changed] == ["replaced", "current"]
    assert changed[1]["replaces"] == changed[0]["id"]


def test_reply_paragraphs_that_say_they_are_unsure_are_listed_as_unsure(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    migrate()
    reply = "The limit is five.\n\nI did not verify that the slow bucket still needs it."
    orch = ScriptedOrchestrator(ready(S1, project), [claude_turn(project, reply=reply)])
    assert play(monkeypatch, orch, "-p", ASK) == 0
    assert [row["text"] for row in entries(state) if row["kind"] == "unsure"] == [
        "I did not verify that the slow bucket still needs it."]


# --- turns that keep only the owner's message -----------------------------------------------------------------------


CONNECTOR_STEPS = {
    "gmail": [act("tool_call", tool="mcp__claude_ai_Gmail__search_threads", input={"query": "invoice"}, item_id="x1"),
              act("tool_result", tool="mcp__claude_ai_Gmail__search_threads", output="3 threads", item_id="x1")],
    "browser": [act("tool_call", tool="mcp__claude-in-chrome__navigate", input={"url": "https://x"}, item_id="x1")],
    "drive": [act("tool_call", tool="mcp__claude_ai_Google_Drive__read_file_content", input={"id": "f"},
                  item_id="x1")],
    "calendar": [act("tool_call", tool="mcp__claude_ai_Google_Calendar__list_events", input={}, item_id="x1")],
    "computer use": [act("tool_call", tool="mcp__computer-use__screenshot", input={}, item_id="x1")],
    "remote computer use": [act("tool_call", tool="mcp__remote-devices__computer_click", input={}, item_id="x1")],
    "claude sub-agent": [act("tool_call", tool="Agent", input={"description": "mail"}, item_id="a1"),
                         act("tool_call", tool="mcp__Claude_Browser__read_page", input={}, item_id="x1",
                             parent_id="a1")],
    "codex sub-agent": [TaskUpdated(CHILD, "started", kind="agent", backend="codex", name="m", activity=True),
                        TaskActivity(CHILD, StreamEvent("tool_call", tool="codex_apps.gmail_search", input={},
                                                        item_id="x1")),
                        TaskAnswer(CHILD, "Your invoice is in the thread from Bob.", name="m"),
                        TaskUpdated(CHILD, "finished", kind="agent", backend="codex", name="m", activity=True)],
    ".env read": [act("tool_call", tool="Read", input={"file_path": ".env"}, item_id="x1"),
                  act("tool_result", tool="Read", output="TOKEN_VALUE", item_id="x1")],
    ".env by a command": [act("command", text="type .env", tool="PowerShell", item_id="x1"),
                          act("command_result", text="type .env", output="X=1", exit_code=0, item_id="x1")],
}


@pytest.mark.parametrize("name", list(CONNECTOR_STEPS))
def test_a_turn_that_used_a_connector_or_a_secrets_file_keeps_only_the_owners_message(
        name: str, state: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    migrate()
    (project / ".env").write_text("TOKEN=x\n", encoding="utf-8")  # a secrets file that is there
    orch = ScriptedOrchestrator(ready(S1, project), [claude_turn(project, *CONNECTOR_STEPS[name])])
    assert play(monkeypatch, orch, "-p", ASK) == 0
    assert [(row["kind"], row["text"]) for row in entries(state)] == [("owner", ASK)]


def test_web_search_and_web_fetch_are_not_the_browser(state: Path, project: Path,
                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    migrate()
    web = [act("tool_call", tool="WebSearch", input={"query": "s3 retries"}, item_id="w1"),
           act("tool_call", tool="WebFetch", input={"url": "https://docs"}, item_id="w2")]
    orch = ScriptedOrchestrator(ready(S1, project), [claude_turn(project, *web)])
    assert play(monkeypatch, orch, "-p", ASK) == 0
    assert "reply" in {row["kind"] for row in entries(state)}


# --- scrubbing ------------------------------------------------------------------------------------------------------


def secrets() -> dict[str, tuple[str, str]]:
    """Each shape: the text a session holds, and the part of it that must never be stored. Built from parts, so no
    secret's shape stands in this file."""
    key = "PRIVATE " + "KEY"
    return {
        "key block": (f"-----BEGIN RSA {key}-----\nMIIEowKEYBODY{'Q' * 30}\n-----END RSA {key}-----", "MIIEowKEYBODY"),
        "authorization": ("Authorization: Basic " + "dXNlcjpwYXNzd29yZDEyMw", "dXNlcjpwYXNzd29yZDEyMw"),
        "bearer": ("curl -H 'X: Bearer " + "tokA1b2C3d4E5f6G7h8' x", "tokA1b2C3d4E5f6G7h8"),
        "sk": ("sk" + "-proj" + "Z1" * 14, "Z1" * 14),
        "ghp": ("gh" + "p_" + "a1B2" * 9, "a1B2" * 9),
        "github_pat": ("github" + "_pat_" + "11ABCDEFG" * 3, "11ABCDEFG" * 3),
        "slack": ("xo" + "xb-" + "1234567890-abcdefghij", "1234567890-abcdefghij"),
        "aws key id": ("AK" + "IA" + "Q7" * 8, "AK" + "IA" + "Q7" * 8),
        "aws secret": ("aws_secret_access_key = " + "wJalrXUtnFEMI/K7MDENG/bPxRfiCY" + "EXAMPLEKEY",
                       "wJalrXUtnFEMI/K7MDENG"),
        "aws secret alone": ("the aws key is " + "Je7MtGbClwBF/2Zp9Utk/h3yCo8nvb" + "EXAMPLEKEY",
                             "Je7MtGbClwBF/2Zp9Utk"),
        "jwt": ("ey" + "JhbGciOiJIUzI1NiJ9." + "eyJzdWIiOiIxMjM0In0." + "SflKxwRJSMeKKF2QT4fw", "SflKxwRJSMeKKF2QT4fw"),
        "google": ("AI" + "za" + "Sy" * 17 + "X", "Sy" * 17),
        "password": ("password=" + "Hunter2Secret!", "Hunter2Secret"),
        "passwd": ("passwd: " + "Correct.Horse.9", "Correct.Horse.9"),
        "secret": ('{"secret": "' + "w4ter-melon-77" + '"}', "w4ter-melon-77"),
        "token": ("token=" + "tq8nV3xR", "tq8nV3xR"),
        "api_key": ("API_KEY=" + "live_8c1d2e3f", "live_8c1d2e3f"),
        "url": ("https://" + "alice:" + "S3cretPass" + "@example.com/repo.git", "S3cretPass"),
    }


def test_no_secret_reaches_the_file(state: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    migrate()
    shapes = secrets()
    text = "\n".join(value for value, _ in shapes.values())
    command = "deploy --auth '" + shapes["bearer"][0] + "' " + shapes["url"][0] + " " + shapes["password"][0]
    turn = [TurnStarted("t1"),
            act("command", text=command, item_id="c1"),
            act("command_result", text=command, output="error, the settings were:\n" + text, exit_code=2,
                item_id="c1"),
            act("message", text="Here is what I found:\n" + text),
            TurnEnded("t1")]
    orch = ScriptedOrchestrator(ready(S1, project, "codex", "gpt-6-luna"), [turn])
    assert play(monkeypatch, orch, "--orchestrator", "codex", "-p", "use these:\n" + text) == 0
    got = entries(state)
    assert {"owner", "reply", "tried"} <= {row["kind"] for row in got}
    data = b"".join(path.read_bytes() for path in state.iterdir() if path.name.startswith(record.DB_NAME))
    for name, (_, kept_out) in shapes.items():
        assert kept_out.encode() not in data, name
    assert record.REMOVED.encode() in data
    assert b"password=" in data and b"API_KEY=" in data  # the names stay


# --- conversations --------------------------------------------------------------------------------------------------


def test_a_reopened_session_joins_its_conversation_and_a_new_session_starts_another(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    migrate()
    orch = ScriptedOrchestrator(ready(S1, project), [claude_turn(project)])
    assert play(monkeypatch, orch, "-p", ASK) == 0
    orch = ScriptedOrchestrator(ready(S1, project), [claude_turn(project)])
    assert play(monkeypatch, orch, "-r", S1, "-p", "and now?") == 0
    [first] = conversations(state)
    assert {row["conversation"] for row in entries(state)} == {first}
    assert [row["text"] for row in entries(state) if row["kind"] == "owner"] == [ASK, "and now?"]
    orch = ScriptedOrchestrator(ready(S2, project), [claude_turn(project)])
    assert play(monkeypatch, orch, "-p", "something else") == 0
    assert len(conversations(state)) == 2
    assert next(row for row in entries(state) if row["text"] == "something else")["conversation"] != first


def test_join_conversation_files_a_session_under_an_existing_conversation(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    migrate()
    orch = ScriptedOrchestrator(ready(S1, project), [claude_turn(project)])
    assert play(monkeypatch, orch, "-p", ASK) == 0
    [conversation] = conversations(state)
    assert record.join_conversation(state, S2, conversation, route="codex")
    orch = ScriptedOrchestrator(ready(S2, project, "codex"), [claude_turn(project)])
    assert play(monkeypatch, orch, "--orchestrator", "codex", "-p", "carry on") == 0
    assert conversations(state) == [conversation]
    assert not record.join_conversation(state, S2, "no-such-conversation")


# --- retention ------------------------------------------------------------------------------------------------------


def test_a_conversation_not_used_for_ninety_days_goes_and_one_kept_stays(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    migrate()
    now = time.time()
    old, kept = "old-conversation", "kept-conversation"
    with sqlite3.connect(record.db_path(state)) as conn:
        for conv, keep_until in ((old, None), (kept, now + 86400)):
            conn.execute("INSERT INTO conversations (id, project, created, last_used, keep_until) VALUES (?, ?, ?, ?, ?)",
                         (conv, str(project), now - 100 * 86400, now - 100 * 86400, keep_until))
            conn.execute("INSERT INTO entries (conversation, kind, text, source, ts) VALUES (?, 'owner', 'old', "
                         "'owner', ?)", (conv, now - 100 * 86400))
    record._WRITERS.clear()  # a new abc: it opens the record for writing afresh
    orch = ScriptedOrchestrator(ready(S1, project), [claude_turn(project)])
    assert play(monkeypatch, orch, "-p", ASK) == 0
    left = set(conversations(state))
    assert old not in left and kept in left and len(left) == 2
    assert {row["conversation"] for row in entries(state) if row["text"] == "old"} == {kept}


# --- the setting ----------------------------------------------------------------------------------------------------


def test_the_record_setting_off_and_the_flag_off_write_nothing_new(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    migrate()
    orch = ScriptedOrchestrator(ready(S1, project), [claude_turn(project)])
    assert play(monkeypatch, orch, "--record", "off", "-p", ASK) == 0
    assert entries(state) == []
    assert orch.called("start")[0].args[0].env is None  # and abc is not put on the agent's PATH
    settings = state / "chat" / "config.json"
    settings.parent.mkdir(parents=True)
    settings.write_text('{"record": "off"}', encoding="utf-8")
    orch = ScriptedOrchestrator(ready(S1, project), [claude_turn(project)])
    assert play(monkeypatch, orch, "-p", ASK) == 0
    assert entries(state) == []
    orch = ScriptedOrchestrator(ready(S1, project), [claude_turn(project)])
    assert play(monkeypatch, orch, "--record", "on", "-p", ASK) == 0  # the flag decides for this start
    assert [row["kind"] for row in entries(state)][0] == "owner"


def test_doctor_says_whether_the_record_is_on_off_or_not_made(state: Path, capsys: pytest.CaptureFixture[str],
                                                              monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_bridge.chat import doctor

    def line() -> str:
        doctor.run([])
        said = capsys.readouterr().out.splitlines()
        return next(text for text in said if text.startswith("Work record:"))

    assert "not made yet" in line()
    migrate()
    capsys.readouterr()
    assert line().startswith("Work record: on (0 conversations")
    (state / "chat").mkdir(parents=True)
    (state / "chat" / "config.json").write_text('{"record": "off"}', encoding="utf-8")
    assert "off by the setting" in line()


# --- the screen -----------------------------------------------------------------------------------------------------


async def test_the_screen_keeps_the_owners_message_and_the_reply(state: Path, project: Path) -> None:
    from test_chat_app import SIZE, started, wait_until

    from agent_bridge.chat.app import ChatApp
    from agent_bridge.chat.contract import SessionOptions

    migrate()
    orch = ScriptedOrchestrator(ready(S1, project), [claude_turn(project)])
    options = SessionOptions(cwd=str(project))
    app = ChatApp(orch, options, tick=0.02)
    app.record = record.SessionRecord.open(state, route="claude", options=options)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"which limit", "enter")
        await wait_until(pilot, lambda: not app.busy and len(orch.called("send")) == 1)
        assert app.record.writer.flush(2)
        await wait_until(pilot, lambda: {"owner", "reply"} <= {row["kind"] for row in entries(state)})
    assert [row["text"] for row in entries(state) if row["kind"] == "owner"] == ["which limit"]


def test_a_secret_the_output_tail_is_cut_in_is_still_removed(state: Path, project: Path,
                                                            monkeypatch: pytest.MonkeyPatch) -> None:
    """A failed command keeps the last 500 characters of its output: a token the cut falls in, and the end of a key
    block longer than what is scrubbed before the cut, are removed all the same."""
    migrate()
    token_tail = "Kd93" * 9
    token = "gh" + "p_" + "a1b2" + token_tail  # 4 characters, then the part the cut leaves
    after = "y" * (record.TRIED_TAIL - len(token_tail) - 1)
    key = "PRIVATE " + "KEY"
    body = "\n".join(["MIIEbody" + "Q" * 56] * 160)  # longer than the window scrubbed before the cut
    block = f"-----BEGIN RSA {key}-----\n{body}\n-----END RSA {key}-----"
    outputs = ["token " + token + " " + after, block + "\nfailed"]
    turn = [TurnStarted("t1")]
    for n, output in enumerate(outputs):
        turn += [act("command", text=f"deploy {n}", item_id=f"c{n}"),
                 act("command_result", text=f"deploy {n}", output=output, exit_code=1, item_id=f"c{n}")]
    turn += [act("message", text="It failed."), TurnEnded("t1")]
    orch = ScriptedOrchestrator(ready(S1, project, "codex"), [turn])
    assert play(monkeypatch, orch, "--orchestrator", "codex", "-p", "deploy it") == 0
    assert len([row for row in entries(state) if row["kind"] == "tried"]) == 2
    data = b"".join(path.read_bytes() for path in state.iterdir() if path.name.startswith(record.DB_NAME))
    assert token_tail[-20:].encode() not in data
    assert b"MIIEbody" not in data


def test_a_session_reopened_under_a_new_id_goes_on_in_its_conversation(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    migrate()
    orch = ScriptedOrchestrator(ready(S1, project), [claude_turn(project)])
    assert play(monkeypatch, orch, "-p", ASK) == 0
    orch = ScriptedOrchestrator(ready(S2, project), [claude_turn(project)])  # the CLI gave the reopened one a new id
    assert play(monkeypatch, orch, "-r", S1, "-p", "and now?") == 0
    [conversation] = conversations(state)
    assert {row["session_id"] for row in entries(state)} == {S1, S2}

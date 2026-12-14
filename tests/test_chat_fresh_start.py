"""The fresh start on Claude Code (`handover.py`): a long conversation's session started again from a short handover.

The record (`record.db`) and the counts (`trace_events`) are seeded through abc's own writers in a temp state folder,
as earlier sessions would have left them. The window runs on Claude Code's own route started on a small stand-in
written here (it answers `/clear` with a new session id and runs `abc recall` itself as soon as a message comes, so
what it found shows whether the new session could look the record up from its first step), or on a scripted route
for the paths the stand-in does not play. Print mode runs `abc -p` (`cli.main`) the same way. No real CLI starts: the
three CLIs' paths name files that do not exist.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from test_chat_app import SIZE, plain, rows, started, wait_until
from test_chat_trace import _fixture_turn

from agent_bridge.chat import cli, handover, record, trace
from agent_bridge.chat.app import ChatApp
from agent_bridge.chat.claude import ClaudeOrchestrator
from agent_bridge.chat.contract import (Activity, Capabilities, OrchestratorError, SessionOptions, SessionReady,
                                        TaskUpdated, TurnEnded, TurnStarted)
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.chat.transcript import AssistantRow, NoticeRow, UserRow
from agent_bridge.stream_events import StreamEvent

S1 = "11111111-1111-4111-8111-111111111111"
S2 = "22222222-2222-4222-8222-222222222222"
GOAL = "Make the uploader retry slow buckets without giving up too soon."
DECIDED = "We settled on a retry limit of five for the uploader: three was too few for the slow bucket."
ASK = "Now add a test for the retry limit."
QUESTION = "retry limit uploader"
NOW = 1_800_000_000.0

STANDIN = r'''
import json, os, subprocess, sys
log_path, plan_path, *args = sys.argv[1:]
plan = json.load(open(plan_path, encoding="utf-8"))
flag = "--session-id" if "--session-id" in args else "--resume"
session = args[args.index(flag) + 1]
log = open(log_path, "a", encoding="utf-8")
log.write(json.dumps({"argv": args, "share": os.environ.get("ABC_RECORD_SHARE")}) + "\n")
log.flush()
mode = plan["mode"]

def emit(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()

def init(sid):
    emit({"type": "system", "subtype": "init", "session_id": sid, "model": "claude-haiku-5-5", "cwd": os.getcwd(),
          "permissionMode": mode, "claude_code_version": "2.1.346", "tools": ["Bash"], "mcp_servers": [],
          "slash_commands": ["clear", "compact"]})

hooks = {}

def ask_subagent_hook():
    """As Claude Code does before a sub-agent starts, when abc registered a SubagentStart hook: abc's answer is logged."""
    ids = [i for group in hooks.get("SubagentStart") or [] for i in group["hookCallbackIds"]]
    if not ids:
        return
    emit({"type": "control_request", "request_id": "hook-1", "request": {
        "subtype": "hook_callback", "callback_id": ids[0],
        "input": {"hook_event_name": "SubagentStart", "agent_id": "a1", "agent_type": "general-purpose"}}})
    for raw in sys.stdin:
        got = json.loads(raw)
        log.write(json.dumps(got) + "\n")
        log.flush()
        if got.get("type") == "control_response":
            return

n = 0
for raw in sys.stdin:
    got = json.loads(raw)
    log.write(json.dumps(got) + "\n")
    log.flush()
    if got.get("type") == "control_request":
        request = got["request"]
        if request.get("subtype") == "initialize":
            hooks = request.get("hooks") or {}
        if request.get("subtype") == "set_permission_mode":
            mode = request["mode"]
        body = plan["init"] if request.get("subtype") == "initialize" else {}
        emit({"type": "control_response", "response": {"subtype": "success", "request_id": got["request_id"],
                                                         "response": body}})
        continue
    if got.get("type") != "user":
        continue
    text = got["message"]["content"][-1]["text"]
    n += 1
    init(session)
    if text == "/clear":
        if plan["clear_to"]:
            emit({"type": "conversation_reset", "session_id": plan["clear_to"]})
            session, mode = plan["clear_to"], plan["mode_after_clear"]
            init(session)
        emit({"type": "result", "subtype": "success", "is_error": False, "result": "", "session_id": session,
              "num_turns": 0, "usage": {"input_tokens": 0, "output_tokens": 0}})
        continue
    if plan.get("subagent"):
        ask_subagent_hook()
    env = {k: v for k, v in os.environ.items() if k.upper() not in ("CODEX_THREAD_ID", "CLAUDE_CODE_SESSION_ID")}
    env["CLAUDE_CODE_SESSION_ID"] = session
    found = subprocess.run([sys.executable, "-c", "import sys; from agent_bridge.chat import cli; "
                            "sys.exit(cli.main(['recall', sys.argv[1]]))", plan["question"]],
                           capture_output=True, env=env).stdout.decode("utf-8", "replace")
    reply = "RECALLED: " + " ".join(found.split())
    emit({"type": "assistant", "parent_tool_use_id": None, "session_id": session,
          "message": {"id": f"msg_{n}", "model": "claude-haiku-5-5", "role": "assistant", "type": "message",
                      "content": [{"type": "text", "text": reply}], "usage": {"input_tokens": 1, "output_tokens": 1}}})
    emit({"type": "result", "subtype": "success", "is_error": False, "result": reply, "session_id": session,
          "num_turns": 1, "usage": {"input_tokens": 2, "cache_read_input_tokens": 9000,
                                    "cache_creation_input_tokens": 100, "output_tokens": 5}})
'''


class StandIn:
    """Claude Code's route on the stand-in. `clear_to`: the session id `/clear` gives (None: it gives none)."""

    def __init__(self, tmp_path: Path, *, clear_to: str | None = S2, mode: str = "acceptEdits",
                 mode_after_clear: str = "default", subagent: bool = False) -> None:
        init, _ = _fixture_turn("stream")
        plan = {"init": init, "clear_to": clear_to, "mode": mode, "mode_after_clear": mode_after_clear,
                "question": QUESTION, "subagent": subagent}
        plan_path = tmp_path / "plan.json"
        plan_path.write_text(json.dumps(plan), encoding="utf-8")
        script = tmp_path / "fresh_standin.py"
        script.write_text(STANDIN, encoding="utf-8")
        self.log = tmp_path / "fresh_standin.log"
        self.command = [sys.executable, str(script), str(self.log), str(plan_path)]

    def orchestrator(self) -> ClaudeOrchestrator:
        return ClaudeOrchestrator(command=self.command, new_session_id=lambda: S2)

    def written(self) -> list[dict[str, Any]]:
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]

    def starts(self) -> list[list[str]]:
        return [line["argv"] for line in self.written() if "argv" in line]

    def shares(self) -> list[str | None]:
        """What abc handed each start as `ABC_RECORD_SHARE`."""
        return [line["share"] for line in self.written() if "argv" in line]

    def messages(self) -> list[str]:
        return [line["message"]["content"][-1]["text"] for line in self.written() if line.get("type") == "user"]


@pytest.fixture
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    state = tmp_path / "state"
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(state))
    for name in ("AGY", "CODEX", "CLAUDE"):  # no real CLI is ever reached
        monkeypatch.setenv(f"AGENT_BRIDGE_{name}_BIN", str(tmp_path / f"no-such-{name.lower()}.exe"))
    monkeypatch.setattr(cli, "textual_available", lambda: False)
    assert cli.main(["migrate", "--apply"]) == 0
    assert record.recording(state) and trace.recording(state)
    return state


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "project"
    folder.mkdir()
    (folder / "uploader.py").write_text("RETRIES = 5\n", encoding="utf-8")
    monkeypatch.chdir(folder)
    return folder


def seed_record(state: Path, project: Path, session: str = S1, *, entries: list[record.Entry] | None = None,
                route: str = "claude") -> str:
    """An earlier session's record, written as abc writes it; its conversation's id."""
    if entries is None:
        entries = [record.Entry("owner", GOAL, "owner", turn=1, ts=1.0),
                   record.Entry("changed", f"changed {project / 'uploader.py'}", "tool",
                                path=str(project / "uploader.py"), turn=1, ts=2.0),
                   record.Entry("reply", DECIDED, "model", turn=1, ts=3.0),
                   record.Entry("unsure", "I did not verify the slow bucket's timeout.", "model", turn=1, ts=3.0)]
    conn = record.open_rw(state)
    assert conn is not None
    try:
        record.write_batch(conn, record.Batch(session, route, "claude-haiku-5-5", str(project), entries))
        return record._conversation_of(conn, session)  # type: ignore[return-value]
    finally:
        conn.close()


def seed_counts(state: Path, session: str = S1, *, calls: int, context: int, start: int, last_call: float,
                route: str = "claude", resumed: int = 0) -> None:
    """An earlier run's counts as `SessionTrace` writes them on Claude Code: a start, a first turn of one call at the
    start's size, and a turn of the other calls at `context` each, the last call at `last_call`."""
    common = {"session_id": session, "route": route}
    run = {"run": 7}
    rows = [trace.Row("session", "start", {"resumed": resumed, **run}, ts=last_call - 500, **common),
            trace.Row("usage", "call", {"calls": 1, **run}, ts=last_call - 400, **common),
            trace.Row("usage", "turn", {"cached_read": start, **run}, ts=last_call - 399, **common)]
    rows += [trace.Row("usage", "call", {"calls": 1, **run}, ts=last_call - (calls - 2 - n), **common)
             for n in range(calls - 1)]
    rows.append(trace.Row("usage", "turn", {"new_input": 10, "cached_read": context * (calls - 1) - 10, **run},
                          ts=last_call + 1, **common))
    assert trace.write(state, rows)


def cold(state: Path) -> None:
    """Counts that start a session again once the cache has gone cold: the context well above the start."""
    seed_counts(state, calls=3, context=20_000 + handover.COLD_ABOVE, start=20_000,
                last_call=time.time() - handover.CACHE_LIFE_SECONDS - 60)


def entries(state: Path) -> list[dict[str, Any]]:
    with sqlite3.connect(record.db_path(state)) as conn:
        conn.row_factory = sqlite3.Row
        got = conn.execute("SELECT e.*, s.conversation AS conv FROM entries e "
                           "LEFT JOIN sessions s ON s.session_id = e.session_id ORDER BY e.id").fetchall()
    return [dict(row) for row in got]


def conversation(state: Path, session: str) -> str | None:
    with sqlite3.connect(record.db_path(state)) as conn:
        got = conn.execute("SELECT conversation FROM sessions WHERE session_id = ?", (session,)).fetchone()
    return got[0] if got else None


def fresh_rows(state: Path) -> list[dict[str, Any]]:
    with sqlite3.connect(trace.db_path(state)) as conn:
        got = conn.execute(f"SELECT session_id, counts_json FROM {trace.TABLE} WHERE kind = 'mechanism' "
                           "AND name = 'fresh_start'").fetchall()
    return [{"session_id": sid, **json.loads(counts)} for sid, counts in got]


def notices(app: ChatApp) -> list[str]:
    return [plain(row).strip().split("  ", 1)[-1] for row in rows(app, NoticeRow)]


def shown(app: ChatApp) -> str:
    """Every row's text in the window, drawn or not."""
    return "\n".join(getattr(w, "text", None) if isinstance(getattr(w, "text", None), str) else plain(w)
                     for w in app.transcript.rows())


def settle_record(state: Path) -> None:
    assert record.writer_for(state).flush(5)
    assert trace.writer_for(state).flush(5)


# --- the handover ----------------------------------------------------------------------------------------------------


def test_the_handover_holds_the_goal_where_things_stand_the_files_the_notes_and_the_lookup_line(
        state: Path, project: Path) -> None:
    conv = seed_record(state, project)
    seed_record(state, project, entries=[record.Entry("owner", "Make it five, not three.", "owner", turn=2, ts=4.0),
                                         record.Entry("reply", "Done: the limit is five now.", "model", turn=2,
                                                      ts=5.0)])
    text = handover.handover_text(state, conv)
    assert text is not None
    assert text.startswith(handover.HEAD) and text.endswith(handover.LOOKUP)
    goal, latest, reply = text.index(GOAL), text.index("Make it five, not three."), text.index("the limit is five")
    files, unsure = text.index("uploader.py"), text.index("did not verify the slow bucket")
    assert goal < latest < reply < files < unsure < text.index(handover.LOOKUP)
    assert DECIDED not in text  # an older reply: on record, not in the handover
    message = handover.Plan("cold", S1, conv, text, handover.Counts(3, 60_000, 20_000, 0.0)).message(ASK)
    assert message == f"{text}\n\n{handover.OWNER_MARK}\n{ASK}"


def test_the_handover_stays_under_its_cap_and_keeps_its_head_and_lookup_line(state: Path, project: Path) -> None:
    long = "word " * 5000
    many = [record.Entry("owner", f"message {n}: {long}", "owner", turn=n, ts=float(n)) for n in range(1, 8)]
    many += [record.Entry("reply", long, "model", turn=7, ts=8.0)]
    many += [record.Entry("unsure", f"not sure {n} {long}", "model", turn=7, ts=8.0) for n in range(6)]
    many += [record.Entry("changed", f"changed {n}", "tool", path=str(project / f"{'deep' * 30}{n}.py"), turn=7,
                          ts=9.0 + n) for n in range(80)]
    conv = seed_record(state, project, entries=many)
    text = handover.handover_text(state, conv)
    assert text is not None and len(text) <= handover.HANDOVER_MOST
    assert text.startswith(handover.HEAD) and text.endswith(handover.LOOKUP)
    assert "message 1:" in text and "message 7:" in text  # the goal and the newest message both stay
    assert "deep" in text and "not sure 5" in text  # no part crowds out the ones after it: each keeps its share


def test_the_handover_holds_its_cap_whatever_a_share_becomes(state: Path, project: Path,
                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    long = "word " * 5000
    conv = seed_record(state, project, entries=[record.Entry("owner", long, "owner", turn=1, ts=1.0),
                                                record.Entry("reply", long, "model", turn=1, ts=2.0)])
    monkeypatch.setattr(handover, "REPLY_MOST", 3 * handover.HANDOVER_MOST)
    text = handover.handover_text(state, conv)
    assert text is not None and len(text) <= handover.HANDOVER_MOST
    assert text.startswith(handover.HEAD) and text.endswith(handover.LOOKUP)


def test_a_conversation_with_nothing_useful_on_record_gives_no_handover(state: Path, project: Path) -> None:
    conv = seed_record(state, project, entries=[record.Entry("looked", "read x", "tool", path="x", ts=1.0)])
    assert handover.handover_text(state, conv) is None


# --- the decision ----------------------------------------------------------------------------------------------------


def _decide(counts: handover.Counts | None = None, **changed: Any) -> str | None:
    given: dict[str, Any] = dict(route="claude", setting=True, record_on=True, in_turn=False, waiting=False,
                                 counts=counts, now=NOW)
    given.update(changed)
    return handover.decide(**given)


def test_the_cold_trigger_needs_an_old_cache_and_a_context_well_above_the_start() -> None:
    start = 20_000
    old = NOW - handover.CACHE_LIFE_SECONDS - 1
    big = start + handover.COLD_ABOVE
    assert _decide(handover.Counts(2, big, start, old)) == "cold"
    assert _decide(handover.Counts(2, big - 1, start, old)) is None  # not far enough above the start
    assert _decide(handover.Counts(2, big, start, NOW - handover.CACHE_LIFE_SECONDS + 1)) is None  # still warm


def test_the_warm_trigger_needs_its_switch_many_calls_and_a_large_context() -> None:
    start, recent = 20_000, NOW - 5
    big = start + handover.WARM_ABOVE
    assert _decide(handover.Counts(handover.WARM_CALLS, big, start, recent), warm=True) == "warm"
    assert _decide(handover.Counts(handover.WARM_CALLS - 1, big, start, recent), warm=True) is None
    assert _decide(handover.Counts(handover.WARM_CALLS, big - 1, start, recent), warm=True) is None
    assert _decide(handover.Counts(handover.WARM_CALLS, big, start, recent), warm=False) is None
    assert _decide(handover.Counts(handover.WARM_CALLS, big, start, recent)) is None  # not asked for: off


@pytest.mark.parametrize("changed", [{"route": "codex"}, {"route": "agy"}, {"route": None}, {"setting": False},
                                     {"record_on": False}, {"in_turn": True}, {"waiting": True}, {"counts": None}])
def test_never_a_fresh_start_on_another_route_with_it_off_inside_a_turn_or_with_anything_waiting(
        changed: dict[str, Any]) -> None:
    counts = handover.Counts(handover.WARM_CALLS, 20_000 + handover.WARM_ABOVE + handover.COLD_ABOVE, 20_000,
                             NOW - 2 * handover.CACHE_LIFE_SECONDS)
    assert _decide(counts) == "cold"  # everything else as it is, it would start again
    assert _decide(**{"counts": counts, **changed}) is None


def test_the_counts_are_taken_since_the_last_start_from_the_rows_abc_keeps() -> None:
    def row(kind: str, name: str, ts: float, **counts: Any) -> trace.Row:
        return trace.Row(kind, name, {"run": counts.pop("run", 1), **counts}, session_id=S1, route="claude", ts=ts)

    rows = [row("session", "start", 1, resumed=0), row("usage", "call", 2, calls=1),
            row("usage", "turn", 3, cached_read=900_000),  # a session before the last start: not counted
            row("session", "start", 10, resumed=0, run=2),
            row("usage", "call", 11, calls=1, run=2), row("usage", "turn", 12, cached_read=15_000, run=2),
            row("session", "start", 20, resumed=1, run=3),  # reopened: the same conversation goes on
            row("usage", "turn", 21, run=3),  # a `/clear`'s turn, no call: passed over
            row("usage", "call", 22, calls=1, run=3), row("usage", "call", 23, calls=1, run=3),
            row("usage", "turn", 24, new_input=10, cached_read=99_990, cache_write=20_000, run=3)]
    assert handover.counts_from_rows(rows) == handover.Counts(calls=3, context=60_000, start=15_000, last_call=23)
    assert handover.counts_from_rows(rows[:1]) is None


# --- the window ------------------------------------------------------------------------------------------------------


def _window(stand_in: StandIn, project: Path, **options: Any) -> tuple[ChatApp, ClaudeOrchestrator]:
    orch = stand_in.orchestrator()
    given = SessionOptions(cwd=str(project), resume=S1, mode="acceptEdits", **options)
    app = ChatApp(orch, given, tick=0.02)
    app.trace = cli.session_trace(orch, "claude", given)
    app.record = cli.session_record(orch, "claude", given)
    assert app.trace is not None and app.record is not None
    return app, orch


async def _fresh_start_in_the_window(state: Path, project: Path, tmp_path: Path) -> dict[str, Any]:
    """A cold conversation's window on the stand-in: `/status`, then the owner's message. What it showed and sent."""
    seed_record(state, project)
    cold(state)
    stand_in = StandIn(tmp_path)
    app, _orch = _window(stand_in, project)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await app.submit("/status")  # a row of this window before the fresh start
        before = app.mode
        await app.submit(ASK)
        await wait_until(pilot, lambda: any("RECALLED" in row.text for row in rows(app, AssistantRow)))
        await wait_until(pilot, lambda: not app.busy and app.turn_id is None)
        seen = {"replies": [row.text for row in rows(app, AssistantRow) if "RECALLED" in row.text],
                "users": [row.text for row in rows(app, UserRow)], "notices": notices(app), "shown": shown(app),
                "before": before, "after": app.mode}
    record.writer_for(state).flush(5)  # each test that reads the record settles it itself
    trace.writer_for(state).flush(5)
    return {**seen, "stand_in": stand_in}


async def test_the_window_clears_and_sends_the_handover_and_the_message_once_keeping_the_rows(
        state: Path, project: Path, tmp_path: Path) -> None:
    seen = await _fresh_start_in_the_window(state, project, tmp_path)
    [clear, sent] = seen["stand_in"].messages()
    assert clear == handover.CLEAR
    assert sent.startswith(handover.HEAD) and sent.endswith(f"\n\n{handover.OWNER_MARK}\n{ASK}")
    assert GOAL in sent and DECIDED in sent
    assert seen["users"] == [ASK]  # the owner's words, as typed
    assert any(S1 in text for text in seen["notices"])  # the /status row from before stays on screen
    said = [text for text in seen["notices"] if "handover" in text]
    assert said == [handover.NOTICE.format(tokens=f"{handover.COLD_ABOVE:,}")]
    assert "conversation_reset" not in seen["shown"] and handover.HEAD not in seen["shown"]


async def test_the_window_clears_and_the_new_session_recalls_the_old_ones_record_at_once(
        state: Path, project: Path, tmp_path: Path) -> None:
    seen = await _fresh_start_in_the_window(state, project, tmp_path)
    # the stand-in ran `abc recall` on receipt, as its first step, and its reply is what that found
    [reply] = seen["replies"]
    assert "retry limit of five" in reply and "no record" not in reply


async def test_the_window_clears_and_puts_the_mode_back(state: Path, project: Path, tmp_path: Path) -> None:
    seen = await _fresh_start_in_the_window(state, project, tmp_path)
    assert seen["before"] and seen["before"] != "default"  # the stand-in's new session comes back in "default"
    assert seen["after"] == seen["before"]  # the mode it had: put back where the new session's differed
    written = seen["stand_in"].written()
    control = [line["request"] for line in written if line.get("type") == "control_request"]
    users = [n for n, line in enumerate(written) if line.get("type") == "user"]
    mode_set = [n for n, line in enumerate(written) if line.get("type") == "control_request"
                and line["request"].get("subtype") == "set_permission_mode"]
    assert mode_set and users[0] < mode_set[0] < users[1]
    assert {"subtype": "set_permission_mode", "mode": seen["before"]} in control


async def test_the_window_clears_and_files_the_new_session_with_the_owners_words_only(
        state: Path, project: Path, tmp_path: Path) -> None:
    await _fresh_start_in_the_window(state, project, tmp_path)
    settle_record(state)
    assert conversation(state, S2) == conversation(state, S1)
    owners = [row for row in entries(state) if row["kind"] == "owner"]
    assert [(row["text"], row["session_id"]) for row in owners] == [(GOAL, S1), (ASK, S2)]  # never the handover
    [mark] = fresh_rows(state)
    assert mark["session_id"] == S2 and mark["context"] == handover.COLD_ABOVE and mark["handover"] > 0


async def test_a_clear_that_gives_no_new_session_sends_the_message_as_typed_with_one_line(
        state: Path, project: Path, tmp_path: Path) -> None:
    seed_record(state, project)
    cold(state)
    stand_in = StandIn(tmp_path, clear_to=None)
    app, _orch = _window(stand_in, project)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await app.submit(ASK)
        await wait_until(pilot, lambda: len(stand_in.messages()) == 2 and not app.busy and app.turn_id is None)
        settle_record(state)
        assert stand_in.messages() == [handover.CLEAR, ASK]  # the message once, as typed, in the same session
        said = [text for text in notices(app) if "abc could not start" in text]
        assert said == [handover.NO_CLEAR.format(why="Claude Code started no new session")]
    assert [row["text"] for row in entries(state) if row["kind"] == "owner"] == [GOAL, ASK]
    assert fresh_rows(state) == []


class _Refusing(ScriptedOrchestrator):
    async def send(self, text: str, attachments: Any = ()) -> None:
        if text == handover.CLEAR:
            self.calls.append(type(self.calls[0])("send", (text, ())))
            raise OrchestratorError("Claude Code refused it")
        await super().send(text, attachments)


def _ready(session: str, project: Path, mode: str = "default") -> SessionReady:
    return SessionReady(session_id=session, model="claude-haiku-5-5", effort="low", mode=mode, cwd=str(project),
                        capabilities=Capabilities(), orchestrator="claude")


def _scripted_window(orch: ScriptedOrchestrator, project: Path, state: Path) -> ChatApp:
    given = SessionOptions(cwd=str(project), resume=S1)
    app = ChatApp(orch, given, tick=0.02)
    app.trace = trace.SessionTrace.open(state, route="claude", options=given)
    app.record = record.SessionRecord.open(state, route="claude", options=given)
    return app


def _turn(name: str, text: str) -> list[Any]:
    return [TurnStarted(name), Activity(StreamEvent("message", text=text)), TurnEnded(name)]


async def test_a_refused_clear_sends_the_message_as_typed_with_one_line(state: Path, project: Path) -> None:
    seed_record(state, project)
    cold(state)
    orch = _Refusing(_ready(S1, project), [_turn("t1", "done")])
    app = _scripted_window(orch, project, state)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await app.submit(ASK)
        await wait_until(pilot, lambda: len(orch.called("send")) == 2 and not app.busy)
        assert [call.args[0] for call in orch.called("send")] == [handover.CLEAR, ASK]
        said = [text for text in notices(app) if "abc could not start" in text]
        assert said == [handover.NO_CLEAR.format(why="Claude Code refused it")]


async def test_a_message_typed_during_the_clear_goes_after_the_handover(state: Path, project: Path) -> None:
    seed_record(state, project)
    cold(state)
    clear = [TurnStarted("c"), Activity(StreamEvent("notice", text="unrecognised claude event 'conversation_reset'")),
             _ready(S2, project), TurnEnded("c")]
    orch = ScriptedOrchestrator(_ready(S1, project), [clear, _turn("t1", "first"), _turn("t2", "second")],
                                delay=0.1)
    app = _scripted_window(orch, project, state)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        asyncio.get_running_loop().create_task(app.submit(ASK))
        await wait_until(pilot, lambda: len(orch.called("send")) == 1)
        await app.submit("typed during the clear")  # queued: the window is busy
        await wait_until(pilot, lambda: len(orch.called("send")) == 3 and not app.busy and not app.queue)
        sent = [call.args[0] for call in orch.called("send")]
        assert sent[0] == handover.CLEAR and sent[1].endswith(ASK) and sent[1].startswith(handover.HEAD)
        assert sent[2] == "typed during the clear"
        assert "conversation_reset" not in shown(app)
        assert [row.text for row in rows(app, UserRow)] == [ASK, "typed during the clear"]


async def test_a_clear_that_takes_too_long_holds_the_handover_and_sends_it_once_after_it(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seed_record(state, project)
    cold(state)
    monkeypatch.setattr(handover, "CLEAR_WAIT_SECONDS", 0.2)
    clear = [TurnStarted("c"), _ready(S2, project), TurnEnded("c")]  # each step 0.3 seconds apart: past the wait
    orch = ScriptedOrchestrator(_ready(S1, project), [clear, _turn("t1", "done")], delay=0.3)
    app = _scripted_window(orch, project, state)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await app.submit(ASK)
        await wait_until(pilot, lambda: any("done" in row.text for row in rows(app, AssistantRow)))
        await wait_until(pilot, lambda: not app.busy and app.turn_id is None and not app.queue)
        # past the wait the message is held, not sent; once the clear's turn has ended and the new session is
        # known, the handover and the message go once
        sent = [call.args[0] for call in orch.called("send")]
        assert len(sent) == 2 and sent[0] == handover.CLEAR
        assert sent[1].startswith(handover.HEAD) and sent[1].endswith(ASK)
        assert sum(1 for row in rows(app, AssistantRow) if "done" in row.text) == 1
        assert [row.text for row in rows(app, UserRow)] == [ASK]
        late = [text for text in notices(app) if text == handover.CLEAR_LATE.format(seconds=0)]
        assert len(late) == 1
    settle_record(state)
    assert [row["text"] for row in entries(state) if row["kind"] == "owner"] == [GOAL, ASK]
    assert len(fresh_rows(state)) == 1


async def test_a_window_that_cannot_file_the_new_session_says_so_in_its_line(state: Path, project: Path) -> None:
    seed_record(state, project)
    cold(state)
    clear = [TurnStarted("c"), _ready(S2, project), TurnEnded("c")]
    orch = ScriptedOrchestrator(_ready(S1, project), [clear, _turn("t1", "done")])
    app = _scripted_window(orch, project, state)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        holder = sqlite3.connect(record.db_path(state), isolation_level=None)
        holder.execute("BEGIN IMMEDIATE")  # another writer holds the record: it can be read, not written
        try:
            await app.submit(ASK)
            await wait_until(pilot, lambda: len(orch.called("send")) == 2, timeout=30)
        finally:
            holder.execute("ROLLBACK")
            holder.close()
        await wait_until(pilot, lambda: not app.busy and app.turn_id is None)
        sent = [call.args[0] for call in orch.called("send")]
        assert sent[0] == handover.CLEAR and sent[1].startswith(handover.HEAD) and sent[1].endswith(ASK)
        said = [text for text in notices(app) if "handover" in text]
        assert len(said) == 1 and said[0].endswith(handover.NOT_FILED)


@pytest.mark.parametrize("waiting", ["background task", "slash command"])
async def test_the_window_never_starts_again_while_a_task_runs_or_for_a_slash_command(
        state: Path, project: Path, waiting: str) -> None:
    from test_chat_app import COMMANDS

    seed_record(state, project)
    cold(state)
    ready = SessionReady(session_id=S1, model="claude-haiku-5-5", effort="low", mode="default", cwd=str(project),
                         capabilities=Capabilities(slash_passthrough=True), orchestrator="claude",
                         slash_commands=COMMANDS)
    orch = ScriptedOrchestrator(ready, [_turn("t1", "done"), _turn("t2", "again")])
    app = _scripted_window(orch, project, state)
    text = "/review" if waiting == "slash command" else ASK
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        if waiting == "background task":
            orch.push(TaskUpdated("j1", "started", kind="bridge", label="Review the diff", backend="codex"))
            await wait_until(pilot, lambda: "j1" in app.tasks)
        await app.submit(text)
        await wait_until(pilot, lambda: orch.called("send") and not app.busy and app.turn_id is None)
        assert [call.args[0] for call in orch.called("send")] == [text]
        assert not [line for line in notices(app) if "handover" in line]


# --- print mode ------------------------------------------------------------------------------------------------------


def _print(monkeypatch: pytest.MonkeyPatch, stand_in: StandIn, *argv: str) -> int:
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (stand_in.orchestrator(), None))
    return cli.main(list(argv))


def test_print_mode_starts_a_new_session_in_the_same_conversation_and_reports_its_id(
        state: Path, project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    conv = seed_record(state, project)
    seed_counts(state, calls=handover.WARM_CALLS, context=20_000 + handover.WARM_ABOVE, start=20_000,
                last_call=time.time() - 30)
    stand_in = StandIn(tmp_path)
    assert _print(monkeypatch, stand_in, "--fresh-start", "warm", "-p", "-r", S1, ASK) == 0
    out, err = capsys.readouterr()
    settle_record(state)
    [argv] = stand_in.starts()
    assert "--resume" not in argv and argv[argv.index("--session-id") + 1] == S2  # not reopened: a new session
    [sent] = stand_in.messages()
    assert sent.startswith(handover.HEAD) and sent.endswith(f"\n\n{handover.OWNER_MARK}\n{ASK}")
    assert "retry limit of five" in out  # its first step found the old session's record
    lines = err.splitlines()
    assert any(S2 in line and "handover" in line and S1 in line for line in lines)
    assert any(line == cli.reopen_line("claude", S2) for line in lines)
    assert conversation(state, S2) == conv
    owners = [(row["text"], row["session_id"]) for row in entries(state) if row["kind"] == "owner"]
    assert owners == [(GOAL, S1), (ASK, S2)]
    [mark] = fresh_rows(state)
    assert mark["session_id"] == S2 and mark["context"] == handover.WARM_ABOVE


def test_print_mode_with_a_record_it_cannot_file_the_new_session_in_goes_on_in_the_old_one(
        state: Path, project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    seed_record(state, project)
    cold(state)
    stand_in = StandIn(tmp_path)
    holder = sqlite3.connect(record.db_path(state), isolation_level=None)
    holder.execute("BEGIN IMMEDIATE")  # another writer holds the record: it can be read, not written
    try:
        code = _print(monkeypatch, stand_in, "-p", "-r", S1, ASK)
    finally:
        holder.execute("ROLLBACK")
        holder.close()
    out, err = capsys.readouterr()
    assert code == 0
    first, second = stand_in.starts()
    assert "--session-id" in first and second[second.index("--resume") + 1] == S1
    assert stand_in.messages() == [ASK]  # nothing went to the new session; the message once, as typed
    assert handover.PRINT_NOT_FILED in err
    assert "RECALLED" in out and err.count("To reopen") == 1 and S1 in err.splitlines()[-1]


def test_a_codex_session_never_gets_a_fresh_start(state: Path, project: Path,
                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    seed_record(state, project, route="codex")
    seed_counts(state, calls=handover.WARM_CALLS, context=20_000 + handover.WARM_ABOVE + handover.COLD_ABOVE,
                start=20_000, last_call=time.time() - 2 * handover.CACHE_LIFE_SECONDS, route="codex")
    ready = SessionReady(session_id=S1, model="gpt-6-luna", effort="low", mode="default", cwd=str(project),
                         capabilities=Capabilities(), orchestrator="codex")
    orch = ScriptedOrchestrator(ready, [_turn("t1", "done")])
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (orch, None))
    assert cli.main(["--orchestrator", "codex", "-p", "-r", S1, ASK]) == 0
    [start] = orch.called("start")
    assert start.args[0].resume == S1
    assert [call.args[0] for call in orch.called("send")] == [ASK]


# --- the setting and the flag ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(("saved", "argv", "fresh"), [
    (None, [], True),
    ({"fresh_start": "off"}, [], False),
    ({"fresh_start": "off"}, ["--fresh-start", "on"], True),
    (None, ["--fresh-start", "off"], False),
    ({"record": "off"}, ["--fresh-start", "on"], False),  # no record, no fresh start, whatever the setting says
    (None, ["--tracing", "off"], False),  # no counts, no fresh start
])
def test_the_setting_and_the_flag_turn_it_on_and_off(state: Path, project: Path, monkeypatch: pytest.MonkeyPatch,
                                                     saved: dict[str, str] | None, argv: list[str],
                                                     fresh: bool) -> None:
    seed_record(state, project)
    cold(state)
    if saved is not None:
        (state / "chat").mkdir(parents=True, exist_ok=True)
        (state / "chat" / "config.json").write_text(json.dumps(saved), encoding="utf-8")
    orch = ScriptedOrchestrator(_ready(S1, project), [_turn("t1", "done")])
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (orch, None))
    assert cli.main([*argv, "-p", "-r", S1, ASK]) == 0
    [start] = orch.called("start")
    [sent] = [call.args[0] for call in orch.called("send")]
    assert (start.args[0].resume is None) == fresh
    assert sent.startswith(handover.HEAD) == fresh and sent.endswith(ASK)


def warm_counts(state: Path) -> None:
    """Counts of a long conversation with no gap: many calls, the context far above the start, the cache warm."""
    seed_counts(state, calls=handover.WARM_CALLS + 5, context=20_000 + 2 * handover.WARM_ABOVE, start=20_000,
                last_call=time.time() - 30)


@pytest.mark.parametrize(("saved", "argv", "fresh"), [
    (None, [], False),  # abc's default: a long conversation with no gap is left as it is
    ({"fresh_start": "on"}, [], False),
    ({"fresh_start": "warm"}, [], True),
    (None, ["--fresh-start", "warm"], True),
    ({"fresh_start": "warm"}, ["--fresh-start", "on"], False),
    ({"fresh_start": "warm"}, ["--fresh-start", "off"], False),
])
def test_a_long_conversation_with_no_gap_starts_again_only_when_the_setting_says_warm(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch, saved: dict[str, str] | None, argv: list[str],
        fresh: bool) -> None:
    seed_record(state, project)
    warm_counts(state)
    if saved is not None:
        (state / "chat").mkdir(parents=True, exist_ok=True)
        (state / "chat" / "config.json").write_text(json.dumps(saved), encoding="utf-8")
    orch = ScriptedOrchestrator(_ready(S1, project), [_turn("t1", "done")])
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (orch, None))
    assert cli.main([*argv, "-p", "-r", S1, ASK]) == 0
    [start] = orch.called("start")
    [sent] = [call.args[0] for call in orch.called("send")]
    assert (start.args[0].resume is None) == fresh
    assert sent.startswith(handover.HEAD) == fresh and sent.endswith(ASK)


@pytest.mark.parametrize("warm", [False, True])
async def test_the_window_leaves_a_long_conversation_with_no_gap_alone_unless_told_warm(
        state: Path, project: Path, tmp_path: Path, warm: bool) -> None:
    seed_record(state, project)
    warm_counts(state)
    stand_in = StandIn(tmp_path)
    app, _orch = _window(stand_in, project, fresh_start_warm=warm)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await app.submit(ASK)
        await wait_until(pilot, lambda: any("RECALLED" in row.text for row in rows(app, AssistantRow)))
        await wait_until(pilot, lambda: not app.busy and app.turn_id is None)
        said = [text for text in notices(app) if "handover" in text]
    record.writer_for(state).flush(5)
    trace.writer_for(state).flush(5)
    sent = stand_in.messages()
    if warm:
        assert sent[0] == handover.CLEAR and sent[1].startswith(handover.HEAD) and len(said) == 1
    else:
        assert sent == [ASK] and said == []


def test_doctor_says_whether_the_fresh_start_can_happen(state: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from agent_bridge.chat import doctor

    def line() -> str:
        doctor.run([])
        return next(text for text in capsys.readouterr().out.splitlines() if text.startswith("Fresh start"))

    assert line() == handover.doctor_line(setting=True, record_on=True, tracing_on=True)
    (state / "chat").mkdir(parents=True)
    (state / "chat" / "config.json").write_text('{"tracing": "off"}', encoding="utf-8")
    assert line() == handover.doctor_line(setting=True, record_on=True, tracing_on=False)
    (state / "chat" / "config.json").write_text('{"fresh_start": "off"}', encoding="utf-8")
    assert "`--fresh-start on`" in line()


def test_print_mode_continue_takes_the_folders_newest_claude_session(state: Path, project: Path, tmp_path: Path,
                                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_bridge.chat import claude_sessions

    conv = seed_record(state, project)
    cold(state)
    config = tmp_path / "claude-config"
    folder = config / "projects" / claude_sessions.slug(str(project))
    folder.mkdir(parents=True)
    line = {"type": "user", "cwd": str(project), "sessionId": S1, "entrypoint": "sdk-cli",
            "message": {"role": "user", "content": GOAL}}
    (folder / f"{S1}.jsonl").write_text(json.dumps(line) + "\n", encoding="utf-8")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    orch = ScriptedOrchestrator(_ready(S2, project), [_turn("t1", "done")])
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (orch, None))
    assert cli.main(["-p", "-c", ASK]) == 0
    [start] = orch.called("start")
    assert start.args[0].resume is None and not start.args[0].continue_last  # a new session, not Claude's own pick
    [sent] = [call.args[0] for call in orch.called("send")]
    assert sent.startswith(handover.HEAD) and sent.endswith(ASK)
    settle_record(state)
    assert conversation(state, S2) == conv

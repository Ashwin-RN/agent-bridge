"""Claude Code's session started again before a message (`handing.fresh_start`, `handover.py`) and a conversation
carried on to another agent (`handing.carried`), in the conversation behind abc's window (`session.py`). Against
`ScriptedOrchestrator`, with abc's real trace and work record in a temp state folder. These carry over what the old
window's fresh start, step 4, audit and carry-on tests checked of this side."""

import asyncio
import dataclasses
import json
import sqlite3
import threading
import time

import pytest

from agent_bridge.chat import cli, handover, record, trace
from agent_bridge.chat.contract import (
    Activity, CallFailed, Capabilities, Notice, OrchestratorError, SessionEnded, SessionInfo, SessionOptions,
    SessionReady, TaskUpdated, TurnEnded, TurnStarted, UserMessage)
from agent_bridge.chat.history import History
from agent_bridge.chat.scripted import NEW, ScriptedOrchestrator
from agent_bridge.chat.session import Agent, Session
from agent_bridge.chat.settings import Settings
from agent_bridge.stream_events import StreamEvent
from test_session import Window, until_true

S1 = "11111111-1111-4111-8111-111111111111"
S2 = "22222222-2222-4222-8222-222222222222"
S3 = "33333333-3333-4333-8333-333333333333"
GOAL = "Make the uploader retry slow buckets without giving up too soon."
DECIDED = "We settled on a retry limit of five for the uploader: three was too few for the slow bucket."
ASK = "Now add a test for the retry limit."


# --- the record, as abc writes it (helpers of the old window's tests, written again here) ---


@pytest.fixture
def state(tmp_path, monkeypatch):
    state = tmp_path / "state"
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(state))
    for name in ("AGY", "CODEX", "CLAUDE"):  # no real CLI is ever reached
        monkeypatch.setenv(f"AGENT_BRIDGE_{name}_BIN", str(tmp_path / f"no-such-{name.lower()}.exe"))
    assert cli.main(["migrate", "--apply"]) == 0
    assert record.recording(state) and trace.recording(state)
    return state


@pytest.fixture
def project(tmp_path, monkeypatch):
    folder = tmp_path / "project"
    folder.mkdir()
    (folder / "uploader.py").write_text("RETRIES = 5\n", encoding="utf-8")
    monkeypatch.chdir(folder)
    return folder


def seed_record(state, project, session=S1, *, entries=None, route="claude"):
    """An earlier session's record, written as abc writes it; its conversation's id."""
    if entries is None:
        entries = [record.Entry("owner", GOAL, "owner", turn=1, ts=1.0),
                   record.Entry("changed", f"changed {project / 'uploader.py'}", "tool",
                                path=str(project / "uploader.py"), turn=1, ts=2.0),
                   record.Entry("reply", DECIDED, "model", turn=1, ts=3.0),
                   record.Entry("unsure", "I did not verify the slow bucket's timeout.", "model", turn=1, ts=3.0)]
    conn = record.open_rw(state)
    try:
        record.write_batch(conn, record.Batch(session, route, "claude-haiku-5-5", str(project), entries))
        return record._conversation_of(conn, session)
    finally:
        conn.close()


def seed_counts(state, session=S1, *, calls, context, start, last_call, route="claude"):
    common, run = {"session_id": session, "route": route}, {"run": 7}
    rows = [trace.Row("session", "start", {"resumed": 0, **run}, ts=last_call - 500, **common),
            trace.Row("usage", "call", {"calls": 1, **run}, ts=last_call - 400, **common),
            trace.Row("usage", "turn", {"cached_read": start, **run}, ts=last_call - 399, **common)]
    rows += [trace.Row("usage", "call", {"calls": 1, **run}, ts=last_call - (calls - 2 - n), **common)
             for n in range(calls - 1)]
    rows.append(trace.Row("usage", "turn", {"new_input": 10, "cached_read": context * (calls - 1) - 10, **run},
                          ts=last_call + 1, **common))
    assert trace.write(state, rows)


def cold(state):
    """Counts that start a session again once the cache has gone cold: the context well above the start."""
    seed_counts(state, calls=3, context=20_000 + handover.COLD_ABOVE, start=20_000,
                last_call=time.time() - handover.CACHE_LIFE_SECONDS - 60)


def warm_counts(state):
    """A long conversation with no gap: many calls, the context far above the start, the cache warm."""
    seed_counts(state, calls=handover.WARM_CALLS + 5, context=20_000 + 2 * handover.WARM_ABOVE, start=20_000,
                last_call=time.time() - 30)


def entries(state):
    with sqlite3.connect(record.db_path(state)) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(row) for row in conn.execute("SELECT * FROM entries ORDER BY id").fetchall()]


def owners(state):
    return [(row["text"], row["session_id"]) for row in entries(state) if row["kind"] == "owner"]


def conversation(state, session):
    with sqlite3.connect(record.db_path(state)) as conn:
        got = conn.execute("SELECT conversation FROM sessions WHERE session_id = ?", (session,)).fetchone()
    return got[0] if got else None


def fresh_rows(state):
    with sqlite3.connect(trace.db_path(state)) as conn:
        got = conn.execute(f"SELECT session_id, counts_json FROM {trace.TABLE} WHERE kind = 'mechanism' "
                           "AND name = 'fresh_start'").fetchall()
    return [{"session_id": sid, **json.loads(counts)} for sid, counts in got]


def settle(state):
    assert record.writer_for(state).flush(5)
    assert trace.writer_for(state).flush(5)


def claude_ready(session, project, mode="default", **caps):
    return SessionReady(session_id=session, model="claude-haiku-5-5", effort="low", mode=mode, cwd=str(project),
                        capabilities=Capabilities(**caps), orchestrator="claude")


def said(text, name):
    return [TurnStarted(name), Activity(StreamEvent("message", text=text)), TurnEnded(name)]


def clear_turn(project, **changed):
    return [TurnStarted("c"), dataclasses.replace(claude_ready(S2, project), **changed), TurnEnded("c")]


class Recorded:
    """The command line's side for one agent, with abc's trace and work record as `cli.py` opens them."""

    def __init__(self, state, project, orchestrator, **given):
        self.state, self.cwd, self.names, self.chosen = state, str(project), ("claude", "codex"), True
        self.orchestrator, self.given = orchestrator, given

    def open(self, agent, **asked):
        options = SessionOptions(cwd=self.cwd, resume=S1, **self.given)
        return Agent(agent, self.orchestrator, options,
                     trace=trace.SessionTrace.open(self.state, route=agent, options=options),
                     record=record.SessionRecord.open(self.state, route=agent, options=options))

    def next_best(self, failed):
        return None


async def opened(tmp_path, starter, agent="claude", **asked):
    one = Session(starter, agent, Settings(path=None), History(tmp_path / "h.jsonl"), tmp_path / "state", **asked)
    window = Window(one)
    await one.start()
    await window.until(SessionReady)
    return one, window


def sends(orchestrator):
    return [call.args[0] for call in orchestrator.calls if call.name == "send"]


def notices(window):
    return [event.text for event in window.of(Notice)]


async def idle(one, orchestrator, count, seconds=8.0):
    await until_true(lambda: len(sends(orchestrator)) >= count and not one.busy and one.turn is None
                     and not one.queue, seconds=seconds)


class Refusing(ScriptedOrchestrator):
    async def send(self, text, attachments=()):
        if text == handover.CLEAR:
            self.calls.append(type(self.calls[0])("send", (text, ())))
            raise OrchestratorError("Claude Code refused it")
        await super().send(text, attachments)


# --- the fresh start ---


async def test_a_cold_conversation_is_started_again_with_the_handover_the_mode_back_and_filed(
        state, project, tmp_path):
    seed_record(state, project)
    cold(state)
    agent = ScriptedOrchestrator(claude_ready(S1, project, mode="acceptEdits"),
                                 [clear_turn(project), said("RECALLED", "t1")])
    one, window = await opened(tmp_path, Recorded(state, project, agent))
    await one.submit(ASK)
    await idle(one, agent, 2)
    clear, message = sends(agent)
    assert clear == handover.CLEAR
    assert message.startswith(handover.HEAD) and message.endswith(f"\n\n{handover.OWNER_MARK}\n{ASK}")
    assert GOAL in message and DECIDED in message
    assert window.of(UserMessage) == [UserMessage(ASK)]  # the owner's words, as typed
    assert [t for t in notices(window) if "handover" in t] == [handover.NOTICE.format(tokens=f"{handover.COLD_ABOVE:,}")]
    assert TurnStarted("c") not in window.told  # the clear's turn is never shown
    names = [call.name for call in agent.calls]
    assert ("set_mode", ("acceptEdits",)) in [(c.name, c.args) for c in agent.calls]
    assert names.index("send") < names.index("set_mode") < len(names) - 1 - names[::-1].index("send")
    await one.close()
    settle(state)
    assert conversation(state, S2) == conversation(state, S1)
    assert owners(state) == [(GOAL, S1), (ASK, S2)]  # never the handover
    [mark] = fresh_rows(state)
    assert mark["session_id"] == S2 and mark["context"] == handover.COLD_ABOVE and mark["handover"] > 0


@pytest.mark.parametrize("refused", [False, True])
async def test_a_clear_refused_or_that_gives_no_new_session_sends_the_message_as_typed_with_one_line(
        state, project, tmp_path, refused):
    seed_record(state, project)
    cold(state)
    if refused:
        agent = Refusing(claude_ready(S1, project), [said("done", "t1")])
        why = "Claude Code refused it"
    else:
        agent = ScriptedOrchestrator(claude_ready(S1, project), [[TurnStarted("c"), TurnEnded("c")], said("done", "t1")])
        why = "Claude Code started no new session"
    one, window = await opened(tmp_path, Recorded(state, project, agent))
    await one.submit(ASK)
    await idle(one, agent, 2)
    assert sends(agent) == [handover.CLEAR, ASK]
    assert [t for t in notices(window) if "abc could not start" in t] == [handover.NO_CLEAR.format(why=why)]
    await one.close()
    settle(state)
    assert [text for text, _ in owners(state)] == [GOAL, ASK] and fresh_rows(state) == []


async def test_a_message_typed_during_the_clear_goes_after_the_handover(state, project, tmp_path):
    seed_record(state, project)
    cold(state)
    reset = Activity(StreamEvent("notice", text="unrecognised claude event 'conversation_reset'"))
    clear = [TurnStarted("c"), reset, claude_ready(S2, project), TurnEnded("c")]
    agent = ScriptedOrchestrator(claude_ready(S1, project), [clear, said("first", "t1"), said("second", "t2")],
                                 delay=0.1)
    one, window = await opened(tmp_path, Recorded(state, project, agent))
    going = asyncio.create_task(one.submit(ASK))
    await until_true(lambda: len(sends(agent)) == 1)
    await one.submit("typed during the clear")
    await going
    await idle(one, agent, 3)
    sent = sends(agent)
    assert sent[0] == handover.CLEAR and sent[1].startswith(handover.HEAD) and sent[1].endswith(ASK)
    assert sent[2:] == ["typed during the clear"]
    assert window.of(UserMessage) == [UserMessage(ASK), UserMessage("typed during the clear")]
    assert reset not in window.told
    await one.close()


async def test_a_clear_that_takes_too_long_holds_the_message_and_sends_it_once_after_it(
        state, project, tmp_path, monkeypatch):
    seed_record(state, project)
    cold(state)
    monkeypatch.setattr(handover, "CLEAR_WAIT_SECONDS", 0.2)
    agent = ScriptedOrchestrator(claude_ready(S1, project), [clear_turn(project), said("done", "t1")], delay=0.3)
    one, window = await opened(tmp_path, Recorded(state, project, agent))
    await one.submit(ASK)
    await idle(one, agent, 2)
    sent = sends(agent)
    assert len(sent) == 2 and sent[0] == handover.CLEAR and sent[1].startswith(handover.HEAD) and sent[1].endswith(ASK)
    assert notices(window).count(handover.CLEAR_LATE.format(seconds=0)) == 1
    assert window.of(UserMessage) == [UserMessage(ASK)]
    await one.close()
    settle(state)
    assert [text for text, _ in owners(state)] == [GOAL, ASK] and len(fresh_rows(state)) == 1


async def test_a_session_that_ends_while_the_message_is_held_for_a_late_clear_gets_no_handover(
        state, project, tmp_path, monkeypatch):
    seed_record(state, project)
    cold(state)
    monkeypatch.setattr(handover, "CLEAR_WAIT_SECONDS", 0.2)
    clear = [TurnStarted("c"), claude_ready(S2, project), SessionEnded("crashed", exit_code=3, error="the agent died")]
    agent = ScriptedOrchestrator(claude_ready(S1, project), [clear], delay=0.3)
    one, window = await opened(tmp_path, Recorded(state, project, agent))
    try:
        await one.submit(ASK)
    except OrchestratorError:
        pass  # the session is gone: the send says so
    await window.until(SessionEnded)
    await until_true(lambda: one.fresh is None and not one.busy)
    sent = sends(agent)
    assert sent[0] == handover.CLEAR and not any(text.startswith(handover.HEAD) for text in sent)
    assert not [t for t in notices(window) if "handover" in t and "set aside" in t]
    assert not [t for t in notices(window) if t.startswith(handover.NO_CLEAR.split("{")[0])]
    await one.close()
    settle(state)
    assert fresh_rows(state) == []


async def test_a_session_that_cannot_be_filed_says_so_in_the_line_and_a_message_meanwhile_waits_behind(
        state, project, tmp_path):
    seed_record(state, project)
    cold(state)
    agent = ScriptedOrchestrator(claude_ready(S1, project), [clear_turn(project), said("first", "t1"),
                                                             said("second", "t2")], delay=0.05)
    one, window = await opened(tmp_path, Recorded(state, project, agent))
    holder = sqlite3.connect(record.db_path(state), isolation_level=None)
    holder.execute("BEGIN IMMEDIATE")  # another writer holds the record: it can be read, not written
    try:
        going = asyncio.create_task(one.submit(ASK))
        await until_true(lambda: one.fresh is not None and one.fresh.ended.is_set(), seconds=10)
        await one.submit("typed meanwhile")
        await asyncio.wait_for(going, 30)
    finally:
        holder.execute("ROLLBACK")
        holder.close()
    await idle(one, agent, 3, seconds=15)
    sent = sends(agent)
    assert sent[0] == handover.CLEAR and sent[1].startswith(handover.HEAD) and sent[1].endswith(ASK)
    assert sent[2:] == ["typed meanwhile"]
    lines = [t for t in notices(window) if "handover" in t]
    assert len(lines) == 1 and lines[0].endswith(handover.NOT_FILED)
    await one.close()


@pytest.mark.parametrize("waiting", ["background task", "slash command"])
async def test_never_a_fresh_start_while_a_task_runs_or_for_a_slash_command(state, project, tmp_path, waiting):
    from test_session_sessions import COMMANDS

    seed_record(state, project)
    cold(state)
    ready = dataclasses.replace(claude_ready(S1, project, slash_passthrough=True, background_tasks=True),
                                slash_commands=COMMANDS)
    agent = ScriptedOrchestrator(ready, [said("done", "t1"), said("again", "t2")])
    one, window = await opened(tmp_path, Recorded(state, project, agent))
    text = "/review" if waiting == "slash command" else ASK
    if waiting == "background task":
        agent.push(TaskUpdated("j1", "started", kind="bridge", label="Review the diff", backend="codex"))
        await window.until(TaskUpdated)
    await one.submit(text)
    await idle(one, agent, 1)
    assert sends(agent) == [text] and not [t for t in notices(window) if "handover" in t]
    await one.close()


@pytest.mark.parametrize("warm", [False, True])
async def test_a_long_conversation_with_no_gap_is_left_alone_unless_told_warm(state, project, tmp_path, warm):
    seed_record(state, project)
    warm_counts(state)
    agent = ScriptedOrchestrator(claude_ready(S1, project), [clear_turn(project), said("done", "t1")])
    one, window = await opened(tmp_path, Recorded(state, project, agent, fresh_start_warm=warm))
    await one.submit(ASK)
    await idle(one, agent, 2 if warm else 1)
    sent, lines = sends(agent), [t for t in notices(window) if "handover" in t]
    if warm:
        assert sent[0] == handover.CLEAR and sent[1].startswith(handover.HEAD) and len(lines) == 1
    else:
        assert sent == [ASK] and lines == []
    await one.close()


async def test_a_queued_message_that_starts_the_session_again_goes_with_its_handover(
        state, project, tmp_path, monkeypatch):
    seed_record(state, project)
    monkeypatch.setattr(handover, "CLEAR_WAIT_SECONDS", 2.0)
    agent = ScriptedOrchestrator(claude_ready(S1, project), [said("zero", "t0"), clear_turn(project),
                                                             said("first", "t1")], delay=0.2)
    one, window = await opened(tmp_path, Recorded(state, project, agent))
    await one.submit("first message")  # nothing on record above the start yet: sent as typed
    await window.until(TurnStarted)
    cold(state)  # the turn running takes the conversation past the line
    await one.submit(ASK)
    assert one.queue == [ASK]
    await idle(one, agent, 3, seconds=15)
    sent = sends(agent)
    assert sent[:2] == ["first message", handover.CLEAR]
    assert sent[2].startswith(handover.HEAD) and sent[2].endswith(ASK)
    assert handover.CLEAR_LATE.format(seconds=2) not in notices(window)
    await one.close()


async def test_a_queued_fresh_starts_handover_has_the_turn_that_just_ended(state, project, tmp_path, monkeypatch):
    seed_record(state, project)
    last = "The retry limit is now seven, set in uploader.py."
    write, read, flush = record.Writer._do, handover.handover_text, record.Writer.flush
    go = threading.Event()

    def slow(self, job, value):
        if job == "batch" and any(entry.text == last for entry in value.entries):
            go.wait(10)  # the record's writer is slow to take the turn that has just ended
        write(self, job, value)

    def reading(*args, **kwargs):
        try:
            return read(*args, **kwargs)
        finally:
            go.set()

    def waited(self, *args):
        go.set()
        return flush(self, *args)

    monkeypatch.setattr(record.Writer, "_do", slow)
    monkeypatch.setattr(record.Writer, "flush", waited)
    monkeypatch.setattr(handover, "handover_text", reading)
    agent = ScriptedOrchestrator(claude_ready(S1, project), [said(last, "t0"), clear_turn(project),
                                                             said("first", "t1")], delay=0.2)
    one, window = await opened(tmp_path, Recorded(state, project, agent))
    await one.submit("first message")
    await window.until(TurnStarted)
    cold(state)
    await one.submit(ASK)  # queued behind the running turn: it starts the session again
    await idle(one, agent, 3, seconds=15)
    sent = sends(agent)
    assert sent[1] == handover.CLEAR and sent[2].startswith(handover.HEAD) and last in sent[2]
    await one.close()


async def test_a_refused_effort_after_a_fresh_start_still_puts_the_mode_back(state, project, tmp_path):
    class NoEffort(ScriptedOrchestrator):
        async def set_effort(self, effort):
            self.calls.append(type(self.calls[0])("set_effort", (effort,)))
            raise OrchestratorError("no effort now")

    seed_record(state, project)
    cold(state)
    agent = NoEffort(claude_ready(S1, project, mode="acceptEdits"), [clear_turn(project, effort="high"),
                                                                    said("done", "t1")])
    one, window = await opened(tmp_path, Recorded(state, project, agent))
    await one.submit(ASK)
    await idle(one, agent, 2)
    assert [c.args for c in agent.calls if c.name == "set_effort"] == [("low",)]
    assert [c.args for c in agent.calls if c.name == "set_mode"] == [("acceptEdits",)]
    assert CallFailed("set_effort", "no effort now") in window.told
    await one.close()


async def test_a_session_picked_before_the_start_is_counted_as_reopened(state, project, tmp_path):
    from test_session_start import saving

    seed_record(state, project)
    cold(state)
    agent = saving(claude_ready(S1, project, sessions=True), [SessionInfo(S1, preview="the uploader", used_at=1.0)])

    class Fresh(Recorded):
        def open(self, name, **asked):
            options = SessionOptions(cwd=self.cwd)  # `abc -r` with no id
            return Agent(name, self.orchestrator, options,
                         trace=trace.SessionTrace.open(self.state, route=name, options=options))

    one = Session(Fresh(state, project, agent), "claude", Settings(path=None), History(tmp_path / "h.jsonl"),
                  tmp_path / "state", pick=True)
    window = Window(one)
    await one.start()
    await window.until(lambda e: type(e).__name__ == "SessionList")
    await one.open_session(S1)
    await window.until(SessionReady)
    await one.close()
    assert trace.writer_for(state).flush(5)
    rows = trace.session_rows(state, [S1]) or []
    starts = [row.counts.get("resumed") for row in rows if (row.kind, row.name) == ("session", "start")]
    assert starts[-1] == 1  # the picked session's own start: reopened
    counts = handover.counts_from_rows(rows)
    assert counts is not None and counts.context - counts.start == handover.COLD_ABOVE


# --- a conversation carried on ---


def carried_starter(monkeypatch, orchestrator, argv):
    """`abc ARGV` as the command line opens it (`cli._Starter`), on `orchestrator`."""
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (orchestrator, None))
    monkeypatch.setattr(cli, "saved_start", lambda *a, **k: {})
    args = cli.build_parser().parse_args(argv)
    return cli._Starter(args, Settings(path=None), [], True)


async def test_a_carried_conversations_first_message_goes_with_the_handover_and_says_so(
        state, project, tmp_path, monkeypatch):
    from agent_bridge.chat import carry

    conv = seed_record(state, project, route="claude")
    ready = SessionReady(session_id=S3, model="gpt-6-luna", effort="low", mode="default", cwd=str(project),
                         capabilities=Capabilities(), orchestrator="codex")
    agent = ScriptedOrchestrator(ready, [said("done 1", "t1"), said("done 2", "t2")])
    one, window = await opened(tmp_path, carried_starter(monkeypatch, agent, ["--orchestrator", "codex",
                                                                             "--carry-on", conv]), "codex")
    await window.until(Notice(carry.CROSS.format(provider="OpenAI")))
    assert carry.LINE.format(conversation=conv, route="Claude Code", model=", claude-haiku-5-5") in notices(window)
    await one.submit(ASK)
    await idle(one, agent, 1)
    await one.submit("And the docs.")
    await idle(one, agent, 2)
    first, second = sends(agent)
    assert first.startswith(carry.HEAD) and first.endswith(f"\n\n{handover.OWNER_MARK}\n{ASK}")
    assert second == "And the docs."  # only the first message goes with the handover
    assert window.of(UserMessage) == [UserMessage(ASK), UserMessage("And the docs.")]
    await one.close()
    settle(state)
    assert conversation(state, S3) == conv
    assert owners(state) == [(GOAL, S1), (ASK, S3), ("And the docs.", S3)]


@pytest.mark.parametrize("switch", ["/resume", "/clear"])
async def test_a_carry_ons_handover_never_goes_to_a_session_switched_to_before_the_first_message(
        state, project, tmp_path, monkeypatch, switch):
    conv = seed_record(state, project)
    seed_record(state, project, S2, route="codex",
                entries=[record.Entry("owner", "Another conversation's work.", "owner", turn=1, ts=9.0)])
    ready = SessionReady(session_id=S3, model="gpt-6-luna", effort="low", mode="default", cwd=str(project),
                         capabilities=Capabilities(sessions=True), orchestrator="codex")
    other = dataclasses.replace(ready, session_id=S2 if switch == "/resume" else "44444444-4444-4444-8444-444444444444")
    agent = ScriptedOrchestrator(ready, [said("done", "t1")], sessions=[[SessionInfo(S2, name="other")]],
                                 switches={S2: [other], NEW: [other]})
    one, window = await opened(tmp_path, carried_starter(monkeypatch, agent, ["--orchestrator", "codex",
                                                                             "--carry-on", conv]), "codex")
    await one.submit(f"/resume {S2}" if switch == "/resume" else "/clear")
    await window.until(SessionReady, 2)
    await one.submit(ASK)
    await idle(one, agent, 1)
    assert sends(agent) == [ASK]
    await one.close()

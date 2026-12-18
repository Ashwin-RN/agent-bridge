"""The fresh start on Claude Code: a long conversation is started again from a short handover abc writes itself.

Why. Every call of a Claude Code session sends its whole context again. When that context has grown large, or the
provider's cache of it has gone cold, it costs less to drop it at a turn boundary and carry on from a short handover.
The model gets the details back, when it needs them, by running `abc recall "question"` in its shell (`record_cli`).
Claude Code only: never on Codex or any other route.

The handover (`handover_text`). Plain text, built from abc's work record (`record.py`, `record.db`, read only) for
one conversation, with no model call: a head line, the goal (the owner's first message), where things stand (the
last few owner messages and the last reply), the files changed so far and the newest few unsure notes, then the
lookup sentence (the second wording tested in step 4, part 1). At most `HANDOVER_MOST` characters; each part has its
own share, so the head and the lookup sentence are never cut. The owner's new message follows it, marked as the
owner's (`Plan.message`), and is never cut. The record is already scrubbed of secrets, and keeps only the owner's
message of a turn that used a connector: nothing else is read. A conversation with no owner message and no reply on
record has no handover, and so no fresh start.

What was set aside is searched with every message of the owner's after that (`earlier`), by abc, not the model: a
question about an early turn is answered also where the owner asked for no command to be run, and without a step of
the model's. A message and
its reply go together, since the reply seldom repeats the words it is asked about by. The exchanges that match best go
before the message, whole, each once to a session.

The decision (`decide`), from counts abc already keeps (`trace.py`, `trace_events` in `bridge.db`, read only), for
the session asked for alone since its last start (the newest `session`/`start` row of it that is not a reopened one:
the session's own start, a `/clear`, an earlier fresh start):
- never: another route; the `fresh_start` setting off; the work record off, or nothing on record for the
  conversation; a session the record does not know as a Claude Code session, or of a conversation of another
  project folder than the one abc runs in; tracing off, or no counts; inside a turn; anything waiting (an
  approval, a queued message, a message being steered, a background task or a sub-agent, a switch); a message
  that is a slash command;
- cold: the last model call is more than `CACHE_LIFE_SECONDS` old and the context is at least `COLD_ABOVE` tokens
  above the start;
- warm, only with the `fresh_start` setting at `warm` (`WARM`, off): at least `WARM_CALLS` calls since the start and
  the context at least `WARM_ABOVE` above it.
The context now is the last counted turn's (new input + read from cache + written to cache) over its calls; the start
is the same for the first counted turn after the start. On Claude Code a turn's calls are the `usage`/`call` rows
before its `usage`/`turn` row (that row has no `calls` of its own). A turn with no call (a `/clear`) is passed over.

Doing it: the window (`app.py`) sends `/clear` to Claude Code, waits for the new session's id and the end of that
turn (`CLEAR_WAIT_SECONDS`, then `CLEAR_LATE_SECONDS` more, or until Esc; then the clear's turn is stopped and the
message goes, with the handover when Claude Code gave the new session's id, else as typed), makes sure the new session is in the conversation in the record (`ensure_joined`), then
sends the handover and the message as one message; print mode (`printmode.py`, `cli.py`) starts a new session in
place of the one asked for, filed under its conversation, at the old session's model and effort (as its counts'
rows name them) unless the command line gives them, and sends the same; never for a session a bridge job holds, which
Claude Code's route refuses to reopen as it would have. One `mechanism`/`fresh_start` row (counts only) marks it in
`trace_events`.
"""

from __future__ import annotations

import asyncio
import os
import sqlite3
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agent_bridge.chat import record, trace

ROUTE = "claude"  # the one route a fresh start is made on
CLEAR = "/clear"  # what starts Claude Code's session again, sent as a message

# The handover's size: at most this many characters, the owner's new message not counted. Each part has its share,
# so the parts together stay under it: the goal, each recent owner message, the last reply, the files, each note.
HANDOVER_MOST = 8000
GOAL_MOST = 1200
OWNERS_RECENT = 3
OWNER_MOST = 600
REPLY_MOST = 1800
FILES_SHOWN = 40
FILES_MOST = 1200
UNSURE_RECENT = 3
UNSURE_MOST = 300

# The rule (step 4, part 3). The cache's life on Claude Code is an hour; the start is about 14,000 to 28,000 tokens.
CACHE_LIFE_SECONDS = 3600.0
COLD_ABOVE = 40_000  # tokens above the start for a fresh start once the cache has gone cold
# The warm rule, on its own switch, off unless the `fresh_start` setting says `warm`: measured on the long task
# (round step4-final) it saved 16 points of tokens and lost one answer, where the owner's message forbade running
# anything and so the lookup.
WARM = False
WARM_CALLS = 11
WARM_ABOVE = 100_000

CLEAR_WAIT_SECONDS = 30.0  # after this long without Claude Code's new session after `/clear`, the window says so
CLEAR_LATE_SECONDS = 120.0  # and after this long more the wait is given up, as Esc gives it up
CLEAR_STOP_SECONDS = 10.0  # how long the clear's turn, stopped, is given to end past the agent's own bound on a stop
JOIN_WAIT_SECONDS = 2.0  # how long the record's writer is given to file the new session before abc files it itself

HEAD = ("[abc wrote this handover. The earlier sessions of this conversation were set aside to keep it small, so "
        "they are not in front of you any more.]")
LOOKUP = ('When a question or a task depends on something from those sessions, look it up first by running in the '
          'shell: abc recall "your question". Run it yourself, do not ask the user to. Work that this message and '
          'the files fully describe needs no lookup.')
OWNER_MARK = "The owner's new message:"
LAST_REPLY = "Your last reply:"
# The record keeps no reply for a turn whose work it does not keep (`record.py`), so its newest reply can be an old one.
LAST_REPLY_OLD = ("The last reply on record, which may not be your latest (the owner's later messages with no reply "
                  "on record: {count}):")

# What abc finds in the part set aside, for one message: about 2,000 tokens at most, where a call saved 100,000.
EARLIER_MOST = 8000
EARLIER_SEARCHED = 40  # the entries looked at, best first, for the exchanges they are of
EARLIER_WORDS = 3  # a message with fewer words to search for ("yes, go on") asks nothing of what was set aside
EARLIER = ("[abc searched the part of this conversation that was set aside with the owner's new message, and found "
           "this, the best match first. Where it differs from what the owner says now, the owner's words win.]")

NOTICE = ("abc started the session again from a short handover: about {tokens} tokens of earlier context set aside. "
          "The details are on record, and the agent looks them up when it needs them.")
NOT_FILED = (" The new session could not be filed under this conversation's record, so the agent may not find the "
             "details.")
PRINT_LINE = ("started a new session ({session}) from a short handover in place of {old}: about {tokens} tokens of "
              "earlier context set aside. The details are on record.")
NOT_READ = "abc could not read its work record to start the session again, so your message went to the session as it was."
NO_CLEAR = "abc could not start the session again ({why}), so your message went to the session as it was."
CLEAR_LATE = ("abc asked Claude Code to start the session again and it has not finished after {seconds} seconds. "
              "Your message is held until it has, and then goes with the handover; Esc, or "
              f"{round(CLEAR_LATE_SECONDS)} seconds more, stops the wait and sends it.")
CLEAR_GIVEN_UP = "Claude Code did not finish it"  # the `why` of NO_CLEAR when the wait for the clear was given up
PRINT_NOT_FILED = ("the new session could not be filed under this conversation's record, so it was left and the "
                   "session asked for goes on with your message as it was.")
PRINT_NOT_READ = "could not read the work record to start the session again, so the session asked for goes on."


class Unreadable(Exception):
    """The work record could not be read for a handover the decision asked for."""


@dataclass(frozen=True)
class Counts:
    """A conversation's counts since its last start, from `trace_events`."""

    calls: int  # model calls
    context: int  # tokens a call sends now, estimated from the last counted turn
    start: int  # tokens a call sent at the start, from the first counted turn
    last_call: float  # when the last model call began (wall time)


def _number(value: Any) -> float:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0


def counts_from_rows(rows: Iterable[trace.Row]) -> Counts | None:
    """The counts since the last start from a conversation's `session` and `usage` rows; None with no counted turn."""
    rows = sorted(rows, key=lambda row: row.ts or 0.0)
    cut = 0
    for at, row in enumerate(rows):
        if row.kind == "session" and row.name == "start" and not _number(row.counts.get("resumed")):
            cut = at
    pending: dict[Any, list[float]] = {}  # a run's calls and tokens since its last turn row
    turns: list[float] = []
    calls = 0.0
    last = 0.0
    for row in rows[cut:]:
        if row.kind != "usage":
            continue
        run = row.counts.get("run")
        done = pending.setdefault(run, [0.0, 0.0])
        made = _number(row.counts.get("calls"))
        done[0] += made
        done[1] += sum(_number(row.counts.get(key)) for key in ("new_input", "cached_read", "cache_write"))
        calls += made
        if made:
            last = max(last, row.ts or 0.0)
        if row.name == "turn":
            if done[0] > 0 and done[1] > 0:  # a turn whose calls gave no tokens (one stopped) is passed over
                turns.append(done[1] / done[0])
            pending[run] = [0.0, 0.0]
    if not turns:
        return None
    return Counts(calls=int(calls), context=round(turns[-1]), start=round(turns[0]), last_call=last)


def decide(*, route: str | None, setting: bool, record_on: bool, in_turn: bool, waiting: bool,
           counts: Counts | None, now: float, warm: bool = WARM) -> str | None:
    """"cold" or "warm" when the session is to start again from a handover before the owner's message; None when
    not (see the module's notes)."""
    if route != ROUTE or not setting or not record_on or in_turn or waiting or counts is None:
        return None
    above = counts.context - counts.start
    if now - counts.last_call > CACHE_LIFE_SECONDS and above >= COLD_ABOVE:
        return "cold"
    if warm and counts.calls >= WARM_CALLS and above >= WARM_ABOVE:
        return "warm"
    return None


# --- the record ------------------------------------------------------------------------------------------------------


def conversation_of(state_dir: Path, session_id: str) -> str | None:
    """The conversation the session belongs to in the record; None when there is none. Reads only."""
    conn = record.open_ro(state_dir)
    if conn is None:
        return None
    try:
        got = conn.execute("SELECT conversation FROM sessions WHERE session_id = ?", (session_id,)).fetchone()
        return got[0] if got else None
    finally:
        conn.close()


def _session_of(state_dir: Path, session_id: str) -> tuple[str, str | None, str | None, str | None] | None:
    """The session's conversation, route and model, and the conversation's project folder, in the record; None when
    it is not there. Reads only."""
    conn = record.open_ro(state_dir)
    if conn is None:
        return None
    try:
        got = conn.execute("SELECT s.conversation, s.route, s.model, c.project FROM sessions s JOIN conversations c "
                           "ON c.id = s.conversation WHERE s.session_id = ?", (session_id,)).fetchone()
        return (got[0], got[1], got[2], got[3]) if got else None
    finally:
        conn.close()


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _shown_path(path: str, project: str | None) -> str:
    if project:
        try:
            inside = os.path.relpath(path, project)
            if not inside.startswith(".."):
                return inside
        except ValueError:  # another drive
            pass
    return path


def handover_text(state_dir: Path, conversation: str, *, head: str = HEAD) -> str | None:
    """The handover for the conversation (see the module's notes), under `head` (a conversation carried on has its
    own, `carry.HEAD`); None when the record holds nothing useful for it. Raises `Unreadable` when the record cannot
    be read."""
    try:
        conn = record.open_ro(state_dir)
        if conn is None:
            raise Unreadable("no work record")
        try:
            def rows(sql: str, *args: Any) -> list[tuple[Any, ...]]:
                return conn.execute(sql, (conversation, *args)).fetchall()

            got = conn.execute("SELECT project FROM conversations WHERE id = ?", (conversation,)).fetchone()
            project = got[0] if got else None
            current = "conversation = ? AND status = 'current'"
            owners = rows(f"SELECT id, text FROM entries WHERE {current} AND kind = 'owner' ORDER BY id LIMIT 1")
            recent = rows(f"SELECT id, text FROM entries WHERE {current} AND kind = 'owner' ORDER BY id DESC LIMIT ?",
                          OWNERS_RECENT)
            reply = rows(f"SELECT text, id FROM entries WHERE {current} AND kind = 'reply' AND source = 'model' "
                         "ORDER BY id DESC LIMIT 1")
            # The owner's messages after that reply: turns whose reply the record did not keep.
            unanswered = rows(f"SELECT COUNT(*) FROM entries WHERE {current} AND kind = 'owner' AND id > ?",
                              reply[0][1])[0][0] if reply else 0
            changed = rows(f"SELECT path FROM entries WHERE {current} AND kind = 'changed' AND path IS NOT NULL "
                           "ORDER BY id DESC LIMIT ?", FILES_SHOWN + 1)
            unsure = rows(f"SELECT text FROM entries WHERE {current} AND kind = 'unsure' ORDER BY id DESC LIMIT ?",
                          UNSURE_RECENT)
        finally:
            conn.close()
    except (sqlite3.Error, OSError) as exc:
        raise Unreadable(type(exc).__name__) from exc
    if not owners and not reply:
        return None
    parts = [head]
    goal_id = owners[0][0] if owners else None
    if owners:
        parts.append("The goal, as the owner first put it:\n" + record.cap(owners[0][1].strip(), GOAL_MOST))
    later = [text for number, text in reversed(recent) if number != goal_id]
    state = []
    if later:
        state.append("The owner's latest messages, oldest first:\n"
                     + "\n".join("- " + record.cap(_one_line(text), OWNER_MOST) for text in later))
    if reply:
        label = LAST_REPLY_OLD.format(count=unanswered) if unanswered else LAST_REPLY
        state.append(label + "\n" + record.cap(reply[0][0].strip(), REPLY_MOST))
    if state:
        parts.append("Where things stand.\n" + "\n".join(state))
    if changed:
        listed = [_shown_path(path, project) for (path,) in changed[:FILES_SHOWN]]
        more = " (and more: abc recall lists them)" if len(changed) > FILES_SHOWN else ""
        files = ", ".join(listed)
        if len(files) > FILES_MOST:
            files = files[:FILES_MOST].rsplit(", ", 1)[0] + ", ..."
        parts.append(f"Files changed so far, newest first: {files}{more}")
    if unsure:
        parts.append("Not sure yet, the newest notes:\n"
                     + "\n".join("- " + record.cap(_one_line(text), UNSURE_MOST) for (text,) in unsure))
    parts.append(LOOKUP)
    text = "\n\n".join(parts)
    if len(text) > HANDOVER_MOST:  # the shares keep it under the cap; this holds it whatever they become
        middle = "\n\n".join(parts[1:-1])
        room = max(0, HANDOVER_MOST - len(head) - len(LOOKUP) - 4)
        text = "\n\n".join([head, middle[:room].rstrip(), LOOKUP])
    return text


def ensure_joined(state_dir: Path, session_id: str | None, conversation: str, *, writer: Any = None,
                  wait: float = JOIN_WAIT_SECONDS, model: str | None = None, route: str = ROUTE,
                  tell: Any = None) -> bool:
    """Whether the new session is in the conversation in the record: the record's writer is given `wait` seconds to
    file it (`SessionRecord` does at the session's `SessionReady`), then abc files it itself. False when it cannot.
    Filed here, its row goes through the record's one decision (`record.join_conversation`, `tell`) as the writer's
    does."""
    joined = None
    if record.safe_id(session_id):
        assert session_id is not None
        if writer is not None:
            try:
                writer.flush(wait)
            except Exception:  # noqa: BLE001
                pass
        try:
            if conversation_of(state_dir, session_id) == conversation:
                joined = True
        except (sqlite3.Error, OSError):
            pass
        if joined is None:
            return record.join_conversation(state_dir, session_id, conversation, route=route, model=model, tell=tell)
    if tell is not None:
        record.settle(tell)
    return bool(joined)


# --- what was set aside --------------------------------------------------------------------------------------------


def was_set_aside(trace_state: Path, session_id: str) -> bool:
    """Whether abc started this session from a handover."""
    rows = trace.session_rows(trace_state, [session_id], ("mechanism",))
    return any(row.name == "fresh_start" for row in rows or ())


def earlier(record_state: Path, session_id: str, message: str, given: set[int]) -> str | None:
    """The exchanges of the conversation's other sessions that match the owner's `message` best, or None. Those in
    `given` (the numbers of the owner's messages) are in the session already; those found are added to it."""
    from agent_bridge.chat.record_cli import search, words

    if message.lstrip().startswith("/") or len(words(message)) < EARLIER_WORDS:
        return None
    try:
        conversation = conversation_of(record_state, session_id)
        conn = record.open_ro(record_state) if conversation is not None else None
        if conn is None:
            return None
        try:
            found = search(conn, conversation, message, EARLIER_SEARCHED)
            asked = dict.fromkeys(_asked(conn, row) for row in found if row["session_id"] != session_id)
            exchanges = [(number, _exchange(conn, number)) for number in asked if number and number not in given]
        finally:
            conn.close()
    except (sqlite3.Error, OSError):
        return None  # the model can still look it up
    parts, room = [EARLIER], EARLIER_MOST
    for number, text in exchanges:
        if len(text) <= room:
            parts.append(text)
            room -= len(text)
            given.add(number)
    return "\n\n".join(parts) if len(parts) > 1 else None


def _asked(conn: sqlite3.Connection, row: sqlite3.Row) -> int | None:
    """The number of the owner's message the entry `row` came after, or is."""
    got = conn.execute("SELECT MAX(id) FROM entries WHERE session_id = ? AND kind = 'owner' AND status = 'current' "
                       "AND id <= ?", (row["session_id"], row["id"])).fetchone()
    return got[0]


def _exchange(conn: sqlite3.Connection, number: int) -> str:
    """The owner's message `number` and the last reply before their next one."""
    session, asked = conn.execute("SELECT session_id, text FROM entries WHERE id = ?", (number,)).fetchone()
    reply = conn.execute(
        "SELECT text FROM entries WHERE session_id = ? AND kind = 'reply' AND source = 'model' AND status = 'current' "
        "AND id > ? AND id < IFNULL((SELECT MIN(id) FROM entries WHERE session_id = ? AND kind = 'owner' "
        "AND status = 'current' AND id > ?), 1e18) ORDER BY id DESC LIMIT 1",
        (session, number, session, number)).fetchone()
    return f"The owner:\n{asked}" + (f"\n\nThe reply:\n{reply[0]}" if reply else "")


def marked(text: str, *before: str | None) -> str:
    """The owner's message after what abc puts before it, marked as the owner's and whole."""
    return "\n\n".join([*filter(None, before), f"{OWNER_MARK}\n{text}"]) if any(before) else text


# --- the plan ------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Plan:
    """A fresh start decided: the session it replaces, its conversation, the handover and the counts behind it."""

    trigger: str
    old_session: str
    conversation: str
    handover: str
    counts: Counts
    model: str | None = None  # the old session's model and effort, as its counts' rows name them
    effort: str | None = None

    @property
    def set_aside(self) -> int:
        """The tokens of earlier context set aside: the context over the start."""
        return max(0, self.counts.context - self.counts.start)

    def message(self, text: str, found: str | None = None) -> str:
        """What is sent: the handover, what was found for the message (`earlier`), then the message."""
        return marked(text, self.handover, found)

    def notice(self, filed: bool = True) -> str:
        return NOTICE.format(tokens=_about(self.set_aside)) + ("" if filed else NOT_FILED)

    def print_line(self, session: str | None) -> str:
        return PRINT_LINE.format(session=session or "a new id", old=self.old_session, tokens=_about(self.set_aside))


def _about(tokens: int) -> str:
    return f"{round(tokens, -3):,}" if tokens >= 1000 else f"{tokens:,}"


def plan(record_state: Path, trace_state: Path, session_id: str | None, message: str, *, route: str | None,
         setting: bool, record_on: bool, tracing_on: bool, in_turn: bool = False, waiting: bool = False,
         now: float, cwd: str, warm: bool = WARM) -> Plan | None:
    """The fresh start to make before the owner's `message` in session `session_id`, abc running in `cwd`, or None.
    Only for a session the record knows as a Claude Code session, of a conversation of `cwd`. Reads the record and
    the tracing record only. Raises `Unreadable` when the decision says yes and the handover cannot be read."""
    from agent_bridge.chat.carry import same_folder

    if (route != ROUTE or not setting or not record_on or not tracing_on or in_turn or waiting
            or message.lstrip().startswith("/") or not record.safe_id(session_id)):
        return None
    assert session_id is not None
    try:
        found = _session_of(record_state, session_id)
    except (sqlite3.Error, OSError):
        return None  # said by nobody: the decision has nothing to go on
    if found is None:
        return None
    conversation, session_route, model, project = found
    if session_route != ROUTE or not same_folder(project, cwd):
        return None
    rows = trace.session_rows(trace_state, [session_id])
    counts = counts_from_rows(rows) if rows else None
    trigger = decide(route=route, setting=setting, record_on=record_on, in_turn=in_turn, waiting=waiting,
                     counts=counts, now=now, warm=warm)
    if trigger is None or counts is None:
        return None
    text = handover_text(record_state, conversation)
    if text is None:
        return None
    assert rows is not None
    model = next((row.model for row in reversed(rows) if row.model), None) or model
    effort = next((row.effort for row in reversed(rows) if row.effort), None)
    return Plan(trigger, session_id, conversation, text, counts, model=model, effort=effort)


# --- print mode ----------------------------------------------------------------------------------------------------


def session_to_continue(options: Any) -> str | None:
    """The session `abc -p -r ID` or `abc -p -c` reopens on Claude Code: the id given, or the folder's newest saved
    session (what Claude Code's own `--continue` reopens, read from its files: `claude_sessions`). None when it is
    not known."""
    given = getattr(options, "resume", None)
    if given:
        return given if record.safe_id(given) else None
    if not getattr(options, "continue_last", False):
        return None
    from agent_bridge.chat import claude_sessions

    env: Mapping[str, str] = {**os.environ, **(getattr(options, "env", None) or {})}
    try:
        found = claude_sessions.saved_sessions(claude_sessions.config_dir(env), options.cwd, shown=1)
    except OSError:
        return None
    return found[0].session_id if found and record.safe_id(found[0].session_id) else None


def print_plan(options: Any, agent: str, message: str, *, now: float) -> Plan | None:
    """The fresh start for `abc -p -r ID` (or `-c`) on Claude Code, decided before the session starts. Raises
    `Unreadable` as `plan` does."""
    if agent != ROUTE or not getattr(options, "fresh_start", True) or not getattr(options, "record", True):
        return None
    if not (getattr(options, "resume", None) or getattr(options, "continue_last", False)):
        return None
    from agent_bridge.config import state_dir_from_env

    state_dir = state_dir_from_env()
    if not record.recording(state_dir):
        return None
    old = session_to_continue(options)
    return plan(state_dir, state_dir, old, message, route=agent, setting=True, record_on=True,
                tracing_on=bool(getattr(options, "tracing", True)), now=now, cwd=options.cwd,
                warm=bool(getattr(options, "fresh_start_warm", WARM)))


# --- the window ----------------------------------------------------------------------------------------------------


@dataclass
class Clearing:
    """The window's `/clear` on its way: the session it leaves, the new one once Claude Code gives its id, the end
    of the clear's turn, and Esc, which gives up the wait for it."""

    old_session: str
    new_session: str | None = None
    ended: asyncio.Event = field(default_factory=asyncio.Event)
    lost: bool = False  # the session's events stopped before the clear's turn ended
    stop: asyncio.Event = field(default_factory=asyncio.Event)


def doctor_line(*, setting: bool, record_on: bool, tracing_on: bool) -> str:
    """The one line `abc doctor` gives about the fresh start."""
    if not setting:
        return ('Fresh start (Claude Code): off by the setting "fresh_start" in abc\'s settings file. Set it to "on", '
                'or start with `--fresh-start on`.')
    if not record_on:
        return "Fresh start (Claude Code): never, as the work record is off or not made: the handover is written from it."
    if not tracing_on:
        return ("Fresh start (Claude Code): never, as tracing is off or its table is not made: the decision needs "
                "its counts.")
    return ("Fresh start (Claude Code): on. A long conversation starts again from a short handover when its cache has "
            "gone cold or its context has grown large.")

"""Carrying a conversation on: a conversation of abc's work record goes on in a new session, on the route and model
the owner chooses (`abc --carry-on [ID]`, in the window and in `abc -p`). abc never does this by itself.

What moves is the record only. The new session is filed under the conversation before anything of it is written
(`SessionRecord.opening` with a session of that conversation, then `handover.ensure_joined` before the first message
goes), so the model can run `abc recall` from its first step. The owner's first message goes with a short handover
written from the record with no model call (`handover.handover_text`, under this module's `HEAD`); the record keeps
the owner's words only. The other CLI's own session history, approvals still waiting, Claude Code's todo list, plan
state and images do not move.

Routes: Claude Code and Codex, the two the record is read back on, in any direction. agy's sessions are recorded but
not carried on, from or to (`FROM_AGY`). Going to the other provider sends the handover, and later whatever
`abc recall` finds, to that provider: one line says so when the conversation has never been on the target route
before (`Carry.crosses`).

Refused, with one plain line and nothing started (`Refused`): the work record off or not made; an id that names no
conversation, or several; no conversation on record in this folder; a conversation of another project folder (the
record is scoped by conversation, and a carry-on never crosses folders); a conversation held on agy (its record is
written only, for now: nothing of it goes to a model), also when it is the newest in this folder and no id is given;
another route; `--resume` or `--continue` given as well.
"""

from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from agent_bridge.chat import handover, record

ROUTES = ("claude", "codex")  # the routes a conversation is carried on between
ROUTE_NAMES = {"claude": "Claude Code", "codex": "Codex"}
PROVIDERS = {"claude": "Anthropic", "codex": "OpenAI"}

HEAD = ("[abc wrote this handover. This conversation is carried on from earlier sessions into this new one, so they "
        "are not in front of you.]")
LINE = ("Carrying on conversation {conversation} (last on {route}{model}) in a new session. Your first message goes "
        "with a short handover from the work record, and the agent looks up the rest with abc recall.")
EMPTY = ("Carrying on conversation {conversation} (last on {route}{model}) in a new session. It has nothing on record "
         "yet, so your first message goes as typed.")
CROSS = ("This conversation goes to another provider for the first time: the handover, and whatever abc recall finds "
         "later, go to {provider}.")
NOT_FILED = ("The new session could not be filed under the conversation in the work record, so abc recall may find "
             "nothing there.")

OFF = ("abc --carry-on needs the work record, and it is off or not made (abc migrate --apply makes it). Nothing was "
       "started.")
UNKNOWN = "abc has no conversation {given} on record (abc record lists them). Nothing was started."
SEVERAL = ("{given} starts more than one conversation's id: give more of it (abc record lists them). Nothing was "
           "started.")
NONE_HERE = "abc has no conversation on record in this folder (abc record lists them). Nothing was started."
ELSEWHERE = ("Conversation {conversation} belongs to another project folder ({project}). Run abc there to carry it on. "
             "Nothing was started.")
OTHER_ROUTE = "abc can carry a conversation on to Claude Code or Codex only. Nothing was started."
FROM_AGY = ("Conversation {conversation} was held on agy, and abc does not carry an agy conversation on yet. Nothing "
            "was started.")
WITH_RESUME = "--carry-on starts a new session: give it without --resume or --continue. Nothing was started."
NOT_READ = "abc could not read the work record ({why}). Nothing was started."


class Refused(Exception):
    """The carry-on cannot be made: the line to show, and nothing is started."""


@dataclass(frozen=True)
class Carry:
    """A conversation to carry on: one of its sessions (for `SessionRecord.opening`), the route and model it was last
    on, the route it goes to, and the handover (None when the record holds nothing useful for it)."""

    conversation: str
    session: str
    from_route: str | None
    from_model: str | None
    to_route: str
    crosses: bool
    handover: str | None

    def message(self, text: str) -> str:
        """What the owner's first message goes as: the handover, then the message, marked as the owner's and whole."""
        return f"{self.handover}\n\n{handover.OWNER_MARK}\n{text}" if self.handover else text

    def lines(self) -> list[str]:
        """What the window shows, and print mode writes on stderr, once."""
        route = ROUTE_NAMES.get(self.from_route or "", self.from_route or "an unknown route")
        model = f", {self.from_model}" if self.from_model else ""
        out = [(LINE if self.handover else EMPTY).format(conversation=self.conversation, route=route, model=model)]
        if self.crosses:
            out.append(CROSS.format(provider=PROVIDERS.get(self.to_route, self.to_route)))
        return out


def same_folder(stored: str | None, cwd: str) -> bool:
    """Whether a conversation's project folder, as the record stored it (scrubbed), is `cwd`. A `cwd` that scrubbing
    changes is never: two folders that differ only in the part scrubbed would be one. Nor is a stored folder that
    holds the scrub's mark (`record.REMOVED`): it was scrubbed, or named with the mark, and cannot be told apart."""
    if not stored or record.REMOVED in stored or record.scrub(cwd) != cwd:
        return False

    def norm(path: str) -> str:
        return os.path.normcase(os.path.normpath(path))

    return norm(stored) == norm(record.scrub(cwd))


def resolve(state_dir: Path, given: str | None, cwd: str, route: str, *, record_on: bool = True) -> Carry:
    """The conversation `given` names (a session id, or a conversation id or its start), or with none the one last
    used in `cwd` that has something on record, ready to carry on to `route`. Raises `Refused` with the line to
    show."""
    if route not in ROUTES:
        raise Refused(OTHER_ROUTE)
    if not record_on or not record.recording(state_dir):
        raise Refused(OFF)
    try:
        conn = record.open_ro(state_dir)
        if conn is None:
            raise Refused(OFF)
        try:
            conversation = _conversation(conn, given, cwd)
            got = conn.execute("SELECT project FROM conversations WHERE id = ?", (conversation,)).fetchone()
            if not same_folder(got[0] if got else None, cwd):
                raise Refused(ELSEWHERE.format(conversation=conversation, project=(got[0] if got else None) or "none"))
            main = conn.execute("SELECT session_id, route, model FROM sessions WHERE conversation = ? AND "
                                "parent_session IS NULL ORDER BY created DESC, rowid DESC LIMIT 1",
                                (conversation,)).fetchone()
            if main is None:
                raise Refused(UNKNOWN.format(given=given or conversation))
            if conn.execute("SELECT 1 FROM sessions WHERE conversation = ? AND parent_session IS NULL AND "
                            "route = 'agy' LIMIT 1", (conversation,)).fetchone() is not None:
                raise Refused(FROM_AGY.format(conversation=conversation))  # agy's record is written only, for now
            been = conn.execute("SELECT 1 FROM sessions WHERE conversation = ? AND parent_session IS NULL AND "
                                "route = ? LIMIT 1", (conversation, route)).fetchone()
        finally:
            conn.close()
        text = handover.handover_text(state_dir, conversation, head=HEAD)
    except (sqlite3.Error, OSError, handover.Unreadable) as exc:
        raise Refused(NOT_READ.format(why=type(exc).__name__)) from exc
    return Carry(conversation, main[0], main[1], main[2], route, crosses=been is None, handover=text)


def _conversation(conn: sqlite3.Connection, given: str | None, cwd: str) -> str:
    from agent_bridge.chat.record_cli import _find

    if not given:  # the newest with something on record: a session opened and left makes a conversation too
        for conversation, project in conn.execute("SELECT id, project FROM conversations c WHERE EXISTS (SELECT 1 "
                                                  "FROM entries e WHERE e.conversation = c.id) "
                                                  "ORDER BY last_used DESC, rowid DESC"):
            if same_folder(project, cwd):
                return str(conversation)
        raise Refused(NONE_HERE)
    given = given.strip()
    got = conn.execute("SELECT conversation FROM sessions WHERE session_id = ?", (given,)).fetchone()
    if got is not None:
        return str(got[0])
    found = _find(conn, given)
    if len(found) > 1:
        raise Refused(SEVERAL.format(given=given))
    if not found:
        raise Refused(UNKNOWN.format(given=given))
    return found[0]

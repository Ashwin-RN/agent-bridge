"""How much of a reopened Codex session's history is shown, and how a compaction reads in it.

`history_event` is a function with no side effects, so these tests feed it pages directly. The long pages are
composed from recorded pieces: the `userMessage` and `agentMessage` items of the `thread/turns/list` reply in
`compact.jsonl`, copied with new ids and texts, in turns shaped as that reply's turns are. No recorded page is
that long. The compaction test reads the recorded page itself; it was asked with `sortDirection: "asc"`, so it
lists the oldest turn first, and the test reverses a copy to the newest-first order the adapter asks for.
"""

from __future__ import annotations

import copy
from typing import Any

from test_chat_codex import _steps
from test_chat_codex_resume import TURNS_LIST, _reply

from agent_bridge.chat.codex_history import (
    COMPACTED,
    HISTORY_ENTRIES,
    HISTORY_TURNS,
    STEPS_LEFT_OUT,
    history_event,
)
from agent_bridge.chat.contract import UserMessage
from agent_bridge.stream_events import StreamEvent


def _page() -> dict[str, Any]:
    """The recorded `thread/turns/list` reply of `compact.jsonl`, newest turn first."""
    page = copy.deepcopy(_reply(_steps("compact"), TURNS_LIST)["msg"]["result"])
    page["data"].reverse()  # recorded with sortDirection "asc"
    return page


def _pieces() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """A recorded turn, its `userMessage` item and its `agentMessage` item (the first turn of the page)."""
    turn = _page()["data"][-1]
    user = next(i for i in turn["items"] if i["type"] == "userMessage")
    reply = next(i for i in turn["items"] if i["type"] == "agentMessage")
    return turn, user, reply


def _turn(n: int, replies: int) -> dict[str, Any]:
    """A turn shaped as the recorded one: a user message `ask n`, then `replies` agent messages."""
    turn, user, reply = (copy.deepcopy(p) for p in _pieces())
    user["id"] = f"user-{n}"
    user["content"][0]["text"] = f"ask {n}"
    items = [user]
    for r in range(replies):
        item = copy.deepcopy(reply)
        item.update(id=f"msg-{n}-{r}", text=f"reply {n}.{r}")
        items.append(item)
    turn.update(id=f"turn-{n}", items=items)
    return turn


def _composed(*sizes: int, cursor: str | None = None) -> dict[str, Any]:
    """A page of turns of these many replies each, oldest first in `sizes`, listed newest first as Codex does."""
    page = _page()
    page["data"] = [_turn(n, replies) for n, replies in enumerate(sizes)][::-1]
    page["nextCursor"] = cursor
    return page


def _asks(history) -> list[str]:
    return [e.text for t in history.turns for e in t.entries if isinstance(e, UserMessage)]


def test_the_newest_whole_turns_within_the_entry_limit_are_kept_and_older_is_set() -> None:
    """Five turns of 60 entries each (a user message and 59 replies): three make 180, a fourth would make 240."""
    history = history_event(_composed(59, 59, 59, 59, 59))
    assert history is not None
    assert _asks(history) == ["ask 2", "ask 3", "ask 4"]
    assert all(len(t.entries) == 60 for t in history.turns)  # whole turns
    assert sum(len(t.entries) for t in history.turns) <= HISTORY_ENTRIES
    assert history.older is True  # turns of the page were left out, and the page has no next cursor

    everything = history_event(_composed(59, 59, 59))
    assert everything is not None and len(everything.turns) == 3 and everything.older is False


def test_never_more_than_twenty_turns_even_when_their_entries_are_few() -> None:
    history = history_event(_composed(*[1] * 25))
    assert history is not None
    assert len(history.turns) == HISTORY_TURNS == 20
    assert _asks(history) == [f"ask {n}" for n in range(5, 25)]
    assert history.older is True


def test_a_newest_turn_over_the_limit_keeps_its_message_a_count_line_and_its_newest_entries() -> None:
    """One turn of 251 entries (a user message and 250 replies) after a small one."""
    history = history_event(_composed(1, 250))
    assert history is not None
    assert history.older is True  # the small older turn is left out
    turn, = history.turns
    entries = turn.entries
    assert entries[0] == UserMessage("ask 1")
    assert isinstance(entries[1], StreamEvent) and entries[1].kind == "notice"
    assert entries[1].text == STEPS_LEFT_OUT.format(count=51) == "51 earlier steps of this turn are not shown."
    newest = [e.text for e in entries[2:]]
    assert newest == [f"reply 1.{r}" for r in range(51, 250)]
    assert len(entries) - 1 == HISTORY_ENTRIES  # the message and the newest entries make the limit; the line is extra


def test_a_compaction_turn_in_the_history_is_one_plain_line() -> None:
    """The recorded page: two turns, the compaction turn (only a `contextCompaction` item), one more turn."""
    history = history_event(_page())
    assert history is not None and history.older is False
    assert len(history.turns) == 4
    compaction = history.turns[2]
    assert compaction.status == "completed"
    assert [(e.kind, e.text) for e in compaction.entries] == [("notice", COMPACTED)]
    assert COMPACTED == "The conversation was compacted here."
    assert _asks(history)[-1].startswith("Which word did I ask you to remember?")

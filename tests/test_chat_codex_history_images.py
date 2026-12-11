"""A reopened Codex session's user messages that held an image (`codex_history.py`).

No `thread/turns/list` page with an image was recorded. The items of a page have the shapes of a live
`item/completed` (see the module's notes), and a live `userMessage` with an image was recorded: `steer_late`, a steer
of a picture and a question, its content a `localImage` part then a text part (Codex 0.172.0). These tests put that
item, and the reply after it, in a page. A message of an image alone is that item with its text part left out: no
such message was recorded.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

from agent_bridge.chat.codex_history import IMAGE, history_event
from agent_bridge.chat.contract import UserMessage

FIXTURES = Path(__file__).parent / "fixtures" / "chat" / "codex"


def _completed(kind: str, nth: int = -1) -> dict[str, Any]:
    """The `nth` item of `kind` completed in `steer_late`, as recorded."""
    steps = [json.loads(line) for line in (FIXTURES / "steer_late.jsonl").read_text(encoding="utf-8").splitlines()]
    items = [s["msg"]["params"]["item"] for s in steps
             if s["msg"].get("method") == "item/completed" and s["msg"]["params"]["item"]["type"] == kind]
    return copy.deepcopy(items[nth])


def _page(user: dict[str, Any]) -> dict[str, Any]:
    turn = {"id": "turn-1", "status": "completed", "error": None, "items": [user, _completed("agentMessage")]}
    return {"data": [turn], "nextCursor": None, "backwardsCursor": None}


def _users(user: dict[str, Any]) -> list[str]:
    event = history_event(_page(user))
    assert event is not None
    return [entry.text for turn in event.turns for entry in turn.entries if isinstance(entry, UserMessage)]


def test_a_recorded_message_of_an_image_and_text_shows_the_image_in_its_place() -> None:
    user = _completed("userMessage")
    assert [part["type"] for part in user["content"]] == ["localImage", "text"]  # as recorded
    text = user["content"][1]["text"]
    assert _users(user) == [f"{IMAGE} {text}"]


def test_a_message_of_an_image_alone_is_shown_not_dropped() -> None:
    user = _completed("userMessage")
    user["content"] = user["content"][:1]
    assert _users(user) == [IMAGE]


def test_a_message_that_holds_abcs_own_mark_shows_the_image_once() -> None:
    user = _completed("userMessage")
    user["content"][1]["text"] = "[Image #1] What colour is this?"
    assert _users(user) == ["[Image #1] What colour is this?"]


def test_a_message_of_text_alone_is_as_before() -> None:
    user = _completed("userMessage", 0)
    assert _users(user) == ["Reply with the single word: ok. Use no tools."]

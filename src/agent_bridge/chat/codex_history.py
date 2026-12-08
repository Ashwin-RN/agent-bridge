"""The earlier conversation of a reopened Codex session, as the contract's `SessionHistory` (rule 11).

One function with no side effects turns a `thread/turns/list` reply (`itemsView: "full"`) into the event.
Nothing here goes through the live item handlers of `codex.py`: an old plan opens no plan approval, an old
bridge `run` call is a plain tool row and no task, and an old command is nothing Stop can end. The steps are
built with `item_events`, the same function that shapes a live `item/completed`, so an old step is drawn as
the same step was drawn live.

What Codex 0.172.0 was seen to give (see the Codex section of `docs/internals.md`):

- `{"data": [turn, ...], "nextCursor", "backwardsCursor"}`, the newest turn first; `nextCursor` is null when
  there are no older turns. A turn is `{"id", "status", "error", "items", ...}` with `status` `completed`,
  `interrupted`, `failed` or `inProgress`.
- The items have the shapes of a live `item/completed`. A turn may hold several `userMessage` items among its
  other items: a message sent into the running turn, and the note sent with a refusal, are user messages too.
- A stopped turn keeps its user message and every item that had completed, and loses the reply being written.
- In a session abc made with plan mode, the Codex turn after a planning turn (one holding a `plan` item) has
  the user message `IMPLEMENT_PLAN`, the sentence Codex gives abc to send when a plan is approved.
"""

from __future__ import annotations

from typing import Any

from agent_bridge.chat.contract import PastTurn, SessionHistory, UserMessage
from agent_bridge.stream_events import StreamEvent

# How many of the newest turns a reopened session shows.
HISTORY_TURNS = 20

# The prompt Codex 0.172.0's `thread/prepareApprovedPlan` gave abc to carry out an approved plan. It is
# matched by its text: Codex marks the user message no other way.
IMPLEMENT_PLAN = "Implement the plan."
PLAN_APPROVED = "You approved the plan."

# The item types shown, each as `item_events` shapes it live. Any other type is skipped.
_SHOWN = frozenset({"agentMessage", "reasoning", "plan", "commandExecution", "mcpToolCall", "fileChange",
                    "webSearch", "contextCompaction"})
# Steps that have a start and a result: one still in progress is shown as started, and the screen closes it
# with its turn, as it closes a step a live turn left open.
_OPEN_WHILE_IN_PROGRESS = frozenset({"commandExecution", "mcpToolCall", "webSearch"})
_STATUS = {"completed": "completed", "interrupted": "interrupted", "failed": "failed",
           "inProgress": "interrupted"}  # a turn still in progress in a saved thread did not end here


def history_event(result: Any) -> SessionHistory | None:
    """The event for one `thread/turns/list` reply, oldest turn first, or None when there is nothing to show.
    Raises nothing for a reply of an unexpected shape: what cannot be read is left out."""
    if not isinstance(result, dict):
        return None
    data = result.get("data")
    raw_turns = [t for t in data if isinstance(t, dict)] if isinstance(data, list) else []
    raw_turns.reverse()  # Codex lists the newest first
    turns: list[PastTurn] = []
    after_plan = False  # the turn before this one, in the page, ended its planning with a plan item
    for raw in raw_turns:
        items = [i for i in raw.get("items") or () if isinstance(i, dict)] if isinstance(raw.get("items"), list) else []
        entries = _entries(items, after_plan)
        status, error = _ending(raw)
        if entries or status != "completed":
            turns.append(PastTurn(tuple(entries), status, error))  # type: ignore[arg-type]
        after_plan = any(i.get("type") == "plan" and (_text(i.get("text")) or "").strip() for i in items)
    older = bool(result.get("nextCursor"))
    if not turns:
        return SessionHistory((), older=True) if older else None
    return SessionHistory(tuple(turns), older=older)


def _entries(items: list[dict[str, Any]], after_plan: bool) -> list[StreamEvent | UserMessage]:
    from agent_bridge.chat.codex import item_events  # codex.py imports this module

    entries: list[StreamEvent | UserMessage] = []
    first_user = True
    for item in items:
        itype = item.get("type")
        if itype == "userMessage":
            text = _user_text(item.get("content"))
            if first_user and after_plan and text.strip() == IMPLEMENT_PLAN:
                # Not something the user typed: the plan before it was approved (see the module docstring).
                entries.append(StreamEvent("notice", text=PLAN_APPROVED, item_id=_text(item.get("id")),
                                           raw_type="history:plan_approved"))
            elif text.strip():
                entries.append(UserMessage(text))
            first_user = False
            continue
        if itype not in _SHOWN:
            continue
        started = itype in _OPEN_WHILE_IN_PROGRESS and item.get("status") == "inProgress"
        entries.extend(item_events("item/started" if started else "item/completed", item))
    return entries


def _ending(turn: dict[str, Any]) -> tuple[str, str | None]:
    error = turn.get("error")
    message = _text(error.get("message")) if isinstance(error, dict) else _text(error) if error else None
    status = _STATUS.get(str(turn.get("status")), "failed" if message else "completed")
    return status, (message or "The turn failed.") if status == "failed" else None


def _user_text(content: Any) -> str:
    """The text of a user message: its text parts, one after the other. A part of another kind (an image) is
    not shown; none was recorded in a history."""
    if isinstance(content, str):
        return content
    parts = [c.get("text") for c in content if isinstance(c, dict) and c.get("type") == "text"] \
        if isinstance(content, list) else []
    return "\n".join(p for p in parts if isinstance(p, str))


def _text(value: Any) -> str | None:
    if value is None:
        return None
    return value if isinstance(value, str) else str(value)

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
- A compaction (`thread/compact/start`) is a turn of its own holding only a `contextCompaction` item, with no
  text. It is shown as the one line `COMPACTED`.

How much is shown. The screen draws a history one row at a time, and a long one is slow (about 2.5 s for 220
rows, 28 s for 1220, measured headless). So the newest whole turns are kept while their entries add up to no
more than `HISTORY_ENTRIES`, never more than `HISTORY_TURNS` and always at least the newest turn; `older` is
true whenever a turn of the page was left out or the page has a `nextCursor`. A newest turn that alone holds
more entries than the limit keeps its first entry when that is a user message, then one line saying how many
of its earlier steps are not shown (`STEPS_LEFT_OUT`), then its newest entries, so that the user message and
the newest entries make the limit.
"""

from __future__ import annotations

from typing import Any

from agent_bridge.chat.contract import PastTurn, SessionHistory, UserMessage
from agent_bridge.stream_events import StreamEvent

# How many of the newest turns a reopened session reads and at most shows, and how many entries those turns may
# hold in all (see How much is shown).
HISTORY_TURNS = 20
HISTORY_ENTRIES = 200
STEPS_LEFT_OUT = "{count} earlier steps of this turn are not shown."
COMPACTED = "The conversation was compacted here."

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
    kept = _newest(turns)
    older = bool(result.get("nextCursor")) or len(kept) < len(turns)
    if not kept:
        return SessionHistory((), older=True) if older else None
    return SessionHistory(tuple(kept), older=older)


def _newest(turns: list[PastTurn]) -> list[PastTurn]:
    """The newest whole turns whose entries add up to no more than `HISTORY_ENTRIES`, at most `HISTORY_TURNS`
    of them and at least the newest one, cut down when it alone is over the limit (`_cut`). Oldest first."""
    if not turns:
        return []
    kept = [_cut(turns[-1])]
    total = len(turns[-1].entries)
    for turn in reversed(turns[:-1]):
        if len(kept) >= HISTORY_TURNS or total + len(turn.entries) > HISTORY_ENTRIES:
            break
        kept.append(turn)
        total += len(turn.entries)
    kept.reverse()
    return kept


def _cut(turn: PastTurn) -> PastTurn:
    """A turn with more entries than `HISTORY_ENTRIES`: its first entry when it is a user message, a line saying
    how many earlier steps are not shown, and its newest entries, the user message and those making the limit.
    A turn within the limit is returned as it is."""
    entries = turn.entries
    if len(entries) <= HISTORY_ENTRIES:
        return turn
    head = entries[:1] if isinstance(entries[0], UserMessage) else ()
    tail = entries[len(entries) - (HISTORY_ENTRIES - len(head)):]
    left_out = len(entries) - len(head) - len(tail)
    line = StreamEvent("notice", text=STEPS_LEFT_OUT.format(count=left_out), raw_type="history:left_out")
    return PastTurn((*head, line, *tail), turn.status, turn.error)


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
        if itype == "contextCompaction":
            entries.append(StreamEvent("notice", text=COMPACTED, item_id=_text(item.get("id")),
                                       raw_type="history:compacted"))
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

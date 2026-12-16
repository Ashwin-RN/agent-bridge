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

Sub-agents. A sub-agent's start is one step line, the first item that names its thread (`spawn_line_shown`): a
thread named by both a `spawnAgent` and a `subAgentActivity` is not shown twice. A `spawnAgent` that failed is no
line and no sub-agent, as live (`spawn_threads`). `saved_sub_agents` reads the same page for each sub-agent's label
and model, so `codex_children.py` can give one its row when it is given work again; a sub-agent started in a turn
older than the page is not read.

Reviews. Codex saves one review (`review/start`) as two turns, the first followed by the second, where the
second turn's id is the id `review/start` answered with and both name it as `rootTurnId`. The first holds the
prompt Codex wrote itself as a `userMessage`, then the reviewer's steps, and is `interrupted` even when the review
completed. The second holds an `enteredReviewMode` item (its `review` the label, such as "current changes"), an
`exitedReviewMode` item (its `review` the review's text) and an `agentMessage` with the same text, `completed`; or,
for a stopped review recorded with the `summary` view, only the `agentMessage` "Review was interrupted. ..." and
`interrupted`. Two turns next to each other are read as one review only when all of this holds (`_review_pair`):
the second's `rootTurnId` is its own id and the first's is the second's id; the first is `interrupted` and holds
exactly one `userMessage`, as its first item; the second holds no `userMessage` and only items of the three kinds
above; a `completed` second holds exactly one `enteredReviewMode` and one `exitedReviewMode`, an `interrupted` one
at most one of each. Such a pair is one past turn (`_review_turn`): the line `REVIEW_RAN` with the label (or
`REVIEW_RAN_BARE` when the page has none), the first turn's steps, the review's text once (as the live turn shows
it, `codex_review.ReviewText`), and the second turn's ending, so a completed review is not marked stopped. Any
other shape is shown turn by turn as before. The pair is read before the page is cut to `HISTORY_ENTRIES`, so the
cut keeps or drops it whole. The newest 20 turns can split a pair only one way: the second on the page and the
first not; the second is then shown on its own (its message, no line, its own ending).

How much is shown. The screen draws a history one row at a time, and a long one is slow (about 2.5 s for 220
rows, 28 s for 1220, measured headless). So the newest whole turns are kept while their entries add up to no
more than `HISTORY_ENTRIES`, never more than `HISTORY_TURNS` and always at least the newest turn; `older` is
true whenever a turn of the page was left out or the page has a `nextCursor`. A newest turn that alone holds
more entries than the limit keeps its first entry when that is a user message, then one line saying how many
of its earlier steps are not shown (`STEPS_LEFT_OUT`), then its newest entries, so that the user message and
the newest entries make the limit.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from agent_bridge.chat.codex_children import Saved, label_of, spawn_line_shown, spawn_threads, task_label
from agent_bridge.chat.contract import PastTurn, SessionHistory, UserMessage
from agent_bridge.chat.images import MARK_RE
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

# A review's two saved turns, read as one (see Reviews): the line it opens with, with the label Codex gave the
# review when the page holds it, and the item types the second turn may hold.
REVIEW_RAN = "You ran /review ({label})."
REVIEW_RAN_BARE = "You ran /review."
_REVIEW_ITEMS = frozenset({"enteredReviewMode", "exitedReviewMode", "agentMessage"})

# The item types shown, each as `item_events` shapes it live. Any other type is skipped. A `subAgentActivity` that
# started one of Codex's own sub-agents is one step line with its label and model, and so is a `collabAgentToolCall`
# of `spawnAgent` (the older collaboration items, as the NVIDIA route saves them); a `wait`, a `sendInput` and any
# other tool add nothing. The sub-agent's own work is in its own thread, and is not read.
_SHOWN = frozenset({"agentMessage", "reasoning", "plan", "commandExecution", "mcpToolCall", "fileChange",
                    "webSearch", "contextCompaction", "subAgentActivity", "collabAgentToolCall"})
# Steps that have a start and a result: one still in progress is shown as started, and the screen closes it
# with its turn, as it closes a step a live turn left open.
_OPEN_WHILE_IN_PROGRESS = frozenset({"commandExecution", "mcpToolCall", "webSearch"})
_STATUS = {"completed": "completed", "interrupted": "interrupted", "failed": "failed",
           "inProgress": "interrupted"}  # a turn still in progress in a saved thread did not end here
# An image part of a user message, as a live `userMessage` item was recorded with it (Codex 0.172.0), is shown as
# `IMAGE` in its place.
_IMAGE_PARTS = frozenset({"localImage"})
IMAGE = "[Image]"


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
    spawned: dict[str, str] = {}  # the sub-agents whose step line is shown, as `spawn_line_shown` keeps them
    index = 0
    while index < len(raw_turns):
        raw = raw_turns[index]
        if index + 1 < len(raw_turns) and _review_pair(raw, raw_turns[index + 1]):
            # The two saved turns of one review (see Reviews) are one past turn, read before any cut is made.
            turns.append(_review_turn(raw, raw_turns[index + 1]))
            after_plan = False
            index += 2
            continue
        items = _items(raw)
        entries = _entries(items, after_plan, spawned)
        status, error = _ending(raw)
        if entries or status != "completed":
            turns.append(PastTurn(tuple(entries), status, error))  # type: ignore[arg-type]
        after_plan = any(i.get("type") == "plan" and (_text(i.get("text")) or "").strip() for i in items)
        index += 1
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


def _items(raw: dict[str, Any]) -> list[dict[str, Any]]:
    items = raw.get("items")
    return [i for i in items if isinstance(i, dict)] if isinstance(items, list) else []


def _review_pair(first: dict[str, Any], second: dict[str, Any]) -> bool:
    """Whether two turns, oldest first and next to each other on the page, are the two saved turns of one review
    exactly as the recordings show them (see Reviews). Anything else is not a review."""
    review_id = _text(second.get("id"))
    if not review_id or _text(first.get("id")) in (None, review_id):
        return False
    if first.get("rootTurnId") != review_id or second.get("rootTurnId") != review_id:
        return False
    if first.get("status") != "interrupted" or second.get("status") not in ("completed", "interrupted"):
        return False
    first_items, second_items = _items(first), _items(second)
    users = [i for i in first_items if i.get("type") == "userMessage"]
    if len(users) != 1 or not first_items or first_items[0] is not users[0]:
        return False
    kinds = [i.get("type") for i in second_items]
    if not kinds or any(kind not in _REVIEW_ITEMS for kind in kinds):
        return False
    entered, exited = kinds.count("enteredReviewMode"), kinds.count("exitedReviewMode")
    if second.get("status") == "completed":
        return entered == 1 and exited == 1
    return entered <= 1 and exited <= 1


def _review_turn(first: dict[str, Any], second: dict[str, Any]) -> PastTurn:
    """One review as one past turn: the line that it ran and of what, the first turn's steps without the prompt
    Codex wrote, and the review's text once, read as the live turn reads it (`ReviewText`); then the second
    turn's ending."""
    from agent_bridge.chat.codex_review import ReviewText

    second_items = _items(second)
    label = next((_text(i.get("review")) for i in second_items if i.get("type") == "enteredReviewMode"), None)
    line = REVIEW_RAN.format(label=label.strip()) if label and label.strip() else REVIEW_RAN_BARE
    entries: list[StreamEvent | UserMessage] = [
        StreamEvent("notice", text=line, item_id=_text(second.get("id")), raw_type="history:review")]
    entries.extend(_entries([i for i in _items(first) if i.get("type") != "userMessage"], False))
    status, error = _ending(second)
    text = ReviewText()
    for item in second_items:
        if item.get("type") == "exitedReviewMode":
            text.exited(_text(item.get("review")) or "", _text(item.get("id")))
        elif item.get("type") == "agentMessage":
            held = text.before_message(_text(item.get("text")) or "")
            if held is not None:
                entries.append(StreamEvent("notice", text=held[0], item_id=held[1], raw_type="history:review"))
            entries.extend(_entries([item], False))
    held = text.at_end()
    if held is not None:
        entries.append(StreamEvent("message" if status == "completed" else "notice", text=held[0], item_id=held[1],
                                   raw_type="history:review"))
    return PastTurn(tuple(entries), status, error)  # type: ignore[arg-type]


def saved_sub_agents(result: Any) -> dict[str, Saved]:
    """The sub-agents the saved turns of one `thread/turns/list` reply started, by thread: each one's path, label
    and model as the item that started it names them. When both shapes name one, in either order, it is read as
    the `subAgentActivity` names it, its path and label, and each part that item leaves empty is the
    `spawnAgent`'s, its model among them; it keeps `null_answers` then (NVIDIA's model writes its answer with phase
    null). A failed `spawnAgent` started none (`spawn_threads`). The page's turns only, whether or not they are
    shown. Raises nothing for a reply of an unexpected shape."""
    data = result.get("data") if isinstance(result, dict) else None
    saved: dict[str, Saved] = {}
    for raw in data if isinstance(data, list) else []:
        if not isinstance(raw, dict):
            continue
        for item in _items(raw):
            named = spawn_threads(item)
            if named is None:
                continue
            shape, threads = named
            model = _text(item.get("model")) or None
            for thread in threads:
                old = saved.get(thread)
                if shape == "native":
                    path = _text(item.get("agentPath")) or ""
                    if old is None:
                        saved[thread] = Saved(path, label_of(path), model, False)
                    else:
                        saved[thread] = Saved(path or old.path, label_of(path) if path else old.label,
                                              model or old.model, False, old.collab or old.null_answers)
                elif old is None:
                    saved[thread] = Saved("", task_label(item.get("prompt")), model, True)
                elif not old.collab:  # the native item came first: its metadata stands, filled where empty
                    saved[thread] = replace(old, model=old.model or model, null_answers=True)
    return saved


def _entries(items: list[dict[str, Any]], after_plan: bool,
             spawned: dict[str, str] | None = None) -> list[StreamEvent | UserMessage]:
    from agent_bridge.chat.codex import item_events  # codex.py imports this module

    entries: list[StreamEvent | UserMessage] = []
    spawned = {} if spawned is None else spawned
    first_user = True
    for item in items:
        itype = _text(item.get("type"))  # a list or an object here is an unknown kind, never a crash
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
        if itype not in _SHOWN or (itype == "collabAgentToolCall" and item.get("tool") != "spawnAgent"):
            continue
        if itype == "contextCompaction":
            entries.append(StreamEvent("notice", text=COMPACTED, item_id=_text(item.get("id")),
                                       raw_type="history:compacted"))
            continue
        started = itype in _OPEN_WHILE_IN_PROGRESS and item.get("status") == "inProgress"
        events = item_events("item/started" if started else "item/completed", item)
        if events and not spawn_line_shown(spawned, item):
            continue  # its sub-agent's step line came from the other shape of item already, as live
        entries.extend(events)
    return entries


def _ending(turn: dict[str, Any]) -> tuple[str, str | None]:
    error = turn.get("error")
    message = _text(error.get("message")) if isinstance(error, dict) else _text(error) if error else None
    status = _STATUS.get(str(turn.get("status")), "failed" if message else "completed")
    return status, (message or "The turn failed.") if status == "failed" else None


def _user_text(content: Any) -> str:
    """The text of a user message: its text parts, one after the other, and `IMAGE` in the place of each image
    part (`localImage`, the shape a live `userMessage` item was recorded with), so that a message of images alone
    is still shown. A text that holds abc's own marks (`[Image #1]`) shows them, and no `IMAGE` beside them."""
    if isinstance(content, str):
        return content
    pieces: list[tuple[bool, str]] = []  # (an image, the piece's text)
    for part in content if isinstance(content, list) else []:
        if not isinstance(part, dict):
            continue
        if part.get("type") == "text" and isinstance(part.get("text"), str):
            pieces.append((False, part["text"]))
        elif _text(part.get("type")) in _IMAGE_PARTS:
            pieces.append((True, IMAGE))
    texts = "\n".join(piece for image, piece in pieces if not image)
    if not any(image for image, _ in pieces) or MARK_RE.search(texts):
        return texts
    shown = ""
    for index, (image, piece) in enumerate(pieces):
        if index:
            shown += " " if image or pieces[index - 1][0] else "\n"
        shown += piece
    return shown


def _text(value: Any) -> str | None:
    if value is None:
        return None
    return value if isinstance(value, str) else str(value)

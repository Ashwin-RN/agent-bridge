"""abc's NVIDIA route: Codex's own sub-agents named with `collabAgentToolCall` items, when a switch of session waits
for work given to one that has not started it, when the item that would make one known or give it work failed, and
one a `spawnAgent` made known that a `subAgentActivity` then names.

Every test plays a variant of a recording of `tests/fixtures/chat/nvidia/` through `tests/rpc_standin.py` and the
real adapter; none starts the real CLI or calls NVIDIA. Each variant is composed in memory, its test says how, and
none is an order Codex was seen to play. No recording has a failed `spawnAgent` or `sendInput`: their status
`failed` is written here.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest
from test_chat_codex import _of, until
from test_chat_codex_sessions import _usage
from test_chat_nvidia import THREAD, NvSession, _steps
from test_chat_nvidia_children import FIRST, SECOND_TURN, _moved, _tasks, _tool, _where
from test_chat_nvidia_children_late import (
    SAVED,
    _asked,
    _native_items,
    _reopened_and_given_work,
    _seen,
    _stopped_main,
    _with_native,
)

from agent_bridge.chat import codex as codex_adapter
from agent_bridge.chat.contract import Busy, Notice, SessionHistory, TaskAnswer, TaskUpdated, TurnEnded

OTHER = "00000000-0000-7000-8000-000000000098"  # a session id no recording has


@pytest.fixture
def short_holds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(codex_adapter, "HOLD_SECONDS", 1.0, raising=False)


def _gate(ask: int) -> list[dict[str, Any]]:
    piece = copy.deepcopy(_usage())
    piece[0]["msg"]["id"] = piece[1]["msg"]["id"] = ask
    return piece


def _failed(step: dict[str, Any]) -> dict[str, Any]:
    step = copy.deepcopy(step)
    step["msg"]["params"]["item"]["status"] = "failed"
    return step


async def _switches_refused(s: NvSession, line: str) -> None:
    before = len(s.written())
    for call in (s.orch.new_session(), s.orch.open_session(OTHER)):
        with pytest.raises(Busy) as refused:
            await call
        assert str(refused.value) == line
    assert len(s.written()) == before


# --- work given to a sub-agent that has not started it --------------------------------------------------------------


def _stop_held_behind_a_gate() -> list[dict[str, Any]]:
    """`kids_more` up to the `sendInput` that gives its sub-agent a second task; Stop as `kids_stop` recorded it for
    the main turn; a gate; then the sub-agent's second `turn/started`, and its interrupt, reply and interrupted end
    as `kids_stop` recorded them for its first sub-agent (turn id made the second run's)."""
    more, stop = _steps("kids_more"), _steps("kids_stop")
    given = _tool(more, "item/completed", "sendInput")
    child = _where(stop, "turn/interrupt", FIRST, direction="out")
    first_turn = stop[_where(stop, "turn/started", FIRST)]["msg"]["params"]["turn"]["id"]
    child_stop = _asked(stop, child, 9202) + copy.deepcopy([stop[_where(stop, "turn/completed", FIRST)]])
    return (copy.deepcopy(more[: given + 1]) + _stopped_main(stop, 9201) + _gate(9401)
            + copy.deepcopy([more[_where(more, "turn/started", FIRST, n=1)]])
            + _moved(child_stop, first_turn, SECOND_TURN))


async def test_a_stop_held_for_work_a_sub_agent_has_not_started_holds_a_switch_back(tmp_path: Path) -> None:
    from agent_bridge.chat.codex import WORK_PENDING  # here: the line is new

    s = NvSession(tmp_path, _stop_held_behind_a_gate())
    await s.ready()
    await s.orch.send("go")
    await until(lambda: _seen(s, "item/completed", "sendInput"))
    await s.orch.interrupt()
    await s.until(lambda e: isinstance(e, TurnEnded))
    await _switches_refused(s, WORK_PENDING)  # a switch now would drop the stop held for that run
    assert WORK_PENDING == "A sub-agent was given work and has not started it yet. Wait for it to start, then try again."
    await s.orch.refresh_usage()  # its run starts, and is stopped
    await s.until(lambda e: isinstance(e, TaskUpdated) and e.task_id == FIRST and e.state == "stopped")
    assert s.params("turn/interrupt")[-1] == {"threadId": FIRST, "turnId": SECOND_TURN}
    assert s.records("mismatch") == []
    await s.close()


def _given_work_never_started() -> list[dict[str, Any]]:
    """`kids_more` up to the `sendInput` that gives its sub-agent a second task, then the main turn's end; the
    sub-agent's second run never starts."""
    more = _steps("kids_more")
    given = _tool(more, "item/completed", "sendInput")
    return copy.deepcopy(more[: given + 1] + [more[_where(more, "turn/completed", THREAD)]])


async def test_work_a_sub_agent_never_starts_stops_holding_a_switch_after_the_bound_with_one_line(
        tmp_path: Path, short_holds: None) -> None:
    from agent_bridge.chat.codex import WORK_PENDING
    from agent_bridge.chat.codex_children import WORK_NOT_STARTED  # here: the line is new

    s = NvSession(tmp_path, _given_work_never_started())
    await s.ready()
    await s.turn("go")
    await _switches_refused(s, WORK_PENDING)
    got = await s.until(lambda e: isinstance(e, Notice), timeout=5)
    title = f"Carson ({_tasks(s.events, FIRST)[0].label})"
    assert got and got[-1] == Notice(WORK_NOT_STARTED.format(title=title))
    assert WORK_NOT_STARTED.format(title="Carson (alpha)") == (
        "Carson (alpha) has not started the work it was given, so /clear and /resume no longer wait for it.")
    await s.orch.new_session()  # no longer held back
    await until(lambda: len(s.params("thread/start")) == 2)
    await s.close()


# --- items that failed ----------------------------------------------------------------------------------------------


def _spawn_failed() -> list[dict[str, Any]]:
    """`kids` with its `spawnAgent`'s `item/completed` given the status `failed` (its thread left in
    `receiverThreadIds`), abc's `thread/read` of the sub-agent cut, and the sub-agent's lines and the main turn's
    rest as recorded."""
    kids = _steps("kids")
    spawned = _tool(kids, "item/completed", "spawnAgent")
    read = _where(kids, "thread/read", direction="out")
    return copy.deepcopy(kids[:spawned]) + [_failed(kids[spawned])] + copy.deepcopy(
        [st for i, st in enumerate(kids[spawned + 1:], start=spawned + 1) if i not in (read, read + 1)])


async def test_a_spawn_that_failed_makes_no_sub_agent_known(tmp_path: Path) -> None:
    s = NvSession(tmp_path, _spawn_failed())
    await s.ready()
    events = await s.turn("go")
    assert events[-1].status == "completed"
    assert _tasks(s.events, FIRST) == [] and not _of(s.events, TaskAnswer)
    assert not s.params("thread/read")
    await s.close()


def _saved_given_work_that_failed() -> list[dict[str, Any]]:
    """`_reopened_and_given_work` (`kids_reopen`, then a turn whose `sendInput` names the sub-agent its saved turn
    spawned) with that `sendInput`'s `item/completed` given the status `failed`, the sub-agent's run cut, and the
    main turn's end."""
    steps = _reopened_and_given_work()
    given = _tool(steps, "item/completed", "sendInput")
    end = _where(steps, "turn/completed", THREAD, n=-1)
    return steps[:given] + [_failed(steps[given])] + [steps[end]]


async def test_work_given_to_a_saved_sub_agent_that_failed_makes_it_known_to_no_row(tmp_path: Path) -> None:
    s = NvSession(tmp_path, _saved_given_work_that_failed())
    await s.start(resume=THREAD)
    await s.until(lambda e: isinstance(e, SessionHistory))
    events = await s.turn("again")
    assert events[-1].status == "completed"
    assert _tasks(s.events, SAVED) == []
    await s.close()


def _known_given_work_that_failed() -> list[dict[str, Any]]:
    """`kids_more` up to the `sendInput` that gives its sub-agent a second task, that item's `item/completed` given
    the status `failed`, then the main turn's end."""
    more = _steps("kids_more")
    given = _tool(more, "item/completed", "sendInput")
    return copy.deepcopy(more[:given]) + [_failed(more[given])] + copy.deepcopy(
        [more[_where(more, "turn/completed", THREAD)]])


async def test_work_given_to_a_sub_agent_that_failed_holds_no_switch_back(tmp_path: Path) -> None:
    s = NvSession(tmp_path, _known_given_work_that_failed())
    await s.ready()
    await s.turn("go")
    await s.orch.new_session()  # nothing is waited for: the item failed
    await until(lambda: len(s.params("thread/start")) == 2)
    await s.close()


# --- a sub-agent a spawnAgent made known that a subAgentActivity then names ----------------------------------------


async def test_a_spawned_sub_agent_a_native_item_then_names_still_answers_with_its_message_of_no_phase(
        tmp_path: Path) -> None:
    """`kids` with `_native_items` for its sub-agent put right after the `spawnAgent` that started it: its run's
    message has phase null, as NVIDIA's model writes it."""
    rec = _steps("kids")
    at = _tool(rec, "item/completed", "spawnAgent")
    s = NvSession(tmp_path, copy.deepcopy(rec[: at + 1]) + _native_items(FIRST) + copy.deepcopy(rec[at + 1:]))
    await s.ready()
    await s.turn("go")
    answers = _of(s.events, TaskAnswer)
    assert [(a.task_id, a.label) for a in answers] == [(FIRST, "first")]
    assert answers[0].text.strip()
    assert [t.state for t in _tasks(s.events, FIRST)][-1] == "finished"
    assert s.records("mismatch") == []
    await s.close()



def _reopened_mixed_and_given_work() -> list[dict[str, Any]]:
    """`_reopened_and_given_work` with its history page as `_with_native` makes it: the saved turn's `spawnAgent`
    followed by a `subAgentActivity` for the same sub-agent."""
    steps = _reopened_and_given_work()
    listed = _where(steps, "thread/turns/list", direction="out")
    reply = next(i for i in range(listed + 1, len(steps)) if steps[i]["dir"] == "in"
                 and "method" not in steps[i]["msg"] and steps[i]["msg"].get("id") == steps[listed]["msg"]["id"])
    steps[reply]["msg"]["result"] = _with_native(steps[reply]["msg"]["result"])
    return steps


async def test_a_saved_sub_agent_of_both_shapes_given_work_again_still_answers_with_its_message_of_no_phase(
        tmp_path: Path) -> None:
    s = NvSession(tmp_path, _reopened_mixed_and_given_work())
    await s.start(resume=THREAD)
    await s.until(lambda e: isinstance(e, SessionHistory))
    await s.orch.send("again")
    await s.until(lambda e: isinstance(e, TaskUpdated) and e.task_id == SAVED and e.state == "finished")
    assert [(a.task_id, a.text) for a in _of(s.events, TaskAnswer)] == [(SAVED, "beta")]
    await s.close()

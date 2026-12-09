"""abc's NVIDIA route, part 3 continued: Codex's own sub-agents when the lines come in an order the recordings do not
hold, and a sub-agent of a reopened session given work again.

Every test plays a variant of a recording of `tests/fixtures/chat/nvidia/` (and, for a `subAgentActivity` item, of
`tests/fixtures/chat/codex/`) through `tests/rpc_standin.py` and the real adapter; none starts the real CLI or calls
NVIDIA. The variants are composed in memory, each test says how, and none is an order Codex was seen to play.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

from test_chat_codex import _of, until
from test_chat_codex import _steps as _codex_steps
from test_chat_nvidia import MODEL, THREAD, NvSession, _steps
from test_chat_nvidia_children import (
    ALPHA,
    FIRST,
    FIRST_TURN,
    MAIN_TURN,
    SECOND,
    SECOND_TURN,
    _moved,
    _msg,
    _notices,
    _reply_at,
    _tasks,
    _thread,
    _tool,
    _when_running,
    _where,
    _written,
)

from agent_bridge.chat.codex import TELL_STOPPED
from agent_bridge.chat.codex_history import history_event
from agent_bridge.chat.contract import SessionHistory, TaskAnswer, TaskUpdated, TurnEnded

LATER = "00000000-0000-7000-8000-000000000090"  # the Codex turn id of a later abc turn, made up
SAVED = "00000000-0000-7000-8000-000000000007"  # the sub-agent `kids_reopen`'s saved turn spawned


def _seen(s: NvSession, method: str, tool: str) -> bool:
    """Whether abc has read a main-thread line `method` of a `collabAgentToolCall` with `tool`."""
    return any(d == "in" and m.get("method") == method and isinstance(m.get("params"), dict)
               and m["params"].get("item", {}).get("tool") == tool for d, m in s.wire)


def _asked(steps: list[dict[str, Any]], at: int, ask: int) -> list[dict[str, Any]]:
    """The call at `at` and its recorded reply, both given the id `ask`, so no other call of the variant has it."""
    piece = copy.deepcopy([steps[at], steps[_reply_at(steps, at)]])
    piece[0]["msg"]["id"] = piece[1]["msg"]["id"] = ask
    return piece


def _stopped_main(stop: list[dict[str, Any]], ask: int) -> list[dict[str, Any]]:
    """`kids_stop`'s interrupt of the main turn, its reply and the main turn's interrupted end."""
    at = _where(stop, "turn/interrupt", THREAD, direction="out")
    return _asked(stop, at, ask) + copy.deepcopy([stop[_where(stop, "turn/completed", THREAD)]])


def _later_turn(kids: list[dict[str, Any]], ask: int) -> list[dict[str, Any]]:
    """`kids`' `turn/start`, its reply and the main `turn/started`, as a later abc turn (Codex turn `LATER`)."""
    start = _where(kids, "turn/start", direction="out")
    return _moved(_asked(kids, start, ask) + copy.deepcopy([kids[_where(kids, "turn/started", THREAD)]]),
                  MAIN_TURN, LATER)


# --- Stop and work that starts after the stopped turn has ended (finding 1) ----------------------------------------


def _stopped_while_given_work() -> list[dict[str, Any]]:
    """`kids_more` up to the `sendInput` that gives its sub-agent a second task, whose run has not started yet; then
    Stop as `kids_stop` recorded it for the main turn; then the sub-agent's second `turn/started`, and its interrupt,
    reply and interrupted end as `kids_stop` recorded them for its first sub-agent (turn id made ...11)."""
    more, stop = _steps("kids_more"), _steps("kids_stop")
    given = _tool(more, "item/completed", "sendInput")
    child = _where(stop, "turn/interrupt", FIRST, direction="out")
    child_stop = _asked(stop, child, 9202) + copy.deepcopy([stop[_where(stop, "turn/completed", FIRST)]])
    return (copy.deepcopy(more[: given + 1]) + _stopped_main(stop, 9201)
            + copy.deepcopy([more[_where(more, "turn/started", FIRST, n=1)]])
            + _moved(child_stop, FIRST_TURN, SECOND_TURN))


async def test_stop_between_more_work_and_its_run_stops_the_run_when_it_starts(tmp_path: Path) -> None:
    s = NvSession(tmp_path, _stopped_while_given_work())
    await s.ready()
    await s.orch.send("go")
    await until(lambda: _seen(s, "item/completed", "sendInput"))
    await s.orch.interrupt()
    ended = await s.until(lambda e: isinstance(e, TurnEnded))
    assert ended[-1].status == "interrupted"
    await s.until(lambda e: isinstance(e, TaskUpdated) and e.task_id == FIRST and e.state == "stopped")
    assert s.params("turn/interrupt") == [{"threadId": THREAD, "turnId": MAIN_TURN},
                                          {"threadId": FIRST, "turnId": SECOND_TURN}]
    assert [t.state for t in _tasks(s.events, FIRST)][-2:] == ["progress", "stopped"]
    assert s.records("mismatch") == []
    await s.close()


def _spawned_late() -> list[dict[str, Any]]:
    """`kids` up to the `spawnAgent`'s `item/started`; Stop as `kids_stop` recorded it for the main turn; a later abc
    turn (`_later_turn`); only then the `spawnAgent`'s `item/completed`, which names the stopped Codex turn; the
    sub-agent's first `turn/started`; abc's `thread/read` of it and the interrupt of its turn, with `kids`' and
    `kids_stop`'s replies; its interrupted end as `kids_stop` recorded it; and `kids`' main end, for the later
    turn."""
    kids, stop = _steps("kids"), _steps("kids_stop")
    read = _asked(kids, _where(kids, "thread/read", direction="out"), 9213)
    interrupt = _asked(stop, _where(stop, "turn/interrupt", FIRST, direction="out"), 9214)
    return (copy.deepcopy(kids[: _tool(kids, "item/started", "spawnAgent") + 1]) + _stopped_main(stop, 9211)
            + _later_turn(kids, 9212) + copy.deepcopy([kids[_tool(kids, "item/completed", "spawnAgent")],
                                                       kids[_where(kids, "turn/started", FIRST)]])
            + [read[0], interrupt[0], read[1], interrupt[1]]
            + copy.deepcopy([stop[_where(stop, "turn/completed", FIRST)]])
            + _moved([kids[_where(kids, "turn/completed", THREAD)]], MAIN_TURN, LATER))


async def test_a_spawn_that_completes_after_its_turn_was_stopped_is_that_turns_and_is_stopped(tmp_path: Path) -> None:
    """The item names the stopped Codex turn while a later turn is open: it is the stopped turn's sub-agent."""
    s = NvSession(tmp_path, _spawned_late())
    await s.ready()
    await s.orch.send("first")
    await until(lambda: _seen(s, "item/started", "spawnAgent"))
    await s.orch.interrupt()
    ended = await s.until(lambda e: isinstance(e, TurnEnded))
    assert ended[-1].status == "interrupted"
    await s.orch.send("second")
    await s.until(lambda e: isinstance(e, TaskUpdated) and e.task_id == FIRST and e.state == "stopped")
    assert s.params("turn/interrupt") == [{"threadId": THREAD, "turnId": MAIN_TURN},
                                          {"threadId": FIRST, "turnId": FIRST_TURN}]
    later = await s.until(lambda e: isinstance(e, TurnEnded))
    assert later[-1].status == "completed"  # the later turn was not stopped
    assert s.records("mismatch") == []
    await s.close()


# --- a sub-agent of a reopened session given work again (finding 4) ------------------------------------------------


def _reopened_and_given_work() -> list[dict[str, Any]]:
    """`kids_reopen` (`--resume` of the session `kids` made, whose saved turn spawned the sub-agent `SAVED`), then a
    new turn (`kids_more`'s `turn/start`, reply and `turn/started`, Codex turn `LATER`) in which `kids_more`'s
    `sendInput` gives that sub-agent its second task; then the sub-agent's lines of that run as `kids_more`
    recorded them, abc's `thread/read` of it at its `turn/started` with `kids_more`'s reply; and `kids_more`'s main
    end, for the new turn. `kids_more`'s sub-agent is made `SAVED` throughout (its first turn, which had that id in
    `kids_more`, is not used)."""
    reopen, more = _steps("kids_reopen"), _steps("kids_more")
    given = _tool(more, "item/completed", "sendInput")
    run_start = _where(more, "turn/started", FIRST, n=1)
    run_end = _where(more, "turn/completed", FIRST, n=1)
    turn = _later_turn(more, 9221)
    work = [st for st in more[given + 1: run_end + 1] if st["dir"] == "in" and _thread(st) == FIRST]
    at = next(i for i, st in enumerate(work) if st is more[run_start])
    read = _asked(more, _where(more, "thread/read", direction="out"), 9222)
    given_work = _moved(copy.deepcopy([more[_tool(more, "item/started", "sendInput")], more[given]]), MAIN_TURN, LATER)
    run = copy.deepcopy(work[: at + 1]) + read + copy.deepcopy(work[at + 1:])
    return (copy.deepcopy(reopen) + turn + _moved(given_work + run, FIRST, SAVED)
            + _moved([more[_where(more, "turn/completed", THREAD)]], MAIN_TURN, LATER))


async def test_a_sub_agent_of_a_saved_turn_given_work_again_gets_its_row_and_answer(tmp_path: Path) -> None:
    s = NvSession(tmp_path, _reopened_and_given_work())
    await s.start(resume=THREAD)
    await s.until(lambda e: isinstance(e, SessionHistory))
    await s.orch.send("again")
    await s.until(lambda e: isinstance(e, TaskUpdated) and e.task_id == SAVED and e.state == "finished")
    tasks = _tasks(s.events, SAVED)
    assert tasks[0] == TaskUpdated(SAVED, "started", kind="agent", label=ALPHA, backend="codex", model=MODEL,
                                   activity=True)
    assert [t.state for t in tasks][-1] == "finished" and tasks[-1].name == "Carson"
    assert _of(s.events, TaskAnswer) == [TaskAnswer(SAVED, "beta", "Carson", ALPHA)]
    assert s.params("thread/read")[-1] == {"threadId": SAVED, "includeTurns": False}
    await s.until(lambda e: isinstance(e, TurnEnded))
    assert s.records("mismatch") == []
    await s.close()


def test_the_saved_sub_agents_are_read_from_the_history_page_the_native_item_first() -> None:
    """`kids_reopen`'s history page, and the same page with a `subAgentActivity` for the sub-agent put after its
    `spawnAgent` (taken from `child`, its ids made the sub-agent's)."""
    from agent_bridge.chat.codex_history import saved_sub_agents

    reply = _history_reply()
    saved = saved_sub_agents(reply)
    assert list(saved) == [SAVED]
    assert (saved[SAVED].label, saved[SAVED].model, saved[SAVED].collab) == (ALPHA, MODEL, True)
    both = saved_sub_agents(_with_native(reply))
    assert (both[SAVED].path, both[SAVED].label, both[SAVED].collab) == ("/root/first", "first", False)
    assert saved_sub_agents({"data": "not a list"}) == {} and saved_sub_agents(None) == {}


# --- a spawnAgent and a subAgentActivity for one sub-agent (finding 5) ----------------------------------------------


def _native_items(thread: str) -> list[dict[str, Any]]:
    """`child_stop_told`'s two lines of the `subAgentActivity` that started its first sub-agent (`/root/first`),
    naming `thread` instead, with the NVIDIA model and an item id of its own."""
    told = _codex_steps("child_stop_told")
    lines = [st for st in told if _msg(st).get("method") in ("item/started", "item/completed")
             and _msg(st)["params"]["item"]["type"] == "subAgentActivity"][:2]
    lines = copy.deepcopy(lines)
    for line in lines:
        item = line["msg"]["params"]["item"]
        old = item["agentThreadId"]
        item.update({"agentThreadId": thread, "model": MODEL, "id": "call_native"})
        assert old != thread
    return lines


def _history_reply() -> dict[str, Any]:
    reopen = _steps("kids_reopen")
    return copy.deepcopy(reopen[_reply_at(reopen, _where(reopen, "thread/turns/list", direction="out"))]["msg"]["result"])


def _with_native(reply: dict[str, Any]) -> dict[str, Any]:
    reply = copy.deepcopy(reply)
    native = _native_items(SAVED)[1]["msg"]["params"]["item"]
    for turn in reply["data"]:
        items = turn["items"]
        spawn = next((i for i, it in enumerate(items) if it.get("tool") == "spawnAgent"), None)
        if spawn is not None:
            items.insert(spawn + 1, native)
    return reply


async def test_a_spawn_then_a_native_item_for_one_sub_agent_is_one_step_line_and_x_names_its_path(
        tmp_path: Path) -> None:
    """`kids_told` with `_native_items` for its first sub-agent put right after the `spawnAgent` that started it."""
    rec = _steps("kids_told")
    at = _tool(rec, "item/completed", "spawnAgent")
    s = NvSession(tmp_path, copy.deepcopy(rec[: at + 1]) + _native_items(FIRST) + copy.deepcopy(rec[at + 1:]))
    await s.ready()
    await s.orch.send("go")
    await _when_running(s, SECOND)
    await s.orch.stop_task(FIRST)
    await s.until(lambda e: isinstance(e, TurnEnded))
    lines = [n for n in _notices(s.events) if n.startswith("Started")]
    assert len(lines) == 2 and all(n.startswith("Started a sub-agent: ") for n in lines)  # one per sub-agent
    assert _tasks(s.events, FIRST)[-1].label == "first"  # the native item's label, from its path
    line = TELL_STOPPED.format(path="/root/first")
    assert [p["input"][0]["text"] for p in s.params("turn/steer")] == [line]
    assert [p["threadId"] for p in s.params("thread/read")] == [FIRST, SECOND]  # once each
    assert _written(s, "thread/backgroundTerminals/terminate")
    assert s.records("mismatch") == []
    await s.close()


def test_a_saved_spawn_and_native_item_for_one_sub_agent_is_one_step_line() -> None:
    plain = history_event(_history_reply())
    both = history_event(_with_native(_history_reply()))
    assert plain is not None and both is not None

    def lines(history: SessionHistory) -> list[str]:
        return [e.text for turn in history.turns for e in turn.entries if getattr(e, "kind", None) == "notice"]

    assert lines(both) == lines(plain) == [f"Started a sub-agent: {ALPHA} ({MODEL})"]


def _opened_in_the_window_and_given_work() -> list[dict[str, Any]]:
    """Composed on the Codex route as the test of `test_chat_codex_children` that opens a session again does:
    `switch`'s start-up and turn on A, a fresh session B, A opened again in the window (`resume_steer`'s
    `thread/read`, `switch`'s `thread/resume`, `picker`'s history page of A with `kids_reopen`'s saved `spawnAgent`
    put in its newest turn, its sub-agent made `IN_WINDOW`), the unsubscribe, then `switch`'s turn on A with
    `kids_more`'s `sendInput` and the sub-agent's second run (made `IN_WINDOW`, Codex turn the turn's own) put just
    after its `turn/started`, and abc's `thread/read` of it at its `turn/started` with `kids_more`'s reply."""
    from test_chat_codex_children import _where as _codex_where
    from test_chat_codex_resume import _read_piece
    from test_chat_codex_sessions import Picker, Switch

    sw, pk, more = Switch(), Picker(), _steps("kids_more")
    turns = copy.deepcopy(pk.turns)
    spawn = next(it for it in _history_reply()["data"][0]["items"] if it.get("tool") == "spawnAgent")
    turns[1]["msg"]["result"]["data"][0]["items"].append(_moved([spawn], SAVED, IN_WINDOW)[0])
    turn = copy.deepcopy(sw.turn_a)
    at = _codex_where(turn, "turn/started")
    codex_turn = turn[at]["msg"]["params"]["turn"]["id"]
    given = _tool(more, "item/completed", "sendInput")
    run_start, run_end = _where(more, "turn/started", FIRST, n=1), _where(more, "turn/completed", FIRST, n=1)
    work = [st for st in more[given + 1: run_end + 1] if st["dir"] == "in" and _thread(st) == FIRST]
    split = next(i for i, st in enumerate(work) if st is more[run_start])
    read = _asked(more, _where(more, "thread/read", direction="out"), 9231)
    sub_agent = (_moved(copy.deepcopy([more[_tool(more, "item/started", "sendInput")], more[given]]), MAIN_TURN,
                        codex_turn)
                 + copy.deepcopy(work[: split + 1]) + read + copy.deepcopy(work[split + 1:]))
    return (sw.start + sw.fresh + sw.unsubscribe + _read_piece() + sw.resume_a + turns
            + copy.deepcopy(sw.unsubscribe) + turn[: at + 1] + _moved(sub_agent, FIRST, IN_WINDOW) + turn[at + 1:])


IN_WINDOW = "00000000-0000-7000-8000-000000000977"  # made up: an id none of the recordings composed here has


async def test_a_sub_agent_of_a_session_opened_in_the_window_given_work_again_gets_its_row(tmp_path: Path) -> None:
    from test_chat_codex import Session
    from test_chat_codex_sessions import B, _is_ready

    s = Session(tmp_path, _opened_in_the_window_and_given_work())
    await s.ready()
    await s.turn("Reply with the single word alpha.")
    await s.orch.new_session()
    await s.until(_is_ready(B))
    await s.orch.open_session(THREAD)
    await s.until(_is_ready(THREAD))
    await s.orch.send("again")
    await s.until(lambda e: isinstance(e, TaskUpdated) and e.task_id == IN_WINDOW and e.state == "finished")
    tasks = _tasks(s.events, IN_WINDOW)
    assert (tasks[0].state, tasks[0].label, tasks[0].model) == ("started", ALPHA, MODEL)
    assert _of(s.events, TaskAnswer) == [TaskAnswer(IN_WINDOW, "beta", "Carson", ALPHA)]
    await s.until(lambda e: isinstance(e, TurnEnded))
    assert s.records("mismatch") == []
    await s.close()

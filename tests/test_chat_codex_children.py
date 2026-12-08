"""Codex's own sub-agents on the Codex route: the child threads Codex starts by itself in a turn.

Every test plays recordings of Codex 0.172.0 (`child_two`, `child_outlives`, `child_stop_all`, `child_stop_one`,
`child_stop_told`) through `tests/rpc_standin.py`; none starts the real CLI. The recordings end with the probe's
own calls (`thread/turns/list`, `thread/read`, `thread/list`), which abc does not make: each test cuts them. abc
asks for a sub-agent's nickname with `thread/read` once, as soon as the main thread's item names it, as `child`
recorded; where a test needs the reply, the probe's own `thread/read` of that sub-agent and its recorded reply are
moved to that point (`_at_naming`), and where the recording has none, only the call is expected there, with no
reply. `_two` still puts the call at the end of each run, as abc once did: the tests that use it do not look at the
name, and the stand-in reads the early call at that step. Any other composition is said in the test.
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any

import pytest
from test_chat_app import FakeClock, plain, rows, screen_text, started, wait_until
from test_chat_codex import CODEX_TURN, THREAD, Session, _activity, _choose, _of, _steps, _turn_answering, until
from test_chat_codex_resume import _read_piece
from test_chat_codex_review import _repo
from test_chat_codex_sessions import Picker, Switch, _is_ready, _usage

from agent_bridge.chat.app import ChatApp
from agent_bridge.chat.codex import (
    NOT_TOLD,
    NOT_TOLD_NO_TURN,
    NOT_TOLD_TAKES_NONE,
    TELL_STOPPED,
    TOLD,
    jobs_running,
)
from agent_bridge.chat.codex_history import history_event
from agent_bridge.chat.codex_steer import STEER
from agent_bridge.chat.contract import (
    Activity,
    ApprovalRequested,
    Busy,
    CallFailed,
    Notice,
    OrchestratorError,
    SessionOptions,
    SteerReturned,
    TaskActivity,
    TaskAnswer,
    TaskUpdated,
    TurnEnded,
    TurnStarted,
    UsageUpdated,
)
from agent_bridge.chat.transcript import AssistantRow, TaskAnswerRow

FIRST = "00000000-0000-7000-8000-000000000005"  # the first sub-agent of each recording
SECOND = "00000000-0000-7000-8000-000000000007"  # the second, where there is one
FIRST_TURN = "00000000-0000-7000-8000-000000000006"  # the first sub-agent's first turn
MODEL = "gpt-6.2-sol"


# --- composing the recordings -----------------------------------------------------------------------------------


def _msg(step: dict[str, Any]) -> dict[str, Any]:
    return step["msg"] if isinstance(step.get("msg"), dict) else {}


def _thread(step: dict[str, Any]) -> str | None:
    params = _msg(step).get("params")
    return params.get("threadId") if isinstance(params, dict) else None


def _where(steps: list[dict[str, Any]], method: str, thread: str | None = None, n: int = 0,
           direction: str | None = None) -> int:
    """The index of the `n`th step of `method` (of `thread`, in `direction`, when given)."""
    hits = [i for i, st in enumerate(steps) if _msg(st).get("method") == method
            and (thread is None or _thread(st) == thread) and (direction is None or st["dir"] == direction)]
    return hits[n]


def _call(steps: list[dict[str, Any]], method: str, thread: str | None = None, reply: bool = True) -> list[dict[str, Any]]:
    """The recorded call of `method` (on `thread`) and, with `reply`, its recorded reply, as steps."""
    at = _where(steps, method, thread, direction="out")
    ask = steps[at]["msg"]["id"]
    piece = [copy.deepcopy(steps[at])]
    if reply:
        piece.append(copy.deepcopy(next(st for st in steps[at:] if st["dir"] == "in" and "method" not in _msg(st)
                                        and _msg(st).get("id") == ask)))
    return piece


def _without_probe(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The recording up to the end of its main turn: the probe's own calls after it are cut."""
    return copy.deepcopy(steps[: _where(steps, "turn/completed", THREAD) + 1])


def _after(steps: list[dict[str, Any]], at: int, piece: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return steps[: at + 1] + piece + steps[at + 1:]


def _two() -> list[dict[str, Any]]:
    """`child_two`: two sub-agents, alpha and beta, at once. Each one's recorded `thread/read` call and reply are
    moved to just after its turn ends."""
    rec = _steps("child_two")
    steps = _without_probe(rec)
    for child in (SECOND, FIRST):  # the later one first, so the earlier index holds
        steps = _after(steps, _where(steps, "turn/completed", child), _call(rec, "thread/read", child))
    return steps


def _at_naming(steps: list[dict[str, Any]], thread: str, piece: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """`steps` with `piece` (abc's `thread/read` of `thread`, and its reply where there is one) put just after the
    main thread's first `item/started` line that names `thread`: where abc asks for the nickname."""
    named = next(i for i, st in enumerate(steps) if st["dir"] == "in" and _msg(st).get("method") == "item/started"
                 and _thread(st) == THREAD and _msg(st)["params"]["item"]["type"] == "subAgentActivity"
                 and _msg(st)["params"]["item"].get("agentThreadId") == thread)
    return _after(steps, named, piece)


def _two_early() -> list[dict[str, Any]]:
    """`child_two` with each sub-agent's recorded `thread/read` call and reply moved to just after the main thread's
    item that names it, where abc asks."""
    rec = _steps("child_two")
    steps = _without_probe(rec)
    for child in (FIRST, SECOND):
        steps = _at_naming(steps, child, _call(rec, "thread/read", child))
    return steps


def _renumbered(steps: list[dict[str, Any]], digit: str = "1") -> list[dict[str, Any]]:
    """`steps` with every recorded id ending in ...00000000000N made ...0000000000{digit}N, except the main thread's:
    the sub-agents, turns and items of one recording kept apart from another's. Ids alone change."""
    text = json.dumps(steps).replace("8000-00000000000", f"8000-0000000000{digit}")
    text = text.replace(f"8000-0000000000{digit}2", "8000-000000000002")
    return json.loads(text)


def _tasks(events: list[Any], task: str) -> list[TaskUpdated]:
    return [e for e in events if isinstance(e, TaskUpdated) and e.task_id == task]


def _work(events: list[Any], task: str) -> list[Any]:
    return [e.event for e in events if isinstance(e, TaskActivity) and e.task_id == task]


def _written(s: Session, *methods: str) -> list[tuple[str, Any]]:
    return [(m["method"], m.get("params")) for m in s.written() if m.get("method") in methods]


async def _ready_and_turn(s: Session, text: str = "go") -> list[Any]:
    await s.ready()
    return await s.turn(text)


# --- rows ---------------------------------------------------------------------------------------------------------


async def test_a_sub_agent_is_a_task_row_with_its_label_and_model_and_its_nickname_once_known(tmp_path: Path) -> None:
    s = Session(tmp_path, _two_early())
    events = await _ready_and_turn(s)
    first = _tasks(events, FIRST)
    assert first[0] == TaskUpdated(FIRST, "started", kind="agent", label="alpha", backend="codex", model=MODEL,
                                   activity=True)
    assert all(t.activity and t.label == "alpha" and t.model == MODEL for t in first)
    named = next(i for i, t in enumerate(first) if t.name is not None)
    assert first[0].name is None  # the nickname is asked for once the row is there
    assert first[named].name == "Einstein" and first[named].state == "progress"  # and given while it runs
    assert all(t.name == "Einstein" for t in first[named:]) and first[-1].state == "finished"
    assert _tasks(events, SECOND)[-1].name == "Ramanujan"
    assert _written(s, "thread/read") == [("thread/read", {"threadId": FIRST, "includeTurns": False}),
                                          ("thread/read", {"threadId": SECOND, "includeTurns": False})]
    assert s.records("mismatch") == []
    await s.close()


async def test_the_row_follows_the_command_the_sub_agent_runs_and_the_message_it_writes(tmp_path: Path) -> None:
    s = Session(tmp_path, _two())
    events = await _ready_and_turn(s)
    details = [t.detail for t in _tasks(events, FIRST) if t.detail]
    assert details == ["I’ll run the PowerShell command.", "Start-Sleep -Seconds 8", "alpha"]
    assert [t.detail for t in _tasks(events, SECOND) if t.detail][1] == "Start-Sleep -Seconds 12"
    await s.close()


async def test_a_sub_agents_work_comes_only_as_its_tasks_events(tmp_path: Path) -> None:
    s = Session(tmp_path, _two())
    events = await _ready_and_turn(s)
    work = _work(events, FIRST)
    assert [e.kind for e in work if e.kind in ("command", "command_result")] == ["command", "command_result"]
    assert [e.text for e in work if e.kind == "message"] == ["I’ll run the PowerShell command.", "alpha"]
    assert "".join(e.text for e in work if e.kind == "message_delta") == "I’ll run the PowerShell command.alpha"
    theirs = {e.item_id for e in work + _work(events, SECOND)}
    assert not [e for e in _activity(events) if e.item_id in theirs]  # none of it reached the conversation
    assert not _activity(events, "command_result") and not _activity(events, "command")
    await s.close()


async def test_two_sub_agents_at_once_are_kept_apart(tmp_path: Path) -> None:
    s = Session(tmp_path, _two())
    events = await _ready_and_turn(s)
    first, second = _work(events, FIRST), _work(events, SECOND)
    assert {e.item_id for e in first}.isdisjoint({e.item_id for e in second})
    assert [e.text for e in first if e.kind == "message"][-1] == "alpha"
    assert [e.text for e in second if e.kind == "message"][-1] == "beta"
    assert [t.state for t in _tasks(events, FIRST)][-1] == [t.state for t in _tasks(events, SECOND)][-1] == "finished"
    await s.close()


async def test_a_sub_agents_final_answer_comes_once_marked_as_its_own_before_its_row_ends(tmp_path: Path) -> None:
    s = Session(tmp_path, _two_early())
    events = await _ready_and_turn(s)
    assert _of(events, TaskAnswer) == [TaskAnswer(FIRST, "alpha", "Einstein", "alpha"),
                                       TaskAnswer(SECOND, "beta", "Ramanujan", "beta")]
    for task in (FIRST, SECOND):
        answer = next(i for i, e in enumerate(events) if isinstance(e, TaskAnswer) and e.task_id == task)
        ended = next(i for i, e in enumerate(events) if isinstance(e, TaskUpdated) and e.task_id == task
                     and e.state == "finished")
        work = [i for i, e in enumerate(events) if isinstance(e, TaskActivity) and e.task_id == task]
        assert max(work) < answer < ended
    assert _activity(events, "message")[-1].text == "alpha beta"  # the turn's last message is the main agent's
    await s.close()


async def test_a_started_sub_agent_is_one_step_line_in_the_turn_and_a_wait_is_none(tmp_path: Path) -> None:
    s = Session(tmp_path, _two())
    events = await _ready_and_turn(s)
    notices = [e.text for e in _activity(events, "notice")]
    assert notices == [f"Started the sub-agent alpha ({MODEL})", f"Started the sub-agent beta ({MODEL})"]
    await s.close()


async def test_a_sub_agents_usage_never_moves_the_context_meter(tmp_path: Path) -> None:
    """The same turn twice: as recorded, and with every line of the sub-agents' threads left out."""
    used: list[list[Any]] = []
    for n, steps in enumerate((_two(), [st for st in _without_probe(_steps("child_two"))
                                         if _thread(st) not in (FIRST, SECOND)])):
        s = Session(tmp_path / str(n), steps)
        events = await _ready_and_turn(s)
        used.append([(e.context_used, e.context_size, e.tokens) for e in _of(events, UsageUpdated)])
        await s.close()
    assert used[0] == used[1] and used[0]


async def test_a_sub_agent_that_outlives_its_turn_ends_its_row_and_answers_with_no_turn_open(tmp_path: Path) -> None:
    """`child_outlives`, its probe's `thread/read` of the main thread cut."""
    rec = _steps("child_outlives")
    steps = copy.deepcopy(rec[: _where(rec, "thread/read", direction="out")])
    steps += copy.deepcopy(rec[_where(rec, "thread/read", direction="out") + 2: _where(rec, "turn/completed", FIRST) + 1])
    steps += _call(rec, "thread/read", FIRST)
    s = Session(tmp_path, steps)
    events = await _ready_and_turn(s)
    assert events[-1].status == "completed" and _tasks(events, FIRST)[-1].state != "finished"
    later = await s.until(lambda e: isinstance(e, TaskUpdated) and e.name == "Averroes")
    assert [type(e) for e in later if isinstance(e, (TaskAnswer, TaskUpdated))][-3:] == [TaskAnswer, TaskUpdated,
                                                                                        TaskUpdated]
    answer, = _of(later, TaskAnswer)
    assert (answer.task_id, answer.label) == (FIRST, "delta") and answer.text.strip()
    assert [t.state for t in _tasks(later, FIRST)][-2:] == ["finished", "finished"]
    assert not _of(later, TurnStarted) and not _of(later, TurnEnded) and not _of(later, Activity)
    assert s.records("mismatch") == []
    await s.close()


# --- Stop and x ---------------------------------------------------------------------------------------------------


def _stop_all() -> list[dict[str, Any]]:
    """`child_stop_all` up to the end of the command that was stopped; the probe's last list is cut. abc's
    `thread/read` of the sub-agent goes out just after the main thread names it; the recording has no reply to it."""
    rec = _steps("child_stop_all")
    end = _where(rec, "thread/backgroundTerminals/list", n=1, direction="out")
    return _at_naming(copy.deepcopy(rec[:end]), FIRST, [_read_call(FIRST)])


async def _when_running(s: Session, task: str, command: bool = True) -> list[Any]:
    return await s.until(lambda e: isinstance(e, TaskActivity) and e.task_id == task
                         and (not command or e.event.kind == "command"))


async def test_stop_stops_the_turns_sub_agents_and_their_commands_in_the_recorded_order(tmp_path: Path) -> None:
    s = Session(tmp_path, _stop_all())
    await s.ready()
    await s.orch.send("go")
    await _when_running(s, FIRST)
    await s.orch.interrupt()
    ended = await s.until(lambda e: isinstance(e, TurnEnded))
    assert ended[-1].status == "interrupted"
    await s.until(lambda e: isinstance(e, TaskUpdated) and e.state == "stopped")
    await until(lambda: bool(s.params("thread/backgroundTerminals/terminate")))
    calls = _written(s, "turn/interrupt", "thread/backgroundTerminals/list", "thread/backgroundTerminals/terminate")
    assert calls == [("turn/interrupt", {"threadId": THREAD, "turnId": CODEX_TURN}),
                     ("turn/interrupt", {"threadId": FIRST, "turnId": FIRST_TURN}),
                     ("thread/backgroundTerminals/list", {"threadId": FIRST}),
                     ("thread/backgroundTerminals/terminate", {"threadId": FIRST, "processId": "20110"})]
    assert not s.params("turn/steer")  # Stop tells the main agent nothing: its turn has ended
    assert s.records("mismatch") == []
    await s.close()


async def test_stop_leaves_a_sub_agent_an_earlier_turn_started_running(tmp_path: Path) -> None:
    """Composed: `child_outlives` up to the end of its turn (its sub-agent delta still running), then the turn of
    `child_stop_all` renumbered (`_renumbered`, so its sub-agent is another thread), stopped as recorded, then
    the rest of delta's lines from `child_outlives`."""
    outl = _steps("child_outlives")
    first_turn = _at_naming(copy.deepcopy(outl[: _where(outl, "turn/completed", THREAD) + 1]), FIRST,
                            _call(outl, "thread/read", FIRST))
    rest = copy.deepcopy(outl[_where(outl, "thread/read", direction="out") + 2: _where(outl, "turn/completed", FIRST) + 1])
    stop = _renumbered(_stop_all()[_where(_stop_all(), "turn/start", direction="out"):])
    other = _renumbered([FIRST])[0]
    s = Session(tmp_path, first_turn + stop + rest)
    await s.ready()
    await s.turn("first")
    await s.orch.send("second")
    await _when_running(s, other)
    await s.orch.interrupt()
    await s.until(lambda e: isinstance(e, TurnEnded))
    await s.until(lambda e: isinstance(e, TaskUpdated) and e.task_id == FIRST and e.state == "finished")
    assert [p["threadId"] for p in s.params("turn/interrupt")] == [THREAD, other]  # delta was left alone
    assert [p["threadId"] for p in s.params("thread/backgroundTerminals/terminate")] == [other]
    assert [t.state for t in _tasks(s.events, other)][-1] == "stopped"
    assert [a.label for a in _of(s.events, TaskAnswer)] == ["delta"]
    assert s.records("mismatch") == []
    await s.close()


def _stop_told() -> list[dict[str, Any]]:
    """`child_stop_told`, in which the probe stopped the sub-agent first and then wrote the line abc writes. abc's
    `thread/read` of each sub-agent goes out just after the main thread names it; neither has a reply."""
    steps = _without_probe(_steps("child_stop_told"))
    steps = _at_naming(steps, FIRST, [_read_call(FIRST)])
    return _at_naming(steps, SECOND, [_read_call(SECOND, 9101)])


async def test_x_on_a_sub_agent_stops_it_and_its_command_then_tells_the_main_agent(tmp_path: Path) -> None:
    s = Session(tmp_path, _stop_told())
    await s.ready()
    await s.orch.send("go")
    await _when_running(s, SECOND)
    await s.orch.stop_task(FIRST)
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    line = TELL_STOPPED.format(path="/root/first")
    calls = _written(s, "turn/interrupt", "thread/backgroundTerminals/list", "thread/backgroundTerminals/terminate",
                     "turn/steer")
    assert calls == [("turn/interrupt", {"threadId": FIRST, "turnId": FIRST_TURN}),
                     ("thread/backgroundTerminals/list", {"threadId": FIRST}),
                     ("thread/backgroundTerminals/terminate", {"threadId": FIRST, "processId": "47448"}),
                     ("turn/steer", {"threadId": THREAD, "expectedTurnId": CODEX_TURN,
                                     "input": [{"type": "text", "text": line}]})]
    assert line == "The user stopped the sub-agent at /root/first. Do not start it again or send it anything more."
    told = [e for e in _activity(s.events, "notice") if e.text == TOLD.format(text=line)]
    assert len(told) == 1 and told[0].raw_type != STEER  # not one of the user's own messages going in
    assert [t.state for t in _tasks(s.events, FIRST)][-1] == "stopped"
    assert [t.state for t in _tasks(s.events, SECOND)][-1] == "finished"  # the other one went on
    assert _of(s.events, TaskAnswer) == [TaskAnswer(SECOND, "beta", None, "second")]
    assert events[-1].status == "completed" and not _of(s.events, Notice)
    assert s.records("mismatch") == []
    await s.close()


async def test_x_with_no_turn_open_stops_the_sub_agent_and_says_nothing_was_sent(tmp_path: Path) -> None:
    """Composed: `child_outlives` up to the end of its turn (delta running, no command yet), then the interrupt of
    the sub-agent's turn and its end as recorded in `child_stop_all`, whose sub-agent and turn have the same ids."""
    outl, stop = _steps("child_outlives"), _steps("child_stop_all")
    turn = copy.deepcopy(outl[: _where(outl, "turn/completed", THREAD) + 1])
    interrupt = _call(stop, "turn/interrupt", FIRST)
    end = copy.deepcopy(stop[_where(stop, "turn/completed", FIRST) - 1: _where(stop, "turn/completed", FIRST) + 1])
    turn = _at_naming(turn, FIRST, [_read_call(FIRST)])  # abc's `thread/read`, with no reply
    s = Session(tmp_path, turn + interrupt + end)
    events = await _ready_and_turn(s)
    assert events[-1].status == "completed"
    await s.orch.stop_task(FIRST)
    later = await s.until(lambda e: isinstance(e, Notice))
    assert later[-1] == Notice(NOT_TOLD_NO_TURN.format(title="the sub-agent delta"))
    assert [t.state for t in _tasks(later, FIRST)] == ["stopped"]
    assert s.params("turn/interrupt") == [{"threadId": FIRST, "turnId": FIRST_TURN}]
    assert not s.params("turn/steer") and not s.params("thread/backgroundTerminals/list")  # it ran no command
    assert s.records("mismatch") == []
    await s.close()


async def test_x_on_a_sub_agent_that_has_ended_or_is_not_known_raises(tmp_path: Path) -> None:
    s = Session(tmp_path, _two())
    await _ready_and_turn(s)
    with pytest.raises(OrchestratorError, match="Einstein \\(alpha\\) has already ended"):
        await s.orch.stop_task(FIRST)
    with pytest.raises(OrchestratorError, match="There is no task"):
        await s.orch.stop_task("00000000-0000-7000-8000-000000000098")
    assert not s.params("turn/interrupt")
    await s.close()


async def test_a_sub_agent_given_work_again_runs_again(tmp_path: Path) -> None:
    """Composed: `child_stop_one`, in which the probe stopped the sub-agent first and Codex later gave it its task
    again. abc tells the main agent after x, which the probe did not: the line's call, its reply and its message
    items are those of `child_stop_told`, put after the stopped command's end. So this is not a turn Codex was seen
    to play (told, it did not start the sub-agent again); it shows only that a row runs again."""
    rec, told = _steps("child_stop_one"), _steps("child_stop_told")
    steps = _without_probe(rec)
    steps = _at_naming(steps, SECOND, [_read_call(SECOND, 9101)])
    tell = _call(told, "turn/steer") + copy.deepcopy([st for st in told if _msg(st).get("method") in (
        "item/started", "item/completed") and _msg(st)["params"]["item"]["type"] == "userMessage"][2:])
    steps = _after(steps, _where(steps, "thread/backgroundTerminals/terminate", direction="out") + 1, tell)
    steps = _at_naming(steps, FIRST, _call(rec, "thread/read", FIRST))
    s = Session(tmp_path, steps)
    await s.ready()
    await s.orch.send("go")
    await _when_running(s, SECOND)
    await s.orch.stop_task(FIRST)
    await s.until(lambda e: isinstance(e, TurnEnded))
    tasks = _tasks(s.events, FIRST)
    states = [t.state for t in tasks]
    stopped = states.index("stopped")
    assert states[0] == "started" and "progress" in states[stopped:] and states[-1] == "finished"
    again = next(t for t in tasks[stopped:] if t.state == "progress")  # the first update of its next run
    assert again.name == "Maxwell" and again.activity
    assert [e.text for e in _work(s.events, FIRST) if e.kind == "message"][-1] == "alpha"
    assert TaskAnswer(FIRST, "alpha", "Maxwell", "first") in _of(s.events, TaskAnswer)
    assert s.records("mismatch") == []
    await s.close()


# --- sessions -----------------------------------------------------------------------------------------------------


async def test_with_a_sub_agent_running_the_two_switches_are_refused_with_the_count(tmp_path: Path) -> None:
    """`child_outlives` up to the end of its turn: its sub-agent still runs."""
    outl = _steps("child_outlives")
    s = Session(tmp_path, copy.deepcopy(outl[: _where(outl, "turn/completed", THREAD) + 1]))
    await _ready_and_turn(s)
    before = len(s.written())
    line = jobs_running(0, 1)
    assert line == ("1 sub-agent of this conversation is still running. "
                    "Stop it (Ctrl+T, then x) or wait for it to end, then try again.")
    assert jobs_running(1) == ("1 sub-agent job of this conversation is still running. "
                               "Stop it (Ctrl+T, then x) or wait for it to end, then try again.")
    assert jobs_running(1, 2).startswith("3 sub-agents of this conversation are still running.")
    for call in (s.orch.new_session(), s.orch.open_session("00000000-0000-7000-8000-000000000098")):
        with pytest.raises(Busy) as refused:
            await call
        assert str(refused.value) == line
    assert len(s.written()) == before
    await s.close()


async def test_a_request_of_a_sub_agent_of_a_session_left_is_refused_and_not_shown(tmp_path: Path) -> None:
    """Composed: `child_two` (renumbered, so its sub-agents are not threads of `switch`), then a fresh session as
    in `switch`, whose turn holds `child`'s recorded command request made a request of alpha, with its answer
    expected right after."""
    alpha = _renumbered([FIRST])[0]
    sw = Switch()
    request = copy.deepcopy(next(st for st in _steps("child")
                                 if _msg(st).get("method") == "item/commandExecution/requestApproval"))
    request["msg"]["id"] = 8800
    request["msg"]["params"]["threadId"] = alpha
    answer = {"dir": "out", "msg": {"id": 8800, "result": {"decision": "decline"}}}
    turn = copy.deepcopy(sw.turn_b)
    at = _where(turn, "turn/started") + 1
    s = Session(tmp_path, _renumbered(_two()) + sw.fresh + sw.unsubscribe + turn[:at] + [request, answer] + turn[at:])
    await _ready_and_turn(s)
    await s.orch.new_session()
    await s.until(_is_ready("00000000-0000-7000-8000-000000000005"))
    events = await s.turn("Did I ask you for a single word earlier in this conversation?")
    assert not _of(events, ApprovalRequested)
    assert [m for m in s.written() if m.get("id") == 8800 and "method" not in m] == [
        {"id": 8800, "result": {"decision": "decline"}}]
    assert _of(events, TurnEnded)[-1].status == "completed"
    await s.close()


# --- a reopened session -------------------------------------------------------------------------------------------


def test_a_past_turn_shows_one_step_line_per_sub_agent_started() -> None:
    """The main thread's turns as `child_two`'s probe read them (`thread/turns/list`, full items)."""
    rec = _steps("child_two")
    page = _call(rec, "thread/turns/list", THREAD)[1]["msg"]["result"]
    history = history_event(page)
    assert history is not None
    turn, = history.turns
    notices = [e.text for e in turn.entries if getattr(e, "kind", None) == "notice"]
    assert notices == [f"Started the sub-agent alpha ({MODEL})", f"Started the sub-agent beta ({MODEL})"]
    assert [e.text for e in turn.entries if getattr(e, "kind", None) == "message"][-1] == "alpha beta"



# --- stops that do not go as recorded --------------------------------------------------------------------------
#
# The error replies, the list reply with no process id and the request with no turn open below are written by hand:
# no recording has them. Each is said in its test and in the "not recorded" part of `docs/internals.md`.

REFUSED = "turn not found"  # a refusal written by hand, in the shape of Codex's recorded -32600 errors


def _error(ask: Any, message: str = REFUSED) -> dict[str, Any]:
    return {"dir": "in", "msg": {"id": ask, "error": {"code": -32600, "message": message}}}


def _reply_at(steps: list[dict[str, Any]], out: int) -> int:
    """The index of the reply to the call at `out`."""
    ask = steps[out]["msg"]["id"]
    return next(i for i in range(out + 1, len(steps)) if steps[i]["dir"] == "in" and "method" not in _msg(steps[i])
                and _msg(steps[i]).get("id") == ask)


def _again(steps: list[dict[str, Any]], out: int, ask: int) -> list[dict[str, Any]]:
    """The call at `out` once more, as id `ask`, answered `{}` as the recorded one was."""
    call = copy.deepcopy(steps[out])
    call["msg"]["id"] = ask
    return [call, {"dir": "in", "msg": {"id": ask, "result": {}}}]


def _read_call(thread: str, ask: int = 9100) -> dict[str, Any]:
    return {"dir": "out", "msg": {"id": ask, "method": "thread/read", "params": {"threadId": thread, "includeTurns": False}}}


def _outlived() -> list[dict[str, Any]]:
    """`child_outlives` up to the end of its turn: delta runs on, its turn id known, no command yet. abc's
    `thread/read` of delta goes out just after the main thread names it, with no reply."""
    outl = _steps("child_outlives")
    return _at_naming(copy.deepcopy(outl[: _where(outl, "turn/completed", THREAD) + 1]), FIRST, [_read_call(FIRST)])


def _stop_of_delta(refused: bool = False) -> list[dict[str, Any]]:
    """The interrupt of delta's turn and its end, as recorded in `child_stop_all` (same thread and turn ids); with
    `refused`, the first interrupt gets an error reply written by hand and a second one is
    answered as recorded."""
    stop = _steps("child_stop_all")
    at = _where(stop, "turn/interrupt", FIRST, direction="out")
    end = _where(stop, "turn/completed", FIRST)
    calls = [copy.deepcopy(stop[at]), _error(stop[at]["msg"]["id"])] + _again(stop, at, 9200) if refused else \
        copy.deepcopy(stop[at: _reply_at(stop, at) + 1])
    return calls + copy.deepcopy(stop[end - 1: end + 1])


def _failed(events: list[Any]) -> list[CallFailed]:
    return _of(events, CallFailed)


async def test_stop_asked_before_the_sub_agents_turn_is_known_is_held_until_its_turn_starts(tmp_path: Path) -> None:
    """Composed from `child_stop_all`: Stop comes after the main thread named the sub-agent and before its own
    `turn/started`; the main turn's interrupt and end are moved before the sub-agent's lines."""
    rec = _stop_all()
    named = _where(rec, "item/completed", THREAD, n=_count_before(rec, "subAgentActivity"))
    child_interrupt = _where(rec, "turn/interrupt", FIRST, direction="out")
    between = rec[named + 1: child_interrupt]
    steps = (rec[: named + 1] + [st for st in between if _thread(st) != FIRST]
             + [st for st in between if _thread(st) == FIRST] + rec[child_interrupt:])
    s = Session(tmp_path, steps)
    await s.ready()
    await s.orch.send("go")
    await s.until(lambda e: isinstance(e, TaskUpdated) and e.task_id == FIRST)
    await s.orch.interrupt()
    await s.until(lambda e: isinstance(e, TaskUpdated) and e.task_id == FIRST and e.state == "stopped")
    assert s.params("turn/interrupt") == [{"threadId": THREAD, "turnId": CODEX_TURN},
                                          {"threadId": FIRST, "turnId": FIRST_TURN}]
    assert _wire_after(s, ("out", "turn/interrupt", FIRST), ("in", "turn/started", FIRST))
    assert s.records("mismatch") == []
    await s.close()


async def test_x_asked_before_the_sub_agents_turn_is_known_is_held_until_its_turn_starts(tmp_path: Path) -> None:
    """Composed: `child_stop_told` with the usage read recorded in `usage` put just after the main thread named
    the first sub-agent, as a point the test knows the stand-in has reached. abc writes the held interrupt as soon
    as the sub-agent's `turn/started` comes, before the main thread names the second one, so its `thread/read` of
    the second one follows the interrupt on the wire: that read step is put just after the recorded interrupt, the
    two read by the stand-in as one group."""
    steps = _stop_told()
    named = _where(steps, "item/completed", THREAD, n=_count_before(steps, "subAgentActivity"))
    steps = steps[: named + 1] + _usage() + steps[named + 1:]
    read = _where(steps, "thread/read", SECOND, direction="out")
    second = steps.pop(read)
    steps = _after(steps, _where(steps, "turn/interrupt", FIRST, direction="out"), [second])
    s = Session(tmp_path, steps)
    await s.ready()
    await s.orch.send("go")
    await s.until(lambda e: isinstance(e, TaskUpdated) and e.task_id == FIRST)
    await s.orch.stop_task(FIRST)
    await s.orch.refresh_usage()
    await s.until(lambda e: isinstance(e, UsageUpdated) and bool(e.limits))
    await s.until(lambda e: isinstance(e, TurnEnded))
    assert s.params("turn/interrupt") == [{"threadId": FIRST, "turnId": FIRST_TURN}]
    assert _wire_after(s, ("out", "turn/interrupt", FIRST), ("in", "turn/started", FIRST))
    assert _wire_after(s, ("out", "turn/interrupt", FIRST), ("out", "account/rateLimits/read", None))
    assert [t.state for t in _tasks(s.events, FIRST)][-1] == "stopped" and len(s.params("turn/steer")) == 1
    assert s.records("mismatch") == []
    await s.close()


def _count_before(steps: list[dict[str, Any]], itype: str) -> int:
    """How many `item/completed` lines of the main thread come before its first item of `itype`, so `_where` can
    name that item's completion."""
    n = 0
    for st in steps:
        if _msg(st).get("method") == "item/completed" and _thread(st) == THREAD:
            if _msg(st)["params"]["item"]["type"] == itype:
                return n
            n += 1
    raise AssertionError(itype)


def _wire_after(s: Session, later: tuple[str, str, str | None], earlier: tuple[str, str, str | None]) -> bool:
    """Whether the first wire line matching `later` (direction, method, thread) comes after the first matching
    `earlier`, in the adapter's own wire log."""
    def first(want: tuple[str, str, str | None]) -> int:
        direction, method, thread = want
        return next(i for i, (d, m) in enumerate(s.wire) if d == direction and m.get("method") == method
                    and (thread is None or (m.get("params") or {}).get("threadId") == thread))
    return first(later) > first(earlier)


async def test_stop_refused_by_codex_for_a_sub_agent_says_so_keeps_its_row_running_and_x_can_try_again(
        tmp_path: Path) -> None:
    """Composed from `child_stop_all`: the sub-agent's interrupt gets an error reply written by hand, then x writes
    a second one, answered as recorded."""
    steps = _stop_all()
    at = _where(steps, "turn/interrupt", FIRST, direction="out")
    steps = steps[: at + 1] + [_error(steps[at]["msg"]["id"])] + _again(steps, at, 9200) + steps[_reply_at(steps, at) + 1:]
    s = Session(tmp_path, steps)
    await s.ready()
    await s.orch.send("go")
    await _when_running(s, FIRST)
    await s.orch.interrupt()
    got = await s.until(lambda e: isinstance(e, CallFailed))
    assert _failed(got) == [CallFailed("interrupt", f"Codex did not stop the sub-agent wait: {REFUSED}")]
    assert [t.state for t in _tasks(s.events, FIRST)][-1] in ("started", "progress")  # its row still runs
    await s.orch.stop_task(FIRST)
    await s.until(lambda e: isinstance(e, TaskUpdated) and e.task_id == FIRST and e.state == "stopped")
    await until(lambda: bool(s.params("thread/backgroundTerminals/terminate")))
    assert [p for p in s.params("turn/interrupt") if p["threadId"] == FIRST] == [
        {"threadId": FIRST, "turnId": FIRST_TURN}] * 2
    assert len(_failed(s.events)) == 1 and s.records("mismatch") == []
    await s.close()


async def test_x_refused_by_codex_says_so_keeps_the_row_running_and_x_can_try_again(tmp_path: Path) -> None:
    """Composed: `child_outlives` up to the end of its turn, then delta's interrupt from `child_stop_all` with an
    error reply written by hand, then a second one answered and ended as recorded."""
    s = Session(tmp_path, _outlived() + _stop_of_delta(refused=True))
    await _ready_and_turn(s)
    await s.orch.stop_task(FIRST)
    got = await s.until(lambda e: isinstance(e, CallFailed))
    assert _failed(got) == [CallFailed("stop_task", f"Codex did not stop the sub-agent delta: {REFUSED}")]
    assert [t.state for t in _tasks(s.events, FIRST)][-1] in ("started", "progress")
    await s.orch.stop_task(FIRST)
    later = await s.until(lambda e: isinstance(e, Notice))
    assert later[-1] == Notice(NOT_TOLD_NO_TURN.format(title="the sub-agent delta"))
    assert s.params("turn/interrupt") == [{"threadId": FIRST, "turnId": FIRST_TURN}] * 2
    assert len(_failed(s.events)) == 1 and s.records("mismatch") == []
    await s.close()


def _told_variant(list_reply: dict[str, Any] | None = None, terminate_reply: dict[str, Any] | None = None,
                  terminate: bool = True) -> list[dict[str, Any]]:
    """`_stop_told` with its list reply or its terminate reply swapped for one written by hand, or with no
    terminate call at all."""
    steps = _stop_told()
    listed = _where(steps, "thread/backgroundTerminals/list", direction="out")
    if list_reply is not None:
        at = _reply_at(steps, listed)
        steps[at] = {"dir": "in", "msg": {**list_reply, "id": steps[listed]["msg"]["id"]}}
    end = _where(steps, "thread/backgroundTerminals/terminate", direction="out")
    if terminate_reply is not None:
        at = _reply_at(steps, end)
        steps[at] = {"dir": "in", "msg": {**terminate_reply, "id": steps[end]["msg"]["id"]}}
    if not terminate:
        steps = steps[:end] + steps[_reply_at(steps, end) + 1:]
    return steps


async def _x_on_first(s: Session) -> list[Any]:
    await s.ready()
    await s.orch.send("go")
    await _when_running(s, SECOND)
    await s.orch.stop_task(FIRST)
    return await s.until(lambda e: isinstance(e, TurnEnded))


def _told_once(s: Session) -> bool:
    line = TELL_STOPPED.format(path="/root/first")
    told = [e for e in _activity(s.events, "notice") if e.text == TOLD.format(text=line)]
    return len(s.params("turn/steer")) == 1 and len(told) == 1


MAY_RUN = "Codex could not list the commands the sub-agent first left running, so they may still be running: "


@pytest.mark.parametrize("reply, why", [
    ({"error": {"code": -32600, "message": REFUSED}}, REFUSED),
    ({"result": {"nextCursor": None}}, "its reply had no list"),
], ids=["error", "no_list"])
async def test_a_failed_list_of_a_stopped_sub_agents_commands_says_they_may_run_and_still_tells(
        tmp_path: Path, reply: dict[str, Any], why: str) -> None:
    """Composed from `child_stop_told`: the list's reply is swapped for one written by hand, and the terminate
    call is cut, since nothing could be listed."""
    s = Session(tmp_path, _told_variant(list_reply=reply, terminate=False))
    await _x_on_first(s)
    assert _failed(s.events) == [CallFailed("stop_task", MAY_RUN + why)]
    assert not s.params("thread/backgroundTerminals/terminate")
    assert _told_once(s) and s.records("mismatch") == []
    await s.close()


@pytest.mark.parametrize("reply, why", [
    ({"error": {"code": -32600, "message": REFUSED}}, REFUSED),
    ({"result": {"terminated": False}}, "Codex said it was not stopped"),
], ids=["error", "not_terminated"])
async def test_a_refused_terminate_of_a_stopped_sub_agents_command_says_so_and_still_tells(
        tmp_path: Path, reply: dict[str, Any], why: str) -> None:
    """Composed from `child_stop_told`: the terminate's reply is swapped for one written by hand."""
    s = Session(tmp_path, _told_variant(terminate_reply=reply))
    await _x_on_first(s)
    command = "Start-Sleep -Seconds 47"
    assert _failed(s.events) == [CallFailed(
        "stop_task", f"Codex could not stop a command the sub-agent first left running ({command}): {why}")]
    assert _told_once(s) and s.records("mismatch") == []
    await s.close()


async def test_a_listed_command_with_no_process_says_it_may_run_and_still_tells(tmp_path: Path) -> None:
    """Composed from `child_stop_told`: the list's reply is one written by hand, its recorded terminal with no
    `processId`, and the terminate call is cut."""
    rec = _stop_told()
    terminal = dict(rec[_reply_at(rec, _where(rec, "thread/backgroundTerminals/list", direction="out"))]
                    ["msg"]["result"]["data"][0])
    del terminal["processId"]
    s = Session(tmp_path, _told_variant(list_reply={"result": {"data": [terminal], "nextCursor": None}},
                                        terminate=False))
    await _x_on_first(s)
    assert _failed(s.events) == [CallFailed(
        "stop_task", "Codex listed a command the sub-agent first left running with no process to stop, so it may "
                     "still be running: Start-Sleep -Seconds 47")]
    assert not s.params("thread/backgroundTerminals/terminate")
    assert _told_once(s) and s.records("mismatch") == []
    await s.close()


# --- telling the main agent ------------------------------------------------------------------------------------


async def test_x_during_a_compaction_tells_codex_nothing_and_says_so(tmp_path: Path) -> None:
    """Composed: `child_outlives` up to the end of its turn, then the compaction recorded in `compact`, with
    delta's interrupt and end (from `child_stop_all`) put just after the compaction's `turn/started`."""
    comp = _steps("compact")
    start = _where(comp, "thread/compact/start", direction="out")
    started = _where(comp, "turn/started", n=2)
    end = _where(comp, "turn/completed", n=2)
    steps = _outlived() + copy.deepcopy(comp[start: started + 1]) + _stop_of_delta() + copy.deepcopy(comp[started + 1: end + 1])
    s = Session(tmp_path, steps)
    await _ready_and_turn(s)
    await s.orch.run_command("compact", "")
    await s.until(lambda e: isinstance(e, TurnStarted))
    await s.orch.stop_task(FIRST)
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert _of(events, Notice) == [Notice(NOT_TOLD_TAKES_NONE.format(title="the sub-agent delta"))]
    assert not s.params("turn/steer") and events[-1].status == "completed"
    assert s.records("mismatch") == []
    await s.close()


async def test_x_during_a_review_tells_codex_nothing_and_says_so(tmp_path: Path) -> None:
    """Composed: `child_outlives` up to the end of its turn, then the review recorded in `review` (renumbered, so
    its turn ids are not delta's), with delta's interrupt and end (from `child_stop_all`) put just after the
    review's `turn/started`. The folder is a Git folder with a change, made here."""
    rev = _steps("review")
    start = _where(rev, "review/start", direction="out")
    started = _where(rev, "turn/started", n=1)
    end = _where(rev, "turn/completed", n=1)
    review = _renumbered(copy.deepcopy(rev[start: end + 1]), "2")
    at = started - start
    s = Session(tmp_path, _outlived() + review[: at + 1] + _stop_of_delta() + review[at + 1:])
    await s.ready(cwd=str(_repo(tmp_path)))
    await s.turn("first")
    await s.orch.run_command("review", "")
    await s.until(lambda e: isinstance(e, TurnStarted))
    await s.orch.stop_task(FIRST)
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert _of(events, Notice) == [Notice(NOT_TOLD_TAKES_NONE.format(title="the sub-agent delta"))]
    assert not s.params("turn/steer") and events[-1].status == "completed"
    assert s.records("mismatch") == []
    await s.close()


def _steer_lost(reply: dict[str, Any] | None) -> list[dict[str, Any]]:
    """`_stop_told` with the main agent's line not taken: its reply swapped for one written by hand (or cut, with
    `None`), and the `userMessage` items that showed Codex had it cut."""
    steps = _stop_told()
    steer = _where(steps, "turn/steer", direction="out")
    at = _reply_at(steps, steer)
    ask = steps[steer]["msg"]["id"]
    steps = steps[:at] + ([{"dir": "in", "msg": {**reply, "id": ask}}] if reply is not None else []) + steps[at + 1:]
    items = [i for i, st in enumerate(steps) if _msg(st).get("method") in ("item/started", "item/completed")
             and _thread(st) == THREAD and _msg(st)["params"]["item"]["type"] == "userMessage"][2:]
    return [st for i, st in enumerate(steps) if i not in items]


@pytest.mark.parametrize("reply, why", [
    ({"error": {"code": -32600, "message": REFUSED}}, f"Codex did not take the message: {REFUSED}"),
    (None, "the turn had ended."),
], ids=["refused", "turn_ended"])
async def test_a_line_to_the_main_agent_that_is_lost_is_one_notice_saying_why(
        tmp_path: Path, reply: dict[str, Any] | None, why: str) -> None:
    """Composed from `child_stop_told`: the steer is refused with an error written by hand, or its reply is cut
    so the turn ends before Codex takes it; the items that showed Codex had it are cut either way."""
    s = Session(tmp_path, _steer_lost(reply))
    await _x_on_first(s)
    if not _of(s.events, Notice):
        await s.until(lambda e: isinstance(e, Notice))
    assert _of(s.events, Notice) == [Notice(NOT_TOLD.format(title="the sub-agent first", why=why))]
    assert not [f for f in _failed(s.events) if f.call == "answer"] and not _of(s.events, SteerReturned)
    assert not [e for e in _activity(s.events, "notice") if e.text.startswith("abc told Codex")]
    assert s.records("mismatch") == []
    await s.close()


async def test_a_sub_agents_approval_with_no_turn_open_is_refused_at_once_and_not_shown(tmp_path: Path) -> None:
    """Composed: `child_outlives` up to the end of its turn, then `child`'s recorded command request made a
    request of delta (its thread and turn), with id 8800, and its answer expected right after."""
    request = copy.deepcopy(next(st for st in _steps("child")
                                 if _msg(st).get("method") == "item/commandExecution/requestApproval"))
    request["msg"]["id"] = 8800
    request["msg"]["params"].update(threadId=FIRST, turnId=FIRST_TURN)
    answer = {"dir": "out", "msg": {"id": 8800, "result": {"decision": "decline"}}}
    s = Session(tmp_path, _outlived() + [request, answer])
    await _ready_and_turn(s)
    await until(lambda: any(m.get("id") == 8800 and "method" not in m for m in s.written()))
    assert [m for m in s.written() if m.get("id") == 8800] == [{"id": 8800, "result": {"decision": "decline"}}]
    rest = await s.until(lambda e: False, timeout=0.3)
    assert not _of(s.events, ApprovalRequested) and not _of(rest, Activity)
    assert s.records("mismatch") == []
    await s.close()



# --- what a run does not do, and lines that come early -------------------------------------------------------


async def test_a_run_that_completes_after_x_was_asked_is_finished_with_its_answer_and_tells_nothing(
        tmp_path: Path) -> None:
    """Composed: `child_two` with alpha's interrupt and its `{}` reply (from `child_stop_all`, whose sub-agent and
    turn have the same ids) put just after alpha's command started; alpha then completes as recorded. Codex was not
    seen to do this: a sub-agent that ran to its end after the interrupt was answered."""
    stop = _steps("child_stop_all")
    steps = _two_early()
    started = next(i for i, st in enumerate(steps) if _thread(st) == FIRST and _msg(st).get("method") == "item/started"
                   and _msg(st)["params"]["item"]["type"] == "commandExecution")
    steps = _after(steps, started, _call(stop, "turn/interrupt", FIRST))
    s = Session(tmp_path, steps)
    await s.ready()
    await s.orch.send("go")
    await _when_running(s, FIRST)
    await s.orch.stop_task(FIRST)
    await s.until(lambda e: isinstance(e, TurnEnded))
    assert s.params("turn/interrupt") == [{"threadId": FIRST, "turnId": FIRST_TURN}]
    assert [t.state for t in _tasks(s.events, FIRST)][-1] == "finished"
    assert TaskAnswer(FIRST, "alpha", "Einstein", "alpha") in _of(s.events, TaskAnswer)
    assert not s.params("thread/backgroundTerminals/list") and not s.params("turn/steer")
    assert not _of(s.events, Notice) and not _failed(s.events)
    assert not [e for e in _activity(s.events, "notice") if e.text.startswith("abc told Codex")]
    assert s.records("mismatch") == []
    await s.close()


async def test_a_run_stopped_after_it_wrote_its_final_answer_prints_no_answer(tmp_path: Path) -> None:
    """Composed: `child_outlives` up to the end of its turn, then delta's own lines up to its `final_answer`
    message, then delta's interrupt and its end as recorded in `child_stop_all` (same thread and turn ids)."""
    rec = _steps("child_outlives")
    final = next(i for i, st in enumerate(rec) if _thread(st) == FIRST and _msg(st).get("method") == "item/completed"
                 and _msg(st)["params"]["item"].get("phase") == "final_answer")
    final_id = rec[final]["msg"]["params"]["item"]["id"]
    after_turn = _where(rec, "thread/read", direction="out") + 2
    lines = [copy.deepcopy(st) for st in rec[after_turn: final + 1] if _thread(st) == FIRST]
    s = Session(tmp_path, _outlived() + lines + _stop_of_delta())
    await _ready_and_turn(s)
    await s.until(lambda e: isinstance(e, TaskActivity) and e.event.kind == "message" and e.event.item_id == final_id)
    await s.orch.stop_task(FIRST)
    await s.until(lambda e: isinstance(e, Notice))
    assert [t.state for t in _tasks(s.events, FIRST)][-1] == "stopped"
    assert not _of(s.events, TaskAnswer)
    assert s.records("mismatch") == []
    await s.close()


async def test_lines_of_a_sub_agent_that_come_before_the_item_naming_it_are_read_once_it_is_named(
        tmp_path: Path) -> None:
    """Composed: `child_stop_all` with the sub-agent's first lines (its status and its `turn/started`) moved ahead
    of the main thread's `subAgentActivity` item that names it. Stop then still knows its turn."""
    steps = _stop_all()
    named = next(i for i, st in enumerate(steps) if _msg(st).get("method") == "item/started" and _thread(st) == THREAD
                 and _msg(st)["params"]["item"]["type"] == "subAgentActivity")
    turn = _where(steps, "turn/started", FIRST)
    early = [st for st in steps[named: turn + 1] if _thread(st) == FIRST and st["dir"] == "in"]
    rest = [st for st in steps[named: turn + 1] if st not in early]
    steps = steps[:named] + early + rest + steps[turn + 1:]
    s = Session(tmp_path, steps)
    await s.ready()
    await s.orch.send("go")
    await _when_running(s, FIRST)
    await s.orch.interrupt()
    await s.until(lambda e: isinstance(e, TaskUpdated) and e.task_id == FIRST and e.state == "stopped")
    assert [p for p in s.params("turn/interrupt") if p["threadId"] == FIRST] == [{"threadId": FIRST, "turnId": FIRST_TURN}]
    assert _tasks(s.events, FIRST)[0].state == "started"
    assert s.records("mismatch") == []
    await s.close()


async def test_a_thread_no_item_names_shows_nothing(tmp_path: Path) -> None:
    """Composed: `child_two` with every `subAgentActivity` item naming beta, and abc's `thread/read` of beta with
    its reply, cut: beta's own lines come and nothing names its thread."""
    steps = _two()
    read = next(i for i, st in enumerate(steps) if st["dir"] == "out" and _msg(st).get("method") == "thread/read"
                and _msg(st)["params"]["threadId"] == SECOND)
    cut = {read, _reply_at(steps, read)} | {
        i for i, st in enumerate(steps) if _msg(st).get("method") in ("item/started", "item/completed")
        and _msg(st)["params"]["item"]["type"] == "subAgentActivity"
        and _msg(st)["params"]["item"].get("agentThreadId") == SECOND}
    beta = {_msg(st)["params"].get("itemId") or (_msg(st)["params"].get("item") or {}).get("id")
            for st in steps if _thread(st) == SECOND} - {None}
    s = Session(tmp_path, [st for i, st in enumerate(steps) if i not in cut])
    events = await _ready_and_turn(s)
    assert beta and not _tasks(events, SECOND) and not _work(events, SECOND)
    assert not [e for e in _activity(events) if e.item_id in beta]
    assert [t.state for t in _tasks(events, FIRST)][-1] == "finished"  # alpha as before
    assert s.records("mismatch") == []
    await s.close()


def _far(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """`steps` with every recorded id ending in two digits other than the main thread's 02 made to end in 9 and
    those two digits, so they are none of `switch`'s ids. Ids alone change."""
    return json.loads(re.sub(r"8000-0000000000(?!02)(\d\d)", r"8000-0000000009\1", json.dumps(steps)))


async def test_a_sub_agent_of_a_session_opened_again_is_read_again_when_it_is_given_work(tmp_path: Path) -> None:
    """Composed, and not a run Codex played: `child_two` (ids moved by `_far`) on A, a fresh session B as in
    `switch`, then A opened again (`thread/read` from `resume_steer`, `switch`'s `thread/resume` of A, `picker`'s
    history page of the same id and an unsubscribe), then `switch`'s turn on A with the part of `child_stop_one`
    in which the main agent gave its first sub-agent work again (ids moved the same way, so that sub-agent is
    alpha) put just after the turn's `turn/started`, and abc's `thread/read` of alpha at its end, with no reply."""
    sw, pk, one = Switch(), Picker(), _far(_steps("child_stop_one"))
    alpha = _far([FIRST])[0]
    given = next(i for i, st in enumerate(one) if _msg(st).get("method") == "item/started"
                 and _msg(st)["params"]["item"].get("kind") == "interacted")
    done = _where(one, "turn/completed", alpha, n=1)
    work = [st for st in one[given: done + 1] if _thread(st) in (THREAD, alpha)
            and not (_thread(st) == THREAD and _msg(st).get("method") not in ("item/started", "item/completed"))]
    work = [st for st in work if _thread(st) == alpha or _msg(st)["params"]["item"]["type"] == "subAgentActivity"]
    turn = copy.deepcopy(sw.turn_a)
    at = _where(turn, "turn/started")
    reopen = _read_piece(str(tmp_path)) + sw.resume_a + pk.turns + copy.deepcopy(sw.unsubscribe)
    steps = (_far(_two()) + sw.fresh + sw.unsubscribe + reopen + turn[: at + 1] + work + [_read_call(alpha)]
             + turn[at + 1:])
    s = Session(tmp_path, steps)
    await _ready_and_turn(s)
    await s.orch.new_session()
    await s.until(_is_ready("00000000-0000-7000-8000-000000000005"))
    await s.orch.open_session(THREAD)
    await s.until(_is_ready(THREAD))
    await s.turn("Which single word did I ask you for earlier?")
    await s.until(lambda e: isinstance(e, TaskUpdated) and e.task_id == alpha and e.state == "finished")
    states = [t.state for t in _tasks(s.events, alpha)]
    assert states[-1] == "finished" and states.count("started") == 2  # its first session's run, and this one
    assert [e.text for e in _work(s.events, alpha) if e.kind == "message"][-1] == "alpha"
    assert s.records("mismatch") == []
    await s.close()



# --- the nickname -------------------------------------------------------------------------------------------------


async def _child(s: Session) -> list[Any]:
    """`child` as recorded: the sub-agent's one command is allowed."""
    await s.ready()
    return await _turn_answering(s, "go", _choose("allow"))


async def test_the_nickname_is_asked_for_as_soon_as_the_main_thread_names_the_sub_agent(tmp_path: Path) -> None:
    s = Session(tmp_path, "child")
    await _child(s)
    assert s.params("thread/read") == [{"threadId": FIRST, "includeTurns": False}]
    assert _wire_after(s, ("out", "thread/read", FIRST), ("in", "item/started", THREAD))  # the item naming it
    assert _wire_after(s, ("in", "turn/started", FIRST), ("out", "thread/read", FIRST))  # before its own turn
    assert s.records("mismatch") == []
    await s.close()


async def test_the_row_has_the_nickname_while_the_sub_agent_still_runs(tmp_path: Path) -> None:
    s = Session(tmp_path, "child")
    events = await _child(s)
    tasks = _tasks(events, FIRST)
    named = next(i for i, e in enumerate(events) if isinstance(e, TaskUpdated) and e.task_id == FIRST and e.name)
    assert events[named].name == "Kuhn" and events[named].state == "progress"
    first_work = next(i for i, e in enumerate(events) if isinstance(e, TaskActivity) and e.task_id == FIRST)
    assert named < first_work  # with the reply, before anything of its run
    assert tasks[0].name is None and tasks[-1].name == "Kuhn" and tasks[-1].state == "finished"
    await s.close()


async def test_the_first_runs_answer_carries_the_nickname(tmp_path: Path) -> None:
    s = Session(tmp_path, "child")
    events = await _child(s)
    answer, = _of(events, TaskAnswer)
    assert (answer.task_id, answer.text, answer.name) == (FIRST, "walnut", "Kuhn")
    await s.close()


async def test_a_nickname_reply_that_fails_or_never_comes_leaves_the_label_and_is_not_asked_again(
        tmp_path: Path) -> None:
    """Composed: `child_two` with abc's `thread/read` of each sub-agent where abc makes it; alpha's reply is an
    error written by hand and beta's is cut, so it never comes. Neither was recorded."""
    steps = _two_early()
    alpha = _where(steps, "thread/read", FIRST, direction="out")
    steps[alpha + 1] = _error(steps[alpha]["msg"]["id"])
    beta = _where(steps, "thread/read", SECOND, direction="out")
    del steps[beta + 1]
    s = Session(tmp_path, steps)
    events = await _ready_and_turn(s)
    for task, label in ((FIRST, "alpha"), (SECOND, "beta")):
        assert [t.state for t in _tasks(events, task)][-1] == "finished"
        assert all(t.name is None and t.label == label for t in _tasks(events, task))
    assert [(a.name, a.label) for a in _of(events, TaskAnswer)] == [(None, "alpha"), (None, "beta")]
    reads = [m["params"]["threadId"] for d, m in s.wire if d == "out" and m.get("method") == "thread/read"]
    assert reads == [FIRST, SECOND]  # once each, at the start
    assert not _failed(events) and s.records("mismatch") == []
    await s.close()


# --- on the screen ------------------------------------------------------------------------------------------------


async def test_two_sub_agents_on_the_screen_over_the_adapter(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`child_two` with abc's `thread/read` of each sub-agent where abc makes it (`_two_early`), played through the
    adapter and the stand-in and drawn by the chat screen itself, not by the scripted stand-in."""
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(tmp_path / "state"))
    s = Session(tmp_path, _two_early())
    app = ChatApp(s.orch, SessionOptions(cwd=str(tmp_path)), clock=FakeClock(), tick=0.02)
    async with app.run_test(size=(120, 40)) as pilot:
        await started(pilot, app)
        await pilot.press(*"go", "enter")
        await wait_until(pilot, lambda: app.turns_started == 1 and not app.busy and len(rows(app, TaskAnswerRow)) == 2
                         and all(not row.running for row in app.tasks.values()), timeout=30.0)
        assert [plain(row) for row in app.tasks.values()] == [
            f"● Einstein · alpha · Codex sub-agent · {MODEL} · 0s · finished",
            f"● Ramanujan · beta · Codex sub-agent · {MODEL} · 0s · finished"]
        assert [(row.who, row.text) for row in rows(app, TaskAnswerRow)] == [
            ("Codex sub-agent Einstein (alpha)", "alpha"), ("Codex sub-agent Ramanujan (beta)", "beta")]
        shown = screen_text(app)
        assert "Codex sub-agent Einstein (alpha) answered" in shown and "Codex sub-agent Ramanujan (beta) answered" in shown
        assert f"Started the sub-agent alpha ({MODEL})" in shown and f"Started the sub-agent beta ({MODEL})" in shown
        assert "Start-Sleep" not in shown  # no row of a sub-agent's command in the conversation
        assert [row.text for row in rows(app, AssistantRow)][-1] == "alpha beta"
    assert s.records("mismatch") == []

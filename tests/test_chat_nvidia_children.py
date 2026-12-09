"""abc's NVIDIA route, part 3: Codex's own sub-agents, which Codex names on this route with `collabAgentToolCall`
items (`spawnAgent`, `sendInput`, `wait`) and never with `subAgentActivity`.

Every test plays a recording of `tests/fixtures/chat/nvidia/` (Codex 0.172.0 with abc's exact wire for this route,
sanitised: `kids`, `kids_reopen`, `kids_stop`, `kids_told`, `kids_outlive`, `kids_more`, `kids_two`) through
`tests/rpc_standin.py` and the real adapter; none starts the real CLI or calls NVIDIA. The recordings hold abc's
own calls where abc makes them (its `thread/read` of a sub-agent at the sub-agent's first `turn/started`, the
interrupts, the terminals and the steer), so the stand-in checks their order. A variant built in memory says how.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest
from test_chat_app import FakeClock, plain, rows, screen_text, started, wait_until
from test_chat_codex import _activity, _of, until
from test_chat_nvidia import MODEL, THREAD, NvSession, _steps

from agent_bridge.chat.app import ChatApp
from agent_bridge.chat.codex import TOLD, jobs_running
from agent_bridge.chat.contract import (
    Activity,
    Busy,
    Notice,
    OrchestratorError,
    SessionHistory,
    SessionOptions,
    TaskActivity,
    TaskAnswer,
    TaskUpdated,
    TurnEnded,
    TurnStarted,
)
from agent_bridge.chat.transcript import AssistantRow, TaskAnswerRow

MAIN_TURN = "00000000-0000-7000-8000-000000000003"
FIRST = "00000000-0000-7000-8000-000000000006"  # the first sub-agent of each recording
SECOND = "00000000-0000-7000-8000-000000000010"  # the second, where there is one
FIRST_TURN = "00000000-0000-7000-8000-000000000007"  # the first sub-agent's first turn (kids, kids_stop, kids_told)
SECOND_TURN = "00000000-0000-7000-8000-000000000011"  # the second's (kids_stop, kids_told); kids_more's second run
ALPHA = "reply with the single word alpha"  # the task of kids' and kids_more's sub-agent, and so its label


def _msg(step: dict[str, Any]) -> dict[str, Any]:
    return step["msg"] if isinstance(step.get("msg"), dict) else {}


def _thread(step: dict[str, Any]) -> str | None:
    params = _msg(step).get("params")
    return params.get("threadId") if isinstance(params, dict) else None


def _where(steps: list[dict[str, Any]], method: str, thread: str | None = None, n: int = 0,
           direction: str | None = None) -> int:
    hits = [i for i, st in enumerate(steps) if _msg(st).get("method") == method
            and (thread is None or _thread(st) == thread) and (direction is None or st["dir"] == direction)]
    return hits[n]


def _tool(steps: list[dict[str, Any]], method: str, tool: str, n: int = 0) -> int:
    """The index of the `n`th `method` line of a `collabAgentToolCall` with `tool`."""
    hits = [i for i, st in enumerate(steps) if _msg(st).get("method") == method
            and _msg(st)["params"]["item"]["type"] == "collabAgentToolCall"
            and _msg(st)["params"]["item"].get("tool") == tool]
    return hits[n]


def _reply_at(steps: list[dict[str, Any]], out: int) -> int:
    ask = steps[out]["msg"]["id"]
    return next(i for i in range(out + 1, len(steps)) if steps[i]["dir"] == "in" and "method" not in _msg(steps[i])
                and _msg(steps[i]).get("id") == ask)


def _moved(steps: list[dict[str, Any]], old: str, new: str) -> list[dict[str, Any]]:
    """`steps` with the id `old` made `new` wherever it appears whole. Ids alone change."""
    return json.loads(json.dumps(steps).replace(f'{old}"', f'{new}"'))


def _tasks(events: list[Any], task: str) -> list[TaskUpdated]:
    return [e for e in events if isinstance(e, TaskUpdated) and e.task_id == task]


def _work(events: list[Any], task: str) -> list[Any]:
    return [e.event for e in events if isinstance(e, TaskActivity) and e.task_id == task]


def _notices(events: list[Any]) -> list[str]:
    return [e.text for e in _activity(events, "notice")]


def _written(s: NvSession, *methods: str) -> list[tuple[str, Any]]:
    return [(m["method"], m.get("params")) for m in s.written() if m.get("method") in methods]


def _wire_index(s: NvSession, direction: str, method: str, thread: str | None = None) -> int:
    return next(i for i, (d, m) in enumerate(s.wire) if d == direction and m.get("method") == method
                and (thread is None or (m.get("params") or {}).get("threadId") == thread))


async def _ready_and_turn(s: NvSession, text: str = "go") -> list[Any]:
    await s.ready()
    return await s.turn(text)


async def _when_running(s: NvSession, task: str) -> list[Any]:
    return await s.until(lambda e: isinstance(e, TaskActivity) and e.task_id == task and e.event.kind == "command")


# --- the row ------------------------------------------------------------------------------------------------------


async def test_a_spawned_sub_agent_is_one_task_row_with_its_task_as_label_and_its_model(tmp_path: Path) -> None:
    s = NvSession(tmp_path, "kids")
    events = await _ready_and_turn(s)
    tasks = _tasks(events, FIRST)
    assert tasks[0] == TaskUpdated(FIRST, "started", kind="agent", label=ALPHA, backend="codex", model=MODEL,
                                   activity=True)
    assert all(t.activity and t.label == ALPHA and t.model == MODEL for t in tasks) and tasks[-1].state == "finished"
    assert {e.task_id for e in events if isinstance(e, (TaskUpdated, TaskActivity))} == {FIRST}  # one task in all
    work = _work(events, FIRST)
    assert [e.text for e in work if e.kind == "message"] == ["alpha"]
    assert not [e for e in _activity(events) if e.item_id in {w.item_id for w in work}]  # none of it in the turn
    assert _activity(events, "message")[-1].text == "The sub-agent replied: **alpha**"
    assert s.records("mismatch") == []
    await s.close()


async def test_a_long_task_is_cut_to_sixty_characters_for_the_label(tmp_path: Path) -> None:
    """`kids_stop` up to the main turn's interrupt: its two tasks are longer than a label may be."""
    rec = _steps("kids_stop")
    s = NvSession(tmp_path, copy.deepcopy(rec[: _where(rec, "turn/interrupt", direction="out")]))
    await s.ready()
    await s.orch.send("go")
    await _when_running(s, SECOND)
    first = "Run the PowerShell command `Start-Sleep -Seconds 41` and th…"
    second = "Run the PowerShell command `Start-Sleep -Seconds 42` and th…"
    assert len(first) == len(second) == 60
    assert {t.label for t in _tasks(s.events, FIRST)} == {first}
    assert {t.label for t in _tasks(s.events, SECOND)} == {second}
    await s.close()


async def test_the_nickname_is_asked_for_once_at_the_sub_agents_first_turn(tmp_path: Path) -> None:
    """`kids_more`: one sub-agent, two runs. Codex refused the read at the `spawnAgent` item on this route."""
    s = NvSession(tmp_path, "kids_more")
    events = await _ready_and_turn(s)
    assert s.params("thread/read") == [{"threadId": FIRST, "includeTurns": False}]  # once, for both runs
    asked = _wire_index(s, "out", "thread/read", FIRST)
    assert asked > _wire_index(s, "in", "turn/started", FIRST)  # at its first turn, not at the item naming it
    named = next(i for i, e in enumerate(events) if isinstance(e, TaskUpdated) and e.name)
    assert events[named].name == "Carson" and events[named].state == "progress"
    assert all(t.name == "Carson" for t in _tasks(events, FIRST)[1:])
    assert s.records("mismatch") == []
    await s.close()


async def test_with_no_nickname_the_sub_agent_is_its_quoted_task_in_the_lines(tmp_path: Path) -> None:
    """`kids` with the reply to abc's `thread/read` cut, so it never comes (not recorded)."""
    steps = _steps("kids")
    del steps[_reply_at(steps, _where(steps, "thread/read", direction="out"))]
    s = NvSession(tmp_path, steps)
    events = await _ready_and_turn(s)
    assert all(t.name is None and t.label == ALPHA for t in _tasks(events, FIRST))
    assert _of(events, TaskAnswer) == [TaskAnswer(FIRST, "alpha", None, ALPHA)]
    with pytest.raises(OrchestratorError) as ended:
        await s.orch.stop_task(FIRST)
    assert str(ended.value) == f'The sub-agent "{ALPHA}" has already ended.'
    assert len(s.params("thread/read")) == 1  # and it is not asked again
    await s.close()


async def test_a_message_with_no_phase_is_the_runs_answer(tmp_path: Path) -> None:
    s = NvSession(tmp_path, "kids")
    events = await _ready_and_turn(s)
    assert _of(events, TaskAnswer) == [TaskAnswer(FIRST, "alpha", "Arendt", ALPHA)]
    answer = next(i for i, e in enumerate(events) if isinstance(e, TaskAnswer))
    ended = next(i for i, e in enumerate(events) if isinstance(e, TaskUpdated) and e.state == "finished")
    assert answer < ended
    await s.close()


# --- the step lines -----------------------------------------------------------------------------------------------


async def test_each_sub_agent_spawned_is_one_step_line_and_a_wait_is_none(tmp_path: Path) -> None:
    s = NvSession(tmp_path, "kids_two")
    events = await _ready_and_turn(s)
    assert [n for n in _notices(events) if "Model metadata" not in n] == [
        f"Started a sub-agent: reply with the single word alpha ({MODEL})",
        f"Started a sub-agent: reply with the single word beta ({MODEL})"]
    await s.close()


async def test_more_work_for_a_sub_agent_is_no_step_line_and_no_new_task_but_a_second_run(tmp_path: Path) -> None:
    """`kids_more`: `spawnAgent`, `wait`, `sendInput` to the same sub-agent, `wait`."""
    s = NvSession(tmp_path, "kids_more")
    events = await _ready_and_turn(s)
    assert [n for n in _notices(events) if "Model metadata" not in n] == [f"Started a sub-agent: {ALPHA} ({MODEL})"]
    assert {e.task_id for e in events if isinstance(e, TaskUpdated)} == {FIRST}
    states = [t.state for t in _tasks(events, FIRST)]
    assert states[0] == "started" and states.count("finished") == 2 and states[-1] == "finished"
    assert "progress" in states[states.index("finished"):]  # its second run
    assert [(a.text, a.name) for a in _of(events, TaskAnswer)] == [("alpha", "Carson"), ("beta", "Carson")]
    assert s.records("mismatch") == []
    await s.close()


async def test_a_reopened_sessions_turn_shows_the_step_line_for_a_spawn_only(tmp_path: Path) -> None:
    """`kids_reopen`: `--resume` of the session `kids` made; its saved turn holds a `spawnAgent` and a `wait`."""
    s = NvSession(tmp_path, "kids_reopen")
    await s.start(resume=THREAD)
    history = (await s.until(lambda e: isinstance(e, SessionHistory)))[-1]
    turn, = history.turns
    assert [e.text for e in turn.entries if getattr(e, "kind", None) == "notice"] == [
        f"Started a sub-agent: {ALPHA} ({MODEL})"]
    assert [e.text for e in turn.entries if getattr(e, "kind", None) == "message"] == [
        "The sub-agent replied: **alpha**"]
    assert s.records("mismatch") == []
    await s.close()


# --- Stop and x ---------------------------------------------------------------------------------------------------


async def test_stop_stops_the_turns_sub_agents_and_their_commands_in_the_recorded_order(tmp_path: Path) -> None:
    s = NvSession(tmp_path, "kids_stop")
    await s.ready()
    await s.orch.send("go")
    await _when_running(s, SECOND)
    await s.orch.interrupt()
    ended = await s.until(lambda e: isinstance(e, TurnEnded))
    assert ended[-1].status == "interrupted"
    await until(lambda: len(s.params("thread/backgroundTerminals/terminate")) == 2)
    calls = _written(s, "turn/interrupt", "thread/backgroundTerminals/list", "thread/backgroundTerminals/terminate")
    assert calls == [("turn/interrupt", {"threadId": THREAD, "turnId": MAIN_TURN}),
                     ("turn/interrupt", {"threadId": FIRST, "turnId": FIRST_TURN}),
                     ("turn/interrupt", {"threadId": SECOND, "turnId": SECOND_TURN}),
                     ("thread/backgroundTerminals/list", {"threadId": SECOND}),
                     ("thread/backgroundTerminals/terminate", {"threadId": SECOND, "processId": "45611"}),
                     ("thread/backgroundTerminals/list", {"threadId": FIRST}),
                     ("thread/backgroundTerminals/terminate", {"threadId": FIRST, "processId": "5253"})]
    await s.until(lambda e: False, timeout=0.3)
    for task in (FIRST, SECOND):
        assert [t.state for t in _tasks(s.events, task)][-1] == "stopped"
    assert not s.params("turn/steer") and not _of(s.events, TaskAnswer)
    assert s.records("mismatch") == []
    await s.close()


async def test_x_on_a_sub_agent_tells_the_main_agent_its_thread_in_the_recorded_words(tmp_path: Path) -> None:
    s = NvSession(tmp_path, "kids_told")
    await s.ready()
    await s.orch.send("go")
    await _when_running(s, SECOND)
    await s.orch.stop_task(FIRST)
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    line = f"The user stopped the sub-agent {FIRST}. Do not start it again or send it anything more."
    calls = _written(s, "turn/interrupt", "thread/backgroundTerminals/list", "thread/backgroundTerminals/terminate",
                     "turn/steer")
    assert calls == [("turn/interrupt", {"threadId": FIRST, "turnId": FIRST_TURN}),
                     ("thread/backgroundTerminals/list", {"threadId": FIRST}),
                     ("thread/backgroundTerminals/terminate", {"threadId": FIRST, "processId": "40306"}),
                     ("turn/steer", {"threadId": THREAD, "expectedTurnId": MAIN_TURN,
                                     "input": [{"type": "text", "text": line}]})]
    assert [e for e in _notices(s.events) if e.startswith("abc told")] == [TOLD.format(text=line)]
    assert [t.state for t in _tasks(s.events, FIRST)][-1] == "stopped"
    assert [t.state for t in _tasks(s.events, SECOND)][-1] == "finished"  # the other one went on
    assert _of(s.events, TaskAnswer) == [TaskAnswer(SECOND, "beta", "Mill", _tasks(s.events, SECOND)[0].label)]
    assert events[-1].status == "completed" and not _of(s.events, Notice)
    assert s.records("mismatch") == []
    await s.close()


def _given_work_in_a_later_turn() -> list[dict[str, Any]]:
    """Composed, and not a run Codex played: `kids` whole (the sub-agent spawned in abc's first turn, finished);
    then a second abc turn (`kids`' `turn/start`, its reply and `turn/started`, the Codex turn id made ...90) in
    which `kids_more`'s `sendInput` gives the same sub-agent more work and its second turn starts; then Stop as
    `kids_stop` recorded it: the main turn's interrupt, reply and interrupted end (turn id made ...90), and the
    sub-agent's interrupt, reply and interrupted end (its turn id made `kids_more`'s second, ...11)."""
    kids, more, stop = _steps("kids"), _steps("kids_more"), _steps("kids_stop")
    second = "00000000-0000-7000-8000-000000000090"
    start = _where(kids, "turn/start", direction="out")
    turn = copy.deepcopy([kids[start], kids[_reply_at(kids, start)], kids[_where(kids, "turn/started", THREAD)]])
    turn[0]["msg"]["id"] = turn[1]["msg"]["id"] = 9301
    given = [more[_tool(more, "item/started", "sendInput")], more[_tool(more, "item/completed", "sendInput")]]
    run = [more[_where(more, "turn/started", FIRST, n=1)]]
    main = _where(stop, "turn/interrupt", THREAD, direction="out")
    child = _where(stop, "turn/interrupt", FIRST, direction="out")
    main_stop = [stop[main], stop[_reply_at(stop, main)], stop[_where(stop, "turn/completed", THREAD)]]
    child_stop = [stop[child], stop[_reply_at(stop, child)], stop[_where(stop, "turn/completed", FIRST)]]
    return (copy.deepcopy(kids) + _moved(turn + given, MAIN_TURN, second) + copy.deepcopy(run)
            + _moved(main_stop, MAIN_TURN, second) + _moved(child_stop, FIRST_TURN, SECOND_TURN))


async def test_stop_reaches_a_sub_agent_given_more_work_in_the_stopped_turn(tmp_path: Path) -> None:
    s = NvSession(tmp_path, _given_work_in_a_later_turn())
    await _ready_and_turn(s, "first")
    await s.orch.send("second")
    await s.until(lambda e: isinstance(e, TaskUpdated) and e.task_id == FIRST and e.state == "progress")
    await s.orch.interrupt()
    await s.until(lambda e: isinstance(e, TurnEnded))
    await s.until(lambda e: isinstance(e, TaskUpdated) and e.task_id == FIRST and e.state == "stopped")
    assert s.params("turn/interrupt") == [{"threadId": THREAD, "turnId": "00000000-0000-7000-8000-000000000090"},
                                          {"threadId": FIRST, "turnId": SECOND_TURN}]
    assert [t.state for t in _tasks(s.events, FIRST)][-1] == "stopped"
    assert s.records("mismatch") == []
    await s.close()


# --- a sub-agent that outlives its turn ---------------------------------------------------------------------------


async def test_one_not_waited_for_refuses_the_switches_while_it_runs_then_answers_with_no_turn_open(
        tmp_path: Path) -> None:
    """`kids_outlive` with `turns`' recorded usage read and its refusal put right after the main turn's end: the
    stand-in waits there for the read, so the sub-agent is known to run on while the switches are asked for."""
    rec, turns = _steps("kids_outlive"), _steps("turns")
    gate = copy.deepcopy(turns[-2:])
    assert gate[0]["msg"]["method"] == "account/rateLimits/read" and "error" in gate[1]["msg"]
    gate[0]["msg"]["id"] = gate[1]["msg"]["id"] = 9302
    end = _where(rec, "turn/completed", THREAD)
    s = NvSession(tmp_path, copy.deepcopy(rec[: end + 1]) + gate + copy.deepcopy(rec[end + 1:]))
    events = await _ready_and_turn(s)
    assert events[-1].status == "completed" and [t.state for t in _tasks(events, FIRST)][-1] == "progress"
    before = len(s.written())
    for call in (s.orch.new_session(), s.orch.open_session("00000000-0000-7000-8000-000000000098")):
        with pytest.raises(Busy) as refused:
            await call
        assert str(refused.value) == jobs_running(0, 1)
    assert len(s.written()) == before
    await s.orch.refresh_usage()
    later = await s.until(lambda e: isinstance(e, TaskUpdated) and e.task_id == FIRST and e.state == "finished")
    assert _of(later, TaskAnswer) == [TaskAnswer(FIRST, "delta", "Newton", _tasks(events, FIRST)[0].label)]
    assert not _of(later, TurnStarted) and not _of(later, TurnEnded) and not _of(later, Activity)
    assert s.records("mismatch") == []
    await s.close()


# --- on the screen ------------------------------------------------------------------------------------------------


async def test_two_sub_agents_on_the_screen_over_the_adapter(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`kids_two` played through the adapter and the stand-in and drawn by the chat screen itself."""
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(tmp_path / "state"))
    s = NvSession(tmp_path, "kids_two")
    app = ChatApp(s.orch, SessionOptions(cwd=str(tmp_path)), clock=FakeClock(), tick=0.02)
    async with app.run_test(size=(160, 40)) as pilot:
        await started(pilot, app)
        await pilot.press(*"go", "enter")
        await wait_until(pilot, lambda: app.turns_started == 1 and not app.busy and len(rows(app, TaskAnswerRow)) == 2
                         and all(not row.running for row in app.tasks.values()), timeout=30.0)
        assert [plain(row) for row in app.tasks.values()] == [
            f"● Darwin · reply with the single word alpha · Codex sub-agent · {MODEL} · 0s · finished",
            f"● Halley · reply with the single word beta · Codex sub-agent · {MODEL} · 0s · finished"]
        assert [(row.who, row.text) for row in rows(app, TaskAnswerRow)] == [
            ("Codex sub-agent Darwin (reply with the single word alpha)", "alpha"),
            ("Codex sub-agent Halley (reply with the single word beta)", "beta")]
        shown = screen_text(app)
        assert f"Started a sub-agent: reply with the single word alpha ({MODEL})" in shown
        assert f"Started a sub-agent: reply with the single word beta ({MODEL})" in shown
        answers = [row.text for row in rows(app, AssistantRow)]
        assert "alpha" not in answers and "beta" not in answers  # no sub-agent's message in the conversation
        assert FIRST in answers[-1] and SECOND in answers[-1]  # the main reply, which quotes both threads
    assert s.records("mismatch") == []
    await s.close()

"""A sub-agent whose route sends its work as events (contract rule 14) in the chat screen: its row, its transcript
opened in place of the conversation, its answer in the conversation, x on its row.

The events are made up here and pushed through the scripted stand-in, in the shapes the Codex route gives them.
No test starts a real CLI, and none sleeps for a fixed time.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest
from test_chat_app import CAPS, SIZE, FakeClock, act, make, plain, rows, screen_text, started, wait_until
from test_chat_app_sessions import SESSIONS
from test_chat_claude import Session, _of, _ready
from test_chat_subagent import on_row, opened

from agent_bridge.chat.app import FEED_LEFT_OUT, RUN_AGAIN
from agent_bridge.chat.bottom import TaskRow
from agent_bridge.chat.contract import ApprovalRequested, TaskActivity, TaskAnswer, TaskUpdated, TurnEnded, TurnStarted
from agent_bridge.chat.subagent import TaskFeed
from agent_bridge.chat.transcript import AssistantRow, TaskAnswerRow
from agent_bridge.stream_events import StreamEvent

STOP_CAPS = dataclasses.replace(CAPS, stop_task=True)
MODEL = "gpt-6.2-sol"


def agent(state: str = "started", task_id: str = "c1", **fields: object) -> TaskUpdated:
    values: dict[str, object] = dict(kind="agent", label="alpha", backend="codex", model=MODEL, activity=True)
    values.update(fields)
    return TaskUpdated(task_id, state, **values)  # type: ignore[arg-type]


def work(event: StreamEvent, task_id: str = "c1") -> TaskActivity:
    return TaskActivity(task_id, event)


def said(text: str, item_id: str) -> TaskActivity:
    return work(StreamEvent("message", text=text, item_id=item_id))


def runs(command: str, item_id: str) -> TaskActivity:
    return work(StreamEvent("command", text=command, input=command, item_id=item_id, status="inProgress"))


async def test_the_row_shows_its_name_label_kind_model_time_state_and_what_it_does() -> None:
    clock = FakeClock()
    app, orch = make(clock=clock)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        orch.push(agent())
        await wait_until(pilot, lambda: "c1" in app.tasks)
        clock.now += 3
        orch.push(agent("progress", detail="Start-Sleep -Seconds 8"))
        row = app.tasks["c1"]
        await wait_until(pilot, lambda: "Start-Sleep" in plain(row))
        assert plain(row) == f"● alpha · Codex sub-agent · {MODEL} · 3s · running · Start-Sleep -Seconds 8"
        orch.push(agent("finished"), agent("finished", name="Einstein"))
        await wait_until(pilot, lambda: "Einstein" in plain(row))
        assert plain(row) == f"● Einstein · alpha · Codex sub-agent · {MODEL} · 3s · finished"
        assert row.title == "Einstein (alpha)"


async def test_enter_opens_its_transcript_with_what_came_before_then_follows_it() -> None:
    app, orch = make([[TurnStarted("t1"), act("message", text="conversation text", item_id="c1"), TurnEnded("t1")]])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"go", "enter")
        await wait_until(pilot, lambda: "conversation text" in screen_text(app))
        orch.push(agent(), said("I will run the command.", "m1"), runs("Start-Sleep -Seconds 8", "x1"))
        await opened(pilot, app, "c1")
        await wait_until(pilot, lambda: "I will run the command." in screen_text(app))
        shown = screen_text(app)
        assert "Start-Sleep -Seconds 8" in shown and "conversation text" not in shown
        assert f"alpha · Codex sub-agent · {MODEL} · running" in shown and "esc to go back" in shown
        assert app.focused is app.prompt
        orch.push(work(StreamEvent("message_delta", text="alp", item_id="m2")),
                  work(StreamEvent("message_delta", text="ha done", item_id="m2")))
        await wait_until(pilot, lambda: "alpha done" in screen_text(app))  # it follows while open
        assert not [r for r in rows(app, AssistantRow) if "alpha done" in r.text]  # in its view only


async def test_esc_goes_back_and_what_comes_meanwhile_is_kept_for_the_next_opening() -> None:
    app, orch = make([[TurnStarted("t1"), act("message", text="conversation text", item_id="c1"), TurnEnded("t1")]])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"go", "enter")
        await wait_until(pilot, lambda: "conversation text" in screen_text(app))
        orch.push(agent(), said("first line", "m1"))
        await opened(pilot, app, "c1")
        await wait_until(pilot, lambda: "first line" in screen_text(app))
        await pilot.press("escape")
        await wait_until(pilot, lambda: app.viewing is None and "conversation text" in screen_text(app))
        assert "first line" not in screen_text(app)
        orch.push(said("second line", "m2"))
        await wait_until(pilot, lambda: len(app.task_feeds["c1"].items) == 2)  # it came, and was kept
        assert "second line" not in screen_text(app)  # not in the conversation
        await opened(pilot, app, "c1")
        await wait_until(pilot, lambda: "first line" in screen_text(app) and "second line" in screen_text(app))


async def test_its_answer_is_a_row_of_the_conversation_marked_with_whose_it_is() -> None:
    app, orch = make([[TurnStarted("t1"), act("message", text="conversation text", item_id="c1"), TurnEnded("t1")]])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"go", "enter")
        await wait_until(pilot, lambda: "conversation text" in screen_text(app))
        orch.push(agent(name="Einstein"))
        await opened(pilot, app, "c1")
        orch.push(TaskAnswer("c1", "alpha\nsecond line", "Einstein", "alpha"), agent("finished", name="Einstein"))
        await wait_until(pilot, lambda: bool(rows(app, TaskAnswerRow)))  # with its transcript open, all the same
        await pilot.press("escape")
        await wait_until(pilot, lambda: "Codex sub-agent Einstein (alpha) answered" in screen_text(app))
        shown = screen_text(app)
        assert "│ alpha" in shown and "│ second line" in shown
        answer, = rows(app, TaskAnswerRow)
        assert answer.text == "alpha\nsecond line"
        assert not [r for r in rows(app, AssistantRow) if "alpha" in r.text]  # never read as the agent's own


async def test_x_on_its_row_asks_the_route_to_stop_it() -> None:
    app, orch = make(caps=STOP_CAPS)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        orch.push(agent(name="Einstein"))
        await on_row(pilot, app, "c1")
        await pilot.press("x")
        await wait_until(pilot, lambda: orch.called("stop_task") != [])
        assert orch.called("stop_task")[0].args == ("c1",)
        assert "Stopping Einstein (alpha)" in plain(app.footer_left)


async def test_a_stopped_run_opened_late_shows_what_it_left_open_closed() -> None:
    app, orch = make()
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        orch.push(agent(), runs("Start-Sleep -Seconds 70", "x1"),
                  work(StreamEvent("message_delta", text="half a sen", item_id="m1")), agent("stopped"))
        await wait_until(pilot, lambda: "c1" in app.tasks and not app.tasks["c1"].running)
        await opened(pilot, app, "c1")
        await wait_until(pilot, lambda: "Stopped." in screen_text(app))
        shown = screen_text(app)
        assert "Start-Sleep -Seconds 70" in shown and "half a sen" in shown
        assert f"alpha · Codex sub-agent · {MODEL} · stopped" in shown


async def test_a_run_again_shows_the_row_running_and_the_transcript_marks_where_the_next_run_began() -> None:
    clock = FakeClock()
    app, orch = make(clock=clock)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        orch.push(agent(), said("first run", "m1"), agent("stopped"))
        await wait_until(pilot, lambda: "c1" in app.tasks and not app.tasks["c1"].running)
        row = app.tasks["c1"]
        assert row.ended is not None
        clock.now += 20
        orch.push(agent("progress"), said("second run", "m2"))
        await wait_until(pilot, lambda: row.running)
        assert row.ended is None and row.started == clock.now  # it stays, and counts the new run's time
        await opened(pilot, app, "c1")
        await wait_until(pilot, lambda: "second run" in screen_text(app))
        shown = screen_text(app)
        assert shown.index("first run") < shown.index("Stopped.") < shown.index(RUN_AGAIN) < shown.index("second run")


def test_what_is_kept_of_a_tasks_work_is_bounded_and_says_what_it_let_go() -> None:
    feed = TaskFeed(keep=100)
    for n in range(1000):
        feed.add(StreamEvent("message", text=f"line {n}", item_id=f"m{n}"))
    assert len(feed.items) <= 200 and feed.left_out >= 800
    assert feed.snapshot()[-1].text == "line 999"  # type: ignore[union-attr]
    assert len(feed.items) + feed.left_out == 1000
    assert FEED_LEFT_OUT.format(count=feed.left_out).startswith(f"The first {feed.left_out} events")


async def test_a_route_that_does_not_send_a_tasks_work_marks_no_task_and_sends_none(tmp_path: Path) -> None:
    """The Claude route's bridge job (`late`): its row is the one it was, and no task's work comes as events."""
    s = Session(tmp_path, "late")
    await _ready(s)
    await s.orch.send("Start a bridge job.")
    run = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    await s.orch.answer(run.request_id, "allow")
    await s.until(lambda e: isinstance(e, TaskUpdated) and e.state == "finished")
    assert _of(s.events, TaskUpdated) and not [t for t in _of(s.events, TaskUpdated) if t.activity]
    assert not _of(s.events, TaskActivity) and not _of(s.events, TaskAnswer)
    await s.close()


async def test_a_switch_lets_go_of_what_was_kept_of_the_old_sessions_sub_agents(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(tmp_path / "state"))
    app, orch = make(caps=SESSIONS)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        orch.push(agent(), said("a line of the old session", "m1"), agent("finished"))
        await wait_until(pilot, lambda: "c1" in app.tasks and not app.tasks["c1"].running and "c1" in app.task_feeds)
        await pilot.press(*"/clear", "enter")
        await wait_until(pilot, lambda: app.ready is not None and app.ready.session_id == "new-1")
        await pilot.pause()
        assert app.task_feeds == {}  # its kept work goes with its row
        assert app.tasks == {} and not list(app.task_list.query(TaskRow))

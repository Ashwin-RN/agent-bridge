"""Sub-agents in the chat screen: their names, the keyboard on their rows, an open transcript, Stop.

The stream logs are written here with the bridge's own writer into a temporary state folder, with
made-up content. No test starts a real CLI, and none sleeps for a fixed time.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import pytest
from test_chat_app import CAPS, SIZE, FakeClock, act, make, plain, screen_text, started, wait_until
from test_chat_claude import Session, _of, _ready

from agent_bridge import __version__
from agent_bridge.chat.app import TASK_HINT, TASK_KEEP_SECONDS
from agent_bridge.chat.contract import ApprovalOption, ApprovalRequested, TaskUpdated, TurnEnded, TurnStarted
from agent_bridge.chat.subagent import JobLog, JobNote, JobPrompt, collapse
from agent_bridge.stream_events import StreamEvent, StreamGone
from agent_bridge.stream_log import StreamLog, stream_path

STOP_CAPS = dataclasses.replace(CAPS, stop_task=True)


@pytest.fixture(autouse=True)
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "state"
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(folder))
    return folder


def job_log(state: Path, job_id: str, *, cli: str = "claude", label: str | None = "reviewer",
            prompt: str = "Review the diff.\nBe brief.") -> StreamLog:
    log = StreamLog(stream_path(state, job_id))
    log.start({"job_id": job_id, "backend": "claude", "cli": cli, "model": "small-model", "effort": "low",
               "label": label, "prompt": prompt})
    return log


def said(text: str, message_id: str) -> str:
    return json.dumps({"type": "assistant", "message": {"id": message_id, "content": [{"type": "text", "text": text}]}})


def tool(name: str, use_id: str, **tool_input: object) -> str:
    block = {"type": "tool_use", "id": use_id, "name": name, "input": tool_input}
    return json.dumps({"type": "assistant", "message": {"id": f"m-{use_id}", "content": [block]}})


def result(use_id: str, text: str) -> str:
    block = {"type": "tool_result", "tool_use_id": use_id, "content": text}
    return json.dumps({"type": "user", "message": {"content": [block]}})


def bridge_task(task_id: str = "k1", job_id: str | None = "claude-aa11", state: str = "started", **fields: object) -> TaskUpdated:
    values: dict[str, object] = dict(kind="bridge", label="agent-bridge/run", backend="claude", job_id=job_id, name="reviewer")
    values.update(fields)
    return TaskUpdated(task_id, state, **values)  # type: ignore[arg-type]


async def on_row(pilot, app, task_id: str = "k1") -> None:
    """Ctrl+T, then wait until the keyboard is on that task's row."""
    await wait_until(pilot, lambda: task_id in app.tasks)
    await pilot.press("ctrl+t")
    await wait_until(pilot, lambda: app.focused is app.tasks[task_id])


async def opened(pilot, app, task_id: str = "k1") -> None:
    await on_row(pilot, app, task_id)
    await pilot.press("enter")
    await wait_until(pilot, lambda: app.viewing == task_id)


# --- the Claude route names the sub-agent --------------------------------------------------------


async def test_claude_bridge_task_carries_the_sub_agents_name_and_model(tmp_path: Path) -> None:
    s = Session(tmp_path, "late")
    await _ready(s)
    await s.orch.send("Start a bridge job.")
    run = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    await s.orch.answer(run.request_id, "allow")
    await s.until(lambda e: isinstance(e, TaskUpdated) and e.state == "finished")
    tasks = _of(s.events, TaskUpdated)
    assert all(t.name == "late-claude" and t.model == "haiku" for t in tasks)  # the run call's label and model
    assert tasks[0].label == "agent-bridge/run"  # the route's own word for the task is kept beside it
    await s.close()


async def test_claude_says_the_job_id_as_soon_as_the_run_result_gives_it(tmp_path: Path) -> None:
    s = Session(tmp_path, "late")
    await _ready(s)
    await s.orch.send("Start a bridge job.")
    run = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    await s.orch.answer(run.request_id, "allow")
    await s.until(lambda e: isinstance(e, TaskUpdated) and e.state == "progress" and e.detail)
    tasks = _of(s.events, TaskUpdated)
    assert tasks[0].state == "started" and tasks[0].job_id is None  # the task starts before its job id is known
    told = tasks[1]
    assert told.state == "progress" and told.job_id == "claude-0a1b2c3d" and told.detail is None  # not a progress line
    assert told.name == "late-claude" and told.item_id == tasks[0].item_id
    await s.close()


# --- reading a job's log --------------------------------------------------------------------------


def test_job_log_reads_what_the_bridge_wrote(state: Path) -> None:
    writer = job_log(state, "claude-aa11", prompt="\n".join(f"line {n}" for n in range(30)))
    reader = JobLog(state, "claude-aa11")
    first = reader.poll()
    assert isinstance(first[0], JobPrompt)
    assert first[0].text.splitlines()[0] == "line 0" and first[0].text.splitlines()[-1] == "… 18 more lines"
    facts = reader.facts
    assert (facts.backend, facts.model, facts.effort, facts.label) == ("claude", "small-model", "low", "reviewer")
    assert reader.poll() == [] and not reader.ended

    writer.out(tool("Read", "t1", file_path="a.py"))
    writer.out(result("t1", "one\ntwo"))
    writer.err("a warning from the CLI\n")
    got = reader.poll()
    assert [(e.kind, e.tool) for e in got if isinstance(e, StreamEvent)] == [("tool_call", "Read"), ("tool_result", "Read")]
    assert JobNote("stderr: a warning from the CLI") in got

    writer.end("failed", 3)
    (end,) = reader.poll()
    assert isinstance(end, JobNote) and end.error and end.text.startswith("Job ended: failed, exit code 3")
    assert reader.ended and facts.status == "failed" and facts.exit_code == 3


def test_job_log_shows_an_unknown_format_as_plain_lines(state: Path) -> None:
    writer = job_log(state, "other-1", cli="some-new-cli")
    writer.out("first raw line")
    writer.out("   ")
    reader = JobLog(state, "other-1")
    got = reader.poll()
    assert isinstance(got[0], JobPrompt) and isinstance(got[1], JobNote) and "not known here" in got[1].text
    assert got[2:] == [JobNote("first raw line")]


def test_job_log_refuses_a_name_that_is_not_a_job_id(state: Path) -> None:
    for bad in ("", "../bridge", ".hidden", "a/b", "a\\b"):
        with pytest.raises(ValueError):
            JobLog(state, bad)
    with pytest.raises(FileNotFoundError):
        JobLog(state, "claude-none").poll()


def test_job_log_says_when_the_file_goes_away(state: Path) -> None:
    writer = job_log(state, "claude-gone")
    reader = JobLog(state, "claude-gone")
    assert reader.poll()
    writer.end("completed", 0)
    stream_path(state, "claude-gone").unlink()
    with pytest.raises(StreamGone):
        reader.poll()


def test_collapse_joins_the_pieces_of_a_text() -> None:
    def ev(kind: str, text: str, item_id: str | None = None) -> StreamEvent:
        return StreamEvent(kind, text=text, item_id=item_id)

    step = StreamEvent("tool_call", tool="Read", item_id="t1")
    items = [
        ev("message_delta", "Hel", "m1"), ev("thinking_delta", "hm", "th1"), ev("message_delta", "lo", "m1"),
        ev("message", "Hello.", "m1"),  # the whole text takes the place of its pieces, where they were
        ev("message_delta", "loose "), ev("message_delta", "run"),  # no id: one run, until something else arrives
        step,
        ev("message_delta", "next"),
        ev("message", "alone", "m9"),
        JobNote("a note"),
        ev("message_delta", "still ", "m5"), ev("message_delta", "coming", "m5"),  # not finished yet
    ]
    assert collapse(items) == [
        ev("message", "Hello.", "m1"), ev("thinking_delta", "hm", "th1"),
        ev("message_delta", "loose run"),
        step,
        ev("message_delta", "next"),
        ev("message", "alone", "m9"),
        JobNote("a note"),
        ev("message_delta", "still coming", "m5"),
    ]


# --- the task rows --------------------------------------------------------------------------------


async def test_a_named_sub_agents_row_shows_its_name_and_a_tidy_detail() -> None:
    clock = FakeClock()
    app, orch = make(clock=clock)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        orch.push(bridge_task())
        await wait_until(pilot, lambda: "k1" in app.tasks)
        clock.now += 4
        orch.push(bridge_task(state="progress", model="small-model",
                              detail="claude · requested small-model · low · running 4s · reading a.py · reviewer · claude"))
        await wait_until(pilot, lambda: "reading a.py" in plain(app.tasks["k1"]))
        row = app.tasks["k1"]
        assert plain(row) == "● reviewer · Claude · Small Model · 4s · running · low · reading a.py"
        assert (row.job_id, row.kind, row.model, row.label) == ("claude-aa11", "bridge", "small-model", "agent-bridge/run")
        orch.push(bridge_task(state="finished", detail="agent-bridge/run completed"))
        await wait_until(pilot, lambda: not row.running)
        assert plain(row) == "● reviewer · Claude · Small Model · 4s · ✓ done"


async def test_ctrl_t_puts_the_keyboard_on_the_rows_and_esc_gives_it_back() -> None:
    app, orch = make([[TurnStarted("t1")]])  # a turn that stays open
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press("ctrl+t")
        await wait_until(pilot, lambda: "No background tasks" in plain(app.footer_left))
        assert app.focused is app.prompt
        await pilot.press(*"go", "enter")
        await wait_until(pilot, lambda: app.busy)
        orch.push(bridge_task("k1"), bridge_task("k2", job_id="claude-bb22", name="searcher"))
        await wait_until(pilot, lambda: len(app.tasks) == 2)
        await pilot.press("ctrl+t")
        await wait_until(pilot, lambda: app.focused is app.tasks["k1"])
        await wait_until(pilot, lambda: plain(app.footer_left) == TASK_HINT)
        assert plain(app.tasks["k1"]).startswith("❯ reviewer") and plain(app.tasks["k2"]).startswith("● searcher")
        await pilot.press("down")
        await wait_until(pilot, lambda: app.focused is app.tasks["k2"])
        await pilot.press("down")  # past the last row: round to the first
        await wait_until(pilot, lambda: app.focused is app.tasks["k1"])
        await pilot.press("up")
        await wait_until(pilot, lambda: app.focused is app.tasks["k2"])
        await pilot.press("escape")
        await wait_until(pilot, lambda: app.focused is app.prompt)
        await wait_until(pilot, lambda: plain(app.footer_left) != TASK_HINT)
        assert app.busy and orch.called("interrupt") == []  # Esc only left the rows; the turn goes on


async def test_slash_tasks_does_what_ctrl_t_does() -> None:
    app, orch = make()
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        orch.push(bridge_task())
        await wait_until(pilot, lambda: "k1" in app.tasks)
        await pilot.press(*"/tasks")
        await wait_until(pilot, lambda: app.menu.is_open)
        assert [item.name for item in app.menu.items] == ["tasks"]
        await pilot.press("enter")
        await wait_until(pilot, lambda: app.focused is app.tasks["k1"])
        assert orch.called("send") == []  # an app command: nothing was sent to the agent


async def test_x_stops_a_running_task_and_only_a_running_one() -> None:
    app, orch = make(caps=STOP_CAPS)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        orch.push(bridge_task())
        await on_row(pilot, app)
        await pilot.press("x")
        await wait_until(pilot, lambda: orch.called("stop_task") != [])
        assert orch.called("stop_task")[0].args == ("k1",)
        assert "Stopping reviewer" in plain(app.footer_left)
        orch.push(bridge_task(state="stopped"))
        await wait_until(pilot, lambda: not app.tasks["k1"].running)
        await pilot.press("x")
        await wait_until(pilot, lambda: "reviewer has already ended" in plain(app.footer_left))
        assert len(orch.called("stop_task")) == 1
        assert plain(app.tasks["k1"]).startswith("❯ reviewer")
        await pilot.press("escape")
        await wait_until(pilot, lambda: plain(app.tasks["k1"]).startswith("● reviewer"))  # an ended row loses its pointer too


async def test_x_says_so_when_the_session_cannot_stop_a_task() -> None:
    app, orch = make()  # CAPS has no stop_task
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        orch.push(bridge_task())
        await on_row(pilot, app)
        await pilot.press("x")
        await wait_until(pilot, lambda: "This session cannot stop a task" in plain(app.footer_left))
        assert orch.called("stop_task") == []


async def test_an_ended_row_leaves_after_a_while_and_ctrl_t_shows_it_again() -> None:
    clock = FakeClock()
    app, orch = make(clock=clock)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        orch.push(bridge_task("k1"), bridge_task("k2", job_id="claude-bb22", name="searcher"))
        await wait_until(pilot, lambda: len(app.tasks) == 2)
        orch.push(bridge_task("k1", state="finished"))
        await wait_until(pilot, lambda: not app.tasks["k1"].running)
        clock.now += TASK_KEEP_SECONDS - 1
        await pilot.pause(0.1)
        assert "reviewer" in screen_text(app)  # still there just before the time is up
        clock.now += 2
        await wait_until(pilot, lambda: "reviewer" not in screen_text(app))
        assert "searcher" in screen_text(app)  # a running row stays
        await pilot.press("ctrl+t")
        await wait_until(pilot, lambda: "reviewer" in screen_text(app))
        await pilot.press("escape")
        await wait_until(pilot, lambda: "reviewer" not in screen_text(app))


# --- an open sub-agent ---------------------------------------------------------------------------


async def test_enter_opens_a_bridge_jobs_transcript_and_follows_it(state: Path) -> None:
    writer = job_log(state, "claude-aa11", label=None)
    writer.out(said("Reading the file.", "m1"))
    writer.out(tool("Read", "t1", file_path="a.py"))
    app, orch = make([[TurnStarted("t1"), act("message", text="conversation text", item_id="c1"), TurnEnded("t1")]])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"go", "enter")
        await wait_until(pilot, lambda: "conversation text" in screen_text(app))
        orch.push(bridge_task(name=None))  # the route did not say the name: the log's header does not either
        await opened(pilot, app)
        await wait_until(pilot, lambda: "Reading the file." in screen_text(app) and "Read(a.py)" in screen_text(app))
        shown = screen_text(app)
        assert "> Review the diff." in shown and "Be brief." in shown  # what the sub-agent was asked
        assert "Read(a.py)" in shown
        assert "conversation text" not in shown  # the conversation is out of the way, not gone
        assert "agent-bridge/run · claude · small-model · low · job claude-aa11 · running" in shown
        assert "esc to go back" in shown
        assert app.focused is app.prompt  # typing still goes to the prompt

        writer.out(result("t1", "one line"))
        writer.out(said("All done.", "m2"))
        await wait_until(pilot, lambda: "All done." in screen_text(app))  # it grows while the job runs
        writer.end("completed", 0)
        await wait_until(pilot, lambda: "Job ended: completed" in screen_text(app))
        await wait_until(pilot, lambda: "job claude-aa11 · completed" in screen_text(app))  # the head line says it too


async def test_the_log_header_names_a_row_the_route_left_unnamed(state: Path) -> None:
    job_log(state, "claude-aa11", label="reviewer")
    app, orch = make()
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        orch.push(bridge_task(name=None))
        await wait_until(pilot, lambda: "k1" in app.tasks)
        assert plain(app.tasks["k1"]).startswith("● agent-bridge/run")
        await opened(pilot, app)
        await wait_until(pilot, lambda: plain(app.tasks["k1"]).startswith("● reviewer"))
        await wait_until(pilot, lambda: "reviewer · claude · small-model" in screen_text(app))
        assert app.tasks["k1"].model == "small-model"


async def test_esc_with_a_sub_agent_open_only_closes_it(state: Path) -> None:
    writer = job_log(state, "claude-aa11")
    writer.out(said("Sub-agent text.", "m1"))
    app, orch = make([[TurnStarted("t1"), act("message", text="conversation text", item_id="c1")]])  # the turn stays open
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"go", "enter")
        await wait_until(pilot, lambda: "conversation text" in screen_text(app))
        orch.push(bridge_task())
        await opened(pilot, app)
        await wait_until(pilot, lambda: "Sub-agent text." in screen_text(app))
        await pilot.press("escape")
        await wait_until(pilot, lambda: app.viewing is None and "conversation text" in screen_text(app))
        assert "Sub-agent text." not in screen_text(app)
        await wait_until(pilot, lambda: app.sub_view.rows() == [])  # nothing of the sub-agent is kept
        assert app.busy and orch.called("interrupt") == []  # the first Esc did not touch the turn
        await pilot.press("escape")
        await wait_until(pilot, lambda: orch.called("interrupt") != [])  # the next one does its usual job


async def test_scroll_and_expand_keys_act_on_the_open_sub_agent(state: Path) -> None:
    writer = job_log(state, "claude-aa11")
    for n in range(60):
        writer.out(tool("Read", f"t{n}", file_path=f"file{n}.py"))
        writer.out(result(f"t{n}", "\n".join(f"out {n}.{k}" for k in range(8))))
    app, orch = make()
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        orch.push(bridge_task())
        await opened(pilot, app)
        await wait_until(pilot, lambda: "Read(file59.py)" in screen_text(app))  # it follows the newest row
        assert "out 59.7" not in screen_text(app)  # long output is folded
        await pilot.press("ctrl+o")
        await wait_until(pilot, lambda: "out 59.7" in screen_text(app))
        await pilot.press("ctrl+o")
        await wait_until(pilot, lambda: "out 59.7" not in screen_text(app))
        bottom, behind = app.sub_view.scroll_y, app.transcript.scroll_y
        await pilot.press("pageup")
        await wait_until(pilot, lambda: app.sub_view.scroll_y < bottom)
        assert app.transcript.scroll_y == behind  # the conversation behind it did not move
        await pilot.press("ctrl+end")
        await wait_until(pilot, lambda: app.sub_view.scroll_y >= app.sub_view.max_scroll_y - 1)


async def test_the_conversation_keeps_its_place_while_a_sub_agent_is_open(state: Path) -> None:
    writer = job_log(state, "claude-aa11")
    writer.out(said("Sub-agent text.", "m1"))
    turn = [TurnStarted("t1")]
    turn += [act("message", text=f"message {n}\n\nsecond paragraph {n}", item_id=f"m{n}") for n in range(40)]
    app, orch = make([turn + [TurnEnded("t1")]])

    def top_message() -> str:
        return next(line.strip() for line in screen_text(app).splitlines() if "message" in line)

    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"go", "enter")
        await wait_until(pilot, lambda: "message 39" in screen_text(app))
        await pilot.press("pageup", "pageup")
        await wait_until(pilot, lambda: not app.transcript.following and "message 39" not in screen_text(app))
        await pilot.pause()
        place, top = app.transcript.scroll_y, top_message()
        orch.push(bridge_task())
        await opened(pilot, app)
        await wait_until(pilot, lambda: "Sub-agent text." in screen_text(app))
        await pilot.press("pageup", "ctrl+end")  # scrolling the sub-agent
        await pilot.press("escape")
        await wait_until(pilot, lambda: app.viewing is None and "message" in screen_text(app))
        await pilot.pause()
        assert (app.transcript.scroll_y, top_message()) == (place, top) and not app.transcript.following


async def test_a_task_that_is_not_a_bridge_job_opens_nothing() -> None:
    app, orch = make()
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        orch.push(TaskUpdated("a1", "started", kind="agent", label="Search the docs"))
        await on_row(pilot, app, "a1")
        await pilot.press("enter")
        said_so = "No transcript to open for Search the docs: only a bridge job has one"
        await wait_until(pilot, lambda: plain(app.footer_left) == said_so)
        assert app.viewing is None and f"abc v{__version__}" in screen_text(app)


async def test_a_running_job_with_no_log_yet_is_waited_for(state: Path) -> None:
    app, orch = make()
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        orch.push(bridge_task())
        await opened(pilot, app)
        await wait_until(pilot, lambda: "Waiting for the log of job claude-aa11" in screen_text(app))
        writer = job_log(state, "claude-aa11")
        writer.out(said("Here now.", "m1"))
        await wait_until(pilot, lambda: "Here now." in screen_text(app))


async def test_an_ended_job_with_no_log_says_so() -> None:
    app, orch = make()
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        orch.push(bridge_task(), bridge_task(state="finished"))
        await wait_until(pilot, lambda: "k1" in app.tasks and not app.tasks["k1"].running)
        await opened(pilot, app)
        await wait_until(pilot, lambda: "There is no stream log for job claude-aa11" in screen_text(app))


async def test_sending_a_message_goes_back_to_the_conversation(state: Path) -> None:
    writer = job_log(state, "claude-aa11")
    writer.out(said("Sub-agent text.", "m1"))
    app, orch = make([[TurnStarted("t1"), act("message", text="the answer", item_id="c1"), TurnEnded("t1")]])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        orch.push(bridge_task())
        await opened(pilot, app)
        await wait_until(pilot, lambda: "Sub-agent text." in screen_text(app))
        await pilot.press(*"question", "enter")
        await wait_until(pilot, lambda: "the answer" in screen_text(app))
        assert app.viewing is None and "Sub-agent text." not in screen_text(app)


async def test_an_approval_is_seen_and_answered_while_a_sub_agent_is_open(state: Path) -> None:
    writer = job_log(state, "claude-aa11")
    writer.out(said("Sub-agent text.", "m1"))
    app, orch = make([[TurnStarted("t1")]])  # the turn stays open
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"go", "enter")
        await wait_until(pilot, lambda: app.busy)
        orch.push(bridge_task())
        await opened(pilot, app)
        await wait_until(pilot, lambda: "Sub-agent text." in screen_text(app))
        options = (ApprovalOption("yes", "Yes", "allow_once"), ApprovalOption("no", "No", "deny"))
        orch.push(ApprovalRequested("r1", "command", "Run a command", options, detail="echo hello"))
        # the approval and the sub-agent, on screen at once
        await wait_until(pilot, lambda: app.approval.is_open and "echo hello" in screen_text(app)
                         and "Sub-agent text." in screen_text(app))
        await pilot.press("1")
        await wait_until(pilot, lambda: orch.called("answer") != [])
        assert orch.called("answer")[0].args == ("r1", "yes") and app.viewing == "k1"


async def test_a_very_long_log_opens_on_its_newest_part(state: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import agent_bridge.chat.app as app_module

    monkeypatch.setattr(app_module, "SUB_TAIL", 12)
    writer = job_log(state, "claude-aa11")
    for n in range(40):
        writer.out(said(f"note number {n}", f"m{n}"))
    app, orch = make()
    async with app.run_test(size=(100, 60)) as pilot:
        await started(pilot, app)
        orch.push(bridge_task())
        await opened(pilot, app)
        await wait_until(pilot, lambda: "note number 39" in screen_text(app) and "note number 28" in screen_text(app))
        shown = screen_text(app)
        assert "note number 27" not in shown and "note number 0" not in shown  # only the newest twelve
        assert "> Review the diff." in shown  # under what the sub-agent was asked
        assert "The first 28 events of this job are not shown here." in shown
        assert "agent-bridge watch claude-aa11" in shown  # and where the whole log can be read
        writer.out(said("a new note", "m-new"))
        await wait_until(pilot, lambda: "a new note" in screen_text(app))  # what comes after is drawn as usual


async def test_many_new_rows_at_once_are_all_drawn_and_can_go_on_streaming(state: Path) -> None:
    writer = job_log(state, "claude-aa11")
    piece = {"type": "stream_event", "event": {"type": "content_block_delta", "index": 0,
                                               "delta": {"type": "text_delta", "text": "still wri"}}}
    start = {"type": "stream_event", "event": {"type": "message_start", "message": {"id": "live"}}}
    block = {"type": "stream_event", "event": {"type": "content_block_start", "index": 0, "content_block": {"type": "text"}}}
    for n in range(30):
        writer.out(tool("Read", f"t{n}", file_path=f"file{n}.py"))
        writer.out(result(f"t{n}", f"out {n}"))
    for line in (start, block, piece):
        writer.out(json.dumps(line))
    app, orch = make()
    async with app.run_test(size=(100, 60)) as pilot:
        await started(pilot, app)
        orch.push(bridge_task())
        await opened(pilot, app)
        await wait_until(pilot, lambda: "still wri" in screen_text(app) and "Read(file29.py)" in screen_text(app))
        assert len(app.sub_view.query("StepRow")) == 30  # one row per step, each with its result
        assert all(step.state == "ok" for step in app.sub_view.query("StepRow"))
        piece["event"]["delta"]["text"] = "ting"
        writer.out(json.dumps(piece))  # the text that was half written when the view opened goes on
        await wait_until(pilot, lambda: "still writing" in screen_text(app))
        assert len(app.sub_view.query("AssistantRow")) == 1


def test_start_up_builds_the_markdown_url_tables_before_any_row_needs_them() -> None:
    from markdown_it import MarkdownIt
    from mdurl import _decode, _encode

    _encode.encode_cache.clear()
    _decode.decode_cache.clear()
    make()  # building the app is enough: no row has been mounted
    built = (set(_encode.encode_cache), set(_decode.decode_cache))
    assert built[0] and built[1]
    assert {len(table) for table in _encode.encode_cache.values()} == {128}
    text = "See file9.py, [docs](https://example.invalid/x y?q=1#f), <https://example.invalid/%7Euser>, www.example.invalid/a%20b"
    MarkdownIt("gfm-like").parse(text)  # what a text row does on a worker thread
    assert (set(_encode.encode_cache), set(_decode.decode_cache)) == built  # it had no table left to build


async def test_a_queued_message_going_out_leaves_an_open_sub_agent_alone(state: Path) -> None:
    writer = job_log(state, "claude-aa11")
    writer.out(said("Sub-agent text.", "m1"))
    second = [TurnStarted("t2"), act("message", text="the second answer", item_id="c2"), TurnEnded("t2")]
    app, orch = make([[TurnStarted("t1")], second])  # the first turn stays open until it is ended below
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"first", "enter")
        await wait_until(pilot, lambda: app.busy)
        await pilot.press(*"later", "enter")
        await wait_until(pilot, lambda: app.queue == ["later"])
        orch.push(bridge_task())
        await opened(pilot, app)
        await wait_until(pilot, lambda: "Sub-agent text." in screen_text(app))
        orch.push(TurnEnded("t1"))  # the queued message goes out by itself now
        await wait_until(pilot, lambda: len(orch.called("send")) == 2 and not app.busy)
        assert app.viewing == "k1"
        await wait_until(pilot, lambda: "Sub-agent text." in screen_text(app))
        assert "the second answer" not in screen_text(app)  # it is in the conversation, behind the view
        await pilot.press("escape")
        await wait_until(pilot, lambda: "the second answer" in screen_text(app))


async def test_esc_goes_back_at_once_while_the_sub_agents_rows_are_still_being_cleared(state: Path) -> None:
    import asyncio

    writer = job_log(state, "claude-aa11")
    writer.out(said("Sub-agent text.", "m1"))
    job_log(state, "claude-bb22", label="searcher").out(said("Searcher text.", "m1"))
    app, orch = make([[TurnStarted("t1"), act("message", text="conversation text", item_id="c1"), TurnEnded("t1")]])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"go", "enter")
        await wait_until(pilot, lambda: "conversation text" in screen_text(app))
        orch.push(bridge_task(), bridge_task("k2", job_id="claude-bb22", name="searcher"))
        await opened(pilot, app)
        await wait_until(pilot, lambda: "Sub-agent text." in screen_text(app))
        release, clearing, clear_rows = asyncio.Event(), asyncio.Event(), app.sub_view.clear_rows

        async def slow_clear(keep=None) -> None:  # a view that holds a great many rows
            clearing.set()
            await release.wait()
            await clear_rows(keep=keep)

        app.sub_view.clear_rows = slow_clear  # type: ignore[method-assign]
        try:
            await asyncio.wait_for(pilot.press("escape"), timeout=5)  # an app that waited for the clear would hang here
            await wait_until(pilot, lambda: clearing.is_set() and "conversation text" in screen_text(app))
            await pilot.press(*"hi")
            await wait_until(pilot, lambda: app.prompt.text == "hi")  # keys are not held up by the clearing
            assert app.viewing is None and app.sub_view.rows() != []
            await pilot.press("ctrl+t")
            await wait_until(pilot, lambda: app.focused is app.tasks["k1"])
            await pilot.press("down")
            await wait_until(pilot, lambda: app.focused is app.tasks["k2"])
            await pilot.press("enter")  # the next sub-agent waits for the old rows to go
            await pilot.pause(0.2)
            assert app.viewing is None
        finally:
            release.set()  # whatever happened, let the app finish, so a failure here is a failure and not a hang
        await wait_until(pilot, lambda: app.viewing == "k2" and "Searcher text." in screen_text(app))
        assert "Sub-agent text." not in screen_text(app)


async def test_a_row_whose_job_id_comes_after_it_started_opens_once_the_id_is_known(state: Path) -> None:
    """The Codex route's order: the row starts when the call starts, and its job id comes with a later update."""
    writer = job_log(state, "claude-aa11")
    writer.out(said("Reading the file.", "m1"))
    app, orch = make()
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        orch.push(bridge_task(job_id=None))
        await on_row(pilot, app)
        await pilot.press("enter")
        await wait_until(pilot, lambda: plain(app.footer_left).startswith("No transcript to open for"))
        assert app.viewing is None
        orch.push(bridge_task(job_id="claude-aa11", state="progress"))
        await wait_until(pilot, lambda: app.tasks["k1"].job_id == "claude-aa11")
        await pilot.press("enter")
        await wait_until(pilot, lambda: app.viewing == "k1")
        await wait_until(pilot, lambda: "Reading the file." in screen_text(app))


async def test_an_open_transcript_follows_its_row_when_the_rows_job_id_changes(state: Path) -> None:
    """The Codex route can correct a job id it found in the logs: the open view then shows the row's job."""
    first = job_log(state, "claude-aa11")
    first.out(said("The other job's words.", "m1"))
    second = job_log(state, "claude-bb22")
    second.out(said("This row's own words.", "m2"))
    app, orch = make()
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        orch.push(bridge_task(job_id="claude-aa11"))
        await opened(pilot, app)
        await wait_until(pilot, lambda: "The other job's words." in screen_text(app))
        orch.push(bridge_task(job_id="claude-bb22", state="progress"))
        await wait_until(pilot, lambda: "This row's own words." in screen_text(app))
        assert app.viewing == "k1" and app.sub_log is not None and app.sub_log.facts.job_id == "claude-bb22"
        assert "The other job's words." not in screen_text(app)
        first.out(said("Later words of the other job.", "m3"))
        second.out(said("Later words of this row's job.", "m4"))
        await wait_until(pilot, lambda: "Later words of this row's job." in screen_text(app))
        assert "Later words of the other job." not in screen_text(app)

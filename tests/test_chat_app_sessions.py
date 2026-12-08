"""The screen's `/clear` and `/resume` on a route that can switch sessions (contract rule 13), and both on a route
that cannot, driven headless against `ScriptedOrchestrator`. No test sleeps for a fixed time."""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest
from test_chat_app import CAPS, SIZE, act, plain, ready, rows, started, wait_until

from agent_bridge.chat.app import (
    MORE_SESSIONS,
    NO_SESSIONS,
    RESUME_ITEM,
    SESSIONS_WINDOW,
    ChatApp,
    ago,
    session_label,
)
from agent_bridge.chat.contract import (
    Busy,
    CallFailed,
    Capabilities,
    Notice,
    PastTurn,
    RateLimit,
    SessionHistory,
    SessionInfo,
    SessionOptions,
    TaskUpdated,
    TurnEnded,
    TurnStarted,
    UsageUpdated,
    UserMessage,
)
from agent_bridge.chat.scripted import NEW, SWITCH_TASKS, SWITCH_TURN, ScriptedOrchestrator
from agent_bridge.chat.transcript import AssistantRow, ErrorRow, NoticeRow, UserRow

SESSIONS = Capabilities(resume=True, sessions=True, context_meter=True, run_command=True, steer=True,
                        background_tasks=True, stop_task=True, interrupt=True)
RUNS = Capabilities(run_command=True, steer=True, resume=True, context_meter=True)  # a route without the flag
NOW = 1_800_000_000.0
LIMIT = RateLimit("five_hour", used_percent=12)
ANSWERED = [TurnStarted("t1"), act("message", text="the answer", item_id="m1"),
            UsageUpdated(context_used=400, context_size=1000, limits=(LIMIT,)), TurnEnded("t1")]
PAST = SessionHistory(turns=(PastTurn((UserMessage("an earlier question"),
                                       act("message", text="an earlier answer", item_id="o1").event)),))
PAGE = [SessionInfo("s1", name="this one", used_at=NOW - 30, made_by="abc"),
        SessionInfo("s2", preview="Fix the parser\nand its tests", used_at=NOW - 300, made_by="vscode")]


@pytest.fixture(autouse=True)
def _state_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    state = tmp_path / "state"
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(state))
    return state


def _make(caps: Capabilities = SESSIONS, turns: list | None = None, **kw: object) -> tuple[ChatApp, ScriptedOrchestrator]:
    orch = ScriptedOrchestrator(ready(caps), turns if turns is not None else [ANSWERED], **kw)  # type: ignore[arg-type]
    app = ChatApp(orch, SessionOptions(cwd="/work"), tick=0.02)
    app.wall_clock = lambda: NOW
    return app, orch


async def _answered(pilot, app: ChatApp) -> None:
    """Sends one message and waits for its answer, so the transcript has rows of the session."""
    await pilot.press(*"hi", "enter")
    await wait_until(pilot, lambda: not app.busy and len(rows(app, AssistantRow)) == 1)


def _notices(app: ChatApp) -> list[str]:
    return [plain(row) for row in rows(app, NoticeRow)]


def _errors(app: ChatApp) -> list[str]:
    return [row.text for row in rows(app, ErrorRow)]


def _noticed(app: ChatApp, text: str) -> bool:
    return any(text in line for line in _notices(app))


def _ids(orch: ScriptedOrchestrator, call: str) -> list[tuple]:
    return [c.args for c in orch.called(call)]


# --- /clear ---------------------------------------------------------------------------------------------------


async def test_clear_starts_a_fresh_session_and_clears_the_rows_tasks_and_context_once_it_is_ready() -> None:
    app, orch = _make()
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await _answered(pilot, app)
        orch.push(TaskUpdated("j1", "finished", kind="bridge", label="scout"))
        await wait_until(pilot, lambda: "j1" in app.tasks and app.context_left is not None)
        await pilot.press(*"/clear", "enter")
        await wait_until(pilot, lambda: app.ready is not None and app.ready.session_id == "new-1")
        await pilot.pause()
        assert not rows(app, UserRow) and not rows(app, AssistantRow)
        assert app.tasks == {} and not list(app.task_list.query("TaskRow"))
        assert (app.context_left, app.context_used, app.context_size) == (None, None, None)
        assert app.limits == {"five_hour": LIMIT}  # the account's rate limits are kept
        assert _ids(orch, "new_session") == [()]
        assert [c.args[0] for c in orch.called("send")] == ["hi"]  # nothing went to the agent as a message


async def test_clear_refused_with_a_turn_running_keeps_every_row() -> None:
    app, orch = _make(turns=[ANSWERED, [TurnStarted("t2"), TurnEnded("t2")]], delay=0.0)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await _answered(pilot, app)
        orch.delay = 30.0  # the next turn runs until the test ends
        await pilot.press(*"again", "enter")
        await wait_until(pilot, lambda: app.busy and len(rows(app, UserRow)) == 2)
        await pilot.press(*"/clear", "enter")
        await wait_until(pilot, lambda: _noticed(app, SWITCH_TURN))
        assert len(rows(app, UserRow)) == 2 and len(rows(app, AssistantRow)) == 1
        assert app.ready is not None and app.ready.session_id == "s1"


async def test_clear_refused_with_a_bridge_job_running_keeps_every_row_and_says_how_many() -> None:
    app, orch = _make()
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await _answered(pilot, app)
        orch.push(TaskUpdated("j1", "started", kind="bridge", label="scout"))
        await wait_until(pilot, lambda: "j1" in app.tasks)
        await pilot.press(*"/clear", "enter")
        await wait_until(pilot, lambda: _noticed(app, SWITCH_TASKS.format(count=1)))
        assert len(rows(app, UserRow)) == 1 and "j1" in app.tasks


async def test_clear_refused_by_the_route_keeps_every_row_and_a_later_message_still_goes() -> None:
    app, orch = _make(turns=[ANSWERED, ANSWERED], switches={NEW: [CallFailed("new_session", "no room for one")]})
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await _answered(pilot, app)
        await pilot.press(*"/clear", "enter")
        await wait_until(pilot, lambda: "no room for one" in _errors(app))
        assert len(rows(app, UserRow)) == 1 and len(rows(app, AssistantRow)) == 1
        await pilot.press(*"more", "enter")
        await wait_until(pilot, lambda: [c.args[0] for c in orch.called("send")] == ["hi", "more"])


async def test_clear_on_a_route_without_the_flag_is_as_before() -> None:
    app, orch = _make(caps=RUNS)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await _answered(pilot, app)
        await pilot.press(*"/clear", "enter")
        await wait_until(pilot, lambda: not rows(app, UserRow) and not rows(app, AssistantRow))
        assert orch.called("new_session") == [] and [c.args[0] for c in orch.called("send")] == ["hi"]


async def test_a_session_ready_with_a_new_id_that_no_switch_asked_for_keeps_the_transcript() -> None:
    app, orch = _make()
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await _answered(pilot, app)
        orch.push(dataclasses.replace(ready(SESSIONS), session_id="other"))
        await wait_until(pilot, lambda: app.ready is not None and app.ready.session_id == "other")
        await pilot.pause()
        assert len(rows(app, UserRow)) == 1 and len(rows(app, AssistantRow)) == 1


async def test_a_message_typed_while_a_switch_is_on_its_way_goes_back_to_the_prompt() -> None:
    app, orch = _make(switches={NEW: [Notice("starting")]})  # the switch never settles
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"/clear", "enter")
        await wait_until(pilot, lambda: "starting" in [r.text for r in app.transcript.query("DimRow")])
        await pilot.press(*"draft")
        app.run_worker(app.submit("hello"))
        await wait_until(pilot, lambda: app.prompt.text == "hello\ndraft")
        assert orch.called("send") == []


# --- /resume --------------------------------------------------------------------------------------------------


async def test_resume_lists_the_sessions_with_the_current_one_marked_and_esc_changes_nothing() -> None:
    app, orch = _make(sessions=[PAGE])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"/resume", "enter")
        await wait_until(pilot, lambda: app.choice.is_open and app.choice.purpose == "sessions")
        shown = plain(app.choice.body)
        assert "this one ✔" in shown and "Fix the parser and its tests" in shown
        assert "30 seconds" not in shown and "just now · abc" in shown and "5 minutes ago · vscode" in shown
        assert "More sessions" not in shown
        await pilot.press("escape")
        await wait_until(pilot, lambda: not app.choice.is_open)
        assert orch.called("open_session") == [] and app.ready is not None and app.ready.session_id == "s1"


class _ListBusy(ScriptedOrchestrator):
    """A route that refuses the list while work of the session runs, as the Codex route does."""

    async def list_sessions(self, cursor: str | None = None) -> None:
        raise Busy(SWITCH_TASKS.format(count=2))


async def test_resume_refused_by_the_route_shows_its_line_and_opens_no_picker() -> None:
    orch = _ListBusy(ready(SESSIONS), [ANSWERED], sessions=[PAGE])
    app = ChatApp(orch, SessionOptions(cwd="/work"), tick=0.02)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await _answered(pilot, app)
        await pilot.press(*"/resume", "enter")
        await wait_until(pilot, lambda: _noticed(app, SWITCH_TASKS.format(count=2)))
        assert not app.choice.is_open and _errors(app) == []
        assert len(rows(app, UserRow)) == 1 and app.ready is not None and app.ready.session_id == "s1"
        await pilot.press(*"again", "enter")  # the prompt is back and a message still goes
        await wait_until(pilot, lambda: len(rows(app, UserRow)) == 2)


async def test_resume_with_no_saved_session_says_so() -> None:
    app, orch = _make(sessions=[])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"/resume", "enter")
        await wait_until(pilot, lambda: _noticed(app, NO_SESSIONS))
        assert not app.choice.is_open


async def test_a_long_list_keeps_the_selected_row_in_view_and_more_adds_the_next_page() -> None:
    many = [SessionInfo(f"s{n}", name=f"session number {n}", used_at=NOW - n * 3600) for n in range(1, 11)]
    app, orch = _make(sessions=[many, [SessionInfo("old", name="the oldest one")]])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"/resume", "enter")
        await wait_until(pilot, lambda: app.choice.is_open)
        assert len(app.choice.shown_rows()) == SESSIONS_WINDOW
        assert "session number 10" not in plain(app.choice.body)
        for _ in range(10):
            await pilot.press("down")
        assert app.choice.items[app.choice.selected].id == MORE_SESSIONS
        assert app.choice.selected in app.choice.shown_rows() and "More sessions" in plain(app.choice.body)
        await pilot.press("enter")
        await wait_until(pilot, lambda: app.choice.is_open and len(app.choice.items) == 11)
        assert _ids(orch, "list_sessions") == [(None,), ("1",)]
        assert app.choice.items[app.choice.selected].id == "old"  # the first row of the new page
        assert "the oldest one" in plain(app.choice.body)


async def test_choosing_a_session_clears_the_screen_and_draws_its_history() -> None:
    opened = dataclasses.replace(ready(SESSIONS), session_id="s2", name="parser work")
    app, orch = _make(sessions=[PAGE], switches={"s2": [opened, PAST]})
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await _answered(pilot, app)
        await pilot.press(*"/resume", "enter")
        await wait_until(pilot, lambda: app.choice.is_open)
        await pilot.press("2")
        await wait_until(pilot, lambda: any(r.text == "an earlier question" for r in rows(app, UserRow)))
        assert _ids(orch, "open_session") == [("s2",)]
        assert [r.text for r in rows(app, UserRow)] == ["an earlier question"]  # the old session's rows are gone
        await pilot.press(*"/status", "enter")
        await wait_until(pilot, lambda: any("parser work" in n for n in _notices(app)))
        assert "s2" in _notices(app)[-1]


async def test_a_refused_open_keeps_the_screen() -> None:
    app, orch = _make(sessions=[PAGE])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await _answered(pilot, app)
        await pilot.press(*"/resume nope", "enter")
        await wait_until(pilot, lambda: any("nope" in e for e in _errors(app)))
        assert len(rows(app, UserRow)) == 1 and len(rows(app, AssistantRow)) == 1
        assert app.ready is not None and app.ready.session_id == "s1"


async def test_resume_with_an_id_opens_that_session() -> None:
    app, orch = _make(sessions=[PAGE])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"/resume s2", "enter")
        await wait_until(pilot, lambda: app.ready is not None and app.ready.session_id == "s2")
        assert _ids(orch, "open_session") == [("s2",)] and orch.called("list_sessions") == []


async def test_resume_on_a_route_without_the_flag_is_as_before() -> None:
    app, orch = _make(caps=RUNS)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"/resume", "enter")
        await wait_until(pilot, lambda: [c.args[0] for c in orch.called("send")] == ["/resume"])
        assert orch.called("list_sessions") == []


# --- what names the session -----------------------------------------------------------------------------------


async def test_the_exit_line_names_the_session_the_window_ends_in() -> None:
    opened = dataclasses.replace(ready(SESSIONS), session_id="s2")
    app, orch = _make(turns=[ANSWERED, ANSWERED], sessions=[PAGE], switches={"s2": [opened, PAST]})
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"/resume s2", "enter")
        await wait_until(pilot, lambda: app.ready is not None and app.ready.session_id == "s2")
        assert app.session_to_reopen() == "s2"  # an opened session can be opened again
        await pilot.press(*"/clear", "enter")
        await wait_until(pilot, lambda: app.ready is not None and app.ready.session_id == "new-1")
        assert app.session_to_reopen() is None  # a fresh session with no turn is not saved
        await _answered(pilot, app)
        assert app.session_to_reopen() == "new-1"


def test_help_and_the_menu_show_resume_only_where_it_works() -> None:
    capable, _ = _make()
    capable.capabilities = SESSIONS
    other, _ = _make(caps=CAPS)
    other.capabilities = CAPS
    assert "resume" in [item.name for item in capable.menu_items("")]
    assert "resume" not in [item.name for item in other.menu_items("")]
    assert "/resume" in capable._help_text() and "/resume" not in other._help_text()
    assert RESUME_ITEM.name == "resume"


def test_a_session_s_row_is_its_name_or_the_start_of_its_first_message_and_how_long_ago() -> None:
    assert session_label(SessionInfo("x", name="named")) == "named"
    assert session_label(SessionInfo("x", preview="one\n two   three")) == "one two three"
    assert session_label(SessionInfo("x", preview="word " * 40)).endswith("…")
    assert (ago(NOW - 5, NOW), ago(NOW - 60, NOW), ago(NOW - 7200, NOW), ago(NOW - 86400 * 3, NOW)) == (
        "just now", "1 minute ago", "2 hours ago", "3 days ago")
    assert ago(None, NOW) == "time not reported"

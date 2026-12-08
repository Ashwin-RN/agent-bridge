"""The chat screen showing a reopened session's earlier conversation and a line about the session, driven
headless against `ScriptedOrchestrator`, which plays them right after `SessionReady` (contract rule 11).

No test sleeps for a fixed time: each waits on a condition.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from test_chat_app import CAPS, SIZE, act, ready, rows, screen_text, started, wait_until

from agent_bridge.chat.app import HISTORY_END, OLDER_TURNS, PAST_INTERRUPTED, ChatApp
from agent_bridge.chat.codex_history import PLAN_APPROVED
from agent_bridge.chat.contract import (
    PastTurn,
    SessionHistory,
    SessionOptions,
    TurnEnded,
    TurnStarted,
    UserMessage,
)
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.chat.transcript import (
    AssistantRow,
    DimRow,
    ErrorRow,
    NoticeRow,
    StepRow,
    WelcomeBox,
)
from agent_bridge.stream_events import StreamEvent


@pytest.fixture(autouse=True)
def _state_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    state = tmp_path / "state"
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(state))
    return state


def ev(kind: str, **fields: object) -> StreamEvent:
    return StreamEvent(kind, **fields)  # type: ignore[arg-type]


HISTORY = SessionHistory(older=True, turns=(
    PastTurn((
        UserMessage("make the file"),
        ev("message", text="I'll make it.", item_id="m1"),
        ev("command_result", text="echo y > x.txt", output="", exit_code=0, status="completed", item_id="c1"),
        UserMessage("in the other folder"),
        ev("message", text="Done there.", item_id="m2"),
    )),
    PastTurn((UserMessage("a long list"), ev("command", text="sleep 99", item_id="c2")), "interrupted"),
    PastTurn((
        UserMessage("ask the bridge"),
        ev("tool_result", tool="agent-bridge.run", input={"prompt": "hi"}, output='{"job_id": "codex-1"}',
           status="completed", item_id="b1"),
    ), "failed", "the model went away"),
))


def make(history: SessionHistory | None = None, notices: tuple[str, ...] = (),
         turns: list[list[object]] | None = None) -> tuple[ChatApp, ScriptedOrchestrator]:
    orch = ScriptedOrchestrator(ready(CAPS), turns or [], history=history, notices=notices)
    app = ChatApp(orch, SessionOptions(cwd="/work", resume="s1"), tick=0.02)
    return app, orch


def _drawn(app: ChatApp) -> list[tuple[str, str]]:
    """Every row of the conversation below the welcome box, in order, as (kind, text)."""
    out = []
    for row in app.transcript.rows():
        if isinstance(row, WelcomeBox):
            continue
        text = getattr(row, "text", None)
        if isinstance(row, StepRow):
            text = f"{row.tool_name} {row.state}"
        elif isinstance(row, NoticeRow):
            text = str(row.render()).strip().lstrip("⎿").strip()
        out.append((type(row).__name__, text))
    return out


def _end_drawn(app: ChatApp) -> bool:
    return any(isinstance(row, DimRow) and row.text == HISTORY_END for row in app.transcript.rows())


async def test_the_history_is_drawn_as_rows_in_order_between_the_older_line_and_the_separating_line() -> None:
    app, orch = make(HISTORY)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await wait_until(pilot, lambda: _end_drawn(app))
        drawn = _drawn(app)
        assert [kind for kind, _ in drawn] == [
            "DimRow", "UserRow", "AssistantRow", "StepRow", "UserRow", "AssistantRow",
            "UserRow", "StepRow", "NoticeRow",
            "UserRow", "StepRow", "ErrorRow",
            "DimRow",
        ]
        assert drawn[0] == ("DimRow", OLDER_TURNS) and drawn[-1] == ("DimRow", HISTORY_END)
        assert [text for kind, text in drawn if kind == "UserRow"] == [
            "make the file", "in the other folder", "a long list", "ask the bridge"]
        assert [text for kind, text in drawn if kind == "AssistantRow"] == ["I'll make it.", "Done there."]
        steps = rows(app, StepRow)
        assert [s.state for s in steps] == ["ok", "closed", "ok"]  # a step its turn left open is closed
        assert steps[1].summary == "Interrupted"
        assert drawn[8][1].endswith(PAST_INTERRUPTED)
        assert rows(app, ErrorRow)[0].text == "the model went away"
        assert app.tasks == {} and app.approvals == []  # an old bridge run is a row, not a task


async def test_the_history_leaves_the_screen_idle_with_the_prompt_usable_and_the_view_at_the_bottom() -> None:
    long = SessionHistory(tuple(
        PastTurn((UserMessage(f"question {n}"), ev("message", text=f"answer {n}\n\nmore of {n}", item_id=f"m{n}")))
        for n in range(20)))
    app, orch = make(long, turns=[[TurnStarted("t1"), act("message", text="new reply", item_id="n1"),
                                   TurnEnded("t1")]])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await wait_until(pilot, lambda: _end_drawn(app))
        scroller = app.transcript
        await wait_until(pilot, lambda: scroller.max_scroll_y > 0 and scroller.scroll_y >= scroller.max_scroll_y - 1)
        assert not app.busy and not app.working.has_class("on") and app.turn_id is None
        assert not any(isinstance(row, DimRow) and row.text == OLDER_TURNS for row in app.transcript.rows())
        await wait_until(pilot, lambda: HISTORY_END in screen_text(app))
        await pilot.press(*"go on", "enter")
        await wait_until(pilot, lambda: not app.busy and "new reply" in [r.text for r in rows(app, AssistantRow)])
        assert [c.args[0] for c in orch.called("send")] == ["go on"]
        assert _drawn(app)[-2:] == [("UserRow", "go on"), ("AssistantRow", "new reply")]


async def test_a_live_text_with_an_id_an_old_message_had_gets_a_row_of_its_own() -> None:
    """Codex numbers its message ids per process: a new reply may carry the id of one in the history."""
    old = SessionHistory((PastTurn((UserMessage("before"), ev("message", text="old answer", item_id="msg_0001"))),))
    app, orch = make(old, turns=[[TurnStarted("t1"), act("message_delta", text="new ", item_id="msg_0001"),
                                  act("message", text="new answer", item_id="msg_0001"), TurnEnded("t1")]])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await wait_until(pilot, lambda: _end_drawn(app))
        await pilot.press(*"again", "enter")
        await wait_until(pilot, lambda: not app.busy and len(rows(app, AssistantRow)) == 2)
        assert [r.text for r in rows(app, AssistantRow)] == ["old answer", "new answer"]


async def test_two_past_turns_whose_messages_share_an_id_each_get_their_row() -> None:
    """Turns made by different Codex processes may carry the same message id."""
    old = SessionHistory((
        PastTurn((UserMessage("first"), ev("message", text="one", item_id="msg_0001"))),
        PastTurn((UserMessage("second"), ev("message", text="two", item_id="msg_0001"))),
    ))
    app, orch = make(old)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await wait_until(pilot, lambda: _end_drawn(app))
        assert [(kind, text) for kind, text in _drawn(app)][:-1] == [
            ("UserRow", "first"), ("AssistantRow", "one"), ("UserRow", "second"), ("AssistantRow", "two")]


async def test_an_approved_plan_in_the_history_is_one_line_and_opens_nothing() -> None:
    """The entry the Codex route gives for the turn that carried out an approved plan."""
    old = SessionHistory((
        PastTurn((UserMessage("plan it"), ev("message", text="1. do it", item_id="p1"))),  # a plan item, as shaped live
        PastTurn((ev("notice", text=PLAN_APPROVED, item_id="u2", raw_type="history:plan_approved"),
                  ev("message", text="Done.", item_id="m2"))),
    ))
    app, orch = make(old)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await wait_until(pilot, lambda: _end_drawn(app))
        drawn = _drawn(app)
        assert ("UserRow", PLAN_APPROVED) not in drawn
        assert [text for kind, text in drawn if kind == "NoticeRow"] == [PLAN_APPROVED]
        assert drawn[-2] == ("AssistantRow", "Done.")
        assert app.approvals == [] and not app.approval.is_open and not app.busy


async def test_a_notice_is_one_dim_row_and_changes_nothing_else() -> None:
    line = "This session was last used in C:\\elsewhere. It works in /work now."
    app, orch = make(notices=(line,))
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await wait_until(pilot, lambda: bool(rows(app, DimRow)))
        assert _drawn(app) == [("DimRow", line)]
        assert not app.busy and not rows(app, ErrorRow)
        await wait_until(pilot, lambda: line in screen_text(app))

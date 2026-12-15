"""The chat screen, driven headless with Textual's `run_test` against `ScriptedOrchestrator`.

One test per behaviour of the first version; each asserts what the screen shows and what the
screen called on the orchestrator. No test sleeps for a fixed time: `wait_until` polls a condition
to a deadline, so a busy machine only makes a test slower, not red.
"""

from __future__ import annotations

import io
import json
import time
from collections.abc import Callable
from pathlib import Path

import pytest
from rich.console import Console
from textual import events
from textual.selection import Selection

from agent_bridge import __version__
from agent_bridge.chat import theme
from agent_bridge.chat.app import ChatApp
from agent_bridge.chat.contract import (
    Activity,
    ApprovalClosed,
    ApprovalOption,
    ApprovalRequested,
    Capabilities,
    Choice,
    ModelChoice,
    SessionEnded,
    SessionOptions,
    SessionReady,
    SlashCommand,
    StateChanged,
    TaskUpdated,
    TurnEnded,
    TurnStarted,
    UsageUpdated,
)
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.chat.transcript import AssistantRow, ErrorRow, MarkerRow, NoticeRow, StepRow, ThinkingRow, UserRow
from agent_bridge.stream_events import StreamEvent

SIZE = (100, 30)

CAPS = Capabilities(
    models=(
        ModelChoice("large", "Large", efforts=("low", "medium", "high")),
        ModelChoice("medium", "Medium", efforts=("low", "high")),
        ModelChoice("small", "Small"),
    ),
    efforts=("low", "medium", "high"),
    modes=(
        Choice("default", "Default"),
        Choice("accept_edits", "Accept edits"),
        Choice("plan", "Plan"),
        Choice("bypass", "Bypass permissions"),
    ),
    plan_mode_id="plan",
    switch_model=True,
    switch_effort=True,
    switch_mode=True,
    context_meter=True,
    slash_passthrough=True,
    background_tasks=True,
)


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture(autouse=True)
def _state_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    state = tmp_path / "state"
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(state))
    return state


def ready(caps: Capabilities = CAPS, commands: tuple[SlashCommand, ...] = (), **kw: object) -> SessionReady:
    fields: dict[str, object] = dict(session_id="s1", model="large", effort="high", mode="default", cwd="/work",
                                     capabilities=caps, slash_commands=commands, orchestrator="scripted")
    fields.update(kw)
    return SessionReady(**fields)  # type: ignore[arg-type]


def act(kind: str, **fields: object) -> Activity:
    return Activity(StreamEvent(kind, **fields))  # type: ignore[arg-type]


def make(turns: list[list[object]] | None = None, *, caps: Capabilities = CAPS, commands: tuple[SlashCommand, ...] = (),
         clock: Callable[[], float] = time.monotonic, delay: float = 0.0, **kw: object) -> tuple[ChatApp, ScriptedOrchestrator]:
    orch = ScriptedOrchestrator(ready(caps, commands, **kw), turns or [], delay=delay)
    app = ChatApp(orch, SessionOptions(cwd="/work"), clock=clock, tick=0.02)
    return app, orch


async def wait_until(pilot, condition: Callable[[], bool], timeout: float = 15.0) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "condition not reached before the deadline"
        await pilot.pause(0.01)


def plain(widget) -> str:
    rendered = widget.render()
    return getattr(rendered, "plain", str(rendered))


def screen_text(app: ChatApp) -> str:
    width, height = app.size
    console = Console(width=width, height=height, file=io.StringIO(), force_terminal=True, record=True,
                      color_system="truecolor", legacy_windows=False)
    console.print(app.screen._compositor.render_update(full=True))
    return console.export_text()


async def started(pilot, app: ChatApp) -> None:
    await wait_until(pilot, lambda: app.ready is not None)


def rows(app: ChatApp, kind: type) -> list:
    return [row for row in app.transcript.query(kind.__name__)]


# --- 1. transcript -------------------------------------------------------------------------------


async def test_1_transcript_one_widget_per_message_follows_and_scrolls() -> None:
    turn = [TurnStarted("t1")]
    for n in range(40):
        turn.append(act("message", text=f"message {n}\n\nsecond paragraph of {n}", item_id=f"m{n}"))
    turn += [act("message_delta", text="stream", item_id="live"), act("message_delta", text="ing **reply**", item_id="live")]
    app, orch = make([turn + [TurnEnded("t1")]])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"hello", "enter")
        await wait_until(pilot, lambda: not app.busy and len(rows(app, AssistantRow)) == 41)
        assert [c.args[0] for c in orch.called("send")] == ["hello"]
        assistant = rows(app, AssistantRow)
        assert len({id(row) for row in assistant}) == 41  # one widget per message
        assert assistant[0].markdown.source.startswith("message 0")
        assert assistant[-1].markdown.source == "streaming **reply**"  # deltas built only this row
        scroller = app.transcript
        await wait_until(pilot, lambda: scroller.max_scroll_y > 0 and scroller.scroll_y >= scroller.max_scroll_y - 1)
        assert "streaming" in screen_text(app)  # following the newest text

        await pilot.press("pageup")
        await wait_until(pilot, lambda: scroller.scroll_y < scroller.max_scroll_y - 5)
        held = scroller.scroll_y
        orch.push(TurnStarted("t2"), *[act("message", text=f"later {n}", item_id=f"l{n}") for n in range(10)], TurnEnded("t2"))
        await wait_until(pilot, lambda: len(rows(app, AssistantRow)) == 51 and not app.busy)
        await pilot.pause()
        assert scroller.scroll_y == held  # stays put while scrolled up

        await pilot.press("pageup")
        await wait_until(pilot, lambda: scroller.scroll_y < held)
        up = scroller.scroll_y
        await pilot.press("pagedown")
        await wait_until(pilot, lambda: scroller.scroll_y > up)
        before = scroller.scroll_y
        scroller.post_message(events.MouseScrollUp(scroller, 5, 5, 0, 0, 0, False, False, False))
        await wait_until(pilot, lambda: scroller.scroll_y < before)  # mouse wheel

        await pilot.press("ctrl+end")
        await wait_until(pilot, lambda: scroller.scroll_y >= scroller.max_scroll_y - 1)
        orch.push(TurnStarted("t3"), *[act("message", text=f"newest {n}", item_id=f"n{n}") for n in range(10)], TurnEnded("t3"))
        await wait_until(pilot, lambda: len(rows(app, AssistantRow)) == 61 and not app.busy)
        await wait_until(pilot, lambda: scroller.scroll_y >= scroller.max_scroll_y - 1)  # follows again
        assert "newest 9" in screen_text(app)


# --- 2. tool rows --------------------------------------------------------------------------------

LONG = "\n".join(f"line {n}" for n in range(1, 61))
DIFF = "--- a/a.py\n+++ b/a.py\n@@ -10,3 +10,3 @@\n keep\n-old line\n+new line\n tail\n"


async def test_2_tool_rows_compact_expand_diff_thinking_nested_and_closed() -> None:
    turn = [
        TurnStarted("t1"),
        act("thinking", text="first I think\nthen I think more", item_id="th"),
        act("tool_call", tool="Read", input={"file_path": "/work/src/a.py"}, item_id="c1"),
        act("tool_result", tool="Read", output=LONG, item_id="c1", status="ok"),
        act("command", tool="Bash", text="false", item_id="c2"),
        act("command_result", tool="Bash", output="it broke", item_id="c2", status="error", exit_code=1),
        act("tool_call", tool="Edit", input={"file_path": "/work/a.py"}, item_id="c3"),
        act("file_edit", tool="Edit", path="/work/a.py", text=DIFF, item_id="c3", status="ok"),
        act("tool_call", tool="Task", input={"description": "look around"}, item_id="c4"),
        act("tool_call", tool="Glob", input={"pattern": "*.py"}, item_id="c5", parent_id="c4"),
        act("tool_call", tool="Fetch", input={"url": "https://example.invalid"}, item_id="c6"),
        TurnEnded("t1"),
    ]
    app, orch = make([turn])
    async with app.run_test(size=(100, 60)) as pilot:
        await started(pilot, app)
        await pilot.press("x", "enter")
        await wait_until(pilot, lambda: not app.busy and len(rows(app, StepRow)) == 6)
        assert orch.called("send")[0].args[0] == "x"
        steps = {row.item_id: row for row in rows(app, StepRow)}
        read = steps["c1"]
        assert plain(read.head) == "● Read(src/a.py)"
        assert plain(read.result) == "  ⎿  line 1 … +59 lines (ctrl+o to expand)"
        assert read.state == "ok"
        assert steps["c2"].state == "error" and "it broke" in plain(steps["c2"].result)
        edit = steps["c3"]
        assert plain(edit.head) == "● Update(a.py)"
        assert plain(edit.result) == "  ⎿  Updated a.py with 1 addition and 1 removal"
        shown = screen_text(app)
        assert "10   keep" in shown and "11 - old line" in shown and "11 + new line" in shown
        thinking = rows(app, ThinkingRow)[0]
        assert plain(thinking) == "✻ Thinking…"  # one collapsed line
        task, glob = steps["c4"], steps["c5"]
        assert glob.parent is task.kids and glob.has_class("nested")  # indented under its parent
        assert "  ● Glob(*.py)" in shown
        for open_step in (task, glob, steps["c6"]):  # no result by the end of the turn: closed
            assert open_step.state == "closed"
            assert "Running" not in plain(open_step.result)
            assert "No result" in plain(open_step.result)

        await pilot.press("ctrl+o")
        await wait_until(pilot, lambda: "line 60" in plain(read.result))
        assert "then I think more" in plain(thinking)
        await pilot.press("ctrl+o")
        await wait_until(pilot, lambda: "line 60" not in plain(read.result))
        assert plain(thinking) == "✻ Thinking…"


# --- 3. working line -----------------------------------------------------------------------------


async def test_3_working_line_glyph_seconds_and_hint(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(theme, "DEFAULT_SCENE", theme.OFF)  # abc's own mark, glyphs and colours: no scene
    clock = FakeClock()
    app, orch = make(clock=clock)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        assert orch.called("start")[0].args[0].cwd == "/work"
        assert not app.working.has_class("on")
        orch.push(TurnStarted("t1"))
        await wait_until(pilot, lambda: app.working.has_class("on"))
        assert "Working… (0s · esc to interrupt)" in plain(app.working)
        glyphs = set()
        await wait_until(pilot, lambda: glyphs.add(plain(app.working)[0]) or len(glyphs) >= 3)
        assert glyphs <= set("·✢✳✶✻✽")
        clock.now += 12
        await wait_until(pilot, lambda: "(12s · esc to interrupt)" in plain(app.working))
        assert "Working… (12s · esc to interrupt)" in screen_text(app)
        orch.push(TurnEnded("t1"))
        await wait_until(pilot, lambda: not app.working.has_class("on"))
        assert "Working…" not in screen_text(app)


# --- 4. prompt -----------------------------------------------------------------------------------


async def test_4_prompt_multiline_paste_growth_and_history(_state_dir: Path) -> None:
    app, orch = make([[TurnStarted("t1"), TurnEnded("t1")], [TurnStarted("t2"), TurnEnded("t2")]])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        prompt = app.prompt
        await pilot.press("a", "shift+enter", "b", "ctrl+j", "c", "backslash", "enter", "d")
        assert prompt.text == "a\nb\nc\nd"
        await wait_until(pilot, lambda: prompt.size.height == 4)  # grows with its lines
        await pilot.press("enter")
        await wait_until(pilot, lambda: len(orch.called("send")) == 1 and not app.busy)
        assert orch.called("send")[0].args[0] == "a\nb\nc\nd"
        assert prompt.text == ""

        app.post_message(events.Paste("pasted one\npasted two\npasted three"))
        await wait_until(pilot, lambda: prompt.text == "pasted one\npasted two\npasted three")
        await pilot.pause()
        assert len(orch.called("send")) == 1  # a paste is not a submit

        prompt.set_text("\n".join(f"row {n}" for n in range(15)))
        await wait_until(pilot, lambda: prompt.size.height == 10)  # grows to 10 lines, no more
        prompt.set_text("")

        await pilot.press(*"second", "enter")
        await wait_until(pilot, lambda: len(orch.called("send")) == 2 and not app.busy)
        await pilot.press(*"draft")
        await pilot.press("up")
        assert prompt.text == "second"
        await pilot.press("up")
        assert prompt.text == "a\nb\nc\nd"
        await pilot.press("down")  # cursor is on the first line of a four-line entry: moves within it
        await pilot.press("down", "down", "down")
        assert prompt.text == "second"
        await pilot.press("down")
        assert prompt.text == "draft"

    history = _state_dir / "chat" / "history.jsonl"
    assert [json.loads(line)["text"] for line in history.read_text(encoding="utf-8").splitlines()] == ["a\nb\nc\nd", "second"]
    again, _ = make()
    async with again.run_test(size=SIZE) as pilot:
        await pilot.press("up")
        assert again.prompt.text == "second"  # kept across sessions


# --- 5. follow-up while busy ---------------------------------------------------------------------

ASK = ApprovalRequested("r1", "command", "Bash command", (ApprovalOption("yes", "Yes", "allow_once"),
                                                         ApprovalOption("no", "No", "deny")), detail="ls")


async def test_5_follow_up_while_busy_is_queued_then_sent() -> None:
    app, orch = make([[TurnStarted("t1"), ASK, TurnEnded("t1")], [TurnStarted("t2"), TurnEnded("t2")]])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"first", "enter")
        await wait_until(pilot, lambda: app.approval.is_open)
        app.approval.close()  # put the prompt back to type while the turn waits
        app._restore_prompt()
        await pilot.press(*"second", "enter")
        await wait_until(pilot, lambda: app.queue == ["second"])
        assert [c.args[0] for c in orch.called("send")] == ["first"]
        assert "> second" in plain(app.queued)
        assert "> second" in screen_text(app)
        await orch.answer("r1", "yes")
        await wait_until(pilot, lambda: len(orch.called("send")) == 2)
        assert orch.called("send")[1].args[0] == "second"
        await wait_until(pilot, lambda: not app.queued.has_class("on"))
        assert [row.text for row in rows(app, UserRow)] == ["first", "second"]


# --- 6. Esc --------------------------------------------------------------------------------------


async def test_6_escape_closes_menu_first_then_interrupts() -> None:
    app, orch = make([[TurnStarted("t1"), act("message", text="slow", item_id="m1"), TurnEnded("t1")]], delay=30)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"go", "enter")
        await wait_until(pilot, lambda: app.busy and len(orch.called("send")) == 1)
        await pilot.press("slash")
        await wait_until(pilot, lambda: app.menu.is_open)
        await pilot.press("escape")
        await wait_until(pilot, lambda: not app.menu.is_open)
        await pilot.pause()
        assert orch.called("interrupt") == []  # the first Esc only closed the menu
        assert app.busy
        await pilot.press("escape")
        await wait_until(pilot, lambda: len(orch.called("interrupt")) == 1)
        await wait_until(pilot, lambda: not app.busy)
        assert any("Interrupted" in plain(row) for row in rows(app, NoticeRow))
        assert not app.working.has_class("on")


# --- 7. modes ------------------------------------------------------------------------------------


async def test_7_shift_tab_and_alt_m_cycle_modes() -> None:
    app, orch = make()
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        box = app.query_one("#prompt-box")
        assert plain(app.footer_left) == f"{theme.PLAN_ICON} manual mode on · ? for shortcuts"
        await pilot.press("shift+tab")
        await wait_until(pilot, lambda: app.mode == "accept_edits")
        assert plain(app.footer_left) == "⏵⏵ accept edits on (shift+tab to cycle)"
        assert box.has_class("mode-accept")
        await pilot.press("alt+m")
        await wait_until(pilot, lambda: app.mode == "plan")
        assert plain(app.footer_left) == f"{theme.PLAN_ICON} plan mode on (shift+tab to cycle)"
        assert box.has_class("mode-plan") and not box.has_class("mode-accept")
        assert "plan mode on" in screen_text(app)
        await pilot.press("shift+tab")
        await wait_until(pilot, lambda: app.mode == "bypass")
        assert plain(app.footer_left) == "⏵⏵ bypass permissions on (shift+tab to cycle)"
        assert box.has_class("mode-bypass")
        await pilot.press("alt+m")
        await wait_until(pilot, lambda: app.mode == "default")
        assert plain(app.footer_left) == f"{theme.PLAN_ICON} manual mode on · ? for shortcuts"
        assert [c.args[0] for c in orch.called("set_mode")] == ["accept_edits", "plan", "bypass", "default"]


# --- 8. approvals --------------------------------------------------------------------------------

OPTIONS = (
    ApprovalOption("yes", "Yes", "allow_once"),
    ApprovalOption("always", "Yes, and don't ask again", "allow_always"),
    ApprovalOption("no", "No", "deny"),
)


def request(rid: str, **kw: object) -> ApprovalRequested:
    fields: dict[str, object] = dict(kind="command", title="Bash command", options=OPTIONS, detail="rm -rf build",
                                     input={"command": "rm -rf build"})
    fields.update(kw)
    return ApprovalRequested(rid, **fields)  # type: ignore[arg-type]


async def test_8a_approval_dialog_numbers_arrows_and_esc() -> None:
    turns = [[TurnStarted(f"t{n}"), request(f"r{n}"), TurnEnded(f"t{n}")] for n in range(3)]
    app, orch = make(turns)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"go", "enter")
        await wait_until(pilot, lambda: app.approval.is_open)
        await wait_until(pilot, lambda: "Esc to cancel" in screen_text(app))
        shown = screen_text(app)
        for text in ("Bash command", "rm -rf build", "Do you want to proceed?", "❯ 1. Yes", "2. Yes, and don't ask again",
                     "3. No", "Esc to cancel"):
            assert text in shown
        assert not app.prompt.display  # the dialog takes the prompt's place
        await pilot.press("2")
        await wait_until(pilot, lambda: len(orch.called("answer")) == 1)
        assert orch.called("answer")[0].args == ("r0", "always")
        await wait_until(pilot, lambda: not app.approval.is_open and not app.busy)
        assert app.prompt.display

        await pilot.press(*"again", "enter")
        await wait_until(pilot, lambda: app.approval.is_open)
        await pilot.press("down", "down", "up")
        assert "❯ 2. Yes, and don't ask again" in screen_text(app)
        await pilot.press("enter")
        await wait_until(pilot, lambda: len(orch.called("answer")) == 2)
        assert orch.called("answer")[1].args == ("r1", "always")
        await wait_until(pilot, lambda: not app.busy)

        await pilot.press(*"third", "enter")
        await wait_until(pilot, lambda: app.approval.is_open)
        await pilot.press("escape")
        await wait_until(pilot, lambda: len(orch.called("answer")) == 3)
        assert orch.called("answer")[2].args == ("r2", "no")  # Esc picks the deny option
        assert orch.called("interrupt") == []


async def test_8b_approval_refusal_message_and_edited_input() -> None:
    turns = [
        [TurnStarted("t1"), request("r1", can_add_message=True), TurnEnded("t1")],
        [TurnStarted("t2"), request("r2", can_edit_input=True), TurnEnded("t2")],
    ]
    app, orch = make(turns)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"go", "enter")
        await wait_until(pilot, lambda: app.approval.is_open)
        await wait_until(pilot, lambda: "m to refuse with a message" in screen_text(app))
        assert "m to refuse with a message" in screen_text(app)
        await pilot.press("m", *"use make clean", "enter")
        await wait_until(pilot, lambda: len(orch.called("answer")) == 1)
        call = orch.called("answer")[0]
        assert call.args == ("r1", "no") and call.kwargs["message"] == "use make clean"
        await wait_until(pilot, lambda: not app.busy)

        await pilot.press(*"go", "enter")
        await wait_until(pilot, lambda: app.approval.is_open)
        await wait_until(pilot, lambda: "e to edit before allowing" in screen_text(app))
        assert "e to edit before allowing" in screen_text(app)
        await pilot.press("e")
        await wait_until(pilot, lambda: app.approval.editor.display and app.approval.editor.text == "rm -rf build")
        app.approval.editor.load_text("rm -rf build/tmp")
        await pilot.press("enter")
        await wait_until(pilot, lambda: app.approval.stage == "options")
        await pilot.press("1")
        await wait_until(pilot, lambda: len(orch.called("answer")) == 2)
        call = orch.called("answer")[1]
        assert call.args == ("r2", "yes") and call.kwargs["edited_input"] == {"command": "rm -rf build/tmp"}


async def test_8c_plan_approval_markdown_and_closed_by_the_agent() -> None:
    plan = "# The plan\n\n1. Read\n2. **Write**\n"
    turns = [[TurnStarted("t1"), request("p1", kind="plan", title="Ready to code?", detail=plan, input={"plan": plan}),
              TurnEnded("t1")]]
    app, orch = make(turns)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"plan it", "enter")
        await wait_until(pilot, lambda: app.approval.is_open)
        assert app.approval.detail_md.display and app.approval.detail_md.source == plan
        await wait_until(pilot, lambda: "The plan" in screen_text(app))
        shown = screen_text(app)
        assert "Ready to code?" in shown and "The plan" in shown and "# The plan" not in shown  # drawn as Markdown
        orch.push(ApprovalClosed("p1", "cancelled"))  # closed elsewhere: the dialog goes away
        await wait_until(pilot, lambda: not app.approval.is_open)
        assert app.prompt.display
        assert orch.called("answer") == []


# --- 9. slash menu -------------------------------------------------------------------------------

COMMANDS = (SlashCommand("review", "Review the change"), SlashCommand("compact", "Free context"))


async def test_9_slash_menu_filters_runs_and_passes_through() -> None:
    app, orch = make([[TurnStarted("t1"), TurnEnded("t1")], [TurnStarted("t2"), TurnEnded("t2")]], commands=COMMANDS)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press("slash")
        await wait_until(pilot, lambda: app.menu.is_open)
        names = [item.name for item in app.menu.items]
        assert names[:6] == ["model", "effort", "mode", "help", "clear", "exit"] and {"review", "compact"} <= set(names)
        assert "/model" in screen_text(app) and "Choose the model" in screen_text(app)
        await pilot.press("r", "e")
        assert [item.name for item in app.menu.items] == ["review"]
        await pilot.press("enter")
        await wait_until(pilot, lambda: len(orch.called("send")) == 1 and not app.busy)
        assert orch.called("send")[0].args[0] == "/review"  # the agent's command, sent through

        await pilot.press(*"/he")
        await wait_until(pilot, lambda: [item.name for item in app.menu.items] == ["help"])
        await pilot.press("enter")
        await wait_until(pilot, lambda: any("Shortcuts" in plain(row) for row in rows(app, NoticeRow)))

        await pilot.press(*"/clear", "enter")
        await wait_until(pilot, lambda: len(orch.called("send")) == 2)
        assert orch.called("send")[1].args[0] == "/clear"
        assert rows(app, UserRow) == [] and rows(app, NoticeRow) == []  # the screen was cleared

    closed_app, closed = make(caps=Capabilities(), commands=COMMANDS)
    async with closed_app.run_test(size=SIZE) as pilot:
        await started(pilot, closed_app)
        await pilot.press(*"/compact", "enter")
        await wait_until(pilot, lambda: bool(rows(closed_app, ErrorRow)))
        assert "cannot run /compact" in plain(rows(closed_app, ErrorRow)[0])
        assert closed.called("send") == []  # no passthrough: not sent


# --- 10. pickers ---------------------------------------------------------------------------------


async def test_10_model_and_effort_pickers() -> None:
    app, orch = make()
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press("alt+p")
        await wait_until(pilot, lambda: app.choice.is_open)
        await wait_until(pilot, lambda: "Select model" in screen_text(app))
        shown = screen_text(app)
        assert "Select model" in shown and "1. Large ✔" in shown and "3. Small" in shown
        await pilot.press("down", "enter")
        await wait_until(pilot, lambda: app.model == "medium")
        assert orch.called("set_model")[0].args == ("medium", None)
        assert "Medium" in plain(app.footer_right)

        await pilot.press(*"/model", "enter")
        await wait_until(pilot, lambda: app.choice.is_open and app.choice.purpose == "model")
        await pilot.press("escape")
        await wait_until(pilot, lambda: not app.choice.is_open)

        await pilot.press(*"/effort")
        await pilot.press("enter")
        await wait_until(pilot, lambda: app.choice.is_open and app.choice.purpose == "effort")
        assert [item.id for item in app.choice.items] == ["low", "high"]  # the model's own efforts
        await pilot.press("1")
        await wait_until(pilot, lambda: app.effort == "low")
        assert orch.called("set_effort")[0].args == ("low",)

    fixed = Capabilities(models=CAPS.models, efforts=CAPS.efforts)
    greyed, orch2 = make(caps=fixed)
    async with greyed.run_test(size=SIZE) as pilot:
        await started(pilot, greyed)
        await pilot.press("alt+p")
        await wait_until(pilot, lambda: greyed.choice.is_open)
        assert "This session cannot switch models" in screen_text(greyed)
        await pilot.press("down", "enter", "2")
        await pilot.pause()
        assert orch2.called("set_model") == []
        assert greyed.choice.is_open


# --- 11. footer ----------------------------------------------------------------------------------


async def test_11_footer_mode_hint_and_model_effort_context() -> None:
    app, orch = make()
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        assert plain(app.footer_right) == "Large · high"
        orch.push(UsageUpdated(context_used=50_000, context_size=200_000))
        await wait_until(pilot, lambda: "context left" in plain(app.footer_right))
        assert plain(app.footer_right) == "Large · high · 75% context left"
        orch.push(StateChanged(effort="low"))
        await wait_until(pilot, lambda: plain(app.footer_right) == "Large · low · 75% context left")
        shown = screen_text(app)
        assert "? for shortcuts" in shown and "Large · low · 75% context left" in shown
        assert orch.called("refresh_usage") == []
        orch.push(TurnStarted("t1"), TurnEnded("t1"))
        await wait_until(pilot, lambda: len(orch.called("refresh_usage")) == 1)  # asked for after each turn


# --- 12. tasks -----------------------------------------------------------------------------------


async def test_12_background_task_rows() -> None:
    clock = FakeClock()
    app, orch = make(clock=clock)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        orch.push(TaskUpdated("j1", "started", kind="bridge", label="Review the diff", backend="codex"))
        orch.push(TaskUpdated("j2", "started", kind="agent", label="Search", backend="neon"))
        await wait_until(pilot, lambda: len(app.tasks) == 2)
        clock.now += 7
        orch.push(TaskUpdated("j1", "progress", detail="reading a.py"))
        await wait_until(pilot, lambda: "reading a.py" in plain(app.tasks["j1"]))
        assert plain(app.tasks["j1"]) == "● Review the diff · Codex · 7s · running · reading a.py"
        clock.now += 3
        orch.push(TaskUpdated("j2", "failed", detail="no match"))
        await wait_until(pilot, lambda: "failed" in plain(app.tasks["j2"]))
        assert plain(app.tasks["j2"]) == "● Search · neon · 10s · failed · no match"
        clock.now += 50
        await wait_until(pilot, lambda: "60s" in plain(app.tasks["j1"]))  # running rows keep counting
        assert "10s" in plain(app.tasks["j2"])  # an ended row stops
        assert "Review the diff · Codex · 60s · running" in screen_text(app)
        app.tasks["j1"].focus()
        await pilot.pause()
        assert app.focused is app.tasks["j1"]
        assert orch.called("stop_task") == []


# --- 13. turns the agent started -----------------------------------------------------------------


async def test_13_agent_turn_has_a_marker() -> None:
    app, orch = make()
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        orch.push(TurnStarted("a1", origin="agent"), act("message", text="The job finished.", item_id="m1"),
                  TurnEnded("a1"))
        await wait_until(pilot, lambda: bool(rows(app, AssistantRow)) and not app.busy)
        markers = rows(app, MarkerRow)
        assert len(markers) == 1 and "started this turn on its own" in plain(markers[0])
        shown = screen_text(app)
        assert shown.index("started this turn") < shown.index("The job finished.")
        assert orch.called("send") == []


# --- 14. Ctrl+C ----------------------------------------------------------------------------------


async def test_14_ctrl_c_copies_selection_then_twice_exits() -> None:
    clock = FakeClock()
    app, orch = make([[TurnStarted("t1"), act("message", text="copy me please", item_id="m1"), TurnEnded("t1")]],
                     clock=clock)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"hi", "enter")
        await wait_until(pilot, lambda: not app.busy and bool(rows(app, AssistantRow)))
        user_row = rows(app, UserRow)[0]
        app.screen.selections = {user_row: Selection(None, None)}
        await pilot.press("ctrl+c")
        await wait_until(pilot, lambda: app.clipboard == "> hi")
        assert app.screen.selections == {}
        assert app.is_running

        await pilot.press("ctrl+c")
        await wait_until(pilot, lambda: plain(app.footer_left) == "Press Ctrl+C again to exit")
        assert app.is_running and orch.called("close") == []
        clock.now += 2.5  # too late: counts as a first press again
        await pilot.press("ctrl+c")
        await pilot.pause()
        assert app.is_running and orch.called("close") == []
        assert plain(app.footer_left) == "Press Ctrl+C again to exit"
        clock.now += 1
        await pilot.press("ctrl+c")
        await wait_until(pilot, lambda: not app.is_running)
    assert app.return_code == 0
    assert len(orch.called("close")) >= 1


async def test_14b_exit_command_closes_the_orchestrator() -> None:
    app, orch = make()
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"/exit")
        await pilot.press("escape")  # close the menu, then submit the typed command
        await pilot.press("enter")
        await wait_until(pilot, lambda: not app.is_running)
    assert orch.called("close")


# --- 15. errors and the end of the session --------------------------------------------------------


async def test_15_session_end_and_errors_are_shown_not_raised() -> None:
    app, orch = make([])  # no turns: send() raises OrchestratorError
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"hello", "enter")
        await wait_until(pilot, lambda: bool(rows(app, ErrorRow)))
        assert "The script has no more turns." in plain(rows(app, ErrorRow)[0])
        assert not app.busy

        orch.push(TurnStarted("t1"), act("tool_result", output=12345, item_id="bad"), object(), TurnEnded("t1"))
        await wait_until(pilot, lambda: not app.busy and len(rows(app, ErrorRow)) >= 2)
        assert any("Could not show an event" in plain(row) for row in rows(app, ErrorRow))
        assert any("Unknown event" in plain(row) for row in rows(app, NoticeRow))
        assert app.is_running

        orch.push(SessionEnded("crashed", 3, "the agent died"))
        await wait_until(pilot, lambda: app.ended)
        assert "Session ended (crashed, exit code 3): the agent died" in plain(rows(app, ErrorRow)[-1])
        assert "Session ended (crashed" in screen_text(app)
        await pilot.press(*"still there?", "enter")
        await wait_until(pilot, lambda: "The session has ended." in plain(rows(app, ErrorRow)[-1]))
        assert len(orch.called("send")) == 1
        assert app.is_running


async def test_1b_scrollback_reaches_the_oldest_rows_of_a_long_transcript() -> None:
    from agent_bridge.chat.transcript import BLOCK_SIZE

    app, orch = make()
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        scroller = app.transcript
        for start in range(0, 600, BLOCK_SIZE):
            batch = []
            for n in range(start, start + BLOCK_SIZE):
                step = StepRow(f"s{n}", "Read", f"file{n}.py")
                step.finish("\n".join(f"out {n}.{k}" for k in range(5)), failed=False)
                batch.append(UserRow(f"question {n}") if n % 2 else step)
            await scroller.add_rows(batch)
        await wait_until(pilot, lambda: sum(block.frozen for block in scroller.blocks) > 10)  # far blocks are frozen
        await wait_until(pilot, lambda: scroller.scroll_y >= scroller.max_scroll_y - 1)
        await pilot.press("ctrl+o")  # changes the height of rows inside frozen blocks
        await pilot.resize_terminal(80, 24)  # and so does a narrower window
        await pilot.pause()
        scroller.scroll_home(animate=False)
        await wait_until(pilot, lambda: "Read(file0.py)" in screen_text(app))
        shown = screen_text(app)
        assert f"abc v{__version__}" in shown and "out 0.4" in shown  # the oldest rows, expanded
        middle = scroller.blocks[len(scroller.blocks) // 2]
        scroller.scroll_to(y=middle.virtual_region.y, animate=False)
        name = f"file{scroller.blocks.index(middle) * BLOCK_SIZE}.py"
        await wait_until(pilot, lambda: not middle.frozen and name in screen_text(app))
        await pilot.press("ctrl+end")
        await wait_until(pilot, lambda: "question 599" in screen_text(app))
        assert scroller.following
        assert orch.called("send") == []


async def test_6b_escape_interrupts_a_started_turn_and_closes_its_steps() -> None:
    only_allow = ApprovalRequested("r9", "tool", "Fetch a page", (ApprovalOption("yes", "Yes", "allow_once"),),
                                   detail="https://example.invalid")
    turn = [TurnStarted("t1"), act("tool_call", tool="Fetch", input={"url": "https://example.invalid"}, item_id="c1"),
            only_allow, TurnEnded("t1")]
    app, orch = make([turn])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"go", "enter")
        await wait_until(pilot, lambda: app.approval.is_open and app.turn_id == "t1")
        await pilot.press("escape")  # no deny option to pick: Esc interrupts the turn
        await wait_until(pilot, lambda: not app.busy)
        assert len(orch.called("interrupt")) == 1 and orch.called("answer") == []
        assert not app.approval.is_open and app.prompt.display  # closed by the agent's ApprovalClosed
        step = rows(app, StepRow)[0]
        assert step.state == "closed" and "Interrupted" in plain(step.result)
        assert len([row for row in rows(app, NoticeRow) if "Interrupted" in plain(row)]) == 1
        assert "Interrupted" in screen_text(app)


async def test_16_settled_rows_leave_the_collector_and_are_released_on_exit() -> None:
    import gc

    from agent_bridge.chat.transcript import BLOCK_SIZE

    app, orch = make()
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        for start in range(0, 8 * BLOCK_SIZE, BLOCK_SIZE):
            await app.transcript.add_rows([NoticeRow(f"row {n}") for n in range(start, start + BLOCK_SIZE)])
        await wait_until(pilot, lambda: any(block.frozen for block in app.transcript.blocks))
        assert gc.get_freeze_count() > 0  # settled rows are out of the collector's full passes
        await pilot.press("ctrl+c", "ctrl+c")
        await wait_until(pilot, lambda: not app.is_running)
    assert gc.get_freeze_count() == 0  # and given back when the app goes
    assert orch.called("close")


# --- 17. a running command's output --------------------------------------------------------------


def _loud_pieces() -> list[str]:
    """The output pieces of `loud_output`, a real Codex command printing 600 lines in under a second, then a
    non-ASCII line, a coloured line, a carriage-return progress line and `last line`."""
    path = Path(__file__).parent / "fixtures" / "chat" / "codex" / "loud_output.jsonl"
    steps = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return [st["msg"]["params"]["delta"] for st in steps
            if st["msg"].get("method") == "item/commandExecution/outputDelta"]


async def _running_command(pilot, app: ChatApp, orch: ScriptedOrchestrator, item_id: str = "c1") -> StepRow:
    await started(pilot, app)
    orch.push(TurnStarted("t1"), act("command", tool="Shell", text="py -u loud.py", item_id=item_id))
    # The row is on screen a moment before the painter has filed it under its id, which output is matched by.
    await wait_until(pilot, lambda: isinstance(app.painter.items.get(item_id), StepRow))
    step = app.painter.items[item_id]
    assert isinstance(step, StepRow) and step in rows(app, StepRow)
    return step


async def _output(app: ChatApp, item_id: str, *pieces: str) -> None:
    """Hands the screen each piece in turn, with nothing in between that lets the app run: a burst."""
    for piece in pieces:
        await app.handle_event(act("command_output", text=piece, item_id=item_id))


def _redrawn(step: StepRow) -> Callable[[], bool]:
    """Whether the redraw that output schedules has run (none is waiting)."""
    return lambda: step._live_timer is None


async def test_17a_a_running_command_shows_the_newest_lines_of_its_output() -> None:
    from agent_bridge.chat.transcript import LIVE_LINES

    app, orch = make()
    async with app.run_test(size=SIZE) as pilot:
        step = await _running_command(pilot, app, orch)
        assert plain(step.result) == "  ⎿  Running…"
        pieces: list[str] = []
        for n in range(10):
            pieces += ["li", f"ne {n}", "\r\n"]  # cut inside lines, as Codex sends them
        await _output(app, "c1", *pieces)
        await wait_until(pilot, lambda: "line 9" in plain(step.result))
        assert LIVE_LINES == 5
        assert plain(step.result) == "  ⎿  line 5\n     line 6\n     line 7\n     line 8\n     line 9"
        assert step.state == "running"


async def test_17b_running_stays_until_the_first_visible_output() -> None:
    app, orch = make()
    async with app.run_test(size=SIZE) as pilot:
        step = await _running_command(pilot, app, orch)
        await _output(app, "c1", "\r\n", "   \r\n", "\x1b[0m")
        await wait_until(pilot, _redrawn(step))
        assert plain(step.result) == "  ⎿  Running…"
        await _output(app, "c1", "x")
        await wait_until(pilot, lambda: "Running" not in plain(step.result))
        assert plain(step.result).splitlines()[-1] == "     x"


async def test_17c_expanded_the_running_output_shows_more_lines() -> None:
    app, orch = make()
    async with app.run_test(size=SIZE) as pilot:
        step = await _running_command(pilot, app, orch)
        await _output(app, "c1", "".join(f"line {n}\r\n" for n in range(30)))
        await wait_until(pilot, lambda: "line 29" in plain(step.result))
        assert "line 24" not in plain(step.result)
        await pilot.press("ctrl+o")
        await wait_until(pilot, lambda: "line 0" in plain(step.result))
        assert plain(step.result).splitlines() == ["  ⎿  line 0"] + [f"     line {n}" for n in range(1, 30)]
        await pilot.press("ctrl+o")
        await wait_until(pilot, lambda: "line 0" not in plain(step.result))
        assert len(plain(step.result).splitlines()) == 5


async def test_17d_the_running_output_leaves_out_escapes_and_applies_carriage_returns() -> None:
    app, orch = make()
    async with app.run_test(size=SIZE) as pilot:
        step = await _running_command(pilot, app, orch)
        last = _loud_pieces()[-6:]
        assert last[1] == "\r\n\x1b[31mred\x1b[0m plain\r\n\rprogress 10%" and last[2:4] == ["\rprogress 50%", "\rprogress 100%"]
        await _output(app, "c1", *last[:3])
        await wait_until(pilot, lambda: "progress 50%" in plain(step.result))
        assert plain(step.result).splitlines()[-3:] == ["     café ☃ 😀 end", "     red plain", "     progress 50%"]
        await _output(app, "c1", *last[3:])
        await wait_until(pilot, lambda: "last line" in plain(step.result))
        assert plain(step.result).splitlines()[-4:] == [
            "     café ☃ 😀 end", "     red plain", "     progress 100%", "     last line"]
        await _output(app, "c1", "next \x1b[3")  # an escape cut in two, its end still on its way
        await wait_until(pilot, lambda: "next" in plain(step.result))
        assert plain(step.result).splitlines()[-1].rstrip() == "     next"
        await _output(app, "c1", "1mred")
        await wait_until(pilot, lambda: plain(step.result).endswith("next red"))
        assert "\x1b" not in plain(step.result) and "\r" not in plain(step.result)
        await _output(app, "c1", "\r\n\x1b(Bsgr0 \x1b7saved \x1b=keypad \x1b]0;title\x07done")  # other escapes
        await wait_until(pilot, lambda: plain(step.result).endswith("done"))
        assert plain(step.result).splitlines()[-1] == "     sgr0 saved keypad done"


async def test_17e_a_running_row_keeps_only_the_end_of_its_output() -> None:
    from agent_bridge.chat.transcript import LIVE_TAIL_CHARS

    app, orch = make()
    async with app.run_test(size=SIZE) as pilot:
        step = await _running_command(pilot, app, orch)
        whole = "".join(f"line {n} {'y' * 50}\r\n" for n in range(2000))
        assert len(whole) > 10 * LIVE_TAIL_CHARS
        await _output(app, "c1", *[whole[i:i + 997] for i in range(0, len(whole), 997)])
        await wait_until(pilot, lambda: "line 1999" in plain(step.result))
        assert len(step.live) <= LIVE_TAIL_CHARS
        assert step.live.startswith("line ") and whole.endswith(step.live)  # cut at a line's start
        assert plain(step.result).splitlines()[0].startswith("  ⎿  line 1995 ")


async def test_17f_a_burst_of_output_is_drawn_once_and_its_last_piece_is_shown() -> None:
    """All 582 pieces of `loud_output` at once (578 of them came within a tenth of a second): one redraw after
    the burst, not one per piece, and the end shows the newest lines."""
    pieces = _loud_pieces()
    app, orch = make()
    async with app.run_test(size=SIZE) as pilot:
        step = await _running_command(pilot, app, orch)
        draws: list[str] = []
        draw = step._draw

        def counted() -> None:
            draws.append(plain(step.result))
            draw()

        step._draw = counted  # type: ignore[method-assign]
        await _output(app, "c1", *pieces)
        await wait_until(pilot, lambda: "last line" in plain(step.result))
        await wait_until(pilot, _redrawn(step))
        assert len(pieces) == 582 and 1 <= len(draws) <= 2, len(draws)
        assert plain(step.result).splitlines()[-4:] == [
            "     café ☃ 😀 end", "     red plain", "     progress 100%", "     last line"]


async def test_17g_the_result_replaces_the_running_output_even_with_a_redraw_pending() -> None:
    app, orch = make()
    async with app.run_test(size=SIZE) as pilot:
        step = await _running_command(pilot, app, orch)
        await _output(app, "c1", "piece 1\r\n")
        await wait_until(pilot, lambda: "piece 1" in plain(step.result))
        await _output(app, "c1", "piece 2\r\n")
        assert not _redrawn(step)()  # the redraw for piece 2 is still to come
        await app.handle_event(act("command_result", tool="Shell", output="whole 1\nwhole 2\nwhole 3\n", item_id="c1",
                                   status="completed", exit_code=0))
        await wait_until(pilot, _redrawn(step))
        await pilot.pause()
        assert step.state == "ok" and step.live == ""
        assert plain(step.result) == "  ⎿  whole 1 … +2 lines (ctrl+o to expand)"


async def test_17h_a_stopped_command_keeps_its_last_output_above_the_reason() -> None:
    app, orch = make()
    async with app.run_test(size=SIZE) as pilot:
        step = await _running_command(pilot, app, orch)
        await _output(app, "c1", "1\r\n", "2\r\n")
        await wait_until(pilot, lambda: "2" in plain(step.result))
        await _output(app, "c1", "3\r\n")
        assert not _redrawn(step)()  # the redraw for 3 is still to come when the turn is stopped
        await app.handle_event(TurnEnded("t1", "interrupted"))
        await wait_until(pilot, _redrawn(step))
        await pilot.pause()
        assert step.state == "closed"
        assert plain(step.result) == "  ⎿  1\n     2\n     3\n     Interrupted"


async def test_17i_output_for_no_running_row_is_dropped_without_a_notice() -> None:
    app, orch = make()
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        orch.push(TurnStarted("t1"), act("command", tool="Shell", text="open", item_id="open"),
                  act("command", tool="Shell", text="done", item_id="done"),
                  act("command_result", tool="Shell", output="finished", item_id="done", status="completed",
                      exit_code=0),
                  TurnEnded("t1"))
        await wait_until(pilot, lambda: not app.busy and len(rows(app, StepRow)) == 2)
        steps = {row.item_id: row for row in rows(app, StepRow)}
        assert steps["open"].state == "closed" and steps["done"].state == "ok"
        before = (len(rows(app, NoticeRow)), plain(steps["open"].result), plain(steps["done"].result))
        await _output(app, "nobody", "stray\r\n")
        await _output(app, "open", "late\r\n")
        await _output(app, "done", "late\r\n")
        for _ in range(2):  # a redraw of every row, expanded and collapsed again
            await pilot.press("ctrl+o")
            await pilot.pause()
        assert (len(rows(app, NoticeRow)), plain(steps["open"].result), plain(steps["done"].result)) == before
        assert "stray" not in screen_text(app) and "late" not in screen_text(app)

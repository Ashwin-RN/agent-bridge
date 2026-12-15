"""What the screen shows of an edit, of a sub-agent's report and of the window's frame, from what an agent sends."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
from rich.console import Console

from agent_bridge.chat import theme
from agent_bridge.chat.contract import Activity, ApprovalOption, ApprovalRequested, TurnEnded, TurnStarted
from agent_bridge.chat.transcript import AssistantRow, DiffLine, DiffRender, StepRow
from agent_bridge.stream_events import StreamEvent, StreamParser
from test_chat_app import SIZE, make, plain, rows, screen_text, started, wait_until
from test_chat_claude import Session, _ready, _steps

BEFORE = "def add(a, b):\n    return a + b\n\n\ndef mean(values):\n    return sum(values) / len(values)\n"
OLD = "    return sum(values) / len(values)"
EDIT = {"file_path": "calc.py", "old_string": OLD, "new_string": OLD + "\n\n\ndef median(values):\n    return 0"}


def _claude(tool: str, tool_input: dict, text: str, result: object) -> list[StreamEvent]:
    """The events of one Claude tool call and its result, as its stream sends them."""
    parser = StreamParser("claude")
    parser.feed(json.dumps({"type": "assistant", "message": {"id": "m1", "content": [
        {"type": "tool_use", "id": "t1", "name": tool, "input": tool_input}]}}))
    return parser.feed(json.dumps({"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": "t1", "content": text}]}, "tool_use_result": result}))


async def test_a_finished_edit_is_shown_at_the_files_own_line_numbers() -> None:
    patch = [{"oldStart": 5, "oldLines": 2, "newStart": 5, "newLines": 4,
              "lines": [" def mean(values):", " " + OLD, "+", "+def median(values):"]}]
    (done,) = _claude("Edit", EDIT, "The file calc.py has been updated.", {"structuredPatch": patch})
    call = StreamEvent("tool_call", tool="Edit", input=EDIT, item_id="t1")
    app, _ = make([[TurnStarted("t1"), Activity(call), Activity(done), TurnEnded("t1")]])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"go", "enter")
        await wait_until(pilot, lambda: bool(rows(app, StepRow)) and rows(app, StepRow)[0].state == "ok")
        await pilot.pause()
        shown = [line.split() for line in screen_text(app).splitlines()]
        assert ["8", "+", "def", "median(values):"] in shown and ["5", "def", "mean(values):"] in shown


async def test_an_edit_whose_place_is_not_known_shows_no_line_numbers() -> None:
    (done,) = _claude("Edit", EDIT, "The file calc.py has been updated.", None)
    step = StepRow("t1", "Edit", "calc.py", call_input=EDIT)
    step.edited(done.path, done.text, done.status, None)
    assert step.diff and all(line.number is None for line in step.diff)


def test_a_sub_agents_report_comes_without_claude_codes_notes_to_the_model() -> None:
    wrapped = "  <tools-used-before-summary>Bash</tools-used-before-summary>\n[Subagent hand-back] ...\n  Two files."
    (done,) = _claude("Agent", {"prompt": "look"}, wrapped, {"content": [{"type": "text", "text": "Two files."}]})
    assert done.output == "Two files."


@pytest.mark.parametrize("replace_all", [False, True])
async def test_an_edit_ask_shows_what_goes_and_what_comes(tmp_path: Path, replace_all: bool) -> None:
    (tmp_path / "calc.py").write_text(BEFORE + "\n" * 20 + OLD + "\n", encoding="utf-8")
    steps = copy.deepcopy(_steps("permission"))
    for step in steps:
        asked = step["msg"].get("request", {}) if step["dir"] == "in" else {}
        if asked.get("subtype") == "can_use_tool":
            asked.update(tool_name="Edit", input={"file_path": str(tmp_path / "calc.py"), "old_string": OLD,
                                                  "new_string": "    return 0", "replace_all": replace_all})
    s = Session(tmp_path, steps)
    await _ready(s)
    await s.orch.send("go")
    ask = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    await s.close()
    app, _ = make([[TurnStarted("t1"), ask]])
    async with app.run_test(size=(100, 45)) as pilot:
        await started(pilot, app)
        await pilot.press(*"go", "enter")
        await wait_until(pilot, lambda: app.approval.is_open)
        await pilot.pause()
        shown = [line.strip("│ ").split() for line in screen_text(app).splitlines()]
        assert ["6", "-", *OLD.split()] in shown and ["6", "+", "return", "0"] in shown
        assert (["27", "+", "return", "0"] in shown) is replace_all


async def test_an_edit_ask_with_only_the_old_and_new_text_still_marks_them() -> None:
    ask = ApprovalRequested("r1", "edit", "Edit a.py", (ApprovalOption("y", "Yes", "allow_once"),),
                            input={"old_string": "a = 1", "new_string": "a = 2"}, detail="a.py\na = 2")
    app, _ = make([[TurnStarted("t1"), ask]])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"go", "enter")
        await wait_until(pilot, lambda: app.approval.is_open)
        await pilot.pause()
        shown = [line.strip("│ ") for line in screen_text(app).splitlines()]
        assert "- a = 1" in shown and "+ a = 2" in shown


async def test_a_short_conversation_starts_at_the_top_and_the_prompt_is_at_the_bottom(
        monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(theme, "DEFAULT_SCENE", theme.OFF)  # abc's own mark, glyphs and colours: no scene
    app, orch = make()
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.pause()
        lines = screen_text(app).splitlines()
        assert lines[0].startswith(f" {theme.MARK[0]}") and "Large" in lines[1] and "work" in lines[2]
        assert plain(app.footer_left) in lines[-1] and "mode on" in lines[-1]
        assert set(lines[-2]) == set(lines[-4]) == {"─"} and lines[-3].startswith(f"{theme.POINTER} Try ")
        await pilot.press("h")
        await pilot.pause()
        assert screen_text(app).splitlines()[-3].split() == [theme.POINTER, "h"]


async def _claude_ask(tmp_path: Path, **request: object) -> ApprovalRequested:
    """The ask a Claude Code session in `tmp_path` gives for a permission request, with `request` over the recorded one."""
    steps = copy.deepcopy(_steps("permission"))
    for step in steps:
        asked = step["msg"].get("request", {}) if step["dir"] == "in" else {}
        if asked.get("subtype") == "can_use_tool":
            asked.update(request)
    s = Session(tmp_path, steps)
    await _ready(s)
    await s.orch.send("go")
    ask = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    await s.close()
    return ask


async def _asked(pilot, app) -> list[str]:
    await started(pilot, app)
    await pilot.press(*"go", "enter")
    await wait_until(pilot, lambda: app.approval.is_open)
    await pilot.pause()
    return [line.strip() for line in screen_text(app).splitlines()]


async def test_an_ask_says_in_plain_words_what_each_answer_does(tmp_path: Path) -> None:
    new = tmp_path / "notes.txt"
    ask = await _claude_ask(tmp_path, tool_name="Write", input={"file_path": str(new), "content": "one line"},
                            permission_suggestions=[{"type": "setMode", "mode": "acceptEdits", "destination": "session"}])
    app, _ = make([[TurnStarted("t1"), ask]])
    async with app.run_test(size=(120, 45)) as pilot:
        shown = await _asked(pilot, app)
        assert "Create file" in shown and "Do you want to create notes.txt?" in shown
        assert shown[shown.index("Create file") + 1] == "notes.txt" and "1 + one line" in shown
        assert f"{theme.POINTER} 1. Yes" in shown and "3. No" in shown
        assert "2. Yes, and switch to accept edits for this session" in [line.replace(" mode ", " ") for line in shown]


async def test_a_rule_is_said_with_where_it_is_kept_and_an_unknown_one_in_claude_codes_own_terms(tmp_path: Path) -> None:
    rule = {"type": "addRules", "behavior": "allow", "destination": "localSettings",
            "rules": [{"toolName": "Bash", "ruleContent": "git status:*"}]}
    known = await _claude_ask(tmp_path, permission_suggestions=[rule])
    unknown = await _claude_ask(tmp_path, permission_suggestions=[rule, {"type": "addDirectories"}])
    assert "git status:*" in known.options[1].wording and "in this project" in known.options[1].wording
    assert unknown.options[1].wording == "" and "addDirectories" in unknown.options[1].description
    app, _ = make([[TurnStarted("t1"), unknown]])
    async with app.run_test(size=(120, 45)) as pilot:
        assert any("addDirectories" in line for line in await _asked(pilot, app))


async def test_a_note_on_a_yes_allows_the_call_and_then_goes_to_the_agent() -> None:
    ask = ApprovalRequested("r1", "command", "Run it", (ApprovalOption("y", "Yes", "allow_once"),
                                                        ApprovalOption("n", "No", "deny")), can_add_message=True)
    app, orch = make([[TurnStarted("t1"), ask, TurnEnded("t1")], [TurnStarted("t2"), TurnEnded("t2")]])
    async with app.run_test(size=SIZE) as pilot:
        await _asked(pilot, app)
        await pilot.press("tab", *"then stop", "enter")
        await wait_until(pilot, lambda: any("then stop" in str(call.args) for call in orch.calls))
        made = [(call.name, str(call.args)) for call in orch.calls]
        answered = next(i for i, (name, _) in enumerate(made) if name == "answer")
        told = next(i for i, (_, args) in enumerate(made) if "then stop" in args)
        assert "'y'" in made[answered][1] and answered < told


async def test_a_sub_agents_ask_offers_no_note_on_a_yes() -> None:
    ask = ApprovalRequested("r1", "command", "Run it", (ApprovalOption("y", "Yes", "allow_once"),),
                            can_add_message=True, parent_id="p1")
    app, _ = make([[TurnStarted("t1"), ask]])
    async with app.run_test(size=SIZE) as pilot:
        await _asked(pilot, app)
        await pilot.press("tab")
        assert app.approval.stage == "options"


async def test_an_answered_question_shows_the_question_and_the_answer() -> None:
    asked = {"questions": [{"question": "Which one?", "header": "Framework", "options": [{"label": "pytest"}]}]}
    (done,) = _claude("AskUserQuestion", asked, 'Your questions have been answered: "Which one?"="pytest".',
                      {**asked, "answers": {"Which one?": "pytest"}})
    call = StreamEvent("tool_call", tool="AskUserQuestion", input=asked, item_id="t1")
    app, _ = make([[TurnStarted("t1"), Activity(call), Activity(done), TurnEnded("t1")]])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"go", "enter")
        await wait_until(pilot, lambda: bool(rows(app, StepRow)) and rows(app, StepRow)[0].state == "ok")
        await pilot.pause()
        shown = screen_text(app)
        assert "Which one? → pytest" in shown and "(Framework)" in shown and "{" not in shown


@pytest.mark.parametrize("path", ["a.py", "notes.unknown"])
def test_every_added_line_is_marked_alike_and_code_of_no_known_language_is_in_the_text_colour(path: str) -> None:
    lines = [DiffLine("+", number, text) for number, text in enumerate(["", "value", ""], 1)]
    drawn = [s for s in Console(width=40).render(DiffRender(lines, path=path)) if s.text.strip()]
    marks = [s.style.color.name.upper() for s in drawn if "+" in s.text]
    assert marks == [theme.SUCCESS] * 3
    assert [s.style.color.name.upper() for s in drawn if "value" in s.text] == [theme.TEXT]


async def test_a_file_link_is_shown_as_its_name_and_is_no_link_while_a_web_link_still_is() -> None:
    app, _ = make()
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        row = AssistantRow(None, text="Added to [calc.py](file:///C:/work/calc.py#L9), see [docs](https://example.invalid/d).")
        await app.add_row(row)
        await wait_until(pilot, lambda: "calc.py" in screen_text(app))
        await pilot.pause()
        assert "Added to calc.py, see docs." in screen_text(app)
        drawn = [s for block in row.query("MarkdownBlock") for strip in block.render_lines(block.region.reset_offset)
                 for s in strip]
        assert not any("file:" in str(s.style.meta) for s in drawn if s.style)
        assert any("example.invalid" in str(s.style.meta) for s in drawn if s.style)


async def test_a_step_is_shown_in_words_with_its_path_from_the_folder() -> None:
    call = StreamEvent("tool_call", tool="read_file", input={"AbsolutePath": "/work/src/calc.py"}, item_id="t1")
    app, _ = make([[TurnStarted("t1"), Activity(call), TurnEnded("t1")]])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"go", "enter")
        await wait_until(pilot, lambda: bool(rows(app, StepRow)))
        await pilot.pause()
        assert "Read file(src/calc.py)" in screen_text(app)


async def test_a_title_that_is_a_question_is_asked_once() -> None:
    ask = ApprovalRequested("r1", "command", "Run this command?", (ApprovalOption("y", "Yes", "allow_once"),),
                            detail="git add -A")
    app, _ = make([[TurnStarted("t1"), ask]])
    async with app.run_test(size=SIZE) as pilot:
        shown = await _asked(pilot, app)
        assert shown.count("Run this command?") == 1 and not any("proceed" in line for line in shown)
        assert shown.index("Run this command?") == shown.index(f"{theme.POINTER} 1. Yes") - 1

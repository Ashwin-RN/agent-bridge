"""A sub-agent of any company reads, asks and opens like the agent's own."""

from __future__ import annotations

from typing import Any

import pytest

from agent_bridge.chat import launches
from agent_bridge.chat.contract import Activity, ApprovalOption, ApprovalRequested, TaskUpdated, TurnStarted
from agent_bridge.chat.transcript import FoldRow
from agent_bridge.model_homes import misplaced
from agent_bridge.stream_events import StreamEvent
from test_chat_app import SIZE, make, plain, rows, screen_text, started, wait_until
from test_chat_subagent import bridge_task

RUN = "mcp__agent-bridge__run"
HYDROGEN = {"backend": "neon", "model": "gemini-4-hydrogen-medium", "prompt": "Read calc.py and\nexplain it.",
            "label": "read calc.py"}


def _call(tool: str, given: dict[str, Any], item: str, output: str | None = None) -> list[Any]:
    events = [Activity(StreamEvent("tool_call", tool=tool, input=given, item_id=item))]
    if output is not None:
        events.append(Activity(StreamEvent("tool_result", tool=tool, output=output, item_id=item, status="ok")))
    return events


async def test_both_kinds_of_agent_start_with_the_same_words() -> None:
    started_text = 'MCP tool "agent-bridge/run" started server-side task 12ab. It runs in the background.'
    app, _ = make([[TurnStarted("t1"), *_call(RUN, HYDROGEN, "a", started_text),
                    *_call("Agent", {"description": "count files", "model": "sonnet", "prompt": "x"}, "b")]])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"go", "enter")
        await wait_until(pilot, lambda: "count files" in screen_text(app))
        shown = screen_text(app)
        assert "Agent(read calc.py)  Antigravity · Hydrogen" in shown and "Agent(count files)  Claude · Sonnet" in shown
        assert "Running in the background" in shown and "agent-bridge" not in shown and "server-side" not in shown


async def test_a_launch_is_asked_for_in_plain_words_with_the_whole_prompt() -> None:
    options = (ApprovalOption("y", "Yes", "allow_once"),
               ApprovalOption("a", "Allow always", "allow_always", wording="Yes, and don't ask again for: any agent-bridge run"),
               ApprovalOption("n", "No", "deny"))
    request = ApprovalRequested("r1", "mcp", "agent-bridge: Run", options, RUN,
                                {**HYDROGEN, "mode": "edit", "cwd": "C:/work", "worktree": True})
    app, _ = make([[TurnStarted("t1"), request]])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"go", "enter")
        await wait_until(pilot, lambda: app.approval.is_open)
        await wait_until(pilot, lambda: "Start an agent" in screen_text(app))
        shown = screen_text(app)
        assert "Start an agent: Antigravity · Hydrogen" in shown and "can change files · C:/work" in shown
        assert "explain it." in shown and "agent-bridge" not in shown and "worktree: True" in shown and '"backend"' not in shown


async def test_the_rows_say_who_works_and_leave_out_what_the_bridge_says_to_itself() -> None:
    app, orch = make([[TurnStarted("t1"), *_call("Agent", {"description": "count files", "model": "sonnet"}, "b")]])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"go", "enter")
        await wait_until(pilot, lambda: "count files" in screen_text(app))
        orch.push(TaskUpdated("b", "started", "subagent", label="count files", item_id="b"))
        orch.push(bridge_task(model="gemini-4-hydrogen-medium", backend="neon", state="progress",
                              detail="neon · gemini-4-hydrogen-medium · medium · running 4s · starting neon · reading a.py"))
        await wait_until(pilot, lambda: "b" in app.tasks and "reading" in plain(app.tasks["k1"]))
        assert plain(app.tasks["b"]).startswith("● count files · Claude · Sonnet · ")
        assert plain(app.tasks["k1"]).startswith("● reviewer · Antigravity · Hydrogen · ")
        assert plain(app.tasks["k1"]).endswith(" · running · medium · reading a.py")


async def test_one_click_on_an_agents_row_opens_it() -> None:
    app, orch = make()
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        orch.push(bridge_task())
        await wait_until(pilot, lambda: "k1" in app.tasks and app.tasks["k1"].region.height > 0)
        await pilot.click(app.tasks["k1"])
        await wait_until(pilot, lambda: app.viewing == "k1")


async def test_the_agent_looking_up_its_own_tools_is_not_shown() -> None:
    app, _ = make([[TurnStarted("t1"), *_call("ToolSearch", {"query": "run"}, "a", "found"),
                    Activity(StreamEvent("message", text="Here it is.", item_id="m"))]])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"go", "enter")
        await wait_until(pilot, lambda: "Here it is." in screen_text(app) and bool(rows(app, FoldRow)))
        await wait_until(pilot, lambda: "ToolSearch" not in screen_text(app))
        assert "ctrl+o to expand" not in screen_text(app)


@pytest.mark.parametrize("backend,model,home", [("nvidia", "hydrogen", "neon"), ("codex", "sonnet", "claude"),
                                                ("claude", "gpt-6.3-astra", "codex")])
def test_a_model_sent_to_the_wrong_company_is_told_where_it_lives(backend: str, model: str, home: str) -> None:
    assert f"backend='{home}'" in (misplaced(backend, model) or "")


def test_a_model_at_home_or_unknown_goes_through() -> None:
    assert not any(misplaced(*pair) for pair in (("neon", "hydrogen"), ("codex", "gpt-6.3-astra"), ("claude", "opus"),
                                                 ("codex", "something-new"), ("nvidia", None)))


def test_the_question_for_any_other_tool_is_as_it_came() -> None:
    request = ApprovalRequested("r1", "command", "Bash", (), "Bash", {"command": "ls"})
    assert launches.asked(request) is request


async def test_a_job_that_runs_on_another_model_says_so_and_a_failed_ones_row_holds_no_raw_report() -> None:
    app, orch = make()
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        orch.push(bridge_task(backend="codex", model="luna", ran_on="gpt-6.3-astra"))
        await wait_until(pilot, lambda: "k1" in app.tasks and "asked" in plain(app.tasks["k1"]))
        assert plain(app.tasks["k1"]).startswith("● reviewer · Codex · Astra (asked for Luna) · ")
        orch.push(bridge_task(backend="codex", state="failed", detail='{"line":"codex · low", "error": "404"}'))
        await wait_until(pilot, lambda: plain(app.tasks["k1"]).endswith(" · failed"))


@pytest.mark.parametrize("more,quiet", [({}, True), ({"mode": "read_only", "cwd": "sub"}, True), ({"mode": "edit"}, False),
                                        ({"cwd": ".."}, False), ({"cwd": "//server/share"}, False),
                                        ({"extra_dirs": ["C:/other"]}, False), ({"resume_from": "codex-1"}, False),
                                        ({"something_new": True}, False)])
async def test_only_an_agent_that_just_reads_here_starts_without_a_question(more: dict[str, Any], quiet: bool) -> None:
    options = (ApprovalOption("y", "Yes", "allow_once"), ApprovalOption("n", "No", "deny"))
    request = ApprovalRequested("r1", "mcp", "agent-bridge: Run", options, RUN, {**HYDROGEN, **more})
    app, orch = make([[TurnStarted("t1"), request]])
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"go", "enter")
        await wait_until(pilot, lambda: app.approval.is_open or bool(orch.called("answer")))
        assert app.approval.is_open is not quiet
        assert [call.args[:2] for call in orch.called("answer")] == ([("r1", "y")] if quiet else [])

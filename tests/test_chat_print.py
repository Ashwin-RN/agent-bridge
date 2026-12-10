"""`abc -p`'s run (`printmode.run_print`): one message through a scripted session, with no screen.

Every test drives the scripted stand-in; no agent CLI starts. Each run has a time limit, so a run that waits when it
should not fails here instead of hanging.
"""

from __future__ import annotations

import asyncio
import io
import json
from collections.abc import AsyncIterator, Callable
from typing import Any

from agent_bridge.chat.contract import (
    Activity,
    ApprovalOption,
    ApprovalRequested,
    CallFailed,
    Capabilities,
    Notice,
    SessionEnded,
    SessionHistory,
    SessionOptions,
    SessionReady,
    SlashCommand,
    StateChanged,
    TaskActivity,
    TaskAnswer,
    TaskUpdated,
    TurnEnded,
    TurnStarted,
)
from agent_bridge.chat.printmode import PrintResult, run_print
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.stream_events import StreamEvent

LIMIT = 10.0  # seconds any one run may take here


def ready(caps: Capabilities | None = None, **fields: Any) -> SessionReady:
    base: dict[str, Any] = {"session_id": "s-1", "model": "big", "effort": None, "mode": "default", "cwd": "/work",
                            "capabilities": caps or Capabilities(), "orchestrator": "scripted"}
    return SessionReady(**(base | fields))


def act(kind: str, **fields: Any) -> Activity:
    return Activity(StreamEvent(kind, **fields))


def turn(turn_id: str, *middle: Any, status: str = "completed", **ended: Any) -> list[Any]:
    return [TurnStarted(turn_id), *middle, TurnEnded(turn_id, status, **ended)]  # type: ignore[arg-type]


async def go(orch: Any, message: str = "fix it", **kwargs: Any) -> tuple[PrintResult, str, str]:
    out, err = io.StringIO(), io.StringIO()
    kwargs.setdefault("settle", 0.05)
    result = await asyncio.wait_for(run_print(orch, SessionOptions(cwd="/work"), message, out=out, err=err, **kwargs),
                                    LIMIT)
    return result, out.getvalue(), err.getvalue()


async def until(check: Callable[[], bool]) -> None:
    for _ in range(1000):
        if check():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("the condition never came")


def started(orch: ScriptedOrchestrator, name: str = "send") -> Callable[[], bool]:
    return lambda: bool(orch.called(name))


# --- opening the session ---------------------------------------------------------------------------------------


async def test_a_session_that_does_not_start_is_its_error_on_stderr_and_exit_1() -> None:
    class NoStart(ScriptedOrchestrator):
        async def start(self, options: SessionOptions) -> None:
            self._queue.put_nowait(SessionEnded("failed_to_start", error="claude was not found"))

    orch = NoStart(ready())
    result, out, err = await go(orch)
    assert result.code == 1 and out == ""
    assert "claude was not found" in err and not orch.called("send")


async def test_a_fresh_session_in_place_of_the_one_asked_for_sends_nothing() -> None:
    orch = ScriptedOrchestrator(ready(fresh_instead=True), [turn("t1", act("message", text="no"))],
                                notices=["There was no session to continue here, so this is a new one."])
    result, out, err = await go(orch)
    assert result.code == 1 and out == ""
    assert "There was no session to continue here, so this is a new one." in err
    assert "nothing was sent" in err
    assert not orch.called("send") and orch.called("close")


async def test_the_message_waits_for_the_history_and_a_repeated_session_ready_does_not_release_it() -> None:
    orch = ScriptedOrchestrator(ready(history_follows=True), [turn("t1", act("message", text="after it"))])
    run = asyncio.create_task(go(orch))
    await until(started(orch, "start"))
    await asyncio.sleep(0.05)
    orch.push(ready(model="bigger"))  # a repeat, with newer facts: not the history
    await asyncio.sleep(0.05)
    assert not orch.called("send")
    orch.push(SessionHistory(()))
    result, out, _ = await run
    assert result.code == 0 and out == "after it\n" and orch.called("send")


# --- sending ---------------------------------------------------------------------------------------------------


async def test_a_command_of_the_screen_is_refused_with_the_flag_to_use() -> None:
    orch = ScriptedOrchestrator(ready(Capabilities(run_command=True)), [turn("t1")])
    result, out, err = await go(orch, "/model small")
    assert result.code == 1 and out == ""
    assert "--model" in err
    assert not orch.called("send") and not orch.called("run_command")


async def test_a_listed_command_is_run_by_the_route_and_its_notice_is_the_answer() -> None:
    caps = Capabilities(run_command=True)
    orch = ScriptedOrchestrator(ready(caps, slash_commands=(SlashCommand("Compact"),)),
                                commands={"Compact": [Notice("The conversation was compacted.")]})
    result, out, _ = await go(orch, "/compact keep the tests")
    assert result.code == 0 and out == "The conversation was compacted.\n"
    assert [call.args for call in orch.called("run_command")] == [("Compact", "keep the tests")]
    assert not orch.called("send")


async def test_a_listed_command_the_route_cannot_run_is_refused() -> None:
    orch = ScriptedOrchestrator(ready(Capabilities(), slash_commands=(SlashCommand("compact"),)), [turn("t1")])
    result, out, err = await go(orch, "/compact")
    assert result.code == 1 and out == "" and "/compact" in err
    assert not orch.called("send") and not orch.called("run_command")


async def test_a_slash_message_on_a_passthrough_route_is_sent_as_a_message() -> None:
    caps = Capabilities(slash_passthrough=True)
    orch = ScriptedOrchestrator(ready(caps, slash_commands=(SlashCommand("review"),)),
                                [turn("t1", act("message", text="reviewed"))])
    result, out, _ = await go(orch, "/review the diff")
    assert result.code == 0 and out == "reviewed\n"
    assert [call.args[0] for call in orch.called("send")] == ["/review the diff"]


async def test_a_notice_queued_before_the_command_is_not_its_outcome() -> None:
    caps = Capabilities(run_command=True)
    orch = ScriptedOrchestrator(
        ready(caps, slash_commands=(SlashCommand("review"),)),
        notices=["This session was made in another folder."],
        commands={"review": turn("c1", act("message", text="Two problems found.", item_id="m1"))},
    )
    result, out, _ = await go(orch, "/review")
    assert result.code == 0 and out == "Two problems found.\n"


async def test_a_notice_queued_before_a_command_whose_turn_writes_nothing_is_not_printed() -> None:
    caps = Capabilities(run_command=True)
    orch = ScriptedOrchestrator(
        ready(caps, slash_commands=(SlashCommand("compact"),)),
        notices=["This session was made in another folder."],
        commands={"compact": turn("c1", act("command", text="ls", item_id="k1"))},
    )
    result, out, _ = await go(orch, "/compact")
    assert result.code == 0 and out == ""


async def test_a_notice_queued_before_a_command_is_not_taken_for_the_commands_own_notice() -> None:
    caps = Capabilities(run_command=True)
    orch = ScriptedOrchestrator(
        ready(caps, slash_commands=(SlashCommand("cost"),)),
        notices=["This session was made in another folder."],
        commands={"cost": [Notice("Context: 12% used.")]},
    )
    result, out, _ = await go(orch, "/cost")
    assert out == "Context: 12% used.\n"


async def test_a_command_the_agent_turns_down_is_its_line_on_stderr_and_exit_1() -> None:
    caps = Capabilities(run_command=True)
    orch = ScriptedOrchestrator(ready(caps, slash_commands=(SlashCommand("review"),)),
                                commands={"review": [CallFailed("run_command", "Codex refused the review.")]})
    result, out, err = await go(orch, "/review")
    assert result.code == 1 and out == "" and "Codex refused the review." in err


async def test_a_message_the_route_refuses_is_its_line_on_stderr_and_exit_1() -> None:
    orch = ScriptedOrchestrator(ready(), [])  # no turns left: send() raises
    result, out, err = await go(orch)
    assert result.code == 1 and out == "" and "The script has no more turns." in err


# --- approvals -------------------------------------------------------------------------------------------------


def _request(request_id: str, title: str, *kinds: str, **fields: Any) -> ApprovalRequested:
    options = tuple(ApprovalOption(f"{kind}-{n}", kind, kind) for n, kind in enumerate(kinds))  # type: ignore[arg-type]
    return ApprovalRequested(request_id, fields.pop("kind", "command"), title, options, **fields)


async def test_every_approval_is_refused_with_its_first_deny_option_and_the_turn_goes_on() -> None:
    orch = ScriptedOrchestrator(ready(), [turn(
        "t1",
        _request("r1", "Bash command", "allow_once", "deny", "deny"),
        _request("r2", "Which file?", "allow_once", "deny", kind="question"),
        act("message", text="I could not run it."),
    )])
    result, out, err = await go(orch, output_format="json")
    assert result.code == 0
    assert [call.args for call in orch.called("answer")] == [("r1", "deny-1"), ("r2", "deny-1")]
    assert "refused: Bash command" in err and "refused: Which file?" in err
    record = json.loads(out)
    assert record["refused"] == ["Bash command", "Which file?"] and record["result"] == "I could not run it."


async def test_an_approval_with_no_deny_option_stops_the_turn_and_exits_1() -> None:
    orch = ScriptedOrchestrator(ready(), [turn("t1", _request("r1", "Pick one", "allow_once", "other"),
                                               act("message", text="never"))])
    result, out, err = await go(orch)
    assert result.code == 1 and "Pick one" in err
    assert orch.called("interrupt") and not orch.called("answer")
    assert "never" not in out


# --- the answer ------------------------------------------------------------------------------------------------


async def test_the_answer_is_the_last_message_of_the_conversation_only() -> None:
    orch = ScriptedOrchestrator(ready(), [turn(
        "t1",
        act("message", text="Looking.", item_id="m1"),
        act("message", text="The real answer.", item_id="m2"),
        act("message", text="a sub-agent's step", item_id="x1", parent_id="c3"),
        act("thinking", text="thinking aloud", item_id="th1"),
        TaskUpdated("k1", "started", kind="agent", label="explorer", activity=True),
        TaskActivity("k1", StreamEvent("message", text="the task's own message", item_id="m9")),
        TaskUpdated("k1", "finished", kind="agent", label="explorer", activity=True),
    )])
    result, out, _ = await go(orch)
    assert result.code == 0 and out.startswith("The real answer.\n")
    assert "sub-agent's step" not in out and "own message" not in out and "aloud" not in out


async def test_an_answer_sent_only_as_pieces_is_the_pieces_joined() -> None:
    orch = ScriptedOrchestrator(ready(), [turn(
        "t1",
        act("message", text="First."),
        act("message_delta", text="Hel"),
        act("message_delta", text="lo "),
        act("message_delta", text="there."),
    )])
    result, out, _ = await go(orch)
    assert result.code == 0 and out == "Hello there.\n"


# --- waiting ---------------------------------------------------------------------------------------------------


async def test_the_run_waits_for_tasks_and_says_so_once_per_change() -> None:
    orch = ScriptedOrchestrator(ready(), [turn(
        "t1",
        TaskUpdated("k1", "started", kind="agent", label="explorer"),
        TaskUpdated("k2", "started", kind="bridge", label="reviewer", name="pebble"),
        act("message", text="Started two."),
    )])
    run = asyncio.create_task(go(orch))
    await until(lambda: orch.called("send") and orch._turn_task.done())
    await asyncio.sleep(0.1)
    assert not run.done()  # the turn is over and two tasks still run
    orch.push(TaskUpdated("k1", "progress", kind="agent", label="explorer", detail="reading"))
    await asyncio.sleep(0.1)
    orch.push(TaskUpdated("k1", "finished", kind="agent", label="explorer"))
    await asyncio.sleep(0.1)
    assert not run.done()
    orch.push(TaskUpdated("k2", "finished", kind="bridge", label="reviewer", name="pebble"))
    result, out, err = await run
    assert result.code == 0 and out == "Started two.\n"
    waiting = [line for line in err.splitlines() if "waiting for" in line]
    assert len(waiting) == 2
    assert "explorer" in waiting[0] and "pebble" in waiting[0] and "Ctrl+C" in waiting[0]
    assert "explorer" not in waiting[1] and "pebble" in waiting[1]


async def test_a_task_that_ends_with_no_turn_running_is_given_time_to_start_the_agents_turn() -> None:
    orch = ScriptedOrchestrator(ready(), [turn(
        "t1", TaskUpdated("k1", "started", kind="agent", label="tests"), act("message", text="Running the tests."),
    )])
    run = asyncio.create_task(go(orch, settle=3.0))
    await until(lambda: orch.called("send") and orch._turn_task.done())
    await asyncio.sleep(0.05)
    orch.push(TaskUpdated("k1", "finished", kind="agent", label="tests"))
    await asyncio.sleep(0.3)  # Claude Code picks a finished task up a little later, in a turn of its own
    orch.push(TurnStarted("a1", origin="agent"), act("message", text="All 40 tests pass."), TurnEnded("a1"))
    result, out, _ = await run
    assert result.code == 0 and out == "All 40 tests pass.\n"


async def test_sub_agent_answers_follow_the_answer_named_by_a_later_task_update() -> None:
    orch = ScriptedOrchestrator(ready(), [turn(
        "t1", TaskUpdated("k1", "started", kind="agent", label="explorer", activity=True),
        act("message", text="I asked a sub-agent."),
    )])
    run = asyncio.create_task(go(orch))
    await until(lambda: orch.called("send") and orch._turn_task.done())
    # On Codex a sub-agent that outlives its turn ends with its answer and no turn of the main agent follows.
    orch.push(TaskAnswer("k1", "Found it in cli.py.", label="explorer"),
              TaskUpdated("k1", "finished", kind="agent", label="explorer", name="pebble"))
    result, out, _ = await run
    assert result.code == 0
    assert out == "I asked a sub-agent.\n--- Sub-agent pebble (explorer) ---\nFound it in cli.py.\n"


async def test_json_carries_the_sub_agent_answers() -> None:
    orch = ScriptedOrchestrator(ready(), [turn(
        "t1", TaskUpdated("k1", "started", kind="agent", label="explorer", activity=True),
        TaskAnswer("k1", "Found it.", label="explorer"),
        TaskUpdated("k1", "finished", kind="agent", label="explorer", name="pebble"),
        act("message", text="Done."),
    )])
    result, out, _ = await go(orch, output_format="json")
    assert result.code == 0
    assert json.loads(out)["task_answers"] == [
        {"task_id": "k1", "name": "pebble", "label": "explorer", "text": "Found it."}]


# --- ending ----------------------------------------------------------------------------------------------------


async def test_a_turn_that_did_not_complete_is_exit_1_with_its_error() -> None:
    orch = ScriptedOrchestrator(ready(), [turn("t1", act("message", text="Partly."), status="failed",
                                               error="The rate limit was reached.")])
    result, out, err = await go(orch)
    assert result.code == 1 and out == "Partly.\n" and "The rate limit was reached." in err


async def test_a_session_that_ends_before_the_run_is_done_is_exit_1() -> None:
    orch = ScriptedOrchestrator(ready(), [[TurnStarted("t1"), SessionEnded("crashed", 3, "claude exited")]])
    result, _, err = await go(orch)
    assert result.code == 1 and "crashed" in err and "claude exited" in err


async def test_events_that_stop_with_no_session_ended_are_exit_1_not_a_hang() -> None:
    class Stops(ScriptedOrchestrator):
        async def events(self) -> AsyncIterator[Any]:
            async for event in super().events():
                yield event
                if isinstance(event, TurnStarted):
                    return

    orch = Stops(ready(), [turn("t1", act("message", text="x"))], delay=0.5)
    result, _, err = await go(orch)
    assert result.code == 1 and "events stopped" in err


async def test_a_session_that_does_not_end_once_closed_is_waited_for_a_bounded_time() -> None:
    class NeverEnds(ScriptedOrchestrator):
        async def close(self) -> None:
            self.calls.append(type(self.calls[0])("close"))

    orch = NeverEnds(ready(), [turn("t1", act("message", text="Done."))])
    result, out, err = await go(orch, drain=0.2)
    assert result.code == 0 and out == "Done.\n"
    assert "did not end within 0.2 s" in err


async def test_json_is_one_result_object() -> None:
    orch = ScriptedOrchestrator(ready(), [turn(
        "t1", StateChanged(model="bigger"), TaskUpdated("k1", "started", kind="agent", label="tests"),
        act("message", text="Started."), usage={"input_tokens": 10, "output_tokens": 2},
    )])
    run = asyncio.create_task(go(orch, output_format="json", settle=3.0))
    await until(lambda: orch.called("send") and orch._turn_task.done())
    orch.push(TaskUpdated("k1", "finished", kind="agent", label="tests"),
              TurnStarted("a1", origin="agent"), act("message", text="Tests pass."),
              TurnEnded("a1", usage={"input_tokens": 5, "output_tokens": 1}))
    result, out, _ = await run
    assert result.code == 0 and out.endswith("\n") and out.count("\n") == 1
    record = json.loads(out)
    duration = record.pop("duration_s")
    assert isinstance(duration, float) and duration >= 0
    assert record == {
        "type": "result", "status": "completed", "is_error": False, "result": "Tests pass.", "session_id": "s-1",
        "orchestrator": "scripted", "model": "bigger", "error": None, "turns": 2,
        "usage": {"input_tokens": 15, "output_tokens": 3}, "refused": [], "task_answers": [],
    }


async def test_verbose_gives_a_line_per_step_and_notices_only_with_it() -> None:
    def script() -> ScriptedOrchestrator:
        return ScriptedOrchestrator(ready(), [turn(
            "t1",
            act("command", text="uv run pytest -q", item_id="c1"),
            act("tool_call", tool="Read", input={"file_path": "a.py"}, item_id="c2"),
            act("file_edit", tool="Edit", path="src/a.py", item_id="c3"),
            TaskUpdated("k1", "started", kind="agent", label="explorer"),
            TaskUpdated("k1", "finished", kind="agent", label="explorer"),
            act("message", text="Done."),
        )], notices=["This session was made in another folder."])

    result, out, err = await go(script(), verbose=True)
    assert result.code == 0 and out == "Done.\n"
    lines = err.splitlines()
    for line in ("$ uv run pytest -q", "Read", "edit src/a.py", "task started: explorer", "task finished: explorer",
                 "This session was made in another folder.", "turn completed"):
        assert line in lines, line
    result, out, err = await go(script())
    assert result.code == 0 and out == "Done.\n" and err == ""


async def test_ctrl_c_stops_the_turn_closes_the_session_and_gives_130() -> None:
    orch = ScriptedOrchestrator(ready(), [turn("t1", act("message", text="never"))], delay=30)
    run = asyncio.create_task(run_print(orch, SessionOptions(cwd="/work"), "go", out=io.StringIO(),
                                        err=io.StringIO()))
    await until(started(orch))
    await asyncio.sleep(0.05)
    run.cancel()  # what asyncio.run does to the main task on Ctrl+C
    result = await asyncio.wait_for(run, LIMIT)
    assert result.code == 130
    assert orch.called("interrupt") and orch.called("close")

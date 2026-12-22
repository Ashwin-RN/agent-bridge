"""abc's own sub-agents (`chat/agents/manager.py`): a job run on a scripted route, as the window will run it.

Every job here runs on `ScriptedOrchestrator`: no CLI is started and no quota is spent. The model is named as
ROUTE:MODEL, so the picker's own tests (`test_abc_agent_choose.py`) stay apart from these.
"""

from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path
from typing import Any

import pytest

from agent_bridge.chat.agents import manager as manager_module
from agent_bridge.chat.agents import replies
from agent_bridge.chat.agents import wire
from agent_bridge.chat.agents.job import AgentError, StartRequest
from agent_bridge.chat.agents.manager import AgentManager
from agent_bridge.chat.contract import (
    Activity,
    ApprovalClosed,
    ApprovalOption,
    ApprovalRequested,
    Call,
    Capabilities,
    SessionEnded,
    SessionReady,
    SteerDelivered,
    TaskActivity,
    TaskAnswer,
    TaskUpdated,
    TurnEnded,
    TurnStarted,
    UsageUpdated,
    UserMessage,
)
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.stream_events import StreamEvent
from test_surface import _settings

ENDS = ("finished", "failed", "stopped")
DENY = ApprovalOption("no", "No", "deny")
ALLOW = ApprovalOption("yes", "Yes", "allow_once")


def ready(mode: str, *, steer: bool = False) -> SessionReady:
    return SessionReady(session_id="s-1", model="opus", effort=None, mode=mode, cwd=".",
                        capabilities=Capabilities(steer=steer), orchestrator="scripted")


def turn(tid: str, text: str, *steps: StreamEvent, tokens: dict[str, int] | None = None) -> list[Any]:
    events: list[Any] = [TurnStarted(tid), *(Activity(step) for step in steps),
                         Activity(StreamEvent("message", text=text, item_id=f"{tid}-m"))]
    if tokens:
        events.append(UsageUpdated(tokens=tokens))
    return [*events, TurnEnded(tid)]


class Routes:
    """The `make_orchestrator` of a test: scripted sessions handed out per route, in order."""

    def __init__(self, **scripts: list[Any]) -> None:
        self.scripts = {route: list(items) for route, items in scripts.items()}
        self.made: list[tuple[str, Any]] = []

    def __call__(self, route: str) -> Any:
        if not self.scripts.get(route):
            raise AgentError(f"{route} is not on this PC")
        made = self.scripts[route].pop(0)
        self.made.append((route, made))
        return made


def make_manager(tmp_path: Path, routes: Routes, events: list[Any], **kwargs: Any) -> AgentManager:
    return AgentManager(events.append, cwd=str(tmp_path), make_orchestrator=routes,
                        routes_run=("claude", "codex", "agy", "nvidia"), state_dir=tmp_path / "state",
                        settings=_settings(tmp_path), **kwargs)


def files(tmp_path: Path, **sizes: int) -> list[str]:
    out = []
    for name, lines in sizes.items():
        path = tmp_path / f"{name}.py"
        path.write_text("".join(f"{name}, line {n}\n" for n in range(lines)), encoding="utf-8")
        out.append(str(path))
    return out


def request(tmp_path: Path, **given: Any) -> StartRequest:
    base: dict[str, Any] = {"kind": "review", "size": "normal", "name": "check", "brief": "Review it.",
                            "model": "claude:opus", "cwd": str(tmp_path)}
    return StartRequest(**{**base, **given})


def check_rule_14(events: list[Any], task_id: str) -> None:
    """Contract rule 14, for one task: steps and one answer only inside a run, the answer last before the run's end."""
    mine = [e for e in events if getattr(e, "task_id", None) == task_id]
    assert mine and isinstance(mine[0], TaskUpdated)
    open_run, answered = False, False
    for event in mine:
        if isinstance(event, TaskUpdated):
            assert event.kind == "agent" and event.activity
            if event.state in ENDS:
                assert open_run
                open_run = False
            elif not open_run:
                open_run, answered = True, False
        elif isinstance(event, TaskActivity):
            assert open_run and not answered
        elif isinstance(event, TaskAnswer):
            assert open_run and not answered
            answered = True
    assert not any(type(e).__name__ in ("Activity", "ApprovalRequested", "TurnStarted") for e in events)


async def settle(manager: AgentManager, job_id: str, seconds: float = 5.0) -> str:
    text, _ = replies.read(await manager.settle(job_id, seconds))
    return text


async def test_a_job_runs_on_its_own_session_and_gives_the_window_its_events(tmp_path: Path) -> None:
    given = files(tmp_path, a=30, b=10, c=5)
    route = ScriptedOrchestrator(ready("dontAsk"), [turn(
        "t1", "The answer is 42.",
        StreamEvent("tool_call", tool="Read", input={"file_path": given[0], "offset": 1, "limit": 20}, item_id="r1"),
        StreamEvent("tool_result", item_id="r1", output="".join(f"{n + 1:>6}→a, line {n}\n" for n in range(20))),
        StreamEvent("command", text="cat b.py", item_id="k1"),
        StreamEvent("command_result", text="cat b.py", item_id="k1", exit_code=0,
                    output=Path(given[1]).read_text(encoding="utf-8")),
        tokens={"input_tokens": 1200, "output_tokens": 80})])
    events: list[Any] = []
    manager = make_manager(tmp_path, Routes(claude=[route]), events)
    job = await manager.start(request(tmp_path, files=tuple(given)))
    text = await settle(manager, job.id)

    options = route.called("start")[0].args[0]
    assert options.mode == "dontAsk" and "--disallowedTools" in options.extra_args and "Edit" in options.extra_args
    assert options.cwd == str(tmp_path) and options.model == "opus"
    sent = route.called("send")[0].args[0]
    assert sent.startswith("Review it.") and "c.py (5 lines)" in sent
    check_rule_14(events, job.id)
    answers = [e for e in events if isinstance(e, TaskAnswer)]
    assert [a.text for a in answers] == ["The answer is 42."] and answers[0].name == "check"
    last = [e for e in events if isinstance(e, TaskUpdated)][-1]
    assert last.state == "finished" and last.usage == {"input_tokens": 1200, "output_tokens": 80}
    assert last.model == "opus" and last.backend == "claude"
    steps = [e.event for e in events if isinstance(e, TaskActivity)]
    assert steps[0] == UserMessage("Review it.") and len(steps) == 6  # the brief as the lead wrote it, then the steps
    assert "given 3 files, 45 lines; 30 lines came up" in text
    assert "In part: a.py (20 of 30 lines). Not at all: c.py." in text
    assert "The answer is 42." in text and "ended (finished" in text
    saved = Path(job.answer_path or "")
    assert saved.is_file() and saved.is_relative_to(tmp_path / "state") and "42" in saved.read_text(encoding="utf-8")
    await manager.close()


async def test_a_read_job_refuses_what_its_agent_asks_and_the_host_never_sees_it(tmp_path: Path) -> None:
    ask = ApprovalRequested("q1", "command", "Run rm -rf build", (ALLOW, DENY))
    route = ScriptedOrchestrator(ready("dontAsk"), [[TurnStarted("t1"), ask,
                                                      Activity(StreamEvent("message", text="Done.", item_id="m")),
                                                      TurnEnded("t1")]])
    asked: list[Any] = []
    events: list[Any] = []
    manager = make_manager(tmp_path, Routes(claude=[route]), events, on_approval=lambda *a: asked.append(a))
    job = await manager.start(request(tmp_path))
    text = await settle(manager, job.id)
    assert [call.args for call in route.called("answer")] == [("q1", "no")]
    assert asked == [] and "Refused for the job: Run rm -rf build" in text and "ended (finished" in text
    check_rule_14(events, job.id)
    await manager.close()


async def test_an_edit_job_asks_the_owner_through_the_host(tmp_path: Path) -> None:
    ask = ApprovalRequested("q1", "command", "Run make", (ALLOW, DENY))
    route = ScriptedOrchestrator(ready("acceptEdits"), [[TurnStarted("t1"), ask,
                                                          Activity(StreamEvent("message", text="Built.", item_id="m")),
                                                          TurnEnded("t1")]])
    asked: list[Any] = []
    events: list[Any] = []
    manager = make_manager(tmp_path, Routes(claude=[route]), events, on_approval=lambda *a: asked.append(a))
    job = await manager.start(request(tmp_path, mode="edit", kind="build"))
    waiting = await settle(manager, job.id)
    assert route.called("start")[0].args[0].mode == "acceptEdits"
    assert asked and asked[0][0] == job.id and asked[0][1] is ask
    assert "waiting for an answer" in waiting and "Waiting for the owner to answer: Run make" in waiting
    listing, _ = replies.listing(manager.jobs.values())
    assert "waiting for an answer" in listing
    await manager.answer(job.id, "q1", "yes")
    await manager._wait(job, lambda: job.state == "ended", 5)
    done = await settle(manager, job.id)
    assert [call.args for call in route.called("answer")] == [("q1", "yes")]
    assert isinstance(asked[-1][1], ApprovalClosed) and "Built." in done
    await manager.close()


async def test_a_session_in_another_mode_than_asked_never_gets_the_brief(tmp_path: Path) -> None:
    route = ScriptedOrchestrator(ready("bypassPermissions"), [turn("t1", "x")])
    events: list[Any] = []
    manager = make_manager(tmp_path, Routes(claude=[route]), events)
    job = await manager.start(request(tmp_path))
    text = await settle(manager, job.id)
    assert route.called("send") == [] and "ended (failed" in text and "'bypassPermissions'" in text
    assert route.called("close")
    check_rule_14(events, job.id)
    await manager.close()


async def test_tell_steers_into_a_running_turn(tmp_path: Path) -> None:
    route = ScriptedOrchestrator(ready("dontAsk", steer=True), [turn("t1", "First.")], delay=0.3)
    manager = make_manager(tmp_path, Routes(claude=[route]), [])
    job = await manager.start(request(tmp_path))
    await manager._wait(job, lambda: job.turn_open, 5)
    told = asyncio.ensure_future(manager.tell(job.id, "Also check b."))
    await asyncio.sleep(0.05)
    route.push(SteerDelivered(f"{job.id}-m1"))
    line, plain = await told
    assert "Delivered" in line and plain
    assert [call.args[1] for call in route.called("steer")] == ["Also check b."]
    await manager.close()


async def test_tell_keeps_a_message_for_a_route_that_cannot_steer_and_sends_it_next(tmp_path: Path) -> None:
    route = ScriptedOrchestrator(ready("dontAsk"), [turn("t1", "First."), turn("t2", "Second.")], delay=0.3)
    events: list[Any] = []
    manager = make_manager(tmp_path, Routes(claude=[route]), events)
    job = await manager.start(request(tmp_path))
    await manager._wait(job, lambda: job.turn_open, 5)
    line, plain = await manager.tell(job.id, "Then look at c.")
    assert line.startswith("Kept") and "next message" in line and not plain
    await manager._wait(job, lambda: job.run == 2 and job.state == "ended", 10)
    assert [call.args[0] for call in route.called("send")][1] == "Then look at c."
    assert [e.text for e in events if isinstance(e, TaskAnswer)] == ["First.", "Second."]
    check_rule_14(events, job.id)
    await manager.close()


async def test_tell_to_an_ended_job_is_a_follow_up_on_the_same_session(tmp_path: Path) -> None:
    route = ScriptedOrchestrator(ready("dontAsk"), [turn("t1", "First."), turn("t2", "More.")])
    events: list[Any] = []
    routes = Routes(claude=[route])
    manager = make_manager(tmp_path, routes, events)
    job = await manager.start(request(tmp_path))
    await settle(manager, job.id)
    line, plain = await manager.tell(job.id, "Go on.")
    assert "follow-up" in line and "run 2" in line and plain
    text = await settle(manager, job.id)
    assert len(routes.made) == 1 and "More." in text and "run 2" in text
    states = [e.state for e in events if isinstance(e, TaskUpdated)]
    assert states.count("started") == 2 and states.count("finished") == 2
    check_rule_14(events, job.id)
    await manager.close()


async def test_stop_ends_the_job_and_close_leaves_no_session(tmp_path: Path) -> None:
    slow = [TurnStarted("t1"), Activity(StreamEvent("thinking", text="..."))] + [
        Activity(StreamEvent("tool_call", tool="Read", input={"file_path": "x"}, item_id=f"r{n}")) for n in range(50)]
    one = ScriptedOrchestrator(ready("dontAsk"), [slow], delay=0.1)
    two = ScriptedOrchestrator(ready("dontAsk"), [turn("t1", "ok")])
    events: list[Any] = []
    manager = make_manager(tmp_path, Routes(claude=[one, two]), events)
    first = await manager.start(request(tmp_path, name="slow"))
    second = await manager.start(request(tmp_path, name="quick"))
    await settle(manager, second.id)
    await manager._wait(first, lambda: first.turn_open, 5)
    line = await manager.stop(first.id)
    assert "Stopped" in line and first.outcome == "stopped" and one.called("interrupt") and one.called("close")
    assert not two.called("close")  # an ended job's session stays open for follow-ups until the window closes
    await manager.close()
    assert two.called("close") and all(job.session_over for job in manager.jobs.values())
    check_rule_14(events, first.id)
    check_rule_14(events, second.id)


async def test_jobs_over_the_running_limit_wait_their_turn(tmp_path: Path) -> None:
    one = ScriptedOrchestrator(ready("dontAsk"), [turn("t1", "one")], delay=0.2)
    two = ScriptedOrchestrator(ready("dontAsk"), [turn("t1", "two")])
    manager = make_manager(tmp_path, Routes(claude=[one, two]), [], max_running=1)
    first = await manager.start(request(tmp_path))
    second = await manager.start(request(tmp_path))
    assert second.state == "queued" and "Queued" in replies.started(second, manager.max_running)[0]
    assert "two" in await settle(manager, second.id, 10)
    assert first.state == "ended"
    await manager.close()


async def test_a_picked_model_that_does_not_start_hands_the_job_on(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                   ) -> None:
    from agent_bridge.chat.agents import choose as choosing

    picks = iter([choosing.Chosen("codex", "luna", "GPT-6 Luna", "low", "review job: cheapest"),
                  choosing.Chosen("claude", "opus", "Opus 5.5", "high", "review job: next")])
    monkeypatch.setattr(manager_module, "choose", lambda *a, **k: next(picks))
    dead = ScriptedOrchestrator(ready("plan"))
    dead.start = _fail_to_start(dead)  # type: ignore[method-assign]
    good = ScriptedOrchestrator(ready("dontAsk"), [turn("t1", "Reviewed.")])
    events: list[Any] = []
    manager = make_manager(tmp_path, Routes(codex=[dead], claude=[good]), events)
    job = await manager.start(request(tmp_path, model=None))
    text = await settle(manager, job.id)
    assert "Reviewed." in text and "Opus 5.5" in text and "GPT-6 Luna did not start" in text
    check_rule_14(events, job.id)
    await manager.close()


async def test_a_named_model_that_does_not_start_fails_the_job(tmp_path: Path) -> None:
    dead = ScriptedOrchestrator(ready("dontAsk"))
    dead.start = _fail_to_start(dead)  # type: ignore[method-assign]
    events: list[Any] = []
    manager = make_manager(tmp_path, Routes(claude=[dead]), events)
    job = await manager.start(request(tmp_path))
    text = await settle(manager, job.id)
    assert "ended (failed: Claude Code did not start: not signed in" in text
    check_rule_14(events, job.id)
    await manager.close()


def _fail_to_start(route: ScriptedOrchestrator) -> Any:
    async def start(options: Any) -> None:
        route._queue.put_nowait(SessionEnded("failed_to_start", error="not signed in"))

    return start


async def test_a_job_gets_no_way_back_to_the_window(tmp_path: Path) -> None:
    from agent_bridge.chat import codex as codex_route
    from agent_bridge.chat.agents import client

    route = ScriptedOrchestrator(ready("dontAsk"), [turn("t1", "ok")])
    manager = make_manager(tmp_path, Routes(claude=[route]), [])
    await manager.open()
    lead = manager.lead_env("claude")
    assert lead[wire.ADDR_ENV].startswith("tcp:127.0.0.1:") and len(lead[wire.TOKEN_ENV]) >= 32
    job = await manager.start(request(tmp_path))
    await settle(manager, job.id)
    options = route.called("start")[0].args[0]
    # abc's own environment holding the lead's (abc started from a lead's shell): the job's process still has none
    child = codex_route.child_env({**os.environ, **lead}, options.env)
    assert wire.ADDR_ENV not in child and wire.TOKEN_ENV not in child and child[wire.JOB_ENV] == manager.job_key(job)
    out: list[str] = []

    class Sink:
        def write(self, text: str) -> None:
            out.append(text)

    code = await asyncio.to_thread(client.main, ["list"], environ=child, stdout=Sink(), stderr=Sink())
    assert code == 1 and "a job cannot start or manage jobs" in "".join(out)
    await manager.close()


async def test_a_wrong_request_is_refused_with_a_line(tmp_path: Path) -> None:
    manager = make_manager(tmp_path, Routes(), [])
    with pytest.raises(AgentError, match="no job 'a9'"):
        manager.job("a9")
    with pytest.raises(AgentError, match="--kind is one of"):
        await manager.start(request(tmp_path, kind="cooking"))
    with pytest.raises(AgentError, match="--name"):
        await manager.start(request(tmp_path, name="   "))
    assert manager.jobs == {}
    await manager.close()


async def test_a_job_stopped_before_its_route_is_made_never_makes_it(tmp_path: Path) -> None:
    route = ScriptedOrchestrator(ready("dontAsk"), [turn("t1", "ok")])
    events: list[Any] = []
    routes = Routes(claude=[route])
    manager = make_manager(tmp_path, routes, events)
    job = await manager.start(request(tmp_path))
    await manager.stop(job.id)  # nothing awaited between: the job's pump has not run yet
    assert routes.made == [] and route.called("start") == []
    assert job.outcome == "stopped" and job.session_over
    check_rule_14(events, job.id)
    await manager.close()


class SlowStart(ScriptedOrchestrator):
    """A route whose start takes a while, and whose close before its start is done has nothing to close yet."""

    started = False

    async def start(self, options: Any) -> None:
        await asyncio.sleep(0.3)
        await super().start(options)
        self.started = True

    async def close(self) -> None:
        if not self.started:
            self.calls.append(Call("close"))
            return
        await super().close()


async def test_a_job_stopped_while_its_route_starts_is_closed_and_never_briefed(tmp_path: Path) -> None:
    route = SlowStart(ready("dontAsk"), [turn("t1", "ok")])
    events: list[Any] = []
    manager = make_manager(tmp_path, Routes(claude=[route]), events)
    job = await manager.start(request(tmp_path))
    await asyncio.sleep(0.1)  # its route is being started
    await manager.stop(job.id)
    assert route.called("start") and len(route.called("close")) >= 2 and route.called("send") == []
    assert job.outcome == "stopped" and job.session_over
    check_rule_14(events, job.id)
    await manager.close()


async def test_a_read_job_on_claude_code_cannot_write_by_the_flags_the_route_builds(tmp_path: Path) -> None:
    from agent_bridge.chat import claude as claude_route
    from agent_bridge.chat.agents import routes

    for left_out in (frozenset(), frozenset({"connectors", "mcp"})):
        options = routes.job_options(None, route="claude", mode="read", cwd=str(tmp_path), model="opus", effort=None,
                                     job_id="a1", settings=_settings(tmp_path))
        args = claude_route.build_args(options.__class__(**{**options.__dict__, "left_out": left_out}))
        assert args[args.index("--permission-mode") + 1] == "dontAsk" and "--strict-mcp-config" in args
        denied = " ".join(arg for arg in args if "disallowedTools" in arg or arg in ("Write", "Edit", "NotebookEdit"))
        assert all(tool in denied for tool in ("Write", "Edit", "NotebookEdit")), args


async def test_a_job_is_not_handed_keys_that_would_bill_by_use(tmp_path: Path) -> None:
    from agent_bridge.chat import claude as claude_route
    from agent_bridge.chat import codex as codex_route
    from agent_bridge.chat.agents import routes
    from agent_bridge.nesting import ENV_PARENT_JOB

    outer = {**os.environ, "CODEX_API_KEY": "sk-1", "ANTHROPIC_API_KEY": "sk-2", "NVIDIA_API_KEY": "nv-3"}
    settings = _settings(tmp_path)
    for route in ("codex", "claude", "nvidia"):
        extra = routes.job_env(None, "a1", route=route, settings=settings, environ=outer)
        child = (claude_route.host_env if route == "claude" else codex_route.child_env)(outer, extra)
        assert "CODEX_API_KEY" not in child and "ANTHROPIC_API_KEY" not in child, route
        assert child.get("NVIDIA_API_KEY") == ("nv-3" if route == "nvidia" else None), route
        assert child[ENV_PARENT_JOB] == "abc-a1"


@pytest.mark.parametrize(("route", "mode", "brief", "told"), [
    ("codex", "read", 'Search the web. Read pages with `abc page URL "question"`.', True),
    ("claude", "read", 'Search the web. Read pages with `abc page URL "question"`.', True),
    ("claude", "edit", 'Search the web. Read pages with `abc page URL "question"`.', False),
    ("codex", "read", "Search the web.", False)])
async def test_a_job_told_to_run_abc_page_where_it_cannot_is_told_so(tmp_path, route, mode, brief, told) -> None:
    session = ScriptedOrchestrator(ready({"claude": {"read": "dontAsk", "edit": "acceptEdits"}, "codex": {"read": "read-only"}}[
        route][mode]), [turn("t1", "Done.")])
    events: list[Any] = []
    manager = make_manager(tmp_path, Routes(**{route: [session]}), events)
    model = {"claude": "claude:opus", "codex": "codex:gpt-6.3-astra"}[route]
    job = await manager.start(request(tmp_path, mode=mode, kind="build" if mode == "edit" else "look-up", brief=brief, model=model))
    await settle(manager, job.id)
    [call] = session.called("send")
    assert call.args[0].startswith(brief) and ("does not run in this job" in call.args[0]) is told
    assert [e.event.text for e in events if isinstance(e, TaskActivity) and isinstance(e.event, UserMessage)] == [brief]
    await manager.close()


async def test_an_answer_as_long_as_a_researchers_comes_whole_on_the_first_read(tmp_path: Path) -> None:
    # Jobs' answers in the research runs of 2026-12-22 had about 2,000 to 5,500 characters.
    report = "\n".join(f"finding {n}: " + "x" * 60 for n in range(75))
    manager = make_manager(tmp_path, Routes(claude=[ScriptedOrchestrator(ready("dontAsk"), [turn("t1", report)])]), [])
    job = await manager.start(request(tmp_path))
    first = await settle(manager, job.id)
    assert report in first and "more characters" not in first
    await manager.close()


async def test_a_long_answer_is_given_in_parts(tmp_path: Path) -> None:
    long = "\n".join(f"finding {n}: " + "x" * 60 for n in range(1000))
    route = ScriptedOrchestrator(ready("dontAsk"), [turn("t1", long)])
    manager = make_manager(tmp_path, Routes(claude=[route]), [])
    job = await manager.start(request(tmp_path))
    short = await settle(manager, job.id)
    assert "finding 0:" in short and "finding 999" not in short and f"abc agent read {job.id} --full" in short
    assert str(job.answer_path) in short
    whole, data = replies.read(job, full=True)
    assert data["answer"] == long[:replies.FULL_MOST] and data["next_offset"] == replies.FULL_MOST
    rest, data = replies.read(job, offset=replies.FULL_MOST)
    assert data["answer"] == long[replies.FULL_MOST:] and data["next_offset"] is None
    assert Path(job.answer_path or "").read_text(encoding="utf-8").rstrip().endswith("finding 999: " + "x" * 60)
    await manager.close()


async def test_a_steered_message_the_route_returns_goes_as_the_next_one(tmp_path: Path) -> None:
    from agent_bridge.chat.contract import SteerReturned

    route = ScriptedOrchestrator(ready("dontAsk", steer=True), [turn("t1", "First."), turn("t2", "Second.")],
                                 delay=0.3)
    events: list[Any] = []
    manager = make_manager(tmp_path, Routes(claude=[route]), events)
    job = await manager.start(request(tmp_path))
    await manager._wait(job, lambda: job.turn_open, 5)
    told = asyncio.ensure_future(manager.tell(job.id, "Late note."))
    await asyncio.sleep(0.05)
    route.push(SteerReturned(f"{job.id}-m1", "no_turn"))
    assert "goes as the next message" in (await told)[0]
    await manager._wait(job, lambda: job.run == 2 and job.state == "ended", 10)
    assert [call.args[0] for call in route.called("send")][1] == "Late note."
    check_rule_14(events, job.id)
    await manager.close()


class SendsNow(ScriptedOrchestrator):
    async def send_now(self, message_id: str, text: str, attachments: Any = ()) -> None:
        self.calls.append(Call("send_now", (message_id, text)))
        self.push(SteerDelivered(message_id))


async def test_tell_uses_send_now_on_a_route_that_offers_it(tmp_path: Path) -> None:
    caps = Capabilities(send_now=True)
    route = SendsNow(SessionReady("s-1", "opus", None, "dontAsk", ".", caps), [turn("t1", "First.")], delay=0.3)
    manager = make_manager(tmp_path, Routes(claude=[route]), [])
    job = await manager.start(request(tmp_path))
    await manager._wait(job, lambda: job.turn_open, 5)
    assert "Delivered" in (await manager.tell(job.id, "Now."))[0]
    assert [call.args for call in route.called("send_now")] == [(f"{job.id}-m1", "Now.")]
    await manager.close()


async def test_an_agy_read_job_is_told_it_is_read_only_before_its_brief(tmp_path: Path) -> None:
    from agent_bridge.backends.agy import AGY_READ_ONLY_GUARD

    route = ScriptedOrchestrator(ready("default"), [turn("t1", "ok")])
    manager = make_manager(tmp_path, Routes(agy=[route]), [])
    job = await manager.start(request(tmp_path, model="agy:gemini-4-neon"))
    await settle(manager, job.id)
    assert route.called("start")[0].args[0].mode == "default"
    assert route.called("send")[0].args[0] == AGY_READ_ONLY_GUARD + "Review it."
    await manager.close()


async def test_a_turn_the_jobs_agent_starts_by_itself_is_a_run_of_its_own(tmp_path: Path) -> None:
    route = ScriptedOrchestrator(ready("dontAsk"), [turn("t1", "First.")])
    events: list[Any] = []
    manager = make_manager(tmp_path, Routes(claude=[route]), events)
    job = await manager.start(request(tmp_path))
    await settle(manager, job.id)
    route.push(TurnStarted("t9", origin="agent"), Activity(StreamEvent("message", text="A task of mine ended.",
                                                                         item_id="x")), TurnEnded("t9"))
    await manager._wait(job, lambda: job.run == 2 and job.state == "ended", 5)
    assert [e.text for e in events if isinstance(e, TaskAnswer)] == ["First.", "A task of mine ended."]
    check_rule_14(events, job.id)
    await manager.close()


def resumable(mode: str = "dontAsk") -> SessionReady:
    return SessionReady(session_id="s-1", model="opus", effort=None, mode=mode, cwd=".",
                        capabilities=Capabilities(resume=True), orchestrator="scripted")


async def test_an_idle_session_is_closed_and_a_message_reopens_it_by_resume(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(manager_module, "IDLE_SECONDS", 0.2)
    first = ScriptedOrchestrator(resumable(), [turn("t1", "First answer.")])
    again = ScriptedOrchestrator(resumable(), [turn("t2", "Second answer.")])
    events: list[Any] = []
    manager = make_manager(tmp_path, Routes(claude=[first, again]), events)
    job = await manager.start(request(tmp_path))
    await manager._wait(job, lambda: job.session_over, 5)
    assert first.called("close") and job.rested and "reopens on a message" in replies.listing([job])[0]
    reply, _ = await manager.tell(job.id, "And the rest?")
    assert "reopens it (Claude Code resume)" in reply
    text = await settle(manager, job.id)
    assert "Second answer." in text and "run 2" in text
    options = again.called("start")[0].args[0]
    assert options.resume == "s-1" and [c.args[0] for c in again.called("send")] == ["And the rest?"]
    check_rule_14(events, job.id)
    await manager.close()


async def test_past_the_most_idle_sessions_the_one_idle_longest_is_closed(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(manager_module, "MAX_IDLE", 1)
    one = ScriptedOrchestrator(resumable(), [turn("t1", "One.")])
    two = ScriptedOrchestrator(resumable(), [turn("t1", "Two.")])
    manager = make_manager(tmp_path, Routes(claude=[one, two]), [])
    first = await manager.start(request(tmp_path))
    await settle(manager, first.id)
    assert not first.session_over
    second = await manager.start(request(tmp_path, name="other"))
    await settle(manager, second.id)
    await manager._wait(first, lambda: first.session_over, 5)
    assert first.rested and one.called("close") and not second.session_over and not two.called("close")
    await manager.close()


async def test_an_idle_closed_session_a_route_cannot_reopen_refuses_messages(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(manager_module, "IDLE_SECONDS", 0.1)
    route = ScriptedOrchestrator(ready("dontAsk"), [turn("t1", "Done.")])
    manager = make_manager(tmp_path, Routes(claude=[route]), [])
    job = await manager.start(request(tmp_path))
    await manager._wait(job, lambda: job.session_over, 5)
    with pytest.raises(AgentError, match="cannot reopen it"):
        await manager.tell(job.id, "More?")
    await manager.close()


async def test_answers_older_than_the_days_kept_are_deleted_when_a_window_opens(tmp_path: Path) -> None:
    root = tmp_path / "state" / "chat" / "agents"
    old, new = root / "w-old" / "a1-1.md", root / "w-new" / "a1-1.md"
    for path in (old, new):
        path.parent.mkdir(parents=True)
        path.write_text("answer", encoding="utf-8")
    long_ago = time.time() - (manager_module.KEEP_DAYS + 1) * 86_400
    os.utime(old, (long_ago, long_ago))
    manager = make_manager(tmp_path, Routes(), [])
    await manager.open()
    assert not old.exists() and not old.parent.exists() and new.exists()
    await manager.close()


async def test_a_fault_of_abc_s_own_fails_the_job_by_name_and_closes_its_session(tmp_path: Path) -> None:
    def broken(job_id: str, event: Any) -> None:
        raise LookupError("the host's table is gone")

    asks = ApprovalRequested("r1", "command", "Run tests", options=(ALLOW, DENY))
    route = ScriptedOrchestrator(ready("acceptEdits"), [[TurnStarted("t1"), asks, TurnEnded("t1")]])
    events: list[Any] = []
    manager = make_manager(tmp_path, Routes(claude=[route]), events, on_approval=broken)
    job = await manager.start(request(tmp_path, mode="edit"))
    text = await settle(manager, job.id)
    assert "failed: abc could not run the job: LookupError: the host's table is gone" in text
    assert route.called("close")
    check_rule_14(events, job.id)
    await manager.close()


async def test_a_read_job_on_codex_runs_read_only_without_the_bridge(tmp_path: Path) -> None:
    route = ScriptedOrchestrator(ready("read-only"), [turn("t1", "Read.")])
    manager = make_manager(tmp_path, Routes(codex=[route]), [])
    job = await manager.start(request(tmp_path, model="codex:luna"))
    assert "Read." in await settle(manager, job.id)
    options = route.called("start")[0].args[0]
    assert options.mode == "read-only" and options.bridge_server is False
    await manager.close()


async def test_a_fault_as_a_run_ends_is_told_as_a_failed_run(tmp_path: Path) -> None:
    events: list[Any] = []

    def emit(event: Any) -> None:
        if isinstance(event, TaskAnswer):
            raise LookupError("the window's list is gone")
        events.append(event)

    route = ScriptedOrchestrator(ready("dontAsk"), [turn("t1", "Done.")])
    manager = AgentManager(emit, cwd=str(tmp_path), make_orchestrator=Routes(claude=[route]),
                           routes_run=("claude",), state_dir=tmp_path / "state", settings=_settings(tmp_path))
    job = await manager.start(request(tmp_path))
    text = await settle(manager, job.id)
    assert "failed: abc could not run the job: LookupError: the window's list is gone" in text
    assert [e.state for e in events if isinstance(e, TaskUpdated)][-1] == "failed" and route.called("close")
    check_rule_14(events, job.id)
    await manager.close()


async def test_a_session_that_does_not_reopen_fails_the_message_s_run(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(manager_module, "IDLE_SECONDS", 0.1)
    first = ScriptedOrchestrator(resumable(), [turn("t1", "First answer.")])
    dead = ScriptedOrchestrator(resumable())
    dead.start = _fail_to_start(dead)  # type: ignore[method-assign]
    events: list[Any] = []
    manager = make_manager(tmp_path, Routes(claude=[first, dead]), events)
    job = await manager.start(request(tmp_path))
    await manager._wait(job, lambda: job.session_over, 5)
    await manager.tell(job.id, "More?")
    await manager._wait(job, lambda: job.session_over and job.state == "ended", 5)
    text, _ = replies.read(job)
    assert "run 2" in text and "Claude Code could not reopen its session: not signed in" in text
    check_rule_14(events, job.id)
    await manager.close()


@pytest.mark.parametrize(("usage", "line"), [
    # Codex (and NVIDIA through it): `inputTokens` holds the cached ones, `totalTokens` is input and output
    ({"totalTokens": 17229, "inputTokens": 17139, "cachedInputTokens": 13952, "cacheWriteInputTokens": 0,
      "outputTokens": 90, "reasoningOutputTokens": 0}, "Tokens: 17,229, 13,952 of them from the cache."),
    # Claude Code: `input_tokens` leaves out the cache's reads and writes, and there is no total
    ({"input_tokens": 12, "cache_creation_input_tokens": 3000, "cache_read_input_tokens": 31200, "output_tokens": 600},
     "Tokens: 34,812, 31,200 of them from the cache."),
    # agy: `totalTokens` holds `cachedReadTokens` beside `inputTokens`
    ({"inputTokens": 12498, "outputTokens": 130, "cachedReadTokens": 8265, "cachedWriteTokens": 0, "thoughtTokens": 72,
      "totalTokens": 20893}, "Tokens: 20,893, 8,265 of them from the cache."),
    ({"input_tokens": 1200, "output_tokens": 80}, "Tokens: 1,280."),  # nothing from the cache: not said
])
async def test_read_gives_the_tokens_as_one_figure_and_the_cache_s_part(tmp_path: Path, usage: dict[str, int],
                                                                         line: str) -> None:
    route = ScriptedOrchestrator(ready("dontAsk"), [turn("t1", "Done.", tokens=usage)])
    manager = make_manager(tmp_path, Routes(claude=[route]), [])
    job = await manager.start(request(tmp_path))
    text = await settle(manager, job.id)
    assert [one for one in text.splitlines() if one.startswith("Tokens:")] == [line]
    await manager.close()


async def test_a_job_is_started_only_from_the_windows_folder(tmp_path: Path) -> None:
    """A relative path in a command is read against the window's folder when it is let through without a question."""
    here, elsewhere = tmp_path / "here", tmp_path / "elsewhere"
    (here / "sub").mkdir(parents=True)
    elsewhere.mkdir()
    manager = make_manager(here, Routes(claude=[ScriptedOrchestrator(ready("dontAsk"), [turn("t1", "Done.")])]), [])
    with pytest.raises(AgentError, match="from the window's folder"):
        await manager.start(request(elsewhere, cwd=str(elsewhere)))
    assert (await manager.start(request(here, cwd=str(here / "sub")))).cwd == str(here / "sub")
    await manager.close()


async def test_a_job_whose_session_is_gone_says_it_takes_no_messages(tmp_path: Path) -> None:
    events: list[Any] = []
    route = ScriptedOrchestrator(ready("dontAsk"), [turn("t1", "Done.")], delay=0.3)
    manager = make_manager(tmp_path, Routes(claude=[route]), events)
    job = await manager.start(request(tmp_path))
    await manager._wait(job, lambda: job.turn_open, 5)
    route.push(SessionEnded("crashed", error="gone"))
    await settle(manager, job.id)
    last = [e for e in events if isinstance(e, TaskUpdated)][-1]
    assert last.state == "failed" and not last.messages and job.idle_timer is None
    await manager.close()

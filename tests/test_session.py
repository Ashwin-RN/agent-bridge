"""The conversation behind abc's window (`session.py`), against `ScriptedOrchestrator`: what the window is told and
what goes to the agent, for what the user does. No real CLI is started."""

import asyncio
import dataclasses
import sys
import threading
import types

import pytest

from agent_bridge.chat import follow, fresh, handing, handover, images, launches, session as session_mod
from agent_bridge.chat.contract import (
    Activity, ApprovalOption, ApprovalRequested, Capabilities, CallFailed, Cleared, GivenBack, ImageAttachment,
    McpChangeReady, ModelChoice, Notice, OrchestratorError, SessionEnded, SessionInfo, SessionList, SessionOptions,
    SessionReady, SteerDelivered, SteerReturned, TaskUpdated, TurnEnded, TurnStarted, UserMessage, Waiting, Working)
from agent_bridge.chat.history import History
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.chat.session import Agent, Session
from agent_bridge.chat.settings import Settings
from agent_bridge.stream_events import StreamEvent

CAPS = Capabilities(models=(ModelChoice("m", "Model", efforts=("low", "high")),), switch_model=True,
                    switch_effort=True, images=True)
READY = SessionReady("s1", "m", "high", "default", "C:/work", CAPS, orchestrator="x")


def ready(**caps):
    return SessionReady("s1", "m", "high", "default", "C:/work", Capabilities(**{**vars(CAPS), **caps}),
                        orchestrator="x")


def turn(name="t", *between):
    return [TurnStarted(name), *between, TurnEnded(name)]


class Starter:
    """The command line's side, played: each name gives the orchestrators it starts, in turn."""

    def __init__(self, cwd, chosen=True, saved=None, fallback=None, notices=(), **made):
        self.cwd, self.names, self.chosen = str(cwd), ("claude", "codex"), chosen
        self.made = {name: list(value) for name, value in made.items()}
        self.saved, self.fallback, self.notices = saved or {}, fallback, tuple(notices)
        self.opened, self.again_for = [], []

    def open(self, agent, **asked):
        self.opened.append((agent, asked))
        orchestrator = self.made[agent].pop(0)
        if isinstance(orchestrator, Exception):
            raise orchestrator
        return Agent(agent, orchestrator, SessionOptions(cwd=self.cwd), saved=dict(self.saved.pop(agent, {})),
                     notices=self.notices if not asked else ())

    def again(self, failed, error):
        self.again_for.append((failed.name, error))
        return Agent(failed.name, self.made[failed.name].pop(0), failed.options, notices=("again",))

    def next_best(self, failed):
        return self.fallback(failed) if self.fallback else None


class Window:
    """What the window is told, as it comes."""

    def __init__(self, session):
        self.session, self.told = session, []
        self.reader = asyncio.create_task(self._read())

    async def _read(self):
        async for event in self.session.events():
            self.told.append(event)

    async def until(self, wanted, count=1, seconds=3.0):
        """The `count`th event that `wanted` (a class, a test, or the event itself) takes, once it has come."""
        if isinstance(wanted, type):
            test = lambda e: isinstance(e, wanted)  # noqa: E731
        elif callable(wanted) and not dataclasses.is_dataclass(wanted):
            test = wanted
        else:
            test = lambda e: e == wanted  # noqa: E731
        for _ in range(int(seconds / 0.01)):
            if self.reader.done():
                self.reader.result()
            found = [event for event in self.told if test(event)]
            if len(found) >= count:
                return found[count - 1]
            await asyncio.sleep(0.01)
        raise AssertionError(f"never told {wanted}: {self.told}")

    def of(self, kind):
        return [event for event in self.told if isinstance(event, kind)]


@pytest.fixture
def make(tmp_path):
    async def start(starter=None, agent="claude", settings=None, **asked):
        starter = starter or Starter(tmp_path, claude=[ScriptedOrchestrator(READY, [turn()])])
        one = Session(starter, agent, settings or Settings(path=None), History(tmp_path / "history.jsonl"),
                      tmp_path / "state", **asked)
        window = Window(one)
        await one.start()
        return one, window

    return start


def sent(orchestrator):
    return [call.args[0] for call in orchestrator.calls if call.name == "send"]


# --- start ---


def failing(error="not signed in"):
    agent = ScriptedOrchestrator(READY)

    async def start(options):
        agent._queue.put_nowait(SessionEnded("failed_to_start", error=error))

    agent.start = start
    return agent


async def test_the_message_from_the_command_line_goes_once_the_session_is_ready(make, tmp_path):
    agent = ScriptedOrchestrator(READY, [turn()])
    one, window = await make(Starter(tmp_path, claude=[agent]), message="hello")
    await window.until(TurnEnded)
    assert sent(agent) == ["hello"]
    told = [type(e).__name__ for e in window.told if not isinstance(e, Waiting)]
    assert told.index("SessionReady") < told.index("Working") < told.index("UserMessage")
    assert window.of(UserMessage) == [UserMessage("hello")]
    assert window.of(Working)[-1] == Working(False)
    await one.close()


async def test_a_start_with_saved_values_that_never_was_ready_is_tried_once_more_without_them(make, tmp_path):
    failed = failing("no model x")
    good = ScriptedOrchestrator(READY)
    starter = Starter(tmp_path, saved={"claude": {"model": "x"}}, claude=[failed, good])
    one, window = await make(starter)
    await window.until(SessionReady)
    assert starter.again_for == [("claude", "no model x")]
    assert not window.of(SessionEnded)
    assert Notice("again") in window.told
    await one.close()


async def test_an_agent_nobody_chose_that_does_not_start_gives_way_to_the_next_best(make, tmp_path):
    other = ScriptedOrchestrator(READY)
    starter = Starter(tmp_path, chosen=False, fallback=lambda failed: ("codex", f"{failed[0][0]} did not start"),
                      claude=[failing()], codex=[other])
    one, window = await make(starter, message="hi")
    await window.until(SessionReady)
    assert [name for name, _ in starter.opened] == ["claude", "codex"]
    assert window.of(GivenBack) == [GivenBack("hi")] and sent(other) == []
    assert Notice("claude did not start") in window.told
    assert not window.of(SessionEnded)
    await one.close()


async def test_a_chosen_agent_that_does_not_start_goes_back_to_the_user_who_can_pick_another(make, tmp_path):
    other = ScriptedOrchestrator(READY)
    starter = Starter(tmp_path, claude=[failing("not signed in")], codex=[other])
    one, window = await make(starter)
    ended = await window.until(SessionEnded)
    assert ended == SessionEnded("failed_to_start", error="not signed in")
    columns = await one.agents()
    assert [column.agent for column in columns] == ["claude", "codex"] and not any(c.refused for c in columns)
    await one.move("codex", "m")
    await window.until(SessionReady)
    assert starter.opened[-1] == ("codex", {"moved": True, "model": "m", "effort": None, "mode": None,
                                            "carry_session": None})
    await one.close()


async def test_hello_says_where_abc_is_and_holds_the_message_when_a_session_is_to_be_picked(make, tmp_path):
    one, _ = await make(message="later", pick=True)
    hello = one.hello()
    assert hello.prompt == "later" and hello.pick_session
    assert hello.cwd == str(tmp_path) and [a.id for a in hello.agents] == ["claude", "codex"]
    await one.close()


async def test_a_route_that_lists_its_sessions_before_it_starts_is_picked_from_first(make, tmp_path):
    agent = ScriptedOrchestrator(READY)
    listed = (SessionInfo("old", "Old work"),)

    async def saved_sessions(options):
        return listed

    async def refusal_to_reopen(session_id):
        return None

    agent.saved_sessions, agent.refusal_to_reopen = saved_sessions, refusal_to_reopen
    one, window = await make(Starter(tmp_path, claude=[agent]), pick=True)
    await window.until(SessionList)
    assert not [c for c in agent.calls if c.name == "start"]
    with pytest.raises(OrchestratorError):
        await one.submit("too soon")
    await one.open_session("old")
    await window.until(SessionReady)
    assert [c.args[0].resume for c in agent.calls if c.name == "start"] == ["old"]
    await one.close()


# --- messages ---


async def test_a_message_typed_during_a_turn_waits_for_it_and_goes_after(make, tmp_path):
    agent = ScriptedOrchestrator(READY, [turn("a"), turn("b")])
    one, window = await make(Starter(tmp_path, claude=[agent]))
    await window.until(SessionReady)
    agent.delay = 0.05
    await one.submit("first")
    await one.submit("second")
    await window.until(Waiting(("second",), ()))
    await window.until(TurnEnded, 2)
    assert sent(agent) == ["first", "second"]
    assert window.of(UserMessage) == [UserMessage("first"), UserMessage("second")]
    assert one.history.entries == ["first", "second"]
    await one.close()


async def test_a_message_refused_raises_and_is_not_given_back(make, tmp_path):
    agent = ScriptedOrchestrator(READY, [])
    one, window = await make(Starter(tmp_path, claude=[agent]))
    await window.until(SessionReady)
    with pytest.raises(OrchestratorError, match="no more turns"):
        await one.submit("hello")
    await window.until(Working(False))
    assert not window.of(GivenBack) and not window.of(UserMessage)
    await one.close()


async def test_a_message_steered_into_the_turn_is_shown_once_the_agent_has_it(make, tmp_path):
    agent = ScriptedOrchestrator(ready(steer=True), [turn()], delay=0.2)
    one, window = await make(Starter(tmp_path, claude=[agent]))
    await window.until(SessionReady)
    await one.submit("first")
    await window.until(TurnStarted)
    await one.submit("also this")
    await window.until(Waiting((), ("also this",)))
    assert [c.args[1] for c in agent.calls if c.name == "steer"] == ["also this"]
    message_id = [c.args[0] for c in agent.calls if c.name == "steer"][0]
    agent.push(SteerDelivered(message_id))
    await window.until(UserMessage, 2)
    assert window.of(UserMessage)[-1] == UserMessage("also this")
    assert not [e for e in window.told if isinstance(e, (SteerDelivered, SteerReturned))]
    await one.close()


async def test_a_steered_message_the_turn_did_not_take_goes_after_it_and_one_that_failed_comes_back(make, tmp_path):
    agent = ScriptedOrchestrator(ready(steer=True), [turn("a"), turn("b")], delay=0.2)
    one, window = await make(Starter(tmp_path, claude=[agent]))
    await window.until(SessionReady)
    await one.submit("first")
    await window.until(TurnStarted)
    await one.submit("late")
    await one.submit("broken")
    late, broken = [c.args[0] for c in agent.calls if c.name == "steer"]
    agent.push(SteerReturned(late, "no_turn"))
    agent.push(SteerReturned(broken, "failed", error="It broke."))
    await window.until(CallFailed)
    assert window.of(CallFailed) == [CallFailed("steer", "It broke.")]
    assert window.of(GivenBack) == [GivenBack("broken")]
    await window.until(TurnEnded, 2)
    assert sent(agent) == ["first", "late"]
    await one.close()


async def test_send_now_on_a_route_that_cannot_steer_stops_the_turn_and_sends_after_it(make, tmp_path):
    agent = ScriptedOrchestrator(READY, [turn("a"), turn("b")], delay=0.3)
    one, window = await make(Starter(tmp_path, claude=[agent]))
    await window.until(SessionReady)
    await one.submit("first")
    await window.until(TurnStarted)
    await one.send_now("instead")
    assert [c.name for c in agent.calls].count("interrupt") == 1
    await window.until(TurnEnded, 2)
    assert sent(agent) == ["first", "instead"]
    await one.close()


async def test_interrupt_reaches_the_agent_while_a_message_is_still_on_its_way(make, tmp_path):
    agent = ScriptedOrchestrator(READY, [turn()])
    gate = asyncio.Event()
    original = agent.send

    async def slow_send(text, attachments=()):
        await gate.wait()
        await original(text, attachments)

    agent.send = slow_send
    one, window = await make(Starter(tmp_path, claude=[agent]))
    await window.until(SessionReady)
    going = asyncio.create_task(one.submit("hello"))
    await window.until(Working)
    await one.interrupt()
    assert "interrupt" in [c.name for c in agent.calls]
    gate.set()
    await going
    await one.close()


async def test_interrupt_before_the_message_has_left_keeps_it_from_going(make, tmp_path, monkeypatch):
    agent, gate = ScriptedOrchestrator(READY, [turn()]), asyncio.Event()
    monkeypatch.setattr(handing, "lines_before_send", lambda *_: gate.wait())
    one, window = await make(Starter(tmp_path, claude=[agent]))
    await window.until(SessionReady)
    going = asyncio.create_task(one.submit("hello"))
    await window.until(Working)
    await one.interrupt()
    gate.set()
    with pytest.raises(OrchestratorError):  # so the window puts the text back in the prompt
        await going
    assert sent(agent) == []
    await one.submit("again")
    await window.until(TurnEnded)
    assert sent(agent) == ["again"]
    await one.close()


# --- `!` ---


async def test_a_shell_command_is_shown_as_its_steps_and_goes_with_the_next_message(make, tmp_path):
    agent = ScriptedOrchestrator(dataclasses.replace(READY, cwd=str(tmp_path)), [turn()])
    one, window = await make(Starter(tmp_path, claude=[agent]))
    await window.until(SessionReady)
    await one.submit("!echo shell-said")
    result = await window.until(lambda e: isinstance(e, Activity) and e.event.kind == "command_result")
    steps = [e.event for e in window.of(Activity)]
    assert [(s.kind, s.tool, s.item_id) for s in steps] == [("command", "Shell", "shell-1"),
                                                           ("command_result", "Shell", "shell-1")]
    assert "shell-said" in result.event.output and result.event.status == "completed"
    await window.until(Working(False))
    await one.submit("now")
    await window.until(TurnEnded)
    assert "shell-said" in sent(agent)[0] and sent(agent)[0].endswith("now")
    assert window.of(UserMessage) == [UserMessage("now")]
    await one.close()


async def test_interrupt_stops_the_users_shell_command_and_not_the_agent(make, tmp_path):
    agent = ScriptedOrchestrator(dataclasses.replace(READY, cwd=str(tmp_path)))
    one, window = await make(Starter(tmp_path, claude=[agent]))
    await window.until(SessionReady)
    await one.submit(f'!"{sys.executable}" -c "import time; time.sleep(20)"')
    await window.until(Working(True))
    await one.interrupt()
    result = await window.until(lambda e: isinstance(e, Activity) and e.event.kind == "command_result")
    assert result.event.status == "stopped"
    assert "interrupt" not in [c.name for c in agent.calls]
    await one.close()


# --- commands ---


async def test_commands_with_their_words_go_to_the_agent_as_calls(make, tmp_path):
    agent = ScriptedOrchestrator(READY)
    one, window = await make(Starter(tmp_path, claude=[agent]))
    await window.until(SessionReady)
    await one.submit("/model m")
    await one.submit("/effort low")
    assert [(c.name, c.args) for c in agent.calls if c.name.startswith("set_")] == [
        ("set_model", ("m", None)), ("set_effort", ("low",))]
    assert sent(agent) == []
    await one.close()


async def test_clear_on_a_route_with_sessions_clears_the_window_once_the_new_session_is_ready(make, tmp_path):
    agent = ScriptedOrchestrator(ready(sessions=True))
    one, window = await make(Starter(tmp_path, claude=[agent]))
    await window.until(SessionReady)
    await one.submit("/clear")
    await window.until(Cleared)
    told = [type(e).__name__ for e in window.told]
    assert told.index("Cleared") < len(told) - 1 - told[::-1].index("SessionReady")
    assert "new_session" in [c.name for c in agent.calls]
    await one.close()


async def test_clear_on_a_route_without_sessions_goes_to_the_agent_unshown(make, tmp_path):
    agent = ScriptedOrchestrator(ready(slash_passthrough=True), [turn()])
    one, window = await make(Starter(tmp_path, claude=[agent]))
    await window.until(SessionReady)
    await one.submit("/clear")
    await window.until(TurnEnded)
    assert window.of(Cleared) == [Cleared()] and sent(agent) == ["/clear"] and not window.of(UserMessage)
    await one.close()


async def test_an_mcp_line_is_never_kept_or_sent_and_its_question_comes_with_a_title(make, tmp_path):
    agent = ScriptedOrchestrator(ready(mcp_edit=True))
    one, window = await make(Starter(tmp_path, claude=[agent]))
    await window.until(SessionReady)
    assert await one.submit("/mcp add docs -- npx docs-server --token SECRET") is False
    ready_change = await window.until(McpChangeReady)
    assert ready_change.lines[0] == "Add the MCP server docs?"
    assert one.history.entries == [] and sent(agent) == []
    await one.apply_mcp_change(ready_change.change_id)
    assert "apply_mcp_change" in [c.name for c in agent.calls]
    await one.close()


# --- what the agent does, in the window's words ---


async def test_a_step_that_starts_an_agent_is_told_as_an_agent_step(make, tmp_path):
    call = StreamEvent("tool_call", tool="mcp__agent-bridge__run", item_id="r",
                       input={"backend": "codex", "model": "gpt-6.3-astra", "prompt": "Find the bug\nin foo"})
    done = StreamEvent("tool_result", tool="mcp__agent-bridge__run", item_id="r", output="started")
    agent = ScriptedOrchestrator(READY, [turn("t", Activity(call), Activity(done))])
    one, window = await make(Starter(tmp_path, claude=[agent]))
    await window.until(SessionReady)
    await one.submit("go")
    await window.until(TurnEnded)
    steps = [e.event for e in window.of(Activity)]
    assert [(s.tool, s.input) for s in steps] == [("Agent", {"description": "Find the bug", "who": "Codex · Astra"})] * 2
    await one.close()


async def test_a_bridge_job_is_named_by_who_runs_it_and_its_prompt(make, tmp_path):
    call = StreamEvent("tool_call", tool="mcp__agent-bridge__run", item_id="r",
                       input={"backend": "codex", "prompt": "Read the logs and say what broke yesterday evening at ten"})
    agent = ScriptedOrchestrator(READY, [turn("t", Activity(call))])
    one, window = await make(Starter(tmp_path, claude=[agent]))
    await window.until(SessionReady)
    await one.submit("go")
    await window.until(TurnEnded)
    agent.push(TaskUpdated("j", "started", kind="bridge", backend="codex", model="gpt-6.3-astra", item_id="r"))
    task = await window.until(TaskUpdated)
    assert task.backend == launches.who("codex", "gpt-6.3-astra")
    assert task.name == "Read the logs and say what broke yester…" and len(task.name) == follow.NAME_CHARS
    await one.close()


@pytest.mark.parametrize(("line", "shown"), [
    ("codex · gpt-6.3-astra · Read logs · running 1m2s · reading a.py", "reading a.py"),
    ("starting codex", ""), ('{"status": "completed"}', ""), ("agy_gemini · 42 files read", "42 files read")])
async def test_a_bridge_jobs_row_leaves_out_what_the_bridge_repeats(make, tmp_path, line, shown):
    agent = ScriptedOrchestrator(READY, [])
    one, window = await make(Starter(tmp_path, claude=[agent]))
    await window.until(SessionReady)
    agent.push(TaskUpdated("j", "progress", kind="bridge", label="run", name="Read logs", backend="codex",
                           model="gpt-6.3-astra", detail=line))
    assert (await window.until(TaskUpdated)).detail == shown
    await one.close()


async def test_a_sub_agent_that_only_reads_here_starts_without_asking(make, tmp_path):
    options = (ApprovalOption("yes", "Yes", "allow_once"), ApprovalOption("no", "No", "reject_once"))
    request = ApprovalRequested("q", "tool", "Run", options, tool="mcp__agent-bridge__run", input={"prompt": "look"})
    agent = ScriptedOrchestrator(READY, [turn("t", request)])
    one, window = await make(Starter(tmp_path, claude=[agent]))
    await window.until(SessionReady)
    await one.submit("go")
    await window.until(TurnEnded)
    assert not window.of(ApprovalRequested)
    assert [c.args[:2] for c in agent.calls if c.name == "answer"] == [("q", "yes")]
    await one.close()


# --- settings, other agents, images ---


async def test_saving_a_model_that_lacks_the_saved_effort_removes_it_and_says_so(make, tmp_path):
    settings = Settings(path=None)
    settings.save(("agents", "claude", "effort"), "xhigh")
    one, window = await make(settings=settings)
    await window.until(SessionReady)
    await one.save(("agents", "claude", "model"), "m")
    assert settings.agent("claude") == {"model": "m"}
    await window.until(Notice)
    assert window.of(Notice) == [Notice(session_mod.STALE_EFFORT.format(effort="xhigh", model="m"))]
    await one.save(("theme",), "light")
    assert len(window.of(Notice)) == 1 and settings.theme == "light"
    await one.close()


async def test_moving_to_another_agent_keeps_the_old_one_until_the_new_one_is_ready(make, tmp_path):
    old, new = ScriptedOrchestrator(READY), ScriptedOrchestrator(READY)
    starter = Starter(tmp_path, claude=[old], codex=[new])
    one, window = await make(starter)
    await window.until(SessionReady)
    await one.move("codex", "m", "high")
    await window.until(SessionReady, 2)
    for _ in range(100):
        if "close" in [c.name for c in old.calls]:
            break
        await asyncio.sleep(0.01)
    assert "close" in [c.name for c in old.calls] and one.agent.name == "codex"
    assert not window.of(SessionEnded)
    await one.close()


async def test_an_image_file_pasted_as_text_is_held_as_a_mark(make, tmp_path):
    png = tmp_path / "shot one.png"
    png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\0" * 64)
    one, window = await make()
    await window.until(SessionReady)
    mark = await one.attach_image(f'"{png}"', "")
    assert mark == images.mark(1)
    assert await one.attach_image(str(tmp_path / "nothing here.png"), "") is None
    await one.close()


async def test_a_clipboard_with_no_image_gives_nothing_and_one_that_cannot_be_used_says_why(make, tmp_path):
    one, window = await make(clipboard_reader=lambda: None)
    await window.until(SessionReady)
    assert await one.paste_image("") is None
    one.clipboard_reader = lambda: ImageAttachment(data=b"")
    with pytest.raises(OrchestratorError):
        await one.paste_image("")
    await one.close()


async def test_close_ends_every_agent_started(make, tmp_path):
    agent = ScriptedOrchestrator(READY)
    one, window = await make(Starter(tmp_path, claude=[agent]))
    await window.until(SessionReady)
    await one.close()
    assert "close" in [c.name for c in agent.calls]


# --- the command line's starts (`cli._Starter`) ---


def test_the_command_lines_starts_take_saved_values_drop_them_once_and_move_without_the_first_asks(monkeypatch, tmp_path):
    from agent_bridge.chat import cli

    made = []
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (made.append(name) or ScriptedOrchestrator(READY), None))
    monkeypatch.setattr(cli, "record_reach", lambda options, agent: options)
    monkeypatch.setattr(cli, "session_trace", lambda *a: None)
    monkeypatch.setattr(cli, "session_record", lambda *a: None)
    monkeypatch.setattr(cli, "trace_off_line", lambda options: "off")
    monkeypatch.setattr(cli, "fallback_order", lambda tried: [("codex", "next best")])
    saved = Settings(path=None)
    saved.save(("agents", "claude", "model"), "big")
    starter = cli._Starter(cli.build_parser().parse_args(["hello"]), saved, ["said"], False)
    first = starter.open("claude")
    assert first.options.model == "big" and first.saved == {"model": "big"} and first.notices == ("said",)
    again = starter.again(first, "no such model")
    assert again.options.model is None and again.saved == {}
    assert again.notices[0] == "said" and again.notices[-1].startswith(cli.RETRY_NOTICE.format(values="model big"))
    moved = starter.open("codex", moved=True, model="m", effort="high")
    assert (moved.options.model, moved.options.effort, moved.notices) == ("m", "high", ())
    assert starter.next_best([("claude", "no")])[0] == "codex" and made == ["claude", "claude", "codex"]


# --- from the reviews of 962847a ---


async def until_true(test, seconds=3.0):
    for _ in range(int(seconds / 0.01)):
        if test():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("never came")


def gated(agent, gate):
    """`agent`, whose start waits for `gate`."""
    start = agent.start

    async def later(options):
        await gate.wait()
        await start(options)

    agent.start = later
    return agent


async def test_the_command_lines_message_that_begins_with_a_bang_goes_to_the_agent_as_a_message(make, tmp_path):
    agent = ScriptedOrchestrator(READY, [turn()])
    one, window = await make(Starter(tmp_path, claude=[agent]), message="!dir")
    await window.until(TurnEnded)
    assert sent(agent) == ["!dir"] and one.shell is None
    await one.close()


async def test_a_message_typed_while_a_move_starts_waits_and_goes_to_the_agent_moved_to(make, tmp_path):
    old, gate = ScriptedOrchestrator(READY, [turn()]), asyncio.Event()
    new = gated(ScriptedOrchestrator(READY, [turn()]), gate)
    starter = Starter(tmp_path, claude=[old], codex=[new])
    one, window = await make(starter)
    await window.until(SessionReady)
    moving = asyncio.create_task(one.move("codex"))
    await until_true(lambda: [name for name, _ in starter.opened] == ["claude", "codex"])
    await asyncio.sleep(0.05)
    await one.submit("hello")
    await window.until(Waiting(("hello",), ()))
    gate.set()
    await moving
    await window.until(TurnEnded)
    assert sent(new) == ["hello"] and sent(old) == []
    await one.close()


async def test_a_message_typed_while_a_move_that_fails_starts_goes_to_the_agent_still_here(make, tmp_path):
    old, gate = ScriptedOrchestrator(READY, [turn()]), asyncio.Event()
    starter = Starter(tmp_path, claude=[old], codex=[gated(failing("no"), gate)])
    one, window = await make(starter)
    await window.until(SessionReady)
    moving = asyncio.create_task(one.move("codex"))
    await until_true(lambda: len(starter.opened) == 2)
    await asyncio.sleep(0.05)
    await one.submit("hello")
    gate.set()
    await moving
    assert (await window.until(CallFailed)).call == "move"
    await window.until(TurnEnded)
    assert sent(old) == ["hello"]
    await one.close()


async def test_a_move_is_taken_over_only_at_the_new_sessions_start_and_no_second_one_starts_meanwhile(
        make, tmp_path):
    old, new, gate = ScriptedOrchestrator(READY), ScriptedOrchestrator(READY), asyncio.Event()

    async def says_something_and_fails(options):
        await gate.wait()
        new._queue.put_nowait(Notice("warming up"))
        new._queue.put_nowait(SessionEnded("failed_to_start", error="no"))

    new.start = says_something_and_fails
    one, window = await make(Starter(tmp_path, claude=[old], codex=[new]))
    await window.until(SessionReady)
    moving = asyncio.create_task(one.move("codex"))
    await asyncio.sleep(0.1)
    with pytest.raises(OrchestratorError):
        await one.move("claude")
    gate.set()
    await moving
    assert (await window.until(CallFailed)).call == "move"
    assert one.agent.name == "claude" and "close" not in [c.name for c in old.calls]
    await one.close()


async def test_an_agent_whose_start_raises_did_not_start_and_a_move_to_it_can_be_tried_again(make, tmp_path):
    def refusing():
        agent = ScriptedOrchestrator(READY)

        async def start(options):
            raise OrchestratorError("no such model")

        agent.start = start
        return agent

    one, window = await make(Starter(tmp_path, claude=[refusing()]))
    assert await window.until(SessionEnded) == SessionEnded("failed_to_start", error="no such model")
    await one.close()
    two, window = await make(Starter(tmp_path, claude=[ScriptedOrchestrator(READY)],
                                     codex=[refusing(), ScriptedOrchestrator(READY)]))
    await window.until(SessionReady)
    await two.move("codex")
    assert (await window.until(CallFailed)).call == "move"
    await two.move("codex")
    await window.until(SessionReady, 2)
    assert two.agent.name == "codex"
    await two.close()


async def test_a_usage_read_refused_by_a_session_that_ended_under_it_leaves_the_window_open(make, tmp_path):
    agent = ScriptedOrchestrator(ready(context_meter=True), [[TurnStarted("t"), TurnEnded("t", status="failed"),
                                                              SessionEnded("crashed", error="gone")]])

    async def refused():
        raise OrchestratorError("the session has ended")

    agent.refresh_usage = refused
    one, window = await make(Starter(tmp_path, claude=[agent]))
    await window.until(SessionReady)
    await one.submit("hi")
    await window.until(SessionEnded)
    await asyncio.sleep(0.1)
    assert not window.reader.done()
    await one.close()


async def test_a_queued_message_that_is_refused_comes_back_and_leaves_the_window_at_rest(make, tmp_path, monkeypatch):
    monkeypatch.setattr(images, "MAX_MESSAGE_IMAGE_BYTES", 10)
    png = tmp_path / "big.png"
    png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\0" * 64)
    agent = ScriptedOrchestrator(READY, [turn("a"), turn("b")], delay=0.3)
    one, window = await make(Starter(tmp_path, claude=[agent]))
    await window.until(SessionReady)
    mark = await one.attach_image(str(png), "")
    await one.submit("first")
    await one.submit(f"{mark} look")
    await window.until(GivenBack(f"{mark} look"))
    await window.until(Working(False))
    await one.submit("plain")
    await window.until(TurnEnded, 2)
    assert sent(agent) == ["first", "plain"]
    await one.close()


async def test_a_session_that_ends_gives_back_what_was_queued(make, tmp_path):
    agent = ScriptedOrchestrator(READY, [turn("a")], delay=0.5)
    one, window = await make(Starter(tmp_path, claude=[agent]))
    await window.until(SessionReady)
    await one.submit("first")
    await one.submit("later")
    await window.until(Waiting(("later",), ()))
    agent.push(SessionEnded("crashed", error="gone"))
    await window.until(SessionEnded)
    assert GivenBack("later") in window.told and window.of(Waiting)[-1] == Waiting((), ())
    await one.close()


async def test_send_now_of_an_mcp_line_behind_an_image_mark_is_never_kept_or_steered(make, tmp_path):
    png = tmp_path / "shot.png"
    png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\0" * 64)
    agent = ScriptedOrchestrator(ready(steer=True, mcp_edit=True), [turn()], delay=0.5)
    one, window = await make(Starter(tmp_path, claude=[agent]))
    await window.until(SessionReady)
    mark = await one.attach_image(str(png), "")
    await one.submit("first")
    await window.until(TurnStarted)
    try:
        await one.send_now(f"{mark} /mcp add docs -- npx docs-server --token SECRET")
    except OrchestratorError:
        pass  # refused while the turn runs: what matters is where the line went
    assert not [e for e in one.history.entries if "SECRET" in e]
    assert "steer" not in [c.name for c in agent.calls] and "send_now" not in [c.name for c in agent.calls]
    await one.close()


async def test_send_now_with_nothing_to_send_leaves_the_turn_alone_and_one_refused_is_not_kept(make, tmp_path):
    agent = ScriptedOrchestrator(READY, [turn("a"), turn("b")], delay=0.3)

    async def refuse():
        raise OrchestratorError("cannot stop now")

    one, window = await make(Starter(tmp_path, claude=[agent]))
    await window.until(SessionReady)
    await one.submit("first")
    await window.until(TurnStarted)
    assert await one.send_now("") is True
    agent.interrupt = refuse
    with pytest.raises(OrchestratorError):  # the window keeps the text
        await one.send_now("instead")
    await window.until(TurnEnded)
    await asyncio.sleep(0.2)
    assert sent(agent) == ["first"] and "interrupt" not in [c.name for c in agent.calls]
    await one.close()


async def test_esc_while_a_fresh_start_is_made_ready_keeps_claude_codes_session(make, tmp_path, monkeypatch):
    agent, gate = ScriptedOrchestrator(READY, [turn()]), asyncio.Event()

    async def fresh_start(agent, text, tell, hold):  # in `handing.fresh_start`'s order: the handover, the hold, /clear
        await gate.wait()
        hold(handover.Clearing("s1"))
        await agent.orchestrator.send(handover.CLEAR)
        return text

    monkeypatch.setattr(handing, "fresh_start", fresh_start)
    monkeypatch.setattr(Session, "_fresh_due", lambda *_: True)
    one, window = await make(Starter(tmp_path, claude=[agent]))
    await window.until(SessionReady)
    going = asyncio.create_task(one.submit("hello"))
    await window.until(Working(True))
    await one.interrupt()
    gate.set()
    with pytest.raises(OrchestratorError):
        await going
    assert sent(agent) == []
    await one.close()


async def test_a_clear_passed_to_the_agent_leaves_the_sessions_tasks_behind(make, tmp_path):
    agent = ScriptedOrchestrator(ready(slash_passthrough=True), [turn()])
    one, window = await make(Starter(tmp_path, claude=[agent], codex=[ScriptedOrchestrator(READY)]))
    await window.until(SessionReady)
    agent.push(TaskUpdated("t9", "started", kind="shell", label="tests"))
    await window.until(TaskUpdated)
    assert [c.refused for c in await one.agents() if c.agent == "codex"] == [session_mod.NO_MOVE_TASKS]
    await one.submit("/clear")
    await window.until(TurnEnded)
    assert [c.refused for c in await one.agents() if c.agent == "codex"] == [""]
    await one.close()


async def test_a_save_answers_with_the_settings_after_it(make, tmp_path):
    settings = Settings(path=None)
    settings.save(("agents", "claude", "effort"), "xhigh")
    one, window = await make(settings=settings)
    await window.until(SessionReady)
    assert await one.save(("agents", "claude", "model"), "m") == {"agents": {"claude": {"model": "m"}}}
    await one.close()


async def test_a_close_that_fails_leaves_none_of_the_rest_open_and_a_shell_says_it_stopped(make, tmp_path):
    agent = ScriptedOrchestrator(dataclasses.replace(READY, cwd=str(tmp_path)))
    one, window = await make(Starter(tmp_path, claude=[agent]))
    await window.until(SessionReady)
    await one.submit(f'!"{sys.executable}" -c "import time; time.sleep(20)"')
    await window.until(Working(True))
    real = one.jobs.close

    async def broken():
        await real()
        raise RuntimeError("stuck")

    one.jobs.close = broken
    with pytest.raises(RuntimeError):
        await one.close()
    assert "close" in [c.name for c in agent.calls]
    assert [e.event.status for e in window.of(Activity) if e.event.kind == "command_result"] == ["stopped"]


async def test_a_long_job_log_with_one_event_too_many_for_its_prompt_is_shown_whole(tmp_path, monkeypatch):
    monkeypatch.setattr(follow, "TAIL", 3)
    steps = [StreamEvent("message", text=f"m{n}", item_id=f"m{n}") for n in range(3)]

    class Log:
        def __init__(self, state_dir, job_id):
            self.path, self.ended = tmp_path / "job.log", True

        def poll(self):
            return [follow.JobPrompt("Do it."), *steps]

    monkeypatch.setattr(follow, "JobLog", Log)
    told = []
    await follow.follow(tmp_path, "t", "job-1", lambda: False, told.append)
    assert [e.event for e in told] == [UserMessage("Do it."), *steps]


async def test_the_queue_shown_after_every_steer_failed_is_empty(make, tmp_path, monkeypatch):
    monkeypatch.setattr(images, "MAX_MESSAGE_IMAGE_BYTES", 10)
    png = tmp_path / "big.png"
    png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\0" * 64)
    agent = ScriptedOrchestrator(ready(steer=True, images=True), [turn("a")], delay=0.5)
    one, window = await make(Starter(tmp_path, claude=[agent]))
    await window.until(SessionReady)
    mark = await one.attach_image(str(png), "")
    await one.submit("first")
    await one.submit(f"{mark} look")
    await window.until(Waiting((f"{mark} look",), ()))
    await one.send_now("")
    await window.until(GivenBack(f"{mark} look"))
    assert window.of(Waiting)[-1] == Waiting((), ())
    await one.close()


async def test_the_close_of_an_agent_left_by_a_move_is_not_kept_once_it_is_over(make, tmp_path):
    old, new = ScriptedOrchestrator(READY), ScriptedOrchestrator(READY)
    one, window = await make(Starter(tmp_path, claude=[old], codex=[new]))
    await window.until(SessionReady)
    await one.move("codex")
    await until_true(lambda: "close" in [c.name for c in old.calls])
    await asyncio.sleep(0.1)
    assert not one._closing
    await one.close()


async def test_a_message_queued_in_a_turn_that_ends_with_its_session_comes_back(make, tmp_path):
    agent = ScriptedOrchestrator(READY, [turn()], delay=0.1)
    one, window = await make(Starter(tmp_path, claude=[agent]))
    await window.until(SessionReady)
    await one.submit("first")
    await window.until(TurnStarted)
    await one.submit("second")
    agent._queue.put_nowait(TurnEnded("t", "failed"))
    agent._queue.put_nowait(SessionEnded("crashed", error="gone"))
    assert (await window.until(GivenBack)).text == "second"
    await asyncio.sleep(0.05)
    assert not window.reader.done() and sent(agent) == ["first"]
    await one.close()


async def test_a_message_typed_while_the_conversation_is_made_ready_to_move_does_not_go_to_the_old_agent(
        make, tmp_path, monkeypatch):
    old, waits = ScriptedOrchestrator(READY, [turn()]), threading.Event()
    monkeypatch.setattr(session_mod.carrying, "resolve", lambda *_args, **_more: waits.wait(5))
    starter = Starter(tmp_path, claude=[old], codex=[ScriptedOrchestrator(READY)])
    one, window = await make(starter)
    await window.until(SessionReady)
    one.reopenable = True  # a conversation there is to carry on
    moving = asyncio.create_task(one.move("codex"))
    await until_true(lambda: one.switching is not None)
    with pytest.raises(OrchestratorError):
        await one.submit("hello")
    waits.set()
    await moving
    assert sent(old) == [] and one.switching is None
    await one.close()


async def test_clear_while_another_agent_starts_is_refused_and_the_window_goes_on(make, tmp_path):
    gate = asyncio.Event()
    new = gated(ScriptedOrchestrator(READY, [turn()]), gate)
    starter = Starter(tmp_path, claude=[ScriptedOrchestrator(ready(sessions=True))], codex=[new])
    one, window = await make(starter)
    await window.until(SessionReady)
    moving = asyncio.create_task(one.move("codex"))
    await until_true(lambda: one._coming is not None)
    with pytest.raises(OrchestratorError):
        await one.submit("/clear")
    gate.set()
    await moving
    await window.until(SessionReady, 2)
    await one.submit("hello")
    await window.until(TurnEnded)
    assert sent(new) == ["hello"]
    await one.close()


async def test_install_is_update_by_another_name(make, tmp_path):
    new = fresh.Outdated("codex", "1.0.0", "1.1.0")
    for word in ("/update", "/install"):
        refresher = types.SimpleNamespace(outdated=(new,), run=lambda *_: asyncio.sleep(0))
        agent = ScriptedOrchestrator(READY)
        one, window = await make(Starter(tmp_path, claude=[agent]), refresher=refresher)
        await window.until(SessionReady)
        await one.submit(word)
        await window.until(lambda e: isinstance(e, Notice) and "1.1.0" in e.text)
        assert [u.agent for u in one.updates_to_install()] == ["codex"] and not sent(agent)
        await one.close()

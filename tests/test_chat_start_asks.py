"""What `abc` is asked to do at start beyond the session's options: `abc "message"` sends the message once the
session is open and its earlier conversation shown; `abc -r` with no id opens the session picker, and a message
given with it waits unsent in the prompt box. The flags themselves (`-c`, `-r [ID]`, `--permission-mode`, `-v`)
are checked on the parser. Driven headless against `ScriptedOrchestrator`; no test sleeps for a fixed time."""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Any

import pytest
from test_chat_app import SIZE, act, plain, ready, rows, started, wait_until

from agent_bridge.chat import app as app_module
from agent_bridge.chat import cli
from agent_bridge.chat.app import NO_SESSION_LIST, NO_SESSIONS, SESSIONS_TITLE, ChatApp
from agent_bridge.chat.contract import (
    Capabilities,
    Notice,
    PastTurn,
    SessionEnded,
    SessionHistory,
    SessionInfo,
    SessionOptions,
    TurnEnded,
    TurnStarted,
    UserMessage,
)
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.chat.transcript import AssistantRow, DimRow, NoticeRow, UserRow

SESSIONS = Capabilities(resume=True, sessions=True, steer=True, interrupt=True)
PLAIN = Capabilities(resume=True, steer=True, interrupt=True)  # a route with no saved-session list
ANSWER = [TurnStarted("t1"), act("message", text="on it", item_id="m1"), TurnEnded("t1")]
PAST = SessionHistory(turns=(PastTurn((UserMessage("an earlier question"),
                                       act("message", text="an earlier answer", item_id="o1").event)),))
PAGE = [SessionInfo("s1", name="this one", used_at=1.0, made_by="abc"),
        SessionInfo("s2", preview="Fix the parser", used_at=2.0, made_by="vscode")]


@pytest.fixture(autouse=True)
def _state_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    state = tmp_path / "state"
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(state))
    return state


def _make(caps: Capabilities = SESSIONS, *, orch: ScriptedOrchestrator | None = None, **asks: Any
          ) -> tuple[ChatApp, ScriptedOrchestrator]:
    orch = orch or ScriptedOrchestrator(ready(caps), [ANSWER, ANSWER])
    app = ChatApp(orch, SessionOptions(cwd="/work"), tick=0.02, history_path=None, **asks)
    return app, orch


def _sent(orch: ScriptedOrchestrator) -> list[str]:
    return [c.args[0] for c in orch.called("send")]


def _users(app: ChatApp) -> list[str]:
    return [row.text for row in rows(app, UserRow)]


# --- the message ------------------------------------------------------------------------------------------------


async def test_a_message_from_the_command_line_is_sent_once_as_if_typed() -> None:
    app, orch = _make(first_message="fix the tests")
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await wait_until(pilot, lambda: not app.busy and len(rows(app, AssistantRow)) == 1)
        assert _sent(orch) == ["fix the tests"] and _users(app) == ["fix the tests"]
        assert app.prompt.text == ""
        await pilot.press(*"/clear", "enter")  # a fresh session in the window does not send it again
        await wait_until(pilot, lambda: app.ready is not None and app.ready.session_id != "s1")
        await pilot.pause()
        assert _sent(orch) == ["fix the tests"]


async def test_a_blank_message_sends_nothing() -> None:
    app, orch = _make(first_message="   ")
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.pause()
        assert _sent(orch) == [] and app.prompt.text == ""


async def test_with_a_reopened_session_the_message_goes_after_its_earlier_conversation() -> None:
    orch = ScriptedOrchestrator(ready(SESSIONS), [ANSWER], history=PAST)
    app, _ = _make(orch=orch, first_message="go on")
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await wait_until(pilot, lambda: _sent(orch) == ["go on"] and not app.busy)
        assert app.ready is not None and app.ready.history_follows
        assert _users(app) == ["an earlier question", "go on"]


async def test_the_message_waits_for_a_history_that_comes_late() -> None:
    """Rule 11 says the history is the next event, not that it comes at once: the message waits for it."""
    orch = ScriptedOrchestrator(ready(SESSIONS, history_follows=True), [ANSWER])
    app, _ = _make(orch=orch, first_message="go on")
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        for _ in range(5):
            await pilot.pause()
        assert _sent(orch) == [] and _users(app) == []
        orch._queue.put_nowait(PAST)
        await wait_until(pilot, lambda: _sent(orch) == ["go on"] and not app.busy)
        assert _users(app) == ["an earlier question", "go on"]


async def test_the_message_waits_for_the_line_that_stands_in_for_an_unreadable_history() -> None:
    """A route whose history cannot be read sends a `Notice` in its place, and says it follows (rule 11)."""
    orch = ScriptedOrchestrator(ready(SESSIONS, history_follows=True), [ANSWER], notices=["no history"])
    app, _ = _make(orch=orch, first_message="go on")
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await wait_until(pilot, lambda: _sent(orch) == ["go on"])
        children = list(app.transcript.query(".row"))
        notice = next(i for i, row in enumerate(children) if isinstance(row, DimRow) and "no history" in plain(row))
        user = next(i for i, row in enumerate(children) if isinstance(row, UserRow))
        assert notice < user


class _FailsToStart(ScriptedOrchestrator):
    async def start(self, options: SessionOptions) -> None:
        raise RuntimeError("no agent here")


class _EndsAtStart(ScriptedOrchestrator):
    async def start(self, options: SessionOptions) -> None:
        self._queue.put_nowait(SessionEnded("failed_to_start", error="not logged in"))


@pytest.mark.parametrize("kind", [_FailsToStart, _EndsAtStart])
async def test_a_session_that_never_opens_leaves_the_message_in_the_prompt_box(kind: type) -> None:
    orch = kind(ready(SESSIONS), [ANSWER])
    app, _ = _make(orch=orch, first_message="fix the tests")
    async with app.run_test(size=SIZE) as pilot:
        await wait_until(pilot, lambda: app.prompt.text == "fix the tests")
        assert _sent(orch) == [] and _users(app) == []


async def test_a_slash_command_on_the_command_line_runs_as_typed() -> None:
    app, orch = _make(first_message="/help")
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await wait_until(pilot, lambda: any(app._help_text() in plain(row) for row in rows(app, NoticeRow)))
        assert _sent(orch) == []


# --- -r with no id ----------------------------------------------------------------------------------------------


async def test_r_with_no_id_opens_the_picker_and_keeps_the_message_unsent() -> None:
    orch = ScriptedOrchestrator(ready(SESSIONS), [ANSWER], sessions=[PAGE])
    app, _ = _make(orch=orch, first_message="fix the tests", pick_session=True)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await wait_until(pilot, lambda: app.choice.is_open)
        assert app.choice.purpose == "sessions" and app.choice.title == SESSIONS_TITLE
        assert [c.args for c in orch.called("list_sessions")] == [(None,)]
        assert _sent(orch) == [] and app.prompt.text == "fix the tests"


async def test_r_with_no_id_then_a_pick_opens_that_session_with_the_message_still_unsent() -> None:
    opened = dataclasses.replace(ready(SESSIONS), session_id="s2", name="parser work")
    orch = ScriptedOrchestrator(ready(SESSIONS), [ANSWER], sessions=[PAGE], switches={"s2": [opened, PAST]})
    app, _ = _make(orch=orch, first_message="fix the tests", pick_session=True)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await wait_until(pilot, lambda: app.choice.is_open)
        await pilot.press("2")
        await wait_until(pilot, lambda: _users(app) == ["an earlier question"])
        assert [c.args for c in orch.called("open_session")] == [("s2",)]
        assert app.ready is not None and app.ready.session_id == "s2" and not app.choice.is_open
        assert _sent(orch) == [] and app.prompt.text == "fix the tests"


async def test_r_with_no_id_and_no_saved_session_says_so_and_stays_in_the_new_one() -> None:
    orch = ScriptedOrchestrator(ready(SESSIONS), [ANSWER], sessions=[[]])
    app, _ = _make(orch=orch, pick_session=True)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await wait_until(pilot, lambda: any(NO_SESSIONS in plain(row) for row in rows(app, NoticeRow)))
        assert not app.choice.is_open and _sent(orch) == []


async def test_r_with_no_id_on_a_route_with_no_session_list_is_one_line_and_a_new_session() -> None:
    app, orch = _make(PLAIN, first_message="fix the tests", pick_session=True)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await wait_until(pilot, lambda: any(NO_SESSION_LIST in plain(row) for row in rows(app, NoticeRow)))
        assert not app.choice.is_open and orch.called("list_sessions") == []
        assert _sent(orch) == [] and app.prompt.text == "fix the tests"


# --- the command line -------------------------------------------------------------------------------------------


def test_r_alone_asks_for_the_picker_and_reaches_no_session_option_as_an_id() -> None:
    args = cli.build_parser().parse_args(["-r"])
    assert args.resume is cli.PICK
    assert cli.session_options(args, cwd="/w").resume is None
    assert cli.start_asks(args) == {"pick_session": True}


def test_a_word_right_after_r_is_read_as_the_session_id() -> None:
    args = cli.build_parser().parse_args(["-r", "fix the tests"])
    assert cli.session_options(args, cwd="/w").resume == "fix the tests" and args.message is None
    assert cli.start_asks(args) == {}


def test_the_short_flags_and_the_message_reach_the_session_and_the_screen() -> None:
    args = cli.build_parser().parse_args(["-c", "--permission-mode", "plan", "fix the tests"])
    options = cli.session_options(args, cwd="/w")
    assert options.continue_last and options.mode == "plan" and options.resume is None
    assert cli.start_asks(args) == {"first_message": "fix the tests"}
    assert cli.start_asks(cli.build_parser().parse_args(["  "])) == {"first_message": "  "}  # the screen drops it


def test_version_prints_abcs_version_and_exits_0(capsys: pytest.CaptureFixture[str]) -> None:
    from agent_bridge import __version__

    with pytest.raises(SystemExit) as done:
        cli.main(["-v"])
    assert done.value.code == 0 and capsys.readouterr().out.strip() == f"abc {__version__}"


def test_r_with_no_id_and_c_together_is_refused(capsys: pytest.CaptureFixture[str],
                                                monkeypatch: pytest.MonkeyPatch) -> None:
    # Were the refusal gone, main would go on to start a real agent: fail here instead.
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: pytest.fail("-r -c went on to start a session"))
    with pytest.raises(SystemExit) as done:
        cli.main(["-r", "-c"])
    assert done.value.code == 2 and "two different sessions" in capsys.readouterr().err


def test_main_hands_the_asks_to_the_screen(monkeypatch: pytest.MonkeyPatch) -> None:
    made: list[dict[str, Any]] = []

    class _App:
        def __init__(self, orchestrator: Any, options: Any, **asks: Any) -> None:
            made.append(asks)
            self.return_code = 0

        def run(self) -> None:
            pass

        def session_to_reopen(self) -> None:
            return None

    monkeypatch.setattr(app_module, "ChatApp", _App)
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (object(), None))
    assert cli.main(["-r", "fix the tests"]) == 0
    assert cli.main(["fix the tests", "-r"]) == 0
    assert made == [{}, {"first_message": "fix the tests", "pick_session": True}]


# --- the message: what the reviews of the first part found -------------------------------------------------------


def _waiting(**ready_fields: Any) -> tuple[ChatApp, ScriptedOrchestrator]:
    """A reopened session whose history the test sends itself, late."""
    orch = ScriptedOrchestrator(ready(SESSIONS, history_follows=True, **ready_fields), [ANSWER, ANSWER])
    return _make(orch=orch, first_message="go on")


async def _settle(pilot) -> None:
    for _ in range(5):
        await pilot.pause()


async def test_the_message_waits_for_a_line_in_place_of_the_history_that_comes_late() -> None:
    app, orch = _waiting()
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await _settle(pilot)
        assert _sent(orch) == []
        orch._queue.put_nowait(Notice("no history"))
        await wait_until(pilot, lambda: _sent(orch) == ["go on"])


async def test_a_repeated_session_ready_before_the_history_does_not_send_the_message() -> None:
    app, orch = _waiting()
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        orch._queue.put_nowait(ready(SESSIONS))  # the same session again, say with its servers ready
        await _settle(pilot)
        assert _sent(orch) == []
        orch._queue.put_nowait(PAST)
        await wait_until(pilot, lambda: _sent(orch) == ["go on"] and not app.busy)
        assert _users(app) == ["an earlier question", "go on"]


async def test_a_history_that_fails_to_draw_still_lets_the_message_go() -> None:
    orch = ScriptedOrchestrator(ready(SESSIONS), [ANSWER], history=PAST)
    app, _ = _make(orch=orch, first_message="go on")

    async def broken(event: Any) -> None:
        raise RuntimeError("cannot draw it")

    app._ev_history = broken  # type: ignore[method-assign]
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await wait_until(pilot, lambda: _sent(orch) == ["go on"])


async def test_clear_while_the_message_waits_leaves_it_in_the_prompt_box_unsent() -> None:
    app, orch = _waiting()
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"/clear", "enter")
        await wait_until(pilot, lambda: app.ready is not None and app.ready.session_id == "new-1")
        await _settle(pilot)
        assert _sent(orch) == [] and app.prompt.text == "go on"


class _ReadyThenEnds(ScriptedOrchestrator):
    async def start(self, options: SessionOptions) -> None:
        await super().start(options)
        self._queue.put_nowait(SessionEnded("crashed", error="gone"))


async def test_a_session_that_ends_right_after_it_opens_leaves_the_message_in_the_prompt_box() -> None:
    app, orch = _make(orch=_ReadyThenEnds(ready(SESSIONS), [ANSWER]), first_message="fix the tests")
    async with app.run_test(size=SIZE) as pilot:
        await wait_until(pilot, lambda: app.ended)
        await _settle(pilot)
        assert _sent(orch) == [] and app.prompt.text == "fix the tests"


async def test_a_session_that_ends_while_the_message_waits_puts_it_ahead_of_the_draft() -> None:
    app, orch = _waiting()
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"draft")
        orch._queue.put_nowait(SessionEnded("crashed", error="gone"))
        await wait_until(pilot, lambda: app.ended)
        await _settle(pilot)
        assert _sent(orch) == [] and app.prompt.text == "go on\ndraft"


async def test_events_that_stop_while_the_message_waits_leave_it_in_the_prompt_box() -> None:
    app, orch = _waiting()
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        orch._queue.put_nowait(None)  # the stream ends with no SessionEnded
        await wait_until(pilot, lambda: app.prompt.text == "go on")
        assert _sent(orch) == []


async def test_a_new_session_in_place_of_the_one_asked_for_leaves_the_message_unsent() -> None:
    orch = ScriptedOrchestrator(ready(SESSIONS, fresh_instead=True), [ANSWER], notices=["no earlier session"])
    app, _ = _make(orch=orch, first_message="go on")
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await wait_until(pilot, lambda: any("no earlier session" in plain(r) for r in app.transcript.query(".row")))
        await _settle(pilot)
        assert _sent(orch) == [] and app.prompt.text == "go on"


async def test_a_sent_message_can_be_called_back_from_the_prompt_history() -> None:
    app, orch = _make(first_message="fix the tests")
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await wait_until(pilot, lambda: _sent(orch) == ["fix the tests"])
        assert app.history.entries[-1:] == ["fix the tests"]


@pytest.mark.parametrize("argv", [["-r", ""], ["--resume=", "fix it"], ["-r", "  "]])
def test_an_empty_session_id_is_refused(argv: list[str], capsys: pytest.CaptureFixture[str],
                                        monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: pytest.fail("an empty id went on to start a session"))
    with pytest.raises(SystemExit) as done:
        cli.main(argv)
    assert done.value.code == 2 and "empty session id" in capsys.readouterr().err


def test_r_then_two_dashes_picks_and_keeps_the_message() -> None:
    args = cli.build_parser().parse_args(["-r", "--", "fix the tests"])
    assert cli.start_asks(args) == {"first_message": "fix the tests", "pick_session": True}


async def test_a_switch_asked_while_the_message_is_on_its_way_waits_for_it(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio

    app, orch = _make(orch=ScriptedOrchestrator(ready(SESSIONS), [ANSWER, ANSWER], sessions=[PAGE]),
                      first_message="for s1 only")
    gate = asyncio.Event()
    real = app.add_row

    async def held(row: Any, *args: Any, **kwargs: Any) -> Any:
        if isinstance(row, UserRow):
            await gate.wait()
        return await real(row, *args, **kwargs)

    monkeypatch.setattr(app, "add_row", held)
    async with app.run_test(size=SIZE) as pilot:
        await wait_until(pilot, lambda: app.ready is not None)
        await pilot.pause()
        app.run_worker(app.submit("/resume s2"), group="submit", exit_on_error=False)
        for _ in range(5):
            await pilot.pause()
        gate.set()
        await wait_until(pilot, lambda: orch.called("send") and orch.called("open_session"))
        order = [c.name for c in orch.calls if c.name in ("send", "open_session")]
        assert order == ["send", "open_session"] and _sent(orch) == ["for s1 only"]


async def test_a_message_typed_while_the_old_rows_go_waits_in_the_prompt_box(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio

    from agent_bridge.chat.app import SWITCHING_LINE

    app, orch = _make(orch=ScriptedOrchestrator(ready(SESSIONS), [ANSWER, ANSWER], sessions=[PAGE]))
    gate = asyncio.Event()
    real = app._clear_rows

    async def slow() -> None:
        await gate.wait()
        await real()

    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        monkeypatch.setattr(app, "_clear_rows", slow)
        app.run_worker(app.submit("/resume s2"), group="submit", exit_on_error=False)
        await wait_until(pilot, lambda: bool(orch.called("open_session")))
        for _ in range(3):
            await pilot.pause()
        await app.submit("a follow-up")
        assert _sent(orch) == [] and app.prompt.text == "a follow-up" and app._flash_text == SWITCHING_LINE
        gate.set()
        await wait_until(pilot, lambda: app.ready is not None and app.ready.session_id == "s2")


async def test_messages_queued_for_the_session_left_go_back_to_the_prompt_box() -> None:
    app, orch = _make()
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        app.queue.extend(["first queued", "second queued"])
        app._draw_queue()
        app.prompt.set_text("a draft")
        await app.submit("/clear")
        await wait_until(pilot, lambda: app.ready is not None and app.ready.session_id != "s1")
        await pilot.pause()
        assert app.queue == [] and _sent(orch) == []
        assert app.prompt.text == "first queued\nsecond queued\na draft"


async def test_the_queue_is_not_sent_while_a_switch_is_on_its_way() -> None:
    app, orch = _make()
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        app.queue.append("queued")
        app._switching = "new_session"
        await app._send_queued()
        await pilot.pause()
        assert _sent(orch) == [] and app.queue == ["queued"]
        app._switching = None

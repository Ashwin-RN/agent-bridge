"""`/fast` on the screen (contract rule 17), driven headless against `ScriptedOrchestrator`: the agent's own faster tier
switched, set on or off, refused where the session offers none, its lines in the agent's words, its name on the bottom
line while it is on, its row in `/status`, a refusal shown, a change the agent made by itself, and print mode's
refusal. No test sleeps for a fixed time: each waits on a condition.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest
from test_chat_app import CAPS, SIZE, plain, ready, rows, started, wait_until
from test_chat_print import go
from test_chat_print import ready as print_ready
from test_chat_print import turn as print_turn

from agent_bridge.chat import theme
from agent_bridge.chat.app import (FAST_LABEL, FAST_OFF, FAST_ON, FAST_ON_BARE, FAST_STARTING, FAST_TAKES, NO_FAST,
                                   ChatApp)
from agent_bridge.chat.contract import (
    CallFailed,
    Capabilities,
    Choice,
    SessionOptions,
    SlashCommand,
    StateChanged,
    Unsupported,
)
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.chat.transcript import ErrorRow, NoticeRow

TIER = Choice("priority", "Fast", "2x speed, increased usage")
FAST_CAPS = dataclasses.replace(CAPS, fast=TIER)


@pytest.fixture(autouse=True)
def _state_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    state = tmp_path / "state"
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(state))
    return state


def _app(caps: Capabilities = FAST_CAPS, fast: bool | None = False, **scripted: object
         ) -> tuple[ChatApp, ScriptedOrchestrator]:
    orch = ScriptedOrchestrator(ready(caps, fast=fast), [], **scripted)  # type: ignore[arg-type]
    return ChatApp(orch, SessionOptions(cwd="/work"), tick=0.02), orch


def _notices(app: ChatApp) -> list[str]:
    """The notice rows' lines, without the mark each starts with."""
    return [plain(row).strip().split("  ", 1)[-1] for row in rows(app, NoticeRow)]


def _errors(app: ChatApp) -> list[str]:
    return [row.text for row in rows(app, ErrorRow)]


def _status_line(app: ChatApp, key: str) -> str | None:
    for line in app.status_text().splitlines()[1:]:
        if line.strip().startswith(key + " "):
            return line.strip()[len(key):].strip()
    return None


async def test_fast_alone_switches_it_on_then_off() -> None:
    app, orch = _app()
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await app.submit("/fast")
        await wait_until(pilot, lambda: app.fast is True)
        await app.submit("/fast")
        await wait_until(pilot, lambda: app.fast is False)
        assert [call.args for call in orch.called("set_fast")] == [(True,), (False,)]


async def test_fast_on_and_off_set_it_whatever_it_is_now() -> None:
    app, orch = _app(fast=True)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await app.submit("/fast on")
        await wait_until(pilot, lambda: len(orch.called("set_fast")) == 1)
        await app.submit("/fast OFF")
        await wait_until(pilot, lambda: app.fast is False)
        assert [call.args for call in orch.called("set_fast")] == [(True,), (False,)]


async def test_a_session_with_no_tier_says_so_and_calls_nothing() -> None:
    app, orch = _app(CAPS, fast=None)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await app.submit("/fast on")
        await wait_until(pilot, lambda: NO_FAST in _notices(app))
        assert not orch.called("set_fast")


async def test_a_tier_still_on_where_none_is_offered_is_shown_and_can_be_turned_off() -> None:
    """After a switch to a model that lists no tier the agent may keep the tier on: it costs quota, so it shows on
    the bottom line and in /status, and /fast and /fast off still turn it off; /fast on has nothing to turn on."""
    app, orch = _app(CAPS, fast=True)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        assert plain(app.footer_right) == f"Large {FAST_LABEL} · high"
        assert _status_line(app, "Fast") == "on"
        await app.submit("/fast on")
        await wait_until(pilot, lambda: NO_FAST in _notices(app))
        assert not orch.called("set_fast")
        await app.submit("/fast")
        await wait_until(pilot, lambda: FAST_OFF in _notices(app))
        assert [call.args for call in orch.called("set_fast")] == [(False,)]
        assert plain(app.footer_right) == "Large · high" and _status_line(app, "Fast") is None
        assert not _errors(app)
        await app.submit("/fast")  # off now, and none offered: there is nothing to switch
        await wait_until(pilot, lambda: _notices(app).count(NO_FAST) == 2)
        assert len(orch.called("set_fast")) == 1


async def test_where_abc_has_no_tier_a_fast_command_of_the_sessions_own_is_run_as_its_other_commands_are() -> None:
    commands = (SlashCommand("fast", "The agent's own fast mode"),)
    orch = ScriptedOrchestrator(ready(dataclasses.replace(CAPS, run_command=True), commands, fast=None), [])
    app = ChatApp(orch, SessionOptions(cwd="/work"), tick=0.02)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await app.submit("/fast on")
        await wait_until(pilot, lambda: len(orch.called("run_command")) == 1)
        assert orch.called("run_command")[0].args == ("fast", "on")
        assert NO_FAST not in _notices(app) and not orch.called("set_fast")


async def test_abcs_fast_wins_over_a_session_command_of_that_name_where_a_tier_is_offered() -> None:
    commands = (SlashCommand("fast", "The agent's own fast mode"),)
    orch = ScriptedOrchestrator(ready(dataclasses.replace(FAST_CAPS, run_command=True), commands, fast=False), [])
    app = ChatApp(orch, SessionOptions(cwd="/work"), tick=0.02)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await app.submit("/fast on")
        await wait_until(pilot, lambda: len(orch.called("set_fast")) == 1)
        assert not orch.called("run_command")


async def test_an_argument_other_than_on_or_off_is_refused_with_one_line() -> None:
    app, orch = _app()
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await app.submit("/fast now")
        await wait_until(pilot, lambda: FAST_TAKES in _errors(app))
        assert not orch.called("set_fast")


async def test_the_outcome_lines_use_the_agents_own_description() -> None:
    app, orch = _app()
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await app.submit("/fast on")
        await wait_until(pilot, lambda: "Fast is on: 2x speed, increased usage." in _notices(app))
        await app.submit("/fast off")
        await wait_until(pilot, lambda: FAST_OFF in _notices(app))
        assert FAST_ON.format(description=TIER.description) == "Fast is on: 2x speed, increased usage."


async def test_a_tier_with_no_description_is_on_with_no_more_words() -> None:
    app, orch = _app(dataclasses.replace(CAPS, fast=Choice("priority", "Fast")))
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await app.submit("/fast")
        await wait_until(pilot, lambda: FAST_ON_BARE in _notices(app))


async def test_the_bottom_line_shows_the_tiers_name_dim_beside_the_model_while_it_is_on() -> None:
    app, orch = _app()
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        assert plain(app.footer_right) == "Large · high"
        await app.submit("/fast on")
        await wait_until(pilot, lambda: plain(app.footer_right) == "Large Fast · high")
        content = app.footer_right.render()
        start = content.plain.index("Fast")
        assert any(span.start <= start and span.end >= start + 4 and span.style == theme.DIM
                   for span in content.spans)
        await app.submit("/fast off")
        await wait_until(pilot, lambda: plain(app.footer_right) == "Large · high")


async def test_status_has_a_fast_row_on_off_and_none_without_a_tier() -> None:
    app, orch = _app()
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        assert _status_line(app, "Fast") == "off"
        await app.submit("/fast on")
        await wait_until(pilot, lambda: app.fast is True)
        assert _status_line(app, "Fast") == "on (2x speed, increased usage)"
    other, _ = _app(CAPS, fast=None)
    async with other.run_test(size=SIZE) as pilot:
        await started(pilot, other)
        assert _status_line(other, "Fast") is None


async def test_a_refusal_shows_its_line_and_changes_nothing() -> None:
    app, orch = _app(fast_fails="Codex did not turn the faster tier on: not on this plan")
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await app.submit("/fast")
        await wait_until(pilot, lambda: "Codex did not turn the faster tier on: not on this plan" in _errors(app))
        assert app.fast is False and plain(app.footer_right) == "Large · high"
        assert not any(line.startswith("Fast is") for line in _notices(app))


async def test_a_change_the_agent_made_by_itself_is_shown() -> None:
    app, orch = _app(fast=True)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        assert plain(app.footer_right) == "Large Fast · high"
        orch.push(StateChanged(fast=False))
        await wait_until(pilot, lambda: FAST_OFF in _notices(app))
        assert plain(app.footer_right) == "Large · high"


async def test_a_new_session_starts_with_the_tier_its_session_ready_says() -> None:
    app, orch = _app(dataclasses.replace(FAST_CAPS, sessions=True), fast=True)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        orch.switches["new"] = [ready(dataclasses.replace(FAST_CAPS, sessions=True), session_id="s2", fast=False)]
        await app.submit("/clear")
        await wait_until(pilot, lambda: app.ready is not None and app.ready.session_id == "s2")
        assert app.fast is False and plain(app.footer_right) == "Large · high"


async def test_print_mode_refuses_fast_and_calls_nothing() -> None:
    orch = ScriptedOrchestrator(print_ready(Capabilities(fast=TIER), fast=False), [print_turn("t1")])
    result, out, err = await go(orch, "/fast on")
    assert result.code == 1 and out == "" and "/fast is a command of the chat screen" in err
    assert not orch.called("set_fast") and not orch.called("send")


async def test_the_stand_in_takes_off_while_a_tier_it_no_longer_offers_is_on_and_only_then() -> None:
    orch = ScriptedOrchestrator(ready(CAPS, fast=True), [])
    await orch.start(SessionOptions(cwd="/work"))
    with pytest.raises(Unsupported):
        await orch.set_fast(True)
    await orch.set_fast(False)
    with pytest.raises(Unsupported):
        await orch.set_fast(False)  # off now: there is no tier here
    await orch.close()


async def test_the_stand_in_ends_a_held_call_before_the_session_ends() -> None:
    orch = ScriptedOrchestrator(ready(FAST_CAPS, fast=False), [], fast_hold=True)
    await orch.start(SessionOptions(cwd="/work"))
    await orch.set_fast(True)
    await orch.close()
    events = [event async for event in orch.events()]
    assert [type(e).__name__ for e in events[1:]] == ["CallFailed", "SessionEnded"]
    assert isinstance(events[1], CallFailed) and events[1].call == "set_fast"


async def test_fast_typed_before_the_session_is_ready_says_it_is_starting_and_calls_nothing() -> None:
    """It read the empty capabilities of a session not there yet and said "This session has no faster tier."."""
    app, orch = _app()
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        app.ready = None  # as before the first SessionReady
        for line in ("/fast", "/fast on"):
            app.prompt.set_text(line)
            await pilot.press("enter")
        await wait_until(pilot, lambda: _notices(app).count(FAST_STARTING) == 2)
        assert NO_FAST not in _notices(app) and orch.called("set_fast") == []


async def test_a_switch_the_route_refuses_outright_shows_the_routes_line_once_and_changes_nothing() -> None:
    """Off while Codex is on another tier of its own raises `Unsupported` (rule 17): the line is the route's own."""
    app, orch = _app()
    line = "Fast is off. Codex is on its flex service tier, which /fast leaves as it is."

    async def refuse(on: bool) -> None:
        raise Unsupported(line)

    orch.set_fast = refuse  # type: ignore[method-assign]
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await app.submit("/fast off")
        await wait_until(pilot, lambda: bool(_errors(app)))
        await pilot.pause(0.1)
        assert _errors(app) == [line]
        assert app.fast is False and plain(app.footer_right) == "Large · high"
        assert not any(text.startswith("Fast is") for text in _notices(app))

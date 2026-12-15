"""The next message as Claude Code guesses it: shown dim, taken with Right or Tab, gone with the next turn."""

from __future__ import annotations

from pathlib import Path

import pytest

from agent_bridge.chat.app import PROMPT_HINT
from agent_bridge.chat.cli import build_parser, session_options
from agent_bridge.chat.contract import MessageGuess, TurnStarted
from agent_bridge.chat.settings import Settings, load_settings
from test_chat_app import SIZE, make, plain, screen_text, started, wait_until
from test_chat_claude import Session, _of, _ready, _steps


async def test_claude_code_is_asked_for_guesses_and_one_after_a_turn_is_passed_on(tmp_path: Path) -> None:
    steps = _steps("permission")
    last = max(n for n, s in enumerate(steps) if s["msg"].get("type") == "result")
    steps[last + 1:last + 1] = [{"dir": "in", "msg": {"type": "prompt_suggestion", "suggestion": "fix the\n empty list"}}]
    asked = next(s for s in steps if s["dir"] == "out" and s["msg"].get("type") == "user")
    early = steps.index(asked) + 1
    steps[early:early] = [{"dir": "in", "msg": {"type": "prompt_suggestion", "suggestion": "too late"}}]
    s = Session(tmp_path, steps)
    await _ready(s, guess=True)
    await s.orch.send("go")
    for _ in range(40):
        got = await s.until(lambda e: isinstance(e, MessageGuess) or type(e).__name__ == "ApprovalRequested", 10)
        if not got or isinstance(got[-1], MessageGuess):
            break
        await s.orch.answer(got[-1].request_id, got[-1].options[0].id)
    assert _of(s.events, MessageGuess) == [MessageGuess("fix the empty list")]
    assert "--prompt-suggestions" in s.records("start")[0]["argv"]
    await s.close()


@pytest.mark.parametrize("key", ["right", "tab"])
async def test_the_guess_fills_the_empty_prompt_and_is_not_sent_by_itself(key: str) -> None:
    app, orch = make()
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        orch.push(MessageGuess("fix the empty list"))
        await wait_until(pilot, lambda: "fix the empty list" in screen_text(app))
        await pilot.press("enter", "x", key)
        assert app.prompt.text.strip() == "x"  # something typed: the key does what it did
        await pilot.press("ctrl+u", key)
        await wait_until(pilot, lambda: app.prompt.text == "fix the empty list")
        assert not orch.called("send")


async def test_a_guess_goes_when_a_turn_starts_and_one_that_comes_in_it_is_not_shown() -> None:
    app, orch = make()
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        orch.push(MessageGuess("fix the empty list"))
        await wait_until(pilot, lambda: "fix the empty list" in screen_text(app))
        orch.push(TurnStarted("t1", origin="agent"), MessageGuess("another"))
        await wait_until(pilot, lambda: app.busy and app.prompt.placeholder == PROMPT_HINT)
        await pilot.pause(0.1)
        assert "another" not in screen_text(app) and not app.take_guess()


@pytest.mark.parametrize(("mode", "named"), [("default", "manual"), ("plan", "plan")])
async def test_a_waiting_message_leaves_the_mode_in_sight_and_says_how_to_send_it_now(mode: str, named: str) -> None:
    import dataclasses

    from test_chat_app import CAPS

    app, _ = make([[TurnStarted("t1")]], caps=dataclasses.replace(CAPS, steer=False), mode=mode)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"go", "enter")
        await wait_until(pilot, lambda: app.turn_id == "t1")
        await pilot.press(*"next", "enter")
        await wait_until(pilot, lambda: "ctrl+enter" in plain(app.footer_left))
        assert f"{named} mode on" in plain(app.footer_left).lower()


def test_a_window_asks_for_guesses_print_mode_and_a_saved_off_do_not(tmp_path: Path) -> None:
    def asks(saved: Settings, *argv: str) -> bool:
        return session_options(build_parser().parse_args(argv), str(tmp_path), saved).guess

    file = load_settings(tmp_path / "config.json")
    assert asks(file) and not asks(file, "-p", "hello")
    assert file.save(("guess",), "off") is None and not asks(load_settings(tmp_path / "config.json"))

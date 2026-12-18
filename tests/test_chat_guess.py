"""The next message as Claude Code guesses it: shown dim, taken with Right or Tab, gone with the next turn."""

from __future__ import annotations

from pathlib import Path


from agent_bridge.chat.cli import build_parser, session_options
from agent_bridge.chat.contract import MessageGuess
from agent_bridge.chat.settings import Settings, load_settings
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


def test_a_window_asks_for_guesses_print_mode_and_a_saved_off_do_not(tmp_path: Path) -> None:
    def asks(saved: Settings, *argv: str) -> bool:
        return session_options(build_parser().parse_args(argv), str(tmp_path), saved).guess

    file = load_settings(tmp_path / "config.json")
    assert not asks(file)  # off until `/config` turns it on
    assert file.save(("guess",), "on") is None
    file = load_settings(tmp_path / "config.json")
    assert asks(file) and not asks(file, "-p", "hello")
    assert file.save(("guess",), "off") is None and not asks(load_settings(tmp_path / "config.json"))

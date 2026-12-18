"""Claude Code's next-message guess is off until the owner turns it on (`/config`, `"guess": "on"`): each guess is a
small extra request of the plan."""

from __future__ import annotations

from pathlib import Path

from agent_bridge.chat.cli import build_parser, session_options
from agent_bridge.chat.settings import Settings, load_settings


def test_a_window_asks_for_guesses_only_once_the_setting_is_on(tmp_path: Path) -> None:
    def asks(saved: Settings, *argv: str) -> bool:
        return session_options(build_parser().parse_args(argv), str(tmp_path), saved).guess

    file = load_settings(tmp_path / "config.json")
    assert not asks(file)  # the shipped default: no guess, so no extra request of the plan
    assert file.save(("guess",), "on") is None
    on = load_settings(tmp_path / "config.json")
    assert asks(on) and not asks(on, "-p", "hello")

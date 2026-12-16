"""What is remembered of what each agent listed, for the model picker's columns of the agents a window is not on."""

from __future__ import annotations

from pathlib import Path

import pytest

from agent_bridge.chat import models_seen
from agent_bridge.chat.contract import ModelChoice

LEVELS = ("low", "medium", "high")
CODEX = (ModelChoice("sol", "GPT-6.2-Sol", efforts=LEVELS), ModelChoice("luna", "GPT-6-Luna"),
         ModelChoice("five", "GPT-5.5", "Previous generation"))


@pytest.fixture
def at(monkeypatch: pytest.MonkeyPatch):
    """Sets the clock."""
    return lambda now: monkeypatch.setattr(models_seen.time, "time", lambda: now)


def test_what_an_agent_listed_is_remembered_and_a_file_that_cannot_be_read_gives_nothing(tmp_path: Path) -> None:
    models_seen.remember(tmp_path, "codex", CODEX, LEVELS, "sol", "low")
    models_seen.remember(tmp_path, "agy", CODEX[:1], (), "sol", None)
    seen = models_seen.seen(tmp_path, "codex")
    assert (seen["models"], seen["model"], seen["effort"], seen["efforts"]) == (CODEX, "sol", "low", LEVELS)
    (tmp_path / "chat" / "models.json").write_text("not json", encoding="utf-8")
    assert models_seen.seen(tmp_path, "codex") == {"models": (), "efforts": (), "model": None, "effort": None, "plan": ""}


def test_a_plan_read_hours_ago_says_so_and_one_from_before_today_is_not_shown(tmp_path: Path, at) -> None:
    at(1000.0)
    models_seen.remember(tmp_path, "codex", CODEX, (), "sol", None, "weekly 36% left")
    plans = [models_seen.seen(tmp_path, "codex", now=1000.0 + hours * 3600)["plan"] for hours in (0, 3, 30)]
    assert plans == ["weekly 36% left", "weekly 36% left · 3h ago", ""]


def test_a_session_that_read_no_plan_keeps_the_one_read_before_with_its_age(tmp_path: Path, at) -> None:
    at(1000.0)
    models_seen.remember(tmp_path, "codex", CODEX, (), "sol", None, "weekly 36% left")
    models_seen.remember(tmp_path, "codex", CODEX, (), "sol", None)  # a new session, before its limits were read
    assert models_seen.seen(tmp_path, "codex", now=1000.0 + 3 * 3600)["plan"] == "weekly 36% left · 3h ago"

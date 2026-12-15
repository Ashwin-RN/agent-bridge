"""The model picker's columns: what each shows, what the keys do, and what is remembered of another agent."""

from __future__ import annotations

from pathlib import Path

from agent_bridge.chat.contract import ModelChoice
from agent_bridge.chat.model_grid import NARROW, Column, Grid, arrange, remember, remembered

LEVELS = ("low", "medium", "high")
CLAUDE = (ModelChoice("default", "Default"), ModelChoice("opus", "Opus 5.5", efforts=LEVELS),
          ModelChoice("fable", "Fable 5.2", efforts=LEVELS), ModelChoice("haiku", "Haiku 5.5"),
          ModelChoice("old", "Haiku 4.5"))
CODEX = (ModelChoice("sol", "GPT-6.2-Sol", efforts=LEVELS), ModelChoice("luna", "GPT-6-Luna"),
         ModelChoice("five", "GPT-5.5", "Previous generation"))
MIXED = (ModelChoice("neon", "Gemini 4 Neon"), ModelChoice("carbon", "Gemini 4 Carbon"),
         ModelChoice("opus", "Claude Opus 5.5"))


def _grid(**codex: object) -> Grid:
    return Grid([Column("claude", "Claude Code", CLAUDE, current="opus", effort="high", default="default", here=True),
                 Column("codex", "Codex", CODEX, default="sol", **codex)])  # type: ignore[arg-type]


def test_the_default_is_first_then_the_strongest_and_older_models_are_apart() -> None:
    now, older = arrange(CLAUDE, "default")
    assert [m.id for m in now] == ["default", "fable", "opus", "haiku"] and [m.id for m in older] == ["old"]
    now, older = arrange(CODEX, None)
    assert [m.id for m in now] == ["sol", "luna"] and [m.id for m in older] == ["five"]
    assert [m.id for m in arrange(MIXED, "carbon")[0]] == ["carbon", "neon", "opus"]  # the agent's own order


def test_an_older_model_in_use_is_in_sight() -> None:
    grid = Grid([Column("claude", "Claude Code", CLAUDE, current="old", here=True)])
    assert grid.model is not None and grid.model.id == "old"


def test_the_keys_move_between_agents_models_and_levels_and_enter_picks() -> None:
    grid = _grid()
    assert grid.key("right") and grid.level() == "high"  # the last one: it stays
    grid.key("left")
    column, model, level = grid.pick() or (None, None, None)
    assert column and model and (column.agent, model.id, level) == ("claude", "opus", "medium")
    grid.key("tab")
    grid.key("down")
    column, model, level = grid.pick() or (None, None, None)
    assert column and model and (column.agent, model.id, level) == ("codex", "luna", None)
    grid.key("down")
    assert grid.model is None and grid.pick() is None and grid.column.shown[-1].id == "five"  # "More models" opened
    assert not grid.key("enter")


def test_a_number_selects_that_row_of_the_column() -> None:
    grid = _grid()
    assert grid.number("4") and grid.model is not None and grid.model.id == "haiku"
    assert not grid.number("9") and not grid.number("0")
    assert "4. Haiku 5.5" in grid.draw(NARROW).plain


def test_letters_jump_to_a_model_in_any_column() -> None:
    grid = _grid()
    for letter in "lu":
        assert grid.key(letter, letter)
    assert grid.column.agent == "codex" and grid.model is not None and grid.model.id == "luna"


def test_a_column_that_cannot_be_picked_from_says_why() -> None:
    grid = _grid(refused="A turn is running")
    grid.key("tab")
    assert grid.pick() is None and "A turn is running" in grid.draw(NARROW).plain


def test_a_wide_window_shows_every_agent_and_a_narrow_one_the_models_of_one() -> None:
    grid = _grid()
    wide, narrow = grid.draw(NARROW).plain, grid.draw(NARROW - 1).plain
    assert "Opus 5.5" in wide and "GPT-6.2-Sol" in wide
    assert "Codex" in narrow and "Opus 5.5" in narrow and "GPT-6.2-Sol" not in narrow


def test_what_an_agent_listed_is_remembered_and_an_unknown_one_offers_its_default(tmp_path: Path) -> None:
    remember(tmp_path, "codex", CODEX, LEVELS, "sol", "low")
    remember(tmp_path, "agy", MIXED, (), "neon", None)
    column = remembered(tmp_path, "codex", "Codex")
    assert (column.models, column.current, column.effort, column.efforts) == (CODEX, "sol", "low", LEVELS)
    (tmp_path / "chat" / "models.json").write_text("not json", encoding="utf-8")
    grid = Grid([remembered(tmp_path, "codex", "Codex")])
    picked = grid.pick()
    assert picked is not None and picked[1].id == ""  # its own default: no model is asked for


def test_a_plan_read_hours_ago_says_so_and_one_from_before_today_is_not_shown(tmp_path: Path) -> None:
    remember(tmp_path, "codex", CODEX, (), "sol", None, "weekly 36% left", now=1000.0)
    plans = [remembered(tmp_path, "codex", "Codex", now=1000.0 + hours * 3600).plan for hours in (0, 3, 30)]
    assert plans == ["weekly 36% left", "weekly 36% left · 3h ago", ""]

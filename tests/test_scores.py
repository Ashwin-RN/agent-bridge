"""The public scores read again, the choice moving with them, and the owner's own choice for a kind of job."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import pytest

from agent_bridge import model_names, pick, scores
from agent_bridge.chat.fresh import Listed, Refresher
from agent_bridge.chat.contract import ModelChoice
from agent_bridge.chat.settings import load_settings
from agent_bridge.config import classify_quota_pool
from test_chat_app import SIZE, make, screen_text, started, wait_until
from test_pick import ask, world  # noqa: F401 - `world` is a fixture

HELD = scores.table()
SPOKEN = {"low": "Low", "medium": "Medium", "high": "High", "xhigh": "xHigh", "max": "Max"}


def source(move: float = 0.0, day: str = "2027-01-01", **changed: float) -> list[dict[str, Any]]:
    """The source's agent table: the one held, every score moved by `move`, the models in `changed` set apart."""
    return [{"model_name": f"{r.model} ({SPOKEN[r.level]})", "category": "overall", "leaderboard_publish_date": day,
             "score": changed.get(r.model.split()[-1].lower(), r.score) + move, "cost_per_task_p50": r.cost or 0.1}
            for r in HELD[1]]


def code(rows: list[dict[str, Any]], **changed: float) -> list[dict[str, Any]]:
    out = []
    for r in rows:
        index = 1150 + 1000 * changed.get(r["model_name"].split()[-2].lower(), r["score"])
        out.append({"model_name": r["model_name"], "category": "code", "index_score": index,
                    "index_score_ci_lower": index - 60, "index_score_ci_upper": index + 60})
    return out


def test_a_scale_that_moved_as_a_whole_changes_no_choice() -> None:
    found = scores.combined(source(move=0.05), [], HELD)
    assert found is not None and found[0] == "2027-01-01"
    assert {(r.model, r.level): r.score for r in found[1]} == pytest.approx(
        {(r.model, r.level): r.score for r in HELD[1]}, abs=1e-3)


def test_a_model_better_than_before_is_and_one_gone_from_the_source_stays() -> None:
    rows = [r for r in source(hydrogen=0.30) if "Haiku" not in r["model_name"]]
    found = scores.combined(rows, [], HELD)
    assert found is not None
    by_name = {r.model: r for r in found[1]}
    assert by_name["Gemini 4 Hydrogen"].score == pytest.approx(0.30, abs=1e-3) and "Claude Haiku 5.5" in by_name


def test_a_doubtful_table_changes_nothing() -> None:
    good = source()
    for bad in (source(day="2026-01-01"), source(day="soon"), source(move=0.5), good[:3],
                [{**good[0], "score": 900.0}, *good[1:]], []):
        assert scores.combined(bad, [], HELD) is None


def test_the_score_for_code_counts_only_where_it_is_told_apart() -> None:
    rows = source()
    found = scores.combined(rows, code(rows, hydrogen=0.02), HELD)
    assert found is not None
    marked = {r.model: r.code for r in found[1] if r.code is not None}
    assert set(marked) == {"Gemini 4 Hydrogen"} and marked["Gemini 4 Hydrogen"] < 0.1
    one = pick.Candidate("neon", "h", "h", "xhigh", 0.165, 1.0, marked["Gemini 4 Hydrogen"])
    assert one.good("review") < 0.1 and one.good("hard") == 0.165


def test_every_page_is_read_or_nothing() -> None:
    rows = [{"n": n} for n in range(250)]

    def serve(cut: int) -> Any:
        def open_url(request: Any, timeout: float) -> Any:
            assert request.get_header("User-agent") == "abc"
            offset = int(request.full_url.split("offset=")[1].split("&")[0])
            page = rows[offset:offset + 100][:cut if offset == 200 else 100]
            return io.BytesIO(json.dumps({"num_rows_total": 250, "rows": [{"row": r} for r in page]}).encode())
        return open_url

    assert scores.fetch("agent", open_url=serve(50)) == rows
    with pytest.raises(ValueError):
        scores.fetch("agent", open_url=serve(0))


def test_the_source_is_asked_once_a_day_and_a_failure_keeps_the_table(tmp_path: Path) -> None:
    asked: list[str] = []

    def get(config: str) -> list[dict[str, Any]]:
        asked.append(config)
        return source(hydrogen=0.30) if config == "agent" else []

    def broken(config: str) -> list[dict[str, Any]]:
        asked.append(config)
        raise OSError("no network")

    assert scores.refresh(tmp_path, now=1e9, get=broken) is False and scores.table(tmp_path) == HELD
    assert scores.refresh(tmp_path, now=1e9 + 3600, get=get) is False and len(asked) == 1
    assert scores.refresh(tmp_path, now=1e9 + 90_000, get=get) is True
    assert scores.table(tmp_path)[0] == "2027-01-01"
    assert "CC BY 4.0" in scores.kept_path(tmp_path).read_text(encoding="utf-8")
    scores.kept_path(tmp_path).write_text("{", encoding="utf-8")
    assert scores.table(tmp_path) == HELD


LISTS = {"codex": Listed((ModelChoice("gpt-6-luna", "GPT-6-Luna"), ModelChoice("gpt-6.1-terra", "GPT-6.1 Terra"))),
         "agy": Listed((ModelChoice("gemini-4-hydrogen", "Gemini 4 Hydrogen"),
                        ModelChoice("gemini-4-carbon", "Gemini 4 Carbon")))}


def refresher(folder: Path, get: Any, clock: Any = lambda: 1e9) -> Refresher:
    async def read(agent: str, settings: Any) -> Listed | None:
        return LISTS.get(agent)

    async def installed(agent: str, settings: Any) -> None:
        return None

    return Refresher(folder, None, ("codex", "agy"), read=read, installed=installed, latest=lambda agent: None,
                     first_after=0.0, clock=clock, scores_from=get)


async def test_a_choice_that_moves_is_said_once(tmp_path: Path) -> None:
    now = [1e9]
    table = [source()]
    one = refresher(tmp_path, lambda config: table[0] if config == "agent" else [], lambda: now[0])
    assert await one.once() == []
    now[0] += 90_000
    table[0] = source(day="2027-02-01", hydrogen=0.30)
    lines = await one.once()
    assert len(lines) == 1 and "Hydrogen 4 xhigh" in lines[0] and "Carbon 4 high" in lines[0] and "hard" in lines[0]
    now[0] += 90_000
    assert await one.once() == []


async def test_jobs_shows_where_each_kind_goes_and_gives_one_another_model(tmp_path: Path) -> None:
    app, _ = make()
    (tmp_path / "chat").mkdir()
    app.settings = load_settings(tmp_path / "chat" / "config.json")
    app.refresher = refresher(tmp_path, None)
    await app.refresher.once()
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"/jobs", "enter")
        await wait_until(pilot, lambda: "look-up" in screen_text(app) and "Luna 6 low" in screen_text(app))
        assert "Saved" in app._jobs_command("edit carbon high")
        assert pick.fixed(tmp_path, "edit") == ("neon", "gemini-4-carbon", "high")
        assert "your choice" in app._jobs_command("")
        assert "Nothing is changed" in app._jobs_command("edit unheard-of")
        assert "KIND" in app._jobs_command("cooking luna")
        assert pick.fixed(tmp_path, "edit") is not None
        app._jobs_command("edit auto")
    assert pick.fixed(tmp_path, "edit") is None and load_settings(tmp_path / "chat" / "config.json").problem is None


async def test_the_owners_choice_takes_the_job_and_a_named_model_still_wins(world: Any) -> None:  # noqa: F811
    manager, folder = world
    settings = load_settings(manager.settings.state_dir / "chat" / "config.json")
    assert settings.save(("jobs", "look-up"), "neon gemini-4-neon high") is None
    chosen = ask(manager, folder, kind="look-up")
    assert (chosen.backend, chosen.model, chosen.effort) == ("neon", "gemini-4-neon", "high")
    assert "your own choice" in (chosen.pick or {})["why"]
    assert ask(manager, folder, kind="look-up", backend="codex").backend == "codex"
    assert ask(manager, folder, kind="look-up", backend="codex", model="luna").model == "luna"
    assert ask(manager, folder, kind="read").backend == "codex"
    await manager.shutdown()


def test_a_typed_name_finds_the_newest_of_its_family(tmp_path: Path) -> None:
    path = model_names.models_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"codex": {"models": [
        {"id": "gpt-6.2-astra", "label": "GPT-6.2-Astra"}, {"id": "gpt-6.10-astra", "label": "GPT-6.10-Astra"}]}}))
    found = [pick.find(tmp_path, words) for words in ("astra", "Astra 6.2 high", "gpt-6.2-astra", "luna")]
    assert [f and (f[1], f[3]) for f in found] == [("gpt-6.10-astra", None), ("gpt-6.2-astra", "high"),
                                                   ("gpt-6.2-astra", None), None]


async def test_the_tools_fit_their_budget_with_the_longest_list_of_names(tmp_path: Path) -> None:
    import dataclasses

    from agent_bridge.nesting import NOT_NESTED
    from agent_bridge.server import create_server
    from test_budgets import TOOLS_BUDGET
    from test_surface import _settings

    settings = dataclasses.replace(_settings(tmp_path))
    path = model_names.models_path(settings.state_dir)
    path.parent.mkdir(parents=True)
    words = ("Abcdefghijklmnopqrs", "Bbcdefghijklmnopqrs", "Cbcdefghijklmnopqrs", "Dbcdefghijklmnopqrs")
    path.write_text(json.dumps({agent: {"models": [{"id": w, "label": f"GPT-7-{w}"} for w in words]}
                                for agent in ("codex", "agy")}))
    assert len(model_names.names(settings.state_dir)) > 150
    server, manager = create_server(settings=settings, nesting=NOT_NESTED)
    tools = [t.model_dump(by_alias=True, exclude_none=True, mode="json") for t in await server.list_tools()]
    await manager.shutdown()
    assert len(json.dumps(tools, ensure_ascii=False)) <= TOOLS_BUDGET


def test_before_any_plan_was_read_nothing_is_said_of_a_choice(tmp_path: Path) -> None:
    assert pick.leaders(tmp_path, classify_quota_pool, ("codex", "agy")) == {}

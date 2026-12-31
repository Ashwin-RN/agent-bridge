"""The choice of a job's model since 2026-12-25: levels the public table has not measured, both windows of a plan,
models the owner avoids, the lead's own choice with a reason, the list it chooses from, and the counts per model."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_bridge import model_names, model_notes, pick, scores
from agent_bridge.chat import job_commands, trace
from agent_bridge.chat.agents import catalog, tally
from agent_bridge.chat.agents.job import AgentError
from agent_bridge.chat.contract import TaskUpdated, TurnEnded, TurnStarted
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.chat.settings import load_settings
from agent_bridge.config import classify_quota_pool
from agent_bridge.quota import build_quota_view
from agent_bridge.storage import BridgeStore
from test_abc_agent_command import abc_agent, shell_env
from test_abc_agent_manager import Routes, make_manager, ready, request, settle, turn

LEVELS = ["low", "medium", "high", "xhigh"]
CODEX = [{"id": "gpt-6.3-astra", "label": "GPT-6.3-Astra", "efforts": LEVELS},
         {"id": "gpt-6-luna", "label": "GPT-6-Luna", "efforts": LEVELS}]
AGY = [{"id": "gemini-4-neon", "label": "Gemini Neon", "efforts": LEVELS}]
CLAUDE = [{"id": "default", "label": "Default (recommended)", "efforts": LEVELS},
          {"id": "fable", "label": "Fable 5.2", "efforts": LEVELS}, {"id": "opus", "label": "Opus 5.6", "efforts": LEVELS}]


def row(model: str, level: str, score: float, cost: float, code: float | None = None) -> scores.Row:
    return scores.Row(model, level, score, cost, code)


TABLE = (row("GPT-6.3 Astra", "medium", 0.21, 0.78), row("GPT-6.3 Astra", "max", 0.29, 4.09),
         row("GPT-6 Luna", "low", -0.09, 0.01), row("GPT-6 Luna", "medium", -0.05, 0.03),
         row("GPT-6 Luna", "max", -0.01, 0.1), row("Gemini 4 Neon", "xhigh", 0.24, 2.55, 0.2),
         row("Claude Opus 5.5", "high", 0.18, 2.45), row("Claude Fable 5.2", "max", 0.35, 11.0))


@pytest.fixture
def plans(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Three plans' lists, the table above, and an empty Codex home."""
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex-home"))
    monkeypatch.setattr(scores, "table", lambda state_dir=None: ("2026-12-17", TABLE))
    path = model_names.models_path(tmp_path / "state")
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"codex": {"models": CODEX}, "agy": {"models": AGY}, "claude": {"models": CLAUDE}}),
                    encoding="utf-8")
    return tmp_path


def config(plans: Path, **settings: Any) -> None:
    (plans / "state" / "chat" / "config.json").write_text(json.dumps(settings), encoding="utf-8")


def choice(plans: Path, kind: str, size: str = "normal", pools: Any = None) -> tuple[str, str]:
    from agent_bridge.config import classify_quota_pool

    found = pick.pick(pick.candidates(plans / "state"), kind, size, pools or {}, pool_of=classify_quota_pool)
    assert found is not None
    return found.model, found.effort


def window(left: float, hours: float) -> dict[str, Any]:
    return {"left_percent": left, "reset_time": (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat()}


def keep_reading(plans: Path, backend: str, **windows: tuple[float, float]) -> None:
    store = BridgeStore(plans / "state", max_stored_jobs=50)
    names = {"weekly": "weekly", "five_hour": "5h"}
    store.set_cached_quota(backend, {"backend": backend, "pool": backend, "status": "ok", "windows": [
        {"id": names[name], "window": names[name], "used_percent": 100 - left, "remaining_percent": left,
         "reset_time": window(left, hours)["reset_time"]} for name, (left, hours) in windows.items()]})


def add_bridge_job(conn: sqlite3.Connection, name: str, backend: str, model: str, effort: str | None, status: str,
                   usage: dict[str, int] | None, kind: str | None) -> None:
    """A finished job of the bridge as it keeps one: the columns the counts read, the rest filled as the table asks."""
    given = {"job_id": name, "backend": backend, "model": model, "effort": effort, "status": status,
             "usage_json": json.dumps(usage) if usage else None,
             "provider_metrics_json": json.dumps({"pick": {"kind": kind} if kind else None})}
    for _, column, kind_of, required, default, _ in conn.execute("PRAGMA table_info(jobs)").fetchall():
        if required and default is None and column not in given:
            given[column] = 0 if kind_of.upper() in ("INTEGER", "REAL") else ""
    conn.execute(f"INSERT INTO jobs ({', '.join(given)}) VALUES ({', '.join('?' * len(given))})", tuple(given.values()))


def every_route(**more: Any) -> Routes:
    return Routes(**{"codex": [ScriptedOrchestrator(ready("read-only"), [turn("t1", "ok"), turn("t2", "more")])
                               for _ in range(4)],
                     "claude": [ScriptedOrchestrator(ready("dontAsk"), [turn("t1", "ok")]) for _ in range(3)],
                     "agy": [ScriptedOrchestrator(ready("default"), [turn("t1", "ok")]) for _ in range(3)], **more})


# --- the levels, the plans and the models avoided ---


def test_a_level_the_table_has_not_measured_is_worked_out_and_a_guess_counts_for_less(plans: Path) -> None:
    found = {(c.model, c.effort): c for c in pick.candidates(plans / "state")}
    low, medium, high, xhigh = (found["gpt-6.3-astra", level] for level in LEVELS)
    assert [one.measured for one in (low, medium, high, xhigh)] == [False, True, False, True]
    assert high.score == pytest.approx((medium.score + xhigh.score) / 2) and medium.cost < high.cost < xhigh.cost
    assert low.cost < medium.cost and low.score < medium.score - (high.score - medium.score)
    assert found["gemini-4-neon", "high"].good("review") < found["gemini-4-neon", "xhigh"].good("review")
    assert ("opus", "xhigh") not in found  # nothing says how much better than high it is


def test_what_a_plan_includes_more_of_costs_less_and_only_for_the_version_noted(plans: Path) -> None:
    note = model_notes.find("GPT-6.3-Astra")
    assert note is not None and note.share > 1
    now, later = (pick.rated(pick.Listed("codex", "x", label, tuple(LEVELS)), TABLE)[1].cost
                  for label in ("GPT-6.3-Astra", "GPT-6.4-Astra"))
    assert later == pytest.approx(now * note.share)


def test_low_effort_gets_only_light_work_and_the_better_of_two_about_as_dear_wins(plans: Path) -> None:
    config(plans, avoid=["luna"])
    for kind in pick.KINDS:
        model, level = choice(plans, kind)
        assert model == "gpt-6.3-astra" and (level == "low") == (kind in pick.LIGHT), kind
    assert choice(plans, "hard", "large") == ("gpt-6.3-astra", "high")  # a higher level before a dearer model
    near = [pick.Candidate("codex", "a", "a", "high", 0.2, 1.0), pick.Candidate("codex", "b", "b", "high", 0.3, 1.4),
            pick.Candidate("codex", "c", "c", "high", 0.4, 1.6)]
    picked = pick.pick(near, "build", "normal", {}, pool_of=lambda backend, model: backend)
    assert picked is not None and picked.model == "b"


def test_the_better_model_of_the_picked_ones_plan_has_the_job_when_it_is_about_as_dear() -> None:
    found = [pick.Candidate("one", "a", "a", "high", 0.1, 1.0), pick.Candidate("two", "b", "b", "high", 0.2, 1.4),
             pick.Candidate("two", "c", "c", "high", 0.3, 2.0), pick.Candidate("two", "d", "d", "high", 0.4, 2.2),
             pick.Candidate("one", "e", "e", "high", 0.5, 2.0)]
    picked = pick.pick(found, "look-up", "normal", {}, pool_of=lambda backend, model: backend)
    assert picked is not None and picked.model == "c"


def test_the_five_hours_of_a_plan_count_beside_its_week() -> None:
    now = datetime.now(timezone.utc)
    even = pick.weight("codex", {"weekly": window(50, 84)}, now)
    tight = pick.weight("codex", {"weekly": window(50, 84), "five_hour": window(20, 4.5)}, now)
    assert even == pytest.approx(1, abs=0.01) and tight is not None and tight > 3
    assert pick.weight("codex", {"weekly": window(90, 84), "five_hour": window(1, 4)}, now) is None
    ending = pick.weight("codex", {"weekly": window(80, 12), "five_hour": window(100, 4.99)}, now)
    assert ending == pick.weight("codex", {"weekly": window(80, 12)}, now) < 1  # a week about to end stays cheap


async def test_a_model_the_owner_avoids_is_picked_for_nothing_and_still_there_by_name(plans: Path) -> None:
    assert choice(plans, "look-up")[0] == "gpt-6-luna"
    refresher, settings = SimpleNamespace(state_dir=plans / "state", agents=("codex", "claude", "agy")), load_settings(
        plans / "state" / "chat" / "config.json")
    assert job_commands.jobs(refresher, settings, "avoid luna").startswith("Saved")
    assert choice(plans, "look-up")[0] != "gpt-6-luna" and load_settings(settings.path).avoid == settings.avoid == ["luna"]
    assert "No job goes to Luna" in job_commands.jobs(refresher, settings, "")
    manager = make_manager(plans, every_route(), [])
    named = await manager.start(request(plans, kind="look-up", model="luna"))
    assert named.chosen.model == "gpt-6-luna"
    with pytest.raises(AgentError, match="wants no job on GPT-6-Luna unless they name it"):
        await manager.start(request(plans, kind="look-up", model="luna", why="it is cheap"))
    await manager.close()
    assert "Nothing is changed" in job_commands.jobs(refresher, settings, "avoid unheard-of")
    assert job_commands.jobs(refresher, settings, "allow luna").startswith("Saved")
    assert choice(plans, "look-up")[0] == "gpt-6-luna" and "avoid" not in json.loads(settings.path.read_text("utf-8"))
    others = load_settings(settings.path)  # a second window, and a file written by an editor that puts a mark in front
    settings.path.write_text(json.dumps({"avoid": ["terra"], "vim": True}), encoding="utf-8-sig")
    assert pick.avoided(plans / "state") == {"terra"}
    for name, window_of in (("luna", settings), ("astra", others)):
        assert job_commands.jobs(refresher, window_of, f"avoid {name}").startswith("Saved")
    assert json.loads(settings.path.read_text("utf-8")) == {"avoid": ["astra", "luna", "terra"], "vim": True}
    assert job_commands.jobs(refresher, settings, "avoid neon").startswith("Saved")  # nothing scored is left to pick
    assert job_commands.jobs(refresher, settings, "avoid opus").startswith("Saved")
    assert "No job goes to Astra or Luna or Neon or Opus or Terra" in job_commands.jobs(refresher, settings, "")


# --- the lead's own choice ---


async def test_the_lead_may_choose_a_model_with_a_reason_which_its_row_shows(plans: Path) -> None:
    events: list[Any] = []
    manager = make_manager(plans, every_route(), events)
    job = await manager.start(request(plans, kind="review", model="neon", why="another maker's eye\non the locking"))
    assert (job.chosen.model, job.chosen.effort) == ("gemini-4-neon", "xhigh")  # no level named: the one that fits
    told = [event for event in events if isinstance(event, TaskUpdated)]
    assert told and told[0].label == "review, lead's choice: another maker's eye on the locking"
    long = await manager.start(request(plans, kind="review", name="long", model="neon", why="so \u202e\x1b[2J" + "very " * 80))
    row = next(event.label for event in events if isinstance(event, TaskUpdated) and event.name == "long")
    assert row.isprintable() and len(row) < 70 and long.chosen.reason.startswith("so [2Jvery very")  # model and state fit
    owners = await manager.start(request(plans, kind="review", name="named", model="astra low"))
    row = next(event.label for event in events if isinstance(event, TaskUpdated) and event.name == "named")
    assert owners.chosen.named and row == "review, a model you named"
    level = await manager.start(request(plans, kind="review", name="two", model="astra low", why="a quick look"))
    assert (level.chosen.model, level.chosen.effort) == ("gpt-6.3-astra", "low")
    fable = await manager.start(request(plans, kind="hard", name="three", model="fable", why="Opus fell short twice"))
    assert fable.chosen.model == "fable"  # no model is shut out
    await manager.close()


async def test_the_owners_choice_and_a_plan_that_is_used_up_come_before_the_leads(plans: Path) -> None:
    config(plans, jobs={"review": "claude opus high"})
    keep_reading(plans, "codex", weekly=(4, 80))
    manager = make_manager(plans, every_route(), [])
    job = await manager.start(request(plans, kind="review", model="astra", why="it is better"))
    assert (job.chosen.model, job.chosen.reason) == ("opus", "") and "own choice (/jobs)" in job.chosen.why
    with pytest.raises(AgentError, match="is all but used up, so it is kept for jobs the owner names"):
        await manager.start(request(plans, kind="build", model="astra", why="it is better"))
    named = await manager.start(request(plans, kind="build", name="named", model="astra medium"))
    assert named.chosen.named
    await manager.close()


async def test_the_lead_gets_no_way_round_what_the_owner_avoids(plans: Path) -> None:
    config(plans, avoid=["luna", "opus"], jobs={"writing": "codex gpt-6.3-astra high"})
    manager = make_manager(plans, every_route(), [])
    for model in ("claude:opus[1m]", "claude:default", "default", "codex:gpt-6-luna-latest", "codex:luna", "claude:opus high"):
        with pytest.raises(AgentError, match="not one of the models to choose from|wants no job on|no plan lists"):
            await manager.start(request(plans, kind="review", model=model, why="it is better"))
    job = await manager.start(request(plans, kind="writing", model="no such model", why="a typo"))
    assert (job.chosen.model, job.chosen.effort) == ("gpt-6.3-astra", "high")  # the owner's choice stands before it
    await manager.close()


async def test_a_leads_choice_that_does_not_start_hands_the_job_on(plans: Path) -> None:
    from test_abc_agent_manager import _fail_to_start

    broken = ScriptedOrchestrator(ready("default"))
    broken.start = _fail_to_start(broken)  # type: ignore[method-assign]
    manager = make_manager(plans, every_route(agy=[broken]), [])
    job = await manager.start(request(plans, kind="review", model="neon", why="another maker"))
    await settle(manager, job.id)
    assert job.outcome == "finished" and job.chosen.route != "agy" and job.chosen.reason == ""
    await manager.close()


async def test_the_command_lists_the_models_and_takes_the_reason(plans: Path) -> None:
    config(plans, avoid=["luna"])
    keep_reading(plans, "codex", weekly=(62, 100), five_hour=(60, 1))
    manager = make_manager(plans, every_route(), [])
    await manager.open()
    env = shell_env(manager)
    try:
        code, out, err = await abc_agent(env, plans, "models")
        assert code == 0, err
        lines = {line.split(":")[0]: line for line in out.splitlines()}
        assert "62% of its week left, 60% of its five hours left" in out
        note = model_notes.find("GPT-6.3-Astra")
        assert note is not None and note.good in lines["- Astra 6.3"] and "medium 21/26" in lines["- Astra 6.3"]
        assert "low ~" in lines["- Astra 6.3"] and "unless they name it" in lines["- Luna 6"]
        assert "- Fable 5.2" in lines and "Default" not in out
        assert f"look-up, read: {pick.spoken('GPT-6.3-Astra', 'low')}" in out and model_notes.checked() in out
        code, out, _ = await abc_agent(env, plans, "models", "--json")
        assert code == 0 and json.loads(out)["picks"]["look-up"] == "Astra 6.3 low"
        code, out, err = await abc_agent(env, plans, "start", "--kind", "review", "--size", "small", "--name", "look",
                                         "--model", "neon high", "--why", "another maker", "--brief", "Look.")
        assert code == 0 and "Gemini Neon high (the lead's choice: another maker)" in out, err
        for given, said in ((("--why", "no model"), "name it with --model"),
                            (("--model", "luna", "--why", " "), "--why is empty")):
            code, _, err = await abc_agent(env, plans, "start", "--kind", "review", "--size", "small", "--name", "look",
                                           *given, "--brief", "Look.")
            assert code == 2 and said in err
    finally:
        await manager.close()


def test_each_name_in_the_list_finds_the_model_it_stands_by(plans: Path) -> None:
    from agent_bridge.config import Settings

    path = model_names.models_path(plans / "state")
    saved = json.loads(path.read_text("utf-8"))
    saved["agy"]["models"].append({"id": "claude-opus-5-6", "label": "Claude Opus 5.6", "efforts": LEVELS})
    path.write_text(json.dumps(saved), encoding="utf-8")
    routes = ("codex", "claude", "agy")
    rows = [row for plan in catalog.models(plans / "state", Settings.from_env(), routes)[1]["plans"] for row in plan["models"]]
    assert {row["name"] for row in rows} >= {"Opus 5.6", "claude:Opus 5.6"}
    for row in rows:
        found = pick.find(plans / "state", f"{row['name']} high")
        assert found is not None and found[1:] == (row["model"], found[2], "high") and pick.AGENTS[row["route"]] == found[0]
    path.write_text("{}", encoding="utf-8")  # before the plans are read there is nothing to choose
    assert catalog.models(plans / "state", Settings.from_env(), routes)[1]["plans"] == []


async def test_a_plan_that_does_not_answer_is_asked_again_only_later(plans: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_bridge.chat.plans import Plans

    asked: list[str] = []

    async def silent(self: Plans, names: Any, ttl: float) -> dict[str, Any]:
        asked.extend(names)
        raise OSError("signed out")

    monkeypatch.setattr(Plans, "_read", silent)
    reader = Plans(plans / "state", lambda: None)
    await reader.freshen()
    await reader.freshen()
    assert sorted(asked) == ["claude", "codex", "neon"]  # each once, and no provider that is reached with a key


def test_the_list_names_the_owners_choice_only_where_a_job_can_run(plans: Path) -> None:
    from agent_bridge.config import Settings

    config(plans, jobs={"review": "claude opus high"})
    for routes, wanted in ((("claude", "codex"), "opus high (the owner's choice)"), (("codex",), "Astra 6.3 medium")):
        assert catalog.models(plans / "state", Settings.from_env(), routes)[1]["picks"]["review"] == wanted


async def test_the_plans_are_read_again_for_the_list_and_a_close_does_not_wait_for_it(plans: Path) -> None:
    """The list is by the plans as they are now; a start does not wait for a reading, nor does the window's end."""
    async def read() -> None:
        keep_reading(plans, "codex", weekly=(33, 100))

    manager = make_manager(plans, every_route(), [], freshen=read)
    assert "33% of its week left" in (await manager.models())[0]
    asked, let_go = 0, asyncio.Event()

    async def slow() -> None:
        nonlocal asked
        asked += 1
        try:
            await asyncio.sleep(60)
        finally:
            let_go.set()

    manager.freshen = slow
    for name in ("one", "two"):
        await asyncio.wait_for(manager.start(request(plans, kind="read", model=None, name=name)), 5)
        await asyncio.sleep(0)
    await asyncio.wait_for(manager.close(), 5)
    assert asked == 1 and let_go.is_set()


# --- the counts ---


async def test_how_each_model_did_is_counted_and_shown(plans: Path) -> None:
    state = plans / "state"
    BridgeStore(state, max_stored_jobs=50)
    trace.apply_migrations(state)
    used = {"totalTokens": 5000, "inputTokens": 4900, "cachedInputTokens": 4000}
    done = ScriptedOrchestrator(ready("read-only"), [turn("t1", "ok", tokens=used), turn("t2", "more", tokens=used)])
    manager = make_manager(plans, every_route(codex=[done, *(ScriptedOrchestrator(ready("read-only"), [turn("t1", "ok")])
                                                            for _ in range(2))]), [])
    first = await manager.start(request(plans, kind="build", name="parser", model="astra medium"))
    await settle(manager, first.id)
    await manager.tell(first.id, "And the lexer.")
    await settle(manager, first.id)
    over = await manager.start(request(plans, kind="build", name="parser", model="astra medium"))
    await settle(manager, over.id)
    await manager.close()
    assert trace.writer_for(state).flush(5)
    count = tally.counts(state)["build"]["Astra 6.3 medium"]
    assert (count["finished"], count["again"], count["failed"], count["tokens"]) == (2, 2, 0, 2000)
    refresher = SimpleNamespace(state_dir=state, agents=("codex", "claude", "agy"))
    said = job_commands.jobs(refresher, load_settings(None), "")
    assert "Astra 6.3 medium: 2 done, 2 given more to do after, 1,000 tokens each" in said


async def test_a_job_counts_once_and_only_listed_names_are_written(plans: Path) -> None:
    state = plans / "state"
    BridgeStore(state, max_stored_jobs=50)
    trace.apply_migrations(state)
    refused = ScriptedOrchestrator(ready("dontAsk"), [turn("t1", "ok"), [TurnStarted("t2"), TurnEnded("t2", "failed", error="no")]])
    manager = make_manager(plans, every_route(claude=[refused]), [])
    job = await manager.start(request(plans, kind="review", model="claude:my-private-name"))
    await settle(manager, job.id)
    await manager.tell(job.id, "More.")
    await settle(manager, job.id)
    await manager.close()
    assert trace.writer_for(state).flush(5)
    with sqlite3.connect(state / "bridge.db") as conn:
        assert "private" not in repr(conn.execute("SELECT * FROM trace_events").fetchall())
        jobs = [("a", "x", None, "completed", None, None),  # one that cannot be read does not hide those after it
                ("b", "gemini-4-neon-xhigh", None, "completed", {"total_tokens": 900, "cached_tokens": 700}, "review"),
                ("c", "gpt-6.3-astra", "low", "timed_out", None, "review")]
        for name, model, effort, status, usage, kind in jobs:
            add_bridge_job(conn, name, "neon" if "neon" in model else "codex", model, effort, status, usage, kind)
    found = tally.counts(state)["review"]
    assert found["another model on claude"]["finished"] == 1 and found["another model on claude"]["failed"] == 0
    assert (found["Neon xhigh"]["finished"], found["Neon xhigh"]["tokens"]) == (1, 200)
    assert found["Astra 6.3 low"]["failed"] == 1


async def test_with_tracing_off_nothing_is_counted(plans: Path) -> None:
    from agent_bridge.chat.contract import SessionOptions

    state = plans / "state"
    BridgeStore(state, max_stored_jobs=50)
    trace.apply_migrations(state)
    manager = make_manager(plans, every_route(), [], base_options=SessionOptions(cwd=str(plans), tracing=False))
    job = await manager.start(request(plans, kind="build", model="astra medium"))
    await settle(manager, job.id)
    await manager.close()
    trace.writer_for(state).flush(5)
    assert tally.counts(state) == {}


def test_a_plan_is_spent_while_its_week_is_about_to_lapse() -> None:
    now = datetime.now(timezone.utc)

    def plan(left: float, hours: float, five: float = 100, group: str = "Claude and GPT models") -> dict[str, Any]:
        """One pool of agy's as the quota view has it, from a reading as agy gives it."""
        def window(name: str, percent: float, until: float) -> dict[str, Any]:
            return {"id": f"{'gemini' if group.startswith('Gemini') else '3p'}-{name}", "window": name, "remaining_percent": percent, "reset_time": (
                now + timedelta(hours=until)).isoformat()}

        view = build_quota_view({"neon": {"backend": "neon", "status": "ok", "fetched_at": now.isoformat(), "groups": [
            {"name": group, "windows": [window("weekly", left, hours), window("5h", five, 4)]}]}})
        return {entry["pool"]: entry for entry in view["pools"]}

    found = [pick.Candidate("codex", "astra", "Astra", "medium", 0.21, 0.26),
             pick.Candidate("neon", "claude-sonnet", "Claude Sonnet 5.5", "high", 0.13, 0.99),
             pick.Candidate("neon", "gemini-neon", "Gemini Neon", "high", 0.17, 1.10)]

    def goes(pools: dict[str, Any], kind: str = "build") -> str | None:
        picked = pick.pick(found, kind, "normal", pools, pool_of=classify_quota_pool, now=now)
        return picked and picked.model

    lapsing = plan(70, 8)
    assert lapsing["agy_claude_gpt"]["priority"] == "use_before_reset"
    assert goes(lapsing) == "claude-sonnet"  # it costs next to nothing now
    assert goes(lapsing, "hard") == "astra"  # and is still not given what it is not good enough for
    for held in (plan(70, 90), plan(15, 8), plan(70, 8, five=2)):  # time enough, little left, its five hours gone
        assert goes(held) == "astra"
    assert goes(plan(70, 8, group="Gemini Models")) == "gemini-neon"  # a plan that is not kept back, just the same
    assert goes(plan(70, 90, group="Gemini Models")) == "astra"

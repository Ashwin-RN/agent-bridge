"""Which model an abc job runs on (`chat/agents/choose.py`), through the manager: the picker's choice by kind and size,
the owner's own choice, a named model, and never a backend that bills by use unless the owner allowed it."""

from __future__ import annotations

import dataclasses
import json
import os
from pathlib import Path

import pytest

from agent_bridge import model_names, pick
from agent_bridge.chat.agents import replies
from agent_bridge.chat.agents.job import AgentError
from agent_bridge.chat.scripted import ScriptedOrchestrator
from test_abc_agent_manager import Routes, make_manager, ready, request, settle, turn

CODEX = [{"id": "gpt-6.3-astra", "label": "GPT-6.3-Astra", "efforts": ["high", "xhigh"]},
         {"id": "gpt-6-luna", "label": "GPT-6-Luna", "efforts": ["low", "medium", "xhigh"]}]
AGY = [{"id": "gemini-4-neon", "label": "Gemini 4 Neon", "efforts": ["high", "xhigh"]}]
CLAUDE = [{"id": "opus", "label": "Opus 5.5", "efforts": ["high", "xhigh"]}]


@pytest.fixture
def plans(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex-home"))
    path = model_names.models_path(tmp_path / "state")
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"codex": {"models": CODEX}, "agy": {"models": AGY}, "claude": {"models": CLAUDE}}),
                    encoding="utf-8")
    return tmp_path


def codex_bills_by_use(tmp_path: Path) -> None:
    home = tmp_path / "codex-home"
    home.mkdir(exist_ok=True)
    (home / "auth.json").write_text(json.dumps({"auth_mode": "apikey", "OPENAI_API_KEY": "sk-test"}), encoding="utf-8")


def routes_for_all() -> Routes:
    return Routes(**{route: [ScriptedOrchestrator(ready(mode), [turn("t1", "ok")])]
                     for route, mode in (("codex", "plan"), ("claude", "dontAsk"), ("agy", "default"))})


async def test_the_picker_chooses_by_kind_and_size_and_the_receipt_says_why(plans: Path) -> None:
    routes = routes_for_all()
    manager = make_manager(plans, routes, [])
    job = await manager.start(request(plans, kind="look-up", size="small", model=None))
    receipt, data = replies.started(job, manager.max_running)
    assert (data["route"], data["model"], data["effort"]) == ("codex", "gpt-6-luna", "low")
    assert receipt.startswith(f"Started {job.id} (check) on Codex GPT-6-Luna low (small look-up: cheapest that is good "
                              "enough")
    await settle(manager, job.id)
    assert routes.made[0][0] == "codex" and routes.made[0][1].called("start")[0].args[0].model == "gpt-6-luna"
    hard = await manager.start(request(plans, kind="hard", size="large", model=None))
    assert (hard.chosen.route, hard.chosen.model) != ("codex", "gpt-6-luna")
    await manager.close()


async def test_a_backend_that_bills_by_use_is_never_picked_nor_taken_by_name(plans: Path) -> None:
    codex_bills_by_use(plans)
    manager = make_manager(plans, routes_for_all(), [])
    for kind in pick.KINDS:
        job = await manager.start(request(plans, kind=kind, model=None))
        assert job.chosen.route != "codex", kind
    with pytest.raises(AgentError, match="bills by use"):
        await manager.start(request(plans, model="luna"))
    with pytest.raises(AgentError, match="bills by use"):
        await manager.start(request(plans, model="codex:gpt-6-luna"))
    await manager.close()


async def test_the_owner_allowed_a_paid_backend_by_name_in_the_settings_file(plans: Path) -> None:
    codex_bills_by_use(plans)
    (plans / "state" / "chat" / "config.json").write_text(json.dumps({"paid": ["codex"]}), encoding="utf-8")
    manager = make_manager(plans, routes_for_all(), [])
    job = await manager.start(request(plans, model="luna"))
    assert job.chosen.route == "codex"
    await manager.close()


async def test_a_named_model_and_the_owners_own_choice_win(plans: Path) -> None:
    (plans / "state" / "chat" / "config.json").write_text(json.dumps({"jobs": {"review": "neon gemini-4-neon high"}}),
                                                         encoding="utf-8")
    manager = make_manager(plans, routes_for_all(), [])
    named = await manager.start(request(plans, model="Astra 6.3 high"))
    assert (named.chosen.route, named.chosen.model, named.chosen.effort) == ("codex", "gpt-6.3-astra", "high")
    assert "(named by the owner)" in replies.started(named, manager.max_running)[0]
    own = await manager.start(request(plans, model=None))
    assert (own.chosen.route, own.chosen.model) == ("agy", "gemini-4-neon")
    assert "by the owner's own choice (/jobs)" in own.chosen.why
    with pytest.raises(AgentError, match="no plan lists a model called 'cobalt'"):
        await manager.start(request(plans, model="cobalt"))
    await manager.close()


async def test_with_no_model_listed_and_scored_nothing_is_picked(tmp_path: Path) -> None:
    from agent_bridge.chat.agents.manager import AgentManager
    from test_surface import _settings

    manager = AgentManager(lambda event: None, cwd=str(tmp_path), make_orchestrator=Routes(), routes_run=("nvidia",),
                           state_dir=tmp_path / "state", settings=_settings(tmp_path))
    with pytest.raises(AgentError, match="no model to pick for a review job"):
        await manager.start(request(tmp_path, model=None))
    assert manager.jobs == {}
    await manager.close()


async def test_a_model_named_on_a_route_the_window_does_not_run_says_so(tmp_path: Path) -> None:
    from agent_bridge.chat.agents.manager import AgentManager
    from test_surface import _settings

    manager = AgentManager(lambda event: None, cwd=str(tmp_path), make_orchestrator=Routes(), routes_run=("claude",),
                           state_dir=tmp_path / "state", settings=_settings(tmp_path))
    with pytest.raises(AgentError, match="runs on agy, which this window does not run jobs on"):
        await manager.start(request(tmp_path, model="agy:gemini-4-neon"))
    await manager.close()


@pytest.mark.skipif(os.name != "nt", reason="names of variables are told apart by case only off Windows")
def test_the_nvidia_key_named_in_lower_case_still_reaches_nvidia_jobs(tmp_path: Path) -> None:
    from agent_bridge.chat.agents import routes
    from test_surface import _settings

    settings = dataclasses.replace(_settings(tmp_path), nvidia_key_env="nvidia_api_key")
    outer = {"NVIDIA_API_KEY": "nv-3", "CODEX_API_KEY": "sk-1"}
    nvidia = routes.job_env(None, "a1", route="nvidia", settings=settings, environ=outer)
    codex = routes.job_env(None, "a1", route="codex", settings=settings, environ=outer)
    assert "NVIDIA_API_KEY" not in nvidia and nvidia["CODEX_API_KEY"] is None
    assert codex["NVIDIA_API_KEY"] is None


async def test_a_codex_family_picked_before_the_plans_lists_are_read_runs_as_the_id_codex_lists(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """No list of the plans' models yet (a new install): the picker has Codex's families by their bare names, which
    Codex refuses on a ChatGPT plan ("The 'luna' model is not supported"), so the job gets the id Codex lists."""
    home = tmp_path / "codex-home"
    home.mkdir()
    (home / "models_cache.json").write_text(json.dumps({"models": [{"slug": "gpt-6-luna", "visibility": "list"},
                                                                    {"slug": "gpt-5-luna", "visibility": "list"}]}),
                                            encoding="utf-8")
    monkeypatch.setenv("CODEX_HOME", str(home))
    routes = routes_for_all()
    manager = make_manager(tmp_path, routes, [])
    job = await manager.start(request(tmp_path, kind="look-up", size="small", model=None))
    await settle(manager, job.id)
    assert routes.made[0][0] == "codex" and routes.made[0][1].called("start")[0].args[0].model == "gpt-6-luna"
    await manager.close()

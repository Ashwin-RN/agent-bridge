"""abc's OpenRouter route: NVIDIA's route over Codex with OpenRouter's free models, behind the bridge's locks.

Codex is played by `tests/rpc_standin.py` through NVIDIA's recordings with the model's id changed to a free GLM id (a
variant built in memory); OpenRouter by the local stand-in of `test_openrouter_backend.py`, whose address the
provider is given. No real CLI starts and nothing reaches the network. The keys are made up and must appear nowhere
abc writes.
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator

import pytest
from test_chat_codex import STANDIN
from test_chat_nvidia import KEY as NV_KEY
from test_chat_nvidia import MODEL as NV_MODEL
from test_chat_nvidia import NvSession, _clean_env, _ended, _settings, _steps
from test_openrouter_backend import (FREE_KEY, GEMMA, GLM, GLM_PAID, INTELLECT, PAID_KEY, PRICED, SUPER, ULTRA,
                                     OpenRouter)

from agent_bridge import model_names
from agent_bridge.backends import keyed, model_health
from agent_bridge.backends.keyed import OPENROUTER
from agent_bridge.chat import doctor, fresh, job_commands
from agent_bridge.chat.agents import choose, routes
from agent_bridge.chat.claude import host_env
from agent_bridge.chat.codex import NO_OWN_AGENTS, child_env
from agent_bridge.chat.contract import (CallFailed, OrchestratorError, RateLimit, SessionEnded, SessionReady,
                                       UsageUpdated)
from agent_bridge.chat.nvidia import FREE_LABEL, FREE_REQUESTS, OPENROUTER_NO_MODEL, OpenRouterOrchestrator, launch

HELLO = "Reply with the single word: hello. Use no tools."
THREAD = "00000000-0000-7000-8000-000000000002"


@pytest.fixture
def openrouter() -> Iterator[OpenRouter]:
    keyed._PRICES.clear()
    served = OpenRouter()
    yield served
    served.server.shutdown()
    served.server.server_close()
    keyed._PRICES.clear()


def _or_settings(tmp_path: Path, **overrides: Any) -> Any:
    return _settings(tmp_path, **{"default_openrouter_model": GLM, "default_openrouter_effort": None,
                                  "openrouter_codex_home": tmp_path / "codex-openrouter", **overrides})


def _or_env(tmp_path: Path) -> dict[str, str]:
    """The window's environment: both OpenRouter keys and NVIDIA's, made up."""
    return {**_clean_env(), "OPENROUTER_API_KEY_FREE": FREE_KEY, "OPENROUTER_API_KEY": PAID_KEY,
            "NVIDIA_API_KEY": NV_KEY, "AGENT_BRIDGE_STATE_DIR": str(tmp_path / "state")}


def _on(fixture: str, model: str = GLM) -> list[dict[str, Any]]:
    """A recording of NVIDIA's with its model's id made `model`."""
    return [json.loads(json.dumps(step).replace(NV_MODEL, model)) for step in _steps(fixture)]


class OrSession(NvSession):
    """`NvSession` driving `OpenRouterOrchestrator` at the local stand-in."""

    def __init__(self, tmp_path: Path, served: OpenRouter, fixture: str | list[dict[str, Any]] = "turns",
                 **kwargs: Any) -> None:
        kwargs.setdefault("settings", _or_settings(tmp_path))
        kwargs.setdefault("base_env", _or_env(tmp_path))
        super().__init__(tmp_path, _on(fixture) if isinstance(fixture, str) else fixture, **kwargs)
        path = tmp_path / "fixture.jsonl"
        self.orch = OpenRouterOrchestrator(
            provider=served.provider, settings=kwargs["settings"], base_env=kwargs["base_env"],
            command=[sys.executable, str(STANDIN), str(path), str(self.log)],
            wire_log=lambda direction, obj: self.wire.append((direction, obj)),
            bridge_command=[str(tmp_path / "bridge.exe"), "-m", "agent_bridge"],
            **{k: v for k, v in kwargs.items() if k not in {"settings", "base_env"}})


# --- the start --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("case", ["paid model", "a real limit", "no limit"])
async def test_a_paid_model_or_a_key_that_can_spend_ends_the_start_and_codex_never_starts(
        tmp_path: Path, openrouter: OpenRouter, case: str) -> None:
    model = GLM_PAID if case == "paid model" else None
    if case == "a real limit":
        openrouter.key_body = {"data": {"limit": 5, "usage": 0}}
    elif case == "no limit":
        openrouter.key_body = {"data": {"limit": None, "usage": 0}}
    s = OrSession(tmp_path, openrouter)
    await s.start(model=model)
    ended = await _ended(s)
    expected = (keyed.model_refusal(OPENROUTER, GLM_PAID, []) if case == "paid model"
                else keyed.key_refusal(OPENROUTER, openrouter.key_body["data"]))
    assert ended == SessionEnded("failed_to_start", None, expected)
    assert not s.log.exists()  # Codex never started
    assert not (tmp_path / "codex-openrouter").exists()  # no home made
    assert openrouter.posts() == []
    if case == "paid model":
        assert openrouter.asked == []  # the id alone refuses it: nothing is asked
    assert FREE_KEY not in s.everything() and PAID_KEY not in s.everything()
    await s.orch.close()


async def test_a_free_session_starts_on_its_own_home_and_address_with_the_free_key_only(
        tmp_path: Path, openrouter: OpenRouter) -> None:
    settings = _or_settings(tmp_path)
    argv, env = launch(settings, ["codex"], environ=child_env(_or_env(tmp_path), own_key="OPENROUTER_API_KEY_FREE"),
                       provider=OPENROUTER, model=GLM, config_overrides=(NO_OWN_AGENTS,), is_windows=True)
    values = argv[4::2]
    assert argv[:3] == ["codex", "app-server", "--stdio"]
    assert 'model_providers.openrouter.base_url="https://openrouter.ai/api/v1"' in values
    assert 'model_providers.openrouter.env_key="OPENROUTER_API_KEY_FREE"' in values
    assert 'model_provider="openrouter"' in values and 'web_search="disabled"' in values
    assert f'review_model="{GLM}"' in values
    assert 'shell_environment_policy.exclude=["OPENROUTER_API_KEY_FREE"]' in values
    assert NO_OWN_AGENTS in values
    assert env["CODEX_HOME"] == str(tmp_path / "codex-openrouter")
    assert env["OPENROUTER_API_KEY_FREE"] == FREE_KEY and "OPENROUTER_API_KEY" not in env

    # Through the stand-in: the locks asked first, then Codex on the free model, the window's own sub-agents off.
    s = OrSession(tmp_path, openrouter)
    await s.ready(own_agents=True)
    started = s.records("start")[0]
    assert f'model_providers.openrouter.base_url="{openrouter.base_url}"' in started["argv"]
    assert f'review_model="{GLM}"' in started["argv"] and NO_OWN_AGENTS in started["argv"]
    names = {name.upper() for name in started["env_names"]}
    assert "OPENROUTER_API_KEY_FREE" in names and "OPENROUTER_API_KEY" not in names
    assert [path for method, path, _, _ in openrouter.asked] == ["/api/v1/key", "/api/v1/models"]
    assert (tmp_path / "codex-openrouter").is_dir()
    assert s.params("thread/start")[0]["model"] == GLM
    await s.turn(HELLO)
    await s.close()
    assert openrouter.posts() == []  # Codex is the stand-in: nothing of a turn reached OpenRouter's address
    assert FREE_KEY not in s.everything() and PAID_KEY not in s.everything()


# --- each new model -----------------------------------------------------------------------------------------------


async def test_a_switch_to_a_paid_or_priced_model_is_refused_and_a_free_one_goes_on(
        tmp_path: Path, openrouter: OpenRouter) -> None:
    entries = [{"id": m, "pricing": p} for m, p in openrouter.prices.items()]
    s = OrSession(tmp_path, openrouter)
    await s.ready()
    for model in (GLM_PAID, PRICED):
        with pytest.raises(OrchestratorError) as refused:
            await s.orch.set_model(model)
        assert str(refused.value) == keyed.model_refusal(OPENROUTER, model, entries)
    assert s.params("thread/settings/update") == []  # nothing written for either
    await s.orch.set_model(INTELLECT)
    assert [p["model"] for p in s.params("thread/settings/update")] == [INTELLECT]
    await s.close()


async def test_a_session_reopened_on_a_paid_model_sends_nothing(tmp_path: Path, openrouter: OpenRouter) -> None:
    s = OrSession(tmp_path, openrouter, _on("resume", GLM_PAID))
    await s.ready(resume=THREAD)
    with pytest.raises(OrchestratorError) as refused:
        await s.orch.send(HELLO)
    assert str(refused.value) == keyed.model_refusal(OPENROUTER, GLM_PAID, [])
    with pytest.raises(OrchestratorError):
        await s.orch.run_command("review")
    assert s.params("turn/start") == [] and s.params("review/start") == []
    await s.close()


async def test_a_pass_lasts_as_long_as_the_price_list_is_kept_then_the_next_turn_is_checked_again(
        tmp_path: Path, openrouter: OpenRouter, monkeypatch: pytest.MonkeyPatch) -> None:
    s = OrSession(tmp_path, openrouter)
    await s.ready()
    openrouter.key_body = {"data": {**openrouter.key_body["data"], "limit": 5}}  # the key's limit raised meanwhile
    monkeypatch.setattr(keyed, "PRICES_TTL", 0.0)  # the time the start's pass counts for has gone by
    with pytest.raises(OrchestratorError) as refused:
        await s.orch.send(HELLO)
    assert str(refused.value) == keyed.key_refusal(OPENROUTER, openrouter.key_body["data"])
    assert [path for method, path, _, _ in openrouter.asked].count("/api/v1/key") == 2  # asked again, off the loop
    assert s.params("turn/start") == []
    await s.close()


async def test_a_session_reopened_on_no_known_model_sends_nothing_until_one_is_picked(
        tmp_path: Path, openrouter: OpenRouter) -> None:
    steps = _on("resume", GLM)
    for step in steps:  # Codex's reply names no model for the session
        result = step["msg"].get("result") if isinstance(step.get("msg"), dict) else None
        if isinstance(result, dict) and isinstance(result.get("thread"), dict):
            result.pop("model", None)
            result["thread"].pop("model", None)
    s = OrSession(tmp_path, openrouter, steps)
    await s.ready(resume=THREAD)
    for attempt in (lambda: s.orch.send(HELLO), lambda: s.orch.run_command("review")):
        with pytest.raises(OrchestratorError) as refused:
            await attempt()
        assert str(refused.value) == OPENROUTER_NO_MODEL
    assert s.params("turn/start") == [] and s.params("review/start") == []
    await s.close()


# --- the keys kept apart ------------------------------------------------------------------------------------------


def test_no_other_routes_agent_or_session_is_handed_an_openrouter_key(tmp_path: Path) -> None:
    window = _or_env(tmp_path)
    settings = _or_settings(tmp_path)
    for keep in ({}, {"child_env": "inherit"}, {"child_env_keep": ("OPENROUTER_API_KEY", "OPENROUTER_API_KEY_FREE")}):
        held = replace(settings, **keep)
        for route in ("claude", "codex", "agy", "nvidia", "openrouter"):
            env = routes.job_env(None, "job-1", route=route, settings=held, environ=window)
            assert env.get("OPENROUTER_API_KEY", "absent") is None, (route, keep)  # taken out of the job
            free = env.get("OPENROUTER_API_KEY_FREE", "absent")
            assert (free == "absent") if route == "openrouter" else (free is None), (route, keep)
        assert routes.job_env(None, "job-1", route="openrouter", settings=held,
                              environ=window).get("NVIDIA_API_KEY", "absent") is None
    # The window's sessions: Codex's and agy's (`child_env`), Claude Code's (`host_env`).
    for env in (child_env(window), host_env(window)):
        assert "OPENROUTER_API_KEY" not in env and "OPENROUTER_API_KEY_FREE" not in env
        assert env["NVIDIA_API_KEY"] == NV_KEY  # NVIDIA's route-less key stays as it was
    if sys.platform == "win32":  # a name in another case is the same variable there
        lower = {"openrouter_api_key": PAID_KEY, "OpenRouter_Api_Key_Free": FREE_KEY, "PATH": "x"}
        assert child_env(lower) == {"PATH": "x"} and "openrouter_api_key" not in host_env(lower)


def test_a_cli_asked_its_version_or_updated_is_given_no_providers_key(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess

    from agent_bridge import install_cmd
    from agent_bridge.chat import updates

    for name, value in (("OPENROUTER_API_KEY_FREE", FREE_KEY), ("OPENROUTER_API_KEY", PAID_KEY),
                        ("NVIDIA_API_KEY", NV_KEY)):
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("AGENT_BRIDGE_NVIDIA_KEY_ENV", raising=False)  # NVIDIA's key in its own variable
    started: list[tuple[list[str], dict[str, str]]] = []

    def run(argv: Any, **kwargs: Any) -> Any:
        started.append((list(argv), dict(kwargs.get("env") or os.environ)))
        return subprocess.CompletedProcess(argv, 0, "codex-cli 0.179.0", "")

    async def after(agent: str, settings: Any) -> tuple[str, Any]:
        return "2.0.0", ()

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(fresh, "command", lambda agent, settings: [agent])
    monkeypatch.setattr(updates, "_after", after)
    install_cmd._version_runner(["codex", "--version"])  # `agent-bridge doctor`
    doctor._default_runner(["codex", "--version"])  # `abc doctor`
    updates.install([fresh.Outdated("claude", "1.0.0", "2.0.0")], _or_settings(tmp_path), say=lambda line: None,
                    running=lambda name: False)  # `/update`, once the window has closed
    assert [argv for argv, _ in started] == [["codex", "--version"], ["codex", "--version"], ["claude", "update"]]
    for argv, env in started:
        assert not {"OPENROUTER_API_KEY_FREE", "OPENROUTER_API_KEY", "NVIDIA_API_KEY"} & {k.upper() for k in env}, argv


# --- /usage and the picker ----------------------------------------------------------------------------------------


async def test_usage_reads_todays_free_requests_from_the_key(tmp_path: Path, openrouter: OpenRouter) -> None:
    s = OrSession(tmp_path, openrouter)
    await s.ready()
    await s.orch.read_limits()
    got = await s.until(lambda e: isinstance(e, CallFailed) or (isinstance(e, UsageUpdated) and e.answers))
    assert isinstance(got[-1], UsageUpdated) and got[-1].answers == "read_limits", got
    limits = got[-1].limits
    assert len(limits) == 1 and isinstance(limits[0], RateLimit)
    assert (limits[0].name, limits[0].label, limits[0].used_percent) == (FREE_REQUESTS, FREE_LABEL, 3.2)
    assert limits[0].resets_at is not None and limits[0].resets_at.endswith("T00:00:00Z")
    assert fresh.plan_words(limits) == "free requests today 97% left"

    openrouter.key_body = {"data": {"limit": None}}
    await s.orch.read_limits()
    failed = await s.until(lambda e: isinstance(e, CallFailed))
    assert failed[-1] == CallFailed("read_limits", keyed.key_refusal(OPENROUTER, {"limit": None}))
    assert s.params("account/rateLimits/read") == []  # Codex is not asked: its answer is OpenAI's
    await s.close()


async def test_usage_says_how_many_free_requests_are_used_and_left_in_words_the_window_shows(
        tmp_path: Path, openrouter: OpenRouter) -> None:
    openrouter.key_body = {"data": {**openrouter.key_body["data"],
                                    "free_model_daily_requests": {"used": 44, "limit": 1000, "remaining": 956}}}
    s = OrSession(tmp_path, openrouter)
    await s.ready()
    await s.orch.read_limits()
    got = await s.until(lambda e: isinstance(e, CallFailed) or (isinstance(e, UsageUpdated) and e.answers))
    assert isinstance(got[-1], UsageUpdated), got
    (limit,) = got[-1].limits
    assert "44 of 1000" in (limit.status or "") and "956 left" in (limit.status or "")  # beside the share used
    await s.close()


async def test_the_picker_offers_only_free_models_priced_at_zero(tmp_path: Path, openrouter: OpenRouter) -> None:
    model_health.note(tmp_path / "state", "openrouter", SUPER, "works", "a turn completed")
    s = OrSession(tmp_path, openrouter, list_models=True)
    await s.ready()
    again = await s.until(lambda e: isinstance(e, SessionReady) and len(e.capabilities.models) > 1)
    offered = [m.id for m in again[-1].capabilities.models]
    assert offered[0] == SUPER and set(offered) == {GLM, INTELLECT, SUPER, ULTRA, GEMMA}  # working first
    assert GLM_PAID not in offered and PRICED not in offered and not any(m.startswith("~") for m in offered)
    await s.close()


async def test_the_models_column_lists_free_ids_and_todays_free_requests(
        tmp_path: Path, openrouter: OpenRouter, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(keyed.PROVIDERS, "openrouter", openrouter.provider)
    monkeypatch.setattr(fresh, "check", lambda *args: None)  # the check of which answer is model_health's own
    monkeypatch.setenv("OPENROUTER_API_KEY_FREE", FREE_KEY)
    listed = await fresh.read("openrouter", _or_settings(tmp_path))
    assert listed is not None and listed.plan == "free requests today 97% left"
    assert {m.id for m in listed.models} == {GLM, INTELLECT, SUPER, ULTRA, GEMMA}
    monkeypatch.delenv("OPENROUTER_API_KEY_FREE")
    assert await fresh.read("openrouter", _or_settings(tmp_path)) is None  # no key: not on this PC


# --- doctor -------------------------------------------------------------------------------------------------------


def test_doctor_names_the_free_key_its_address_and_a_paid_default(tmp_path: Path) -> None:
    env = {"OPENROUTER_API_KEY_FREE": FREE_KEY, "OPENROUTER_API_KEY": PAID_KEY}
    rows = doctor.check_nvidia(env, lambda: _or_settings(tmp_path), True, provider=OPENROUTER)
    by_name = {row.name: row for row in rows}
    assert by_name["OpenRouter: key"].status == "ok" and "OPENROUTER_API_KEY_FREE" in by_name["OpenRouter: key"].detail
    assert by_name["OpenRouter: endpoint"].status == "ok"
    endpoint = by_name["OpenRouter: endpoint"].detail
    assert "https://openrouter.ai" in endpoint and GLM in endpoint
    assert str(tmp_path / "codex-openrouter") in by_name["OpenRouter: Codex home"].detail
    assert FREE_KEY not in repr(rows) and PAID_KEY not in repr(rows)

    paid = doctor.check_nvidia({}, lambda: _or_settings(tmp_path, default_openrouter_model=GLM_PAID), False,
                               provider=OPENROUTER)
    by_name = {row.name: row for row in paid}
    assert by_name["OpenRouter: key"].status == "warn" and "credit limit is 0" in by_name["OpenRouter: key"].fix
    endpoint = by_name["OpenRouter: endpoint"]
    assert endpoint.status == "warn" and "not a free model" in endpoint.detail
    assert by_name["OpenRouter: Codex"].status == "warn"


# --- abc agent and /jobs ------------------------------------------------------------------------------------------


def _listed(state_dir: Path, *models: str) -> None:
    path = model_names.models_path(state_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"openrouter": {"models": [{"id": m, "label": m} for m in models]}}), encoding="utf-8")


def test_abc_agent_finds_the_free_id_by_name_and_turns_a_paid_one_down(tmp_path: Path) -> None:
    state = tmp_path / "state"
    _listed(state, GLM, INTELLECT)
    settings = _or_settings(tmp_path)
    picked = {asked: choose.choose("review", "small", model=asked, state_dir=state, settings=settings,
                                   routes=("openrouter", "codex"))
              for asked in ("glm", "glm 5.3", "intellect", "openrouter:glm")}
    assert {asked: (c.route, c.model) for asked, c in picked.items()} == {
        "glm": ("openrouter", GLM), "glm 5.3": ("openrouter", GLM), "intellect": ("openrouter", INTELLECT),
        "openrouter:glm": ("openrouter", GLM)}
    with pytest.raises(choose.ChooseError) as refused:
        choose.choose("review", "small", model=f"openrouter:{GLM_PAID}", state_dir=state, settings=settings,
                      routes=("openrouter",))
    assert str(refused.value) == f"abc agent: {keyed.model_refusal(OPENROUTER, GLM_PAID, [])}"


def test_jobs_does_not_give_a_kind_a_paid_model_an_old_list_still_holds(tmp_path: Path) -> None:
    state = tmp_path / "state"
    _listed(state, GLM_PAID, GLM)
    saved: list[Any] = []
    settings = SimpleNamespace(save=lambda path, value: saved.append((path, value)))
    line = job_commands.jobs(SimpleNamespace(state_dir=state), settings, f"review {GLM_PAID}")
    assert line.startswith(keyed.model_refusal(OPENROUTER, GLM_PAID, [])) and saved == []
    job_commands.jobs(SimpleNamespace(state_dir=state), settings, f"review {GLM}")
    assert saved == [(("jobs", "review"), f"openrouter {GLM}")]


def test_the_trace_keeps_a_free_ids_suffix() -> None:
    from agent_bridge.chat import trace

    assert trace.safe_model(GLM, "openrouter") == GLM
    assert trace.safe_model("z-ai/glm-5.3:paid", "openrouter") is None  # only `:free` is an id's suffix

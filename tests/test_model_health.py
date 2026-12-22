"""Which models of a provider with a key answer (`backends/model_health.py`): the check, what jobs learn, the names,
the default's fallback, and what `backends` and the names line make of it, on NVIDIA and, where the bridge does the
same for it, on OpenRouter.

The endpoints are the local stand-ins of `keyed_standin.py`: NVIDIA's with the answers NVIDIA gave on 2026-12-20,
OpenRouter's with its own; Codex is the stand-in script there, failing a model as real Codex 0.179 reported the
refusals (NVIDIA's DEGRADED 400 and 404 on `/responses` below, OpenRouter's in `keyed_standin.py`). No test reaches a
provider or starts the real CLI, and every key is a made-up one.
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from keyed_standin import (FREE_KEY, GEMMA, GLM, INTELLECT, OPENROUTER_DEGRADED_EVENT, PAID_KEY, RATE_LIMITED_EVENT,
                           ULTRA, Standin, bridge_settings, manager, openrouter, spawned, tool_data)  # noqa: F401

from agent_bridge import model_names, paid
from agent_bridge.backends import keyed, model_health
from agent_bridge.nesting import NOT_NESTED
from agent_bridge.server import create_server

KEY = "nvapi-made-up-for-the-model-health-tests"
DOWN = "nvidia/nemotron-3-ultra-550b-a55b"
SUPER = "nvidia/nemotron-3.5-super-vl-120b-a12b"
LIGHTNING = "nvidia/nemotron-3.5-lightning-30b-a3b"
NANO = "nvidia/nemotron-3-nano-omni-30b-a3b"
QWEN = "qwen/qwen4-35b-a3b"
KIMI = "moonshotai/kimi-k3.1-pro"
BUSY = "z-ai/glm-5.3-flash"
SLOW = "stepfun-ai/step-5-preview"
MOVED = "other/moved-model"
EMBED = "nvidia/embed-qa-4"
# What NVIDIA answered each, on `/responses`.
ANSWERS: dict[str, Any] = {
    SUPER: (200, {"object": "response", "status": "completed", "output": [{"type": "message", "content": [
        {"type": "output_text", "text": "ok"}]}]}),
    QWEN: (200, {"object": "response", "status": "incomplete", "output": []}),
    DOWN: (400, {"status": 400, "title": "Bad Request",
                 "detail": "Function id '00000000-0000-4000-8000-000000000000': DEGRADED function cannot be invoked"}),
    KIMI: (404, {}),
    BUSY: (429, {"status": 429, "title": "Too Many Requests"}),
    MOVED: (302, {}, {"Location": "/elsewhere/responses"}),
}
# How Codex 0.179 reported NVIDIA's refusals in a job.
DEGRADED_EVENT = {"type": "turn.failed", "error": {"message": json.dumps(ANSWERS[DOWN][1])}}
NOT_FOUND_EVENT = {"type": "turn.failed", "error": {"message": (
    "unexpected status 404 Not Found: 404 page not found, url: https://integrate.api.nvidia.com/v1/responses, "
    "request id: 9edd286b-73a0-469e-bf38-a0e58be82a11")}}


@pytest.fixture
def endpoint() -> Iterator[Standin]:
    served = Standin()
    served.list(SUPER, QWEN, DOWN, KIMI, BUSY, SLOW, MOVED, EMBED)
    served.answers = dict(ANSWERS)
    served.slow = {SLOW: 3.0}
    yield served
    served.close()


@pytest.fixture(autouse=True)
def _made_up_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    """The made-up keys in place of any the machine has, and nothing else of the machine's provider settings."""
    for var in ("AGENT_BRIDGE_NVIDIA_MODEL", "AGENT_BRIDGE_NVIDIA_KEY_ENV", "AGENT_BRIDGE_NVIDIA_BASE_URL",
                "AGENT_BRIDGE_NVIDIA_CODEX_HOME", "AGENT_BRIDGE_OPENROUTER_MODEL", "AGENT_BRIDGE_OPENROUTER_EFFORT",
                "AGENT_BRIDGE_OPENROUTER_CODEX_HOME", "AGENT_BRIDGE_CHILD_ENV", "AGENT_BRIDGE_CHILD_ENV_KEEP"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("NVIDIA_API_KEY", KEY)
    monkeypatch.setenv("OPENROUTER_API_KEY_FREE", FREE_KEY)
    monkeypatch.setenv("OPENROUTER_API_KEY", PAID_KEY)


_settings = bridge_settings


def _served(request: pytest.FixtureRequest, backend: str) -> Any:
    return request.getfixturevalue("endpoint" if backend == "nvidia" else "openrouter")


def _key(backend: str) -> str:
    return KEY if backend == "nvidia" else FREE_KEY


def _listed(state_dir: Path, backend: str, *models: tuple[str, str]) -> None:
    path = model_names.models_path(state_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({backend: {"models": [{"id": i, "label": label} for i, label in models]}}),
                    encoding="utf-8")


def _state(state_dir: Path, model: str, backend: str = "nvidia") -> str | None:
    return (model_health.states(state_dir, backend).get(model) or {}).get("state")


def _models(tmp_path: Path) -> list[str | None]:
    return [spawn["model"] for spawn in spawned(tmp_path)]


def test_the_check_asks_each_listed_chat_model_and_keeps_what_each_said(tmp_path: Path, endpoint: Standin) -> None:
    state_dir = tmp_path / "state"
    found = model_health.check("nvidia", endpoint.base_url, KEY, state_dir, timeout=1.5)
    assert found == {SUPER: "works", QWEN: "works", DOWN: "down", KIMI: "not_on_api", BUSY: "unknown",
                     SLOW: "unknown", MOVED: "unknown"}  # a 429, no answer, a redirect: not known, never down
    kept = model_health.states(state_dir, "nvidia")
    assert {m: fact["state"] for m, fact in kept.items()} == found
    assert kept[BUSY]["why"] == "rate-limited (429)" and "no answer" in kept[SLOW]["why"]
    assert model_health.checked_at(state_dir, "nvidia") is not None
    posts = [(path, model) for method, path, _, model in endpoint.asked if method == "POST"]
    assert sorted(posts) == sorted(("/v1/responses", m) for m in found)  # the embedding model is not asked
    assert {auth for _, _, auth, _ in endpoint.asked} == {f"Bearer {KEY}"}
    assert not any("elsewhere" in path for _, path, _, _ in endpoint.asked)  # the redirect is not followed
    assert KEY not in model_health.record_path(state_dir).read_text(encoding="utf-8")


@pytest.mark.parametrize("backend", ["nvidia", "openrouter"])
def test_an_address_that_counts_as_paid_is_not_checked(tmp_path: Path, request: pytest.FixtureRequest,
                                                       monkeypatch: pytest.MonkeyPatch, backend: str) -> None:
    served = _served(request, backend)
    monkeypatch.setattr(paid, "FREE_HOSTS", frozenset())  # so `localhost` is an address like any other
    paid_url = served.base_url.replace("127.0.0.1", "localhost")
    with pytest.raises(ValueError) as refused:
        model_health.check(backend, paid_url, _key(backend), tmp_path / "state")
    assert "counts as paid" in str(refused.value) and _key(backend) not in str(refused.value)
    assert served.asked == [] and not model_health.record_path(tmp_path / "state").exists()


def test_a_refusal_learned_is_tried_again_after_some_hours(tmp_path: Path) -> None:
    now = time.time()
    model_health.note(tmp_path, "nvidia", DOWN, "down", "refused as DEGRADED", now=now - model_health.DOUBT_AFTER - 60)
    model_health.note(tmp_path, "nvidia", KIMI, "not_on_api", "404 on /responses", now=now)
    model_health.note(tmp_path, "nvidia", SUPER, "works", "a job completed", now=now)
    assert {m: f["state"] for m, f in model_health.states(tmp_path, "nvidia").items()} == {
        DOWN: "unknown", KIMI: "not_on_api", SUPER: "works"}
    assert model_health.refusal(tmp_path, "nvidia", DOWN) is None
    assert KIMI in (model_health.refusal(tmp_path, "nvidia", KIMI) or "")


def test_names_find_the_listed_id_a_working_one_first(tmp_path: Path) -> None:
    for asked in ("super", "qwen", "kimi", "Nemotron 3"):
        assert model_health.match(tmp_path, "nvidia", asked) == asked  # no record, no list: as asked
    _listed(tmp_path, "nvidia", (DOWN, DOWN), (SUPER, SUPER), (LIGHTNING, LIGHTNING), (QWEN, QWEN), (KIMI, KIMI))
    model_health.note(tmp_path, "nvidia", NANO, "works", "a job completed")  # known from the record alone
    model_health.note(tmp_path, "nvidia", LIGHTNING, "works", "a job completed")
    model_health.note(tmp_path, "nvidia", DOWN, "down", "refused as DEGRADED")
    found = {asked: model_health.match(tmp_path, "nvidia", asked) for asked in (
        "super", "qwen", "lightning", "nemotron super", "Nemotron 3.5 Super", "kimi", "Nemotron 3", "nemotron 3.5",
        "glm", "other/model")}
    assert found == {"super": SUPER, "qwen": QWEN, "lightning": LIGHTNING, "nemotron super": SUPER,
                     "Nemotron 3.5 Super": SUPER, "kimi": KIMI,
                     "Nemotron 3": NANO,  # Ultra is bigger, but down
                     "nemotron 3.5": LIGHTNING,  # Super is bigger, but not known to work
                     "glm": "glm", "other/model": "other/model"}
    assert model_health.match(tmp_path, "nvidia", model_health.spoken(SUPER)) == SUPER


# For each provider: its default that is down, the model known to work, how Codex reported the refusal, the words.
FALLBACKS = {"nvidia": (DOWN, QWEN, DEGRADED_EVENT, "down at NVIDIA"),
             "openrouter": (ULTRA, INTELLECT, OPENROUTER_DEGRADED_EVENT, "down at OpenRouter")}


@pytest.mark.parametrize("backend", list(FALLBACKS))
async def test_a_job_naming_no_model_runs_once_more_on_a_working_one_when_the_default_is_down(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest, backend: str) -> None:
    default, working, event, words = FALLBACKS[backend]
    provider = _served(request, backend).provider if backend == "openrouter" else None
    settings = _settings(tmp_path, **{f"default_{backend}_model": default})
    model_health.note(settings.state_dir, backend, working, "works", "a job completed")
    jobs = manager(tmp_path, monkeypatch, settings, provider, {default: event})
    try:
        rec = await jobs.run(jobs.prepare_request(backend=backend, prompt="hello", cwd=str(tmp_path)))
    finally:
        await jobs.shutdown()
    assert _models(tmp_path) == [default, working]
    assert rec.status == "completed" and rec.response == f"ran on {working}" and rec.model == working
    assert default in (rec.model_notice or "") and working in (rec.model_notice or "")
    assert words in (rec.model_notice or "")
    assert rec.attempts is not None and [a["model"] for a in rec.attempts] == [default, working]
    assert (_state(settings.state_dir, default, backend), _state(settings.state_dir, working, backend)) == (
        "down", "works")


@pytest.mark.parametrize("backend", list(FALLBACKS))
async def test_a_job_naming_no_model_runs_once_more_on_a_working_one_when_the_default_is_rate_limited(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest, backend: str) -> None:
    # Seen live on OpenRouter, 2026-12-22: the default (GLM 5.3, free) failed with 429 twice while a job on another
    # free model of the same key passed in the same second, so the limit was the model's, not the account's.
    default, working, _, _ = FALLBACKS[backend]
    provider = _served(request, backend).provider if backend == "openrouter" else None
    settings = _settings(tmp_path, **{f"default_{backend}_model": default})
    model_health.note(settings.state_dir, backend, working, "works", "a job completed")
    jobs = manager(tmp_path, monkeypatch, settings, provider, {default: RATE_LIMITED_EVENT})
    try:
        rec = await jobs.run(jobs.prepare_request(backend=backend, prompt="hello", cwd=str(tmp_path)))
    finally:
        await jobs.shutdown()
    assert _models(tmp_path) == [default, working]
    assert rec.status == "completed" and rec.response == f"ran on {working}" and rec.model == working
    assert default in (rec.model_notice or "") and working in (rec.model_notice or "")
    assert "rate-limited" in (rec.model_notice or "")
    assert rec.attempts is not None and [a["model"] for a in rec.attempts] == [default, working]
    assert _state(settings.state_dir, default, backend) is None  # a 429 is never down


async def test_a_default_rate_limited_when_the_accounts_free_requests_are_used_up_is_not_run_again(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, openrouter: Any) -> None:
    openrouter.key_body = {"data": {**openrouter.key_body["data"],
                                    "free_model_daily_requests": {"used": 1000, "limit": 1000, "remaining": 0}}}
    settings = _settings(tmp_path, default_openrouter_model=ULTRA)
    model_health.note(settings.state_dir, "openrouter", INTELLECT, "works", "a job completed")
    jobs = manager(tmp_path, monkeypatch, settings, openrouter.provider, {ULTRA: RATE_LIMITED_EVENT})
    try:
        rec = await jobs.run(jobs.prepare_request(backend="openrouter", prompt="hello", cwd=str(tmp_path)))
    finally:
        await jobs.shutdown()
    assert _models(tmp_path) == [ULTRA]  # another model would meet the same empty day
    assert rec.status == "failed" and rec.failure_reason == "quota_exceeded" and not rec.model_notice


async def test_with_no_working_model_known_the_check_runs_first_and_chooses(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, endpoint: Standin) -> None:
    endpoint.list(DOWN, KIMI, SUPER)
    settings = _settings(tmp_path, default_nvidia_model=DOWN, nvidia_base_url=endpoint.base_url)
    jobs = manager(tmp_path, monkeypatch, settings, refused={DOWN: DEGRADED_EVENT})
    try:
        rec = await jobs.run(jobs.prepare_request(backend="nvidia", prompt="hello", cwd=str(tmp_path)))
    finally:
        await jobs.shutdown()
    assert _models(tmp_path) == [DOWN, SUPER] and rec.status == "completed" and rec.model == SUPER
    assert ("POST", "/v1/responses", f"Bearer {KEY}", SUPER) in endpoint.asked
    assert model_health.checked_at(settings.state_dir, "nvidia") is not None


async def test_a_named_model_nvidia_refuses_is_started_once_and_never_swapped(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _settings(tmp_path)
    model_health.note(settings.state_dir, "nvidia", QWEN, "works", "a job completed")
    jobs = manager(tmp_path, monkeypatch, settings, refused={DOWN: DEGRADED_EVENT})
    try:
        rec = await jobs.run(jobs.prepare_request(backend="nvidia", model=DOWN, prompt="hi", cwd=str(tmp_path)))
    finally:
        await jobs.shutdown()
    assert _models(tmp_path) == [DOWN] and rec.status == "failed" and rec.model == DOWN and not rec.model_notice


# For each provider: the model known to work, and each model named, how Codex reported it, the failure it is, the
# words of the guidance (with the working model beside them), and the state kept (None: nothing kept).
REFUSALS = {
    "nvidia": (SUPER, [(DOWN, DEGRADED_EVENT, "model_unavailable", "down at NVIDIA", "down"),
                       (KIMI, NOT_FOUND_EVENT, "model_unavailable", "not on the API jobs use", "not_on_api")]),
    "openrouter": (INTELLECT, [(ULTRA, OPENROUTER_DEGRADED_EVENT, "model_unavailable", "down at OpenRouter", "down"),
                               (GEMMA, RATE_LIMITED_EVENT, "quota_exceeded", None, None)]),  # a 429 is never down
}


@pytest.mark.parametrize("backend", list(REFUSALS))
async def test_a_model_the_provider_refuses_is_model_unavailable_naming_the_models_that_work_and_a_429_is_never_down(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest, backend: str) -> None:
    working, runs = REFUSALS[backend]
    provider = _served(request, backend).provider if backend == "openrouter" else None
    settings = _settings(tmp_path)
    model_health.note(settings.state_dir, backend, working, "works", "a job completed")
    jobs = manager(tmp_path, monkeypatch, settings, provider, {model: event for model, event, *_ in runs})
    try:
        recs = [await jobs.run(jobs.prepare_request(backend=backend, model=model, prompt="a", cwd=str(tmp_path)))
                for model, *_ in runs]
    finally:
        await jobs.shutdown()
    states = model_health.states(settings.state_dir, backend)
    for rec, (model, _, reason, words, state) in zip(recs, runs):
        assert rec.failure_reason == reason, model
        if words is not None:
            assert words in (rec.retry_guidance or "") and working in (rec.retry_guidance or ""), model
        assert (states.get(model) or {}).get("state") == state, model
    assert _models(tmp_path) == [model for model, *_ in runs]  # each started once
    assert _key(backend) not in model_health.record_path(settings.state_dir).read_text(encoding="utf-8")


async def test_names_reach_nvidia_as_its_ids_and_a_model_known_not_to_run_is_refused_before_it_starts(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _settings(tmp_path)
    _listed(settings.state_dir, "nvidia", (SUPER, SUPER), (QWEN, QWEN), (KIMI, KIMI))
    model_health.note(settings.state_dir, "nvidia", SUPER, "works", "a job completed")
    model_health.note(settings.state_dir, "nvidia", KIMI, "not_on_api", "404 on /responses")
    jobs = manager(tmp_path, monkeypatch, settings)
    try:
        asked = {name: jobs.prepare_request(backend="nvidia", model=name, prompt="x", cwd=str(tmp_path)).model
                 for name in ("super", "qwen", "nemotron")}
        assert asked == {"super": SUPER, "qwen": QWEN, "nemotron": "nemotron"}  # the family's name is the default
        with pytest.raises(ValueError) as refused:
            jobs.prepare_request(backend="nvidia", model="kimi", prompt="x", cwd=str(tmp_path))
    finally:
        await jobs.shutdown()
    assert KIMI in str(refused.value) and "not on the API jobs use" in str(refused.value)
    assert SUPER in str(refused.value) and _models(tmp_path) == []


@pytest.mark.parametrize("backend", ["nvidia", "openrouter"])
async def test_backends_with_refresh_checks_the_models_says_which_work_and_ends_in_time(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest, backend: str) -> None:
    served = _served(request, backend)
    if backend == "nvidia":
        served.list(SUPER, DOWN, KIMI, BUSY)
        default, provider = DOWN, None
        settings = _settings(tmp_path, default_nvidia_model=DOWN, nvidia_base_url=served.base_url)
    else:
        monkeypatch.setattr(keyed, "REFRESH_SECONDS", 2.0)
        served.slow = {GEMMA: 6.0}  # the last one asked
        default, provider = ULTRA, served.provider
        settings = _settings(tmp_path, default_openrouter_model=ULTRA)
    jobs = manager(tmp_path, monkeypatch, settings, provider)
    mcp, _ = create_server(settings=settings, manager=jobs, nesting=NOT_NESTED)
    try:
        before = tool_data(await mcp.call_tool("backends", {}))["backends"][backend]
        assert served.asked == [] and "models_work" not in before  # never checked, and not checked unasked
        assert before["available"] is True
        started = time.monotonic()
        after = tool_data(await mcp.call_tool("backends", {"refresh_models": True}))["backends"][backend]
        took = time.monotonic() - started
    finally:
        await jobs.shutdown()
    assert after["available"] is True and after["models_checked_at"]
    assert default in after["models_not_working"] and default in after["default_model_refused"]
    for key in (KEY, FREE_KEY, PAID_KEY):
        assert key not in json.dumps(after)
    if backend == "nvidia":
        assert after["models_work"] == [SUPER]
        assert set(after["models_not_working"]) == {DOWN, KIMI} and "DEGRADED" in after["models_not_working"][DOWN]
        assert after["models_not_known"] == {BUSY: "rate-limited (429)"}
        assert SUPER in after["default_model_refused"]
    else:
        assert took < 5.0, took  # the check stops asking at its bound; a slow model is cut off there
        assert after["free_requests_today"] == {"used": 32, "limit": 1000, "remaining": 968}
        assert "key_refused" not in after


# For each provider: the models it lists (none kept for OpenRouter) and those noted working. NVIDIA's part of the line
# has built-in names before any is known; OpenRouter's has none, its models come and go.
NAMES = {"nvidia": ((DOWN, SUPER, QWEN), (QWEN, SUPER)), "openrouter": ((), (GLM,))}


@pytest.mark.parametrize("backend", list(NAMES))
def test_the_names_line_names_a_providers_working_models_only_once_some_are_known(tmp_path: Path, backend: str) -> None:
    listed, working = NAMES[backend]
    if listed:
        _listed(tmp_path, backend, *((m, m) for m in listed))
    before = model_names.names(tmp_path)
    for model in working:
        model_health.note(tmp_path, backend, model, "works", "a job completed")
    after = model_names.names(tmp_path)
    named = after.split(f"`{backend}` ", 1)[1]
    expected = [m for m in (listed or working) if m in working]  # in the list's order
    assert named == ", ".join(model_health.spoken(m) for m in expected) and named not in before
    if backend == "openrouter":  # no built-in name stands in for models that come and go
        assert f"`{backend}`" not in before and after == f"{before}; `{backend}` {named}"
    assert [model_health.match(tmp_path, backend, name) for name in named.split(", ")] == expected

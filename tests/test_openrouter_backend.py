"""OpenRouter's free models as the `openrouter` backend (`backends/keyed.py`): the locks that stop a paid call before
anything is sent, the keys kept apart, the model check and the names, and what `backends` and `usage` say.

OpenRouter is a local HTTP server on 127.0.0.1 playing `GET /api/v1/key`, `GET /api/v1/models` and
`POST /api/v1/responses` with answers shaped as OpenRouter gave them on 2026-12-20; the provider value is the real one
with only its address replaced. Codex is a stand-in script that logs what it was started with and fails a model as
Codex 0.179 reported OpenRouter's refusals. No test reaches OpenRouter or starts the real CLI, and every key is a
made-up one.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from collections.abc import Iterator, Mapping, MutableMapping
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from agent_bridge import model_names, paid, runners
from agent_bridge.backends import keyed, model_health
from agent_bridge.backends.codex import CodexRunner
from agent_bridge.backends.keyed import OPENROUTER, KeyedRunner
from agent_bridge.backends.nvidia import NvidiaRunner
from agent_bridge.config import Settings
from agent_bridge.jobs import JobManager
from agent_bridge.models import RunRequest
from agent_bridge.nesting import NOT_NESTED
from agent_bridge.server import create_server

FREE_KEY = "sk-or-v1-made-up-free-key-for-the-tests"
PAID_KEY = "sk-or-v1-made-up-paid-key-never-to-be-read"
NV_KEY = "nvapi-made-up-for-the-openrouter-tests"

GLM = "z-ai/glm-5.3:free"
GLM_PAID = "z-ai/glm-5.3"
INTELLECT = "prime-intellect/intellect-4:free"
SUPER = "nvidia/nemotron-3.5-super-vl:free"
ULTRA = "nvidia/nemotron-3-ultra-550b-a55b:free"
GEMMA = "google/gemma-4-31b-it:free"
PRICED = "acme/priced-but-named-free:free"  # a `:free` id the price list does not price at 0
ALIAS = "~z-ai/glm-latest:free"
ZERO = {"prompt": "0", "completion": "0", "request": "0", "image": "0", "web_search": "0", "internal_reasoning": "0",
        "input_cache_read": "0", "input_cache_write": "0", "audio": "0", "overrides": {}}
PRICES: dict[str, dict[str, Any]] = {
    GLM: ZERO, INTELLECT: ZERO, SUPER: ZERO, ULTRA: ZERO, GEMMA: ZERO, ALIAS: ZERO,
    GLM_PAID: {"prompt": "0.0000006", "completion": "0.0000022"},
    PRICED: {**ZERO, "overrides": {"long_context": {"prompt": "0.000001"}}},
}
KEY_DATA = {"label": "sk-or-v1-mad...", "limit": 0, "limit_remaining": 0, "usage": 0, "is_free_tier": False,
            "free_model_daily_requests": {"used": 32, "limit": 1000, "remaining": 968}}
# What OpenRouter answered on `/responses`, and how Codex 0.179 reported it in a job.
DEGRADED = {"error": {"message": "Function id '00000000-0000-4000-8000-000000000000': DEGRADED function cannot be "
                                 "invoked", "code": 400, "metadata": {"provider_name": "Nvidia"}}}
RATE_LIMITED = {"error": {"message": f"{GEMMA} is temporarily rate-limited upstream. Please retry shortly.",
                          "code": 429}}
DEGRADED_EVENT = {"type": "turn.failed", "error": {"message": f"unexpected status 400 Bad Request: "
                                                              f"{json.dumps(DEGRADED)}"}}
RATE_LIMITED_EVENT = {"type": "turn.failed", "error": {
    "message": "exceeded retry limit, last status: 429 Too Many Requests"}}

FAKE_CODEX = r'''
import json, os, sys

args = sys.argv[1:]
if args == ["--version"]:
    print("codex-cli 0.179.0-fake", flush=True)
    sys.exit(0)
if args and args[-1] == "-":
    sys.stdin.read()
model = args[args.index("-m") + 1] if "-m" in args else None
names = ("OPENROUTER_API_KEY_FREE", "OPENROUTER_API_KEY", "NVIDIA_API_KEY", "CODEX_HOME")
seen = {n: os.environ.get(n) for n in names if os.environ.get(n) is not None}
with open(os.environ["FAKE_RUN_LOG_FILE"], "a", encoding="utf-8") as fh:
    fh.write(json.dumps({"model": model, "argv": args, "env": seen}) + "\n")
refused = json.loads(os.environ.get("FAKE_REFUSED", "{}"))
if model in refused:
    print(json.dumps({"type": "thread.started", "thread_id": "or-thread-refused"}), flush=True)
    print(json.dumps(refused[model]), flush=True)
    sys.exit(1)
print(json.dumps({"type": "thread.started", "thread_id": "or-thread-ok"}), flush=True)
print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": f"ran on {model}"}}), flush=True)
print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 2}}), flush=True)
'''


class OpenRouter:
    """The local stand-in: every request it was asked (method, path, Authorization, model), its answers."""

    def __init__(self) -> None:
        self.asked: list[tuple[str, str, str | None, str | None]] = []
        self.key_status = 200
        self.key_body: Any = {"data": dict(KEY_DATA)}
        self.prices = dict(PRICES)
        self.more: list[dict[str, Any]] = []  # entries listed after those of `prices`: an id listed twice
        self.answers: dict[str, tuple[int, dict[str, Any]]] = {ULTRA: (400, DEGRADED), GEMMA: (429, RATE_LIMITED)}
        self.slow: dict[str, float] = {}
        stand_in = self

        class Handler(BaseHTTPRequestHandler):
            def _send(self, code: int, body: Any) -> None:
                raw = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:  # noqa: N802 - http.server's name
                stand_in.asked.append(("GET", self.path, self.headers.get("Authorization"), None))
                if self.path == "/api/v1/key":
                    self._send(stand_in.key_status, stand_in.key_body)
                elif self.path == "/api/v1/models":
                    self._send(200, {"data": [*({"id": m, "pricing": p} for m, p in stand_in.prices.items()),
                                              *stand_in.more]})
                else:
                    self._send(404, {})

            def do_POST(self) -> None:  # noqa: N802 - http.server's name
                model = json.loads(self.rfile.read(int(self.headers["Content-Length"]))).get("model")
                stand_in.asked.append(("POST", self.path, self.headers.get("Authorization"), model))
                time.sleep(stand_in.slow.get(model, 0.0))
                code, body = stand_in.answers.get(model, (200, {"object": "response", "output": []}))
                self._send(code, body)

            def log_message(self, *args: Any) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}/api/v1"
        self.provider = replace(OPENROUTER, base_url=self.base_url)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def posts(self) -> list[str | None]:
        return [model for method, _, _, model in self.asked if method == "POST"]


@pytest.fixture
def openrouter() -> Iterator[OpenRouter]:
    keyed._PRICES.clear()
    served = OpenRouter()
    yield served
    served.server.shutdown()
    served.server.server_close()
    keyed._PRICES.clear()


@pytest.fixture(autouse=True)
def _made_up_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in ("AGENT_BRIDGE_OPENROUTER_MODEL", "AGENT_BRIDGE_OPENROUTER_EFFORT", "AGENT_BRIDGE_OPENROUTER_CODEX_HOME",
                "AGENT_BRIDGE_NVIDIA_KEY_ENV", "AGENT_BRIDGE_NVIDIA_MODEL", "AGENT_BRIDGE_CHILD_ENV",
                "AGENT_BRIDGE_CHILD_ENV_KEEP"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("OPENROUTER_API_KEY_FREE", FREE_KEY)
    monkeypatch.setenv("OPENROUTER_API_KEY", PAID_KEY)
    monkeypatch.setenv("NVIDIA_API_KEY", NV_KEY)


def _settings(tmp_path: Path, **overrides: Any) -> Settings:
    base: dict[str, Any] = dict(
        default_neon_model="neon-high", default_codex_model="gpt-6.2-sol", default_codex_effort="high",
        default_timeout_seconds=60, max_concurrent_jobs=4, max_stored_jobs=50, models_cache_ttl_seconds=900.0,
        quota_cache_ttl_seconds=120.0, owner_stale_seconds=30.0, state_dir=tmp_path / "state",
        agy_bin=str(tmp_path / "missing-agy.exe"), codex_bin=str(tmp_path / "missing-codex.exe"),
        claude_bin=str(tmp_path / "missing-claude.exe"), default_cwd=tmp_path,
        nvidia_codex_home=tmp_path / "codex-nvidia", openrouter_codex_home=tmp_path / "codex-openrouter",
        nvidia_base_url="http://127.0.0.1:9/v1",  # nothing listens there
    )
    base.update(overrides)
    return Settings(**base)


def _script(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, refused: dict[str, Any] | None = None) -> Path:
    script = tmp_path / "fake_codex.py"
    script.write_text(FAKE_CODEX.strip() + "\n", encoding="utf-8")
    monkeypatch.setenv("FAKE_RUN_LOG_FILE", str(tmp_path / "spawns.jsonl"))
    monkeypatch.setenv("FAKE_REFUSED", json.dumps(refused or {}))
    return script


class StubRunner(KeyedRunner):
    def __init__(self, settings: Settings, provider: keyed.KeyedProvider, script: Path) -> None:
        self._script = script
        super().__init__(settings, provider)

    def resolve_command(self) -> list[str]:
        return [sys.executable, str(self._script)]


class StubNvidia(NvidiaRunner):
    def __init__(self, settings: Settings, script: Path) -> None:
        self._script = script
        super().__init__(settings)

    def resolve_command(self) -> list[str]:
        return [sys.executable, str(self._script)]


class StubCodex(CodexRunner):
    def __init__(self, settings: Settings, script: Path) -> None:
        self._script = script
        super().__init__(settings)

    def resolve_command(self) -> list[str]:
        return [sys.executable, str(self._script)]


def _manager(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, settings: Settings, openrouter: OpenRouter,
             refused: dict[str, Any] | None = None) -> JobManager:
    script = _script(tmp_path, monkeypatch, refused)
    return JobManager(settings, runners={"openrouter": StubRunner(settings, openrouter.provider, script)},
                      nvidia_runner=StubNvidia(settings, script), codex_runner=StubCodex(settings, script))


def _spawned(tmp_path: Path) -> list[dict[str, Any]]:
    log = tmp_path / "spawns.jsonl"
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


async def _job(manager: JobManager, tmp_path: Path, **kwargs: Any) -> Any:
    return await manager.run(manager.prepare_request(backend="openrouter", prompt="hello", cwd=str(tmp_path),
                                                     **kwargs))


def _tool_data(raw: Any) -> dict[str, Any]:
    if hasattr(raw, "structured_content") and isinstance(raw.structured_content, dict):
        return raw.structured_content
    if isinstance(raw, tuple):
        return raw[1]
    return json.loads((raw.content if hasattr(raw, "content") else raw)[0].text)


def _nothing_sent(openrouter: OpenRouter, tmp_path: Path, rec: Any) -> None:
    """Refused before anything went to a model: no `/responses` request, no Codex started, no provider touched."""
    assert openrouter.posts() == [] and _spawned(tmp_path) == []
    assert rec.status == "failed" and rec.provider_invoked is False


# --- The three refusals of "done when", each before anything is sent ---


async def test_a_paid_model_is_refused_before_anything_is_sent_whatever_the_settings_file_says(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, openrouter: OpenRouter) -> None:
    settings = _settings(tmp_path)
    config = settings.state_dir / "chat" / "config.json"
    config.parent.mkdir(parents=True)
    config.write_text(json.dumps({"paid": ["openrouter"]}), encoding="utf-8")
    manager = _manager(tmp_path, monkeypatch, settings, openrouter)
    try:
        rec = await _job(manager, tmp_path, model=GLM_PAID)
    finally:
        await manager.shutdown()
    _nothing_sent(openrouter, tmp_path, rec)
    assert openrouter.asked == []  # the id alone refuses it: not even the key is asked
    assert rec.failure_reason == "model_unavailable" and ":free" in (rec.error or "")
    assert '"paid": ["openrouter"]' in (rec.retry_guidance or "") and "changes nothing" in (rec.retry_guidance or "")


async def test_a_key_with_a_real_limit_is_refused_before_anything_is_sent(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, openrouter: OpenRouter) -> None:
    openrouter.key_body = {"data": {**KEY_DATA, "limit": 5, "limit_remaining": 5}}
    manager = _manager(tmp_path, monkeypatch, _settings(tmp_path), openrouter)
    try:
        rec = await _job(manager, tmp_path, model=GLM)
    finally:
        await manager.shutdown()
    _nothing_sent(openrouter, tmp_path, rec)
    assert rec.failure_reason == "auth_error" and "credit limit of 5, not 0" in (rec.error or "")
    assert "OPENROUTER_API_KEY_FREE" in (rec.retry_guidance or "") and FREE_KEY not in f"{rec.error}{rec.retry_guidance}"


@pytest.mark.parametrize("limit", [None, ...], ids=["unlimited", "not-said"])
async def test_a_key_with_no_limit_is_refused_before_anything_is_sent(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, openrouter: OpenRouter, limit: Any) -> None:
    data = {k: v for k, v in KEY_DATA.items() if k != "limit"}
    openrouter.key_body = {"data": data if limit is ... else {**data, "limit": limit}}
    manager = _manager(tmp_path, monkeypatch, _settings(tmp_path), openrouter)
    try:
        rec = await _job(manager, tmp_path)  # the default model, a free one
    finally:
        await manager.shutdown()
    _nothing_sent(openrouter, tmp_path, rec)
    assert rec.failure_reason == "auth_error"
    assert ("no credit limit (unlimited)" if limit is None else "does not say its credit limit") in (rec.error or "")


@pytest.mark.parametrize("answer", ["zero-as-text", "true", "server-error", "not-json"])
async def test_a_key_check_that_does_not_read_exactly_zero_refuses_the_job(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, openrouter: OpenRouter, answer: str) -> None:
    openrouter.key_body, openrouter.key_status = {
        "zero-as-text": ({"data": {**KEY_DATA, "limit": "0"}}, 200), "true": ({"data": {**KEY_DATA, "limit": False}}, 200),
        "server-error": ({"error": "boom"}, 500), "not-json": (b"<html>", 200)}[answer]
    manager = _manager(tmp_path, monkeypatch, _settings(tmp_path), openrouter)
    try:
        rec = await _job(manager, tmp_path, model=GLM, mode="edit")  # an edit job: a failed read is not retried
    finally:
        await manager.shutdown()
    _nothing_sent(openrouter, tmp_path, rec)
    assert "no job starts" in (rec.error or "")


async def test_a_free_id_the_price_list_does_not_price_at_zero_is_refused_before_anything_is_sent(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, openrouter: OpenRouter) -> None:
    openrouter.prices["acme/unparsable:free"] = {**ZERO, "completion": "free"}
    manager = _manager(tmp_path, monkeypatch, _settings(tmp_path), openrouter)
    try:
        refused = {m: await _job(manager, tmp_path, model=m)
                   for m in (PRICED, "acme/unparsable:free", "acme/not-listed:free", ALIAS)}
    finally:
        await manager.shutdown()
    for model, rec in refused.items():
        _nothing_sent(openrouter, tmp_path, rec)
        assert rec.failure_reason == "model_unavailable" and model in (rec.error or ""), model
    assert "price list does not say 0" in (refused[PRICED].error or "")
    assert "not in OpenRouter's price list" in (refused["acme/not-listed:free"].error or "")


async def test_prices_left_out_or_an_id_listed_twice_with_a_price_refuse_the_job_before_anything_is_sent(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, openrouter: OpenRouter) -> None:
    twice = "acme/listed-twice:free"
    openrouter.prices.update({"acme/empty-objects-only:free": {"overrides": {}, "tiers": {}},
                              "acme/no-completion:free": {"prompt": "0", "request": "0"},
                              "acme/nested-main-prices:free": {"prompt": {}, "completion": {}}, twice: ZERO})
    openrouter.more = [{"id": twice, "pricing": {**ZERO, "completion": "0.0000022"}}]
    models = ("acme/empty-objects-only:free", "acme/no-completion:free", "acme/nested-main-prices:free", twice)
    manager = _manager(tmp_path, monkeypatch, _settings(tmp_path), openrouter)
    try:
        refused = {m: await _job(manager, tmp_path, model=m) for m in models}
    finally:
        await manager.shutdown()
    for model, rec in refused.items():
        _nothing_sent(openrouter, tmp_path, rec)
        assert rec.failure_reason == "model_unavailable" and "price list does not say 0" in (rec.error or ""), model


# --- A job that runs, and the keys kept apart ---


async def test_a_free_job_runs_on_its_own_home_and_address_with_web_search_off(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, openrouter: OpenRouter) -> None:
    settings = _settings(tmp_path)
    manager = _manager(tmp_path, monkeypatch, settings, openrouter)
    try:
        rec = await _job(manager, tmp_path, model="glm")
    finally:
        await manager.shutdown()
    assert rec.status == "completed" and rec.model == GLM and rec.quota_pool == "openrouter"
    [spawn] = _spawned(tmp_path)
    argv = spawn["argv"]
    for flag in (f"model_providers.openrouter.base_url={json.dumps(openrouter.base_url)}",
                 'model_providers.openrouter.env_key="OPENROUTER_API_KEY_FREE"', 'model_provider="openrouter"',
                 'web_search="disabled"', f"review_model={json.dumps(GLM)}",
                 'shell_environment_policy.exclude=["OPENROUTER_API_KEY_FREE"]'):
        assert flag in argv, flag
    assert spawn["env"]["CODEX_HOME"] == str(tmp_path / "codex-openrouter")
    assert [(m, p) for m, p, _, _ in openrouter.asked] == [("GET", "/api/v1/key"), ("GET", "/api/v1/models")]
    assert {auth for _, _, auth, _ in openrouter.asked} == {f"Bearer {FREE_KEY}"}
    assert model_health.states(settings.state_dir, "openrouter")[GLM]["state"] == "works"


async def test_each_key_reaches_only_its_own_backend_and_the_paid_key_none(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, openrouter: OpenRouter) -> None:
    # Even with every name kept and the environment passed on as it is, no job gets a key not its own.
    keep = frozenset({"OPENROUTER_API_KEY_FREE", "OPENROUTER_API_KEY", "NVIDIA_API_KEY"})
    settings = _settings(tmp_path, child_env="inherit", child_env_keep=keep)
    manager = _manager(tmp_path, monkeypatch, settings, openrouter)
    try:
        for backend in ("openrouter", "nvidia", "codex"):
            rec = await manager.run(manager.prepare_request(backend=backend, prompt="hi", cwd=str(tmp_path)))
            assert rec.status == "completed", (backend, rec.error)
    finally:
        await manager.shutdown()
    given = [spawn["env"] for spawn in _spawned(tmp_path)]
    assert [{k: v for k, v in env.items() if k != "CODEX_HOME"} for env in given] == [
        {"OPENROUTER_API_KEY_FREE": FREE_KEY}, {"NVIDIA_API_KEY": NV_KEY}, {}]
    probe = runners.probe_env(settings)
    assert not {"OPENROUTER_API_KEY_FREE", "OPENROUTER_API_KEY", "NVIDIA_API_KEY"} & {k.upper() for k in probe}


# --- The record, the check and the names ---


def test_the_check_reads_the_key_first_and_asks_only_free_models_priced_at_zero(
        tmp_path: Path, openrouter: OpenRouter) -> None:
    found = model_health.check("openrouter", openrouter.base_url, FREE_KEY, tmp_path)
    assert openrouter.asked[0][:2] == ("GET", "/api/v1/key")
    assert sorted(openrouter.posts()) == sorted([GLM, INTELLECT, SUPER, ULTRA, GEMMA])  # no paid, priced or ~ one
    assert found == {GLM: "works", INTELLECT: "works", SUPER: "works", ULTRA: "down", GEMMA: "unknown"}

    openrouter.asked.clear()
    openrouter.key_body = {"data": {**KEY_DATA, "limit": None}}
    with pytest.raises(ValueError) as refused:
        model_health.check("openrouter", openrouter.base_url, FREE_KEY, tmp_path)
    assert "unlimited" in str(refused.value) and FREE_KEY not in str(refused.value)
    assert [(m, p) for m, p, _, _ in openrouter.asked] == [("GET", "/api/v1/key")]


def test_the_check_refuses_any_other_paid_address(tmp_path: Path, openrouter: OpenRouter,
                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(paid, "FREE_HOSTS", frozenset())  # so `localhost` is an address like any other
    with pytest.raises(ValueError) as refused:
        model_health.check("openrouter", openrouter.base_url.replace("127.0.0.1", "localhost"), FREE_KEY, tmp_path)
    assert "counts as paid" in str(refused.value) and openrouter.asked == []


def test_names_find_free_ids_a_working_one_first(tmp_path: Path) -> None:
    path = tmp_path / "chat" / "models.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"openrouter": {"models": [{"id": m, "label": m} for m in (
        GLM_PAID, GLM, INTELLECT, SUPER, ULTRA, ALIAS)]}}), encoding="utf-8")
    model_health.note(tmp_path, "openrouter", SUPER, "works", "a job completed")
    model_health.note(tmp_path, "openrouter", ULTRA, "down", "refused as DEGRADED")
    found = {asked: model_health.match(tmp_path, "openrouter", asked)
             for asked in ("glm", "glm 5.3", "intellect", "nemotron super", "nemotron", "Glm 5.3")}
    assert found == {"glm": GLM, "glm 5.3": GLM, "intellect": INTELLECT, "nemotron super": SUPER,
                     "nemotron": SUPER,  # Ultra is bigger, but down
                     "Glm 5.3": GLM}
    assert model_health.spoken(GLM) == "Glm 5.3" and model_health.match(tmp_path, "openrouter", "x/y") == "x/y"


def test_the_names_line_names_openrouter_only_once_something_of_it_is_known(tmp_path: Path) -> None:
    before = model_names.names(tmp_path)
    model_health.note(tmp_path, "openrouter", GLM, "works", "a job completed")
    after = model_names.names(tmp_path)
    assert "openrouter" not in before  # no built-in name stands in for models that come and go
    assert after == f"{before}; `openrouter` {model_health.spoken(GLM)}"
    assert model_health.match(tmp_path, "openrouter", model_health.spoken(GLM)) == GLM


async def test_a_name_reaches_the_job_as_its_free_id_with_no_list_kept(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, openrouter: OpenRouter) -> None:
    manager = _manager(tmp_path, monkeypatch, _settings(tmp_path), openrouter)
    try:
        asked = {name: manager.prepare_request(backend="openrouter", model=name, prompt="x", cwd=str(tmp_path)).model
                 for name in ("GLM", "glm 5.3", "openrouter")}
    finally:
        await manager.shutdown()
    assert asked == {"GLM": GLM, "glm 5.3": GLM, "openrouter": "openrouter"}  # the default's family name: the default


async def test_a_name_with_nothing_checked_yet_runs_on_its_id_after_one_check_and_no_later_job_checks_again(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, openrouter: OpenRouter) -> None:
    # A fresh state folder: no list kept, no check made. NVIDIA is pointed at the same stand-in (its list is OpenAI's
    # shape too), with a default that "super" does not find.
    settings = _settings(tmp_path, nvidia_base_url=openrouter.base_url, default_nvidia_model=INTELLECT)
    manager = _manager(tmp_path, monkeypatch, settings, openrouter)
    try:
        for backend, name in (("nvidia", "super"), ("openrouter", "nemotron super")):
            before = len(openrouter.posts())
            first = await manager.run(manager.prepare_request(backend=backend, model=name, prompt="hello",
                                                              cwd=str(tmp_path)))
            assert first.status == "completed" and first.model == SUPER, (backend, first.error)
            posts = openrouter.posts()[before:]
            assert posts and len(posts) == len(set(posts)), backend  # one check: each model asked once
        before = len(openrouter.posts())
        for backend, name in (("nvidia", "super"), ("openrouter", "nemotron super")):
            again = await manager.run(manager.prepare_request(backend=backend, model=name, prompt="hello",
                                                              cwd=str(tmp_path)))
            assert again.status == "completed" and again.model == SUPER, backend
        assert len(openrouter.posts()) == before  # no second check
    finally:
        await manager.shutdown()
    assert [s["model"] for s in _spawned(tmp_path)] == [SUPER] * 4
    assert model_health.checked_at(settings.state_dir, "nvidia") is not None
    assert model_health.checked_at(settings.state_dir, "openrouter") is not None

    # Another fresh state folder: a name the check finds nothing for fails before Codex starts.
    fresh = _manager(tmp_path, monkeypatch, _settings(tmp_path, state_dir=tmp_path / "state-2"), openrouter)
    try:
        none = await _job(fresh, tmp_path, model="no such model")
    finally:
        await fresh.shutdown()
    assert none.failure_reason == "model_unavailable" and none.provider_invoked is False
    assert (none.error or "").startswith("No OpenRouter model matches no such model. Models known to work: ")
    assert len(_spawned(tmp_path)) == 4


async def test_a_model_openrouter_reports_down_is_model_unavailable_and_a_429_is_never_down(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, openrouter: OpenRouter) -> None:
    settings = _settings(tmp_path)
    model_health.note(settings.state_dir, "openrouter", INTELLECT, "works", "a job completed")
    manager = _manager(tmp_path, monkeypatch, settings, openrouter, {ULTRA: DEGRADED_EVENT, GEMMA: RATE_LIMITED_EVENT})
    try:
        down = await _job(manager, tmp_path, model=ULTRA)
        busy = await _job(manager, tmp_path, model=GEMMA)
    finally:
        await manager.shutdown()
    assert down.failure_reason == "model_unavailable" and "down at OpenRouter" in (down.retry_guidance or "")
    assert INTELLECT in (down.retry_guidance or "")
    assert busy.failure_reason == "quota_exceeded"
    states = model_health.states(settings.state_dir, "openrouter")
    assert states[ULTRA]["state"] == "down" and GEMMA not in states
    assert [s["model"] for s in _spawned(tmp_path)] == [ULTRA, GEMMA]  # each started once


async def test_a_job_naming_no_model_falls_back_only_to_a_working_model_that_passes_the_price_lock(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, openrouter: OpenRouter) -> None:
    settings = _settings(tmp_path, default_openrouter_model=ULTRA)
    model_health.note(settings.state_dir, "openrouter", PRICED, "works", "a job completed")
    manager = _manager(tmp_path, monkeypatch, settings, openrouter, {ULTRA: DEGRADED_EVENT})
    try:
        priced = await _job(manager, tmp_path)
        model_health.note(settings.state_dir, "openrouter", PRICED, "down", "refused as DEGRADED")
        model_health.note(settings.state_dir, "openrouter", INTELLECT, "works", "a job completed")
        ran = await _job(manager, tmp_path)
    finally:
        await manager.shutdown()
    assert priced.status == "failed" and "price list does not say 0" in (priced.error or "")
    assert ran.status == "completed" and ran.model == INTELLECT and ULTRA in (ran.model_notice or "")
    assert [s["model"] for s in _spawned(tmp_path)] == [ULTRA, ULTRA, INTELLECT]  # PRICED was never started


# --- What `backends` and `usage` say ---


async def test_usage_with_quota_gives_todays_free_requests_from_the_key(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, openrouter: OpenRouter) -> None:
    settings = _settings(tmp_path)
    manager = _manager(tmp_path, monkeypatch, settings, openrouter)
    mcp, _ = create_server(settings=settings, manager=manager, nesting=NOT_NESTED)
    try:
        quota = _tool_data(await mcp.call_tool("usage", {"quota": True}))["quota"]
        monkeypatch.delenv("OPENROUTER_API_KEY_FREE")
        unset = _tool_data(await mcp.call_tool("usage", {"quota": True}))["quota"]
    finally:
        await manager.shutdown()
    pool = next(p for p in quota["pools"] if p["pool"] == "openrouter")
    assert "32 used, 968 left of 1000" in pool["note"] and "openrouter" not in quota["order"]
    assert [(m, p) for m, p, _, _ in openrouter.asked] == [("GET", "/api/v1/key")]
    assert "is not set" in next(p for p in unset["pools"] if p["pool"] == "openrouter")["note"]
    assert "openrouter" not in unset["summary"]  # a key not set is no failure to read


async def test_backends_with_refresh_checks_the_free_models_says_the_count_and_ends_in_time(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, openrouter: OpenRouter) -> None:
    monkeypatch.setattr(keyed, "REFRESH_SECONDS", 2.0)
    openrouter.slow = {GEMMA: 6.0}  # the last one asked
    settings = _settings(tmp_path, default_openrouter_model=ULTRA)
    manager = _manager(tmp_path, monkeypatch, settings, openrouter)
    mcp, _ = create_server(settings=settings, manager=manager, nesting=NOT_NESTED)
    try:
        before = _tool_data(await mcp.call_tool("backends", {}))["backends"]["openrouter"]
        assert openrouter.asked == [] and before["available"] is True
        started = time.monotonic()
        after = _tool_data(await mcp.call_tool("backends", {"refresh_models": True}))["backends"]["openrouter"]
        took = time.monotonic() - started
    finally:
        await manager.shutdown()
    assert took < 5.0, took  # the check stops asking at its bound; a slow model is cut off there
    assert after["free_requests_today"] == {"used": 32, "limit": 1000, "remaining": 968}
    assert "key_refused" not in after and after["models_checked_at"]
    assert ULTRA in after["models_not_working"] and ULTRA in after["default_model_refused"]
    assert FREE_KEY not in json.dumps(after) and PAID_KEY not in json.dumps(after)


class Watched(MutableMapping[str, str]):
    """The process environment, noting every variable whose value was fetched (by `[]`, `get`, `items` or `values`);
    listing the names fetches none."""

    def __init__(self, env: Mapping[str, str]) -> None:
        self._env, self.fetched = dict(env), set()

    def __getitem__(self, name: str) -> str:
        self.fetched.add(name.upper())
        return self._env[name]

    def __setitem__(self, name: str, value: str) -> None:
        self._env[name] = value

    def __delitem__(self, name: str) -> None:
        del self._env[name]

    def __iter__(self) -> Iterator[str]:
        return iter(list(self._env))

    def __len__(self) -> int:
        return len(self._env)

    def copy(self) -> dict[str, str]:
        return dict(self._env)


async def test_a_missing_free_key_is_not_set_and_the_paid_key_is_never_read(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, openrouter: OpenRouter) -> None:
    monkeypatch.delenv("OPENROUTER_API_KEY_FREE")
    settings = _settings(tmp_path)
    watched = Watched(os.environ)
    monkeypatch.setattr(os, "environ", watched)
    assert keyed.lookup_key(OPENROUTER, settings) is None  # the paid key is set, and not taken in its place
    runner = StubRunner(settings, openrouter.provider, _script(tmp_path, monkeypatch))
    rec = await runner.run(RunRequest(backend="openrouter", prompt="hi", cwd=str(tmp_path)))
    assert rec.failure_reason == "auth_error" and "OPENROUTER_API_KEY_FREE is not set" in (rec.error or "")
    assert openrouter.asked == [] and _spawned(tmp_path) == []
    assert "OPENROUTER_API_KEY" not in watched.fetched and "OPENROUTER_API_KEY" in {k.upper() for k in watched}


@pytest.mark.parametrize("name", ["OPENROUTER_API_KEY", "openrouter_api_key_free"])
def test_nvidias_key_variable_may_not_name_an_openrouter_key(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    monkeypatch.setenv("AGENT_BRIDGE_NVIDIA_KEY_ENV", name)
    with pytest.raises(ValueError) as refused:
        Settings.from_env()
    with pytest.raises(ValueError):
        _settings(tmp_path, nvidia_key_env=name)
    said = str(refused.value)
    assert "AGENT_BRIDGE_NVIDIA_KEY_ENV" in said and FREE_KEY not in said and PAID_KEY not in said

    # Settings made past the check still read no OpenRouter key for NVIDIA, nor fetch its value.
    settings = _settings(tmp_path)
    object.__setattr__(settings, "nvidia_key_env", name)
    watched = Watched(os.environ)
    monkeypatch.setattr(os, "environ", watched)
    assert keyed.lookup_key(keyed.NVIDIA, settings) is None
    assert not {"OPENROUTER_API_KEY", "OPENROUTER_API_KEY_FREE"} & watched.fetched
    assert "OPENROUTER_API_KEY" in keyed.key_names(settings) and "OPENROUTER_API_KEY_FREE" in keyed.key_names(settings)

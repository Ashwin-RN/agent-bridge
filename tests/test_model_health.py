"""Which NVIDIA models answer (`backends/model_health.py`): the check, what jobs learn, the names, the default's
fallback, and what `backends`, the pick and the names line make of it.

The endpoint is a local HTTP server on 127.0.0.1 playing NVIDIA's `GET /v1/models` and `POST /v1/responses`, with
the answers NVIDIA gave on 2026-12-20; Codex is a stand-in script that fails a model as real Codex 0.179 reported
NVIDIA's refusals (the DEGRADED 400, the 404 on `/responses`). No test reaches NVIDIA or starts the real CLI, and the
key is a made-up one.
"""

from __future__ import annotations

import json
import sys
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from agent_bridge import model_names, paid, pick
from agent_bridge.backends import model_health
from agent_bridge.backends.nvidia import NvidiaRunner
from agent_bridge.config import Settings
from agent_bridge.jobs import JobManager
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
ANSWERS: dict[str, tuple[int, dict[str, Any]]] = {
    SUPER: (200, {"object": "response", "status": "completed", "output": [{"type": "message", "content": [
        {"type": "output_text", "text": "ok"}]}]}),
    QWEN: (200, {"object": "response", "status": "incomplete", "output": []}),
    DOWN: (400, {"status": 400, "title": "Bad Request",
                 "detail": "Function id '00000000-0000-4000-8000-000000000000': DEGRADED function cannot be invoked"}),
    KIMI: (404, {}),
    BUSY: (429, {"status": 429, "title": "Too Many Requests"}),
}
DEGRADED_EVENT = {"type": "turn.failed", "error": {"message": json.dumps(ANSWERS[DOWN][1])}}
NOT_FOUND_EVENT = {"type": "turn.failed", "error": {"message": (
    "unexpected status 404 Not Found: 404 page not found, url: https://integrate.api.nvidia.com/v1/responses, "
    "request id: 9edd286b-73a0-469e-bf38-a0e58be82a11")}}

FAKE_CODEX = r'''
import json, os, sys

args = sys.argv[1:]
if args == ["--version"]:
    print("codex-cli 0.179.0-fake", flush=True)
    sys.exit(0)
if args and args[-1] == "-":
    sys.stdin.read()
model = args[args.index("-m") + 1] if "-m" in args else None
with open(os.environ["FAKE_RUN_LOG_FILE"], "a", encoding="utf-8") as fh:
    fh.write(json.dumps({"model": model}) + "\n")
refused = json.loads(os.environ.get("FAKE_REFUSED", "{}"))
if model in refused:
    print(json.dumps({"type": "thread.started", "thread_id": "nv-thread-refused"}), flush=True)
    print(json.dumps(refused[model]), flush=True)
    sys.exit(1)
print(json.dumps({"type": "thread.started", "thread_id": "nv-thread-ok"}), flush=True)
print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": f"ran on {model}"}}), flush=True)
print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 2}}), flush=True)
'''


class Endpoint:
    """The local endpoint: every request it was asked (method, path, Authorization, model), its answers by model."""

    def __init__(self) -> None:
        self.asked: list[tuple[str, str, str | None, str | None]] = []
        self.listed = [SUPER, QWEN, DOWN, KIMI, BUSY, SLOW, MOVED, EMBED]
        self.slow_seconds = 3.0
        endpoint = self

        class Handler(BaseHTTPRequestHandler):
            def _send(self, code: int, body: dict[str, Any], **headers: str) -> None:
                raw = json.dumps(body).encode()
                self.send_response(code)
                for name, value in {"Content-Type": "application/json", **headers}.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:  # noqa: N802 - http.server's name
                endpoint.asked.append(("GET", self.path, self.headers.get("Authorization"), None))
                self._send(200, {"object": "list", "data": [{"id": m, "object": "model"} for m in endpoint.listed]})

            def do_POST(self) -> None:  # noqa: N802 - http.server's name
                model = json.loads(self.rfile.read(int(self.headers["Content-Length"]))).get("model")
                endpoint.asked.append(("POST", self.path, self.headers.get("Authorization"), model))
                if model == SLOW:
                    time.sleep(endpoint.slow_seconds)
                if model == MOVED:
                    self._send(302, {}, Location="/elsewhere/responses")
                    return
                code, body = ANSWERS.get(model, (200, {"output_text": "ok", "output": []}))
                self._send(code, body)

            def log_message(self, *args: Any) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


@pytest.fixture
def endpoint() -> Iterator[Endpoint]:
    served = Endpoint()
    yield served
    served.server.shutdown()
    served.server.server_close()


@pytest.fixture(autouse=True)
def _made_up_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """The made-up key in place of any the machine has, and nothing else of the machine's NVIDIA settings."""
    for var in ("AGENT_BRIDGE_NVIDIA_MODEL", "AGENT_BRIDGE_NVIDIA_KEY_ENV", "AGENT_BRIDGE_NVIDIA_BASE_URL",
                "AGENT_BRIDGE_NVIDIA_CODEX_HOME", "AGENT_BRIDGE_CHILD_ENV", "AGENT_BRIDGE_CHILD_ENV_KEEP"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("NVIDIA_API_KEY", KEY)


def _settings(tmp_path: Path, **overrides: Any) -> Settings:
    base: dict[str, Any] = dict(
        default_neon_model="neon-high", default_codex_model="gpt-6.2-sol", default_codex_effort="high",
        default_timeout_seconds=60, max_concurrent_jobs=4, max_stored_jobs=50, models_cache_ttl_seconds=900.0,
        quota_cache_ttl_seconds=120.0, owner_stale_seconds=30.0, state_dir=tmp_path / "state",
        agy_bin=str(tmp_path / "missing-agy.exe"), codex_bin=str(tmp_path / "missing-codex.exe"),
        claude_bin=str(tmp_path / "missing-claude.exe"), default_cwd=tmp_path,
        nvidia_codex_home=tmp_path / "codex-nvidia",
        nvidia_base_url="http://127.0.0.1:9/v1",  # nothing listens there: a test that needs an endpoint gives its own
    )
    base.update(overrides)
    return Settings(**base)


class StubNvidiaRunner(NvidiaRunner):
    def __init__(self, settings: Settings, script: Path) -> None:
        self._script = script
        super().__init__(settings)

    def resolve_command(self) -> list[str]:
        return [sys.executable, str(self._script)]


def _manager(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, settings: Settings,
             refused: dict[str, dict[str, Any]]) -> tuple[JobManager, Path]:
    script = tmp_path / "fake_codex.py"
    script.write_text(FAKE_CODEX.strip() + "\n", encoding="utf-8")
    log = tmp_path / "spawns.jsonl"
    monkeypatch.setenv("FAKE_RUN_LOG_FILE", str(log))
    monkeypatch.setenv("FAKE_REFUSED", json.dumps(refused))
    return JobManager(settings, nvidia_runner=StubNvidiaRunner(settings, script)), log


def _spawned(log: Path) -> list[str | None]:
    return [json.loads(line)["model"] for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


def _listed(state_dir: Path, *models: tuple[str, str]) -> None:
    path = model_names.models_path(state_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"nvidia": {"models": [{"id": i, "label": label} for i, label in models]}}),
                    encoding="utf-8")


def _tool_data(raw: Any) -> dict[str, Any]:
    if hasattr(raw, "structured_content") and isinstance(raw.structured_content, dict):
        return raw.structured_content
    if isinstance(raw, tuple):
        return raw[1]
    return json.loads((raw.content if hasattr(raw, "content") else raw)[0].text)


def _state(state_dir: Path, model: str) -> str | None:
    return (model_health.states(state_dir, "nvidia").get(model) or {}).get("state")


def test_the_check_asks_each_listed_chat_model_and_keeps_what_each_said(tmp_path: Path, endpoint: Endpoint) -> None:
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


def test_an_address_that_counts_as_paid_is_not_checked(tmp_path: Path, endpoint: Endpoint,
                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(paid, "FREE_HOSTS", frozenset())  # so `localhost` is an address like any other
    paid_url = endpoint.base_url.replace("127.0.0.1", "localhost")
    with pytest.raises(ValueError) as refused:
        model_health.check("nvidia", paid_url, KEY, tmp_path / "state")
    assert "counts as paid" in str(refused.value) and KEY not in str(refused.value)
    assert endpoint.asked == [] and not model_health.record_path(tmp_path / "state").exists()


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
    _listed(tmp_path, (DOWN, DOWN), (SUPER, SUPER), (LIGHTNING, LIGHTNING), (QWEN, QWEN), (KIMI, KIMI))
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


async def test_a_job_naming_no_model_runs_once_more_on_a_working_one_when_the_default_is_down(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _settings(tmp_path, default_nvidia_model=DOWN)
    model_health.note(settings.state_dir, "nvidia", QWEN, "works", "a job completed")
    manager, log = _manager(tmp_path, monkeypatch, settings, {DOWN: DEGRADED_EVENT})
    try:
        rec = await manager.run(manager.prepare_request(backend="nvidia", prompt="hello", cwd=str(tmp_path)))
    finally:
        await manager.shutdown()
    assert _spawned(log) == [DOWN, QWEN]
    assert rec.status == "completed" and rec.response == f"ran on {QWEN}" and rec.model == QWEN
    assert DOWN in (rec.model_notice or "") and QWEN in (rec.model_notice or "")
    assert "down at NVIDIA" in (rec.model_notice or "")
    assert rec.attempts is not None and [a["model"] for a in rec.attempts] == [DOWN, QWEN]
    assert (_state(settings.state_dir, DOWN), _state(settings.state_dir, QWEN)) == ("down", "works")


async def test_with_no_working_model_known_the_check_runs_first_and_chooses(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, endpoint: Endpoint) -> None:
    endpoint.listed = [DOWN, KIMI, SUPER]
    settings = _settings(tmp_path, default_nvidia_model=DOWN, nvidia_base_url=endpoint.base_url)
    manager, log = _manager(tmp_path, monkeypatch, settings, {DOWN: DEGRADED_EVENT})
    try:
        rec = await manager.run(manager.prepare_request(backend="nvidia", prompt="hello", cwd=str(tmp_path)))
    finally:
        await manager.shutdown()
    assert _spawned(log) == [DOWN, SUPER] and rec.status == "completed" and rec.model == SUPER
    assert ("POST", "/v1/responses", f"Bearer {KEY}", SUPER) in endpoint.asked
    assert model_health.checked_at(settings.state_dir, "nvidia") is not None


async def test_a_named_model_nvidia_refuses_is_started_once_and_never_swapped(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _settings(tmp_path)
    model_health.note(settings.state_dir, "nvidia", QWEN, "works", "a job completed")
    manager, log = _manager(tmp_path, monkeypatch, settings, {DOWN: DEGRADED_EVENT})
    try:
        rec = await manager.run(manager.prepare_request(backend="nvidia", model=DOWN, prompt="hi", cwd=str(tmp_path)))
    finally:
        await manager.shutdown()
    assert _spawned(log) == [DOWN] and rec.status == "failed" and rec.model == DOWN and not rec.model_notice


async def test_down_and_not_on_the_api_are_model_unavailable_and_name_the_models_that_work(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _settings(tmp_path)
    model_health.note(settings.state_dir, "nvidia", SUPER, "works", "a job completed")
    manager, _ = _manager(tmp_path, monkeypatch, settings, {DOWN: DEGRADED_EVENT, KIMI: NOT_FOUND_EVENT})
    try:
        down = await manager.run(manager.prepare_request(backend="nvidia", model=DOWN, prompt="a", cwd=str(tmp_path)))
        gone = await manager.run(manager.prepare_request(backend="nvidia", model=KIMI, prompt="b", cwd=str(tmp_path)))
    finally:
        await manager.shutdown()
    assert (down.failure_reason, gone.failure_reason) == ("model_unavailable", "model_unavailable")
    assert "down at NVIDIA" in (down.retry_guidance or "") and SUPER in (down.retry_guidance or "")
    assert "not on the API jobs use" in (gone.retry_guidance or "") and SUPER in (gone.retry_guidance or "")
    assert (_state(settings.state_dir, DOWN), _state(settings.state_dir, KIMI)) == ("down", "not_on_api")
    assert KEY not in model_health.record_path(settings.state_dir).read_text(encoding="utf-8")


async def test_names_reach_nvidia_as_its_ids_and_a_model_known_not_to_run_is_refused_before_it_starts(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _settings(tmp_path)
    _listed(settings.state_dir, (SUPER, SUPER), (QWEN, QWEN), (KIMI, KIMI))
    model_health.note(settings.state_dir, "nvidia", SUPER, "works", "a job completed")
    model_health.note(settings.state_dir, "nvidia", KIMI, "not_on_api", "404 on /responses")
    manager, log = _manager(tmp_path, monkeypatch, settings, {})
    try:
        asked = {name: manager.prepare_request(backend="nvidia", model=name, prompt="x", cwd=str(tmp_path)).model
                 for name in ("super", "qwen", "nemotron")}
        assert asked == {"super": SUPER, "qwen": QWEN, "nemotron": "nemotron"}  # the family's name is the default
        with pytest.raises(ValueError) as refused:
            manager.prepare_request(backend="nvidia", model="kimi", prompt="x", cwd=str(tmp_path))
    finally:
        await manager.shutdown()
    assert KIMI in str(refused.value) and "not on the API jobs use" in str(refused.value)
    assert SUPER in str(refused.value) and _spawned(log) == []


async def test_backends_with_refresh_checks_the_models_and_says_which_work(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, endpoint: Endpoint) -> None:
    endpoint.listed = [SUPER, DOWN, KIMI, BUSY]
    settings = _settings(tmp_path, default_nvidia_model=DOWN, nvidia_base_url=endpoint.base_url)
    manager, _ = _manager(tmp_path, monkeypatch, settings, {})
    mcp, _ = create_server(settings=settings, manager=manager, nesting=NOT_NESTED)
    try:
        before = _tool_data(await mcp.call_tool("backends", {}))["backends"]["nvidia"]
        assert endpoint.asked == [] and "models_work" not in before  # never checked, and not checked unasked
        after = _tool_data(await mcp.call_tool("backends", {"refresh_models": True}))["backends"]["nvidia"]
    finally:
        await manager.shutdown()
    assert after["available"] is True and after["models_checked_at"]
    assert after["models_work"] == [SUPER]
    assert set(after["models_not_working"]) == {DOWN, KIMI} and "DEGRADED" in after["models_not_working"][DOWN]
    assert after["models_not_known"] == {BUSY: "rate-limited (429)"}
    assert DOWN in after["default_model_refused"] and SUPER in after["default_model_refused"]
    assert KEY not in json.dumps(after)


def test_the_pick_takes_an_nvidia_model_only_when_the_record_says_it_works(tmp_path: Path) -> None:
    _listed(tmp_path, (DOWN, "Nemotron 3 Ultra"))  # a label the score table knows
    assert not [c for c in pick.candidates(tmp_path) if c.backend == "nvidia"]
    model_health.note(tmp_path, "nvidia", DOWN, "works", "a job completed")
    assert {c.model for c in pick.candidates(tmp_path) if c.backend == "nvidia"} == {DOWN}


def test_the_names_line_names_nvidias_working_models_once_some_are_known(tmp_path: Path) -> None:
    _listed(tmp_path, (DOWN, DOWN), (SUPER, SUPER), (QWEN, QWEN))
    before = model_names.names(tmp_path)
    model_health.note(tmp_path, "nvidia", QWEN, "works", "a job completed")
    model_health.note(tmp_path, "nvidia", SUPER, "works", "a job completed")
    after = model_names.names(tmp_path)
    nvidia = after.split("`nvidia` ", 1)[1]
    assert nvidia == f"{model_health.spoken(SUPER)}, {model_health.spoken(QWEN)}" and nvidia not in before
    assert [model_health.match(tmp_path, "nvidia", name) for name in nvidia.split(", ")] == [SUPER, QWEN]

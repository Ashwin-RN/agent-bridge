"""Stand-ins for the providers with a key (`backends/keyed.py`) and for the Codex CLI their jobs run on, shared by the
bridge's and abc's tests of NVIDIA and OpenRouter.

`Standin` is a local HTTP server on 127.0.0.1 playing a provider's `GET <prefix>/models` and `POST <prefix>/responses`
(OpenAI's shapes, as NVIDIA answered them); `OpenRouter` adds `GET /api/v1/key` and the price list, with answers
shaped as OpenRouter gave them on 2026-12-20, and the real provider value with only its address replaced. `CODEX` is
a stand-in for `codex exec` that logs the model, argv and key variables it was started with, and fails a model as
Codex 0.179 reported the providers' refusals. Nothing here reaches the network or starts a real CLI, and every key is
a made-up one.
"""

from __future__ import annotations

import json
import sys
import threading
import time
from collections.abc import Iterator
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from agent_bridge.backends import keyed
from agent_bridge.backends.codex import CodexRunner
from agent_bridge.backends.keyed import OPENROUTER, KeyedRunner
from agent_bridge.backends.nvidia import NvidiaRunner
from agent_bridge.config import Settings
from agent_bridge.jobs import JobManager

Answer = tuple[int, Any] | tuple[int, Any, dict[str, str]]
OK: Answer = (200, {"object": "response", "status": "completed", "output": [{"type": "message", "content": [
    {"type": "output_text", "text": "ok"}]}]})


class Standin:
    """The local endpoint. `asked` is every request, as (method, path, Authorization, model of a POST)."""

    def __init__(self, prefix: str = "/v1") -> None:
        self.prefix = prefix
        self.asked: list[tuple[str, str, str | None, str | None]] = []
        self.sent: list[dict[str, Any]] = []  # what each POST held
        self.listed: list[dict[str, Any]] = []  # the entries `GET <prefix>/models` gives
        self.redirect: str | None = None  # `GET <prefix>/models` answered by a redirect there
        self.answers: dict[str, Answer] = {}  # a POST's answer by its model; any other gets `OK`
        self.slow: dict[str, float] = {}  # seconds a POST for that model waits before its answer
        self.answered = threading.Event()  # set once any request has had its answer
        stand_in = self

        class Handler(BaseHTTPRequestHandler):
            def _send(self, answer: Answer) -> None:
                code, body, *more = answer
                raw = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(code)
                for name, value in {"Content-Type": "application/json", **(more[0] if more else {})}.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                stand_in.answered.set()

            def do_GET(self) -> None:  # noqa: N802 - http.server's name
                stand_in.asked.append(("GET", self.path, self.headers.get("Authorization"), None))
                self._send(stand_in.on_get(self.path))

            def do_POST(self) -> None:  # noqa: N802 - http.server's name
                stand_in.sent.append(body := json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                model = body.get("model")
                stand_in.asked.append(("POST", self.path, self.headers.get("Authorization"), model))
                time.sleep(stand_in.slow.get(model, 0.0))
                self._send(stand_in.answers.get(model, OK))

            def log_message(self, *args: Any) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}{prefix}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def list(self, *ids: str) -> None:
        """Lists these ids, in this order, as bare entries."""
        self.listed = [{"id": m, "object": "model"} for m in ids]

    def models(self) -> Any:
        return {"object": "list", "data": self.listed}

    def on_get(self, path: str) -> Answer:
        if path == f"{self.prefix}/models" and self.redirect is not None:
            return 302, b"", {"Location": self.redirect}
        return 200, self.models()

    def posts(self) -> list[str | None]:
        return [model for method, _, _, model in self.asked if method == "POST"]

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


# --- OpenRouter -----------------------------------------------------------------------------------------------------

FREE_KEY = "sk-or-v1-made-up-free-key-for-the-tests"
PAID_KEY = "sk-or-v1-made-up-paid-key-never-to-be-read"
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
# What OpenRouter answered on `/responses`.
DEGRADED = {"error": {"message": "Function id '00000000-0000-4000-8000-000000000000': DEGRADED function cannot be "
                                 "invoked", "code": 400, "metadata": {"provider_name": "Nvidia"}}}
RATE_LIMITED = {"error": {"message": f"{GEMMA} is temporarily rate-limited upstream. Please retry shortly.",
                          "code": 429}}


class OpenRouter(Standin):
    """`Standin` at OpenRouter's paths: the key's own answer, the price list, and the answers above."""

    def __init__(self) -> None:
        super().__init__("/api/v1")
        self.key_status = 200
        self.key_body: Any = {"data": dict(KEY_DATA)}
        self.prices = dict(PRICES)
        self.more: list[dict[str, Any]] = []  # entries listed after those of `prices`: an id listed twice
        self.answers = {ULTRA: (400, DEGRADED), GEMMA: (429, RATE_LIMITED)}
        self.provider = replace(OPENROUTER, base_url=self.base_url)

    def models(self) -> Any:
        return {"data": [*({"id": m, "pricing": p} for m, p in self.prices.items()), *self.more]}

    def on_get(self, path: str) -> Answer:
        if path == f"{self.prefix}/key":
            return self.key_status, self.key_body
        if path == f"{self.prefix}/models":
            return 200, self.models()
        return 404, {}


@pytest.fixture
def openrouter() -> Iterator[OpenRouter]:
    keyed._PRICES.clear()
    served = OpenRouter()
    yield served
    served.close()
    keyed._PRICES.clear()


# --- the Codex CLI a job runs on ------------------------------------------------------------------------------------

CODEX = r'''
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
    print(json.dumps({"type": "thread.started", "thread_id": "thread-refused"}), flush=True)
    print(json.dumps(refused[model]), flush=True)
    sys.exit(1)
print(json.dumps({"type": "thread.started", "thread_id": "thread-ok"}), flush=True)
print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": f"ran on {model}"}}), flush=True)
print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 2}}), flush=True)
'''
# How Codex 0.179 reported OpenRouter's refusals in a job.
OPENROUTER_DEGRADED_EVENT = {"type": "turn.failed", "error": {"message": f"unexpected status 400 Bad Request: "
                                                                         f"{json.dumps(DEGRADED)}"}}
RATE_LIMITED_EVENT = {"type": "turn.failed", "error": {
    "message": "exceeded retry limit, last status: 429 Too Many Requests"}}


def codex_script(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, refused: dict[str, Any] | None = None) -> Path:
    """Writes the stand-in, which fails each model of `refused` with its event and logs to `spawns.jsonl`."""
    script = tmp_path / "fake_codex.py"
    script.write_text(CODEX.strip() + "\n", encoding="utf-8")
    monkeypatch.setenv("FAKE_RUN_LOG_FILE", str(tmp_path / "spawns.jsonl"))
    monkeypatch.setenv("FAKE_REFUSED", json.dumps(refused or {}))
    return script


def spawned(tmp_path: Path) -> list[dict[str, Any]]:
    """Each start of the stand-in: its model, argv and the key variables it was given."""
    log = tmp_path / "spawns.jsonl"
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


def on_script(runner: type, script: Path, *args: Any) -> Any:
    """`runner(*args)`, started as the stand-in script in place of the CLI it would look for."""

    class OnScript(runner):  # type: ignore[misc, valid-type]
        def resolve_command(self, *_: Any) -> list[str]:
            return [sys.executable, str(script)]

    return OnScript(*args)


def manager(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, settings: Settings, provider: Any = None,
            refused: dict[str, Any] | None = None) -> JobManager:
    """A job manager whose Codex, NVIDIA and (given its provider) OpenRouter jobs start the stand-in."""
    script = codex_script(tmp_path, monkeypatch, refused)
    runners = {"openrouter": on_script(KeyedRunner, script, settings, provider)} if provider is not None else {}
    return JobManager(settings, runners=runners, nvidia_runner=on_script(NvidiaRunner, script, settings),
                      codex_runner=on_script(CodexRunner, script, settings))


def bridge_settings(tmp_path: Path, **overrides: Any) -> Settings:
    """The bridge's settings with every CLI at a path that does not exist and every home and folder under tmp_path."""
    base: dict[str, Any] = dict(
        default_neon_model="neon-high", default_codex_model="gpt-6.2-sol", default_codex_effort="high",
        default_timeout_seconds=60, max_concurrent_jobs=4, max_stored_jobs=50, models_cache_ttl_seconds=900.0,
        quota_cache_ttl_seconds=120.0, owner_stale_seconds=30.0, state_dir=tmp_path / "state",
        agy_bin=str(tmp_path / "missing-agy.exe"), codex_bin=str(tmp_path / "missing-codex.exe"),
        claude_bin=str(tmp_path / "missing-claude.exe"), default_cwd=tmp_path,
        nvidia_codex_home=tmp_path / "codex-nvidia", openrouter_codex_home=tmp_path / "codex-openrouter",
        nvidia_base_url="http://127.0.0.1:9/v1",  # nothing listens there: a test that needs an endpoint gives its own
    )
    base.update(overrides)
    return Settings(**base)


def tool_data(raw: Any) -> dict[str, Any]:
    """What an MCP tool call returned, as its data."""
    if hasattr(raw, "structured_content") and isinstance(raw.structured_content, dict):
        return raw.structured_content
    if isinstance(raw, tuple):
        return raw[1]
    return json.loads((raw.content if hasattr(raw, "content") else raw)[0].text)

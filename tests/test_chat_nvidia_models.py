"""abc's NVIDIA route: the models the endpoint offers the key, asked once the session is ready.

The endpoint is a local HTTP server on 127.0.0.1 playing NVIDIA's answer to `GET /v1/models` (OpenAI's shape, ids
as NVIDIA listed them in December 2026, a few kept); Codex is `tests/rpc_standin.py` playing `turns`, as in
`test_chat_nvidia.py`. No test reaches NVIDIA or starts the real CLI, and the key is the made-up one.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from test_chat_codex import _of
from test_chat_nvidia import KEY, MODEL, NvSession, _at, _settings, _steps

from agent_bridge.chat.contract import SessionReady, StateChanged, TurnEnded

THREAD = "00000000-0000-7000-8000-000000000002"
CHAT = ["moonshotai/kimi-k3.1-pro", "nvidia/nemotron-3.5-lightning-30b-a3b", "qwen/qwen4-35b-a3b",
        "z-ai/glm-5.3-flash"]
NOT_CHAT = ["nvidia/embed-qa-4", "nvidia/llama-3.2-nemoretriever-1b-vlm-embed-v1", "nvidia/nemotron-3.5-content-safety",
            "nvidia/llama-3.1-nemoguard-8b-topic-control", "nvidia/nvclip", "nvidia/ai-synthetic-video-detector",
            "snowflake/arctic-embed-l", "perplexity-ai/pplx-decider-v1.3"]


def _entry(model_id: str) -> dict[str, Any]:
    entry: dict[str, Any] = {"id": model_id, "object": "model", "created": 735790403,
                             "owned_by": model_id.split("/")[0]}
    if model_id.startswith(("moonshotai/", "qwen/")):
        entry.update(context_window=1048576, model_type="vlm", supports_tools=True)
    if model_id.startswith("perplexity-ai/"):
        entry["supported_endpoints"] = ["/v1/decisions", "/v1/systemone"]
    return entry


BODY = {"object": "list", "data": [_entry(m) for m in sorted([*CHAT, *NOT_CHAT, MODEL])]}


class Endpoint:
    """The local endpoint: what it was asked (path and Authorization), and the answer it gives."""

    def __init__(self) -> None:
        self.asked: list[tuple[str, str | None]] = []
        self.answered = threading.Event()
        self.redirect: str | None = None
        endpoint = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802 - http.server's name
                endpoint.asked.append((self.path, self.headers.get("Authorization")))
                if endpoint.redirect is not None and self.path == "/v1/models":
                    self.send_response(302)
                    self.send_header("Location", endpoint.redirect)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                else:
                    body = json.dumps(BODY).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                endpoint.answered.set()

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


def _then_switch(model: str) -> list[dict[str, Any]]:
    """`turns` up to its first turn, then a model switch Codex takes: the call, its reply `{}`."""
    steps = _steps("turns")
    head = steps[: _at(steps, "turn/start")]
    return [*head, {"dir": "out", "msg": {"method": "thread/settings/update", "id": 900,
                                          "params": {"threadId": THREAD, "model": model}}},
            {"dir": "in", "msg": {"id": 900, "result": {}}}]


async def test_the_endpoints_chat_models_follow_the_configured_one_and_a_listed_one_can_be_switched_to(
        tmp_path: Path, endpoint: Endpoint) -> None:
    s = NvSession(tmp_path, _then_switch(CHAT[0]), list_models=True,
                  settings=_settings(tmp_path, nvidia_base_url=endpoint.base_url))
    first = await s.ready()
    assert [m.id for m in first.capabilities.models] == [MODEL]
    # The recording's own repeats (its bridge server ready) come too; the endpoint's list is the one with more.
    got = await s.until(lambda e: isinstance(e, SessionReady) and len(e.capabilities.models) > 1)
    again = got[-1]
    assert isinstance(again, SessionReady) and again.session_id == first.session_id == THREAD
    assert not again.history_follows and not again.fresh_instead
    assert (again.model, again.effort, again.mode) == (first.model, first.effort, first.mode)
    models = again.capabilities.models
    assert models[0] == first.capabilities.models[0]  # the configured one, first and as it was
    assert [m.id for m in models[1:]] == CHAT  # the endpoint's order, the configured one not twice, no others
    for model in models[1:]:
        assert model.label == model.id and "untested" in model.description
        assert (model.efforts, model.default_effort) == (models[0].efforts, models[0].default_effort)
    assert "untested" not in models[0].description
    assert endpoint.asked == [("/v1/models", f"Bearer {KEY}")]
    await s.orch.set_model(CHAT[0])
    got = await s.until(lambda e: isinstance(e, StateChanged))
    assert got[-1] == StateChanged(model=CHAT[0])
    assert s.params("thread/settings/update") == [{"threadId": THREAD, "model": CHAT[0]}]
    assert s.records("mismatch") == []
    await s.close()
    assert KEY not in s.everything()


async def test_an_endpoint_that_does_not_answer_with_a_list_leaves_the_list_as_it_was_and_says_nothing(
        tmp_path: Path, endpoint: Endpoint) -> None:
    """A redirect: urllib would carry the key on to it, so it is not followed, and the call has failed."""
    endpoint.redirect = "/elsewhere/models"
    s = NvSession(tmp_path, "turns", list_models=True,
                  settings=_settings(tmp_path, nvidia_base_url=endpoint.base_url))
    first = await s.ready()
    assert endpoint.answered.wait(10)
    events = await s.turn("Reply with the single word: hello. Use no tools.")
    assert _of(events, TurnEnded)[-1].status == "completed"
    await s.close()
    assert endpoint.asked == [("/v1/models", f"Bearer {KEY}")]  # the redirect's place never asked
    assert {e.capabilities.models for e in _of(s.events, SessionReady)} == {first.capabilities.models}
    assert [m.id for m in first.capabilities.models] == [MODEL]
    assert KEY not in s.everything()

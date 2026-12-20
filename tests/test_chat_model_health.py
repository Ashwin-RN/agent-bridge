"""abc's side of the record of which NVIDIA models answer (`backends/model_health.py`): the check beside the daily
reading of the lists (`fresh.py`), the picker's order and words, a session that opens on a refused model, what turns
teach the record, names in `abc agent` and `/jobs`, abc's own choices, and `abc doctor`.

NVIDIA is a local HTTP server on 127.0.0.1 playing `GET /v1/models` and `POST /v1/responses`; Codex is
`tests/rpc_standin.py` playing a recording, as in `test_chat_nvidia.py`. No test reaches NVIDIA or starts a real CLI,
and the key is the made-up one.
"""

from __future__ import annotations

import asyncio
import copy
import dataclasses
import json
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from test_chat_codex import _of
from test_chat_nvidia import KEY, MODEL, NvSession, _at, _base_env, _ended, _settings, _steps
from test_chat_nvidia_models import BODY, CHAT
from test_session import READY, Starter, make  # noqa: F401 - the fixture

from agent_bridge import model_names, paid, pick
from agent_bridge.backends import model_health
from agent_bridge.chat import doctor, fresh, job_commands, models_seen
from agent_bridge.chat.agents.choose import ChooseError, choose
from agent_bridge.chat.cli import FALLBACK_LISTED, FALLBACK_RANKED, fallback_order
from agent_bridge.chat.contract import Capabilities, Notice, SessionEnded, SessionReady, TurnEnded
from agent_bridge.chat.nvidia import EFFORTS, LISTED_DESCRIPTION, endpoint_models
from agent_bridge.chat.scripted import ScriptedOrchestrator

KIMI, LIGHTNING, QWEN, GLM = CHAT
SUPER = "nvidia/nemotron-3.5-super-vl-120b-a12b"
OLD_SUPER = "nvidia/nemotron-3-super-120b-a12b"
KEY_ENV = "ABC_TEST_NVIDIA_KEY"  # a made-up variable holding the made-up key
DEGRADED = ('unexpected status 400 Bad Request: {"status":400,"title":"Bad Request","detail":"Function '
            '\'a1b2\': DEGRADED function cannot be invoked"}')


class Nvidia:
    """The local endpoint: the list, and each model's answer to the check (`answers`: works, down or 404)."""

    def __init__(self, answers: dict[str, str]) -> None:
        self.answers = answers
        self.asked: list[tuple[str, str, str | None]] = []  # (method, path or model, Authorization)
        served = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802 - http.server's name
                served.asked.append(("GET", self.path, self.headers.get("Authorization")))
                self._send(200, BODY)

            def do_POST(self) -> None:  # noqa: N802
                model = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["model"]
                served.asked.append(("POST", model, self.headers.get("Authorization")))
                answer = served.answers.get(model, "works")
                if answer == "down":
                    self._send(400, {"status": 400, "detail": "DEGRADED function cannot be invoked"})
                elif answer == "404":
                    self._send(404, {"error": "Not Found"})
                else:
                    self._send(200, {"id": "r", "output": [{"type": "message", "content": [
                        {"type": "output_text", "text": "ok"}]}]})

            def _send(self, code: int, body: Any) -> None:
                raw = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *args: Any) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def posts(self) -> list[str]:
        return [what for method, what, _ in self.asked if method == "POST"]


@pytest.fixture
def nvidia() -> Iterator[Nvidia]:
    served = Nvidia({KIMI: "down", QWEN: "404"})
    yield served
    served.server.shutdown()
    served.server.server_close()


@pytest.fixture(autouse=True)
def _no_checks_left(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fresh, "CHECKS", {})  # each test starts with no check run in this process


def note(state: Path, *pairs: str) -> None:
    """`note(state, MODEL, "down", LIGHTNING, "works")`: what jobs found, kept as the bridge's runner keeps it."""
    for model, found in zip(pairs[::2], pairs[1::2]):
        why = "a job completed" if found == model_health.WORKS else "refused as DEGRADED"
        model_health.note(state, "nvidia", model, found, why)


async def _until(test: Any, seconds: float = 10.0) -> None:
    end = time.monotonic() + seconds
    while not test():
        assert time.monotonic() < end, "not in time"
        await asyncio.sleep(0.02)


# --- the check beside the daily reading of the lists --------------------------------------------------------------


async def test_reading_nvidias_list_starts_the_check_off_the_loop_and_its_record_says_which_answer(
        tmp_path: Path, nvidia: Nvidia, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(KEY_ENV, KEY)
    settings = _settings(tmp_path, nvidia_base_url=nvidia.base_url, nvidia_key_env=KEY_ENV)
    listed = await fresh.read("nvidia", settings)
    assert listed is not None and [m.id for m in listed.models] == [MODEL, *CHAT]
    fresh.CHECKS["nvidia"].join(15)
    found = {m: fact["state"] for m, fact in model_health.states(settings.state_dir, "nvidia").items()}
    assert found == {MODEL: "works", KIMI: "down", LIGHTNING: "works", QWEN: "not_on_api", GLM: "works"}
    assert model_health.checked_at(settings.state_dir, "nvidia") is not None
    assert sorted(nvidia.posts()) == sorted([MODEL, *CHAT])  # the chat models only: none of the list's others
    assert {auth for _, _, auth in nvidia.asked} == {f"Bearer {KEY}"}


async def test_nvidia_set_to_an_address_that_bills_by_use_starts_no_session_and_reads_no_list(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(KEY_ENV, KEY)
    settings = _settings(tmp_path, nvidia_base_url="https://openrouter.ai/api/v1", nvidia_key_env=KEY_ENV)
    refusal = paid.refusal("nvidia", settings)
    assert refusal is not None  # what the bridge's jobs on these settings are refused with
    s = NvSession(tmp_path, "turns", settings=settings, base_env={**_base_env(tmp_path), KEY_ENV: KEY})
    await s.start()
    assert await _ended(s) == SessionEnded("failed_to_start", None, refusal)
    assert not s.log.exists() and not (tmp_path / "codex-nvidia").exists()  # no Codex, no home
    await s.orch.close()

    asked: list[Any] = []
    monkeypatch.setattr(model_health, "fetch_models", lambda *args, **kwargs: asked.append(args) or [])
    monkeypatch.setattr(model_health, "check", lambda *args, **kwargs: asked.append(args))
    assert await fresh.read("nvidia", settings) is None
    assert asked == []  # the key went nowhere


async def test_a_list_read_again_within_a_day_asks_no_model_and_one_read_a_day_later_does(
        tmp_path: Path, nvidia: Nvidia, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(KEY_ENV, KEY)
    settings = _settings(tmp_path, nvidia_base_url=nvidia.base_url, nvidia_key_env=KEY_ENV)
    await fresh.read("nvidia", settings)
    fresh.CHECKS["nvidia"].join(15)
    asked = len(nvidia.posts())
    assert await fresh.read("nvidia", settings) is not None
    await asyncio.sleep(0.3)
    assert len(nvidia.posts()) == asked and not fresh.CHECKS["nvidia"].is_alive()
    path = model_health.record_path(settings.state_dir)
    record = json.loads(path.read_text(encoding="utf-8"))
    record["nvidia"]["checked_at"] -= fresh.CHECK_EVERY + 60  # as if checked yesterday
    path.write_text(json.dumps(record), encoding="utf-8")
    await fresh.read("nvidia", settings)
    fresh.CHECKS["nvidia"].join(15)
    assert len(nvidia.posts()) == 2 * asked


# --- the picker ---------------------------------------------------------------------------------------------------


async def test_the_routes_own_list_puts_working_models_first_and_marks_each_refused_one_with_why(
        tmp_path: Path, nvidia: Nvidia) -> None:
    state = tmp_path / "state"
    note(state, LIGHTNING, "works", KIMI, "down")
    model_health.note(state, "nvidia", QWEN, model_health.NOT_ON_API, "404 on /responses")
    s = NvSession(tmp_path, "turns", list_models=True, settings=_settings(tmp_path, nvidia_base_url=nvidia.base_url))
    await s.ready()
    got = await s.until(lambda e: isinstance(e, SessionReady) and len(e.capabilities.models) > 1)
    models = {m.id: m for m in got[-1].capabilities.models}
    assert list(models) == [LIGHTNING, MODEL, GLM, KIMI, QWEN]
    assert models[LIGHTNING].description.startswith("Known to work (a job completed, ")
    assert models[KIMI].description.startswith("Down at NVIDIA (DEGRADED), found ")
    assert models[QWEN].description.startswith("Not on the API jobs use (NVIDIA answered 404 on /responses), found ")
    assert models[GLM].description == LISTED_DESCRIPTION  # nothing known of it: as before any check
    assert got[-1].model == MODEL  # the session stays on its model
    await s.close()


def _starter(tmp_path: Path, **made: Any) -> Starter:
    starter = Starter(tmp_path, **made)
    starter.names = ("claude", "codex", "nvidia")
    return starter


async def test_the_picker_column_of_nvidia_kept_before_a_check_reads_as_the_record_does_now(
        make, tmp_path: Path) -> None:  # noqa: F811
    state = tmp_path / "state"
    models_seen.refreshed(state, "nvidia", endpoint_models(MODEL, CHAT, "high"))  # kept before any check
    one, _ = await make(_starter(tmp_path, claude=[ScriptedOrchestrator(READY)]))
    column = next(c for c in await one.agents() if c.agent == "nvidia")
    assert [m.id for m in column.models] == [MODEL, *CHAT]  # nothing known: as kept
    note(state, KIMI, "down", QWEN, "works")
    column = next(c for c in await one.agents() if c.agent == "nvidia")
    assert [m.id for m in column.models] == [QWEN, MODEL, LIGHTNING, GLM, KIMI]
    assert "Down at NVIDIA" in column.models[-1].description and "untested" not in column.models[-1].description
    await one.close()


async def test_the_picker_column_of_the_nvidia_session_follows_a_check_made_after_it_opened(
        make, tmp_path: Path) -> None:  # noqa: F811
    state = tmp_path / "state"
    caps = Capabilities(models=endpoint_models(MODEL, CHAT, "high"), efforts=EFFORTS, switch_model=True)
    ready = dataclasses.replace(READY, model=MODEL, capabilities=caps, orchestrator="nvidia")
    one, _ = await make(_starter(tmp_path, nvidia=[ScriptedOrchestrator(ready)]), agent="nvidia")
    for _ in range(200):
        if one.agent is not None and one.agent.ready is not None:
            break
        await asyncio.sleep(0.01)
    note(state, KIMI, "down", LIGHTNING, "works")
    column = next(c for c in await one.agents() if c.agent == "nvidia")
    assert column.here and [m.id for m in column.models] == [LIGHTNING, MODEL, QWEN, GLM, KIMI]
    assert column.models[-1].description.startswith("Down at NVIDIA")
    await one.close()


# --- a session on a refused model, and what turns teach -----------------------------------------------------------


async def test_a_session_opening_on_a_refused_model_says_so_in_one_line_and_names_one_that_works(
        tmp_path: Path) -> None:
    state = tmp_path / "state"
    note(state, MODEL, "down", LIGHTNING, "works")
    s = NvSession(tmp_path, "turns")
    first = await s.ready()
    got = await s.until(lambda e: isinstance(e, Notice))
    lines = [e.text for e in _of(got, Notice)]
    assert len(lines) == 1 and lines[0].startswith(f"{MODEL} is down at NVIDIA (DEGRADED) as of ")
    assert f"{LIGHTNING} is known to work: pick it with /model." in lines[0]
    assert first.model == MODEL and s.params("thread/start")[0]["model"] == MODEL  # not switched
    events = await s.turn("Reply with the single word: hello. Use no tools.")
    assert _of(events, TurnEnded)[-1].status == "completed" and not _of(events, Notice)
    await s.close()


async def test_a_completed_turn_keeps_its_model_as_working(tmp_path: Path) -> None:
    state = tmp_path / "state"
    s = NvSession(tmp_path, "turns")
    await s.ready()
    assert model_health.states(state, "nvidia") == {}
    events = await s.turn("Reply with the single word: hello. Use no tools.")
    assert _of(events, TurnEnded)[-1].status == "completed"
    await _until(lambda: MODEL in model_health.states(state, "nvidia"))
    fact = model_health.states(state, "nvidia")[MODEL]
    assert (fact["state"], fact["why"]) == ("works", "a turn in abc completed")
    await s.close()


def _refused_turn() -> list[dict[str, Any]]:
    """`turns` up to the end of its first turn, which NVIDIA refused as DEGRADED."""
    steps = copy.deepcopy(_steps("turns"))
    end = _at(steps, "turn/completed")
    turn = steps[end]["msg"]["params"]["turn"]
    turn.update(status="failed", items=[], error={"message": DEGRADED})
    return steps[: end + 1]


async def test_a_turn_nvidia_refuses_keeps_its_model_as_down_and_says_so_with_one_that_works(
        tmp_path: Path) -> None:
    state = tmp_path / "state"
    note(state, GLM, "works")
    s = NvSession(tmp_path, _refused_turn())
    await s.ready()
    events = await s.turn("Reply with the single word: hello. Use no tools.")
    assert _of(events, TurnEnded)[-1].status == "failed"
    got = await s.until(lambda e: isinstance(e, Notice))
    lines = [e.text for e in _of(got, Notice)]
    assert len(lines) == 1 and lines[0].startswith(f"{MODEL} is down at NVIDIA (DEGRADED) as of ")
    assert f"{GLM} is known to work" in lines[0]
    assert model_health.states(state, "nvidia")[MODEL]["state"] == "down"
    await s.close()


# --- names in `abc agent` and `/jobs` -----------------------------------------------------------------------------


def _listed(state: Path, *ids: str) -> None:
    """NVIDIA's list as abc keeps it (labels are the ids), with a Codex list beside it."""
    path = model_names.models_path(state)
    path.parent.mkdir(parents=True, exist_ok=True)
    nvidia = [{"id": m, "label": m, "efforts": list(EFFORTS)} for m in ids]
    path.write_text(json.dumps({"nvidia": {"models": nvidia}, "codex": {"models": [
        {"id": "gpt-6.3-astra", "label": "GPT-6.3-Astra", "efforts": ["high"]}]}}), encoding="utf-8")


ROUTES = ("codex", "nvidia")


def _chose(tmp_path: Path, model: str) -> tuple[str, str | None]:
    chosen = choose("build", "normal", model=model, state_dir=tmp_path / "state", settings=_settings(tmp_path),
                    routes=ROUTES)
    return chosen.route, chosen.model


def test_abc_agent_finds_nvidia_models_by_the_names_people_say_a_working_one_first(tmp_path: Path) -> None:
    state = tmp_path / "state"
    _listed(state, MODEL, OLD_SUPER, SUPER, *CHAT)
    note(state, OLD_SUPER, "works")
    assert _chose(tmp_path, "super") == ("nvidia", OLD_SUPER)  # the one known to work, before a bigger newer one
    note(state, SUPER, "works")
    for said in ("super", "nemotron super", "Nemotron 3.5 Super", "nvidia:super"):
        assert _chose(tmp_path, said) == ("nvidia", SUPER), said
    assert _chose(tmp_path, "qwen") == ("nvidia", QWEN) == _chose(tmp_path, "nvidia:qwen")
    assert _chose(tmp_path, "lightning high") == ("nvidia", LIGHTNING)
    assert _chose(tmp_path, "astra") == ("codex", "gpt-6.3-astra")  # the plans' own names as before


def test_abc_agent_refuses_a_model_nvidia_refused_with_why_and_what_works(tmp_path: Path) -> None:
    state = tmp_path / "state"
    _listed(state, MODEL, *CHAT)
    assert _chose(tmp_path, "kimi") == ("nvidia", KIMI)  # nothing known: taken, and the job finds out
    note(state, KIMI, "down", LIGHTNING, "works")
    for said in ("kimi", f"nvidia:{KIMI}"):
        with pytest.raises(ChooseError) as refused:
            _chose(tmp_path, said)
        assert str(refused.value).startswith(f"abc agent: {KIMI} is down at NVIDIA (DEGRADED).")
        assert f"Models known to work: {LIGHTNING}." in str(refused.value)


class _Saved:
    def __init__(self) -> None:
        self.saved: list[tuple[tuple[str, ...], Any]] = []

    def save(self, key: tuple[str, ...], value: Any) -> None:
        self.saved.append((key, value))


def test_jobs_gives_a_kind_an_nvidia_model_by_name_and_keeps_nothing_for_one_nvidia_refused(tmp_path: Path) -> None:
    state = tmp_path / "state"
    _listed(state, MODEL, SUPER, *CHAT)
    note(state, KIMI, "down", SUPER, "works")
    refresher, settings = fresh.Refresher(state, None, ROUTES), _Saved()
    job_commands.jobs(refresher, settings, "edit super high")
    assert settings.saved == [(("jobs", "edit"), f"nvidia {SUPER} high")]
    said = job_commands.jobs(refresher, settings, "edit kimi")
    assert said.startswith(f"{KIMI} is down at NVIDIA (DEGRADED).") and said.endswith(job_commands.JOBS_KEPT)
    assert len(settings.saved) == 1


def test_a_name_a_kept_label_holds_finds_a_working_model_before_a_newer_one_that_is_down(tmp_path: Path) -> None:
    state = tmp_path / "state"
    newer, older = "nvidia/nemotron-4-super-120b", "nvidia/nemotron-3.5-super-120b"
    path = model_names.models_path(state)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"nvidia": {"models": [{"id": newer, "label": "Nemotron 4 Super"},
                                                      {"id": older, "label": "Nemotron 3.5 Super"}]}}), encoding="utf-8")
    note(state, newer, "down", older, "works")
    found = pick.find(state, "nemotron super high")
    assert found is not None and (found[0], found[1], found[3]) == ("nvidia", older, "high")


# --- abc's own choices --------------------------------------------------------------------------------------------


def test_abcs_own_choices_take_an_nvidia_model_only_when_the_record_says_it_works(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The shipped scores know "Nemotron 3 Ultra": listed under that name, the picker would rank it."""
    state = tmp_path / "state"
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(state))
    path = model_names.models_path(state)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"nvidia": {"models": [{"id": MODEL, "label": "Nemotron 3 Ultra"}]}}), encoding="utf-8")

    def chosen() -> tuple[str | None, str, str]:
        try:
            agent = choose("look-up", "normal", model=None, state_dir=state, settings=_settings(tmp_path),
                           routes=("nvidia",)).model
        except ChooseError:
            agent = None
        jobs = job_commands.jobs(fresh.Refresher(state, None, ("nvidia",)), None, "")
        start = dict(fallback_order(["claude", "codex", "agy"]))["nvidia"]
        return agent, jobs, start

    assert chosen() == (None, job_commands.JOBS_NONE, FALLBACK_LISTED)  # nothing known of it
    note(state, MODEL, "down")
    assert chosen() == (None, job_commands.JOBS_NONE, FALLBACK_LISTED)
    note(state, MODEL, "works")
    agent, jobs, start = chosen()
    assert agent == MODEL and jobs != job_commands.JOBS_NONE and start == FALLBACK_RANKED


# --- abc doctor ---------------------------------------------------------------------------------------------------


def _doctor_rows(tmp_path: Path, nvidia_base_url: str = "https://integrate.api.nvidia.com/v1") -> dict[str, Any]:
    settings = _settings(tmp_path, nvidia_base_url=nvidia_base_url)
    return {c.name: c for c in doctor.check_nvidia({"NVIDIA_API_KEY": KEY}, lambda: settings, True)}


def test_doctor_with_nothing_known_of_nvidias_models_says_they_are_not_checked_yet_and_how(tmp_path: Path) -> None:
    rows = _doctor_rows(tmp_path)
    assert rows["NVIDIA: endpoint"].status == "ok"
    row = rows["NVIDIA: models"]
    assert (row.status, row.detail, row.fix) == ("warn", "not checked yet: which models answer is not known",
                                                 doctor.CHECK_HOW)


def test_doctor_says_which_nvidia_models_work_and_warns_beside_a_default_nvidia_refused(
        tmp_path: Path, nvidia: Nvidia) -> None:
    state = tmp_path / "state"
    nvidia.answers[MODEL] = "down"
    model_health.check("nvidia", nvidia.base_url, KEY, state)  # what a check finds, kept as it keeps it
    rows = _doctor_rows(tmp_path)
    endpoint, models = rows["NVIDIA: endpoint"], rows["NVIDIA: models"]
    assert endpoint.status == "warn" and f"model {MODEL}, which is down at NVIDIA (DEGRADED) as of " in endpoint.detail
    assert endpoint.fix == f"set AGENT_BRIDGE_NVIDIA_MODEL to a model known to work: {', '.join(model_health.working(state, 'nvidia'))}"
    assert LIGHTNING in endpoint.fix and KIMI not in endpoint.fix
    assert models.status == "ok" and models.detail.startswith("work: ")
    assert "; do not work: " in models.detail and f"{MODEL} (refused as DEGRADED, " in models.detail
    assert f"{QWEN} (404 on /responses, " in models.detail and "; last checked " in models.detail
    assert KEY not in endpoint.detail + endpoint.fix + models.detail

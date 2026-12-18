"""The faults a review of the phase F set found, each through the process it is in: the bridge's clean-up and its
server, abc's own jobs, the Codex route, Claude Code's fresh start, and the state files two windows share."""

from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_abc_agent_manager import Routes, make_manager, ready, request, settle, turn
from test_bridge_review_fixes import _job_files, _row
from test_chat_codex import RIVERS, Session, _at, _interrupted_end, _method, _steps
from test_session import until_true
from test_session_fresh_start import (  # noqa: F401 - `state` and `project` are fixtures
    ASK, S1, Recorded, claude_ready, cold, idle, opened, project, said, seed_record, sends, state)
from test_surface import _settings

from agent_bridge.chat import claude as claude_route
from agent_bridge.chat import handover, history, models_seen, settings as chat_settings
from agent_bridge.chat.agents import routes
from agent_bridge.chat.contract import (Activity, ImageAttachment, ModelChoice, SteerReturned, TaskActivity,
                                        TurnEnded, TurnStarted)
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.model_names import models_path
from agent_bridge.server import forget_finished
from agent_bridge.storage import JOB_FILES_MAX_AGE_SECONDS, REPLIES, BridgeStore

MONTH = JOB_FILES_MAX_AGE_SECONDS + 3600


def test_the_age_limit_deletes_only_files_named_as_a_job_s(tmp_path: Path) -> None:
    state = tmp_path / "state"
    store = BridgeStore(state)
    gone = _job_files(state, "codex-0123abcd", age=MONTH)
    kept = _job_files(state, "notes", age=MONTH) + _job_files(state, "my-plan-for-next-year", age=MONTH)
    store.finalize_job(_row(store, "codex-89abcdef"))
    assert [p.exists() for p in gone] == [False] * len(gone)
    assert [p.exists() for p in kept] == [True] * len(kept)


def test_the_age_limit_leaves_a_folder_that_is_a_link_alone(tmp_path: Path) -> None:
    state, elsewhere = tmp_path / "state", tmp_path / "elsewhere"
    store = BridgeStore(state)
    elsewhere.mkdir()
    old = elsewhere / "codex-0123abcd.md"
    old.write_text("someone else's", encoding="utf-8")
    os.utime(old, (time.time() - MONTH,) * 2)
    link = state / REPLIES
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(elsewhere), str(link))
    else:
        link.symlink_to(elsewhere, target_is_directory=True)
    store.finalize_job(_row(store, "codex-89abcdef"))
    assert old.exists()


def test_a_running_job_s_wish_for_a_saved_reply_outlives_the_cap() -> None:
    wanted = dict.fromkeys(["running", "done-1", "gone", "done-2", "new"])
    records = {"running": SimpleNamespace(is_terminal=False), "done-1": SimpleNamespace(is_terminal=True),
               "done-2": SimpleNamespace(is_terminal=True), "new": SimpleNamespace(is_terminal=False)}
    forget_finished(wanted, 3, records.get)
    assert list(wanted) == ["running", "done-2", "new"]


async def test_a_message_whose_turn_was_stopped_while_its_image_was_written_comes_back_stopped(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    steps = _steps("stream")
    first_delta = _at(steps, _method("item/agentMessage/delta"))
    tail = [{"dir": "out", "msg": {"id": 50, "method": "turn/interrupt", "params": {}}},
            {"dir": "in", "msg": {"id": 50, "result": {}}},
            _interrupted_end(steps)]
    s = Session(tmp_path, steps[: first_delta + 1] + tail)
    await s.ready()
    await s.orch.send(RIVERS)
    await s.until(lambda e: isinstance(e, Activity) and e.event.kind == "message_delta")
    writing, written, real = threading.Event(), threading.Event(), s.orch._image_path

    def slow(attachment: ImageAttachment) -> str:
        writing.set()
        written.wait(5)
        return real(attachment)

    monkeypatch.setattr(s.orch, "_image_path", slow)
    steering = asyncio.create_task(s.orch.steer("m1", "and this picture", [ImageAttachment(data=b"\x89PNG pasted")]))
    await until_true(writing.is_set)
    await s.orch.interrupt()
    await s.until(lambda e: isinstance(e, TurnEnded))
    written.set()
    await steering
    events = await s.until(lambda e: isinstance(e, SteerReturned))
    assert events[-1].message_id == "m1" and events[-1].reason == "stopped"  # given back, not sent as a new turn
    await s.close()


class SlowToStop(ScriptedOrchestrator):
    """A `/clear` that never ends, on an agent whose stopped turn ends only at its own bound, as Claude Code's does
    when it does not confirm the stop."""

    stop_bound = 0.4

    async def _play(self, turn):
        await super()._play(turn)
        if self._turn_id is not None:
            await asyncio.Event().wait()

    async def interrupt(self) -> None:
        self.calls.append(type(self.calls[0])("interrupt"))
        asyncio.get_running_loop().call_later(self.stop_bound, lambda: asyncio.ensure_future(self._stop_turn()))


async def test_a_message_waits_for_a_stopped_clear_until_the_agent_s_own_bound(
        state, project, tmp_path, monkeypatch):  # noqa: F811
    seed_record(state, project)
    cold(state)
    for name in ("CLEAR_WAIT_SECONDS", "CLEAR_LATE_SECONDS", "CLEAR_STOP_SECONDS"):
        monkeypatch.setattr(handover, name, 0.05)
    agent = SlowToStop(claude_ready(S1, project), [[TurnStarted("c")], said("done", "t1")])
    one, window = await opened(tmp_path, Recorded(state, project, agent))
    await asyncio.wait_for(one.submit(ASK), 5)
    await idle(one, agent, 2)
    assert sends(agent) == [handover.CLEAR, ASK] and not agent.turns  # the message's turn ran: it was not refused
    await one.close()


def test_a_claude_code_job_of_abc_s_keeps_the_plan_s_sign_in_token(tmp_path: Path) -> None:
    outer = {"CLAUDE_CODE_OAUTH_TOKEN": "plan-sign-in", "ANTHROPIC_API_KEY": "sk-1", "CLAUDE_CODE_SESSION_ID": "s"}
    extra = routes.job_env(None, "a1", route="claude", settings=_settings(tmp_path), environ=outer)
    child = claude_route.host_env(outer, extra)
    assert child["CLAUDE_CODE_OAUTH_TOKEN"] == "plan-sign-in"
    assert "ANTHROPIC_API_KEY" not in child and "CLAUDE_CODE_SESSION_ID" not in child
    other = routes.job_env(None, "a1", route="codex", settings=_settings(tmp_path), environ=outer)
    assert other["CLAUDE_CODE_OAUTH_TOKEN"] is None  # only Claude Code's own job is given it


async def test_what_a_job_s_session_says_of_itself_is_a_step_of_the_job(tmp_path: Path) -> None:
    said_once = "this session has its own sub-agents"
    events: list = []
    route = ScriptedOrchestrator(ready("dontAsk"), [turn("t1", "ok")], notices=(said_once,))
    manager = make_manager(tmp_path, Routes(claude=[route]), events)
    await manager.open()
    job = await manager.start(request(tmp_path))
    await settle(manager, job.id)
    steps = [e.event for e in events if isinstance(e, TaskActivity) and getattr(e.event, "kind", None) == "notice"]
    assert [step.text for step in steps] == [said_once]
    await manager.close()


def test_a_message_another_window_adds_while_the_history_is_cut_is_kept(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "history.jsonl"
    path.write_text("".join(json.dumps({"text": f"m{n}"}) + "\n" for n in range(2 * history.KEEP + 5)),
                    encoding="utf-8")
    real = history.locked

    def locked(target: Path):
        with open(target, "a", encoding="utf-8") as fh:  # another window's, after this one read the file
            fh.write(json.dumps({"text": "from the other window"}) + "\n")
        return real(target)

    monkeypatch.setattr(history, "locked", locked)
    assert history.History(path).entries[-1] == "from the other window"
    assert json.loads(path.read_text(encoding="utf-8").splitlines()[-1]) == {"text": "from the other window"}


def test_a_window_writes_neither_state_file_while_another_holds_its_lock(tmp_path: Path) -> None:
    hist = tmp_path / "history.jsonl"
    models = models_path(tmp_path)
    choice = [ModelChoice(id="opus", label="Opus")]

    workers = [threading.Thread(target=lambda: history.History(hist).add("typed meanwhile")),
               threading.Thread(target=lambda: models_seen.remember(tmp_path, "claude", choice, ["high"], "opus",
                                                                    "high"))]
    with chat_settings.locked(hist), chat_settings.locked(models):
        for worker in workers:
            worker.start()
        time.sleep(0.3)
        assert not hist.exists() and not models.exists()  # each waits for its file's lock
    for worker in workers:
        worker.join(10)
    assert "typed meanwhile" in hist.read_text(encoding="utf-8")
    assert json.loads(models.read_text(encoding="utf-8"))["claude"]["model"] == "opus"

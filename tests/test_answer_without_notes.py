"""What a job on the Codex CLI returns: its answer, without the notes Codex writes while it works."""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from agent_bridge.backends.codex import run_codex_turn
from agent_bridge.models import JobRecord, RunRequest
from test_pick import ask, world  # noqa: F401 - `world` is a fixture
from test_surface import _settings

NOTES = ["I'll trace the code first. " + "It takes a while. " * 30, "The tests come next."]
ANSWER = "The fault is in parse().\n\nIt drops the last line."
CODEX = """
import json, sys, time
sys.stdin.read()
print(json.dumps({"type": "thread.started", "thread_id": "t-1"}), flush=True)
for text, phase in json.loads(sys.argv[1]):
    item = {"type": "agent_message", "text": text, **({"phase": phase} if phase else {})}
    print(json.dumps({"type": "item.completed", "item": item}), flush=True)
end = sys.argv[2]
if end == "hangs":
    time.sleep(60)
print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 5, "output_tokens": 2}} if end == "done" else
                 {"type": "turn.failed", "error": {"message": "it broke"}}), flush=True)
"""


@pytest.fixture
async def codex(world: Any, monkeypatch: pytest.MonkeyPatch) -> Any:  # noqa: F811
    """Runs a job on a stand-in for Codex that writes `messages` and ends as told; gives the job as it is kept."""
    manager, folder = world
    script = folder / "codex.py"
    script.write_text(CODEX, encoding="utf-8")

    async def job(messages: list[tuple[str, str | None]], end: str = "done", **given: Any) -> JobRecord:
        command = [sys.executable, str(script), json.dumps(messages), end]
        monkeypatch.setattr("agent_bridge.backends.codex.build_codex_args", lambda *_, **__: (command, True))
        record = await manager.run(ask(manager, folder, backend="codex", **given), wait_seconds=30)
        kept = manager.store.get_job(record.job_id)
        assert kept is not None and kept.is_terminal
        return kept

    job.db = manager.store.db_path  # type: ignore[attr-defined]
    yield job
    await manager.shutdown()


async def test_the_reply_and_its_preview_begin_with_the_answer(codex: Any) -> None:
    kept = await codex([(NOTES[0], "commentary"), (NOTES[1], "commentary"), (ANSWER, "final_answer")])
    reply = kept.to_detail()
    assert (reply["status"], reply["response"]) == ("completed", ANSWER)
    preview = kept.to_detail(response_file="x.md")
    assert (preview["response_head"], preview["response_total_chars"]) == (ANSWER, len(ANSWER))
    assert "trace the code" not in json.dumps(reply)
    told = kept.to_detail(verbose=True)  # and what was written on the way is there for who asks
    assert all(note.strip() in told["provider_metrics"]["notes"] for note in NOTES)
    assert told["provider_metrics"]["input_tokens"] == 5
    with sqlite3.connect(codex.db) as db:  # the ledger outlives the job, so it holds figures and no text
        (ledger,) = db.execute("SELECT provider_metrics_json FROM usage_events").fetchone()
    assert "trace the code" not in ledger and json.loads(ledger)["input_tokens"] == 5


async def test_a_job_with_no_answer_returns_what_there_is(codex: Any) -> None:
    notes = [(note, "commentary") for note in NOTES]
    failed = await codex(notes, "fails")
    assert failed.status == "failed" and all(note.strip() in failed.response for note in NOTES)
    late = await codex(notes, "hangs", timeout_seconds=10)
    assert late.status == "timed_out" and all(note.strip() in late.response for note in NOTES)
    ended = await codex(notes)  # it finished, and called nothing its answer
    assert ended.status == "completed" and all(note.strip() in ended.response for note in NOTES)


async def test_an_answer_given_before_the_job_broke_is_the_reply(codex: Any) -> None:
    kept = await codex([(NOTES[0], "commentary"), (ANSWER, "final_answer")], "fails")
    assert (kept.status, kept.response) == ("failed", ANSWER)


async def test_messages_with_no_label_are_all_kept(codex: Any) -> None:
    kept = await codex([("One.", None), ("Two.", None)])
    assert kept.response == "One.\n\nTwo." and "notes" not in (kept.provider_metrics or {})
    mixed = await codex([("A note.", "commentary"), ("No label.", None), (ANSWER, "final_answer")])
    assert mixed.response == f"No label.\n\n{ANSWER}"  # only what is called commentary is left out


async def test_a_key_in_the_notes_is_struck_out(tmp_path: Path) -> None:
    key = "nvapi-made-up-key-1234567890"
    script = tmp_path / "codex.py"
    script.write_text(CODEX, encoding="utf-8")
    said = json.dumps([(f"The key is {key}.", "commentary"), ("Done.", "final_answer")])
    end = await run_codex_turn(
        RunRequest(backend="nvidia", prompt="x", cwd=str(tmp_path)), settings=_settings(tmp_path), backend="nvidia",
        cli_label="Codex", build_args=lambda *_: ([sys.executable, str(script), said, "done"], True),
        build_env=lambda _: dict(os.environ), effective_model=None, effective_effort=None, reported_model="m",
        reported_effort=None, model_notice=None, deadline=time.monotonic() + 30, on_session=None, on_activity=None,
        on_model=None, redact_values=[key])
    assert (end.response, end.notes) == ("Done.", "The key is [REDACTED].")

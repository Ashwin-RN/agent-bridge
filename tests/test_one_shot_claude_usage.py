"""The Claude plan's limits read from Claude Code itself, with no message: a stand-in speaks its protocol."""

from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path
from typing import Any

from agent_bridge.backends import claude as claude_backend
from agent_bridge.backends.claude import ClaudeAdapter, read_claude_plan
from agent_bridge.quota import build_quota_view

LATER = "2099-01-01T00:00:00+00:00"
LIMITS = [{"kind": "weekly_all", "percent": 54, "resets_at": LATER, "scope": None},
          {"kind": "weekly_scoped", "percent": 62, "resets_at": LATER, "scope": {"model": {"display_name": "Fable"}}}]
STAND_IN = """
import json, sys, time
log = open(sys.argv[1], "a")
for line in sys.stdin:
    request = json.loads(line)
    log.write(json.dumps(request) + "\\n"); log.flush()
    kind = request["request"]["subtype"]
    body = {"models": [{"value": "opus", "displayName": "Opus 5.5"}]} if kind == "initialize" else \\
        {"rate_limits_available": True, "rate_limits": {"limits": %s}}
    print(json.dumps({"type": "control_response", "response": {"subtype": "success", "request_id": request["request_id"],
                                                               "response": body}}), flush=True)
time.sleep(60)
"""


def stand_in(tmp_path: Path, limits: list[dict[str, Any]]) -> tuple[list[str], Path]:
    script, log = tmp_path / "claude.py", tmp_path / "log.jsonl"
    script.write_text(STAND_IN % repr(limits), encoding="utf-8")
    return [sys.executable, str(script), str(log)], log


class Store:
    def __init__(self) -> None:
        self.kept: dict[str, Any] | None = None

    def get_cached_quota(self, backend: str, ttl: float) -> dict[str, Any] | None:
        return dict(self.kept) if self.kept is not None else None

    def set_cached_quota(self, backend: str, payload: dict[str, Any]) -> None:
        self.kept = payload


class Runner:
    def __init__(self, cmd: list[str] | None) -> None:
        self.cmd = cmd

    def resolve_command(self) -> list[str]:
        if self.cmd is None:
            raise FileNotFoundError("no claude here")
        return self.cmd


async def call(fn: Any, *args: Any) -> Any:
    return fn(*args)


def test_the_plan_is_read_with_no_message_and_a_model_week_stays_apart(tmp_path: Path) -> None:
    cmd, log = stand_in(tmp_path, LIMITS)
    store = Store()
    reading = asyncio.run(ClaudeAdapter().read_quota(Runner(cmd), store=store, db_call=call, ttl_seconds=60))
    pool = next(p for p in build_quota_view({"claude": reading})["pools"] if p["pool"] == "claude")
    assert pool["weekly"]["left_percent"] == 46
    assert [(w["label"], w["left_percent"]) for w in pool["one_model_weeks"]] == [("Week, Fable", 38)]
    asked = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert {a["type"] for a in asked} == {"control_request"}  # no message, so nothing of the plan is used
    # read again at once: the reading kept answers, and Claude Code is not started
    asyncio.run(ClaudeAdapter().read_quota(Runner(cmd), store=store, db_call=call, ttl_seconds=60))
    assert len(log.read_text(encoding="utf-8").splitlines()) == len(asked)


def test_with_no_claude_code_the_last_jobs_reading_stands(tmp_path: Path) -> None:
    store = Store()
    nothing = asyncio.run(ClaudeAdapter().read_quota(Runner(None), store=store, db_call=call, ttl_seconds=60))
    assert nothing is not None and nothing["status"] == "unknown"
    store.kept = {"backend": "claude", "pool": "claude", "status": "ok", "source": "last_claude_job",
                  "windows": [{"id": "seven_day", "window": "weekly", "used_percent": 10.0, "remaining_percent": 90.0,
                               "reset_time": LATER}]}
    kept = asyncio.run(ClaudeAdapter().read_quota(Runner(None), store=store, db_call=call, ttl_seconds=60))
    assert kept is not None and kept["windows"][0]["remaining_percent"] == 90.0


def test_a_claude_code_that_never_answers_is_stopped_at_its_bound(tmp_path: Path) -> None:
    script = tmp_path / "silent.py"
    script.write_text("import time; time.sleep(60)", encoding="utf-8")
    began = time.monotonic()
    assert asyncio.run(read_claude_plan([sys.executable, str(script)], timeout_seconds=1.0)) == {}
    assert time.monotonic() - began < 20
    assert claude_backend.claude_quota_from_usage({}) is None

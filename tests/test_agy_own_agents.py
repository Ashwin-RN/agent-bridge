"""agy's own sub-agents: a bridge job, and a turn of abc's, that opens more of them than the limit is stopped and says why.
The two message shapes are agy's own, as recorded: `step_update` of `agy --print`, and `tool_call` of `agy acp`
(`record_delegated`). No real agy is started."""

from __future__ import annotations

import copy
import json
import time
from pathlib import Path
from typing import Any

import pytest
from test_chat_agy import AgySession, _prompt_steps, _prompt_text, _reply_to, _steps, _update
from test_runners_and_jobs import StubAgyRunner, _make_settings

from agent_bridge.backends.agy import AGY_AGENT_LIMIT, AGY_AGENT_TOOL, AGY_AGENTS_OVER
from agent_bridge.chat.contract import TurnEnded
from agent_bridge.jobs import JobManager

OVER = AGY_AGENTS_OVER.format(count=AGY_AGENT_LIMIT + 1, limit=AGY_AGENT_LIMIT)


def _job_agy(folder: Path, agents: int) -> Path:
    """An agy that opens `agents` sub-agents, each told twice as agy does, and then works on for a minute when there
    are too many, or ends its turn."""
    lines: list[dict[str, Any]] = [{"event": "init", "conversation_id": "c1", "init": {"model": "gemini-4-neon-high"}}]
    for step in range(agents):
        for state in ("ACTIVE", "DONE"):
            lines.append({"event": "step_update", "step_update": {
                "conversation_id": "c1", "step_index": step, "state": state, "step_type": "subagent",
                "tool_name": AGY_AGENT_TOOL, "subagent_info": {"subagents": [{"type_name": "research"}]}}})
    lines.append({"event": "step_update", "step_update": {
        "conversation_id": "c1", "step_index": agents, "state": "DONE", "step_type": "agent_response",
        "text_delta": "Found.", "usage": {"input_tokens": 7, "output_tokens": 3}}})
    end = {"event": "result", "result": {"conversation_id": "c1", "status": "SUCCESS", "response": "Found."}}
    script = folder / "agy.py"
    script.write_text(
        "import sys, time\n"
        "if 'models' in sys.argv:\n"
        "    print('gemini-4-neon-high\\tGemini 4 Neon (High)')\n"
        "    sys.exit(0)\n"
        + "".join(f"print({json.dumps(line)!r}, flush=True)\n" for line in lines)
        + (f"time.sleep({60 if agents > AGY_AGENT_LIMIT else 0})\n")
        + f"print({json.dumps(end)!r}, flush=True)\n", encoding="utf-8")
    return script


@pytest.mark.parametrize("agents", [AGY_AGENT_LIMIT, AGY_AGENT_LIMIT + 1])
async def test_a_bridge_job_that_opens_too_many_sub_agents_is_stopped_and_they_are_counted(tmp_path, agents):
    settings = _make_settings(tmp_path)
    manager = JobManager(settings, neon_runner=StubAgyRunner(settings, _job_agy(tmp_path, agents)))
    began = time.monotonic()
    done = await manager.run(manager.prepare_request(backend="neon", prompt="look"))
    assert done.provider_metrics["native_subagents"] == agents
    if agents > AGY_AGENT_LIMIT:
        assert (done.status, done.failure_reason, done.error) == ("failed", "too_many_agents", OVER)
        assert done.provider_state == "stopped" and time.monotonic() - began < 30
    else:
        assert (done.status, done.response) == ("completed", "Found.")


def _turn(agents: int) -> list[dict[str, Any]]:
    """`record_delegated`'s first turn, cut to its sub-agent call, sent `agents` times; with too many, then abc's
    `session/cancel`; then the turn's reply."""
    steps = _steps("record_delegated")
    prompt = _prompt_steps(steps)[0]
    call = next(st for st in steps if _update(st.get("msg") or {}).get("name") == AGY_AGENT_TOOL)
    calls = []
    for n in range(agents):
        calls.append(copy.deepcopy(call))
        calls[-1]["msg"]["params"]["update"]["toolCallId"] = f"agent_{n}"
    reply = copy.deepcopy(steps[_reply_to(steps, prompt)])
    cancel = []
    if agents > AGY_AGENT_LIMIT:
        session = call["msg"]["params"]["sessionId"]
        cancel = [{"dir": "out", "msg": {"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": session}}}]
        reply["msg"]["result"]["stopReason"] = "cancelled"
    return [*steps[:prompt + 1], *calls, *cancel, reply]


@pytest.mark.parametrize("agents,status", [(AGY_AGENT_LIMIT, "completed"), (AGY_AGENT_LIMIT + 1, "failed")])
async def test_a_turn_that_opens_too_many_sub_agents_is_stopped_with_the_reason(tmp_path, agents, status):
    steps = _turn(agents)
    s = AgySession(tmp_path, steps)
    await s.ready()
    await s.orch.send(_prompt_text(steps, _prompt_steps(steps)[0]))
    end = (await s.until(lambda e: isinstance(e, TurnEnded)))[-1]
    assert (end.status, end.error) == (status, OVER if status == "failed" else None)
    assert len(s.params("session/cancel")) == (status == "failed")
    await s.close()
    assert s.records("mismatch") == []

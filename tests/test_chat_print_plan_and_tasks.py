"""`abc -p` through the Codex and Claude routes, each played by the stand-in its own tests use: a plan Codex wrote
apart from the rest of its message stays in the answer, and the run waits for the turn the agent starts after a task
that ended during one of its turns.

No agent CLI starts: `tests/rpc_standin.py` plays Codex and `tests/chat_standin.py` plays Claude Code.
"""

from __future__ import annotations

import asyncio
import copy
import io
import json
from pathlib import Path
from typing import Any

from test_chat_claude import Session as ClaudeSession
from test_chat_claude import _steps as claude_steps
from test_chat_codex import PREPARE, _plan_flow, _plans
from test_chat_codex import Session as CodexSession

from agent_bridge.chat.contract import SessionOptions
from agent_bridge.chat.printmode import run_print

LIMIT = 30.0  # seconds any one run may take here
SETTLE = 1.0  # the settle time of the Claude run
TURN_AFTER_TASK = 1.6  # how long the turn a task ended in goes on after it: longer than `SETTLE`


def _with_message_after_the_plan(turn: list[dict[str, Any]], text: str) -> list[dict[str, Any]]:
    """`turn` with an `agentMessage` holding `text` completed right after its plan item, as Codex sends the rest of
    a message whose `<proposed_plan>` block it took out as the plan (Codex 0.177.3, seen in the efficiency runs)."""
    at = next(i for i, st in enumerate(turn) if st["msg"].get("method") == "item/completed"
              and st["msg"]["params"]["item"]["type"] == "plan")
    params = turn[at]["msg"]["params"]
    item = {"type": "agentMessage", "id": "msg_after_plan", "text": "", "phase": "final_answer"}
    started = copy.deepcopy(turn[at])
    started["msg"] = {"method": "item/started", "params": {**params, "item": item}}
    completed = copy.deepcopy(turn[at])
    completed["msg"] = {"method": "item/completed", "params": {**params, "item": dict(item, text=text)}}
    return turn[: at + 1] + [started, completed] + turn[at + 1:]


async def test_codex_a_plan_refused_in_print_mode_stays_in_the_answer_before_what_follows(tmp_path: Path) -> None:
    p = _plan_flow()
    rest = "\nFILE: notes.txt\nFUNCTION: none"
    s = CodexSession(tmp_path, p["start"] + p["enter"] + _with_message_after_the_plan(p["A"], rest))
    plan, = _plans(p["A"])
    out, err = io.StringIO(), io.StringIO()
    result = await asyncio.wait_for(
        run_print(s.orch, SessionOptions(cwd=str(tmp_path), mode="plan"), "plan it", output_format="json",
                  out=out, err=err, settle=0.05, drain=5.0),
        LIMIT)
    assert result.code == 0, err.getvalue()
    record = json.loads(out.getvalue())
    assert record["result"] == plan.rstrip("\n") + "\n\n" + "FILE: notes.txt\nFUNCTION: none"
    assert record["refused"] == ["Approve the plan"] and "refused: Approve the plan" in err.getvalue()
    assert PREPARE not in [m.get("method") for m in s.written()]  # the plan is refused, never carried out


def _claude_line(**msg: Any) -> dict[str, Any]:
    return {"dir": "in", "msg": msg}


def _claude_turn_after_a_task(session_id: str) -> list[dict[str, Any]]:
    """Claude Code 2.1.346 with two background sub-agents (the efficiency run `claude-abc-1-subagents`): the user's
    turn starts both and ends; the first ends and Claude Code starts a turn of its own; the second ends early in that
    turn, which then goes on for `TURN_AFTER_TASK` seconds, longer than the settle time, and says it still waits;
    shortly after that turn ends, well within the settle time, Claude Code starts another, which answers. A settle
    time counted from the task's end would be over before that turn ends."""
    start = claude_steps("subagent")[:3]  # initialize, its reply, the user's message
    init = next(st for st in claude_steps("subagent") if st["msg"].get("subtype") == "init")

    def say(n: int, text: str) -> dict[str, Any]:
        return _claude_line(type="assistant", parent_tool_use_id=None, session_id=session_id, message={
            "id": f"msg_{n}", "role": "assistant", "type": "message", "stop_reason": None,
            "content": [{"type": "text", "text": text}]})

    def result(text: str) -> dict[str, Any]:
        return _claude_line(type="result", subtype="success", is_error=False, result=text, duration_ms=100,
                            session_id=session_id, usage={"input_tokens": 1, "output_tokens": 1})

    def task(sub: str, task_id: str, **fields: Any) -> dict[str, Any]:
        return _claude_line(type="system", subtype=sub, task_id=task_id, tool_use_id=f"toolu_{task_id}",
                            session_id=session_id, **fields)

    def ended(task_id: str) -> list[dict[str, Any]]:
        return [_claude_line(type="system", subtype="task_updated", task_id=task_id, session_id=session_id,
                             patch={"status": "completed"}),
                task("task_notification", task_id, status="completed", summary=f"{task_id} is done")]

    return start + [
        init, say(1, "Both sub-agents are running."),
        task("task_started", "k1", description="Count E-409 ERROR lines", task_type="local_agent"),
        task("task_started", "k2", description="Find top customer by total", task_type="local_agent"),
        result("Both sub-agents are running."),
        {"dir": "sleep", "s": 0.1},
        *ended("k1"),
        copy.deepcopy(init), *ended("k2"),
        {"dir": "sleep", "s": TURN_AFTER_TASK},
        say(2, "The first sub-agent finished. I'm still waiting on the second one."),
        result("The first sub-agent finished. I'm still waiting on the second one."),
        {"dir": "sleep", "s": 0.2},
        copy.deepcopy(init), say(3, "E409: 32\nTOP: C014"), result("E409: 32\nTOP: C014"),
    ]


async def test_claude_a_task_that_ends_during_the_agents_turn_waits_for_the_turn_after_it(tmp_path: Path) -> None:
    session_id = next(st["msg"]["session_id"] for st in claude_steps("subagent") if st["msg"].get("subtype") == "init")
    s = ClaudeSession(tmp_path, _claude_turn_after_a_task(session_id))
    out, err = io.StringIO(), io.StringIO()
    result = await asyncio.wait_for(
        run_print(s.orch, SessionOptions(cwd=str(tmp_path)), "two questions", output_format="json", out=out, err=err,
                  settle=SETTLE, drain=5.0),
        LIMIT)
    assert result.code == 0, err.getvalue()
    record = json.loads(out.getvalue())
    assert record["result"] == "E409: 32\nTOP: C014"
    assert record["turns"] == 3

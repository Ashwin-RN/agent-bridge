"""The owner's decision after the audit of main at 7feeac6: on agy the bridge's own `usage` and `backends` calls,
which hand no work off, change nothing of what the record keeps: their own turn and the turns after it are kept."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from test_chat_agy import _allow, _deny, _prompt_steps, _steps
from test_chat_agy_record import S2, entries, reads_no_env, state, window  # noqa: F401

from agent_bridge.chat import record


def _five_turns(tmp_path: Path, *, server: str, tool: str) -> list[dict[str, Any]]:
    """`tools` (its fourth turn calls the bridge's `usage` tool), that call renamed to `server` and `tool`, then a
    fifth turn: `record_reads`'s turn without the `.env` read, moved into this session."""
    steps = json.loads(json.dumps(_steps("tools"))
                       .replace('"ServerName": "agent-bridge"', f'"ServerName": "{server}"')
                       .replace('"ToolName": "usage"', f'"ToolName": "{tool}"'))
    session = next(s["msg"]["result"]["sessionId"] for s in steps
                   if s["dir"] == "in" and "sessionId" in (s["msg"].get("result") or {}))
    reads = reads_no_env(tmp_path)
    prompt = _prompt_steps(reads)[0]
    fifth = json.loads(json.dumps(reads[prompt:]).replace(S2, session))
    fifth[0]["msg"]["id"] = 99
    fifth[-1]["msg"]["id"] = 99
    return steps + fifth


def _by_turn(state: Path) -> dict[int, list[str]]:
    by_turn: dict[int, list[str]] = {}
    for row in entries(state):
        by_turn.setdefault(row["turn"], []).append(row["kind"])
    return by_turn


@pytest.mark.parametrize("tool", sorted(name.split(".", 1)[1] for name in record.AGY_BRIDGE_LOOKUPS))
async def test_after_the_bridges_own_lookup_the_later_turns_of_an_agy_session_are_kept(
        state: Path, tmp_path: Path, tool: str) -> None:
    server = next(iter(record.AGY_BRIDGE_LOOKUPS)).split(".", 1)[0]
    await window(tmp_path, state, _five_turns(tmp_path, server=server, tool=tool),
                 [_allow, _deny, _allow, _allow, _allow])
    by_turn = _by_turn(state)
    assert by_turn[4] == ["owner", "reply"]  # the lookup's own turn is kept: it used nothing else
    assert by_turn[5][0] == "owner" and "reply" in by_turn[5] and len(by_turn[5]) > 2  # and so is the one after it


@pytest.mark.parametrize(("server", "tool"), [("agent-bridge", "run"), ("agent-bridge", "jobs"), ("notes", "usage")])
async def test_after_any_other_mcp_tool_the_later_turns_of_an_agy_session_keep_only_the_owners_message(
        state: Path, tmp_path: Path, server: str, tool: str) -> None:
    await window(tmp_path, state, _five_turns(tmp_path, server=server, tool=tool),
                 [_allow, _deny, _allow, _allow, _allow])
    by_turn = _by_turn(state)
    assert by_turn[4] == ["owner"] and by_turn[5] == ["owner"]

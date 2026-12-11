"""agy route: a session switch keeps the window's mode (contract rule 13). When the session switched to refuses the
mode asked of it, or does not list it, the switch is refused before anything of the window changes: one `CallFailed`
for the switch, the session it opened is closed, the window stays in its session and its mode, and messages go
there at once. Only a window whose messages already wait for a mode switches all the same (see the hold tests).

Played over `tests/rpc_standin.py` from the `new_session` recording of agy, each variant built in memory and said
how; agy itself is never started.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest
from test_chat_agy import AgySession, _at, _method, _prompt_steps, _prompt_text, _steps
from test_chat_agy_sessions import S1, S2, _answer, _ask, _error, _second_new, _settle
from test_chat_codex import _activity

from agent_bridge.chat.agy import SWITCH_MODE_REFUSED, SWITCH_NO_MODE
from agent_bridge.chat.contract import CallFailed, SessionReady, StateChanged, TurnEnded

PLAN_IN_A = {"sessionId": S1, "modeId": "plan"}


def _b_reply(steps: list[dict[str, Any]], why: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """B's `session/new` reply (step 20) and what is written for its mode: refused, or not listed (nothing)."""
    reply = copy.deepcopy(steps[20])
    if why == "refused":
        return reply, [_ask(51, "session/set_mode", {"sessionId": S2, "modeId": "plan"}),
                       _error(51, -32603, "plan mode is off today")]
    modes = reply["msg"]["result"]["modes"]
    modes["availableModes"] = [m for m in modes["availableModes"] if m["id"] != "plan"]
    return reply, []


def _said(why: str) -> CallFailed:
    if why == "refused":
        return CallFailed("new_session", SWITCH_MODE_REFUSED.format(where="the new session", mode="plan",
                                                                    message="plan mode is off today"))
    return CallFailed("new_session", SWITCH_NO_MODE.format(where="the new session", mode="plan"))


def _in_a(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """B's recorded turn (from its `session/prompt`, step 29, to its reply), as a turn of A."""
    end = next(i for i in range(29, len(steps)) if steps[i]["dir"] == "in" and "stopReason" in str(steps[i]))
    return json.loads(json.dumps(steps[29:end + 1]).replace(S2, S1))


def test_the_lines() -> None:
    assert _said("refused").message == ("abc did not switch to the new session: agy refused plan mode there: plan mode "
                                        "is off today")
    assert _said("not listed").message == "abc did not switch to the new session: it has no plan mode."


@pytest.mark.parametrize("why", ["refused", "not listed"])
async def test_clear_in_plan_whose_new_session_does_not_take_plan_is_refused_and_the_window_stays(
        tmp_path: Path, why: str) -> None:
    """`new_session` with A switched to plan after its turn (asked, answered `{}`), then `/clear`: B (step 20)
    refuses plan, or does not list it; abc closes B, and the next message goes to A in plan (B's recorded turn,
    played as A's)."""
    steps = _steps("new_session")
    reply, mode_in_b = _b_reply(steps, why)
    plan_in_a = [_ask(50, "session/set_mode", PLAN_IN_A), _answer(50, {})]
    close_b = _ask(60, "session/close", {"sessionId": S2})
    steps = steps[:19] + plan_in_a + [steps[19], reply] + steps[21:26] + mode_in_b + [close_b] + _in_a(steps)
    prompts = _prompt_steps(steps)
    s = AgySession(tmp_path, steps)
    await s.ready()
    await s.turn(_prompt_text(steps, prompts[0]))
    await s.orch.set_mode("plan")
    await s.until(lambda e: isinstance(e, StateChanged) and e.mode == "plan")
    await s.orch.new_session()
    got = await s.until(lambda e: isinstance(e, (CallFailed, SessionReady)))
    assert got[-1] == _said(why)
    got += await _settle(s)
    assert not [e for e in got if isinstance(e, (SessionReady, StateChanged))]  # nothing of the window changed
    assert [e for e in got if isinstance(e, CallFailed)] == [_said(why)]
    assert s.params("session/close") == [{"sessionId": S2}]
    events = await s.turn(_prompt_text(steps, prompts[1]))
    assert isinstance(events[-1], TurnEnded) and events[-1].status == "completed"
    assert not _activity(events, "notice")  # not held: the window is still in plan
    assert [p["sessionId"] for p in s.params("session/prompt")] == [S1, S1]
    rest = await s.close()
    assert not [e for e in rest if isinstance(e, CallFailed)]
    assert s.records("mismatch") == []


@pytest.mark.parametrize("why", ["refused", "not listed"])
async def test_a_mode_in_line_the_new_session_does_not_take_refuses_the_switch_and_is_decided_in_the_window(
        tmp_path: Path, why: str) -> None:
    """`new_session` with `set_mode("plan")` written to A right before `/clear`, A's reply held back: B refuses
    plan or does not list it, so the switch is refused and B closed; A's reply (`{}`) then decides the `/mode`."""
    steps = _steps("new_session")
    new = _second_new(steps)
    close = _at(steps, _method("session/close"))
    reply, mode_in_b = _b_reply(steps, why)
    steps = (steps[:new] + [_ask(50, "session/set_mode", PLAN_IN_A), steps[new], reply] + steps[new + 2:close]
             + mode_in_b + [_ask(60, "session/close", {"sessionId": S2}), _answer(50, {})])
    s = AgySession(tmp_path, steps)
    await s.ready()
    await s.turn(_prompt_text(steps, _prompt_steps(steps)[0]))
    await s.orch.set_mode("plan")
    await s.orch.new_session()
    got = await s.until(lambda e: isinstance(e, StateChanged) and e.mode == "plan")
    got += await _settle(s)
    assert [e for e in got if isinstance(e, (CallFailed, StateChanged, SessionReady))] == [
        _said(why), StateChanged(mode="plan")]
    assert s.params("session/close") == [{"sessionId": S2}]
    await s.close()
    assert s.records("mismatch") == []

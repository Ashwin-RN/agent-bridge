"""abc's agy route: a `/mode` written to the session being left, whose reply has not come when `/clear` or `/resume`
sets up the new session, is asked of the new session; the late reply of the session left changes nothing there, and
the call ends in one outcome. Played against the recordings of agy in `tests/fixtures/chat/agy/` through
`tests/rpc_standin.py`, as the other agy tests are; each variant of a recording is built in memory and says how.

No test starts the real agy: `command` names the stand-in and `agy_bin` a file that does not exist.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest
from test_chat_agy import AgySession, _at, _method, _prompt_steps, _prompt_text, _reply_to, _steps
from test_chat_agy_sessions import (
    S1,
    S2,
    _answer,
    _ask,
    _error,
    _in_folder,
    _list,
    _second_new,
    _settle,
    _switch_state,
)
from test_chat_codex import _activity, until

from agent_bridge.chat import agy as agy_module
from agent_bridge.chat.agy import HELD_FOR_MODE
from agent_bridge.chat.contract import CallFailed, SessionHistory, SessionReady, StateChanged

PLAN_IN_A = {"sessionId": S1, "modeId": "plan"}


def _late_reply_in(s: AgySession) -> Any:
    """A wait for the reply to the `/mode` written to A."""
    asked = next(m["id"] for way, m in s.wire if way == "out" and m.get("method") == "session/set_mode"
                 and m["params"]["sessionId"] == S1)
    return until(lambda: any(way == "in" and m.get("id") == asked and "method" not in m for way, m in list(s.wire)))


def _late(answer: str) -> dict[str, Any]:
    return _answer(50, {}) if answer == "answered" else _error(50, -32603, "no plan today")


@pytest.mark.parametrize("answer", ["answered", "refused"])
async def test_a_late_mode_reply_of_the_session_left_during_the_switch_changes_nothing(
        tmp_path: Path, answer: str) -> None:
    """`new_session` with `set_mode("plan")` written to A right before `/clear`; A's reply comes while B is set up,
    between B's model reply (step 22) and abc's level write (step 23); then B is asked for plan (answered `{}`)."""
    steps = _steps("new_session")
    new = _second_new(steps)
    close = _at(steps, _method("session/close"))
    assert steps[22]["dir"] == "in" and steps[23]["msg"]["params"]["configId"] == "thought_level"
    plan_in_b = [_ask(51, "session/set_mode", {"sessionId": S2, "modeId": "plan"}), _answer(51, {})]
    steps = (steps[:new] + [_ask(50, "session/set_mode", PLAN_IN_A)] + steps[new:23] + [_late(answer)]
             + steps[23:close] + plan_in_b + steps[close:])
    s = AgySession(tmp_path, steps)
    await s.ready()
    await s.turn(_prompt_text(steps, _prompt_steps(steps)[0]))
    await s.orch.set_mode("plan")
    await s.orch.new_session()
    got = await s.until(lambda e: isinstance(e, SessionReady) and e.session_id == S2)
    assert got[-1].mode == "plan"
    assert _switch_state(got + await _settle(s)) == [StateChanged(mode="plan")]
    assert s.params("session/set_mode") == [PLAN_IN_A, {"sessionId": S2, "modeId": "plan"}]
    events = await s.turn(_prompt_text(steps, _prompt_steps(steps)[1]))
    assert _switch_state(events) == [] and events[-1].status == "completed"
    await s.close()
    assert s.records("mismatch") == []


@pytest.mark.parametrize("why", ["refused", "not listed"])
async def test_a_carried_mode_the_new_session_does_not_take_is_one_call_failed_and_holds_messages(
        tmp_path: Path, why: str) -> None:
    """`new_session` with `set_mode("plan")` written to A right before `/clear`, A's reply (`{}`) held back until the
    close of A is answered. B refuses plan when abc asks for it, or its reply (step 20) does not list plan (then
    nothing is written for the mode)."""
    steps = _steps("new_session")
    new = _second_new(steps)
    close = _at(steps, _method("session/close"))
    close_reply = _reply_to(steps, close)
    b = copy.deepcopy(steps[20])
    if why == "refused":
        mode_in_b = [_ask(51, "session/set_mode", {"sessionId": S2, "modeId": "plan"}),
                     _error(51, -32603, "plan mode is off today")]
    else:
        modes = b["msg"]["result"]["modes"]
        modes["availableModes"] = [m for m in modes["availableModes"] if m["id"] != "plan"]
        mode_in_b = []
    steps = (steps[:new] + [_ask(50, "session/set_mode", PLAN_IN_A), steps[new], b] + steps[new + 2:close]
             + mode_in_b + steps[close:close_reply + 1] + [_answer(50, {})])
    s = AgySession(tmp_path, steps)
    await s.ready()
    await s.turn(_prompt_text(steps, _prompt_steps(steps)[0]))
    await s.orch.set_mode("plan")
    await s.orch.new_session()
    got = await s.until(lambda e: isinstance(e, SessionReady) and e.session_id == S2)
    assert got[-1].mode == "default"
    await _late_reply_in(s)
    said = "agy refused the mode: plan mode is off today" if why == "refused" else "agy has no mode plan."
    assert _switch_state(got + await _settle(s)) == [CallFailed("set_mode", said)]  # the call's one outcome
    await s.orch.send("hello")
    held = await s.until(lambda e: bool(_activity([e], "notice")))
    assert [e.text for e in _activity(held, "notice")] == [HELD_FOR_MODE.format(mode="plan")]
    await _settle(s, 0.3)
    assert len(s.params("session/prompt")) == 1  # A's only: nothing runs in B's own mode
    await s.close()
    assert s.records("mismatch") == []


async def test_resume_asks_the_opened_session_for_a_mode_written_to_the_session_left(tmp_path: Path) -> None:
    """`open_session` with the picker's list first, then `set_mode("plan")` written to A right before `/resume`: B's
    load reply (step 24) is at default, so abc asks B for plan (answered `{}`), then closes A; A's reply (`{}`) comes
    after the close is answered."""
    steps = _in_folder(_steps("open_session"), tmp_path)
    load = _at(steps, _method("session/load"))
    load_reply = _reply_to(steps, load)
    close = _at(steps, _method("session/close"))
    close_reply = _reply_to(steps, close)
    plan_in_b = [_ask(51, "session/set_mode", {"sessionId": S2, "modeId": "plan"}), _answer(51, {})]
    steps = (steps[:load] + [_ask(50, "session/set_mode", PLAN_IN_A)] + steps[load:load_reply + 1] + plan_in_b
             + steps[load_reply + 1:close_reply + 1] + [_answer(50, {})] + steps[close_reply + 1:])
    s = AgySession(tmp_path, steps)
    await s.ready()
    await s.turn(_prompt_text(steps, _prompt_steps(steps)[0]))
    await _list(s)
    await s.orch.set_mode("plan")
    await s.orch.open_session(S2)
    got = await s.until(lambda e: isinstance(e, SessionReady) and e.session_id == S2)
    assert got[-1].mode == "plan"
    got += await s.until(lambda e: isinstance(e, SessionHistory), timeout=2.0)
    await _late_reply_in(s)
    assert _switch_state(got + await _settle(s)) == [StateChanged(mode="plan")]
    assert s.params("session/set_mode") == [PLAN_IN_A, {"sessionId": S2, "modeId": "plan"}]
    events = await s.turn(_prompt_text(steps, _prompt_steps(steps)[1]))
    assert _switch_state(events) == [] and events[-1].status == "completed"
    assert s.params("session/prompt")[-1]["sessionId"] == S2
    await s.close()
    assert s.records("mismatch") == []


async def test_a_switch_refused_after_it_carried_a_mode_lets_the_reply_of_the_windows_session_decide_it(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`new_session` with `set_mode("plan")` written to A right before `/clear`; A's reply (`{}`) comes while B is
    set up, after abc writes B's model (step 21), and abc cannot read B's model reply (step 22: its reading is made
    to fail for B only), so the switch is refused and B is closed."""
    steps = _steps("new_session")
    new = _second_new(steps)
    assert steps[21]["msg"]["params"] == {"sessionId": S2, "configId": "model", "value": "gemini-4-hydrogen"}
    close_b = [_ask(52, "session/close", {"sessionId": S2}), _answer(52, {})]
    steps = steps[:new] + [_ask(50, "session/set_mode", PLAN_IN_A)] + steps[new:22] + [_answer(50, {}), steps[22]]
    steps += close_b

    apply_to = agy_module._apply_to

    def unreadable(switch: Any, reply: Any) -> None:
        if switch.target == S2:
            raise ValueError("not a reply")
        apply_to(switch, reply)

    monkeypatch.setattr(agy_module, "_apply_to", unreadable)
    s = AgySession(tmp_path, steps)
    await s.ready()
    await s.turn(_prompt_text(steps, _prompt_steps(steps)[0]))
    await s.orch.set_mode("plan")
    await s.orch.new_session()
    got = await s.until(lambda e: isinstance(e, StateChanged))
    assert not [e for e in got if isinstance(e, SessionReady)]
    assert _switch_state(got + await _settle(s)) == [
        CallFailed("new_session", "abc could not read agy's reply to session/set_config_option: ValueError: not a "
                                  "reply"),
        StateChanged(mode="plan")]
    assert s.params("session/set_mode") == [PLAN_IN_A]
    assert s.params("session/close") == [{"sessionId": S2}]
    await s.close()
    assert s.records("mismatch") == []

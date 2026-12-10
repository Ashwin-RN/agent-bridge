"""abc's agy route: every `/mode` in line when `/clear` or `/resume` switches the session ends in exactly one outcome
(contract rule 8). The last one in line is asked of the new session and confirmed with `StateChanged` when the new
session is in it, also when it is already (nothing is written then) and when it was never written to the session
left; one before it, written or not, is replaced by it: one `CallFailed`, whenever the reply of the session left
comes, or if it never does. Played against the recordings of agy in `tests/fixtures/chat/agy/` through
`tests/rpc_standin.py`, as the other agy tests are; each variant of a recording is built in memory and says how.

No test starts the real agy: `command` names the stand-in and `agy_bin` a file that does not exist.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from test_chat_agy import AgySession, _at, _method, _prompt_steps, _prompt_text, _reply_to, _steps
from test_chat_agy_mode_carry import PLAN_IN_A, _late_reply_in
from test_chat_agy_review import NEON, _answer_as
from test_chat_agy_sessions import S1, S2, _answer, _ask, _in_folder, _list, _second_new, _settle, _switch_state
from test_chat_codex import until

from agent_bridge.chat import agy as agy_module
from agent_bridge.chat.agy import MODE_REPLACED
from agent_bridge.chat.contract import CallFailed, SessionHistory, SessionReady, StateChanged

REPLACED = CallFailed("set_mode", MODE_REPLACED.format(mode="plan", later="default"))


def _behind_a_model_reply(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """`new_session` with `set_model(Neon)` written to A after its turn, as the second review's test of a mode in line
    plays it: B's reply (step 20) is at Neon high and default, so abc writes B nothing; the model's reply to A (a
    copy of step 5 at Neon) comes after the close of A."""
    model = _ask(50, "session/set_config_option", {"sessionId": S1, "configId": "model", "value": NEON})
    return (steps[:19] + [model, steps[19], steps[20]] + steps[26:29] + [_answer_as(steps[5], 50, model=NEON)]
            + steps[29:])


async def _model_answered(s: AgySession) -> None:
    asked = next(m["id"] for way, m in s.wire if way == "out" and m.get("method") == "session/set_config_option"
                 and m["params"] == {"sessionId": S1, "configId": "model", "value": NEON})
    await until(lambda: any(way == "in" and m.get("id") == asked and "method" not in m for way, m in list(s.wire)))


async def test_a_mode_in_line_the_session_switched_to_is_already_in_is_confirmed(tmp_path: Path) -> None:
    """`/mode default` in line behind the model reply, then `/clear`: B is in default already, so nothing is written
    for the mode, and the call still ends in its `StateChanged`."""
    steps = _behind_a_model_reply(_steps("new_session"))
    s = AgySession(tmp_path, steps)
    await s.ready()
    await s.turn(_prompt_text(steps, _prompt_steps(steps)[0]))
    await s.orch.set_model(NEON)
    await s.orch.set_mode("default")
    await s.orch.new_session()
    got = await s.until(lambda e: isinstance(e, SessionReady) and e.session_id == S2)
    assert got[-1].mode == "default"
    await _model_answered(s)
    assert _switch_state(got + await _settle(s)) == [StateChanged(mode="default"), StateChanged(model=NEON)]
    assert s.params("session/set_mode") == []
    await s.close()
    assert s.records("mismatch") == []


async def test_two_modes_in_line_behind_a_model_reply_end_in_one_outcome_each(tmp_path: Path) -> None:
    """`/mode plan` then `/mode default` in line behind the model reply, then `/clear`: B is asked for default, the
    last, and is in it; plan, never written, is replaced by it."""
    steps = _behind_a_model_reply(_steps("new_session"))
    s = AgySession(tmp_path, steps)
    await s.ready()
    await s.turn(_prompt_text(steps, _prompt_steps(steps)[0]))
    await s.orch.set_model(NEON)
    await s.orch.set_mode("plan")
    await s.orch.set_mode("default")
    await s.orch.new_session()
    got = await s.until(lambda e: isinstance(e, SessionReady) and e.session_id == S2)
    assert got[-1].mode == "default"
    await _model_answered(s)
    assert _switch_state(got + await _settle(s)) == [REPLACED, StateChanged(mode="default"),
                                                     StateChanged(model=NEON)]
    assert s.params("session/set_mode") == []
    events = await s.turn(_prompt_text(steps, _prompt_steps(steps)[1]))
    assert _switch_state(events) == [] and events[-1].status == "completed"
    await s.close()
    assert s.records("mismatch") == []


@pytest.mark.parametrize("reply", ["during the switch", "after the switch", "never"])
async def test_a_written_mode_with_a_later_one_in_line_is_replaced_whenever_its_reply_comes(
        tmp_path: Path, reply: str) -> None:
    """`new_session` with `set_mode("plan")` written to A right before `/clear` and `set_mode("default")` in line
    behind it. A's reply (`{}`) comes while B is set up, between B's model reply (step 22) and abc's level write (step
    23); or once the close of A is answered (step 28); or never. B's reply (step 20) is at default: nothing is
    written to B for the mode."""
    steps = _steps("new_session")
    new = _second_new(steps)
    close_reply = _reply_to(steps, _at(steps, _method("session/close")))
    assert steps[22]["dir"] == "in" and steps[23]["msg"]["params"]["configId"] == "thought_level"
    ask = [_ask(50, "session/set_mode", PLAN_IN_A)]
    if reply == "during the switch":
        steps = steps[:new] + ask + steps[new:23] + [_answer(50, {})] + steps[23:]
    elif reply == "after the switch":
        steps = steps[:new] + ask + steps[new:close_reply + 1] + [_answer(50, {})] + steps[close_reply + 1:]
    else:
        steps = steps[:new] + ask + steps[new:]
    s = AgySession(tmp_path, steps)
    await s.ready()
    await s.turn(_prompt_text(steps, _prompt_steps(steps)[0]))
    await s.orch.set_mode("plan")
    await s.orch.set_mode("default")
    await s.orch.new_session()
    got = await s.until(lambda e: isinstance(e, SessionReady) and e.session_id == S2)
    assert got[-1].mode == "default"
    if reply != "never":
        await _late_reply_in(s)
    assert _switch_state(got + await _settle(s)) == [REPLACED, StateChanged(mode="default")]
    assert s.params("session/set_mode") == [PLAN_IN_A]
    events = await s.turn(_prompt_text(steps, _prompt_steps(steps)[1]))
    assert _switch_state(events) == [] and events[-1].status == "completed"
    await s.close()
    assert s.records("mismatch") == []


async def test_resume_with_a_written_mode_and_a_later_one_in_line_ends_each_in_one_outcome(tmp_path: Path) -> None:
    """`open_session` with the picker's list first, then `set_mode("plan")` written to A and `set_mode("default")` in
    line behind it right before `/resume`: B's load reply (step 24) is at default, so nothing is written to B; A's
    reply (`{}`) comes after the close of A is answered."""
    steps = _in_folder(_steps("open_session"), tmp_path)
    load = _at(steps, _method("session/load"))
    close_reply = _reply_to(steps, _at(steps, _method("session/close")))
    steps = (steps[:load] + [_ask(50, "session/set_mode", PLAN_IN_A)] + steps[load:close_reply + 1]
             + [_answer(50, {})] + steps[close_reply + 1:])
    s = AgySession(tmp_path, steps)
    await s.ready()
    await s.turn(_prompt_text(steps, _prompt_steps(steps)[0]))
    await _list(s)
    await s.orch.set_mode("plan")
    await s.orch.set_mode("default")
    await s.orch.open_session(S2)
    got = await s.until(lambda e: isinstance(e, SessionReady) and e.session_id == S2)
    assert got[-1].mode == "default"
    got += await s.until(lambda e: isinstance(e, SessionHistory), timeout=2.0)
    await _late_reply_in(s)
    assert _switch_state(got + await _settle(s)) == [REPLACED, StateChanged(mode="default")]
    assert s.params("session/set_mode") == [PLAN_IN_A]
    events = await s.turn(_prompt_text(steps, _prompt_steps(steps)[1]))
    assert _switch_state(events) == [] and events[-1].status == "completed"
    assert s.params("session/prompt")[-1]["sessionId"] == S2
    await s.close()
    assert s.records("mismatch") == []


async def test_a_refused_switch_leaves_a_written_mode_and_the_one_behind_it_to_the_windows_session(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """As the carry test of a refused switch plays it: `set_mode("plan")` written to A right before `/clear`, here
    with `set_mode("default")` in line behind it; A's reply (`{}`) comes while B is set up, after abc writes B's
    model (step 21), and abc cannot read B's model reply (step 22: its reading is made to fail for B only), so the
    switch is refused and B is closed. Then plan's reply decides it in A, and default is written to A (answered
    `{}`)."""
    steps = _steps("new_session")
    new = _second_new(steps)
    assert steps[21]["msg"]["params"] == {"sessionId": S2, "configId": "model", "value": "gemini-4-hydrogen"}
    close_b = [_ask(52, "session/close", {"sessionId": S2}), _answer(52, {})]
    default_in_a = [_ask(53, "session/set_mode", {"sessionId": S1, "modeId": "default"}), _answer(53, {})]
    steps = (steps[:new] + [_ask(50, "session/set_mode", PLAN_IN_A)] + steps[new:22] + [_answer(50, {}), steps[22]]
             + [close_b[0], default_in_a[0], close_b[1], default_in_a[1]])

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
    await s.orch.set_mode("default")
    await s.orch.new_session()
    got = await s.until(lambda e: isinstance(e, StateChanged) and e.mode == "default")
    assert not [e for e in got if isinstance(e, SessionReady)]
    assert _switch_state(got + await _settle(s)) == [
        CallFailed("new_session", "abc could not read agy's reply to session/set_config_option: ValueError: not a "
                                  "reply"),
        StateChanged(mode="plan"), StateChanged(mode="default")]
    assert s.params("session/set_mode") == [PLAN_IN_A, {"sessionId": S1, "modeId": "default"}]
    assert s.params("session/close") == [{"sessionId": S2}]
    await s.close()
    assert s.records("mismatch") == []

"""abc's agy route and the Claude Code route, fixes from the reviews of the agy fix part. Every switch call ends in
exactly one outcome (contract rule 8): a `/mode`, model or level already in force is confirmed with `StateChanged`,
also one whose reply comes just before `/clear`'s, and each call still on its way when the session ends (by close or
by agy's exit) gets one `CallFailed` before `SessionEnded`, as does a session switch on its way.

Played against the recordings of agy in `tests/fixtures/chat/agy/` through `tests/rpc_standin.py`; no test starts
the real agy (`command` names the stand-in, `agy_bin` a file that does not exist) or Claude Code.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from test_chat_agy import HYDROGEN, AgySession, _prompt_steps, _prompt_text, _steps
from test_chat_agy_review import NEON, _answer_as
from test_chat_agy_sessions import S1, S2, _answer, _ask, _settle, _switch_state

from agent_bridge.chat.agy import ENDED_UNCONFIRMED
from agent_bridge.chat.contract import CallFailed, SessionEnded, SessionReady, StateChanged


def _after_turn(*more: dict[str, Any]) -> list[dict[str, Any]]:
    """`new_session`'s start and first turn in A (steps 0 to 18: Hydrogen, low, default), then `more`."""
    return _steps("new_session")[:19] + list(more)


async def _first_turn(s: AgySession, steps: list[dict[str, Any]]) -> None:
    await s.ready()
    await s.turn(_prompt_text(steps, _prompt_steps(steps)[0]))


# --- a value already in force ----------------------------------------------------------------------------------------


async def test_a_mode_already_in_force_is_confirmed(tmp_path: Path) -> None:
    steps = _after_turn(_ask(50, "session/set_mode", {"sessionId": S1, "modeId": "default"}), _answer(50, {}))
    s = AgySession(tmp_path, steps)
    await _first_turn(s, steps)
    await s.orch.set_mode("default")
    events = await s.until(lambda e: isinstance(e, StateChanged), timeout=3.0)
    assert _switch_state(events + await _settle(s)) == [StateChanged(mode="default")]
    await s.close()
    assert s.records("mismatch") == []


async def test_a_model_and_a_level_already_in_force_are_confirmed(tmp_path: Path) -> None:
    """Hydrogen answered at Hydrogen low (a copy of step 5's reply), then low answered as step 8 was."""
    steps = _steps("new_session")
    level = _answer_as(steps[8], 51)
    steps = _after_turn(
        _ask(50, "session/set_config_option", {"sessionId": S1, "configId": "model", "value": HYDROGEN}),
        _answer_as(steps[5], 50, model=HYDROGEN, thought_level="low"),
        _ask(51, "session/set_config_option", {"sessionId": S1, "configId": "thought_level", "value": "low"}), level)
    s = AgySession(tmp_path, steps)
    await _first_turn(s, steps)
    await s.orch.set_model(HYDROGEN)
    await s.orch.set_effort("low")
    events = await s.until(lambda e: isinstance(e, StateChanged) and e.effort is not None, timeout=3.0)
    assert _switch_state(events + await _settle(s)) == [StateChanged(model=HYDROGEN), StateChanged(effort="low")]
    await s.close()
    assert s.records("mismatch") == []


async def test_a_mode_already_in_force_answered_before_clears_reply_is_confirmed_once(tmp_path: Path) -> None:
    """`new_session` with `set_mode("default")` written to A, in default, right before `/clear`: A answers it (`{}`)
    before B's `session/new` reply, so it has left the line before B is set up."""
    steps = _steps("new_session")
    steps = (steps[:19] + [_ask(50, "session/set_mode", {"sessionId": S1, "modeId": "default"}), _answer(50, {})]
             + steps[19:])
    s = AgySession(tmp_path, steps)
    await _first_turn(s, steps)
    await s.orch.set_mode("default")
    await s.orch.new_session()
    got = await s.until(lambda e: isinstance(e, SessionReady) and e.session_id == S2)
    assert _switch_state(got + await _settle(s)) == [StateChanged(mode="default")]
    events = await s.turn(_prompt_text(steps, _prompt_steps(steps)[1]))
    assert _switch_state(events) == [] and events[-1].status == "completed"
    await s.close()
    assert s.records("mismatch") == []


# --- calls on their way when the session ends ------------------------------------------------------------------------

MODEL_ENDED = CallFailed("set_model", ENDED_UNCONFIRMED.format(what="model"))
MODE_ENDED = CallFailed("set_mode", ENDED_UNCONFIRMED.format(what="mode"))


async def test_close_fails_each_switch_written_or_in_line_before_the_session_ends(tmp_path: Path) -> None:
    """`set_model(Neon)` written to A and never answered, `set_mode("plan")` in line behind it, then close."""
    steps = _after_turn(_ask(50, "session/set_config_option", {"sessionId": S1, "configId": "model", "value": NEON}))
    s = AgySession(tmp_path, steps)
    await _first_turn(s, steps)
    await s.orch.set_model(NEON)
    await s.orch.set_mode("plan")
    rest = await s.close()
    assert [e for e in rest if isinstance(e, (CallFailed, SessionEnded))] == [
        MODEL_ENDED, MODE_ENDED, SessionEnded("closed", rest[-1].exit_code, None)]


async def test_agy_exiting_fails_each_switch_written_or_in_line_before_the_session_ends(tmp_path: Path) -> None:
    """The same, with agy exiting (code 3) once it has read the model's write."""
    steps = _after_turn(_ask(50, "session/set_config_option", {"sessionId": S1, "configId": "model", "value": NEON}),
                        {"dir": "exit", "code": 3})
    s = AgySession(tmp_path, steps)
    await _first_turn(s, steps)
    await s.orch.set_model(NEON)
    await s.orch.set_mode("plan")
    events = await s.until(lambda e: isinstance(e, SessionEnded), timeout=5.0)
    assert [type(e) for e in events if isinstance(e, (CallFailed, SessionEnded))] == [CallFailed, CallFailed,
                                                                                         SessionEnded]
    assert events[-3:-1] == [MODEL_ENDED, MODE_ENDED] and events[-1].reason == "crashed"
    await s.close()


async def test_close_fails_a_session_switch_on_its_way(tmp_path: Path) -> None:
    """`/clear` whose `session/new` (step 19) is never answered, then close."""
    steps = _steps("new_session")[:20]
    s = AgySession(tmp_path, steps)
    await _first_turn(s, steps)
    await s.orch.new_session()
    rest = await s.close()
    assert [e for e in rest if isinstance(e, (CallFailed, SessionEnded))][:-1] == [
        CallFailed("new_session", ENDED_UNCONFIRMED.format(what="new session"))]
    assert isinstance(rest[-1], SessionEnded)


async def test_a_model_switch_agy_answers_with_another_model_in_force_is_one_call_failed(tmp_path: Path) -> None:
    """Neon answered at Hydrogen low (a copy of step 5's reply): agy kept the model it had."""
    steps = _steps("new_session")
    steps = _after_turn(
        _ask(50, "session/set_config_option", {"sessionId": S1, "configId": "model", "value": NEON}),
        _answer_as(steps[5], 50, model=HYDROGEN, thought_level="low"))
    s = AgySession(tmp_path, steps)
    await _first_turn(s, steps)
    await s.orch.set_model(NEON)
    events = await s.until(lambda e: isinstance(e, CallFailed), timeout=3.0)
    assert _switch_state(events + await _settle(s)) == [CallFailed(
        "set_model", f"agy answered but did not switch the model to {NEON}: it has {HYDROGEN}.")]
    await s.close()
    assert s.records("mismatch") == []

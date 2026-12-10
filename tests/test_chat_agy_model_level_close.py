"""agy route: `set_model(model, effort)` closed between the model's reply and the level's still ends in one outcome
(contract rule 8). A model reply that made the call's `StateChanged` was its outcome, and the close adds nothing; a
model reply that changed nothing leaves one `CallFailed` saying the level is not confirmed.

Played over `tests/rpc_standin.py` from `new_session`'s start and first turn in A (Hydrogen, low, default), with the
model's reply a copy of A's own model reply (step 5) and the level's write never answered; agy is never started.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from test_chat_agy import HYDROGEN, AgySession, _prompt_steps, _prompt_text, _steps
from test_chat_agy_review import NEON, _answer_as, _level_ask
from test_chat_agy_sessions import S1, _ask
from test_chat_codex import until

from agent_bridge.chat.agy import ENDED_UNCONFIRMED
from agent_bridge.chat.contract import CallFailed, SessionEnded, StateChanged


def _model_ask(value: str) -> dict[str, Any]:
    return _ask(50, "session/set_config_option", {"sessionId": S1, "configId": "model", "value": value})


async def _closed_after_model_reply(tmp_path: Path, asked: tuple[str, str], **current: str) -> list[Any]:
    model, effort = asked
    steps = _steps("new_session")
    assert steps[5]["msg"]["id"] == 3
    steps = steps[:19] + [_model_ask(model), _answer_as(steps[5], 50, **current), _level_ask(52, S1, effort)]
    s = AgySession(tmp_path, steps)
    await s.ready()
    await s.turn(_prompt_text(steps, _prompt_steps(steps)[0]))
    before = len(s.events)
    await s.orch.set_model(model, effort)
    await until(lambda: len(s.params("session/set_config_option")) == 4)  # the start's two, the model, the level
    await s.close()
    assert s.records("mismatch") == []
    return [e for e in s.events[before:] if isinstance(e, (StateChanged, CallFailed, SessionEnded))]


async def test_a_close_after_the_model_reply_made_its_state_changed_adds_no_call_failed(tmp_path: Path) -> None:
    """`set_model(Neon, "low")`: the model's reply is Neon at high, the level low is written and never answered."""
    seen = await _closed_after_model_reply(tmp_path, (NEON, "low"), model=NEON)
    assert seen[:-1] == [StateChanged(model=NEON, effort="high")] and isinstance(seen[-1], SessionEnded)


async def test_a_close_after_a_model_reply_that_changed_nothing_says_the_level_is_not_confirmed(
        tmp_path: Path) -> None:
    """`set_model(Hydrogen, "medium")` with A at Hydrogen low: the model's reply changes nothing, the level medium is
    written and never answered."""
    seen = await _closed_after_model_reply(tmp_path, (HYDROGEN, "medium"), model=HYDROGEN,
                                            thought_level="low")
    assert seen[:-1] == [CallFailed("set_model", ENDED_UNCONFIRMED.format(what="thinking level"))]
    assert isinstance(seen[-1], SessionEnded)

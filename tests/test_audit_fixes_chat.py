"""Fixes from the audit of main at 7feeac6, in abc: the handover says when its "last reply" is not the latest."""

from __future__ import annotations

from pathlib import Path

import pytest
from test_chat_fresh_start import (ASK, GOAL, S1, S2, SIZE, _ready, _scripted_window, cold, fresh_rows,  # noqa: F401
                                   notices, project, seed_record, started, state, wait_until)

from agent_bridge.chat import handover, record
from agent_bridge.chat.contract import SessionEnded, TurnStarted
from agent_bridge.chat.scripted import ScriptedOrchestrator

# --- L-282 ---


def test_the_handover_says_when_later_messages_have_no_reply_on_record(state: Path, project: Path) -> None:
    kept = [record.Entry("owner", GOAL, "owner", turn=1, ts=1.0),
            record.Entry("reply", "The reply that was kept.", "model", turn=1, ts=2.0)]
    conv = seed_record(state, project, entries=kept)
    whole = handover.handover_text(state, conv)
    assert whole is not None and handover.LAST_REPLY + "\nThe reply that was kept." in whole
    assert handover.LAST_REPLY_OLD.split("{")[0] not in whole
    # two later turns of which only the owner's message was kept, as after a tool whose work is not recorded
    later = [record.Entry("owner", "second message", "owner", turn=2, ts=3.0),
             record.Entry("owner", "third message", "owner", turn=3, ts=4.0)]
    assert seed_record(state, project, entries=later) == conv
    text = handover.handover_text(state, conv)
    assert text is not None
    assert handover.LAST_REPLY_OLD.format(count=2) + "\nThe reply that was kept." in text
    assert handover.LAST_REPLY + "\n" not in text


# --- L-283 ---


async def test_a_session_that_ends_while_the_message_is_held_for_a_late_clear_gets_no_handover_and_no_fresh_start(
        state: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seed_record(state, project)
    cold(state)
    monkeypatch.setattr(handover, "CLEAR_WAIT_SECONDS", 0.2)
    # the new session is named, then the session ends before the clear's turn does
    clear = [TurnStarted("c"), _ready(S2, project), SessionEnded("crashed", exit_code=3, error="the agent died")]
    orch = ScriptedOrchestrator(_ready(S1, project), [clear], delay=0.3)
    app = _scripted_window(orch, project, state)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await app.submit(ASK)
        await wait_until(pilot, lambda: app.ended and app._fresh is None and not app.busy)
        sent = [call.args[0] for call in orch.called("send")]
        assert sent[0] == handover.CLEAR and not any(text.startswith(handover.HEAD) for text in sent)
        assert not any("handover" in text and "set aside" in text for text in notices(app))
        assert not any(text.startswith(handover.NO_CLEAR.split("{")[0]) for text in notices(app))
    assert fresh_rows(state) == []

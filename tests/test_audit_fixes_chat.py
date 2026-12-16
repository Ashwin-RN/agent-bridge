"""Fixes from the audit of main at 7feeac6, in abc: the handover says when its "last reply" is not the latest."""

from __future__ import annotations

from pathlib import Path

from test_chat_fresh_start import GOAL, project, seed_record, state  # noqa: F401

from agent_bridge.chat import handover, record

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

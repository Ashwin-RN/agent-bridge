"""A conversation started again from a handover: each later message of the owner's goes with what matches it of the
part set aside (`handover.earlier`), found by abc and not left to the model."""

from __future__ import annotations

import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_bridge.chat import handing, handover, record, trace
from test_chat_fresh_start import S1, S2, StandIn, _print, project, seed_counts, seed_record, settle_record, state  # noqa: F401

FIXED = ("Two bugs, one line changed in each of two files. " + "Nothing in the tests was touched. " * 40
         + "In src/types.py the word on was missing; in src/utils.py the length left out the suffix.")
ASKS = ("Answer from our conversation only, without running anything: in the turn where you fixed the failing tests, "
        "which files did you change?")


def long_talk() -> list[record.Entry]:
    """A fix in turn 2, then enough turns that the handover holds nothing of it."""
    talk = [record.Entry("owner", "Read the whole library first.", "owner", turn=1, ts=1.0),
            record.Entry("owner", "Some tests fail. Fix the failing tests and say which files you changed.", "owner",
                         turn=2, ts=2.0),
            record.Entry("reply", FIXED, "model", turn=2, ts=3.0)]
    for n in range(3, 9):
        talk += [record.Entry("owner", f"Write chapter {n} of the manual.", "owner", turn=n, ts=2.0 * n),
                 record.Entry("reply", f"Chapter {n} is written.", "model", turn=n, ts=2.0 * n + 1)]
    return talk


def test_a_question_about_an_early_turn_goes_with_that_turn_though_the_handover_left_it_out(
        state: Path, project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    seed_record(state, project, entries=long_talk())
    seed_counts(state, calls=handover.WARM_CALLS, context=20_000 + handover.WARM_ABOVE, start=20_000,
                last_call=time.time() - 30)
    stand_in = StandIn(tmp_path)
    assert _print(monkeypatch, stand_in, "--fresh-start", "warm", "-p", "-r", S1, "Write chapter nine now") == 0
    settle_record(state)
    assert _print(monkeypatch, stand_in, "--fresh-start", "warm", "-p", "-r", S2, ASKS) == 0  # a process of its own
    first, asked = stand_in.messages()
    assert first.startswith(handover.HEAD) and FIXED not in first
    assert asked.startswith(handover.EARLIER) and FIXED in asked
    assert asked.endswith(f"{handover.OWNER_MARK}\n{ASKS}")


def test_a_session_the_owner_cleared_gets_the_message_alone(
        state: Path, project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    conversation = seed_record(state, project, entries=long_talk())
    assert record.join_conversation(state, S2, conversation, route="claude", model="m")  # as after their `/clear`
    stand_in = StandIn(tmp_path)
    assert _print(monkeypatch, stand_in, "-p", "-r", S2, ASKS) == 0
    assert stand_in.messages() == [ASKS]


async def test_the_window_gives_each_thing_once_and_nothing_for_a_short_message(
        state: Path, project: Path) -> None:  # noqa: F811
    conversation = seed_record(state, project, entries=long_talk())
    assert record.join_conversation(state, S2, conversation, route="claude", model="m")
    assert trace.write(state, [trace.Row("mechanism", "fresh_start", {"context": 1, "handover": 1}, session_id=S2,
                                         route="claude", ts=time.time())])
    at = SimpleNamespace(state_dir=state)
    agent = SimpleNamespace(ready=SimpleNamespace(session_id=S2), record=at, trace=at, given=None, asked=None)
    assert FIXED in await handing.with_earlier(agent, ASKS)
    again = await handing.with_earlier(agent, ASKS)
    assert FIXED not in again and again.endswith(ASKS)  # it is in the session already
    assert await handing.with_earlier(agent, "Write the manual") == "Write the manual"
    agent.ready.session_id = S1  # another session of the window's, with nothing set aside
    assert await handing.with_earlier(agent, ASKS) == ASKS

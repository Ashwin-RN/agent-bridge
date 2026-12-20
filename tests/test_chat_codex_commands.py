"""abc's own commands on Codex (`/compact`, `/rename`), played against captured sessions.

`compact`, `compact_busy` and `rename` are sanitised captures of Codex 0.172.0. Each test drives the adapter as
the screen does (`run_command(name, argument)`) and checks the events it sends and what it wrote. Where the
adapter's calls differ from a capture's, the step list is cut or composed from recorded pieces, and the test's
docstring says so. The stand-in matches the adapter's lines by method only, so a capture made with other texts
plays the same way.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest
from test_chat_codex import MARK, THREAD, Session, _activity, _at, _marked, _method, _of, _steps
from test_chat_codex_mode_holds import _startup
from test_chat_codex_resume import _reply, _resume_steps, _settled
from test_chat_codex_sessions import Switch

from agent_bridge.chat import codex as codex_adapter
from agent_bridge.chat.codex import (
    COMMANDS,
    COMPACT,
    COMPACT_WAIT,
    COMPACTING,
    NAME_NOW,
    NAMED,
    NO_NAME,
    RENAME,
    RENAME_REFUSED,
    RENAME_UNCONFIRMED,
)
from agent_bridge.chat.contract import (
    Activity,
    Busy,
    CallFailed,
    Notice,
    SessionReady,
    SteerReturned,
    TurnEnded,
    TurnStarted,
    Unsupported,
    UsageUpdated,
)

WORD = "Remember the word marigold. Reply with the single word noted. Use no tools."
ECHO = "Run the shell command `echo two` exactly once, then reply with the single word beta."
RECALL = "Which word did I ask you to remember? Reply with only that word. Use no tools."


def _methods(s: Session) -> list[str]:
    return [m.get("method") for m in s.written() if m.get("method")]


def _first_turn_only(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """`steps` up to and with the first `turn/completed`."""
    return steps[: _at(steps, _method("turn/completed")) + 1]


async def _two_turns(s: Session) -> None:
    await s.ready()
    for text in (WORD, ECHO):
        end = await s.turn(text)
        assert end[-1].status == "completed"


# --- /compact ---------------------------------------------------------------------------------------


async def test_compact_when_idle_writes_the_call_and_its_turn_is_one_abc_turn_with_two_lines_and_usage(
        tmp_path: Path) -> None:
    """`compact`: two turns, `/compact`, the compaction turn Codex runs, then a turn that recalls the word."""
    s = Session(tmp_path, "compact")
    await _two_turns(s)
    await s.orch.run_command("compact", "")
    with pytest.raises(Busy):
        await s.orch.send("too soon")  # the abc turn is open from the moment the call returns
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert s.params(COMPACT) == [{"threadId": THREAD}]
    assert isinstance(events[0], TurnStarted) and events[0] == TurnStarted("t3", "user")
    notices = [e.text for e in _activity(events, "notice")]
    assert notices == [COMPACTING, "Codex compacted the conversation."]
    assert [e.event.kind for e in events if isinstance(e, Activity)] == ["notice", "notice"]
    usage = [u for u in _of(events, UsageUpdated) if u.context_used is not None]
    assert usage and usage[-1].context_used == 22345
    end = events[-1]
    assert (end.turn_id, end.status, end.error) == ("t3", "completed", None)
    assert end.usage and end.usage["totalTokens"] == 22345 and end.duration_s == 3.183
    assert len(_of(events, TurnStarted)) == 1 and len(_of(events, TurnEnded)) == 1

    turn = await s.turn(RECALL)
    assert turn[-1].status == "completed" and _activity(turn, "message")[-1].text == "marigold"
    assert _methods(s)[-3:] == ["turn/start", COMPACT, "turn/start"]
    assert s.records("mismatch") == []
    await s.close()


async def test_compact_while_a_turn_runs_writes_nothing_and_says_to_wait(tmp_path: Path) -> None:
    """`compact` cut after its first turn: `/compact` is asked for while that turn runs."""
    s = Session(tmp_path, _first_turn_only(_steps("compact")))
    await s.ready()
    await s.orch.send(WORD)
    with pytest.raises(Busy, match="Wait for it to end") as refused:
        await s.orch.run_command("compact", "")
    assert str(refused.value) == COMPACT_WAIT
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert events[-1].status == "completed"  # the turn ran on, not interrupted
    assert COMPACT not in _methods(s) and COMPACT not in [m.get("method") for d, m in s.wire if d == "out"]
    assert not _activity(events, "notice")
    assert s.records("mismatch") == []
    await s.close()


async def test_a_message_sent_during_the_compaction_is_not_written_into_it_and_comes_back_to_go_next(
        tmp_path: Path) -> None:
    """`compact`: a message steered right after `/compact` comes back `no_turn` and nothing is written for it;
    sent after the compaction turn ends, it is the next turn."""
    s = Session(tmp_path, "compact")
    await _two_turns(s)
    await s.orch.run_command("compact", "")
    await s.orch.steer("m1", RECALL)
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert SteerReturned("m1", "no_turn") in events
    assert events.index(SteerReturned("m1", "no_turn")) < len(events) - 1  # before the compaction's end
    assert "turn/steer" not in _methods(s)
    assert events[-1].status == "completed"
    turn = await s.turn(RECALL)
    assert s.params("turn/start")[-1]["input"] == [{"type": "text", "text": RECALL}]
    assert turn[-1].status == "completed"
    assert s.records("mismatch") == []
    await s.close()


async def test_compact_before_any_turn_runs_the_compaction_turn(tmp_path: Path) -> None:
    """`compact_busy` cut after its first compaction (fact 2: a thread with no turn yet compacts too)."""
    steps = _steps("compact_busy")
    s = Session(tmp_path, steps[: _at(steps, _method("turn/completed")) + 1])
    await s.ready()
    await s.orch.run_command("compact", "")
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert s.params(COMPACT) == [{"threadId": THREAD}]
    assert [e.text for e in _activity(events, "notice")] == [COMPACTING, "Codex compacted the conversation."]
    assert events[-1].status == "completed"
    await s.close()


async def test_a_command_codex_does_not_have_raises_and_writes_nothing(tmp_path: Path) -> None:
    s = Session(tmp_path, "rename")
    ready = await s.ready()
    assert ready.capabilities.run_command and ready.slash_commands == COMMANDS
    assert [c.name for c in COMMANDS] == ["compact", "rename", "review"]
    with pytest.raises(Unsupported):
        await s.orch.run_command("no-such-command", "")
    assert _methods(s) == ["initialize", "initialized", "account/read", "model/list", "thread/start"]
    await s.close()


# --- /rename ----------------------------------------------------------------------------------------


async def test_rename_writes_the_call_sends_session_ready_with_the_name_then_one_line(tmp_path: Path) -> None:
    """`rename`: the first `thread/name/set`, answered `{}`."""
    s = Session(tmp_path, "rename")
    ready = await s.ready()
    assert ready.name is None
    await s.orch.run_command("rename", " river notes ")
    events = await s.until(lambda e: isinstance(e, Notice))
    assert s.params(RENAME) == [{"threadId": THREAD, "name": "river notes"}]
    again = _of(events, SessionReady)
    assert len(again) == 1 and again[0].name == "river notes"
    assert (again[0].session_id, again[0].model, again[0].slash_commands) == (THREAD, ready.model, COMMANDS)
    assert events[-1] == Notice(NAMED.format(name="river notes")) and events[-1].command == "rename"
    assert events.index(again[0]) < len(events) - 1  # the facts first, then the line
    assert not _of(events, CallFailed)
    await s.close()


async def test_rename_with_nothing_typed_says_the_name_and_how_to_set_one_and_writes_nothing(
        tmp_path: Path) -> None:
    """`rename`: `/rename` alone before and after the first recorded rename."""
    s = Session(tmp_path, "rename")
    await s.ready()
    await s.orch.run_command("rename", "")
    first = await s.until(lambda e: isinstance(e, Notice))
    assert first[-1] == Notice(NO_NAME) and first[-1].command == "rename"
    assert RENAME not in _methods(s)
    await s.orch.run_command("rename", "river notes")
    await s.until(lambda e: isinstance(e, Notice))
    await s.orch.run_command("rename", "")
    after = await s.until(lambda e: isinstance(e, Notice))
    assert after[-1] == Notice(NAME_NOW.format(name="river notes"))
    assert not _of(after, SessionReady)
    assert len(s.params(RENAME)) == 1
    await s.close()


async def test_a_name_of_spaces_is_sent_empty_and_codex_refusal_is_one_line(tmp_path: Path) -> None:
    """`rename`: a name, then the screen's `/rename` followed by spaces (the argument the screen passes is the
    spaces after the first), refused as recorded."""
    s = Session(tmp_path, "rename")
    await s.ready()
    await s.orch.run_command("rename", "river notes")
    await s.until(lambda e: isinstance(e, Notice))
    await s.orch.run_command("rename", "   ")
    events = await s.until(lambda e: isinstance(e, (CallFailed, Notice)))
    assert s.params(RENAME)[-1] == {"threadId": THREAD, "name": ""}
    assert events[-1] == CallFailed("run_command", RENAME_REFUSED.format(message="thread name must not be empty"))
    assert not _of(events, SessionReady)  # the name is still the one before
    await s.orch.run_command("rename", "")
    still = await s.until(lambda e: isinstance(e, Notice))
    assert still[-1] == Notice(NAME_NOW.format(name="river notes"))
    await s.close()


async def test_a_reopened_session_has_its_name_from_the_resume_reply(tmp_path: Path) -> None:
    """Composed: `resume` with the name `river notes` in its `thread/resume` reply, where every recorded reply
    has `name: null` (fact 4 says the name is there once set)."""
    steps = copy.deepcopy(_resume_steps(tmp_path))
    _reply(steps, "thread/resume")["msg"]["result"]["thread"]["name"] = "river notes"
    s = Session(tmp_path, steps)
    ready = await s.ready(resume=THREAD)
    assert ready.name == "river notes"
    await _settled(s)
    await s.orch.run_command("rename", "")
    said = await s.until(lambda e: isinstance(e, Notice))
    assert said[-1] == Notice(NAME_NOW.format(name="river notes"))
    await s.close()


def _out(rid: int, method: str) -> dict[str, Any]:
    return {"dir": "out", "msg": {"id": rid, "method": method, "params": {}}}


def _in(msg: dict[str, Any]) -> dict[str, Any]:
    return {"dir": "in", "msg": msg}


@pytest.fixture
def short_holds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(codex_adapter, "HOLD_SECONDS", 1.0, raising=False)


async def test_a_rename_answered_after_its_bound_is_not_confirmed_then_shows_the_name_with_no_second_outcome(
        tmp_path: Path, short_holds: None) -> None:
    """`switch`'s start-up; `thread/name/set` answered `{}` only after its bound (made up)."""
    s = Session(tmp_path, _startup(Switch().start) + [_out(960, RENAME), {"dir": "sleep", "s": 1.6},
                                                     _in({"id": 960, "result": {}}), MARK])
    await s.ready()
    await s.orch.run_command("rename", "river")
    got = await s.until(_marked, timeout=5)
    assert _of(s.events, CallFailed) == [CallFailed("run_command", RENAME_UNCONFIRMED.format(name="river"))]
    late = [e for e in got if isinstance(e, SessionReady)]
    assert late and late[-1].name == "river"
    assert not [e for e in s.events if isinstance(e, Notice) and e.command == "rename"]
    await s.close()

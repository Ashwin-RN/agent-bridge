"""Three things the commands allow, each played from its own capture of Codex 0.172.0, and two histories drawn.

`compact_stop`: a compaction stopped as soon as Codex reported its turn started. `rename_busy`: a name set while a
long reply streamed. `resume_named`: the session `rename_busy` named, reopened in a new process the way abc does
it (read, resume, one page of history). The stand-in matches the adapter's lines by method only. No test sleeps
for a fixed time: each waits on a condition.
"""

from __future__ import annotations

import copy
import sys
from pathlib import Path
from typing import Any

import pytest
from test_chat_codex import THREAD, Session, _activity, _of, _steps
from test_chat_codex_resume import _here, _settled

from agent_bridge.chat.codex import COMPACT, COMPACTING, NAME_NOW, NAMED, RENAME
from agent_bridge.chat.codex_review import GIT_SLOW
from agent_bridge.chat.codex_review import check as review_check
from agent_bridge.chat.contract import (Activity, Notice, SessionHistory, SessionReady, TurnEnded, TurnStarted,
    UserMessage)

WORD = "Remember the word marigold. Reply with the single word noted. Use no tools."
RECALL = "Which word did I ask you to remember? Reply with only that word. Use no tools."
LIST = "Write a numbered list of 40 short facts about rivers, one per line. Use no tools."
COMPACTION_TURN = "00000000-0000-7000-8000-000000000005"  # Codex's id for the compaction turn in `compact_stop`


@pytest.fixture(autouse=True)
def _state_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    state = tmp_path / "state"
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(state))
    return state


# --- the adapter ------------------------------------------------------------------------------------


async def test_stop_as_a_compaction_starts_ends_its_turn_interrupted_and_the_next_turn_runs(tmp_path: Path) -> None:
    """`compact_stop`: Stop is asked for before Codex has named the compaction turn, so `turn/interrupt` goes out
    when `turn/started` names it. Codex ends that turn `interrupted` with no compaction item; the conversation
    is still whole, and the next turn recalls the word."""
    s = Session(tmp_path, "compact_stop")
    await s.ready()
    assert (await s.turn(WORD))[-1].status == "completed"
    await s.orch.run_command("compact", "")
    await s.orch.interrupt()
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert events[0] == TurnStarted("t2", "user")
    assert [e.text for e in _activity(events, "notice")] == [COMPACTING]  # never the line that it was compacted
    assert (events[-1].turn_id, events[-1].status, events[-1].error) == ("t2", "interrupted", None)
    assert s.params(COMPACT) == [{"threadId": THREAD}]
    assert s.params("turn/interrupt") == [{"threadId": THREAD, "turnId": COMPACTION_TURN}]
    turn = await s.turn(RECALL)
    assert turn[-1].status == "completed" and _activity(turn, "message")[-1].text == "marigold"
    assert s.records("mismatch") == []
    await s.close()


async def test_rename_while_a_turn_runs_names_the_session_and_the_turn_completes(tmp_path: Path) -> None:
    """`rename_busy`: `thread/name/set` written while the reply streams. Codex answers `{}`, the turn goes on to
    complete, and the name comes in a repeated `SessionReady` before the line that says it."""
    s = Session(tmp_path, "rename_busy")
    await s.ready()
    await s.orch.send(LIST)
    await s.until(lambda e: isinstance(e, Activity) and e.event.kind == "message_delta")
    await s.orch.run_command("rename", "named while busy")
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert s.params(RENAME) == [{"threadId": THREAD, "name": "named while busy"}]
    again = [e for e in _of(events, SessionReady) if e.name == "named while busy"]
    said = Notice(NAMED.format(name="named while busy"))
    assert len(again) == 1 and said in events and events.index(again[0]) < events.index(said)
    assert events[-1].status == "completed"  # the turn ran on
    assert _activity(events, "message")[-1].text.startswith("1. Rivers flow downhill")
    assert "turn/interrupt" not in [m.get("method") for m in s.written()]
    assert s.records("mismatch") == []
    await s.close()


async def test_a_reopened_session_has_the_name_codex_gives_in_its_resume_reply(tmp_path: Path) -> None:
    """`resume_named`, as recorded: the `thread/resume` reply carries the name the session was given earlier."""
    s = Session(tmp_path, _here(_steps("resume_named"), tmp_path))
    first = await s.ready(resume=THREAD)
    assert (first.session_id, first.name) == (THREAD, "named while busy")
    settled = await _settled(s)
    history = _of(settled, SessionHistory)
    assert len(history) == 1 and isinstance(history[0].turns[0].entries[0], UserMessage)
    await s.orch.run_command("rename", "")
    said = await s.until(lambda e: isinstance(e, Notice) and "named" in e.text)
    assert said[-1] == Notice(NAME_NOW.format(name="named while busy"))
    assert RENAME not in [m.get("method") for m in s.written()]
    assert s.records("mismatch") == []
    await s.close()


# --- the check before a review -----------------------------------------------------------------------

_GIT_STANDIN = """import sys, time
args = sys.argv[1:]
if "status" in args or "--verify" in args:
    time.sleep(60)
print("true")
"""


async def test_a_folder_too_large_to_list_in_time_does_not_hold_back_a_review_but_a_slow_branch_check_does(
        tmp_path: Path) -> None:
    """A stand-in for git that says the folder is a work tree at once and then does not answer. Listing what is
    uncommitted only saves a turn, so `/review` may start (None); a branch not checked in time is still refused."""
    script = tmp_path / "git_standin.py"
    script.write_text(_GIT_STANDIN, encoding="utf-8")
    git = [sys.executable, str(script)]
    assert await review_check(str(tmp_path), "", git=git, seconds=2.0) is None
    assert await review_check(str(tmp_path), "main", git=git, seconds=2.0) == GIT_SLOW.format(seconds=2.0)


# --- histories on the screen ------------------------------------------------------------------------


def _recorded_page(name: str, oldest_first: bool = True) -> dict[str, Any]:
    """The `thread/turns/list` reply recorded in the fixture. Most captures of this file asked for it oldest
    first (`sortDirection: "asc"`); abc asks for the newest first, so such a page is put in that order here.
    `oldest_first` is false for a capture that asked as abc does."""
    steps = _steps(name)
    call = next(s["msg"]["id"] for s in steps if s["dir"] == "out" and s["msg"].get("method") == "thread/turns/list")
    reply = next(s["msg"] for s in steps if s["dir"] == "in" and s["msg"].get("id") == call and "method" not in s["msg"])
    result = copy.deepcopy(reply["result"])
    if oldest_first:
        result["data"].reverse()
    return result

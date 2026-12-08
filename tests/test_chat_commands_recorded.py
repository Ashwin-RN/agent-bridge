"""Three things the commands allow, each played from its own capture of Codex 0.172.0, and two histories drawn.

`compact_stop`: a compaction stopped as soon as Codex reported its turn started. `rename_busy`: a name set while a
long reply streamed. `resume_named`: the session `rename_busy` named, reopened in a new process the way abc does
it (read, resume, one page of history). The stand-in matches the adapter's lines by method only. No test sleeps
for a fixed time: each waits on a condition.
"""

from __future__ import annotations

import copy
import json
import sys
from pathlib import Path
from typing import Any

import pytest
from test_chat_app import CAPS, SIZE, ready, rows, started, wait_until
from test_chat_codex import THREAD, Session, _activity, _of, _steps
from test_chat_codex_resume import _here, _settled

from agent_bridge.chat.app import HISTORY_END, PAST_INTERRUPTED, ChatApp
from agent_bridge.chat.codex import COMPACT, COMPACTING, NAME_NOW, NAMED, RENAME
from agent_bridge.chat.codex_review import GIT_SLOW
from agent_bridge.chat.codex_review import check as review_check
from agent_bridge.chat.codex_history import COMPACTED, HISTORY_ENTRIES, STEPS_LEFT_OUT, history_event
from agent_bridge.chat.contract import (
    Activity,
    Notice,
    SessionHistory,
    SessionOptions,
    SessionReady,
    TurnEnded,
    TurnStarted,
    UserMessage,
)
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.chat.transcript import AssistantRow, DimRow, NoticeRow, StepRow, UserRow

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


def _notices(app: ChatApp) -> list[str]:
    return [str(row.render()).strip().lstrip("⎿").strip() for row in rows(app, NoticeRow)]


async def _draw(app: ChatApp, pilot: Any) -> None:
    await started(pilot, app)
    await wait_until(pilot, lambda: any(isinstance(r, DimRow) and r.text == HISTORY_END for r in app.transcript.rows()),
                     timeout=60.0)


@pytest.mark.parametrize(("name", "line"), [("compact", COMPACTED), ("compact_stop", PAST_INTERRUPTED)])
async def test_a_compaction_in_a_recorded_history_is_one_line_between_its_turns(name: str, line: str) -> None:
    """`compact`: the compaction turn is the line that the conversation was compacted. `compact_stop`: the
    stopped compaction left an empty interrupted turn, drawn as the one line a stopped turn gets."""
    history = history_event(_recorded_page(name))
    assert history is not None and not history.older
    users = [e.text for turn in history.turns for e in turn.entries if isinstance(e, UserMessage)]
    assert users[0] == WORD and users[-1] == RECALL  # oldest first
    app = ChatApp(ScriptedOrchestrator(ready(CAPS), [], history=history), SessionOptions(cwd="/work", resume="s1"),
                  tick=0.02)
    async with app.run_test(size=SIZE) as pilot:
        await _draw(app, pilot)
        assert [row.text for row in rows(app, UserRow)] == users
        assert [row.text for row in rows(app, AssistantRow)][-1] == "marigold"
        assert sum(1 for text in _notices(app) if text.endswith(line)) == 1
        order = [r for r in app.transcript.rows() if isinstance(r, (UserRow, NoticeRow))]
        marked = next(i for i, r in enumerate(order) if isinstance(r, NoticeRow)
                      and str(r.render()).strip().endswith(line))
        assert isinstance(order[marked + 1], UserRow) and order[marked + 1].text == RECALL  # before the last turn
        assert not app.busy and app.approvals == []


async def test_a_turn_too_long_to_show_is_drawn_with_its_message_the_count_line_and_its_newest_steps() -> None:
    """Composed: one turn of the user message recorded in `compact` and its recorded command item 250 times over
    (each with an id of its own). The screen draws the message, the line with the count, and the newest steps."""
    page = _recorded_page("compact")
    turn = next(t for t in page["data"] if any(i["type"] == "commandExecution" for i in t["items"]))
    user = next(i for i in turn["items"] if i["type"] == "userMessage")
    command = next(i for i in turn["items"] if i["type"] == "commandExecution")
    many = []
    for n in range(250):
        item = json.loads(json.dumps(command))
        item["id"] = f"exec-{n}"
        many.append(item)
    history = history_event({"data": [{**turn, "items": [user, *many]}], "nextCursor": None})
    assert history is not None and len(history.turns) == 1 and len(history.turns[0].entries) == HISTORY_ENTRIES + 1
    app = ChatApp(ScriptedOrchestrator(ready(CAPS), [], history=history), SessionOptions(cwd="/work", resume="s1"),
                  tick=0.02)
    async with app.run_test(size=SIZE) as pilot:
        await _draw(app, pilot)
        assert [row.text for row in rows(app, UserRow)] == [user["content"][0]["text"]]
        assert STEPS_LEFT_OUT.format(count=51) in _notices(app)
        steps = rows(app, StepRow)
        assert len(steps) == HISTORY_ENTRIES - 1 and all(step.state != "running" for step in steps)
        order = [r for r in app.transcript.rows() if isinstance(r, (UserRow, NoticeRow, StepRow))]
        assert isinstance(order[0], UserRow) and isinstance(order[1], NoticeRow) and isinstance(order[2], StepRow)


@pytest.mark.parametrize("name", ["review", "review_stop", "resume_review_stopped"])
async def test_a_review_in_a_recorded_history_is_drawn_as_one_turn_and_never_as_a_message_of_the_user(name: str) -> None:
    """`review`: a completed review's two saved turns are one past turn on the screen, with its line, its two
    steps and its text once, and no "Interrupted". `review_stop` (its history was recorded in the summary view,
    which leaves the steps out): the stopped review is one past turn marked as stopped once.
    `resume_review_stopped`: another stopped review, its session reopened the way abc does it and its history
    asked for as abc asks (newest first, the full view); Codex saved no step for the command it ended."""
    page = _recorded_page(name, oldest_first=name != "resume_review_stopped")
    prompts = [item["content"][0]["text"] for turn in page["data"] for item in turn["items"]
               if item["type"] == "userMessage" and turn["rootTurnId"] != turn["id"]]
    assert len(prompts) == 1  # the prompt Codex wrote itself (the instructions given, in `review_stop`)
    history = history_event(page)
    assert history is not None and len(history.turns) == 3  # the turn before, the review, the turn after
    app = ChatApp(ScriptedOrchestrator(ready(CAPS), [], history=history), SessionOptions(cwd="/work", resume="s1"),
                  tick=0.02)
    async with app.run_test(size=SIZE) as pilot:
        await _draw(app, pilot)
        users = [row.text for row in rows(app, UserRow)]
        assert len(users) == 2 and prompts[0] not in users
        assert sum(1 for text in _notices(app) if text.startswith("You ran /review")) == 1
        stopped = sum(1 for text in _notices(app) if text.endswith(PAST_INTERRUPTED))
        replies = [row.text for row in rows(app, AssistantRow)]
        if name == "review":
            assert stopped == 0 and len(rows(app, StepRow)) == 2
            assert sum(1 for text in replies if text.startswith("The patch changes addition to subtraction")) == 1
        else:
            assert stopped == 1 and rows(app, StepRow) == []
            assert sum(1 for text in replies if text.startswith("Review was interrupted.")) == 1

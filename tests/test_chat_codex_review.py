"""`/review` on Codex, played against captured sessions, and drawn on the screen.

`review`, `review_stop` and `review_edges` are sanitised captures of Codex 0.172.0. The stand-in matches the
adapter's lines by method only, so a capture made with another target plays the same way; where a test plays a
step list cut or composed from recorded pieces, its docstring says so. The session's folder is a Git repository
made with `git` under `tmp_path` (the stand-in's own files sit beside it, outside the repository), and the made-up
identity of its one commit is passed on the command line. No test sleeps for a fixed time: each waits on a
condition.
"""

from __future__ import annotations

import asyncio
import copy
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from test_chat_app import CAPS, SIZE, plain, ready, rows, started, wait_until
from test_chat_codex import THREAD, Session, _activity, _at, _method, _of, _steps
from test_chat_commands_recorded import _draw, _recorded_page

from agent_bridge.chat.app import PAST_INTERRUPTED, ChatApp
from agent_bridge.chat.codex import COMMANDS
from agent_bridge.chat.codex_history import REVIEW_RAN, REVIEW_RAN_BARE, history_event
from agent_bridge.chat.codex_review import (
    GIT_MISSING,
    GIT_SLOW,
    NO_BRANCH,
    NOT_GIT,
    NOTHING,
    OPTION_LIKE,
    REVIEW,
    REVIEW_REFUSED,
    REVIEW_WAIT,
    REVIEWING,
    REVIEWING_BRANCH,
)
from agent_bridge.chat.contract import (
    Activity,
    ApprovalRequested,
    Busy,
    CallFailed,
    Notice,
    SessionOptions,
    SteerDelivered,
    SteerReturned,
    TurnEnded,
    TurnStarted,
    UserMessage,
)
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.chat.transcript import AssistantRow, ErrorRow, NoticeRow, StepRow, UserRow

READY = "Reply with the single word ready. Use no tools."
AFTER = "In one short sentence, what did the review you just ran find? Use no tools."
REVIEW_TEXT_START = "The patch changes addition to subtraction"
CODEX_PROMPT = "Review the current code changes (staged, unstaged, and untracked files) and provide prioritized findings."
REVIEW_TURN = "00000000-0000-7000-8000-000000000005"  # R: the id the `review/start` reply gives
STARTED_TURN = "00000000-0000-7000-8000-000000000007"  # S: the id `turn/started` names
STOPPED = "Review was interrupted. Please re-run /review and wait for it to complete."
FAILED_TO_OUTPUT = "Reviewer failed to output a response."
IDENTITY = ["-c", "user.name=Test Person", "-c", "user.email=test@example.invalid"]
HANDSHAKE = ["initialize", "initialized", "account/read", "model/list", "thread/start"]


@pytest.fixture(autouse=True)
def _state_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    state = tmp_path / "state"
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(state))
    return state


def _git(folder: Path, *args: str) -> None:
    subprocess.run(["git", *IDENTITY, *args], cwd=folder, check=True, capture_output=True)


def _repo(tmp_path: Path, *, change: bool = True, branch: str | None = None) -> Path:
    """A Git repository with one committed file, `branch` made at that commit, and the file changed (not staged)
    when `change`."""
    repo = tmp_path / "project"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    _git(repo, "add", "calc.py")
    _git(repo, "commit", "-q", "-m", "one file")
    if branch:
        _git(repo, "branch", branch)
    if change:
        (repo / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    return repo


def _methods(s: Session) -> list[str]:
    return [m.get("method") for m in s.written() if m.get("method")]


def _wrote(s: Session, method: str) -> list[dict[str, Any]]:
    """What the adapter wrote with `method`, from its own wire log (the stand-in may not have read it yet)."""
    return [m for d, m in s.wire if d == "out" and m.get("method") == method]


def _review_text(name: str = "review") -> str:
    steps = _steps(name)
    exited = steps[_at(steps, lambda m: m.get("method") == "item/completed"
                       and m["params"]["item"]["type"] == "exitedReviewMode")]
    return exited["msg"]["params"]["item"]["review"]


def _texts(events: list[Any]) -> list[str]:
    return [e.text or "" for e in _activity(events)]


async def _review(s: Session, argument: str = "") -> list[Any]:
    """Runs `/review` once the first recorded turn is over and gives its events up to `TurnEnded`."""
    assert (await s.turn(READY))[-1].status == "completed"
    await s.orch.run_command("review", argument)
    return await s.until(lambda e: isinstance(e, TurnEnded))


# --- the review turn --------------------------------------------------------------------------------


async def test_review_of_the_uncommitted_changes_is_one_turn_with_its_line_its_steps_and_the_text_once(
        tmp_path: Path) -> None:
    """`review`, as recorded: `review/start` with the uncommitted changes, the reviewer's two commands, the text
    sent twice by Codex (the exit item, then a message), an empty message started and never completed."""
    s = Session(tmp_path, "review")
    await s.ready(cwd=str(_repo(tmp_path)))
    events = await _review(s)
    assert s.params(REVIEW) == [{"threadId": THREAD, "target": {"type": "uncommittedChanges"}}]
    assert events[0] == TurnStarted("t2", "user")
    first = next(e for e in events if isinstance(e, Activity))
    assert (first.event.kind, first.event.text) == ("notice", REVIEWING)
    assert [e.text for e in _activity(events, "notice")] == [REVIEWING]
    assert [e.kind for e in _activity(events) if e.kind in ("command", "command_result")] == [
        "command", "command_result", "command", "command_result"]
    review = _review_text()
    assert review.startswith(REVIEW_TEXT_START)
    assert [e.text for e in _activity(events, "message")] == [review]  # once, and never the empty message
    assert sum(text == review for text in _texts(events)) == 1
    assert not any(CODEX_PROMPT in text for text in _texts(events))  # Codex's own prompt is not shown
    end = events[-1]
    assert (end.turn_id, end.status, end.error) == ("t2", "completed", None)
    assert len(_of(events, TurnStarted)) == 1 and not _of(events, CallFailed)
    assert "turn/interrupt" not in _methods(s) and "turn/steer" not in _methods(s)
    assert s.records("mismatch") == []
    await s.close()


async def test_review_against_a_branch_writes_the_base_branch_target_with_the_name_trimmed(tmp_path: Path) -> None:
    """Composed from `review_edges`: its first review and the `turn/interrupt` it recorded (refused; abc never
    sends it) are cut out, so its second review, of the changes against a branch, plays after the first turn.
    The branch exists in the folder made here."""
    steps = _steps("review_edges")
    first_review = _at(steps, _method(REVIEW))
    second_review = first_review + 1 + _at(steps[first_review + 1:], _method(REVIEW))
    refused = _at(steps, _method("turn/interrupt"))
    steps = steps[:first_review] + steps[second_review:refused] + steps[refused + 2:]
    s = Session(tmp_path, steps)
    await s.ready(cwd=str(_repo(tmp_path, branch="base")))
    events = await _review(s, "  base ")
    assert s.params(REVIEW) == [{"threadId": THREAD, "target": {"type": "baseBranch", "branch": "base"}}]
    assert [e.text for e in _activity(events, "notice")] == [REVIEWING_BRANCH.format(branch="base")]
    messages = [e.text for e in _activity(events, "message")]
    assert len(messages) == 1 and messages[0].startswith("Review blocked:")
    assert events[-1].status == "completed"
    assert s.records("mismatch") == []
    await s.close()


async def test_stop_names_the_turn_codex_started_and_the_review_ends_interrupted_with_codex_lines(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`review_stop`, recorded with a custom target (the stand-in matches by method): Stop once the reviewer's
    command has started. Then the recorded turn after it runs."""
    s = Session(tmp_path, "review_stop")
    await s.ready(cwd=str(_repo(tmp_path)))
    assert (await s.turn(READY))[-1].status == "completed"
    await s.orch.run_command("review", "")
    got = await s.until(lambda e: isinstance(e, Activity) and e.event.kind == "command")
    await s.orch.interrupt()
    events = got + await s.until(lambda e: isinstance(e, TurnEnded))
    assert s.params("turn/interrupt") == [{"threadId": THREAD, "turnId": STARTED_TURN}]  # S, never R
    assert [e.text for e in _activity(events, "notice")] == [REVIEWING, FAILED_TO_OUTPUT]
    assert [e.text for e in _activity(events, "message")] == [STOPPED]
    order = _texts(events)
    assert order.index(FAILED_TO_OUTPUT) < order.index(STOPPED)
    assert (events[-1].turn_id, events[-1].status) == ("t2", "interrupted")
    assert not any(m.startswith("thread/backgroundTerminals") for m in _methods(s))  # not recorded for a review
    after = await s.turn("Reply with the single word after. Use no tools.")
    assert after[-1].status == "completed" and _activity(after, "message")[-1].text == "after"
    assert s.records("mismatch") == []
    await s.close()


async def test_stop_asked_before_codex_names_its_turn_is_held_until_turn_started(tmp_path: Path) -> None:
    """`review_stop`: Stop right after `run_command` returns, before the `review/start` reply. `turn/interrupt`
    goes out once `turn/started` names S, never with the reply's R."""
    s = Session(tmp_path, "review_stop")
    await s.ready(cwd=str(_repo(tmp_path)))
    assert (await s.turn(READY))[-1].status == "completed"
    await s.orch.run_command("review", "")
    await s.orch.interrupt()
    assert _wrote(s, "turn/interrupt") == []  # nothing to name yet
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert [m["params"] for m in _wrote(s, "turn/interrupt")] == [{"threadId": THREAD, "turnId": STARTED_TURN}]
    started = next(i for i, (d, m) in enumerate(s.wire) if d == "in" and m.get("method") == "turn/started"
                   and m["params"]["turn"]["id"] == STARTED_TURN)
    asked = next(i for i, (d, m) in enumerate(s.wire) if d == "out" and m.get("method") == "turn/interrupt")
    assert started < asked
    assert events[-1].status == "interrupted"
    assert s.records("mismatch") == []
    await s.close()


async def test_an_error_reply_to_review_start_fails_the_turn_with_codex_message(tmp_path: Path) -> None:
    """Composed from `review`: the `review/start` reply swapped for an error, in the shape of Codex's recorded
    -32600 refusals, and the review's lines after it left out (a refusal of `review/start` was not recorded)."""
    steps = _steps("review")
    ask = _at(steps, _method(REVIEW))
    reply = copy.deepcopy(steps[ask + 1])
    reply["msg"] = {"id": steps[ask]["msg"]["id"], "error": {"code": -32600, "message": "review refused"}}
    s = Session(tmp_path, steps[:ask + 1] + [reply])
    await s.ready(cwd=str(_repo(tmp_path)))
    events = await _review(s)
    assert events[-1] == TurnEnded("t2", "failed", REVIEW_REFUSED.format(message="review refused"))
    await s.close()


# --- nothing written into a review ------------------------------------------------------------------


async def test_a_message_steered_into_a_review_comes_back_at_once_and_nothing_is_written(tmp_path: Path) -> None:
    """`review`: a steer right after `/review` is returned `no_turn` before the review ends, and `turn/steer` is
    never written (a message sent into a review was not recorded). The prompt Codex wrote is not counted as a
    steer's item either."""
    s = Session(tmp_path, "review")
    await s.ready(cwd=str(_repo(tmp_path)))
    assert (await s.turn(READY))[-1].status == "completed"
    await s.orch.run_command("review", "")
    await s.orch.steer("m1", "and look at the tests too")
    got = await s.until(lambda e: isinstance(e, Activity) and e.event.kind == "command")
    assert SteerReturned("m1", "no_turn") in got
    assert s.orch._steers._inputs == set() and s.orch._steers._items == set()  # the prompt item came, uncounted
    events = got + await s.until(lambda e: isinstance(e, TurnEnded))
    assert events.index(SteerReturned("m1", "no_turn")) < len(events) - 1
    assert _wrote(s, "turn/steer") == [] and events[-1].status == "completed"
    assert s.records("mismatch") == []
    await s.close()


def _review_with_an_approval() -> list[dict[str, Any]]:
    """Composed: `review`, with the command approval recorded in `decline_command` (its request, the decline
    written back, Codex's `serverRequest/resolved`) put after the reviewer's first command started, its turn and
    item ids moved to that command's. A review that asks was not recorded."""
    review = _steps("review")
    at = _at(review, lambda m: m.get("method") == "item/started"
             and m["params"]["item"]["type"] == "commandExecution")
    command = review[at]["msg"]["params"]
    asked = _steps("decline_command")
    request = _at(asked, _method("item/commandExecution/requestApproval"))
    steps = copy.deepcopy(asked[request: request + 3])
    steps[0]["msg"]["params"].update(turnId=command["turnId"], itemId=command["item"]["id"])
    steps[0]["msg"]["id"] = steps[1]["msg"]["id"] = 501
    steps[2]["msg"]["params"]["requestId"] = 501
    return review[: at + 1] + steps + review[at + 1:]


async def test_an_approval_in_a_review_offers_no_message_and_none_is_written(tmp_path: Path) -> None:
    s = Session(tmp_path, _review_with_an_approval())
    await s.ready(cwd=str(_repo(tmp_path)))
    assert (await s.turn(READY))[-1].status == "completed"
    await s.orch.run_command("review", "")
    asked = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    assert isinstance(asked, ApprovalRequested) and asked.can_add_message is False
    await s.orch.answer(asked.request_id, "deny", message="look at the tests too")
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert events[-1].status == "completed"
    assert [m.get("result") for m in s.written() if m.get("id") == 501 and "method" not in m] == [
        {"decision": "decline"}]
    assert _wrote(s, "turn/steer") == [] and not _of(events, CallFailed)
    assert s.records("mismatch") == []
    await s.close()


async def test_send_during_a_review_raises_busy(tmp_path: Path) -> None:
    s = Session(tmp_path, "review")
    await s.ready(cwd=str(_repo(tmp_path)))
    assert (await s.turn(READY))[-1].status == "completed"
    await s.orch.run_command("review", "")
    with pytest.raises(Busy):
        await s.orch.send("too soon")
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert events[-1].status == "completed" and _methods(s).count("turn/start") == 1
    await s.close()


async def test_review_while_a_turn_runs_writes_nothing_and_says_to_wait(tmp_path: Path) -> None:
    """`review` cut after its first turn: `/review` is asked for while that turn runs."""
    steps = _steps("review")
    s = Session(tmp_path, steps[: _at(steps, _method("turn/completed")) + 1])
    await s.ready(cwd=str(_repo(tmp_path)))
    await s.orch.send(READY)
    with pytest.raises(Busy) as refused:
        await s.orch.run_command("review", "")
    assert str(refused.value) == REVIEW_WAIT
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert events[-1].status == "completed"
    assert REVIEW not in [m.get("method") for d, m in s.wire if d == "out"]
    assert not _of(events, Notice) and len(_of(events, TurnStarted)) == 1
    await s.close()


async def test_a_turn_started_while_git_checks_is_kept_and_the_review_says_to_wait(tmp_path: Path) -> None:
    """`review` cut before its first turn's `turn/completed`, so that turn is still running when git answers:
    `/review` is asked for with no turn open, and while its check waits on git (the screen calls it from a
    worker) a message is sent. The message's turn is kept; the review writes nothing and says to wait."""
    steps = _steps("review")
    s = Session(tmp_path, steps[: _at(steps, _method("turn/completed"))])
    await s.ready(cwd=str(_repo(tmp_path)))
    review = asyncio.create_task(s.orch.run_command("review", ""))
    await asyncio.sleep(0)  # a yield, not a wait: the check is now waiting on git
    assert not review.done()
    await s.orch.send(READY)
    with pytest.raises(Busy) as refused:
        await review
    assert str(refused.value) == REVIEW_WAIT
    assert REVIEW not in [m.get("method") for d, m in s.wire if d == "out"]
    rest = await s.close()
    events = s.events
    assert len(_of(events, TurnStarted)) == 1 and _of(events, TurnStarted)[0].turn_id == "t1"
    assert [e.turn_id for e in _of(rest, TurnEnded)] == ["t1"]


def _handshake_only() -> list[dict[str, Any]]:
    steps = _steps("review")
    return steps[: _at(steps, _method("turn/start"))]


def _not_git(tmp_path: Path) -> dict[str, Any]:
    folder = tmp_path / "plain"
    folder.mkdir()
    return {"cwd": folder, "line": NOT_GIT.format(folder=folder)}


def _clean(tmp_path: Path) -> dict[str, Any]:
    folder = _repo(tmp_path, change=False)
    return {"cwd": folder, "line": NOTHING.format(folder=folder)}


def _no_branch(tmp_path: Path) -> dict[str, Any]:
    return {"cwd": _repo(tmp_path), "argument": "no-such-branch-xyz",
            "line": NO_BRANCH.format(name="no-such-branch-xyz")}


def _option(tmp_path: Path) -> dict[str, Any]:
    # git is pointed at a file that does not exist: had it been called, the line would say git is missing.
    return {"cwd": _repo(tmp_path), "argument": "--output=x", "git": [str(tmp_path / "no-git")],
            "line": OPTION_LIKE.format(name="--output=x")}


def _no_git(tmp_path: Path) -> dict[str, Any]:
    return {"cwd": _repo(tmp_path), "git": [str(tmp_path / "no-git")], "line": GIT_MISSING}


def _slow_git(tmp_path: Path) -> dict[str, Any]:
    return {"cwd": _repo(tmp_path), "git": [sys.executable, "-c", "import time; time.sleep(60)"], "seconds": 1.0,
            "line": GIT_SLOW.format(seconds=1.0)}


@pytest.mark.parametrize("case", [_not_git, _clean, _no_branch, _option, _no_git, _slow_git],
                         ids=["not_git", "nothing_uncommitted", "no_branch", "option_like", "git_missing", "git_slow"])
async def test_a_check_that_fails_writes_nothing_and_is_one_plain_line(tmp_path: Path, case: Any) -> None:
    """The recorded handshake of `review`, and no turn: each failed check is one refusal and nothing more."""
    given = case(tmp_path)
    kwargs: dict[str, Any] = {}
    if "git" in given:
        kwargs["git_command"] = given["git"]
    if "seconds" in given:
        kwargs["git_check_seconds"] = given["seconds"]
    s = Session(tmp_path, _handshake_only(), **kwargs)
    await s.ready(cwd=str(given["cwd"]))
    await s.orch.run_command("review", given.get("argument", ""))
    events = await s.until(lambda e: isinstance(e, CallFailed))
    assert events == [CallFailed("run_command", given["line"])]
    assert [m.get("method") for d, m in s.wire if d == "out"] == HANDSHAKE
    await s.orch.send(READY)  # no turn was left open
    await s.close()


def _then_a_steered_turn() -> list[dict[str, Any]]:
    """`review` up to the end of its review turn, then the turn of `steer` (a long list, a steer written into it
    and delivered), its request ids moved so that the two parts share none."""
    review = _steps("review")
    end = _at(review, lambda m: m.get("method") == "turn/completed" and m["params"]["turn"]["id"] == REVIEW_TURN)
    steer = _steps("steer")
    ask = _at(steer, _method("turn/start"))
    done = _at(steer, _method("turn/completed"))
    turn = copy.deepcopy(steer[ask: done + 1])
    for st in turn:
        msg = st.get("msg")
        if isinstance(msg, dict) and "id" in msg and (st["dir"] == "out" or "method" not in msg):
            msg["id"] += 100
    return review[: end + 1] + turn


async def test_a_turn_after_a_review_runs_normally_and_takes_a_steered_message_again(tmp_path: Path) -> None:
    """Composed: `review`'s review, then `steer`'s turn. Nothing of the review is left on the next turn."""
    s = Session(tmp_path, _then_a_steered_turn())
    await s.ready(cwd=str(_repo(tmp_path)))
    assert (await _review(s))[-1].status == "completed"
    await s.orch.send("a long list")
    await s.until(lambda e: isinstance(e, Activity) and e.event.kind == "message_delta")
    await s.orch.steer("m1", "Stop the list now. Reply with the single word: steered.")
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert _of(events, SteerDelivered) == [SteerDelivered("m1")] and not _of(events, SteerReturned)
    assert events[-1].status == "completed" and _activity(events, "message")[-1].text == "steered"
    assert s.records("mismatch") == []
    await s.close()


# --- a review in a reopened session's history -------------------------------------------------------


async def test_a_completed_review_in_a_recorded_history_is_one_past_turn_with_its_text_once() -> None:
    """`review`'s saved history (recorded oldest first; put newest first here, as abc asks for it)."""
    history = history_event(_recorded_page("review"))
    assert history is not None and not history.older
    users = [e.text for turn in history.turns for e in turn.entries if isinstance(e, UserMessage)]
    assert users == [READY, AFTER]  # never the prompt Codex wrote for the review
    assert len(history.turns) == 3
    review = history.turns[1]
    assert review.status == "completed"
    kinds = [e.kind for e in review.entries]
    assert kinds == ["notice", "command_result", "command_result", "message"]
    assert review.entries[0].text == REVIEW_RAN.format(label="current changes")
    assert review.entries[-1].text == _review_text()
    app = ChatApp(ScriptedOrchestrator(ready(CAPS), [], history=history), SessionOptions(cwd="/work", resume="s1"),
                  tick=0.02)
    async with app.run_test(size=SIZE) as pilot:
        await _draw(app, pilot)
        assert [row.text for row in rows(app, UserRow)] == users
        assert sum(row.text == _review_text() for row in rows(app, AssistantRow)) == 1
        notices = [plain(row) for row in rows(app, NoticeRow)]
        assert not any(text.strip().endswith(PAST_INTERRUPTED) for text in notices)
        assert any(text.strip().endswith(REVIEW_RAN.format(label="current changes")) for text in notices)


def test_a_stopped_review_in_a_recorded_history_reads_as_one_stopped_turn() -> None:
    """`review_stop`'s saved history, which was recorded with the `summary` view (abc asks for `full`; the full view
    of a stopped review was not recorded): the second turn holds only Codex's message that it was interrupted."""
    history = history_event(_recorded_page("review_stop"))
    assert history is not None and len(history.turns) == 3
    review = history.turns[1]
    assert review.status == "interrupted"
    assert [(e.kind, e.text) for e in review.entries] == [("notice", REVIEW_RAN_BARE), ("message", STOPPED)]
    users = [e.text for turn in history.turns for e in turn.entries if isinstance(e, UserMessage)]
    assert users == [READY, "Reply with the single word after. Use no tools."]


def _page_without_root(page: dict[str, Any]) -> dict[str, Any]:
    for turn in page["data"]:
        if turn["id"] == STARTED_TURN:
            turn["rootTurnId"] = STARTED_TURN
    return page


def _page_with_completed_first(page: dict[str, Any]) -> dict[str, Any]:
    for turn in page["data"]:
        if turn["id"] == STARTED_TURN:
            turn["status"] = "completed"
    return page


def _page_split(page: dict[str, Any]) -> dict[str, Any]:
    """A page of the newest turns that ends between the two: the second is on it, the first and older are not."""
    newest = [t["id"] for t in page["data"]]
    page["data"] = page["data"][: newest.index(REVIEW_TURN) + 1]
    page["nextCursor"] = "older"
    return page


@pytest.mark.parametrize("change", [_page_without_root, _page_with_completed_first, _page_split],
                         ids=["no_root_link", "first_completed", "split_by_the_page"])
def test_a_page_whose_review_turns_do_not_match_the_recorded_shape_is_shown_turn_by_turn(change: Any) -> None:
    """Composed from `review`'s saved history, each with one thing changed."""
    history = history_event(change(_recorded_page("review")))
    assert history is not None
    texts = [e.text for turn in history.turns for e in turn.entries]
    assert REVIEW_RAN.format(label="current changes") not in texts
    review = [turn for turn in history.turns if any(getattr(e, "text", None) == _review_text() for e in turn.entries)]
    assert len(review) == 1 and review[0].status == "completed"
    if change is not _page_split:
        assert CODEX_PROMPT in texts  # the first turn as it is, Codex's prompt shown as a user message
        assert len(history.turns) == 4
    else:
        assert history.older and CODEX_PROMPT not in texts and len(history.turns) == 2


# --- on the screen ----------------------------------------------------------------------------------


RUNS = dict(run_command=True, steer=True, resume=True, context_meter=True)


async def test_review_is_in_the_menu_and_help_on_a_route_that_lists_it() -> None:
    from dataclasses import replace

    orch = ScriptedOrchestrator(ready(replace(CAPS, **RUNS), COMMANDS), [])
    app = ChatApp(orch, SessionOptions(cwd="/work"), tick=0.02)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"/rev")
        await wait_until(pilot, lambda: app.menu.is_open)
        assert [item.name for item in app.menu.items] == ["review"]
        app.prompt.set_text("")
        await pilot.press(*"/help", "enter")
        await wait_until(pilot, lambda: bool(rows(app, NoticeRow)))
        review = next(c for c in COMMANDS if c.name == "review")
        assert f"/review [branch]: {review.description}" in plain(rows(app, NoticeRow)[-1])
        assert orch.called("send") == []


async def test_a_review_turn_draws_its_line_its_steps_and_the_text_once(tmp_path: Path) -> None:
    """The events the adapter gave for `review`'s review turn, played on the screen by the scripted stand-in."""
    s = Session(tmp_path, "review")
    await s.ready(cwd=str(_repo(tmp_path)))
    events = await _review(s)
    await s.close()
    from dataclasses import replace

    orch = ScriptedOrchestrator(ready(replace(CAPS, **RUNS), COMMANDS), [], commands={"review": events})
    app = ChatApp(orch, SessionOptions(cwd="/work"), tick=0.02)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"/review", "enter")
        await wait_until(pilot, lambda: app.turns_started == 1 and not app.busy, timeout=30.0)
        assert orch.called("run_command")[0].args == ("review", "")
        assert sum(row.text == _review_text() for row in rows(app, AssistantRow)) == 1
        assert len(rows(app, AssistantRow)) == 1
        assert not any(REVIEW_TEXT_START in plain(row) for row in rows(app, NoticeRow))  # once, as the reply only
        assert any(plain(row).strip().endswith(REVIEWING) for row in rows(app, NoticeRow))
        assert len(rows(app, StepRow)) == 2 and all(step.state != "running" for step in rows(app, StepRow))
        assert rows(app, UserRow) == [] and rows(app, ErrorRow) == []
        assert not any("Interrupted" in plain(row) for row in rows(app, NoticeRow))

"""Reopening a Codex session (`--resume ID`, `--continue`), played against captured sessions.

The `resume*` and `continue*` fixtures are sanitised captures of Codex 0.172.0 reopening saved threads. Each test
drives the adapter as the screen does and checks the events it sends and what it wrote. Where the adapter's
calls differ from a capture's, the step list is composed in memory from recorded pieces, and the test's
docstring says so:

- Every `--resume` sends `thread/read` first. `resume`, `resume_killed`, `resume_moved` and the three refusals
  were captured without one, so the `thread/read` call and reply recorded in `resume_steer` are put in front of
  their `thread/resume` (`_with_read`). For the refusals of a session that does not exist, the read's reply is
  the `-32600 "thread not loaded: <id>"` that fact 12 of the docs records, written out here since no fixture
  holds it.
- The captured folder is the placeholder `C:\\work\\project`, and a test runs in its own temp folder; where the
  two must be the same folder, the placeholder in the `thread/read` reply is replaced by the test's folder
  (`_here`).
- The adapter asks for one page of 20 turns. A capture that paged with `limit: 2` keeps only its first page.
"""

from __future__ import annotations

import copy
import os
from pathlib import Path
from typing import Any

import pytest
from test_chat_codex import (
    BRIDGE_CONFIG,
    REFUSED_CONFIG,
    THREAD,
    Session,
    _activity,
    _at,
    _method,
    _of,
    _steps,
    until,
)

from agent_bridge.chat import codex as codex_adapter
from agent_bridge.chat.codex import (
    CONTINUE_NONE,
    CONTINUE_PAGE,
    CONTINUE_TOO_FAR,
    CONTINUE_UNANSWERED,
    HISTORY_FAILED,
    MOVED,
    same_folder,
)
from agent_bridge.chat.codex_history import IMPLEMENT_PLAN, PLAN_APPROVED, history_event
from agent_bridge.chat.contract import (
    Activity,
    ApprovalRequested,
    CallFailed,
    Notice,
    OrchestratorError,
    PastTurn,
    SessionEnded,
    SessionHistory,
    SessionReady,
    StateChanged,
    TaskUpdated,
    TurnEnded,
    TurnStarted,
    UsageUpdated,
    UserMessage,
)
from agent_bridge.process_control import is_pid_alive
from agent_bridge.stream_events import StreamEvent

PROJECT = "C:\\work\\project"  # the folder the captures were made in, as sanitised
TURNS_LIST = "thread/turns/list"
CONTINUED = "00000000-0000-7000-8000-000000000003"  # abc's session in `continue`
PAGED = "00000000-0000-7000-8000-000000000004"  # abc's session on the second page of `continue_pages`
CODEX_TURN_RESUMED = "00000000-0000-7000-8000-000000000010"  # the new turn in `resume`
READ_ID = 9100  # the inserted `thread/read` call's fixture id, apart from every recorded one


def _reply(steps: list[dict[str, Any]], method: str, n: int = 0) -> dict[str, Any]:
    """The recorded reply to the `n`th call of `method`."""
    asks = [st["msg"]["id"] for st in steps if st["dir"] == "out" and st["msg"].get("method") == method]
    return next(st for st in steps if st["dir"] == "in" and "method" not in st["msg"] and st["msg"].get("id") == asks[n])


def _call(steps: list[dict[str, Any]], method: str, n: int = 0) -> list[dict[str, Any]]:
    """The `n`th recorded call of `method` and its reply, as two steps."""
    ask = [st for st in steps if st["dir"] == "out" and st["msg"].get("method") == method][n]
    return [copy.deepcopy(ask), copy.deepcopy(_reply(steps, method, n))]


def _read_piece(cwd: str | None = None) -> list[dict[str, Any]]:
    """The `thread/read` call and reply recorded in `resume_steer`, renumbered, its folder `cwd` when given."""
    piece = _call(_steps("resume_steer"), "thread/read")
    for step in piece:
        step["msg"]["id"] = READ_ID
    if cwd is not None:
        piece[1]["msg"]["result"]["thread"]["cwd"] = cwd
    return piece


def _not_loaded(thread_id: str) -> list[dict[str, Any]]:
    """A `thread/read` answered as fact 12 records for a session that does not exist (composed: no fixture holds
    this reply)."""
    ask = _read_piece()[0]
    return [ask, {"dir": "in", "msg": {"id": READ_ID, "error": {"code": -32600,
                                                                 "message": f"thread not loaded: {thread_id}"}}}]


def _with_read(steps: list[dict[str, Any]], read: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """`steps` with `read` put just before its `thread/resume` call."""
    at = _at(steps, _method("thread/resume"))
    return steps[:at] + read + steps[at:]


def _here(steps: list[dict[str, Any]], folder: Path) -> list[dict[str, Any]]:
    """`steps` with the captured folder in its `thread/read` reply replaced by the test's own folder, so the
    session counts as reopened where it was last used."""
    out = copy.deepcopy(steps)
    reads = [st["msg"]["id"] for st in out if st["dir"] == "out" and st["msg"].get("method") == "thread/read"]
    for st in out:
        msg = st["msg"] if isinstance(st.get("msg"), dict) else {}
        if st["dir"] == "in" and "method" not in msg and msg.get("id") in reads and "result" in msg:
            thread = msg["result"]["thread"]
            if thread.get("cwd") == PROJECT:
                thread["cwd"] = str(folder)
    return out


def _first_page_only(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """`steps` without the second `thread/turns/list` call and its reply: the adapter asks for one page."""
    asks = [i for i, st in enumerate(steps) if st["dir"] == "out" and st["msg"].get("method") == TURNS_LIST]
    if len(asks) < 2:
        return steps
    second = asks[1]
    reply = steps.index(_reply(steps, TURNS_LIST, 1))
    return steps[:second] + steps[second + 1: reply] + steps[reply + 1:]


def _resume_steps(tmp_path: Path) -> list[dict[str, Any]]:
    """`resume` as the adapter plays it: a `thread/read` in front (in this folder), one page of history."""
    return _first_page_only(_with_read(_steps("resume"), _read_piece(str(tmp_path))))


def _history(events: list[Any]) -> SessionHistory:
    found = _of(events, SessionHistory)
    assert len(found) == 1, events
    return found[0]


def _kinds(turn: PastTurn) -> list[str]:
    return ["user" if isinstance(e, UserMessage) else e.kind for e in turn.entries]


def _methods(s: Session) -> list[str]:
    return [m.get("method") for m in s.written() if m.get("method")]


async def _settled(s: Session) -> list[Any]:
    """Every event up to the history (or the line that stands for it), which comes right after `SessionReady`."""
    return await s.until(lambda e: isinstance(e, (SessionHistory, Notice, SessionEnded)))


# --- --resume: the calls --------------------------------------------------------------------------


async def test_resume_reads_the_thread_then_reopens_it_with_thread_resume_and_never_starts_one(tmp_path: Path) -> None:
    s = Session(tmp_path, _here(_steps("resume_steer"), tmp_path))
    ready = await s.ready(resume=THREAD)
    await _settled(s)
    assert _methods(s) == ["initialize", "initialized", "account/read", "model/list", "thread/read",
                           "thread/resume", TURNS_LIST]
    assert s.params("thread/read") == [{"threadId": THREAD, "includeTurns": False}]
    assert s.params("thread/resume") == [{"threadId": THREAD, "excludeTurns": True, "cwd": str(tmp_path),
                                          "approvalPolicy": "never", "sandbox": "workspace-write",
                                          "config": BRIDGE_CONFIG}]
    assert s.params(TURNS_LIST) == [{"threadId": THREAD, "limit": 20, "itemsView": "full"}]
    assert (ready.session_id, ready.model, ready.effort, ready.mode) == (THREAD, "gpt-6.2-sol", "low", "workspace")
    assert ready.capabilities.resume
    assert s.records("mismatch") == []
    await s.close()


async def test_the_options_model_and_mode_go_in_the_request_and_an_effort_asked_for_wins(tmp_path: Path) -> None:
    """Fact 3: what the request carries wins over what the thread last had. The recorded reply still names the
    thread's own model; the effort asked for is the session's and goes on every `turn/start`."""
    s = Session(tmp_path, _resume_steps(tmp_path))
    ready = await s.ready(resume=THREAD, model="gpt-6.2-astra", effort="high", mode="ask")
    await _settled(s)
    resume, = s.params("thread/resume")
    assert {k: resume.get(k) for k in ("model", "approvalPolicy", "sandbox")} == {
        "model": "gpt-6.2-astra", "approvalPolicy": "on-request", "sandbox": "workspace-write"}
    assert (ready.model, ready.effort, ready.mode) == ("gpt-6.2-sol", "high", "ask")
    await s.turn("Which words?")
    assert s.params("turn/start")[0]["effort"] == "high"
    assert s.records("mismatch") == []
    await s.close()


async def test_without_options_the_reply_gives_the_model_and_effort_and_no_turn_carries_an_effort(
        tmp_path: Path) -> None:
    s = Session(tmp_path, _resume_steps(tmp_path))
    ready = await s.ready(resume=THREAD)
    await _settled(s)
    assert "model" not in s.params("thread/resume")[0]
    assert (ready.model, ready.effort) == ("gpt-6.2-sol", "medium")
    await s.turn("Which words?")
    assert "effort" not in s.params("turn/start")[0]
    await s.close()


async def test_a_resume_refused_for_the_config_is_sent_again_without_it(tmp_path: Path) -> None:
    """Composed: `resume_steer` with its `thread/resume` answered by the config refusal that `thread/start` was
    recorded giving, then a second `thread/resume` answered by the recorded reply."""
    steps = _here(_steps("resume_steer"), tmp_path)
    ask = _at(steps, _method("thread/resume"))
    reply = steps.index(_reply(steps, "thread/resume"))
    first = steps[ask]["msg"]["id"]
    refused = {"dir": "in", "msg": {"id": first, "error": {"code": -32600, "message": REFUSED_CONFIG}}}
    again = copy.deepcopy(steps[ask])
    again["msg"]["id"] = 7001
    answered = copy.deepcopy(steps[reply])
    answered["msg"]["id"] = 7001
    s = Session(tmp_path, steps[: ask + 1] + [refused, again] + steps[ask + 1: reply] + [answered] + steps[reply + 1:])
    ready = await s.ready(resume=THREAD)
    plain = {"threadId": THREAD, "excludeTurns": True, "cwd": str(tmp_path), "approvalPolicy": "never",
             "sandbox": "workspace-write"}
    assert s.params("thread/resume") == [{**plain, "config": BRIDGE_CONFIG}, plain]
    assert ready.session_id == THREAD
    assert s.records("mismatch") == []
    await s.close()


async def test_a_thread_that_comes_back_in_plan_collaboration_is_taken_out_of_it_before_session_ready(
        tmp_path: Path) -> None:
    """Composed and not recorded: the `resume_steer` reply with its collaboration mode set to `plan`, and a
    `thread/settings/update` answered `{}` as `settings_switch` recorded it."""
    steps = _here(_steps("resume_steer"), tmp_path)
    _reply(steps, "thread/resume")["msg"]["result"]["collaborationMode"]["mode"] = "plan"
    update = _call(_steps("settings_switch"), "thread/settings/update")
    for step in update:
        step["msg"]["id"] = 7002
    at = _at(steps, _method(TURNS_LIST))
    s = Session(tmp_path, steps[:at] + update + steps[at:])
    ready = await s.ready(resume=THREAD)
    await _settled(s)
    assert _methods(s)[-3:] == ["thread/resume", "thread/settings/update", TURNS_LIST]
    assert s.params("thread/settings/update") == [{"threadId": THREAD, "collaborationMode": {
        "mode": "default", "settings": {"model": "gpt-6.2-sol", "reasoning_effort": "low",
                                        "developer_instructions": None}}}]
    assert ready.mode == "workspace"
    assert s.records("mismatch") == []
    await s.close()


async def test_resume_wins_when_continue_is_asked_for_too(tmp_path: Path) -> None:
    s = Session(tmp_path, _here(_steps("resume_steer"), tmp_path))
    ready = await s.ready(resume=THREAD, continue_last=True)
    await _settled(s)
    assert "thread/list" not in _methods(s) and _methods(s)[4:] == ["thread/read", "thread/resume", TURNS_LIST]
    assert ready.session_id == THREAD
    await s.close()


# --- --resume: the history ------------------------------------------------------------------------


async def test_the_history_comes_right_after_session_ready_oldest_first_and_a_turn_then_runs_as_new(
        tmp_path: Path) -> None:
    """`resume`: the newest page holds the turn asked for `gamma` and, older, a turn stopped before its reply.
    A later page holds the oldest turn, so older turns exist. The new turn recalls words of both pages."""
    s = Session(tmp_path, _resume_steps(tmp_path))
    await s.start(resume=THREAD)
    got = await _settled(s)
    assert [type(e) for e in got] == [SessionReady, SessionHistory]
    history = got[-1]
    assert history.older is True
    assert [t.status for t in history.turns] == ["interrupted", "completed"]
    assert history.turns[0].entries == (
        UserMessage("Write a numbered list of 40 short facts about rivers, one per line. Use no tools."),)
    assert history.turns[1].entries[0] == UserMessage("Reply with the single word gamma. Use no tools.")
    assert [(e.kind, e.text) for e in history.turns[1].entries[1:]] == [("message", "gamma")]
    await s.turn("Which single words did I ask you to reply with earlier in this conversation?")
    turn = s.events[next(i for i, e in enumerate(s.events) if isinstance(e, TurnStarted)):]
    assert [type(e) for e in turn] == [TurnStarted, Activity, Activity, Activity, UsageUpdated, UsageUpdated,
                                       TurnEnded]
    assert turn[-1].status == "completed" and turn[-1].usage
    assert [e.event.kind for e in turn if isinstance(e, Activity)] == ["message_delta", "message_delta", "message"]
    assert _activity(turn, "message")[-1].text == "alpha gamma"
    assert _of(s.events, SessionHistory) == [history]  # once
    assert s.records("mismatch") == []
    await s.close()


async def test_a_steer_and_a_refusal_note_are_user_messages_in_their_place_in_the_turn(tmp_path: Path) -> None:
    """`resume_steer`, a session abc made: a turn with a message sent into it, and a turn with a refused command,
    the note sent with the refusal, then the answer."""
    s = Session(tmp_path, _here(_steps("resume_steer"), tmp_path))
    await s.start(resume=THREAD)
    history = _history(await _settled(s))
    assert history.older is False
    assert [_kinds(t) for t in history.turns] == [
        ["user", "message"],
        ["user", "user", "message"],
        ["user"],
        ["user", "message", "command_result", "user", "message"],
    ]
    steered = history.turns[1].entries
    assert steered[1] == UserMessage("Stop the list now. Reply with the single word: steered.")
    refused = history.turns[3]
    assert refused.entries[2].status == "failed" and refused.entries[2].exit_code == 1
    assert refused.entries[3] == UserMessage("Do not write the file. Reply with the single word: declined.")
    assert refused.entries[4].text == "declined"
    await s.close()


async def test_a_stopped_turn_and_one_cut_off_by_a_killed_process_are_marked_interrupted(tmp_path: Path) -> None:
    s = Session(tmp_path / "stopped", _here(_steps("resume_steer"), tmp_path / "stopped"))
    await s.start(resume=THREAD)
    stopped = _history(await _settled(s)).turns[2]
    assert (stopped.status, stopped.error, _kinds(stopped)) == ("interrupted", None, ["user"])
    await s.close()

    killed = tmp_path / "killed"
    s = Session(killed, _with_read(_steps("resume_killed"), _read_piece(str(killed))))
    await s.start(resume=THREAD)
    history = _history(await _settled(s))
    assert [(t.status, _kinds(t)) for t in history.turns] == [("completed", ["user", "message"]),
                                                              ("interrupted", ["user"])]
    assert s.records("mismatch") == []
    await s.close()


async def test_a_plan_in_the_history_opens_no_approval_and_the_turn_that_carried_it_out_starts_approved(
        tmp_path: Path) -> None:
    """`resume_plan`: a planning turn ending with its plan, then the turn Codex was sent `Implement the plan.`
    for when abc approved it."""
    s = Session(tmp_path, _here(_steps("resume_plan"), tmp_path))
    await s.start(resume=THREAD)
    history = _history(await _settled(s))
    planning, carried = history.turns[1], history.turns[2]
    assert _kinds(planning) == ["user", "message", "command_result", "message"]
    assert planning.entries[-1].text.startswith("## Add a second line to `notes.txt`")
    assert _kinds(carried)[0] == "notice" and carried.entries[0].text == PLAN_APPROVED
    assert not any(isinstance(e, UserMessage) and e.text == IMPLEMENT_PLAN for t in history.turns for e in t.entries)
    await s.until(lambda e: False, timeout=0.3)
    assert not _of(s.events, ApprovalRequested) and not _of(s.events, TurnStarted)
    await s.close()


def test_the_plan_sentence_is_the_users_own_when_no_planning_turn_comes_before_it() -> None:
    """Composed from `resume_plan`'s recorded page: with the planning turn left out, the turn that starts with
    the sentence follows a turn with no plan, so the sentence is shown as the user's."""
    page = copy.deepcopy(_reply(_steps("resume_plan"), TURNS_LIST)["msg"]["result"])
    page["data"] = [page["data"][0], page["data"][2]]  # newest first: carried out, then the oldest
    history = history_event(page)
    assert history is not None
    assert history.turns[1].entries[0] == UserMessage(IMPLEMENT_PLAN)


def test_an_item_of_a_type_not_shown_is_left_out_and_a_step_in_progress_stays_open() -> None:
    """Composed from `resume_steer`'s recorded page: an item of a made-up type (`sleep`) added to the oldest
    turn, and the refused command's status set to `inProgress`. Neither was recorded in a history."""
    page = copy.deepcopy(_reply(_steps("resume_steer"), TURNS_LIST)["msg"]["result"])
    page["data"][-1]["items"].append({"type": "sleep", "id": "sleep-1"})
    command = next(i for i in page["data"][0]["items"] if i["type"] == "commandExecution")
    command["status"] = "inProgress"
    history = history_event(page)
    assert history is not None
    assert _kinds(history.turns[0]) == ["user", "message"]
    assert _kinds(history.turns[3]) == ["user", "message", "command", "user", "message"]


async def test_a_bridge_run_in_the_history_is_a_plain_tool_row_and_no_task_and_close_cancels_nothing(
        tmp_path: Path) -> None:
    """`resume_jobs`: two turns each holding a bridge `run` call whose job was left running, the newer one stopped.
    The adapter is given a bridge state folder, as abc gives it."""
    folder = tmp_path / "work"
    s = Session(folder, _here(_steps("resume_jobs"), folder), bridge_state_dir=tmp_path / "bridge")
    await s.start(resume=THREAD)
    history = _history(await _settled(s))
    assert history.older is True
    runs = [e for t in history.turns for e in t.entries if isinstance(e, StreamEvent) and e.kind == "tool_result"]
    assert [(e.tool, e.status) for e in runs] == [("agent-bridge.run", "completed")] * 2
    assert all('"job_id"' in (e.output or "") for e in runs)
    assert [t.status for t in history.turns] == ["completed", "interrupted"]
    rest = await s.close()
    assert not _of(s.events, TaskUpdated) and not _of(rest, CallFailed)
    assert "mcpServer/tool/call" not in _methods(s)


async def test_usage_sent_outside_any_turn_after_reopening_updates_the_meter(tmp_path: Path) -> None:
    """`resume_jobs`: Codex sent the thread's token usage and `thread/goal/cleared` after the `thread/resume` reply,
    with no turn running."""
    steps = _here(_steps("resume_jobs"), tmp_path)
    note = next(st["msg"]["params"] for st in steps if st["msg"].get("method") == "thread/tokenUsage/updated")
    s = Session(tmp_path, steps)
    await s.start(resume=THREAD)
    await _settled(s)
    usage = await s.until(lambda e: isinstance(e, UsageUpdated), timeout=5)
    last = note["tokenUsage"]["last"]
    assert usage and usage[-1] == UsageUpdated(context_used=last["totalTokens"],
                                               context_size=note["tokenUsage"]["modelContextWindow"], tokens=last)
    assert [type(e) for e in s.events] == [SessionReady, SessionHistory, UsageUpdated]
    await s.close()


async def test_a_failed_history_call_is_one_line_and_a_turn_still_runs(tmp_path: Path) -> None:
    """Composed: `resume` with its `thread/turns/list` answered by an error. None was recorded; the message is
    made up."""
    steps = _resume_steps(tmp_path)
    reply = _reply(steps, TURNS_LIST)
    reply["msg"] = {"id": reply["msg"]["id"], "error": {"code": -32603, "message": "rollout unreadable"}}
    s = Session(tmp_path, steps)
    await s.start(resume=THREAD)
    got = await _settled(s)
    assert [type(e) for e in got] == [SessionReady, Notice]
    assert got[-1] == Notice(HISTORY_FAILED.format(why="rollout unreadable"))
    turn = await s.turn("Which words?")
    assert turn[-1].status == "completed"
    assert not _of(s.events, SessionHistory)
    await s.close()


async def test_send_while_the_history_is_on_its_way_starts_no_turn(tmp_path: Path) -> None:
    """Composed: `resume` with a pause before Codex answers `thread/turns/list`."""
    steps = _resume_steps(tmp_path)
    at = steps.index(_reply(steps, TURNS_LIST))
    s = Session(tmp_path, steps[:at] + [{"dir": "sleep", "s": 1.0}] + steps[at:])
    await s.start(resume=THREAD)
    await until(lambda: any(d == "out" and m.get("method") == TURNS_LIST for d, m in s.wire))
    with pytest.raises(OrchestratorError, match="still starting"):
        await s.orch.send("too soon")
    assert not s.events and not any(m.get("method") == "turn/start" for _, m in s.wire)
    got = await _settled(s)
    assert [type(e) for e in got] == [SessionReady, SessionHistory]
    turn = await s.turn("Which words?")
    assert TurnStarted("t1") in turn and turn[-1].status == "completed"
    assert s.records("mismatch") == []
    await s.close()


# --- --resume: refusals and another folder --------------------------------------------------------


@pytest.mark.parametrize("fixture, thread_id, read, line", [
    ("resume_missing", THREAD, "missing", f"Codex has no session with the id {THREAD}."),
    ("resume_bad_id", "not-an-id", "missing", "not-an-id is not a Codex session id."),
    ("resume_busy", THREAD, "found",
     f"Codex session {THREAD} is open in another window. Close it there first, then start abc again."),
])
async def test_a_refused_resume_is_one_failed_start_with_a_plain_line_and_no_process(
        tmp_path: Path, fixture: str, thread_id: str, read: str, line: str) -> None:
    """Fact 13's refusals. Composed: a `thread/read` in front, answered `thread not loaded` (fact 12) for a session
    that does not exist and with `resume_steer`'s recorded reply for the one open elsewhere."""
    piece = _not_loaded(thread_id) if read == "missing" else _read_piece(str(tmp_path))
    s = Session(tmp_path, _with_read(_steps(fixture), piece))
    await s.start(resume=thread_id)
    got = await s.until(lambda e: isinstance(e, SessionEnded))
    assert got == [SessionEnded("failed_to_start", None, line)]
    assert _methods(s)[-2:] == ["thread/read", "thread/resume"]
    pid = s.records("start")[0]["pid"]
    await until(lambda: not is_pid_alive(pid))
    assert s.records("mismatch") == []
    await s.orch.close()


async def test_any_other_refused_resume_ends_the_start_with_codexs_own_message(tmp_path: Path) -> None:
    """Composed: `resume_missing` with its refusal's message replaced by one that was never recorded."""
    steps = _with_read(_steps("resume_missing"), _not_loaded(THREAD))
    _reply(steps, "thread/resume")["msg"]["error"]["message"] = "rollout is locked"
    s = Session(tmp_path, steps)
    await s.start(resume=THREAD)
    got = await s.until(lambda e: isinstance(e, SessionEnded))
    assert got == [SessionEnded("failed_to_start", None, f"Codex did not reopen session {THREAD}: rollout is locked")]
    await s.orch.close()


def _moved_steps(read_cwd: str) -> list[dict[str, Any]]:
    """`resume_moved` (reopened from another folder, then a turn whose command runs there), with a `thread/read`
    whose reply names `read_cwd`, and `resume_killed`'s recorded history page answering the history call, since
    the capture made none."""
    steps = _with_read(_steps("resume_moved"), _read_piece(read_cwd))
    page = _call(_steps("resume_killed"), TURNS_LIST)
    for step in page:
        step["msg"]["id"] = 7003
    at = _at(steps, _method("turn/start"))
    return steps[:at] + page + steps[at:]


async def test_a_session_reopened_from_another_folder_says_where_it_was_and_works_here(tmp_path: Path) -> None:
    s = Session(tmp_path, _moved_steps(PROJECT))
    await s.start(resume=THREAD)
    got = await s.until(lambda e: isinstance(e, Notice))
    assert [type(e) for e in got] == [SessionReady, SessionHistory, Notice]
    assert got[-1] == Notice(MOVED.format(was=PROJECT, now=str(tmp_path)))
    assert s.params("thread/resume")[0]["cwd"] == str(tmp_path)
    turn = await s.turn("Run one shell command that prints the current working folder.")
    assert turn[-1].status == "completed"
    assert s.records("mismatch") == []
    await s.close()


@pytest.mark.skipif(os.name != "nt", reason="Windows compares folders without regard to case or slashes")
async def test_no_folder_line_when_the_folder_is_the_same_written_another_way(tmp_path: Path) -> None:
    other = str(tmp_path).lower().replace("\\", "/") + "/"
    s = Session(tmp_path, _moved_steps(other))
    await s.start(resume=THREAD)
    await _settled(s)
    await s.turn("Run one shell command that prints the current working folder.")
    assert not _of(s.events, Notice)
    await s.close()


@pytest.mark.skipif(os.name != "nt", reason="Windows compares folders without regard to case or slashes")
def test_same_folder_compares_as_windows_does() -> None:
    assert same_folder("C:\\Work\\Project", "c:/work/project/")
    assert same_folder("C:\\work\\project\\sub\\..", "C:\\work\\project")
    assert not same_folder("C:\\work\\project", "C:\\work\\project2")


# --- --continue -----------------------------------------------------------------------------------


async def test_continue_reopens_the_newest_abc_session_behind_another_clients(tmp_path: Path) -> None:
    """`continue`: the folder's newest session is another client's; the next one is abc's."""
    s = Session(tmp_path, "continue")
    ready = await s.ready(continue_last=True)
    history = _history(await _settled(s))
    assert s.params("thread/list") == [{"cwd": str(tmp_path), "sortKey": "updated_at", "limit": CONTINUE_PAGE}]
    assert "thread/read" not in _methods(s)
    assert s.params("thread/resume")[0]["threadId"] == CONTINUED and ready.session_id == CONTINUED
    assert [_kinds(t) for t in history.turns] == [["user", "message"]]
    assert not _of(s.events, Notice)
    assert s.records("mismatch") == []
    await s.close()


async def test_continue_reads_the_list_page_after_page_until_it_finds_an_abc_session(tmp_path: Path) -> None:
    """`continue_pages`, the folder listed one entry at a time: abc's session is on the second page. The capture
    ends with the list; what the adapter writes next is checked."""
    s = Session(tmp_path, "continue_pages")
    await s.start(continue_last=True)
    await until(lambda: any(d == "out" and m.get("method") == "thread/resume" for d, m in s.wire))
    first_page = _reply(_steps("continue_pages"), "thread/list")["msg"]["result"]
    listed = [m["params"] for d, m in s.wire if d == "out" and m.get("method") == "thread/list"]
    assert [p.get("cursor") for p in listed] == [None, first_page["nextCursor"]]
    resumed = next(m["params"] for d, m in s.wire if d == "out" and m.get("method") == "thread/resume")
    assert resumed["threadId"] == PAGED
    await s.close()


def _then_new_thread(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """`steps` followed by `stream`'s recorded `thread/start` and its reply: the capture ends with the list."""
    return steps + _call(_steps("stream"), "thread/start")


@pytest.mark.parametrize("fixture", ["continue_none", "continue_empty"])
async def test_continue_with_no_abc_session_in_the_folder_starts_a_new_one_and_says_so(
        tmp_path: Path, fixture: str) -> None:
    """`continue_none`: the folder holds only another client's sessions; `continue_empty`: none at all. Composed:
    the new session's `thread/start` and its reply are `stream`'s."""
    s = Session(tmp_path, _then_new_thread(_steps(fixture)))
    await s.start(continue_last=True)
    got = await s.until(lambda e: isinstance(e, Notice))
    assert [type(e) for e in got] == [SessionReady, Notice] and got[-1] == Notice(CONTINUE_NONE)
    assert _methods(s)[-2:] == ["thread/list", "thread/start"]
    assert s.params("thread/start") == [{"cwd": str(tmp_path), "approvalPolicy": "never",
                                         "sandbox": "workspace-write", "config": BRIDGE_CONFIG}]
    assert got[0].session_id == THREAD and not _of(s.events, SessionHistory)
    assert s.records("mismatch") == []
    await s.close()


async def test_continue_reads_a_bounded_number_of_pages(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`continue_pages` with the bound set to one page: the first page holds no abc session and says there are
    more, and no second page is read. Composed: the new session's `thread/start` is `stream`'s."""
    monkeypatch.setattr(codex_adapter, "CONTINUE_PAGES", 1)
    steps = _steps("continue_pages")
    first = steps[: steps.index(_reply(steps, "thread/list")) + 1]
    s = Session(tmp_path, _then_new_thread(first))
    await s.start(continue_last=True)
    got = await s.until(lambda e: isinstance(e, Notice))
    assert got[-1] == Notice(CONTINUE_TOO_FAR.format(count=CONTINUE_PAGE))
    assert _methods(s).count("thread/list") == 1 and "thread/start" in _methods(s)
    await s.close()


# --- after reopening, as a new session ------------------------------------------------------------


async def test_continue_whose_list_never_comes_is_a_new_session_with_one_line_and_a_late_list_is_dropped(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Composed: `continue` up to its `thread/list` (its reply held back); `stream`'s `thread/start` and reply; then
    the list's reply, which names an abc session, late, after the wait for it (bounded at 1 s here) has passed."""
    monkeypatch.setattr(codex_adapter, "HOLD_SECONDS", 1.0, raising=False)
    steps = _steps("continue")
    listed = _reply(steps, "thread/list")
    before = steps[: steps.index(listed)]
    s = Session(tmp_path, before + _call(_steps("stream"), "thread/start") + [copy.deepcopy(listed)])
    await s.start(continue_last=True)
    got = await s.until(lambda e: isinstance(e, Notice), timeout=5)
    assert [type(e) for e in got] == [SessionReady, Notice] and got[-1] == Notice(CONTINUE_UNANSWERED)
    assert got[0].fresh_instead
    await until(lambda: any(d == "in" and m.get("id") == listed["msg"]["id"] for d, m in s.wire), timeout=5)
    assert "thread/resume" not in _methods(s) and _methods(s).count("thread/start") == 1
    await s.close()


async def test_a_reopened_session_switches_and_stops_as_a_new_one_does(tmp_path: Path) -> None:
    """Composed: `resume` with the `thread/settings/update` reply recorded in `settings_switch` after the history,
    so a mode switch is answered; then the recorded turn, stopped from here."""
    steps = _resume_steps(tmp_path)
    update = _call(_steps("settings_switch"), "thread/settings/update")
    for step in update:
        step["msg"]["id"] = 7004
    at = _at(steps, _method("turn/start"))
    s = Session(tmp_path, steps[:at] + update + steps[at:])
    await s.start(resume=THREAD)
    await _settled(s)
    await s.orch.set_mode("ask")
    changed = await s.until(lambda e: isinstance(e, StateChanged))
    assert changed[-1] == StateChanged(mode="ask")
    assert s.params("thread/settings/update")[-1]["approvalPolicy"] == "on-request"
    await s.orch.send("Which words?")
    await s.orch.interrupt()  # sent once Codex names its turn
    turn = await s.until(lambda e: isinstance(e, TurnEnded))
    assert [m["params"] for d, m in s.wire if d == "out" and m.get("method") == "turn/interrupt"] == [
        {"threadId": THREAD, "turnId": CODEX_TURN_RESUMED}]
    assert turn[-1].turn_id == "t1"
    await s.close()

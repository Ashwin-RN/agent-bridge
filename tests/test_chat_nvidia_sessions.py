"""abc's NVIDIA route, part 2: sessions, played against recordings.

`tests/rpc_standin.py` stands in for `codex app-server --stdio` and plays one recording of
`tests/fixtures/chat/nvidia/` (Codex 0.172.0 with the bridge's NVIDIA flags, a temp home and a temp bridge state
folder, sanitised). No test starts the real CLI or calls NVIDIA; each passes `Settings` whose NVIDIA home and state
folder are under `tmp_path` (`NvSession` of part 1's tests). The stand-in matches what abc writes by method only, so
each test checks the params itself and ends with no mismatch logged. A variant of a recording is built in memory
from its own lines, and the test says how.

The recordings were made in the folder `C:\\work\\project` and the tests run in `tmp_path`, so a session opened in
the window (its `thread/read` names that folder) also gets the line saying it moved; `--continue` reads no folder.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

from test_chat_codex import _activity, _of, until
from test_chat_nvidia import (
    BRIDGE_ERROR,
    METADATA,
    MODEL,
    USAGE,
    NvSession,
    _at,
    _ended,
    _notices,
    _settings,
    _steps,
)

from agent_bridge.chat.codex import CONTINUE_NONE, HELD_LINES, NOT_REPORTED, SESSIONS_PAGE, mode_problem
from agent_bridge.chat.contract import (
    CallFailed,
    Notice,
    SessionEnded,
    SessionHistory,
    SessionList,
    SessionReady,
    TurnEnded,
)
from agent_bridge.chat.nvidia import BRIDGE_FAILED

# `sessions`: session A (abc's), session B (started by /clear), and the bridge's finished job.
A = "00000000-0000-7000-8000-000000000002"
B = "00000000-0000-7000-8000-000000000009"
JOB = "00000000-0000-7000-8000-000000000005"
SOURCE_KINDS = ["cli", "vscode", "exec", "appServer"]
ONE = "Reply with the single word: one. Use no tools."
TWO = "Reply with the single word: two. Use no tools."
THREE = "Reply with the single word: three. Use no tools."
RECALL = "Which single word did you reply with before? One word. Use no tools."
FAILED_LINE = BRIDGE_FAILED.format(error=BRIDGE_ERROR)
IN_USE = ("Codex session {id} is in use elsewhere: a bridge job may still be running in it, or another window has it "
          "open. Try again when it is done.")
IN_USE_AT_START = ("Codex session {id} is in use elsewhere: a bridge job may still be running in it, or another "
                   "window has it open. Wait until it is done, then start abc again.")


def _is_ready(session_id: str):
    return lambda e: isinstance(e, SessionReady) and e.session_id == session_id


def _list_params(cwd: Path, **more: Any) -> dict[str, Any]:
    return {"cwd": str(cwd), "sortKey": "updated_at", "limit": SESSIONS_PAGE, **more}


def _calls(events: list[Any]) -> list[tuple[str, str | None, str | None]]:
    return [(e.kind, e.tool, e.status) for e in _activity(events) if e.kind in {"tool_call", "tool_result"}]


def _messages(events: list[Any]) -> list[str]:
    return [e.text for e in _activity(events, "message")]


def _replied(s: NvSession, method: str) -> bool:
    """Whether the reply to abc's last `method` call has been read. The adapter handles lines in the order they
    come, so every line played before that reply has been handled by then."""
    asks = [m["id"] for d, m in s.wire if d == "out" and m.get("method") == method and "id" in m]
    return bool(asks) and any(d == "in" and "method" not in m and m.get("id") == asks[-1] for d, m in s.wire)


def _played(s: NvSession, steps: list[dict[str, Any]]) -> bool:
    """Whether abc has read every line `steps` plays, and so handled all of them."""
    return sum(1 for d, _ in s.wire if d == "in") == sum(1 for st in steps if st["dir"] == "in")


def _servers(ready: Any) -> list[tuple[str, str]]:
    return [(server.name, server.status) for server in ready.mcp_servers]


def _statuses(steps: list[dict[str, Any]], thread: str) -> list[dict[str, Any]]:
    """The MCP server state lines of `thread` in `steps`."""
    return [st for st in steps if st["dir"] == "in" and st["msg"].get("method") == "mcpServer/startupStatus/updated"
            and st["msg"]["params"]["threadId"] == thread]


# `sessions` up to a point, the way abc drives it: start-up, a turn on A, the picker's list, /clear to B, a turn on
# B, /resume A in the window, a turn on A. Each test drives what comes before what it checks.


async def _first_turn_and_list(s: NvSession) -> tuple[SessionReady, list[Any], SessionList]:
    first = await s.ready()
    events = await s.turn(ONE)
    await s.orch.list_sessions()
    page = (await s.until(lambda e: isinstance(e, (SessionList, CallFailed))))[-1]
    assert isinstance(page, SessionList), page
    return first, events, page


async def _clear(s: NvSession) -> tuple[SessionReady, list[Any]]:
    await s.orch.new_session()
    fresh = (await s.until(_is_ready(B)))[-1]
    return fresh, await s.turn(TWO)


async def _resume_a(s: NvSession) -> tuple[SessionReady, list[Any], list[Any]]:
    await s.orch.open_session(A)
    opened = (await s.until(_is_ready(A)))[-1]
    history = await s.until(lambda e: isinstance(e, SessionHistory))
    return opened, history, await s.turn(THREE)


# --- 1. the picker lists the bridge's jobs ------------------------------------------------------------------------


async def test_the_picker_lists_the_bridges_jobs_with_the_app_that_made_them(tmp_path: Path) -> None:
    s = NvSession(tmp_path, "sessions")
    _, _, page = await _first_turn_and_list(s)
    assert s.params("thread/list") == [_list_params(tmp_path, sourceKinds=SOURCE_KINDS)]
    assert [(info.session_id, info.made_by, info.current) for info in page.sessions] == [
        (A, "abc", True), (JOB, "codex_exec", False)]
    job = page.sessions[1]
    assert job.preview == "Reply with the single word: pong. Do not run commands or change files."
    assert job.used_at == 1796788479.0  # recencyAt, as on the Codex route
    assert page.next_cursor is None
    await s.close()
    assert s.records("mismatch") == []


# --- 2. a job's session opens like any other ----------------------------------------------------------------------


async def test_a_jobs_session_opens_in_the_window_with_its_own_model_and_effort(tmp_path: Path) -> None:
    s = NvSession(tmp_path, "sessions")
    await _first_turn_and_list(s)
    await _clear(s)
    await _resume_a(s)
    await s.orch.open_session(JOB)
    opened = (await s.until(_is_ready(JOB)))[-1]
    assert (opened.model, opened.effort) == (MODEL, "low")  # the job's own; the window's was high
    history = (await s.until(lambda e: isinstance(e, SessionHistory)))[-1]
    replies = [e.text for turn in history.turns for e in turn.entries if getattr(e, "kind", None) == "message"]
    assert replies == ["pong", "pong"]  # the job's two turns, oldest first
    resume = s.params("thread/resume")[-1]
    assert resume["threadId"] == JOB and "model" not in resume and "effort" not in resume
    assert resume["config"] == s.params("thread/start")[0]["config"]
    events = await s.turn(RECALL)
    assert s.params("turn/start")[-1] == {"threadId": JOB, "input": [{"type": "text", "text": RECALL}]}
    assert _messages(events) == ["pong"] and _of(events, TurnEnded)[-1].status == "completed"
    assert _notices(events) == [METADATA]
    assert s.params("thread/unsubscribe")[-1] == {"threadId": A}
    await s.close()
    assert s.records("mismatch") == []


# --- 3. /clear ----------------------------------------------------------------------------------------------------


async def test_clear_names_the_window_s_model_carries_the_whole_bridge_and_shows_the_warning_again(
        tmp_path: Path) -> None:
    s = NvSession(tmp_path, "sessions")
    first, one, _ = await _first_turn_and_list(s)
    assert _notices(one) == [METADATA]
    fresh, two = await _clear(s)
    starts = s.params("thread/start")
    assert len(starts) == 2
    assert starts[1] == {"cwd": str(tmp_path), "approvalPolicy": "never", "sandbox": "workspace-write",
                         "model": MODEL, "config": starts[0]["config"]}
    assert "command" in starts[1]["config"]["mcp_servers"]["agent-bridge"]  # the whole server, not only its tools
    assert (fresh.model, fresh.effort, fresh.mode) == (MODEL, "high", first.mode)
    assert s.params("turn/start")[-1]["threadId"] == B and s.params("turn/start")[-1]["effort"] == "high"
    assert _notices(two) == [METADATA]  # once in the new session, though the old one showed it
    assert _messages(two) == ["two"]
    assert s.params("thread/unsubscribe") == [{"threadId": A}]
    await s.close()


# --- 4. /resume in the window -------------------------------------------------------------------------------------


async def test_resume_in_the_window_sends_no_model_or_effort_and_shows_the_warning_again(tmp_path: Path) -> None:
    s = NvSession(tmp_path, "sessions", settings=_settings(tmp_path, default_nvidia_effort="medium"))
    first, _, _ = await _first_turn_and_list(s)
    assert first.effort == "medium"
    _, two = await _clear(s)
    assert _notices(two) == [METADATA]
    opened, history, three = await _resume_a(s)
    resume = s.params("thread/resume")[0]
    assert resume == {"threadId": A, "excludeTurns": True, "cwd": str(tmp_path), "approvalPolicy": "never",
                      "sandbox": "workspace-write", "config": s.params("thread/start")[0]["config"]}
    assert (opened.model, opened.effort) == (MODEL, "high")  # A's own, saved with it; the window's is medium
    assert isinstance(history[-1], SessionHistory)
    assert s.params("turn/start")[-1] == {"threadId": A, "input": [{"type": "text", "text": THREE}]}
    assert _notices(three) == [METADATA] and _messages(three) == ["three"]
    assert s.params("thread/unsubscribe") == [{"threadId": A}, {"threadId": B}]
    await s.close()


# --- 5. --continue ------------------------------------------------------------------------------------------------


async def test_continue_starts_a_new_session_with_the_configured_model_and_effort_when_none_is_found(
        tmp_path: Path) -> None:
    s = NvSession(tmp_path, "continue_none")
    ready = await s.ready(continue_last=True)
    assert s.params("thread/list") == [_list_params(tmp_path)]  # the Codex route's params: no sourceKinds
    assert s.params("thread/start")[0]["model"] == MODEL and (ready.model, ready.effort) == (MODEL, "high")
    notices = await s.until(lambda e: isinstance(e, Notice))
    assert notices[-1] == Notice(CONTINUE_NONE)
    events = await s.turn("Reply with the single word: four. Use no tools.")
    assert s.params("turn/start")[0]["effort"] == "high"
    assert _messages(events) == ["four"]
    await s.close()
    assert s.records("mismatch") == []


async def test_continue_reopens_the_newest_abc_session_with_its_own_model_and_effort(tmp_path: Path) -> None:
    settings = _settings(tmp_path, default_nvidia_model="nvidia/configured-model", default_nvidia_effort="medium")
    s = NvSession(tmp_path, "continue_found", settings=settings)
    ready = await s.ready(continue_last=True)
    assert s.params("thread/list") == [_list_params(tmp_path)]  # no sourceKinds: the jobs never fill its pages
    resume = s.params("thread/resume")[0]
    assert resume["threadId"] == A and "model" not in resume and not s.params("thread/start")
    assert (ready.session_id, ready.model, ready.effort) == (A, MODEL, "high")  # the thread's own, not configured
    await s.until(lambda e: isinstance(e, SessionHistory))
    events = await s.turn("Reply with the single word: five. Use no tools.")
    assert "effort" not in s.params("turn/start")[0]
    assert _messages(events) == ["five"]
    await s.close()
    assert s.records("mismatch") == []


# --- 6. a bridge that fails in a session switched to --------------------------------------------------------------


async def test_a_bridge_that_fails_in_the_session_clear_starts_is_one_line_again(tmp_path: Path) -> None:
    s = NvSession(tmp_path, "switch_bridge_failed")
    await s.ready()
    await s.until(lambda e: isinstance(e, Notice))
    await s.orch.new_session()
    fresh = "00000000-0000-7000-8000-000000000003"
    await s.until(_is_ready(fresh))
    await s.until(lambda e: isinstance(e, Notice))
    await until(lambda: _replied(s, "thread/unsubscribe"))  # the recording's last line: all before it is read
    await s.close()
    events = s.events[:-1]  # up to SessionEnded
    assert _of(events, Notice) == [Notice(FAILED_LINE), Notice(FAILED_LINE)]  # one per session
    at = next(i for i, e in enumerate(events) if _is_ready(fresh)(e))
    assert events.index(Notice(FAILED_LINE), at) > at  # the new session's line comes after its SessionReady
    assert events[-1] == Notice(FAILED_LINE)
    assert [server.status for server in events[-2].mcp_servers] == ["failed"]
    assert s.records("mismatch") == []


async def test_a_bridge_that_fails_in_a_session_opened_in_the_window_is_one_line_after_its_history(
        tmp_path: Path) -> None:
    opened = "00000000-0000-7000-8000-000000000003"
    s = NvSession(tmp_path, "resume_bridge_failed")
    await s.ready()
    await s.until(lambda e: isinstance(e, Notice))
    seen = len(s.events)
    await s.orch.open_session(opened)
    await s.until(lambda e: isinstance(e, SessionHistory))
    await s.until(lambda e: isinstance(e, Notice) and e.text == FAILED_LINE, timeout=3.0)
    await until(lambda: _replied(s, "thread/unsubscribe"))  # the recording's last line: all before it is read
    await s.close()
    switched = s.events[seen:-1]  # up to SessionEnded
    ready = switched[0]
    assert isinstance(ready, SessionReady) and ready.session_id == opened
    assert [(server.name, server.status) for server in ready.mcp_servers] == [("agent-bridge", "failed")]
    assert isinstance(switched[1], SessionHistory) and len(switched[1].turns) == 3
    lines = [i for i, e in enumerate(switched) if isinstance(e, Notice) and e.text == FAILED_LINE]
    assert len(lines) == 1 and lines[0] > 1  # once, after its SessionReady and its history
    assert [e.text for e in _of(s.events, Notice)].count(FAILED_LINE) == 2  # one per session
    assert s.records("mismatch") == []


FRESH = "00000000-0000-7000-8000-000000000003"  # the thread /clear starts in `switch_bridge_failed`
ELSEWHERE = "00000000-0000-7000-8000-000000000099"  # a thread the window does not have


async def test_a_bridge_that_fails_again_in_a_session_opened_in_the_window_is_still_one_line(tmp_path: Path) -> None:
    """Composed: `resume_bridge_failed`, then the opened session's two bridge lines (starting, failed) played again
    after its history, as live lines of its thread (copied here)."""
    steps = _steps("resume_bridge_failed")
    steps += copy.deepcopy(_statuses(steps, FRESH))
    s = NvSession(tmp_path, steps)
    await s.ready()
    await s.until(lambda e: isinstance(e, Notice))
    await s.orch.open_session(FRESH)
    await s.until(lambda e: isinstance(e, SessionHistory))
    await until(lambda: _played(s, steps))
    await s.close()
    assert [e.text for e in _of(s.events, Notice)].count(FAILED_LINE) == 2  # one per session
    assert s.records("mismatch") == []


async def test_a_failed_bridge_of_the_old_session_does_not_hide_the_new_session_s_line(tmp_path: Path) -> None:
    """Composed: `switch_bridge_failed` without the new thread's `starting` line, so the first word of it on the
    bridge is `failed`, as the old session's last one was."""
    steps = _steps("switch_bridge_failed")
    steps.remove(next(st for st in _statuses(steps, FRESH) if st["msg"]["params"]["status"] == "starting"))
    s = NvSession(tmp_path, steps)
    await s.ready()
    await s.until(lambda e: isinstance(e, Notice))
    await s.orch.new_session()
    await s.until(_is_ready(FRESH))
    await until(lambda: _replied(s, "thread/unsubscribe"))  # the recording's last line: all before it is read
    await s.close()
    assert _of(s.events, Notice) == [Notice(FAILED_LINE), Notice(FAILED_LINE)]  # one per session
    assert s.records("mismatch") == []


async def test_the_bridge_failure_of_the_session_clear_starts_is_kept_behind_many_lines_of_other_threads(
        tmp_path: Path) -> None:
    """Composed: `switch_bridge_failed` with the new thread's two bridge lines moved before its `thread/start`
    reply, and ahead of them as many status lines of a thread the window does not have as a switch holds (a
    `thread/status/changed` of `resume_bridge_failed`, made that thread's). Until the reply names the new thread,
    every other thread's lines are held."""
    steps = _steps("switch_bridge_failed")
    mine = _statuses(steps, FRESH)
    for st in mine:
        steps.remove(st)
    other = next(st for st in _steps("resume_bridge_failed") if st["msg"].get("method") == "thread/status/changed")
    other["msg"]["params"]["threadId"] = ELSEWHERE
    asked = _at(steps, "thread/start", 1)
    steps[asked + 1:asked + 1] = [copy.deepcopy(other) for _ in range(HELD_LINES)] + mine
    s = NvSession(tmp_path, steps)
    await s.ready()
    await s.until(lambda e: isinstance(e, Notice))
    await s.orch.new_session()
    fresh = (await s.until(_is_ready(FRESH)))[-1]
    await until(lambda: _replied(s, "thread/unsubscribe"))  # the recording's last line: all before it is read
    await s.close()
    assert _servers(fresh) == [("agent-bridge", "failed")]
    events = s.events[s.events.index(fresh):]
    assert _of(events, Notice) == [Notice(FAILED_LINE)]  # the new session's own line, after its SessionReady
    assert s.records("mismatch") == []


async def test_a_line_of_an_earlier_subscription_of_a_session_being_reopened_is_not_read(tmp_path: Path) -> None:
    """Composed: `switch_bridge_lazy` with a bridge `failed` line of A (copied from `switch_bridge_failed`, whose
    first thread has A's id) between the `thread/read` that reopens A and its reply: a line of the subscription
    the window left, still on its way before A is resumed."""
    steps = _steps("switch_bridge_lazy")
    failed = next(st for st in _statuses(_steps("switch_bridge_failed"), A)
                  if st["msg"]["params"]["status"] == "failed")
    read = _at(steps, "thread/read")
    steps.insert(read + 1, failed)
    s = NvSession(tmp_path, steps)
    await s.ready()
    await s.turn(USAGE)
    await s.orch.new_session()
    await s.until(_is_ready("00000000-0000-7000-8000-000000000006"))
    await s.turn(USAGE)
    await s.orch.open_session(A)
    opened = (await s.until(_is_ready(A)))[-1]
    await s.until(lambda e: isinstance(e, SessionHistory))
    await s.turn(USAGE)  # the recording's last line ends it: all before it is read
    await s.close()
    assert _servers(opened) == [("agent-bridge", NOT_REPORTED)]
    assert Notice(FAILED_LINE) not in s.events and not any("did not start" in text for text in _notices(s.events))
    assert s.records("mismatch") == []


# --- 7. a bridge started late -------------------------------------------------------------------------------------


async def test_a_bridge_started_late_in_a_later_session_shows_no_line_and_its_tools_work(tmp_path: Path) -> None:
    """The bridge is not reported for a session switched to until its own thread reports it, at the first tool call:
    never the old session's state."""
    s = NvSession(tmp_path, "switch_bridge_lazy")
    await s.ready()
    usage = [("tool_call", "agent-bridge.usage", "inProgress"), ("tool_result", "agent-bridge.usage", "completed")]
    first = await s.turn(USAGE)
    await s.orch.new_session()
    fresh = (await s.until(_is_ready("00000000-0000-7000-8000-000000000006")))[-1]
    second = await s.turn(USAGE)
    await s.orch.open_session(A)
    opened = (await s.until(_is_ready(A)))[-1]
    await s.until(lambda e: isinstance(e, SessionHistory))
    third = await s.turn(USAGE)  # the recording's last line ends it: all before it is read
    await s.close()
    for events in (first, second, third):
        assert _calls(events) == usage and _messages(events) == ["done"]
        assert _of(events, TurnEnded)[-1].status == "completed"
    assert _servers(fresh) == _servers(opened) == [("agent-bridge", NOT_REPORTED)]
    for events in (second, third):
        # the late start: starting, then ready, inside the turn and right before the call
        late, = _of(events, SessionReady)
        assert _servers(late) == [("agent-bridge", "ready")]
        call = next(e for e in events if getattr(e, "event", None) is not None and e.event.kind == "tool_call")
        assert events.index(late) < events.index(call)
    assert len(_of(s.events, SessionHistory)) == 1  # one history, for the session reopened
    assert not any("did not start" in e.text for e in _of(s.events, Notice))
    assert not any("did not start" in text for text in _notices(s.events))
    last = [e for e in s.events if isinstance(e, SessionReady)][-1]
    assert [(server.name, server.status) for server in last.mcp_servers] == [("agent-bridge", "ready")]
    assert s.records("mismatch") == []


# --- 8. the mode is checked before anything is made ---------------------------------------------------------------


async def test_a_mode_that_cannot_be_had_ends_the_start_before_the_home_is_made(tmp_path: Path) -> None:
    for name, options in (("unknown", {"mode": "no-such-mode"}), ("full", {"mode": "full-access"})):
        s = NvSession(tmp_path / name, "turns")
        await s.start(**options)
        ended = await _ended(s)
        assert ended == SessionEnded("failed_to_start", None, mode_problem(options["mode"]))
        assert not s.log.exists()  # no process
        assert not (tmp_path / name / "codex-nvidia").exists()  # no home
        await s.orch.close()


# --- 9. a running job, refused ------------------------------------------------------------------------------------


async def test_a_session_held_by_a_running_job_is_refused_with_a_line_that_says_so(tmp_path: Path) -> None:
    running = "00000000-0000-7000-8000-000000000003"
    s = NvSession(tmp_path / "window", "running_job")
    first = await s.ready()
    await s.orch.list_sessions()
    page = (await s.until(lambda e: isinstance(e, SessionList)))[-1]
    assert s.params("thread/list") == [_list_params(tmp_path / "window", sourceKinds=SOURCE_KINDS)]
    assert [(info.session_id[-4:], info.made_by) for info in page.sessions] == [
        ("0003", "codex_exec"), ("0004", "codex_exec")]
    await s.orch.open_session(running)
    got = await s.until(lambda e: isinstance(e, CallFailed))
    assert got[-1] == CallFailed("open_session", IN_USE.format(id=running))
    assert IN_USE.format(id=running) == (
        f"Codex session {running} is in use elsewhere: a bridge job may still be running in it, or another window "
        "has it open. Try again when it is done.")
    assert not any(isinstance(e, SessionReady) and e.session_id != first.session_id for e in s.events)
    assert not s.params("thread/unsubscribe")
    await s.close()
    assert s.records("mismatch") == []

    # Variant: the start-up form. The handshake, then the recorded `thread/read` and refused `thread/resume` of the
    # running job's session, as `--resume` writes them.
    steps = _steps("running_job")
    start = _at(steps, "thread/start")
    read = _at(steps, "thread/read")
    variant = steps[:start] + steps[read:]
    assert [st["msg"].get("method") for st in variant[start:]] == ["thread/read", None, "thread/resume", None]
    assert "already has an active writer" in json.dumps(variant[-1])
    at_start = NvSession(tmp_path / "start", variant)
    await at_start.start(resume=running)
    ended = await _ended(at_start)
    assert ended == SessionEnded("failed_to_start", None, IN_USE_AT_START.format(id=running))
    assert at_start.records("mismatch") == []

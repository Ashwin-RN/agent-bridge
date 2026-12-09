"""Sessions in one window on Codex (`new_session`, `open_session`, `list_sessions`), played against captures.

`switch` and `picker` are sanitised captures of Codex 0.172.0 driven by a probe client, not by abc: the probe
made calls abc never makes (`thread/loaded/list`, a second `thread/unsubscribe`, a turn on a thread it had left).
So every test here composes its steps in memory from recorded pieces, cut at the calls abc makes, and its
docstring says what was put together:

- `switch`: start-up and a turn on thread A; a second `thread/start` (thread B) and its lines; the unsubscribe of
  A; a turn on B; the `thread/resume` of A and its lines; a turn on A that recalls the first.
- `picker`: start-up; three `thread/list` pages; a `thread/start` (a fresh thread F); the `thread/resume` of a
  saved session S while F is loaded, with its lines; S's history page; the unsubscribe of F; a refused
  `thread/resume` of a session another process holds.
- Every opening sends `thread/read` first, as at start-up; neither capture holds one before its resume, so the
  `thread/read` recorded in `resume_steer` is put in front (`_read_piece`, from `test_chat_codex_resume`), with
  the test's folder as the session's folder unless a test says otherwise.
- The stand-in matches what the adapter writes by method only, so a recorded call stands for abc's own, whose
  params each test checks.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest
from test_chat_codex import THREAD, Session, _activity, _at, _method, _of, _steps
from test_chat_codex_resume import _call, _not_loaded, _read_piece

from agent_bridge.chat.codex import (
    HELD_IN_WINDOW,
    HELD_LINES,
    MODE_SWITCHING,
    MODES,
    NEW_SESSION_REFUSED,
    NOT_REPORTED,
    SAME_SESSION,
    SETTINGS_UPDATE,
    SESSIONS_PAGE,
    SWITCH_TURN,
    SWITCHING,
    jobs_running,
)
from agent_bridge.chat.contract import (
    ApprovalClosed,
    ApprovalRequested,
    Busy,
    CallFailed,
    Notice,
    OrchestratorError,
    SessionHistory,
    SessionList,
    SessionReady,
    TurnEnded,
    TurnStarted,
    UsageUpdated,
)

A = THREAD  # the first thread of `switch`
B = "00000000-0000-7000-8000-000000000005"  # the second thread of `switch`
FRESH = "00000000-0000-7000-8000-000000000018"  # the thread `picker` starts
SAVED = "00000000-0000-7000-8000-000000000002"  # the saved session `picker` reopens
HELD = "00000000-0000-7000-8000-000000000003"  # the session another process holds in `picker`
MISSING = "00000000-0000-7000-8000-000000000098"  # no session has this id
ELSEWHERE = "00000000-0000-7000-8000-000000000099"  # a thread the window does not have
LIST_CURSOR = "2026-12-08T11:35:25.886Z|00000000-0000-7000-8000-000000000007"  # `picker`'s recorded nextCursor
OTHER_WINDOW = HELD_IN_WINDOW


def _bridge_env(tmp_path: Path) -> dict[str, str]:
    """The bridge state folder a session is started with, so the config carries it."""
    return {"AGENT_BRIDGE_STATE_DIR": str(tmp_path / "bridge-state")}


def _pinned(config: dict[str, Any], tmp_path: Path) -> bool:
    """The config carries the bridge approvals and the bridge state folder."""
    server = config["mcp_servers"]["agent-bridge"]
    return server["env"] == _bridge_env(tmp_path) and server["tools"]["run"] == {"approval_mode": "approve"}


def _usage() -> list[dict[str, Any]]:
    """The usage read recorded in `usage`: its reply names rate limits and no context."""
    return _call(_steps("usage"), "account/rateLimits/read")


def _nth(steps: list[dict[str, Any]], method: str, n: int, direction: str) -> int:
    return [i for i, st in enumerate(steps)
            if st["dir"] == direction and isinstance(st.get("msg"), dict) and st["msg"].get("method") == method][n]


def _cut(steps: list[dict[str, Any]], start: int, end: int) -> list[dict[str, Any]]:
    return copy.deepcopy(steps[start:end])


def _as_thread(steps: list[dict[str, Any]], old: str, new: str) -> list[dict[str, Any]]:
    """`steps` with every mention of thread `old` made `new`."""
    return json.loads(json.dumps(steps).replace(old, new))


class Switch:
    """`switch`, cut at the calls abc makes."""

    def __init__(self) -> None:
        sw = _steps("switch")
        start_b = _nth(sw, "thread/start", 1, "out")
        self.start = _cut(sw, 0, start_b)  # start-up on A, then a turn on A ("alpha")
        self.fresh = _cut(sw, start_b, _nth(sw, "thread/loaded/list", 0, "out"))  # thread/start of B, its lines
        self.unsubscribe = _call(sw, "thread/unsubscribe", 0)
        self.turn_b = _cut(sw, _nth(sw, "turn/start", 1, "out"), _nth(sw, "turn/completed", 1, "in") + 1)
        self.resume_a = _cut(sw, _nth(sw, "thread/resume", 0, "out"), _nth(sw, "thread/loaded/list", 2, "out"))
        self.turn_a = _cut(sw, _nth(sw, "turn/start", 3, "out"), _nth(sw, "turn/completed", 2, "in") + 1)
        self.rename = _cut(sw, _nth(sw, "thread/name/set", 0, "out"), _nth(sw, "thread/list", 0, "out"))
        self.alpha_turn = _cut(sw, _nth(sw, "turn/start", 0, "out"), _nth(sw, "turn/completed", 0, "in") + 1)


class Picker:
    """`picker`, cut at the calls abc makes."""

    def __init__(self) -> None:
        pk = _steps("picker")
        self.start = _cut(pk, 0, _nth(pk, "thread/list", 0, "out"))  # handshake only
        self.fresh = _cut(pk, _nth(pk, "thread/start", 0, "out"), _nth(pk, "thread/list", 1, "out"))
        self.list_first = _call(pk, "thread/list", 0)
        self.list_after = _call(pk, "thread/list", 2)  # after the reopening: S is loaded here
        self.resume = _cut(pk, _nth(pk, "thread/resume", 0, "out"), _nth(pk, "thread/turns/list", 0, "out"))
        self.turns = _call(pk, "thread/turns/list", 0)
        self.unsubscribe = _call(pk, "thread/unsubscribe", 0)
        self.held = _call(pk, "thread/resume", 1)  # refused: another process holds the session

    @property
    def base(self) -> list[dict[str, Any]]:
        """Start-up with a fresh thread F that has had no turn."""
        return self.start + self.fresh


def _ready_with(events: list[Any], session_id: str) -> bool:
    return any(isinstance(e, SessionReady) and e.session_id == session_id for e in events)


def _is_ready(session_id: str):
    return lambda e: isinstance(e, SessionReady) and e.session_id == session_id


def _methods(s: Session) -> list[str]:
    return [m.get("method") for m in s.written() if m.get("method")]


def _turn_on(thread: str) -> list[dict[str, Any]]:
    """`switch`'s last turn (on A, it recalls "alpha"), made a turn of `thread`."""
    return _as_thread(Switch().turn_a, A, thread)


def _resume_reply(steps: list[dict[str, Any]]) -> dict[str, Any]:
    at = _at(steps, _method("thread/resume"))
    ask = steps[at]["msg"]["id"]
    return next(st["msg"] for st in steps[at:] if st["dir"] == "in" and "method" not in st["msg"] and st["msg"].get("id") == ask)


# --- a fresh session ----------------------------------------------------------------------------------------


async def test_a_fresh_session_starts_a_thread_with_the_window_s_folder_mode_model_and_config_then_leaves_the_old(
        tmp_path: Path) -> None:
    """Composed: `switch` start-up and turn on A, B's `thread/start`, the unsubscribe of A, a turn on B."""
    sw = Switch()
    s = Session(tmp_path, sw.start + sw.fresh + sw.unsubscribe + sw.turn_b, bridge_env=_bridge_env(tmp_path))
    first = await s.ready()
    assert first.capabilities.sessions
    await s.turn("Reply with the single word alpha.")
    await s.orch.new_session()
    got = await s.until(_is_ready(B))
    assert _ready_with(got, B), got
    fresh = got[-1]
    assert (fresh.model, fresh.effort, fresh.mode, fresh.name) == (first.model, first.effort, first.mode, None)
    starts = s.params("thread/start")
    assert len(starts) == 2
    mode = MODES[first.mode]
    assert starts[1] == {"cwd": str(tmp_path), "approvalPolicy": mode.approval_policy, "sandbox": mode.sandbox,
                         "model": first.model, "config": starts[0]["config"]}
    assert _pinned(starts[1]["config"], tmp_path)  # the bridge approvals and the bridge state folder
    events = await s.turn("Did I ask you for a single word earlier in this conversation?")
    assert _of(events, TurnEnded)[-1].status == "completed"
    turn = s.params("turn/start")[-1]
    assert turn["threadId"] == B
    assert turn["effort"] == first.effort  # the window's effort goes with each turn of the fresh thread
    assert _methods(s)[-3:-1] == ["thread/start", "thread/unsubscribe"]
    assert s.params("thread/unsubscribe") == [{"threadId": A}]
    assert s.records("mismatch") == []
    await s.close()


async def test_a_fresh_session_refused_by_codex_leaves_the_window_in_its_session(tmp_path: Path) -> None:
    """Composed: `switch` start-up and turn on A, B's `thread/start` answered with an error written here (no
    capture holds a refused `thread/start` in an open window), then the turn on A that `switch` ends with."""
    sw = Switch()
    refused = [copy.deepcopy(sw.fresh[0]),
               {"dir": "in", "msg": {"id": sw.fresh[0]["msg"]["id"], "error": {"code": -32603, "message": "no room"}}}]
    s = Session(tmp_path, sw.start + refused + sw.turn_a)
    await s.ready()
    await s.turn("Reply with the single word alpha.")
    await s.orch.new_session()
    got = await s.until(lambda e: isinstance(e, CallFailed))
    assert got[-1] == CallFailed("new_session", NEW_SESSION_REFUSED.format(message="no room"))
    assert not any(isinstance(e, SessionReady) for e in got)
    events = await s.turn("Which single word did I ask you for earlier?")
    assert s.params("turn/start")[-1]["threadId"] == A
    assert "alpha" in "".join(e.text for e in _activity(events, "message"))
    assert "thread/unsubscribe" not in _methods(s)
    await s.close()


async def test_the_name_and_the_context_meter_are_the_fresh_session_s(tmp_path: Path) -> None:
    """Composed: `switch` start-up and turn on A, its `/rename`, B's `thread/start`, the unsubscribe of A, then the
    usage read recorded in `usage` (its rate limits, no context of its own)."""
    sw = Switch()
    s = Session(tmp_path, sw.start + sw.rename + sw.fresh + sw.unsubscribe + _usage())
    await s.ready()
    turn = await s.turn("Reply with the single word alpha.")
    assert any(isinstance(e, UsageUpdated) and e.context_used for e in turn)
    await s.orch.run_command("rename", "first probe")
    named = await s.until(lambda e: isinstance(e, SessionReady) and e.name == "first probe")
    assert named
    await s.orch.new_session()
    fresh = (await s.until(_is_ready(B)))[-1]
    assert fresh.name is None
    await s.orch.refresh_usage()
    got = await s.until(lambda e: isinstance(e, UsageUpdated))
    assert got[-1].limits and got[-1].context_used is None and got[-1].context_size is None
    await s.close()


async def test_a_rename_answered_after_the_switch_does_not_name_the_fresh_session(tmp_path: Path) -> None:
    """Composed: `switch` start-up and turn on A, then its `thread/name/set` and B's `thread/start` written
    together, B's reply and lines played before the rename's reply, then the unsubscribe of A."""
    sw = Switch()
    rename_call, rename_reply = sw.rename[0], sw.rename[1:]
    steps = sw.start + [rename_call, sw.fresh[0]] + sw.fresh[1:] + rename_reply + sw.unsubscribe + _usage()
    s = Session(tmp_path, steps)
    await s.ready()
    await s.turn("Reply with the single word alpha.")
    await s.orch.run_command("rename", "first probe")
    await s.orch.new_session()
    await s.until(_is_ready(B))
    await s.orch.refresh_usage()  # its reply comes after the rename's: every line before it has been read
    got = await s.until(lambda e: isinstance(e, UsageUpdated))
    assert got and isinstance(got[-1], UsageUpdated) and got[-1].limits, got
    assert not any(isinstance(e, SessionReady) and e.name == "first probe" for e in got), got
    assert not any(isinstance(e, Notice) and "first probe" in e.text for e in got), got
    assert s.records("mismatch") == []
    await s.close()


async def test_a_fresh_session_in_plan_sets_the_plan_collaboration_mode_before_it_is_ready(tmp_path: Path) -> None:
    """Composed: `plan_flow`'s start-up in plan (its `thread/settings/update` included), `switch`'s
    `thread/start` of B, `plan_flow`'s settings update again for B, then the unsubscribe of the first thread.
    Setting plan on a second thread of the process was not recorded."""
    plan = _steps("plan_flow")
    update = _nth(plan, SETTINGS_UPDATE, 0, "out")
    sw = Switch()
    s = Session(tmp_path, _cut(plan, 0, update + 2) + sw.fresh + _cut(plan, update, update + 2) + sw.unsubscribe)
    first = await s.ready(mode="plan")
    await s.orch.new_session()
    fresh = (await s.until(_is_ready(B)))[-1]
    assert fresh.mode == "plan"
    assert s.params("thread/start")[1]["sandbox"] == MODES["plan"].sandbox
    assert s.params(SETTINGS_UPDATE)[1] == {"threadId": B, "collaborationMode": {
        "mode": MODES["plan"].collaboration,
        "settings": {"model": first.model, "reasoning_effort": first.effort, "developer_instructions": None}}}
    await s.close()


async def test_lines_of_other_threads_held_before_the_fresh_thread_is_named_leave_room_for_its_own(
        tmp_path: Path) -> None:
    """Composed: as for a fresh session in plan, with as many status lines of a thread the window does not have as a
    switch holds (a `thread/status/changed` of A, made that thread's) before B's `thread/start` reply, and B's
    context reading of its turn (`thread/tokenUsage/updated`) after the reply, before the plan update's reply: once
    the reply names B, the other threads' lines are let go and B's own is read when the switch is done."""
    plan = _steps("plan_flow")
    update = _nth(plan, SETTINGS_UPDATE, 0, "out")
    sw = Switch()
    other = _as_thread([next(st for st in sw.start if st["msg"].get("method") == "thread/status/changed")], A,
                       ELSEWHERE)[0]
    usage = copy.deepcopy(next(st for st in sw.turn_b if st["msg"].get("method") == "thread/tokenUsage/updated"))
    fresh = sw.fresh[:1] + [copy.deepcopy(other) for _ in range(HELD_LINES)] + sw.fresh[1:] + [usage]
    s = Session(tmp_path, _cut(plan, 0, update + 2) + fresh + _cut(plan, update, update + 2) + sw.unsubscribe)
    await s.ready(mode="plan")
    await s.orch.new_session()
    ready = (await s.until(_is_ready(B)))[-1]
    await s.until(lambda e: isinstance(e, UsageUpdated) and e.context_used is not None)
    read = [e for e in s.events if isinstance(e, UsageUpdated) and e.context_used is not None]
    assert [e.context_used for e in read] == [usage["msg"]["params"]["tokenUsage"]["last"]["totalTokens"]]
    assert s.events.index(ready) < s.events.index(read[0])
    await s.close()


# --- opening a saved session --------------------------------------------------------------------------------


def _open_steps(tmp_path: Path, folder: str | None = None) -> list[dict[str, Any]]:
    """Composed: `picker` start-up with F, `thread/read` (from `resume_steer`, in `folder`), S's `thread/resume`
    and lines, its history page, the unsubscribe of F, then `switch`'s last turn (it is on the same id as S)."""
    pk = Picker()
    return (pk.base + _read_piece(folder or str(tmp_path)) + pk.resume + pk.turns + pk.unsubscribe
            + Switch().turn_a)


async def test_opening_a_session_reads_resumes_with_the_config_loads_one_page_then_ready_then_history(
        tmp_path: Path) -> None:
    steps = _open_steps(tmp_path)
    usage = next(st["msg"]["params"] for st in steps if st["dir"] == "in" and isinstance(st.get("msg"), dict)
                 and st["msg"].get("method") == "thread/tokenUsage/updated" and st["msg"]["params"]["threadId"] == SAVED)
    s = Session(tmp_path, steps, bridge_env=_bridge_env(tmp_path))
    first = await s.ready()
    assert first.session_id == FRESH
    await s.orch.open_session(SAVED)
    got = await s.until(lambda e: isinstance(e, SessionHistory))
    ready_at = next(i for i, e in enumerate(got) if isinstance(e, SessionReady) and e.session_id == SAVED)
    assert isinstance(got[ready_at + 1], SessionHistory)  # the history comes right after it
    # S's usage, which Codex sent right after the resume reply, is held until S is ready, then read as S's
    later = await s.until(lambda e: isinstance(e, UsageUpdated))
    assert later and later[-1].context_used == usage["tokenUsage"]["last"]["totalTokens"]
    methods = _methods(s)
    at = methods.index("thread/read")
    assert methods[at:at + 3] == ["thread/read", "thread/resume", "thread/turns/list"]
    resume = s.params("thread/resume")[0]
    mode = MODES[first.mode]
    assert resume == {"threadId": SAVED, "excludeTurns": True, "cwd": str(tmp_path),
                      "approvalPolicy": mode.approval_policy, "sandbox": mode.sandbox,
                      "config": s.params("thread/start")[0]["config"]}
    assert _pinned(resume["config"], tmp_path)  # the bridge approvals and the bridge state folder
    assert s.params("thread/turns/list")[-1] == {"threadId": SAVED, "limit": 20, "itemsView": "full"}
    events = await s.turn("Which single word did I ask you for earlier?")
    assert s.params("turn/start")[-1]["threadId"] == SAVED
    assert s.params("thread/unsubscribe") == [{"threadId": FRESH}]
    assert _of(events, TurnEnded)[-1].status == "completed"
    assert s.records("mismatch") == []
    await s.close()


async def test_an_opened_session_has_the_model_and_effort_it_last_had_and_the_window_keeps_its_mode(
        tmp_path: Path) -> None:
    steps = _open_steps(tmp_path)
    recorded = _resume_reply(steps)["result"]
    s = Session(tmp_path, steps)
    await s.ready(model="a-model-asked-for", effort="minimal", mode="ask")
    await s.orch.open_session(SAVED)
    opened = (await s.until(_is_ready(SAVED)))[-1]
    assert (opened.model, opened.effort, opened.mode) == (recorded["model"], recorded["reasoningEffort"], "ask")
    assert recorded["model"] != "a-model-asked-for" and recorded["reasoningEffort"] != "minimal"
    resume = s.params("thread/resume")[0]
    assert "model" not in resume
    assert (resume["approvalPolicy"], resume["sandbox"]) == (MODES["ask"].approval_policy, MODES["ask"].sandbox)
    await s.until(lambda e: isinstance(e, SessionHistory))
    await s.turn("Which single word did I ask you for earlier?")
    assert "effort" not in s.params("turn/start")[-1]  # nothing asked for at start-up overrides the session's own
    await s.close()


async def test_a_session_saved_with_full_access_opens_in_the_window_s_mode_and_full_access_does_not_come_back(
        tmp_path: Path) -> None:
    """Composed: as `_open_steps`, with the `thread/resume` reply's policy and sandbox written as full access
    (`never`, `dangerFullAccess`): no capture has a session saved in full access."""
    steps = copy.deepcopy(_open_steps(tmp_path))
    reply = _resume_reply(steps)["result"]
    assert "sandbox" in reply and "approvalPolicy" in reply  # the recorded reply has both, so writing them is fair
    reply["approvalPolicy"], reply["sandbox"] = "never", {"type": "dangerFullAccess"}
    s = Session(tmp_path, steps)
    await s.ready(mode="ask")
    before = len(_methods(s))
    await s.orch.open_session(SAVED)
    opened = (await s.until(_is_ready(SAVED)))[-1]
    assert opened.mode == "ask"
    resume = s.params("thread/resume")[0]
    assert (resume["approvalPolicy"], resume["sandbox"]) == (MODES["ask"].approval_policy, MODES["ask"].sandbox)
    await s.until(lambda e: isinstance(e, SessionHistory))
    assert "thread/settings/update" not in _methods(s)[before:]
    await s.turn("Which single word did I ask you for earlier?")
    start = s.params("turn/start")[-1]
    assert start.get("approvalPolicy") in (None, MODES["ask"].approval_policy)
    assert "dangerFullAccess" not in json.dumps(start)
    await s.close()


async def test_a_session_open_in_another_window_leaves_the_current_one_in_place(tmp_path: Path) -> None:
    """Composed: `picker` start-up with F, `thread/read` (from `resume_steer`, last used in another folder), the
    refused `thread/resume` of the held session, then `switch`'s last turn made a turn of F."""
    pk = Picker()
    s = Session(tmp_path, pk.base + _read_piece() + pk.held + _turn_on(FRESH))
    await s.ready()
    await s.orch.open_session(HELD)
    got = await s.until(lambda e: isinstance(e, CallFailed))
    assert got[-1] == CallFailed("open_session", OTHER_WINDOW.format(id=HELD))
    assert not any(isinstance(e, SessionReady) and e.session_id != FRESH for e in got)
    assert s.params("thread/resume")[0]["config"] == s.params("thread/start")[0]["config"]
    events = await s.turn("Which single word did I ask you for earlier?")
    assert s.params("turn/start")[-1]["threadId"] == FRESH
    assert _of(events, TurnEnded)[-1].status == "completed"
    assert "thread/unsubscribe" not in _methods(s)
    # the refused session's folder line is not left over for later
    assert not any(isinstance(e, Notice) and "last used in" in e.text for e in s.events)
    await s.close()


async def test_a_session_that_does_not_exist_leaves_the_current_one_in_place(tmp_path: Path) -> None:
    """Composed: `picker` start-up with F, `thread/read` answered as for a session that does not exist, the
    refused `thread/resume` of `picker` with the error fact 7 records for an id with no saved session, then
    `switch`'s last turn made a turn of F."""
    pk = Picker()
    refused = copy.deepcopy(pk.held)
    refused[1]["msg"]["error"]["message"] = f"no rollout found for thread id {MISSING}"
    s = Session(tmp_path, pk.base + _not_loaded(MISSING) + refused + _turn_on(FRESH))
    await s.ready()
    await s.orch.open_session(MISSING)
    got = await s.until(lambda e: isinstance(e, CallFailed))
    assert got[-1] == CallFailed("open_session", f"Codex has no session with the id {MISSING}.")
    await s.turn("Which single word did I ask you for earlier?")
    assert s.params("turn/start")[-1]["threadId"] == FRESH
    await s.close()


async def test_opening_the_session_the_window_is_in_raises_and_writes_nothing(tmp_path: Path) -> None:
    pk = Picker()
    s = Session(tmp_path, pk.base)
    await s.ready()
    before = len(s.written())
    with pytest.raises(OrchestratorError) as refused:
        await s.orch.open_session(FRESH)
    assert str(refused.value) == SAME_SESSION.format(id=FRESH)
    assert len(s.written()) == before
    await s.close()


# --- the list -----------------------------------------------------------------------------------------------


async def test_the_list_gives_each_session_s_fields_newest_first_and_the_cursor_for_more(tmp_path: Path) -> None:
    """Composed: `picker` start-up with F, then its first `thread/list` twice (the second for the next page)."""
    pk = Picker()
    s = Session(tmp_path, pk.base + pk.list_first + copy.deepcopy(pk.list_first))
    await s.ready()
    await s.orch.list_sessions()
    page = (await s.until(lambda e: isinstance(e, SessionList)))[-1]
    assert s.params("thread/list")[0] == {"cwd": str(tmp_path), "sortKey": "updated_at", "limit": SESSIONS_PAGE}
    assert (page.cursor, page.next_cursor) == (None, LIST_CURSOR)
    first = page.sessions[0]
    assert (first.session_id, first.name, first.used_at, first.made_by, first.current) == (
        SAVED, None, 1796739158.0, "probe", False)  # recencyAt, not updatedAt (1796739090)
    assert first.preview.startswith("Remember the word marigold.")
    named = {info.session_id[-4:]: info.name for info in page.sessions if info.name}
    assert named == {"0003": "named while busy", "0007": "first probe"}
    assert not any(info.current for info in page.sessions)  # F never had a turn, so it is not listed (fact 7)
    await s.orch.list_sessions(LIST_CURSOR)
    second = (await s.until(lambda e: isinstance(e, SessionList)))[-1]
    assert s.params("thread/list")[1]["cursor"] == LIST_CURSOR
    assert second.cursor == LIST_CURSOR
    await s.close()


async def test_the_list_marks_the_session_the_window_is_in(tmp_path: Path) -> None:
    """Composed as for opening a session, then `picker`'s last `thread/list` (S loaded) in place of the turn."""
    pk = Picker()
    s = Session(tmp_path, pk.base + _read_piece(str(tmp_path)) + pk.resume + pk.turns + pk.unsubscribe
                + pk.list_after)
    await s.ready()
    await s.orch.open_session(SAVED)
    await s.until(lambda e: isinstance(e, SessionHistory))
    await s.orch.list_sessions()
    page = (await s.until(lambda e: isinstance(e, SessionList)))[-1]
    assert [info.session_id for info in page.sessions if info.current] == [SAVED]
    await s.close()


# --- refusals -----------------------------------------------------------------------------------------------


async def test_with_a_turn_open_each_call_is_refused_and_nothing_is_written(tmp_path: Path) -> None:
    """Composed: `switch` start-up and the first turn up to its `turn/started`, which then never ends."""
    sw = Switch()
    started = _at(sw.start, _method("turn/started"))
    s = Session(tmp_path, sw.start[:started + 1])
    await s.ready()
    await s.orch.send("Reply with the single word alpha.")
    await s.until(lambda e: isinstance(e, TurnStarted))
    before = len(s.written())
    for call in (s.orch.new_session(), s.orch.list_sessions(), s.orch.open_session(B)):
        with pytest.raises(Busy, match=SWITCH_TURN):
            await call
    assert len(s.written()) == before
    await s.close()


async def test_with_a_bridge_job_running_the_two_switches_are_refused_with_the_count(tmp_path: Path) -> None:
    """`bridge_job2`'s start-up and turn A: it leaves the job scout-idle running."""
    from test_chat_codex_jobs import _job2

    job2 = _job2()
    s = Session(tmp_path, job2["start"] + job2["turn_a"], close_cancel_seconds=0.3)
    await s.ready()
    await s.turn("start one")
    before = len(s.written())
    line = jobs_running(1)
    assert "1 sub-agent job of this conversation is still running" in line and "Ctrl+T, then x" in line
    for call in (s.orch.new_session(), s.orch.open_session(MISSING)):
        with pytest.raises(Busy) as refused:
            await call
        assert str(refused.value) == line
    assert len(s.written()) == before
    await s.close()


async def test_with_a_bridge_job_running_the_list_is_refused_so_resume_opens_no_picker(tmp_path: Path) -> None:
    """`bridge_job2`'s start-up and turn A, as above: the list is how `/resume` starts, and `/resume` is refused
    while a job of the conversation runs."""
    from test_chat_codex_jobs import _job2

    job2 = _job2()
    s = Session(tmp_path, job2["start"] + job2["turn_a"], close_cancel_seconds=0.3)
    await s.ready()
    await s.turn("start one")
    before = len(s.written())
    with pytest.raises(Busy) as refused:
        await s.orch.list_sessions()
    assert str(refused.value) == jobs_running(1)
    assert len(s.written()) == before
    await s.close()


async def test_while_a_switch_is_on_its_way_a_message_is_refused(tmp_path: Path) -> None:
    """Composed: `picker` start-up with F, then a `thread/read` that is never answered."""
    pk = Picker()
    s = Session(tmp_path, pk.base + _read_piece()[:1] + [{"dir": "hang"}])
    await s.ready()
    await s.orch.open_session(SAVED)
    with pytest.raises(Busy, match=SWITCHING):
        await s.orch.send("hello")
    with pytest.raises(Busy, match=SWITCHING):
        await s.orch.new_session()
    assert "turn/start" not in _methods(s)
    await s.close()


async def test_while_a_mode_switch_is_unanswered_each_switch_is_refused_then_clear_starts_in_the_mode_in_force(
        tmp_path: Path) -> None:
    """Composed: `switch` start-up and turn on A, a switch to ask answered with an error after a pause (written
    here: no capture has a refused update), then B's `thread/start` and the unsubscribe of A. A fresh session
    started meanwhile would be started in the mode asked for and reported in the one Codex left in force."""
    sw = Switch()
    ask = {"dir": "out", "msg": {"id": 901, "method": SETTINGS_UPDATE, "params": {}}}
    refused = [ask, {"dir": "sleep", "s": 0.3},
               {"dir": "in", "msg": {"id": 901, "error": {"code": -32600, "message": "not now"}}}]
    s = Session(tmp_path, sw.start + refused + sw.fresh + sw.unsubscribe)
    first = await s.ready()
    await s.turn("Reply with the single word alpha.")
    await s.orch.set_mode("ask")
    before = len(s.written())
    for call in (s.orch.new_session(), s.orch.list_sessions(), s.orch.open_session(B)):
        with pytest.raises(Busy, match=MODE_SWITCHING):
            await call
    assert len(s.written()) == before
    await s.until(lambda e: isinstance(e, CallFailed) and e.call == "set_mode")
    await s.orch.new_session()
    fresh = (await s.until(_is_ready(B)))[-1]
    assert fresh.mode == first.mode != "ask"
    started = s.params("thread/start")[1]
    assert (started["approvalPolicy"], started["sandbox"]) == (MODES[fresh.mode].approval_policy,
                                                               MODES[fresh.mode].sandbox)
    assert s.records("mismatch") == []
    await s.close()


async def test_a_fresh_session_s_servers_are_not_reported_until_its_own_thread_reports_them(tmp_path: Path) -> None:
    """Composed: `switch` start-up and turn on A, B's `thread/start` and its lines, the unsubscribe of A, then the
    turn on B. A reports its three servers ready; B reports only server-b and server-c, starting after its
    `thread/start` reply and ready during its turn, and never agent-bridge."""
    sw = Switch()
    s = Session(tmp_path, sw.start + sw.fresh + sw.unsubscribe + sw.turn_b)
    await s.ready()
    await s.turn("Reply with the single word alpha.")
    servers = lambda ready: [(server.name, server.status) for server in ready.mcp_servers]  # noqa: E731
    before = [e for e in s.events if isinstance(e, SessionReady)][-1]
    assert servers(before) == [("server-b", "ready"), ("agent-bridge", "ready"), ("server-c", "ready")]
    await s.orch.new_session()
    fresh = (await s.until(_is_ready(B)))[-1]
    assert servers(fresh) == [("server-b", NOT_REPORTED), ("agent-bridge", NOT_REPORTED), ("server-c", NOT_REPORTED)]
    events = await s.turn("Which single word did I ask you for earlier?")
    later = [e for e in events if isinstance(e, SessionReady)]
    assert [servers(e) for e in later] == [[("server-b", "ready"), ("agent-bridge", NOT_REPORTED),
                                            ("server-c", "ready")]]
    assert s.records("mismatch") == []
    await s.close()


# --- a thread left ------------------------------------------------------------------------------------------


async def test_a_line_of_a_thread_the_window_left_is_not_read(tmp_path: Path) -> None:
    """Composed: as for a fresh session, with B's turn holding the command approval recorded in
    `approve_command` (made B's), then that capture's `serverRequest/resolved` copied as a line of A (the thread
    left) naming the same request, the usage read from `usage` to mark the point, then the answer and the
    capture's own `serverRequest/resolved` for B. Such a line of another thread counts for a sub-agent; one of a
    thread left must not close the session's request."""
    sw = Switch()
    approve = _steps("approve_command")
    request = copy.deepcopy(next(st for st in approve if st["msg"].get("method") == "item/commandExecution/requestApproval"))
    resolved = copy.deepcopy(next(st for st in approve if st["msg"].get("method") == "serverRequest/resolved"))
    turn = copy.deepcopy(sw.turn_b)
    started = turn[_at(turn, _method("turn/started"))]["msg"]["params"]
    request["msg"]["params"].update(threadId=B, turnId=started["turn"]["id"])
    of_a = copy.deepcopy(resolved)
    of_a["msg"]["params"]["threadId"] = A
    of_b = copy.deepcopy(resolved)
    of_b["msg"]["params"]["threadId"] = B
    answer = {"dir": "out", "msg": {"id": request["msg"]["id"], "result": {"decision": "accept"}}}
    at = _at(turn, _method("turn/started")) + 1
    steps = (sw.start + sw.fresh + sw.unsubscribe + turn[:at] + [request, of_a] + _usage() + [answer, of_b]
             + turn[at:])
    s = Session(tmp_path, steps)
    await s.ready()
    await s.turn("Reply with the single word alpha.")
    await s.orch.new_session()
    await s.until(_is_ready(B))
    await s.orch.send("Did I ask you for a single word earlier in this conversation?")
    asked = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    assert isinstance(asked, ApprovalRequested)
    await s.orch.refresh_usage()
    got = await s.until(lambda e: isinstance(e, UsageUpdated) and bool(e.limits))
    assert not _of(got, ApprovalClosed), got  # A's line did not close B's request
    await s.orch.answer(asked.request_id, "allow")
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert _of(events, TurnEnded)[-1].status == "completed"
    assert s.records("mismatch") == []
    await s.close()


async def test_a_request_of_a_thread_the_window_left_is_refused_and_not_shown(tmp_path: Path) -> None:
    """Composed: as for a fresh session, with the command approval recorded in `approve_command` copied into B's
    turn as a request of A (the thread left), and its answer expected right after."""
    sw = Switch()
    request = copy.deepcopy(next(st for st in _steps("approve_command")
                                 if st["msg"].get("method") == "item/commandExecution/requestApproval"))
    request["msg"]["id"] = 8800
    request["msg"]["params"]["threadId"] = A
    answer = {"dir": "out", "msg": {"id": 8800, "result": {"decision": "decline"}}}
    turn = copy.deepcopy(sw.turn_b)
    at = _at(turn, _method("turn/started")) + 1
    s = Session(tmp_path, sw.start + sw.fresh + sw.unsubscribe + turn[:at] + [request, answer] + turn[at:])
    await s.ready()
    await s.turn("Reply with the single word alpha.")
    await s.orch.new_session()
    await s.until(_is_ready(B))
    events = await s.turn("Did I ask you for a single word earlier in this conversation?")
    assert not _of(events, ApprovalRequested)
    answers = [m for m in s.written() if m.get("id") == 8800 and "method" not in m]
    assert answers == [{"id": 8800, "result": {"decision": "decline"}}]
    assert _of(events, TurnEnded)[-1].status == "completed"
    await s.close()

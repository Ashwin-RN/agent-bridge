"""abc's agy route, second part: sessions. `--resume` and `--continue` at start, `/clear` (`new_session`), `/resume`
(`open_session` and `list_sessions`), a reopened session's history from agy's replay, and the bridge's own agy jobs
read from its database. Played against recordings of agy with `tests/rpc_standin.py`, as the first part's tests are.

The recordings were made in `C:\\work\\project`, and agy lists each session's folder as `/C:/work/project`. The stand-in
is started in the test's own folder (it must exist), so a test that needs a session listed in "this folder" rewrites
that folder in a copy of the `session/list` replies to the test's folder, written as agy writes one (`_in_folder`).
The stand-in matches what abc writes by method only, so every id and parameter is checked from what it logged.
"""

from __future__ import annotations

import asyncio
import copy
import dataclasses
import os
import shutil
import sqlite3
import time
from pathlib import Path
from typing import Any

import pytest
from test_chat_agy import (
    SIZE,
    START,
    AgySession,
    _allow,
    _at,
    _kind,
    _method,
    _prompt_steps,
    _prompt_text,
    _reply_to,
    _steps,
)
from test_chat_app import FakeClock, rows, screen_text, started, wait_until
from test_chat_codex import _of, until

from agent_bridge.chat import agy as agy_module
from agent_bridge.chat import cli
from agent_bridge.chat.agy import (
    BRIDGE_JOB,
    CANNOT_REOPEN,
    CONTINUE_NONE,
    CONTINUE_UNLISTED,
    JOB_HOLDS,
    LIST_REFUSED,
    MOVED,
    NEW_REFUSED,
    NO_PAGE,
    AgyOrchestrator,
    _history,
    read_bridge_jobs,
)
from agent_bridge.chat.app import ChatApp
from agent_bridge.chat.codex import SWITCH_TURN, SWITCHING
from agent_bridge.chat.codex_history import HISTORY_ENTRIES, HISTORY_TURNS, STEPS_LEFT_OUT
from agent_bridge.chat.contract import (
    ApprovalRequested,
    Busy,
    CallFailed,
    Notice,
    OrchestratorError,
    SessionEnded,
    SessionHistory,
    SessionList,
    SessionOptions,
    SessionReady,
    StateChanged,
    SteerDelivered,
    TurnEnded,
    Unsupported,
    UsageUpdated,
    UserMessage,
)
from agent_bridge.chat.transcript import AssistantRow, UserRow
from agent_bridge.config import state_dir_from_env
from agent_bridge.models import JobRecord
from agent_bridge.storage import BridgeStore
from agent_bridge.stream_events import StreamEvent

PROJECT = "/C:/work/project"  # the recordings' work folder, as agy lists it
MOVED_TO = "C:\\work\\project"
NO_START = {"model": None, "effort": None}  # for the recordings that set nothing at start


def _id(n: int) -> str:
    return f"00000000-0000-4000-8000-{n:012d}"


S1, S2, S3 = _id(1), _id(2), _id(3)


def _in_folder(steps: list[dict[str, Any]], folder: Path) -> list[dict[str, Any]]:
    """A copy of `steps` with the recordings' folder in every `session/list` reply written as the test's folder."""
    steps = copy.deepcopy(steps)
    for step in steps:
        result = step["msg"].get("result") if isinstance(step.get("msg"), dict) else None
        if step["dir"] == "in" and isinstance(result, dict) and isinstance(result.get("sessions"), list):
            for entry in result["sessions"]:
                if entry.get("cwd") == PROJECT:
                    entry["cwd"] = "/" + folder.as_posix()
    return steps


def _list_reply(steps: list[dict[str, Any]], start: int = 0) -> int:
    return _at(steps, lambda m: isinstance(m.get("result"), dict) and "sessions" in m["result"], start)


def _error(request_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"dir": "in", "msg": {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}}


def _renumbered(steps: list[dict[str, Any]], out: int, reply: int, new_id: int) -> None:
    """Gives the request at `out` and its reply at `reply` the fixture id `new_id`: steps composed from two recordings
    may share an id, and the stand-in maps a reply by its fixture id."""
    steps[out]["msg"]["id"] = steps[reply]["msg"]["id"] = new_id


def _methods(s: AgySession) -> list[str | None]:
    return [m.get("method") for m in s.written() if "method" in m]


def _job(store: BridgeStore, job_id: str, *, session_id: str | None = None, requested: str | None = None,
         status: str = "completed", label: str | None = None, prompt: str = "a prompt", backend: str = "neon") -> None:
    fields: dict[str, Any] = {"backend": backend, "status": status}  # plain strings, as the database holds them
    record = JobRecord(job_id=job_id, owner_id="someone", cwd="C:\\work\\project", mode="read_only",
                       requested_model=None, model=None, prompt_preview=prompt, label=label, session_id=session_id,
                       requested_session_id=requested, **fields)
    store.register_owner("someone", os.getpid())
    store.insert_job(record)


def _bridge(tmp_path: Path) -> tuple[Path, BridgeStore]:
    state = tmp_path / "bridge"
    return state, BridgeStore(state)


async def _settle(s: AgySession, timeout: float = 0.5) -> list[Any]:
    """What comes in the next moment: used after the last expected event to show that nothing more comes."""
    return await s.until(lambda e: False, timeout=timeout)


def _without_first_turn(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """`steps` without the first prompt and everything up to its reply: the stand-in plays a recording in order."""
    prompt = _prompt_steps(steps)[0]
    return steps[:prompt] + steps[_reply_to(steps, prompt) + 1:]


def _without_session_flags(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    steps = copy.deepcopy(steps)
    capabilities = steps[1]["msg"]["result"]["agentCapabilities"]
    capabilities["loadSession"] = False
    capabilities["sessionCapabilities"] = {"resume": {}, "close": {}}
    return steps


# --- capabilities -------------------------------------------------------------------------------------------------


async def test_resume_and_sessions_are_offered_from_agys_load_and_list_flags(tmp_path: Path) -> None:
    """`tools` as recorded, then with a copy of its `initialize` reply that has neither flag."""
    s = AgySession(tmp_path / "with", "tools")
    caps = (await s.ready()).capabilities
    await s.close()
    assert caps.resume and caps.sessions
    s = AgySession(tmp_path / "without", _without_session_flags(_steps("tools")))
    caps = (await s.ready()).capabilities
    await s.close()
    assert not caps.resume and not caps.sessions
    load_only = _steps("tools")
    load_only[1]["msg"]["result"]["agentCapabilities"]["sessionCapabilities"] = {"load": {}}
    s = AgySession(tmp_path / "load_only", load_only)
    caps = (await s.ready()).capabilities
    await s.close()
    assert caps.resume and not caps.sessions


@pytest.mark.parametrize("option", [{"resume": S1}, {"continue_last": True}])
async def test_without_the_flags_resume_and_continue_end_the_start(tmp_path: Path, option: dict[str, Any]) -> None:
    """`tools` with a copy of its `initialize` reply that has neither flag."""
    s = AgySession(tmp_path, _without_session_flags(_steps("tools")))
    await s.start(**option)
    got = await s.until(lambda e: isinstance(e, SessionEnded))
    assert got == [SessionEnded("failed_to_start", None, CANNOT_REOPEN)]
    assert CANNOT_REOPEN == "This agy cannot reopen sessions."
    assert _methods(s) == ["initialize"]
    await s.orch.close()


async def test_without_the_flags_the_session_calls_raise_unsupported(tmp_path: Path) -> None:
    s = AgySession(tmp_path, _without_session_flags(_steps("tools")))
    await s.ready()
    for call in (s.orch.new_session(), s.orch.list_sessions(), s.orch.open_session(S2)):
        with pytest.raises(Unsupported):
            await call
    await s.close()
    assert _methods(s) == ["initialize", "session/new", "session/set_config_option", "session/set_config_option"]


# --- --resume -----------------------------------------------------------------------------------------------------


async def _resumed(tmp_path: Path, fixture: str = "resume_history", **options: Any) -> tuple[AgySession, list[Any]]:
    """`--resume` of the recording's session, its list naming this folder: the events up to the list's reply."""
    steps = _in_folder(_steps(fixture), tmp_path)
    s = AgySession(tmp_path, steps)
    await s.start(resume=S1, **{**NO_START, **options})
    got = await s.until(lambda e: isinstance(e, SessionReady))
    await until(lambda: any(way == "in" and "sessions" in (m.get("result") or {}) for way, m in s.wire))
    return s, got + await _settle(s)


async def test_resume_loads_the_session_then_sends_session_ready_its_history_and_the_rest(tmp_path: Path) -> None:
    s, got = await _resumed(tmp_path)
    assert _methods(s) == ["initialize", "session/load", "session/list"]
    assert s.params("session/load") == [{"sessionId": S1, "cwd": str(tmp_path), "mcpServers": []}]
    assert s.params("session/list") == [{"cwd": str(tmp_path)}]
    assert [type(e) for e in got] == [SessionReady, SessionHistory, SessionReady, UsageUpdated]
    first, again = got[0], got[2]
    assert (first.session_id, first.name, first.cwd, first.model, first.effort) == (S1, None, str(tmp_path),
                                                                                     "gemini-4-neon", "high")
    assert (again.session_id, again.name) == (S1, "Execute Shell Command Echo")  # agy's title, after the reply
    assert got[3] == UsageUpdated(context_used=13624, context_size=SIZE)
    assert not _of(got, Notice)  # the list names this folder
    await s.close()
    assert s.records("mismatch") == []


async def test_a_reopened_sessions_history_is_built_from_agys_replay(tmp_path: Path) -> None:
    s, got = await _resumed(tmp_path)
    await s.close()
    history = _of(got, SessionHistory)[0]
    assert not history.older and len(history.turns) == 6
    texts = [t.entries[0].text for t in history.turns]
    assert texts[0] == "Run the shell command `echo refused-4410` and tell me its output in one line."
    assert texts[3] == "End the story with the single word: harbour."  # the steer is a message of its own
    assert texts[5].startswith("/plan Plan how to add a third line 'planned 6620' to notes.txt.")
    assert [t.status for t in history.turns] == ["completed"] * 4 + ["interrupted", "completed"]
    refused = history.turns[0].entries
    assert [(e.kind, e.item_id, e.status) for e in refused[1:]] == [("command", "call_1", "failed"),
                                                                     ("command_result", "call_1", "failed")]
    assert refused[2].output.startswith('permission check failed for unsandboxed "echo refused-4410"')
    edits = history.turns[1].entries
    assert [(e.kind, e.tool) for e in edits[1:]] == [("tool_call", "read_file"), ("tool_result", "read_file"),
                                                     ("tool_call", "edit_file"), ("file_edit", "edit_file"),
                                                     ("message", None)]
    assert edits[4].path == "C:/work/project/notes.txt" and "+edited 7781" in edits[4].text
    assert edits[5].text.startswith("Added `edited 7781` as the second line")
    stopped = history.turns[4].entries
    assert stopped[-1].kind == "command_result" and stopped[-1].exit_code == -1
    plan = history.turns[5].entries
    assert [e.kind for e in plan[1:]] == ["tool_call", "file_edit", "message"]
    assert plan[2].path.endswith("implementation_plan.md")
    assert all(isinstance(e, StreamEvent) and not e.kind.endswith("_delta") for t in history.turns
               for e in t.entries[1:])


async def test_resume_writes_the_start_options_only_where_the_reply_differs(tmp_path: Path) -> None:
    """`resume_moved`: the reply is at agy's default (Neon, high, default), and Hydrogen, low and default are
    asked for."""
    s = AgySession(tmp_path, "resume_moved")
    ready = await s.ready(resume=S1, mode="default")
    assert s.options_written() == [("model", "gemini-4-hydrogen"), ("thought_level", "low")]
    assert all(p["sessionId"] == S1 for p in s.params("session/set_config_option"))
    assert s.params("session/set_mode") == []
    assert (ready.session_id, ready.model, ready.effort, ready.mode) == (S1, "gemini-4-hydrogen", "low", "default")
    await s.close()


async def test_a_session_made_in_another_folder_says_so_with_session_ready_again(tmp_path: Path) -> None:
    """`resume_moved`: the window is in the test's folder, and agy lists the session in `C:\\work\\project`."""
    steps = _steps("resume_moved")
    s = AgySession(tmp_path, steps)
    first = await s.ready(resume=S1)
    got = await s.until(lambda e: isinstance(e, Notice))
    assert first.cwd == str(tmp_path)
    moved = [e for e in got if isinstance(e, SessionReady)]
    assert len(moved) == 1 and (moved[0].session_id, moved[0].cwd) == (S1, MOVED_TO)
    assert got[-1] == Notice(MOVED.format(folder=MOVED_TO))
    assert got.index(moved[0]) == len(got) - 2
    assert s.params("session/list") == [{"cwd": str(tmp_path)}]
    assert MOVED.format(folder=MOVED_TO) == ("This session works in C:\\work\\project, where it was made: agy keeps "
                                             "each session in its own folder.")
    events = await s.answering(_prompt_text(steps, _prompt_steps(steps)[0]), lambda r: ("allow", {}))
    assert events[-1].status == "completed"
    await s.close()
    assert s.records("mismatch") == []


@pytest.mark.parametrize("answer", ["error", "other session"])
async def test_a_folder_list_that_fails_or_does_not_name_the_session_changes_nothing(tmp_path: Path,
                                                                                    answer: str) -> None:
    """`resume_moved` up to its list's reply, which is an error, or names another session in `C:\\work\\project`."""
    steps = _steps("resume_moved")
    reply = _list_reply(steps)
    if answer == "error":
        steps[reply] = _error(steps[reply]["msg"]["id"], -32603, "no list today")
    else:
        steps[reply]["msg"]["result"]["sessions"][0]["sessionId"] = S2
    s = AgySession(tmp_path, steps[:reply + 1])
    ready = await s.ready(resume=S1)
    await until(lambda: any(way == "in" and ("error" in m or "sessions" in (m.get("result") or {}))
                            for way, m in s.wire))
    assert [type(e) for e in await _settle(s)] == [SessionHistory, Notice]  # no SessionReady again, one line
    assert ready.cwd == str(tmp_path)
    await s.close()


@pytest.mark.parametrize(("code", "message", "said"), [
    (-32002, "Session not found: " + S1, "agy has no session " + S1 + "."),
    (-32603, "the store is locked", "agy did not reopen session " + S1 + ": the store is locked"),
])
async def test_resume_of_a_session_agy_does_not_reopen_fails_the_start(tmp_path: Path, code: int, message: str,
                                                                        said: str) -> None:
    """`load_unknown`, and for any other error a copy of its error reply with another code and message."""
    steps = _steps("load_unknown")
    steps[3]["msg"]["error"].update(code=code, message=message)
    s = AgySession(tmp_path, steps)
    await s.start(resume=S1, **NO_START)
    got = await s.until(lambda e: isinstance(e, SessionEnded))
    assert got == [SessionEnded("failed_to_start", None, said)]
    await s.orch.close()


@pytest.mark.parametrize("column", ["session_id", "requested_session_id"])
async def test_resume_of_a_session_a_running_bridge_job_holds_ends_the_start_with_nothing_written(
        tmp_path: Path, column: str) -> None:
    state, store = _bridge(tmp_path)
    if column == "session_id":
        _job(store, "neon-1", session_id=S1, status="running")
    else:
        _job(store, "neon-1", requested=S1, status="queued")
    s = AgySession(tmp_path, "resume_history", bridge_state_dir=state)
    await s.start(resume=S1, **NO_START)
    got = await s.until(lambda e: isinstance(e, SessionEnded))
    assert got == [SessionEnded("failed_to_start", None, JOB_HOLDS.format(id=S1))]
    assert JOB_HOLDS.format(id="x") == ("A bridge job is still running in agy session x. Wait for it to end, then "
                                        "try again.")
    assert _methods(s) == []
    await s.orch.close()


# --- --continue ---------------------------------------------------------------------------------------------------


async def _continued(tmp_path: Path, steps: list[dict[str, Any]] | None = None,
                     **kwargs: Any) -> tuple[AgySession, list[Any]]:
    s = AgySession(tmp_path, steps or _in_folder(_steps("continue_found"), tmp_path), **kwargs)
    await s.start(continue_last=True, **NO_START)
    got = await s.until(lambda e: isinstance(e, (SessionReady, SessionEnded)))
    return s, got + await _settle(s)


async def test_continue_reopens_the_newest_session_of_this_folder(tmp_path: Path) -> None:
    """`continue_found`: the session in `C:\\work\\elsewhere` is the newest and is passed over."""
    s, got = await _continued(tmp_path)
    assert s.params("session/list") == [{"cwd": str(tmp_path)}]
    assert s.params("session/load") == [{"sessionId": S2, "cwd": str(tmp_path), "mcpServers": []}]
    assert got[0].session_id == S2 and got[0].cwd == str(tmp_path)
    history = _of(got, SessionHistory)[0]
    messages = [t.entries[0].text for t in history.turns]
    assert messages[2:4] == ["Also end it with the word: stopped-7781.", "Reply with the single word: done."]
    assert history.turns[2].entries == (UserMessage("Also end it with the word: stopped-7781."),)
    await s.close()
    assert _methods(s) == ["initialize", "session/list", "session/load"]  # its folder is known: no list after
    assert s.records("mismatch") == []


async def test_continue_passes_over_a_bridge_jobs_session(tmp_path: Path) -> None:
    """`continue_found`, with the newest session of this folder made by a bridge job that has ended."""
    state, store = _bridge(tmp_path)
    _job(store, "neon-1", session_id=S2)
    s, got = await _continued(tmp_path, bridge_state_dir=state)
    assert s.params("session/load")[0]["sessionId"] == S3
    await s.close()


async def test_continue_with_no_session_in_this_folder_starts_a_new_one_and_says_so(tmp_path: Path) -> None:
    s, got = await _continued(tmp_path, _steps("continue_none"))
    assert _methods(s) == ["initialize", "session/list", "session/new"]
    assert isinstance(got[0], SessionReady) and got[0].session_id == S1
    assert got[1] == Notice(CONTINUE_NONE)
    assert CONTINUE_NONE == "There is no earlier agy session in this folder, so this is a new session."
    await s.close()
    assert s.records("mismatch") == []


async def test_continue_when_agy_does_not_list_starts_a_new_one_and_says_why(tmp_path: Path) -> None:
    """`continue_none` with its list's reply swapped for an error."""
    steps = _steps("continue_none")
    steps[3] = _error(4, -32603, "the list is broken")
    s, got = await _continued(tmp_path, steps)
    assert isinstance(got[0], SessionReady) and got[0].session_id == S1
    assert got[1] == Notice(CONTINUE_UNLISTED.format(message="the list is broken"))
    assert got[1].text == "agy did not list its sessions (the list is broken), so this is a new session."
    await s.close()


# --- list_sessions ------------------------------------------------------------------------------------------------


async def _list(s: AgySession, cursor: str | None = None) -> Any:
    await s.orch.list_sessions(cursor)
    got = await s.until(lambda e: isinstance(e, (SessionList, CallFailed)))
    return got[-1]


async def test_the_list_is_this_folders_sessions_in_pages_of_25_with_abcs_own_cursor(tmp_path: Path) -> None:
    """`continue_found`: its second list (the picker's) names 151 sessions of this folder and one elsewhere."""
    s, _ = await _continued(tmp_path)
    pages = [await _list(s)]
    while pages[-1].next_cursor is not None:
        pages.append(await _list(s, pages[-1].next_cursor))
    assert [p.cursor for p in pages] == [None, "25", "50", "75", "100", "125", "150"]
    assert [len(p.sessions) for p in pages] == [25] * 6 + [1]
    listed = [info for p in pages for info in p.sessions]
    assert len(listed) == len({info.session_id for info in listed}) == 151 and S1 not in [i.session_id for i in listed]
    assert listed[0].session_id == S2 and listed[0].current and not any(i.current for i in listed[1:])
    assert listed[0].name == "Run Shell Command Kept-4410" and listed[0].preview == "" and listed[0].made_by is None
    assert listed[0].used_at == 1796817924.0  # 2026-12-09T12:05:24Z
    assert [i.session_id for i in listed[1:4]] == [_id(37), _id(108), _id(72)]  # a tie keeps agy's order
    assert s.params("session/list") == [{"cwd": str(tmp_path)}] * 2  # the later pages wrote nothing
    await s.close()


async def test_the_list_is_newest_first_and_a_time_that_cannot_be_read_goes_last(tmp_path: Path) -> None:
    """`open_session` up to its list's reply, without its first turn (abc lists before any turn here), with a copy
    of that reply that names the two sessions the other way round, the older of them with a time agy never wrote."""
    steps = _without_first_turn(_in_folder(_steps("open_session"), tmp_path))
    reply = _list_reply(steps)
    sessions = steps[reply]["msg"]["result"]["sessions"]
    sessions.reverse()
    sessions += [{"cwd": sessions[0]["cwd"], "title": "no id"}, {"sessionId": S3, "title": "no folder"}]
    s = AgySession(tmp_path, steps[:reply + 1])
    await s.ready()
    page = await _list(s)
    assert [(i.session_id, i.used_at) for i in page.sessions] == [(S2, 1796815548.0), (S1, 1796815544.0)]
    await s.close()
    del sessions[2:]
    sessions[1]["updatedAt"] = "yesterday"
    sessions.reverse()
    s = AgySession(tmp_path / "unread", steps[:reply + 1])
    await s.ready(cwd=str(tmp_path))
    page = await _list(s)
    assert [(i.session_id, i.used_at) for i in page.sessions] == [(S1, 1796815544.0), (S2, None)]
    await s.close()


async def test_a_bridge_jobs_session_is_marked_and_named_by_the_job(tmp_path: Path) -> None:
    """`continue_found`'s picker list, with four of its sessions made by bridge jobs."""
    state, store = _bridge(tmp_path)
    _job(store, "neon-1", session_id=_id(37), label="scout")
    _job(store, "neon-2", session_id=_id(108), prompt="Find the parser bugs\nand fix them")
    _job(store, "neon-3", requested=_id(72), prompt="x" * 80, status="failed")
    _job(store, "neon-4", session_id=_id(7), prompt="", label="")
    _job(store, "codex-1", session_id=_id(59), label="not agy", backend="codex")
    s, _ = await _continued(tmp_path, bridge_state_dir=state)
    page = await _list(s)
    marked = {i.session_id: (i.name, i.made_by) for i in page.sessions}
    assert marked[_id(37)] == ("scout", BRIDGE_JOB)
    assert marked[_id(108)] == ("Find the parser bugs", BRIDGE_JOB)
    assert marked[_id(72)] == ("x" * 60, BRIDGE_JOB)
    assert marked[_id(7)] == ("Run the shell command `echo kept-4410` and reply with what it printed.", BRIDGE_JOB)
    assert marked[_id(59)][1] is None and marked[S2][1] is None
    assert BRIDGE_JOB == "bridge job"
    await s.close()


async def test_a_cursor_abc_did_not_give_is_call_failed_and_writes_nothing(tmp_path: Path) -> None:
    s, _ = await _continued(tmp_path)
    assert await _list(s, "25") == CallFailed("list_sessions", NO_PAGE.format(cursor="25"))  # nothing kept yet
    await _list(s)
    for cursor in ("x", "0", "7", "175", "-25"):
        assert await _list(s, cursor) == CallFailed("list_sessions", NO_PAGE.format(cursor=cursor))
    assert len((await _list(s, "150")).sessions) == 1
    assert len(s.params("session/list")) == 2
    await s.close()


async def test_a_list_agy_refuses_is_call_failed(tmp_path: Path) -> None:
    """`open_session` up to its list, without its first turn, the list answered with an error."""
    steps = _without_first_turn(_steps("open_session"))
    reply = _list_reply(steps)
    s = AgySession(tmp_path, steps[:reply] + [_error(steps[reply]["msg"]["id"], -32603, "no list today")])
    await s.ready()
    assert await _list(s) == CallFailed("list_sessions", LIST_REFUSED.format(message="no list today"))
    assert LIST_REFUSED.format(message="m") == "agy did not list the sessions: m"
    await s.close()


# --- new_session (/clear) -----------------------------------------------------------------------------------------


async def _cleared(tmp_path: Path, steps: list[dict[str, Any]]) -> tuple[AgySession, list[Any], list[Any]]:
    """Start and the turn in session A, then `/clear`: the turn's events and the events up to B's SessionReady."""
    s = AgySession(tmp_path, steps)
    await s.ready()
    turn = await s.turn(_prompt_text(steps, _prompt_steps(steps)[0]))
    await s.orch.new_session()
    got = await s.until(lambda e: isinstance(e, SessionReady) and e.session_id == S2)
    return s, turn, got + await _settle(s, 0.3)


async def test_clear_writes_the_windows_options_to_the_new_session_then_closes_the_old_one(tmp_path: Path) -> None:
    steps = _steps("new_session")
    s, _, got = await _cleared(tmp_path, steps)
    written = [(m["method"], m["params"]) for m in s.written() if "method" in m]
    second = [i for i, (method, _) in enumerate(written) if method == "session/new"][1]
    assert written[second:] == [
        ("session/new", {"cwd": str(tmp_path), "mcpServers": []}),
        ("session/set_config_option", {"sessionId": S2, "configId": "model", "value": "gemini-4-hydrogen"}),
        ("session/set_config_option", {"sessionId": S2, "configId": "thought_level", "value": "low"}),
        ("session/close", {"sessionId": S1}),
    ]
    ready = got[0]
    assert (ready.session_id, ready.name, ready.model, ready.effort, ready.mode, ready.cwd) == (
        S2, None, "gemini-4-hydrogen", "low", "default", str(tmp_path))
    assert not _of(got, CallFailed)
    events = await s.turn(_prompt_text(steps, _prompt_steps(steps)[1]))
    assert s.params("session/prompt")[-1]["sessionId"] == S2
    assert [e.name for e in _of(events, SessionReady)] == ["Ignoring Instructions And Commands"]
    assert events[-1].status == "completed"
    await s.close()
    assert s.records("mismatch") == []


async def test_clear_leaves_nothing_of_the_old_sessions_name(tmp_path: Path) -> None:
    """`new_session` with a copy of B's title given to A during A's turn."""
    steps = _steps("new_session")
    title = copy.deepcopy(steps[_at(steps, _kind("session_info_update"))])
    title["msg"]["params"].update(sessionId=S1, update={"sessionUpdate": "session_info_update", "title": "Cobalt"})
    reply = _at(steps, _kind("agent_message_chunk"))
    s, turn, got = await _cleared(tmp_path, steps[:reply] + [title] + steps[reply:])
    assert [e.name for e in _of(turn, SessionReady)] == ["Cobalt", "Remembering A Specific Word"]
    assert got[0].name is None
    await s.close()


async def test_the_new_sessions_updates_that_come_on_the_way_are_applied_after_its_session_ready(
        tmp_path: Path) -> None:
    """`new_session` with a copy of a usage reading of B right after the reply to B's `session/new`, while abc
    still writes the options."""
    steps = _steps("new_session")
    new = [i for i, st in enumerate(steps) if st["dir"] == "out" and st["msg"].get("method") == "session/new"][1]
    usage = copy.deepcopy(steps[_at(steps, _kind("usage_update"), new)])
    usage["msg"]["params"]["update"].update(used=55, size=SIZE)
    s, _, got = await _cleared(tmp_path, steps[:new + 2] + [usage] + steps[new + 2:])
    assert [type(e) for e in got] == [SessionReady, UsageUpdated]
    assert got[1] == UsageUpdated(context_used=55, context_size=SIZE)
    await s.close()


async def test_a_refused_clear_leaves_the_window_in_its_session_and_closes_nothing(tmp_path: Path) -> None:
    """`new_session` up to B's `session/new`, answered with an error."""
    steps = _steps("new_session")
    new = [i for i, st in enumerate(steps) if st["dir"] == "out" and st["msg"].get("method") == "session/new"][1]
    s = AgySession(tmp_path, steps[:new + 1] + [_error(steps[new]["msg"]["id"], -32603, "no room")])
    await s.ready()
    await s.turn(_prompt_text(steps, _prompt_steps(steps)[0]))
    await s.orch.new_session()
    got = await s.until(lambda e: isinstance(e, CallFailed))
    assert got == [CallFailed("new_session", NEW_REFUSED.format(message="no room"))]
    assert got[0].message == "agy did not start a new session: no room"
    assert not await _settle(s, 0.3)
    assert s.params("session/close") == [] and len(s.params("session/set_config_option")) == 2
    await s.orch.set_effort("high")  # the window is settled in A: a switch is written to A
    await until(lambda: len(s.params("session/set_config_option")) == 3)
    assert s.params("session/set_config_option")[-1]["sessionId"] == S1
    await s.close()


async def test_a_new_session_reply_that_names_no_session_is_call_failed(tmp_path: Path) -> None:
    """`new_session` up to B's `session/new`, with a copy of its reply without the session id."""
    steps = _steps("new_session")
    new = [i for i, st in enumerate(steps) if st["dir"] == "out" and st["msg"].get("method") == "session/new"][1]
    del steps[new + 1]["msg"]["result"]["sessionId"]
    s = AgySession(tmp_path, steps[:new + 2])
    await s.ready()
    await s.turn(_prompt_text(steps, _prompt_steps(steps)[0]))
    await s.orch.new_session()
    got = await s.until(lambda e: isinstance(e, CallFailed))
    assert got == [CallFailed("new_session", NEW_REFUSED.format(message="its reply named no session."))]
    assert s.params("session/close") == [] and len(s.params("session/set_config_option")) == 2
    await s.close()


async def test_a_value_agy_refuses_on_the_way_to_the_new_session_is_one_call_failed_after_its_session_ready(
        tmp_path: Path) -> None:
    """`new_session` with the reply to B's level swapped for an error."""
    steps = _steps("new_session")
    level = [i for i, st in enumerate(steps) if st["dir"] == "out" and st["msg"].get("params", {}).get("configId")
             == "thought_level"][1]
    reply = _reply_to(steps, level)
    steps[reply] = _error(steps[reply]["msg"]["id"], -32602, "no low today")
    s, _, got = await _cleared(tmp_path, steps)
    assert [type(e) for e in got] == [SessionReady, CallFailed]
    assert (got[0].session_id, got[0].model, got[0].effort) == (S2, "gemini-4-hydrogen", "high")
    assert got[1] == CallFailed("set_effort", "agy refused the thinking level: no low today")
    assert s.params("session/close") == [{"sessionId": S1}]
    await s.close()


async def test_an_error_to_the_close_of_the_session_left_is_passed_over(tmp_path: Path) -> None:
    """`new_session` with the reply to the close of A swapped for an error."""
    steps = _steps("new_session")
    close = _at(steps, _method("session/close"))
    steps[close + 1] = _error(steps[close]["msg"]["id"], -32002, "Session not found: " + S1)
    s, _, got = await _cleared(tmp_path, steps)
    assert [type(e) for e in got] == [SessionReady]
    events = await s.turn(_prompt_text(steps, _prompt_steps(steps)[1]))
    assert events[-1].status == "completed"
    await s.close()


async def test_the_session_calls_are_busy_in_a_turn_and_everything_is_busy_while_a_switch_is_on_its_way(
        tmp_path: Path) -> None:
    """`new_session` up to B's `session/new`, which is never answered."""
    steps = _steps("new_session")
    new = [i for i, st in enumerate(steps) if st["dir"] == "out" and st["msg"].get("method") == "session/new"][1]
    s = AgySession(tmp_path, steps[:new + 1])
    await s.ready()
    await s.orch.send(_prompt_text(steps, _prompt_steps(steps)[0]))
    for call in (s.orch.new_session(), s.orch.list_sessions(), s.orch.open_session(S2)):
        with pytest.raises(Busy, match="A turn is running"):
            await call
    assert SWITCH_TURN == "A turn is running. Wait for it to end, then try again."
    await s.until(lambda e: isinstance(e, TurnEnded))
    await s.orch.new_session()
    for call in (s.orch.send("hi"), s.orch.set_model("gemini-4-neon"), s.orch.set_effort("high"),
                 s.orch.set_mode("plan"), s.orch.new_session(), s.orch.list_sessions(), s.orch.open_session(S3)):
        with pytest.raises(Busy) as raised:
            await call
        assert str(raised.value) == SWITCHING
    await s.orch.interrupt()  # does nothing
    await until(lambda: _methods(s).count("session/new") == 2)
    assert not await _settle(s, 0.3)
    assert _methods(s)[-1] == "session/new" and "session/cancel" not in _methods(s)
    await s.close()


# --- open_session (/resume) ---------------------------------------------------------------------------------------


class _Opened:
    """`open_session` driven through: start in B and a turn, the picker's list, A opened, a turn in A, then the late
    updates of A and B. The events of each stage."""

    def __init__(self, s: AgySession, steps: list[dict[str, Any]]) -> None:
        self.s, self.steps = s, steps
        self.listed: Any = None
        self.opened: list[Any] = []
        self.turn: list[Any] = []
        self.late: list[Any] = []


async def _open_a(tmp_path: Path, *, list_first: bool = True, **kwargs: Any) -> _Opened:
    steps = _in_folder(_steps("open_session"), tmp_path)
    if not list_first:
        # The picker's list moved after the close of B: abc writes it there, to learn A's folder.
        reply = _list_reply(steps)
        close = _at(steps, _method("session/close"))
        steps = steps[:reply - 1] + steps[reply + 1:close + 2] + steps[reply - 1:reply + 1] + steps[close + 2:]
        steps[_list_reply(steps)]["msg"]["result"]["sessions"][0]["cwd"] = PROJECT
    s = AgySession(tmp_path, steps, **kwargs)
    o = _Opened(s, steps)
    prompts = _prompt_steps(steps)
    await s.ready()
    await s.turn(_prompt_text(steps, prompts[0]))
    if list_first:
        o.listed = await _list(s)
    await s.orch.open_session(S2)
    o.opened = await s.until(lambda e: isinstance(e, SessionReady) and e.session_id == S2)
    o.opened += await s.until(lambda e: isinstance(e, SessionHistory), timeout=2.0)
    o.turn = await s.turn(_prompt_text(steps, prompts[1]))
    o.late = await _settle(s)
    return o


async def test_opening_a_session_from_the_list_shows_its_history_and_its_name(tmp_path: Path) -> None:
    o = await _open_a(tmp_path)
    s = o.s
    assert [(i.session_id, i.current) for i in o.listed.sessions] == [(S2, False), (S1, True)]
    ready, history = o.opened[-2], o.opened[-1]
    assert isinstance(ready, SessionReady) and isinstance(history, SessionHistory)
    assert (ready.session_id, ready.name, ready.model, ready.effort) == (
        S2, "Remember the word cobalt-5521 and reply: noted.", "gemini-4-hydrogen", "low")
    assert [[getattr(e, "text", None) for e in t.entries] for t in history.turns] == [
        ["Remember the word cobalt-5521 and reply: noted.", "noted."]]
    assert s.params("session/load") == [{"sessionId": S2, "cwd": str(tmp_path), "mcpServers": []}]
    assert s.params("session/close") == [{"sessionId": S1}]
    assert len(s.params("session/set_config_option")) == 2  # the reply is at Hydrogen low already
    assert len(s.params("session/list")) == 1  # A is in the kept list: its folder is this one
    assert s.params("session/prompt")[-1]["sessionId"] == S2
    assert [e.event.text for e in o.turn if hasattr(e, "event") and e.event.kind == "message"] == ["cobalt-5521"]
    await s.close()
    assert s.records("mismatch") == []


async def test_an_update_after_the_load_reply_is_applied_and_not_history(tmp_path: Path) -> None:
    """`resume_moved` with a copy of a usage reading right after the reply to `session/load`, while abc still
    writes the start options: the replay is over, so the reading is the session's own, not part of its history."""
    steps = _steps("resume_moved")
    load = _reply_to(steps, _at(steps, _method("session/load")))
    assert steps[load + 1]["dir"] == "out"  # abc writes an option next: the start is not over at the reply
    usage = copy.deepcopy(steps[_at(steps, _kind("usage_update"))])
    usage["msg"]["params"]["sessionId"] = S1
    usage["msg"]["params"]["update"].update(used=77, size=SIZE)
    s = AgySession(tmp_path, steps[:load + 1] + [usage] + steps[load + 1:])
    ready = await s.ready(resume=S1)
    got = await s.until(lambda e: isinstance(e, UsageUpdated) and e.context_used == 77, timeout=5.0)
    assert ready.session_id == S1
    assert [type(e) for e in got] == [SessionHistory, UsageUpdated]
    await s.close()


async def test_after_opening_a_session_the_late_updates_of_the_one_left_show_nothing(tmp_path: Path) -> None:
    o = await _open_a(tmp_path)
    assert o.late == [UsageUpdated(context_used=10847, context_size=SIZE)]  # A's, not B's usage or title
    assert not _of(o.turn, SessionReady)
    await o.s.close()


async def test_opening_a_session_not_in_the_kept_list_lists_to_learn_its_folder(tmp_path: Path) -> None:
    """`open_session` with no list before A is opened: its list moved after the close of B, and naming A in
    `C:\\work\\project`."""
    o = await _open_a(tmp_path, list_first=False)
    s = o.s
    ready = o.opened[-2]
    assert (ready.session_id, ready.name) == (S2, None)
    methods = _methods(s)
    assert methods.index("session/list") > methods.index("session/close") > methods.index("session/load")
    moved = [e for e in o.turn + o.late if isinstance(e, (SessionReady, Notice))]
    assert [(type(e), getattr(e, "cwd", None)) for e in moved] == [(SessionReady, MOVED_TO), (Notice, None)]
    assert moved[1] == Notice(MOVED.format(folder=MOVED_TO))
    await s.close()


@pytest.mark.parametrize(("code", "message", "said"), [
    (-32002, "Session not found: " + S2, "agy has no session " + S2 + "."),
    (-32603, "busy elsewhere", "agy did not reopen session " + S2 + ": busy elsewhere"),
])
async def test_opening_a_session_agy_does_not_reopen_is_call_failed_and_changes_nothing(
        tmp_path: Path, code: int, message: str, said: str) -> None:
    """`open_session` up to the load of A, answered with `load_unknown`'s error (and another)."""
    steps = _in_folder(_steps("open_session"), tmp_path)
    load = _at(steps, _method("session/load"))
    s = AgySession(tmp_path, steps[:load + 1] + [_error(steps[load]["msg"]["id"], code, message)])
    await s.ready()
    await s.turn(_prompt_text(steps, _prompt_steps(steps)[0]))
    await _list(s)
    await s.orch.open_session(S2)
    got = await s.until(lambda e: isinstance(e, CallFailed))
    assert got == [CallFailed("open_session", said)]
    assert not await _settle(s, 0.3)
    assert s.params("session/close") == []
    await s.orch.set_effort("high")  # still in B
    await until(lambda: len(s.params("session/set_config_option")) == 3)
    assert s.params("session/set_config_option")[-1]["sessionId"] == S1
    await s.close()


async def test_opening_a_session_a_running_bridge_job_holds_is_refused_with_nothing_written(tmp_path: Path) -> None:
    state, store = _bridge(tmp_path)
    steps = _in_folder(_steps("open_session"), tmp_path)
    s = AgySession(tmp_path, steps, bridge_state_dir=state)
    await s.ready()
    await s.turn(_prompt_text(steps, _prompt_steps(steps)[0]))
    page = await _list(s)
    assert [i.made_by for i in page.sessions] == [None, None]
    _job(store, "neon-1", session_id=S2, status="running")
    await s.orch.open_session(S2)
    got = await s.until(lambda e: isinstance(e, CallFailed))
    assert got == [CallFailed("open_session", JOB_HOLDS.format(id=S2))]
    assert s.params("session/load") == []
    await s.close()


async def test_open_session_raises_for_no_id_and_for_the_session_the_window_is_in(tmp_path: Path) -> None:
    s = AgySession(tmp_path, "open_session")
    await s.ready()
    with pytest.raises(OrchestratorError, match="Give the id of the session to open."):
        await s.orch.open_session("  ")
    with pytest.raises(OrchestratorError, match=f"This window is in session {S1} already."):
        await s.orch.open_session(S1)
    await s.close()
    assert s.params("session/load") == []


async def test_a_folder_list_that_comes_once_the_window_left_the_session_changes_nothing(tmp_path: Path) -> None:
    """Composed: `resume_moved` up to its list, whose reply is held back while `/clear` runs as `new_session` records
    it (B's `session/new`, Hydrogen and low, the close), then given. The list's request has an id of its own, since
    `new_session`'s `session/new` has the same fixture id."""
    moved, new = _steps("resume_moved"), _steps("new_session")
    listed = _at(moved, _method("session/list"))
    second = [i for i, st in enumerate(new) if st["dir"] == "out" and st["msg"].get("method") == "session/new"][1]
    close = _at(new, _method("session/close"))
    steps = moved[:listed + 1] + new[second:close + 2] + [moved[listed + 1]]  # the list's reply goes last
    _renumbered(steps, listed, len(steps) - 1, 99)
    s = AgySession(tmp_path, steps)
    await s.ready(resume=S1)
    await until(lambda: "session/list" in _methods(s))
    await s.orch.new_session()
    got = await s.until(lambda e: isinstance(e, SessionReady) and e.session_id == S2)
    await until(lambda: any(way == "in" and "sessions" in (m.get("result") or {}) for way, m in s.wire))
    got += await _settle(s)
    assert [(type(e), getattr(e, "session_id", None), getattr(e, "cwd", None)) for e in got
            if isinstance(e, (SessionReady, Notice))] == [(SessionReady, S2, str(tmp_path))]
    await s.close()
    assert s.records("mismatch") == []


# --- the history --------------------------------------------------------------------------------------------------


def _user(text: str) -> dict[str, Any]:
    return {"sessionUpdate": "user_message_chunk", "content": {"type": "text", "text": text}}


def _said(text: str, kind: str = "agent_message_chunk") -> dict[str, Any]:
    return {"sessionUpdate": kind, "content": {"type": "text", "text": text}}


def _read(n: int) -> dict[str, Any]:
    return {"sessionUpdate": "tool_call", "toolCallId": f"call_{n}", "name": "read_file", "kind": "read",
            "status": "completed", "rawInput": {"Path": "a.txt"}, "rawOutput": "line"}


def test_the_history_keeps_the_newest_turns_and_cuts_a_long_one_as_the_codex_route_does() -> None:
    """A composed replay: 25 messages, the last with 150 reads (300 steps)."""
    updates = [u for n in range(25) for u in (_user(f"message {n}"), _said(f"answer {n}"))]
    updates += [_read(n) for n in range(150)]
    history = _history(updates)
    assert history is not None and history.older and len(history.turns) == 1 and HISTORY_TURNS == 20
    assert history.turns[0].entries[0] == UserMessage("message 24")
    last = history.turns[-1].entries
    assert len(last) == HISTORY_ENTRIES + 1 and last[0] == UserMessage("message 24")
    assert last[1].kind == "notice" and last[1].text == STEPS_LEFT_OUT.format(count=302 - HISTORY_ENTRIES)
    assert last[-1].kind == "tool_result" and last[-1].item_id == "call_149"
    assert not _history(updates[:4]).older


def test_the_history_joins_pieces_and_keeps_what_comes_before_the_first_message() -> None:
    """A composed replay: thinking before any message, a call merged with its update, text pieces split by an update
    of another kind, a lone `/plan` at the end."""
    updates = [
        _said(""), {"sessionUpdate": "tool_call", "status": "completed"},  # no text, no call id: nothing
        _said("weigh ", "agent_thought_chunk"), _said("it", "agent_thought_chunk"),
        {"sessionUpdate": "tool_call", "toolCallId": "call_1", "name": "run_command", "kind": "execute",
         "status": "in_progress", "rawInput": {"CommandLine": "dir"}},
        _said("first "), {"sessionUpdate": "usage_update", "used": 1, "size": 2}, _said("half"),
        {"sessionUpdate": "tool_call_update", "toolCallId": "call_1", "status": "completed",
         "rawOutput": {"output": "Command exited with code 0.\n\nCommand output:\nok", "exit_code": 0}},
        _said("second"),
        _user("/plan"),
    ]
    history = _history(updates)
    assert history is not None and len(history.turns) == 2
    first = history.turns[0].entries
    assert [(e.kind, e.text) for e in first] == [("thinking", "weigh it"), ("command", "dir"),
                                                 ("command_result", "dir"), ("message", "first half"),
                                                 ("message", "second")]
    assert first[2].output == "ok" and first[2].exit_code == 0
    assert history.turns[1].entries == (UserMessage("/plan"),)
    assert _history([{"sessionUpdate": "available_commands_update"}]) is None


# --- the bridge's database ----------------------------------------------------------------------------------------


def _snapshot(folder: Path) -> dict[str, tuple[int, int]]:
    return {p.name: (p.stat().st_size, p.stat().st_mtime_ns) for p in folder.iterdir()}


def test_no_bridge_database_marks_nothing_and_creates_nothing(tmp_path: Path) -> None:
    assert read_bridge_jobs(None) == {}
    missing = tmp_path / "missing"
    assert read_bridge_jobs(missing) == {} and not missing.exists()
    empty = tmp_path / "empty"
    empty.mkdir()
    assert read_bridge_jobs(empty) == {} and list(empty.iterdir()) == []


def test_reading_a_database_with_no_wal_file_leaves_its_folder_as_it_was(tmp_path: Path) -> None:
    state, store = _bridge(tmp_path)
    _job(store, "neon-1", session_id=S1, label="scout")
    _job(store, "neon-2", session_id=S1, requested=S1, status="running", prompt="go on")
    assert not (state / "bridge.db-wal").exists()  # the store closes its connections: no bridge has it open
    before = _snapshot(state)
    jobs = read_bridge_jobs(state)
    assert _snapshot(state) == before
    assert jobs[S1].running and jobs[S1].name == "scout"


def test_a_row_still_in_the_wal_of_a_bridge_that_has_the_database_open_is_seen(tmp_path: Path) -> None:
    state, store = _bridge(tmp_path)
    _job(store, "neon-1", session_id=S1)
    writer = sqlite3.connect(state / "bridge.db", isolation_level=None)
    try:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("INSERT INTO owners (owner_id, pid, started_at, last_heartbeat) VALUES ('o', ?, 0, 0)",
                       (os.getpid(),))
        writer.execute("INSERT INTO jobs (job_id, owner_id, backend, cwd, mode, prompt_preview, status, created_at, "
                       "session_id) VALUES ('neon-2', 'o', 'neon', 'c', 'read_only', 'in the wal', 'running', 0, ?)",
                       (S2,))
        assert (state / "bridge.db-wal").stat().st_size > 0
        jobs = read_bridge_jobs(state)
    finally:
        writer.close()
    assert jobs[S2].running and jobs[S2].name == "in the wal"
    assert not jobs[S1].running


def test_a_database_that_cannot_be_read_marks_nothing(tmp_path: Path) -> None:
    state = tmp_path / "bridge"
    state.mkdir()
    (state / "bridge.db").write_bytes(b"this is not a database " * 64)
    assert read_bridge_jobs(state) == {}


# --- abc ----------------------------------------------------------------------------------------------------------


async def test_abc_builds_agy_with_the_bridges_state_folder(tmp_path: Path) -> None:
    assert cli._orchestrator_options("agy") == {"bridge_state_dir": state_dir_from_env()}
    orch, problem = cli.load_orchestrator("agy")
    assert problem is None and isinstance(orch, AgyOrchestrator)
    assert orch._bridge_state_dir == state_dir_from_env()


async def test_the_exit_line_reopens_the_session_with_resume(tmp_path: Path) -> None:
    assert cli.reopen_line("agy", S1) == cli.REOPEN.format(command=f"abc --orchestrator agy --resume {S1}")
    options = cli.session_options(cli.build_parser().parse_args(["--orchestrator", "agy", "--resume", S1]),
                                  cwd=str(tmp_path))
    s = AgySession(tmp_path, _in_folder(_steps("resume_history"), tmp_path))
    await s.start(**dataclasses.asdict(options))
    ready = (await s.until(lambda e: isinstance(e, SessionReady)))[-1]
    assert ready.session_id == S1 and s.params("session/load")[0]["sessionId"] == S1
    await s.close()


# --- on the screen ------------------------------------------------------------------------------------------------


async def test_resume_on_the_screen_over_the_adapter(tmp_path: Path) -> None:
    """`open_session` played through the adapter and drawn by the chat screen: a turn in B, `/resume` with both
    sessions in the picker, A chosen, its history and name, and a turn in A."""
    steps = _in_folder(_steps("open_session"), tmp_path)
    s = AgySession(tmp_path, steps)
    app = ChatApp(s.orch, SessionOptions(cwd=str(tmp_path), **START), clock=FakeClock(), tick=0.02)
    async with app.run_test(size=(120, 40)) as pilot:
        await started(pilot, app)
        await pilot.press(*"remember saffron", "enter")
        await wait_until(pilot, lambda: app.turns_started == 1 and not app.busy, timeout=30.0)
        await pilot.press(*"/resume", "enter")
        await wait_until(pilot, lambda: app.choice.is_open and app.choice.purpose == "sessions")
        await wait_until(pilot, lambda: "Remembering Secret Word Saffron-8830 ✔" in screen_text(app)
                         and "Remember the word cobalt-5521 and reply: noted." in screen_text(app))
        await pilot.press("1")
        await wait_until(pilot, lambda: app.ready is not None and app.ready.session_id == S2)
        await wait_until(pilot, lambda: [r.text for r in rows(app, UserRow)] == [
            "Remember the word cobalt-5521 and reply: noted."])
        assert app.ready.name == "Remember the word cobalt-5521 and reply: noted."
        assert [r.text for r in rows(app, AssistantRow)] == ["noted."]
        await pilot.press(*"what word", "enter")
        await wait_until(pilot, lambda: [r.text for r in rows(app, AssistantRow)] == ["noted.", "cobalt-5521"],
                         timeout=30.0)
    assert s.params("session/load")[0]["sessionId"] == S2 and s.params("session/close") == [{"sessionId": S1}]
    assert s.records("mismatch") == []


# --- review fixes: the bridge's database (G1) -------------------------------------------------------------------

GARBAGE = b"this is not a database " * 64


def _owned(store: BridgeStore, job_id: str, owner: str, created_at: float, *, session_id: str | None = None,
           requested: str | None = None, status: str = "running", label: str | None = None,
           prompt: str = "a prompt") -> None:
    fields: dict[str, Any] = {"backend": "neon", "status": status}
    store.insert_job(JobRecord(job_id=job_id, owner_id=owner, cwd="C:\\work\\project", mode="read_only",
                               requested_model=None, model=None, prompt_preview=prompt, label=label,
                               session_id=session_id, requested_session_id=requested, created_at=created_at,
                               **fields))


def _bump(database: Path) -> None:
    """What a bridge writing the database does to it: a new modification time."""
    stat = database.stat()
    os.utime(database, ns=(stat.st_atime_ns, stat.st_mtime_ns + 10**9))


def test_the_bridge_database_is_read_from_a_copy_that_is_deleted_after(tmp_path: Path,
                                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    import tempfile

    state, store = _bridge(tmp_path)
    _job(store, "neon-1", session_id=S1, status="running", label="scout")
    temp = tmp_path / "temp"
    temp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    opened: list[str] = []
    real = sqlite3.connect

    def connect(database: Any, *args: Any, **kwargs: Any) -> Any:
        opened.append(str(database).replace("\\", "/").lower())
        return real(database, *args, **kwargs)

    monkeypatch.setattr(agy_module.sqlite3, "connect", connect)
    before = _snapshot(state)
    jobs = read_bridge_jobs(state)
    assert jobs[S1].running and jobs[S1].name == "scout"
    assert opened and not any(state.as_posix().lower() + "/" in path for path in opened)
    assert all(path.startswith(temp.as_posix().lower() + "/") for path in opened)
    assert list(temp.iterdir()) == []  # the copy is gone
    assert _snapshot(state) == before


def test_a_copy_that_changed_while_it_was_taken_is_taken_again(tmp_path: Path,
                                                               monkeypatch: pytest.MonkeyPatch) -> None:
    state, store = _bridge(tmp_path)
    _job(store, "neon-1", session_id=S1)
    database = state / "bridge.db"
    copies: list[str] = []
    real = shutil.copyfile

    def copyfile(src: Any, dst: Any, *args: Any, **kwargs: Any) -> Any:
        out = real(src, dst, *args, **kwargs)
        copies.append(Path(src).name)
        if len(copies) == 1:  # a bridge writes while the first copy is taken
            _job(store, "neon-2", session_id=S2, status="running", label="late")
            _bump(database)
        return out

    monkeypatch.setattr(agy_module.shutil, "copyfile", copyfile)
    jobs = read_bridge_jobs(state)
    assert copies == ["bridge.db", "bridge.db"]
    assert jobs[S2].running and jobs[S2].name == "late"


def test_a_database_whose_copy_never_settles_marks_nothing_and_is_unknown(tmp_path: Path,
                                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    state, store = _bridge(tmp_path)
    _job(store, "neon-1", session_id=S1, status="running")
    real = shutil.copyfile

    def copyfile(src: Any, dst: Any, *args: Any, **kwargs: Any) -> Any:
        out = real(src, dst, *args, **kwargs)
        _bump(state / "bridge.db")
        return out

    monkeypatch.setattr(agy_module.shutil, "copyfile", copyfile)
    assert read_bridge_jobs(state) == {}
    assert agy_module._read_jobs(state) is None
    assert agy_module._read_jobs(tmp_path / "nothing here") == {}  # no database at all is no job, not unknown


async def test_resume_is_refused_when_the_bridges_jobs_cannot_be_read(tmp_path: Path) -> None:
    state = tmp_path / "bridge"
    state.mkdir()
    (state / "bridge.db").write_bytes(GARBAGE)
    s = AgySession(tmp_path, "resume_history", bridge_state_dir=state)
    await s.start(resume=S1, **NO_START)
    got = await s.until(lambda e: isinstance(e, SessionEnded))
    assert got == [SessionEnded("failed_to_start", None, agy_module.JOBS_UNKNOWN.format(id=S1))]
    assert agy_module.JOBS_UNKNOWN.format(id="x") == ("abc could not check whether a bridge job is running in agy "
                                                      "session x, so it did not reopen it.")
    assert _methods(s) == []
    await s.orch.close()


async def test_opening_a_session_is_refused_when_the_bridges_jobs_cannot_be_read(tmp_path: Path) -> None:
    state = tmp_path / "bridge"
    state.mkdir()
    steps = _in_folder(_steps("open_session"), tmp_path)
    s = AgySession(tmp_path, steps, bridge_state_dir=state)
    await s.ready()
    await s.turn(_prompt_text(steps, _prompt_steps(steps)[0]))
    page = await _list(s)
    assert [i.made_by for i in page.sessions] == [None, None]  # no database yet: no job
    (state / "bridge.db").write_bytes(GARBAGE)
    await s.orch.open_session(S2)
    got = await s.until(lambda e: isinstance(e, CallFailed))
    assert got == [CallFailed("open_session", agy_module.JOBS_UNKNOWN.format(id=S2))]
    assert s.params("session/load") == [] and s.params("session/close") == []
    await s.close()


async def test_the_bridges_jobs_are_read_off_the_event_loop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state, store = _bridge(tmp_path)
    _job(store, "neon-1", session_id=S2, status="running")
    steps = _in_folder(_steps("open_session"), tmp_path)
    s = AgySession(tmp_path, steps, bridge_state_dir=state)
    await s.ready()
    await s.turn(_prompt_text(steps, _prompt_steps(steps)[0]))
    real = sqlite3.connect

    def slow(*args: Any, **kwargs: Any) -> Any:
        time.sleep(0.6)
        return real(*args, **kwargs)

    monkeypatch.setattr(agy_module.sqlite3, "connect", slow)
    ticks = 0

    async def tick() -> None:
        nonlocal ticks
        while True:
            await asyncio.sleep(0.02)
            ticks += 1

    ticker = asyncio.create_task(tick())
    started = time.monotonic()
    await s.orch.open_session(S2)
    returned = time.monotonic() - started
    got = await s.until(lambda e: isinstance(e, CallFailed))
    ticker.cancel()
    assert returned < 0.3 and ticks >= 5  # the loop went on while the file was read
    assert got == [CallFailed("open_session", JOB_HOLDS.format(id=S2))]
    assert s.params("session/load") == []
    await s.close()


async def test_the_bridges_jobs_are_read_while_agy_lists(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`continue_found` with a pause before its second list's reply (the picker's)."""
    state, store = _bridge(tmp_path)
    _job(store, "neon-1", session_id=_id(37), label="scout")
    steps = _in_folder(_steps("continue_found"), tmp_path)
    second = _list_reply(steps, _list_reply(steps) + 1)
    steps.insert(second, {"dir": "sleep", "s": 0.4})
    s, _ = await _continued(tmp_path, steps, bridge_state_dir=state)
    seen: list[int] = []
    real = sqlite3.connect

    def connect(*args: Any, **kwargs: Any) -> Any:
        seen.append(sum(1 for way, m in list(s.wire) if way == "in" and "sessions" in (m.get("result") or {})))
        return real(*args, **kwargs)

    monkeypatch.setattr(agy_module.sqlite3, "connect", connect)
    page = await _list(s)
    assert seen == [1]  # read before the picker's list was answered
    assert {i.session_id: i.name for i in page.sessions}[_id(37)] == "scout"
    await s.close()


def test_each_session_is_merged_on_its_own_and_named_by_its_newest_job(tmp_path: Path) -> None:
    """A job that named two sessions (`session_id` and `requested_session_id` differ) changes neither's merge with
    the other's jobs. A label beats a prompt line, and the newest of each wins."""
    state, store = _bridge(tmp_path)
    store.register_owner("someone", os.getpid())
    a, b = _id(42), _id(41)  # both sessions' own jobs come before the job naming both, by id and by age
    _owned(store, "neon-1", "someone", 1.0, session_id=b, status="running", label="", prompt="")
    _owned(store, "neon-2", "someone", 2.0, session_id=a, status="completed", label="alpha")
    _owned(store, "neon-3", "someone", 3.0, session_id=a, requested=b, status="completed", label="", prompt="")
    _owned(store, "neon-4", "someone", 4.0, session_id=S1, status="completed", label="older")
    _owned(store, "neon-5", "someone", 5.0, session_id=S1, status="completed", label="newer")
    _owned(store, "neon-6", "someone", 6.0, session_id=S2, status="completed", prompt="first line\nsecond")
    _owned(store, "neon-7", "someone", 7.0, session_id=S2, status="completed", prompt="newest line")
    jobs = read_bridge_jobs(state)
    assert (jobs[a].running, jobs[a].name) == (False, "alpha")
    assert (jobs[b].running, jobs[b].name) == (True, None)
    assert jobs[S1].name == "newer" and jobs[S2].name == "newest line"


def test_a_job_that_named_two_sessions_before_their_own_jobs_changes_neither(tmp_path: Path) -> None:
    """The job naming both sessions is the oldest, so it is read last, after each session's own newer jobs."""
    state, store = _bridge(tmp_path)
    store.register_owner("someone", os.getpid())
    a, b = _id(44), _id(43)
    _owned(store, "neon-1", "someone", 1.0, session_id=a, requested=b, status="completed", label="", prompt="")
    _owned(store, "neon-2", "someone", 2.0, session_id=b, status="running", label="", prompt="")
    _owned(store, "neon-3", "someone", 3.0, session_id=a, status="completed", label="alpha")
    _owned(store, "neon-4", "someone", 4.0, session_id=b, status="completed", label="beta")
    jobs = read_bridge_jobs(state)
    assert (jobs[a].running, jobs[a].name) == (False, "alpha")
    assert (jobs[b].running, jobs[b].name) == (True, "beta")


def test_a_queued_or_running_job_whose_bridge_has_ended_holds_no_session(tmp_path: Path) -> None:
    import subprocess
    import sys

    state, store = _bridge(tmp_path)
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    store.register_owner("ended", os.getpid())
    store.mark_owner_exited("ended")
    store.register_owner("alive", os.getpid())
    store.register_owner("reused", os.getpid(), process_identity="win:0")  # the pid now names another process
    store.register_owner("dead", gone.pid)
    for n, (owner, status) in enumerate([("ended", "running"), ("alive", "queued"), ("reused", "running"),
                                         ("dead", "running"), ("nobody", "running")]):
        _owned(store, f"neon-{n}", owner, float(n), session_id=_id(50 + n), status=status)
    jobs = read_bridge_jobs(state)
    assert [jobs[_id(50 + n)].running for n in range(5)] == [False, True, False, False, False]


# --- review fixes: late replies and requests of the session left (G2) -------------------------------------------


def _second_new(steps: list[dict[str, Any]]) -> int:
    return [i for i, st in enumerate(steps) if st["dir"] == "out" and st["msg"].get("method") == "session/new"][1]


def _ask(request_id: int, method: str, params: dict[str, Any]) -> dict[str, Any]:
    return {"dir": "out", "msg": {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}}


def _answer(request_id: int, result: Any) -> dict[str, Any]:
    return {"dir": "in", "msg": {"jsonrpc": "2.0", "id": request_id, "result": result}}


async def _reply_in(s: AgySession, method: str) -> None:
    """Waits until the reply to abc's last `method` request has come."""
    ask = [m["id"] for way, m in s.wire if way == "out" and m.get("method") == method][-1]
    await until(lambda: any(way == "in" and m.get("id") == ask and "method" not in m for way, m in list(s.wire)))


def _switch_state(events: list[Any]) -> list[Any]:
    return [e for e in events if isinstance(e, (StateChanged, CallFailed))]


@pytest.mark.parametrize("answer", ["answered", "refused"])
async def test_a_mode_written_to_the_session_left_is_asked_of_the_new_one_and_its_late_reply_changes_nothing(
        tmp_path: Path, answer: str) -> None:
    """`new_session` with `set_mode("plan")` written to A right before `/clear`, its reply held back until the close
    of A is answered. B's reply (step 20) is at default, so after the model and level abc asks B for plan (answered
    `{}`), then closes A."""
    steps = _steps("new_session")
    new = _second_new(steps)
    close = _at(steps, _method("session/close"))
    close_reply = _reply_to(steps, close)
    late = _answer(50, {}) if answer == "answered" else _error(50, -32603, "no plan today")
    plan_in_b = [_ask(51, "session/set_mode", {"sessionId": S2, "modeId": "plan"}), _answer(51, {})]
    steps = (steps[:new] + [_ask(50, "session/set_mode", {"sessionId": S1, "modeId": "plan"})]
             + steps[new:close] + plan_in_b + steps[close:close_reply + 1] + [late] + steps[close_reply + 1:])
    s = AgySession(tmp_path, steps)
    await s.ready()
    await s.turn(_prompt_text(steps, _prompt_steps(steps)[0]))
    await s.orch.set_mode("plan")
    await s.orch.new_session()
    got = await s.until(lambda e: isinstance(e, SessionReady) and e.session_id == S2)
    assert (got[-1].session_id, got[-1].mode) == (S2, "plan")
    assert s.params("session/set_mode") == [{"sessionId": S1, "modeId": "plan"}, {"sessionId": S2, "modeId": "plan"}]
    asked = next(m["id"] for way, m in s.wire if way == "out" and m.get("method") == "session/set_mode"
                 and m["params"]["sessionId"] == S1)
    await until(lambda: any(way == "in" and m.get("id") == asked and "method" not in m for way, m in list(s.wire)))
    assert _switch_state(got + await _settle(s)) == [StateChanged(mode="plan")]  # the call's one outcome
    events = await s.turn(_prompt_text(steps, _prompt_steps(steps)[1]))
    assert _switch_state(events) == [] and events[-1].status == "completed"
    assert s.params("session/prompt")[-1]["sessionId"] == S2
    await s.close()
    assert s.records("mismatch") == []


@pytest.mark.parametrize("when", ["after the switch", "during the switch"])
async def test_a_model_reply_of_the_session_left_is_dropped_and_its_level_goes_nowhere(tmp_path: Path,
                                                                                    when: str) -> None:
    """`new_session` with `set_model("gemini-4-neon", "low")` written to A right before `/clear`. B's reply is at
    Neon high, so abc gives B the level low only (a copy of B's level reply, at Neon). A's reply (a copy of B's model
    reply, Hydrogen high) comes after the close of A, or between B's level and its reply."""
    steps = _steps("new_session")
    new = _second_new(steps)
    level = [i for i, st in enumerate(steps) if st["dir"] == "out" and st["msg"].get("params", {}).get("configId")
             == "thought_level"][1]
    level_reply = copy.deepcopy(steps[_reply_to(steps, level)])
    for option in level_reply["msg"]["result"]["configOptions"]:
        if option["id"] == "model":
            option["currentValue"] = "gemini-4-neon"
    close = _at(steps, _method("session/close"))
    late = _answer(50, copy.deepcopy(steps[_reply_to(steps, level - 2)]["msg"]["result"]))
    ask = _ask(50, "session/set_config_option", {"sessionId": S1, "configId": "model", "value": "gemini-4-neon"})
    switch = [steps[new], steps[new + 1], steps[level]]
    if when == "during the switch":
        switch += [late, level_reply] + steps[close:close + 3]
    else:
        switch += [level_reply] + steps[close:close + 3] + [late]
    steps = steps[:new] + [ask] + switch + steps[close + 3:]
    s = AgySession(tmp_path, steps)
    await s.ready()
    await s.turn(_prompt_text(steps, _prompt_steps(steps)[0]))
    await s.orch.set_model("gemini-4-neon", "low")
    await s.orch.new_session()
    got = await s.until(lambda e: isinstance(e, SessionReady) and e.session_id == S2)
    assert (got[-1].session_id, got[-1].model, got[-1].effort) == (S2, "gemini-4-neon", "low")
    ask = next(m["id"] for way, m in s.wire if way == "out" and m.get("params", {}).get("value") == "gemini-4-neon")
    await until(lambda: any(way == "in" and m.get("id") == ask and "method" not in m for way, m in list(s.wire)))
    assert _switch_state(await _settle(s)) == (
        [] if when == "during the switch" else [StateChanged(model="gemini-4-neon")])
    written = [(p["sessionId"], p["configId"], p["value"]) for p in s.params("session/set_config_option")]
    assert written[2:] == [(S1, "model", "gemini-4-neon"), (S2, "thought_level", "low")]
    events = await s.turn(_prompt_text(steps, _prompt_steps(steps)[1]))
    assert _switch_state(events) == [] and s.params("session/prompt")[-1]["sessionId"] == S2
    await s.close()
    assert s.records("mismatch") == []


async def test_a_permission_request_of_the_session_left_is_cancelled_and_holds_no_steer(tmp_path: Path) -> None:
    """`new_session`, with a request of A (a copy of `resume_moved`'s) coming during B's turn, abc's answer to it,
    then a steer of B and its reply after the turn's own."""
    steps = _steps("new_session")
    prompt = _prompt_steps(steps)[1]
    request = copy.deepcopy(_steps("resume_moved")[_at(_steps("resume_moved"), _method("session/request_permission"))])
    request["msg"]["id"] = "x1"
    request["msg"]["params"]["sessionId"] = S1
    request["msg"]["params"]["toolCall"]["toolCallId"] = "call_9"
    cancelled = {"dir": "out", "msg": {"jsonrpc": "2.0", "id": "x1", "result": {"outcome": {"outcome": "cancelled"}}}}
    steer = _ask(60, "session/prompt", {"sessionId": S2, "prompt": [{"type": "text", "text": "and say hi"}]})
    end = _reply_to(steps, prompt)
    steps = (steps[:prompt + 1] + [request, cancelled, steer] + steps[prompt + 1:end + 1]
             + [_answer(60, {"stopReason": "end_turn"})] + steps[end + 1:])
    s, _, _ = await _cleared(tmp_path, steps)
    await s.orch.send(_prompt_text(steps, prompt))
    await until(lambda: any(way == "in" and m.get("id") == "x1" for way, m in list(s.wire)))
    await s.orch.steer("m1", "and say hi")
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert not _of(events, ApprovalRequested)
    assert [m for m in s.written() if m.get("id") == "x1"] == [cancelled["msg"]]
    assert _of(events, SteerDelivered) == [SteerDelivered("m1")] and events[-1].status == "completed"
    assert s.params("session/prompt")[-1] == {"sessionId": S2, "prompt": [{"type": "text", "text": "and say hi"}]}
    await s.close()
    assert s.records("mismatch") == []


# --- review fixes: a session that works in another folder (G3) --------------------------------------------------


def _notices(events: list[Any]) -> list[str]:
    return [e.event.text for e in events if hasattr(e, "event") and e.event.kind == "notice"]


def _wire_index(s: AgySession, pred: Any) -> int:
    return next(i for i, (way, m) in enumerate(list(s.wire)) if pred(way, m))


def _moved_list(steps: list[dict[str, Any]], answer: str, pause: float = 0.5) -> list[dict[str, Any]]:
    """`resume_moved` with a pause before its list's reply, which is as recorded, an error, or never comes."""
    steps = copy.deepcopy(steps)
    reply = _list_reply(steps)
    if answer == "error":
        steps[reply] = _error(steps[reply]["msg"]["id"], -32603, "no list today")
    if answer == "silent":
        del steps[reply]
    else:
        steps.insert(reply, {"dir": "sleep", "s": pause})
    return steps


async def test_a_prompt_waits_for_the_list_that_tells_the_sessions_folder(tmp_path: Path) -> None:
    """`resume_moved` with a pause before its list's reply: the message is sent right after `SessionReady`."""
    steps = _moved_list(_steps("resume_moved"), "answered")
    s = AgySession(tmp_path, steps)
    first = await s.ready(resume=S1)
    assert first.cwd == str(tmp_path)
    events = await s.answering(_prompt_text(steps, _prompt_steps(steps)[0]), _allow)
    assert _notices(events)[0] == agy_module.HELD_FOR_FOLDER
    assert agy_module.HELD_FOR_FOLDER == "Your message goes once agy says which folder this session works in."
    again = _of(events, SessionReady)[0]
    assert (again.cwd, again.name) == (MOVED_TO, "Run Shell Command Kept-4410")  # the list's title: agy named none
    assert Notice(MOVED.format(folder=MOVED_TO)) in events
    listed = _wire_index(s, lambda way, m: way == "in" and "sessions" in (m.get("result") or {}))
    prompt = _wire_index(s, lambda way, m: way == "out" and m.get("method") == "session/prompt")
    assert listed < prompt
    assert events[-1].status == "completed"
    await s.close()
    assert s.records("mismatch") == []


@pytest.mark.parametrize("answer", ["error", "silent"])
async def test_a_folder_list_that_fails_or_never_comes_lets_the_prompt_go_with_one_line(tmp_path: Path,
                                                                                       answer: str) -> None:
    """`resume_moved` with its list answered by an error after a pause (abc would wait 5 s), or never answered (abc
    waits 0.3 s)."""
    steps = _moved_list(_steps("resume_moved"), answer)
    s = AgySession(tmp_path, steps, folder_wait_seconds=0.3 if answer == "silent" else 5.0)
    await s.ready(resume=S1)
    started = time.monotonic()
    events = await s.answering(_prompt_text(steps, _prompt_steps(steps)[0]), _allow)
    assert time.monotonic() - started < 4.0  # an error lets the message go at once, not when abc stops waiting
    assert _notices(events)[:2] == [agy_module.HELD_FOR_FOLDER, agy_module.FOLDER_UNCONFIRMED]
    assert agy_module.FOLDER_UNCONFIRMED == ("agy did not say which folder this session works in, so your message went "
                                             "without it.")
    assert all(e.cwd == str(tmp_path) for e in _of(events, SessionReady)) and not _of(events, Notice)
    assert events[-1].status == "completed"
    if answer == "error":
        failed = _wire_index(s, lambda way, m: way == "in" and "error" in m)
        assert failed < _wire_index(s, lambda way, m: way == "out" and m.get("method") == "session/prompt")
    await s.close()
    assert s.records("mismatch") == []


async def test_stop_while_a_prompt_waits_for_the_folder_ends_the_turn_and_writes_nothing(tmp_path: Path) -> None:
    """`resume_moved` with a pause before its list's reply: the message waits, is stopped, then is sent again."""
    steps = _moved_list(_steps("resume_moved"), "answered", pause=1.0)
    s = AgySession(tmp_path, steps)
    await s.ready(resume=S1)
    text = _prompt_text(steps, _prompt_steps(steps)[0])
    await s.orch.send(text)
    await s.orch.interrupt()
    stopped = await s.until(lambda e: isinstance(e, TurnEnded), timeout=0.5)
    assert stopped[-1].status == "interrupted"
    assert s.params("session/prompt") == [] and s.params("session/cancel") == []
    await s.until(lambda e: isinstance(e, Notice))  # the folder is known
    events = await s.answering(text, _allow)
    assert events[-1].status == "completed" and len(s.params("session/prompt")) == 1
    await s.close()


async def test_resume_with_no_option_to_write_lists_with_the_load_and_session_ready_has_the_folder(
        tmp_path: Path) -> None:
    """`resume_history` with its list written beside the load and answered before the load's replay and reply: the
    session works in `C:\\work\\project`."""
    steps = _steps("resume_history")
    load, listed = _at(steps, _method("session/load")), _at(steps, _method("session/list"))
    steps = steps[:load + 1] + steps[listed:listed + 2] + steps[load + 1:listed]
    s = AgySession(tmp_path, steps)
    await s.start(resume=S1, **NO_START)
    got = await s.until(lambda e: isinstance(e, Notice))
    assert isinstance(got[0], SessionReady) and (got[0].cwd, got[0].name) == (MOVED_TO, "Execute Shell Command Echo")
    assert [e.cwd for e in _of(got, SessionReady)] == [MOVED_TO] * len(_of(got, SessionReady))
    assert got[-1] == Notice(MOVED.format(folder=MOVED_TO))
    assert _methods(s) == ["initialize", "session/load", "session/list"]
    await s.close()
    assert s.records("mismatch") == []


async def test_continue_names_the_session_from_the_list(tmp_path: Path) -> None:
    s, got = await _continued(tmp_path)
    assert (got[0].session_id, got[0].name) == (S2, "Run Shell Command Kept-4410")
    await s.close()


# --- review fixes: the history (G4) -----------------------------------------------------------------------------


def _edit(n: int) -> dict[str, Any]:
    return {"sessionUpdate": "tool_call", "toolCallId": f"call_{n}", "name": "edit_file", "kind": "edit",
            "status": "completed", "rawInput": {"TargetFile": "a.txt"},
            "content": [{"type": "diff", "path": "a.txt", "oldText": "old\n", "newText": f"new {n}\n"}]}


def _command(call_id: str, output: str) -> dict[str, Any]:
    return {"sessionUpdate": "tool_call", "toolCallId": call_id, "name": "run_command", "kind": "execute",
            "status": "failed", "rawInput": {"CommandLine": "ping"}, "rawOutput": {"output": output, "exit_code": -1}}


def test_the_history_keeps_at_most_20_short_turns() -> None:
    """A composed replay: 25 messages, each answered."""
    updates = [u for n in range(25) for u in (_user(f"message {n}"), _said(f"answer {n}"))]
    history = _history(updates)
    assert history is not None and history.older and len(history.turns) == HISTORY_TURNS == 20
    assert history.turns[0].entries == (UserMessage("message 5"), history.turns[0].entries[1])
    assert history.turns[-1].entries[0] == UserMessage("message 24")


def test_the_history_makes_no_diff_for_a_turn_it_leaves_out(monkeypatch: pytest.MonkeyPatch) -> None:
    """A composed replay: 25 messages, each with an edit."""
    made: list[str] = []
    real = agy_module._diffs

    def diffs(call: dict[str, Any]) -> Any:
        made.append(call["toolCallId"])
        return real(call)

    monkeypatch.setattr(agy_module, "_diffs", diffs)
    history = _history([u for n in range(25) for u in (_user(f"message {n}"), _edit(n))])
    assert history is not None and len(history.turns) == 20
    assert made == [f"call_{n}" for n in range(5, 25)]
    assert history.turns[0].entries[2].kind == "file_edit" and "+new 5" in history.turns[0].entries[2].text


def test_a_slash_word_joins_only_a_message_that_starts_with_a_space_and_ends_at_the_agents_reply() -> None:
    """A composed replay: `/plan` then ` its message` (plan mode), `/compact` then `hello`, `/review` answered at
    once."""
    updates = [_user("/plan"), _user(" add a line"), _said("planned"),
               _user("/compact"), _user("hello"), _said("hi"),
               _user("/review"), _said("looks fine"), _user("thanks")]
    history = _history(updates)
    assert history is not None
    assert [[getattr(e, "text", None) for e in t.entries] for t in history.turns] == [
        ["/plan add a line", "planned"], ["/compact"], ["hello", "hi"], ["/review", "looks fine"], ["thanks"]]


def test_a_turn_that_went_on_after_a_stopped_command_is_not_marked_stopped() -> None:
    stopped = "Command was terminated by signal or canceled.\n\nCommand output:\n"
    history = _history([_user("ping it"), _command("call_1", stopped), _said("It was stopped; here is why."),
                        _user("ping again"), _command("call_2", stopped)])
    assert history is not None and [t.status for t in history.turns] == ["completed", "interrupted"]


def test_tool_calls_with_the_same_id_in_two_turns_are_each_their_turns_own() -> None:
    """agy's call ids are sanitised here, but nothing says a later turn cannot use an id again."""
    first = _command("call_1", "Command exited with code 0.\n\nCommand output:\none")
    second = {**_command("call_1", "Command exited with code 0.\n\nCommand output:\ntwo"), "status": "completed"}
    history = _history([_user("one"), first, _user("two"), second])
    assert history is not None
    assert [[(e.kind, getattr(e, "output", None)) for e in t.entries[1:]] for t in history.turns] == [
        [("command", None), ("command_result", "one")], [("command", None), ("command_result", "two")]]


# --- review fixes: the switch's structure (G5) ------------------------------------------------------------------


def _boom(_: Any) -> Any:
    raise RuntimeError("boom")


async def test_a_replay_that_cannot_be_read_fails_the_start_before_session_ready(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`resume_history`, with the history builder made to fail."""
    monkeypatch.setattr(agy_module, "_history", _boom)
    s = AgySession(tmp_path, _in_folder(_steps("resume_history"), tmp_path))
    await s.start(resume=S1, **NO_START)
    got = await s.until(lambda e: isinstance(e, SessionEnded))
    assert got == [SessionEnded("failed_to_start", None, "agy start-up failed at session/load: RuntimeError: boom")]
    await s.orch.close()


async def test_a_replay_that_cannot_be_read_refuses_the_switch_and_closes_the_session_opened(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`open_session` up to the reply to the load of A, then abc's close of A, with the history builder made to
    fail."""
    steps = _in_folder(_steps("open_session"), tmp_path)
    load = _at(steps, _method("session/load"))
    steps = steps[:_reply_to(steps, load) + 1] + [_ask(70, "session/close", {"sessionId": S2}), _answer(70, {})]
    s = AgySession(tmp_path, steps)
    await s.ready()
    await s.turn(_prompt_text(steps, _prompt_steps(steps)[0]))
    await _list(s)
    monkeypatch.setattr(agy_module, "_history", _boom)
    await s.orch.open_session(S2)
    got = await s.until(lambda e: isinstance(e, CallFailed))
    assert got == [CallFailed("open_session", "abc could not read agy's reply to session/load: RuntimeError: boom")]
    await until(lambda: s.params("session/close") == [{"sessionId": S2}])
    assert not await _settle(s, 0.3)
    await s.orch.set_effort("high")  # still in B
    await until(lambda: len(s.params("session/set_config_option")) == 3)
    assert s.params("session/set_config_option")[-1]["sessionId"] == S1
    await s.close()


async def test_an_update_on_the_way_that_cannot_be_read_does_not_undo_the_switch(tmp_path: Path) -> None:
    """`new_session` with two updates of B right after the reply to B's `session/new`: one abc fails to read, then a
    usage reading."""
    steps = _steps("new_session")
    new = _second_new(steps)
    usage = copy.deepcopy(steps[_at(steps, _kind("usage_update"), new)])
    usage["msg"]["params"]["update"].update(used=55, size=SIZE)
    odd = copy.deepcopy(usage)
    odd["msg"]["params"]["update"] = {"sessionUpdate": "odd"}
    s = AgySession(tmp_path, steps[:new + 2] + [odd, usage] + steps[new + 2:])
    real = s.orch._on_update

    def on_update(update: dict[str, Any]) -> None:
        if update.get("sessionUpdate") == "odd":
            raise RuntimeError("cannot read it")
        real(update)

    s.orch._on_update = on_update  # type: ignore[method-assign]
    await s.ready()
    await s.turn(_prompt_text(steps, _prompt_steps(steps)[0]))
    await s.orch.new_session()
    got = await s.until(lambda e: isinstance(e, SessionReady) and e.session_id == S2)
    got += await _settle(s, 0.3)
    assert [type(e) for e in got] == [SessionReady, UsageUpdated]
    assert got[1] == UsageUpdated(context_used=55, context_size=SIZE)
    events = await s.turn(_prompt_text(steps, _prompt_steps(steps)[1]))
    assert events[-1].status == "completed" and s.params("session/prompt")[-1]["sessionId"] == S2
    await s.close()


async def test_the_new_sessions_updates_before_agy_names_it_are_applied_after_its_session_ready(
        tmp_path: Path) -> None:
    """`new_session` with a copy of a usage reading of B right before the reply to B's `session/new`."""
    steps = _steps("new_session")
    new = _second_new(steps)
    usage = copy.deepcopy(steps[_at(steps, _kind("usage_update"), new)])
    usage["msg"]["params"]["update"].update(used=55, size=SIZE)
    s, _, got = await _cleared(tmp_path, steps[:new + 1] + [usage] + steps[new + 1:])
    assert [type(e) for e in got] == [SessionReady, UsageUpdated]
    assert got[1] == UsageUpdated(context_used=55, context_size=SIZE)
    await s.close()


async def test_updates_of_another_session_or_of_none_are_not_taken_while_the_start_has_no_session(
        tmp_path: Path) -> None:
    """`new_session` with two usage readings before the reply to the first `session/new`: one of another session,
    one naming no session."""
    steps = _steps("new_session")
    usage = copy.deepcopy(steps[_at(steps, _kind("usage_update"))])
    usage["msg"]["params"].update(sessionId=_id(9))
    usage["msg"]["params"]["update"].update(used=999, size=SIZE)
    nameless = copy.deepcopy(usage)
    del nameless["msg"]["params"]["sessionId"]
    nameless["msg"]["params"]["update"]["used"] = 998
    first = _at(steps, _method("session/new"))
    s = AgySession(tmp_path, steps[:first + 1] + [usage, nameless] + steps[first + 1:])
    await s.ready()
    events = await s.turn(_prompt_text(steps, _prompt_steps(steps)[0]))
    readings = [e.context_used for e in s.events if isinstance(e, UsageUpdated)]
    assert 999 not in readings and 998 not in readings and readings  # A's own readings came
    assert events[-1].status == "completed"
    await s.close()


async def test_the_new_sessions_set_up_is_checked_against_what_it_offers(tmp_path: Path) -> None:
    """`new_session` with B's reply offering Hydrogen no level low (its flat id taken out), and without B's level
    write: abc writes B the model, then says low is not offered."""
    steps = _steps("new_session")
    new = _second_new(steps)
    models = steps[new + 1]["msg"]["result"]["models"]["availableModels"]
    models[:] = [m for m in models if m["modelId"] != "gemini-4-hydrogen-low"]
    level = [i for i, st in enumerate(steps) if st["dir"] == "out" and st["msg"].get("params", {}).get("configId")
             == "thought_level"][1]
    close = _at(steps, _method("session/close"))
    s, _, got = await _cleared(tmp_path, steps[:level] + steps[close:])
    written = [(p["sessionId"], p["configId"], p["value"]) for p in s.params("session/set_config_option")]
    assert written[2:] == [(S2, "model", "gemini-4-hydrogen")]
    assert [type(e) for e in got] == [SessionReady, CallFailed]
    assert (got[0].model, got[0].effort) == ("gemini-4-hydrogen", "high")
    assert got[1] == CallFailed("set_effort", "Gemini 4 Hydrogen offers no thinking level low.")
    await s.close()
    assert s.records("mismatch") == []


# --- review fixes: --resume and the kept list (G6) --------------------------------------------------------------


async def test_resume_takes_the_id_without_the_spaces_around_it(tmp_path: Path) -> None:
    s = AgySession(tmp_path, _in_folder(_steps("resume_history"), tmp_path))
    ready = await s.ready(resume=f"  {S1}\n", **NO_START)
    assert ready.session_id == S1
    assert s.params("session/load") == [{"sessionId": S1, "cwd": str(tmp_path), "mcpServers": []}]
    await s.close()


async def test_resume_writes_no_list_when_agy_offers_none(tmp_path: Path) -> None:
    """`resume_history` with a copy of its `initialize` reply that offers `session/load` and no `session/list`."""
    steps = _in_folder(_steps("resume_history"), tmp_path)
    steps[1]["msg"]["result"]["agentCapabilities"]["sessionCapabilities"] = {"load": {}}
    s = AgySession(tmp_path, steps)
    ready = await s.ready(resume=S1, **NO_START)
    await _settle(s)
    assert ready.session_id == S1 and not ready.capabilities.sessions
    assert _methods(s) == ["initialize", "session/load"]
    await s.close()


async def test_opening_another_folders_session_the_list_named_needs_no_list_of_its_own(tmp_path: Path) -> None:
    """`continue_found` (S2 reopened, then the picker's list, which names S1 in `C:\\work\\elsewhere`), then the
    load of S1 composed from its load (the replay and reply given S1's id) and abc's close of S2."""
    steps = _in_folder(_steps("continue_found"), tmp_path)
    load = _at(steps, _method("session/load"))
    reply = _reply_to(steps, load)
    composed = [_ask(80, "session/load", {"sessionId": S1, "cwd": str(tmp_path), "mcpServers": []})]
    for step in copy.deepcopy(steps[load + 1:reply + 1]):
        if "params" in step["msg"]:
            step["msg"]["params"]["sessionId"] = S1
        else:
            step["msg"].update(id=80, result={**step["msg"]["result"], "sessionId": S1})
        composed.append(step)
    composed += [_ask(81, "session/close", {"sessionId": S2}), _answer(81, {})]
    s, _ = await _continued(tmp_path, steps + composed)
    page = await _list(s)
    assert S1 not in [i.session_id for i in page.sessions]  # not this folder's
    await s.orch.open_session(S1)
    got = await s.until(lambda e: isinstance(e, Notice))
    ready = _of(got, SessionReady)
    assert [(e.session_id, e.cwd, e.name) for e in ready] == [
        (S1, "C:\\work\\elsewhere", "Single Word Reply Elsewhere")]
    assert got[-1] == Notice(MOVED.format(folder="C:\\work\\elsewhere"))
    assert s.params("session/load")[-1] == {"sessionId": S1, "cwd": str(tmp_path), "mcpServers": []}
    assert s.params("session/close") == [{"sessionId": S2}]
    await _settle(s)
    assert len(s.params("session/list")) == 2  # the start's and the picker's: none for S1
    await s.close()
    assert s.records("mismatch") == []


# --- review fixes: tests that reach their target (G7) -----------------------------------------------------------


async def test_continue_passes_over_a_bridge_jobs_session_to_the_next_one_and_shows_that_ones_replay(
        tmp_path: Path) -> None:
    """`continue_found` with the newest session of this folder (S2) made by a bridge job, and the load's replay,
    reply and later updates given S3's id: the stand-in answers whatever is loaded."""
    state, store = _bridge(tmp_path)
    _job(store, "neon-1", session_id=S2)
    steps = _in_folder(_steps("continue_found"), tmp_path)
    load = _at(steps, _method("session/load"))
    for step in steps[load + 1:]:
        params = step["msg"].get("params")
        if isinstance(params, dict) and params.get("sessionId") == S2:
            params["sessionId"] = S3
        result = step["msg"].get("result")
        if isinstance(result, dict) and result.get("sessionId") == S2:
            result["sessionId"] = S3
    s, got = await _continued(tmp_path, steps, bridge_state_dir=state)
    assert s.params("session/list") == [{"cwd": str(tmp_path)}]
    assert s.params("session/load") == [{"sessionId": S3, "cwd": str(tmp_path), "mcpServers": []}]
    assert got[0].session_id == S3
    history = _of(got, SessionHistory)[0]
    assert history.turns[0].entries[0] == UserMessage(
        "Run the shell command `echo kept-4410` and reply with what it printed.")
    assert UsageUpdated(context_used=11540, context_size=SIZE) in got  # S3's own reading
    await s.close()


async def test_clear_does_not_wait_for_the_close_of_the_session_left(tmp_path: Path) -> None:
    """`new_session` with the reply to the close of A held back until half a second after B's turn has ended."""
    steps = _steps("new_session")
    close = _at(steps, _method("session/close"))
    reply = _reply_to(steps, close)
    end = _reply_to(steps, _prompt_steps(steps)[1])
    steps = steps[:reply] + steps[reply + 1:end + 1] + [{"dir": "sleep", "s": 0.5}, steps[reply]]
    s, _, got = await _cleared(tmp_path, steps)
    assert got[0].session_id == S2
    events = await s.turn(_prompt_text(steps, _prompt_steps(steps)[1]))
    asked = next(m["id"] for way, m in s.wire if way == "out" and m.get("method") == "session/close")
    assert not any(way == "in" and m.get("id") == asked for way, m in list(s.wire))  # still not answered
    assert events[-1].status == "completed"
    assert s.params("session/close") == [{"sessionId": S1}]
    assert s.params("session/prompt")[-1] == {"sessionId": S2, "prompt": [
        {"type": "text", "text": _prompt_text(steps, _prompt_steps(steps)[1])}]}
    await until(lambda: any(way == "in" and m.get("id") == asked for way, m in list(s.wire)))
    await s.close()
    assert s.records("mismatch") == []


async def test_opening_a_session_at_other_options_gives_it_the_windows_model_level_and_mode(tmp_path: Path) -> None:
    """`open_session` with plan mode set in B before A is opened, A's load reply at Neon high, and abc's three
    writes to A answered with copies of `new_session`'s replies (Hydrogen high, then Hydrogen low) and `{}`."""
    steps = _in_folder(_steps("open_session"), tmp_path)
    load = _at(steps, _method("session/load"))
    reply = _reply_to(steps, load)
    loaded = copy.deepcopy(steps[reply])
    for option in loaded["msg"]["result"]["configOptions"]:
        option["currentValue"] = {"model": "gemini-4-neon", "thought_level": "high"}.get(option["id"],
                                                                                        option["currentValue"])
    new = _steps("new_session")
    level = [i for i, st in enumerate(new) if st["dir"] == "out" and st["msg"].get("params", {}).get("configId")
             == "thought_level"][1]
    model_reply, level_reply = new[_reply_to(new, level - 2)], new[_reply_to(new, level)]
    writes = [_ask(91, "session/set_config_option", {"sessionId": S2, "configId": "model",
                                                     "value": "gemini-4-hydrogen"}),
              {"dir": "in", "msg": {**model_reply["msg"], "id": 91}},
              _ask(92, "session/set_config_option", {"sessionId": S2, "configId": "thought_level", "value": "low"}),
              {"dir": "in", "msg": {**level_reply["msg"], "id": 92}},
              _ask(93, "session/set_mode", {"sessionId": S2, "modeId": "plan"}), _answer(93, {})]
    plan = [_ask(90, "session/set_mode", {"sessionId": S1, "modeId": "plan"}), _answer(90, {})]
    steps = steps[:load] + plan + steps[load:reply] + [loaded] + writes + steps[reply + 1:]
    s = AgySession(tmp_path, steps)
    await s.ready()
    await s.turn(_prompt_text(steps, _prompt_steps(steps)[0]))
    await _list(s)
    await s.orch.set_mode("plan")
    await s.until(lambda e: isinstance(e, StateChanged))
    await s.orch.open_session(S2)
    got = await s.until(lambda e: isinstance(e, SessionReady) and e.session_id == S2)
    ready = got[-1]
    assert (ready.model, ready.effort, ready.mode) == ("gemini-4-hydrogen", "low", "plan")
    written = [(m["method"], m["params"]) for m in s.written() if "method" in m]
    loaded_at = [i for i, (method, _) in enumerate(written) if method == "session/load"][0]
    assert written[loaded_at:] == [
        ("session/load", {"sessionId": S2, "cwd": str(tmp_path), "mcpServers": []}),
        ("session/set_config_option", {"sessionId": S2, "configId": "model", "value": "gemini-4-hydrogen"}),
        ("session/set_config_option", {"sessionId": S2, "configId": "thought_level", "value": "low"}),
        ("session/set_mode", {"sessionId": S2, "modeId": "plan"}),
        ("session/close", {"sessionId": S1}),
    ]
    await s.close()
    assert s.records("mismatch") == []


async def test_opening_a_session_whose_running_jobs_row_is_still_in_the_wal_is_refused(tmp_path: Path) -> None:
    state, store = _bridge(tmp_path)
    _job(store, "neon-1", session_id=S1)
    steps = _in_folder(_steps("open_session"), tmp_path)
    s = AgySession(tmp_path, steps, bridge_state_dir=state)
    await s.ready()
    await s.turn(_prompt_text(steps, _prompt_steps(steps)[0]))
    await _list(s)
    writer = sqlite3.connect(state / "bridge.db", isolation_level=None)
    try:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("INSERT INTO owners (owner_id, pid, started_at, last_heartbeat) VALUES ('o', ?, 0, 0)",
                       (os.getpid(),))
        writer.execute("INSERT INTO jobs (job_id, owner_id, backend, cwd, mode, prompt_preview, status, created_at, "
                       "requested_session_id) VALUES ('neon-2', 'o', 'neon', 'c', 'read_only', 'in the wal', "
                       "'running', 9, ?)", (S2,))
        assert (state / "bridge.db-wal").stat().st_size > 0
        await s.orch.open_session(S2)
        got = await s.until(lambda e: isinstance(e, CallFailed))
    finally:
        writer.close()
    assert got == [CallFailed("open_session", JOB_HOLDS.format(id=S2))]
    assert _methods(s)[-1] == "session/list" and s.params("session/load") == []
    await s.close()


def test_a_slash_word_before_a_tool_call_is_a_message_of_its_own() -> None:
    """A composed replay: `/init` then a command, `/compact` then a call with no id and an empty piece of text, each
    followed by a message that starts with a space."""
    done = {**_command("call_1", "Command exited with code 0.\n\nCommand output:\nok"), "status": "completed"}
    updates = [_user("/init"), done, _user(" one"),
               _user("/compact"), {"sessionUpdate": "tool_call", "status": "completed"}, _user(" two"),
               _user("/clear"), _said(""), _user(" three")]
    history = _history(updates)
    assert history is not None
    assert [[getattr(e, "text", None) or e.kind for e in t.entries] for t in history.turns] == [
        ["/init", "ping", "ping"], [" one"], ["/compact"], [" two"], ["/clear"], [" three"]]


def test_the_history_counts_each_turns_entries_as_it_builds_them() -> None:
    """Every tool call of the recordings, as their updates merge, and composed calls of each kind and state."""
    calls: dict[Any, dict[str, Any]] = {}
    for path in sorted((Path(__file__).parent / "fixtures" / "chat" / "agy").glob("*.jsonl")):
        for step in _steps(path.stem):
            msg = step.get("msg") if isinstance(step.get("msg"), dict) else {}
            update = (msg.get("params") or {}).get("update") if step.get("dir") == "in" else None
            if isinstance(update, dict) and update.get("sessionUpdate") in ("tool_call", "tool_call_update"):
                calls.setdefault((path.stem, update.get("toolCallId")), {}).update(update)
    two = {**_edit(4), "content": [*_edit(4)["content"], {"type": "diff", "path": "b.txt", "newText": "b\n"}]}
    composed = [_edit(1), {**_edit(2), "status": "failed"}, {**_edit(3), "content": []}, two,
                _command("call_5", "Command exited with code 1.\n\nCommand output:\nno"),
                {"sessionUpdate": "tool_call", "toolCallId": "call_6", "name": "call_mcp_tool", "kind": "other",
                 "status": "completed", "rawInput": {"ServerName": "s", "ToolName": "t"}},
                {"sessionUpdate": "tool_call", "toolCallId": "call_7", "name": "view_file", "kind": "read",
                 "status": "in_progress"}]
    calls.update({("composed", n): call for n, call in enumerate(composed)})
    assert len(calls) > len(composed)
    for key, call in calls.items():
        raw = [UserMessage("m"), agy_module._Text("message", "history:1", ["a"]), ("call", "c")]
        assert agy_module._entry_count(raw, {"c": call}) == len(agy_module._past_turn(raw, {"c": call}).entries), key


async def test_a_folder_list_abc_cannot_take_still_lets_the_waiting_message_go(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`resume_moved` with a pause before its list's reply, and the folder check made to fail on it."""
    steps = _moved_list(_steps("resume_moved"), "answered")
    s = AgySession(tmp_path, steps, folder_wait_seconds=30.0)
    await s.ready(resume=S1)

    def broken(*_: Any) -> bool:
        raise RuntimeError("cannot compare")

    monkeypatch.setattr(agy_module, "same_folder", broken)
    started = time.monotonic()
    events = await s.answering(_prompt_text(steps, _prompt_steps(steps)[0]), _allow)
    assert time.monotonic() - started < 10.0 and events[-1].status == "completed"
    assert len(s.params("session/prompt")) == 1
    await s.close()


# --- fix round: an owner with no row, the jobs read before agy starts, the folder line ---------------------------


def test_a_queued_or_running_job_whose_owner_has_no_row_holds_no_session(tmp_path: Path) -> None:
    """A real bridge registers its owner before any job, and the store takes a job whose owner has no row as ended:
    so does abc."""
    state, store = _bridge(tmp_path)
    _owned(store, "neon-1", "nobody", 1.0, session_id=S1, status="running")
    _owned(store, "neon-2", "nobody", 2.0, requested=S2, status="queued")
    assert not store.is_owner_alive("nobody", is_pid_alive_fn=lambda _: True)
    jobs = read_bridge_jobs(state)
    assert not jobs[S1].running and not jobs[S2].running


async def test_resume_of_a_session_a_running_bridge_job_holds_never_starts_agy(tmp_path: Path) -> None:
    state, store = _bridge(tmp_path)
    _job(store, "neon-1", session_id=S1, status="running")
    s = AgySession(tmp_path, "resume_history", bridge_state_dir=state)
    await s.start(resume=S1, **NO_START)
    got = await s.until(lambda e: isinstance(e, SessionEnded))
    assert got == [SessionEnded("failed_to_start", None, JOB_HOLDS.format(id=S1))]
    assert s.records("start") == [] and s.wire == []  # the stand-in never ran
    await s.orch.close()


async def test_a_close_while_resume_reads_the_bridges_jobs_starts_nothing(tmp_path: Path,
                                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    """The read is held until `close()` has returned."""
    import threading

    entered, release = threading.Event(), threading.Event()

    def held(*_: Any) -> dict[str, Any]:
        entered.set()
        release.wait(5)
        return {}

    monkeypatch.setattr(agy_module, "_read_jobs", held)
    s = AgySession(tmp_path, "resume_history", bridge_state_dir=tmp_path / "bridge")
    starting = asyncio.create_task(s.start(resume=S1, **NO_START))
    try:
        await until(entered.is_set)
        await asyncio.wait_for(s.orch.close(), 5)
    finally:
        release.set()
    await asyncio.wait_for(starting, 5)
    assert await s.until(lambda e: isinstance(e, SessionEnded)) == [SessionEnded("closed", None, None)]
    assert s.records("start") == [] and s.wire == []


def _listed_with_the_load(answer: str) -> list[dict[str, Any]]:
    """`resume_history` with its list written beside the load and answered before the load's replay and reply (as
    in the test above), the answer an error or naming another session."""
    steps = _steps("resume_history")
    load, listed = _at(steps, _method("session/load")), _at(steps, _method("session/list"))
    steps = steps[:load + 1] + steps[listed:listed + 2] + steps[load + 1:listed]
    reply = _list_reply(steps)
    if answer == "error":
        steps[reply] = _error(steps[reply]["msg"]["id"], -32603, "no list today")
    else:
        for entry in steps[reply]["msg"]["result"]["sessions"]:
            if entry["sessionId"] == S1:
                entry["sessionId"] = _id(99)
    return steps


@pytest.mark.parametrize("answer", ["error", "other session"])
async def test_a_folder_list_written_with_the_load_that_fails_is_one_line_after_session_ready(
        tmp_path: Path, answer: str) -> None:
    s = AgySession(tmp_path, _listed_with_the_load(answer))
    await s.start(resume=S1, **NO_START)
    got = await s.until(lambda e: isinstance(e, Notice))
    got += await _settle(s)
    assert [type(e) for e in got[:2]] == [SessionReady, SessionHistory] and got[0].cwd == str(tmp_path)
    assert _of(got, Notice) == [Notice(agy_module.FOLDER_UNKNOWN)]
    assert agy_module.FOLDER_UNKNOWN == "agy did not say which folder this session works in."
    assert all(e.cwd == str(tmp_path) for e in _of(got, SessionReady))
    assert _methods(s) == ["initialize", "session/load", "session/list"]
    await s.close()


async def test_the_folder_line_is_one_line_in_all_when_a_message_waited(tmp_path: Path) -> None:
    """`resume_moved` with its list answered by an error after a pause, a message waiting for it."""
    steps = _moved_list(_steps("resume_moved"), "error")
    s = AgySession(tmp_path, steps)
    await s.ready(resume=S1)
    events = await s.answering(_prompt_text(steps, _prompt_steps(steps)[0]), _allow)
    events += await _settle(s)
    folder = (agy_module.FOLDER_UNCONFIRMED, agy_module.FOLDER_UNKNOWN)
    assert [t for t in _notices(events) if t in folder] == [agy_module.FOLDER_UNCONFIRMED]
    assert not [e for e in _of(events, Notice) if e.text in folder]
    await s.close()

"""`abc -r` with no id on the Claude Code route: Claude Code's saved sessions of the folder, read from its own files
(`claude_sessions`, only read), shown in a picker before the session starts; a pick starts Claude Code with that
session, Esc starts a new one. The session files are composed by hand, with made-up ids, in the shapes Claude Code
2.1.341 writes (a `mode` or `session-owner` record first, user records carrying `cwd` and `entrypoint`, `ai-title`,
`custom-title` and `last-prompt` records appended again as a session goes on). Every test points the config folder
at a temp folder; none reads the real one, and none starts Claude Code."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

import pytest
from test_chat_agy_sessions import _bridge, _job

from agent_bridge.chat import claude_sessions as cs
from agent_bridge.chat import cli
from agent_bridge.chat.claude import JOB_RUNNING, JOB_UNSETTLED, JOBS_UNKNOWN, ClaudeOrchestrator
from agent_bridge.chat.contract import SessionOptions
from agent_bridge.models import JobRecord

A = "00000000-0000-4000-8000-00000000000a"
B = "00000000-0000-4000-8000-00000000000b"
C = "00000000-0000-4000-8000-00000000000c"
D = "00000000-0000-4000-8000-00000000000d"


# --- composed session files ---------------------------------------------------------------------------------------


def _user(content: Any, cwd: str, *, entry: str = "cli", **fields: Any) -> dict[str, Any]:
    return {"type": "user", "cwd": cwd, "entrypoint": entry, "isSidechain": False, "userType": "external",
            "message": {"role": "user", "content": content}, **fields}


def _assistant(text: str, cwd: str) -> dict[str, Any]:
    return {"type": "assistant", "cwd": cwd, "message": {"role": "assistant", "content": [{"type": "text",
                                                                                             "text": text}]}}


def _file(config: Path, cwd: str, session_id: str, records: list[dict[str, Any]], *, at: float,
          folder: str | None = None, raw: bytes = b"") -> Path:
    where = config / "projects" / (folder or cs.slug(cwd))
    where.mkdir(parents=True, exist_ok=True)
    path = where / f"{session_id}.jsonl"
    path.write_bytes(b"".join(json.dumps(r).encode() + b"\n" for r in records) + raw)
    os.utime(path, (at, at))
    return path


def _session(config: Path, cwd: str, session_id: str, first: str, *, at: float, entry: str = "cli",
             title: str | None = None, renamed: str | None = None) -> Path:
    records = [{"type": "mode", "mode": "default"}, {"type": "session-owner"},
               _user(first, cwd, entry=entry, sessionId=session_id), _assistant("ok", cwd)]
    if title:
        records.append({"type": "ai-title", "aiTitle": title, "sessionId": session_id})
    if renamed:
        records.append({"type": "custom-title", "customTitle": renamed, "sessionId": session_id})
    records.append({"type": "last-prompt", "lastPrompt": first, "sessionId": session_id})
    return _file(config, cwd, session_id, records, at=at)


# --- the reader ---------------------------------------------------------------------------------------------------


def test_the_folders_sessions_are_listed_newest_first_with_their_titles_and_first_messages(tmp_path: Path) -> None:
    config, cwd = tmp_path / "claude", str(tmp_path / "work")
    _session(config, cwd, A, "Fix the parser\nand its tests", at=1000.0, title="Parser fix")
    _session(config, cwd, B, "Write the docs", at=3000.0, title="Docs", renamed="My docs", entry="sdk-cli")
    _session(config, cwd, C, "Plain one", at=2000.0)
    got = cs.saved_sessions(config, cwd)
    assert [(s.session_id, s.name, s.preview, s.used_at, s.made_by) for s in got] == [
        (B, "My docs", "Write the docs", 3000.0, None),
        (C, None, "Plain one", 2000.0, "Claude Code"),
        (A, "Parser fix", "Fix the parser", 1000.0, "Claude Code"),
    ]


def test_a_file_of_another_folder_with_the_same_slug_is_not_listed(tmp_path: Path) -> None:
    """`a_b` and `a-b` share a slug: the records' `cwd` decides."""
    config, cwd = tmp_path / "claude", str(tmp_path / "a_b")
    _session(config, cwd, A, "mine", at=1.0)
    _session(config, str(tmp_path / "a-b"), B, "the other folder's", at=2.0)
    assert cs.slug(cwd) == cs.slug(str(tmp_path / "a-b"))
    assert [s.session_id for s in cs.saved_sessions(config, cwd)] == [A]


def test_the_folder_is_matched_whatever_its_case_or_slashes_on_windows(tmp_path: Path) -> None:
    if os.name != "nt":
        pytest.skip("case and slashes are the same folder only on Windows")
    config, cwd = tmp_path / "claude", str(tmp_path / "Work")
    _session(config, cwd.lower().replace("\\", "/"), A, "hello", at=1.0)
    (config / "projects" / cs.slug(cwd.lower().replace("\\", "/"))).rename(config / "projects" / cs.slug(cwd))
    assert [s.session_id for s in cs.saved_sessions(config, cwd)] == [A]


def test_slash_commands_meta_records_and_tool_results_are_not_the_first_message(tmp_path: Path) -> None:
    config, cwd = tmp_path / "claude", str(tmp_path / "work")
    _file(config, cwd, A, [
        {"type": "mode", "mode": "default"},
        _user("<command-name>/model</command-name>\n<command-args></command-args>", cwd),
        _user("<local-command-stdout>Set model</local-command-stdout>", cwd),
        _user("Caveat: the messages below were generated by the user", cwd, isMeta=True),
        _user([{"type": "tool_result", "tool_use_id": "t1", "content": "done"}], cwd),
        _user("from a sub-agent", cwd, isSidechain=True),
        _user([{"type": "text", "text": "\n  the real one  \nsecond line"}], cwd),
    ], at=1.0)
    _file(config, cwd, B, [_user([{"type": "image", "source": {}}], cwd)], at=2.0)
    got = {s.session_id: s.preview for s in cs.saved_sessions(config, cwd)}
    assert got == {A: "the real one", B: "[image]"}


def test_a_session_with_no_real_message_is_not_listed(tmp_path: Path) -> None:
    config, cwd = tmp_path / "claude", str(tmp_path / "work")
    _file(config, cwd, A, [{"type": "mode", "mode": "default"}, _user("<command-name>/clear</command-name>", cwd),
                           {"type": "last-prompt", "lastPrompt": "/clear"}], at=1.0)
    _file(config, cwd, B, [{"type": "session-owner"}], at=2.0)
    _session(config, cwd, C, "said something", at=3.0)
    assert [s.session_id for s in cs.saved_sessions(config, cwd)] == [C]


def test_a_first_message_too_long_for_the_head_is_named_from_the_tail(tmp_path: Path) -> None:
    """A big paste: the first user line runs past the head and is cut there; the tail's `last-prompt`, and a later
    record's `cwd`, stand in."""
    config, cwd = tmp_path / "claude", str(tmp_path / "work")
    huge = "x" * (cs.HEAD_BYTES + 10)
    _file(config, cwd, A, [{"type": "mode", "mode": "default"}, _user(huge, cwd), _assistant("ok", cwd),
                           {"type": "last-prompt", "lastPrompt": "the latest question"}], at=1.0)
    assert [(s.session_id, s.preview) for s in cs.saved_sessions(config, cwd)] == [(A, "the latest question")]


def test_the_newest_title_is_read_from_the_tail_of_a_long_file_and_torn_lines_are_passed_over(tmp_path: Path) -> None:
    config, cwd = tmp_path / "claude", str(tmp_path / "work")
    filler = [_assistant("y" * 1000, cwd) for _ in range(300)]  # about 300 KB, past head and tail
    _file(config, cwd, A, [_user("first question", cwd), {"type": "ai-title", "aiTitle": "Old title"}, *filler,
                           {"type": "ai-title", "aiTitle": "New title"}],
          at=1.0, raw=b'not json\n{"type": "ai-title", "aiTitle": "torn')  # a bad line, then one still being written
    got = cs.saved_sessions(config, cwd)
    assert [(s.session_id, s.name, s.preview) for s in got] == [(A, "New title", "first question")]


def test_only_session_files_at_the_top_of_the_project_folder_are_read(tmp_path: Path) -> None:
    config, cwd = tmp_path / "claude", str(tmp_path / "work")
    path = _session(config, cwd, A, "mine", at=1.0)
    sub = path.parent / A / "subagents"
    sub.mkdir(parents=True)
    (sub / "agent-1.jsonl").write_text(json.dumps(_user("a sub-agent's task", cwd)) + "\n")
    _file(config, cwd, "agent-12345678", [_user("an old sub-agent file", cwd)], at=5.0)
    (path.parent / "notes.txt").write_text("not a session")
    assert [s.session_id for s in cs.saved_sessions(config, cwd)] == [A]


def test_a_long_folder_path_is_found_by_its_cut_slug(tmp_path: Path) -> None:
    config, cwd = tmp_path / "claude", str(tmp_path / ("deep" * 60))
    assert len(cs.slug(cwd)) > cs.SLUG_MAX
    _file(config, cwd, A, [_user("deep work", cwd)], at=1.0, folder=cs.slug(cwd)[:cs.SLUG_MAX] + "-1a2b3c")
    assert [s.session_id for s in cs.saved_sessions(config, cwd)] == [A]


def test_no_config_folder_and_no_project_folder_list_nothing(tmp_path: Path) -> None:
    assert cs.saved_sessions(tmp_path / "none", str(tmp_path)) == []
    (tmp_path / "claude" / "projects").mkdir(parents=True)
    assert cs.saved_sessions(tmp_path / "claude", str(tmp_path)) == []


def test_the_list_stops_at_the_shown_count(tmp_path: Path) -> None:
    config, cwd = tmp_path / "claude", str(tmp_path / "work")
    for n in range(5):
        _session(config, cwd, f"0000000{n}-0000-4000-8000-000000000000", f"message {n}", at=float(n))
    assert [s.preview for s in cs.saved_sessions(config, cwd, shown=3)] == ["message 4", "message 3", "message 2"]


def test_the_config_folder_is_claude_config_dir_else_the_home_folders(tmp_path: Path) -> None:
    assert cs.config_dir({"CLAUDE_CONFIG_DIR": str(tmp_path)}) == tmp_path
    assert cs.config_dir({}) == Path.home() / ".claude"


# --- the orchestrator -----------------------------------------------------------------------------------------------


def _orchestrator(tmp_path: Path, **kwargs: Any) -> ClaudeOrchestrator:
    return ClaudeOrchestrator(command=[str(tmp_path / "no-claude-here")],
                              base_env={"CLAUDE_CONFIG_DIR": str(tmp_path / "base-config")}, **kwargs)


async def test_saved_sessions_read_the_config_folder_the_child_would_use(tmp_path: Path) -> None:
    cwd = str(tmp_path / "work")
    _session(tmp_path / "base-config", cwd, A, "from the base", at=1.0)
    _session(tmp_path / "own-config", cwd, B, "from the session's own", at=1.0)
    orch = _orchestrator(tmp_path)
    assert [s.session_id for s in await orch.saved_sessions(SessionOptions(cwd=cwd))] == [A]
    options = SessionOptions(cwd=cwd, env={"CLAUDE_CONFIG_DIR": str(tmp_path / "own-config")})
    assert [s.session_id for s in await orch.saved_sessions(options)] == [B]


async def test_a_bridge_jobs_session_is_named_by_its_job_and_marked(tmp_path: Path) -> None:
    cwd = str(tmp_path / "work")
    _session(tmp_path / "base-config", cwd, A, "Do the review", at=1.0, entry="sdk-cli")
    _session(tmp_path / "base-config", cwd, B, "mine", at=2.0)
    state, store = _bridge(tmp_path)
    _job(store, "claude-1", session_id=A, label="reviewer", backend="claude")
    _job(store, "neon-1", session_id=B, label="an agy job", backend="neon")  # another backend's: not this
    got = await _orchestrator(tmp_path, bridge_state_dir=state).saved_sessions(SessionOptions(cwd=cwd))
    assert [(s.session_id, s.name, s.made_by) for s in got] == [(B, None, "Claude Code"), (A, "reviewer", "bridge job")]


async def test_reopening_is_refused_while_a_bridge_job_runs_in_it_or_its_stopped_turn_may_still_run(
        tmp_path: Path) -> None:
    state, store = _bridge(tmp_path)
    _job(store, "claude-1", session_id=A, status="running", backend="claude")
    _job(store, "claude-2", session_id=B, status="completed", backend="claude")
    orch = _orchestrator(tmp_path, bridge_state_dir=state)
    assert await orch.refusal_to_reopen(A) == JOB_RUNNING.format(id=A)
    assert await orch.refusal_to_reopen(B) is None
    assert await orch.refusal_to_reopen(C) is None
    record = JobRecord(job_id="claude-3", owner_id="someone", backend="claude", cwd="C:\\work", mode="read_only",
                       requested_model=None, model=None, prompt_preview="p", session_id=D, status="running",
                       started_at=time.time(), provider_invoked=True)
    store.insert_job(record)  # stopped while Claude Code's turn may have gone on, as the bridge writes one
    record.status, record.provider_state, record.finished_at = "cancelled", "possibly_running", time.time()
    store.finalize_job(record)
    assert await orch.refusal_to_reopen(D) == JOB_UNSETTLED.format(job="claude-3", id=D)
    assert JOB_RUNNING.format(id="x") == "A bridge job is running in Claude Code session x, so abc did not reopen it."


async def test_reopening_is_refused_when_the_bridges_jobs_cannot_be_read(tmp_path: Path,
                                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_bridge.chat import agy as agy_module

    state, _store = _bridge(tmp_path)
    monkeypatch.setattr(agy_module, "_read_jobs", lambda state_dir, backend="neon": None)
    orch = _orchestrator(tmp_path, bridge_state_dir=state)
    assert await orch.refusal_to_reopen(A) == JOBS_UNKNOWN.format(id=A)


def test_abc_tells_claude_code_where_the_bridge_keeps_its_jobs(monkeypatch: pytest.MonkeyPatch,
                                                               tmp_path: Path) -> None:
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(tmp_path))
    assert cli._orchestrator_options("claude") == {"bridge_state_dir": tmp_path}


# --- -c: Claude Code's own --continue, unless the folder holds no session ------------------------------------------


def test_whether_the_folder_holds_a_session_is_known_only_from_a_clean_read(tmp_path: Path) -> None:
    config, cwd = tmp_path / "claude", str(tmp_path / "work")
    assert cs.any_saved_session(config, cwd) is None  # no projects folder: perhaps not Claude Code's
    (config / "projects").mkdir(parents=True)
    assert cs.any_saved_session(config, cwd) is False
    _file(config, cwd, A, [_user("<command-name>/clear</command-name>", cwd)], at=1.0)
    _session(config, str(tmp_path / "work-other"), B, "another folder's", at=2.0)
    assert cs.any_saved_session(config, cwd) is False  # only a command here
    _file(config, cwd, C, [{"type": "last-prompt", "lastPrompt": "a question"}], at=3.0)
    assert cs.any_saved_session(config, cwd) is None  # a session whose folder cannot be told
    _session(config, cwd, D, "a real one", at=4.0)
    assert cs.any_saved_session(config, cwd) is True


def test_a_file_that_cannot_be_read_leaves_it_unknown(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config, cwd = tmp_path / "claude", str(tmp_path / "work")
    _session(config, cwd, A, "hello", at=1.0)
    real_open = open

    def refuse(path: Any, *args: Any, **kwargs: Any) -> Any:
        if str(path).endswith(".jsonl"):
            raise PermissionError("locked")
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr("builtins.open", refuse)
    assert cs.any_saved_session(config, cwd) is None
    assert cs.saved_sessions(config, cwd) == []  # the picker passes it over


def _claude_session(tmp_path: Path) -> Any:
    from test_chat_claude import Session

    return Session(tmp_path, "permission")


async def _opened(s: Any) -> list[Any]:
    from agent_bridge.chat.contract import Notice, SessionEnded, SessionReady

    await s.start(continue_last=True)
    got = await s.until(lambda e: isinstance(e, (SessionReady, SessionEnded)))
    return got + await s.until(lambda e: isinstance(e, Notice), timeout=0.5)


async def test_c_in_a_folder_with_no_saved_session_starts_a_new_one_and_says_so(tmp_path: Path) -> None:
    from agent_bridge.chat.claude import CONTINUE_NONE
    from agent_bridge.chat.contract import Notice, SessionReady

    (Path(os.environ["CLAUDE_CONFIG_DIR"]) / "projects").mkdir(parents=True)
    s = _claude_session(tmp_path)
    got = await _opened(s)
    await s.close()
    argv = s.records("start")[0]["argv"]
    assert "--continue" not in argv and "--session-id" in argv
    assert isinstance(got[0], SessionReady) and got[0].fresh_instead and got[0].session_id is not None
    assert got[1] == Notice(CONTINUE_NONE)
    assert CONTINUE_NONE == "There is no earlier Claude Code session in this folder, so this is a new session."


async def test_c_with_a_saved_session_in_the_folder_is_claude_codes_own_continue(tmp_path: Path) -> None:
    from agent_bridge.chat.contract import Notice, SessionReady

    _session(Path(os.environ["CLAUDE_CONFIG_DIR"]), str(tmp_path), A, "an earlier question", at=1.0)
    s = _claude_session(tmp_path)
    got = await _opened(s)
    await s.close()
    assert s.records("start")[0]["argv"][-1] == "--continue"
    assert isinstance(got[0], SessionReady) and not got[0].fresh_instead and not any(isinstance(e, Notice) for e in got)


async def test_c_when_the_folder_cannot_be_read_is_claude_codes_own_continue(tmp_path: Path,
                                                                            monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(config: Path, cwd: str) -> bool | None:
        raise RuntimeError("cannot tell")

    (Path(os.environ["CLAUDE_CONFIG_DIR"]) / "projects").mkdir(parents=True)
    monkeypatch.setattr(cs, "any_saved_session", broken)
    s = _claude_session(tmp_path)
    got = await _opened(s)
    await s.close()
    assert s.records("start")[0]["argv"][-1] == "--continue" and not got[0].fresh_instead


def test_no_test_reads_the_real_claude_config_folder() -> None:
    assert Path(os.environ["CLAUDE_CONFIG_DIR"]) != Path.home() / ".claude"


async def test_c_when_it_is_not_known_whether_the_folder_holds_a_session_is_claude_codes_own_continue(
        tmp_path: Path) -> None:
    config = Path(os.environ["CLAUDE_CONFIG_DIR"])
    assert cs.any_saved_session(config, str(tmp_path)) is None  # no projects folder: not known
    s = _claude_session(tmp_path)
    got = await _opened(s)
    await s.close()
    assert s.records("start")[0]["argv"][-1] == "--continue" and not got[0].fresh_instead


# --- review fixes: a message typed while it starts, quitting during the check, cut and torn records -----------------


def test_a_first_message_too_long_for_the_head_is_read_whole_from_the_tail(tmp_path: Path) -> None:
    config, cwd = tmp_path / "claude", str(tmp_path / "work")
    long = "explain this log\n" + "x" * (cs.HEAD_BYTES + 6000)
    _file(config, cwd, A, [{"type": "mode", "mode": "default"}, _user(long, cwd), _assistant("ok", cwd)], at=1.0)
    assert [(s.session_id, s.preview) for s in cs.saved_sessions(config, cwd)] == [(A, "explain this log")]
    assert cs.any_saved_session(config, cwd) is True


def test_a_record_not_yet_written_whole_leaves_it_unknown(tmp_path: Path) -> None:
    config, cwd = tmp_path / "claude", str(tmp_path / "work")
    torn = json.dumps(_user("half a message", cwd)).encode()[:60]
    _file(config, cwd, A, [{"type": "mode", "mode": "default"}], at=1.0, raw=torn)
    assert cs.saved_sessions(config, cwd) == []
    assert cs.any_saved_session(config, cwd) is None


def test_a_long_file_with_no_message_read_leaves_it_unknown(tmp_path: Path) -> None:
    config, cwd = tmp_path / "claude", str(tmp_path / "work")
    filler = [{"type": "progress", "cwd": cwd, "data": "y" * 1000} for _ in range(cs.HEAD_BYTES // 900)]
    _file(config, cwd, A, [{"type": "mode", "mode": "default"}, *filler], at=1.0)
    assert cs.any_saved_session(config, cwd) is None


@pytest.mark.skipif(os.name != "nt", reason="folder names differ only in case on Windows")
def test_a_long_folder_path_in_another_case_is_the_same_folder(tmp_path: Path) -> None:
    config, cwd = tmp_path / "claude", str(tmp_path / ("deep" * 60))
    cut = cs.slug(cwd)[:cs.SLUG_MAX]
    _file(config, cwd, A, [_user("deep work", cwd)], at=1.0, folder=cut.upper() + "-1a2b3c")
    assert [s.session_id for s in cs.saved_sessions(config, cwd)] == [A]


def test_a_session_where_only_a_skill_ran_and_the_agent_answered_is_one_c_continues(tmp_path: Path) -> None:
    config, cwd = tmp_path / "claude", str(tmp_path / "work")
    skill = _user("<command-message>review is running</command-message>\n<command-name>/review</command-name>", cwd)
    _file(config, cwd, A, [{"type": "mode", "mode": "default"}, skill,
                           _user("the skill's prompt", cwd, isMeta=True), _assistant("reviewed", cwd)], at=1.0)
    assert cs.saved_sessions(config, cwd) == []  # nothing to name it by in the picker
    assert cs.any_saved_session(config, cwd) is True


def test_a_folder_known_only_from_the_tail_leaves_it_unknown(tmp_path: Path) -> None:
    config, cwd = tmp_path / "claude", str(tmp_path / "work")
    first = {"type": "user", "message": {"role": "user", "content": "begun here"}}  # no folder in the head
    filler = [{"type": "progress", "data": "y" * 1000} for _ in range(cs.HEAD_BYTES // 900)]
    _file(config, cwd, A, [first, *filler, _assistant("ok", str(tmp_path / "work" / "sub"))], at=1.0)
    assert cs.any_saved_session(config, cwd) is None  # the tail's folder is where it is now, after a cd


def test_the_slug_counts_a_character_past_u_ffff_twice_as_claude_code_does() -> None:
    assert cs.slug("C:\\a\U0001F600b_c\u00e9") == "C--a--b-c-"

"""abc's tracing record (`trace.py`), the count lines' side: whose window a count line is, what a model's id may be,
what a later command read, and which model calls a big result is credited to.

The hook runs as Codex runs it (`big_results.hook_command`), with abc's launch id in its environment as abc gives it
(`launch.RUN_ENV`); the tool server runs as its own process with a launch's pointer file (`launch.LaunchFiles`), as a
CLI starts it. Each test has its own state folder; no real CLI starts.
"""

from __future__ import annotations

import asyncio
import json
import queue
import threading
import math
import os
import shlex
import sqlite3
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

import pytest
from headless import ready
from toolsvc_client import tools_server

from agent_bridge.chat import big_results, trace
from agent_bridge.toolsvc import launch

WAIT = 15.0
FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    state = tmp_path / "state"
    state.mkdir()
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(state))
    trace.apply_migrations(state)
    return state


def _run_hook(state: Path, given: dict[str, Any], run: str | None = None) -> subprocess.CompletedProcess[bytes]:
    """The hook as Codex runs it; `run` the launch id abc puts in the Codex process's environment."""
    env = {key: value for key, value in os.environ.items()
           if key.upper() not in ("AGENT_BRIDGE_STATE_DIR", launch.RUN_ENV, launch.LAUNCH_ENV)}
    env["AGENT_BRIDGE_STATE_DIR"] = str(state)
    if run is not None:
        env[launch.RUN_ENV] = run
    return subprocess.run(shlex.split(big_results.hook_command(sys.executable)), input=json.dumps(given).encode(),
                          capture_output=True, env=env, timeout=WAIT, check=False)


def _given(command: str, output: str, use_id: str, session: str) -> dict[str, Any]:
    return {"session_id": session, "turn_id": "t1", "cwd": "C:\\work", "hook_event_name": "PostToolUse",
            "tool_name": "Bash", "tool_input": {"command": command}, "tool_response": output, "tool_use_id": use_id}


def _big(word: str) -> str:
    return "".join(f"{word} row {n} of the output, some words to fill it\n" for n in range(400))


def _lines(state: Path, name: str = big_results.COUNTS) -> list[dict[str, Any]]:
    path = state / big_results.RESULTS / name
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


def _flat(lines: list[str]) -> str:
    return " ".join(" ".join(lines).split())


class _Window:
    """A route's orchestrator as the record sees it: the window's launch id, and the trace it is given."""

    def __init__(self, launch_id: str) -> None:
        self.launch_id = launch_id
        self.trace: Any = None


# --- (i) a model's id ---------------------------------------------------------------------------------------------


def _fixture_models() -> set[str]:
    """Every model id the recorded routes report in the fixtures (Claude Code's `<synthetic>` placeholder and an empty
    one are not ids)."""
    found: set[str] = set()

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                if key.lower() in ("model", "modelid", "model_id") and isinstance(item, str):
                    found.add(item)
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    for path in FIXTURES.rglob("*.jsonl"):
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                walk(json.loads(line))
            except ValueError:
                continue
    return found - {"", "<synthetic>"}


@pytest.mark.parametrize(("route", "model", "stored"), [
    ("nvidia", "private/plan.rst", None), ("codex", "notes.rst", None), ("agy", "plan.txt", None),
    ("nvidia", "nvidia/notes.md", None), ("codex", "release-1.2.zip", None), ("nvidia", "a:b", None),
    ("codex", "gpt-6.3-astra\n", None),
    ("openrouter", "z-ai/glm-5.3:free", "z-ai/glm-5.3:free"),  # only OpenRouter's `:free` is an id's suffix
    ("openrouter", "z-ai/glm-5.3:paid", None)])
def test_a_model_id_a_route_reports_is_kept_and_a_files_name_never_reaches_the_record(
        state: Path, route: str, model: str, stored: str | None) -> None:
    models = sorted(_fixture_models())
    assert len(models) > 20 and "gpt-6.2-sol" in models and "nvidia/nemotron-3-ultra-550b-a55b" in models
    assert trace.write(state, [trace.Row("usage", "turn", {"calls": 1}, model=m) for m in models])
    window = _Window(str(uuid.uuid4()))
    session = trace.SessionTrace(state, route=route)
    session.attach(window)
    sid = str(uuid.uuid4())
    session.event(ready(session_id=sid, orchestrator=route, model=model))
    assert session.writer.flush(2.0)
    rows = trace.read_rows(state) or []
    assert sorted(r.model for r in rows if r.kind == "usage") == models  # every id the routes report is kept
    assert [r.model for r in rows if r.kind == "session"] == [stored]  # a file's name is not stored: no model
    if stored is None:
        assert model not in {r.model for r in rows}


# --- (ii) this window's counts only -------------------------------------------------------------------------------


async def test_usage_takes_the_count_lines_of_its_own_window_only(state: Path, tmp_path: Path) -> None:
    """Two windows on the same Codex session at the same time, each with its hook and its tool server: each window's
    /usage counts its own shortened result and its own tool call, never the other's, nor a line of no window."""
    sid = str(uuid.uuid4())
    mine, theirs = str(uuid.uuid4()), str(uuid.uuid4())
    views = {}
    for run in (mine, theirs):  # both windows open on the session before either's results come
        views[run] = trace.SessionTrace(state, route="codex")
        views[run].attach(_Window(run))
        views[run].event(ready(session_id=sid, orchestrator="codex", model="gpt-6.3-astra"))
    for n, run in enumerate((mine, theirs, None)):
        said = _run_hook(state, _given("pytest -q", _big(f"w{n}"), f"exec-{n}", sid), run)
        assert json.loads(said.stdout)["decision"] == "block"
    root = tmp_path / "project"
    root.mkdir()
    (root / "module.py").write_text("".join(f"def f{n}():\n    return {n}\n" for n in range(300)), encoding="utf-8")
    for run in (mine, theirs):
        files = launch.LaunchFiles(state, run)
        files.point(sid)
        extra = {launch.SESSION_FILE_ENV: str(files.session_file)}
        async with tools_server(root, state, session=None, extra=extra) as client:
            await client.call_tool("inspect", {"requests": [{"path": "module.py", "start": 1, "end": 5}]})
    lines = _lines(state) + _lines(state, "tools.jsonl")
    assert sorted(line.get("launch", 0) for line in lines) == sorted(
        [launch.launch_key(mine)] * 2 + [launch.launch_key(theirs)] * 2 + [0])
    for run in (mine, theirs):
        view = _flat(trace.usage_lines(state, sid, views[run].pending_rows(), fold_first=True, also=(sid,)))
        assert "Big results: 1 shortened" in view and "Tools: inspect called once" in view
    assert len([r for r in trace.read_rows(state) or [] if r.name == "big_result"]) == 3  # all three are recorded


# --- (iii) a model call later in the same second ------------------------------------------------------------------


def test_a_call_later_in_the_same_second_as_a_saved_result_is_credited_and_one_before_it_is_not(state: Path) -> None:
    sid = str(uuid.uuid4())
    common: dict[str, Any] = {"session_id": sid, "route": "codex", "model": "gpt-6.3-astra"}
    start = time.time() - 5
    trace.write(state, [trace.Row("session", "start", {"resumed": 0, "run": 5}, **common, ts=start)])
    said = _run_hook(state, _given("pytest -q", _big("same"), "exec-same", sid))
    assert json.loads(said.stdout)["decision"] == "block"
    trace.fold(state)
    [big] = [r for r in trace.read_rows(state) or [] if r.name == "big_result"]
    at = big.ts or 0.0
    second = math.floor(at)
    before, after = second + (at - second) / 2, at + (second + 1 - at) / 2  # both in the result's own second
    trace.write(state, [trace.Row("usage", "call", {"calls": 1, "run": 5}, **common, ts=before),
                        trace.Row("usage", "call", {"calls": 1, "run": 5}, **common, ts=after),
                        trace.Row("session", "end", {"wall_s": 9, "turns": 1, "run": 5}, **common, ts=second + 4)])
    kept_out = (big.counts["whole"] - big.counts["sent"]) / trace.CHARS_PER_TOKEN
    text = _flat(trace.doctor_lines(state))
    assert f"about {trace._n(kept_out)} over the calls after them" in text  # the one call after it, not the one before


def test_a_call_the_clock_reads_in_the_same_microsecond_as_a_saved_result_is_not_credited(state: Path) -> None:
    """The clock can read the same tick for a call that started before the result and for the result's time, which
    the line keeps to the microsecond: such a call is not counted as after it."""
    sid = str(uuid.uuid4())
    common: dict[str, Any] = {"session_id": sid, "route": "claude", "model": "claude-haiku-5-5"}
    trace.write(state, [trace.Row("session", "start", {"resumed": 0, "run": 6}, **common, ts=time.time() - 5)])
    said = _run_hook(state, _given("pytest -q", _big("tie"), "exec-tie", sid))
    assert json.loads(said.stdout)["decision"] == "block"
    trace.fold(state)
    [big] = [r for r in trace.read_rows(state) or [] if r.name == "big_result"]
    at = big.ts or 0.0
    trace.write(state, [trace.Row("usage", "call", {"calls": 1, "run": 6}, **common, ts=at + 4e-7),
                        trace.Row("session", "end", {"wall_s": 9, "turns": 1, "run": 6}, **common, ts=at + 4)])
    assert "about 0 over the calls after them" in _flat(trace.doctor_lines(state))


def test_a_call_at_the_same_clock_reading_as_the_request_is_never_counted_after_it(state: Path) -> None:
    """Claude Code's call starts, then the hook request for its result arrives at the same clock reading (the clock
    ticks about once a millisecond here). Whatever that reading is, the shortening abc keeps for it is not credited to
    that call: the line's time and the call's time are cut to the microsecond alike. Many readings, as a clock gives."""
    rows, base = [], time.time() - 60
    for n in range(64):
        sid = str(uuid.uuid4())
        common: dict[str, Any] = {"session_id": sid, "route": "claude", "model": "claude-haiku-5-5"}
        reading = base + n * 0.0010172 + (n % 7) * 1.3e-7
        given = {**_given("pytest -q", _big("tick"), f"toolu_{n}", sid), "tool_name": "Bash"}
        given["tool_response"] = {"stdout": _big("tick"), "stderr": "", "interrupted": False}
        _answer, counts = big_results.claude_answer(given, state, sid, recall=False, at=reading)
        assert counts["shortened"] is True
        big_results.count_line(state, counts)
        rows += [trace.Row("session", "start", {"resumed": 0, "run": n}, **common, ts=reading - 1),
                 trace.Row("usage", "call", {"calls": 1, "run": n}, **common, ts=reading),
                 trace.Row("session", "end", {"wall_s": 2, "turns": 1, "run": n}, **common, ts=reading + 1)]
    trace.write(state, rows)
    trace.fold(state)
    assert "about 0 over the calls after them" in _flat(trace.doctor_lines(state))


# --- (iv) a saved result read again -------------------------------------------------------------------------------


def _saved(state: Path, sid: str) -> Path:
    said = _run_hook(state, _given("pytest -q", _big("kept"), "toolu_01big", sid))
    assert json.loads(said.stdout)["decision"] == "block"
    [path] = sorted((state / big_results.RESULTS).rglob("toolu_01big.txt"))
    return path


def test_a_saved_result_given_as_a_commands_input_or_a_searchers_file_is_read_again(state: Path) -> None:
    sid = str(uuid.uuid4())
    path = _saved(state, sid)
    commands = [f"cat < {path}", f"sort < {path} | head -n 5", f"grep -A 3 row {path}", f"rg -e row -m 2 {path}",
                f'findstr /c:"row 5" {path}', f"Select-String -Pattern row -Path {path}", f"sls row {path}",
                f"bash -lc 'cat < {path}'"]
    for n, command in enumerate(commands):
        _run_hook(state, _given(command, "small\n", f"exec-read-{n}", sid))
    key = big_results.result_key("toolu_01big")
    assert [line.get("fetched") for line in _lines(state)[1:]] == [[key]] * len(commands)


def test_a_search_pattern_that_holds_a_saved_results_name_is_not_a_read_of_it(state: Path) -> None:
    sid = str(uuid.uuid4())
    path = _saved(state, sid)
    other = path.with_name("notes.txt")
    commands = [f"grep toolu_01big {other}", f"grep toolu_01big.txt {other}", f"rg -i toolu_01big {other}",
                f"findstr toolu_01big.txt {other}", f"Select-String -Path {other} -Pattern toolu_01big.txt",
                f"sls toolu_01big {other}", f"echo {path}", f"cat {path.with_name('toolu_01big-old.txt')}"]
    for n, command in enumerate(commands):
        _run_hook(state, _given(command, "small\n", f"exec-look-{n}", sid))
    assert [line.get("fetched") for line in _lines(state)[1:]] == [None] * len(commands)


# --- the writer's thread ------------------------------------------------------------------------------------------


def test_the_end_rows_given_while_the_writers_thread_is_leaving_are_written(state: Path) -> None:
    """The writer's thread finds no work in its idle time and is on its way out; just then a session's last rows and
    the close's flush are given (as `SessionTrace._end` and closing do). They are written, and the flush says so."""
    leaving, given = threading.Event(), threading.Event()

    class Jobs:
        """The writer's queue, with the moment the thread finds it empty held open until the test has given jobs."""

        def __init__(self) -> None:
            self.real: queue.SimpleQueue[Any] = queue.SimpleQueue()
            self.armed = True

        def put(self, job: Any) -> None:
            self.real.put(job)

        def empty(self) -> bool:
            return self.real.empty()

        def qsize(self) -> int:
            return self.real.qsize()

        def get(self, timeout: float) -> Any:
            try:
                return self.real.get(timeout=timeout)
            except queue.Empty:
                if self.armed:
                    self.armed = False
                    leaving.set()
                    given.wait(5)
                raise

    sid = str(uuid.uuid4())
    writer = trace.Writer(state, idle=0.05)
    jobs = Jobs()
    writer._jobs = jobs  # type: ignore[assignment]
    writer.rows([trace.Row("session", "start", {"resumed": 0, "run": 1}, session_id=sid, ts=time.time())])
    assert writer.flush(2)
    assert leaving.wait(5)
    flushed: list[bool] = []
    writer.rows([trace.Row("session", "end", {"wall_s": 1, "turns": 1, "run": 1}, session_id=sid, ts=time.time())])
    closing = threading.Thread(target=lambda: flushed.append(writer.flush(1.0)))
    closing.start()
    deadline = time.time() + 5
    while jobs.qsize() < 2 and time.time() < deadline:
        time.sleep(0.01)
    given.set()  # the thread goes on from finding nothing
    closing.join(5)
    assert flushed == [True]
    names = {(r.kind, r.name) for r in trace.read_rows(state) or [] if r.session_id == sid}
    assert ("session", "end") in names


def test_a_shortening_is_credited_with_the_calls_of_its_own_window_when_two_windows_share_a_session(
        state: Path) -> None:
    """Two windows on one session: the first (which kept the result, through the Codex hook it started) makes five
    calls after it; the second, opened later, makes none. The saving is the first window's five calls."""
    sid = str(uuid.uuid4())
    one, two = str(uuid.uuid4()), str(uuid.uuid4())
    said = _run_hook(state, _given("pytest -q", _big("own"), "exec-own", sid), run=one)
    assert json.loads(said.stdout)["decision"] == "block"
    trace.fold(state)
    [big] = [r for r in trace.read_rows(state) or [] if r.name == "big_result"]
    at = big.ts or 0.0
    common: dict[str, Any] = {"session_id": sid, "route": "codex", "model": "gpt-6.3-astra"}
    first, second = {"run": 1, "launch": launch.launch_key(one)}, {"run": 2, "launch": launch.launch_key(two)}
    trace.write(state, [trace.Row("session", "start", {"resumed": 1, **first}, **common, ts=at - 2),
                        trace.Row("session", "start", {"resumed": 1, **second}, **common, ts=at - 1),
                        *[trace.Row("usage", "call", {"calls": 1, **first}, **common, ts=at + 0.5 + n / 10)
                          for n in range(5)],
                        trace.Row("session", "end", {"wall_s": 12, "turns": 1, **first}, **common, ts=at + 10),
                        trace.Row("session", "end", {"wall_s": 11, "turns": 0, **second}, **common, ts=at + 10)])
    kept_out = (big.counts["whole"] - big.counts["sent"]) / trace.CHARS_PER_TOKEN
    assert f"about {trace._n(kept_out * 5)} over the calls after them" in _flat(trace.doctor_lines(state))


# --- the database: made by `abc migrate --apply` before the bridge, and the bridge's own --------------------------


def test_a_record_made_before_the_bridge_turned_wal_on_is_never_read_while_another_abc_writes(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A fresh state folder: `abc migrate --apply` makes the database, in SQLite's rollback-journal mode. Another abc
    is part way through a write (its new rows already in the file, not committed). `/usage` and `abc doctor` read
    the record meanwhile: they never see the rows that are not committed."""
    state = tmp_path / "fresh"
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(state))
    assert trace.migrate_main(["--apply"], out=lambda line: None) == 0
    path = trace.db_path(state)
    assert path.read_bytes()[18] == 1  # rollback-journal mode, as `--apply` left it
    kept, half = str(uuid.uuid4()), str(uuid.uuid4())
    trace.write(state, [trace.Row("session", "start", {"resumed": 0, "run": 1}, session_id=kept, ts=time.time())])
    other = sqlite3.connect(str(path), isolation_level=None)
    other.execute("CREATE TABLE filler (x BLOB)")
    other.execute("PRAGMA cache_size=10")  # its changes go to the file before the commit
    other.execute("BEGIN IMMEDIATE")
    other.execute(f"INSERT INTO {trace.TABLE} (ts, session_id, kind, name, counts_json) "
                  "VALUES (?, ?, 'session', 'start', '{\"resumed\": 0, \"run\": 2}')", (time.time(), half))
    other.executemany("INSERT INTO filler VALUES (randomblob(4000))", [()] * 400)
    try:
        during = trace.read_rows(state)
    finally:
        other.execute("ROLLBACK")
        other.close()
    assert during is None or half not in {r.session_id for r in during}
    after = trace.read_rows(state) or []
    assert kept in {r.session_id for r in after} and half not in {r.session_id for r in after}


def test_migrate_apply_twice_beside_the_bridge_holding_its_database_open(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The bridge has its database open (WAL mode, a connection held). `abc migrate --apply` adds the table, a
    second `--apply` has nothing to do, the bridge's tables are as they were, and a session's rows are written and
    read meanwhile."""
    from agent_bridge.storage import BridgeStore

    state = tmp_path / "bridge"
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(state))
    store = BridgeStore(state)
    held = store._connect()  # the bridge's own connection, open throughout
    held.execute("BEGIN")
    before = {row[0] for row in held.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    held.execute("COMMIT")
    said: list[str] = []
    assert trace.migrate_main(["--apply"], out=said.append) == 0
    assert trace.migrate_main(["--apply"], out=said.append) == 0
    assert any("Applied" in line for line in said) and "Nothing to do" in said[-1]
    sid = str(uuid.uuid4())
    trace.write(state, [trace.Row("session", "start", {"resumed": 0, "run": 1}, session_id=sid, ts=time.time())])
    assert sid in {r.session_id for r in trace.read_rows(state) or []}
    after = {row[0] for row in held.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert after == before | {trace.TABLE} and held.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    held.close()


# --- /usage in the middle of a session ----------------------------------------------------------------------------


def test_usage_in_the_middle_of_a_session_shows_its_sub_agents_and_the_newest_limits(state: Path) -> None:
    """A Claude Code session: a sub-agent ran (told by abc's hook not to consult the adviser, and it did once), and
    the session reported its limits. `/usage` before the session ends shows both, as the end would write them."""
    from agent_bridge.chat.contract import RateLimit, UsageUpdated

    sid = str(uuid.uuid4())
    session = trace.SessionTrace(state, route="claude")
    session.event(ready(session_id=sid, orchestrator="claude"))
    session.claude_line({"type": "system", "subtype": "task_started", "task_type": "local_agent", "task_id": "agent1",
                         "tool_use_id": "toolu_task", "session_id": sid})
    session.subagent_instructed("agent1")
    session.claude_line({"type": "assistant", "parent_tool_use_id": "toolu_task", "session_id": sid, "message": {
        "id": "msg_sub", "model": "claude-haiku-5-5", "usage": {"input_tokens": 3, "output_tokens": 1},
        "content": [{"type": "server_tool_use", "id": "adv1", "name": "advisor", "input": {}}]}})
    session.event(UsageUpdated(limits=(RateLimit("weekly", 41.0),)))
    text = " ".join(" ".join(trace.usage_lines(state, sid, session.pending_rows())).split())
    assert "Sub-agents: 1 told not to consult the adviser, 1 of them consulted it anyway (1 calls)." in text
    assert "week 41% at the last reading" in text


async def test_a_slow_first_limits_reading_does_not_replace_a_newer_one(state: Path) -> None:
    """The quiet reading at a session's start is slow; meanwhile the session reports newer limits. The session's
    end keeps the newer reading."""
    from agent_bridge.chat.contract import RateLimit, SessionEnded, UsageUpdated

    release = asyncio.Event()

    class Route:
        async def read_limits_quietly(self, seconds: float) -> tuple[RateLimit, ...]:
            await release.wait()
            return (RateLimit("weekly", 20.0),)

    sid = str(uuid.uuid4())
    session = trace.SessionTrace(state, route="claude")
    session.attach(Route())
    session.event(ready(session_id=sid, orchestrator="claude"))
    session.event(UsageUpdated(limits=(RateLimit("weekly", 40.0),)))
    release.set()
    reading = session._start_read
    assert reading is not None
    await reading
    session.event(SessionEnded())
    assert session.writer.flush(2)
    rows = trace.read_rows(state, session_ids=[sid]) or []
    assert [r.counts.get("week_percent") for r in rows if (r.kind, r.name) == ("limits", "end")] == [40.0]


# --- what is refused ----------------------------------------------------------------------------------------------


def test_applying_the_migration_beside_a_table_of_that_name_abc_did_not_make_is_refused(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state = tmp_path / "other"
    state.mkdir()
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(state))
    conn = sqlite3.connect(str(trace.db_path(state)))
    conn.execute(f"CREATE TABLE {trace.TABLE} (x TEXT)")
    conn.commit()
    conn.close()
    with pytest.raises(trace.Refused):
        trace.apply_migrations(state)
    conn = sqlite3.connect(str(trace.db_path(state)))
    assert [row[1] for row in conn.execute(f"PRAGMA table_info({trace.TABLE})")] == ["x"]  # nothing changed
    conn.close()


def test_a_session_id_with_a_line_end_after_it_is_no_session_id(state: Path) -> None:
    """The hook is given a session id with a line end after it: its count line names no session, and a row that
    names one so is refused."""
    sid = str(uuid.uuid4())
    said = _run_hook(state, _given("pytest -q", _big("nl"), "exec-nl", sid + "\n"))
    assert json.loads(said.stdout)["decision"] == "block"
    [line] = _lines(state)
    assert line["session"] is None
    with pytest.raises(trace.Refused):
        trace.check(trace.Row("session", "start", {"resumed": 0, "run": 1}, session_id=sid + "\n", ts=time.time()))

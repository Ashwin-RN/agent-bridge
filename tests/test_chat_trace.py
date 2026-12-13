"""abc's own tracing record (`trace.py`): counts only, never content, in the bridge's database on this PC.

The session tests run `abc -p` (`cli.main`) with Claude Code's route started on a small stand-in written here, which
answers `initialize` and every `get_usage` whenever it comes, and plays the `stream` fixture's turn with a few lines
more (an adviser call, a sub-agent that starts with abc's `SubagentStart` hook and consults the adviser, a command)
when abc's message arrives. They check what abc wrote in the database, read back as the file holds it. The hook tests
run the hook as Codex runs it (`big_results.hook_command`). The views are read from the window (`/usage`, on a
scripted route) and from `abc doctor`. Each test has its own state folder; no real CLI starts.
"""

from __future__ import annotations

import asyncio
import json
import shlex
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from test_chat_app import SIZE, ready, rows, started, wait_until
from test_chat_doctor import _doctor

from agent_bridge.chat import big_results, cli, trace
from agent_bridge.chat.app import ChatApp
from agent_bridge.chat.claude import ClaudeOrchestrator
from agent_bridge.chat import contract as trace_contract
from agent_bridge.chat.contract import SessionOptions, TurnEnded, TurnStarted
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.chat.transcript import UsageRow
from agent_bridge.storage import BridgeStore

FIXTURES = Path(__file__).parent / "fixtures" / "chat"
SESSION = "00000000-0000-4000-8000-000000000001"  # the `stream` fixture's session
WAIT = 15.0

# The result's usage the stand-in reports for the turn, and the adviser's own tokens in its message's iterations.
RESULT_USAGE = {"input_tokens": 11, "cache_read_input_tokens": 2222, "cache_creation_input_tokens": 333,
                "cache_creation": {"ephemeral_1h_input_tokens": 300, "ephemeral_5m_input_tokens": 33},
                "output_tokens": 44, "output_tokens_details": {"thinking_tokens": 5}}
ADVISER_STEP = {"type": "advisor_message", "model": "claude-fable-5-2", "input_tokens": 5000,
                "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0, "output_tokens": 700}
LIMITS = [{"five_hour": 12.5, "week": 30.0}, {"five_hour": 13.0, "week": 30.5}]  # the first read, then every later

# Distinctive words that stand for content: none may reach the database.
PROMPT = "QUOKKA_PROMPT_51 please"
REPLY = "PANGOLIN_REPLY_93"
COMMAND = "echo AXOLOTL_COMMAND_28"
FOLDER = "OCELOT_FOLDER_77"
HOOK_COMMAND = "pytest NARWHAL_HOOKCMD_64"
HOOK_OUTPUT = "NARWHAL_OUTPUT_19"

STANDIN = r'''
import json, sys, time
init_path, turn_path, limits_path, log_path = sys.argv[1:5]
init = json.load(open(init_path, encoding="utf-8"))
turn = json.load(open(turn_path, encoding="utf-8"))
limits = json.load(open(limits_path, encoding="utf-8"))
log = open(log_path, "a", encoding="utf-8")
reads = 0

def emit(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()

for raw in sys.stdin:
    try:
        got = json.loads(raw)
    except ValueError:
        continue
    log.write(json.dumps(got) + "\n")
    log.flush()
    if got.get("type") == "control_request":
        sub = got["request"].get("subtype")
        body = {}
        if sub == "initialize":
            body = init
        elif sub == "get_usage":
            now = limits[min(reads, len(limits) - 1)]
            reads += 1
            if now.get("silent"):
                continue  # never answered
            time.sleep(now.get("delay", 0))
            body = {"rate_limits_available": True, "rate_limits": {"limits": [
                {"kind": "session", "percent": now["five_hour"]}, {"kind": "weekly_all", "percent": now["week"]}]}}
        emit({"type": "control_response", "response": {"subtype": "success", "request_id": got["request_id"],
                                                         "response": body}})
    elif got.get("type") == "user":
        for line in turn:
            emit(line)
'''


def _assistant(mid: str, content: list[dict[str, Any]], parent: str | None = None,
               usage: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"type": "assistant", "parent_tool_use_id": parent, "session_id": SESSION,
            "message": {"id": mid, "model": "claude-haiku-5-5", "role": "assistant", "type": "message",
                        "content": content, "usage": usage or {"input_tokens": 1, "output_tokens": 1}}}


def _fixture_turn(name: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """A recorded fixture's `initialize` answer, and every line Claude Code wrote after it, as recorded."""
    steps = [json.loads(line) for line in (FIXTURES / f"{name}.jsonl").read_text(encoding="utf-8").splitlines()]
    init = next(s["msg"]["response"]["response"] for s in steps if s["dir"] == "in"
                and s["msg"].get("type") == "control_response")
    at = next(i for i, s in enumerate(steps) if s["dir"] == "out" and s["msg"].get("type") == "user")
    return init, [s["msg"] for s in steps[at:] if s["dir"] == "in" and s["msg"].get("type") != "control_response"]


def _turn() -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """The `stream` fixture's `initialize` answer, and its first turn with the extra lines before its result."""
    steps = [json.loads(line) for line in (FIXTURES / "stream.jsonl").read_text(encoding="utf-8").splitlines()]
    init = steps[1]["msg"]["response"]["response"]
    end = next(i for i, s in enumerate(steps) if s["dir"] == "in" and s["msg"].get("type") == "result")
    played = [s["msg"] for s in steps[2:end] if s["dir"] == "in"]
    result = dict(steps[end]["msg"], usage=RESULT_USAGE, result=REPLY)
    extra = [
        _assistant("msg_trace_adviser", [{"type": "server_tool_use", "id": "srvtoolu_1", "name": "advisor",
                                          "input": {}}],
                   usage={"input_tokens": 2, "output_tokens": 3, "iterations": [ADVISER_STEP]}),
        _assistant("msg_trace_command", [{"type": "tool_use", "id": "toolu_cmd", "name": "Bash",
                                          "input": {"command": COMMAND}}]),
        _assistant("msg_trace_agent", [{"type": "tool_use", "id": "toolu_agent", "name": "Agent",
                                        "input": {"prompt": "look around", "subagent_type": "Explore"}}]),
        {"type": "control_request", "request_id": "cc_1", "request": {
            "subtype": "hook_callback", "callback_id": "abc_subagent_start", "tool_use_id": None,
            "input": {"session_id": SESSION, "hook_event_name": "SubagentStart", "agent_id": "a1",
                      "agent_type": "Explore"}}},
        {"type": "system", "subtype": "task_started", "task_id": "a1", "task_type": "local_agent",
         "tool_use_id": "toolu_agent", "description": "look around", "session_id": SESSION},
        _assistant("msg_trace_sub1", [{"type": "text", "text": REPLY}], parent="toolu_agent"),
        _assistant("msg_trace_sub2", [{"type": "server_tool_use", "id": "srvtoolu_2", "name": "advisor",
                                       "input": {}}], parent="toolu_agent"),
        {"type": "system", "subtype": "task_notification", "task_id": "a1", "tool_use_id": "toolu_agent",
         "status": "completed", "summary": REPLY, "usage": {"total_tokens": 4321, "tool_uses": 1, "duration_ms": 9},
         "session_id": SESSION},
        _assistant("msg_trace_text", [{"type": "text", "text": REPLY}]),
    ]
    return init, [*played, *extra, result]


class Claude:
    """Claude Code's route on the stand-in, as `load_orchestrator` hands it to `abc`."""

    def __init__(self, tmp_path: Path, played: tuple[dict[str, Any], list[dict[str, Any]]] | None = None,
                 limits: list[dict[str, Any]] | None = None) -> None:
        init, turn = played or _turn()
        files = {}
        for name, value in (("init", init), ("turn", turn), ("limits", LIMITS if limits is None else limits)):
            files[name] = tmp_path / f"{name}.json"
            files[name].write_text(json.dumps(value), encoding="utf-8")
        script = tmp_path / "standin.py"
        script.write_text(STANDIN, encoding="utf-8")
        self.log = tmp_path / "standin.log"
        self.command = [sys.executable, str(script), str(files["init"]), str(files["turn"]), str(files["limits"]),
                        str(self.log)]

    def orchestrator(self, session: str = SESSION) -> ClaudeOrchestrator:
        return ClaudeOrchestrator(command=self.command, new_session_id=lambda: session)

    def written(self) -> list[dict[str, Any]]:
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]

    def usage_reads(self) -> int:
        return sum(1 for m in self.written() if m.get("type") == "control_request"
                   and m["request"].get("subtype") == "get_usage")


@pytest.fixture
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    state = tmp_path / "state"
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(state))
    return state


@pytest.fixture
def claude_route(tmp_path: Path, state: Path, monkeypatch: pytest.MonkeyPatch) -> Claude:
    stand_in = Claude(tmp_path)
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (stand_in.orchestrator(), None))
    folder = tmp_path / FOLDER
    folder.mkdir()
    monkeypatch.chdir(folder)
    return stand_in


def _migrate(state: Path) -> None:
    assert cli.main(["migrate", "--apply"]) == 0
    assert trace.recording(state)


def _tables(state: Path) -> set[str]:
    with sqlite3.connect(state / "bridge.db") as conn:
        return {name for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def _rows(state: Path) -> list[dict[str, Any]]:
    with sqlite3.connect(state / "bridge.db") as conn:
        conn.row_factory = sqlite3.Row
        got = conn.execute(f"SELECT * FROM {trace.TABLE} ORDER BY id").fetchall()
    return [{**dict(row), "counts": json.loads(row["counts_json"])} for row in got]


def _named(rows: list[dict[str, Any]], kind: str, name: str) -> list[dict[str, Any]]:
    return [row for row in rows if (row["kind"], row["name"]) == (kind, name)]


def _bare(counts: dict[str, Any]) -> dict[str, Any]:
    """A row's counts without its run's number and its window's (`launch`)."""
    return {key: value for key, value in counts.items() if key not in ("run", "launch")}


def _run_hook(state: Path, given: dict[str, Any]) -> subprocess.CompletedProcess[bytes]:
    env = {key: value for key, value in __import__("os").environ.items() if key.upper() != "AGENT_BRIDGE_STATE_DIR"}
    env["AGENT_BRIDGE_STATE_DIR"] = str(state)
    return subprocess.run(shlex.split(big_results.hook_command(sys.executable)), input=json.dumps(given).encode(),
                          capture_output=True, env=env, timeout=WAIT, check=False)


def _given(command: str, output: str, use_id: str, session: str = "00000000-0000-7000-8000-00000000000c") -> dict:
    return {"session_id": session, "turn_id": "t1", "cwd": "C:\\work", "hook_event_name": "PostToolUse",
            "tool_name": "Bash", "tool_input": {"command": command}, "tool_response": output, "tool_use_id": use_id}


def _big(word: str) -> str:
    return "".join(f"{word} row {n} of the output, some words to fill it\n" for n in range(400))


# --- the migration ------------------------------------------------------------------------------------------------


def test_a_database_before_the_migration_gains_no_table_and_a_session_runs_as_before(
        claude_route: Claude, state: Path, capsys: pytest.CaptureFixture[str]) -> None:
    BridgeStore(state)  # the bridge's own database, as it is today
    before = _tables(state)
    assert trace.TABLE not in before
    assert cli.main(["migrate"]) == 0  # lists the step and changes nothing
    assert "abc migrate --apply" in capsys.readouterr().out
    assert cli.main(["-p", PROMPT]) == 0
    assert REPLY in capsys.readouterr().out  # the run went on to its answer
    assert _tables(state) == before  # no table, nothing else changed
    assert claude_route.usage_reads() == 0  # nothing asked of the route for a record that is not kept
    code, lines = _doctor(state.parent, env={"AGENT_BRIDGE_STATE_DIR": str(state)}, json_out=False)
    assert lines[-1] == trace.NOT_RECORDING_DOCTOR


def test_migrate_lists_the_step_and_applies_it_only_with_apply(state: Path,
                                                                 capsys: pytest.CaptureFixture[str]) -> None:
    BridgeStore(state)
    assert cli.main(["migrate"]) == 0
    said = capsys.readouterr().out
    assert trace.MIGRATION_ID in said and "Nothing was changed" in said
    assert trace.TABLE not in _tables(state)
    assert cli.main(["migrate", "--apply"]) == 0
    assert trace.TABLE in _tables(state)
    assert cli.main(["migrate"]) == 0
    assert "Nothing to do" in capsys.readouterr().out


# --- a session's rows ---------------------------------------------------------------------------------------------


def test_after_the_migration_a_sessions_rows_are_written(claude_route: Claude, state: Path,
                                                         capsys: pytest.CaptureFixture[str]) -> None:
    _migrate(state)
    assert cli.main(["-p", PROMPT]) == 0
    assert "PANGOLIN_REPLY_93" in capsys.readouterr().out
    _settled(state)
    rows = _rows(state)
    assert {row["session_id"] for row in rows if row["kind"] != "fold"} == {SESSION}
    assert {row["route"] for row in rows if row["kind"] != "fold"} == {"claude"}
    assert [row["name"] for row in rows if row["kind"] == "session"] == ["start", "end"]
    [small] = _named(rows, "mechanism", "small_start")
    assert _bare(small["counts"]) == {"connectors": 1, "workflow": 1, "scheduling": 1, "findings": 1,
                                      "subagent_adviser": 1}
    [turn] = _named(rows, "usage", "turn")
    assert _bare(turn["counts"]) == {
        "new_input": 11, "cached_read": 2222, "cache_write": 333, "cache_write_1h": 300, "output": 44, "reasoning": 5,
        "adviser_calls": 2, "adviser_input": 5000, "adviser_output": 700,
        "subagent_calls": 2, "subagent_tokens": 4321,  # as Claude Code reports the sub-agent at its end
        "subagent_call_tokens": 4}  # its two messages' own usage, 1 in and 1 out each
    calls = _named(rows, "usage", "call")  # the fixture's message and four more of the main agent, each at its time
    assert [_bare(call["counts"]) for call in calls] == [{"calls": 1}] * 5
    assert all(call["ts"] <= turn["ts"] for call in calls)
    [sub] = _named(rows, "mechanism", "subagent_adviser")
    assert _bare(sub["counts"]) == {"instructed": 1, "hooked": 1, "adviser_calls": 1, "calls": 2,
                                    "subagent_tokens": 4321}  # its hook answered for it (agent a1)
    [end] = _named(rows, "session", "end")
    assert end["counts"]["turns"] == 1 and end["counts"]["instructed"] == 1 and end["counts"]["subagents"] == 1
    limits = [(r["name"], _bare(r["counts"])) for r in rows if r["kind"] == "limits"]
    assert limits[0] == ("start", {"five_hour_percent": 12.5, "week_percent": 30.0})  # read once, quietly
    assert [name for name, _ in limits] == ["start", "end"]  # the end's: the last reading the session's events gave
    assert claude_route.usage_reads() == 1
    assert len({r["counts"]["run"] for r in rows if r["kind"] != "fold"}) == 1
    assert {row["project"] for row in rows if row["kind"] != "fold"} == {trace.project_hash(Path.cwd())}


def test_a_session_leaves_no_content_in_the_database(claude_route: Claude, state: Path) -> None:
    _migrate(state)
    saved = _run_hook(state, _given(HOOK_COMMAND, _big(HOOK_OUTPUT), "exec-narwhal-1"))
    assert json.loads(saved.stdout)["decision"] == "block"  # the hook shortened it, and its count line is written
    assert cli.main(["-p", PROMPT]) == 0  # the session's start folds the hook's line in
    _settled(state)
    rows = _rows(state)
    assert _named(rows, "mechanism", "big_result")  # the hook's line is in the table
    data = b"".join(p.read_bytes() for p in state.iterdir() if p.name.startswith("bridge.db"))
    for word in (PROMPT, REPLY, COMMAND, FOLDER, HOOK_COMMAND, HOOK_OUTPUT, "Walnut", "walnut", "exec-narwhal",
                 str(state), "look around", "Explore"):
        assert word.encode() not in data, word
        assert word.encode("utf-16-le") not in data, word


# --- the writer ---------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("row", [
    trace.Row("usage", "turn", {"calls": "12 files changed"}),
    trace.Row("usage", "turn", {"calls": True}),
    trace.Row("usage", "turn", {"calls": float("nan")}),
    trace.Row("usage", "turn", {"a word of the prompt": 1}),
    trace.Row("usage", "a free name", {"calls": 1}),
    trace.Row("a free kind", "turn", {"calls": 1}),
    trace.Row("usage", "turn", {"calls": 1}, model="claude haiku, as the user said it"),
    trace.Row("usage", "turn", {"calls": 1}, session_id="C:\\Users\\someone\\project"),
    trace.Row("usage", "turn", {"calls": 1}, route="my-own-route"),
    trace.Row("usage", "turn", {"calls": 1}, effort="as hard as you can"),
])
def test_the_writer_refuses_what_is_not_a_known_name_or_a_number(state: Path, row: trace.Row) -> None:
    _migrate(state)
    good = trace.Row("usage", "turn", {"calls": 1}, session_id=SESSION, route="claude", model="claude-haiku-5-5")
    with pytest.raises(trace.Refused):
        trace.write(state, [good, row])
    assert _rows(state) == []  # nothing of the batch is written
    assert trace.write(state, [good])
    assert [r["counts"] for r in _rows(state)] == [{"calls": 1}]


def test_the_writer_is_a_silent_no_op_with_no_table_or_no_database(state: Path) -> None:
    good = trace.Row("usage", "turn", {"calls": 1})
    assert trace.write(state, [good]) is False
    assert not state.exists() or not (state / "bridge.db").exists()  # never made by the writer
    BridgeStore(state)
    assert trace.write(state, [good]) is False
    assert trace.TABLE not in _tables(state)


# --- the hook's count lines -----------------------------------------------------------------------------------


def test_the_hooks_count_lines_are_folded_in_once(state: Path) -> None:
    _migrate(state)
    first = _given(HOOK_COMMAND, _big("first"), "exec-one-1")
    second = _given("pytest -q", _big("second"), "exec-two-2")
    for given in (first, second):
        assert json.loads(_run_hook(state, given).stdout)["decision"] == "block"
    # a later command names the second saved result's file: the rest was read again
    saved = sorted((state / big_results.RESULTS).rglob("exec-two-2.txt"))
    assert len(saved) == 1
    assert _run_hook(state, _given(f"rg error {saved[0]}", "3 lines", "exec-read-3")).stdout == b""
    assert trace.fold(state) == 3
    assert trace.fold(state) == 0  # nothing new: nothing added
    assert _run_hook(state, _given("ls", "small", "exec-small-4")).stdout == b""
    assert trace.fold(state) == 0  # a small result makes no row, but the offset moves on
    rows = _rows(state)
    keys = [r["counts"]["result"] for r in _named(rows, "mechanism", "big_result")]
    assert keys == [big_results.result_key("exec-one-1"), big_results.result_key("exec-two-2")]
    assert [r["counts"] for r in _named(rows, "mechanism", "big_result_fetch")] == [{"result": keys[1]}]
    assert all(r["counts"]["whole"] > r["counts"]["sent"] for r in _named(rows, "mechanism", "big_result"))
    size = (state / big_results.RESULTS / big_results.COUNTS).stat().st_size
    assert [r["counts"]["offset"] for r in _named(rows, "fold", "counts_jsonl")][-1] == size  # in bytes, all of it


# --- the views ----------------------------------------------------------------------------------------------------


async def test_usage_shows_this_sessions_counts_and_what_each_mechanism_did(state: Path) -> None:
    _migrate(state)
    turn = [TurnStarted("t1"), TurnEnded("t1", usage={"input_tokens": 900, "output_tokens": 12})]
    orch = ScriptedOrchestrator(ready(orchestrator="agy"), [turn])
    app = ChatApp(orch, SessionOptions(cwd="/work"), tick=0.02)
    session = trace.SessionTrace(state, route="agy", options=SessionOptions(cwd="/work"))
    session.attach(orch)
    app.trace = session
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"hello", "enter")
        await wait_until(pilot, lambda: session.rows and session.rows[-1].kind == "usage")
        await pilot.press(*"/usage", "enter")
        await wait_until(pilot, lambda: any("Model calls" in r.text for r in rows(app, UsageRow)))
        [panel] = rows(app, UsageRow)
        text = " ".join(panel.text.split())
        assert "Tracing this session, counts only; savings are estimates" in text
        assert "Model calls: 1" in text and "900 new input" in text and "12 written" in text
        assert max(len(line) for line in panel.text.splitlines()) <= trace.WIDTH


async def test_usage_says_in_one_line_that_tracing_is_not_recording(state: Path) -> None:
    orch = ScriptedOrchestrator(ready(), [])
    app = ChatApp(orch, SessionOptions(cwd="/work"), tick=0.02)
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        await pilot.press(*"/usage", "enter")
        await wait_until(pilot, lambda: len(rows(app, UsageRow)) == 1)
        lines = rows(app, UsageRow)[0].text.splitlines()
        assert [line for line in lines if "Tracing" in line] == [f"  Tracing  {trace.NOT_RECORDING}"]


def test_doctor_says_what_each_mechanism_did_and_writes_nothing(state: Path) -> None:
    _migrate(state)
    common: dict[str, Any] = {"session_id": SESSION, "route": "claude", "model": "claude-haiku-5-5", "ts": 1000.0}
    run = {"run": 7}
    trace.write(state, [
        trace.Row("session", "start", {"resumed": 0, **run}, **common),
        trace.Row("mechanism", "small_start", {"connectors": 1, "workflow": 1, "scheduling": 0, "findings": 0,
                                               "subagent_adviser": 1, **run}, **common),
        trace.Row("usage", "turn", {"calls": 10, "new_input": 100, "cached_read": 5000, "adviser_calls": 1,
                                    "adviser_input": 900, "adviser_output": 100, **run}, **{**common, "ts": 1002.0}),
        trace.Row("mechanism", "subagent_adviser", {"instructed": 1, "hooked": 1, "adviser_calls": 0, "calls": 3,
                                                    **run}, **common),
        trace.Row("mechanism", "subagent_adviser", {"instructed": 0, "hooked": 0, "adviser_calls": 2, "calls": 3,
                                                    **run}, **common),
        trace.Row("mechanism", "big_result", {"whole": 40_000, "sent": 2_000, "result": 1}, **{**common,
                                                                                               "ts": 1000.5}),
        trace.Row("mechanism", "big_result_fetch", {"result": 1}, **common),
        trace.Row("session", "end", {"wall_s": 30, "turns": 1, **run}, **{**common, "ts": 1030.0}),
    ])
    before = sorted(p.name for p in state.iterdir())
    code, lines = _doctor(state.parent, env={"AGENT_BRIDGE_STATE_DIR": str(state)}, json_out=False)
    assert sorted(p.name for p in state.iterdir()) == before  # read only: no side file
    text = " ".join(" ".join(lines[lines.index(next(x for x in lines if x.startswith("Tracing:"))):]).split())
    assert "1 session recorded since" in text and "(claude 1)" in text
    # (a) connectors 15,500 and workflow 8,600 left out, 10 calls
    assert "connectors and workflow left out" in text and "about 24,100 tokens fewer in each call" in text
    assert "about 241,000 tokens not sent over 10 calls (an estimate" in text
    # (b) 38,000 characters kept out, 9,500 tokens, over the 10 calls after it in its run
    assert "1 shortened, from 40,000 to 2,000 characters; 1 of them read again later" in text
    assert "About 9,500 tokens kept out of the conversation, about 95,000 over the calls after them" in text
    # (c) one told, none used it; one not told, 2 calls: about 2 calls fewer for the one told
    assert "1 told not to consult the adviser, 0 of them consulted it anyway (0 calls)" in text
    assert "About 2 adviser calls fewer (an estimate" in text


# --- Codex's token counts -----------------------------------------------------------------------------------------


class _Kept:
    """A writer that keeps the rows it is given."""

    def __init__(self) -> None:
        self.kept: list[trace.Row] = []

    def rows(self, rows: list[trace.Row]) -> None:
        self.kept += rows

    def fold(self) -> None:
        pass

    def flush(self, timeout: float = 0) -> bool:
        return True


def _usage_update(thread: str, turn: str, total: dict[str, int], last: dict[str, int]) -> dict[str, Any]:
    return {"dir": "in", "msg": {"method": "thread/tokenUsage/updated", "params": {
        "threadId": thread, "turnId": turn, "tokenUsage": {"total": total, "last": last,
                                                         "modelContextWindow": 475000}}}}


async def test_codex_tokens_are_what_each_thread_total_grew_by(tmp_path: Path) -> None:
    from test_chat_codex import Session, _steps

    steps = _steps("stream")
    at = next(i for i, s in enumerate(steps) if s["dir"] == "in" and s["msg"].get("method") == "thread/tokenUsage/updated")
    first = steps[at]["msg"]["params"]
    thread = first["threadId"]
    total = first["tokenUsage"]["total"]
    grown = {"totalTokens": 1100, "inputTokens": 1000, "cachedInputTokens": 600, "cacheWriteInputTokens": 0,
             "outputTokens": 100, "reasoningOutputTokens": 40}
    second = {key: total[key] + grown[key] for key in total}
    child = {"totalTokens": 500, "inputTokens": 450, "cachedInputTokens": 0, "cacheWriteInputTokens": 0,
             "outputTokens": 50, "reasoningOutputTokens": 0}
    steps[at + 1:at + 1] = [_usage_update(thread, first["turnId"], second, grown),
                            _usage_update("00000000-0000-7000-8000-0000000000c1", "c1", child, child)]
    s = Session(tmp_path / "codex", steps)
    kept = _Kept()
    session = trace.SessionTrace(tmp_path, route="codex", writer=kept)  # type: ignore[arg-type]
    s.orch.trace = session
    session.event(await s.ready())
    for event in await s.turn("hello"):
        session.event(event)
    usage = [row for row in kept.kept if row.kind == "usage"]
    counts: dict[str, int] = {}
    for row in usage:
        for key, value in _bare(dict(row.counts)).items():
            counts[key] = counts.get(key, 0) + value
    assert counts == {  # a new thread counts from zero: the first report and the second, the child's apart
        "new_input": second["inputTokens"] - second["cachedInputTokens"], "cached_read": second["cachedInputTokens"],
        "output": second["outputTokens"], "reasoning": second["reasoningOutputTokens"], "calls": 2,
        "subagent_calls": 1, "subagent_tokens": 500}
    assert [row.name for row in usage if row.counts.get("calls")] == ["call", "call"]  # a row a call, at its time
    assert {row.session_id for row in usage} == {thread} and {row.route for row in usage} == {"codex"}
    await s.close()


def _usage(params_total: dict[str, int], params_last: dict[str, int], thread: str = SESSION,
           turn: str = "u1") -> dict[str, Any]:
    return {"threadId": thread, "turnId": turn, "tokenUsage": {"total": params_total, "last": params_last}}


def test_a_reopened_codex_thread_counts_only_what_this_session_added() -> None:
    kept = _Kept()
    session = trace.SessionTrace(Path("."), route="codex", writer=kept)  # type: ignore[arg-type]
    session.event(ready(session_id=SESSION, orchestrator="codex", history_follows=True))
    session.codex_turn({"threadId": SESSION, "turn": {"id": "u1"}})
    before = {"inputTokens": 90_000, "cachedInputTokens": 80_000, "outputTokens": 3_000, "reasoningOutputTokens": 0}
    last = {"inputTokens": 1_000, "cachedInputTokens": 800, "outputTokens": 50, "reasoningOutputTokens": 10}
    total = {key: before[key] + last[key] for key in before}
    session.codex_usage(_usage(total, last), main=True)
    session.event(TurnEnded(turn_id="t1", status="completed"))
    [call] = [row for row in kept.kept if (row.kind, row.name) == ("usage", "call")]
    assert _bare(dict(call.counts)) == {"new_input": 200, "cached_read": 800, "output": 50, "reasoning": 10,
                                        "calls": 1}


def test_a_session_id_known_only_once_the_session_ran_is_the_same_session() -> None:
    kept = _Kept()
    session = trace.SessionTrace(Path("."), route="agy", writer=kept)  # type: ignore[arg-type]
    session.event(ready(session_id=None))  # `--continue`: the id comes once the agent has answered
    session.event(TurnEnded(turn_id="t1", status="completed", usage={"input_tokens": 5, "output_tokens": 1}))
    assert kept.kept == []  # nothing is written before the session's id is known
    session.event(ready(session_id=SESSION))
    session.event(trace_contract.SessionEnded(reason="closed"))
    named = [(row.kind, row.name) for row in kept.kept]
    assert named.count(("session", "start")) == 1 and named.count(("session", "end")) == 1
    assert {row.session_id for row in kept.kept} == {SESSION}  # the rows that waited, written under it
    [end] = [row for row in kept.kept if (row.kind, row.name) == ("session", "end")]
    assert end.counts["turns"] == 1


def test_a_result_left_whole_because_the_command_reads_a_file_is_counted(state: Path) -> None:
    _migrate(state)
    assert _run_hook(state, _given("cat notes.txt", _big("kept"), "exec-cat-1")).stdout == b""
    assert trace.fold(state) == 1
    [kept] = _named(_rows(state), "mechanism", "big_result_kept")
    assert kept["counts"] == {"whole": len(_big("kept"))}


def test_the_tool_services_kept_output_is_not_numbered_or_counted_as_a_hook_result(state: Path) -> None:
    from agent_bridge.toolsvc.results import Store

    _migrate(state)
    session = "00000000-0000-7000-8000-00000000000c"
    kept = Store(state, session).save("output the tool service kept\n" * 50)  # saved first, in the same folder
    assert kept is not None
    assert json.loads(_run_hook(state, _given("pytest -q", _big("hook"), "exec-hook-1", session)).stdout)["decision"]
    assert _run_hook(state, _given(f"type {kept}.txt", "a few", "exec-look-2", session)).stdout == b""
    assert trace.fold(state) == 1
    rows = _rows(state)
    assert [r["counts"]["result"] for r in _named(rows, "mechanism", "big_result")] == [
        big_results.result_key("exec-hook-1")]
    assert _named(rows, "mechanism", "big_result_fetch") == []


# --- the review's findings, each reproduced first ----------------------------------------------------------------

TITLE = "MARMOT_TITLE_44"  # a session's name given to -r
MODEL = "ibex-model-38"  # a model name the pattern takes: only the route's own report may set it
TOOL = "ZEBRA_TOOL_12"
SUB_SESSION = "00000000-0000-4000-8000-000000000045"  # the `subagent` fixture's session


def _settled(state: Path) -> None:
    """Waits for the rows given to the writer thread."""
    assert trace.writer_for(state).flush(WAIT)


def _db_bytes(state: Path) -> bytes:
    return b"".join(p.read_bytes() for p in state.iterdir() if p.name.startswith("bridge.db"))


def _not_in(data: bytes, *words: str) -> None:
    for word in words:
        assert word.encode() not in data and word.encode("utf-16-le") not in data, word


def test_a_resume_name_and_a_typed_model_never_reach_the_database_and_make_one_session(
        claude_route: Claude, state: Path) -> None:
    BridgeStore(state)
    _migrate(state)
    assert cli.main(["-p", "-r", TITLE, "--model", MODEL, PROMPT]) == 0
    _settled(state)
    _not_in(_db_bytes(state), TITLE, MODEL)
    rows = _rows(state)
    assert [r["name"] for r in rows if r["kind"] == "session"] == ["start", "end"]  # one session, not two
    assert {r["session_id"] for r in rows if r["kind"] != "fold"} == {SESSION}  # the id Claude Code gave


@pytest.mark.parametrize("model", ["C:/private/plan.txt", "C:\\private\\plan.txt", "../plan.txt", "a/b/c",
                                   "x" * 65])
def test_the_writer_refuses_a_model_that_could_be_a_path(state: Path, model: str) -> None:
    _migrate(state)
    with pytest.raises(trace.Refused):
        trace.write(state, [trace.Row("usage", "turn", {"calls": 1}, model=model)])


def test_the_hooks_count_line_keeps_no_free_text_and_the_fold_checks_it_again(state: Path) -> None:
    _migrate(state)
    given = {**_given("pytest -q", "small", "exec-1"), "session_id": TITLE, "tool_name": TOOL}
    assert _run_hook(state, given).stdout == b""
    counts = state / big_results.RESULTS / big_results.COUNTS
    line = json.loads(counts.read_text(encoding="utf-8").splitlines()[-1])
    assert (line["session"], line["tool"]) == (None, "other")
    _not_in(counts.read_bytes(), TITLE, TOOL)
    with counts.open("a", encoding="utf-8") as fh:  # a line as an older hook wrote it
        fh.write(json.dumps({"time": "2026-12-12T10:00:00Z", "session": TITLE, "tool": "Bash", "whole": 9000,
                             "sent": 900, "shortened": True, "why_not": None}) + "\n")
    assert trace.fold(state) == 1
    assert [r["session_id"] for r in _named(_rows(state), "mechanism", "big_result")] == [None]
    _not_in(_db_bytes(state), TITLE)


def _backlog(state: Path, n: int, session: str = "00000000-0000-7000-8000-00000000000c") -> Path:
    counts = state / big_results.RESULTS / big_results.COUNTS
    counts.parent.mkdir(parents=True, exist_ok=True)
    line = {"time": "2026-12-12T10:00:00Z", "session": session, "tool": "Bash", "whole": 9000, "sent": 900,
            "shortened": True, "why_not": None}
    counts.write_text("".join(json.dumps(line) + "\n" for _ in range(n)), encoding="utf-8")
    return counts


def test_the_fold_reads_the_hooks_lines_with_no_lock_held(state: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _migrate(state)
    _backlog(state, 50)
    free: list[bool] = []
    reading = trace._read_lines

    def read_and_try(*args: Any, **kwargs: Any) -> Any:
        other = sqlite3.connect(state / "bridge.db", timeout=0, isolation_level=None)
        try:
            other.execute("BEGIN IMMEDIATE")
            other.execute("ROLLBACK")
            free.append(True)
        except sqlite3.OperationalError:
            free.append(False)
        finally:
            other.close()
        return reading(*args, **kwargs)

    monkeypatch.setattr(trace, "_read_lines", read_and_try)
    assert trace.fold(state) == 50
    assert free and all(free)  # another writer could take the lock while the lines were read


def test_a_first_fold_of_a_big_backlog_is_bounded_and_the_rest_comes_next_time(state: Path) -> None:
    _migrate(state)
    total = trace.FOLD_LINES + 30
    _backlog(state, total)
    assert trace.fold(state) == trace.FOLD_LINES
    assert trace.fold(state) == 30
    assert trace.fold(state) == 0


def test_a_fold_that_another_abc_overtook_adds_nothing(state: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _migrate(state)
    _backlog(state, 40)
    reading = trace._read_lines
    overtaken: list[int] = []

    def read_then_overtake(*args: Any, **kwargs: Any) -> Any:
        got = reading(*args, **kwargs)
        if not overtaken:
            monkeypatch.setattr(trace, "_read_lines", reading)
            overtaken.append(trace.fold(state))  # another abc folds everything meanwhile
        return got

    monkeypatch.setattr(trace, "_read_lines", read_then_overtake)
    trace.fold(state)
    assert overtaken == [40]
    assert len(_named(_rows(state), "mechanism", "big_result")) == 40


FOLDER_SCRIPT = r'''
import sys, time
from pathlib import Path
from agent_bridge.chat import trace
state, go = Path(sys.argv[1]), Path(sys.argv[2])
while not go.exists():
    time.sleep(0.001)
quiet = 0
while quiet < 3:
    quiet = quiet + 1 if trace.fold(state) == 0 else 0
'''


def test_two_abc_processes_folding_at_once_add_each_line_once(state: Path, tmp_path: Path) -> None:
    _migrate(state)
    n = trace.FOLD_LINES * 3 + 7
    _backlog(state, n)
    script, go = tmp_path / "folder.py", tmp_path / "go"
    script.write_text(FOLDER_SCRIPT, encoding="utf-8")
    runs = [subprocess.Popen([sys.executable, str(script), str(state), str(go)]) for _ in range(2)]
    go.write_text("", encoding="utf-8")
    assert [run.wait(60) for run in runs] == [0, 0]
    trace.fold(state)
    assert len(_named(_rows(state), "mechanism", "big_result")) == n


def test_closing_adds_no_wait_for_limits_that_never_come(tmp_path: Path, state: Path,
                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    import time as clock

    stand_in = Claude(tmp_path, limits=[{"silent": True}])
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (stand_in.orchestrator(), None))
    timed: list[float] = []
    for migrated in (False, True):
        if migrated:
            _migrate(state)
        began = clock.monotonic()
        assert cli.main(["-p", PROMPT]) == 0
        timed.append(clock.monotonic() - began)
    assert timed[1] - timed[0] < 1.0, timed  # the record adds well under a second, with no limits answered


def _switch_steps(tmp_path: Path) -> list[dict[str, Any]]:
    from test_chat_codex_resume import _read_piece
    from test_chat_codex_sessions import Picker, Switch

    sw, pk = Switch(), Picker()
    return (sw.start + sw.fresh + sw.unsubscribe + _read_piece(str(tmp_path)) + sw.resume_a + pk.turns
            + __import__("copy").deepcopy(sw.unsubscribe) + sw.turn_a)


async def test_a_codex_switch_charges_each_session_only_its_own_new_tokens(tmp_path: Path) -> None:
    from test_chat_codex import THREAD, Session
    from test_chat_codex_sessions import B, _is_ready

    steps = _switch_steps(tmp_path)
    reports = [st["msg"]["params"] for st in steps if st["dir"] == "in"
               and st["msg"].get("method") == "thread/tokenUsage/updated"]
    a_reports = [r for r in reports if r["threadId"] == THREAD]
    s = Session(tmp_path, steps)
    kept = _Kept()
    session = trace.SessionTrace(tmp_path, route="codex", writer=kept)  # type: ignore[arg-type]
    s.orch.trace = session  # its raw lines only: the recording has no read of the limits
    fed = 0

    def feed() -> None:
        nonlocal fed
        for event in s.events[fed:]:
            session.event(event)
        fed = len(s.events)

    feed_after = [s.ready(), s.turn("Reply with the single word alpha.")]
    for step in feed_after:
        await step
        feed()
    await s.orch.new_session()
    await s.until(_is_ready(B))
    feed()
    await s.orch.open_session(THREAD)
    await s.until(_is_ready(THREAD))
    await s.turn("Which single word did I ask you for earlier?")
    feed()
    session.event(trace_contract.SessionEnded())
    usage = [r for r in kept.kept if r.kind == "usage"]
    calls = {sid: sum(r.counts.get("calls", 0) for r in usage if r.session_id == sid) for sid in (THREAD, B)}
    assert calls[B] == 0  # B had no turn: nothing of A's history is B's
    last, before = a_reports[-1]["tokenUsage"]["total"], a_reports[-2]["tokenUsage"]["total"]
    runs = list(dict.fromkeys(r.counts.get("run") for r in usage if r.session_id == THREAD and r.counts.get("calls")))
    assert len(runs) == 2  # A's first run and its reopening are each a run of their own
    second = [r for r in usage if r.session_id == THREAD and r.counts.get("run") == runs[-1]
              and r.counts.get("calls")] if runs[0] is not None else []
    reopened = {k: sum(r.counts.get(k, 0) for r in second) for k in ("calls", "new_input", "cached_read")}
    assert reopened == {"calls": 1, "new_input": (last["inputTokens"] - before["inputTokens"])
                        - (last["cachedInputTokens"] - before["cachedInputTokens"]),
                        "cached_read": last["cachedInputTokens"] - before["cachedInputTokens"]}
    await s.close()


def _two_runs(state: Path) -> None:
    """Two runs of the same Claude session, two calls each, as the trace counts them."""
    for run in range(2):
        session = trace.SessionTrace(state, route="claude", options=SessionOptions(
            cwd="/work", left_out=frozenset({"connectors"})))
        session.event(ready(session_id=SESSION, orchestrator="claude"))
        for n in range(2):
            session.claude_line({"type": "assistant", "parent_tool_use_id": None, "message": {
                "id": f"msg_{run}_{n}", "model": "claude-haiku-5-5", "content": [], "usage": {}}})
        session.claude_line({"type": "result", "usage": {"input_tokens": 10, "output_tokens": 2}})
        session.event(TurnEnded("t1"))
        session._emit("limits", "start", {"week_percent": 20.0 + 10 * run})
        session._emit("limits", "end", {"week_percent": 21.0 + 10 * run})
        session.event(trace_contract.SessionEnded())
    _settled(state)


def test_each_run_of_a_session_is_counted_once_and_limits_are_readings(state: Path) -> None:
    _migrate(state)
    _two_runs(state)
    text = " ".join(" ".join(trace.doctor_lines(state)).split())
    assert "about 62,000 tokens not sent over 4 calls" in text  # 15,500 a call, 4 calls in all, not 8
    assert "used" not in text.split("Limits", 1)[-1]  # readings, never points used across a gap
    assert "31% at the last reading" in text


def test_a_sub_agents_tokens_are_the_total_claude_code_reports_and_none_is_told_with_no_hook_answered(
        tmp_path: Path, state: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stand_in = Claude(tmp_path, played=_fixture_turn("subagent"))
    monkeypatch.setattr(cli, "load_orchestrator", lambda name: (stand_in.orchestrator(SUB_SESSION), None))
    _migrate(state)
    assert cli.main(["-p", PROMPT]) == 0
    _settled(state)
    rows = _rows(state)
    assert sum(r["counts"].get("subagent_tokens", 0) for r in rows if r["kind"] == "usage") == 20821
    [sub] = _named(rows, "mechanism", "subagent_adviser")
    assert sub["counts"]["instructed"] == 0  # the hook was set, but no callback for it was answered
    text = " ".join(" ".join(trace.doctor_lines(state)).split())
    assert "estimate" not in text.split("Sub-agents:", 2)[-1].split("Limits")[0]  # nothing it cannot support


def test_agy_tokens_are_read_under_agys_own_names(tmp_path: Path) -> None:
    usage = next(json.loads(m.group(0)[9:]) for line in (FIXTURES / "agy" / "plan.jsonl").read_text(
        encoding="utf-8").splitlines() for m in [__import__("re").search(r'"usage": \{[^}]*\}', line)]
        if m and '"thoughtTokens": 0' not in m.group(0) and '"cachedReadTokens": 0' not in m.group(0))
    kept = _Kept()
    session = trace.SessionTrace(tmp_path, route="agy", writer=kept)  # type: ignore[arg-type]
    session.event(ready(session_id=SESSION, orchestrator="agy"))
    session.event(TurnEnded("t1", usage=usage))
    counts = {}
    for row in kept.kept:
        if row.kind == "usage":
            counts.update({k: v for k, v in row.counts.items() if k != "run"})
    assert counts == {"new_input": usage["inputTokens"], "cached_read": usage["cachedReadTokens"],
                      "output": usage["outputTokens"], "reasoning": usage["thoughtTokens"], "calls": 1}


class _SlowLimits:
    """A route whose quiet reads of the limits answer only when told: the first 40%, the next 50%."""

    def __init__(self) -> None:
        self.go = asyncio.Event()
        self.reads = 0

    async def read_limits_quietly(self, timeout: float) -> tuple[Any, ...]:
        self.reads += 1
        value = 40.0 if self.reads == 1 else 50.0
        await self.go.wait()
        from agent_bridge.chat.contract import RateLimit
        return (RateLimit("weekly", value, None),)


async def test_a_start_reading_that_comes_after_a_switch_is_dropped(tmp_path: Path) -> None:
    kept = _Kept()
    route = _SlowLimits()
    session = trace.SessionTrace(tmp_path, route="codex", writer=kept)  # type: ignore[arg-type]
    session.attach(route)
    session.event(ready(session_id=SESSION, orchestrator="codex"))
    await asyncio.sleep(0)
    session.event(ready(session_id=SUB_SESSION, orchestrator="codex"))  # a switch, before the reading came
    route.go.set()
    for _ in range(5):
        await asyncio.sleep(0)
    starts = [(r.session_id, r.counts["week_percent"]) for r in kept.kept if r.kind == "limits"]
    assert starts == [(SUB_SESSION, 50.0)]  # the second session's own reading; the first's came too late for it


async def _claude_running(stand_in: Claude, tmp_path: Path) -> tuple[ClaudeOrchestrator, list[Any], Any]:
    orch = stand_in.orchestrator()
    await orch.start(SessionOptions(cwd=str(tmp_path)))
    events: list[Any] = []

    async def pump() -> None:
        async for event in orch.events():
            events.append(event)

    task = asyncio.create_task(pump())
    deadline = asyncio.get_running_loop().time() + WAIT
    while not any(type(e).__name__ == "SessionReady" for e in events):
        assert asyncio.get_running_loop().time() < deadline
        await asyncio.sleep(0.02)
    return orch, events, task


async def test_a_quiet_reading_never_makes_a_usage_read_busy_and_one_read_is_in_flight(tmp_path: Path) -> None:
    stand_in = Claude(tmp_path, limits=[{"five_hour": 1.0, "week": 2.0, "delay": 1.0}])
    orch, events, task = await _claude_running(stand_in, tmp_path)
    quiet = asyncio.create_task(orch.read_limits_quietly(WAIT))
    await asyncio.sleep(0.3)  # its get_usage is written
    await orch.read_limits()  # the user's /usage: not Busy
    deadline = asyncio.get_running_loop().time() + WAIT
    while not any(getattr(e, "answers", None) == "read_limits" for e in events):
        assert asyncio.get_running_loop().time() < deadline
        await asyncio.sleep(0.02)
    assert await quiet is not None
    assert stand_in.usage_reads() == 1  # one read in flight, the two calls answered by it
    await orch.read_limits()  # the user's read first now
    assert await orch.read_limits_quietly(WAIT) is None  # a quiet read waits for no turn and asks nothing
    await asyncio.sleep(1.5)
    assert stand_in.usage_reads() == 2
    await orch.close()
    task.cancel()


def test_an_echoed_file_name_is_not_a_fetch_but_a_search_of_the_file_is(state: Path) -> None:
    _migrate(state)
    assert json.loads(_run_hook(state, _given("pytest -q", _big("two"), "exec-two-2")).stdout)["decision"]
    [saved] = sorted((state / big_results.RESULTS).rglob("exec-two-2.txt"))
    assert _run_hook(state, _given(f"echo {saved}", "x", "exec-echo-3")).stdout == b""
    trace.fold(state)
    assert _named(_rows(state), "mechanism", "big_result_fetch") == []
    assert _run_hook(state, _given(f"rg error {saved}", "x", "exec-rg-4")).stdout == b""
    trace.fold(state)
    [fetch] = _named(_rows(state), "mechanism", "big_result_fetch")
    [big] = _named(_rows(state), "mechanism", "big_result")
    assert fetch["counts"]["result"] == big["counts"]["result"]


def test_removing_a_saved_result_renumbers_no_other(state: Path) -> None:
    _migrate(state)
    for n in (1, 2):
        assert json.loads(_run_hook(state, _given("pytest -q", _big(f"r{n}"), f"exec-r-{n}")).stdout)["decision"]
    first = sorted((state / big_results.RESULTS).rglob("exec-r-1.txt"))[0]
    [second] = sorted((state / big_results.RESULTS).rglob("exec-r-2.txt"))
    first.unlink()
    assert _run_hook(state, _given(f"cat {second}", "x", "exec-cat-3")).stdout == b""
    trace.fold(state)
    rows = _rows(state)
    by_result = {r["counts"]["result"] for r in _named(rows, "mechanism", "big_result")}
    [fetch] = _named(rows, "mechanism", "big_result_fetch")
    second_key = _named(rows, "mechanism", "big_result")[1]["counts"]["result"]
    assert fetch["counts"]["result"] == second_key and len(by_result) == 2


def test_big_results_credit_only_the_calls_after_them_and_say_what_they_assume(state: Path) -> None:
    _migrate(state)
    now = [1000.0]
    session = trace.SessionTrace(state, route="codex", clock=lambda: now[0])
    thread = "00000000-0000-7000-8000-00000000000c"
    session.event(ready(session_id=thread, orchestrator="codex"))
    session.codex_turn({"threadId": thread, "turn": {"id": "u1"}})
    total = {"inputTokens": 0, "cachedInputTokens": 0, "outputTokens": 0, "reasoningOutputTokens": 0,
             "totalTokens": 0}
    for at in (1005.0, 1010.0, 1040.0, 1050.0):  # two calls before the result was shortened (at 1020), two after
        now[0] = at
        total = {**total, "inputTokens": total["inputTokens"] + 100, "totalTokens": total["totalTokens"] + 100}
        session.codex_usage({"threadId": thread, "turnId": "u1", "tokenUsage": {"total": total, "last": {}}},
                            main=True)
    now[0] = 1060.0
    session.event(TurnEnded("t1"))
    session.event(trace_contract.SessionEnded())
    counts = state / big_results.RESULTS / big_results.COUNTS
    counts.parent.mkdir(parents=True, exist_ok=True)
    when = __import__("time").strftime("%Y-%m-%dT%H:%M:%SZ", __import__("time").gmtime(1020))
    counts.write_text(json.dumps({"time": when, "session": thread, "tool": "Bash", "whole": 40_000, "sent": 2_000,
                                  "shortened": True, "why_not": None, "result": 7}) + "\n", encoding="utf-8")
    _settled(state)
    text = " ".join(" ".join(trace.doctor_lines(state)).split())
    assert "about 19,000 over the calls after them" in text  # 9,500 tokens, the 2 calls after it of 4
    assert "compaction" in text


def test_a_trace_table_abc_did_not_make_is_reported_and_left_alone(state: Path,
                                                                      capsys: pytest.CaptureFixture[str]) -> None:
    state.mkdir(parents=True)
    with sqlite3.connect(state / "bridge.db") as conn:
        conn.execute(f"CREATE TABLE {trace.TABLE} (id INTEGER PRIMARY KEY, note TEXT)")
    assert cli.main(["migrate", "--apply"]) == 1
    said = capsys.readouterr().out
    assert "other columns" in said and "Applied" not in said and "tracing is on" not in said
    assert not trace.recording(state)
    assert trace.write(state, [trace.Row("usage", "turn", {"calls": 1})]) is False
    assert "other columns" in " ".join(trace.doctor_lines(state))


def test_the_recording_check_makes_no_side_file(state: Path) -> None:
    _migrate(state)
    db = state / "bridge.db"
    conn = sqlite3.connect(db)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("INSERT INTO trace_events (ts, kind, name, counts_json) VALUES (1, 'usage', 'turn', '{}')")
    conn.commit()
    wal = (state / "bridge.db-wal").read_bytes()
    conn.close()
    (state / "bridge.db-wal").write_bytes(wal)  # a WAL left with no shared-memory file beside it
    assert not (state / "bridge.db-shm").exists()
    trace.recording(state)
    trace.doctor_lines(state)
    assert not (state / "bridge.db-shm").exists()


def test_a_turn_that_ends_after_its_session_writes_no_row_after_the_end() -> None:
    kept = _Kept()
    session = trace.SessionTrace(Path("."), route="agy", writer=kept)  # type: ignore[arg-type]
    session.event(ready(session_id=SESSION, orchestrator="agy"))
    session.event(trace_contract.SessionEnded())
    session.event(TurnEnded("t1", usage={"inputTokens": 5}))
    assert (kept.kept[-1].kind, kept.kept[-1].name) == ("session", "end")


async def test_codex_a_usage_read_during_a_quiet_one_is_answered_by_the_one_read(tmp_path: Path) -> None:
    from test_chat_codex_limits import READ, _marked, _read, _start
    from test_chat_codex import Session as CodexSession

    s = CodexSession(tmp_path, _start() + _read())  # one read recorded: a second would not match the recording
    await s.ready()
    quiet = asyncio.create_task(s.orch.read_limits_quietly(WAIT))
    await asyncio.sleep(0)
    await s.orch.read_limits()  # the user's /usage: not Busy
    got = await s.until(_marked)
    assert got and _marked(got[-1])
    assert await quiet  # abc's own read has its answer too
    assert s.params(READ) == [{}]  # one read sent
    assert s.records("mismatch") == []
    await s.close()


def test_a_claude_model_change_as_typed_is_not_the_model_recorded() -> None:
    kept = _Kept()
    session = trace.SessionTrace(Path("."), route="claude", writer=kept)  # type: ignore[arg-type]
    session.event(ready(session_id=SESSION))
    session.claude_line({"type": "system", "subtype": "init", "session_id": SESSION, "model": "claude-haiku-5-5"})
    session.event(trace_contract.StateChanged(model=MODEL))  # `/model` as the user typed it
    session.event(TurnStarted(turn_id="t1"))
    session.event(TurnEnded(turn_id="t1", status="completed"))
    session.event(trace_contract.SessionEnded(reason="closed"))
    assert kept.kept and MODEL not in {row.model for row in kept.kept}

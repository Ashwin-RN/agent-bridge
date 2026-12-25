"""The stream log reader and the per-CLI parsers, tested against real captured CLI lines.

The fixtures in `tests/fixtures/streams/` are trimmed, sanitised captures of real `codex exec --json`,
`claude -p --output-format stream-json` and `agy --output-format stream-json` runs: read a file, run
a command that prints 42, run one that exits 3, create a file, edit a file, reply. The one file named
`.synthetic.` is written by hand from the Codex event schema, because no capture had a Codex
`file_change` or `reasoning` item.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent_bridge.stream_events import (
    StreamEvent,
    StreamGone,
    StreamLogReader,
    StreamParser,
    follow_records,
    parse_lines,
    read_records,
    unwrap_shell_command,
)

FIXTURES = Path(__file__).parent / "fixtures" / "streams"


def _events(cli: str, name: str) -> list[StreamEvent]:
    return parse_lines(cli, (FIXTURES / name).read_text(encoding="utf-8").splitlines())


def _kind(events: list[StreamEvent], kind: str) -> list[StreamEvent]:
    return [e for e in events if e.kind == kind]


# --- Codex --------------------------------------------------------------------------------------


def test_codex_command_results_carry_the_real_exit_code() -> None:
    results = _kind(_events("codex", "codex_handrun.jsonl"), "command_result")
    printed = [r for r in results if r.output and r.output.strip() == "42"]
    assert len(printed) == 1 and printed[0].exit_code == 0 and printed[0].status == "completed"
    exit3 = [r for r in results if r.text and "sys.exit(3)" in r.text]
    assert len(exit3) == 1 and exit3[0].exit_code == 3 and exit3[0].status == "failed"


def test_codex_powershell_wrapper_is_unwrapped_and_kept_in_input() -> None:
    events = _events("codex", "codex_handrun.jsonl")
    first = _kind(events, "command")[0]
    assert first.text == "Get-Content -LiteralPath notes.txt"
    assert isinstance(first.input, str) and "powershell.exe" in first.input and first.input.endswith("notes.txt'")
    quoted = [e for e in _kind(events, "command_result") if e.text and e.text.startswith("Set-Content -LiteralPath hello.py")]
    assert quoted[0].text == "Set-Content -LiteralPath hello.py -Value 'print(\"walnut\")' -Encoding ascii"


def test_unwrap_leaves_an_unwrapped_command_alone() -> None:
    assert unwrap_shell_command("git status") == "git status"
    assert unwrap_shell_command("/bin/zsh -lc 'ls -la'") == "ls -la"
    assert unwrap_shell_command("\"powershell.exe\" -Command 'unterminated") == "\"powershell.exe\" -Command 'unterminated"


def test_codex_message_usage_and_done() -> None:
    events = _events("codex", "codex_handrun.jsonl")
    assert events[0] == StreamEvent("session", text="00000000-0000-4000-8000-000000000001", raw_type="thread.started")
    messages = _kind(events, "message")
    assert messages[-1].text.startswith("The first command printed `42`")
    assert events[-2].kind == "usage" and events[-2].usage == {
        "input_tokens": 289136, "cached_input_tokens": 276096, "cache_write_input_tokens": 0,
        "output_tokens": 606, "reasoning_output_tokens": 47,
    }
    assert events[-1].kind == "done" and events[-1].status == "completed"


def test_codex_file_change_gives_one_file_edit_per_path_and_reasoning_is_thinking() -> None:
    events = _events("codex", "codex_file_change.synthetic.jsonl")
    edits = _kind(events, "file_edit")
    assert [(e.path, e.text) for e in edits] == [
        ("C:\\Users\\dev\\work\\codex\\hello.py", "add"),
        ("C:\\Users\\dev\\work\\codex\\notes.txt", "update"),
    ]
    assert _kind(events, "thinking")[0].text == "**Planning the edit**"


def test_codex_warning_error_items_are_notices_not_errors() -> None:
    events = _events("codex", "codex_nemotron_mcp.jsonl")
    assert _kind(events, "error") == []
    notices = [e.text or "" for e in _kind(events, "notice")]
    assert any(n.startswith("Under-development features enabled") for n in notices)
    assert any(n.startswith("Model metadata for `nvidia/nemotron-3-ultra-550b-a55b` not found") for n in notices)


def test_codex_failed_turn_is_an_error() -> None:
    events = parse_lines("codex", ['{"type":"turn.failed","error":{"message":"HTTP 429 Too Many Requests"}}'])
    assert [e.kind for e in events] == ["error", "done"]
    assert events[0].text == "HTTP 429 Too Many Requests" and events[1].status == "failed"


def test_codex_mcp_tool_call_gives_tool_call_then_result() -> None:
    events = _events("codex", "codex_nemotron_mcp.jsonl")
    calls = [e for e in _kind(events, "tool_call") if e.tool == "agent-bridge.run"]
    assert len(calls) == 1 and isinstance(calls[0].input, dict) and calls[0].input["label"] == "scout-nemotron"
    results = [e for e in _kind(events, "tool_result") if e.tool == "agent-bridge.run"]
    assert results[0].status == "completed" and '"response": "walnut"' in (results[0].output or "")


# --- Claude -------------------------------------------------------------------------------------


def test_claude_message_and_tool_call_with_input() -> None:
    events = _events("claude", "claude_handrun.jsonl")
    read = _kind(events, "tool_call")[0]
    assert read.tool == "Read" and read.input == {"file_path": "C:\\Users\\dev\\work\\claude\\notes.txt"}
    assert read.item_id == "toolu_01"
    assert _kind(events, "message")[-1].text.startswith("The first command printed `42`")


def test_claude_commands_report_output_and_no_made_up_exit_code() -> None:
    results = _kind(_events("claude", "claude_handrun.jsonl"), "command_result")
    by_cmd = {r.text: r for r in results}
    printed = by_cmd['python -c "print(6*7)"']
    assert printed.output == "42" and printed.status == "ok" and printed.exit_code is None
    exit3 = by_cmd['python -c "import sys; sys.exit(3)"; echo "exit=$?"']
    assert exit3.output == "exit=3" and exit3.exit_code is None


def test_claude_write_and_edit_results_are_file_edits_with_path() -> None:
    edits = _kind(_events("claude", "claude_handrun.jsonl"), "file_edit")
    assert [(e.tool, e.path) for e in edits] == [
        ("Write", "C:\\Users\\dev\\work\\claude\\hello.py"),
        ("Edit", "C:\\Users\\dev\\work\\claude\\notes.txt"),
    ]


def test_claude_usage_and_done() -> None:
    events = _events("claude", "claude_resume.jsonl")
    assert [e.kind for e in events] == ["session", "message", "usage", "done"]
    assert events[2].usage == {
        "input_tokens": 2, "cache_creation_input_tokens": 126, "cache_read_input_tokens": 32845, "output_tokens": 5,
    }
    assert events[3].status == "success" and events[3].text == "walnut"


def test_claude_nested_sub_agent_events_carry_parent_id() -> None:
    events = _events("claude", "claude_subagent.jsonl")
    agent_call = [e for e in _kind(events, "tool_call") if e.tool == "Agent"][0]
    assert agent_call.parent_id is None
    nested = [e for e in events if e.parent_id == agent_call.item_id]
    kinds = [e.kind for e in nested]
    assert "command" in kinds and "command_result" in kinds and "message" in kinds
    assert [e for e in nested if e.kind == "message"][0].text == "2 files: notes.txt, probe.txt"
    assert _kind(events, "message")[-1].parent_id is None


def test_claude_failed_tool_result_is_not_a_file_edit() -> None:
    parser = StreamParser("claude")
    parser.feed(json.dumps({"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": "t1", "name": "Edit", "input": {"file_path": "a.txt"}}]}}))
    events = parser.feed(json.dumps({"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": "t1", "is_error": True, "content": "The user said no."}]}}))
    assert [(e.kind, e.status) for e in events] == [("tool_result", "error")]


# --- agy ----------------------------------------------------------------------------------------


def test_agy_message_is_joined_from_its_deltas_and_tool_call_has_input() -> None:
    events = _events("agy", "agy_handrun.jsonl")
    assert len(_kind(events, "message_delta")) == 7
    assert _kind(events, "message")[0].text == (
        "The first command printed `42`. The second command exited with code `1` as reported by the shell."
    )
    read = _kind(events, "tool_call")[0]
    assert read.tool == "read_file" and read.input == {"Path": "C:\\Users\\dev\\work\\agy\\notes.txt"}


def test_agy_command_exit_codes_are_passed_through_as_reported() -> None:
    results = _kind(_events("agy", "agy_handrun.jsonl"), "command_result")
    printed = [r for r in results if r.exit_code == 0]
    assert len(printed) == 1 and printed[0].output.strip() == "42"
    exit3 = [r for r in results if r.text == 'python -c "import sys; sys.exit(3)"']
    # agy reports 1 for any failing command; the 3 is not recoverable and not invented.
    assert [r.exit_code for r in exit3] == [1, 1]


def test_agy_file_tools_are_file_edits_with_path() -> None:
    edits = _kind(_events("agy", "agy_handrun.jsonl"), "file_edit")
    assert [(e.tool, e.path) for e in edits] == [
        ("write_file", "C:\\Users\\dev\\work\\agy\\hello.py"),
        ("edit_file", "C:\\Users\\dev\\work\\agy\\notes.txt"),
    ]


def test_agy_usage_and_done() -> None:
    events = _events("agy", "agy_resume.jsonl")
    assert [e.kind for e in events if e.kind != "message_delta"] == ["session", "message", "usage", "done"]
    assert events[-2].usage == {
        "input_tokens": 30412, "output_tokens": 1069, "thinking_tokens": 611, "cache_read_tokens": 88261,
        "total_tokens": 31481,
    }
    assert events[-1].status == "SUCCESS"


def test_agy_mcp_tool_call_is_named_by_server_and_tool() -> None:
    events = _events("agy", "agy_host_mcp.jsonl")
    call = _kind(events, "tool_call")[0]
    assert call.tool == "agent-bridge.run" and isinstance(call.input, dict) and call.input["label"] == "scout-agy"
    assert '"response": "walnut"' in (_kind(events, "tool_result")[0].output or "")


# --- Unrecognised input -------------------------------------------------------------------------


@pytest.mark.parametrize("cli", ["codex", "claude", "agy"])
def test_unrecognised_lines_give_a_notice_or_nothing_never_a_guess(cli: str) -> None:
    events = parse_lines(cli, ["", "not json at all", '{"type": "brand_new", "event": "brand_new"}', "[1, 2]"])
    assert [e.kind for e in events] == ["notice", "notice", "notice"]
    assert events[0].text == "not json at all"


def test_an_unknown_cli_gives_no_events() -> None:
    parser = StreamParser("gemini")
    assert not parser.known
    assert parser.feed('{"type": "item.completed", "item": {"type": "agent_message", "text": "hi"}}') == []


# --- Reader -------------------------------------------------------------------------------------


def _rec(**kw: object) -> bytes:
    return (json.dumps(kw) + "\n").encode("utf-8")


def test_half_written_last_line_is_held_back_then_delivered_once_complete(tmp_path: Path) -> None:
    path = tmp_path / "job.jsonl"
    whole = _rec(k="out", t=1.0, line="second")
    path.write_bytes(_rec(k="header", v=1, cli="codex") + whole[:10])
    reader = StreamLogReader(path)
    assert [r["k"] for r in reader.poll()] == ["header"]
    assert reader.poll() == []
    with path.open("ab") as fh:
        fh.write(whole[10:])
    assert reader.poll() == [{"k": "out", "t": 1.0, "line": "second"}]
    assert reader.poll() == []


def test_unknown_record_kinds_and_broken_lines_are_tolerated(tmp_path: Path) -> None:
    path = tmp_path / "job.jsonl"
    path.write_bytes(_rec(k="header", v=1) + b"{broken\n" + _rec(k="from_the_future", x=1) + _rec(k="end", t=2, status="completed", exit_code=0))
    assert [r["k"] for r in read_records(path)] == ["header", "from_the_future", "end"]


def test_follow_yields_as_the_file_grows_and_stops_at_end(tmp_path: Path) -> None:
    path = tmp_path / "job.jsonl"
    path.write_bytes(_rec(k="header", v=1))
    later = [_rec(k="out", t=1, line="a"), _rec(k="end", t=2, status="completed", exit_code=0), _rec(k="out", t=3, line="after end")]
    sleeps: list[float] = []

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        if not later:
            raise AssertionError("kept following after the end record")
        if later:
            with path.open("ab") as fh:
                fh.write(later.pop(0))
                if len(later) == 1:
                    fh.write(later.pop(0))

    got = [r["k"] for r in follow_records(path, poll_seconds=0.5, sleep=sleep)]
    assert got == ["header", "out", "end"]
    assert sleeps and all(s == 0.5 for s in sleeps)


def test_follow_timeout_uses_the_injected_clock(tmp_path: Path) -> None:
    path = tmp_path / "job.jsonl"
    path.write_bytes(_rec(k="header", v=1))
    now = [0.0]

    def sleep(seconds: float) -> None:
        now[0] += seconds
        if now[0] > 10:
            raise AssertionError("the timeout was not honoured")

    got = list(follow_records(path, poll_seconds=1.0, sleep=sleep, clock=lambda: now[0], timeout=3.0))
    assert [r["k"] for r in got] == ["header"] and now[0] == 3.0


def test_missing_file_raises_and_a_removed_one_is_gone(tmp_path: Path) -> None:
    path = tmp_path / "job.jsonl"
    with pytest.raises(FileNotFoundError):
        read_records(path)
    path.write_bytes(_rec(k="header", v=1))
    reader = StreamLogReader(path)
    reader.poll()
    path.unlink()
    with pytest.raises(StreamGone):
        reader.poll()


def test_a_file_replaced_by_a_shorter_one_is_gone(tmp_path: Path) -> None:
    path = tmp_path / "job.jsonl"
    path.write_bytes(_rec(k="header", v=1, prompt="x" * 200))
    reader = StreamLogReader(path)
    reader.poll()
    path.write_bytes(_rec(k="header", v=1))
    with pytest.raises(StreamGone):
        reader.poll()


# --- Claude with --include-partial-messages ----------------------------------------------------

CHAT_FIXTURES = Path(__file__).parent / "fixtures" / "chat"


def _claude_wire(name: str) -> list[str]:
    """The lines Claude Code wrote in one captured chat session (`tests/fixtures/chat/<name>.jsonl`)."""
    rows = [json.loads(line) for line in (CHAT_FIXTURES / name).read_text(encoding="utf-8").splitlines()]
    return [json.dumps(r["msg"]) for r in rows if r["dir"] == "in"]


def test_claude_text_pieces_pair_with_the_whole_message_by_item_id() -> None:
    events = parse_lines("claude", _claude_wire("stream.jsonl"))
    first = _kind(events, "message")[0]
    pieces = [e for e in _kind(events, "message_delta") if e.item_id == first.item_id]
    assert first.item_id == "msg_demo0001:1"
    assert len(pieces) == 80 and "".join(p.text or "" for p in pieces) == first.text
    assert {e.item_id for e in _kind(events, "message_delta")} == {"msg_demo0001:1", "msg_demo0002:0"}


def test_claude_thinking_pieces_pair_with_the_whole_thinking_and_empty_pieces_give_nothing() -> None:
    lines = [
        {"type": "stream_event", "event": {"type": "message_start", "message": {"id": "msg_t", "content": []}}},
        {"type": "stream_event", "event": {"type": "content_block_start", "index": 0,
                                           "content_block": {"type": "thinking", "thinking": ""}}},
        {"type": "stream_event", "event": {"type": "content_block_delta", "index": 0,
                                           "delta": {"type": "thinking_delta", "thinking": "", "estimated_tokens": 50}}},
        {"type": "stream_event", "event": {"type": "content_block_delta", "index": 0,
                                           "delta": {"type": "thinking_delta", "thinking": "Weigh the "}}},
        {"type": "stream_event", "event": {"type": "content_block_delta", "index": 0,
                                           "delta": {"type": "thinking_delta", "thinking": "options."}}},
        {"type": "stream_event", "event": {"type": "content_block_delta", "index": 0,
                                           "delta": {"type": "signature_delta", "signature": "sig"}}},
        {"type": "assistant", "message": {"id": "msg_t", "content": [{"type": "thinking", "thinking": "Weigh the options."}]}},
        {"type": "stream_event", "event": {"type": "content_block_stop", "index": 0}},
    ]
    events = parse_lines("claude", [json.dumps(x) for x in lines])
    assert [(e.kind, e.text, e.item_id) for e in events] == [
        ("thinking_delta", "Weigh the ", "msg_t:0"),
        ("thinking_delta", "options.", "msg_t:0"),
        ("thinking", "Weigh the options.", "msg_t:0"),
    ]


def test_claude_stream_bookkeeping_lines_give_nothing() -> None:
    lines = [
        {"type": "stream_event", "event": {"type": "message_start", "message": {"id": "msg_b", "content": []}}},
        {"type": "stream_event", "event": {"type": "content_block_start", "index": 0,
                                           "content_block": {"type": "tool_use", "id": "toolu_b", "name": "Read", "input": {}}}},
        {"type": "stream_event", "event": {"type": "content_block_delta", "index": 0,
                                           "delta": {"type": "input_json_delta", "partial_json": "{\"file"}}},
        {"type": "stream_event", "event": {"type": "content_block_stop", "index": 0}},
        {"type": "stream_event", "event": {"type": "message_delta", "delta": {"stop_reason": "tool_use"},
                                           "usage": {"output_tokens": 3}}},
        {"type": "stream_event", "event": {"type": "message_stop"}},
    ]
    assert parse_lines("claude", [json.dumps(x) for x in lines]) == []


def test_claude_whole_blocks_without_a_stream_are_numbered_by_their_place_in_the_message() -> None:
    events = parse_lines("claude", _claude_wire("permission.jsonl"))
    message = _kind(events, "message")[-1]
    assert message.item_id == "msg_demo0004:1" and message.text.startswith("I created `probe.txt`")


def test_claudes_word_that_a_conversation_was_cleared_is_not_shown() -> None:
    assert StreamParser("claude").feed('{"type": "conversation_reset", "session_id": "s"}') == []


def test_claudes_word_that_a_tool_is_still_at_work_is_not_shown() -> None:
    line = '{"type": "tool_progress", "tool_use_id": "toolu_1", "tool_name": "Bash", "parent_tool_use_id": null, "elapsed_time_seconds": 30}'
    assert StreamParser("claude").feed(line) == []


def test_a_claude_plan_near_its_limit_is_told_in_plain_words() -> None:
    line = '{"type": "rate_limit_event", "rate_limit_info": {"status": "allowed_warning"}}'
    assert [event.text for event in StreamParser("claude").feed(line)] == ["Close to a limit of this plan"]

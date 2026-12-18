"""A line its reader has already parsed gives the same events as the line's text."""

from __future__ import annotations

import json

from agent_bridge.stream_events import StreamParser

LINES = [
    {"type": "system", "subtype": "init", "model": "claude-haiku", "session_id": "s1"},
    {"type": "assistant", "message": {"id": "m1", "content": [
        {"type": "text", "text": "Reading the file."},
        {"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": "a.py"}}]}},
    {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "content": "x = 1"}]}},
    {"type": "result", "subtype": "success", "result": "Done.", "usage": {"input_tokens": 3, "output_tokens": 2}},
]


def test_a_parsed_line_gives_the_events_its_text_gives() -> None:
    by_text, by_object = StreamParser("claude"), StreamParser("claude")
    from_text = [by_text.feed(json.dumps(line)) for line in LINES]
    from_objects = [by_object.feed_object(line) for line in LINES]
    assert from_objects == from_text and any(from_text)
    assert StreamParser("no such cli").feed_object(LINES[0]) == []

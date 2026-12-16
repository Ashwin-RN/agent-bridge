"""What the screen shows of an edit, of a sub-agent's report and of the window's frame, from what an agent sends."""

from __future__ import annotations

import json


from agent_bridge.stream_events import StreamEvent, StreamParser


def _claude(tool: str, tool_input: dict, text: str, result: object) -> list[StreamEvent]:
    """The events of one Claude tool call and its result, as its stream sends them."""
    parser = StreamParser("claude")
    parser.feed(json.dumps({"type": "assistant", "message": {"id": "m1", "content": [
        {"type": "tool_use", "id": "t1", "name": tool, "input": tool_input}]}}))
    return parser.feed(json.dumps({"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": "t1", "content": text}]}, "tool_use_result": result}))


def test_a_sub_agents_report_comes_without_claude_codes_notes_to_the_model() -> None:
    wrapped = "  <tools-used-before-summary>Bash</tools-used-before-summary>\n[Subagent hand-back] ...\n  Two files."
    (done,) = _claude("Agent", {"prompt": "look"}, wrapped, {"content": [{"type": "text", "text": "Two files."}]})
    assert done.output == "Two files."

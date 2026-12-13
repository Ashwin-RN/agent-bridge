"""Codex is started with its plugin-suggestion tool switched off, so the start of each request is the one Codex's
own command line sends and is read from the provider's cache (`codex.NO_TOOL_SUGGEST`)."""

from __future__ import annotations

from pathlib import Path

from agent_bridge.chat.codex import NO_TOOL_SUGGEST, ROUTE_ARGS
from test_chat_codex import Session


async def test_codex_is_started_with_the_plugin_suggestion_tool_off(tmp_path: Path) -> None:
    s = Session(tmp_path, "stream")
    await s.ready()
    argv = s.records("start")[0]["argv"]
    assert argv[len(ROUTE_ARGS):] == ["-c", NO_TOOL_SUGGEST]
    await s.close()


async def test_a_setting_given_to_abc_comes_after_the_switch_off_so_it_wins(tmp_path: Path) -> None:
    """Codex takes the last `-c` for a key, so a route or a user that turns the tool back on is obeyed."""
    back_on = NO_TOOL_SUGGEST.replace("false", "true")
    s = Session(tmp_path, "stream", config_overrides=[back_on])
    await s.ready(extra_args=("-c", "model_reasoning_effort=low"))
    values = [value for flag, value in zip(s.records("start")[0]["argv"], s.records("start")[0]["argv"][1:])
              if flag == "-c"]
    assert values == [NO_TOOL_SUGGEST, back_on, "model_reasoning_effort=low"]
    await s.close()

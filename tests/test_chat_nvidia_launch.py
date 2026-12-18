"""The NVIDIA route's launch keeps the Codex route's cache fix: Codex's plugin-suggestion tool switched off
(`codex.NO_TOOL_SUGGEST`) before the constructor's own `-c` values, so one given there still wins. Through the
stand-in; no CLI starts."""

from __future__ import annotations

from pathlib import Path

from test_chat_nvidia import HELLO, NvSession

from agent_bridge.chat.codex import NO_TOOL_SUGGEST


async def test_codex_on_nvidia_starts_with_the_plugin_suggestion_tool_off(tmp_path: Path) -> None:
    s = NvSession(tmp_path, "turns", config_overrides=["extra=1"])
    await s.ready()
    argv = s.records("start")[0]["argv"]
    values = [argv[n + 1] for n, part in enumerate(argv) if part == "-c"]
    assert NO_TOOL_SUGGEST in values and values.index(NO_TOOL_SUGGEST) < values.index("extra=1")
    await s.turn(HELLO)
    await s.close()

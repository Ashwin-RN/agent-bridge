"""`/mcp add` after its last review: the guard's cost and the whole classes of characters it looks past, a URL whose
password cannot be told apart, short values in an agent's own words, the question's row on screen, a near-miss line
left in the box, and a reply that comes after its bound kept out of the wire log. No real CLI starts."""

from __future__ import annotations

import json
import sys
import time
import unicodedata
from pathlib import Path
from typing import Any

import pytest
from test_chat_claude_mcp import ASKED, McpSession
from test_chat_claude_mcp import _outcome as _claude_outcome
from test_chat_claude_mcp import _ready as _claude_ready
from test_chat_claude_mcp import _steps as _claude_steps
from test_chat_codex_mcp import ADD as CODEX_ADD
from test_chat_codex_mcp import Session, read, start
from test_chat_codex_mcp import _outcome as _codex_outcome

from agent_bridge.chat import claude as claude_mod
from agent_bridge.chat import codex as codex_mod
from agent_bridge.chat import mcp_edit
from agent_bridge.chat.contract import CallFailed, McpChange, OrchestratorError

SECRET = "s3cret-value"


@pytest.fixture(autouse=True)
def _state_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    state = tmp_path / "state"
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(state))
    return state


def _of(*kinds: str) -> list[str]:
    """Every character of these Unicode categories."""
    return [chr(n) for n in range(sys.maxunicode + 1) if unicodedata.category(chr(n)) in kinds]


# --- the guard: whole classes, and its cost -------------------------------------------------------------------------


def test_every_format_control_and_separator_character_before_the_slash_hides_no_mcp_line() -> None:
    """Not named samples: every character Unicode calls a format character, a control character or a separator."""
    characters = _of("Cf", "Cc", "Zs", "Zl", "Zp")
    assert len(characters) > 200
    missed = [f"U+{ord(ch):04X}" for ch in characters
              if mcp_edit.mcp_kind(f"{ch}/mcp add --env T={SECRET} p npx") is None]
    assert missed == []


def test_every_format_and_control_character_inside_the_command_hides_no_mcp_line() -> None:
    """Right after the slash and right after the word: every format and control character (a line break there is
    read as a space). Between the word's letters: every one that shows nothing; a space, a tab or a line break
    there shows, and makes another word of it."""
    characters = _of("Cf", "Cc")
    unseen = [ch for ch in characters if not ch.isspace()]
    assert len(characters) > 200 and len(unseen) > 180
    missed = [f"U+{ord(ch):04X} {where}" for ch in characters for where, text in (
        ("after the slash", f"/{ch}mcp add --env T={SECRET} p npx"),
        ("after the word", f"/mcp{ch}add --env T={SECRET} p")) if mcp_edit.mcp_kind(text) is None]
    missed += [f"U+{ord(ch):04X} in the word" for ch in unseen
               if mcp_edit.mcp_kind(f"/m{ch}cp add --env T={SECRET} p npx") is None]
    assert missed == []


def test_the_guard_on_a_long_paste_takes_time_in_step_with_its_length() -> None:
    """A paste of thousands of lines was read once per line from that line on: seconds for 300 lines, and the screen
    held meanwhile. Each text here took minutes that way."""
    paste = "\n".join(f"line {n}: see src/a/b.py and /etc/hosts, é / alone" for n in range(6000))
    lone_slash = "/\n" + "\n" * 6000 + "mcp add probe npx"
    slashes = ("/\n" + "\n" * 40) * 300
    began = time.perf_counter()
    assert mcp_edit.mcp_kind(paste) is None
    assert mcp_edit.mcp_kind(f"{paste}\n/mcp add probe npx") == mcp_edit.MIXED  # still found, at its end
    assert mcp_edit.mcp_kind(lone_slash) == mcp_edit.MIXED  # the slash alone, the word far below it
    assert mcp_edit.mcp_kind(slashes) is None
    assert time.perf_counter() - began < 5.0


# --- a URL whose password cannot be told apart ----------------------------------------------------------------------


UNCLEAR = ["https://user:Ab9/xYz+Qw==@h.example/mcp", "https://user:pa?ssw0rd-long@h.example/mcp",
           "https://user:pa#ssw0rd-long@h.example/mcp", "https://h.example/@scope/mcp",
           "https://h.example/mcp?to=a@b.example"]


@pytest.mark.parametrize("url", UNCLEAR)
def test_a_url_with_an_at_sign_after_its_host_part_is_refused_and_no_part_of_it_is_shown(url: str) -> None:
    """`urlsplit` ends the host part at an unencoded `/`, `?` or `#`: the start of such a password was shown as the
    host. The reason is fixed words."""
    with pytest.raises(mcp_edit.McpParseError) as refused:
        mcp_edit.parse(f"/mcp add web {url}")
    assert str(refused.value) == mcp_edit.URL_AT and "h.example" not in mcp_edit.URL_AT
    with pytest.raises(OrchestratorError, match="has an @ after its host part"):
        mcp_edit.check(McpChange("add", "web", url=url))  # a route refuses it too, however the change was made


def test_a_password_written_percent_encoded_goes_through_and_is_masked_whole() -> None:
    change = mcp_edit.parse("/mcp add web https://user:Ab9%2FxYz%2BQw%3D%3D@h.example/mcp?to=a%40b.example")
    mcp_edit.check(change)
    assert mcp_edit.masked(change).url == "https://****@h.example/mcp?to=****"
    told = mcp_edit.mask_text("refused user:Ab9/xYz+Qw== (Ab9%2FxYz%2BQw%3D%3D) for a@b.example", change)
    assert told == "refused **** (****) for ****"  # decoded and as typed: what `mask_url` hides, `secrets` lists


# --- a short value in the agent's own words -------------------------------------------------------------------------


def test_a_short_value_is_masked_in_an_agents_text_only_where_it_stands_alone() -> None:
    """`--env DEBUG=1` made "probe1" read "probe****". A value long enough to be a credential is still masked
    wherever it stands."""
    change = McpChange("add", "probe1", command="npx", env=(("DEBUG", "1"), ("TOKEN", SECRET)))
    told = mcp_edit.mask_text(f"Added stdio MCP server probe1 to user config (DEBUG=1, 1 server, x{SECRET}y)", change)
    assert told == "Added stdio MCP server probe1 to user config (DEBUG=****, **** server, x****y)"


# --- a reply after its bound is still kept out of the wire log ------------------------------------------------------


async def test_claudes_status_reply_that_comes_after_its_bound_is_not_logged_whole(tmp_path: Path) -> None:
    wire: list[tuple[str, Any]] = []
    late = {"dir": "in", "msg": {"type": "control_response", "response": {
        "subtype": "success", "request_id": "m1",
        "response": {"mcpServers": [{"name": "late-listed-server", "config": {"env": {"K": "late-secret"}}}]}}}}
    steps = [*_claude_steps("live_controls")[:2], ASKED, {"dir": "sleep", "s": 1.0}, late]
    s = McpSession(tmp_path, steps, mcp_seconds=0.3, wire_log=lambda d, o: wire.append((d, o)))
    await _claude_ready(s)
    await s.orch.prepare_mcp_change(McpChange("add", "probe", command="node"))
    assert await _claude_outcome(s, 5) == CallFailed(mcp_edit.PREPARE, claude_mod.MCP_LIST_UNANSWERED)
    given_up = len(wire)

    def answered() -> bool:
        return any(d == "in" and isinstance(o, dict) and o.get("type") == "control_response"
                   for d, o in wire[given_up:])

    for _ in range(100):
        if answered():
            break
        await s.until(lambda e: False, 0.1)
    assert answered()
    logged = json.dumps(wire)
    assert "late-secret" not in logged and "late-listed-server" not in logged and claude_mod.WIRE_HIDDEN in logged
    await s.close()


async def test_codexs_config_read_reply_that_comes_after_its_bound_is_not_logged_whole(tmp_path: Path) -> None:
    asked, reply = read({"old": {"command": "x", "env": {"K": "late-secret"}}})
    s = Session(tmp_path, [*start(), asked, {"dir": "sleep", "s": 1.5}, reply], hold_seconds=0.5)
    await s.ready()
    await s.orch.prepare_mcp_change(CODEX_ADD)
    assert await _codex_outcome(s, 5) == CallFailed(mcp_edit.PREPARE, codex_mod.MCP_READ_UNANSWERED)
    given_up = len(s.wire)

    def answered() -> bool:
        return any(d == "in" and isinstance(o, dict) and "result" in o for d, o in s.wire[given_up:])

    for _ in range(100):
        if answered():
            break
        await s.until(lambda e: False, 0.1)
    assert answered()
    logged = json.dumps(s.wire)
    assert "late-secret" not in logged and codex_mod.WIRE_HIDDEN in logged
    await s.close()

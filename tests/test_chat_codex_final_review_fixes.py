"""Fixes of D's final review on the Codex route: a turn's start is taken only on its own reply or `turn/started`,
and is bounded; the start-up list of `--continue` and the picker's pages are bounded; a command's own `Notice`
names it, and a review the git check turns down is a refusal.

The adapter tests play variants of sanitised captures of Codex 0.172.0 through `tests/rpc_standin.py`; none starts
the real CLI. Each says how its variant was composed.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest
from test_chat_codex import Session, _of, until
from test_chat_codex_mode_holds import _startup
from test_chat_codex_resume import _call, _methods, _reply
from test_chat_codex_sessions import Picker, Switch

from agent_bridge.chat import codex as codex_adapter
from agent_bridge.chat.codex import (
    CONTINUE_UNANSWERED,
    LIST_ENDED,
    LIST_UNANSWERED,
    NO_NAME,
    NOT_SENT_WRITE,
    START_UNANSWERED,
)
from agent_bridge.chat.contract import CallFailed, Notice, SessionEnded, SessionReady, TurnEnded
from agent_bridge.chat.rpc import RpcClosed


@pytest.fixture
def short_holds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(codex_adapter, "HOLD_SECONDS", 1.0, raising=False)


def _steps(name: str) -> list[dict[str, Any]]:
    from test_chat_codex import _steps as steps

    return steps(name)


TURN_START = {"dir": "out", "msg": {"id": 950, "method": "turn/start", "params": {}}}
# An MCP server's state, of no thread: Codex sends such lines whatever it does with what was written to it.
SERVER_LINE = {"dir": "in", "msg": {"method": "mcpServer/startupStatus/updated",
                                    "params": {"name": "other", "status": "ready", "error": None}}}


def _ended(s: Session) -> list[tuple[str, str | None]]:
    return [(e.status, e.error) for e in _of(s.events, TurnEnded)]


# --- 1. a turn's start: taken only on its own reply or turn/started, and bounded -----------------------------------


async def test_a_lost_turn_start_still_ends_the_turn_when_an_unrelated_line_came_after_it(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Composed: `switch`'s start-up; the `turn/start` read, then an MCP server's state line (made up), then nothing.
    The pipe reports the write lost only after that line is read (made here): the line says nothing of the turn's
    start, so the turn ends with the write's line."""
    s = Session(tmp_path, _startup(Switch().start) + [TURN_START, SERVER_LINE, {"dir": "hang"}])
    await s.ready()
    peer = s.orch._peer
    assert peer is not None

    async def late() -> None:
        await until(lambda: any(d == "in" and m.get("method") == SERVER_LINE["msg"]["method"] and
                                m["params"].get("name") == "other" for d, m in s.wire), timeout=10)
        raise RpcClosed("Codex is not reading its input: [Errno 32] Broken pipe")

    monkeypatch.setattr(peer, "_drain", late)
    await s.orch.send("hi")
    await s.until(lambda e: isinstance(e, TurnEnded), timeout=10)
    assert _ended(s) == [("failed", NOT_SENT_WRITE)]
    await s.close()


async def test_a_turn_start_codex_never_answers_ends_the_turn_at_the_bound(tmp_path: Path, short_holds: None) -> None:
    """Composed: `switch`'s start-up; the `turn/start` read, an MCP server's state line (made up), then nothing."""
    s = Session(tmp_path, _startup(Switch().start) + [TURN_START, SERVER_LINE, {"dir": "hang"}])
    await s.ready()
    await s.orch.send("hi")
    await s.until(lambda e: isinstance(e, TurnEnded), timeout=5)
    assert _ended(s) == [("failed", START_UNANSWERED)]
    await s.close()


# --- 2. the start-up's list and the picker's pages, bounded ---------------------------------------------------------


async def test_continue_whose_list_never_comes_is_a_new_session_with_one_line_and_a_late_list_is_dropped(
        tmp_path: Path, short_holds: None) -> None:
    """Composed: `continue` up to its `thread/list` (its reply held back); `stream`'s `thread/start` and reply; then
    the list's reply, which names an abc session, late."""
    steps = _steps("continue")
    listed = _reply(steps, "thread/list")
    before = steps[: steps.index(listed)]
    s = Session(tmp_path, before + _call(_steps("stream"), "thread/start") + [copy.deepcopy(listed)])
    await s.start(continue_last=True)
    got = await s.until(lambda e: isinstance(e, Notice), timeout=5)
    assert [type(e) for e in got] == [SessionReady, Notice] and got[-1] == Notice(CONTINUE_UNANSWERED)
    assert got[0].fresh_instead
    await until(lambda: any(d == "in" and m.get("id") == listed["msg"]["id"] for d, m in s.wire), timeout=5)
    assert "thread/resume" not in _methods(s) and _methods(s).count("thread/start") == 1
    await s.close()


async def test_a_picker_page_codex_never_gives_ends_in_one_call_failed(tmp_path: Path, short_holds: None) -> None:
    """Composed: `picker`'s start-up with F; its first `thread/list` read and never answered."""
    pk = Picker()
    s = Session(tmp_path, pk.base + pk.list_first[:1] + [{"dir": "hang"}])
    await s.ready()
    await s.orch.list_sessions()
    got = await s.until(lambda e: isinstance(e, CallFailed), timeout=5)
    assert got[-1] == CallFailed("list_sessions", LIST_UNANSWERED)
    await s.close()


async def test_close_while_a_picker_page_is_on_its_way_ends_it_in_one_call_failed_before_session_ended(
        tmp_path: Path) -> None:
    """Composed: `picker`'s start-up with F; its first `thread/list` read and never answered."""
    pk = Picker()
    s = Session(tmp_path, pk.base + pk.list_first[:1])
    await s.ready()
    await s.orch.list_sessions()
    rest = await s.close()
    assert [e for e in rest if isinstance(e, (CallFailed, SessionEnded))][:-1] == [
        CallFailed("list_sessions", LIST_ENDED)]
    assert isinstance(rest[-1], SessionEnded)


# --- 3. a command's own Notice names it -----------------------------------------------------------------------------


async def test_the_notice_that_ends_a_command_names_it(tmp_path: Path) -> None:
    """Composed: `switch`'s start-up; `/rename` with nothing typed, which writes nothing."""
    s = Session(tmp_path, _startup(Switch().start))
    await s.ready()
    await s.orch.run_command("rename", "")
    said = (await s.until(lambda e: isinstance(e, Notice)))[-1]
    assert said == Notice(NO_NAME) and said.command == "rename"
    await s.close()

"""The fixes to `/mcp add` and `/mcp remove` after their reviews: the guard on any text holding an `/mcp` line, on
every way a text goes out; options after the name; why a line does not parse; masking from the masked change and of
the agent's text only, cut to `CAP`; agy reading its list again at Yes; no switch of session while a change is
written and a close that waits for its command; Codex reading no status after the write; the wire log; Claude Code's
name of another scope; and the question as a row with a box that never covers the screen. No real CLI starts: the
screen runs against `ScriptedOrchestrator`, and each route against its stand-in."""

from __future__ import annotations

import asyncio
import dataclasses
import json
from pathlib import Path
from typing import Any

import pytest
from test_chat_agy_mcp import ADDED, TABLE, McpAgy
from test_chat_agy_mcp import _outcome as _agy_outcome
from test_chat_agy_mcp import _ready as _agy_ready
from test_chat_app import CAPS, plain, ready, rows, started, wait_until
from test_chat_claude_mcp import McpSession, _status
from test_chat_claude_mcp import _prepared as _claude_prepared
from test_chat_claude_mcp import _ready as _claude_ready
from test_chat_codex_mcp import ADD as CODEX_ADD
from test_chat_codex_mcp import Session, read, start, write
from test_chat_codex_mcp import _outcome as _codex_outcome
from test_chat_print import go, turn
from test_chat_print import ready as print_ready

from agent_bridge.chat import agy as agy_mod
from agent_bridge.chat import claude as claude_mod
from agent_bridge.chat import codex as codex_mod
from agent_bridge.chat import mcp_edit, theme
from agent_bridge.chat.app import MCP_ADD_ASK, MCP_CHANGE, ChatApp
from agent_bridge.chat.contract import (
    Busy,
    CallFailed,
    Capabilities,
    McpChange,
    McpChanged,
    McpChangeReady,
    SessionEnded,
    SessionOptions,
    SteerReturned,
    TurnEnded,
    TurnStarted,
)
from agent_bridge.chat.history import History
from agent_bridge.chat.printmode import MCP_OTHER_REFUSED
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.chat.transcript import ErrorRow, NoticeRow, UserRow
from agent_bridge.process_control import is_pid_alive

SECRET = "s3cret-value"
ADD = f"/mcp add --env TOKEN={SECRET} probe npx -y pkg"
MIXED = f"please look\n{ADD}"
EDIT = dataclasses.replace(CAPS, mcp_edit=True, steer=True)
RUNNING = [TurnStarted("t1"), TurnEnded("t1")]  # with delay=30 the turn runs until the test ends


@pytest.fixture(autouse=True)
def _state_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    state = tmp_path / "state"
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(state))
    return state


def _make(turns=None, *, first_message: str | None = None, caps: Capabilities = EDIT,
          **kw: Any) -> tuple[ChatApp, ScriptedOrchestrator]:
    orch = ScriptedOrchestrator(ready(caps), turns or [], **kw)
    return ChatApp(orch, SessionOptions(cwd="/work"), tick=0.02, first_message=first_message), orch


def _notices(app: ChatApp) -> list[str]:
    return [plain(row).split(f"{theme.RESULT}  ", 1)[-1] for row in rows(app, NoticeRow)]


def _nowhere(app: ChatApp, orch: ScriptedOrchestrator, state: Path) -> None:
    """The secret went nowhere: no call of the route, no history (in memory or any file of the state folder), no
    queue and no row."""
    assert SECRET not in repr(orch.calls)
    assert not any(SECRET in entry for entry in app.history.entries)
    files = [p for p in state.rglob("*") if p.is_file()] if state.exists() else []
    assert not any(SECRET.encode() in p.read_bytes() for p in files)
    assert not any(SECRET in item for item in app.queue)
    for kind in (UserRow, NoticeRow, ErrorRow):
        assert not any(SECRET in plain(row) for row in rows(app, kind))


# --- 1. the guard, on every way a text goes out ---------------------------------------------------------------------


@pytest.mark.parametrize("text, kind", [
    (f"\u200e{ADD}", mcp_edit.EDIT),  # a left-to-right mark before the slash
    (f"\u00ad\u2066 {ADD}", mcp_edit.EDIT),  # a soft hyphen and a direction isolate
    (f"\x1f{ADD}", mcp_edit.EDIT),  # a control character
    (f"/\u200bmcp add --env T={SECRET} probe npx", mcp_edit.OTHER),  # a zero-width space inside the word
    (f"/mcp\u200badd --env T={SECRET} probe npx", mcp_edit.OTHER),  # and right after it
    (f"/m\u2060cp add --env T={SECRET} probe npx", mcp_edit.OTHER),  # a word joiner between its letters
    (f"/mcp\u00a0add --env T={SECRET} probe npx", mcp_edit.EDIT),  # a no-break space is a space
    (f"/mcp: --env T={SECRET}", mcp_edit.OTHER),
    (f"hello\n\u200f/mcp\u200b add --env T={SECRET} probe npx", mcp_edit.MIXED),
    ("/mcp\u200b", None), ("/mcp \u200e\u00a0", None), ("/mcpx add y", None), ("/mcp-servers list", None),
])
def test_characters_that_show_nothing_hide_no_mcp_line(text: str, kind: str | None) -> None:
    assert mcp_edit.mcp_kind(text) == kind


@pytest.mark.parametrize("text, kind", [
    (ADD, mcp_edit.EDIT), (f"﻿​  {ADD}", mcp_edit.EDIT), (f"/MCP ad --env T={SECRET} x", mcp_edit.OTHER),
    ("/mcp add-json probe {}", mcp_edit.OTHER), (MIXED, mcp_edit.MIXED), (f"{ADD}\r\nthanks", mcp_edit.MIXED),
    (f"hi /mcp list", mcp_edit.MIXED), ("/mcp", None), ("/mcp   ", None), ("see /mcp add x", None),
])
def test_a_text_holds_an_mcp_line_on_any_of_its_lines(text: str, kind: str | None) -> None:
    assert mcp_edit.mcp_kind(text) == kind


BROKEN = f"/mcp\nadd --env TOKEN={SECRET} probe npx -y pkg"  # a line break between the command and its word


@pytest.mark.parametrize("text, kind", [
    (BROKEN, mcp_edit.MIXED), ("/mcp\r\n  remove probe", mcp_edit.MIXED),
    (f"/\nmcp add --env T={SECRET} p npx", mcp_edit.MIXED),
    (f"hello\n  /mcp\n\nadd --env T={SECRET} p npx", mcp_edit.MIXED),
    (f"/mcp\u2028add --env T={SECRET} p npx", mcp_edit.MIXED),
    ("/mcp\n", None), ("\n\n/mcp\n  \n", None), ("hello\n/mcpx\nadd y", None),
])
def test_a_line_break_after_the_command_hides_no_mcp_line(text: str, kind: str | None) -> None:
    assert mcp_edit.mcp_kind(text) == kind


def test_every_text_the_first_guard_held_is_still_held() -> None:
    """The guard this part first had matched `/mcp add` across any whitespace. Over every text of up to five pieces
    from a small alphabet, whatever that one held, `mcp_kind` holds."""
    import itertools
    import re

    first = re.compile(r"\s*/\s*mcp\s+(add|remove)(?=\s|$)", re.IGNORECASE)
    pieces = ("/", "mcp", "MCP", "add", "remove", " ", "\n", "\r\n", "\t", "\u200b", "x")
    missed = [text for size in range(1, 6) for parts in itertools.product(pieces, repeat=size)
              if first.match(text := "".join(parts)) and mcp_edit.mcp_kind(text) is None]
    assert missed == []


async def test_enter_on_a_command_broken_over_two_lines_is_refused_and_left(_state_dir: Path) -> None:
    app, orch = _make()
    async with app.run_test() as pilot:
        await started(pilot, app)
        app.prompt.set_text(BROKEN)
        await pilot.press("enter")
        await wait_until(pilot, lambda: mcp_edit.MCP_IN_MESSAGE in _notices(app))
        assert app.prompt.text == BROKEN and not orch.called("prepare_mcp_change") and not orch.called("send")
        _nowhere(app, orch, _state_dir)


async def test_a_first_message_broken_over_two_lines_is_refused(_state_dir: Path) -> None:
    app, orch = _make(first_message=BROKEN)
    async with app.run_test() as pilot:
        await started(pilot, app)
        await wait_until(pilot, lambda: mcp_edit.MCP_IN_MESSAGE in _notices(app))
        assert not orch.called("send") and app.prompt.text == BROKEN
        _nowhere(app, orch, _state_dir)


@pytest.mark.parametrize("message", [
    BROKEN, f"  /mcp\n add --env TOKEN={SECRET} probe npx", f"see\n/mcp\nadd --env TOKEN={SECRET} p npx",
])
async def test_print_mode_refuses_a_command_broken_over_two_lines(message: str) -> None:
    orch = ScriptedOrchestrator(print_ready(Capabilities(mcp_edit=True)), [turn("t1")])
    result, out, err = await go(orch, message)
    assert result.code == 1 and out == "" and mcp_edit.MCP_IN_MESSAGE in err and SECRET not in err
    assert not orch.called("send") and SECRET not in repr(orch.calls)


def test_history_keeps_no_command_broken_over_two_lines(tmp_path: Path) -> None:
    history = History(tmp_path / "history.jsonl")
    history.add(BROKEN)
    assert history.entries == [] and not (tmp_path / "history.jsonl").exists()


async def test_enter_on_a_message_with_an_mcp_line_below_is_refused_and_left(_state_dir: Path) -> None:
    app, orch = _make()
    async with app.run_test() as pilot:
        await started(pilot, app)
        app.prompt.set_text(MIXED)
        await pilot.press("enter")
        await wait_until(pilot, lambda: mcp_edit.MCP_IN_MESSAGE in _notices(app))
        assert app.prompt.text == MIXED and not orch.called("prepare_mcp_change")
        _nowhere(app, orch, _state_dir)


async def test_another_word_shows_the_usage_and_does_nothing_else(_state_dir: Path) -> None:
    app, orch = _make()
    async with app.run_test() as pilot:
        await started(pilot, app)
        app.prompt.set_text(f"/mcp ad --env TOKEN={SECRET} probe npx")
        await pilot.press("enter")
        await wait_until(pilot, lambda: mcp_edit.USAGE in _notices(app))
        assert _notices(app)[-1] == mcp_edit.USAGE and mcp_edit.NOT_AN_EDIT not in _notices(app)  # nothing else
        assert not orch.called("prepare_mcp_change")
        _nowhere(app, orch, _state_dir)


async def test_enter_while_a_turn_runs_never_steers_or_queues_it(_state_dir: Path) -> None:
    app, orch = _make([RUNNING], delay=30)
    async with app.run_test() as pilot:
        await started(pilot, app)
        await pilot.press(*"first", "enter")
        await wait_until(pilot, lambda: app.busy)
        app.prompt.set_text(MIXED)
        await pilot.press("enter")
        await wait_until(pilot, lambda: mcp_edit.MCP_IN_MESSAGE in _notices(app))
        assert not orch.called("steer") and app.queue == [] and app.prompt.text == MIXED
        _nowhere(app, orch, _state_dir)


async def test_the_first_message_from_the_command_line_is_refused(_state_dir: Path) -> None:
    app, orch = _make(first_message=MIXED)
    async with app.run_test() as pilot:
        await started(pilot, app)
        await wait_until(pilot, lambda: mcp_edit.MCP_IN_MESSAGE in _notices(app))
        assert not orch.called("send") and app.prompt.text == MIXED
        _nowhere(app, orch, _state_dir)


async def test_a_draft_given_back_with_a_steer_and_sent_again_is_refused(_state_dir: Path) -> None:
    app, orch = _make([RUNNING], delay=30)
    async with app.run_test() as pilot:
        await started(pilot, app)
        await pilot.press(*"first", "enter")
        await wait_until(pilot, lambda: app.busy)
        await pilot.press(*"one", "enter")
        await wait_until(pilot, lambda: len(orch.called("steer")) == 1)
        app.prompt.set_text(ADD)  # typed, not yet sent, when the steer comes back
        orch.push(SteerReturned("steer-1", "stopped"))
        await wait_until(pilot, lambda: app.prompt.text == f"one\n{ADD}")
        await pilot.press("enter")
        await wait_until(pilot, lambda: mcp_edit.MCP_IN_MESSAGE in _notices(app))
        assert len(orch.called("steer")) == 1 and app.queue == []
        _nowhere(app, orch, _state_dir)


async def test_history_never_recalls_one_an_older_abc_saved(_state_dir: Path) -> None:
    path = _state_dir / "chat" / "history.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text("".join(json.dumps({"text": t}) + "\n" for t in ("hello", MIXED, ADD)), encoding="utf-8")
    before = path.read_bytes()
    app, orch = _make([[TurnStarted("t1"), TurnEnded("t1")]])
    async with app.run_test() as pilot:
        await started(pilot, app)
        assert app.history.entries == ["hello"]
        await pilot.press("up")
        assert app.prompt.text == "hello"
        await pilot.press("enter")
        await wait_until(pilot, lambda: orch.called("send"))
        assert SECRET not in repr(orch.calls) and path.read_bytes() == before
        assert not any(SECRET in plain(row) for row in rows(app, UserRow))


def test_history_keeps_none_in_memory_or_on_disk(tmp_path: Path) -> None:
    history = History(tmp_path / "history.jsonl")
    for text in (ADD, MIXED, f"﻿/mcp list {SECRET}"):
        history.add(text)
    assert history.entries == [] and not (tmp_path / "history.jsonl").exists()


@pytest.mark.parametrize("message, line", [
    (MIXED, mcp_edit.MCP_IN_MESSAGE), (f"fix it\n\n  {ADD}\n", mcp_edit.MCP_IN_MESSAGE),
    (f"﻿/mcp ad --env T={SECRET} x", MCP_OTHER_REFUSED),
])
async def test_print_mode_refuses_a_message_with_an_mcp_line(message: str, line: str) -> None:
    orch = ScriptedOrchestrator(print_ready(Capabilities(mcp_edit=True)), [turn("t1")])
    result, out, err = await go(orch, message)
    assert result.code == 1 and out == "" and line in err and SECRET not in err
    assert not orch.called("send") and SECRET not in repr(orch.calls)


# --- 2. options after the name --------------------------------------------------------------------------------------


@pytest.mark.parametrize("text, reason", [
    (f"/mcp add probe --env TOKEN={SECRET} npx", mcp_edit.OPTIONS_BEFORE_NAME),
    (f"/mcp add probe -- --env TOKEN={SECRET} npx", mcp_edit.OPTIONS_BEFORE_NAME),
    (f'/mcp add web https://x.test/mcp --header "Auth: {SECRET}"', mcp_edit.URL_TAKES_NOTHING),
])
def test_options_after_the_name_are_refused_without_the_typed_words(text: str, reason: str) -> None:
    with pytest.raises(mcp_edit.McpParseError) as caught:
        mcp_edit.parse(text)
    assert str(caught.value) == reason and SECRET not in str(caught.value)


def test_agys_double_dash_after_the_name_is_taken() -> None:
    assert mcp_edit.parse("/mcp add probe -- npx -y pkg") == McpChange("add", "probe", command="npx",
                                                                       args=("-y", "pkg"))


# --- 3. why a line does not parse -----------------------------------------------------------------------------------


async def test_the_screen_shows_why_then_the_usage_and_never_the_typed_words(_state_dir: Path) -> None:
    app, orch = _make()
    async with app.run_test() as pilot:
        await started(pilot, app)
        app.prompt.set_text(f"/mcp add --token{SECRET} probe npx")
        await pilot.press("enter")
        await wait_until(pilot, lambda: mcp_edit.USAGE in _notices(app))
        notices = _notices(app)
        assert notices[-2:] == [mcp_edit.UNKNOWN_OPTION, mcp_edit.USAGE]
        _nowhere(app, orch, _state_dir)


@pytest.mark.parametrize("text", [f"/mcp add --{SECRET} probe x", f"/mcp add --env {SECRET} probe x",
                                  f"/mcp add --header {SECRET} probe https://x.test", f'/mcp add probe "{SECRET}'])
def test_no_reason_holds_a_typed_value(text: str) -> None:
    with pytest.raises(mcp_edit.McpParseError) as caught:
        mcp_edit.parse(text)
    assert SECRET not in str(caught.value)


def test_an_option_value_in_single_quotes_loses_them() -> None:
    change = mcp_edit.parse(f"/mcp add --env TOKEN='{SECRET}' --env 'MODE=a b' --scope 'user' probe node")
    assert change.env == (("TOKEN", SECRET), ("MODE", "a b")) and change.scope == "user"
    web = mcp_edit.parse(f"/mcp add --header 'Authorization: Bearer {SECRET}' web https://x.test/mcp")
    assert web.headers == (("Authorization", f"Bearer {SECRET}"),)


# --- 4. masking: lines from the masked change, the agent's text masked where it enters ------------------------------


def test_secrets_cover_decoded_user_info_header_words_and_json_escapes() -> None:
    change = McpChange("add", "web", url="https://us%40er:p%40ss@x.test/mcp",
                       headers=(("Authorization", "Bearer tok-123"),))
    said = "user us@er, password p@ss, token tok-123 and us%40er:p%40ss"
    masked = mcp_edit.mask_text(said, change)
    assert not any(s in masked for s in ("us@er", "p@ss", "tok-123", "p%40ss"))
    quoted = McpChange("add", "probe", command="x", env=(("K", 'a"b\\c'),))
    assert mcp_edit.mask_text('{"K": "a\\"b\\\\c"}', quoted) == '{"K": "****"}'


def test_a_long_value_typed_as_an_argument_too_is_masked_there_and_a_short_one_is_not() -> None:
    token = "tok-0123456789"
    both = mcp_edit.parse(
        f"/mcp add --env TOKEN={token} --env DEBUG=1 probe1 npx -y pkg@1.2.1 --token={token} {token}")
    shown = mcp_edit.masked(both)
    assert token not in repr(shown)
    assert shown.name == "probe1" and shown.command == "npx"
    assert shown.args == ("-y", "pkg@1.2.1", f"--token={mcp_edit.MASK}", mcp_edit.MASK)  # the short value hides nothing
    assert both.args[-1] == token  # the change itself is whole
    http = mcp_edit.parse(f'/mcp add --header "Authorization: Bearer {token}" probe https://h.example/{token}/mcp')
    assert token not in repr(mcp_edit.masked(http))
    assert mcp_edit.masked(http).url == f"https://h.example/{mcp_edit.MASK}/mcp"
    edge = mcp_edit.parse(f"/mcp add --env K={'a' * (mcp_edit.LONG - 1)} probe npx {'a' * (mcp_edit.LONG - 1)}")
    assert mcp_edit.masked(edge).args == ("a" * (mcp_edit.LONG - 1),)


async def test_a_line_abc_composes_is_not_masked_again(tmp_path: Path) -> None:
    s = McpAgy(tmp_path, {"list": {"out": ""}})
    await _agy_ready(s)
    await s.orch.prepare_mcp_change(McpChange("add", "probe", command="node", env=(("TOKEN", "runs"),)))
    prepared = await _agy_outcome(s)
    assert prepared.lines[0] == f"agy runs: agy mcp add --env TOKEN={mcp_edit.MASK} probe node"
    await s.close()


# --- 5. agy reads its list again at Yes -----------------------------------------------------------------------------


def _replies(s: McpAgy, replies: dict[str, Any]) -> None:
    config = json.loads(s.config.read_text(encoding="utf-8"))
    s.config.write_text(json.dumps({**config, "replies": replies}), encoding="utf-8")


@pytest.mark.parametrize("now, line", [
    ({"out": TABLE}, agy_mod.MCP_CHANGED_SINCE),
    ({"err": "Error: cannot read config\n", "code": 1},
     agy_mod.MCP_RELIST_FAILED.format(why="Error: cannot read config")),
])
async def test_agy_writes_nothing_when_its_list_changed_or_fails_at_yes(tmp_path: Path, now: dict, line: str) -> None:
    s = McpAgy(tmp_path, {"list": {"out": TABLE.replace("probe", "third")}, "add": {"out": ADDED + "\n"}})
    await _agy_ready(s)
    await s.orch.prepare_mcp_change(McpChange("add", "probe", command="node"))
    prepared = await _agy_outcome(s)
    assert prepared.replaces is False
    _replies(s, {"list": now, "add": {"out": ADDED + "\n"}})
    await s.orch.apply_mcp_change(prepared.change_id)
    assert await _agy_outcome(s) == CallFailed(mcp_edit.APPLY, line)
    assert [r["argv"] for r in s.runs()] == [["mcp", "list"], ["mcp", "list"]]
    await s.close()


async def test_agy_goes_on_when_the_question_could_not_tell(tmp_path: Path) -> None:
    s = McpAgy(tmp_path, {"list": {"err": "Error: busy\n", "code": 1}, "add": {"out": ADDED + "\n"}})
    await _agy_ready(s)
    await s.orch.prepare_mcp_change(McpChange("add", "probe", command="node"))
    prepared = await _agy_outcome(s)
    assert prepared.replaces is None
    await s.orch.apply_mcp_change(prepared.change_id)
    assert isinstance(await _agy_outcome(s), McpChanged)
    assert [r["argv"][1] for r in s.runs()] == ["list", "list", "add"]
    await s.close()


# --- 6. no switch while a change is written; a close waits for its command ------------------------------------------


async def test_codex_refuses_a_switch_while_its_write_is_on_its_way(tmp_path: Path) -> None:
    steps = [*start(), *read(), {"dir": "out", "msg": {"id": 901, "method": "config/value/write", "params": {}}}]
    s = Session(tmp_path, steps)
    await s.ready()
    await s.orch.prepare_mcp_change(CODEX_ADD)
    prepared = await _codex_outcome(s)
    await s.orch.apply_mcp_change(prepared.change_id)
    for switch in (s.orch.new_session(), s.orch.open_session("other")):
        with pytest.raises(Busy, match="still waiting"):
            await switch
    await s.close()


async def test_agy_refuses_a_switch_while_its_command_runs(tmp_path: Path) -> None:
    s = McpAgy(tmp_path, {"list": {"out": ""}, "add": {"hang": True}})
    await _agy_ready(s)
    await s.orch.prepare_mcp_change(McpChange("add", "probe", command="node"))
    prepared = await _agy_outcome(s)
    await s.orch.apply_mcp_change(prepared.change_id)
    with pytest.raises(Busy, match="still waiting"):
        await s.orch.new_session()
    await s.close()


async def test_the_screen_shows_the_refusal_of_clear_while_a_change_is_written(_state_dir: Path) -> None:
    app, orch = _make(mcp_hold=True, caps=dataclasses.replace(EDIT, sessions=True))
    async with app.run_test() as pilot:
        await started(pilot, app)
        app.prompt.set_text("/mcp add probe node")
        await pilot.press("enter")
        await wait_until(pilot, lambda: orch.called("prepare_mcp_change"))
        orch.push(McpChangeReady("mcp-1", ("x",)))
        orch.mcp_settled()
        await wait_until(pilot, lambda: app.choice.is_open and app.choice.purpose == MCP_CHANGE)
        await pilot.press("down", "enter")
        await wait_until(pilot, lambda: orch.called("apply_mcp_change"))
        app.prompt.set_text("/clear")
        await pilot.press("enter")
        await wait_until(pilot, lambda: any(mcp_edit.MCP_BUSY in n for n in _notices(app)))


async def test_settle_waits_for_a_cancelled_command_to_end() -> None:
    changes = mcp_edit.Changes(lambda event: None, seconds=30)
    ended = asyncio.Event()

    async def command() -> None:
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            await asyncio.sleep(0.2)  # as `run_side` waits for the killed command to exit
            ended.set()
            raise

    cid = changes.begin_prepare(McpChange("remove", "probe"), "ended")
    changes.attach(cid, asyncio.create_task(command()))
    await asyncio.sleep(0)
    changes.end()
    await changes.settle()
    assert ended.is_set()


async def test_an_agy_command_is_gone_when_session_ended_comes(tmp_path: Path) -> None:
    s = McpAgy(tmp_path, {"list": {"out": ""}, "add": {"hang": True, "child": True}})
    await _agy_ready(s)
    await s.orch.prepare_mcp_change(McpChange("add", "probe", command="node"))
    prepared = await _agy_outcome(s)
    await s.orch.apply_mcp_change(prepared.change_id)
    for _ in range(200):
        if len(s.runs()) == 3:
            break
        await asyncio.sleep(0.05)
    run = s.runs()[2]
    call = s.orch._changes._call
    assert call is not None and call.task is not None
    rest = await s.close()
    assert isinstance(rest[-1], SessionEnded)
    assert call.task.done()  # the close waited for the command's task, and with it the command, to end
    assert not is_pid_alive(run["pid"])  # once, with no wait


# --- 7. Codex reads no status after the write -----------------------------------------------------------------------


async def test_codex_says_it_reloaded_and_asks_for_no_status(tmp_path: Path) -> None:
    from test_chat_codex_mcp import reload

    s = Session(tmp_path, [*start(), *read(), *write(), *reload()])
    await s.ready()
    await s.orch.prepare_mcp_change(CODEX_ADD)
    prepared = await _codex_outcome(s)
    await s.orch.apply_mcp_change(prepared.change_id)
    done = await _codex_outcome(s)
    assert done.lines[-1] == codex_mod.MCP_RELOADED
    await asyncio.sleep(0.3)  # anything written after the outcome would be logged by now
    assert [m.get("method") for m in s.written()][-1] == "config/mcpServer/reload"
    await s.close()


# --- 8. the wire log ------------------------------------------------------------------------------------------------


def test_codexs_wire_log_keeps_only_the_code_of_an_error_to_a_config_call() -> None:
    logged: list[tuple[str, Any]] = []
    log = codex_mod._hiding_config(lambda direction, msg: logged.append((direction, msg)))
    error = {"code": -32600, "message": f"bad value TOKEN={SECRET}", "data": {"value": {"env": {"TOKEN": SECRET}}}}
    reply = {"id": 7, "error": error}
    log("out", {"id": 7, "method": "config/value/write",
                "params": {"keyPath": "mcp_servers.p", "value": {"k": SECRET}}})
    log("in", reply)
    log("out", {"id": 8, "method": "config/read", "params": {"includeLayers": True}})
    log("in", {"id": 8, "error": dict(error)})
    log("out", {"id": 9, "method": "thread/start", "params": {}})
    log("in", {"id": 9, "error": {"code": 1, "message": "kept", "data": "kept too"}})
    assert SECRET not in json.dumps(logged)
    assert logged[1][1]["error"] == {"code": -32600, "message": codex_mod.WIRE_HIDDEN}
    assert logged[3][1]["error"] == {"code": -32600, "message": codex_mod.WIRE_HIDDEN}
    assert logged[5][1]["error"] == {"code": 1, "message": "kept", "data": "kept too"}  # another call's: as it came
    assert reply["error"] is error and error["data"]["value"]["env"]["TOKEN"] == SECRET  # the message is not changed


def test_claudes_wire_log_hides_the_error_of_the_status_reply_too() -> None:
    obj = {"type": "control_response",
           "response": {"request_id": "r1", "subtype": "error", "error": f"no: {SECRET}"}}
    hidden = claude_mod._hide_reply(obj)
    assert SECRET not in json.dumps(hidden) and hidden["response"]["error"] == claude_mod.WIRE_HIDDEN
    assert hidden["response"]["request_id"] == "r1" and obj["response"]["error"] == f"no: {SECRET}"


async def test_codexs_wire_log_never_holds_the_config_or_the_value_written(tmp_path: Path) -> None:
    from test_chat_codex_mcp import reload

    s = Session(tmp_path, [*start(), *read({"old": {"command": "x", "env": {"K": "other-secret"}}}), *write(),
                           *reload()])
    await s.ready()
    await s.orch.prepare_mcp_change(CODEX_ADD)
    prepared = await _codex_outcome(s)
    await s.orch.apply_mcp_change(prepared.change_id)
    await _codex_outcome(s)
    logged = json.dumps(s.wire)
    assert "s3cret" not in logged and "other-secret" not in logged
    assert codex_mod.WIRE_HIDDEN in logged
    assert s.params("config/value/write")[0]["value"]["env"] == {"TOKEN": dict(CODEX_ADD.env)["TOKEN"]}  # sent whole
    await s.close()


async def test_claudes_wire_log_never_holds_the_servers_listed(tmp_path: Path) -> None:
    wire: list[tuple[str, Any]] = []
    s = McpSession(tmp_path, _status("listed-server-name"), wire_log=lambda d, o: wire.append((d, o)))
    await _claude_ready(s)
    ready = await _claude_prepared(s, McpChange("add", "probe", command="node"))
    assert ready.replaces is False
    logged = json.dumps(wire)
    assert "listed-server-name" not in logged and claude_mod.WIRE_HIDDEN in logged
    await s.close()


# --- 9. Claude Code: a name in the session's list may be of another scope -------------------------------------------


async def test_claude_asks_and_says_it_cannot_tell_the_scope(tmp_path: Path) -> None:
    s = McpSession(tmp_path, _status("probe"), {"add-json": {"out": "Added stdio MCP server probe to user config\n"}})
    await _claude_ready(s)
    ready = await _claude_prepared(s, McpChange("add", "probe", command="node", scope="project"))
    assert ready.replaces is None and ready.lines[-1] == claude_mod.MCP_IN_SESSION.format(name="probe")
    assert not hasattr(claude_mod, "MCP_EXISTS")
    await s.close()


# --- 10. the question ----------------------------------------------------------------------------------------------


LONG = "n" * 64
LINES = tuple(f"line {i}: what the agent would do, said at some length so it wraps on a narrow window" for i in range(8))


async def test_up_on_no_stays_on_no(_state_dir: Path) -> None:
    app, orch = _make(mcp_lines=LINES)
    async with app.run_test() as pilot:
        await started(pilot, app)
        app.prompt.set_text("/mcp add probe node")
        await pilot.press("enter")
        await wait_until(pilot, lambda: app.choice.is_open and app.choice.purpose == MCP_CHANGE)
        await pilot.press("up")
        assert app.choice.selected == 0
        await pilot.press("down", "down")
        assert app.choice.selected == 1


@pytest.mark.parametrize("size", [(80, 24), (60, 15), (40, 10)])
async def test_the_question_is_a_row_and_the_box_never_covers_the_screen(_state_dir: Path,
                                                                         size: tuple[int, int]) -> None:
    app, orch = _make(mcp_lines=LINES, mcp_replaces=True)
    async with app.run_test(size=size) as pilot:
        await started(pilot, app)
        app.prompt.set_text(f"/mcp add {LONG} node")
        await pilot.press("enter")
        await wait_until(pilot, lambda: app.choice.is_open and app.choice.purpose == MCP_CHANGE)
        await pilot.pause()
        row = rows(app, NoticeRow)[-1]
        text = plain(row)
        assert all(line in text for line in (*LINES, LONG, "Replaces the server of that name."))
        assert row.parent is not None and app.transcript in row.ancestors
        assert app.choice.title == MCP_ADD_ASK and not app.choice.note
        assert 0 < app.choice.region.height < size[1]
        assert app.transcript.region.height > 0
        app.transcript.scroll_to_widget(row, animate=False)
        await pilot.pause()
        assert row.region.height > 0


# --- 11. an agent's text is cut ------------------------------------------------------------------------------------


def test_an_agents_text_is_masked_then_cut() -> None:
    change = McpChange("add", "probe", command="node", env=(("TOKEN", SECRET),))
    said = "x" * 295 + SECRET + "y" * 400
    line = mcp_edit.agent_text(said, change)
    assert len(line) == mcp_edit.CAP and line.endswith("...") and SECRET[:2] not in line


async def test_a_long_refusal_of_codex_is_cut_in_its_line(tmp_path: Path) -> None:
    message = "bad " + "z" * 1000
    s = Session(tmp_path, [*start(), *read(), *write(error={"code": -32600, "message": message})])
    await s.ready()
    await s.orch.prepare_mcp_change(CODEX_ADD)
    prepared = await _codex_outcome(s)
    await s.orch.apply_mcp_change(prepared.change_id)
    failed = await _codex_outcome(s)
    assert failed == CallFailed(mcp_edit.APPLY, codex_mod.MCP_WRITE_REFUSED.format(
        message=message[:mcp_edit.CAP - 3] + "..."))
    await s.close()

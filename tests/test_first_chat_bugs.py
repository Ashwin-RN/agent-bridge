"""The bugs the first chat in abc found (abc-notes `look/BUGS-FROM-FIRST-CHAT.md`), one test each: each runs the code
on the inputs that broke it, and on many more made in a loop."""

from __future__ import annotations

import copy
import json
import math
import random
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from toolsvc_client import project, text, tools_server

WINDOWS = sys.platform == "win32"


# --- 1. a 15-hour window is not the 5-hour window ----------------------------------------------------------------

def test_a_window_counts_as_the_5_hour_or_the_week_by_its_whole_length() -> None:
    from agent_bridge.backends.codex import parse_codex_rate_limits
    from agent_bridge.quota import _window_duration_seconds

    reset = int((datetime.now(timezone.utc) + timedelta(minutes=30)).timestamp())
    for hours in range(1, 24 * 9):
        reading = parse_codex_rate_limits({"rateLimits": {"primary": {
            "usedPercent": 10, "windowDurationMins": hours * 60, "resetsAt": reset}}})
        kind = reading["windows"][0]["window_kind"]
        assert (kind == "5h") == (hours <= 6), (hours, kind)
        assert (kind == "weekly") == (hours >= 6 * 24), (hours, kind)
    for n in range(10, 100):
        assert _window_duration_seconds(f"{n}-hour window") != 5 * 3600, n


# --- 2. a deny rule of a root denies everything under it, on Windows too ------------------------------------------

async def test_a_deny_rule_of_a_root_denies_every_read_under_it_and_never_fails_open(tmp_path: Path) -> None:
    root, state = project(tmp_path)
    (root / "a.txt").write_text("plain-text\n", encoding="utf-8")
    state.mkdir(parents=True)
    deny = state / "deny.json"
    drive = root.as_posix()[:2] if WINDOWS else ""
    other = ("Q:" if drive.upper() != "Q:" else "R:") if WINDOWS else None
    # each rule as abc writes it, with and without the trailing slash, and with Windows' own separator
    rules = [[f"{drive}/"], [drive or "/"], ["/"]] + ([[f"{drive}\\"]] if WINDOWS else [])
    deny.write_text("[]", encoding="utf-8")
    async with tools_server(root, state, extra={"ABC_TOOLS_DENY_FILE": str(deny)}) as client:  # read at each call
        for rule in rules:
            deny.write_text(json.dumps(rule), encoding="utf-8")
            out = text(await client.call_tool("inspect", {"requests": [{"path": "a.txt"}, {"path": "."}]}))
            batch = text(await client.call_tool("batch", {"steps": [{"inspect": {"path": "a.txt"}}]}))
            assert "plain-text" not in out and "plain-text" not in batch, rule
            assert "the user's own permission rules deny reading this path" in out, (rule, out)
        if other is not None:  # another drive's root denies nothing here, and refuses nothing else
            deny.write_text(json.dumps([f"{other}/"]), encoding="utf-8")
            out = text(await client.call_tool("inspect", {"requests": [{"path": "a.txt"}]}))
            assert "1: plain-text" in out, out


# --- 3. a password with a `/` in it never shows -------------------------------------------------------------------

def test_a_url_shown_by_doctor_never_holds_its_user_or_password() -> None:
    from agent_bridge.chat import doctor

    rng = random.Random(3)
    for n in range(2000):
        user = "u" + "".join(rng.choice("abcxyz") for _ in range(rng.randint(3, 8)))
        password = "".join(rng.choice("abc123/?#") for _ in range(rng.randint(1, 10))) + "Z9"
        path = rng.choice(["", "/", "/v1/x", "/a/b.git"])
        url = f"https://{user}:{password}@host{n}.example{path}"
        for shown in (doctor.safe_url(url), doctor.safe_origin(url)):
            assert user not in shown and password not in shown, (url, shown)
            assert shown == "(not a URL)" or f"host{n}.example" in shown, (url, shown)
    for cut in "/?#":
        assert doctor.safe_url(f"https://user:12{cut}secret@host/x") == "https://host/x"


# --- 4. an event whose kind is a list or an object --------------------------------------------------------------

_CODEX = [
    {"type": "thread.started", "thread_id": "t"},
    {"type": "item.completed", "item": {"type": "agent_message", "id": "i", "text": "hi"}},
    {"type": "item.started", "item": {"type": "command_execution", "id": "i", "command": "ls"}},
    {"type": "turn.completed", "usage": {"input_tokens": 1}},
    {"type": "turn.failed", "error": {"message": "m"}},
]
_CLAUDE = [
    {"type": "system", "subtype": "task_started", "task_id": "t", "description": "d"},
    {"type": "stream_event", "event": {"type": "message_start", "message": {"id": "m"}}},
    {"type": "stream_event", "event": {"type": "content_block_delta", "index": 0,
                                       "delta": {"type": "text_delta", "text": "x"}}},
    {"type": "assistant", "message": {"id": "m", "content": [{"type": "text", "text": "x"}]}},
    {"type": "result", "subtype": "success", "result": "x"},
]
_AGY = [
    {"event": "init", "conversation_id": "c"},
    {"event": "step_update", "step_update": {"step_type": "agent_response", "state": "DONE", "step_index": 1,
                                             "text_delta": "x"}},
]
_APP_ITEMS = [
    {"type": "agentMessage", "id": "i", "text": "x"},
    {"type": "commandExecution", "id": "i", "command": "ls", "status": "inProgress"},
    {"type": "userMessage", "id": "i", "content": [{"type": "text", "text": "x"}, {"type": "localImage"}]},
]


def _with_each_value_replaced(obj: object, by: object) -> list[object]:
    """`obj` once for each value in it (at any depth), that value replaced by `by`."""
    out: list[object] = []

    def walk(node: object, path: tuple[object, ...]) -> None:
        items = node.items() if isinstance(node, dict) else enumerate(node) if isinstance(node, list) else ()
        for key, value in items:
            changed = copy.deepcopy(obj)
            place = changed
            for step in path:
                place = place[step]  # type: ignore[index]
            place[key] = copy.deepcopy(by)  # type: ignore[index]
            out.append(changed)
            walk(value, (*path, key))

    walk(obj, ())
    return out


def test_no_reader_of_the_agents_lines_raises_on_a_kind_that_is_a_list_or_an_object() -> None:
    from agent_bridge.backends.codex import parse_codex_jsonl_events
    from agent_bridge.chat.codex import item_events
    from agent_bridge.chat.codex_history import history_event
    from agent_bridge.stream_events import StreamParser

    for by in ([], {}, ["item.completed"], {"a": 1}):
        for sample in _CODEX:
            for changed in _with_each_value_replaced(sample, by):
                line = json.dumps(changed)
                StreamParser("codex").feed(line)
                parse_codex_jsonl_events([line])
        for sample in _CLAUDE:
            for changed in _with_each_value_replaced(sample, by):
                parser = StreamParser("claude")
                parser.feed(json.dumps(_CLAUDE[1]))
                parser.feed(json.dumps(changed))
        for sample in _AGY:
            for changed in _with_each_value_replaced(sample, by):
                StreamParser("agy").feed(json.dumps(changed))
        for sample in _APP_ITEMS:
            for changed in _with_each_value_replaced(sample, by):
                item_events("item/completed", changed)  # type: ignore[arg-type]
                history_event({"data": [{"id": "t", "status": "completed", "items": [changed]}]})
    # a kind that is not text is an unknown kind, said as one
    events = StreamParser("codex").feed(json.dumps({"type": ["turn.failed"]}))
    assert [event.kind for event in events] == ["notice"]


# --- 5. no escape survives strip_ansi ----------------------------------------------------------------------------

def test_strip_ansi_leaves_no_escape_or_carriage_return_however_the_pieces_fall() -> None:
    from agent_bridge.chat.rpc import strip_ansi

    assert strip_ansi("x\x1b\x1b[0m[31my") == "x[31my"
    assert strip_ansi("\x1b[1;31mred\x1b[0m \x9b32mgreen\x9b0m") == "red green"
    assert strip_ansi("\x1b]8;;https://a.example\x1b\\link\x1b]8;;\x07 \x1b(Bok") == "link ok"
    assert strip_ansi("10%\r50%\r\x1b[Kdone\r\nnext\ttab\r\n") == "done\nnext\ttab\n"
    assert strip_ansi("a\x1b]0;a title never ended\nnext \x90unended\nlast") == "a\nnext \nlast"
    pieces = ["\x1b", "\x9b", "\x9d", "\x9c", "\x90", "[", "]", "(", "\\", "\x07", "0", "3", "1", ";", "m", "K",
              "P", "x", "y", "\r", "\n", "\t", "\x08", "\x7f", "é"]
    rng = random.Random(5)
    for _ in range(20000):
        shown = strip_ansi("".join(rng.choice(pieces) for _ in range(rng.randint(0, 16))))
        assert not re.search(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]", shown), repr(shown)


# --- 6. a register that is refused keeps the backend it would have replaced --------------------------------------

def test_a_refused_register_with_replace_leaves_the_old_backend_in_place() -> None:
    from agent_bridge.backends.codex import CodexAdapter
    from agent_bridge.backends.registry import BackendRegistry

    def adapter(name: str, aliases: tuple[str, ...]) -> CodexAdapter:
        return type(f"Adapter_{name}", (CodexAdapter,), {"name": name, "aliases": aliases})()

    registry = BackendRegistry()
    first, other = adapter("alpha", ("a1",)), adapter("beta", ("b1",))
    registry.register(first)
    registry.register(other)
    with pytest.raises(ValueError, match="conflicts"):
        registry.register(adapter("alpha", ("b1",)), replace=True)
    assert registry.get("alpha") is first and registry.get("a1") is first
    assert registry.get("beta") is other and registry.backend_names() == ("alpha", "beta")


# --- 7. a model of another family or provider comes with a notice ------------------------------------------------

def test_a_model_of_another_family_or_provider_is_never_picked_without_a_notice() -> None:
    from agent_bridge.model_resolver import _select_from_catalog, parse_agy_model_id

    asked = ["neon", "neon-lite", "neon-low", "carbon", "hydrogen-high", "flash", "gemini-neon-lite"]
    ids = ["gemini-4-neon-high", "gemini-4-neon-lite-high", "claude-neon-4-high", "gemini-4-carbon-high",
           "gemini-3.8-flash-low"]
    catalogs = [[ids[i], ids[j]] for i in range(len(ids)) for j in range(i, len(ids))]
    for request in asked:
        for picked in catalogs:  # one model (twice) or two
            got = _select_from_catalog(request, [{"id": m} for m in picked], allow_cross_pool_fallback=True)
            assert got is not None
            model = parse_agy_model_id(got.resolved or "")
            wanted = request.removesuffix("-high").removesuffix("-low").removeprefix("gemini-")
            if model.family != wanted or model.provider != "gemini":
                assert got.notice, (request, picked, got)


# --- 8. a figure that is not finite --------------------------------------------------------------------------------

def test_usage_and_durations_that_are_not_finite_raise_nothing(tmp_path: Path) -> None:
    import os

    from agent_bridge.backends.base import to_int
    from agent_bridge.backends.codex import normalize_codex_usage
    from agent_bridge.models import JobRecord
    from agent_bridge.status_text import format_duration
    from agent_bridge.storage import BridgeStore

    usage = json.loads('{"input_tokens": 1e400, "output_tokens": NaN, "total_tokens": -1e400}')
    normalized, _ = normalize_codex_usage(usage)
    assert normalized is not None and normalized["input_tokens"] == normalized["output_tokens"] == 0
    store = BridgeStore(tmp_path / "state")
    store.register_owner("owner", os.getpid())
    job = JobRecord(job_id="j1", owner_id="owner", backend="codex", cwd=str(tmp_path), mode="read_only",
                    requested_model=None, model=None, prompt_preview="test", status="running",
                    last_activity="running", provider_invoked=True)
    store.insert_job(job)
    store.record_attempt_usage(job, {"usage": usage, "status": "failed"}, attempt_number=1)
    with store._tx(write=False) as cur:
        row = cur.execute("SELECT input_tokens, output_tokens, total_tokens FROM usage_events WHERE job_id = 'j1'"
                          ).fetchone()
    assert tuple(row) == (None, None, None)
    for value in (math.nan, math.inf, -math.inf):
        assert to_int({"k": value}, "k") == 0
        assert format_duration(value) == ""
    assert to_int({"k": 7.9}, "k") == 7 and format_duration(130.0) == "2m10s"


# --- 9. a search text with `\r` ------------------------------------------------------------------------------------

def test_both_fixed_text_searches_find_the_same_lines_whatever_the_line_endings() -> None:
    from agent_bridge.toolsvc.text import Matcher, iter_lines

    rng = random.Random(9)
    for _ in range(20000):
        body = "".join(rng.choice("ab\r\n") for _ in range(rng.randint(0, 14)))
        needle = "".join(rng.choice("ab\r") for _ in range(rng.randint(1, 3)))
        by_lines, whole = Matcher(needle, False, None), Matcher(needle, False, None)
        found = by_lines.scan(iter_lines(body), 50, time.monotonic() + 5)
        assert whole.scan_text(body, 50, time.monotonic() + 5) == found, (body, needle)
        assert whole.columns == by_lines.columns, (body, needle)


# --- 10. a line of context is not a match -------------------------------------------------------------------------

def test_lines_of_context_never_carry_the_match_mark_however_little_room() -> None:
    from agent_bridge.toolsvc.text import blocks

    lines = [f"line {n} " + "w" * (n * 7 % 50) for n in range(1, 40)]
    for room in range(10, 400, 7):
        for width in (None, 40, 80, 120):
            hits = [5, 6, 20]
            out = blocks(lines, hits, 2, width=width, room=room, columns={5: 3, 6: 1, 20: 9})
            for row in out:
                number = re.match(r"(\d+)([:-]) ", row)
                if number:
                    assert (number.group(2) == ":") == (int(number.group(1)) in hits), (room, width, row)
                noted = re.match(r"\[line (\d+): match", row)
                if noted:
                    assert int(noted.group(1)) in hits, (room, width, row)


# --- 12. the minor ones -------------------------------------------------------------------------------------------

def test_a_secrets_file_named_with_a_dot_folder_after_it_is_still_a_secrets_file() -> None:
    from agent_bridge.chat.record import secret_path

    for given in (".env/.", ".env/./", "x/../.env", "./.env/.", "src\\..\\.env", '".env/."'):
        assert secret_path(given), given
    for given in ("src/app.py", "notes/.", "README.md"):
        assert not secret_path(given), given


def test_taking_image_marks_out_leaves_none_however_they_nest() -> None:
    from agent_bridge.chat.images import mark, numbers_in, without_marks

    rng = random.Random(12)
    pieces = [mark(1), mark(2), "[Image ", "#3]", "#", "]", "[", "x ", " "]
    for _ in range(5000):
        given = "".join(rng.choice(pieces) for _ in range(rng.randint(0, 8)))
        once = without_marks(given)
        assert numbers_in(once) == [] and without_marks(once) == once, (given, once)


def test_digits_that_are_not_0_to_9_are_refused_not_raised(monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_bridge import status_cmd
    from agent_bridge.nesting import parse_etime

    for odd in ("²", "٣", "①", "１"):  # superscript two, Arabic-Indic three, circled one, wide one
        assert parse_etime(f"{odd}:00") is None
        assert parse_etime(f"{odd}-01:00:00") is None
        monkeypatch.setenv("COLUMNS", odd)
        status_cmd._table_width(None)
    assert parse_etime("1-01:02:03") == 90123.0
    monkeypatch.setenv("COLUMNS", "88")
    assert status_cmd._table_width(None) == 88

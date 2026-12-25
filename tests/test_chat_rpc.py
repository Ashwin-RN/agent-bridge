"""The JSON-RPC peer under the chat adapters, played against `tests/rpc_standin.py`. No real CLI is started.

Every message here is synthetic: the peer knows nothing of Codex or agy, so neither do these tests.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from agent_bridge.chat.rpc import Reply, RpcClosed, RpcError, RpcPeer, RpcStartError
from agent_bridge.process_control import is_pid_alive

STANDIN = Path(__file__).parent / "rpc_standin.py"
WAIT = 15.0


class Play:
    """One peer driving the stand-in through a list of fixture steps, with every callback recorded."""

    def __init__(self, tmp_path: Path, steps: list[dict[str, Any]], name: str = "play", **kwargs: Any) -> None:
        self.dir = tmp_path / name
        self.dir.mkdir()
        self.fixture = self.dir / "fixture.jsonl"
        self.fixture.write_text("".join(json.dumps(s, ensure_ascii=False) + "\n" for s in steps), encoding="utf-8")
        self.log = self.dir / "standin.log"
        self.notes: list[tuple[str, Any]] = []
        self.unreadable: list[tuple[str, str]] = []
        self.exits: list[tuple[int | None, str]] = []
        self.wire: list[tuple[str, dict[str, Any]]] = []
        kwargs.setdefault("on_notification", self._note)
        kwargs.setdefault("on_unreadable", lambda text, why: self.unreadable.append((text, why)))
        kwargs.setdefault("on_exit", lambda code, tail: self.exits.append((code, tail)))
        kwargs.setdefault("wire_log", lambda direction, obj: self.wire.append((direction, obj)))
        self.peer = RpcPeer(name="stand-in", **kwargs)

    async def _note(self, method: str, params: Any) -> None:
        self.notes.append((method, params))

    async def start(self) -> None:
        argv = [sys.executable, str(STANDIN), str(self.fixture), str(self.log), "--flag"]
        await self.peer.start(argv, cwd=str(self.dir), env=dict(os.environ))

    def records(self, kind: str) -> list[dict[str, Any]]:
        if not self.log.exists():
            return []
        rows = [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines() if line.strip()]
        return [r for r in rows if r["k"] == kind]

    def received(self) -> list[dict[str, Any]]:
        return [r["msg"] for r in self.records("recv")]


async def until(pred: Callable[[], bool], timeout: float = WAIT) -> None:
    """Waits for a condition, and fails the test when it does not hold by the deadline."""
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not pred():
        if loop.time() > end:
            raise AssertionError("the condition did not hold in time")
        await asyncio.sleep(0.01)


async def result(future: asyncio.Future[Any]) -> Any:
    return await asyncio.wait_for(future, WAIT)


def _out(msg: dict[str, Any]) -> dict[str, Any]:
    return {"dir": "out", "msg": msg}


def _in(msg: dict[str, Any]) -> dict[str, Any]:
    return {"dir": "in", "msg": msg}


# --- the peer -------------------------------------------------------------------------------------


async def test_request_gets_its_result_and_writes_the_jsonrpc_field_only_when_asked(tmp_path: Path) -> None:
    steps = [
        _out({"id": 1, "method": "ping", "params": {"a": 1}}),
        _in({"id": 1, "result": {"pong": True}}),
        _out({"id": 2, "method": "bare"}),
        _in({"id": 2, "result": "ok"}),
    ]
    for flag in (False, True):
        play = Play(tmp_path, steps, name=f"flag-{flag}", jsonrpc_field=flag)
        await play.start()
        assert await result(play.peer.request("ping", {"a": 1})) == {"pong": True}
        assert await result(play.peer.request("bare")) == "ok"
        await until(lambda: len(play.received()) == 2)
        first, second = play.received()
        extra = {"jsonrpc": "2.0"} if flag else {}
        assert first == {**extra, "id": 1, "method": "ping", "params": {"a": 1}}
        assert second == {**extra, "id": 2, "method": "bare"}
        assert play.records("mismatch") == []
        await play.peer.close()


async def test_half_a_character_goes_out_as_a_question_mark_and_the_peer_goes_on(tmp_path: Path) -> None:
    play = Play(tmp_path, [_out({"id": 1, "method": "say", "params": {"text": "a?b"}}), _in({"id": 1, "result": "ok"})])
    await play.start()
    assert await result(play.peer.request("say", {"text": "a\ud800b"})) == "ok"
    await play.peer.close()


async def test_an_error_reply_fails_the_future_with_rpc_error(tmp_path: Path) -> None:
    play = Play(tmp_path, [
        _out({"id": 1, "method": "ping"}),
        _in({"id": 1, "error": {"code": -32000, "message": "nope", "data": {"why": "testing"}}}),
    ])
    await play.start()
    with pytest.raises(RpcError) as caught:
        await result(play.peer.request("ping"))
    assert (caught.value.code, caught.value.message, caught.value.data) == (-32000, "nope", {"why": "testing"})
    await play.peer.close()


async def test_notifications_are_awaited_in_wire_order(tmp_path: Path) -> None:
    delays = {"thing/a": 0.15, "thing/b": 0.05, "thing/c": 0.0}
    seen: list[tuple[str, Any]] = []

    async def slow(method: str, params: Any) -> None:
        await asyncio.sleep(delays[method])
        seen.append((method, params))

    play = Play(tmp_path, [_in({"method": m, "params": {"n": n}}) for n, m in enumerate(delays)],
                on_notification=slow)
    await play.start()
    await until(lambda: len(seen) == 3)
    assert seen == [("thing/a", {"n": 0}), ("thing/b", {"n": 1}), ("thing/c", {"n": 2})]
    await play.peer.close()


async def test_server_requests_are_answered_later_with_the_id_as_received(tmp_path: Path) -> None:
    asked: list[tuple[Any, str, Any]] = []

    async def on_request(request_id: Any, method: str, params: Any) -> None:
        asked.append((request_id, method, params))  # answered later, not here

    play = Play(tmp_path, [
        _in({"id": 0, "method": "ask/approval", "params": {"what": "zero"}}),
        _in({"id": "s-1", "method": "ask/approval", "params": {"what": "string"}}),
        _out({"id": 0, "result": {"ok": True}}),
        _out({"id": "s-1", "result": {"ok": False}}),
    ], on_request=on_request)
    await play.start()
    await until(lambda: len(asked) == 2)
    assert asked == [(0, "ask/approval", {"what": "zero"}), ("s-1", "ask/approval", {"what": "string"})]
    assert type(asked[0][0]) is int
    assert play.notes == []
    await play.peer.respond("s-1", {"ok": False})
    await play.peer.respond(0, {"ok": True})
    await until(lambda: len(play.received()) == 2)
    got = play.received()
    assert got == [{"id": "s-1", "result": {"ok": False}}, {"id": 0, "result": {"ok": True}}]
    assert type(got[1]["id"]) is int
    assert play.records("mismatch") == []
    await play.peer.close()


async def test_a_server_request_nobody_handles_is_refused_at_once(tmp_path: Path) -> None:
    async def raising(request_id: Any, method: str, params: Any) -> None:
        raise ValueError("cannot")

    for name, handler in (("none", None), ("raises", raising)):
        play = Play(tmp_path, [
            _in({"id": 5, "method": "ask/unknown"}),
            _out({"id": 5, "error": {"code": -32601, "message": "any"}}),
            _in({"method": "thing/changed", "params": {"after": True}}),
        ], name=name, on_request=handler)
        await play.start()
        await until(lambda: len(play.received()) == 1 and len(play.notes) == 1)
        refusal = play.received()[0]
        assert refusal["id"] == 5 and refusal["error"]["code"] == -32601 and refusal["error"]["message"]
        assert "result" not in refusal
        assert play.notes == [("thing/changed", {"after": True})]
        await play.peer.close()


async def test_replies_notifications_and_requests_share_one_dispatch_path_in_wire_order(tmp_path: Path) -> None:
    order: list[str] = []

    async def note(method: str, params: Any) -> None:
        order.append(f"note {method}")

    async def on_reply_one(reply: Reply) -> None:
        await asyncio.sleep(0.1)  # the next line must still wait for this
        order.append(f"reply one {reply.result}")

    def on_reply_two(reply: Reply) -> None:
        order.append(f"reply two {reply.result}")

    play = Play(tmp_path, [
        _out({"id": 1, "method": "first"}),
        {"dir": "raw", "line": json.dumps({"id": 1, "result": "r1"}) + "\n" + json.dumps({"method": "after"})},
        _out({"id": 2, "method": "second"}),
        _in({"method": "before"}),
        _in({"id": 2, "result": "r2"}),
    ], on_notification=note)
    await play.start()

    async def awaiter(future: asyncio.Future[Any], label: str) -> None:
        await future
        order.append(label)

    one = asyncio.create_task(awaiter(play.peer.request("first", on_reply=on_reply_one), "awaited one"))
    await until(lambda: "note after" in order)
    two = asyncio.create_task(awaiter(play.peer.request("second", on_reply=on_reply_two), "awaited two"))
    await asyncio.wait_for(asyncio.gather(one, two), WAIT)
    assert order.index("reply one r1") < order.index("note after")
    assert order.index("reply one r1") < order.index("awaited one")
    assert order.index("note before") < order.index("reply two r2") < order.index("awaited two")
    await play.peer.close()


async def test_a_request_has_no_timeout_and_stays_pending_while_others_finish(tmp_path: Path) -> None:
    play = Play(tmp_path, [
        _out({"id": 1, "method": "long"}),
        _out({"id": 2, "method": "short"}),
        _in({"id": 2, "result": "short done"}),
        {"dir": "sleep", "s": 1.5},
        _in({"id": 1, "result": "long done"}),
    ])
    await play.start()
    long = play.peer.request("long")
    short = play.peer.request("short")
    assert await result(short) == "short done"
    assert not long.done()
    assert await result(long) == "long done"
    await play.peer.close()


async def test_unreadable_lines_are_reported_and_reading_goes_on(tmp_path: Path) -> None:
    play = Play(tmp_path, [
        {"dir": "raw", "line": "this is not json"},
        {"dir": "raw", "line": "[1, 2, 3]"},
        _in({"something": "else"}),
        _in({"method": "thing/changed"}),
    ])
    await play.start()
    await until(lambda: len(play.notes) == 1)
    assert [text for text, _ in play.unreadable] == ["this is not json", "[1, 2, 3]", '{"something": "else"}']
    assert all(why for _, why in play.unreadable)
    assert play.notes == [("thing/changed", None)]
    await play.peer.close()


async def test_a_one_mebibyte_line_is_read_whole(tmp_path: Path) -> None:
    blob = "x" * (1 << 20)
    play = Play(tmp_path, [_in({"method": "thing/big", "params": {"blob": blob}}), _in({"method": "thing/after"})])
    await play.start()
    await until(lambda: len(play.notes) == 2)
    assert play.notes[0] == ("thing/big", {"blob": blob})
    assert play.unreadable == []
    await play.peer.close()


async def test_a_reply_line_of_two_megabytes_is_read_whole(tmp_path: Path) -> None:
    """A reopened session's history comes as one reply line, and a page of full turns can be large: the reader
    reads in chunks with no limit on a line."""
    page = {"data": [{"id": f"turn-{n}", "items": [{"type": "agentMessage", "text": "y" * 4096}] * 25}
                     for n in range(20)], "nextCursor": None}
    play = Play(tmp_path, [_out({"id": 1, "method": "thread/turns/list", "params": {}}), _in({"id": 1, "result": page})])
    await play.start()
    assert len(json.dumps(page)) > 2_000_000
    assert await result(play.peer.request("thread/turns/list", {})) == page
    assert play.unreadable == []
    await play.peer.close()


async def test_lines_that_come_in_pieces_are_read_whole_and_so_is_a_last_one_without_its_newline(tmp_path: Path) -> None:
    lines = [json.dumps({"method": f"m{n}", "params": "é" * 60_000}, ensure_ascii=False).encode("utf-8") for n in range(4)]
    wire = tmp_path / "wire"
    wire.write_bytes(b"\n".join([lines[0], b"", lines[1], b"  ", *lines[2:]]))
    sends = ("import sys, time\n"
             "text = open(sys.argv[1], 'rb').read()\n"
             "for start in range(0, len(text), 33_333):\n"  # through characters, and newlines anywhere in a piece
             "    sys.stdout.buffer.write(text[start:start + 33_333]); sys.stdout.flush(); time.sleep(0.005)\n")
    notes: list[tuple[str, Any]] = []

    async def note(method: str, params: Any) -> None:
        notes.append((method, params))

    left = asyncio.Event()
    peer = RpcPeer(name="pieces", on_notification=note, on_exit=lambda code, tail: left.set())
    await peer.start([sys.executable, "-c", sends, str(wire)], cwd=str(tmp_path), env=dict(os.environ))
    await asyncio.wait_for(left.wait(), WAIT)
    await peer.close()
    assert notes == [(f"m{n}", "é" * 60_000) for n in range(4)]


async def test_non_ascii_text_round_trips_unchanged(tmp_path: Path) -> None:
    text = "I’ll café 日本"
    play = Play(tmp_path, [
        _out({"id": 1, "method": "echo", "params": {"text": text}}),
        _in({"id": 1, "result": {"text": text}}),
        _in({"method": "thing/said", "params": {"text": text}}),
    ])
    await play.start()
    assert await result(play.peer.request("echo", {"text": text})) == {"text": text}
    await until(lambda: len(play.notes) == 1)
    assert play.notes == [("thing/said", {"text": text})]
    assert play.received() == [{"id": 1, "method": "echo", "params": {"text": text}}]
    await play.peer.close()


async def test_an_exit_fails_pending_requests_and_calls_on_exit_once_after_the_reader_drains(tmp_path: Path) -> None:
    order: list[str] = []

    async def note(method: str, params: Any) -> None:
        await asyncio.sleep(0.2)
        order.append(f"note {method}")

    def on_exit(code: int | None, tail: str) -> None:
        order.append("exit")
        exits.append((code, tail))

    exits: list[tuple[int | None, str]] = []
    stderr = [{"dir": "stderr", "line": f"line {n}"} for n in range(24)]
    play = Play(tmp_path, [
        _out({"id": 1, "method": "slow"}),
        *stderr,
        {"dir": "stderr", "line": "\x1b[31mERROR\x1b[0m boom"},
        _in({"method": "last/words"}),
        {"dir": "exit", "code": 3},
    ], on_notification=note, on_exit=on_exit)
    await play.start()
    pending = play.peer.request("slow")
    with pytest.raises(RpcClosed):
        await result(pending)
    await until(lambda: len(exits) == 1)
    assert order == ["note last/words", "exit"]
    code, tail = exits[0]
    assert code == 3
    assert tail == " | ".join([f"line {n}" for n in range(5, 24)] + ["ERROR boom"])
    assert not play.peer.running
    with pytest.raises(RpcClosed):
        await result(play.peer.request("again"))
    await play.peer.close()
    assert len(exits) == 1


async def test_lines_written_before_an_exit_are_all_handled_and_none_after_on_exit(tmp_path: Path) -> None:
    order: list[str] = []

    async def note(method: str, params: Any) -> None:
        await asyncio.sleep(0.5)  # four of these take longer than a short wait for the reader would allow
        order.append(method)

    play = Play(tmp_path, [
        *[_in({"method": f"note/{n}"}) for n in range(4)],
        {"dir": "exit", "code": 0},
    ], on_notification=note, on_exit=lambda code, tail: order.append("exit"))
    await play.start()
    await until(lambda: "exit" in order)
    assert order == ["note/0", "note/1", "note/2", "note/3", "exit"]
    await asyncio.sleep(0.7)  # long enough for one more handler, had the reader gone on
    assert order[-1] == "exit" and len(order) == 5
    await play.peer.close()


async def test_a_reader_still_busy_at_the_exit_limit_is_stopped_so_nothing_follows_on_exit(tmp_path: Path) -> None:
    order: list[str] = []

    async def note(method: str, params: Any) -> None:
        await asyncio.sleep(0.5)
        order.append(method)

    play = Play(tmp_path, [
        *[_in({"method": f"note/{n}"}) for n in range(4)],
        {"dir": "exit", "code": 0},
    ], on_notification=note, on_exit=lambda code, tail: order.append("exit"), exit_drain_seconds=0.2)
    await play.start()
    await until(lambda: "exit" in order)
    seen = len(order)
    await asyncio.sleep(1.2)  # long enough for two more handlers, had the reader gone on
    assert order[-1] == "exit" and len(order) == seen
    await play.peer.close()


async def test_close_ends_the_process_tree_fails_pending_and_skips_on_exit(tmp_path: Path) -> None:
    never = RpcPeer(name="never started")
    await never.close()
    await never.close()
    assert not never.running

    play = Play(tmp_path, [_out({"id": 1, "method": "pending"}), {"dir": "child"}, {"dir": "hang"}],
                close_grace_seconds=0.5)
    await play.start()
    pending = play.peer.request("pending")
    await until(lambda: len(play.records("child")) == 1 and len(play.records("hang")) == 1)
    grandchild = play.records("child")[0]["pid"]
    leader = play.peer.pid
    assert leader is not None and is_pid_alive(grandchild)
    await asyncio.wait_for(play.peer.close(), WAIT)
    with pytest.raises(RpcClosed):
        await result(pending)
    assert play.exits == []
    await until(lambda: not is_pid_alive(grandchild) and not is_pid_alive(leader))
    await play.peer.close()
    assert play.exits == []
    assert not play.peer.running


async def test_a_missing_binary_makes_start_raise_naming_the_command(tmp_path: Path) -> None:
    missing = str(tmp_path / "no-such-binary.exe")
    peer = RpcPeer(name="missing")
    with pytest.raises(RpcStartError) as caught:
        await peer.start([missing, "app-server"], cwd=str(tmp_path), env=dict(os.environ))
    assert missing in str(caught.value)
    assert not peer.running
    with pytest.raises(RpcClosed):
        peer.request("ping")
    await peer.close()


async def test_the_wire_log_sees_every_object_in_order(tmp_path: Path) -> None:
    play = Play(tmp_path, [
        _out({"id": 1, "method": "ping"}),
        _in({"id": 1, "result": "pong"}),
        _in({"method": "thing/changed", "params": {"n": 1}}),
        _out({"method": "thing/seen"}),
    ])
    await play.start()
    assert await result(play.peer.request("ping")) == "pong"
    await until(lambda: len(play.notes) == 1)
    await play.peer.notify("thing/seen")
    await until(lambda: len(play.received()) == 2)
    assert play.wire == [
        ("out", {"id": 1, "method": "ping"}),
        ("in", {"id": 1, "result": "pong"}),
        ("in", {"method": "thing/changed", "params": {"n": 1}}),
        ("out", {"method": "thing/seen"}),
    ]
    await play.peer.close()


async def test_concurrent_writes_each_write_one_whole_line_and_a_dead_process_raises_rpc_closed(
    tmp_path: Path,
) -> None:
    play = Play(tmp_path, [], name="busy")
    await play.start()
    blob = "y" * 200_000
    writers = []
    for n in range(30):
        writers.append(play.peer.notify("thing/many", {"n": n, "blob": blob}))
        writers.append(play.peer.respond(f"r{n}", {"n": n, "blob": blob}))
    requests = [play.peer.request("ask/many", {"n": n, "blob": blob}) for n in range(30)]
    await asyncio.wait_for(asyncio.gather(*writers), WAIT)
    await until(lambda: len(play.received()) == 90)
    assert play.records("bad_json") == []
    assert sorted(m["params"]["n"] for m in play.received() if m.get("method") == "ask/many") == list(range(30))
    assert all(len(m.get("params", m.get("result", {})).get("blob", "")) == len(blob) for m in play.received())
    for future in requests:
        future.cancel()
    await play.peer.close()

    dead = Play(tmp_path, [{"dir": "exit", "code": 0}], name="dead")
    await dead.start()
    loop = asyncio.get_running_loop()
    end = loop.time() + WAIT
    closed = 0
    while closed < 3:
        assert loop.time() < end, "writes to a dead process never raised RpcClosed"
        for write in (lambda: dead.peer.notify("thing/late"), lambda: dead.peer.respond(7, None)):
            try:
                await write()
            except RpcClosed:
                closed += 1
        await asyncio.sleep(0.01)
    await dead.peer.close()


# --- the stand-in ---------------------------------------------------------------------------------


async def test_standin_maps_fixture_request_ids_to_the_ids_the_client_used(tmp_path: Path) -> None:
    play = Play(tmp_path, [_out({"id": 100, "method": "ping"}), _in({"id": 100, "result": "mapped"})])
    await play.start()
    assert await result(play.peer.request("ping")) == "mapped"
    start = play.records("start")[0]
    assert start["argv"] == ["--flag"] and Path(start["cwd"]) == play.dir and "PATH" in {
        n.upper() for n in start["env_names"]}
    await play.peer.close()


async def test_standin_logs_a_mismatch_and_plays_on(tmp_path: Path) -> None:
    play = Play(tmp_path, [
        _out({"id": 1, "method": "expected/one"}),
        _in({"id": 9, "method": "ask/approval"}),
        _out({"id": 9, "result": {}}),
        _in({"method": "thing/done"}),
    ], on_request=lambda request_id, method, params: _noop())
    await play.start()
    play.peer.request("other/one")
    await until(lambda: len(play.received()) == 1)
    await play.peer.respond(8, {})
    await until(lambda: len(play.notes) == 1)
    assert [(r["want"], r["got"]) for r in play.records("mismatch")] == [
        (["request", "expected/one"], ["request", "other/one"]),
        (["response", "9"], ["response", "8"]),
    ]
    await play.peer.close()


async def _noop() -> None:
    return None


async def test_standin_accepts_a_group_of_out_steps_in_any_order(tmp_path: Path) -> None:
    play = Play(tmp_path, [
        _out({"id": 10, "method": "ask/a"}),
        _out({"id": 11, "method": "ask/b"}),
        _in({"id": 11, "result": "b"}),
        _in({"id": 10, "result": "a"}),
    ])
    await play.start()
    b = play.peer.request("ask/b")
    a = play.peer.request("ask/a")
    assert await result(a) == "a"
    assert await result(b) == "b"
    assert play.records("mismatch") == []
    await play.peer.close()

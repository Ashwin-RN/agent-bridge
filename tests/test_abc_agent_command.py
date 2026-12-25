"""`abc agent` run as a lead's shell runs it: the real command, in its own process, against a window's manager and
server (`chat/agents/client.py`, `server.py`), with jobs on scripted routes."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from agent_bridge.chat import record_cli
from agent_bridge.chat.agents import wire
from agent_bridge.chat.agents.manager import AgentManager
from agent_bridge.chat.contract import Activity, TaskAnswer, TurnStarted
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.stream_events import StreamEvent
from test_abc_agent_manager import Routes, files, make_manager, ready, turn


async def abc_agent(env: dict[str, str], cwd: Path, *args: str, stdin: str | None = None,
                    timeout: float = 60) -> tuple[int, str, str]:
    """The command in its own process; the window's loop keeps serving while it runs."""
    proc = await asyncio.create_subprocess_exec(
        *record_cli.abc_command(), "agent", *args, cwd=str(cwd), env=env,
        stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    out, err = await asyncio.wait_for(proc.communicate(stdin.encode("utf-8") if stdin is not None else None), timeout)
    return proc.returncode or 0, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


def shell_env(manager: AgentManager | None) -> dict[str, str]:
    env = {key: value for key, value in os.environ.items() if key not in (wire.ADDR_ENV, wire.TOKEN_ENV, wire.JOB_ENV)}
    if manager is not None:
        env.update(manager.lead_env("claude"))
    return env


async def test_the_command_starts_follows_tells_and_stops_a_job(tmp_path: Path) -> None:
    given = files(tmp_path, a=12, b=7)
    first = ScriptedOrchestrator(ready("dontAsk"), [turn(
        "t1", "a.py holds the parser.",
        StreamEvent("tool_call", tool="Read", input={"file_path": given[0]}, item_id="r1"),
        StreamEvent("tool_result", tool="Read", output=Path(given[0]).read_text(encoding="utf-8"), item_id="r1"),
        tokens={"input_tokens": 900, "output_tokens": 40}), turn("t2", "b.py too.")], delay=0.05)
    endless = ScriptedOrchestrator(ready("dontAsk"), [[TurnStarted("t1")] + [
        Activity(StreamEvent("thinking", text=".")) for _ in range(400)]], delay=0.05)
    events: list[Any] = []
    manager = make_manager(tmp_path, Routes(claude=[first, endless]), events)
    await manager.open()
    env = shell_env(manager)
    try:
        code, out, err = await abc_agent(env, tmp_path, "start", "--kind", "read", "--size", "small", "--name", "parser",
                                         "--files", "a.py", "b.py", "--model", "claude:opus", stdin="Find the parser.")
        assert code == 0, err
        assert out.startswith("Started a1 (parser) on Claude Code opus (named by the owner).")
        assert "Given: 2 files, 19 lines." in out and "abc agent read a1 --wait" in out
        assert first.called("send")[0].args[0].startswith("Find the parser.")

        code, out, err = await abc_agent(env, tmp_path, "read", "a1", "--wait", "20")
        assert code == 0, err
        assert "ended (finished" in out and "a.py holds the parser." in out
        assert "given 2 files, 19 lines; 12 lines came up" in out and "Not at all: b.py" in out

        code, out, _ = await abc_agent(env, tmp_path, "tell", "a1", stdin="And b.py?")
        assert code == 0 and "follow-up" in out
        code, out, _ = await abc_agent(env, tmp_path, "read", "a1", "--wait", "20", "--json")
        data = json.loads(out)
        assert code == 0 and data["run"] == 2 and data["answer"] == "b.py too." and data["tokens"]["input_tokens"] == 900

        code, out, err = await abc_agent(env, tmp_path, "start", "--kind", "read", "--size", "small", "--name", "long",
                                         "--model", "claude:opus", "--brief", "Think.")
        assert code == 0, err
        code, out, _ = await abc_agent(env, tmp_path, "list")
        assert code == 0
        rows = out.splitlines()
        assert rows[0].startswith("a1  parser  ended (finished), takes follow-ups") and "tokens: input_tokens 900" in rows[0]
        assert rows[1].startswith("a2  long  ") and "step: thinking" in rows[1]
        code, out, _ = await abc_agent(env, tmp_path, "stop", "a2")
        assert code == 0 and out.startswith("Stopped a2") and endless.called("close")
        code, out, err = await abc_agent(env, tmp_path, "read", "a9")
        assert code == 1 and "no job 'a9'" in err
    finally:
        await manager.close()
    assert [e.text for e in events if isinstance(e, TaskAnswer)] == ["a.py holds the parser.", "b.py too."]


async def test_an_over_limit_load_is_refused_by_the_command_with_its_split(tmp_path: Path) -> None:
    files(tmp_path, a=80, b=60)
    manager = make_manager(tmp_path, Routes(), [], line_limit=100)
    await manager.open()
    try:
        code, out, err = await abc_agent(shell_env(manager), tmp_path, "start", "--kind", "review", "--size", "normal",
                                         "--name", "x", "--files", ".", "--model", "claude:opus", "--brief", "Go.")
    finally:
        await manager.close()
    assert code == 1 and out == "" and "Split it into 2 jobs" in err and "--files a.py" in err and "--files b.py" in err


async def test_the_command_reaches_nothing_without_the_window_or_its_token(tmp_path: Path) -> None:
    manager = make_manager(tmp_path, Routes(), [])
    await manager.open()
    try:
        code, _, err = await abc_agent(shell_env(None), tmp_path, "list")
        assert code == 1 and "not started by an abc window (ABC_AGENT_ADDR is not set)" in err
        wrong = {**shell_env(manager), wire.TOKEN_ENV: "x" * 43}
        code, _, err = await abc_agent(wrong, tmp_path, "start", "--kind", "read", "--size", "small", "--name", "n",
                                       "--model", "claude:opus", "--brief", "b")
        assert code == 1 and "did not carry this window's token" in err and manager.jobs == {}
        code, _, err = await abc_agent(shell_env(manager), tmp_path, "start", "--kind", "read", "--name", "n")
        assert code == 2 and "--size" in err
    finally:
        await manager.close()


async def test_bad_input_never_reaches_the_jobs_nor_stops_the_server(tmp_path: Path) -> None:
    manager = make_manager(tmp_path, Routes(), [])
    await manager.open()
    host, port = wire.parse_address(manager.lead_env("claude")[wire.ADDR_ENV])
    token = manager.lead_env("claude")[wire.TOKEN_ENV]

    async def send(raw: bytes) -> dict[str, Any]:
        reader, writer = await asyncio.open_connection(host, port)
        writer.write(raw)
        await writer.drain()
        line = await asyncio.wait_for(reader.readline(), 15)
        writer.close()
        return json.loads(line)

    try:
        assert "could not be read" in (await send(b"\xff\xfe not json\n"))["error"]
        assert "could not be read" in (await send(b"[1, 2]\n"))["error"]
        assert "token" in (await send(json.dumps({"op": "list", "args": {}}).encode() + b"\n"))["error"]
        assert "over" in (await send(b"x" * (wire.MAX_REQUEST + 10) + b"\n"))["error"]
        malformed = {"v": 1, "token": token, "op": "start", "args": {"kind": 5, "files": "a.py"}}
        assert "not well formed" in (await send(json.dumps(malformed).encode() + b"\n"))["error"]
        unknown = {"v": 1, "token": token, "op": "rm", "args": {}}
        assert (await send(json.dumps(unknown).encode() + b"\n"))["code"] == 2
        good = await send(json.dumps({"v": 1, "token": token, "op": "list", "args": {}}).encode() + b"\n")
        assert good == {"ok": True, "text": "No jobs in this window yet.", "data": {"jobs": []}}
    finally:
        await manager.close()
    assert manager.jobs == {}


def test_the_command_imports_nothing_heavy() -> None:
    probe = ("import sys\n"
             "import agent_bridge.chat.agents.client\n"
             "light = sorted(m for m in sys.modules if m.startswith('agent_bridge'))\n"
             "print(light)\n")
    result = subprocess.run([sys.executable, "-I", "-c", probe], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == str(["agent_bridge", "agent_bridge.chat", "agent_bridge.chat.agents",
                         "agent_bridge.chat.agents.client", "agent_bridge.chat.agents.wire"])


@pytest.mark.parametrize("line", [["agent", "list"], ["tool", "find", "x"], ["page", "--help"]])
def test_a_command_a_model_runs_does_not_load_asyncio(line: list[str]) -> None:
    """The whole command, from abc's own start: asyncio took a quarter of its time, and it does not use it."""
    probe = ("import sys\n"
             "from agent_bridge.chat.cli import main\n"
             f"main({line!r})\n"
             "print('asyncio' in sys.modules, file=sys.stderr)\n")
    result = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, timeout=60, env=shell_env(None))
    assert result.returncode == 0 and result.stderr.splitlines()[-1] == "False", result.stderr


def test_an_address_abc_does_not_give_is_refused_as_such() -> None:
    for address in ("tcp:127.0.0.1:\u00b2", "tcp:127.0.0.1:", "tcp:127.0.0.1:99999", "tcp:10.0.0.1:80", "unix:/x"):
        with pytest.raises(wire.WireError, match="not one abc gives"):
            wire.parse_address(address)
    assert wire.parse_address("tcp:127.0.0.1:8765") == ("127.0.0.1", 8765)


async def test_a_pattern_the_shell_hands_over_as_typed_names_its_files(tmp_path: Path) -> None:
    files(tmp_path, a=12, b=7)
    (tmp_path / "notes.txt").write_text("not asked for\n", encoding="utf-8")
    manager = make_manager(tmp_path, Routes(claude=[ScriptedOrchestrator(ready("dontAsk"), [turn("t1", "Done.")])]), [])
    await manager.open()
    start = ("start", "--kind", "read", "--size", "small", "--name", "n", "--model", "claude:opus", "--brief", "Read.")
    try:
        code, out, err = await abc_agent(shell_env(manager), tmp_path, *start, "--files", "*.py")
        assert code == 0 and "Given: 2 files, 19 lines." in out, err
        code, _, err = await abc_agent(shell_env(manager), tmp_path, *start, "--files", "*.rs")
        assert code != 0 and "not found: *.rs" in err
    finally:
        await manager.close()

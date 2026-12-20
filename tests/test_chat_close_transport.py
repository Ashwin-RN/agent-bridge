"""A session closed just before its event loop ends (as `abc -p` closes it right before `asyncio.run` returns) closes
its process's transport, even when the agent's CLI started a child that inherited its pipes and holds them past the
CLI's own exit (Codex's MCP servers do). Before the fix Python printed "Exception ignored ... Event loop is closed" on
stderr at exit.

Each case runs in a child Python, so the loop that ends is that child's own; the CLI is a stand-in script. The child
says whether the case is the one meant (the stand-in started, and the child it started was still running when the
close began) and whether the transport was closed; what Python printed at exit is read from its stderr.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

SRC = str(Path(__file__).resolve().parents[1] / "src")

# The stand-in CLI: starts a child that inherits its pipes and sleeps, writes that child's pid to the file named by
# its first argument, then reads stdin to its end and exits.
CLI = r"""
import pathlib, subprocess, sys
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
pathlib.Path(sys.argv[1]).write_text(str(child.pid), encoding="utf-8")
sys.stdin.read()
"""

WAIT_FOR_GRANDCHILD = r"""
    for _ in range(100):
        if MARK.exists() and MARK.read_text(encoding="utf-8"):
            break
        await asyncio.sleep(0.05)
    pid = int(MARK.read_text(encoding="utf-8")) if MARK.exists() else None
    alive = bool(pid) and is_pid_alive(pid)
"""

RPC = r"""
import asyncio, json, os, pathlib, sys
sys.path.insert(0, SRC)
from agent_bridge.chat.rpc import RpcPeer
from agent_bridge.process_control import is_pid_alive

MARK = pathlib.Path("grandchild.pid")


async def main():
    peer = RpcPeer(name="stand-in", close_grace_seconds=2.0)
    await peer.start([sys.executable, "-c", CLI, str(MARK)], cwd=os.getcwd(), env=dict(os.environ))
WAIT
    proc = peer._proc
    await peer.close()
    print(json.dumps({"started": pid is not None, "held": alive, "closed": proc._transport.is_closing()}))

asyncio.run(main())
"""

CLAUDE = r"""
import asyncio, json, os, pathlib, sys
sys.path.insert(0, SRC)
from agent_bridge.chat.claude import ClaudeOrchestrator
from agent_bridge.chat.contract import SessionOptions
from agent_bridge.process_control import is_pid_alive

MARK = pathlib.Path("grandchild.pid")


async def main():
    orch = ClaudeOrchestrator(command=[sys.executable, "-c", CLI, str(MARK)], close_grace_seconds=2.0)

    async def pump():
        async for _ in orch.events():
            pass

    reader = asyncio.create_task(pump())
    try:
        await asyncio.wait_for(orch.start(SessionOptions(cwd=os.getcwd())), 3)
    except Exception:
        pass  # the stand-in answers nothing: what is checked is the close
WAIT
    proc = orch._proc
    await orch.close()
    await asyncio.wait_for(reader, 10)
    print(json.dumps({"started": pid is not None and proc is not None, "held": alive,
                      "closed": proc is not None and proc._transport.is_closing()}))

asyncio.run(main())
"""


@pytest.mark.parametrize("script", [RPC, CLAUDE], ids=["rpc", "claude"])
def test_a_session_closed_as_its_loop_ends_closes_the_transport_a_grandchild_holds(tmp_path: Path,
                                                                                   script: str) -> None:
    code = script.replace("WAIT", WAIT_FOR_GRANDCHILD.strip("\n")).replace("SRC", repr(SRC)).replace("CLI", repr(CLI))
    child = subprocess.run([sys.executable, "-c", code], capture_output=True, timeout=60, encoding="utf-8",
                           errors="replace", stdin=subprocess.DEVNULL, cwd=tmp_path)
    assert child.returncode == 0, child.stderr
    assert json.loads(child.stdout.strip().splitlines()[-1]) == {"started": True, "held": True, "closed": True}
    assert "Exception ignored" not in child.stderr and "Event loop is closed" not in child.stderr, child.stderr

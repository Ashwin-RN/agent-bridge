"""A session closed just before its event loop ends (as `abc -p` closes it right before `asyncio.run` returns) leaves
nothing for the garbage collector to close on a closed loop, even when the agent's CLI started a child that inherited
its pipes and holds them past the CLI's own exit (Codex's MCP servers do). Before the fix Python printed
"Exception ignored ... Event loop is closed" on stderr at exit.

Each case runs in a child Python, so the loop that ends is that child's own; the CLI is a stand-in script.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

SRC = str(Path(__file__).resolve().parents[1] / "src")

# The stand-in CLI: starts a child that inherits its pipes and sleeps, then reads stdin to its end and exits.
CLI = r"""
import subprocess, sys
subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
print("ready", flush=True)
sys.stdin.read()
"""

RPC = r"""
import asyncio, os, sys
sys.path.insert(0, SRC)
from agent_bridge.chat.rpc import RpcPeer


async def main():
    peer = RpcPeer(name="stand-in", close_grace_seconds=2.0)
    await peer.start([sys.executable, "-c", CLI], cwd=os.getcwd(), env=dict(os.environ))
    await asyncio.sleep(0.8)
    await peer.close()
    print("closed", flush=True)

asyncio.run(main())
"""

CLAUDE = r"""
import asyncio, os, sys
sys.path.insert(0, SRC)
from agent_bridge.chat.claude import ClaudeOrchestrator
from agent_bridge.chat.contract import SessionOptions


async def main():
    orch = ClaudeOrchestrator(command=[sys.executable, "-c", CLI], close_grace_seconds=2.0)

    async def pump():
        async for _ in orch.events():
            pass

    reader = asyncio.create_task(pump())
    try:
        await asyncio.wait_for(orch.start(SessionOptions(cwd=os.getcwd())), 3)
    except Exception:
        pass  # the stand-in answers nothing: what is checked is the close
    await asyncio.sleep(0.8)
    await orch.close()
    await asyncio.wait_for(reader, 10)
    print("closed", flush=True)

asyncio.run(main())
"""


def _run(script: str, tmp_path: Path) -> subprocess.CompletedProcess[str]:
    code = script.replace("SRC", repr(SRC)).replace("CLI", repr(CLI))
    return subprocess.run([sys.executable, "-c", code], capture_output=True, timeout=60, encoding="utf-8",
                          errors="replace", stdin=subprocess.DEVNULL, cwd=tmp_path)


def test_an_rpc_session_closed_as_its_loop_ends_leaves_no_transport_open(tmp_path: Path) -> None:
    child = _run(RPC, tmp_path)
    assert child.returncode == 0, child.stderr
    assert child.stdout.strip() == "closed"
    assert "Exception ignored" not in child.stderr and "Event loop is closed" not in child.stderr, child.stderr


def test_a_claude_session_closed_as_its_loop_ends_leaves_no_transport_open(tmp_path: Path) -> None:
    child = _run(CLAUDE, tmp_path)
    assert child.returncode == 0, child.stderr
    assert child.stdout.strip() == "closed"
    assert "Exception ignored" not in child.stderr and "Event loop is closed" not in child.stderr, child.stderr

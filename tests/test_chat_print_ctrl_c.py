"""`abc -p` and Ctrl+C pressed twice: the run takes Ctrl+C over, so a second press while the session closes says so
and the close runs to its end, with the output, the reopen line and no traceback.

The presses are real SIGINTs, raised inside a child Python running `cli.main` with a scripted session, so this test
process's own Ctrl+C handling is never touched and no agent CLI starts.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

SRC = str(Path(__file__).resolve().parents[1] / "src")

CHILD = r"""
import asyncio, signal, sys, threading
sys.path.insert(0, SRC)
sys.modules["textual"] = None
from agent_bridge.chat import cli
from agent_bridge.chat.contract import Activity, Capabilities, SessionReady, TurnStarted
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.stream_events import StreamEvent


class SlowClose(ScriptedOrchestrator):
    async def close(self):
        # The second press comes while this waits, as Claude Code's close waits for its process to go.
        await asyncio.sleep(1.0)
        await super().close()
        sys.stderr.write("CLOSE-DONE\n")
        sys.stderr.flush()


ready = SessionReady(session_id="s-ctrl-c", model="big", effort=None, mode="default", cwd="/work",
                     capabilities=Capabilities(), orchestrator="claude")
# A turn that runs for some seconds: a message, then steps until long after the presses.
steps = [TurnStarted("t1"), Activity(StreamEvent("message", text="Halfway there.", item_id="m1"))]
steps += [Activity(StreamEvent("tool_call", tool="Read", item_id=f"k{n}")) for n in range(60)]
orch = SlowClose(ready, [steps], delay=0.1)


async def first_send(text, attachments=()):
    await ScriptedOrchestrator.send(orch, text, attachments)
    threading.Timer(0.5, signal.raise_signal, (signal.SIGINT,)).start()  # mid turn
    threading.Timer(1.0, signal.raise_signal, (signal.SIGINT,)).start()  # while the session closes
    threading.Timer(1.2, signal.raise_signal, (signal.SIGINT,)).start()  # and once more


orch.send = first_send
cli.load_orchestrator = lambda name: (orch, None)
sys.exit(cli.main(["-p", "--orchestrator", "claude", "hi"]))
""".replace("SRC", repr(SRC))


def test_a_second_ctrl_c_while_the_session_closes_lets_the_close_end() -> None:
    child = subprocess.run([sys.executable, "-c", CHILD], capture_output=True, timeout=60, encoding="utf-8",
                           errors="replace", stdin=subprocess.DEVNULL)
    err = child.stderr
    assert child.returncode == 130, err
    assert child.stdout == "Halfway there.\n"
    assert "stopped (Ctrl+C)" in err
    assert "closing the session: it ends within a few seconds." in err
    assert err.count("closing the session") == 1  # a third press says nothing more
    assert "CLOSE-DONE" in err  # the close ran to its end
    assert err.rstrip().splitlines()[-1] == "To reopen this session: abc --resume s-ctrl-c"
    assert "Traceback" not in err and "Exception ignored" not in err

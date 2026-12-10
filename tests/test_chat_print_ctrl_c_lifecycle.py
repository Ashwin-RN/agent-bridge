"""`abc -p` and Ctrl+C before and after the run, from the second review of print mode: the command line keeps
Ctrl+C its own for the whole of `abc -p`. A press while the message is read from stdin exits 130 with nothing sent
and no traceback; a press after the run, while Python winds the loop down, leaves the run's code and the reopen line
alone; a first press while a finished run closes says the session is closing, and the code stands.

The presses are real SIGINTs raised in a child Python running `cli.main` with a scripted session, so this test
process's own Ctrl+C handling is never touched and no agent CLI starts.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

SRC = str(Path(__file__).resolve().parents[1] / "src")

HEAD = r"""
import asyncio, signal, sys, time
sys.path.insert(0, SRC)
sys.modules["textual"] = None
from agent_bridge.chat import cli, printmode
from agent_bridge.chat.contract import Activity, Capabilities, SessionReady, TurnEnded, TurnStarted
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.stream_events import StreamEvent

ready = SessionReady(session_id="s-life", model="big", effort=None, mode="default", cwd="/work",
                     capabilities=Capabilities(), orchestrator="claude")


def answered(cls=ScriptedOrchestrator):
    return cls(ready, [[TurnStarted("t1"), Activity(StreamEvent("message", text="The answer.")), TurnEnded("t1")]])
""".replace("SRC", repr(SRC))

STDIN = HEAD + r"""
loaded = []


def read(stdin):
    signal.raise_signal(signal.SIGINT)  # Ctrl+C while the message is still being read
    time.sleep(0.2)
    return "never sent"


printmode.read_piped = read
cli.load_orchestrator = lambda name: (loaded.append(name), (answered(), None))[1]


class Piped:
    def isatty(self):
        return False


sys.stdin = Piped()
code = cli.main(["-p", "--orchestrator", "claude"])
print(f"CODE={code} LOADED={len(loaded)}")
"""

TEARDOWN = HEAD + r"""
real = printmode.run_print


async def then_press(*args, **kwargs):
    result = await real(*args, **kwargs)
    signal.raise_signal(signal.SIGINT)  # after the run, while asyncio.run still winds down
    await asyncio.sleep(0.2)
    return result


printmode.run_print = then_press
cli.load_orchestrator = lambda name: (answered(), None)
sys.exit(cli.main(["-p", "--orchestrator", "claude", "hi"]))
"""

CLOSING = HEAD + r"""
import threading


class SlowClose(ScriptedOrchestrator):
    async def close(self):
        threading.Timer(0.2, signal.raise_signal, (signal.SIGINT,)).start()  # one press, the answer already out
        await asyncio.sleep(0.8)
        await super().close()


cli.load_orchestrator = lambda name: (answered(SlowClose), None)
sys.exit(cli.main(["-p", "--orchestrator", "claude", "hi"]))
"""


def _run(script: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, "-c", script], capture_output=True, timeout=60, encoding="utf-8",
                          errors="replace", stdin=subprocess.DEVNULL)


def test_a_ctrl_c_while_the_message_is_read_exits_130_with_nothing_sent() -> None:
    child = _run(STDIN)
    assert "Traceback" not in child.stderr, child.stderr
    assert child.stdout.strip() == "CODE=130 LOADED=0"


def test_a_ctrl_c_after_the_run_leaves_its_code_and_the_reopen_line() -> None:
    child = _run(TEARDOWN)
    assert child.returncode == 0, child.stderr
    assert child.stdout == "The answer.\n"
    assert child.stderr.rstrip().splitlines()[-1] == "To reopen this session: abc --resume s-life"
    assert "Traceback" not in child.stderr and "Exception ignored" not in child.stderr


def test_a_first_ctrl_c_while_a_finished_run_closes_says_so_and_the_code_stands() -> None:
    child = _run(CLOSING)
    assert child.returncode == 0, child.stderr
    assert child.stdout == "The answer.\n"
    assert "abc: closing the session: it ends within a few seconds.\n" in child.stderr
    assert "stopped (Ctrl+C)" not in child.stderr
    assert child.stderr.rstrip().splitlines()[-1] == "To reopen this session: abc --resume s-life"

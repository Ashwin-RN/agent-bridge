"""`abc -p` and Ctrl+C: the command line keeps Ctrl+C its own for the whole of `abc -p`.

A press while the route is loaded, while the handler is set or while the message is read from stdin exits 130 with
nothing sent and no traceback; a Ctrl+C the starter made abc ignore (a shell does for `abc -p &`) stays ignored; the
handler that was there before is put back. A press after the run, while Python winds the loop down, leaves the run's
code and the reopen line alone; a first press while a finished run closes says the session is closing and the code
stands; a second press while the session closes says so and the close runs to its end.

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
from agent_bridge.chat import cli, printmode
from agent_bridge.chat.contract import Activity, Capabilities, SessionReady, TurnEnded, TurnStarted
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.stream_events import StreamEvent

ready = SessionReady(session_id="s-life", model="big", effort=None, mode="default", cwd="/work",
                     capabilities=Capabilities(), orchestrator="claude")


def answered(cls=ScriptedOrchestrator):
    return cls(ready, [[TurnStarted("t1"), Activity(StreamEvent("message", text="The answer.")), TurnEnded("t1")]])
""".replace("SRC", repr(SRC))

CHILD = r"""
import asyncio, signal, sys, threading
sys.path.insert(0, SRC)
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

LOADING = HEAD + r"""
def load(name):
    signal.raise_signal(signal.SIGINT)  # Ctrl+C while the route is loaded
    time.sleep(0.2)
    return answered(), None


cli.load_orchestrator = load
code = cli.main(["-p", "--orchestrator", "claude", "hi"])
print(f"CODE={code}")
"""

IGNORED = HEAD + r"""
signal.signal(signal.SIGINT, signal.SIG_IGN)  # as a shell starts a job with &


class PressedDuring(ScriptedOrchestrator):
    async def send(self, text, attachments=()):
        await super().send(text, attachments)
        signal.raise_signal(signal.SIGINT)


cli.load_orchestrator = lambda name: (PressedDuring(ready, [[TurnStarted("t1"),
    Activity(StreamEvent("message", text="The answer.")), TurnEnded("t1")]], delay=0.1), None)
code = cli.main(["-p", "--orchestrator", "claude", "hi"])
print(f"CODE={code} AFTER={'ignored' if signal.getsignal(signal.SIGINT) is signal.SIG_IGN else 'changed'}")
"""

RESTORED = HEAD + r"""
def mine(signum, frame):
    pass


signal.signal(signal.SIGINT, mine)
cli.load_orchestrator = lambda name: (answered(), None)
code = cli.main(["-p", "--orchestrator", "claude", "hi"])
print(f"CODE={code} AFTER={'mine' if signal.getsignal(signal.SIGINT) is mine else 'other'}")
"""

ENTERING = HEAD + r"""
from agent_bridge.chat import printmode


def pressed(self):
    raise KeyboardInterrupt  # Ctrl+C as the handler is being set


printmode.CtrlC.__enter__ = pressed
cli.load_orchestrator = lambda name: (answered(), None)
code = cli.main(["-p", "--orchestrator", "claude", "hi"])
print(f"CODE={code}")
"""

NOT_FROM_PYTHON = HEAD + r"""
real_signal, real_getsignal = signal.signal, signal.getsignal
signal.getsignal = lambda signum: None if real_getsignal(signum) is signal.default_int_handler else real_getsignal(signum)
cli.load_orchestrator = lambda name: (answered(), None)
code = cli.main(["-p", "--orchestrator", "claude", "hi"])
print(f"CODE={code} AFTER={'default' if real_getsignal(signal.SIGINT) is signal.default_int_handler else 'other'}")
"""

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


def test_a_second_ctrl_c_while_the_session_closes_lets_the_close_end() -> None:
    child = _run(CHILD)
    err = child.stderr
    assert child.returncode == 130, err
    assert child.stdout == "Halfway there.\n"
    assert "stopped (Ctrl+C)" in err
    assert "closing the session: it ends within a few seconds." in err
    assert err.count("closing the session") == 1  # a third press says nothing more
    assert "CLOSE-DONE" in err  # the close ran to its end
    assert err.rstrip().splitlines()[-1] == "To reopen this session: abc --resume s-ctrl-c"
    assert "Traceback" not in err and "Exception ignored" not in err


def test_a_ctrl_c_while_the_route_is_loaded_exits_130_with_no_traceback() -> None:
    child = _run(LOADING)
    assert "Traceback" not in child.stderr, child.stderr
    assert child.stdout.strip() == "CODE=130"


def test_a_ctrl_c_the_starter_made_abc_ignore_stays_ignored() -> None:
    child = _run(IGNORED)
    assert "Traceback" not in child.stderr, child.stderr
    assert child.stdout.strip().splitlines()[-1] == "CODE=0 AFTER=ignored"
    assert "stopped (Ctrl+C)" not in child.stderr


def test_the_handler_there_before_is_put_back() -> None:
    """A guard: put back as it was before these fixes too."""
    child = _run(RESTORED)
    assert child.stdout.strip().splitlines()[-1] == "CODE=0 AFTER=mine", child.stderr



def test_a_ctrl_c_as_the_handler_is_set_exits_130_with_no_traceback() -> None:
    child = _run(ENTERING)
    assert "Traceback" not in child.stderr, child.stderr
    assert child.stdout.strip() == "CODE=130"


def test_a_handler_not_set_from_python_gives_way_to_pythons_own_at_the_end() -> None:
    """`signal.getsignal` gives None for a handler set outside Python, which cannot be set back from it."""
    child = _run(NOT_FROM_PYTHON)
    assert "Traceback" not in child.stderr, child.stderr
    assert child.stdout.strip().splitlines()[-1] == "CODE=0 AFTER=default"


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

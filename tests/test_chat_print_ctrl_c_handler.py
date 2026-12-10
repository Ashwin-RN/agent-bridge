"""`abc -p` and its Ctrl+C handler, from the reviews of the install scripts' part: a press while the route is loaded
exits 130 with nothing started and no traceback; a Ctrl+C the starter made abc ignore (a shell does for `abc -p &`)
stays ignored; and the handler that was there before is put back. Real SIGINTs in a child Python running
`cli.main` with a scripted session; no agent CLI starts.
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
from agent_bridge.chat import cli
from agent_bridge.chat.contract import Activity, Capabilities, SessionReady, TurnEnded, TurnStarted
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.stream_events import StreamEvent

ready = SessionReady(session_id="s-h", model="big", effort=None, mode="default", cwd="/work",
                     capabilities=Capabilities(), orchestrator="claude")


def answered():
    return ScriptedOrchestrator(ready, [[TurnStarted("t1"), Activity(StreamEvent("message", text="The answer.")),
                                         TurnEnded("t1")]])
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


def _run(script: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, "-c", script], capture_output=True, timeout=60, encoding="utf-8",
                          errors="replace", stdin=subprocess.DEVNULL)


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


def test_a_ctrl_c_as_the_handler_is_set_exits_130_with_no_traceback() -> None:
    child = _run(ENTERING)
    assert "Traceback" not in child.stderr, child.stderr
    assert child.stdout.strip() == "CODE=130"


def test_a_handler_not_set_from_python_gives_way_to_pythons_own_at_the_end() -> None:
    """`signal.getsignal` gives None for a handler set outside Python, which cannot be set back from it."""
    child = _run(NOT_FROM_PYTHON)
    assert "Traceback" not in child.stderr, child.stderr
    assert child.stdout.strip().splitlines()[-1] == "CODE=0 AFTER=default"

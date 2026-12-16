"""Fixes from the review of the look work (neon, 2026-12-15): what an edit's ask looks at before the user said yes."""

from __future__ import annotations

import copy
import ctypes
import os
import threading
from pathlib import Path
from typing import Any

import pytest

from agent_bridge.chat import claude
from agent_bridge.chat.contract import ApprovalClosed, ApprovalRequested, TurnEnded
from test_chat_claude import Session, _ready, _steps

# --- an edit's ask -------------------------------------------------------------------------------

WINDOWS = pytest.mark.skipif(os.name != "nt", reason="the paths of another machine and of devices are Windows'")


@WINDOWS
@pytest.mark.parametrize(("path", "cwd"), [
    (r"\\server\share\x.txt", None),
    ("//server/share/x.txt", None),
    (r"\\?\UNC\server\share\x.txt", None),
    (r"\\.\pipe\x", None),
    (r"\??\UNC\server\share\x.txt", None),
    ("x.txt", r"\\server\share\repo"),  # a relative path in a session on a share
    (r"\x.txt", "//server/share/repo"),
    (r"Z:\repo\x.txt", None),  # a drive letter mapped to a share
    ("x.txt", r"Z:\repo"),
    ("NUL", r"C:\repo"),  # a device's name
    (r"C:\repo\COM1", None),
])
def test_an_edits_ask_looks_at_no_file_on_another_machine_or_a_device(
        path: str, cwd: str | None, monkeypatch: pytest.MonkeyPatch) -> None:
    looked: list[Path] = []
    monkeypatch.setattr(claude, "_file_text", lambda target: looked.append(target) or "")
    kernel = ctypes.windll.kernel32  # type: ignore[attr-defined]
    real = kernel.GetDriveTypeW
    monkeypatch.setattr(kernel, "GetDriveTypeW",
                        lambda root: claude._DRIVE_REMOTE if root[:2].upper() == "Z:" else real(root))
    assert claude._edit_preview("Write", {"file_path": path, "content": "x"}, path, cwd) is None
    assert looked == []
    here = claude._edit_preview("Write", {"file_path": "x.txt", "content": "x"}, "x.txt", r"C:\repo")
    assert here == "@@ -0,0 +1 @@\n+x" and looked == [Path(r"C:\repo\x.txt")]  # this machine's own drive is read


_ASK = next(s["msg"]["request_id"] for s in _steps("permission")
            if s["dir"] == "in" and s["msg"].get("type") == "control_request")


def _cancelled_edit(tmp_path: Path) -> list[dict[str, Any]]:
    """`permission.jsonl` up to its Write's ask, which Claude Code then takes back, and the turn's end."""
    steps = copy.deepcopy(_steps("permission"))
    asked = next(i for i, s in enumerate(steps) if s["dir"] == "in" and s["msg"].get("type") == "control_request")
    request = steps[asked]["msg"]
    request["request"]["input"]["file_path"] = str(tmp_path / "probe.txt")
    cancel = {"dir": "in", "msg": {"type": "control_cancel_request", "request_id": request["request_id"]}}
    return [*steps[:asked + 1], {"dir": "sleep", "s": 0.3}, cancel, steps[-1]]


async def test_an_edit_taken_back_while_its_file_is_read_never_opens_and_the_reader_goes_on(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    reading, done = threading.Event(), threading.Event()

    def slow(target: Path) -> str:
        reading.set()
        done.wait(3.0)  # a slow disk; on the loop's own thread the cancel could only come after the ask opened
        return ""

    monkeypatch.setattr(claude, "_file_text", slow)
    s = Session(tmp_path, _cancelled_edit(tmp_path))
    try:
        await _ready(s)
        await s.orch.send("go")
        got = await s.until(lambda e: isinstance(e, TurnEnded))
        assert reading.is_set() and isinstance(got[-1], TurnEnded)
    finally:
        done.set()
    got += await s.close()
    assert not [e for e in got if isinstance(e, ApprovalRequested)]  # it never opens, then or later
    assert [e for e in got if isinstance(e, ApprovalClosed)] == [ApprovalClosed(_ASK, "cancelled")]

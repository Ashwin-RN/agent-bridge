"""Fixes from the review of the look work (neon, 2026-12-15): what an edit's ask looks at before the user said yes,
the model picker's search and "Fewer models", what is remembered of a plan and a switch's effort, and a stop of an agy
bridge job when the window's session ends."""

from __future__ import annotations

import copy
import ctypes
import os
import threading
from pathlib import Path
from typing import Any

import pytest

from agent_bridge.chat import claude, cli, model_grid, settings
from agent_bridge.chat.app import ChatApp
from agent_bridge.chat.contract import (
    ApprovalClosed,
    ApprovalRequested,
    Capabilities,
    ModelChoice,
    SessionReady,
    TurnEnded,
)
from agent_bridge.chat.model_grid import NARROW, Column, Grid, remember, remembered
from agent_bridge.chat.scripted import ScriptedOrchestrator
from test_chat_app import make, started, wait_until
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


# --- the model picker ----------------------------------------------------------------------------

PICKER = Capabilities(models=(ModelChoice("default", "Default"), ModelChoice("luna", "GPT-6-Luna"),
                              ModelChoice("sol", "GPT-6.2-Sol", efforts=("low", "high")), ModelChoice("mini", "Mini"),
                              ModelChoice("nano", "Nano")),
                      switch_model=True, switch_effort=True)


async def test_a_digit_typed_in_a_search_searches_and_picks_no_row() -> None:
    app, orch = make(caps=PICKER, model="nano", effort=None)
    async with app.run_test(size=(130, 40)) as pilot:
        await started(pilot, app)
        await pilot.press("alt+p")
        await wait_until(pilot, lambda: app.choice.is_open and app.choice.grid is not None)
        assert len(app.choice.grid.column.shown) == 5  # rows 1 to 5: a 2 could have picked GPT-6-Luna
        await pilot.press(*"gpt62")
        await pilot.pause()
        grid = app.choice.grid
        assert app.choice.is_open and grid is not None and grid.model is not None and grid.model.id == "sol"
        assert orch.called("set_model") == [] and app.move_to is None


def test_fewer_models_hides_the_older_ones_with_an_older_model_in_use() -> None:
    models = (ModelChoice("opus", "Opus 5.5"), ModelChoice("old", "Opus 4.5"))
    grid = Grid([Column("claude", "Claude Code", models, current="old", here=True)])
    assert [m.id if m else None for m in grid.column.shown] == ["opus", None, "old"]  # in sight when it opens
    grid.column.at = 1
    assert grid.pick() is None and [m.id if m else None for m in grid.column.shown] == ["opus", None]
    assert "More models" in grid.draw(NARROW).plain


# --- what is remembered of a plan, and a switch's level -------------------------------------------


def test_a_session_that_read_no_plan_keeps_the_one_read_before_with_its_age(tmp_path: Path) -> None:
    models = (ModelChoice("sol", "GPT-6.2-Sol"),)
    remember(tmp_path, "codex", models, (), "sol", None, "weekly 36% left", now=1000.0)
    remember(tmp_path, "codex", models, (), "sol", None)  # a new session, before its limits were read
    assert remembered(tmp_path, "codex", "Codex", now=1000.0 + 3 * 3600).plan == "weekly 36% left · 3h ago"


def test_a_switch_to_a_model_with_no_levels_takes_no_saved_level(monkeypatch: pytest.MonkeyPatch) -> None:
    assert settings.load_settings(settings.default_settings_path()).save(("agents", "codex", "effort"), "high") is None
    windows: list[ChatApp] = []
    caps = Capabilities(models=(ModelChoice("luna", "GPT-6-Luna"),), switch_model=True)

    def load(name: str) -> tuple[ScriptedOrchestrator, None]:
        return ScriptedOrchestrator(SessionReady(session_id=name, model=None, effort=None, mode=None, cwd=".",
                                                 capabilities=caps, orchestrator=name), []), None

    def run(self: ChatApp, *a: Any, **k: Any) -> None:
        windows.append(self)
        self.ready = self.orchestrator.ready
        if len(windows) == 1:
            self.move_to = model_grid.Move("codex", "luna", None, None)

    monkeypatch.setattr(cli, "textual_available", lambda: True)
    monkeypatch.setattr(cli, "load_orchestrator", load)
    monkeypatch.setattr(cli, "carry_on", lambda *a: None)
    monkeypatch.setattr(ChatApp, "run", run)
    assert cli.main(["--orchestrator", "claude"]) == 0
    after = windows[-1]
    assert (after.options.model, after.options.effort) == ("luna", None) and "effort" not in after.saved_start

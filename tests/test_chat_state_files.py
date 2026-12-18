"""Files two abc windows write at once: the model lists (`models_seen`) and a page kept (`pages/store.py`). Windows
refuses a file's replace while another process has it open; each write tries again, and the model lists are read
again at each try, so one window's or one agent's update never undoes another's."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from agent_bridge.chat import models_seen
from agent_bridge.chat.contract import ModelChoice
from agent_bridge.chat.pages import store
from agent_bridge.chat.pages.extract import Doc
from agent_bridge.model_names import load


def test_an_agents_update_refused_once_is_kept_beside_what_another_window_wrote_meanwhile(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    models_seen.remember(tmp_path, "agy", [ModelChoice("neon", "Neon")], (), "neon", None)
    real, refused = os.replace, []

    def replace(source: str, target: str) -> None:
        if not refused:  # another window has the file open, and writes Codex's list before this window tries again
            refused.append(source)
            monkeypatch.setattr(models_seen.os, "replace", real)
            models_seen.refreshed(tmp_path, "codex", [ModelChoice("luna", "Luna")], now=5.0)
            monkeypatch.setattr(models_seen.os, "replace", replace)
            raise PermissionError(13, "in use")
        real(source, target)

    monkeypatch.setattr(models_seen.os, "replace", replace)
    models_seen.remember(tmp_path, "claude", [ModelChoice("opus", "Opus")], ("high",), "opus", "high")
    saved = load(tmp_path)
    assert refused and saved["claude"]["model"] == "opus" and saved["agy"]["model"] == "neon"
    assert saved["codex"]["listed"] == ["Luna"]
    assert sorted(p.name for p in (tmp_path / "chat").iterdir()) == ["models.json"]  # no temp file left


def test_a_page_whose_replace_is_refused_once_is_still_kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real, refused = Path.replace, []

    def replace(self: Path, target: Path) -> Path:
        if not refused:
            refused.append(self)
            raise PermissionError(13, "in use")
        return real(self, target)

    monkeypatch.setattr(Path, "replace", replace)
    kept = store.Kept("https://a.example/", "https://a.example/", "plain", "", 1.0, Doc("A", "text", ["one", "two"]))
    store.keep(tmp_path, kept)
    found = store.find(tmp_path, "https://a.example/")
    assert refused and found is not None and found.doc.lines == ["one", "two"]
    assert [p.suffix for p in tmp_path.iterdir()] == [".db"]

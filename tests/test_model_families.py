"""A model asked for by its family's name alone reaches the provider as an id it knows."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from agent_bridge.backends import codex
from agent_bridge.backends.nvidia import resolve_nvidia_model
from agent_bridge.config import Settings


def _listed(home: Path, *models: tuple[str, str]) -> None:
    (home / "models_cache.json").write_text(
        json.dumps({"models": [{"slug": slug, "visibility": seen} for slug, seen in models]}), encoding="utf-8")


def test_codex_takes_the_newest_listed_model_of_the_family(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(codex, "user_codex_home", lambda: tmp_path)
    assert codex.codex_family_model("luna") == "luna"  # no list: as asked
    _listed(tmp_path, ("gpt-5.9-luna", "list"), ("gpt-6-luna", "list"), ("gpt-7-luna", "hide"), ("gpt-6.1-sol", "list"))
    assert codex.codex_family_model("Luna") == "gpt-6-luna"
    assert [codex.codex_family_model(name) for name in ("gpt-5.9-luna", "terra", "gpt")] == ["gpt-5.9-luna", "terra", "gpt"]


def test_nvidias_family_name_is_the_configured_model_and_an_id_is_itself() -> None:
    settings = replace(Settings.from_env(), default_nvidia_model="nvidia/some-nemotron")
    assert resolve_nvidia_model(settings, "Nemotron") == "nvidia/some-nemotron"
    assert resolve_nvidia_model(settings, "moonshotai/other") == "moonshotai/other"

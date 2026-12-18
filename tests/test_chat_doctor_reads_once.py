"""`abc doctor` reads abc's settings file once for all its rows, and still shows what each row shows."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from test_chat_doctor import _a_window, _doctor, _never_the_real_home, home  # noqa: F401 - the fixtures

from agent_bridge.chat import settings


def test_doctor_reads_abcs_settings_once_for_every_row(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    file = home / "state" / "chat" / settings.FILE_NAME
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(json.dumps({"trace": "off"}), encoding="utf-8")
    real, read = settings.load_settings, []

    def load(path: Path) -> settings.Settings:
        read.append(path)
        return real(path)

    monkeypatch.setattr(settings, "load_settings", load)
    code, lines = _doctor(home, json_out=False)
    assert len(read) == 1
    assert any(line.startswith("ok") and " settings " in f" {line} " and "reads" in line for line in lines)
    assert any("Tracing" in line for line in lines) and any("abc's own additions" in line for line in lines)

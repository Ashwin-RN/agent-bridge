"""Codex takes an image as a file: one held in memory is written to a file off the event loop, so a big paste does
not hold up the window. The route plays a recording through the stand-in; no CLI starts."""

from __future__ import annotations

import os
import threading
from pathlib import Path

import pytest
from test_chat_codex import RIVERS, Session, until

from agent_bridge.chat import codex
from agent_bridge.chat.contract import ImageAttachment, TurnEnded


async def test_a_pasted_image_is_written_to_its_file_off_the_event_loop(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    writers: list[str] = []
    real = os.fdopen

    def fdopen(fd: int, *args, **kwargs):
        writers.append(threading.current_thread().name)
        return real(fd, *args, **kwargs)

    monkeypatch.setattr(codex.os, "fdopen", fdopen)
    s = Session(tmp_path, "stream")
    await s.ready()
    await s.orch.send(RIVERS, [ImageAttachment(data=b"\x89PNG pasted")])
    await until(lambda: len(s.params("turn/start")) == 1)
    written = Path(s.params("turn/start")[0]["input"][0]["path"])
    assert written.read_bytes() == b"\x89PNG pasted"
    assert writers and threading.main_thread().name not in writers
    await s.until(lambda e: isinstance(e, TurnEnded))
    await s.close()

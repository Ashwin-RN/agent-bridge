"""An image the Claude Code route is given by its path (`claude._image_blocks`, `images.attachment_bytes`): checked as
one held in memory is, and read off the event loop. The route plays a recording through the stand-in; no CLI starts."""

from __future__ import annotations

import base64
import threading
from pathlib import Path

import pytest
from test_chat_claude import Session, _ready, _steps

from agent_bridge.chat import claude
from agent_bridge.chat.contract import MAX_IMAGE_BYTES, ImageAttachment, OrchestratorError, TurnStarted


def _sized(path: Path, size: int) -> Path:
    with open(path, "wb") as handle:
        handle.truncate(size)
    return path


@pytest.mark.parametrize("size", [0, MAX_IMAGE_BYTES + 1], ids=["empty", "too-large"])
async def test_an_image_file_that_is_empty_or_too_large_is_refused_before_a_turn_opens(tmp_path: Path,
                                                                                        size: int) -> None:
    file = _sized(tmp_path / "shot.png", size)
    line = (claude.IMAGE_NO_BYTES.format(name=str(file)) if not size else
            claude.IMAGE_TOO_LARGE.format(name=str(file), size=size, limit=MAX_IMAGE_BYTES))
    s = Session(tmp_path, "image")
    await _ready(s)
    with pytest.raises(OrchestratorError) as raised:
        await s.orch.send("What colour?", [ImageAttachment(path=str(file))])
    assert str(raised.value) == line
    assert [m for m in s.written() if m.get("type") == "user"] == []
    await s.close()
    assert not [e for e in s.events if isinstance(e, TurnStarted)]


async def test_an_image_file_is_read_off_the_event_loop_and_sent_as_its_bytes(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sent = next(step["msg"] for step in _steps("image") if step["dir"] == "out" and step["msg"]["type"] == "user")
    png = base64.b64decode(sent["message"]["content"][0]["source"]["data"])
    file = tmp_path / "red.png"
    file.write_bytes(png)
    readers: list[str] = []
    real = claude.attachment_bytes

    def reading(attachment: ImageAttachment) -> bytes:
        readers.append(threading.current_thread().name)
        return real(attachment)

    monkeypatch.setattr(claude, "attachment_bytes", reading)
    s = Session(tmp_path, "image")
    await _ready(s)
    await s.turn("What single colour fills this image? Reply with one word.",
                 attachments=[ImageAttachment(path=str(file))])
    assert [m for m in s.written() if m["type"] == "user"][0] == sent
    assert readers and threading.main_thread().name not in readers
    await s.close()

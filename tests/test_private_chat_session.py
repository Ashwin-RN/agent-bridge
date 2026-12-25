"""The private chat through the window's session: beside the agent's conversation, and with nothing of it going there."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from test_abc_agent_session import make  # noqa: F401
from test_abc_key import READY, Starter, turn
from test_private_chat_talk import KEY, Ollama, alive, calls, ollama, says  # noqa: F401

from agent_bridge.chat.contract import OrchestratorError, SessionReady, TurnEnded
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.chat.tools import private


@pytest.fixture
async def window(make, tmp_path):  # noqa: F811
    lead = ScriptedOrchestrator(READY, [turn("a"), turn("b")])
    session, window = await make(Starter(tmp_path / "shop", claude=[lead]))
    await window.until(SessionReady)
    session.settings.private_model = "small:4b"
    yield session, window, lead
    await session.close()


async def pieces_of(session, *yes: bool) -> list[dict]:
    pieces, answers = [], iter(yes)
    while not pieces or pieces[-1]["kind"] != "end":
        for piece in await asyncio.wait_for(session.private_next(), 20):
            pieces.append(piece)
            if piece["kind"] == "ask":
                await session.private_answer(piece["id"], next(answers))
    return pieces


async def test_what_is_said_there_reaches_neither_the_agent_nor_an_event_nor_the_disk(ollama: Ollama, window, tmp_path: Path) -> None:  # noqa: F811
    session, seen, lead = window
    ollama.will(calls("put_in_env", path=".env", name="API_KEY", value=KEY), says(f"{KEY} is in."))
    assert await session.private_ready() == "small:4b"
    await session.private_say(f"Put {KEY} in .env as API_KEY")
    with pytest.raises(OrchestratorError, match="still answering"):
        await session.private_say("And another")
    await session.submit("work")  # the agent works on meanwhile
    pieces = await pieces_of(session, True)
    await seen.until(TurnEnded)
    assert KEY in json.dumps(pieces) and (tmp_path / "shop" / ".env").read_text(encoding="utf-8") == f"API_KEY={KEY}\n"
    assert KEY not in repr(seen.told) and [call.args[0] for call in lead.called("send")] == ["work"]
    await session.close()
    held = [file.name for file in tmp_path.rglob("*") if file.is_file() and file.parent != ollama.folder and KEY.encode() in file.read_bytes()]
    assert held == [".env"]


async def test_the_model_is_stopped_with_abc_also_in_the_middle_of_a_question(ollama: Ollama, window) -> None:  # noqa: F811
    session, _, _ = window
    ollama.will(calls("new_file", path="a.txt", text="x"))
    await session.private_say("Make a.txt")
    assert (await asyncio.wait_for(session.private_next(), 20))[0]["kind"] == "ask"
    pid = ollama.lines("started.jsonl")[0]["pid"]
    assert alive(pid)
    await session.close()
    assert not alive(pid)


async def test_what_is_missing_is_said_when_the_chat_is_opened(ollama: Ollama, window) -> None:  # noqa: F811
    session, _, _ = window
    ollama.models({"name": "another:1b"})
    with pytest.raises(OrchestratorError, match="ollama pull small:4b"):
        await session.private_ready()


async def test_a_fault_at_its_start_is_said_and_does_not_end_the_window(ollama: Ollama, window, tmp_path: Path, monkeypatch) -> None:  # noqa: F811
    session, _, _ = window

    def unreadable(*given):
        raise private.KeysError("Your keys cannot be read.")

    ollama.will()
    monkeypatch.setattr(private, "names", unreadable)
    assert await session.private_ready() == "small:4b"
    assert "Your keys cannot be read." in ollama.lines("asked.jsonl")[0]["messages"][0]["content"]

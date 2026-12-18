"""Old big results are deleted beside the first agent's start, not before it: the start is made while they go."""

from __future__ import annotations

import threading

from test_session import READY, Starter, make  # noqa: F401 - the fixture

from agent_bridge.chat import kept, session as session_mod
from agent_bridge.chat.contract import SessionReady
from agent_bridge.chat.scripted import ScriptedOrchestrator


async def test_old_results_are_deleted_while_the_first_start_is_made(make, tmp_path, monkeypatch):  # noqa: F811
    opening, dropping, seen = threading.Event(), threading.Event(), []
    real = kept.drop_old

    def drop_old(*args, **kwargs):
        dropping.set()
        seen.append(opening.wait(5))  # the start is being made meanwhile
        return real(*args, **kwargs)

    class Opening(Starter):
        def open(self, *args, **kwargs):
            seen.append(dropping.wait(5))  # and they are already going when the start is made
            opening.set()
            return super().open(*args, **kwargs)

    monkeypatch.setattr(session_mod.kept, "drop_old", drop_old)
    one, window = await make(Opening(tmp_path, claude=[ScriptedOrchestrator(READY)]))
    await window.until(SessionReady)
    assert seen == [True, True]
    await one.close()

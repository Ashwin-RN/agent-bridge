"""The facts a model is picked by, kept fresh by the bridge itself: what each plan lists, and the public scores.

abc's windows read both as they stay open (`chat/fresh.py`). A bridge with no window open reads them here, beside a job
it was asked for and never in its way: each at most once a day (`EVERY`), whoever read it last, and one that could not
be read again after `RETRY`. A reading is claimed under a lock before it is made (`claim`), so of many bridges one
reads. No message is sent and no model is asked, so no plan is used: Claude Code, Codex and agy say what they list as
they say what is left of a plan. NVIDIA's and OpenRouter's lists are left to abc, whose check of them sends requests.

`/update off` in abc, or `AGENT_BRIDGE_REFRESH=off`, stops all of it. Only the program itself reads (`server.main`), not
a server made in a test, and a bridge inside a job starts none, as it is refused `run`."""

from __future__ import annotations

import asyncio
import contextlib
import json
import threading
import time
from collections.abc import Awaitable, Callable
from datetime import date
from pathlib import Path
from typing import Any

EVERY = 24 * 3600.0
RETRY = 4 * 3600.0
OLD = 14 * 24 * 3600.0  # facts older than this are named beside a pick
LOCK_FOR = 2.0  # seconds a claim waits for another process's
PLANS = ("claude", "codex", "agy")


def claim(state_dir: Path, name: str, now: float) -> bool:
    """Takes the reading of `name` for this process; False when another took it within `RETRY`, and when that cannot be
    told or kept for certain (the lock not had, the file not read or not written): a later job looks again."""
    from agent_bridge.chat.models_seen import write_json
    from agent_bridge.chat.settings import locked

    path = Path(state_dir) / "chat" / "refresh.json"

    def tried() -> dict[str, Any]:
        try:
            kept = json.loads(path.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            return {}
        return kept if isinstance(kept, dict) else {}

    with contextlib.suppress(OSError), locked(path, wait=LOCK_FOR) as held:
        if not held:
            return False
        before = tried()
        last = before.get(name)
        if isinstance(last, (int, float)) and 0 <= now - last < RETRY:
            return False
        write_json(path, {**before, name: now})
        return tried().get(name) == now
    return False


def wanted(settings: Any) -> bool:
    """Whether the owner lets the bridge ask. Not when what the settings file says of it cannot be read: it may be no."""
    from agent_bridge.chat.settings import load_settings

    kept = load_settings(settings.state_dir / "chat" / "config.json")
    return settings.refresh != "off" and not kept.updates_unknown and kept.updates != "off"


def _due(settings: Any, now: float) -> list[str]:
    """The plans on this PC whose list is a day old, claimed."""
    from agent_bridge.backends.registry import get_adapter
    from agent_bridge.chat.models_seen import read_at
    from agent_bridge.pick import AGENTS

    out = []
    for agent in PLANS:
        if 0 <= now - read_at(settings.state_dir, agent) < EVERY:
            continue
        try:
            get_adapter(AGENTS[agent]).resolve_command(settings)
        except Exception:  # noqa: BLE001 - not on this PC
            continue
        if claim(settings.state_dir, agent, now):
            out.append(agent)
    return out


async def refresh(settings: Any, *, now: float | None = None, read: Callable[..., Awaitable[Any]] | None = None,
                  get: Callable[[str], list[dict[str, Any]]] | None = None) -> None:
    """Reads what is due. What cannot be read leaves what there was."""
    now = time.time() if now is None else now
    if await asyncio.to_thread(wanted, settings):
        await asyncio.gather(_lists(settings, now, read), _scores(settings.state_dir, now, get), return_exceptions=True)


async def _lists(settings: Any, now: float, read: Callable[..., Awaitable[Any]] | None) -> None:
    from agent_bridge.chat import fresh, models_seen

    agents = await asyncio.to_thread(_due, settings, now)

    async def one(agent: str) -> None:
        found = await (read or fresh.read)(agent, settings)
        if found is not None and found.models:
            await asyncio.to_thread(models_seen.refreshed, settings.state_dir, agent, found.models, found.efforts,
                                    plan=found.plan, now=now, told=False)

    await asyncio.gather(*(one(agent) for agent in agents), return_exceptions=True)


async def _scores(state_dir: Path, now: float, get: Callable[[str], list[dict[str, Any]]] | None) -> None:
    """On a thread that does not hold up the end of the program: the source may take its time to answer."""
    from agent_bridge import scores

    loop, done = asyncio.get_running_loop(), asyncio.Event()

    def reading() -> None:
        with contextlib.suppress(Exception):
            scores.refresh(state_dir, now=now, get=get or scores.fetch)
        with contextlib.suppress(RuntimeError):  # the loop has ended meanwhile
            loop.call_soon_threadsafe(done.set)

    threading.Thread(target=reading, name="scores", daemon=True).start()
    await done.wait()


def old(state_dir: Path, agent: str, now: float | None = None) -> str | None:
    """The day of the oldest facts a pick of one of `agent`'s models rests on, when that is more than `OLD` ago."""
    from agent_bridge import scores
    from agent_bridge.chat.models_seen import read_at

    now = time.time() if now is None else now
    read = min(at for at in (scores.read_at(state_dir), read_at(state_dir, agent) or None) if at is not None)
    return date.fromtimestamp(read).isoformat() if now - read > OLD else None

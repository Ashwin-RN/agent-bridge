"""One short talk with a CLI that speaks JSON lines: start it, write the requests, read until each is answered, stop
it. For questions a CLI answers about itself (its models, the plan's limits): no message is sent, nothing is spent."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any

LINE_MAX = 4 * 1024 * 1024


async def ask(cmd: Sequence[str], requests: Sequence[Mapping[str, Any]], answer: Callable[[dict[str, Any]], str | None],
              wanted: int, *, env: dict[str, str] | None = None, timeout_seconds: float = 12.0) -> dict[str, dict[str, Any]]:
    """The lines `answer` names (it gives the id a line answers, or None), by that id, once `wanted` have come. Fewer
    when the CLI ended or the time ran out; an error in starting it is raised."""
    from agent_bridge.process_control import spawn_managed_process

    deadline = time.monotonic() + timeout_seconds
    found: dict[str, dict[str, Any]] = {}
    managed = None
    try:
        proc, managed = await spawn_managed_process(
            *cmd, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            timeout=timeout_seconds, env=env)
        assert proc.stdin is not None and proc.stdout is not None
        proc.stdin.write("".join(json.dumps(r) + "\n" for r in requests).encode("utf-8"))
        await asyncio.wait_for(proc.stdin.drain(), max(0.05, deadline - time.monotonic()))
        held = b""
        while len(found) < wanted:
            chunk = await asyncio.wait_for(proc.stdout.read(65_536), max(0.05, deadline - time.monotonic()))
            if not chunk:
                break
            held += chunk
            *lines, held = held.split(b"\n")
            for line in lines:
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                key = answer(obj) if isinstance(obj, dict) else None
                if key is not None:
                    found[key] = obj
            if len(held) > LINE_MAX:
                break
    except (TimeoutError, asyncio.TimeoutError, ConnectionError):
        pass
    finally:
        if managed is not None:
            await managed.terminate()
    return found

"""Start the `abc-tools` server as its own process over stdio, as a CLI would, and talk to it through an MCP client."""

from __future__ import annotations

import json
import os
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

LAUNCH = ["-I", "-m", "agent_bridge.toolsvc"]


def server_env(root: Path, state: Path, *, session: str | None = "sess-1", offer: str | None = None,
               extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("ABC_TOOLS_")}
    env["ABC_TOOLS_ROOT"] = str(root)
    env["AGENT_BRIDGE_STATE_DIR"] = str(state)
    if session is not None:
        env["ABC_TOOLS_SESSION"] = session
    if offer is not None:
        env["ABC_TOOLS_OFFER"] = offer
    env.update(extra or {})
    return env


@asynccontextmanager
async def tools_server(root: Path, state: Path, *, session: str | None = "sess-1", offer: str | None = None,
                       args: list[str] | None = None, extra: dict[str, str] | None = None
                       ) -> AsyncIterator[ClientSession]:
    params = StdioServerParameters(command=sys.executable, args=args or LAUNCH,
                                   env=server_env(root, state, session=session, offer=offer, extra=extra),
                                   cwd=str(root))
    async with stdio_client(params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as client:
            await client.initialize()
            yield client


def text(result: Any) -> str:
    return "\n".join(part.text for part in result.content if getattr(part, "type", "") == "text")


def counts(state: Path) -> list[dict[str, Any]]:
    path = state / "results" / "tools.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def project(tmp_path: Path) -> tuple[Path, Path]:
    """A project folder and a state folder, apart, under the test's own temp folder."""
    root = tmp_path / "project"
    root.mkdir()
    state = tmp_path / "state"
    return root, state

"""Installing a newer Claude Code or Codex, in the terminal, once abc's window has closed.

Each CLI's own `update` command does it, Codex's through the launcher of its package (`_updater`). Codex cannot be
replaced on Windows while it runs, so with another `codex` at work nothing is tried; Claude Code puts a new version
beside the running one. The update is given no provider's key (`keyed.without_keys`). Afterwards abc asks the CLI for its version and its models, as it will at the next start: one
that does not answer is said, with the command that puts the version before back. abc does not run that command by
itself."""

from __future__ import annotations

import asyncio
import csv
import io
import os
import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from agent_bridge.backends.keyed import without_keys
from agent_bridge.chat import fresh

WAIT_SECONDS = 600
BACK = {"claude": "claude install {have}", "codex": "npm install -g @openai/codex@{have}"}
STARTING = "Updating {agent} from {have} to {latest}..."
IN_USE = "{agent} is running in another window, so it was not updated. /update there, or run: {command} update"
FAILED = "{agent} was not updated (its update command ended with {code}). It stays at {have}."
DONE = "{agent} is now {now}, and abc can talk to it."
BROKEN = "{agent} is now {now}, but abc got no answer from it. To go back: {back}"


def running(name: str) -> bool:
    """Whether a program of that name runs now. True when it cannot be told."""
    try:
        if sys.platform == "win32":
            out = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True, timeout=20,
                                 errors="replace", check=True).stdout
            names = [row[0].lower() for row in csv.reader(io.StringIO(out)) if row]
            return f"{name}.exe" in names
        out = subprocess.run(["ps", "-A", "-o", "comm="], capture_output=True, text=True, timeout=20, check=True).stdout
        return name in {line.strip().rsplit("/", 1)[-1] for line in out.splitlines()}
    except (OSError, subprocess.SubprocessError):
        return True


def _updater(command: list[str]) -> list[str]:
    """The command whose `update` works. abc runs the program inside Codex's npm package, but only the package's
    launcher tells that program what installed it (npm, pnpm, bun): asked directly, it updates nothing."""
    node = shutil.which("node")
    for folder in Path(command[0]).parents:
        launcher = folder / "codex" / "bin" / "codex.js"
        if node and folder.name == "@openai" and launcher.is_file():
            return [node, str(launcher)]
    return command


def install(wanted: Sequence[fresh.Outdated], settings: Any, *, say: Callable[[str], None] = print,
            running: Callable[[str], bool] = running) -> None:
    for one in wanted:
        agent = fresh.TOOLS[one.agent]
        if one.agent == "codex" and running("codex"):
            say(IN_USE.format(agent=agent, command=one.agent))
            continue
        say(STARTING.format(agent=agent, have=one.have, latest=one.latest))
        try:
            code: Any = subprocess.run([*_updater(fresh.command(one.agent, settings)), "update"],
                                       timeout=WAIT_SECONDS, env=without_keys(os.environ, settings)).returncode
        except (OSError, subprocess.SubprocessError) as exc:
            code = type(exc).__name__
        now, listed = asyncio.run(_after(one.agent, settings))
        if code != 0 and now == one.have:
            say(FAILED.format(agent=agent, code=code, have=one.have))
        elif now is None or listed is None:
            say(BROKEN.format(agent=agent, now=now or "changed", back=BACK[one.agent].format(have=one.have)))
        elif now == one.have:
            say(FAILED.format(agent=agent, code=code, have=one.have))
        else:
            say(DONE.format(agent=agent, now=now))


async def _after(agent: str, settings: Any) -> tuple[str | None, Any]:
    return await fresh.installed(agent, settings), await fresh.read(agent, settings)

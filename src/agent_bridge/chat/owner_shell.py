"""What the owner asks of the window's folder: its files for `@`, and a command run for `!`."""

from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from agent_bridge.process_control import communicate_managed, spawn_managed_process

MOST_FILES = 50_000
SKIPPED = frozenset({".git", "node_modules", "__pycache__", ".venv", "venv"})
SHELL_SECONDS = 120.0
NOTE_CHARS = 20_000  # of a command's output given to the agent: the start and the end
NOTE = "[The owner ran this command here, in abc's shell mode; it is given for context.]\n$ {command}\n{result}"


def files_in(folder: str) -> list[str]:
    """The folder's files by their paths from it, "/" between the parts: what Git tracks or would, else a walk."""
    try:
        got = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=folder,
                             capture_output=True, stdin=subprocess.DEVNULL, timeout=10,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if got.returncode == 0:
            names = got.stdout.decode("utf-8", "replace").split("\0")
            return sorted({name for name in names if name})[:MOST_FILES]
    except (OSError, subprocess.SubprocessError):
        pass
    found: list[str] = []
    for root, dirs, names in os.walk(folder):
        dirs[:] = sorted(d for d in dirs if d not in SKIPPED)
        found += [(Path(root) / name).relative_to(folder).as_posix() for name in sorted(names)]
        if len(found) >= MOST_FILES:
            break
    return found[:MOST_FILES]


def shell_argv(command: str) -> list[str]:
    if sys.platform == "win32":
        return ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                f"[Console]::OutputEncoding=[Text.Encoding]::UTF8; {command}"]
    return [os.environ.get("SHELL") or "/bin/sh", "-c", command]


@dataclass(frozen=True)
class ShellResult:
    output: str
    exit_code: int | None
    stopped: bool = False  # ended by the time limit


async def run_shell(command: str, folder: str, seconds: float = SHELL_SECONDS) -> ShellResult:
    """Runs the owner's command in `folder`, its whole process tree ended at the limit or when this is cancelled."""
    proc, managed = await spawn_managed_process(*shell_argv(command), cwd=folder, timeout=seconds)
    try:
        out, err, _ = await communicate_managed(proc, managed, timeout=seconds)
    except TimeoutError:
        return ShellResult("", None, stopped=True)
    finally:
        await managed.terminate()
    text = "\n".join(part for part in (raw.decode("utf-8", "replace").strip("\r\n") for raw in (out, err)) if part)
    return ShellResult(text.replace("\r\n", "\n"), proc.returncode)


def note(command: str, result: ShellResult) -> str:
    """The command and what it gave, as the agent gets them with the owner's next message."""
    text = result.output or "(no output)"
    if len(text) > NOTE_CHARS:
        half = NOTE_CHARS // 2
        text = f"{text[:half]}\n… {len(text) - NOTE_CHARS} characters left out …\n{text[-half:]}"
    end = "(stopped at the time limit)" if result.stopped else f"(exit code {result.exit_code})"
    return NOTE.format(command=command, result=f"{text}\n{end}")

"""`/review` on the Codex route: the check made with `git` before anything is written, the target sent with
`review/start`, and the review turn's text.

`CodexOrchestrator.run_command("review", argument)` uses this module; see the "Commands" part of `codex.py`'s
docstring for what Codex 0.172.0 was seen to do and what is built on it. Nothing here writes to Codex.

The check. Codex checks no target itself (it ran a whole review turn for a branch that does not exist), so
abc does, with `git` in the session's folder, before it spends a turn:

1. `git rev-parse --is-inside-work-tree`: the folder must be inside a Git work tree;
2. `/review` alone: `git status --porcelain --untracked-files=normal` must list something (staged, unstaged
   or untracked), whatever the user's own `status.showUntrackedFiles` says;
3. `/review NAME`: NAME must not start with "-" (refused here, before any `git` call), and
   `git rev-parse --verify --quiet --end-of-options NAME^{commit}` must name a commit.

All of it runs within one deadline (`CHECK_SECONDS`) in a child process that does not block the event loop;
a `git` that is missing, fails to start or does not answer in time is one line too. One step is let off: when
the folder is a work tree and only step 2 runs out of time (a folder too large to list), the review may
start, since that step only saves a turn. Each failure is one
line fit to show; `check` returns None when the review may start.
"""

from __future__ import annotations

import asyncio
import shutil
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

REVIEW = "review/start"
CHECK_SECONDS = 5.0  # all the git calls of one check, start-up included

REVIEW_WAIT = "A turn is running. Wait for it to end, then run /review again."
# The window switched sessions while git checked the folder: the review was asked for in the session it left.
REVIEW_SESSION_CHANGED = "Nothing was reviewed: the session changed while git checked the folder. Run /review again."
REVIEWING = "Reviewing the uncommitted changes."
REVIEWING_BRANCH = "Reviewing the changes against {branch}."
REVIEW_REFUSED = "Codex did not start the review: {message}"

NOT_GIT = "There is nothing to review: {folder} is not in a Git repository."
NOTHING = "There is nothing to review: {folder} has no staged, unstaged or untracked changes."
NO_BRANCH = "Git knows no branch or commit named {name} here, so there is nothing to review against."
OPTION_LIKE = "“{name}” cannot be a branch name to review against: it starts with “-”."
GIT_MISSING = "git was not found, so abc cannot check what there is to review. Nothing was sent to Codex."
GIT_SLOW = "git did not answer within {seconds:g} seconds, so nothing was sent to Codex."
GIT_FAILED = "git could not check {folder}, so nothing was sent to Codex: {why}"


@dataclass(frozen=True)
class Target:
    """What one `/review` asks Codex to review: the `target` of `review/start`, and the line the turn opens with."""

    wire: dict[str, Any]
    line: str


def target(argument: str) -> Target:
    """The target for the text typed after `/review`: nothing (or spaces) is the uncommitted changes, anything
    else is the name of a branch to review the changes against, trimmed. No commit or free-text target is built."""
    name = argument.strip()
    if not name:
        return Target({"type": "uncommittedChanges"}, REVIEWING)
    return Target({"type": "baseBranch", "branch": name}, REVIEWING_BRANCH.format(branch=name))


class _GitProblem(Exception):
    """A line fit to show: the check cannot be made."""


class _GitSlow(_GitProblem):
    """git did not answer within the check's deadline."""


async def check(folder: str, argument: str, *, git: Sequence[str] | None = None,
                seconds: float = CHECK_SECONDS) -> str | None:
    """None when there is something to review for `argument` in `folder`; else the one line that says why not.
    `git` is the argv that runs git (found on PATH when not given); tests pass a stand-in."""
    name = argument.strip()
    if name.startswith("-"):
        return OPTION_LIKE.format(name=name)  # never passed to git, where it could read as an option
    command = list(git) if git else None
    if command is None:
        found = shutil.which("git")
        if not found:
            return GIT_MISSING
        command = [found]
    deadline = time.monotonic() + max(0.01, seconds)
    try:
        code, out, err = await _run(command, ["rev-parse", "--is-inside-work-tree"], folder, deadline, seconds)
        if code != 0 or out.strip() != "true":
            if code == 0 or "not a git repository" in err.lower():
                return NOT_GIT.format(folder=folder)
            raise _GitProblem(GIT_FAILED.format(folder=folder, why=_first_line(err) or f"exit code {code}"))
        if not name:
            try:
                code, out, err = await _run(command, ["--no-optional-locks", "status", "--porcelain",
                                                      "--untracked-files=normal"], folder, deadline, seconds)
            except _GitSlow:
                # A folder too large to list in time. This step only saves a turn, so the review may start.
                return None
            if code != 0:
                raise _GitProblem(GIT_FAILED.format(folder=folder, why=_first_line(err) or f"exit code {code}"))
            return None if out.strip() else NOTHING.format(folder=folder)
        code, out, err = await _run(command, ["rev-parse", "--verify", "--quiet", "--end-of-options",
                                              f"{name}^{{commit}}"], folder, deadline, seconds)
        return None if code == 0 and out.strip() else NO_BRANCH.format(name=name)
    except _GitProblem as problem:
        return str(problem)


async def _run(command: list[str], args: list[str], folder: str, deadline: float,
               seconds: float) -> tuple[int, str, str]:
    """One git call within the check's deadline: (exit code, stdout, stderr). Raises `_GitProblem` with the line
    for a git that cannot be started or does not answer in time; the process is ended then."""
    from agent_bridge.process_control import communicate_managed, spawn_managed_process
    from agent_bridge.runners import probe_env

    env = probe_env()
    env.update({"LC_ALL": "C", "LANGUAGE": "C", "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0"})
    left = deadline - time.monotonic()
    if left <= 0:
        raise _GitSlow(GIT_SLOW.format(seconds=seconds))
    managed = None
    try:
        proc, managed = await spawn_managed_process(*command, *args, cwd=folder, stdin=asyncio.subprocess.DEVNULL,
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                                                    timeout=left, env=env)
        left = deadline - time.monotonic()
        if left <= 0:
            raise asyncio.TimeoutError()
        out, err, _ = await communicate_managed(proc, managed, timeout=left)
    except (asyncio.TimeoutError, TimeoutError):
        if managed is not None:
            await managed.terminate()
        raise _GitSlow(GIT_SLOW.format(seconds=seconds)) from None
    except FileNotFoundError:
        raise _GitProblem(GIT_MISSING) from None
    except OSError as exc:
        if managed is not None:
            await managed.terminate()
        raise _GitProblem(GIT_FAILED.format(folder=folder, why=f"{type(exc).__name__}: {exc}")) from None
    return (int(proc.returncode or 0), out.decode("utf-8", errors="replace"),
            err.decode("utf-8", errors="replace"))


def _first_line(text: str) -> str:
    return next((line.strip() for line in text.splitlines() if line.strip()), "")


class ReviewText:
    """The review's text, shown once (see Commands in `codex.py`). Codex sends it twice: as the `review` of the
    `exitedReviewMode` item, then as a completed `agentMessage` with the same text. A stopped review sends two
    different lines instead ("Reviewer failed to output a response.", then a message saying the review was
    interrupted). So the exit item's text is held: the message that follows shows it when it is the same text,
    and when it differs the held text is shown first as a line of its own. Held to the end of the turn with no
    message after it, it is the reply of a review that completed, and a line of one that did not."""

    def __init__(self) -> None:
        self.held: tuple[str, str | None] | None = None  # the exit item's text and id, not shown yet

    def exited(self, text: str, item_id: str | None) -> None:
        if text.strip():
            self.held = (text, item_id)

    def before_message(self, text: str) -> tuple[str, str | None] | None:
        """A completed `agentMessage` of the review is about to be shown: the held text to show first as a line,
        or None when there is none or the message is the same text."""
        held, self.held = self.held, None
        if held is None or held[0].strip() == text.strip():
            return None
        return held

    def at_end(self) -> tuple[str, str | None] | None:
        held, self.held = self.held, None
        return held

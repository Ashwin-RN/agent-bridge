"""`abc link-skills`: a skill put in the shared folder, `~/.agents/skills`, shows up in Claude Code and agy too, also
when they run outside abc.

Codex reads the shared folder by itself, and abc gives its agents what is in it (`skills.py`). Claude Code reads only
its own folder of skills, in abc's window as well, and agy outside abc only its own. So each skill they miss gets a link
there: a junction on Windows, which needs no special right, a symlink elsewhere. The command shows the links first and
makes them on a yes. It replaces, moves and deletes nothing: a name that is taken there, by a skill or by a link that
leads nowhere, is left as it is. It is a command of its own, not an option of `abc skill`, because that one runs without
a question (`agents/plain.py`) and this one writes.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agent_bridge.chat import tools_policy
from agent_bridge.chat.skills import FILE

FLAGS = {"--yes"}
USAGE = ("usage: abc link-skills [--yes]\n\nShow the skills in ~/.agents/skills that Claude Code and agy do not see, and "
         "link them there after a yes. --yes does not ask.")


@dataclass(frozen=True)
class Link:
    agent: str
    link: Path  # where the agent looks
    skill: Path  # the skill's real folder


def look(env: Mapping[str, str], home: Path | None = None) -> tuple[list[Link], list[Link]]:
    """The links that are missing, and the names that lead to something else there. An agent that has no folder of its
    own on this PC is left out."""
    places = tools_policy.Places.of(env)
    config = places.config_dir
    if home is not None and config == places.home / ".claude":  # no CLAUDE_CONFIG_DIR
        config = home / ".claude"
    home = home or places.home
    missing: list[Link] = []
    taken: list[Link] = []
    try:
        shared = sorted(path for path in (home / ".agents" / "skills").iterdir()
                        if not path.name.startswith(".") and (path / FILE).is_file())
    except OSError:
        return [], []
    for agent, own in (("Claude Code", config), ("agy", home / ".gemini" / "config")):
        for skill in shared if own.is_dir() else ():
            one = Link(agent, own / "skills" / skill.name, skill.resolve())
            if not os.path.lexists(one.link):
                missing.append(one)
            elif one.link.resolve() != one.skill:
                taken.append(one)
    return missing, taken


def make(one: Link) -> None:
    """Make one link. Raises `OSError`, as when the name was taken meanwhile."""
    one.link.parent.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(one.skill), str(one.link))
    else:
        one.link.symlink_to(one.skill, target_is_directory=True)


def doctor_line(env: Mapping[str, str], home: Path | None = None) -> str | None:
    """What `abc doctor` says when links are missing."""
    missing, _ = look(env, home)
    if not missing:
        return None
    names = ", ".join(sorted({one.link.name for one in missing}))
    return f"Skills in ~/.agents/skills that Claude Code or agy do not see: {names}. To link them: abc link-skills"


def main(argv: Sequence[str], *, environ: Mapping[str, str] | None = None, ask: Callable[[str], str] | None = None,
         tty: bool | None = None, out: Callable[[str], Any] = print) -> int:
    if set(argv) - FLAGS:
        out(USAGE)
        return 0 if set(argv) <= {*FLAGS, "-h", "--help"} else 2
    missing, taken = look(os.environ if environ is None else environ)
    for one in taken:
        out(f"Left as it is: {one.agent} has something else named {one.link.name}, {one.link}")
    if not missing:
        out("Every other skill in ~/.agents/skills is seen by Claude Code and agy." if taken else
            "Every skill in ~/.agents/skills is seen by Claude Code and agy.")
        return 0
    out("Links to add, so that the skills show up there too:")
    for one in missing:
        out(f"  {one.agent}: {one.link} -> {one.skill}")
    if "--yes" not in argv:
        if not (sys.stdin.isatty() if tty is None else tty):
            out("Nothing was linked: there is no terminal to ask on. --yes links them.")
            return 1
        try:
            reply = (ask or input)("Add them? [y/N] ")
        except EOFError:
            reply = ""
        if reply.strip().lower() not in ("y", "yes"):
            out("Nothing was linked.")
            return 1
    failed = 0
    for one in missing:
        try:
            make(one)
        except OSError as exc:
            failed += 1
            out(f"Not linked: {one.link}: {exc.strerror or exc}")
    out(f"{len(missing) - failed} linked. A conversation that is open keeps the skills it started with.")
    return 1 if failed else 0

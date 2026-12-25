"""What the model of the private chat is told of the place before the first question: the files there, the names of the
variables in env files and in Windows, and the names of the keys abc keeps. Names alone, never a value. So it goes to the
right file at once, and each look into a folder that it saves is an answer some ten seconds sooner.

It is read ahead with the rules, while the owner writes; as every hundred words take the model three seconds or so, it is
kept short, and says what it left out."""

from __future__ import annotations

import os
import sys
from collections.abc import Iterator
from pathlib import Path

from agent_bridge.chat.owner_shell import files_in
from agent_bridge.chat.private_chat import does
from agent_bridge.chat.tools import private
from agent_bridge.chat.tools.keys import KeysError
from agent_bridge.toolsvc.gate import Gate, Refused

TREE_MOST = 1500  # characters for the files, some 40 seconds' reading for four times that
FOLDER_MOST = 12  # names of one folder, so that a big one leaves room for the others
NAMES_MOST = 40  # of one env file, and of Windows
ENV_MOST = 6  # env files whose names are given
FOLDERS_MOST = 200  # that are looked into for env files, which Git does not list


def overview(root: str, state_dir: Path) -> str:
    gate = Gate(root, hidden=(state_dir,), secrets=True)
    own = [hidden.relative_to(gate.root).as_posix() + "/" for hidden in gate.hidden if gate.root in hidden.parents]  # abc's own folder
    files = [file for file in files_in(root) if not file.startswith(tuple(own))]
    envs = _env_files(root, files)
    lines = ["Files here:", *_tree(sorted({*files, *envs}))]
    for name in envs[:ENV_MOST]:
        try:
            text = gate.read(gate.resolve(name)).decode("utf-8-sig")
        except (Refused, OSError, UnicodeDecodeError):
            continue
        lines.append(f"Variables in {name}: {_some(does.names_in(text)) or 'none'}")
    try:
        lines.append(f"Keys abc keeps: {_some(private.names(state_dir)) or 'none'}")
    except KeysError as exc:
        lines.append(f"Keys abc keeps: {exc}")
    if theirs := _windows():
        lines.append(f"Windows variables of this account: {_some(theirs)}")
    return "\n".join(lines)


def _tree(files: list[str]) -> Iterator[str]:
    """One line for each folder, those nearest first, until there is no more room."""
    folders: dict[str, list[str]] = {}
    for file in files:
        folder, _, name = file.rpartition("/")
        folders.setdefault(folder, []).append(name)
    left = TREE_MOST
    order = sorted(folders, key=lambda folder: (folder.count("/") + bool(folder), folder))
    for at, folder in enumerate(order):
        names = sorted(folders[folder], key=lambda name: not does.ENV_FILE.search(name.lower()))
        more = f" and {len(names) - FOLDER_MOST} more" if len(names) > FOLDER_MOST else ""
        line = f"{folder or '.'}/: {', '.join(names[:FOLDER_MOST])}{more}"
        if len(line) > left:
            yield f"({len(order) - at} more folders: list_files shows them)"
            return
        left -= len(line)
        yield line


def _env_files(root: str, files: list[str]) -> list[str]:
    """Those in the folders that hold files of the project, the nearest first."""
    folders = sorted({file.rpartition("/")[0] for file in files} | {""}, key=lambda one: (one.count("/") + bool(one), one))
    found = []
    for folder in folders[:FOLDERS_MOST]:
        try:
            names = [one.name for one in os.scandir(os.path.join(root, folder)) if does.ENV_FILE.search(one.name.lower()) and one.is_file()]
        except OSError:
            continue
        found += [f"{folder}/{name}" if folder else name for name in sorted(names)]
    return found


def _windows() -> list[str]:
    if sys.platform != "win32":
        return []
    import winreg

    names = []
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, does.VARIABLES) as here:
            while True:
                names.append(winreg.EnumValue(here, len(names))[0])
    except OSError:  # after the last one
        return sorted(names)


def _some(names: list[str]) -> str:
    names = list(dict.fromkeys(names))
    return ", ".join(names[:NAMES_MOST]) + (f" and {len(names) - NAMES_MOST} more" if len(names) > NAMES_MOST else "")

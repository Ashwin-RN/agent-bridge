"""abc's own settings: `<state dir>/chat/config.json`, one JSON object.

    {"default_agent": "codex",
     "agents": {"codex": {"model": "...", "effort": "...", "mode": "..."}},
     "theme": "dark", "vim": false}

Every key is optional. Reading never stops abc: a missing file is no settings, said by nobody; a file that cannot be
read, or is not a JSON object, is left out as a whole, and a known key whose value has the wrong type is left out on
its own; either way abc goes on with its own defaults and `Settings.problem` is one plain line saying what was left
out. Reading never touches the file.

The file is written only when the user changes a setting (`Settings.save`), and then only that one key changes: the
file is read again just before, so a key another window saved meanwhile stays, and so does every key this abc does
not know, at any level (a later version's keys survive an older abc). The write is atomic (a temp file in the same
folder, then `os.replace`), so a write that fails leaves the old file as it was. A file that could not be read as a
whole is kept as `config.json.bad` first.

A permission mode that asks nothing is never saved (`NEVER_SAVED_MODES`): `save` refuses one, and one found in the
file is left out when it is read. `theme` and `vim` are kept here for the parts of abc that use them.

Nothing here imports Textual: the command line, `abc doctor` and `abc -p` read the settings without the screen.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agent_bridge.config import state_dir_from_env

FILE_NAME = "config.json"
BAD_SUFFIX = ".bad"
AGENT_KEYS = ("model", "effort", "mode")  # what is saved for each agent

# The modes in which an agent acts without asking and is not held to the project folder: Claude Code's
# `bypassPermissions` and Codex's `full-access` (NVIDIA's are Codex's). abc never saves one, so it never starts in one
# unasked. Kept here as words, so the command line need not load a route to read the settings; a test pins that this
# holds every route's `Capabilities.unattended_modes`.
NEVER_SAVED_MODES = frozenset({"bypassPermissions", "full-access"})

UNREADABLE = "abc could not read its settings file {path}. It starts with its own defaults."
BAD_VALUES = "abc left out what it could not read in its settings file {path}: {keys}. It uses its own defaults there."
MODE_NOT_SAVED = ("abc left out the mode {mode} saved for {agent} in {path}. That mode asks nothing, so abc never "
                  "starts in it from the settings file.")
NOT_WRITTEN = "abc could not save the setting in {path}, so it holds for this window only."


def default_settings_path() -> Path:
    return state_dir_from_env() / "chat" / FILE_NAME


@dataclass
class Settings:
    """What the settings file holds, every value checked. `problem` is the one line about what was left out when
    it was read, or None."""

    path: Path | None
    default_agent: str | None = None
    agents: dict[str, dict[str, str]] = field(default_factory=dict)
    theme: str | None = None
    vim: bool | None = None
    problem: str | None = None

    def agent(self, name: str) -> dict[str, str]:
        """The saved model, effort and mode of one agent, those that are saved."""
        return dict(self.agents.get(name, {}))

    def save(self, key: tuple[str, ...], value: str | bool | None) -> str | None:
        """Saves one setting, or removes it when `value` is None: `("default_agent",)`, `("theme",)`, `("vim",)` or
        `("agents", NAME, "model" | "effort" | "mode")`. Only that key of the file changes. None when it was written;
        else the line saying the setting holds for this window only (it holds here all the same). Raises ValueError
        for a key it does not know, a value of the wrong type, or a mode that asks nothing."""
        _check(key, value)
        if self.path is None:  # no file: the setting lives in this object only
            self._set_memory(key, value)
            return None
        raw, whole = _read_raw(self.path)
        try:
            if whole is not None and self.path.exists():
                shutil.copyfile(self.path, self.path.with_name(self.path.name + BAD_SUFFIX))
                raw = {}
            _patch(raw, key, value)
            _write_atomic(self.path, raw)
        except OSError:
            self._set_memory(key, value)
            return NOT_WRITTEN.format(path=self.path)
        values, _ = _clean(raw, self.path)
        self.default_agent, self.agents, self.theme, self.vim = (values.default_agent, values.agents, values.theme,
                                                                 values.vim)
        return None

    def _set_memory(self, key: tuple[str, ...], value: str | bool | None) -> None:
        if key[0] == "agents":
            entry = self.agents.setdefault(key[1], {})
            if value is None:
                entry.pop(key[2], None)
                if not entry:
                    self.agents.pop(key[1], None)
            else:
                entry[key[2]] = value  # type: ignore[assignment]
        else:
            setattr(self, key[0], value)


def load_settings(path: Path | None) -> Settings:
    """The settings in `path`: empty for a missing file (or None), never raising. The file is only read."""
    if path is None:
        return Settings(None)
    raw, whole = _read_raw(path)
    if whole is not None:
        return Settings(path, problem=UNREADABLE.format(path=path))
    values, problems = _clean(raw, path)
    values.problem = " ".join(problems) or None
    return values


def _read_raw(path: Path) -> tuple[dict[str, Any], str | None]:
    """The file's object as it is, and None; or an empty object and why it could not be read as a whole. A missing
    file is an empty object."""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return {}, None
    except (OSError, UnicodeDecodeError) as exc:
        return {}, type(exc).__name__
    try:
        raw = json.loads(text)
    except ValueError as exc:
        return {}, type(exc).__name__
    if not isinstance(raw, dict):
        return {}, "not an object"
    return raw, None


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _clean(raw: Mapping[str, Any], path: Path) -> tuple[Settings, list[str]]:
    """The known keys whose values have the right type, and the lines about what was left out."""
    settings = Settings(path)
    bad: list[str] = []
    dropped: list[str] = []
    if "default_agent" in raw:
        if _text(raw["default_agent"]):
            settings.default_agent = raw["default_agent"]
        else:
            bad.append("default_agent")
    if "theme" in raw:
        if isinstance(raw["theme"], str):
            settings.theme = raw["theme"]
        else:
            bad.append("theme")
    if "vim" in raw:
        if isinstance(raw["vim"], bool):
            settings.vim = raw["vim"]
        else:
            bad.append("vim")
    agents = raw.get("agents")
    if "agents" in raw and not isinstance(agents, dict):
        bad.append("agents")
    elif isinstance(agents, dict):
        for name, entry in agents.items():
            if not isinstance(entry, dict):
                bad.append(f"agents.{name}")
                continue
            kept: dict[str, str] = {}
            for key in AGENT_KEYS:
                if key not in entry:
                    continue
                value = entry[key]
                if not _text(value):
                    bad.append(f"agents.{name}.{key}")
                elif key == "mode" and value in NEVER_SAVED_MODES:
                    dropped.append(MODE_NOT_SAVED.format(mode=value, agent=name, path=path))
                else:
                    kept[key] = value
            if kept:
                settings.agents[name] = kept
    problems = [BAD_VALUES.format(path=path, keys=", ".join(bad))] if bad else []
    return settings, problems + dropped


def _check(key: tuple[str, ...], value: str | bool | None) -> None:
    if key in (("default_agent",), ("theme",)):
        ok = value is None or (_text(value) if key[0] == "default_agent" else isinstance(value, str))
    elif key == ("vim",):
        ok = value is None or isinstance(value, bool)
    elif len(key) == 3 and key[0] == "agents" and _text(key[1]) and key[2] in AGENT_KEYS:
        ok = value is None or _text(value)
        if ok and key[2] == "mode" and value in NEVER_SAVED_MODES:
            raise ValueError(f"the mode {value} asks nothing, and abc never saves it")
    else:
        raise ValueError(f"no setting {'.'.join(key)}")
    if not ok:
        raise ValueError(f"{'.'.join(key)} cannot be {value!r}")


def _patch(raw: dict[str, Any], key: tuple[str, ...], value: str | bool | None) -> None:
    """Sets or removes one key of the file's object, leaving every other key as it is. An agent's entry left empty
    goes, and so does `agents` left empty."""
    if key[0] != "agents":
        if value is None:
            raw.pop(key[0], None)
        else:
            raw[key[0]] = value
        return
    agents = raw.get("agents")
    if not isinstance(agents, dict):
        agents = raw["agents"] = {}
    entry = agents.get(key[1])
    if not isinstance(entry, dict):
        entry = agents[key[1]] = {}
    if value is None:
        entry.pop(key[2], None)
        if not entry:
            agents.pop(key[1], None)
        if not agents:
            raw.pop("agents", None)
    else:
        entry[key[2]] = value


def _write_atomic(path: Path, raw: Mapping[str, Any]) -> None:
    """Writes the object to a temp file in the same folder, then puts it in the file's place in one step."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(raw, indent=2, ensure_ascii=False) + "\n")
        os.replace(temp, path)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise

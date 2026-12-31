"""abc's own settings: `<state dir>/chat/config.json`, one JSON object.

    {"default_agent": "codex",
     "agents": {"codex": {"model": "...", "effort": "...", "mode": "..."}},
     "theme": "dark", "scene": "auto", "vim": false,
     "claude_start": {"connectors": true, "workflow": true, "scheduling": true, "findings": true,
                      "subagent-adviser": true, "all": true},
     "codex_results": "short", "claude_results": "short", "claude_tools": "off", "codex_tools": "off",
     "tracing": "on", "record": "on", "fresh_start": "on", "record_share": "on", "guess": "on", "strip": "on",
     "guess_nvidia": "off", "updates": "ask", "jobs": {"edit": "codex gpt-6.1-terra medium"},
     "avoid": ["luna"],
     "discord_user": "123456789012345678", "discord_name": "study"}

Every key is optional. Reading never stops abc: a missing file is no settings, said by nobody; a file that cannot be
read, or is not a JSON object, is left out as a whole, and a known key whose value has the wrong type is left out on
its own; either way abc goes on with its own defaults and `Settings.problem` is one plain line saying what was left
out. Reading never touches the file.

The file is written only when the user changes a setting (`Settings.save`), and then only that one key changes: the
file is read again just before, so a key another window saved meanwhile stays, and so does every key this abc does
not know, at any level (a later version's keys survive an older abc). A save makes `config.json.lock` for the time
from its read to its write and removes it after, so two windows saving at the same moment both keep their setting.
The write is atomic (a temp file in the same folder, then `os.replace`), so a write that fails leaves the old file as
it was. A file that could not be read as a whole is kept as `config.json.bad` first.

A permission mode that asks nothing is never saved (`NEVER_SAVED_MODES`): `save` refuses one, and one found in the
file is left out when it is read, in any case and punctuation; a saved mode with anything but plain id characters
in it is a value of the wrong type. `theme`, `scene` and `vim` are kept here for the parts of abc that use them.

`discord_user` is the one Discord account abc hears from the phone (`discord/`), saved by `abc discord on`; without it
Discord is off. It is a string of digits, as JSON's numbers do not hold one whole everywhere. `discord_name` is what the
owner calls this PC, at the head of its chats' threads there (`abc discord name`).

`private_model` names another of Ollama's models on this PC for the private chat (`private_chat/`); it is set in the file.

`claude_start` turns back on the parts of Claude Code's start that abc leaves out by default (the small start, see
`claude.py`): each of `CLAUDE_SWITCHES` set to true is put back, and `all` true starts Claude Code as it starts by
itself. A part set to false, or not there, stays out. A key in it that this abc does not know is no problem (a later
version's part), and is kept when the file is saved; a value that is not true or false is left out on its own, as any
known key of the wrong type is. `/config` has no row for it: it is edited by hand, or given for one start with
`--claude-with` (`cli.py`).

`codex_results` is how abc's Codex sessions take a big command result: `short` (abc's default, also when the key is
not there) saves it under the state folder and gives the model a short version, `whole` gives it to the model whole
(`big_results.py`). Any other value is of the wrong type. `/config` has no row for it either: it is edited by hand,
or given for one start with `--codex-results`.

`claude_results` is the same for abc's Claude Code sessions (`short`, the default, or `whole`; abc answers the hook
itself, `claude.py`), given for one start with `--claude-results`. `claude_tools` and `codex_tools` turn abc's tool
server (`toolsvc/launch.py`), a trial, on or off for each route: `off`, the default, which sends nothing of the
server and writes none of its files, or `on`; given for one start with `--claude-tools` and `--codex-tools`.
`claude_start`'s `all` turns Claude's hook off too, unless `claude_results` says otherwise. Edited by hand, as the
two above.

`tracing` is abc's own record of what its sessions use (`trace.py`): `on`, the default, records once
`abc migrate --apply` has made its table; `off` records nothing new (no row, no hook's or tool server's counts line,
no fold, no limits reading for it) and leaves what was recorded as it is. Given for one start with `--tracing`;
edited by hand, as the others.

`record` is abc's work record of what each conversation worked out (`record.py`): `on`, the default, writes it once
`abc migrate --apply` has made `record.db`; `off` writes nothing new and leaves what is there as it is. Given for one
start with `--record`; edited by hand, as the others.

`fresh_start` is the fresh start on Claude Code (`handover.py`): `on`, the default, lets abc start a long
conversation's session again from a short handover it writes from the work record when it is taken up after a gap
of an hour or more; `warm` does that too in a long conversation with no gap, which saves tokens and can lose an
answer when a message forbids running anything; `off` never does. With the work
record off there is none whatever this says. Given for one start with `--fresh-start`; edited by hand, as the others.

`guess` is the next message guessed after each reply and shown dim in the empty prompt, on Claude Code (its own
`--prompt-suggestions`, a small extra request of the same plan): `off`, the default, or `on`. `/config` saves it.
`guess_nvidia` is the same on Codex, agy and NVIDIA, made by abc with a call to a free model of NVIDIA's that sends it
the owner's last message and the end of the reply (`guess.py`): `off`, the default, or `on`. `/config` saves it.

`updates` is the check for newer versions of Claude Code and Codex (`fresh.py`): `ask`, the default, says so and waits
for `/update`; `always` installs them when a window closes; `off` does not look, nor for newer public scores
(`scores.py`). `/update` saves it.

`jobs` is the model the owner gave a kind of job themselves, over the bridge's own pick (`pick.py`): the bridge reads it
as a job starts. `/jobs` saves it. `avoid` names the families of models no job goes to unless the owner names one:
`/jobs avoid` and `/jobs allow` save it.

`record_share` is the work record shared with sub-agents (`record.py`, `record_cli.py`): `on`, the default, lets a
sub-agent of the conversation look it up with `abc recall` and tells Claude Code's own sub-agents how; `off` tells no
sub-agent and gives a sub-agent's `abc recall` nothing. With the work record off there is no sharing whatever this
says. Given for one start with `--record-share`; edited by hand, as the others.

The command line, `abc doctor` and `abc -p` read the settings too, without the window.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import tempfile
import time
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agent_bridge.config import state_dir_from_env

FILE_NAME = "config.json"
BAD_SUFFIX = ".bad"
LOCK_SUFFIX = ".lock"  # held for the length of one save, so two windows' saves follow each other
LOCK_WAIT = 2.0  # seconds a save waits for another window's; then it goes on without the lock
LOCK_STALE = 10.0  # seconds after which a lock is taken for one a dead window left
LOCK_REFUSALS = 5  # times a refusal to make the lock is tried again before the save goes on without it
REPLACE_TRIES = 10  # times the new file is put in place before the save is given up
READ_TRIES = 5  # times the file is opened before it is taken as one that cannot be opened now
NOT_OPENED = "not opened"  # why `_read_raw` has no object: the file is there and could not be opened
AGENT_KEYS = ("model", "effort", "mode")  # what is saved for each agent
# The parts of Claude Code's start that abc leaves out unless one is turned back on (`claude.py`, the small start), and
# the word that turns them all back on, as Claude Code starts by itself. Kept here as words, so the command line need
# not load the route to read them.
CLAUDE_PARTS = ("connectors", "workflow", "scheduling", "findings")
# Not a part Claude Code loads but a word abc adds: by default every sub-agent is asked not to consult the adviser
# unless its task says to (`claude.py`); turned on, sub-agents keep the adviser as Claude Code gives it.
CLAUDE_SUBAGENT_ADVISER = "subagent-adviser"
# Claude Code's list of skills made smaller (`skills.claude_settings`); turned on, the list is as Claude Code makes it.
CLAUDE_SKILLS = "skills"
CLAUDE_SWITCHES = (*CLAUDE_PARTS, CLAUDE_SUBAGENT_ADVISER, CLAUDE_SKILLS)  # every word `claude_start` and `--claude-with` take
CLAUDE_ALL = "all"
# How abc's Codex sessions take a big command result (`big_results.py`): the first is abc's default.
CODEX_RESULTS = ("short", "whole")
CLAUDE_RESULTS = CODEX_RESULTS  # the same two words for abc's Claude Code sessions: the first is abc's default
# abc's tool server for each route (`toolsvc/launch.py`): the first is abc's default.
TOOLS_SWITCH = ("on", "off")
TOOLS_KEYS = {"claude": "claude_tools", "codex": "codex_tools"}  # the routes that take the server, and their keys
# abc's own record (`trace.py`): the first is abc's default.
TRACING = ("on", "off")
# abc's work record (`record.py`): the first is abc's default.
RECORD = ("on", "off")
# The fresh start on Claude Code (`handover.py`): the first is abc's default.
FRESH_START = ("on", "off", "warm")
RECORD_SHARE = ("on", "off")
GUESS = ("off", "on")
# The moving strip of the scene's colours on the prompt's edge while abc works: the first is abc's default.
STRIP = ("on", "off")
UPDATES = ("ask", "always", "off")
GUESS_NVIDIA = ("off", "on")  # the first is abc's default: nothing goes to NVIDIA unasked

# The modes in which an agent acts without asking and is not held to the project folder: Claude Code's
# `bypassPermissions` and Codex's `full-access` (NVIDIA's are Codex's). abc never saves one, so it never starts in one
# unasked. Kept here as words, so the command line need not load a route to read the settings; a test pins that this
# holds every route's `Capabilities.unattended_modes`.
NEVER_SAVED_MODES = frozenset({"bypassPermissions", "full-access"})
# The demo's own mode that asks nothing: never saved for the demo, and a word any other agent may use.
NEVER_SAVED_OF: Mapping[str, frozenset[str]] = {"demo": frozenset({"bypass"})}
# agy's modes are the ones its session lists, so one that asks nothing has no id to name here ahead of time. For agy
# only these, the modes agy 1.5 lists, each of which asks or plans, are saved, or started from the file. Any other mode
# of agy's is one abc does not know: it is still there to switch to in the window, or with --mode, and is not offered as
# a saved default (`Capabilities.unattended_modes`).
AGY_ASKING_MODES = frozenset({"default", "accept-edits", "auto", "plan"})
SAVED_MODES_ONLY: Mapping[str, frozenset[str]] = {"agy": AGY_ASKING_MODES}
# A saved mode is an id of plain characters, so nothing unseen (a space, a zero-width mark) rides along to the agent;
# and it is compared without case and punctuation, so `BYPASSPERMISSIONS` and `full_access` are never saved either.
_MODE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]*\Z")


def _plain(mode: str) -> str:
    return re.sub(r"[^a-z0-9]", "", mode.casefold())


_NEVER_SAVED_PLAIN = frozenset(_plain(mode) for mode in NEVER_SAVED_MODES)


def never_saved(mode: str, agent: str = "") -> bool:
    """Whether `mode` is one abc never saves, for any agent or for `agent`, whatever its case and punctuation."""
    plain = _plain(mode)
    return plain in _NEVER_SAVED_PLAIN or plain in {_plain(own) for own in NEVER_SAVED_OF.get(agent, ())}


UNREADABLE = "abc could not read its settings file {path}. It starts with its own defaults."
BAD_VALUES = "abc left out what it could not read in its settings file {path}: {keys}. It uses its own defaults there."
MODE_NOT_SAVED = ("abc left out the mode {mode} saved for {agent} in {path}. That mode asks nothing, so abc never "
                  "starts in it from the settings file.")
MODE_NOT_KNOWN = ("abc left out the mode {mode} saved for {agent} in {path}. abc does not know that mode of "
                  "{agent}'s to ask before it acts, so abc never starts in it from the settings file.")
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
    scene: str | None = None  # the opening scene's look (`theme.LOOKS`), `auto` or `off`, when the file sets it
    vim: bool | None = None
    claude_start: dict[str, bool] = field(default_factory=dict)  # the known switches of `claude_start` that are set
    codex_results: str | None = None  # one of `CODEX_RESULTS`, when the file sets it
    claude_results: str | None = None  # one of `CLAUDE_RESULTS`, when the file sets it
    claude_tools: str | None = None  # one of `TOOLS_SWITCH`, when the file sets it
    codex_tools: str | None = None  # the same, for Codex
    tracing: str | None = None  # one of `TRACING`, when the file sets it
    record: str | None = None  # one of `RECORD`, when the file sets it
    fresh_start: str | None = None  # one of `FRESH_START`, when the file sets it
    record_share: str | None = None  # one of `RECORD_SHARE`, when the file sets it
    guess: str | None = None  # one of `GUESS`, when the file sets it
    strip: str | None = None  # one of `STRIP`, when the file sets it
    guess_nvidia: str | None = None  # one of `GUESS_NVIDIA`, when the file sets it
    updates: str | None = None  # one of `UPDATES`, when the file sets it
    discord_user: str | None = None  # the owner's Discord user ID, when Discord is on
    discord_name: str | None = None  # what they call this PC there
    private_model: str | None = None  # of Ollama's on this PC, for the private chat, when the file names one
    jobs: dict[str, str] = field(default_factory=dict)  # kind of job: backend, model and level, in one line
    avoid: list[str] = field(default_factory=list)  # families of models (`pick.family`) no job goes to unasked
    problem: str | None = None
    # The file could not be read, or its `record` was left out: whether the owner turned the work record off cannot
    # be known, so it is off for the start (`cli.record_on`).
    record_unknown: bool = field(default=False, compare=False)
    # The same for `record_share`: a sub-agent's `abc recall` then gets nothing (`record_cli.shared`).
    record_share_unknown: bool = field(default=False, compare=False)
    # The same for `updates`: the bridge then asks nobody what is new (`facts.wanted`).
    updates_unknown: bool = field(default=False, compare=False)

    def agent(self, name: str) -> dict[str, str]:
        """The saved model, effort and mode of one agent, those that are saved."""
        return dict(self.agents.get(name, {}))

    def save(self, key: tuple[str, ...], value: str | bool | None) -> str | None:
        """Saves one setting, or removes it when `value` is None: `("default_agent",)`, `("theme",)`, `("scene",)`, `("vim",)` or
        `("agents", NAME, "model" | "effort" | "mode")`. Only that key of the file changes. None when it was written;
        else the line saying the setting holds for this window only (it holds here all the same). Raises ValueError
        for a key it does not know, a value of the wrong type, or a mode that asks nothing."""
        _check(key, value)
        if self.path is None:  # no file: the setting lives in this object only
            self._set_memory(key, value)
            return None
        try:
            with _locked(self.path):  # read and written under one lock: another window's save is not lost
                raw, whole = _read_raw(self.path)
                if whole == NOT_OPENED:
                    # Not a broken file: one that could not be opened just now (another program has it). Writing
                    # would put this one key in place of everything in it, so nothing is written.
                    raise OSError(whole)
                if whole is not None and self.path.exists():
                    shutil.copyfile(self.path, self.path.with_name(self.path.name + BAD_SUFFIX))
                    raw = {}
                _patch(raw, key, value)
                _write_atomic(self.path, raw)
        except (OSError, ValueError, RecursionError):  # also a value in the file that cannot be written back
            self._set_memory(key, value)
            return NOT_WRITTEN.format(path=self.path)
        values, _ = _clean(raw, self.path)
        self.default_agent, self.agents, self.theme, self.vim = (values.default_agent, values.agents, values.theme,
                                                                 values.vim)
        self.scene = values.scene
        self.claude_start, self.codex_results = values.claude_start, values.codex_results
        self.claude_results, self.claude_tools, self.codex_tools = (values.claude_results, values.claude_tools,
                                                                    values.codex_tools)
        self.tracing = values.tracing
        self.record = values.record
        self.fresh_start = values.fresh_start
        self.record_share = values.record_share
        self.guess = values.guess
        self.strip = values.strip
        self.guess_nvidia = values.guess_nvidia
        self.updates = values.updates
        self.discord_user = values.discord_user
        self.discord_name = values.discord_name
        self.private_model = values.private_model
        self.jobs = values.jobs
        self.avoid = values.avoid
        return None

    def _set_memory(self, key: tuple[str, ...], value: str | bool | None) -> None:
        if key[0] == "jobs":
            self.jobs = {**{k: v for k, v in self.jobs.items() if k != key[1]}, **({key[1]: str(value)} if value else {})}
        elif key[0] == "avoid":
            self.avoid = _with(self.avoid, key[1], bool(value))
        elif key[0] == "agents":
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
        return Settings(path, problem=UNREADABLE.format(path=path), record_unknown=True, record_share_unknown=True,
                        updates_unknown=True)
    values, problems = _clean(raw, path)
    values.problem = " ".join(problems) or None
    return values


def _read_raw(path: Path) -> tuple[dict[str, Any], str | None]:
    """The file's object as it is, and None; or an empty object and why it could not be read as a whole. A missing
    file is an empty object."""
    text = ""
    for attempt in range(READ_TRIES):
        try:
            text = path.read_text(encoding="utf-8-sig")
            break
        except FileNotFoundError:
            return {}, None
        except UnicodeDecodeError as exc:
            return {}, type(exc).__name__
        except OSError:  # Windows refuses for a moment while another window puts its new file in place
            if attempt == READ_TRIES - 1:
                return {}, NOT_OPENED
            time.sleep(0.02)
    try:
        raw = json.loads(text)
    except (ValueError, RecursionError) as exc:  # not JSON, or nested deeper than Python reads
        return {}, type(exc).__name__
    if not isinstance(raw, dict):
        return {}, "not an object"
    return raw, None


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _pc_name(value: Any) -> bool:
    return _text(value) and len(value) <= 30 and value.isprintable()


def _discord_id(value: Any) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9]{15,21}", value) is not None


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
    if "scene" in raw:
        if isinstance(raw["scene"], str):
            settings.scene = raw["scene"]
        else:
            bad.append("scene")
    if "vim" in raw:
        if isinstance(raw["vim"], bool):
            settings.vim = raw["vim"]
        else:
            bad.append("vim")
    start = raw.get("claude_start")
    if "claude_start" in raw and not isinstance(start, dict):
        bad.append("claude_start")
    elif isinstance(start, dict):
        for key in (*CLAUDE_SWITCHES, CLAUDE_ALL):
            if key in start:
                if isinstance(start[key], bool):
                    settings.claude_start[key] = start[key]
                else:
                    bad.append(f"claude_start.{key}")
    for key, allowed in (("codex_results", CODEX_RESULTS), ("claude_results", CLAUDE_RESULTS),
                         ("claude_tools", TOOLS_SWITCH), ("codex_tools", TOOLS_SWITCH), ("tracing", TRACING),
                         ("record", RECORD), ("fresh_start", FRESH_START), ("record_share", RECORD_SHARE),
                         ("guess", GUESS), ("strip", STRIP), ("guess_nvidia", GUESS_NVIDIA),
                         ("updates", UPDATES)):
        if key in raw:
            if raw[key] in allowed:
                setattr(settings, key, raw[key])
            else:
                bad.append(key)
    if "discord_user" in raw:
        if _discord_id(raw["discord_user"]):
            settings.discord_user = raw["discord_user"]
        else:
            bad.append("discord_user")
    if "discord_name" in raw:
        if _pc_name(raw["discord_name"]):
            settings.discord_name = raw["discord_name"]
        else:
            bad.append("discord_name")
    if "private_model" in raw:
        if _text(raw["private_model"]):
            settings.private_model = raw["private_model"]
        else:
            bad.append("private_model")
    jobs = raw.get("jobs")
    if "jobs" in raw and not isinstance(jobs, dict):
        bad.append("jobs")
    for kind, value in (jobs.items() if isinstance(jobs, dict) else ()):
        if _text(value):
            settings.jobs[kind] = value
        else:
            bad.append(f"jobs.{kind}")
    if "avoid" in raw:
        if _names(raw["avoid"]):
            settings.avoid = list(raw["avoid"])
        else:
            bad.append("avoid")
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
                if not _text(value) or (key == "mode" and not _MODE_ID.match(value)):
                    bad.append(f"agents.{name}.{key}")
                elif key == "mode" and never_saved(value, name):
                    dropped.append(MODE_NOT_SAVED.format(mode=value, agent=name, path=path))
                elif key == "mode" and value not in SAVED_MODES_ONLY.get(name, (value,)):
                    dropped.append(MODE_NOT_KNOWN.format(mode=value, agent=name, path=path))
                else:
                    kept[key] = value
            if kept:
                settings.agents[name] = kept
    problems = [BAD_VALUES.format(path=path, keys=", ".join(bad))] if bad else []
    settings.record_unknown = "record" in bad
    settings.record_share_unknown = "record_share" in bad
    settings.updates_unknown = "updates" in bad
    return settings, problems + dropped


def _with(names: object, name: str, there: bool) -> list[str]:
    kept = [one for one in names if _text(one) and one != name] if isinstance(names, list) else []
    return sorted([*kept, name] if there else kept)


def _names(value: object) -> bool:
    return isinstance(value, list) and all(_text(one) for one in value)


def _check(key: tuple[str, ...], value: str | bool | None) -> None:
    if key in (("default_agent",), ("theme",), ("scene",)):
        ok = value is None or (_text(value) if key[0] == "default_agent" else isinstance(value, str))
    elif key == ("vim",):
        ok = value is None or isinstance(value, bool)
    elif key == ("guess",):
        ok = value is None or value in GUESS
    elif key == ("strip",):
        ok = value is None or value in STRIP
    elif key == ("updates",):
        ok = value is None or value in UPDATES
    elif key == ("discord_user",):
        ok = value is None or _discord_id(value)
    elif key == ("discord_name",):
        ok = value is None or _pc_name(value)
    elif key == ("guess_nvidia",):
        ok = value is None or value in GUESS_NVIDIA
    elif len(key) == 2 and key[0] == "avoid" and _text(key[1]):  # one family, there or not
        ok = value in (None, True)
    elif len(key) == 2 and key[0] == "jobs" and _text(key[1]):
        ok = value is None or _text(value)
    elif len(key) == 3 and key[0] == "agents" and _text(key[1]) and key[2] in AGENT_KEYS:
        ok = value is None or _text(value)
        if ok and value is not None and key[2] == "mode":
            ok = bool(_MODE_ID.match(value))  # type: ignore[arg-type]
            if ok and never_saved(value, key[1]):  # type: ignore[arg-type]
                raise ValueError(f"the mode {value} asks nothing, and abc never saves it")
            if ok and value not in SAVED_MODES_ONLY.get(key[1], (value,)):
                raise ValueError(f"abc does not know the mode {value} of {key[1]}'s, and never saves it")
    else:
        raise ValueError(f"no setting {'.'.join(key)}")
    if not ok:
        raise ValueError(f"{'.'.join(key)} cannot be {value!r}")


def _patch(raw: dict[str, Any], key: tuple[str, ...], value: str | bool | None) -> None:
    """Sets or removes one key of the file's object, leaving every other key as it is. An agent's entry left empty
    goes, and so does `agents` left empty."""
    if key[0] == "jobs":
        jobs = raw.get("jobs")
        jobs = {k: v for k, v in (jobs if isinstance(jobs, dict) else {}).items() if k != key[1]}
        if value is not None:
            jobs[key[1]] = value
        raw["jobs"] = jobs
        if not jobs:
            raw.pop("jobs")
        return
    if key[0] == "avoid":
        raw["avoid"] = _with(raw.get("avoid"), key[1], bool(value))
        if not raw["avoid"]:
            raw.pop("avoid")
        return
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


@contextlib.contextmanager
def _locked(path: Path, wait: float = LOCK_WAIT) -> Iterator[bool]:
    """Holds a state file's lock for the length of one save (the settings file's, and `models_seen`'s and the prompt
    history's): the file `<name>.lock`, made only if it is not there and removed after the save. A lock left by a window that died (older than `LOCK_STALE`) is removed.
    A lock that cannot be made, or is not had within `wait`, does not stop the save: it goes on without it, and is told so (False)."""
    lock = path.with_name(path.name + LOCK_SUFFIX)
    held = False
    end = time.monotonic() + wait
    refused = 0
    while True:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            held = True
            break
        except FileExistsError:
            with contextlib.suppress(OSError):
                if time.time() - lock.stat().st_mtime > LOCK_STALE:
                    lock.unlink()
                    continue
        except PermissionError:
            # Windows, while another window removes its lock: tried again, a few times. A folder that cannot be
            # written refuses every time, and the save says so itself without the wait.
            refused += 1
            if refused >= LOCK_REFUSALS:
                break
        except OSError:
            break
        if time.monotonic() >= end:
            break
        time.sleep(0.02)
    try:
        yield held
    finally:
        if held:
            with contextlib.suppress(OSError):
                lock.unlink()


locked = _locked  # the same lock for the other state files several windows write (`models_seen`, `history`)


def _write_atomic(path: Path, raw: Mapping[str, Any]) -> None:
    """Writes the object to a temp file in the same folder, then puts it in the file's place in one step."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(raw, indent=2, ensure_ascii=False) + "\n")
        for attempt in range(REPLACE_TRIES):
            try:
                os.replace(temp, path)
                break
            except PermissionError:  # Windows refuses while another window has the file open to read it
                if attempt == REPLACE_TRIES - 1:
                    raise
                time.sleep(0.02)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise

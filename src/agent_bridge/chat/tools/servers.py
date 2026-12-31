"""abc's own list of MCP servers, in `<state dir>/chat/mcp.json`:

    {"servers": {"fitness": {"url": "https://...", "headers": ["X-Key"], "about": "my fitness log"},
                 "files": {"command": "npx", "args": ["-y", "..."], "env": ["TOKEN"]}},
     "always": {"fitness": {"get_log": "<mark>"}},
     "helpers": {"fitness": {"get_log": "<mark>"}}}

Of environment variables and headers it holds the names only; their values are keys and are kept in `keys.py`. `always`
holds the tools that need no question from a lead, `helpers` those that sub-agents use freely. Each has a mark (`mark`) made of the server's entry and of the tool as the server
described it when the owner allowed it, so that a changed tool, or another server under the same name, is asked about
again. A list that cannot be read counts as empty, and nothing is written over it.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import tomllib
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from agent_bridge.chat import tools_policy
from agent_bridge.chat.contract import McpChange
from agent_bridge.chat.settings import _write_atomic
from agent_bridge.state_files import locked
from agent_bridge.hosts import SERVER_NAME

if TYPE_CHECKING:
    from agent_bridge.chat.contract import SessionOptions

FILE = "mcp.json"
THIS_PC = ("127.0.0.1", "localhost", "::1")  # hosts to which an address need not be encrypted
ALWAYS, HELPERS = "always", "helpers"  # the list's parts for tools that need no question: a lead's, a sub-agent's
KEPT = "mcp"  # in the state folder: what each session was told of the servers, by its id (`skills.Shown`)
LINE = ("MCP servers you reach through abc: {names}. In the shell, each alone on its line: `abc tool find \"words\"` finds "
        "a tool, `abc tool show SERVER TOOL` says what it takes, `abc tool call SERVER TOOL name=\"value\"` uses it; ")
ASKED, TICKED = "the owner is asked where needed.", "you have the tools the owner lets sub-agents use."


class ListError(Exception):
    """The list cannot be read or written; the message is fit to show."""


class LinkError(Exception):
    """A server that does not answer or refuses (`links.py`); the message is fit to show. `lost`: the connection is of no more use."""

    def __init__(self, message: str, lost: bool = True) -> None:
        super().__init__(message)
        self.lost = lost


def plain(text: str) -> str:
    """`text` with nothing in it that could change how a line is drawn or read."""
    return "".join(ch if ch.isprintable() or ch == "\n" else " " for ch in text)


def safe(address: str) -> bool:
    """Whether a key may go to `address`: it is encrypted, or on this PC."""
    parts = urlsplit(address)
    return parts.scheme == "https" or parts.hostname in THIS_PC


@dataclass(frozen=True)
class Server:
    name: str
    url: str | None = None
    command: str | None = None
    args: tuple[str, ...] = ()
    env: tuple[str, ...] = ()  # the names of the variables whose values are in the key store
    headers: tuple[str, ...] = ()  # the same for headers
    about: str = ""  # the owner's words

    @property
    def where(self) -> str:
        return self.url or " ".join((self.command or "", *self.args))


def path(state_dir: Path) -> Path:
    return state_dir / "chat" / FILE


def _read(state_dir: Path) -> dict[str, Any]:
    try:
        raw = json.loads(path(state_dir).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise ListError(f"abc's list of MCP servers cannot be read: {path(state_dir)} ({type(exc).__name__}).") from exc
    if not isinstance(raw, dict):
        raise ListError(f"abc's list of MCP servers cannot be read: {path(state_dir)} holds something else.")
    return raw


def _part(raw: Mapping[str, Any], key: str) -> dict[str, Any]:
    value = raw.get(key)
    return value if isinstance(value, dict) else {}


def _words(value: Any) -> tuple[str, ...]:
    return tuple(one for one in value if isinstance(one, str)) if isinstance(value, list) else ()


def load(state_dir: Path) -> dict[str, Server]:
    """The servers by name. Raises `ListError`."""
    servers = {}
    for name, entry in _part(_read(state_dir), "servers").items():
        entry = entry if isinstance(entry, dict) else {}
        url, command, about = entry.get("url"), entry.get("command"), entry.get("about")
        if isinstance(url, str) != isinstance(command, str):
            servers[name] = Server(name, url if isinstance(url, str) else None, command if isinstance(command, str) else None,
                                   _words(entry.get("args")), _words(entry.get("env")), _words(entry.get("headers")),
                                   about if isinstance(about, str) else "")
    return servers


def _change(state_dir: Path, change: Callable[[dict[str, Any]], None]) -> None:
    file = path(state_dir)
    try:
        with locked(file):
            raw = _read(state_dir)
            change(raw)
            _write_atomic(file, raw)
    except OSError as exc:
        raise ListError(f"abc's list of MCP servers cannot be written: {exc}") from exc


def save(state_dir: Path, server: Server) -> None:
    entry = {key: list(value) if isinstance(value, tuple) else value
             for key, value in dataclasses.asdict(server).items() if key != "name" and value}

    def change(raw: dict[str, Any]) -> None:
        raw["servers"] = {**_part(raw, "servers"), server.name: entry}

    _change(state_dir, change)


def remove(state_dir: Path, name: str) -> None:
    def change(raw: dict[str, Any]) -> None:
        for key in ("servers", ALWAYS, HELPERS):
            raw[key] = {one: value for one, value in _part(raw, key).items() if one != name}

    _change(state_dir, change)


# --- tools that need no question ------------------------------------------------------------------------------------

def mark(server: Server, tool: Any) -> str:
    """What the owner allowed: the server as it is set up, and the tool as it describes itself."""
    said = {"server": [server.name, server.url, server.command, server.args, server.env, server.headers],
            "tool": tool.model_dump(mode="json", by_alias=True, include={"name", "title", "description", "input_schema", "annotations"})}
    return hashlib.sha256(json.dumps(said, sort_keys=True).encode()).hexdigest()


def always(state_dir: Path, name: str, kept: str = ALWAYS) -> dict[str, str]:
    """The tools of `name` that need no question from a lead, or (`HELPERS`) from a sub-agent, each with its mark; none
    when the list cannot be read."""
    try:
        return {tool: str(value) for tool, value in _part(_part(_read(state_dir), kept), name).items()}
    except ListError:
        return {}


def allow(state_dir: Path, name: str, tool: str, value: str, kept: str = ALWAYS) -> None:
    def change(raw: dict[str, Any]) -> None:
        part = _part(raw, kept)
        raw[kept] = {**part, name: {**_part(part, name), tool: value}}

    _change(state_dir, change)


def tick(state_dir: Path, name: str, marks: Mapping[str, str]) -> None:
    """These tools of `name`, each with its mark, and no others are for sub-agents to use freely."""
    def change(raw: dict[str, Any]) -> None:
        raw[HELPERS] = {**{one: value for one, value in _part(raw, HELPERS).items() if one != name}, **({name: dict(marks)} if marks else {})}

    _change(state_dir, change)


def ask_again(state_dir: Path, name: str) -> None:
    def change(raw: dict[str, Any]) -> None:
        for key in (ALWAYS, HELPERS):
            raw[key] = {one: value for one, value in _part(raw, key).items() if one != name}

    _change(state_dir, change)


# --- the servers an agent has itself --------------------------------------------------------------------------------

def _json(file: Path) -> dict[str, Any]:
    try:
        raw = json.loads(file.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _entries(agent: str, cwd: Path, env: Mapping[str, str]) -> list[dict[str, Any]]:
    """The agent's tables of servers, each by name. NVIDIA and OpenRouter run on Codex with a home of their own, which has
    none of the owner's."""
    places = tools_policy.Places.of(env)
    if agent == "claude":
        own = places.config_dir == places.home / ".claude"
        config = _json((places.home if own else places.config_dir) / ".claude.json")
        here = {os.path.normcase(os.path.normpath(folder)): entry for folder, entry in _part(config, "projects").items()}
        project = here.get(os.path.normcase(os.path.normpath(cwd)))
        return [_part(config, "mcpServers"), _part(project if isinstance(project, dict) else {}, "mcpServers")]
    if agent == "codex":
        try:
            home = Path((env.get("CODEX_HOME") or "").strip() or places.home / ".codex")
            return [_part(tomllib.loads((home / "config.toml").read_text(encoding="utf-8")), "mcp_servers")]
        except (OSError, ValueError):
            return []
    if agent == "agy":
        return [_part(_json(places.home / ".gemini" / "config" / "mcp_config.json"), "mcpServers")]
    return []


def _pairs(entry: Mapping[str, Any], *keys: str) -> tuple[tuple[str, str], ...]:
    return tuple((name, value) for key in keys for name, value in _part(entry, key).items() if isinstance(value, str))


def theirs(agent: str, cwd: Path, env: Mapping[str, str]) -> list[McpChange]:
    """The servers `agent` has in its own settings and uses, the bridge left out."""
    found = {}
    for table in _entries(agent, cwd, env):
        for name, entry in table.items():
            if name == SERVER_NAME or not isinstance(entry, dict) or entry.get("enabled") is False or entry.get("disabled"):
                continue
            url, command = entry.get("url") or entry.get("serverUrl"), entry.get("command")
            if isinstance(url, str) and entry.get("type") != "sse":
                found[name] = McpChange("add", name, url=url, headers=_pairs(entry, "headers", "http_headers"))
            elif isinstance(command, str):
                found[name] = McpChange("add", name, command=command, args=_words(entry.get("args")), env=_pairs(entry, "env"))
    return list(found.values())


def _same(one: Server, other: McpChange) -> bool:
    if one.url or other.url:
        return (one.url or "").rstrip("/") == (other.url or "").rstrip("/")
    return (one.command, one.args) == (other.command, other.args)


def reach(options: SessionOptions, agent: str, state_dir: Path, *, helper: str | None = None) -> SessionOptions:
    """A session's options with a line on the servers it has not got itself (`SessionOptions.tools`), the same for its
    whole life. `helper`: a sub-agent's, and its mode; one that only reads is told of the servers with a tool ticked for
    it. As they were when there is nothing to tell, or when it fails."""
    from agent_bridge.chat.skills import Shown

    env = {**os.environ, **{key: value for key, value in (options.env or {}).items() if value is not None}}
    try:
        known = {name: one for name, one in load(state_dir).items() if helper != "read" or always(state_dir, name, HELPERS)}
        own = theirs(agent, Path(options.cwd), env) if known and options.own_servers else []
        told = [f"{one.name} ({one.about})" if one.about else one.name for one in known.values()
                if not any(_same(one, other) for other in own)]
        line = LINE.format(names=", ".join(told)) + (TICKED if helper == "read" else ASKED) if told else ""
        return dataclasses.replace(options, tools=Shown(line, state_dir / KEPT))
    except Exception:  # noqa: BLE001 - never a reason not to start
        return options

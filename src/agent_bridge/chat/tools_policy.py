"""What decides, at launch, whether abc gives a session its tool server (`toolsvc/launch.py`) and approves its two
tools in advance. abc only reads here: it never writes a CLI's settings or config.

Claude Code (`claude_policy`). `inspect` is approved in advance, so it must not read what the user denied to Claude
Code's own file tools. abc reads the `permissions.deny` and `permissions.ask` rules of every settings source Claude
Code would apply to the session, as https://code.claude.com/docs/en/permissions ("Read and Edit", "How path
patterns match", "Where a pattern anchors"), /settings and /managed-settings describe them:

- managed: `managed-settings.json` and `managed-settings.d/*.json` in the system folder (`C:\\Program
  Files\\ClaudeCode`, `/Library/Application Support/ClaudeCode`, `/etc/claude-code`), the `Settings` value under
  `HKLM` and `HKCU` `SOFTWARE\\Policies\\ClaudeCode` on Windows, and the server-managed cache
  (`~/.claude/remote-settings.json`); all of them, whichever Claude Code would pick, so abc denies at least as much;
- user: `settings.json` in `CLAUDE_CONFIG_DIR`, else `~/.claude`;
- project and local: `.claude/settings.json` and `.claude/settings.local.json` in the session's folder, and the
  local file at the repository's root (and the main checkout's, for a worktree), where Claude Code also reads it;
- the user's own `--settings` (a file, or JSON given inline) and `--disallowedTools` in abc's extra arguments.

A `Read` rule (or one whose tool-name glob matches `Read`; `Read`, `Read(*)` or `*` alone deny every read) becomes
absolute patterns for the server's deny file (`deny_patterns`): `//c/x` is `C:/x` (`//x` with no drive, any drive),
`~/x` is under the home folder, `/x` is under the source's anchor (the session's folder for project, local, inline
and command-line rules, `~/.claude` for user rules, a `--settings` file's folder; managed rules have none, so such a
rule is not resolved), `./x` is under the session's folder and each added folder, and a bare relative pattern with
no `/` (or one folder then `/**`) matches at any depth under them. Only a rule made of letters, digits, `*`, `?`,
`**` and plain path characters is resolved (`_plain_spec`): one with `[`, `]`, `{`, `}`, `\\`, `!`, `:`, a space at
either end, a `.` or `..` folder, or any other character is not, since abc could not be sure it reads it as Claude
Code's gitignore-style matching does. Ask rules count as deny: `inspect` cannot ask per file.

What is offered (`ClaudePolicy.offered`) is approved in advance, and nothing else is offered at all, since `abc -p`
starts Claude Code with permissions skipped and nothing would ask: when a settings source that exists cannot be read
or parsed, or a rule cannot be resolved, `inspect` is not offered; a deny or ask rule naming one of the two tools
(`mcp__abc-tools__inspect`, `mcp__abc-tools`, `mcp__*`, `*`, ...) keeps that tool out; with neither left, no server
is given. One line says which. abc never reads a policy file through a network or device path (`is_local`): such a
source is unresolved. The same rules are resolved again at the start of each turn (`claude.py`), and the deny file
rewritten: the server then refuses what they now deny, `inspect` refuses every read when they cannot be resolved,
and a tool they now name is refused whole.

abc does not give its server (nor its approval) when the user's own arguments give Claude Code `--mcp-config` or
`--strict-mcp-config`, when a server named `abc-tools` is configured where abc can see (`~/.claude.json`, its
project entry, `.mcp.json`, managed settings' `managedMcpServers`), or when a managed `managed-mcp.json` exists
(Claude Code would exit at start). One line says which.

Codex (`codex_conflict`). Codex has no per-path read rules to carry over: its sandbox decides only whether a command
may write or reach the network, and reads anywhere. So the deny file is empty. abc does not give its server when the
user's Codex config (`CODEX_HOME`, else `~/.codex`, `config.toml`), a project `.codex/config.toml` on the way up from
the session's folder, or a `-c` in the extra arguments names an `abc-tools` server: Codex would merge the two.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agent_bridge.toolsvc import launch as tools_launch

SERVER = tools_launch.SERVER
NAMES = {tool: f"mcp__{SERVER}__{tool}" for tool in tools_launch.OFFER}
MANAGED_DIRS = {"win32": Path(r"C:\Program Files\ClaudeCode"), "darwin": Path("/Library/Application Support/ClaudeCode")}
LINUX_MANAGED_DIR = Path("/etc/claude-code")
POLICY_KEY = r"SOFTWARE\Policies\ClaudeCode"

MCP_CONFIG_FLAGS = ("--mcp-config",)
STRICT_MCP_FLAG = "--strict-mcp-config"
SETTINGS_FLAG = "--settings"
ADD_DIR_FLAG = "--add-dir"
DISALLOWED_FLAGS = ("--disallowedTools", "--disallowed-tools")

NOT_OFFERED = ("abc's inspect tool is not offered in this session: {why}, so abc could not be sure it would refuse "
               "everything your Claude Code permission rules deny.")
USER_RULE = ("abc's {tools} {verb} not offered in this session: your Claude Code permission rules deny or ask about "
             "{them}, and your rule holds.")
NO_SERVER = "abc's tool server is not given to this session: {why}."
# The lines a session says when abc's tool server cannot follow a change (`claude.py`, `codex.py`).
POINTER_NOT_WRITTEN = "abc could not point recall at this conversation ({why}); {then}"
POINTER_BLANKED = ("until it can, recall lists nothing and the notes on shortened results name the file that holds "
                   "the whole output.")
POINTER_STALE = ("recall may still show the previous conversation's saved results, and the notes on shortened "
                 "results name the file that holds the whole output.")
RULES_NOT_WRITTEN = ("abc could not pass your changed Claude Code permission rules to its tool server ({why}); "
                     "{then}")
RULES_BLANKED = "inspect and recall now refuse every call in this session."
RULES_STALE = "inspect may still follow your earlier rules in this session."
RULES_NOW_OFF = ("abc's inspect tool now refuses every read in this session: {why}, so abc could not be sure it would "
                 "refuse everything your Claude Code permission rules deny.")
RULES_NOW_TOOL = ("abc's {tool} tool now refuses every call in this session: your Claude Code permission rules "
                  "now deny or ask about it.")
NONE_LEFT = "your Claude Code permission rules, or what abc could not resolve of them, leave it no tool to offer"


@dataclass
class ClaudePolicy:
    deny_patterns: list[str] = field(default_factory=list)
    unresolved: list[str] = field(default_factory=list)  # why inspect cannot be approved in advance
    user_ruled: set[str] = field(default_factory=set)  # tools the user's own rules deny or ask about
    no_server: str | None = None  # why abc gives no server at all

    def offered(self) -> tuple[str, ...]:
        """The tools abc's server offers: none the user's rules deny or ask about, and `inspect` only when every
        rule was resolved. What is offered is approved in advance; nothing else is offered at all."""
        return tuple(tool for tool in tools_launch.OFFER
                     if tool not in self.user_ruled and not (tool == "inspect" and self.unresolved))

    def approved(self) -> tuple[str, ...]:
        """The full names abc approves in advance: those of the tools offered."""
        return tuple(NAMES[tool] for tool in self.offered())

    def deny_content(self) -> dict[str, Any]:
        """What the server's deny file holds (`gate.load_deny`): the patterns; why `inspect` refuses every read when
        a rule or source is unresolved; and the tools the user's rules deny or ask about, refused whole."""
        return {"patterns": self.deny_patterns, "off": self.unresolved[0] if self.unresolved else None,
                "refuse": sorted(self.user_ruled)}

    def lines(self) -> list[str]:
        if self.no_server:
            return [NO_SERVER.format(why=self.no_server)]
        out = []
        if self.unresolved and "inspect" not in self.user_ruled:
            out.append(NOT_OFFERED.format(why=self.unresolved[0]))
        if self.user_ruled:
            tools = sorted(self.user_ruled)
            out.append(USER_RULE.format(tools=" and ".join(tools) + (" tools" if len(tools) > 1 else " tool"),
                                        verb="are" if len(tools) > 1 else "is",
                                        them="them" if len(tools) > 1 else "it"))
        return out


@dataclass
class Places:
    """Where the sources are; tests give their own."""
    home: Path
    config_dir: Path  # CLAUDE_CONFIG_DIR, else ~/.claude
    managed_dir: Path | None
    registry: Callable[[], list[tuple[str, str | None]]]  # (name, the Settings value or None when absent)

    @classmethod
    def of(cls, env: Mapping[str, str]) -> Places:
        home = Path(os.path.expanduser("~"))
        raw = next((v for k, v in env.items() if k.upper() == "CLAUDE_CONFIG_DIR"), "").strip()
        config_dir = Path(os.path.expanduser(raw)) if raw else home / ".claude"
        managed = MANAGED_DIRS.get(sys.platform, LINUX_MANAGED_DIR if sys.platform.startswith("linux") else None)
        return cls(home, config_dir, managed, _registry_values)


def _registry_values() -> list[tuple[str, str | None]]:
    if sys.platform != "win32":
        return []
    import winreg

    found: list[tuple[str, str | None]] = []
    for name, hive in (("HKLM", winreg.HKEY_LOCAL_MACHINE), ("HKCU", winreg.HKEY_CURRENT_USER)):
        try:
            with winreg.OpenKey(hive, POLICY_KEY) as key:
                value, _kind = winreg.QueryValueEx(key, "Settings")
        except FileNotFoundError:
            continue
        except OSError:
            found.append((f"{name}\\{POLICY_KEY}", None))
            continue
        found.append((f"{name}\\{POLICY_KEY}", value if isinstance(value, str) else None))
    return found


def is_local(path: str | os.PathLike[str]) -> bool:
    """Whether `path` is an ordinary local path: not a network path (`\\\\host\\share`, `//host/share`) nor a
    device path (`\\\\?\\`, `\\\\.\\`), which abc never touches while it reads policy (a lookup could reach the
    network)."""
    return not os.fspath(path).replace("\\", "/").startswith("//")


# --- the user's own arguments ---------------------------------------------------------------------------------

def flag_values(extra: Sequence[str], flags: Sequence[str]) -> list[str] | None:
    """The values the user's `extra` arguments give `flags` (None when no such flag is given): the word after `=`,
    or every word after the flag up to the next one that starts with `-`, as Claude Code reads them. Nothing after a
    `--` is a flag."""
    values: list[str] | None = None
    taking = False
    for word in extra:
        if word == "--":
            break
        name, eq, value = word.partition("=")
        if name in flags:
            values = values if values is not None else []
            taking = not eq
            if eq:
                values.append(value)
        elif taking and not word.startswith("-"):
            values.append(word)  # type: ignore[union-attr]
        else:
            taking = False
    return values


def has_flag(extra: Sequence[str], flag: str) -> bool:
    for word in extra:
        if word == "--":
            return False
        if word == flag or word.startswith(flag + "="):
            return True
    return False


# --- Claude Code ------------------------------------------------------------------------------------------------

@dataclass
class _Source:
    name: str  # for the line
    data: Any  # the parsed settings, or None
    anchor: Path | None  # where a `/x` rule anchors; None: it cannot be resolved
    error: str | None = None


def _loads(text: str) -> Any:
    """`json.loads`, with JSON nested too deep for Python (RecursionError) read as not valid JSON (ValueError)."""
    try:
        return json.loads(text)
    except RecursionError:
        raise ValueError("nested too deep") from None


def _read_json(path: Path) -> tuple[Any, str | None]:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        return None, f"{path} cannot be read ({type(exc).__name__})"
    try:
        return _loads(text), None
    except ValueError:
        return None, f"{path} is not valid JSON"


def _file_source(name: str, path: Path, anchor: Path | None) -> _Source | None:
    if not os.path.lexists(path):
        return None
    if path.is_dir():
        return _Source(name, None, anchor, f"{path} is a folder")
    data, error = _read_json(path)
    return _Source(name, data, anchor, error)


def _repo_roots(cwd: Path) -> tuple[list[Path], str | None]:
    """The repository root above `cwd`, and for a worktree the main checkout's root too; and why a root could not
    be followed (a `gitdir:` or `commondir` that is not a local path is never looked up), else None."""
    for folder in (cwd, *cwd.parents):
        git = folder / ".git"
        if git.is_dir():
            return [folder], None
        if git.is_file():
            roots = [folder]
            try:
                line = git.read_text(encoding="utf-8").strip()
                if line.startswith("gitdir:"):
                    given = line[7:].strip()
                    if not is_local(given):
                        return roots, f"{git} names a git folder that is not a local path"
                    gitdir = Path(given)
                    gitdir = gitdir if gitdir.is_absolute() else folder / gitdir
                    common = gitdir / "commondir"
                    if common.is_file():
                        named = common.read_text(encoding="utf-8").strip()
                        if not is_local(named):
                            return roots, f"{common} names a folder that is not a local path"
                        base = Path(named)
                        base = base if base.is_absolute() else gitdir / base
                        roots.append(Path(os.path.abspath(base)).parent)
            except OSError:
                pass
            return roots, None
    return [], None


def _sources(cwd: Path, extra: Sequence[str], places: Places) -> list[_Source]:
    sources: list[_Source] = []
    if places.managed_dir is not None:
        found = _file_source("managed settings", places.managed_dir / "managed-settings.json", None)
        if found:
            sources.append(found)
        drop_ins = places.managed_dir / "managed-settings.d"
        if drop_ins.is_dir():
            try:
                names = sorted(entry.name for entry in os.scandir(drop_ins) if entry.name.endswith(".json"))
            except OSError:
                sources.append(_Source("managed settings", None, None, f"{drop_ins} cannot be read"))
                names = []
            for name in names:
                found = _file_source("managed settings", drop_ins / name, None)
                if found:
                    sources.append(found)
    for where, value in places.registry():
        if value is None:
            sources.append(_Source("managed settings", None, None, f"the registry value {where}\\Settings cannot be "
                                   "read as text"))
            continue
        try:
            sources.append(_Source("managed settings", _loads(value), None))
        except ValueError:
            sources.append(_Source("managed settings", None, None, f"the registry value {where}\\Settings is not "
                                   "valid JSON"))
    if not is_local(places.config_dir):
        sources.append(_Source("user settings", None, None, f"Claude Code's config folder {places.config_dir} is not "
                               "a local path"))
    else:
        found = _file_source("server-managed settings", places.config_dir / "remote-settings.json", None)
        if found:
            sources.append(found)
        found = _file_source("user settings", places.config_dir / "settings.json", places.config_dir)
        if found:
            sources.append(found)
    found = _file_source("project settings", cwd / ".claude" / "settings.json", cwd)
    if found:
        sources.append(found)
    locals_seen: set[str] = set()
    roots, why = _repo_roots(cwd)
    if why:
        sources.append(_Source("local settings", None, None, why))
    for folder in (cwd, *roots):
        path = folder / ".claude" / "settings.local.json"
        key = os.path.normcase(os.path.abspath(path))
        if key in locals_seen:
            continue
        locals_seen.add(key)
        found = _file_source("local settings", path, cwd)
        if found:
            sources.append(found)
    for given in flag_values(extra, (SETTINGS_FLAG,)) or []:
        text = given.strip()
        if text.startswith("{"):
            try:
                sources.append(_Source("--settings", _loads(text), cwd))
            except ValueError:
                sources.append(_Source("--settings", None, cwd, "the JSON given to --settings is not valid"))
        elif not is_local(text):
            sources.append(_Source("--settings", None, None, f"the --settings file {text} is not a local path"))
        else:
            path = Path(os.path.expanduser(text))
            path = path if path.is_absolute() else cwd / path
            found = _file_source("--settings", path, path.parent)
            sources.append(found or _Source("--settings", None, None, f"the --settings file {path} cannot be found"))
    return sources


_RULE = re.compile(r"^\s*([^()\s][^()]*?)\s*(?:\((.*)\))?\s*$", re.S)


def _parse_rule(rule: str) -> tuple[str, str | None] | None:
    match = _RULE.match(rule)
    if not match:
        return None
    return match.group(1), match.group(2)


def _names_tool(rule_tool: str, full: str) -> bool:
    """Whether a rule's tool part names the tool `full` (`mcp__<server>__<tool>`): the name, a glob that matches it,
    or the server's bare `mcp__<server>`."""
    if fnmatch.fnmatchcase(full, rule_tool):
        return True
    return not any(ch in rule_tool for ch in "*?[") and full.startswith(rule_tool + "__")


def _drive_path(rest: str) -> str:
    """`//<rest>` as an absolute pattern: on Windows `c/x` is `C:/x`, and with no drive letter (`**/x`, `Users/x`)
    it matches on any drive; elsewhere `/<rest>`."""
    if sys.platform == "win32" or os.name == "nt":
        first, _, after = rest.partition("/")
        if len(first) == 1 and first.isalpha():
            return f"{first.upper()}:/{after}".rstrip("/") if after else f"{first.upper()}:/"
        return "**/" + rest if not rest.startswith("**") else rest
    return "/" + rest


def _posix(path: Path) -> str:
    return str(path).replace("\\", "/").rstrip("/")


# The characters a rule's path may hold for abc to resolve it: letters, digits and these. Anything else (`[ ] { }`, a
# `\\` escape, `!`, `:`, quotes, a control character) is read by Claude Code's gitignore-style matching in ways abc
# does not copy exactly, so such a rule is unresolved.
_SPEC_PUNCTUATION = frozenset(" _.-/*?~@+,=%&'#$()")


def _plain_spec(spec: str) -> bool:
    """Whether abc can resolve `spec` exactly: only the characters above, no space at either end (gitignore keeps a
    leading one and drops a trailing one), not a comment (`#`), and no `.` or `..` folder or empty folder name
    inside it (`//` and `./` at the start, and a `/` at the end, are fine)."""
    if not spec or spec != spec.strip() or spec.startswith("#"):
        return False
    if not all(ch.isalnum() or ch in _SPEC_PUNCTUATION for ch in spec):
        return False
    body = spec[2:] if spec.startswith(("//", "./", "~/")) else spec.lstrip("/")
    parts = body.rstrip("/").split("/")
    return body.rstrip("/") == "" or all(part not in ("", ".", "..") for part in parts)


def resolve_read(spec: str, anchor: Path | None, cwd: Path, home: Path, added: Sequence[Path]) -> list[str] | None:
    """The absolute patterns a `Read(<spec>)` deny rule covers; None when abc cannot resolve it exactly
    (`_plain_spec`), or it is anchored where there is no anchor."""
    if not _plain_spec(spec):
        return None
    if spec.startswith("//"):
        return [_drive_path(spec[2:])]
    if spec.startswith("~/") or spec == "~":
        return [f"{_posix(home)}/{spec[2:]}".rstrip("/")]
    if spec.startswith("/"):
        if anchor is None:
            return None
        return [f"{_posix(anchor)}/{spec[1:]}".rstrip("/")]
    bases = (cwd, *added)
    if spec.startswith("./"):
        rest = spec[2:]
        return [f"{_posix(base)}/{rest}".rstrip("/") for base in bases]
    body = spec.rstrip("/")
    any_depth = "/" not in body or bool(re.fullmatch(r"[^/*?]+/\*\*", body)) or body.startswith("**/")
    if any_depth:
        body = body[3:] if body.startswith("**/") else body
        return [f"{_posix(base)}/**/{body}" for base in bases]
    return [f"{_posix(base)}/{body}" for base in bases]


def claude_policy(cwd: str, env: Mapping[str, str], extra: Sequence[str], places: Places | None = None, *,
                  rules_only: bool = False) -> ClaudePolicy:
    """What abc may give a Claude Code session started in `cwd` with `env` and the user's `extra` arguments. With
    `rules_only` (each turn), only the permission rules are read: not whether a server may be given."""
    places = places or Places.of(env)
    folder = Path(os.path.abspath(cwd))
    policy = ClaudePolicy()
    if rules_only:
        _rules(policy, folder, extra, places, _sources(folder, extra, places))
        return policy
    if has_flag(extra, STRICT_MCP_FLAG):
        policy.no_server = "your own arguments give Claude Code --strict-mcp-config"
        return policy
    if flag_values(extra, MCP_CONFIG_FLAGS) is not None:
        policy.no_server = ("your own arguments give Claude Code an --mcp-config, so abc could not be sure which "
                            f"{SERVER} server its approval would cover")
        return policy
    if places.managed_dir is not None and os.path.lexists(places.managed_dir / "managed-mcp.json"):
        policy.no_server = (f"your organization's {places.managed_dir / 'managed-mcp.json'} allows no MCP server given "
                            "at launch (Claude Code would not start)")
        return policy
    elsewhere = _server_configured(folder, places)
    sources = _sources(folder, extra, places)
    for source in sources:
        if isinstance(source.data, dict) and isinstance(source.data.get("managedMcpServers"), dict) \
                and SERVER in source.data["managedMcpServers"]:
            elsewhere = elsewhere or f"your {source.name}' managedMcpServers"
    if elsewhere:
        policy.no_server = f"a server named {SERVER} is already configured in {elsewhere}"
        return policy
    _rules(policy, folder, extra, places, sources)
    if not policy.offered():
        policy.no_server = NONE_LEFT
    return policy


def _rules(policy: ClaudePolicy, folder: Path, extra: Sequence[str], places: Places, sources: list[_Source]) -> None:
    """The user's permission rules, from `sources` and `extra`, into `policy`."""
    added = [Path(os.path.abspath(os.path.join(folder, os.path.expanduser(d))))
             for d in flag_values(extra, (ADD_DIR_FLAG,)) or [] if d.strip()]
    rules: list[tuple[str, Path | None, str, bool]] = []  # (rule, anchor, where, a deny rule)
    for source in sources:
        if source.error:
            policy.unresolved.append(source.error)
            continue
        data = source.data
        if not isinstance(data, dict):
            policy.unresolved.append(f"the {source.name} are not a JSON object")
            continue
        permissions = data.get("permissions", {})
        if not isinstance(permissions, dict):
            policy.unresolved.append(f"the {source.name}' permissions are not an object")
            continue
        for key in ("additionalDirectories",):
            dirs = permissions.get(key)
            if isinstance(dirs, list):
                for d in dirs:
                    if isinstance(d, str) and d.strip():
                        added.append(Path(os.path.abspath(os.path.join(folder, os.path.expanduser(d)))))
        for key in ("deny", "ask"):
            listed = permissions.get(key, [])
            if not isinstance(listed, list):
                policy.unresolved.append(f"the {source.name}' permissions.{key} is not a list")
                continue
            for rule in listed:
                if isinstance(rule, str):
                    rules.append((rule, source.anchor, source.name, key == "deny"))
                else:
                    policy.unresolved.append(f"a rule in the {source.name}' permissions.{key} is not text")
    for given in flag_values(extra, DISALLOWED_FLAGS) or []:
        for rule in _split_rules(given):
            rules.append((rule, folder, "--disallowedTools", True))

    for base in added:
        if not is_local(base):  # never looked up (`is_local`), and a rule relative to it is not one abc can follow
            policy.unresolved.append(f"the added folder {base} is not a local path")
    patterns: list[str] = []
    for rule, anchor, where, deny in rules:
        parsed = _parse_rule(rule)
        if parsed is None:
            policy.unresolved.append(f"the rule {rule!r} in your {where} could not be read")
            continue
        tool, spec = parsed
        for name, full in NAMES.items():
            if _names_tool(tool, full):
                policy.user_ruled.add(name)
        if not fnmatch.fnmatchcase("Read", tool):
            continue
        if spec is None or spec.strip() in ("*", "**"):
            patterns.append("**")  # every read: `Read`, `Read(*)`, `*`
            continue
        resolved = resolve_read(spec, anchor, folder, places.home, added)
        if resolved is None:
            policy.unresolved.append(f"the rule {rule!r} in your {where} could not be resolved to a path")
            continue
        patterns.extend(resolved)
    policy.deny_patterns = list(dict.fromkeys(patterns))


def _split_rules(given: str) -> list[str]:
    """A `--disallowedTools` value split at commas and spaces outside brackets, as Claude Code splits it."""
    out, depth, word = [], 0, ""
    for ch in given:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        if depth == 0 and ch in ", ":
            if word.strip():
                out.append(word.strip())
            word = ""
        else:
            word += ch
    if word.strip():
        out.append(word.strip())
    return out


def _server_configured(cwd: Path, places: Places) -> str | None:
    """Where a server named `abc-tools` is already configured for Claude Code (`~/.claude.json`, at the top or under
    this project, and `.mcp.json` here or above), else None. A file that cannot be read is passed over: Claude Code
    reports it."""
    for path in dict.fromkeys((places.config_dir / ".claude.json", places.home / ".claude.json")):
        if not is_local(path):
            continue  # never looked up (`is_local`); the user settings there are unresolved already
        data, _error = _read_json(path) if path.is_file() else (None, None)
        if not isinstance(data, dict):
            continue
        servers = data.get("mcpServers")
        if isinstance(servers, dict) and SERVER in servers:
            return str(path)
        projects = data.get("projects")
        if isinstance(projects, dict):
            for key, entry in projects.items():
                if not isinstance(entry, dict) or not isinstance(entry.get("mcpServers"), dict):
                    continue
                try:
                    same = os.path.normcase(os.path.abspath(key)) in {
                        os.path.normcase(str(folder)) for folder in (cwd, *cwd.parents)}
                except (TypeError, ValueError):
                    same = False
                if same and SERVER in entry["mcpServers"]:
                    return f"{path} (this project's entry)"
    for folder in (cwd, *cwd.parents):
        path = folder / ".mcp.json"
        if path.is_file():
            data, _error = _read_json(path)
            servers = data.get("mcpServers") if isinstance(data, dict) else None
            if isinstance(servers, dict) and SERVER in servers:
                return str(path)
    return None


# --- Codex ------------------------------------------------------------------------------------------------------

def codex_conflict(cwd: str, env: Mapping[str, str], extra: Sequence[str], home: Path | None = None) -> str | None:
    """Why abc must not give a Codex session its server (an `abc-tools` server already in the user's Codex config, a
    project config or a `-c`), else None."""
    import tomllib

    if any(SERVER in word and "mcp_servers" in word for word in extra):
        return f"your own arguments to Codex name an mcp_servers.{SERVER}"
    raw = next((v for k, v in env.items() if k.upper() == "CODEX_HOME"), "").strip()
    if raw and not is_local(raw):
        return f"CODEX_HOME ({raw}) is not a local path, so abc did not look in it for a server named {SERVER}"
    codex_home = Path(os.path.expanduser(raw)) if raw else (home or Path(os.path.expanduser("~"))) / ".codex"
    folder = Path(os.path.abspath(cwd))
    for path in (codex_home / "config.toml", *(f / ".codex" / "config.toml" for f in (folder, *folder.parents))):
        if not path.is_file():
            continue
        try:
            data = tomllib.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError, RecursionError):
            return f"{path} could not be read, so abc could not check it for a server named {SERVER}"
        servers = data.get("mcp_servers")
        if isinstance(servers, dict) and SERVER in servers:
            return f"a server named {SERVER} is already configured in {path}"
    return None


def launch_refused(exc: OSError) -> str:
    """Why no server is given when the launch's files cannot be made where they must be (`launch.OutsideState`)."""
    return (f"the folder for its launch files could not be made inside abc's state folder, so abc wrote nothing "
            f"there ({exc})")

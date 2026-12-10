"""`abc doctor`: checks what abc needs, one row each, and writes nothing itself (Codex, asked for its version and
sign-in, keeps its own helper files under its home, as any `codex` command does).

It never imports Textual at the top, so it runs where abc itself cannot start. It spends no quota: each CLI is asked
for its version, and Claude Code and Codex whether they are signed in (`claude auth status --json`, of which only
`loggedIn` is read, and `codex login status`, of which only the exit code is read). No output of a command is ever
shown: it can hold an email or an organisation. The NVIDIA key is named by its variable, set or not set, never shown.

Rows, in order: abc itself (version, the code it runs from, Python, Textual, every `abc` on PATH), the terminal,
each route (the CLI the route would start, found by the route's own lookup, its version against the floor and the
version abc was checked on, sign-in), the bridge each route's agent starts (the host registrations the bridge's own
`agent-bridge doctor` checks, and whether each runs the same code as abc), the bridge's state folder, and the
nesting marker.

A route that is not set up, a bridge registration that does not work, a bridge setting that does not load and a
state folder that does not read are warnings, never failures, so an install with one agent passes. It fails when
abc cannot start (Textual missing, Python too old), when no agent CLI is found that runs, or when a CLI is older
than the oldest version abc works with. Exit 1 on a failure.
"""

from __future__ import annotations

import argparse
import dataclasses
import importlib.metadata
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from agent_bridge.install_cmd import Check, parse_version

Runner = Callable[[Sequence[str]], "subprocess.CompletedProcess[str]"]
Resolver = Callable[[str | None], list[str]]

DIST = "agent-bridge"
TESTED = {"claude": (2, 1, 341), "codex": (0, 172, 0), "agy": (1, 5, 27)}  # the versions abc was checked on
FLOORS = {"claude": (2, 1, 259), "codex": None, "agy": (1, 5, 7)}  # the bridge's own floors (install_cmd)
ROUTE_HOSTS = (("claude", "claude-code"), ("codex", "codex"), ("agy", "antigravity"))
MIN_COLUMNS, MIN_ROWS = 80, 20
INSTALL_DOCS = "https://github.com/Ashwin-RN/agent-bridge/blob/main/docs/install.md#install-abc-with-one-line"
INSTALL_FIX = f"run abc's one-line install again ({INSTALL_DOCS})"
BIN_VARS = {"claude": "AGENT_BRIDGE_CLAUDE_BIN", "codex": "AGENT_BRIDGE_CODEX_BIN", "agy": "AGENT_BRIDGE_AGY_BIN"}


def _version_text(version: tuple[int, ...] | None) -> str:
    return ".".join(map(str, version)) if version else "?"


def _run(runner: Runner, argv: Sequence[str]) -> subprocess.CompletedProcess[str] | None:
    """The command's result, or None when it could not be run or did not end in time."""
    try:
        return runner(argv)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def _default_runner(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
    """Each CLI is asked in the environment the routes give their child (`claude.host_env`): run from inside a
    Claude Code session or a bridge job, the markers of those are not passed on."""
    from agent_bridge.chat.claude import host_env

    return subprocess.run(list(argv), capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=20, check=False, stdin=subprocess.DEVNULL, env=host_env())


def safe_url(url: str) -> str:
    """The URL without a user, a password, a query or a fragment: what is safe to show."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return "(not a URL)"
    host = parts.hostname or ""
    try:
        port = parts.port
    except ValueError:
        return "(not a URL)"
    if port:
        host = f"{host}:{port}"
    return urlunsplit((parts.scheme, host, parts.path, "", ""))


def safe_origin(url: str) -> str:
    """Only the URL's scheme, host and port: a gateway may carry a credential in its path."""
    shown = safe_url(url)
    if shown == "(not a URL)":
        return shown
    parts = urlsplit(shown)
    return urlunsplit((parts.scheme, parts.netloc, "", "", "")) or "(not a URL)"


# --- abc itself -------------------------------------------------------------------------------------------------


def check_abc(env: Mapping[str, str], path_lookup_all: Callable[[str], list[str]],
              textual_version: Callable[[], str | None]) -> list[Check]:
    from agent_bridge import __version__

    checks = [Check("abc", "ok", f"{__version__}, running from {Path(__file__).resolve().parents[1]}")]
    checks.append(_source_check())
    need = _requires_python()
    shown = ".".join(map(str, sys.version_info[:3]))
    if need is not None and sys.version_info[:len(need)] < need:
        checks.append(Check("python", "fail", f"{shown}, older than {_version_text(need)}", INSTALL_FIX))
    else:
        checks.append(Check("python", "ok", f"{shown} ({sys.executable})"))
    textual = textual_version()
    if textual is None:
        checks.append(Check("textual", "fail", "not installed: abc cannot open its screen",
                            "install abc with its chat extra: " + INSTALL_FIX))
    else:
        checks.append(Check("textual", "ok", textual))
    found = path_lookup_all("abc")
    if not found:
        checks.append(Check("abc on PATH", "warn", "not found: abc runs only by its full path",
                            "uv tool update-shell, then open a new terminal"))
    elif len(found) > 1:
        checks.append(Check("abc on PATH", "warn", f"{len(found)} found, the first one runs: " + "; ".join(found),
                            "remove the ones you do not use"))
    else:
        checks.append(Check("abc on PATH", "ok", found[0]))
    return checks


def _source_check() -> Check:
    """Where the installed code came from: a Git commit, a folder (editable or not), or not known."""
    try:
        raw = importlib.metadata.distribution(DIST).read_text("direct_url.json")
    except importlib.metadata.PackageNotFoundError:
        return Check("installed from", "warn", "agent-bridge is not installed as a package", INSTALL_FIX)
    if not raw:
        return Check("installed from", "ok", "a package index")
    try:
        data = json.loads(raw)
    except ValueError:
        return Check("installed from", "warn", "its install record does not read", INSTALL_FIX)
    url = safe_url(str(data.get("url") or ""))
    vcs = data.get("vcs_info") if isinstance(data.get("vcs_info"), dict) else None
    if vcs is not None:
        commit = str(vcs.get("commit_id") or "")[:12] or "?"
        return Check("installed from", "ok", f"{url} at commit {commit}")
    if isinstance(data.get("dir_info"), dict) and data["dir_info"].get("editable"):
        return Check("installed from", "ok", f"{url} (editable: it runs that folder's code as it changes)")
    return Check("installed from", "ok", url or "not known")


def _requires_python() -> tuple[int, ...] | None:
    try:
        spec = importlib.metadata.metadata(DIST).get("Requires-Python") or ""
    except importlib.metadata.PackageNotFoundError:
        return None
    floor = parse_version(spec + ".0.0") if spec.count(".") < 2 else parse_version(spec)
    return floor[:2] if floor else None


def _textual_version() -> str | None:
    try:
        return importlib.metadata.version("textual")
    except importlib.metadata.PackageNotFoundError:
        return None


def path_lookup_all(name: str, env: Mapping[str, str] | None = None) -> list[str]:
    """Every program called `name` on PATH, in the order PATH gives them."""
    env = os.environ if env is None else env
    exts = [""]
    if os.name == "nt":
        exts = [e.lower() for e in (env.get("PATHEXT") or ".COM;.EXE;.BAT;.CMD").split(";") if e]
    found: list[str] = []
    seen: set[str] = set()
    for folder in (env.get("PATH") or "").split(os.pathsep):
        if not folder.strip():
            continue
        for ext in exts:
            candidate = Path(folder.strip().strip('"')) / f"{name}{ext}"
            key = os.path.normcase(str(candidate))
            if key in seen:
                continue
            try:
                if candidate.is_file():
                    seen.add(key)
                    found.append(str(candidate))
            except OSError:
                continue
    return found


# --- the terminal -----------------------------------------------------------------------------------------------


def check_terminal(env: Mapping[str, str], is_tty: bool, size: os.terminal_size | None, encoding: str) -> list[Check]:
    checks: list[Check] = []
    if not is_tty:
        checks.append(Check("terminal", "warn", "not a terminal (output is piped): abc needs one to open its screen",
                            "run abc in a terminal window"))
    elif size is not None and (size.columns < MIN_COLUMNS or size.lines < MIN_ROWS):
        checks.append(Check("terminal", "warn", f"{size.columns}x{size.lines}, smaller than "
                                                f"{MIN_COLUMNS}x{MIN_ROWS}", "make the window larger"))
    else:
        shown = f"{size.columns}x{size.lines}" if size is not None else "size not known"
        checks.append(Check("terminal", "ok", shown))
    if is_tty and "utf" not in encoding.lower().replace("-", ""):
        checks.append(Check("terminal text", "warn", f"{encoding}: some characters may not show",
                            "use a UTF-8 terminal (Windows Terminal, or PYTHONUTF8=1)"))
    colours = "24-bit" if (env.get("COLORTERM", "").lower() in {"truecolor", "24bit"} or env.get("WT_SESSION")) \
        else "not known (COLORTERM is not set)"
    checks.append(Check("terminal colours", "ok", colours))
    return checks


# --- the routes -------------------------------------------------------------------------------------------------


def _cli_rows(route: str, label: str, resolve: Callable[[], list[str]], runner: Runner) -> tuple[list[Check], list[str] | None]:
    """The CLI row of a route: found, its version against the floor and the version abc was checked on."""
    try:
        argv = resolve()
    except (OSError, ValueError) as exc:
        reason = str(exc) if isinstance(exc, FileNotFoundError) else type(exc).__name__
        return [Check(label, "warn", f"not found: {reason}", _not_found_fix(route, reason))], None
    shown = " ".join(argv)
    result = _run(runner, [*argv, "--version"])
    if result is None:
        return [Check(label, "warn", f"{shown} could not be run", f"run `{route} --version`, or reinstall {route}")], \
            None
    version = parse_version((result.stdout or "") + (result.stderr or ""))
    if version is None:
        return [Check(label, "warn", f"{shown}: its version could not be read", f"run `{route} --version`")], argv
    floor, tested = FLOORS[route], TESTED[route]
    if floor and version < floor:
        return [Check(label, "fail", f"{_version_text(version)}, older than {_version_text(floor)} ({shown})",
                      f"update {route} to {_version_text(floor)} or newer")], argv
    note = ""
    if version > tested:
        note = f"; newer than {_version_text(tested)}, the version abc was checked on"
    elif version < tested:
        note = f"; older than {_version_text(tested)}, the version abc was checked on"
    return [Check(label, "ok", f"{_version_text(version)} ({shown}){note}")], argv


def _not_found_fix(route: str, reason: str) -> str:
    """The fix for a CLI that is not found, as its own reason gives it: a Windows shell shim, a setting that names no
    file, or nothing on PATH."""
    var = BIN_VARS[route]
    if "shell shim" in reason:
        return f"set {var} to claude.exe (the native install puts it in ~/.local/bin)"
    if f"Configured {var}" in reason:
        return f"set {var} to the {route} program, or unset it"
    return f"install {route}, if you use this route"


def _default_route_missing(rows: list[Check], found: Mapping[str, bool], works: Mapping[str, bool]) -> list[Check]:
    """Plain `abc` starts Claude Code: with Claude Code not found and another route found that works (no failing
    row), its row says so and names that route."""
    if found.get("claude"):
        return rows
    other = next((route for route in ("codex", "agy") if works.get(route)), None)
    if other is None:
        return rows
    out: list[Check] = []
    for row in rows:
        if row.name == "Claude Code" and row.status != "ok":
            fix = row.fix.removesuffix(", if you use this route")
            row = Check(row.name, row.status, row.detail,
                        f"plain `abc` starts Claude Code, so it will not start: {fix}, or start abc with "
                        f"`abc --orchestrator {other}`")
        out.append(row)
    return out


def check_claude(env: Mapping[str, str], runner: Runner, resolve: Resolver) -> tuple[list[Check], bool]:
    configured = (env.get("AGENT_BRIDGE_CLAUDE_BIN") or "").strip() or None
    rows, argv = _cli_rows("claude", "Claude Code", lambda: resolve(configured), runner)
    if argv is None:
        return rows, False
    result = _run(runner, [*argv, "auth", "status", "--json"])
    signed_in: Any = None
    if result is not None:
        try:
            data = json.loads(result.stdout or "")
            signed_in = data.get("loggedIn") if isinstance(data, dict) else None
        except ValueError:
            signed_in = None
    if signed_in is True:
        rows.append(Check("Claude Code: signed in", "ok", "yes"))
    elif signed_in is False:
        rows.append(Check("Claude Code: signed in", "warn", "no", "run `claude` and sign in with /login"))
    else:
        rows.append(Check("Claude Code: signed in", "warn", "could not tell", "run `claude auth status`"))
    return rows, True


def check_codex(env: Mapping[str, str], runner: Runner, resolve: Resolver) -> tuple[list[Check], bool]:
    configured = (env.get("AGENT_BRIDGE_CODEX_BIN") or "").strip() or None
    rows, argv = _cli_rows("codex", "Codex", lambda: resolve(configured), runner)
    if argv is None:
        return rows, False
    result = _run(runner, [*argv, "login", "status"])
    if result is None:
        rows.append(Check("Codex: signed in", "warn", "could not tell", "run `codex login status`"))
    elif result.returncode == 0:
        rows.append(Check("Codex: signed in", "ok", "yes"))
    else:
        rows.append(Check("Codex: signed in", "warn", "no", "run `codex login`"))
    return rows, True


def check_agy(env: Mapping[str, str], runner: Runner, resolve: Resolver) -> tuple[list[Check], bool]:
    configured = (env.get("AGENT_BRIDGE_AGY_BIN") or "").strip() or None
    rows, argv = _cli_rows("agy", "agy", lambda: resolve(configured), runner)
    return rows, argv is not None


def check_nvidia(env: Mapping[str, str], settings_from_env: Callable[[], Any], codex_found: bool) -> list[Check]:
    """NVIDIA runs Codex with a provider of its own: its settings, and its key named by its variable only."""
    from agent_bridge.backends.nvidia import has_nvidia_key, resolve_nvidia_model

    try:
        settings = settings_from_env()
        key_env = settings.nvidia_key_env
        key_set = has_nvidia_key(settings, environ=env)
    except ValueError:
        # Its message can hold the value of the variable it names, which may be a key pasted in the wrong place.
        return [Check("bridge settings", "warn", "an AGENT_BRIDGE_ variable holds a value the bridge does not take",
                      "run `agent-bridge doctor`, or check the AGENT_BRIDGE_NVIDIA_* variables")]
    rows: list[Check] = []
    if key_set:
        rows.append(Check("NVIDIA: key", "ok", f"{key_env} is set"))
    else:
        rows.append(Check("NVIDIA: key", "warn", f"{key_env} is not set",
                          f"set {key_env} to your NVIDIA API key, if you use this route"))
    rows.append(Check("NVIDIA: endpoint", "ok", f"{safe_origin(settings.nvidia_base_url)}, model "
                                                f"{resolve_nvidia_model(settings, None)}"))
    home = Path(settings.nvidia_codex_home).expanduser()
    rows.append(Check("NVIDIA: Codex home", "ok", f"{home}" + ("" if home.is_dir() else " (made on first use)")))
    if not codex_found:
        rows.append(Check("NVIDIA: Codex", "warn", "Codex is not found, and NVIDIA runs through it",
                          "install codex, if you use this route"))
    return rows


# --- the bridge each route's agent starts -----------------------------------------------------------------------


def check_bridges(env: Mapping[str, str], roots: Any, path_lookup: Callable[[str], str | None],
                  routes_found: Mapping[str, bool]) -> list[Check]:
    """The registration each agent reads to start the bridge for abc's sub-agents (the checks of
    `agent-bridge doctor`), and whether it runs the code abc runs. NVIDIA is handed abc's own bridge."""
    from agent_bridge import hosts as hosts_mod
    from agent_bridge import install_cmd

    skills = {name: install_cmd.packaged_skill(name) for name in install_cmd.SKILL_NAMES}
    by_name = {host.name: host for host in hosts_mod.HOSTS}
    rows: list[Check] = []
    own = os.path.normcase(os.path.abspath(sys.executable))
    for route, host_name in ROUTE_HOSTS:
        if not routes_found.get(route):
            continue
        host = by_name[host_name]
        # One registration for every row: the one the agent itself uses (`effective_registration`). The install
        # module's host check reads the user's file first, so it is handed the host with only that scope's file.
        found = effective_registration(host, roots)
        scope, entry = (found[0], found[2]) if found else ("user", None)
        seen_as = dataclasses.replace(host, **{"user_config" if scope == "project" else "project_config": None})
        plain = f"agent-bridge install --host {host.name}"
        install = plain + (f" --scope project (in {roots.project})" if scope == "project" else "")
        # Only a row read from the entry is fixed at the entry's scope: a setting kept in a user file (Claude Code's
        # timeout and approval in its settings.json) is written by the user-scope install alone.
        from_entry = [": command"]
        if not host.timeout.file:
            from_entry.append(": tool-call limit")
        if host.approval is not None and host.approval.kind == "entry":
            from_entry.append(": approval")
        # A registration that does not work breaks only sub-agent jobs through that agent, never abc's chat.
        for c in install_cmd.check_host(seen_as, roots, path_lookup, skills):
            fix = c.fix
            if c.name.endswith(tuple(from_entry)) and fix.startswith(plain):
                fix = install + fix[len(plain):]
            rows.append(Check(c.name, "warn" if c.status == "fail" else c.status, c.detail, fix))
        if entry is None:
            continue
        command = install_cmd._entry_command(host, entry)
        label = f"{host.label}: bridge code"
        if not command or not Path(command).is_absolute():
            rows.append(Check(label, "warn", f"cannot tell which code `{command or '(none)'}` runs",
                              f"{install}, run from this install"))
        elif os.path.normcase(os.path.abspath(command)) == own:
            rows.append(Check(label, "ok", "the same as abc's"))
        else:
            rows.append(Check(label, "warn", f"{command}, not abc's {sys.executable}: sub-agent jobs run that code",
                              f"leave it if you mean it; else {install}, run from this install"))
    rows.append(Check("NVIDIA: bridge", "ok", "abc hands its own bridge (the same code) to Codex"))
    return rows


def effective_registration(host: Any, roots: Any) -> tuple[str, Path, Any] | None:
    """The bridge registration the agent itself uses, as (scope, file, entry), or None.

    A project's registration wins over the user's, as the agents read them: Claude Code puts a project's `.mcp.json`
    over `~/.claude.json`, and Codex puts a project's `.codex/config.toml` over the user's `config.toml`, but reads it
    only when the project is trusted (`trust_level = "trusted"` under `[projects.'<folder>']` in the user's
    `config.toml`, for the folder or the nearest one above it that is named there)."""
    from agent_bridge import install_cmd

    found: dict[str, tuple[str, Path, Any]] = {}
    user_path, _ = install_cmd.config_path(host, roots, "user")
    for scope in ("project", "user"):
        path, why_not = install_cmd.config_path(host, roots, scope)
        if path is None or why_not is not None or not install_cmd._exists(path):
            continue
        if scope == "project" and user_path is not None and _same_file(path, user_path):
            continue  # run from the home folder, the project's file is the user's own
        try:
            entry = install_cmd.registered_entry(host, path)
        except install_cmd.Unsafe:
            continue
        if entry is not None:
            found[scope] = (scope, path, entry)
    if "project" in found and (host.name != "codex" or _codex_trusts(roots, user_path)):
        return found["project"]
    return found.get("user")


def _same_file(a: Path, b: Path) -> bool:
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def _codex_trusts(roots: Any, user_config: Path | None) -> bool:
    """Whether Codex reads the project folder's own config: the nearest of the folder and those above it that the
    user's config.toml names under [projects] is marked trusted."""
    import tomllib

    from agent_bridge import install_cmd

    raw = install_cmd._read_bytes(user_config) if user_config is not None else None
    try:
        data = tomllib.loads(raw.decode("utf-8-sig")) if raw else {}
    except (UnicodeDecodeError, tomllib.TOMLDecodeError):
        return False
    projects = data.get("projects") if isinstance(data.get("projects"), dict) else {}
    levels = {os.path.normcase(os.path.abspath(key)): value.get("trust_level")
              for key, value in projects.items() if isinstance(value, dict)}
    folder = Path(os.path.abspath(roots.project))
    for candidate in (folder, *folder.parents):
        level = levels.get(os.path.normcase(str(candidate)))
        if level is not None:
            return level == "trusted"
    return False


# --- the bridge's state folder ---------------------------------------------------------------------------------


def check_state(state_dir: Path) -> list[Check]:
    """As `agent-bridge doctor` reads it, but opened as immutable: a read-only open of a database left in WAL mode
    makes its `-wal` and `-shm` files, and doctor writes nothing. abc needs no state folder of its own, so anything
    amiss here is a warning."""
    import sqlite3

    from agent_bridge import install_cmd

    state_dir = state_dir.expanduser().resolve()
    if not install_cmd._is_dir(state_dir):
        return [Check("state folder", "ok", f"{state_dir} (made on the bridge's first start)")]
    checks = [Check("state folder", "ok", str(state_dir))]
    db = state_dir / "bridge.db"
    if not install_cmd._exists(db):
        checks.append(Check("database", "ok", f"{db} (made on the bridge's first start)"))
        return checks
    try:
        conn = sqlite3.connect(f"{db.as_uri()}?mode=ro&immutable=1", uri=True)
        try:
            tables = conn.execute("SELECT count(*) FROM sqlite_master WHERE type = 'table'").fetchone()[0]
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return checks + [Check("database", "warn", f"{db} does not read: {type(exc).__name__}",
                               "run `agent-bridge doctor`")]
    checks.append(Check("database", "ok", f"{db} reads, {tables} tables"))
    return checks


# --- the command ------------------------------------------------------------------------------------------------


def _default_resolvers() -> dict[str, Resolver]:
    from agent_bridge.backends.agy import resolve_agy_command
    from agent_bridge.backends.claude import resolve_claude_command
    from agent_bridge.backends.codex import resolve_codex_command

    return {"claude": resolve_claude_command, "codex": resolve_codex_command, "agy": resolve_agy_command}


def _print(line: str) -> None:
    """Print without failing on a console that cannot show a character (a cp1252 pipe)."""
    encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
    print(line.encode(encoding, "replace").decode(encoding, "replace"))


def run(
    argv: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
    runner: Runner | None = None,
    resolvers: Mapping[str, Resolver] | None = None,
    path_lookup: Callable[[str], str | None] = shutil.which,
    lookup_all: Callable[[str], list[str]] | None = None,
    textual_version: Callable[[], str | None] = _textual_version,
    settings_from_env: Callable[[], Any] | None = None,
    terminal: tuple[bool, os.terminal_size | None, str] | None = None,
    out: Callable[[str], None] = _print,
) -> int:
    """`abc doctor`: read-only checks, one row each. Exit 1 if any fails."""
    from agent_bridge import install_cmd
    from agent_bridge.config import Settings
    from agent_bridge.hosts import Roots

    parser = argparse.ArgumentParser(prog="abc doctor", description="Check what abc needs. Changes nothing.")
    parser.add_argument("--json", action="store_true", help="print the checks as JSON")
    args = parser.parse_args(list(argv))
    env = dict(os.environ) if env is None else dict(env)
    runner = runner or _default_runner
    resolvers = dict(resolvers or _default_resolvers())
    roots = Roots.for_home(home) if home is not None else Roots.from_env(env)
    if terminal is None:
        is_tty = sys.stdout.isatty()
        try:
            size: os.terminal_size | None = os.get_terminal_size() if is_tty else None
        except OSError:
            size = None
        terminal = (is_tty, size, getattr(sys.stdout, "encoding", None) or "")

    checks = check_abc(env, lookup_all or (lambda name: path_lookup_all(name, env)), textual_version)
    checks += check_terminal(env, *terminal)
    claude_rows, claude_found = check_claude(env, runner, resolvers["claude"])
    codex_rows, codex_found = check_codex(env, runner, resolvers["codex"])
    agy_rows, agy_found = check_agy(env, runner, resolvers["agy"])
    works = {route: found and not any(c.status == "fail" for c in rows)
             for route, found, rows in (("codex", codex_found, codex_rows), ("agy", agy_found, agy_rows))}
    claude_rows = _default_route_missing(claude_rows, {"claude": claude_found}, works)
    checks += claude_rows + codex_rows + agy_rows
    checks += check_nvidia(env, settings_from_env or Settings.from_env, codex_found)
    if not (claude_found or codex_found or agy_found):
        checks.append(Check("agents", "fail", "none of claude, codex, agy was found: abc has no agent to talk to",
                            "install at least one of them"))
    checks += check_bridges(env, roots, path_lookup, {"claude": claude_found, "codex": codex_found, "agy": agy_found})
    raw_state = (env.get("AGENT_BRIDGE_STATE_DIR") or "").strip()
    state_dir = Path(raw_state).expanduser() if raw_state else roots.home / ".agent-bridge"
    checks += check_state(state_dir)
    if (env.get(install_cmd.ENV_PARENT_JOB) or "").strip():
        checks.append(Check("nesting", "warn", f"{install_cmd.ENV_PARENT_JOB} is set: abc runs inside a bridge job, "
                                               "and its own bridge refuses to start jobs",
                            "run abc from a terminal of your own"))
    else:
        checks.append(Check("nesting", "ok", f"{install_cmd.ENV_PARENT_JOB} not set"))

    failed = any(c.status == "fail" for c in checks)
    if args.json:
        out(json.dumps({"ok": not failed, "checks": [c.__dict__ for c in checks]}, indent=2))
        return 1 if failed else 0
    width = max(len(c.name) for c in checks)
    for c in checks:
        out(f"{c.status:<4}  {c.name:<{width}}  {c.detail}")
    fixes = [c for c in checks if c.status != "ok" and c.fix]
    if fixes:
        out("\nTo fix:")
        for c in fixes:
            out(f"  {c.name}: {c.fix}")
    return 1 if failed else 0

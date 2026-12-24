"""`abc doctor`: checks what abc needs, one row each, and writes nothing itself (Codex, asked for its version and
sign-in, keeps its own helper files under its home, as any `codex` command does).

It spends no quota: each CLI is asked
for its version, and Claude Code and Codex whether they are signed in (`claude auth status --json`, of which only
`loggedIn` is read, and `codex login status`, of which only the exit code is read). No output of a command is ever
shown: it can hold an email or an organisation. The NVIDIA key and OpenRouter's free one are named by their variables,
set or not set, never shown. Which of their models work is read from the record abc and the bridge keep of it
(`model_health`); no model is asked, and nothing is asked of either provider.

Rows, in order: abc itself (version, the code it runs from, Python, the window's program, every `abc` on PATH), the terminal,
each route (the CLI the route would start, found by the route's own lookup, its version against the floor and the
version abc was checked on, sign-in), the bridge each route's agent starts (the host registrations the bridge's own
`agent-bridge doctor` checks, and whether each runs the same code as abc), the bridge's state folder, abc's own
settings file, and the nesting marker. Under them, in the text output only, what abc's own tracing record holds
(`trace.doctor_lines`: every recorded session, what each mechanism did and an estimate of what it saved), or one line
saying it is not recording and how to turn it on; read as the state folder is, writing nothing. Before it, also in the
text output only, what abc's settings turn on for each route (`mechanism_lines`): the tool server and each hook, as a
start with no launch flag would have them; and one line on abc's work record (`record.doctor_line`): on, off by the
setting, or not made yet, and one on the fresh start on Claude Code (`handover.doctor_line`), which needs it.

A route that is not set up, a bridge registration that does not work, a bridge setting that does not load, a
state folder that does not read and a settings file with something abc could not read are warnings, never
failures, so an install with one agent passes. It fails when
abc cannot start (its window's program missing, Python too old), when no agent CLI is found that runs, or when a CLI is older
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
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, NamedTuple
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
CHECK_HOW = ("abc checks them once a day while a window is open; the bridge's backends tool with refresh_models=True "
             "checks them at once")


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
    Claude Code session or a bridge job, the markers of those are not passed on. No provider's key goes with it
    (`keyed.without_keys`)."""
    from agent_bridge.backends.keyed import without_keys
    from agent_bridge.chat.claude import host_env

    return subprocess.run(list(argv), capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=20, check=False, stdin=subprocess.DEVNULL, env=without_keys(host_env()))


def safe_url(url: str) -> str:
    """The URL without a user, a password, a query or a fragment: what is safe to show."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return "(not a URL)"
    after = url.split("//", 1)[1] if parts.netloc and "//" in url else ""
    if "@" in after[len(parts.netloc):]:
        # A password with a `/`, `?` or `#` in it, not escaped (`https://user:12/secret@host/x`), puts the rest of it
        # in the path, the query or the fragment: what comes before the last `@` may be a credential, so the host is
        # taken from after it. A URL with an `@` in its own path or query is then shown with the wrong host, never
        # with a credential.
        rest = after.rpartition("@")[2]
        try:
            parts = urlsplit(f"{parts.scheme}://{rest}")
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


def check_abc(env: Mapping[str, str], path_lookup_all: Callable[[str], list[str]]) -> list[Check]:
    from agent_bridge import __version__

    checks = [Check("abc", "ok", f"{__version__}, running from {Path(__file__).resolve().parents[1]}")]
    checks.append(_source_check())
    need = _requires_python()
    shown = ".".join(map(str, sys.version_info[:3]))
    if need is not None and sys.version_info[:len(need)] < need:
        checks.append(Check("python", "fail", f"{shown}, older than {_version_text(need)}", INSTALL_FIX))
    else:
        checks.append(Check("python", "ok", f"{shown} ({sys.executable})"))
    from agent_bridge.chat.window import program

    window = program()[0]
    checks.append(Check("window", "ok", window) if os.path.exists(window) else
                  Check("window", "fail", "not in this install: abc cannot open its window (abc -p works)", INSTALL_FIX))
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


def check_nvidia(env: Mapping[str, str], settings_from_env: Callable[[], Any], codex_found: bool,
                 provider: Any = None) -> list[Check]:
    """A provider reached with a key runs Codex with a provider of its own (NVIDIA's, else `provider`: OpenRouter's):
    its settings, its key named by its variable only, its address, and what the record of which of its models answer
    says (`models_row`). The endpoint row warns when that record says the model in the settings is refused, and names
    the models known to work, and on OpenRouter when that model's id is not a free one. Nothing is asked of the
    provider: its key's limit and today's free requests are read when a session or a job starts, and by `/usage`."""
    from agent_bridge.backends import keyed, model_health

    provider = provider or keyed.NVIDIA
    label, name = provider.label, provider.name
    try:
        settings = settings_from_env()
        key_env = provider.key_env_in(settings)
        key_set = keyed.lookup_key(provider, settings, environ=env) is not None
    except ValueError:
        if provider is not keyed.NVIDIA:
            return []  # said once, by NVIDIA's rows: it is the same settings
        # Its message can hold the value of the variable it names, which may be a key pasted in the wrong place.
        return [Check("bridge settings", "warn", "an AGENT_BRIDGE_ variable holds a value the bridge does not take",
                      "run `agent-bridge doctor`, or check the AGENT_BRIDGE_NVIDIA_* variables")]
    rows: list[Check] = []
    if key_set:
        rows.append(Check(f"{label}: key", "ok", f"{key_env} is set"))
    else:
        kind = " whose credit limit is 0" if provider.guarded else ""
        rows.append(Check(f"{label}: key", "warn", f"{key_env} is not set",
                          f"set {key_env} to your {label} API key{kind}, if you use this route"))
    model = provider.model(settings, None)
    endpoint = f"{safe_origin(provider.base_url_in(settings))}, model {model}"
    fact = model_health.states(settings.state_dir, name).get(model)
    setting = f"AGENT_BRIDGE_{name.upper()}_MODEL"
    if provider.guarded and not keyed.free_id(model):
        rows.append(Check(f"{label}: endpoint", "warn", f"{endpoint}, which is not a free model: nothing starts on it",
                          f"set {setting} to a free model's id (it ends in :free), or leave it unset"))
    elif fact is not None and fact["state"] in (model_health.DOWN, model_health.NOT_ON_API):
        works = model_health.working(settings.state_dir, name, without=(model,))
        refused = model_health.refused_words(name, fact["state"])
        rows.append(Check(f"{label}: endpoint", "warn", f"{endpoint}, which {refused} as of {_when(fact['at'])}",
                          f"set {setting} to a model known to work: {', '.join(works)}" if works else
                          f"no other model is known to work yet: {CHECK_HOW}"))
    else:
        rows.append(Check(f"{label}: endpoint", "ok", endpoint))
    rows.append(models_row(settings.state_dir, name))
    home = provider.codex_home_in(settings)
    rows.append(Check(f"{label}: Codex home", "ok", f"{home}" + ("" if home.is_dir() else " (made on first use)")))
    if not codex_found:
        rows.append(Check(f"{label}: Codex", "warn", f"Codex is not found, and {label} runs through it",
                          "install codex, if you use this route"))
    return rows


def models_row(state_dir: Path, provider: str) -> Check:
    """`<provider>: models`, read from the record of which of its models answer (`model_health`) and nothing else:
    which work, which do not and why, how many are not known, and when they were last checked. A warning, with how to
    check, when the record holds nothing or names no model that works."""
    from agent_bridge.backends import model_health

    name = f"{model_health.LABELS.get(provider, provider)}: models"
    found, at = model_health.states(state_dir, provider), model_health.checked_at(state_dir, provider)
    if not found and at is None:
        return Check(name, "warn", "not checked yet: which models answer is not known", CHECK_HOW)
    works = model_health.working(state_dir, provider)
    refused = [f"{model} ({fact['why']}, {_when(fact['at'])})" for model, fact in found.items()
               if fact["state"] in (model_health.DOWN, model_health.NOT_ON_API)]
    unknown = sum(fact["state"] == model_health.UNKNOWN for fact in found.values())
    parts = [f"work: {', '.join(works) if works else 'none known'}", *([f"do not work: {'; '.join(refused)}"]
                                                                        if refused else []),
             *([f"{unknown} not known"] if unknown else []),
             f"last checked {_when(at)}" if at is not None else "not checked yet, only what jobs found"]
    return Check(name, "ok" if works else "warn", "; ".join(parts), "" if works else CHECK_HOW)


def _when(at: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(at))


# --- the bridge each route's agent starts -----------------------------------------------------------------------


def check_bridges(env: Mapping[str, str], roots: Any, path_lookup: Callable[[str], str | None],
                  routes_found: Mapping[str, bool]) -> list[Check]:
    """The registration each agent reads to start the bridge for abc's sub-agents (the checks of
    `agent-bridge doctor`), and whether it runs the code abc runs. NVIDIA and OpenRouter are handed abc's own bridge."""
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
        try:
            rows += _host_bridge_rows(host, roots, path_lookup, skills, own)
        except Exception as exc:  # noqa: BLE001 - doctor reports what it cannot check, and never raises
            rows.append(_could_not_run(f"{host.label}: bridge checks", exc))
    from agent_bridge.backends.keyed import PROVIDERS

    rows += [Check(f"{provider.label}: bridge", "ok", "abc hands its own bridge (the same code) to Codex")
             for provider in PROVIDERS.values()]
    return rows


def _host_bridge_rows(host: Any, roots: Any, path_lookup: Callable[[str], str | None], skills: Mapping[str, bytes],
                      own: str) -> list[Check]:
    """One agent's rows of `check_bridges`."""
    from agent_bridge import install_cmd

    rows: list[Check] = []
    # One registration for every row: the one the agent itself uses (`effective_registration`). The install
    # module's host check reads the user's file first, and a project's file in the current folder, so it is
    # handed the host with only that scope's file, and the folder whose file was found.
    try:
        found = effective_registration(host, roots)
    except ConfigUnreadable as exc:
        # The agent cannot use a file it cannot read: Codex refuses to start with it. No other row is read
        # from another file in its place.
        status = "fail" if host.name == "codex" else "warn"
        refuses = f"; {host.label} refuses to start with it" if host.name == "codex" else ""
        rows.append(Check(f"{host.label}: config", status, f"{exc.path} {exc.reason}{refuses}",
                          "fix the file, or move it away"))
        return rows
    scope, entry = (found.scope, found.entry) if found else ("user", None)
    seen_as = dataclasses.replace(host, **{"user_config" if scope == "project" else "project_config": None})
    seen_roots = dataclasses.replace(roots, project=found.folder) if found and found.folder else roots
    plain = f"agent-bridge install --host {host.name}"
    install = plain + (f" --scope project (in {seen_roots.project})" if scope == "project" else "")
    # Only a row read from the entry is fixed at the entry's scope: a setting kept in a user file (Claude Code's
    # timeout and approval in its settings.json) is written by the user-scope install alone.
    from_entry = [": command"]
    if not host.timeout.file:
        from_entry.append(": tool-call limit")
    if host.approval is not None and host.approval.kind == "entry":
        from_entry.append(": approval")
    # A registration that does not work breaks only sub-agent jobs through that agent, never abc's chat.
    try:
        host_rows = install_cmd.check_host(seen_as, seen_roots, path_lookup, skills)
    except OSError as exc:
        rows.append(Check(f"{host.label}: config", "warn", f"{exc.filename or 'a file'} {_unreadable(exc)}",
                          "fix the file, or move it away"))
        return rows
    for c in host_rows:
        fix, detail = c.fix, c.detail
        if c.name.endswith(tuple(from_entry)) and fix.startswith(plain):
            fix = install + fix[len(plain):]
        if found and found.note and c.name.endswith(": registered"):
            detail = f"{detail} ({found.note})"
        rows.append(Check(c.name, "warn" if c.status == "fail" else c.status, detail, fix))
    if entry is None:
        return rows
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
    return rows


def _could_not_run(name: str, exc: BaseException) -> Check:
    """The one row for a check that raised: its name, the file when the error names one, and the error."""
    where = getattr(exc, "filename", None)
    text = f"{type(exc).__name__}: {exc}"
    if where and str(where) not in text:
        text = f"{where}: {text}"
    return Check(name, "warn", f"the check could not run ({text[:300]})", "run `abc doctor` again; if it says the "
                 "same, report it with this line")


class ConfigUnreadable(Exception):
    """A config file the agent reads that cannot be read or parsed."""

    def __init__(self, path: Path, reason: str) -> None:
        super().__init__(f"{path} {reason}")
        self.path, self.reason = path, reason


def _unreadable(exc: OSError) -> str:
    return f"cannot be read ({type(exc).__name__}: {exc.strerror or exc})"


class Registration(NamedTuple):
    scope: str  # "user" or "project"
    path: Path  # the file that holds it (for Codex, the nearest of the layers that do)
    entry: Any  # the entry the agent uses (for Codex, the layers' entries merged)
    folder: Path | None  # the project folder whose file holds it; None at user scope
    note: str = ""  # what doctor reads otherwise than the agent does


def effective_registration(host: Any, roots: Any) -> Registration | None:
    """The bridge registration the agent itself uses, or None.

    Claude Code (and Antigravity, read the same way here) puts a project's file in the current folder over the
    user's. Codex is read as Codex loads its config (`_codex_registration`)."""
    from agent_bridge import install_cmd

    if host.name == "codex":
        return _codex_registration(host, roots)
    found: dict[str, Registration] = {}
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
            continue  # the host check's own row says the file does not read
        except OSError as exc:
            raise ConfigUnreadable(path, _unreadable(exc)) from None
        if entry is not None:
            found[scope] = Registration(scope, path, entry, Path(roots.project) if scope == "project" else None)
    return found.get("project") or found.get("user")


def _same_file(a: Path, b: Path) -> bool:
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def _codex_registration(host: Any, roots: Any) -> Registration | None:
    """As Codex 0.172.0 loads its config layers (codex-rs/config/src/loader/mod.rs): the user's config.toml, then
    each `.codex/config.toml` from the project root down to the current folder, nearer ones over farther ones, each
    only when Codex trusts its folder; Codex's own home is never a project layer. The project root is the nearest
    folder holding one of `project_root_markers` (default `.git`, a folder of that name counting only with a HEAD
    in it), else the current folder. A folder is trusted by the first of its own key, the project root's and the
    repository root's (for a linked worktree, its main checkout) that `[projects]` in the user's config.toml names
    with a trust level: never by any other folder above it. Keys are the path as given and resolved, compared
    without ASCII case on Windows. The entry is the layers' entries merged, tables into tables, as Codex merges
    them. Only the user's config.toml is read for markers and trust (not a system or managed config).

    Where Codex refuses to start, this raises ConfigUnreadable: the user's config.toml or any project's
    `.codex/config.toml` on the way that exists and cannot be read, or one that does not parse, a project's only
    when its folder is trusted (an untrusted one is left out, as Codex leaves it)."""
    from agent_bridge import install_cmd

    server = install_cmd.entry_path(host)
    user_path, why_not = install_cmd.config_path(host, roots, "user")
    user = _toml_at(user_path) if user_path is not None and why_not is None else None
    layers: list[tuple[str, Path, Path | None, dict[str, Any]]] = []
    if user is not None and isinstance(install_cmd.get_path(user, server), dict):
        layers.append(("user", user_path, None, install_cmd.get_path(user, server)))
    user = user or {}
    markers = user.get("project_root_markers")
    if not (isinstance(markers, list) and all(isinstance(m, str) for m in markers)):
        markers = [".git"]
    cwd = Path(os.path.abspath(roots.project))
    project_root = _marked_root(cwd, markers) or cwd
    repo_root = _repo_root_for_trust(cwd)
    projects = user.get("projects") if isinstance(user.get("projects"), dict) else {}
    trust = {key: value["trust_level"] for key, value in projects.items()
             if isinstance(value, dict) and value.get("trust_level") in ("trusted", "untrusted")}
    shared = [*_trust_keys(project_root), *(_trust_keys(repo_root) if repo_root is not None else [])]
    folders: list[Path] = []
    for folder in (cwd, *cwd.parents):
        folders.append(folder)
        if folder == project_root:
            break
    own_home = _canonical(Path(roots.codex_home))
    for folder in reversed(folders):
        dot = folder / ".codex"
        if not install_cmd._is_dir(dot) or _canonical(dot) == own_home:
            continue
        trusted = _trust_level(trust, [*_trust_keys(folder), *shared]) == "trusted"
        try:
            data = _toml_at(dot / "config.toml")
        except ConfigUnreadable as exc:
            if exc.reason.startswith("is not valid TOML") and not trusted:
                continue
            raise
        if not trusted:
            continue
        entry = install_cmd.get_path(data, server) if data is not None else None
        if isinstance(entry, dict):
            layers.append(("project", dot / "config.toml", folder, entry))
    if not layers:
        return None
    merged: dict[str, Any] = {}
    for *_, entry in layers:
        merged = _merged(merged, entry)
    scope, path, folder, top = layers[-1]
    note = ""
    if merged != top:
        others = ", ".join(str(layer[1]) for layer in layers[:-1])
        note = (f"Codex merges it with the entry in {others}; the command, tool-call limit and approval rows read "
                "this file alone")
    return Registration(scope, path, merged, folder, note)


def _toml_at(path: Path) -> dict[str, Any] | None:
    """The file's TOML, or None when there is no file. Raises ConfigUnreadable when it cannot be read or parsed."""
    import tomllib

    from agent_bridge import install_cmd

    try:
        raw = install_cmd._read_bytes(path)
    except OSError as exc:
        raise ConfigUnreadable(path, _unreadable(exc)) from None
    if raw is None:
        return None
    try:
        return tomllib.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise ConfigUnreadable(path, f"is not valid TOML ({exc})") from None


def _merged(base: dict[str, Any], over: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for key, value in over.items():
        out[key] = _merged(out[key], value) if isinstance(out.get(key), dict) and isinstance(value, dict) else value
    return out


def _canonical(path: Path) -> str:
    return os.path.normcase(os.path.realpath(path))


_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


def _trust_keys(path: Path) -> list[str]:
    """Codex's lookup keys for a folder: its resolved path, then the path as given; in ASCII lower case on Windows."""
    keys = [os.path.realpath(path), str(path)]
    if os.name == "nt":
        keys = [key.translate(_ASCII_LOWER) for key in keys]
    return list(dict.fromkeys(keys))


def _trust_level(trust: Mapping[str, str], keys: Sequence[str]) -> str | None:
    for key in keys:
        if key in trust:
            return trust[key]
        if os.name == "nt":
            same = sorted(name for name in trust if name.translate(_ASCII_LOWER) == key.translate(_ASCII_LOWER))
            if same:
                return trust[same[0]]
    return None


# Codex finds the project and repository roots by looking at what exists in each folder up to the filesystem's root,
# as these do: they only look (exists, is a folder), and read nothing, so they are not the install module's reads.

def _marked_root(cwd: Path, markers: Sequence[str]) -> Path | None:
    for folder in (cwd, *cwd.parents):
        for marker in markers:
            path = folder / marker
            if not path.exists():
                continue
            if marker == ".git" and path.is_dir() and not (path / "HEAD").exists():
                continue
            return folder
    return None


def _repo_root_for_trust(cwd: Path) -> Path | None:
    """The folder whose key trusts a repository (codex-rs/git-utils/src/trust.rs): the nearest checkout's own
    folder, or for a linked worktree (a `.git` file naming `<main>/.git/worktrees/<name>`) the main checkout's.
    Codex also checks that the worktree and the main checkout name each other; doctor does not."""
    from agent_bridge import install_cmd

    base = cwd
    while True:
        found = next((folder for folder in (base, *base.parents) if (folder / ".git").exists()), None)
        if found is None:
            return None
        dot = found / ".git"
        if not dot.is_dir() or (dot / "HEAD").exists():
            break
        if found.parent == found:
            return None
        base = found.parent
    if dot.is_dir():
        return found
    if not dot.is_file() or dot.is_symlink():
        return None
    try:
        raw = install_cmd._read_bytes(dot) or b""
    except OSError:
        return None  # Codex finds no repository root for trust either
    text = raw[:64 * 1024].decode("utf-8", "replace").strip()
    if not text.startswith("gitdir:"):
        return None
    git_dir = Path(text[len("gitdir:"):].strip())
    git_dir = git_dir if git_dir.is_absolute() else found / git_dir
    if not git_dir.is_dir() or Path(os.path.realpath(git_dir)).parent.name != "worktrees":
        return None
    return git_dir.parent.parent.parent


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


def check_settings(state_dir: Path, loaded: Any = None) -> Check:
    """abc's own settings file (`settings.py`), read as abc reads it at start and only read, or as `loaded` already
    holds it. A problem in it is a warning: abc starts with its own defaults for what it could not read."""
    from agent_bridge import install_cmd
    from agent_bridge.chat import settings

    path = state_dir.expanduser().resolve() / "chat" / settings.FILE_NAME
    if not install_cmd._exists(path):
        return Check("settings", "ok", f"{path} (not there yet: /config in abc makes it)")
    loaded = settings.load_settings(path) if loaded is None else loaded
    if loaded.problem:
        return Check("settings", "warn", loaded.problem, "change the setting with /config in abc, or fix the file")
    return Check("settings", "ok", f"{path} reads")


MECHANISMS_HEAD = "abc's own additions, as a start with no launch flag has them (abc's settings file):"
SERVER_ON = "tool server abc-tools on (a trial: inspect and recall, approved in advance)"
SERVER_OFF = ("  abc's tool server (a trial): off on {routes}; to turn it on, set {keys} to \"on\" in abc's settings "
              "file, or start with {flags}.")


def mechanism_lines(state_dir: Path, saved: Any = None) -> list[str]:
    """What abc's settings turn on for each route: the tool server, the big-results hook and, on Claude Code, the
    sub-agent hook and the small start. Read as abc reads its settings at start, or as `saved` already holds them;
    nothing is written or started."""
    import argparse as _argparse

    from agent_bridge.chat import cli, settings

    if saved is None:
        saved = settings.load_settings(state_dir.expanduser().resolve() / "chat" / settings.FILE_NAME)
    none = _argparse.Namespace()
    routes = cli.tools_routes(none, saved)
    left_out = cli.claude_left_out(none, saved)
    parts = [part for part in settings.CLAUDE_PARTS if part in left_out]
    claude = [SERVER_ON] if "claude" in routes else []
    claude += [f"big shell results hook {'on' if cli.claude_short_results(none, saved) else 'off'}",
               f"sub-agent adviser hook {'on' if settings.CLAUDE_SUBAGENT_ADVISER in left_out else 'off'}",
               f"small start: {', '.join(parts) + ' left out' if parts else 'off'}"]
    codex = [SERVER_ON] if "codex" in routes else []
    codex += ["big command results hook " + ("on (it runs once trusted in Codex's /hooks)"
                                             if cli.short_results(none, saved) else "off")]
    lines = [MECHANISMS_HEAD, "  Claude Code: " + "; ".join(claude) + ".", "  Codex: " + "; ".join(codex) + "."]
    off = [(name, route) for route, name in (("claude", "Claude Code"), ("codex", "Codex")) if route not in routes]
    if off:  # the one line about the server when it is off: that it is, and how to turn it on
        lines.append(SERVER_OFF.format(
            routes=" and ".join(name for name, _ in off),
            keys=" or ".join(f"`{settings.TOOLS_KEYS[route]}`" for _, route in off),
            flags=" or ".join(f"`--{route}-tools on`" for _, route in off)))
    # What this folder's settings change, as a session started here would find them (read only).
    from agent_bridge.chat import tools_policy

    here = os.getcwd()
    if "claude" in routes:
        lines += [f"  Claude Code, in this folder: {line}" for line in
                  tools_policy.claude_policy(here, os.environ, ()).lines()]
    if "codex" in routes:
        conflict = tools_policy.codex_conflict(here, os.environ, ())
        if conflict:
            lines.append("  Codex, in this folder: " + tools_policy.NO_SERVER.format(why=conflict))
    return lines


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
    settings_from_env: Callable[[], Any] | None = None,
    terminal: tuple[bool, os.terminal_size | None, str] | None = None,
    out: Callable[[str], None] = _print,
) -> int:
    """`abc doctor`: read-only checks, one row each. Exit 1 if any fails.

    Everything before the output runs as one step after another under `step`: the setup (the environment, the
    agents' lookups, the folders, the terminal), each check, and what goes between them. A step that raises is one
    warning row naming it and the error, and the next step runs, so doctor itself never raises."""
    parser = argparse.ArgumentParser(prog="abc doctor", description="Check what abc needs. Changes nothing.")
    parser.add_argument("--json", action="store_true", help="print the checks as JSON")
    args = parser.parse_args(list(argv))

    checks: list[Check] = []

    def step(name: str, action: Callable[[], Any]) -> None:
        try:
            action()
        except Exception as exc:  # noqa: BLE001 - doctor reports what it cannot check, and never raises
            checks.append(_could_not_run(name, exc))

    ctx: dict[str, Any] = {"env": {}, "resolvers": {}, "roots": None, "terminal": (False, None, "")}
    found = dict.fromkeys(("claude", "codex", "agy"), False)
    route_rows: dict[str, list[Check]] = {}

    def set_env() -> None:
        ctx["env"] = dict(os.environ) if env is None else dict(env)

    def set_resolvers() -> None:
        ctx["resolvers"] = dict(resolvers or _default_resolvers())

    def set_roots() -> None:
        from agent_bridge.hosts import Roots

        ctx["roots"] = Roots.for_home(home) if home is not None else Roots.from_env(ctx["env"])

    def set_terminal() -> None:
        if terminal is not None:
            ctx["terminal"] = terminal
            return
        is_tty = sys.stdout.isatty()
        try:
            size: os.terminal_size | None = os.get_terminal_size() if is_tty else None
        except OSError:
            size = None
        ctx["terminal"] = (is_tty, size, getattr(sys.stdout, "encoding", None) or "")

    def roots() -> Any:
        if ctx["roots"] is None:
            raise RuntimeError("the folders it reads could not be worked out (see the folders row)")
        return ctx["roots"]

    def route(name: str, check: Callable[..., tuple[list[Check], bool]]) -> Callable[[], None]:
        def action() -> None:
            route_rows[name], found[name] = check(ctx["env"], runner or _default_runner, ctx["resolvers"][name])
        return action

    def routes() -> None:
        works = {name: found[name] and not any(c.status == "fail" for c in route_rows.get(name, []))
                 for name in ("codex", "agy")}
        claude = _default_route_missing(route_rows.get("claude", []), {"claude": found["claude"]}, works)
        checks.extend(claude + route_rows.get("codex", []) + route_rows.get("agy", []))
        if not any(found.values()):
            checks.append(Check("agents", "fail", "none of claude, codex, agy was found: abc has no agent to talk to",
                                "install at least one of them"))

    def nvidia() -> None:
        from agent_bridge.config import Settings

        checks.extend(check_nvidia(ctx["env"], settings_from_env or Settings.from_env, found["codex"]))

    def openrouter() -> None:
        from agent_bridge.backends.keyed import OPENROUTER
        from agent_bridge.config import Settings

        checks.extend(check_nvidia(ctx["env"], settings_from_env or Settings.from_env, found["codex"],
                                   provider=OPENROUTER))

    def state_dir() -> Path:  # worked out once, as abc works it out, for every row that reads the state folder
        if "state_dir" not in ctx:
            raw_state = (ctx["env"].get("AGENT_BRIDGE_STATE_DIR") or "").strip()
            ctx["state_dir"] = Path(raw_state).expanduser() if raw_state else roots().home / ".agent-bridge"
        return ctx["state_dir"]

    def saved() -> Any:  # abc's settings file, read once for every row that needs it
        if "saved" not in ctx:
            from agent_bridge.chat import settings

            ctx["saved"] = settings.load_settings(state_dir().expanduser().resolve() / "chat" / settings.FILE_NAME)
        return ctx["saved"]

    def state() -> None:
        checks.extend(check_state(state_dir()))

    def settings_file() -> None:
        checks.append(check_settings(state_dir(), saved()))

    def nesting() -> None:
        from agent_bridge import install_cmd

        if (ctx["env"].get(install_cmd.ENV_PARENT_JOB) or "").strip():
            checks.append(Check("nesting", "warn", f"{install_cmd.ENV_PARENT_JOB} is set: abc runs inside a bridge "
                                                   "job, and its own bridge refuses to start jobs",
                                "run abc from a terminal of your own"))
        else:
            checks.append(Check("nesting", "ok", f"{install_cmd.ENV_PARENT_JOB} not set"))

    step("environment", set_env)
    step("agent lookups", set_resolvers)
    step("folders", set_roots)
    step("terminal size", set_terminal)
    step("abc check", lambda: checks.extend(check_abc(
        ctx["env"], lookup_all or (lambda name: path_lookup_all(name, ctx["env"])))))
    step("terminal check", lambda: checks.extend(check_terminal(ctx["env"], *ctx["terminal"])))
    step("Claude Code check", route("claude", check_claude))
    step("Codex check", route("codex", check_codex))
    step("agy check", route("agy", check_agy))
    step("agents check", routes)
    step("NVIDIA check", nvidia)
    step("OpenRouter check", openrouter)
    step("bridges check", lambda: checks.extend(check_bridges(ctx["env"], roots(), path_lookup, found)))
    step("state folder check", state)
    step("settings check", settings_file)
    step("nesting check", nesting)

    def tracing() -> None:  # abc's own record (`trace.py`): read only, never folded or written here
        from agent_bridge.chat import trace

        import argparse as _argparse

        from agent_bridge.chat import cli

        ctx["tracing"] = trace.doctor_lines(state_dir(), off=not cli.tracing_on(_argparse.Namespace(), saved()))

    try:
        tracing()
    except Exception as exc:  # noqa: BLE001 - doctor never raises
        ctx["tracing"] = [f"Tracing: could not be read: {type(exc).__name__}"]

    def work_record() -> None:  # abc's work record (`record.py`): one line, read only
        import argparse as _argparse

        from agent_bridge.chat import cli, record

        record_on = cli.record_on(_argparse.Namespace(), saved())
        ctx["record"] = [record.doctor_line(state_dir(), off=not record_on)]
        from agent_bridge.chat import handover, trace

        ctx["record"].append(handover.doctor_line(  # the fresh start on Claude Code, which needs both records
            setting=cli.fresh_start_on(_argparse.Namespace(), saved()),
            record_on=record_on and record.recording(state_dir()),
            tracing_on=cli.tracing_on(_argparse.Namespace(), saved()) and trace.recording(state_dir())))

    try:
        work_record()
    except Exception as exc:  # noqa: BLE001 - doctor never raises
        ctx["record"] = [f"Work record: could not be read: {type(exc).__name__}"]
    try:
        ctx["mechanisms"] = mechanism_lines(state_dir(), saved())
    except Exception as exc:  # noqa: BLE001 - doctor never raises
        ctx["mechanisms"] = [f"abc's own additions: could not be read: {type(exc).__name__}"]

    try:
        from agent_bridge.chat.skill_links import doctor_line

        ctx["skills"] = [line] if (line := doctor_line(ctx["env"], home)) else []
    except Exception as exc:  # noqa: BLE001 - doctor never raises
        ctx["skills"] = [f"Skills: could not be read: {type(exc).__name__}"]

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
    for key in ("skills", "mechanisms", "record", "tracing"):  # tracing last
        if ctx.get(key):
            out("")
            for line in ctx[key]:
                out(line)
    return 1 if failed else 0

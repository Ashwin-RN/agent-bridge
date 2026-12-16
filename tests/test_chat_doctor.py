"""`abc doctor`: one row per check, read only, no quota, nothing of a command's output shown.

Every test hands doctor its own environment, home folder, command runner and CLI lookups, so none reads the real
home or starts a real CLI: the runner fails the test on a command it was not told about, and the install module's
audit hook fails it on any file under the real home.
"""

from __future__ import annotations

import dataclasses
import json
import os
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from agent_bridge import install_cmd
from agent_bridge.chat import cli, doctor, window
from agent_bridge.config import Settings

REAL_HOME = Path(os.path.expanduser("~")).resolve()
CLAUDE, CODEX, AGY = "C:/b/claude.exe", "C:/b/codex.exe", "C:/b/agy.exe"
EMAIL, ORG, KEY, SECRET = "marker.person@example.com", "Marker Org Ltd", "nvapi-KEYMARKER-123", "QUERYMARKER"
SIGNED_IN = json.dumps({"loggedIn": True, "email": EMAIL, "orgName": ORG, "authMethod": "claude.ai"})


@pytest.fixture(autouse=True)
def _never_the_real_home(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> None:
    base = tmp_path_factory.getbasetemp().resolve()

    def guard(path: Path) -> None:
        resolved = Path(os.path.abspath(path))
        if resolved.is_relative_to(REAL_HOME) and not resolved.is_relative_to(base):
            raise AssertionError(f"doctor touched a path under the real home: {path}")

    monkeypatch.setattr(install_cmd, "AUDIT", [guard])


@pytest.fixture(autouse=True)
def _a_window(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    program = tmp_path / "abc-window.exe"
    program.write_bytes(b"")
    monkeypatch.setattr(window, "program", lambda: [str(program)])


class Runner:
    """Answers the commands doctor may run; any other command fails the test."""

    def __init__(self, answers: dict[tuple[str, ...], Any] | None = None) -> None:
        self.answers = {
            (CLAUDE, "--version"): "2.1.341 (Claude Code)",
            (CLAUDE, "auth", "status", "--json"): SIGNED_IN,
            (CODEX, "--version"): "codex-cli 0.172.0",
            (CODEX, "login", "status"): (0, f"Logged in using ChatGPT as {EMAIL}"),
            (AGY, "--version"): "1.5.27",
            **(answers or {}),
        }
        self.ran: list[tuple[str, ...]] = []

    def __call__(self, argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
        key = tuple(argv)
        self.ran.append(key)
        if key not in self.answers:
            raise AssertionError(f"doctor ran a command it was not expected to: {key}")
        answer = self.answers[key]
        if isinstance(answer, BaseException):
            raise answer
        code, text = answer if isinstance(answer, tuple) else (0, answer)
        return subprocess.CompletedProcess(list(argv), code, text, f"stderr of {EMAIL}")


def _resolvers(missing: Sequence[str] = ()) -> dict[str, Any]:
    def make(route: str, path: str) -> Any:
        def resolve(configured: str | None = None) -> list[str]:
            if route in missing:
                raise FileNotFoundError(f"Could not find `{route}` CLI in PATH.")
            return [configured or path]
        return resolve
    return {"claude": make("claude", CLAUDE), "codex": make("codex", CODEX), "agy": make("agy", AGY)}


def _settings(home: Path, **fields: Any) -> Settings:
    base = dataclasses.replace(Settings.from_env(), nvidia_key_env="NVIDIA_API_KEY",
                               nvidia_base_url="https://integrate.api.nvidia.com/v1",
                               nvidia_codex_home=str(home / ".codex-nvidia"))
    return dataclasses.replace(base, **fields)


def _doctor(home: Path, *, env: dict[str, str] | None = None, runner: Runner | None = None,
            missing: Sequence[str] = (), json_out: bool = True, settings: Settings | None = None,
            on_path: Sequence[str] = ("C:/tools/abc.exe",),
            terminal: tuple[bool, os.terminal_size | None, str] = (True, os.terminal_size((120, 40)), "utf-8"),
            ) -> tuple[int, list[str]]:
    lines: list[str] = []
    env = {"AGENT_BRIDGE_STATE_DIR": str(home / "state"), "NVIDIA_API_KEY": KEY, **(env or {})}
    code = doctor.run(
        ["--json"] if json_out else [], env=env, home=home, runner=runner or Runner(), resolvers=_resolvers(missing),
        path_lookup=lambda name: None, lookup_all=lambda name: list(on_path),
        settings_from_env=lambda: settings or _settings(home), terminal=terminal, out=lines.append,
    )
    return code, lines


def _rows(lines: list[str]) -> dict[str, dict[str, str]]:
    return {c["name"]: c for c in json.loads("\n".join(lines))["checks"]}


@pytest.fixture
def home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    return home


# --- the rows -----------------------------------------------------------------------------------------------------


def test_a_good_setup_passes_with_a_row_for_each_part(home: Path) -> None:
    code, lines = _doctor(home)
    rows = _rows(lines)
    assert code == 0 and json.loads("\n".join(lines))["ok"] is True
    for name in ("abc", "installed from", "python", "window", "abc on PATH", "terminal", "Claude Code",
                 "Claude Code: signed in", "Codex", "Codex: signed in", "agy", "NVIDIA: key", "NVIDIA: endpoint",
                 "NVIDIA: Codex home", "NVIDIA: bridge", "state folder", "nesting"):
        assert name in rows, name
    for name in ("Claude Code", "Claude Code: signed in", "Codex", "Codex: signed in", "agy", "NVIDIA: key"):
        assert rows[name]["status"] == "ok", rows[name]
    assert rows["Claude Code"]["detail"].startswith("2.1.341 (C:/b/claude.exe)")


def test_nothing_a_command_prints_and_no_secret_is_shown(home: Path) -> None:
    settings = _settings(home, nvidia_base_url=f"https://user:pass@nim.example.com/v1?token={SECRET}#frag")
    for json_out in (True, False):
        _code, lines = _doctor(home, json_out=json_out, settings=settings)
        text = "\n".join(lines)
        for marker in (EMAIL, ORG, KEY, SECRET, "pass@", "user:"):
            assert marker not in text, (marker, json_out)
        assert "NVIDIA_API_KEY is set" in text and "https://nim.example.com, model" in text


@pytest.mark.parametrize(("answer", "detail"), [
    (json.dumps({"loggedIn": False, "email": EMAIL}), "no"),
    ("not json " + EMAIL, "could not tell"),
    (subprocess.TimeoutExpired(["claude"], 20), "could not tell"),
])
def test_claude_code_signed_out_or_not_readable_is_a_warning(home: Path, answer: Any, detail: str) -> None:
    code, lines = _doctor(home, runner=Runner({(CLAUDE, "auth", "status", "--json"): answer}))
    row = _rows(lines)["Claude Code: signed in"]
    assert code == 0 and row["status"] == "warn" and row["detail"] == detail
    assert EMAIL not in "\n".join(lines)


def test_codex_signed_out_is_a_warning(home: Path) -> None:
    code, lines = _doctor(home, runner=Runner({(CODEX, "login", "status"): (1, f"Not logged in {EMAIL}")}))
    row = _rows(lines)["Codex: signed in"]
    assert code == 0 and (row["status"], row["detail"]) == ("warn", "no")


def test_a_missing_cli_is_a_warning_and_its_sign_in_is_not_asked(home: Path) -> None:
    runner = Runner()
    code, lines = _doctor(home, runner=runner, missing=("claude",))
    rows = _rows(lines)
    assert code == 0 and rows["Claude Code"]["status"] == "warn" and "not found" in rows["Claude Code"]["detail"]
    assert "Claude Code: signed in" not in rows and not any(argv[0] == CLAUDE for argv in runner.ran)


def test_no_agent_cli_at_all_fails(home: Path) -> None:
    code, lines = _doctor(home, missing=("claude", "codex", "agy"))
    rows = _rows(lines)
    assert code == 1 and rows["agents"]["status"] == "fail"
    assert rows["NVIDIA: Codex"]["status"] == "warn"


def test_a_cli_older_than_its_floor_fails_and_a_newer_one_than_checked_is_noted(home: Path) -> None:
    code, lines = _doctor(home, runner=Runner({(AGY, "--version"): "1.5.6", (CODEX, "--version"): "codex-cli 0.180.1"}))
    rows = _rows(lines)
    assert code == 1 and rows["agy"]["status"] == "fail" and "older than 1.5.7" in rows["agy"]["detail"]
    assert rows["Codex"]["status"] == "ok" and "newer than 0.172.0" in rows["Codex"]["detail"]


def test_the_route_is_asked_for_the_cli_its_setting_names(home: Path) -> None:
    runner = Runner({("C:/pinned/claude.exe", "--version"): "2.1.341", ("C:/pinned/claude.exe", "auth", "status",
                                                                         "--json"): SIGNED_IN})
    _code, lines = _doctor(home, runner=runner, env={"AGENT_BRIDGE_CLAUDE_BIN": "C:/pinned/claude.exe"})
    assert "C:/pinned/claude.exe" in _rows(lines)["Claude Code"]["detail"]


def test_an_install_without_the_windows_program_fails(home: Path, tmp_path: Path,
                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(window, "program", lambda: [str(tmp_path / "no-window.exe")])
    code, lines = _doctor(home)
    assert code == 1 and _rows(lines)["window"]["status"] == "fail"


def test_abc_on_path_none_or_several_is_a_warning(home: Path) -> None:
    rows = _rows(_doctor(home, on_path=())[1])
    assert rows["abc on PATH"]["status"] == "warn"
    rows = _rows(_doctor(home, on_path=("C:/a/abc.exe", "C:/b/abc.exe"))[1])
    assert rows["abc on PATH"]["status"] == "warn" and "C:/a/abc.exe; C:/b/abc.exe" in rows["abc on PATH"]["detail"]


def test_every_abc_on_path_is_found_in_order(tmp_path: Path) -> None:
    first, second = tmp_path / "one", tmp_path / "two"
    for folder in (first, second):
        folder.mkdir()
        (folder / ("abc.exe" if os.name == "nt" else "abc")).write_bytes(b"")
    found = doctor.path_lookup_all("abc", {"PATH": os.pathsep.join([str(first), str(second), str(first)]),
                                           "PATHEXT": ".EXE"})
    assert [Path(p).parent for p in found] == [first, second]


def test_the_terminal_rows(home: Path) -> None:
    rows = _rows(_doctor(home, terminal=(False, None, "utf-8"))[1])
    assert rows["terminal"]["status"] == "warn" and "piped" in rows["terminal"]["detail"]
    rows = _rows(_doctor(home, terminal=(True, os.terminal_size((60, 15)), "utf-8"))[1])
    assert rows["terminal"]["status"] == "warn" and "60x15" in rows["terminal"]["detail"]
    rows = _rows(_doctor(home, terminal=(True, os.terminal_size((120, 40)), "cp1252"))[1])
    assert rows["terminal text"]["status"] == "warn"


def test_the_nvidia_key_not_set_is_a_warning(home: Path) -> None:
    code, lines = _doctor(home, env={"NVIDIA_API_KEY": ""})
    row = _rows(lines)["NVIDIA: key"]
    assert code == 0 and (row["status"], row["detail"]) == ("warn", "NVIDIA_API_KEY is not set")


# --- the bridge each agent starts -------------------------------------------------------------------------------


def _claude_json(home: Path, command: str) -> None:
    (home / ".claude.json").write_text(json.dumps({"mcpServers": {"agent-bridge": {
        "type": "stdio", "command": command, "args": ["-m", "agent_bridge"]}}}), encoding="utf-8")


def _own_python(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> str:
    """abc's interpreter, as a file under the temp folder (the real one is under the real home)."""
    own = tmp_path / "abc-venv" / "python.exe"
    own.parent.mkdir()
    own.write_bytes(b"")
    monkeypatch.setattr(sys, "executable", str(own))
    return str(own)


def test_a_registration_running_abcs_code_is_ok(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _claude_json(home, _own_python(monkeypatch, tmp_path))
    rows = _rows(_doctor(home)[1])
    assert rows["Claude Code: registered"]["status"] == "ok"
    assert (rows["Claude Code: bridge code"]["status"], rows["Claude Code: bridge code"]["detail"]) == \
        ("ok", "the same as abc's")


def test_a_registration_running_other_code_is_a_warning(home: Path, tmp_path: Path) -> None:
    other = tmp_path / "other" / "python.exe"
    other.parent.mkdir()
    other.write_bytes(b"")
    _claude_json(home, str(other))
    row = _rows(_doctor(home)[1])["Claude Code: bridge code"]
    assert row["status"] == "warn" and str(other) in row["detail"]


def test_a_registration_by_a_bare_command_cannot_be_told(home: Path) -> None:
    _claude_json(home, "agent-bridge")
    row = _rows(_doctor(home)[1])["Claude Code: bridge code"]
    assert row["status"] == "warn" and "cannot tell" in row["detail"]


def test_a_route_whose_cli_is_missing_has_no_bridge_rows(home: Path) -> None:
    rows = _rows(_doctor(home, missing=("agy",))[1])
    assert not any(name.startswith("Antigravity:") for name in rows)


# --- read only, the command, the output ---------------------------------------------------------------------------


def _tree(root: Path) -> dict[str, tuple[int, int]]:
    return {str(p.relative_to(root)): (p.stat().st_size, p.stat().st_mtime_ns) for p in sorted(root.rglob("*"))}


def test_doctor_changes_nothing(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import sqlite3

    _claude_json(home, _own_python(monkeypatch, tmp_path))
    (home / "state").mkdir()
    conn = sqlite3.connect(home / "state" / "bridge.db")
    conn.execute("CREATE TABLE jobs (id TEXT)")
    conn.commit()
    conn.close()
    before = _tree(home)
    _doctor(home)
    _doctor(home, json_out=False)
    assert _tree(home) == before
    assert not (home / ".codex-nvidia").exists()


def test_abc_doctor_runs_where_abc_has_no_window_and_a_message_doctor_goes_after_two_dashes(
        monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[list[str]] = []
    monkeypatch.setattr(doctor, "run", lambda argv: asked.append(list(argv)) or 0)
    assert cli.main(["doctor", "--json"]) == 0 and asked == [["--json"]]
    assert cli.build_parser().parse_args(["--", "doctor"]).message == "doctor"


def test_the_text_output_lists_fixes_and_the_json_is_ascii(home: Path) -> None:
    code, lines = _doctor(home, json_out=False, env={"NVIDIA_API_KEY": ""})
    assert code == 0 and "\nTo fix:" in lines and any(line.startswith("  NVIDIA: key: set NVIDIA_API_KEY") for line in lines)
    _code, lines = _doctor(home, settings=_settings(home, nvidia_codex_home=str(home / "caf\u00e9")))
    assert all(line.isascii() for line in lines)


def test_safe_url_keeps_only_what_is_safe_to_show() -> None:
    assert doctor.safe_url("https://u:p@host.example:8443/v1/x?key=1#f") == "https://host.example:8443/v1/x"
    assert doctor.safe_url("git+https://tok@github.com/o/r.git") == "git+https://github.com/o/r.git"


# --- review fixes -------------------------------------------------------------------------------------------------


def test_a_setting_that_does_not_load_shows_no_value_and_only_warns(home: Path) -> None:
    def broken() -> Settings:
        raise ValueError(f"Invalid AGENT_BRIDGE_NVIDIA_EFFORT: {KEY!r}")

    lines: list[str] = []
    code = doctor.run(["--json"], env={"AGENT_BRIDGE_STATE_DIR": str(home / "state")}, home=home, runner=Runner(),
                      resolvers=_resolvers(), path_lookup=lambda name: None, lookup_all=lambda name: ["C:/a/abc.exe"],
                      settings_from_env=broken,
                      terminal=(True, os.terminal_size((120, 40)), "utf-8"), out=lines.append)
    assert code == 0 and KEY not in "\n".join(lines) and _rows(lines)["bridge settings"]["status"] == "warn"


def test_the_endpoint_shows_no_path_and_a_bad_port_is_no_crash(home: Path) -> None:
    _code, lines = _doctor(home, settings=_settings(home, nvidia_base_url="https://gw.example/PATHMARKER/v1"))
    assert "PATHMARKER" not in "\n".join(lines) and "https://gw.example, model" in "\n".join(lines)
    code, lines = _doctor(home, settings=_settings(home, nvidia_base_url="https://gw.example:bad/v1"))
    assert code == 0 and _rows(lines)["NVIDIA: endpoint"]["detail"].startswith("(not a URL)")


def test_a_cli_that_is_found_but_cannot_run_counts_as_not_found(home: Path) -> None:
    runner = Runner({(CODEX, "--version"): OSError("is a directory")})
    code, lines = _doctor(home, runner=runner, missing=("claude", "agy"))
    rows = _rows(lines)
    assert rows["Codex"]["status"] == "warn" and "could not be run" in rows["Codex"]["detail"]
    assert code == 1 and rows["agents"]["status"] == "fail" and "Codex: signed in" not in rows


def test_a_registration_that_does_not_work_only_warns(home: Path) -> None:
    _claude_json(home, str(home / "gone" / "python.exe"))
    code, lines = _doctor(home)
    assert code == 0 and _rows(lines)["Claude Code: command"]["status"] == "warn"


def test_the_projects_registration_is_the_one_checked_for_its_code(home: Path, tmp_path: Path,
                                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    _claude_json(home, _own_python(monkeypatch, tmp_path))
    other = tmp_path / "other" / "python.exe"
    other.parent.mkdir()
    other.write_bytes(b"")
    project = home / "project"
    project.mkdir()
    (project / ".mcp.json").write_text(json.dumps({"mcpServers": {"agent-bridge": {
        "type": "stdio", "command": str(other), "args": ["-m", "agent_bridge"]}}}), encoding="utf-8")
    row = _rows(_doctor(home)[1])["Claude Code: bridge code"]
    assert row["status"] == "warn" and str(other) in row["detail"]


def test_a_database_left_in_wal_mode_gets_no_side_files(home: Path) -> None:
    import sqlite3

    state = home / "state"
    state.mkdir()
    conn = sqlite3.connect(state / "bridge.db")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE jobs (id TEXT)")
    conn.commit()
    conn.close()
    assert sorted(p.name for p in state.iterdir()) == ["bridge.db"]
    rows = _rows(_doctor(home)[1])
    assert rows["database"]["status"] == "ok" and "1 tables" in rows["database"]["detail"]
    assert sorted(p.name for p in state.iterdir()) == ["bridge.db"]


def test_abc_doctor_with_a_chat_option_is_a_message(monkeypatch: pytest.MonkeyPatch,
                                                    capsys: pytest.CaptureFixture[str]) -> None:
    asked: list[list[str]] = []
    monkeypatch.setattr(doctor, "run", lambda argv: asked.append(list(argv)) or 0)
    monkeypatch.setattr(window, "program", lambda: ["no-window"])
    assert cli.main(["doctor", "-c"]) == 1 and asked == []  # on to the chat, which has no window here
    assert cli.NO_WINDOW in capsys.readouterr().err
    args = cli.build_parser().parse_args(["doctor", "-c"])
    assert args.continue_last and args.message == "doctor"


def test_each_cli_is_asked_in_the_environment_the_routes_give_their_child(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[dict[str, str]] = []
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv("AGENT_BRIDGE_PARENT_JOB", "job-1")
    monkeypatch.setattr(subprocess, "run", lambda argv, **kw: seen.append(kw["env"]) or
                        subprocess.CompletedProcess(argv, 0, "", ""))
    doctor._default_runner(["C:/b/claude.exe", "--version"])
    assert "CLAUDECODE" not in seen[0] and "AGENT_BRIDGE_PARENT_JOB" not in seen[0]


# --- third review -------------------------------------------------------------------------------------------------


def _python_at(tmp_path: Path, name: str) -> str:
    path = tmp_path / name / "python.exe"
    path.parent.mkdir()
    path.write_bytes(b"")
    return str(path)


def _codex_entry(command: str) -> str:
    return ("[mcp_servers.agent-bridge]\ncommand = '" + command + "'\nargs = ['-m', 'agent_bridge']\n"
            "tool_timeout_sec = 600\ndefault_tools_approval_mode = 'approve'\n")


def _codex_user_and_project(home: Path, user_command: str, project_command: str, trust: str | None) -> Path:
    (home / ".codex").mkdir()
    user = _codex_entry(user_command)
    if trust is not None:
        user += f"\n[projects.'{os.path.normcase(str(home / 'project'))}']\ntrust_level = '{trust}'\n"
    (home / ".codex" / "config.toml").write_text(user, encoding="utf-8")
    project = home / "project" / ".codex" / "config.toml"
    project.parent.mkdir(parents=True)
    project.write_text(_codex_entry(project_command), encoding="utf-8")
    return project


def test_codex_a_trusted_projects_registration_is_the_one_every_row_checks(home: Path, tmp_path: Path,
                                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    own = _own_python(monkeypatch, tmp_path)
    gone = str(tmp_path / "gone" / "python.exe")
    project = _codex_user_and_project(home, own, gone, "trusted")
    rows = _rows(_doctor(home)[1])
    assert rows["Codex: registered"]["detail"] == str(project)
    assert (rows["Codex: command"]["status"], rows["Codex: command"]["detail"]) == ("warn", f"{gone} does not exist")
    scope_fix = f"agent-bridge install --host codex --scope project (in {home / 'project'})"
    assert rows["Codex: command"]["fix"] == scope_fix
    code = rows["Codex: bridge code"]
    assert code["status"] == "warn" and gone in code["detail"] and scope_fix in code["fix"]


@pytest.mark.parametrize("trust", [None, "untrusted"])
def test_codex_an_untrusted_projects_registration_is_not_the_one_checked(home: Path, tmp_path: Path,
                                                                        monkeypatch: pytest.MonkeyPatch,
                                                                        trust: str | None) -> None:
    own = _own_python(monkeypatch, tmp_path)
    _codex_user_and_project(home, own, _python_at(tmp_path, "other"), trust)
    rows = _rows(_doctor(home)[1])
    assert rows["Codex: registered"]["detail"] == str(home / ".codex" / "config.toml")
    assert rows["Codex: command"] == {"name": "Codex: command", "status": "ok", "detail": own, "fix": ""}
    assert rows["Codex: bridge code"]["detail"] == "the same as abc's"


def test_claude_code_a_projects_registration_is_the_one_every_row_checks(home: Path, tmp_path: Path,
                                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    _claude_json(home, _own_python(monkeypatch, tmp_path))
    gone = str(tmp_path / "gone" / "python.exe")
    project = home / "project"
    project.mkdir()
    (project / ".mcp.json").write_text(json.dumps({"mcpServers": {"agent-bridge": {
        "type": "stdio", "command": gone, "args": ["-m", "agent_bridge"]}}}), encoding="utf-8")
    rows = _rows(_doctor(home)[1])
    assert rows["Claude Code: registered"]["detail"] == str(project / ".mcp.json")
    assert rows["Claude Code: command"]["detail"] == f"{gone} does not exist"
    assert "--scope project" in rows["Claude Code: command"]["fix"]


@pytest.mark.parametrize(("missing", "route"), [(("claude",), "codex"), (("claude", "codex"), "agy")])
def test_claude_code_missing_with_another_route_says_plain_abc_will_not_start_and_names_the_route(
        home: Path, missing: Sequence[str], route: str) -> None:
    code, lines = _doctor(home, missing=missing)
    row = _rows(lines)["Claude Code"]
    assert code == 0 and row["status"] == "warn" and "not found" in row["detail"]
    assert row["fix"] == ("plain `abc` starts Claude Code, so it will not start: install claude, or start abc with "
                          f"`abc --orchestrator {route}`")


def test_a_missing_claude_code_with_no_other_route_keeps_its_plain_fix(home: Path) -> None:
    rows = _rows(_doctor(home, missing=("claude", "codex", "agy"))[1])
    assert rows["Claude Code"]["fix"] == "install claude, if you use this route"


@pytest.mark.skipif(sys.platform != "win32", reason="the shell shim is refused on Windows only")
def test_a_shell_shim_rows_fix_is_its_own_detail_s_action(home: Path, tmp_path: Path) -> None:
    from agent_bridge.backends.claude import resolve_claude_command

    shim = tmp_path / "npm" / "claude.cmd"
    shim.parent.mkdir()
    shim.write_text("@echo off\n", encoding="ascii")
    resolvers = {**_resolvers(), "claude": resolve_claude_command}
    lines: list[str] = []
    doctor.run(["--json"], env={"AGENT_BRIDGE_STATE_DIR": str(home / "state"), "NVIDIA_API_KEY": KEY,
                                "AGENT_BRIDGE_CLAUDE_BIN": str(shim)},
               home=home, runner=Runner(), resolvers=resolvers, path_lookup=lambda name: None,
               lookup_all=lambda name: ["C:/tools/abc.exe"],
               settings_from_env=lambda: _settings(home), terminal=(True, os.terminal_size((120, 40)), "utf-8"),
               out=lines.append)
    row = _rows(lines)["Claude Code"]
    assert "shell shim" in row["detail"] and "AGENT_BRIDGE_CLAUDE_BIN" in row["detail"]
    assert row["fix"].startswith("plain `abc` starts Claude Code, so it will not start: set AGENT_BRIDGE_CLAUDE_BIN "
                                 "to claude.exe (the native install puts it in ~/.local/bin), or start abc with")
    assert "install claude" not in row["fix"]


def test_claude_codes_own_not_found_message_gets_the_install_fix(home: Path, tmp_path: Path,
                                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_bridge.backends import claude as claude_backend

    monkeypatch.setattr(claude_backend.shutil, "which", lambda name: None)
    monkeypatch.setattr(claude_backend.Path, "home", lambda: tmp_path / "nobody")
    with pytest.raises(FileNotFoundError) as caught:
        claude_backend.resolve_claude_command()
    assert doctor._not_found_fix("claude", str(caught.value)) == "install claude, if you use this route"
    assert doctor._not_found_fix("claude", "Configured AGENT_BRIDGE_CLAUDE_BIN does not exist: 'x'") == \
        "set AGENT_BRIDGE_CLAUDE_BIN to the claude program, or unset it"


def test_the_install_fix_gives_the_one_line_install_and_no_file_the_install_does_not_have(
        home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(window, "program", lambda: [str(tmp_path / "no-window.exe")])
    row = _rows(_doctor(home)[1])["window"]
    assert "docs/install.md says" not in row["fix"]
    assert row["fix"] == ("run abc's one-line install again "
                          "(https://github.com/Ashwin-RN/agent-bridge/blob/main/docs/install.md"
                          "#install-abc-with-one-line)")


def test_a_projects_registration_leaves_a_setting_kept_in_a_user_file_to_the_user_install(home: Path,
                                                                                         tmp_path: Path) -> None:
    gone = str(tmp_path / "gone" / "python.exe")
    project = home / "project" / ".agents" / "mcp_config.json"
    project.parent.mkdir(parents=True)
    project.write_text(json.dumps({"mcpServers": {"agent-bridge": {"command": gone, "args": []}}}), encoding="utf-8")
    rows = _rows(_doctor(home)[1])
    assert rows["Antigravity: registered"]["detail"] == str(project)
    assert rows["Antigravity: command"]["fix"].startswith("agent-bridge install --host antigravity --scope project")
    limit = rows["Antigravity: tool-call limit"]  # timeoutSeconds, read from the entry
    assert limit["status"] == "warn" and "--scope project" in limit["fix"]
    approval = rows["Antigravity: approval"]  # permissions.allow, in the user's settings.json
    assert approval["status"] == "warn" and approval["fix"] == "agent-bridge install --host antigravity"


def test_run_from_the_home_folder_codex_s_own_config_is_the_user_s(home: Path) -> None:
    from agent_bridge import hosts as hosts_mod
    from agent_bridge.hosts import Roots

    codex = next(h for h in hosts_mod.HOSTS if h.name == "codex")
    (home / ".codex").mkdir()
    (home / ".codex" / "config.toml").write_text(
        _codex_entry("C:/x/python.exe") + f"\n[projects.'{os.path.normcase(str(home))}']\ntrust_level = 'trusted'\n",
        encoding="utf-8")
    found = doctor.effective_registration(codex, Roots.for_home(home, project=home))
    assert found is not None and found[0] == "user"


@pytest.mark.parametrize(("parent", "own", "read"), [("trusted", None, False), ("trusted", "untrusted", False),
                                                     ("untrusted", "trusted", True)])
def test_codex_trust_is_the_folder_s_own_never_a_folder_above_s(home: Path, tmp_path: Path, parent: str,
                                                                own: str | None, read: bool) -> None:
    project = _codex_user_and_project(home, _python_at(tmp_path, "user"), _python_at(tmp_path, "proj"), own)
    with (home / ".codex" / "config.toml").open("a", encoding="utf-8") as f:
        f.write(f"\n[projects.'{os.path.normcase(str(home))}']\ntrust_level = '{parent}'\n")
    detail = _rows(_doctor(home)[1])["Codex: registered"]["detail"]
    assert detail == (str(project) if read else str(home / ".codex" / "config.toml"))


def test_a_route_that_fails_its_own_check_is_not_named_for_plain_abc(home: Path) -> None:
    rows = _rows(_doctor(home, missing=("claude", "codex"), runner=Runner({(AGY, "--version"): "1.5.0"}))[1])
    assert rows["agy"]["status"] == "fail"
    assert rows["Claude Code"]["fix"] == "install claude, if you use this route"


# --- Codex's config layers and trust, as Codex 0.172.0 loads them ------------------------------------------------


def _git_checkout(folder: Path) -> None:
    (folder / ".git").mkdir(parents=True)
    (folder / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")


def _codex_user(home: Path, command: str, trusted: Sequence[Path] = (), extra: str = "") -> Path:
    path = home / ".codex" / "config.toml"
    path.parent.mkdir(exist_ok=True)
    text = extra + _codex_entry(command)  # extra: top-level keys, before any table
    for folder in trusted:
        text += f"\n[projects.'{os.path.normcase(str(folder))}']\ntrust_level = 'trusted'\n"
    path.write_text(text, encoding="utf-8")
    return path


def _codex_project(folder: Path, text: str) -> Path:
    path = folder / ".codex" / "config.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _codex_rows(home: Path, project: Path) -> dict[str, Any]:
    from agent_bridge.hosts import Roots

    rows = doctor.check_bridges({}, Roots.for_home(home, project=project), lambda name: None, {"codex": True})
    return {c.name: c for c in rows}


@pytest.mark.parametrize(("trusted", "read"), [("work", False), ("newrepo", True)])
def test_codex_a_trusted_folder_does_not_trust_a_separate_repository_inside_it(
        home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, trusted: str, read: bool) -> None:
    own = _own_python(monkeypatch, tmp_path)
    newrepo = home / "work" / "newrepo"
    _git_checkout(newrepo)
    user = _codex_user(home, own, [home / trusted if trusted == "work" else newrepo])
    project = _codex_project(newrepo, _codex_entry(_python_at(tmp_path, "other")))
    rows = _codex_rows(home, newrepo)
    assert rows["Codex: registered"].detail == str(project if read else user)
    assert (rows["Codex: bridge code"].detail == "the same as abc's") is not read


@pytest.mark.parametrize("marker", ["git", "hg"])
def test_codex_from_a_subfolder_the_trusted_project_root_s_registration_is_the_one_every_row_checks(
        home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, marker: str) -> None:
    own = _own_python(monkeypatch, tmp_path)
    repo = home / "repo"
    deep = repo / "src" / "deep"
    deep.mkdir(parents=True)
    if marker == "git":
        _git_checkout(repo)
        _codex_user(home, own, [repo])
    else:
        (repo / ".hg").mkdir()
        _codex_user(home, own, [repo], extra="project_root_markers = ['.hg']\n")
    gone = str(tmp_path / "gone" / "python.exe")
    project = _codex_project(repo, _codex_entry(gone))
    rows = _codex_rows(home, deep)
    assert rows["Codex: registered"].detail == str(project)
    assert rows["Codex: command"].detail == f"{gone} does not exist"
    assert rows["Codex: command"].fix == f"agent-bridge install --host codex --scope project (in {repo})"
    assert rows["Codex: bridge code"].status == "warn" and gone in rows["Codex: bridge code"].detail


@pytest.mark.parametrize("main_trusted", [True, False])
def test_codex_a_linked_worktree_is_trusted_by_its_main_checkout(home: Path, tmp_path: Path,
                                                                monkeypatch: pytest.MonkeyPatch,
                                                                main_trusted: bool) -> None:
    own = _own_python(monkeypatch, tmp_path)
    main, worktree = home / "main", home / "wt"
    _git_checkout(main)
    (main / ".git" / "worktrees" / "wt").mkdir(parents=True)
    worktree.mkdir()
    (worktree / ".git").write_text(f"gitdir: {main / '.git' / 'worktrees' / 'wt'}\n", encoding="utf-8")
    user = _codex_user(home, own, [main] if main_trusted else [])
    project = _codex_project(worktree, _codex_entry(_python_at(tmp_path, "other")))
    assert _codex_rows(home, worktree)["Codex: registered"].detail == str(project if main_trusted else user)


def test_codex_merges_its_layers_entries_and_the_registered_row_says_so(home: Path, tmp_path: Path,
                                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_bridge import hosts as hosts_mod
    from agent_bridge.hosts import Roots

    own = _own_python(monkeypatch, tmp_path)
    user = _codex_user(home, own, [home / "project"])
    other = _python_at(tmp_path, "other")
    project = _codex_project(home / "project", f"[mcp_servers.agent-bridge]\ncommand = '{other}'\n")
    codex = next(h for h in hosts_mod.HOSTS if h.name == "codex")
    found = doctor.effective_registration(codex, Roots.for_home(home))
    assert found is not None and found.path == project
    assert found.entry["command"] == other and found.entry["tool_timeout_sec"] == 600  # the user's, merged in
    rows = _codex_rows(home, home / "project")
    assert rows["Codex: registered"].detail.startswith(f"{project} (Codex merges it with the entry in {user};")
    assert other in rows["Codex: bridge code"].detail


def test_codex_a_subfolder_s_own_config_is_trusted_through_its_project_root(home: Path, tmp_path: Path,
                                                                           monkeypatch: pytest.MonkeyPatch) -> None:
    own = _own_python(monkeypatch, tmp_path)
    repo = home / "repo"
    _git_checkout(repo)
    _codex_user(home, own, [repo])
    project = _codex_project(repo / "pkg", _codex_entry(_python_at(tmp_path, "other")))
    assert _codex_rows(home, repo / "pkg")["Codex: registered"].detail == str(project)


# --- a config file that cannot be read or parsed -----------------------------------------------------------------


def _only_config_row(rows: dict[str, dict[str, str]], label: str) -> dict[str, str]:
    assert not any(name.startswith(f"{label}: ") and name not in (f"{label}: config", f"{label}: signed in")
                   for name in rows), sorted(rows)
    return rows[f"{label}: config"]


@pytest.mark.parametrize("trusted", [True, False])
def test_codex_a_project_config_that_is_a_folder_is_one_failing_row_trusted_or_not(home: Path, tmp_path: Path,
                                                                                  trusted: bool) -> None:
    _codex_user(home, _python_at(tmp_path, "user"), [home / "project"] if trusted else [])
    bad = home / "project" / ".codex" / "config.toml"
    bad.mkdir(parents=True)
    code, lines = _doctor(home)
    row = _only_config_row(_rows(lines), "Codex")
    assert code == 1 and row["status"] == "fail" and row["detail"].startswith(f"{bad} cannot be read (")
    assert row["detail"].endswith("; Codex refuses to start with it")


@pytest.mark.parametrize("trusted", [True, False])
def test_codex_a_project_config_that_does_not_parse_fails_only_where_codex_reads_it(home: Path, tmp_path: Path,
                                                                                   trusted: bool) -> None:
    user = _codex_user(home, _python_at(tmp_path, "user"), [home / "project"] if trusted else [])
    bad = _codex_project(home / "project", "[mcp_servers.agent-bridge\ncommand = 'x'\n")
    code, lines = _doctor(home)
    rows = _rows(lines)
    if trusted:
        row = _only_config_row(rows, "Codex")
        assert code == 1 and row["status"] == "fail" and row["detail"].startswith(f"{bad} is not valid TOML (")
    else:
        assert code == 0 and rows["Codex: registered"]["detail"] == str(user) and "Codex: config" not in rows


def test_codex_a_user_config_that_does_not_parse_is_one_failing_row(home: Path) -> None:
    (home / ".codex").mkdir()
    (home / ".codex" / "config.toml").write_text("model = \n", encoding="utf-8")
    code, lines = _doctor(home)
    row = _only_config_row(_rows(lines), "Codex")
    assert code == 1 and row["detail"].startswith(f"{home / '.codex' / 'config.toml'} is not valid TOML (")


def test_claude_code_a_project_file_that_is_a_folder_is_one_row_and_no_crash(home: Path, tmp_path: Path,
                                                                            monkeypatch: pytest.MonkeyPatch) -> None:
    _claude_json(home, _own_python(monkeypatch, tmp_path))
    bad = home / "project" / ".mcp.json"
    bad.mkdir(parents=True)
    code, lines = _doctor(home)
    row = _only_config_row(_rows(lines), "Claude Code")
    assert code == 0 and row["status"] == "warn" and row["detail"].startswith(f"{bad} cannot be read (")


def test_a_host_settings_file_that_is_a_folder_is_one_row_and_no_crash(home: Path) -> None:
    bad = home / ".gemini" / "antigravity-cli" / "settings.json"
    bad.mkdir(parents=True)
    code, lines = _doctor(home)
    row = _only_config_row(_rows(lines), "Antigravity")
    assert code == 0 and row["status"] == "warn" and row["detail"].startswith(f"{bad} cannot be read (")


# --- doctor never raises --------------------------------------------------------------------------------------------


class _Boom(Exception):
    """An exception no check expects."""


def _raise_boom(*args: Any, **kwargs: Any) -> Any:
    raise _Boom("boom marker")


@pytest.mark.parametrize(("check", "row"), [
    ("check_abc", "abc check"), ("check_terminal", "terminal check"), ("check_claude", "Claude Code check"),
    ("check_codex", "Codex check"), ("check_agy", "agy check"), ("check_nvidia", "NVIDIA check"),
    ("check_bridges", "bridges check"), ("check_state", "state folder check"),
])
def test_a_check_that_raises_anything_is_one_warning_row_and_the_others_still_run(
        home: Path, monkeypatch: pytest.MonkeyPatch, check: str, row: str) -> None:
    monkeypatch.setattr(doctor, check, _raise_boom)
    _code, lines = _doctor(home)
    rows = _rows(lines)
    assert rows[row]["status"] == "warn" and "_Boom: boom marker" in rows[row]["detail"]
    assert "nesting" in rows and len(rows) > 5


def test_one_agent_s_bridge_check_that_raises_leaves_the_other_agents_rows(home: Path,
                                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    real = doctor.effective_registration
    monkeypatch.setattr(doctor, "effective_registration",
                        lambda host, roots: _raise_boom() if host.name == "antigravity" else real(host, roots))
    code, lines = _doctor(home)
    rows = _rows(lines)
    assert code == 0 and "_Boom: boom marker" in rows["Antigravity: bridge checks"]["detail"]
    assert "Codex: registered" in rows and "Claude Code: registered" in rows


def test_antigravity_settings_in_utf16_is_one_warning_row_not_a_crash(home: Path) -> None:
    settings = home / ".gemini" / "antigravity-cli" / "settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_bytes(json.dumps({"permissions": {"allow": ["mcp(agent-bridge/*)"]}}).encode("utf-16"))
    code, lines = _doctor(home)
    rows = _rows(lines)
    row = rows["Antigravity: bridge checks"]
    assert code == 0 and row["status"] == "warn" and "Unsafe: cannot decode as UTF-8" in row["detail"]
    assert "Codex: registered" in rows


def _run_doctor(home: Path, **overrides: Any) -> tuple[int, dict[str, dict[str, str]]]:
    lines: list[str] = []
    kwargs: dict[str, Any] = dict(
        env={"AGENT_BRIDGE_STATE_DIR": str(home / "state"), "NVIDIA_API_KEY": KEY}, home=home, runner=Runner(),
        resolvers=_resolvers(), path_lookup=lambda name: None, lookup_all=lambda name: ["C:/tools/abc.exe"],
        settings_from_env=lambda: _settings(home),
        terminal=(True, os.terminal_size((120, 40)), "utf-8"), out=lines.append)
    kwargs.update(overrides)
    code = doctor.run(["--json"], **kwargs)
    return code, _rows(lines)


class _BadEnv(dict):  # type: ignore[type-arg]
    def keys(self) -> Any:
        raise _Boom("boom marker")

    def __iter__(self) -> Any:
        raise _Boom("boom marker")


@pytest.mark.parametrize("part", ["environment", "agent lookups", "folders", "terminal size", "agents check"])
def test_a_failure_in_setup_or_between_checks_is_one_row_and_the_run_goes_on(
        home: Path, monkeypatch: pytest.MonkeyPatch, part: str) -> None:
    from agent_bridge import hosts as hosts_mod

    overrides: dict[str, Any] = {}
    if part == "environment":
        overrides["env"] = _BadEnv()
    elif part == "agent lookups":
        overrides["resolvers"] = None
        monkeypatch.setattr(doctor, "_default_resolvers", _raise_boom)
    elif part == "folders":
        monkeypatch.setattr(hosts_mod.Roots, "for_home", classmethod(_raise_boom))
    elif part == "terminal size":
        overrides["terminal"] = None
        monkeypatch.setattr(sys.stdout, "isatty", _raise_boom)
    else:
        monkeypatch.setattr(doctor, "_default_route_missing", _raise_boom)
    _code, rows = _run_doctor(home, **overrides)
    assert rows[part]["status"] == "warn" and "_Boom: boom marker" in rows[part]["detail"]
    assert "nesting" in rows and "state folder" in rows  # the steps after it still ran
    if part == "folders":  # what needs the folders says so
        assert "the folders it reads could not be worked out" in rows["bridges check"]["detail"]
    else:
        assert "NVIDIA: bridge" in rows


def test_a_state_folder_whose_user_is_not_known_is_one_row_not_a_crash(home: Path,
                                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    real = Path.expanduser

    def expanduser(self: Path) -> Path:
        if str(self).startswith("~nosuchuser"):
            raise RuntimeError("Could not determine home directory.")  # as on POSIX for a user that does not exist
        return real(self)

    monkeypatch.setattr(Path, "expanduser", expanduser)
    code, rows = _run_doctor(home, env={"AGENT_BRIDGE_STATE_DIR": "~nosuchuser/state", "NVIDIA_API_KEY": KEY})
    row = rows["state folder check"]
    assert row["status"] == "warn" and "RuntimeError: Could not determine home directory." in row["detail"]
    assert code == 0 and "nesting" in rows

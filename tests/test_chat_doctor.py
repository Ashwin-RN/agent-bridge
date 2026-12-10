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
from agent_bridge.chat import cli, doctor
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
            on_path: Sequence[str] = ("C:/tools/abc.exe",), textual: str | None = "8.2.8",
            terminal: tuple[bool, os.terminal_size | None, str] = (True, os.terminal_size((120, 40)), "utf-8"),
            ) -> tuple[int, list[str]]:
    lines: list[str] = []
    env = {"AGENT_BRIDGE_STATE_DIR": str(home / "state"), "NVIDIA_API_KEY": KEY, **(env or {})}
    code = doctor.run(
        ["--json"] if json_out else [], env=env, home=home, runner=runner or Runner(), resolvers=_resolvers(missing),
        path_lookup=lambda name: None, lookup_all=lambda name: list(on_path), textual_version=lambda: textual,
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
    for name in ("abc", "installed from", "python", "textual", "abc on PATH", "terminal", "Claude Code",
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


def test_textual_missing_fails(home: Path) -> None:
    code, lines = _doctor(home, textual=None)
    assert code == 1 and _rows(lines)["textual"]["status"] == "fail"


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


def test_abc_doctor_runs_before_the_textual_check_and_a_message_doctor_goes_after_two_dashes(
        monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[list[str]] = []
    monkeypatch.setattr(cli, "textual_available", lambda: False)
    monkeypatch.setattr(doctor, "run", lambda argv: asked.append(list(argv)) or 0)
    assert cli.main(["doctor", "--json"]) == 0 and asked == [["--json"]]
    assert cli.start_asks(cli.build_parser().parse_args(["--", "doctor"]))["first_message"] == "doctor"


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
                      textual_version=lambda: "8.2.8", settings_from_env=broken,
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
    monkeypatch.setattr(cli, "textual_available", lambda: False)
    monkeypatch.setattr(doctor, "run", lambda argv: asked.append(list(argv)) or 0)
    assert cli.main(["doctor", "-c"]) == 1 and asked == []  # on to the chat, which has no Textual here
    assert cli.INSTALL_HINT in capsys.readouterr().err
    args = cli.build_parser().parse_args(["doctor", "-c"])
    assert args.continue_last and cli.start_asks(args)["first_message"] == "doctor"


def test_each_cli_is_asked_in_the_environment_the_routes_give_their_child(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[dict[str, str]] = []
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv("AGENT_BRIDGE_PARENT_JOB", "job-1")
    monkeypatch.setattr(subprocess, "run", lambda argv, **kw: seen.append(kw["env"]) or
                        subprocess.CompletedProcess(argv, 0, "", ""))
    doctor._default_runner(["C:/b/claude.exe", "--version"])
    assert "CLAUDECODE" not in seen[0] and "AGENT_BRIDGE_PARENT_JOB" not in seen[0]

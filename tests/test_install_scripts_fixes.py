"""install.ps1 and install.sh: the review fixes, run for real against stand-ins.

Built on the fixture of test_install_scripts.py: the same temp folder, environment and stand-ins, with a fuller `uv`
stand-in written over its own (one argument per line in a second log, a version, a `tool list` answer, stderr, a
failing update-shell), Git's own folder on PATH and the source folder a Git repository. Nothing real is installed.
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

import test_install_scripts as base
from test_install_scripts import QUESTION, ROOT, WINDOWS, Box, _install_line, _opt, _p, _write, box  # noqa: F401

OURS = "agent-bridge v0.2.0\n- abc\n- agent-bridge\n"
DOCTOR_LINE = "==> abc doctor (checks your setup; writes nothing itself)"
CONSTRAINTS = "textual==8.2.8\n"


def _find_git_dir() -> Path | None:
    """The folder of a real git, and on Windows Git's `cmd` folder, which holds git alone (no curl)."""
    found = shutil.which("git")
    if not found:
        return None
    path = Path(found).resolve()
    if WINDOWS:
        for parent in path.parents:
            if (parent / "cmd" / "git.exe").is_file():
                return parent / "cmd"
    return path.parent


GIT_DIR = _find_git_dir()

UV_CMD = textwrap.dedent("""\
    @echo off
    setlocal
    set "A1=%~1"
    set "A2=%~2"
    >>"%STANDIN_LOG%" echo uv %*
    >>"%STANDIN_LOG%.args" echo(--- uv
    :args
    if "%~1"=="" goto argsdone
    if "%~1"=="-c" copy /y "%~2" "%STANDIN_SEEN%" >nul
    >>"%STANDIN_LOG%.args" echo(%~1
    shift
    goto args
    :argsdone
    if defined STANDIN_UV_STDERR echo uv writes this to stderr 1>&2
    if "%A1%"=="--version" goto version
    if not "%A1%"=="tool" exit /b 0
    if "%A2%"=="dir" goto dir
    if "%A2%"=="list" goto list
    if "%A2%"=="update-shell" goto updateshell
    if "%A2%"=="install" exit /b %STANDIN_UV_EXIT%
    exit /b 0
    :version
    if not defined STANDIN_UV_VERSION exit /b 0
    echo uv %STANDIN_UV_VERSION%
    exit /b 0
    :dir
    if defined STANDIN_BIN_FILE type "%STANDIN_BIN_FILE%"
    if not defined STANDIN_BIN_FILE echo %STANDIN_BIN%
    exit /b 0
    :list
    if defined STANDIN_UV_LIST type "%STANDIN_UV_LIST%"
    exit /b 0
    :updateshell
    if not defined STANDIN_UV_UPDATE_EXIT exit /b 0
    exit /b %STANDIN_UV_UPDATE_EXIT%
    """)

UV_SH = textwrap.dedent("""\
    #!/bin/sh
    printf 'uv %s\\n' "$*" >> "$STANDIN_LOG"
    { printf '%s\\n' '--- uv'; for a in "$@"; do printf '%s\\n' "$a"; done; } >> "$STANDIN_LOG.args"
    [ -z "${STANDIN_UV_STDERR:-}" ] || echo "uv writes this to stderr" >&2
    case "$1 $2" in
      "--version "*) [ -z "${STANDIN_UV_VERSION:-}" ] || printf 'uv %s\\n' "$STANDIN_UV_VERSION"; exit 0 ;;
      "tool dir")
        if [ -n "${STANDIN_BIN_FILE:-}" ]; then cat "$STANDIN_BIN_FILE"; else printf '%s\\n' "$STANDIN_BIN"; fi
        exit 0 ;;
      "tool list") [ -z "${STANDIN_UV_LIST:-}" ] || cat "$STANDIN_UV_LIST"; exit 0 ;;
      "tool update-shell") exit "${STANDIN_UV_UPDATE_EXIT:-0}" ;;
      "tool install")
        [ -z "${STANDIN_UV_HUP:-}" ] || kill -HUP "$PPID"
        while [ $# -gt 0 ]; do
          if [ "$1" = -c ]; then cp "$2" "$STANDIN_SEEN"; fi
          shift
        done
        exit "$STANDIN_UV_EXIT" ;;
    esac
    exit 0
    """)

# Invoke-WebRequest stood in for by a function of that name, defined before install.ps1 runs.
IWR_PS = ("function Invoke-WebRequest { param([string]$Uri, [string]$OutFile, [switch]$UseBasicParsing) "
          "Add-Content -LiteralPath $env:STANDIN_LOG ('iwr ' + $Uri); "
          "Copy-Item -LiteralPath $env:STANDIN_SERVE -Destination $OutFile }")


def _git(cwd: Path, *args: str) -> str:
    env = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "HOME": str(cwd)}
    done = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c",
                           "commit.gpgsign=false", "-c", "core.autocrlf=false", *args],
                          cwd=cwd, env=env, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return done.stdout


def _make_repo(folder: Path, constraints: str | None = CONSTRAINTS) -> None:
    """A Git repository on branch main, with constraints.txt committed when given."""
    folder.mkdir(parents=True, exist_ok=True)
    _git(folder, "init", "-q", "-b", "main")
    if constraints is not None:
        (folder / "constraints.txt").write_text(constraints, encoding="utf-8", newline="\n")
        _git(folder, "add", "constraints.txt")
    (folder / "README").write_text("x\n", encoding="utf-8")
    _git(folder, "add", "README")
    _git(folder, "commit", "-q", "-m", "first")


@pytest.fixture
def rbox(box: Box) -> Box:
    """box with the fuller uv stand-in, Git on PATH and the source folder a Git repository. Its `uv tool list`
    names the abc and agent-bridge already in the tool folder as agent-bridge's, as after an earlier install."""
    if GIT_DIR is None:
        pytest.skip("these tests need git")
    name = "uv.cmd" if box.kind == "ps" else "uv"
    _write(box.standins / name, UV_CMD if box.kind == "ps" else UV_SH, box.kind)
    _write(box.spare / name, UV_CMD if box.kind == "ps" else UV_SH, box.kind)
    box.path.append(GIT_DIR)
    (box.source / "constraints.txt").unlink()
    _make_repo(box.source)
    box.env.update(_listed(box, OURS))
    return box


def _uv_calls(b: Box) -> list[list[str]]:
    """Each uv call as the list of its arguments, from the stand-in's one-argument-per-line log."""
    log = Path(str(b.log) + ".args")
    calls: list[list[str]] = []
    if log.exists():
        for line in log.read_text(encoding="utf-8", errors="replace").splitlines():
            if line == "--- uv":
                calls.append([])
            elif calls:
                calls[-1].append(line)
    return calls


def _install_args(b: Box) -> list[str]:
    installs = [c for c in _uv_calls(b) if c[:2] == ["tool", "install"]]
    assert len(installs) == 1, _uv_calls(b)
    return installs[0]


def _stderr_lines(done: subprocess.CompletedProcess[str]) -> list[str]:
    return [line for line in done.stderr.splitlines() if line.strip()]


def _run(b: Box, command: list[str], extra: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    flags = subprocess.CREATE_NO_WINDOW if WINDOWS else 0
    done = subprocess.run(command, input=b"", capture_output=True, env=b.full_env(extra), cwd=b.tmp, timeout=90,
                          creationflags=flags, start_new_session=not WINDOWS)
    return subprocess.CompletedProcess(done.args, done.returncode, done.stdout.decode(errors="replace"),
                                       done.stderr.decode(errors="replace"))


def _ps(b: Box, text: str, extra: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    """Windows PowerShell running `text` with -Command; INSTALL in it is install.ps1's path, quoted."""
    assert base.POWERSHELL
    script = "'" + str(ROOT / "install.ps1").replace("'", "''") + "'"
    return _run(b, [base.POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command",
                    text.replace("INSTALL", script)], extra)


def _iex(b: Box, after: str, extra: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return _ps(b, "iex (Get-Content -Raw -LiteralPath INSTALL); " + after, extra)


def _q(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def _source_args(b: Box, folder: Path | None = None) -> list[str]:
    return [_opt(b, "source"), _p(folder or b.source, b.kind), _opt(b, "no-connect")]


def _exe(name: str) -> str:
    return name + (".exe" if WINDOWS else "")


def _ps_only(b: Box) -> None:
    if b.kind != "ps":
        pytest.skip("install.ps1's")


def _script(b: Box) -> str:
    return "install.ps1" if b.kind == "ps" else "install.sh"


def _sh_only(b: Box) -> None:
    if b.kind != "sh":
        pytest.skip("install.sh's")


# 1. PATH: an entry that differs only in case, in trailing or doubled slashes, or (sh) in spelling is the folder.

def _without_toolbin(b: Box, entry: str) -> None:
    b.path.remove(b.toolbin)
    b.path.append(entry)  # type: ignore[arg-type]  # a str as written, which Path would tidy


@pytest.mark.skipif(not WINDOWS, reason="PATH is compared without case on Windows only")
def test_a_path_entry_differing_only_in_case_is_on_path(rbox: Box) -> None:
    # For install.sh this pins a fix; for install.ps1 it is a guard (its -contains never minded case).
    _without_toolbin(rbox, str(rbox.toolbin).upper())
    done = rbox.run(*_source_args(rbox))
    assert done.returncode == 0, done.stdout + done.stderr
    assert "uv tool update-shell" not in rbox.calls()
    assert "Adding" not in done.stdout


def _run_sh_with_path_entry(b: Box, entry: str) -> subprocess.CompletedProcess[str]:
    """install.sh with `entry` added to PATH inside the shell: a Git Bash sh started by Python has PATH rewritten
    to /c/... form, doubled and trailing slashes gone, at its start."""
    assert base.SH
    command = [base.SH, "-c", 'PATH="$PATH:$STANDIN_PATH_ENTRY"; . "$0"', (ROOT / "install.sh").as_posix(),
               *_source_args(b)]
    return _run(b, command, {"STANDIN_PATH_ENTRY": entry})


def test_a_path_entry_with_a_trailing_and_a_doubled_slash_is_on_path(rbox: Box) -> None:
    if rbox.kind == "ps":
        entry = str(rbox.toolbin.parent) + "\\\\" + rbox.toolbin.name + "\\"
        _without_toolbin(rbox, entry)
        done = rbox.run(*_source_args(rbox))
    else:
        rbox.path.remove(rbox.toolbin)
        done = _run_sh_with_path_entry(rbox, rbox.toolbin.parent.as_posix() + "//" + rbox.toolbin.name + "/")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "uv tool update-shell" not in rbox.calls()


@pytest.mark.skipif(not WINDOWS, reason="drive letters are Windows'")
@pytest.mark.parametrize("spelling", ["C:/", "C:\\"])
def test_sh_a_path_entry_spelled_with_a_drive_letter_is_on_path(rbox: Box, spelling: str) -> None:
    _sh_only(rbox)
    rbox.path.remove(rbox.toolbin)
    entry = str(rbox.toolbin).replace("\\", "/") if spelling == "C:/" else str(rbox.toolbin)
    assert entry[1] == ":"
    done = _run_sh_with_path_entry(rbox, entry)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "uv tool update-shell" not in rbox.calls()


# B. A tool folder off PATH: one line, then uv tool update-shell, and a closing line from its result.

def test_off_path_it_says_it_adds_the_folder_then_runs_update_shell(rbox: Box) -> None:
    rbox.path.remove(rbox.toolbin)
    done = rbox.run(*_source_args(rbox))
    assert done.returncode == 0, done.stdout + done.stderr
    lines = [ln for ln in done.stdout.splitlines() if ln.startswith("==> Adding ")]
    assert len(lines) == 1, done.stdout
    assert lines[0].endswith(f"{rbox.toolbin.name} to your user PATH (uv tool update-shell)"), lines
    assert "uv tool update-shell" in rbox.calls()
    assert "Done. In a new terminal, start it with" in done.stdout


def test_a_failed_update_shell_says_to_add_the_folder_by_hand(rbox: Box) -> None:
    rbox.path.remove(rbox.toolbin)
    done = rbox.run(*_source_args(rbox), extra={"STANDIN_UV_UPDATE_EXIT": "3"})
    assert done.returncode == 0, done.stdout + done.stderr
    assert "uv tool update-shell" in rbox.calls()
    assert "uv tool update-shell failed (exit 3)" in done.stdout and "by hand" in done.stdout
    assert "Done. In a new terminal" not in done.stdout and "Done. Once " in done.stdout


def test_no_modify_path_leaves_path_alone_and_says_how_to_add_the_folder(rbox: Box) -> None:
    rbox.path.remove(rbox.toolbin)
    done = rbox.run(*_source_args(rbox), "--no-modify-path" if rbox.kind == "sh" else "-NoModifyPath")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "uv tool update-shell" not in rbox.calls()
    lines = [ln for ln in done.stdout.splitlines() if "leaves it so" in ln]
    assert len(lines) == 1, done.stdout
    assert rbox.toolbin.name in lines[0] and "add it" in lines[0]
    assert rbox.calls()[-1] == "abc doctor"


# A. An abc or agent-bridge in uv's tool folder that is not this tool's own.

def _listed(b: Box, text: str) -> dict[str, str]:
    listing = b.tmp / f"tool-list-{len(list(b.tmp.glob('tool-list-*')))}.txt"
    listing.write_text(text, encoding="utf-8")
    return {"STANDIN_UV_LIST": _p(listing, b.kind)}


def test_another_tools_agent_bridge_in_the_tool_folder_stops_before_installing(rbox: Box) -> None:
    (rbox.toolbin / _exe("agent-bridge")).write_bytes(b"not ours")
    done = rbox.run(*_source_args(rbox), extra=_listed(rbox, "other-tool v1.0.0\n- agent-bridge\n"))
    assert done.returncode == 1, done.stdout + done.stderr
    assert rbox.installs() == []
    lines = _stderr_lines(done)
    assert len(lines) == 1, lines
    assert _exe("agent-bridge") in lines[0] and rbox.toolbin.name in lines[0]
    assert ("--force" if rbox.kind == "sh" else "-Force") in lines[0] and "remove" in lines[0]


def test_an_unlisted_abc_and_agent_bridge_are_both_named(rbox: Box) -> None:
    for name in ("abc", "agent-bridge"):
        (rbox.toolbin / _exe(name)).write_bytes(b"not ours")
    done = rbox.run(*_source_args(rbox), extra=_listed(rbox, ""))
    assert done.returncode == 1, done.stdout + done.stderr
    assert rbox.installs() == []
    lines = _stderr_lines(done)
    assert len(lines) == 1 and _exe("abc") in lines[0] and _exe("agent-bridge") in lines[0], lines


def test_our_own_install_is_updated(rbox: Box) -> None:
    (rbox.toolbin / _exe("agent-bridge")).write_bytes(b"ours")
    done = rbox.run(*_source_args(rbox), extra=_listed(rbox, OURS))
    assert done.returncode == 0, done.stdout + done.stderr
    assert "--force" in _install_args(rbox)
    assert "Replacing" not in done.stdout


def test_force_replaces_another_tools_files(rbox: Box) -> None:
    (rbox.toolbin / _exe("agent-bridge")).write_bytes(b"not ours")
    done = rbox.run(*_source_args(rbox), "--force" if rbox.kind == "sh" else "-Force", extra=_listed(rbox, ""))
    assert done.returncode == 0, done.stdout + done.stderr
    assert len(rbox.installs()) == 1
    assert "Replacing" in done.stdout


# 2. Windows PowerShell 5.1: a native command's stderr while the session's output is redirected.

def test_ps_uv_writing_to_stderr_under_a_redirect_in_the_session_does_not_stop_the_install(rbox: Box) -> None:
    _ps_only(rbox)
    log = rbox.tmp / "out.log"
    done = _ps(rbox, f"& INSTALL -Source {_q(str(rbox.source))} -NoConnect *> {_q(str(log))}; exit $LASTEXITCODE",
               {"STANDIN_UV_STDERR": "1"})
    assert done.returncode == 0, log.read_text(errors="replace") if log.exists() else done.stdout + done.stderr
    assert len(rbox.installs()) == 1
    assert rbox.calls()[-1] == "abc doctor"
    assert "Done." in log.read_text(encoding="utf-8", errors="replace").replace("\x00", "")


# 4. Under iex: $LASTEXITCODE is the install's code, not the last native command's; `; exit $LASTEXITCODE` exits it.

def test_ps_under_iex_lastexitcode_is_the_installs_and_exit_passes_it_on(rbox: Box) -> None:
    _ps_only(rbox)
    source = {"ABC_INSTALL_SOURCE": str(rbox.source)}
    ok = _iex(rbox, "'after=' + $LASTEXITCODE", source)  # doctor, the last native command, exits 1
    assert ok.stdout.rstrip().endswith("after=0"), ok.stdout + ok.stderr
    assert _iex(rbox, "exit $LASTEXITCODE", source).returncode == 0
    # A stop of its own (code 1) right after uv tool list exited 0.
    (rbox.toolbin / "agent-bridge.exe").write_bytes(b"not ours")
    source.update(_listed(rbox, ""))
    failed = _iex(rbox, "'after=' + $LASTEXITCODE", source)
    assert failed.stdout.rstrip().endswith("after=1"), failed.stdout + failed.stderr
    assert _uv_calls(rbox)[-1] == ["tool", "list"]
    assert _iex(rbox, "exit $LASTEXITCODE", source).returncode == 1


# 15. Under iex the caller's $Ref and $Source stay as they were and no function is left behind.

def test_ps_under_iex_the_callers_variables_stay_and_no_function_is_left(rbox: Box) -> None:
    _ps_only(rbox)
    names = "Stop-AbcInstall, Invoke-AbcNative, Find-AbcUv, ConvertTo-AbcPathKey, Install-Abc"
    _git(rbox.source, "tag", "v4")
    done = _ps(rbox, "$Ref = 'callers-ref'; $Source = 'callers-source'; "
                     "iex (Get-Content -Raw -LiteralPath INSTALL); "
                     "'ref=' + $Ref; 'source=' + $Source; "
                     f"'functions=' + @(Get-Command -CommandType Function {names} -ErrorAction SilentlyContinue).Count",
               {"ABC_INSTALL_SOURCE": str(rbox.source), "ABC_INSTALL_REF": "v4"})
    out = done.stdout.splitlines()
    assert "ref=callers-ref" in out and "source=callers-source" in out, done.stdout + done.stderr
    assert "functions=0" in out, done.stdout
    assert _install_line(rbox).endswith("@v4")


def test_ps_under_iex_the_callers_own_arguments_are_not_taken_as_options(rbox: Box) -> None:
    _ps_only(rbox)
    done = _ps(rbox, "& { iex (Get-Content -Raw -LiteralPath INSTALL); 'after=' + $LASTEXITCODE } 'callers-arg'",
               {"ABC_INSTALL_SOURCE": str(rbox.source)})
    assert done.stdout.rstrip().endswith("after=0"), done.stdout + done.stderr
    assert _install_line(rbox).endswith("@main")


# 6. install.ps1's GitHub branch, with Invoke-WebRequest stood in for.

@pytest.mark.parametrize("source", [None, "https://github.com/Ashwin-RN/agent-bridge.git",
                                    "https://github.com/Ashwin-RN/agent-bridge/"])
def test_ps_from_github_it_downloads_the_refs_tested_versions_to_a_temp_file(rbox: Box, source: str | None) -> None:
    _ps_only(rbox)
    served = rbox.tmp / "served-constraints.txt"
    served.write_text("textual==8.2.8\nmcp==2.3.0\n", encoding="utf-8")
    option = f" -Source {_q(source)}" if source else ""
    done = _ps(rbox, f"{IWR_PS}; & INSTALL -Ref feature/x{option} -NoConnect; exit $LASTEXITCODE",
               {"STANDIN_SERVE": str(served)})
    assert done.returncode == 0, done.stdout + done.stderr
    assert [c for c in rbox.calls() if c.startswith("iwr")] == [
        "iwr https://raw.githubusercontent.com/Ashwin-RN/agent-bridge/feature/x/constraints.txt"]
    args = _install_args(rbox)
    assert args[-1] == "agent-bridge[chat] @ git+https://github.com/Ashwin-RN/agent-bridge@feature/x"
    assert Path(args[args.index("-c") + 1]).parent == rbox.tmp / "temp"
    assert rbox.seen.read_text(encoding="utf-8") == served.read_text(encoding="utf-8")
    assert list((rbox.tmp / "temp").iterdir()) == []


# 9. GitHub URLs made plain in install.sh (case of the host, trailing slash, .git); a path that is no folder.

@pytest.mark.parametrize("source", ["https://github.com/Ashwin-RN/agent-bridge/",
                                    "https://github.com/Ashwin-RN/agent-bridge.git",
                                    "HTTPS://GitHub.com/Ashwin-RN/agent-bridge"])
def test_sh_a_github_url_is_made_plain_for_the_download_and_the_spec(rbox: Box, source: str) -> None:
    _sh_only(rbox)
    _write(rbox.standins / "curl", base.CURL_SH, "sh")
    served = rbox.tmp / "served-constraints.txt"
    served.write_text(CONSTRAINTS, encoding="utf-8")
    done = rbox.run("--source", source, "--ref", "v2.0", "--no-connect",
                    extra={"STANDIN_CURL_SERVE": served.as_posix()})
    assert done.returncode == 0, done.stdout + done.stderr
    curls = [c for c in rbox.calls() if c.startswith("curl")]
    assert len(curls) == 1 and curls[0].endswith(
        " https://raw.githubusercontent.com/Ashwin-RN/agent-bridge/v2.0/constraints.txt"), curls
    assert _install_args(rbox)[-1] == "agent-bridge[chat] @ git+https://github.com/Ashwin-RN/agent-bridge@v2.0"


@pytest.mark.parametrize("source", ["./no-such-folder", "~/no-such-folder", "/no-such-folder", "C:/no-such-folder",
                                    "some\\no-such-folder"])
def test_a_source_that_looks_like_a_path_but_is_no_folder_says_so(rbox: Box, source: str) -> None:
    done = rbox.run(_opt(rbox, "source"), source, _opt(rbox, "no-connect"))
    assert done.returncode == 1, done.stdout + done.stderr
    assert rbox.installs() == []
    script = "install.ps1" if rbox.kind == "ps" else "install.sh"
    assert _stderr_lines(done) == [f"{script}: no folder {source}"], done.stderr


# 10. A uv too old to take -c on uv tool install.

@pytest.mark.parametrize(("version", "stops"), [("0.5.5 (aaaaaaa 2024-11-28)", True), ("0.4.30", True),
                                                ("0.5.6 (bbbbbbb 2024-12-03)", False), ("0.11.32", False)])
def test_a_uv_older_than_056_stops_with_how_to_update_it(rbox: Box, version: str, stops: bool) -> None:
    done = rbox.run(*_source_args(rbox), extra={"STANDIN_UV_VERSION": version})
    if stops:
        assert done.returncode == 1, done.stdout + done.stderr
        assert rbox.installs() == []
        lines = _stderr_lines(done)
        assert len(lines) == 1 and "uv self update" in lines[0] and version.split()[0] in lines[0], lines
    else:
        assert done.returncode == 0, done.stdout + done.stderr
        assert len(rbox.installs()) == 1


# 8. uv tool dir --bin: one folder or a stop; abc runnable after the install (sh).

@pytest.mark.parametrize("output", ["", "\n", "C:\\one\nC:\\two\n"])
def test_a_tool_folder_answer_that_is_not_one_folder_stops(rbox: Box, output: str) -> None:
    answer = rbox.tmp / "bin-answer.txt"
    answer.write_text(output, encoding="utf-8")
    done = rbox.run(*_source_args(rbox), extra={"STANDIN_BIN_FILE": _p(answer, rbox.kind)})
    assert done.returncode == 1, done.stdout + done.stderr
    assert rbox.installs() == []
    lines = _stderr_lines(done)
    assert len(lines) == 1 and "uv tool dir --bin gave" in lines[0], lines


def test_sh_no_runnable_abc_after_the_install_stops(rbox: Box) -> None:
    _sh_only(rbox)
    (rbox.toolbin / "abc").unlink()
    done = rbox.run(*_source_args(rbox))
    assert done.returncode == 1, done.stdout + done.stderr
    assert len(rbox.installs()) == 1
    lines = _stderr_lines(done)
    assert len(lines) == 1 and "abc" in lines[0], lines
    assert not any(c.startswith(("abc", "uv tool update-shell")) for c in rbox.calls())


# 11. install.sh: a hang-up removes the temp files (uv's installer, the downloaded constraints).

def test_sh_a_hangup_while_uvs_installer_runs_removes_its_temp_file(rbox: Box) -> None:
    _sh_only(rbox)
    (rbox.standins / "uv").unlink()
    _write(rbox.standins / "curl", base.CURL_SH, "sh")
    fake = rbox.tmp / "fake-installer.sh"
    fake.write_text('echo installer >> "$STANDIN_LOG"\nkill -HUP "$PPID"\n', encoding="ascii", newline="\n")
    del rbox.env["ABC_INSTALL_UV_INSTALLER"]
    env = rbox.full_env({"STANDIN_CURL_SERVE": fake.as_posix()})
    curl = shutil.which("curl", path=env["PATH"])
    assert curl and Path(curl).resolve().is_relative_to(rbox.tmp.resolve()), curl  # never the real installer
    done = rbox.run(*_source_args(rbox), extra={"STANDIN_CURL_SERVE": fake.as_posix()})
    assert done.returncode == 129, done.stdout + done.stderr
    assert "installer" in rbox.calls()
    assert list((rbox.tmp / "temp").iterdir()) == []


def test_sh_a_hangup_during_the_install_removes_the_downloaded_constraints(rbox: Box) -> None:
    _sh_only(rbox)
    _write(rbox.standins / "curl", base.CURL_SH, "sh")
    served = rbox.tmp / "served-constraints.txt"
    served.write_text(CONSTRAINTS, encoding="utf-8")
    done = rbox.run("--no-connect", extra={"STANDIN_CURL_SERVE": served.as_posix(), "STANDIN_UV_HUP": "1"})
    assert done.returncode == 129, done.stdout + done.stderr
    assert len(rbox.installs()) == 1
    assert list((rbox.tmp / "temp").iterdir()) == []


# 12. A test hook that is set says so in one line.

def test_a_set_uv_installer_hook_says_so(rbox: Box) -> None:
    done = rbox.run(*_source_args(rbox))
    assert done.returncode == 0, done.stdout + done.stderr
    assert len([ln for ln in done.stdout.splitlines() if "ABC_INSTALL_UV_INSTALLER is set" in ln]) == 1


def test_sh_a_set_tty_hook_says_so(rbox: Box) -> None:
    _sh_only(rbox)
    tty = rbox.tmp / "tty"
    tty.write_bytes(b"n\n")
    done = rbox.run_piped(extra={"ABC_INSTALL_SOURCE": _p(rbox.source, "sh"), "ABC_INSTALL_TTY": tty.as_posix()})
    assert done.returncode == 0, done.stdout + done.stderr
    assert len([ln for ln in done.stdout.splitlines() if "ABC_INSTALL_TTY is set" in ln]) == 1


# 13. install.sh: asked on the terminal while stdout goes elsewhere, the question goes to the terminal too.

def test_sh_the_question_is_written_to_the_terminal_it_is_read_from(rbox: Box) -> None:
    _sh_only(rbox)
    tty = rbox.tmp / "tty"
    tty.write_bytes(b"n\n")
    done = rbox.run_piped(extra={"ABC_INSTALL_SOURCE": _p(rbox.source, "sh"), "ABC_INSTALL_TTY": tty.as_posix()})
    assert done.returncode == 0, done.stdout + done.stderr
    assert QUESTION in tty.read_text(encoding="utf-8")
    assert "Not connected" in done.stdout


# 14. The doctor step's line.

def test_the_doctor_step_says_it_changes_nothing(rbox: Box) -> None:
    done = rbox.run(*_source_args(rbox))
    assert done.returncode == 0, done.stdout + done.stderr
    assert DOCTOR_LINE in done.stdout.splitlines()


# 3. Git on PATH, checked first; a folder's constraints.txt read from REF with git show into a temp file.

def _folder_spec(folder: Path, ref: str) -> str:
    path = folder.as_posix().replace("%", "%25").replace(" ", "%20")
    return f"agent-bridge[chat] @ git+file://{'' if path.startswith('/') else '/'}{path}@{ref}"


def _in_temp(b: Box, arg: str) -> bool:
    return arg.replace("\\", "/").split("/")[-2] == "temp"


def test_without_git_on_path_it_stops_before_anything_else(rbox: Box) -> None:
    assert GIT_DIR
    while GIT_DIR in rbox.path:  # once from rbox, once more if box itself puts Git on PATH
        rbox.path.remove(GIT_DIR)
    done = rbox.run(*_source_args(rbox))
    assert done.returncode == 1, done.stdout + done.stderr
    assert rbox.calls() == []
    lines = _stderr_lines(done)
    assert len(lines) == 1 and "git was not found" in lines[0], lines


def test_a_folders_tested_versions_are_the_refs_not_the_working_trees(rbox: Box) -> None:
    _git(rbox.source, "checkout", "-q", "-b", "v2")
    (rbox.source / "constraints.txt").write_text("textual==9.9.9\n", encoding="utf-8", newline="\n")
    _git(rbox.source, "commit", "-q", "-am", "v2")
    _git(rbox.source, "checkout", "-q", "main")
    (rbox.source / "constraints.txt").write_text("textual==0.0.1\n", encoding="utf-8", newline="\n")  # not committed
    done = rbox.run(*_source_args(rbox), _opt(rbox, "ref"), "v2")
    assert done.returncode == 0, done.stdout + done.stderr
    args = _install_args(rbox)
    assert args[-1] == _folder_spec(rbox.source, "v2")
    assert _in_temp(rbox, args[args.index("-c") + 1]), args
    assert rbox.seen.read_text(encoding="utf-8").splitlines() == ["textual==9.9.9"]
    assert list((rbox.tmp / "temp").iterdir()) == []


def test_a_ref_without_constraints_txt_stops_with_one_line(rbox: Box) -> None:
    folder = rbox.tmp / "no-constraints"
    _make_repo(folder, constraints=None)
    (folder / "constraints.txt").write_text(CONSTRAINTS, encoding="utf-8")  # in the folder, not committed
    done = rbox.run(*_source_args(rbox, folder))
    assert done.returncode == 1, done.stdout + done.stderr
    assert rbox.installs() == []
    assert _stderr_lines(done) == [f"{_script(rbox)}: {_p(folder, rbox.kind)} has no constraints.txt at main "
                                   "(git show main:constraints.txt failed)"], done.stderr
    assert list((rbox.tmp / "temp").iterdir()) == []


# 5. The exact arguments uv gets for a source folder whose path holds a space or a %.

@pytest.mark.parametrize("name", ["with space", "100%sure"])
def test_a_source_folder_with_a_space_or_a_percent_gives_uv_the_exact_arguments(rbox: Box, name: str) -> None:
    folder = rbox.tmp / name / "src"
    _make_repo(folder)
    done = rbox.run(*_source_args(rbox, folder))
    assert done.returncode == 0, done.stdout + done.stderr
    args = _install_args(rbox)
    assert len(args) == 8, args
    assert args[:6] == ["tool", "install", "--python", "3.12", "--force", "-c"], args
    assert _in_temp(rbox, args[6]), args
    assert args[7] == _folder_spec(folder, "main")
    assert rbox.seen.read_text(encoding="utf-8").splitlines() == CONSTRAINTS.splitlines()


# Second review.
#
# S1. --no-modify-path reaches uv's own installer (UV_NO_MODIFY_PATH=1); without it the announcement says the
# installer adds uv to PATH.

INSTALLER_SAYS_NO_MODIFY = {
    "ps": ("$d = Join-Path $env:USERPROFILE '.local\\bin'; New-Item -ItemType Directory -Force $d | Out-Null; "
           "Copy-Item -LiteralPath $env:STANDIN_SPARE_UV -Destination (Join-Path $d 'uv.cmd'); "
           "Add-Content -LiteralPath $env:STANDIN_LOG ('installer nomodify=[' + $env:UV_NO_MODIFY_PATH + ']')"),
    "sh": ("mkdir -p \"$HOME/.local/bin\" && cp \"$STANDIN_SPARE_UV\" \"$HOME/.local/bin/uv\" && "
           "echo \"installer nomodify=[${UV_NO_MODIFY_PATH:-}]\" >> \"$STANDIN_LOG\""),
}


@pytest.mark.parametrize("no_modify", [False, True])
def test_uvs_installer_leaves_path_alone_only_with_no_modify_path(rbox: Box, no_modify: bool) -> None:
    (rbox.standins / ("uv.cmd" if rbox.kind == "ps" else "uv")).unlink()
    flag = ["--no-modify-path" if rbox.kind == "sh" else "-NoModifyPath"] if no_modify else []
    done = rbox.run(*_source_args(rbox), *flag, extra={"ABC_INSTALL_UV_INSTALLER": INSTALLER_SAYS_NO_MODIFY[rbox.kind]})
    assert done.returncode == 0, done.stdout + done.stderr
    assert f"installer nomodify=[{'1' if no_modify else ''}]" in rbox.calls(), rbox.calls()
    lines = [ln for ln in done.stdout.splitlines() if ln.startswith("==> uv not found")]
    assert len(lines) == 1, done.stdout
    if no_modify:
        assert "leave your PATH alone" in lines[0], lines
    else:
        assert "which adds uv to your" in lines[0] and "PATH" in lines[0], lines


# S2. install.ps1: an unknown option, or one given without its value, stops with one line and exit 2.

@pytest.mark.parametrize("args", [["-NoModifyPaths"], ["-Ref"], ["-Source"], ["-NoConnect", "extra", "words", "here"]])
def test_ps_an_unknown_or_unbound_option_stops_with_one_line(rbox: Box, args: list[str]) -> None:
    _ps_only(rbox)
    done = rbox.run(*args)
    assert done.returncode == 2, done.stdout + done.stderr
    assert rbox.calls() == []
    lines = _stderr_lines(done)
    assert len(lines) == 1 and lines[0].startswith("install.ps1: "), lines
    assert "the options are" in lines[0]


@pytest.mark.parametrize("option", ["-NoModifyPaths", "-Ref"])
def test_ps_as_a_script_block_a_bad_option_stops_and_leaves_the_shell_running(rbox: Box, option: str) -> None:
    _ps_only(rbox)
    done = _ps(rbox, f"& ([scriptblock]::Create((Get-Content -Raw -LiteralPath INSTALL))) {option}; "
                     "'after=' + $LASTEXITCODE; 'still here'")
    out = done.stdout.splitlines()
    assert out[-2:] == ["after=2", "still here"], done.stdout + done.stderr
    assert rbox.calls() == []


# S3. The user sees agent-bridge install's changes before saying yes to them, or the step is skipped.

AGENT_BRIDGE_SHOWS_SH = textwrap.dedent("""\
    #!/bin/sh
    printf 'agent-bridge %s\\n' "$*" >> "$STANDIN_LOG"
    echo "CHANGES SHOWN HERE"
    exit 0
    """)

AGENT_BRIDGE_SHOWS_CMD = textwrap.dedent("""\
    @echo off
    >>"%STANDIN_LOG%" echo agent-bridge %*
    echo CHANGES SHOWN HERE
    exit /b 0
    """)


def test_sh_with_stdout_not_a_terminal_agent_bridge_install_shows_its_changes_on_the_terminal(rbox: Box) -> None:
    _sh_only(rbox)
    _write(rbox.toolbin / "agent-bridge", AGENT_BRIDGE_SHOWS_SH, "sh")
    tty = rbox.tmp / "tty"
    tty.write_bytes(b"y\n")
    done = rbox.run_piped(extra={"ABC_INSTALL_SOURCE": _p(rbox.source, "sh"), "ABC_INSTALL_TTY": tty.as_posix()})
    assert done.returncode == 0, done.stdout + done.stderr
    assert "agent-bridge install" in rbox.calls()
    assert "CHANGES SHOWN HERE" in tty.read_text(encoding="utf-8")
    assert "CHANGES SHOWN HERE" not in done.stdout


def test_sh_with_stdout_not_a_terminal_and_no_terminal_to_write_to_the_step_is_skipped(rbox: Box) -> None:
    _sh_only(rbox)
    tty = rbox.tmp / "tty"
    tty.write_bytes(b"y\n")
    tty.chmod(stat.S_IREAD)  # readable, not writable
    try:
        done = rbox.run_piped(extra={"ABC_INSTALL_SOURCE": _p(rbox.source, "sh"), "ABC_INSTALL_TTY": tty.as_posix()})
    finally:
        tty.chmod(stat.S_IREAD | stat.S_IWRITE)
    assert done.returncode == 0, done.stdout + done.stderr
    assert not any(c.startswith("agent-bridge") for c in rbox.calls())
    assert QUESTION not in done.stdout
    lines = [ln for ln in done.stdout.splitlines() if ln.startswith("==> Output goes to a file or a pipe")]
    assert len(lines) == 1 and "agent-bridge install" in lines[0], done.stdout


def _console(b: Box, command: str | list[str], typed: str) -> int:
    """Runs a command in a hidden console of its own and types `typed` into it; gives its exit code."""
    info = subprocess.STARTUPINFO()
    info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    info.wShowWindow = 0
    child = subprocess.Popen(command, env=b.full_env(), cwd=b.tmp, creationflags=subprocess.CREATE_NEW_CONSOLE,
                             startupinfo=info)
    try:
        typer = subprocess.run([sys.executable, "-c", base.TYPE_INTO_CONSOLE, str(child.pid), typed],
                               capture_output=True, text=True, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW)
        assert typer.returncode == 0, typer.stderr
        return child.wait(timeout=90)
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()


@pytest.mark.skipif(not WINDOWS, reason="typing into a terminal is done with the Windows console API only")
def test_ps_with_stdout_redirected_the_connect_step_is_skipped(rbox: Box) -> None:
    _ps_only(rbox)
    assert base.POWERSHELL
    out = rbox.tmp / "out.txt"
    # cmd redirects powershell's stdout to a file; its stdin stays the console.
    line = (f'cmd.exe /s /c ""{base.POWERSHELL}" -NoProfile -ExecutionPolicy Bypass -File "{ROOT / "install.ps1"}" '
            f'-Source "{rbox.source}" > "{out}""')
    assert _console(rbox, line, "y\r") == 0, out.read_text(errors="replace") if out.exists() else ""
    text = out.read_text(encoding="utf-8", errors="replace")
    assert not any(c.startswith("agent-bridge") for c in rbox.calls()), rbox.calls()
    lines = [ln for ln in text.splitlines() if ln.startswith("==> Output goes to a file or a pipe")]
    assert len(lines) == 1, text
    assert rbox.calls()[-1] == "abc doctor"


@pytest.mark.skipif(not WINDOWS, reason="typing into a terminal is done with the Windows console API only")
def test_ps_with_the_sessions_output_redirected_agent_bridge_install_still_shows_on_the_console(rbox: Box) -> None:
    _ps_only(rbox)
    assert base.POWERSHELL
    _write(rbox.toolbin / "agent-bridge.cmd", AGENT_BRIDGE_SHOWS_CMD, "ps")
    log = rbox.tmp / "session.log"
    command = [base.POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command",
               f"& {_q(str(ROOT / 'install.ps1'))} -Source {_q(str(rbox.source))} *> {_q(str(log))}"]
    assert _console(rbox, command, "y\r") == 0
    text = log.read_text(encoding="utf-8", errors="replace").replace("\x00", "")
    assert "agent-bridge install" in rbox.calls(), rbox.calls()
    assert "CHANGES SHOWN HERE" not in text, text
    assert "abc doctor" in text


# S4. Anything with :// is a URL, even with a folder of that name in the current folder.

def test_sh_the_default_url_is_never_taken_for_a_folder_of_that_name(rbox: Box) -> None:
    _sh_only(rbox)
    assert base.SH
    made = subprocess.run([base.SH, "-c", 'mkdir -p "https:/github.com/Ashwin-RN/agent-bridge"'], cwd=rbox.tmp,
                          capture_output=True, timeout=30)
    assert made.returncode == 0, made.stderr
    _write(rbox.standins / "curl", base.CURL_SH, "sh")
    served = rbox.tmp / "served-constraints.txt"
    served.write_text(CONSTRAINTS, encoding="utf-8")
    done = rbox.run("--no-connect", extra={"STANDIN_CURL_SERVE": served.as_posix()})
    assert done.returncode == 0, done.stdout + done.stderr
    assert any(c.startswith("curl") for c in rbox.calls())
    assert _install_args(rbox)[-1] == "agent-bridge[chat] @ git+https://github.com/Ashwin-RN/agent-bridge@main"


# S5. A ref that starts with - is refused; so is an empty constraints.txt.

def test_a_ref_starting_with_a_dash_is_refused(rbox: Box) -> None:
    done = rbox.run(*_source_args(rbox), extra={"ABC_INSTALL_REF": "--output=x"})
    assert done.returncode == 2, done.stdout + done.stderr
    assert rbox.calls() == []
    assert _stderr_lines(done) == [f"{_script(rbox)}: the ref --output=x starts with -: give a branch, tag or commit"]


def test_an_empty_constraints_txt_at_the_ref_is_refused(rbox: Box) -> None:
    folder = rbox.tmp / "empty-constraints"
    _make_repo(folder, constraints="\n")
    done = rbox.run(*_source_args(rbox, folder))
    assert done.returncode == 1, done.stdout + done.stderr
    assert rbox.installs() == []
    assert _stderr_lines(done) == [f"{_script(rbox)}: constraints.txt of main in {_p(folder, rbox.kind)} is empty"]


def test_empty_downloaded_tested_versions_are_refused(rbox: Box) -> None:
    served = rbox.tmp / "served-constraints.txt"
    served.write_text("\n", encoding="utf-8")
    url = "https://raw.githubusercontent.com/Ashwin-RN/agent-bridge/main/constraints.txt"
    if rbox.kind == "ps":
        done = _ps(rbox, f"{IWR_PS}; & INSTALL -NoConnect; exit $LASTEXITCODE", {"STANDIN_SERVE": str(served)})
    else:
        _write(rbox.standins / "curl", base.CURL_SH, "sh")
        done = rbox.run("--no-connect", extra={"STANDIN_CURL_SERVE": served.as_posix()})
    assert done.returncode == 1, done.stdout + done.stderr
    assert rbox.installs() == []
    assert _stderr_lines(done) == [f"{_script(rbox)}: the tested versions downloaded from {url} are empty"]
    assert list((rbox.tmp / "temp").iterdir()) == []


# A2. install.sh: a variable main uses, set in the environment, does not change the source.

def test_sh_a_folder_variable_in_the_environment_is_not_taken_for_the_source(rbox: Box) -> None:
    _sh_only(rbox)
    _write(rbox.standins / "curl", base.CURL_SH, "sh")
    served = rbox.tmp / "served-constraints.txt"
    served.write_text(CONSTRAINTS, encoding="utf-8")
    done = rbox.run("--no-connect", extra={"folder": _p(rbox.source, "sh"), "repo": "someone/else",
                                           "STANDIN_CURL_SERVE": served.as_posix()})
    assert done.returncode == 0, done.stdout + done.stderr
    assert _install_args(rbox)[-1] == "agent-bridge[chat] @ git+https://github.com/Ashwin-RN/agent-bridge@main"


# A6. A folder git cannot read as a repository, and a ref the folder does not have, each say so.

def test_a_folder_that_is_no_git_repository_says_so(rbox: Box) -> None:
    folder = rbox.tmp / "unzipped"
    folder.mkdir()
    (folder / "constraints.txt").write_text(CONSTRAINTS, encoding="utf-8")
    done = rbox.run(*_source_args(rbox, folder), extra={"GIT_CEILING_DIRECTORIES": str(rbox.tmp)})
    assert done.returncode == 1, done.stdout + done.stderr
    assert rbox.installs() == []
    lines = _stderr_lines(done)
    assert len(lines) == 1, lines
    assert lines[0].startswith(f"{_script(rbox)}: {_p(folder, rbox.kind)} is not a Git repository git can read "
                               "(git: fatal: "), lines
    assert lines[0].endswith("): give the folder of a clone"), lines


def test_a_ref_the_folder_does_not_have_says_so(rbox: Box) -> None:
    done = rbox.run(*_source_args(rbox), _opt(rbox, "ref"), "v-missing")
    assert done.returncode == 1, done.stdout + done.stderr
    assert rbox.installs() == []
    assert _stderr_lines(done) == [f"{_script(rbox)}: {_p(rbox.source, rbox.kind)} has no branch, tag or commit "
                                   "v-missing"]


# Lows: install.ps1 off Windows; the hook notice; the caller's TLS setting under iex.

def test_ps_on_powershell_elsewhere_than_windows_it_points_to_install_sh(rbox: Box) -> None:
    _ps_only(rbox)
    done = _ps(rbox, "$IsWindows = $false; & INSTALL -NoConnect; exit $LASTEXITCODE",
               {"ABC_INSTALL_SOURCE": str(rbox.source)})
    assert done.returncode == 1, done.stdout + done.stderr
    assert rbox.calls() == []
    lines = _stderr_lines(done)
    assert len(lines) == 1 and "install.sh" in lines[0], lines


def test_the_uv_installer_hook_notice_names_its_command(rbox: Box) -> None:
    done = rbox.run(*_source_args(rbox))
    assert done.returncode == 0, done.stdout + done.stderr
    lines = [ln for ln in done.stdout.splitlines() if "ABC_INSTALL_UV_INSTALLER is set" in ln]
    assert len(lines) == 1 and lines[0].endswith(": " + base.GUARD[rbox.kind]), lines
    assert "official" not in lines[0]


def test_ps_under_iex_the_callers_tls_setting_is_put_back(rbox: Box) -> None:
    _ps_only(rbox)
    served = rbox.tmp / "served-constraints.txt"
    served.write_text(CONSTRAINTS, encoding="utf-8")
    done = _ps(rbox, f"{IWR_PS}; [Net.ServicePointManager]::SecurityProtocol = 'Tls11'; "
                     "iex (Get-Content -Raw -LiteralPath INSTALL); 'after=' + $LASTEXITCODE; "
                     "'tls=' + [Net.ServicePointManager]::SecurityProtocol", {"STANDIN_SERVE": str(served)})
    out = done.stdout.splitlines()
    assert "after=0" in out and "tls=Tls11" in out, done.stdout + done.stderr


# Third review.
#
# R2. A source folder's path is percent-encoded for the file URL, so a # (or a ?) is part of the path, not a fragment.

URL_NAMES = ["abc #1", "a&b=c+d;e,f@g", "it's (1)!"] + ([] if WINDOWS else ["what?"])
URL_ENCODED = {"abc #1": "abc%20%231", "a&b=c+d;e,f@g": "a%26b%3Dc%2Bd%3Be%2Cf%40g", "it's (1)!": "it%27s%20%281%29%21",
               "what?": "what%3F"}


@pytest.mark.parametrize("name", URL_NAMES)
def test_a_source_folder_with_a_hash_or_other_url_characters_is_percent_encoded(rbox: Box, name: str) -> None:
    from urllib.parse import quote

    folder = rbox.tmp / name / "src"
    _make_repo(folder)
    done = rbox.run(*_source_args(rbox, folder))
    assert done.returncode == 0, done.stdout + done.stderr
    spec = _install_args(rbox)[-1]
    assert spec.endswith(f"/{URL_ENCODED[name]}/src@main"), spec
    parent = rbox.tmp.as_posix()
    assert quote(parent, safe="/:") == parent  # the temp folder itself needs no encoding
    assert spec == f"agent-bridge[chat] @ git+file://{'' if parent.startswith('/') else '/'}{parent}/" \
                   f"{URL_ENCODED[name]}/src@main"


# R7. The last lines: how to update and uninstall, and a doctor that failed said last.

DOCTOR_FAILED = "abc doctor reported a failure above: abc may not start until you do what its To fix lines say."


@pytest.mark.parametrize("doctor_exit", ["0", "1"])
def test_a_failing_doctor_is_said_last_and_a_passing_one_is_not(rbox: Box, doctor_exit: str) -> None:
    done = rbox.run(*_source_args(rbox), extra={"STANDIN_ABC_EXIT": doctor_exit})
    assert done.returncode == 0, done.stdout + done.stderr
    lines = [line for line in done.stdout.splitlines() if line.strip()]
    if doctor_exit == "1":
        assert lines[-1] == DOCTOR_FAILED, lines[-3:]
    else:
        assert DOCTOR_FAILED not in done.stdout
        assert lines[-1].startswith("To update,"), lines[-3:]


def test_the_last_lines_say_to_close_the_agents_before_an_update_and_to_unregister_before_uninstalling(
        rbox: Box) -> None:
    done = rbox.run(*_source_args(rbox), extra={"STANDIN_ABC_EXIT": "0"})
    assert done.returncode == 0, done.stdout + done.stderr
    line = done.stdout.splitlines()[-1]
    assert line.startswith("To update, close abc and every agent window, then run this script again."), line
    for name in ("claude", "codex", "agy"):
        assert f"{name} mcp remove agent-bridge" in line, line
    assert line.index("mcp remove") < line.index("uv tool uninstall agent-bridge"), line


def test_a_failed_uv_tool_install_says_to_close_the_agents_and_force(rbox: Box) -> None:
    done = rbox.run(*_source_args(rbox), extra={"STANDIN_UV_EXIT": "2"})
    assert done.returncode == 2, done.stdout + done.stderr
    force = {"ps": "-Force (piped: & ([scriptblock]::Create((irm https://raw.githubusercontent.com/Ashwin-RN/"
                   "agent-bridge/main/install.ps1))) -Force)",
             "sh": "--force (piped: curl -LsSf https://raw.githubusercontent.com/Ashwin-RN/agent-bridge/main/"
                   "install.sh | sh -s -- --force)"}[rbox.kind]
    assert _stderr_lines(done) == [
        f"{_script(rbox)}: uv tool install failed (exit 2). If uv says access is denied, a running abc or bridge "
        f"holds the tool folder: close abc and every agent window, then run this again with {force}"], done.stderr

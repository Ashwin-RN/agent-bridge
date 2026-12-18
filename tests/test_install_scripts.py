"""install.ps1 and install.sh, run for real against stand-ins.

Each test makes a temp folder with a stand-in `uv`, `abc` and `agent-bridge` that write their arguments to a log
(Windows PowerShell: .cmd files; sh: sh scripts), and runs the script with an environment built from scratch: PATH
holds the stand-ins and the shell's own folder only, HOME, USERPROFILE and the UV_* folders are temp folders, and
ABC_INSTALL_UV_INSTALLER is always set, so uv's real installer is never fetched. Nothing real is installed.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import textwrap
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WINDOWS = os.name == "nt"
QUESTION = "Connect the bridge to your agent CLIs (Claude Code, Codex, agy) now?"


def _find_sh() -> str | None:
    found = shutil.which("sh")
    if found:
        return found
    if WINDOWS and (git := shutil.which("git")):
        base = Path(git).resolve().parents[1]
        for candidate in (base / "usr" / "bin" / "sh.exe", base / "bin" / "sh.exe"):
            if candidate.is_file():
                return str(candidate)
    return None


def _find_powershell() -> str | None:
    if not WINDOWS:
        return None
    found = shutil.which("powershell")
    if found:
        return found
    system32 = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
    candidate = system32 / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    return str(candidate) if candidate.is_file() else None


def _find_git_dir() -> Path | None:
    """The folder of a real git; on Windows Git's `cmd` folder, which holds git alone (no curl)."""
    found = shutil.which("git")
    if not found:
        return None
    path = Path(found).resolve()
    if WINDOWS:
        for parent in path.parents:
            if (parent / "cmd" / "git.exe").is_file():
                return parent / "cmd"
    return path.parent


SH = _find_sh()
POWERSHELL = _find_powershell()
GIT_DIR = _find_git_dir()

KINDS = [
    pytest.param("ps", marks=pytest.mark.skipif(
        POWERSHELL is None, reason="install.ps1 tests need Windows PowerShell (powershell.exe), not found")),
    pytest.param("sh", marks=pytest.mark.skipif(SH is None, reason="install.sh tests need sh, not found on PATH")),
]

UV_CMD = textwrap.dedent("""\
    @echo off
    >>"%STANDIN_LOG%" echo uv %*
    if "%~1"=="tool" if "%~2"=="dir" (
      echo %STANDIN_BIN%
      exit /b 0
    )
    if "%~1"=="tool" if "%~2"=="install" exit /b %STANDIN_UV_EXIT%
    exit /b 0
    """)

TOOL_CMD = textwrap.dedent("""\
    @echo off
    >>"%STANDIN_LOG%" echo {name} %*
    exit /b {exit_var}
    """)

UV_SH = textwrap.dedent("""\
    #!/bin/sh
    printf 'uv %s\\n' "$*" >> "$STANDIN_LOG"
    if [ "$1" = tool ] && [ "$2" = dir ]; then printf '%s\\n' "$STANDIN_BIN"; exit 0; fi
    if [ "$1" = tool ] && [ "$2" = list ]; then
      if [ -e "$STANDIN_BIN/abc" ] || [ -e "$STANDIN_BIN/agent-bridge" ]; then
        printf '%s\\n' 'agent-bridge v0.0.0'
        for n in abc agent-bridge; do if [ -e "$STANDIN_BIN/$n" ]; then printf '%s\\n' "- $n"; fi; done
      fi
      exit 0
    fi
    if [ "$1" = tool ] && [ "$2" = install ]; then
      while [ $# -gt 0 ]; do
        if [ "$1" = -c ]; then cp "$2" "$STANDIN_SEEN"; fi
        shift
      done
      exit "$STANDIN_UV_EXIT"
    fi
    exit 0
    """)

TOOL_SH = textwrap.dedent("""\
    #!/bin/sh
    printf '{name} %s\\n' "$*" >> "$STANDIN_LOG"
    exit {exit_var}
    """)

# agent-bridge, which with STANDIN_ECHO_STDIN set also logs the first line it reads from its stdin.
AGENT_BRIDGE_SH = textwrap.dedent("""\
    #!/bin/sh
    printf 'agent-bridge %s\\n' "$*" >> "$STANDIN_LOG"
    if [ -n "${STANDIN_ECHO_STDIN:-}" ]; then
      line=
      read -r line || true
      printf 'agent-bridge read [%s]\\n' "$line" >> "$STANDIN_LOG"
    fi
    exit 0
    """)

CURL_SH = textwrap.dedent("""\
    #!/bin/sh
    printf 'curl %s\\n' "$*" >> "$STANDIN_LOG"
    out=
    while [ $# -gt 0 ]; do
      if [ "$1" = -o ]; then out=$2; fi
      shift
    done
    if [ -n "${STANDIN_CURL_SERVE:-}" ] && [ -n "$out" ]; then cp "$STANDIN_CURL_SERVE" "$out"; exit 0; fi
    exit 22
    """)

# Run in place of uv's official installer: the guard logs and fails; the installer copies the spare stand-in uv to
# ~/.local/bin, where uv's installer puts it.
GUARD = {"ps": "Add-Content -LiteralPath $env:STANDIN_LOG 'installer'; exit 9",
         "sh": "echo installer >> \"$STANDIN_LOG\"; exit 9"}
INSTALLER = {
    "ps": ("$d = Join-Path $env:USERPROFILE '.local\\bin'; New-Item -ItemType Directory -Force $d | Out-Null; "
           "Copy-Item -LiteralPath $env:STANDIN_SPARE_UV -Destination (Join-Path $d 'uv.cmd'); "
           "Add-Content -LiteralPath $env:STANDIN_LOG 'installer'"),
    "sh": "mkdir -p \"$HOME/.local/bin\" && cp \"$STANDIN_SPARE_UV\" \"$HOME/.local/bin/uv\" && "
          "echo installer >> \"$STANDIN_LOG\"",
}


def _p(path: Path, kind: str) -> str:
    """A path as the script's shell takes it."""
    return path.as_posix() if kind == "sh" else str(path)


@dataclass
class Box:
    kind: str
    tmp: Path
    standins: Path
    toolbin: Path
    spare: Path
    home: Path
    log: Path
    seen: Path
    source: Path
    env: dict[str, str] = field(default_factory=dict)
    path: list[Path] = field(default_factory=list)

    def calls(self) -> list[str]:
        if not self.log.exists():
            return []
        return [line.strip().replace('"', "") for line in self.log.read_text(encoding="utf-8", errors="replace")
                .splitlines() if line.strip()]

    def installs(self) -> list[str]:
        return [c for c in self.calls() if c.startswith("uv tool install")]

    def spec(self, ref: str) -> str:
        folder = self.source.as_posix()
        return f"agent-bridge[chat] @ git+file://{'' if folder.startswith('/') else '/'}{folder}@{ref}"

    def command(self, args: Sequence[str]) -> list[str]:
        if self.kind == "ps":
            assert POWERSHELL
            return [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ROOT / "install.ps1"), *args]
        assert SH
        return [SH, (ROOT / "install.sh").as_posix(), *args]

    def full_env(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        env = {**self.env, **(extra or {})}
        env["PATH"] = os.pathsep.join(str(p) for p in self.path)
        # Never the real ones: each name the script may call resolves into the temp folder or to nothing.
        for name in ("uv", "abc", "agent-bridge"):
            found = shutil.which(name, path=env["PATH"])
            assert found is None or Path(found).resolve().is_relative_to(self.tmp.resolve()), found
        return env

    def run(self, *args: str, stdin: bytes = b"", extra: dict[str, str] | None = None
            ) -> subprocess.CompletedProcess[str]:
        flags = subprocess.CREATE_NO_WINDOW if WINDOWS else 0  # no console: no terminal to ask on
        done = subprocess.run(self.command(args), input=stdin, capture_output=True, env=self.full_env(extra),
                              cwd=self.tmp, timeout=90, creationflags=flags, start_new_session=not WINDOWS)
        return subprocess.CompletedProcess(done.args, done.returncode, done.stdout.decode(errors="replace"),
                                           done.stderr.decode(errors="replace"))

    def run_piped(self, *args: str, extra: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        """As the one-liners run it: install.ps1 given to iex, then one more statement that prints $LASTEXITCODE;
        install.sh fed to `sh -s --` on stdin."""
        flags = subprocess.CREATE_NO_WINDOW if WINDOWS else 0
        if self.kind == "ps":
            assert POWERSHELL and not args
            script = str(ROOT / "install.ps1").replace("'", "''")
            command = [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command",
                       f"iex (Get-Content -Raw -LiteralPath '{script}'); 'after=' + $LASTEXITCODE"]
            stdin = b""
        else:
            assert SH
            command = [SH, "-s", "--", *args]
            stdin = (ROOT / "install.sh").read_bytes()
        done = subprocess.run(command, input=stdin, capture_output=True, env=self.full_env(extra), cwd=self.tmp,
                              timeout=90, creationflags=flags, start_new_session=not WINDOWS)
        return subprocess.CompletedProcess(done.args, done.returncode, done.stdout.decode(errors="replace"),
                                           done.stderr.decode(errors="replace"))


def _write(path: Path, text: str, kind: str) -> None:
    if kind == "ps":
        path.write_text(text.replace("\n", "\r\n"), encoding="ascii", newline="")
    else:
        path.write_text(text, encoding="ascii", newline="\n")
        path.chmod(0o755)


@pytest.fixture(params=KINDS)
def box(request: pytest.FixtureRequest, tmp_path: Path) -> Box:
    kind: str = request.param
    ext = ".cmd" if kind == "ps" else ""
    b = Box(kind=kind, tmp=tmp_path, standins=tmp_path / "standins", toolbin=tmp_path / "toolbin",
            spare=tmp_path / "spare", home=tmp_path / "home", log=tmp_path / "calls.log",
            seen=tmp_path / "seen-constraints.txt", source=tmp_path / "source")
    for folder in (b.standins, b.toolbin, b.spare, b.home, b.source, tmp_path / "temp", tmp_path / "uv"):
        folder.mkdir()
    if GIT_DIR is None:
        pytest.skip("the install scripts need git")
    (b.source / "constraints.txt").write_text("textual==8.2.8\n", encoding="utf-8")
    # The scripts read constraints.txt of the ref with git: the source is a repository with the refs the tests use.
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]
    git_env = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
    for args in (["init", "-q", "-b", "main"], ["add", "constraints.txt"], ["commit", "-q", "-m", "first"],
                 ["branch", "v9.1"], ["branch", "feature/x"], ["branch", "v3"]):
        subprocess.run([*git, *args], cwd=b.source, env=git_env, check=True, capture_output=True, timeout=60)
    if kind == "ps":
        _write(b.standins / "uv.cmd", UV_CMD, kind)
        _write(b.spare / "uv.cmd", UV_CMD, kind)
        _write(b.toolbin / "abc.cmd", TOOL_CMD.format(name="abc", exit_var="%STANDIN_ABC_EXIT%"), kind)
        _write(b.toolbin / "agent-bridge.cmd", TOOL_CMD.format(name="agent-bridge", exit_var="0"), kind)
        system32 = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
        b.path = [b.standins, system32, b.toolbin]
    else:
        _write(b.standins / "uv", UV_SH, kind)
        _write(b.spare / "uv", UV_SH, kind)
        _write(b.toolbin / "abc", TOOL_SH.format(name="abc", exit_var='"$STANDIN_ABC_EXIT"'), kind)
        _write(b.toolbin / "agent-bridge", AGENT_BRIDGE_SH, kind)
        assert SH
        b.path = [b.standins, Path(SH).parent, b.toolbin]
    env: dict[str, str] = {}
    for name in ("SystemRoot", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "LANG", "LC_ALL"):
        if name in os.environ:
            env[name] = os.environ[name]
    temp = str(tmp_path / "temp")
    env.update({
        "HOME": _p(b.home, kind), "USERPROFILE": str(b.home), "TEMP": temp, "TMP": temp, "TMPDIR": temp,
        "LOCALAPPDATA": str(tmp_path / "temp"), "APPDATA": str(tmp_path / "temp"),
        "UV_TOOL_DIR": str(tmp_path / "uv" / "tools"), "UV_TOOL_BIN_DIR": str(b.toolbin),
        "UV_CACHE_DIR": str(tmp_path / "uv" / "cache"), "UV_PYTHON_INSTALL_DIR": str(tmp_path / "uv" / "python"),
        "ABC_INSTALL_UV_INSTALLER": GUARD[kind],
        "STANDIN_LOG": _p(b.log, kind), "STANDIN_BIN": str(b.toolbin), "STANDIN_SEEN": _p(b.seen, kind),
        "STANDIN_SPARE_UV": _p(b.spare / ("uv" + ext), kind), "STANDIN_UV_EXIT": "0", "STANDIN_ABC_EXIT": "1",
    })
    b.env = env
    b.path.append(GIT_DIR)
    return b


def _install_line(b: Box) -> str:
    lines = b.installs()
    assert len(lines) == 1, b.calls()
    return lines[0]


def _constraints_arg(line: str) -> str:
    after = line.split(" -c ", 1)[1]
    return after.split(" agent-bridge[chat]", 1)[0].replace("\\", "/")


def test_installs_with_uv_on_python_312_with_the_tested_versions_of_the_ref(box: Box) -> None:
    done = box.run("--source" if box.kind == "sh" else "-Source", _p(box.source, box.kind), "--no-connect"
                   if box.kind == "sh" else "-NoConnect")
    assert done.returncode == 0, done.stdout + done.stderr
    line = _install_line(box)
    assert line.startswith("uv tool install ")
    assert " --python 3.12 " in line and " --force " in line
    assert _constraints_arg(line).split("/")[-2] == "temp"  # constraints.txt of the ref, read into a temp file
    assert line.endswith(" " + box.spec("main")), line


def _opt(b: Box, name: str) -> str:
    return {"ref": "--ref", "source": "--source", "no-connect": "--no-connect"}[name] if b.kind == "sh" else \
        {"ref": "-Ref", "source": "-Source", "no-connect": "-NoConnect"}[name]


def test_the_ref_option_picks_the_ref_over_the_environment(box: Box) -> None:
    done = box.run(_opt(box, "source"), _p(box.source, box.kind), _opt(box, "ref"), "v9.1", _opt(box, "no-connect"),
                   extra={"ABC_INSTALL_REF": "from-env"})
    assert done.returncode == 0, done.stdout + done.stderr
    assert _install_line(box).endswith(" " + box.spec("v9.1"))


def test_the_environment_variables_give_the_ref_and_the_source(box: Box) -> None:
    done = box.run(_opt(box, "no-connect"),
                   extra={"ABC_INSTALL_REF": "feature/x", "ABC_INSTALL_SOURCE": _p(box.source, box.kind)})
    assert done.returncode == 0, done.stdout + done.stderr
    assert _install_line(box).endswith(" " + box.spec("feature/x"))


def test_no_connect_skips_the_question_and_says_how_to_connect_later(box: Box) -> None:
    done = box.run(_opt(box, "source"), _p(box.source, box.kind), _opt(box, "no-connect"))
    assert done.returncode == 0, done.stdout + done.stderr
    assert not any(c.startswith("agent-bridge") for c in box.calls())
    assert "Not connecting" in done.stdout and "agent-bridge install" in done.stdout
    assert "No terminal to ask on" not in done.stdout and QUESTION not in done.stdout


def test_without_a_terminal_it_never_connects_and_says_how(box: Box) -> None:
    done = box.run(_opt(box, "source"), _p(box.source, box.kind), stdin=b"y\n")
    assert done.returncode == 0, done.stdout + done.stderr
    assert not any(c.startswith("agent-bridge") for c in box.calls())
    assert QUESTION not in done.stdout
    assert "No terminal to ask on" in done.stdout and "agent-bridge install" in done.stdout


def test_doctor_always_runs_and_its_verdict_is_not_the_installs(box: Box) -> None:
    done = box.run(_opt(box, "source"), _p(box.source, box.kind), _opt(box, "no-connect"))  # doctor exits 1
    assert done.returncode == 0, done.stdout + done.stderr
    assert box.calls()[-1] == "abc doctor"
    assert "abc --orchestrator codex|nvidia|agy" in done.stdout and "uv tool uninstall agent-bridge" in done.stdout


def test_a_failing_uv_stops_with_its_exit_code_before_doctor(box: Box) -> None:
    done = box.run(_opt(box, "source"), _p(box.source, box.kind), _opt(box, "no-connect"),
                   extra={"STANDIN_UV_EXIT": "7"})
    assert done.returncode == 7, done.stdout + done.stderr
    assert len(box.installs()) == 1
    assert not any(c.startswith(("abc", "agent-bridge", "uv tool update-shell")) for c in box.calls())
    assert "uv tool install failed (exit 7)" in done.stderr


def test_without_uv_it_runs_uvs_installer_and_finds_uv_where_it_puts_it(box: Box) -> None:
    (box.standins / ("uv.cmd" if box.kind == "ps" else "uv")).unlink()
    done = box.run(_opt(box, "source"), _p(box.source, box.kind), _opt(box, "no-connect"),
                   extra={"ABC_INSTALL_UV_INSTALLER": INSTALLER[box.kind]})
    assert done.returncode == 0, done.stdout + done.stderr
    assert box.calls()[0] == "installer"
    assert "uv not found" in done.stdout
    assert _install_line(box).endswith(" " + box.spec("main"))
    assert box.calls()[-1] == "abc doctor"


def test_a_tool_folder_off_path_gets_update_shell_and_abc_by_its_full_path(box: Box) -> None:
    box.path.remove(box.toolbin)
    done = box.run(_opt(box, "source"), _p(box.source, box.kind), _opt(box, "no-connect"))
    assert done.returncode == 0, done.stdout + done.stderr
    assert "uv tool update-shell" in box.calls()
    assert "new terminal" in done.stdout
    assert box.calls()[-1] == "abc doctor"


def test_a_tool_folder_on_path_leaves_the_shell_alone(box: Box) -> None:
    done = box.run(_opt(box, "source"), _p(box.source, box.kind), _opt(box, "no-connect"))
    assert done.returncode == 0, done.stdout + done.stderr
    assert "uv tool update-shell" not in box.calls()


def test_a_source_off_github_is_refused_before_uv(box: Box) -> None:
    done = box.run(_opt(box, "source"), "https://gitlab.com/someone/agent-bridge", _opt(box, "no-connect"))
    assert done.returncode == 1, done.stdout + done.stderr
    assert box.installs() == [] and "GitHub" in done.stderr


def test_piped_as_the_one_liner_it_installs(box: Box) -> None:
    source = {"ABC_INSTALL_SOURCE": _p(box.source, box.kind)}
    if box.kind == "ps":
        done = box.run_piped(extra={**source, "ABC_INSTALL_REF": "v3"})
        assert done.stdout.rstrip().endswith("after=0"), done.stdout + done.stderr
    else:
        done = box.run_piped("--ref", "v3", "--no-connect", extra=source)
        assert done.returncode == 0, done.stdout + done.stderr
    assert _install_line(box).endswith(" " + box.spec("v3"))
    assert box.calls()[-1] == "abc doctor"


def test_a_failure_under_iex_leaves_the_shell_running_with_the_exit_code(box: Box) -> None:
    if box.kind != "ps":
        pytest.skip("iex is PowerShell's")
    done = box.run_piped(extra={"ABC_INSTALL_SOURCE": str(box.source), "STANDIN_UV_EXIT": "7"})
    assert done.stdout.rstrip().endswith("after=7"), done.stdout + done.stderr  # the next statement still ran
    assert "uv tool install failed (exit 7)" in done.stderr
    assert not any(c.startswith("abc") for c in box.calls())


# install.sh under `curl | sh`: stdin is the script, so it asks on the terminal, /dev/tty. A file named by
# ABC_INSTALL_TTY stands in for it (a terminal cannot be faked for Git Bash's sh).

@pytest.fixture
def tty_box(box: Box) -> Box:
    if box.kind != "sh":
        pytest.skip("/dev/tty is install.sh's")
    return box


def test_piped_it_asks_on_the_terminal_and_connects_from_it(tty_box: Box) -> None:
    tty = tty_box.tmp / "tty"
    tty.write_bytes(b"y\n")
    done = tty_box.run_piped(extra={"ABC_INSTALL_SOURCE": _p(tty_box.source, "sh"), "ABC_INSTALL_TTY": tty.as_posix(),
                                    "STANDIN_ECHO_STDIN": "1"})
    assert done.returncode == 0, done.stdout + done.stderr
    assert QUESTION in done.stdout
    calls = tty_box.calls()
    assert "agent-bridge install" in calls, calls
    assert "agent-bridge read [y]" in calls, calls  # agent-bridge install reads the terminal, not the script
    assert calls[-1] == "abc doctor"


def test_piped_a_no_on_the_terminal_does_not_connect(tty_box: Box) -> None:
    tty = tty_box.tmp / "tty"
    tty.write_bytes(b"n\n")
    done = tty_box.run_piped(extra={"ABC_INSTALL_SOURCE": _p(tty_box.source, "sh"), "ABC_INSTALL_TTY": tty.as_posix()})
    assert done.returncode == 0, done.stdout + done.stderr
    assert QUESTION in done.stdout and "Not connected" in done.stdout
    assert not any(c.startswith("agent-bridge") for c in tty_box.calls())


def test_piped_no_connect_does_not_ask_on_the_terminal(tty_box: Box) -> None:
    tty = tty_box.tmp / "tty"
    tty.write_bytes(b"y\n")
    done = tty_box.run_piped("--no-connect", extra={"ABC_INSTALL_SOURCE": _p(tty_box.source, "sh"),
                                                    "ABC_INSTALL_TTY": tty.as_posix()})
    assert done.returncode == 0, done.stdout + done.stderr
    assert QUESTION not in done.stdout
    assert not any(c.startswith("agent-bridge") for c in tty_box.calls())


def test_piped_with_no_usable_terminal_it_says_how_to_connect_later(tty_box: Box) -> None:
    done = tty_box.run_piped(extra={"ABC_INSTALL_SOURCE": _p(tty_box.source, "sh"),
                                    "ABC_INSTALL_TTY": (tty_box.tmp / "no-such-tty").as_posix()})
    assert done.returncode == 0, done.stdout + done.stderr
    assert QUESTION not in done.stdout and "No terminal to ask on" in done.stdout
    assert not any(c.startswith("agent-bridge") for c in tty_box.calls())


# The GitHub branch, with a stand-in curl (sh only: install.ps1 downloads with Invoke-WebRequest, which has no
# stand-in, so that branch of it is not run by a test).

@pytest.fixture
def sh_box(box: Box) -> Box:
    if box.kind != "sh":
        pytest.skip("install.ps1 downloads with Invoke-WebRequest, which these tests do not stand in for")
    _write(box.standins / "curl", CURL_SH, "sh")
    return box


def test_from_github_it_downloads_the_tested_versions_of_the_ref_to_a_temp_file(sh_box: Box) -> None:
    served = sh_box.tmp / "served-constraints.txt"
    served.write_text("textual==8.2.8\nmcp==2.3.0\n", encoding="utf-8")
    done = sh_box.run("--ref", "v2.0", "--no-connect", extra={"STANDIN_CURL_SERVE": served.as_posix()})
    assert done.returncode == 0, done.stdout + done.stderr
    curls = [c for c in sh_box.calls() if c.startswith("curl")]
    assert len(curls) == 1
    assert curls[0].endswith(" https://raw.githubusercontent.com/Ashwin-RN/agent-bridge/v2.0/constraints.txt")
    line = _install_line(sh_box)
    assert line.endswith(" agent-bridge[chat] @ git+https://github.com/Ashwin-RN/agent-bridge@v2.0"), line
    assert sh_box.seen.read_text(encoding="utf-8") == served.read_text(encoding="utf-8")
    # A temp file in TMPDIR, gone once the script ends.
    assert _constraints_arg(line).split("/")[-2] == "temp"
    assert list((sh_box.tmp / "temp").iterdir()) == []


def test_a_failed_download_stops_before_uv(sh_box: Box) -> None:
    done = sh_box.run("--no-connect")
    assert done.returncode == 1, done.stdout + done.stderr
    assert any(c.startswith("curl") for c in sh_box.calls())
    assert sh_box.installs() == []
    assert "could not download" in done.stderr


# A "y" typed at a real terminal. The script runs in a console of its own (hidden), and a helper process types into
# it with the Windows console API, so the script reads the answer as a person's.

TYPE_INTO_CONSOLE = textwrap.dedent("""\
    import ctypes, sys, time
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    class KEY(ctypes.Structure):
        _fields_ = [("down", wintypes.BOOL), ("repeat", wintypes.WORD), ("vk", wintypes.WORD),
                    ("scan", wintypes.WORD), ("char", wintypes.WCHAR), ("state", wintypes.DWORD)]
    class EVENT(ctypes.Union):
        _fields_ = [("key", KEY), ("pad", ctypes.c_byte * 16)]
    class RECORD(ctypes.Structure):
        _fields_ = [("type", wintypes.WORD), ("event", EVENT)]
    k32.CreateFileW.restype = wintypes.HANDLE
    pid, text = int(sys.argv[1]), sys.argv[2]
    k32.FreeConsole()
    for _ in range(200):
        if k32.AttachConsole(pid):
            break
        time.sleep(0.05)
    else:
        sys.exit("could not attach to the console")
    handle = k32.CreateFileW("CONIN$", 0xC0000000, 3, None, 3, 0, None)
    records = []
    for ch in text:
        for down in (1, 0):
            r = RECORD()
            r.type = 1
            r.event.key.down, r.event.key.repeat, r.event.key.char = down, 1, ch
            r.event.key.vk = 0x0D if ch == "\\r" else 0
            records.append(r)
    array = (RECORD * len(records))(*records)
    written = wintypes.DWORD()
    if not k32.WriteConsoleInputW(handle, array, len(records), ctypes.byref(written)):
        sys.exit("could not type into the console")
    """)


def _run_in_console(box: Box, args: Sequence[str], typed: str) -> list[str]:
    """Runs the script in a hidden console of its own, types `typed` into it, and gives the stand-ins' calls."""
    info = subprocess.STARTUPINFO()
    info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    info.wShowWindow = 0  # hidden
    child = subprocess.Popen(box.command(args), env=box.full_env(), cwd=box.tmp,
                             creationflags=subprocess.CREATE_NEW_CONSOLE, startupinfo=info)
    try:
        done = subprocess.run([sys.executable, "-c", TYPE_INTO_CONSOLE, str(child.pid), typed],
                              capture_output=True, text=True, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW)
        assert done.returncode == 0, done.stderr
        assert child.wait(timeout=90) == 0, box.calls()
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()
    return box.calls()


@pytest.mark.skipif(not WINDOWS, reason="typing into a terminal is done with the Windows console API only")
def test_a_yes_at_the_terminal_connects(box: Box) -> None:
    calls = _run_in_console(box, [_opt(box, "source"), _p(box.source, box.kind)], "y\r")
    assert "agent-bridge install" in calls, calls
    assert calls[-1] == "abc doctor"


@pytest.mark.skipif(not WINDOWS, reason="typing into a terminal is done with the Windows console API only")
def test_no_connect_never_asks_even_at_a_terminal(box: Box) -> None:
    calls = _run_in_console(box, [_opt(box, "source"), _p(box.source, box.kind), _opt(box, "no-connect")], "y\r")
    assert not any(c.startswith("agent-bridge") for c in calls), calls
    assert calls[-1] == "abc doctor"


# abc's work record and usage counts: off on a fresh install until `abc migrate --apply`. A stand-in abc whose
# `abc migrate` lists a pending change, as the real one does on a state folder that has none of abc's files yet.

MIGRATE_QUESTION = "Turn on abc's work record (abc recall) and usage counts (/usage) now?"
OFF_LINE = "abc's work record (abc recall) and usage counts (/usage) are off: abc migrate --apply turns them on."
PENDING_CMD = textwrap.dedent("""\
    @echo off
    >>"%STANDIN_LOG%" echo abc %*
    if "%~1"=="migrate" if "%~2"=="" (
      echo Pending for C:\\state\\record.db:
      exit /b 0
    )
    exit /b %STANDIN_ABC_EXIT%
    """)
PENDING_SH = textwrap.dedent("""\
    #!/bin/sh
    printf 'abc %s\\n' "$*" >> "$STANDIN_LOG"
    if [ "$1" = migrate ] && [ $# -eq 1 ]; then echo 'Pending for /state/record.db:'; exit 0; fi
    exit "$STANDIN_ABC_EXIT"
    """)


def _pending(b: Box) -> Box:
    if b.kind == "ps":
        _write(b.toolbin / "abc.cmd", PENDING_CMD, "ps")
    else:
        _write(b.toolbin / "abc", PENDING_SH, "sh")
    return b


def test_without_a_terminal_the_work_record_stays_off_and_the_last_lines_say_how_to_turn_it_on(box: Box) -> None:
    done = _pending(box).run(_opt(box, "source"), _p(box.source, box.kind), _opt(box, "no-connect"))
    assert done.returncode == 0, done.stdout + done.stderr
    assert "abc migrate --apply" not in box.calls() and MIGRATE_QUESTION not in done.stdout
    assert done.stdout.index("abc --orchestrator codex|nvidia|agy") < done.stdout.index(OFF_LINE)
    assert box.calls()[-1] == "abc doctor"


@pytest.mark.skipif(not WINDOWS, reason="typing into a terminal is done with the Windows console API only")
def test_a_yes_at_the_terminal_turns_the_work_record_on(box: Box) -> None:
    box.env["STANDIN_ABC_EXIT"] = "0"
    calls = _run_in_console(_pending(box), [_opt(box, "source"), _p(box.source, box.kind)], "n\ry\r")
    assert not any(c.startswith("agent-bridge") for c in calls), calls  # the first answer was the connect question's
    assert calls[-2:] == ["abc migrate --apply", "abc doctor"], calls


def test_piped_a_no_on_the_terminal_leaves_the_work_record_off_and_says_so(tty_box: Box) -> None:
    tty = tty_box.tmp / "tty"
    tty.write_bytes(b"n\n")
    done = _pending(tty_box).run_piped("--no-connect", extra={"ABC_INSTALL_SOURCE": _p(tty_box.source, "sh"),
                                                               "ABC_INSTALL_TTY": tty.as_posix()})
    assert done.returncode == 0, done.stdout + done.stderr
    assert MIGRATE_QUESTION in done.stdout and OFF_LINE in done.stdout
    assert "abc migrate --apply" not in tty_box.calls()


UNAME_LINUX = "#!/bin/sh\necho Linux\n"


def test_on_linux_the_last_line_says_the_window_is_windows_only_and_what_works(box: Box) -> None:
    if box.kind != "sh":
        pytest.skip("install.sh's")
    _write(box.standins / "uname", UNAME_LINUX, "sh")
    done = box.run("--source", _p(box.source, "sh"), "--no-connect", extra={"STANDIN_BIN": box.toolbin.as_posix()})
    assert done.returncode == 0, done.stdout + done.stderr
    last = next(line for line in done.stdout.splitlines() if line.startswith("Done."))
    assert "abc -p" in last and "Windows only" in last and "bridge" in last

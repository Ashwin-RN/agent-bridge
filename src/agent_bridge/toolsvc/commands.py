"""`execute`: one shell command in the project folder, with a time limit, and every process it started stopped.

The command runs as the model wrote it, in bash or PowerShell, with the project folder as its working folder and
the server's environment. The process is started contained (`process_control`: a Windows job object, a POSIX
process group), so at the time limit, on a cancel, or once the command itself has ended, every process it started
is stopped too. Its output (stdout and stderr together, as they came) is kept up to `CAPTURE_BYTES`, the start and
the end, with a note of what was dropped between them.

The shell is found by absolute path, never in the project folder: Windows looks in the current folder first, and
`bash` in System32 is WSL's. On Windows bash is Git's (`<Git>/bin/bash.exe`, found from `git.exe` on PATH or in its
usual place) and PowerShell is Windows PowerShell; elsewhere they are `bash` and `pwsh` on PATH.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import anyio

from agent_bridge.process_control import ManagedProcess, run_managed_process_io, spawn_managed_process

CAPTURE_BYTES = 8 * 1024 * 1024  # kept from one command: half from its start, half from its end
MAX_TIMEOUT = 600
DEFAULT_TIMEOUT = 120
COMMAND_ENV = "ABC_TOOLS_COMMAND"  # PowerShell is given the command, as written, in this variable
MAX_PS_COMMAND = 30_000  # characters; Windows caps a variable at 32,767
# PowerShell runs a fixed script (`PS_WRAPPER`, no double quotes, so it needs no quoting on the command line) made
# of plain statements and .NET calls only: before the command runs, nothing in it names a command, so nothing is
# looked up and no module is loaded that the command did not ask for. It reads the command from `COMMAND_ENV`,
# clears the variable, and runs the text as a script block of its own (`&`: its own scope, so its variables cannot
# meet the wrapper's), output through Out-Default so a table is printed. One fixed line is put after the last
# statement of the command's last block (`end`, else `process`, else `begin`; the whole script when it has no named
# blocks); nothing is put before, so nothing the command can see (`$LASTEXITCODE`, `$?`) is changed before its own
# statements run. That line records, in variables whose names are new random ones each run, `$?`,
# `$LASTEXITCODE`, and whether the last statement's command (by its name, looked up there, after it ran) is a
# native program. The exit code, like bash's, follows that last statement: `exit N` gives N (so `cmd /c exit 7;
# exit $LASTEXITCODE` gives 7); a terminating error gives 1; a last statement that failed gives its native
# program's exit code when it ran one, else 1; one that succeeded gives 0. So `cmd /c exit 7; Write-Error x` gives
# 1, never a stale 7, and `end { Write-Error x }` gives 1. A command that does not parse runs as it is and fails
# with 1. A script that sets out to defeat this (finding the wrapper's variables and setting them) is the approved
# command doing so, and out of scope.
PS_WRAPPER = r"""try { [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false) } catch {}
$abcText = $env:ABC_TOOLS_COMMAND
[Environment]::SetEnvironmentVariable('ABC_TOOLS_COMMAND', $null)
$abcKey = 'abc' + [Guid]::NewGuid().ToString('N')
try {
  $abcErrors = $null
  $abcAst = [Management.Automation.Language.Parser]::ParseInput($abcText, [ref]$null, [ref]$abcErrors)
  $abcBlock = $null
  if ($abcErrors.Count -eq 0) {
    $abcBlock = $abcAst.EndBlock
    if ($null -eq $abcBlock) { $abcBlock = $abcAst.ProcessBlock }
    if ($null -eq $abcBlock) { $abcBlock = $abcAst.BeginBlock }
  }
  if ($null -ne $abcBlock -and $abcBlock.Statements.Count -gt 0) {
    $abcLast = $abcBlock.Statements[$abcBlock.Statements.Count - 1]
    $abcName = ''
    if ($abcLast -is [Management.Automation.Language.PipelineAst]) {
      $abcCmd = $abcLast.PipelineElements[$abcLast.PipelineElements.Count - 1]
      if ($abcCmd -is [Management.Automation.Language.CommandAst]) { $abcName = [string]$abcCmd.GetCommandName() }
    }
    $abcQuote = [string][char]39
    $abcName = $abcName.Replace($abcQuote, $abcQuote + $abcQuote)
    $abcAfter = '$global:' + $abcKey + 'ok = $?; $global:' + $abcKey + 'code = $global:LASTEXITCODE; '
    if ($abcName) {
      $abcAfter += 'try { $global:' + $abcKey + 'app = @($ExecutionContext.InvokeCommand.GetCommand(' + $abcQuote + $abcName + $abcQuote + ', ' + $abcQuote + 'All' + $abcQuote + '))[0].CommandType -eq ' + $abcQuote + 'Application' + $abcQuote + ' } catch {}'
    }
    $abcEnd = $abcLast.Extent.EndOffset
    $abcText = $abcText.Substring(0, $abcEnd) + [Environment]::NewLine + $abcAfter + [Environment]::NewLine + $abcText.Substring($abcEnd)
  }
  & ([scriptblock]::Create($abcText)) | Out-Default
} catch { $_ | Out-Default; exit 1 }
$abcOk = $ExecutionContext.SessionState.PSVariable.GetValue($abcKey + 'ok')
$abcCode = $ExecutionContext.SessionState.PSVariable.GetValue($abcKey + 'code')
$abcApp = $ExecutionContext.SessionState.PSVariable.GetValue($abcKey + 'app')
if ($abcOk -is [bool] -and -not $abcOk) {
  if ($abcApp -eq $true -and $abcCode -is [int] -and $abcCode -ne 0) { exit $abcCode }
  exit 1
}
exit 0
"""


def default_shell() -> str:
    return "powershell" if sys.platform == "win32" else "bash"


def _on_path(names: tuple[str, ...]) -> Path | None:
    """The first of `names` in a folder of PATH given as an absolute path (never the current folder)."""
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        if not folder or not os.path.isabs(folder):
            continue
        for name in names:
            candidate = Path(folder) / name
            if candidate.is_file():
                return candidate
    return None


def shell_path(shell: str) -> Path:
    """The absolute path of the shell to run; FileNotFoundError with the reason when there is none."""
    if sys.platform != "win32":
        found = shutil.which("pwsh" if shell == "powershell" else "bash")
        if not found or not os.path.isabs(found):
            raise FileNotFoundError(f"{shell} was not found on PATH")
        return Path(found)
    if shell == "powershell":
        root = os.environ.get("SystemRoot", r"C:\Windows")
        path = Path(root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
        if not path.is_file():
            raise FileNotFoundError("Windows PowerShell was not found")
        return path
    git = _on_path(("git.exe",))
    homes = [p for p in (git.parent.parent if git else None, git.parent.parent.parent if git else None) if p]
    homes += [Path(os.environ.get(var, "")) / "Git" for var in ("ProgramFiles", "ProgramW6432", "ProgramFiles(x86)")
              if os.environ.get(var)]
    for home in homes:
        candidate = home / "bin" / "bash.exe"
        if candidate.is_file():
            return candidate
    raise FileNotFoundError("Git's bash was not found (WSL's bash is not used); use shell=powershell")


def argv(shell: str, command: str) -> tuple[list[str], dict[str, str] | None]:
    """The program and arguments to run, and the environment when it is not the server's own."""
    path = str(shell_path(shell))
    if shell == "powershell":
        if len(command) > MAX_PS_COMMAND:
            raise ValueError(f"a PowerShell command is at most {MAX_PS_COMMAND:,} characters; put a longer one in a "
                             f"script file")
        return ([path, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", PS_WRAPPER],
                {**os.environ, COMMAND_ENV: command})
    return [path, "-c", command], None


@dataclass
class Outcome:
    exit_code: int | None
    seconds: float
    output: str
    timed_out: bool = False
    dropped: int = 0  # bytes not kept from the middle of a very long output


class _Capture:
    def __init__(self) -> None:
        self.head = bytearray()
        self.tail = bytearray()
        self.dropped = 0

    def add(self, chunk: bytes) -> None:
        half = CAPTURE_BYTES // 2
        room = half - len(self.head)
        if room > 0:
            self.head += chunk[:room]
            chunk = chunk[room:]
        if chunk:
            self.tail += chunk
            if len(self.tail) > half:
                extra = len(self.tail) - half
                self.dropped += extra
                del self.tail[:extra]

    def text(self) -> str:
        """The output as text. Kept whole, start and end are decoded as one, so a character split between them
        stays whole; with a middle dropped, each side is cut at a character's edge first."""
        if not self.dropped:
            return (bytes(self.head) + bytes(self.tail)).decode("utf-8", errors="replace")
        head = _whole_characters_end(bytes(self.head)).decode("utf-8", errors="replace")
        tail = _whole_characters_start(bytes(self.tail)).decode("utf-8", errors="replace")
        return f"{head}\n[{self.dropped:,} bytes of output were not kept here]\n{tail}"


def _whole_characters_end(data: bytes) -> bytes:
    """`data` without a UTF-8 character cut short at its end."""
    for back in range(1, min(4, len(data)) + 1):
        byte = data[-back]
        if byte < 0x80:
            return data
        if byte >= 0xC0:  # the lead byte of the last character: whole when all its bytes are there
            need = 2 if byte < 0xE0 else 3 if byte < 0xF0 else 4
            return data if back >= need else data[:-back]
    return data


def _whole_characters_start(data: bytes) -> bytes:
    """`data` without the end of a UTF-8 character whose start was dropped."""
    skip = 0
    while skip < min(3, len(data)) and 0x80 <= data[skip] < 0xC0:
        skip += 1
    return data[skip:]


async def run(command: str, shell: str, timeout: int, cwd: Path) -> Outcome:
    """Run `command`; on timeout or cancel, stop it and everything it started. Raises FileNotFoundError when the
    shell is missing."""
    args, env = argv(shell, command)
    started = time.monotonic()
    capture = _Capture()
    proc, managed = await spawn_managed_process(
        *args, cwd=str(cwd), stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT, timeout=30, env=env,
    )

    async def read() -> None:
        assert proc.stdout is not None
        while True:
            chunk = await proc.stdout.read(65536)
            if not chunk:
                return
            capture.add(chunk)

    timed_out = False
    try:
        await run_managed_process_io(proc, managed, read_stdout=read, timeout=timeout)
    except asyncio.TimeoutError:
        timed_out = True
    except BaseException:
        with anyio.CancelScope(shield=True):  # a cancel must not cut the clean-up short
            await _stop(managed)
        raise
    if timed_out:
        with anyio.CancelScope(shield=True):
            await _stop(managed)
    seconds = time.monotonic() - started
    output = capture.text().replace("\r\n", "\n")
    return Outcome(None if timed_out else proc.returncode, seconds, output, timed_out, capture.dropped)


async def _stop(managed: ManagedProcess) -> None:
    try:
        await managed.terminate()
    except Exception:  # noqa: BLE001 - the synchronous kill below is the last word
        managed.terminate_sync()

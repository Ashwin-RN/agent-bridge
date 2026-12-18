# Installs abc and agent-bridge as a uv tool, on Python 3.12, with the package versions the project is tested with
# (constraints.txt of the same ref). Needs git on PATH. For Windows PowerShell 5.1 and PowerShell 7:
#
#   irm https://raw.githubusercontent.com/Ashwin-RN/agent-bridge/main/install.ps1 | iex
#   $env:ABC_INSTALL_REF = '<tag>'; irm https://raw.githubusercontent.com/Ashwin-RN/agent-bridge/main/install.ps1 | iex
#
# Under iex a failed install sets $LASTEXITCODE and leaves the shell open, so `powershell -Command "irm ... | iex"`
# itself exits 0. For automation, end the command with the code:
#
#   irm https://raw.githubusercontent.com/Ashwin-RN/agent-bridge/main/install.ps1 | iex; exit $LASTEXITCODE
#
# Options, or the environment variables in brackets (the piped one-liner takes only those; to give options to it, run
# & ([scriptblock]::Create((irm .../install.ps1))) -Force):
#   -Ref REF           branch, tag or commit to install [ABC_INSTALL_REF]; default main
#   -Source SOURCE     a Git URL on GitHub, or a local folder (its committed code at REF, and its constraints.txt)
#                      [ABC_INSTALL_SOURCE]; default https://github.com/Ashwin-RN/agent-bridge
#   -NoConnect         do not ask whether to connect the bridge to the agent CLIs
#   -Force             replace an abc or agent-bridge in uv's tool folder that this install did not put there
#   -NoModifyPath      do not add uv's tool folder to your user PATH; say how to add it instead
#
# To update, close abc and every agent window that runs the bridge, then run it again: a running bridge holds files
# in uv's tool folder, and the update then fails half way (run it again with -Force once they are closed).
# To uninstall, remove the bridge from each agent CLI (claude mcp remove agent-bridge, codex mcp remove agent-bridge,
# agy mcp remove agent-bridge; docs/install.md, Uninstall), then: uv tool uninstall agent-bridge
#
# For tests only: ABC_INSTALL_UV_INSTALLER, when set, is the PowerShell command run in place of uv's official
# installer, so tests never fetch it. Leave it unset.
#
# The whole script is one script block, so under iex it leaves no functions or variables behind and does not change
# the caller's $Ref or $Source. An unknown option, or one given without its value, stops it with exit code 2.

try {
& {
param(
    [string]$Ref,
    [string]$Source,
    [switch]$NoConnect,
    [switch]$Force,
    [switch]$NoModifyPath
)

function Stop-AbcInstall([string]$Message, [int]$Code = 1) {
    $err = New-Object System.Exception $Message
    $err.Data['AbcInstallCode'] = $Code
    throw $err
}

function Invoke-AbcNative([scriptblock]$Command) {
    # A native command (uv, uv's installer, agent-bridge, abc) runs under 'Continue' and is judged by $LASTEXITCODE:
    # under 'Stop', Windows PowerShell 5.1 turns its stderr into a terminating error when the session's output is
    # redirected (.\install.ps1 *> log).
    $ErrorActionPreference = 'Continue'
    & $Command
}

function Find-AbcUv {
    $found = Get-Command uv -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($found) { return $found.Source }
    # Where uv's installer puts it: UV_INSTALL_DIR, else the user executable folder (XDG_BIN_HOME,
    # XDG_DATA_HOME\..\bin, ~\.local\bin); ~\.cargo\bin for older installs. It may not be on PATH in this shell yet.
    $dirs = @()
    if ($env:UV_INSTALL_DIR) { $dirs += $env:UV_INSTALL_DIR; $dirs += (Join-Path $env:UV_INSTALL_DIR 'bin') }
    if ($env:XDG_BIN_HOME) { $dirs += $env:XDG_BIN_HOME }
    if ($env:XDG_DATA_HOME) { $dirs += (Join-Path $env:XDG_DATA_HOME '..\bin') }
    if ($env:USERPROFILE) { $dirs += (Join-Path $env:USERPROFILE '.local\bin') }
    if ($env:CARGO_HOME) { $dirs += (Join-Path $env:CARGO_HOME 'bin') }
    elseif ($env:USERPROFILE) { $dirs += (Join-Path $env:USERPROFILE '.cargo\bin') }
    foreach ($dir in $dirs) {
        $found = Get-Command (Join-Path $dir 'uv') -CommandType Application -ErrorAction SilentlyContinue |
            Select-Object -First 1
        if ($found) { return $found.Source }
    }
    return $null
}

function ConvertTo-AbcPathKey([string]$Dir) {
    # A folder as PATH compares it on Windows: without case, / as \, no doubled or trailing \ (a \\server share kept).
    $dir = $Dir.Trim().Trim('"') -replace '/', '\'
    $lead = ''
    if ($dir.StartsWith('\\')) { $lead = '\\'; $dir = $dir.Substring(2) }
    $dir = $lead + ($dir -replace '\\{2,}', '\')
    return $dir.TrimEnd('\').ToLowerInvariant()
}

function Install-Abc([hashtable]$Result, [string]$Ref, [string]$Source, [bool]$NoConnect, [bool]$Force, [bool]$NoModifyPath) {
    # Sets $Result.Code: 0 when the install worked, else the failing step's exit code.
    $ErrorActionPreference = 'Stop'
    $ProgressPreference = 'SilentlyContinue'
    $repoUrl = 'https://github.com/Ashwin-RN/agent-bridge'
    $installerUrl = 'https://astral.sh/uv/install.ps1'
    $tempConstraints = $null
    try {
        # PowerShell 7 elsewhere than Windows: install.sh is the script there.
        if ($null -ne $IsWindows -and -not $IsWindows) {
            Stop-AbcInstall "install.ps1 is for Windows; on macOS or Linux run install.sh: curl -LsSf https://raw.githubusercontent.com/Ashwin-RN/agent-bridge/main/install.sh | sh"
        }
        if ($env:ABC_INSTALL_UV_INSTALLER) {
            Write-Host "==> ABC_INSTALL_UV_INSTALLER is set (a test hook): if uv is missing, this runs in place of uv's installer: $($env:ABC_INSTALL_UV_INSTALLER)"
        }
        if (-not $Ref) { $Ref = $env:ABC_INSTALL_REF }
        if (-not $Ref) { $Ref = 'main' }
        if ($Ref.StartsWith('-')) { Stop-AbcInstall "the ref $Ref starts with -: give a branch, tag or commit" 2 }
        if (-not $Source) { $Source = $env:ABC_INSTALL_SOURCE }
        if (-not $Source) { $Source = $repoUrl }

        # The source: a URL (anything with ://, never taken for a folder), a folder, or a GitHub URL made plain
        # (no trailing /, no .git).
        $folder = $null
        if ($Source -match '://') {
            if ($Source -notmatch '^https://github\.com/(.+)$') {
                Stop-AbcInstall "the tested versions (constraints.txt) can only be fetched from a GitHub URL; for another Git host, clone it and give the folder with -Source"
            }
            $repo = $Matches[1].TrimEnd('/')
            if ($repo.EndsWith('.git')) { $repo = $repo.Substring(0, $repo.Length - 4) }
        } elseif (Test-Path -LiteralPath $Source -PathType Container) {
            $folder = (Resolve-Path -LiteralPath $Source).ProviderPath.TrimEnd('\')
        } elseif ($Source -match '^[/.~]|^[A-Za-z]:|\\') {
            Stop-AbcInstall "no folder $Source"
        } else {
            Stop-AbcInstall "the tested versions (constraints.txt) can only be fetched from a GitHub URL; for another Git host, clone it and give the folder with -Source"
        }
        # Git: uv needs it to install from a Git source, and a folder's constraints.txt is read with it.
        if (-not (Get-Command git -CommandType Application -ErrorAction SilentlyContinue)) {
            Stop-AbcInstall "git was not found on PATH: install Git (https://git-scm.com/downloads), then run this again; uv needs it to install from a Git source"
        }

        # 1. uv
        $uv = Find-AbcUv
        if ($uv) {
            Write-Host "==> uv: $uv"
        } else {
            # uv's installer adds uv to the user PATH itself unless UV_NO_MODIFY_PATH is set; -NoModifyPath sets it.
            if ($NoModifyPath -or $env:UV_NO_MODIFY_PATH) {
                Write-Host "==> uv not found: installing it with uv's official installer ($installerUrl), told to leave your PATH alone (UV_NO_MODIFY_PATH=1)"
            } else {
                Write-Host "==> uv not found: installing it with uv's official installer ($installerUrl), which adds uv to your user PATH"
            }
            $installer = $env:ABC_INSTALL_UV_INSTALLER
            if (-not $installer) { $installer = "irm $installerUrl | iex" }
            $shell = (Get-Process -Id $PID).Path
            $encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($installer))
            $callersNoModify = $env:UV_NO_MODIFY_PATH
            if ($NoModifyPath) { $env:UV_NO_MODIFY_PATH = '1' }
            try {
                Invoke-AbcNative { & $shell -NoProfile -ExecutionPolicy Bypass -EncodedCommand $encoded }
            } finally {
                $env:UV_NO_MODIFY_PATH = $callersNoModify
            }
            if ($LASTEXITCODE -ne 0) { Stop-AbcInstall "uv's installer failed (exit $LASTEXITCODE)" $LASTEXITCODE }
            $uv = Find-AbcUv
            if (-not $uv) { Stop-AbcInstall "uv's installer ran, but uv was not found: open a new terminal and run this again" }
            Write-Host "==> uv: $uv"
        }
        # uv tool install takes -c from uv 0.5.6. A version that cannot be read is left to uv.
        $version = @(Invoke-AbcNative { & $uv --version }) -join "`n"
        if ($version -match '(?m)^uv (\d+)\.(\d+)\.(\d+)') {
            $have = [version]"$($Matches[1]).$($Matches[2]).$($Matches[3])"
            if ($have -lt [version]'0.5.6') {
                Stop-AbcInstall "uv $have is older than 0.5.6, which this install needs: run uv self update, then run this again"
            }
        }

        # 2. The tested versions of the same ref, and the source to install from.
        if ($folder) {
            # REF's own constraints.txt as committed, not the copy in the folder, into a temp file.
            $tempConstraints = [IO.Path]::GetTempFileName()
            $constraints = $tempConstraints
            $said = @(Invoke-AbcNative { & git -C $folder rev-parse --git-dir 2>&1 } | ForEach-Object { "$_".Trim() } |
                Where-Object { $_ })
            if ($LASTEXITCODE -ne 0) {
                Stop-AbcInstall "$Source is not a Git repository git can read (git: $($said | Select-Object -First 1)): give the folder of a clone"
            }
            $null = Invoke-AbcNative { & git -C $folder rev-parse --verify --quiet "${Ref}^{commit}" 2>$null }
            if ($LASTEXITCODE -ne 0) { Stop-AbcInstall "$Source has no branch, tag or commit $Ref" }
            $lines = @(Invoke-AbcNative { & git -C $folder show "${Ref}:constraints.txt" 2>$null })
            if ($LASTEXITCODE -ne 0) {
                Stop-AbcInstall "$Source has no constraints.txt at $Ref (git show ${Ref}:constraints.txt failed)"
            }
            if (-not ($lines | Where-Object { "$_".Trim() })) { Stop-AbcInstall "constraints.txt of $Ref in $Source is empty" }
            [IO.File]::WriteAllLines($constraints, [string[]]$lines, (New-Object Text.UTF8Encoding $false))
            # A file URI: each part of the path percent-encoded (a space, %, #, ? and all else outside RFC 3986's
            # unreserved characters), the drive letter's colon and a \\server share's slashes kept. Windows
            # PowerShell's EscapeDataString leaves !'()* as they are; they are encoded too, as PowerShell 7 does.
            $urlPath = @(($folder -replace '\\', '/').Split('/') | ForEach-Object {
                [Uri]::EscapeDataString($_) -replace '%3A', ':' -replace '!', '%21' -replace "'", '%27' -replace '\(', '%28' -replace '\)', '%29' -replace '\*', '%2A'
            }) -join '/'
            if ($urlPath.StartsWith('//')) { $specSource = "git+file:$urlPath" } else { $specSource = "git+file:///$urlPath" }
            Write-Host "==> Tested versions: constraints.txt of $Ref in $folder"
        } else {
            $rawUrl = "https://raw.githubusercontent.com/$repo/$Ref/constraints.txt"
            $tempConstraints = [IO.Path]::GetTempFileName()
            $constraints = $tempConstraints
            # TLS 1.2 for the download only: the caller's setting is put back (under iex it is the caller's session).
            $callersProtocol = [Net.ServicePointManager]::SecurityProtocol
            try {
                try {
                    [Net.ServicePointManager]::SecurityProtocol = $callersProtocol -bor [Net.SecurityProtocolType]::Tls12
                } catch { }
                Invoke-WebRequest -UseBasicParsing -Uri $rawUrl -OutFile $constraints
            } catch {
                Stop-AbcInstall "could not download the tested versions from ${rawUrl}: $($_.Exception.Message)"
            } finally {
                [Net.ServicePointManager]::SecurityProtocol = $callersProtocol
            }
            if (-not ([IO.File]::ReadAllText($constraints).Trim())) { Stop-AbcInstall "the tested versions downloaded from $rawUrl are empty" }
            $specSource = "git+https://github.com/$repo"
            Write-Host "==> Tested versions: $rawUrl"
        }

        # 3. uv's tool folder. An abc or agent-bridge there that uv does not list as agent-bridge's is not replaced
        # unless -Force says so. All of uv's output first: Select-Object -First on the live pipeline can stop uv early
        # and fail it.
        $binLines = @(Invoke-AbcNative { & $uv tool dir --bin } | Where-Object { $_ -and "$_".Trim() })
        if ($LASTEXITCODE -ne 0) { Stop-AbcInstall "uv tool dir --bin failed (exit $LASTEXITCODE)" }
        if ($binLines.Count -eq 0) { Stop-AbcInstall "uv tool dir --bin gave no folder" }
        if ($binLines.Count -gt 1) { Stop-AbcInstall "uv tool dir --bin gave $($binLines.Count) lines, not one folder" }
        $bin = "$($binLines[0])".Trim().TrimEnd('\')
        $abc = Join-Path $bin 'abc'
        $agentBridge = Join-Path $bin 'agent-bridge'
        $listed = @(Invoke-AbcNative { & $uv tool list 2>$null })
        $ours = @()
        if ($LASTEXITCODE -eq 0) {
            $tool = $null
            foreach ($line in $listed) {
                $line = "$line".TrimEnd()
                if ($line -match '^- (\S+)') {
                    if ($tool -eq 'agent-bridge') { $ours += ($Matches[1] -replace '\.exe$', '') }
                } elseif ($line -match '^(\S+)') {
                    $tool = $Matches[1]
                }
            }
        }
        $others = @(foreach ($name in 'abc', 'agent-bridge') {
            $file = Join-Path $bin "$name.exe"
            if ((Test-Path -LiteralPath $file) -and ($ours -notcontains $name)) { $file }
        })
        if ($others.Count -gt 0) {
            if ($Force) {
                Write-Host "==> Replacing $($others -join ' and ') (-Force)"
            } else {
                Stop-AbcInstall "$($others -join ' and ') is not from this install (uv tool list does not name it for agent-bridge): remove it, or run this again with -Force to replace it"
            }
        }

        # 4. Install.
        $spec = "agent-bridge[chat] @ $specSource@$Ref"
        Write-Host "==> Installing $spec on Python 3.12"
        Invoke-AbcNative { & $uv tool install --python 3.12 --force -c $constraints $spec }
        if ($LASTEXITCODE -ne 0) { Stop-AbcInstall "uv tool install failed (exit $LASTEXITCODE). If uv says access is denied, a running abc or bridge holds the tool folder: close abc and every agent window, then run this again with -Force (piped: & ([scriptblock]::Create((irm https://raw.githubusercontent.com/Ashwin-RN/agent-bridge/main/install.ps1))) -Force)" $LASTEXITCODE }

        # 5. PATH. abc is called by its full path for the rest of the run.
        $key = ConvertTo-AbcPathKey $bin
        $onPath = @($env:PATH -split ';' | Where-Object { $_ -and $_.Trim() } |
            ForEach-Object { ConvertTo-AbcPathKey $_ }) -contains $key
        $later = "& '$agentBridge' install (or agent-bridge install in a new terminal)"
        if ($onPath) {
            $later = 'agent-bridge install'
            $start = 'Done. Start it with'
        } elseif ($NoModifyPath) {
            Write-Host "==> $bin is not on your PATH, and -NoModifyPath leaves it so: add it to your user PATH yourself (or run uv tool update-shell), then open a new terminal"
            $start = "Done. Once $bin is on your PATH, start it in a new terminal with"
        } else {
            Write-Host "==> Adding $bin to your user PATH (uv tool update-shell)"
            Invoke-AbcNative { & $uv tool update-shell }
            if ($LASTEXITCODE -eq 0) {
                $start = 'Done. In a new terminal, start it with'
            } else {
                Write-Host "    uv tool update-shell failed (exit $LASTEXITCODE): add $bin to your user PATH by hand"
                $start = "Done. Once $bin is on your PATH, start it in a new terminal with"
            }
        }

        # 6. Connect the bridge to the agent CLIs.
        $question = 'Connect the bridge to your agent CLIs (Claude Code, Codex, agy) now? It shows every change and asks before writing. [y/N]'
        if ($NoConnect) {
            Write-Host "==> Not connecting the bridge to your agent CLIs (-NoConnect). To do it later: $later"
        } elseif ([Console]::IsInputRedirected) {
            Write-Host "==> No terminal to ask on: to connect the bridge to your agent CLIs, run: $later"
        } elseif ([Console]::IsOutputRedirected) {
            Write-Host "==> Output goes to a file or a pipe, where you would not see the changes agent-bridge install shows before it asks: to connect the bridge to your agent CLIs, run: $later"
        } else {
            $answer = $null
            try { $answer = Read-Host $question } catch { $answer = $null }
            if ($answer -and $answer.Trim() -match '^(y|yes)$') {
                # Started on the console itself, so its changes and questions show there even when this session's
                # output is redirected (.\install.ps1 *> log).
                $found = Get-Command $agentBridge -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
                if (-not $found) {
                    Write-Host "    agent-bridge was not found at ${agentBridge}: run it later with: $later"
                } else {
                    $child = Start-Process -FilePath $found.Source -ArgumentList 'install' -NoNewWindow -PassThru
                    $null = $child.Handle
                    $child.WaitForExit()
                    if ($child.ExitCode -ne 0) { Write-Host "    agent-bridge install ended with exit $($child.ExitCode): run it again with: $later" }
                }
            } else {
                Write-Host "==> Not connected. To do it later: $later"
            }
        }

        # 7. abc's work record (abc recall) and its usage counts (/usage) are off until abc migrate --apply makes their
        # files. abc migrate lists what is pending and changes nothing: the question is asked only when something is.
        $records = 'on'
        $listed = @(Invoke-AbcNative { & $abc migrate } | ForEach-Object { "$_" })
        $migrateCode = $LASTEXITCODE
        if ($migrateCode -ne 0) {
            $records = 'unknown'
        } elseif ($listed -match '^Pending for ') {
            $records = 'off'
            if ([Console]::IsInputRedirected) {
                Write-Host "==> No terminal to ask whether to turn on abc's work record and usage counts, so they stay off."
            } else {
                $answer = $null
                try { $answer = Read-Host "Turn on abc's work record (abc recall) and usage counts (/usage) now? It makes their files in abc's state folder. [y/N]" } catch { $answer = $null }
                if ($answer -and $answer.Trim() -match '^(y|yes)$') {
                    Invoke-AbcNative { & $abc migrate --apply }
                    if ($LASTEXITCODE -eq 0) { $records = 'on' }
                }
            }
        }

        # 8. Check. Its rows say what is missing; the install itself worked.
        Write-Host '==> abc doctor (checks your setup; writes nothing itself)'
        Invoke-AbcNative { & $abc doctor }
        $doctorCode = $LASTEXITCODE
        Write-Host "${start}: abc (Claude Code) or abc --orchestrator codex|nvidia|agy."
        if ($records -eq 'off') {
            Write-Host "abc's work record (abc recall) and usage counts (/usage) are off: abc migrate --apply turns them on."
        } elseif ($records -eq 'unknown') {
            Write-Host "abc migrate ended with exit ${migrateCode}, so it is not known whether abc's work record (abc recall) and usage counts (/usage) are on: abc migrate tells, and abc migrate --apply turns them on."
        }
        Write-Host "To update, close abc and every agent window, then run this script again. To uninstall, remove the bridge from each agent CLI (claude mcp remove agent-bridge, codex mcp remove agent-bridge, agy mcp remove agent-bridge), then: uv tool uninstall agent-bridge"
        if ($doctorCode -ne 0) { Write-Host "abc doctor reported a failure above: abc may not start until you do what its To fix lines say." }
        $Result.Code = 0
    } catch {
        $code = $_.Exception.Data['AbcInstallCode']
        if ($null -eq $code) { $code = 1 }
        [Console]::Error.WriteLine("install.ps1: $($_.Exception.Message)")
        $Result.Code = [int]$code
    } finally {
        if ($tempConstraints) { Remove-Item -LiteralPath $tempConstraints -Force -ErrorAction SilentlyContinue }
    }
}

# Called bare, not captured, so uv, agent-bridge and abc write straight to the console and can ask on it; the exit code
# comes back in $result.
$result = @{ Code = 1 }
if ($args.Count -gt 0) {
    # A script block takes words it has no parameter for into $args: a mistyped option would be ignored.
    [Console]::Error.WriteLine("install.ps1: unknown argument $($args -join ' ') (the options are -Ref REF, -Source SOURCE, -NoConnect, -Force and -NoModifyPath)")
    $result.Code = 2
} else {
    Install-Abc -Result $result -Ref $Ref -Source $Source -NoConnect $NoConnect.IsPresent -Force $Force.IsPresent -NoModifyPath $NoModifyPath.IsPresent
}
# Run from a file, exit with the code. Under iex there is no file, and exit would close the window.
if ($MyInvocation.MyCommand.ScriptBlock.File) { exit $result.Code } else { $global:LASTEXITCODE = $result.Code }
} @args
} catch {
    # An option the parameters cannot take (-Ref with no value, say) fails before the block runs.
    [Console]::Error.WriteLine("install.ps1: $($_.Exception.Message) (the options are -Ref REF, -Source SOURCE, -NoConnect, -Force and -NoModifyPath)")
    if ({ }.File) { exit 2 } else { $global:LASTEXITCODE = 2 }
}

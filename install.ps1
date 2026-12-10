# Installs abc and agent-bridge as a uv tool, on Python 3.12, with the package versions the project is tested with
# (constraints.txt of the same ref). For Windows PowerShell 5.1 and PowerShell 7:
#
#   irm https://raw.githubusercontent.com/Ashwin-RN/agent-bridge/main/install.ps1 | iex
#   $env:ABC_INSTALL_REF = 'v0.2.0'; irm https://raw.githubusercontent.com/Ashwin-RN/agent-bridge/main/install.ps1 | iex
#
# Options, or the environment variables in brackets (the piped one-liner takes only those):
#   -Ref REF           branch, tag or commit to install [ABC_INSTALL_REF]; default main
#   -Source SOURCE     a Git URL on GitHub, or a local folder (its committed code at REF, and its constraints.txt)
#                      [ABC_INSTALL_SOURCE]; default https://github.com/Ashwin-RN/agent-bridge
#   -NoConnect         do not ask whether to connect the bridge to the agent CLIs
#
# Run it again to update. To uninstall: uv tool uninstall agent-bridge
#
# For tests only: ABC_INSTALL_UV_INSTALLER, when set, is the PowerShell command run in place of uv's official
# installer, so tests never fetch it. Leave it unset.

param(
    [string]$Ref,
    [string]$Source,
    [switch]$NoConnect
)

function Stop-AbcInstall([string]$Message, [int]$Code = 1) {
    $err = New-Object System.Exception $Message
    $err.Data['AbcInstallCode'] = $Code
    throw $err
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

function Install-Abc([string]$Ref, [string]$Source, [bool]$NoConnect) {
    # Sets $script:AbcInstallCode: 0 when the install worked, else the failing step's exit code.
    $ErrorActionPreference = 'Stop'
    $ProgressPreference = 'SilentlyContinue'
    $repoUrl = 'https://github.com/Ashwin-RN/agent-bridge'
    $installerUrl = 'https://astral.sh/uv/install.ps1'
    $tempConstraints = $null
    try {
        if (-not $Ref) { $Ref = $env:ABC_INSTALL_REF }
        if (-not $Ref) { $Ref = 'main' }
        if (-not $Source) { $Source = $env:ABC_INSTALL_SOURCE }
        if (-not $Source) { $Source = $repoUrl }

        # 1. uv
        $uv = Find-AbcUv
        if ($uv) {
            Write-Host "==> uv: $uv"
        } else {
            Write-Host "==> uv not found: installing it with uv's official installer ($installerUrl)"
            $installer = $env:ABC_INSTALL_UV_INSTALLER
            if (-not $installer) { $installer = "irm $installerUrl | iex" }
            $shell = (Get-Process -Id $PID).Path
            $encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($installer))
            & $shell -NoProfile -ExecutionPolicy Bypass -EncodedCommand $encoded
            if ($LASTEXITCODE -ne 0) { Stop-AbcInstall "uv's installer failed (exit $LASTEXITCODE)" $LASTEXITCODE }
            $uv = Find-AbcUv
            if (-not $uv) { Stop-AbcInstall "uv's installer ran, but uv was not found: open a new terminal and run this again" }
            Write-Host "==> uv: $uv"
        }

        # 2. The tested versions of the same ref, and the source to install from.
        if (Test-Path -LiteralPath $Source -PathType Container) {
            $folder = (Resolve-Path -LiteralPath $Source).ProviderPath.TrimEnd('\')
            $constraints = Join-Path $folder 'constraints.txt'
            if (-not (Test-Path -LiteralPath $constraints -PathType Leaf)) { Stop-AbcInstall "$Source has no constraints.txt" }
            $urlPath = ($folder -replace '\\', '/') -replace '%', '%25' -replace ' ', '%20'
            if ($urlPath.StartsWith('//')) { $specSource = "git+file:$urlPath" } else { $specSource = "git+file:///$urlPath" }
            Write-Host "==> Tested versions: $constraints"
        } else {
            if ($Source -notmatch '^https://github\.com/(.+)$') {
                Stop-AbcInstall "the tested versions (constraints.txt) can only be fetched from a GitHub URL; for another Git host, clone it and give the folder with -Source"
            }
            $repo = $Matches[1].TrimEnd('/')
            if ($repo.EndsWith('.git')) { $repo = $repo.Substring(0, $repo.Length - 4) }
            $rawUrl = "https://raw.githubusercontent.com/$repo/$Ref/constraints.txt"
            $tempConstraints = [IO.Path]::GetTempFileName()
            $constraints = $tempConstraints
            try {
                [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
            } catch { }
            try {
                Invoke-WebRequest -UseBasicParsing -Uri $rawUrl -OutFile $constraints
            } catch {
                Stop-AbcInstall "could not download the tested versions from ${rawUrl}: $($_.Exception.Message)"
            }
            $specSource = "git+$Source"
            Write-Host "==> Tested versions: $rawUrl"
        }

        # 3. Install.
        $spec = "agent-bridge[chat] @ $specSource@$Ref"
        Write-Host "==> Installing $spec on Python 3.12"
        & $uv tool install --python 3.12 --force -c $constraints $spec
        if ($LASTEXITCODE -ne 0) { Stop-AbcInstall "uv tool install failed (exit $LASTEXITCODE)" $LASTEXITCODE }

        # 4. PATH. abc is called by its full path for the rest of the run.
        # All of its output first: Select-Object -First on the live pipeline can stop uv early and fail it.
        $binLines = @(& $uv tool dir --bin)
        if ($LASTEXITCODE -ne 0) { Stop-AbcInstall "uv tool dir --bin failed (exit $LASTEXITCODE)" }
        $bin = $binLines | Where-Object { $_ -and $_.Trim() } | Select-Object -First 1
        if (-not $bin) { Stop-AbcInstall "uv tool dir --bin gave no folder" }
        $bin = $bin.Trim().TrimEnd('\')
        $abc = Join-Path $bin 'abc'
        $agentBridge = Join-Path $bin 'agent-bridge'
        $onPath = @($env:PATH -split ';' | Where-Object { $_ } | ForEach-Object { $_.Trim().TrimEnd('\') }) -contains $bin
        if ($onPath) {
            $later = 'agent-bridge install'
            $start = 'Done. Start it with'
        } else {
            Write-Host "==> $bin is not on PATH: running uv tool update-shell; open a new terminal to use abc"
            & $uv tool update-shell
            if ($LASTEXITCODE -ne 0) { Write-Host "    uv tool update-shell failed: add $bin to PATH yourself" }
            $later = "& '$agentBridge' install (or agent-bridge install in a new terminal)"
            $start = 'Done. In a new terminal, start it with'
        }

        # 5. Connect the bridge to the agent CLIs.
        $question = 'Connect the bridge to your agent CLIs (Claude Code, Codex, agy) now? It shows every change and asks before writing. [y/N]'
        if ($NoConnect) {
            Write-Host "==> Not connecting the bridge to your agent CLIs (-NoConnect). To do it later: $later"
        } elseif ([Console]::IsInputRedirected) {
            Write-Host "==> No terminal to ask on: to connect the bridge to your agent CLIs, run: $later"
        } else {
            $answer = $null
            try { $answer = Read-Host $question } catch { $answer = $null }
            if ($answer -and $answer.Trim() -match '^(y|yes)$') {
                & $agentBridge install
                if ($LASTEXITCODE -ne 0) { Write-Host "    agent-bridge install ended with exit ${LASTEXITCODE}: run it again with: $later" }
            } else {
                Write-Host "==> Not connected. To do it later: $later"
            }
        }

        # 6. Check. Its rows say what is missing; the install itself worked.
        Write-Host '==> abc doctor'
        & $abc doctor
        Write-Host "${start}: abc (Claude Code) or abc --orchestrator codex|nvidia|agy. To update, run this script again; to uninstall: uv tool uninstall agent-bridge"
        $script:AbcInstallCode = 0
    } catch {
        $code = $_.Exception.Data['AbcInstallCode']
        if ($null -eq $code) { $code = 1 }
        [Console]::Error.WriteLine("install.ps1: $($_.Exception.Message)")
        $script:AbcInstallCode = [int]$code
    } finally {
        if ($tempConstraints) { Remove-Item -LiteralPath $tempConstraints -Force -ErrorAction SilentlyContinue }
    }
}

# Called bare, not captured, so uv, agent-bridge and abc write straight to the console and can ask on it; the exit code
# comes back in AbcInstallCode.
$script:AbcInstallCode = 1
Install-Abc -Ref $Ref -Source $Source -NoConnect $NoConnect.IsPresent
# Under `irm | iex` there is no script file, and exit would close the window.
if ($PSCommandPath) { exit $script:AbcInstallCode } else { $global:LASTEXITCODE = $script:AbcInstallCode }

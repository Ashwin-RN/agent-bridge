# Install, update and uninstall

The one-line install below gives you abc and the bridge together, and is all that most people need. The sections after it are for the bridge alone, from a clone or by hand. How to use abc is in [abc's manual](abc.md).

## Install abc with one line

On Windows, in PowerShell 5.1 or 7:

```
irm https://raw.githubusercontent.com/Ashwin-RN/agent-bridge/main/install.ps1 | iex
```

On macOS, Linux or Git Bash:

```
curl -LsSf https://raw.githubusercontent.com/Ashwin-RN/agent-bridge/main/install.sh | sh
```

On macOS and Linux this has not been run on a real machine yet, and abc's window does not come with the install there: `abc -p` and the bridge do.

It needs Git on your PATH: uv installs from a Git source, and a local folder's `constraints.txt` is read with Git. Without Git it stops with one line.

install.ps1 is for Windows; under PowerShell 7 on macOS or Linux it stops and points to install.sh. The script installs uv with uv's official installer if it is missing, which adds uv to your PATH itself (with `-NoModifyPath`/`--no-modify-path` it is told not to, with `UV_NO_MODIFY_PATH=1`); a uv older than 0.5.6 (which cannot take the tested versions) stops it with one line saying to run `uv self update`. It then installs agent-bridge and abc as a uv tool on Python 3.12, with the package versions the project is tested with (`constraints.txt` of the same ref), and no admin rights. If uv's tool folder already holds an `abc` or `agent-bridge` that is not this tool's own (`uv tool list` does not name it for agent-bridge), it stops before installing and names the file: remove it, or run again with `-Force`/`--force` to replace it; an update of your own install goes ahead. If uv's tool folder is not on your PATH, it says it is adding the folder to your user PATH and runs `uv tool update-shell`; you open a new terminal before you use `abc`, and if that fails it says to add the folder by hand. Next it asks once whether to connect the bridge to your agent CLIs now: yes runs `agent-bridge install`, which shows every change and asks before it writes each file. Under `curl | sh` it asks on the terminal (`/dev/tty`), since its input is the script itself. When the script's output goes to a file or a pipe, the question and everything `agent-bridge install` shows go to the terminal (install.sh) or the console (install.ps1, where a session redirect such as `*> log` does not catch them); install.ps1 run with its stdout redirected, or install.sh with no terminal to write to, skips the step with one line saying how to run it later, so you never answer without seeing the changes. With no terminal to ask on (in CI, say) it prints the command to run later instead. Then it asks whether to turn on abc's [work record](abc.md#abcs-work-record-and-abc-recall) and [usage counts](abc.md#abcs-record-tracing-and-abc-migrate). Yes makes their files in the state folder; Enter alone means no, and `abc migrate --apply` turns them on later. Last it runs `abc doctor`, which checks your setup and writes nothing itself; its rows say what is missing, and the script exits with 0 when the install worked, whatever doctor says. When doctor reports a failure, the script's last line says so: abc may not start until you do what doctor's To fix lines say.

| Option | Environment variable | What it does |
|---|---|---|
| `-Ref REF`, `--ref REF` | `ABC_INSTALL_REF` | The branch, tag or commit to install. The default is `main`. A ref that starts with `-` is refused |
| `-Source SOURCE`, `--source SOURCE` | `ABC_INSTALL_SOURCE` | A GitHub URL (a fork, say), or a local folder that is a Git repository: its committed code at the ref, with the `constraints.txt` committed at that ref (read with `git show`, not the copy in the folder; a folder that is not a repository, a ref it does not have, or an empty `constraints.txt` stops it with one line). A space, `#`, `%` or `?` in the folder's path is percent-encoded in the file URL uv is given, so it stays part of the path. Anything with `://` is taken as a URL, never as a folder. The default is this repository |
| `-NoConnect`, `--no-connect` | | Do not ask to connect the bridge |
| `-Force`, `--force` | | Replace an `abc` or `agent-bridge` in uv's tool folder that this install did not put there |
| `-NoModifyPath`, `--no-modify-path` | | Leave PATH alone: when uv's tool folder is not on it, say how to add it, and tell uv's installer (when uv is missing) not to add uv either |

The piped one-liners take the environment variables (`$env:ABC_INSTALL_REF = '<tag>'` before `irm`), and sh takes options after `sh -s --`, as in `curl -LsSf .../install.sh | sh -s -- --ref <tag>`. To give options to the PowerShell one, run it as a script block: `& ([scriptblock]::Create((irm .../install.ps1))) -Force`. An unknown option to install.ps1, or one given without its value, stops it with one line and exit code 2, without closing the window.

Under `iex` a failed install sets `$LASTEXITCODE` and leaves PowerShell open, so `powershell -Command "irm .../install.ps1 | iex"` itself exits with 0 even when the install failed. In automation (a CI step, a script that checks the result), end the command with the code:

```
irm https://raw.githubusercontent.com/Ashwin-RN/agent-bridge/main/install.ps1 | iex; exit $LASTEXITCODE
```

To update, close abc and every agent window that runs the bridge (Claude Code, Codex, agy), then run the one-liner again. A bridge still running holds files in uv's tool folder: on Windows the update then fails (uv says access is denied) and leaves the tool half removed, so `abc` no longer starts, and the next run stops because `uv tool list` no longer names the files. Close them all, then run it again with `-Force` or `--force`, which puts it back: `& ([scriptblock]::Create((irm https://raw.githubusercontent.com/Ashwin-RN/agent-bridge/main/install.ps1))) -Force` in PowerShell, `curl -LsSf https://raw.githubusercontent.com/Ashwin-RN/agent-bridge/main/install.sh | sh -s -- --force` in sh. To uninstall, remove the bridge from your CLIs as [Uninstall](#uninstall) says, then run `uv tool uninstall agent-bridge`.

## The bridge alone, from a clone: `agent-bridge install`

Clone the repository, install dependencies, and run the installer:

```
git clone https://github.com/Ashwin-RN/agent-bridge.git
cd agent-bridge
uv sync
uv run agent-bridge install
```

What `agent-bridge install` does:

- Detects host CLIs on the machine (a binary on `PATH`, or a host folder or config file; launcher shims such as VS Code's `copilot-shim` do not count on their own).
- Registers directly through a previewed file edit (it never invokes the host's `mcp add` command).
- Shows a unified diff for each file it would change and asks before writing.
- Saves an exclusive timestamped backup (`<file>.bak-<UTC timestamp>`, preserving permissions/ACLs) before changing an existing file, and writes atomically through a temp file in the same folder after checking the original has not changed.
- Merges keys without overwriting: preserves an existing `env` object on the server entry and keeps any higher tool-call timeout already configured. A second run changes nothing.
- Refuses symlinked configs, non-regular files, unverified config paths, and JSON it would alter (comments, trailing commas, duplicate keys, non-finite numbers, or numbers that change on round trip), printing a snippet to paste by hand instead.
- Shows Windows batch launchers (`.cmd`, `.bat`) and VS Code user registration as commands for you to run manually instead of executing them.
- Warns before prompting if the bridge interpreter path sits in a throwaway location (`uvx` cache, linked Git worktree, or temporary folder).

Useful options:

| Option | What it does |
|---|---|
| `--print` | Show the diffs and commands without writing anything |
| `--host NAME` | Set up named hosts only (repeatable). Default: offer each host found on the machine |
| `--scope user\|project` | Write user config (every project, the default) or project config. With `project`, nothing under your home folder is written: a tool-call limit or approval rule that lives in a user-level file is printed as a snippet |
| `--project DIR` | Project folder for `--scope project` (default: current folder) |
| `--command CMD` | Command that starts the bridge (default: this Python with `-m agent_bridge`) |
| `--yes`, `-y` | Accept every change without asking |
| `--approve` | Also pre-approve the bridge's tools on hosts that do not need it for headless runs |
| `--no-status-line` | Do not offer the status line |
| `--no-skill` | Do not offer the two skills |
| `--no-instructions` | Do not print the suggested lines for the global instructions file |

After installing, restart each host or reconnect `agent-bridge` in it. For a new or changed API key, restart the host process so it picks up the environment.

Run `agent-bridge doctor` (or `uv run agent-bridge doctor`) to verify the setup. It only reads: it checks backend CLIs and minimum versions (`agy` 1.5.7+, `claude` 2.1.259+; Windows `.cmd`/`.bat` launchers are printed to run manually rather than executed), each detected host's registration, command path, tool-call time limit, headless approval rule and `bridge-usage`/`bridge-routing` skills, the state folder and `bridge.db`, and whether `AGENT_BRIDGE_PARENT_JOB` is set. Pass `--json` for JSON output, and `--state-dir PATH` to check another state folder.

### What `install` writes for Claude Code, Codex and Antigravity

For Claude Code, Codex and Antigravity, the config path, format and registration command are verified from real configurations on a machine (`run` in `hosts.py`). The tool-call limit, approval and status-line keys come from each vendor's documentation (`docs`), and the skills path is verified by `run` on Claude Code and Antigravity and by `docs` on Codex.

| Host | Registration file | Tool-call limit | Approval | Status line (user scope) | Skills (`bridge-usage`, `bridge-routing`) |
|---|---|---|---|---|---|
| Claude Code (`claude-code`) | `mcpServers.agent-bridge` in `~/.claude.json` (`<project>/.mcp.json` for project scope) | None written (`env.MCP_TOOL_TIMEOUT` in `~/.claude/settings.json` defaults to 100,000 s) | With `--approve` only: adds `"mcp__agent-bridge"` to `permissions.allow` in `~/.claude/settings.json` | Sets `statusLine` in `~/.claude/settings.json` (`refreshInterval: 2`); if one is already set, keeps it and prints the line to add to your script | `~/.claude/skills/<skill>/SKILL.md` (`<project>/.claude/skills/...`) |
| Codex (`codex`) | `[mcp_servers.agent-bridge]` in `~/.codex/config.toml` (honours `CODEX_HOME`; project scope `<project>/.codex/config.toml`, read only when trusted) | `tool_timeout_sec = 600` (default 60 s; higher value kept) | By default: `default_tools_approval_mode = "approve"` | None | `~/.agents/skills/<skill>/SKILL.md` (`<project>/.agents/skills/...`) |
| Antigravity (`antigravity`) | `mcpServers.agent-bridge` in `~/.gemini/config/mcp_config.json` (`<project>/.agents/mcp_config.json` for project scope) | `"timeoutSeconds": 600` (default 180 s; higher value kept) | By default: adds `"mcp(agent-bridge/*)"` to `permissions.allow` in `~/.gemini/antigravity-cli/settings.json` | Sets `statusLine` in `~/.gemini/antigravity-cli/settings.json`; if one is already set, keeps it and prints the line to add to your script | `~/.gemini/config/skills/<skill>/SKILL.md` (`<project>/.agents/skills/...`) |

## Registration by hand

The command is the same everywhere: the Python inside the repo's `.venv`, with the arguments `-m agent_bridge`, over stdio. Use the full path. Below, `<python>` stands for `C:\path\to\agent-bridge\.venv\Scripts\python.exe` on Windows and `/path/to/agent-bridge/.venv/bin/python` on macOS and Linux. After the one-line install there is no clone: there it is `agent-bridge\Scripts\python.exe` (`agent-bridge/bin/python`) in the folder that `uv tool dir` prints.

### Claude Code

```
claude mcp add --scope user agent-bridge -- <python> -m agent_bridge
```

`--scope user` makes it available in every project. `--scope project` keeps it to one repository. Then restart Claude Code, or run `/mcp` inside it and reconnect `agent-bridge`.

### Codex

```
codex mcp add agent-bridge -- <python> -m agent_bridge
```

Then open `~/.codex/config.toml` and add two lines to the entry that command wrote:

```toml
[mcp_servers.agent-bridge]
command = "<python>"
args = ["-m", "agent_bridge"]
tool_timeout_sec = 600                    # Codex stops a tool call after 60 seconds otherwise
default_tools_approval_mode = "approve"   # needed for `codex exec`; optional in the interactive CLI
```

- `tool_timeout_sec`: a waiting `run` or `jobs` call often takes longer than Codex's 60 second default.
- `default_tools_approval_mode`: in the interactive CLI, Codex asks before each tool that changes something, and you can answer. In `codex exec` nobody can, and tools not marked read-only fail with "MCP tool call requires approval" (see [verification log](verification-log.md#codex-headless-approval)). `"approve"` lets them through without asking.

### Antigravity (`agy` CLI, the app and the IDE)

```
agy mcp add agent-bridge -- <python> -m agent_bridge
```

The `--` is needed because `-m` starts with a dash. That command sets no timeout, so afterwards add `"timeoutSeconds": 600` to the entry, or write the whole entry yourself in `~/.gemini/config/mcp_config.json` (every project) or `<project>/.agents/mcp_config.json` (one project):

```json
{
  "mcpServers": {
    "agent-bridge": {
      "command": "<python>",
      "args": ["-m", "agent_bridge"],
      "timeoutSeconds": 600
    }
  }
}
```

Antigravity asks before each MCP tool call until you allow it. To allow the bridge's tools once and for all, add `"mcp(agent-bridge/*)"` to `permissions.allow` in `~/.gemini/antigravity-cli/settings.json`. A headless `agy -p` run cannot ask, so it needs that rule.

### Claude desktop app (chats and Projects)

The bridge works in the Claude desktop app on the machine where it's installed, both in ordinary chats and inside Projects. Chats on claude.ai in a browser or in the mobile apps can't start it, because it's a local program that runs the CLIs on your own computer.

`agent-bridge install` doesn't set up the desktop app, so register it by hand. This setup is written from the app's documentation and hasn't been tested yet.

1. **Do Setup first.** Clone the repository, run `uv sync`, and install at least one backend CLI, as in the [README](../README.md#setup). Sign in for subscription jobs or set up a key for [hosted API jobs](backends-and-models.md#api-key-backends).

2. **Open the config file.** In the app, go to **Settings → Developer → Edit Config**. That opens `claude_desktop_config.json`, which by default lives in `%APPDATA%\Claude\` on Windows and `~/Library/Application Support/Claude/` on macOS.

3. **Add the bridge**, keeping any servers already in the file:

   ```json
   {
     "mcpServers": {
       "agent-bridge": {
         "command": "<python>",
         "args": ["-m", "agent_bridge"]
       }
     }
   }
   ```

   On Windows, double every backslash in the path, for example `"C:\\path\\to\\agent-bridge\\.venv\\Scripts\\python.exe"`. If the app can't find a backend CLI that works in your terminal, add an `"env"` block with its full path, such as `"AGENT_BRIDGE_CODEX_BIN"` (see [internals](internals.md) for the full list).

4. **Quit the app completely and reopen it.** Closing the window isn't enough, so quit it from the system tray or the menu bar.

5. **Check it.** In a new chat, `agent-bridge` should be listed among your connectors (the **+** menu, under **Connectors**). Ask Claude "Which agent-bridge backends are ready?" and check you get a list back. Try once in a Project as well if you plan to use one.

6. **Give Claude a few house rules.** Paste these lines into a Project's instructions, or into your profile preferences to cover every chat:

   ```
   agent-bridge runs tasks on the other coding CLIs on this computer.
   - Always pass the repository folder as an absolute cwd when starting a job.
   - When run returns a receipt, keep following its next call with jobs until the job has finished, then give me the reply.
   - Default to read-only. Ask me before any job with mode="edit".
   ```

   The lines in [`skills/host-instructions.md`](../skills/host-instructions.md) are written for coding CLIs that can load the routing skill, so they don't fit the app as they are.

How it behaves in the app:

- **Name the folder.** A chat has no working folder of its own, so say which repository the job is about ("review the changes in `C:\code\my-app`"). Without one, the job runs in whatever folder the bridge started in.
- **Claude checks back on long jobs.** The app stops a tool call that runs too long. The bridge recognises the app and keeps each wait to 230 seconds, under the app's fixed limit of 240 seconds per tool call. A long job takes several check-ins. It keeps running in between, as long as the app stays open. If Claude stops checking, ask it to collect the job. To confirm the bridge recognised the app, ask for `backends`: `host` should read `claude-desktop`.
- **Approvals.** The app may ask before each tool call until you allow the bridge's tools.
- **If the tools don't appear,** check `mcp.log` and `mcp-server-agent-bridge.log` in `%APPDATA%\Claude\logs\` on Windows or `~/Library/Logs/Claude/` on macOS. Some Windows installs keep the config and logs in a different folder, so if your edits seem to have no effect, look for another copy of `claude_desktop_config.json`.

### Any other MCP client

Point it at the same command over stdio. Give tool calls a timeout of several minutes if the client has one.

Open a new chat in the host after registering. A host that was already running keeps its old tool list until it reconnects.

Register the bridge in each host you use. By default, the registrations share 1 database, so a job started in one host shows up in `jobs` from another.

## Hosted API environment

The bridge reads the key from its process environment. Set the key and endpoint
settings before starting the host. For OS commands and forwarding by host, see
[Set up the key](backends-and-models.md#set-up-the-key). If a desktop launcher skips your
shell profile, start the host from a terminal that has the variables or set them
in its launch environment.

`doctor` checks the shared `codex` binary. To check the key, call `backends` from
the host and look for `key_present: true` on `nvidia` or `openrouter`. To see
which of their models answer, call `backends(refresh_models=True)`.

## Other hosts

`src/agent_bridge/hosts.py` also holds entries for twelve other hosts. None of these twelve has been tested end-to-end on a real machine. Each fact in `hosts.py` carries its provenance:

- `run`: read from a real configuration on the author's machine, or from the CLI's own `--help`.
- `docs`: read from the vendor's documentation page (`install` prints a note saying the entry was written from documentation and not tested on this machine).
- `unverified`: neither (`install` does not write a file or key marked `unverified`; it prints a snippet instead).

| Host (`--host`) | Config file (user / project) | Time-limit key | Provenance (from `hosts.py`) |
|---|---|---|---|
| Cursor (`cursor`) | `~/.cursor/mcp.json` / `<project>/.cursor/mcp.json` | None; CLI fixed at 60 s, not raisable (IDE ~60 min) | Config `docs`; timeout `unverified` (staff forum reply, not docs); approval and skills `docs`; detection `run` (launcher and `~/.cursor` found, no MCP file yet) |
| GitHub Copilot CLI (`copilot-cli`) | `~/.copilot/mcp-config.json` / `<project>/.github/mcp.json` | `timeout` (ms; default 30,000, raised to 600,000) | Config, timeout, register, skills `docs`; approval and status line `docs` (snippets printed, not written); detection `run` (VS Code `copilot-shim` excluded) |
| VS Code (GitHub Copilot) (`vscode-copilot`) | `<vscode_user>/mcp.json` / `<project>/.vscode/mcp.json` | None (no timeout key on docs page) | Project config `docs`; user config `unverified` (docs name user `mcp.json` but not its disk path; snippet and `code --add-mcp` printed); timeout, register, skills `docs`; detection `run` |
| Gemini CLI (`gemini-cli`) | `~/.gemini/settings.json` / `<project>/.gemini/settings.json` | `timeout` (ms; default 600,000 = 10 min, no raise needed) | Config, timeout, approval (`trust: true` with `--approve`), skills `docs`; register `unverified` (no documented `--` separator); detection `unverified` |
| OpenCode (`opencode`) | `<xdg_config>/opencode/opencode.json` / `<project>/opencode.json` | `timeout.execution` (ms; default 12 hours, no raise needed) | Config (V2 `mcp.servers` layout), timeout, register, skills `docs`; detection `unverified`. Note: runs MCP tools through Code Mode by default; untested with the bridge |
| Grok Build (`grok`) | `~/.grok/config.toml` / `<project>/.grok/config.toml` | `tool_timeout_sec` (s; default 6000, no raise needed) | Config, timeout, register, skills `docs`; approval and status line `docs` (snippets printed, not written); detection `unverified` |
| Qwen Code (`qwen`) | `~/.qwen/settings.json` / `<project>/.qwen/settings.json` | `timeout` (ms; default 600,000 = 10 min, no raise needed) | Config, timeout, approval (`trust: true` with `--approve`), skills `docs`; register `unverified` (no documented `--` separator); detection `unverified` |
| Kiro (`kiro`) | `~/.kiro/settings/mcp.json` / `<project>/.kiro/settings/mcp.json` | None (its `timeout` key is connection timeout, not tool-call limit) | Config, timeout, approval (`autoApprove: ["*"]` with `--approve`), skills `docs`; detection `unverified` |
| Zed (`zed`) | `<xdg_config>/zed/settings.json` / `<project>/.zed/settings.json` | None verified (`context_server_timeout` defaults to 60 s; per-server unit contradicted) | Project config `docs`; user config `unverified` (Linux path only in docs, macOS disagrees, Windows inferred; snippet printed); timeout, skills, detection `unverified`. Comments in `settings.json` are never rewritten |
| Roo Code (`roo`) | None documented / `<project>/.roo/mcp.json` | `timeout` (s; default 60, raised to 600) | Config `docs` (no documented disk path for global `mcp_settings.json`; user scope prints snippet); timeout, skills `docs`; detection `unverified` |
| Cline (`cline`) | `~/.cline/data/settings/cline_mcp_settings.json` / none | None verified (set in UI; key and default not on official pages) | Config `docs` (Cline CLI file; IDE extension path not documented); timeout `unverified`; register, skills `docs`; detection `unverified` |
| Claude desktop app (`claude-desktop`) | `claude_desktop_config.json`, by hand (see [Claude desktop app](#claude-desktop-app-chats-and-projects)) / none | None; fixed at 240 s | Config `docs` (snippet printed, never written; never detected as installed); timeout `docs` (Anthropic's connector page gives 240 s for claude.ai and Desktop); detection by client name `claude-ai`, `unverified` |

`<vscode_user>` is `%APPDATA%/Code/User` on Windows, `~/Library/Application Support/Code/User` on macOS, and `<xdg_config>/Code/User` on Linux. `<xdg_config>` is `$XDG_CONFIG_HOME` if set, else `~/.config`.

## Install the skills

Two skills ship in `skills/`:

- `bridge-usage`: the quota and usage dashboard.
- `bridge-routing`: which backend and model to pick, and how to brief and collect a job.

`agent-bridge install` offers to install both into each host's skills folder, each as its own confirmed write, unless `--no-skill` is passed. See [Quota and usage](quota-and-usage.md#the-usage-dashboard-skill) for how to run `bridge-usage`.

To install a skill by hand, copy its folder from `skills/` into the skills folder of each host you use. Install `bridge-usage` after updating the bridge: until the bridge in that host has `usage`, the skill says the bridge is out of date and stops.

| Host | Folder for every project | Folder for one project |
|---|---|---|
| Claude Code | `~/.claude/skills/<skill>/` | `<project>/.claude/skills/<skill>/` |
| Codex | `~/.agents/skills/<skill>/` (OpenAI's docs). Codex's own skill installer uses `~/.codex/skills/` | `<project>/.agents/skills/<skill>/` |
| Antigravity | `~/.gemini/config/skills/<skill>/` (the app and the CLI) | `<project>/.agents/skills/<skill>/` |

On Windows, from the cloned folder in PowerShell (example for `bridge-usage`):

```
Copy-Item -Recurse skills\bridge-usage $HOME\.claude\skills\
Copy-Item -Recurse skills\bridge-usage $HOME\.agents\skills\
Copy-Item -Recurse skills\bridge-usage $HOME\.gemini\config\skills\
```

On macOS and Linux:

```
cp -r skills/bridge-usage ~/.claude/skills/
cp -r skills/bridge-usage ~/.agents/skills/
cp -r skills/bridge-usage ~/.gemini/config/skills/
```

Make the parent folder first if it does not exist. A host that was running picks up a new skill in a new chat; in Antigravity, `/skills reload` also works.

## Optional instructions snippet

The server's own instructions already cover the basics of the five tools. The lines in [`skills/host-instructions.md`](../skills/host-instructions.md) add the routing habits: load `bridge-routing` before delegating, read the quota before a fan-out, and how to collect a job.

`agent-bridge install` prints those lines at the end of its run and suggests adding them to your host's global instructions file (`CLAUDE.md` for Claude Code, `AGENTS.md` for Codex and Antigravity). It never edits that file: paste them yourself, and adjust them to your own rules. `--no-instructions` leaves the suggestion out.

## Seeing jobs in the host

Run `agent-bridge status --watch` in a terminal to see jobs across all host windows.

| Host | What it shows |
|---|---|
| Claude Code | MCP task rows for `run` in sessions that support them. The host polls and delivers the reply. The installer offers a status line |
| Codex | Job receipts and replies in chat |
| Antigravity | Job receipts and replies in chat. The installer offers a status line |
| Claude desktop app | Job receipts and replies in chat. See the [desktop setup notes](#claude-desktop-app-chats-and-projects) |
| Other stdio MCP clients | Job receipts and replies in chat. Progress display depends on the client |

For notes on how other hosts draw background work or named wrapper agents, see [docs/hosts-and-backends.md](hosts-and-backends.md).

## Watching a job

`agent-bridge watch` shows what one job's CLI is doing while it runs: the messages it writes, the tools it calls with their input, each command with its exit code and the last lines of its output, the files it edits, errors, and the token usage at the end. It reads the job's stream log in `streams/<job_id>.jsonl` under the state folder, and nothing else. It never opens `bridge.db`.

```
agent-bridge watch                      # the most recently started job
agent-bridge watch codex-1a2b3c4d       # one job, by its job_id
agent-bridge watch codex-1a2b3c4d --raw # the CLI's own output lines, as written
agent-bridge watch --interval 2         # look for new lines every 2 seconds
```

It prints the job's backend, model, label, folder and the first lines of its prompt, then one line per event as it arrives, then the job's final status. It follows the job until it ends or you press Ctrl+C, which stops the watching and leaves the job running.

| Option | What it does |
|---|---|
| `--no-follow` | Print what is logged so far and exit |
| `--prompt` | Print the whole prompt, not only its first lines |
| `--raw` | Print the CLI's raw output lines on stdout; the header and the final status go to stderr |
| `--state-dir PATH` | Read another state folder. The default is `AGENT_BRIDGE_STATE_DIR`, else `~/.agent-bridge` |

It exits with 1 when there is no stream log for the job id given, 3 when the state folder has no stream logs yet, and 4 when the log is removed while it is being read. Claude Code does not report a command's exit code in its stream, and `agy` reports 1 for any failing command, so `watch` shows what the CLI reported.

## Update and uninstall

### Update an existing install

These steps are written so that you can hand them to an agent on the machine: "pull and update agent-bridge as its docs say". Installed with the one-line install? Close abc and every agent window, run the one-liner again (see [Install abc with one line](#install-abc-with-one-line)), and skip step 1; in the steps after it, run `agent-bridge` in place of `uv run agent-bridge`.

1. In the cloned folder:

   ```
   git pull
   uv sync
   ```

2. Run `uv run agent-bridge doctor` to check CLI versions and registrations. Update any CLI below its minimum version. Check sign-in for the subscription backends you use.

3. Check each host's registration still points at this folder: `claude mcp get agent-bridge`, `codex mcp list`, `agy mcp list`. If one is missing or needs updating (such as Codex's `tool_timeout_sec` or the usage skill), run `uv run agent-bridge install` or edit it as in [Registration by hand](#registration-by-hand).

4. Restart every open host window, or reconnect `agent-bridge` in each one (`/mcp` in Claude Code and in `agy`). A running window keeps the old code and its older final-write rules until then. An agent cannot do this step for the chat it is running in: do it yourself, then open a new chat.

5. In the new chat, call `backends` and check that the backends you use are available. Ask the host to run a short read-only job on one of them. For `nvidia` and `openrouter`, also check `key_present: true`.

6. Optional: install or refresh the skills via `uv run agent-bridge install` or [Install the skills](#install-the-skills), and add the short [Optional instructions snippet](#optional-instructions-snippet) to your host's instructions file.

Nothing in `~/.agent-bridge` needs changing on an update. The database is brought up to date by the bridge itself.

### Uninstall

```
claude mcp remove agent-bridge
codex mcp remove agent-bridge
agy mcp remove agent-bridge
```

Run the line for each host you registered it in. Then remove any worktrees you no longer need (`git worktree remove`, from each repository), and delete `~/.agent-bridge`. Then remove the code: for a clone, delete the cloned folder; for the one-line install, run `uv tool uninstall agent-bridge`.

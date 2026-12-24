# Install, update and uninstall

## Install with `agent-bridge install`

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

Run `agent-bridge doctor` (or `uv run agent-bridge doctor`) to verify the setup. It only reads: it checks backend CLIs and minimum versions (`agy` 1.5.7+, `claude` 2.1.259+; Windows `.cmd`/`.bat` launchers are printed to run manually rather than executed), each detected host's registration, command path, tool-call time limit, headless approval rule and `bridge-usage`/`bridge-routing` skills, the state folder and `bridge.db`, and whether `AGENT_BRIDGE_PARENT_JOB` is set. Pass `--json` for JSON output.

### What `install` writes for the three tested hosts

For Claude Code, Codex and Antigravity, the config path, format and registration command are verified from real configurations on a machine (`run` in `hosts.py`). The tool-call limit, approval and status-line keys come from each vendor's documentation (`docs`), and the skills path is verified by `run` on Claude Code and Antigravity and by `docs` on Codex.

| Host | Registration file | Tool-call limit | Approval | Status line (user scope) | Skills (`bridge-usage`, `bridge-routing`) |
|---|---|---|---|---|---|
| Claude Code (`claude-code`) | `mcpServers.agent-bridge` in `~/.claude.json` (`<project>/.mcp.json` for project scope) | None written (`env.MCP_TOOL_TIMEOUT` in `~/.claude/settings.json` defaults to 100,000 s) | With `--approve` only: adds `"mcp__agent-bridge"` to `permissions.allow` in `~/.claude/settings.json` | Sets `statusLine` in `~/.claude/settings.json` (`refreshInterval: 2`); if one is already set, keeps it and prints the line to add to your script | `~/.claude/skills/<skill>/SKILL.md` (`<project>/.claude/skills/...`) |
| Codex (`codex`) | `[mcp_servers.agent-bridge]` in `~/.codex/config.toml` (honours `CODEX_HOME`; project scope `<project>/.codex/config.toml`, read only when trusted) | `tool_timeout_sec = 600` (default 60 s; higher value kept) | By default: `default_tools_approval_mode = "approve"` | None | `~/.agents/skills/<skill>/SKILL.md` (`<project>/.agents/skills/...`) |
| Antigravity (`antigravity`) | `mcpServers.agent-bridge` in `~/.gemini/config/mcp_config.json` (`<project>/.agents/mcp_config.json` for project scope) | `"timeoutSeconds": 600` (default 180 s; higher value kept) | By default: adds `"mcp(agent-bridge/*)"` to `permissions.allow` in `~/.gemini/antigravity-cli/settings.json` | Sets `statusLine` in `~/.gemini/antigravity-cli/settings.json`; if one is already set, keeps it and prints the line to add to your script | `~/.gemini/config/skills/<skill>/SKILL.md` (`<project>/.agents/skills/...`) |

## Registration by hand

The command is the same everywhere: the Python inside the repo's `.venv`, with the arguments `-m agent_bridge`, over stdio. Use the full path. Below, `<python>` stands for `C:\path\to\agent-bridge\.venv\Scripts\python.exe` on Windows and `/path/to/agent-bridge/.venv/bin/python` on macOS and Linux.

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

1. **Do Setup first.** Clone the repository, run `uv sync`, and install at least one backend CLI, as in the [README](../README.md#setup). Sign in for subscription jobs or set up a key for [hosted API jobs](../README.md#hosted-model-apis).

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
[Set up the key](../README.md#set-up-the-key). If a desktop launcher skips your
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
```

It prints the job's backend, model, label, folder and the first lines of its prompt, then one line per event as it arrives, then the job's final status. It follows the job until it ends or you press Ctrl+C, which stops the watching and leaves the job running.

| Option | What it does |
|---|---|
| `--no-follow` | Print what is logged so far and exit |
| `--prompt` | Print the whole prompt, not only its first lines |
| `--raw` | Print the CLI's raw output lines on stdout; the header and the final status go to stderr |
| `--state-dir PATH` | Read another state folder. The default is `AGENT_BRIDGE_STATE_DIR`, else `~/.agent-bridge` |

It exits with 1 when there is no stream log for the job id given, 3 when the state folder has no stream logs yet, and 4 when the log is removed while it is being read. Claude Code does not report a command's exit code in its stream, and `agy` reports 1 for any failing command, so `watch` shows what the CLI reported.

## Chat app

### Install abc with one line

On Windows, in PowerShell 5.1 or 7:

```
irm https://raw.githubusercontent.com/Ashwin-RN/agent-bridge/main/install.ps1 | iex
```

On macOS, Linux or Git Bash:

```
curl -LsSf https://raw.githubusercontent.com/Ashwin-RN/agent-bridge/main/install.sh | sh
```

It needs Git on your PATH: uv installs from a Git source, and a local folder's `constraints.txt` is read with Git. Without Git it stops with one line.

install.ps1 is for Windows; under PowerShell 7 on macOS or Linux it stops and points to install.sh. The script installs uv with uv's official installer if it is missing, which adds uv to your PATH itself (with `-NoModifyPath`/`--no-modify-path` it is told not to, with `UV_NO_MODIFY_PATH=1`); a uv older than 0.5.6 (which cannot take the tested versions) stops it with one line saying to run `uv self update`. It then installs agent-bridge and abc as a uv tool on Python 3.12, with the package versions the project is tested with (`constraints.txt` of the same ref), and no admin rights. If uv's tool folder already holds an `abc` or `agent-bridge` that is not this tool's own (`uv tool list` does not name it for agent-bridge), it stops before installing and names the file: remove it, or run again with `-Force`/`--force` to replace it; an update of your own install goes ahead. If uv's tool folder is not on your PATH, it says it is adding the folder to your user PATH and runs `uv tool update-shell`; you open a new terminal before you use `abc`, and if that fails it says to add the folder by hand. Next it asks once whether to connect the bridge to your agent CLIs now: yes runs `agent-bridge install`, which shows every change and asks before it writes each file. Under `curl | sh` it asks on the terminal (`/dev/tty`), since its input is the script itself. When the script's output goes to a file or a pipe, the question and everything `agent-bridge install` shows go to the terminal (install.sh) or the console (install.ps1, where a session redirect such as `*> log` does not catch them); install.ps1 run with its stdout redirected, or install.sh with no terminal to write to, skips the step with one line saying how to run it later, so you never answer without seeing the changes. With no terminal to ask on (in CI, say) it prints the command to run later instead. Last it runs `abc doctor`, which checks your setup and writes nothing itself; its rows say what is missing, and the script exits with 0 when the install worked, whatever doctor says. When doctor reports a failure, the script's last line says so: abc may not start until you do what doctor's To fix lines say.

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

### abc, the chat app

`abc` is the Agent Base Console: a terminal chat app that talks to an agent through the bridge. The one-line install above installs it with everything it needs. Its window is a program of its own that comes with the install. What else it needs is the optional extra `chat`, so the MCP bridge installs without it. In a clone:

```
uv sync --extra chat
uv run abc
```

As a uv tool without the script:

```
uv tool install --python 3.12 "agent-bridge[chat] @ git+https://github.com/Ashwin-RN/agent-bridge"
```

That takes the newest version of each package abc uses. The script takes the versions the project is tested with instead: `constraints.txt` of the same ref, given to uv with `-c` (`uv tool install` takes it from uv 0.5.6). The package is not on PyPI: install it from Git, never by its name alone. Without the extra, `abc` prints one line saying how to install it and exits with 1.

`abc --demo` (`uv run abc --demo` in a clone) plays a built-in script instead of starting an agent: streaming replies, tool steps, an edit with its diff, a command approval, a plan approval, the slash menu, the model picker and background task rows. It spends no quota. Type anything and press Enter to play the next part of the script.

| Option | What it does |
|---|---|
| `"MESSAGE"` | A message to send as soon as the session is open, as if you typed it. In a reopened session it goes after the earlier conversation is shown. If the session does not start, ends before the message goes, or `-c` finds no session to reopen and a new one opens instead, it stays in the prompt box, unsent |
| `--orchestrator NAME` | The agent to talk to: `claude`, `codex`, `nvidia`, `openrouter` or `agy`. Without it, the default agent saved with `/config`, else `claude` |
| `--model M`, `--effort E` | The model and reasoning effort to start with. Without them, the ones saved for the agent with `/config`, else the agent's own |
| `--mode MODE`, `--permission-mode MODE` | The permission mode to start in (two names for one option). Without it, the one saved for the agent with `/config`, else the agent's own |
| `-c`, `--continue` | Reopen the last session. Where abc sees that the folder has none, a new session starts, one line says so, and a message given with it waits in the prompt box; on Claude Code, when abc cannot tell, Claude Code's own `--continue` decides (see Known limits) |
| `-r ID`, `--resume ID` | Reopen the session with this id. The word right after `-r` is always read as the id, so `abc -r "fix the tests"` looks for a session called that: put a message before `-r`, or after `-r ID`. An empty id is refused |
| `-r` with no id | Pick a saved session of this folder from a list, as `/resume` does (Codex, NVIDIA and agy). On Claude Code the list comes before the session starts, from Claude Code's own saved sessions of this folder (its newest 50, named by their title or first message): Enter starts Claude Code in the one picked, Esc starts a new session, and a session a bridge job is running in is refused with one line. A message given with it is left in the prompt box, unsent, so it never goes to a session you did not choose; to give one after `-r`, put `--` between them: `abc -r -- "fix the tests"`. Where abc has no list of the agent's sessions, one line says so and the session is a new one. `-r` with no id and `-c` together are refused |
| `--dangerously-skip-permissions` | Let the agent act without asking |
| `--chrome` | Let the agent use the browser extension |
| `--claude-with PARTS` | Claude Code only, for this start: put back parts abc leaves out of Claude Code's start, as a comma list of `connectors`, `workflow`, `scheduling`, `findings`, `subagent-adviser`, `skills`; `all` starts Claude Code as it starts by itself, `none` leaves them all out. It takes the place of the `claude_start` setting (see [The small start](#the-small-start-claude-code) below) |
| `--codex-results short\|whole` | Codex only, for this start: `short` saves a big command result outside the conversation and gives the model a short version, `whole` gives it whole. It takes the place of the `codex_results` setting (see [Big results outside the conversation](#big-results-outside-the-conversation-codex) below) |
| `--claude-results short\|whole` | Claude Code only, for this start: the same as `--codex-results`, for Claude Code's shell results. It takes the place of the `claude_results` setting (see [Big results outside the conversation](#big-results-outside-the-conversation-claude-code) below) |
| `--claude-tools on\|off`, `--codex-tools on\|off` | For this start: `on` gives the session abc's tool server (a trial, off by default), `off` sends nothing of it. They take the place of the `claude_tools` and `codex_tools` settings (see [abc's tool server](#abcs-tool-server) below) |
| `--tracing on\|off` | For this start: `off` records nothing new in abc's own record, `on` (the default) records once its table is made. It takes the place of the `tracing` setting (see [abc's record](#abcs-record-tracing-and-abc-migrate) below) |
| `--record on\|off` | For this start: `off` writes nothing new to abc's work record, `on` (the default) writes it once `record.db` is made. It takes the place of the `record` setting (see [abc's work record](#abcs-work-record-and-abc-recall) below) |
| `--carry-on [ID]` | Start a new session that carries on a conversation of abc's work record: its id or one of its sessions' ids, as `abc record` lists them; with no id, the one last used in this folder that has something on record. A word right after `--carry-on` is read as the id, so put the message before it. Claude Code, Codex and agy, in the window and with `-p` (see [Carrying a conversation on](#carrying-a-conversation-on) below) |
| `--record-share on\|off` | For this start: `on` (the default) lets the sub-agents of the conversation look its work record up with `abc recall`, `off` tells no sub-agent and gives a sub-agent's `abc recall` nothing. It takes the place of the `record_share` setting (see [abc's work record](#abcs-work-record-and-abc-recall) below) |
| `--fresh-start on\|off\|warm` | Claude Code only, for this start: `on` (the default) lets abc start a long conversation's session again from a short handover after a gap of an hour or more, `warm` also in a long conversation with no gap, `off` never does. It takes the place of the `fresh_start` setting (see [The fresh start](#the-fresh-start-claude-code) below) |
| `--demo` | Play the built-in script |
| `-p`, `--print` | No screen: send the message, wait for the run to end, print the agent's answer and exit (see Print mode below). On Claude Code and agy the agent acts without asking unless `--mode` is given; Codex and NVIDIA start in `workspace`, as abc does |
| `--output-format text\|json` | With `-p`: the answer as text (the default), or one JSON object |
| `--verbose` | With `-p`: one line on stderr for each step: a command as `$ command`, a tool call by its name, a file edit by its path, a task's start and end, a notice, the end of a turn |
| `-v`, `--version` | Print abc's version and exit |

### Settings and /config

abc keeps its own settings in `chat/config.json` in the bridge's state folder (`~/.agent-bridge/chat/config.json`, or under `AGENT_BRIDGE_STATE_DIR`). `/config` on the screen changes them; you do not need to edit the file. `/status` names the file.

- **What is saved.** The default agent, for each agent the model, the effort and the permission mode it starts with, vim mode, the theme, the scene and the working strip. The file can also hold `claude_start`, `codex_results`, `claude_results`, `claude_tools`, `codex_tools`, `tracing`, `record`, `fresh_start` and `record_share`, which `/config` has no row for (see [The small start](#the-small-start-claude-code) and [Big results outside the conversation](#big-results-outside-the-conversation-codex) below).
- **The order.** Each start value comes from its flag first, then from the settings file, then from the agent's own default. A flag always wins and is never saved. The saved model and effort are for a new session: abc does not apply them to one that is reopened (`--resume ID`, `--continue`, or one picked with `-r`), which opens as the agent reopens it, as with `/resume` (Codex goes on with the model and effort the session had). The saved mode still counts, since the mode belongs to the window.
- **`/config`.** It opens a list with one row per setting and its saved value: `Default agent`, then `Model`, `Effort` and `Permission mode` for the agent of this window, then `Vim mode`, `Theme`, `Scene` and `Working strip`. Enter on a row shows its choices; Enter on a choice saves it and goes back to the list. `No saved default` removes the saved value. Esc goes back one level, then closes the list. Another agent's saved values are changed in a window of that agent. It works while the agent works.
- **When it counts.** The theme, the scene, the strip and vim mode change the window at once; the rest counts from the next start. `/model`, `/effort` and `/mode` change the running session.
- **A mode that asks nothing is never saved.** `/config` does not offer `bypassPermissions` on Claude Code or `full-access` on Codex and NVIDIA. If the file holds one anyway, abc leaves it out with one line. Use `--dangerously-skip-permissions` for one start. The same goes for those names in another case or punctuation (`BYPASSPERMISSIONS`, `full_access`), and a saved mode with a space or any character that is not part of a plain id is left out as a value abc cannot read. For agy, whose modes are the ones its session lists, only `default`, `accept-edits`, `auto` and `plan` are saved or started from the file: any other mode saved for agy is left out with one line, and is still there with `--mode` or in the window. Saving a model also removes a saved effort that model does not have, with one line.
- **A saved value the agent refuses.** If the session does not start with saved values, abc starts it once more without them, and one line names what was left out. A message given on the command line goes to that second start; one given with `-r` stays in the prompt box, unsent, as it does on the first. Claude Code and Codex start a session with a model they do not have and refuse the first turn; agy starts on its own model and says so. Either way one line says the model, effort or mode came from the settings file. A saved mode the agent refuses once the session is open works as a typed `--mode` does (agy holds messages until you pick a mode).
- **An agent you chose that does not start.** When you chose the agent (`--orchestrator`, the saved default agent, a pick in the model picker) or the start is tied to it (`-r`, `-c`, `--carry-on`, a typed `--model`, `--effort` or `--mode`), abc does not start another agent by itself. In the window the failure is shown and the model picker opens on the other agents: a pick starts that agent and model, Esc stays. With `-p`, abc prints the problem, for a saved default agent one line naming it and the settings file, and one line naming the other agents and `--orchestrator NAME`, and exits 1.
- **abc's own default that does not start.** With no `--orchestrator`, no default agent saved and nothing tying the start to Claude Code, abc starts the next best agent: the others ranked as the bridge ranks models for a job (a build job of normal size, by the public scores and what is left of each plan), those it ranks none of after them, and an agent set up to bill by use never. One line says which agent did not start and why, which one abc started instead and why, and that `/model` picks another. A message given on the command line waits in the prompt box, unsent. If that agent fails too, abc goes on down the list; when none starts the window says so, and `abc -p` says it on the terminal and exits 1. The agent started takes its own saved model, effort and mode, not those of the one that failed.
- **A file abc cannot read.** abc starts with its own defaults and says once what it left out, on the terminal and on the screen. The file is not changed until you save a setting. If the whole file could not be read, abc keeps it as `config.json.bad` and writes a new one. If the file cannot be written, the setting holds for that window only.
- **Two windows.** A save changes only the one setting, so a setting another window saved stays, also when both save at the same moment (a save holds `config.json.lock` beside the file for as long as it takes).
- **The reopen line.** When a default agent is saved, the line printed at exit always names the agent with `--orchestrator`.

### The small start (Claude Code)

A Claude Code session starts with about 49,000 tokens that are sent again with every call (measured on Claude Code 2.1.346). Two parts of them are large and rarely used, so abc starts Claude Code without them:

- **The claude.ai connectors** (`connectors`): the account's connectors, such as Gmail, Drive, Calendar, Firecrawl and Claude Docs. About 15,500 tokens. abc sets `ENABLE_CLAUDEAI_MCP_SERVERS=false` for Claude Code. Your local MCP servers and a project's `.mcp.json` servers stay on. If your own environment already sets `ENABLE_CLAUDEAI_MCP_SERVERS`, your value is used and abc does not set it.
- **Three groups of built-in tools**, each one part: `workflow` (the `Workflow` tool, about 8,600 tokens), `scheduling` (`ScheduleWakeup`, `CronCreate`, `CronDelete` and `CronList`, about 1,700) and `findings` (`ReportFindings`, the code-review findings, about 900). abc names them in `--disallowedTools`, which takes a tool out of what the model is given.

Its list of skills is made smaller too (`skills`; see [Skills](#skills-abc-skill)). Everything else Claude Code loads stays as it is: its own system prompt, every other tool, `CLAUDE.md` and hooks. Codex, agy and NVIDIA start as before, and so do the bridge's own Claude jobs.

abc also asks sub-agents not to use the adviser (`subagent-adviser`). When you set an adviser (`advisorModel`), Claude Code gives it to every sub-agent too, and has no switch to take it from sub-agents only. So each sub-agent, of every type and also when it is resumed, is given one line at its start: do the task yourself, and do not consult the advisor tool unless the task asks for it. abc gives it through a `SubagentStart` hook that it registers with Claude Code at the start of the session; nothing is written to a settings file, and the main conversation gets nothing. It is an instruction to the model, not a guarantee: a sub-agent can still consult the adviser. Sub-agents are started as before. Claude Code runs no such hook for its built-in `web-fetch` sub-agent.

To put a part back, for every start, add `claude_start` to the settings file with that part set to `true` (`"subagent-adviser": true` leaves sub-agents the adviser as Claude Code gives it):

```json
{"claude_start": {"connectors": true, "scheduling": true}}
```

`"all": true` starts Claude Code as it starts by itself. A part set to `false`, or not there, stays out. A value that is not `true` or `false` is left out with one line, and the part stays out. For one start, `--claude-with connectors,scheduling` (or `subagent-adviser`, `all`, or `none`) does the same, on the screen and with `-p`; when it is given, the setting is not used. A change applies from the next start of a Claude Code session: a session that is running keeps what it started with.

### Big results outside the conversation (Codex)

Each call to the model sends the whole conversation again, so a big command result is paid for on every later call. In the Codex sessions abc starts (on the screen and with `-p`), a shell command's result of more than 4,000 characters is saved to a file, and the model gets a short version in its place: the first and the last part of the output, cut at line ends, about 2,000 characters in all, with one line between them saying how many characters and lines were left out, the full path of the file that holds the whole output, and that the file can be searched or read in part. The short version starts by saying the command ran and its output was shortened, and that if the result is marked as failed (Codex can show a replaced result so), the shortening is why.

abc does this with a Codex hook (`PostToolUse`, shell commands only) that it gives Codex at the start of each session; it runs `<abc's python> -I -m agent_bridge.chat.big_results` (on Windows, a path with a space or other such character as `& "<path>" -I -m ...`, since Codex runs hooks through PowerShell). If the path has a character no form can pass safely (on Windows `"`, `` ` ``, `$` or `%`; anywhere a line end), abc starts Codex without the hook and says so in one line. What is left whole:

- a result of 4,000 characters or fewer;
- what `abc page` gives: it keeps itself short (a page of up to about 7,500 characters whole, of a longer one the passages that answer), so several questions asked in one command all come through;
- a command that prints a file, anywhere in it: `Get-Content`, `gc`, `type`, `cat`, `head`, `tail`, `nl`, `bat`, `sed`, `awk` given a file, `git show REV:PATH`, `xargs cat`, `Get-Content` given paths by a pipe, also after `;`, `&&`, `|` or a line end, inside `( )`, `$( )` or `{ }`, or inside `bash -lc` or `powershell -Command`; since a model cannot safely edit a file part of which it never saw. When abc cannot tell, it leaves the result whole. A reader given no file (`git log | head -n 400`, `... | sed -n '1,400p'`) only filters another command's output, and that output is shortened. A file read by a program's own code (`python -c "open(...)"`, `[IO.File]::ReadAllText`) is not seen, and is shortened;
- `abc agent read`, the answer of a job: abc has cut it to size itself (the first 8,000 characters; up to 60,000 with `--full`).
- an MCP tool's result: only shell commands are handled;
- anything the hook cannot read or write: it never loses a result or stops the work.

Codex does not tell the hook whether the command failed, so a failed command's big output is shortened too; its start and its end, where errors usually are, are kept.

The whole outputs are in the bridge's state folder, under `results/<Codex session id>/` (`~/.agent-bridge/results/`, or under `AGENT_BRIDGE_STATE_DIR`), as UTF-8 text, never outside the state folder: if a folder on the way is a link that leads out of it, nothing is written and the result goes whole. A result is kept for 30 days, then deleted when a window of abc opens. `results/counts.jsonl` gets one line per result the hook sees: the time, the session id, the tool, how many characters the result had and how many were sent, and whether it was shortened, or why not. It holds no output and no command.

**Trust the hook once.** Codex runs a hook only after you have trusted it in its own `/hooks` screen, and abc never trusts it for you or tells Codex to skip the check. While it is not trusted, each Codex session abc starts says so in one line (with `-p`, on stderr), with the command to run: `codex -c "hooks.PostToolUse=..."` with abc's hook, then `/hooks` in Codex, trust abc's `PostToolUse` hook, and quit. Codex keeps the trust against the hook's exact text; if abc is installed somewhere else, the hook's command changes and the line comes back.

To turn it off for every start, add `"codex_results": "whole"` to the settings file; `"short"` is the default. For one start, `--codex-results whole` (or `short`) does the same, on the screen and with `-p`; when it is given, the setting is not used. NVIDIA's route runs without the hook.

### Big results outside the conversation (Claude Code)

The same as on Codex, for the Claude Code sessions abc starts: a `Bash` or `PowerShell` result of more than 4,000 characters is saved and the model gets its first and last part with one line between them. abc registers the hook (`PostToolUse`) on its own connection to Claude Code and answers it itself, so there is nothing to trust and nothing is written to Claude Code's settings. stdout and stderr are kept as one text, stderr after a `[stderr]` line, so the end that is shown carries the end of stderr. The same results are left whole (a small result, a command that prints a file, anything the hook cannot read or write), and also a failed command, which Claude Code gives a hook of its own that abc does not register, and a command that was interrupted or sent to the background. The whole outputs are under `results/<results id>/` (see below), named by Claude Code's tool use id; `results/counts.jsonl` gets the same line as on Codex.

To turn it off for every start, add `"claude_results": "whole"` to the settings file; `"short"` is the default, and `claude_start`'s `"all": true` turns it off too unless `claude_results` says otherwise. For one start, `--claude-results whole` (or `short`).

### abc's tool server

abc's own MCP server, `abc-tools`, is a trial and is **off by default** on both routes: a session gets nothing of it (no server, no approval, none of its files), and the notes on shortened results name the saved file. Shortening big results does not need it and stays on. To try it, set `"claude_tools": "on"` or `"codex_tools": "on"` in abc's settings file, or start with `--claude-tools on` or `--codex-tools on` for one start. The rest of this section is about a session that has it on.

With it on, each Claude Code or Codex session abc starts gets the server for that session only: on Claude Code as `--mcp-config` on its command line (beside your own servers), on Codex in the configuration of each thread abc opens. abc never runs `claude mcp add` or `codex mcp add` for it and never writes a CLI's config file. It can offer two tools that only look: `inspect` (just the lines, matches or symbols of project files the model asks for) and `recall` (an exact part of a result abc saved earlier, such as the lines a shortened command result left out). What it offers, with the server on, is approved in advance by full name (`mcp__abc-tools__inspect` and `mcp__abc-tools__recall` on Claude Code, with your own `--allowedTools` kept beside them), in every mode; nothing else is approved, and a tool abc does not offer is not there at all. On Claude Code the tools are loaded at the start (about 650 tokens), not found through ToolSearch first. With `recall` there, the line a shortened result leaves names the `recall` call that brings back the exact lines left out, on Claude Code and on Codex; otherwise, the file.

Your own rules come first. `abc -p` starts Claude Code with its permission checks skipped unless you give a mode, so nothing would ask before a tool runs: abc therefore offers a tool only where it is sure your Claude Code settings let it run, and otherwise does not offer it at all.

- **Read rules.** `inspect` never reads what you deny to Claude Code's own `Read` tool. At each start abc reads, and never writes, the `permissions.deny` and `permissions.ask` rules of every settings file Claude Code applies to that session: the managed settings (`managed-settings.json` and `managed-settings.d/*.json` in `C:\Program Files\ClaudeCode`, `/Library/Application Support/ClaudeCode` or `/etc/claude-code`, the `SOFTWARE\Policies\ClaudeCode` registry value on Windows, and the copy of server-managed settings in `~/.claude/remote-settings.json`), your user `settings.json` (in `CLAUDE_CONFIG_DIR`, else `~/.claude`), the project's `.claude/settings.json` and `.claude/settings.local.json`, any `--settings` you give, and `--disallowedTools`. Each `Read(...)` rule is turned into absolute paths by Claude Code's own rules ([permissions](https://code.claude.com/docs/en/permissions)): `//path` from the root of the drive, `~/path` from your home, `/path` from the settings file's own folder (the project for project settings, `~/.claude` for user settings, the file's folder for `--settings`), and `path` or `./path` from the session's folder and each added folder, a bare name or `dir/**` at any depth. A bare `Read` (or `Read(*)`) denies everything. abc uses only rules it can turn into paths exactly: made of letters, digits, `*`, `?`, `**` and plain path characters, with one of those anchors. A rule with `[`, `]`, `{`, `}`, a `\`, a `!`, a `:` (as in `C:/x`), a space at either end, a `.` or `..` folder, or any other character is one abc cannot follow (below). The paths go to the server in a file of the launch (below), and `inspect` refuses whatever they match.
- **When a rule cannot be followed.** If one of those files exists but cannot be read or is not JSON, or a rule cannot be turned into a path exactly (as above, or a managed `/path` rule, which has no documented folder), `inspect` is not offered in that session at all; `recall` still is. abc never reads a policy file through a network or device path (`\\host\share`, `//host/share`, `\\?\...`): a `.git` file or its `commondir`, a `--settings` path or `CLAUDE_CONFIG_DIR` that names one counts as a file that cannot be read, an added folder (`--add-dir`, `additionalDirectories`) that is one as a rule that cannot be followed, and a `CODEX_HOME` that names one means Codex gets no server. The session says so in one line, `abc's inspect tool is not offered in this session: <why>, so abc could not be sure it would refuse everything your Claude Code permission rules deny.`, at the start (with `-p`, on stderr) and in `abc doctor` for the folder it runs in.
- **Rules about the tools.** A deny or ask rule that names `mcp__abc-tools__inspect`, `mcp__abc-tools__recall`, `mcp__abc-tools` or a pattern that matches them (`mcp__*`, `*`) means that tool is not offered, so your rule holds in every mode: `abc's recall tool is not offered in this session: your Claude Code permission rules deny or ask about it, and your rule holds.` (or `inspect`). With neither tool left, the session gets no server: `abc's tool server is not given to this session: your Claude Code permission rules, or what abc could not resolve of them, leave it no tool to offer.`
- **Rules changed during a session.** Claude Code reloads its settings while it runs, so abc reads the same rules again before each turn and gives the server the new ones; the server reads them at each call. `inspect` then refuses what the new rules deny. When they can no longer be followed, `inspect` refuses every read, and a tool they now name refuses every call, each until the rules read before a later turn allow it again; each says so when it starts: `abc's inspect tool now refuses every read in this session: <why>, ...` or `abc's <tool> tool now refuses every call in this session: your Claude Code permission rules now deny or ask about it.` A tool not offered at the start is not added later.
- **What `recall` reads.** Only abc's own saved copies of command results the model was already shown in this conversation: the files under `results/<results id>/` in abc's state folder (below), never your project's files, nor another conversation's. A deny rule that covers those files (for example `Read(~/.agent-bridge/results/**)` or `Read(//**/*.txt)`; a bare `Read(**/*.txt)` covers only the session's folders) makes `recall` refuse them and leave them out of its list. Rules abc cannot follow do not take `recall` away, since it reads none of your files.
- **Credential stores.** Whatever your rules say, `inspect` never shows a file that usually holds secrets: besides `.env`, keys, `.ssh` and the like, the credential stores of the CLIs abc drives and their like: Codex's `auth.json` and `.codex/config.toml`, Claude Code's `.claude.json` and `.credentials.json`, Gemini's `oauth_creds.json`, `google_accounts.json` and token files, `gh`'s and GitHub CLI's `hosts.yml`, gcloud's databases and key files (`.db` and `.json` files directly in a `gcloud` folder, and anything under `legacy_credentials`), and any file named `auth.json`, `oauth*.json`, `*token.json` or `*tokens.json`, also when the session starts inside one of those folders. Source files such as `auth.py` or `token.go`, and `tokenizer.json`, are read as usual. Claude Code's own `Read` can open such a file if it is needed.
- **Your own server lists.** When your arguments give Claude Code `--mcp-config` or `--strict-mcp-config`, when a server named `abc-tools` is already configured (`~/.claude.json`, its entry for the project, a `.mcp.json` in the folder or above it, managed `managedMcpServers`), or when a managed `managed-mcp.json` exists (Claude Code then refuses `--mcp-config` and would not start), abc gives the session neither its server nor any approval, and says `abc's tool server is not given to this session: <why>.` Nothing after a `--` in your arguments is read as a flag.
- **Codex.** Codex has no per-path read rules to carry over: what it may read is set by its sandbox, which does not cover a server's own reads, so the server's deny file is empty there and `inspect` reads what the project's folder holds, credential stores aside. A server named `abc-tools` in your Codex config (`config.toml` in `CODEX_HOME` or `~/.codex`, a project's `.codex/config.toml`, or a `-c` you or abc's own start-up give) means abc sends none, with the same line; and when Codex refuses a thread for abc's entry, the thread is opened again without it, with that line.

The results id. The server and the hooks keep and read results under the id of the conversation the window shows. abc keeps it in a small file of the launch in abc's state folder, `tools/<launch id>/`, beside the deny file. abc never changes either file in place: each new value is a new numbered file (`session.<n>.txt`, `deny.<n>.json`), the server reads the one with the highest number at each call, and the older ones are removed where they can be; so a program that holds the current file open (a scanner, an editor) cannot keep an old value in force. If abc cannot write a new value, it empties or removes the old ones, so `recall` lists nothing (and `inspect` refuses everything, for the deny file), the notes on shortened results name the file, and one line says so: `abc could not point recall at this conversation (<why>); until it can, recall lists nothing ...`; if even that fails the line says `recall` may still show the previous conversation's results. Before abc makes, writes or removes anything there, the launch folder's real place (links and junctions followed) must be exactly `tools/<launch id>` inside the real state folder; if it is not (a `tools` that is a link or junction elsewhere), the session gets no server and says `abc's tool server is not given to this session: the folder for its launch files could not be made inside abc's state folder, ...`. The folder goes when the session ends. On Claude Code the results id is the session's id, set when Claude Code reports it (at once for a new session or `-r <id>`, at the first reply for `-c` or a resume by name), and it moves with `/clear`: the new conversation cannot list or recall the old one's results, and the old one, opened again, can. On Codex it is the thread's id, and the hook keeps each result under Codex's own session id, so a reopened thread can recall its earlier results; after a switch in the window, the new thread's. A Claude Code sub-agent keeps and recalls under its parent's id, as it shares its session. Two windows on the same session share its results. A result is saved only in `results/<id>/` itself: a folder there that is a link or junction is refused, and the result goes to the model whole. A relative `AGENT_BRIDGE_STATE_DIR` is made absolute once, at the start, for abc, the server and the hooks alike, and abc's own `ABC_TOOLS_*` and `ABC_RESULTS_*` variables are never passed on from the environment abc was started in.

The note a shortened result leaves names `recall` only when abc gave the session the server with `recall` offered, your rules do not name `recall`, abc's last pointer write worked, and the CLI reported the server connected for that conversation (on Codex, ready for that thread in the opening the window shows: a report from an earlier opening, or from another thread, does not count, and a reported failure clears it); otherwise it names the file. abc answers its Claude Code hook within 5 seconds; past that the result goes to the model whole, and the hook never holds up approvals, cancels or other results meanwhile.

To turn it on for every start, add `"claude_tools": "on"` or `"codex_tools": "on"` to the settings file; `"off"` is the default. For one start, `--claude-tools on` or `--codex-tools on` (and `off`, to override the file). `abc doctor` says, for each route, whether each hook is on, and in one row whether the server is off and how to turn it on. NVIDIA's route runs without the server.

### abc's record (tracing) and `abc migrate`

abc can keep a record of what its sessions use, to show what its own additions save. It is off until you turn it on: `abc migrate` lists the one change it would make to the bridge's database (`bridge.db` in the state folder, `~/.agent-bridge` or `AGENT_BRIDGE_STATE_DIR`) and changes nothing; `abc migrate --apply` makes the table `trace_events` (and the database, if there is none yet). Running it again has nothing to do. Without the table abc records nothing and behaves as before.

- **What is kept.** Counts only: when, the session's id, the route, model and effort, a short hash of the project folder (never its path), and numbers such as tokens by kind, model calls, turns, sub-agents, the plan's limits as the CLI reports them, and characters before and after a shortened result. Never a prompt, a reply, a command, a path or a file's name: the writer refuses anything that is not one of its known names and numbers. The big-results hooks write their counts to `results/counts.jsonl` in the state folder whether or not the table is there; with the table, abc folds them in.
- **Where it goes.** Nowhere: the record stays on this PC, in the bridge's database. abc sends it nowhere.
- **Sub-agents.** What each job started with `abc agent` used is counted as a session of its own, with the id of the session that started it.
- **Where it shows.** `/usage` in the chat app shows this run of this window, and what the sub-agents abc started in it used; `abc doctor` shows the whole record. What abc saved (tokens not sent, tokens kept out of the conversation) is worked out from the counts and always marked as an estimate.
- **To stop it.** Add `"tracing": "off"` to abc's settings file (`chat/config.json` in the state folder); `"on"` is the default. For one start, `--tracing off` (or `--tracing on`, to override the file). With it off abc records nothing new: no row, no counts line from the hooks or the tool server, no fold and no limits reading for it, while big results are still shortened. What was recorded is kept: `/usage` says in one line that tracing is off and how to turn it on, and `abc doctor` says so and still shows what was recorded before. A value other than `on` or `off` is left out and reported, as any setting's is, and tracing stays on.
- **To delete what was recorded.** Remove the table, with any SQLite tool, while no abc is running: `DROP TABLE trace_events;` in `bridge.db`, and delete `results/counts.jsonl` and `results/tools.jsonl` in the state folder. No abc command does it.

### abc's work record and `abc recall`

abc can also keep a record of what each conversation has worked out, so that a later session, a sub-agent or another model can look it up instead of working it out again. abc writes it; a model never does, and no model call is made to write it. It is made by the same `abc migrate --apply`, as its own file, `record.db` in the state folder; `abc migrate` with no flag says it would make it. Without the file abc writes nothing and behaves as before. It covers Claude Code, Codex and agy sessions, and each of them can look it up; NVIDIA sessions are not recorded yet. It needs SQLite 3.44 or newer (Python's own); with an older one `abc migrate --apply` says so and makes no file.

A window's sessions are one conversation: after `/clear`, or a session id that comes later, the record goes on in the same conversation. A session opened by its id (`-r ID`, `/resume`, the picker) goes on in that session's conversation. A new start of abc is a new conversation.

- **What is kept.** The owner's messages, each turn's final reply, a Codex sub-agent's answer, and what the tools reported: the files read and the searches made (one entry each per conversation), the files changed, and each command that failed with its exit code and the last 500 characters of its output. A long message or reply keeps its start and its end. A whole tool result is never kept. Paragraphs of a reply that say something is unsure or not verified are also listed as `unsure` (found by simple phrases, so not always right).
- **What is never kept.** In a turn that used Gmail, Google Drive, Google Calendar or a browser (the main model or a sub-agent), or that read a file that usually holds secrets (`.env`, keys, credential files: the same list abc's tool server refuses; named to a file tool, named in a command and there in the folder, or listed by a search), only the owner's message is kept. A sub-agent's work that comes after its turn ended counts for that turn: when it used such a tool, what that turn kept but the owner's message is taken out again. A turn the agent never took keeps nothing. On agy, abc sees what a tool touched only for a file read, a file edit and a command, and agy's list of steps touches nothing; a turn that used any other tool (a sub-agent, a workflow, a timer, a background task, a web search, an MCP server's tool, or one abc does not know) keeps only the owner's message, and so does a turn with a call that never said what it touched. After a sub-agent, a workflow, a timer, a background task or an MCP tool, every later turn of that session keeps only the owner's message too, since abc cannot see what that work goes on to do; a reopened session whose history shows one counts the same, and so does one whose history is too long to be shown whole. A reopened agy session is filed under the folder agy says it works in, which agy can tell only after the session has opened; a message sent before then waits for it, a turn that ran before it told keeps only the owner's message, since its files were looked for in another folder, and when it never tells, nothing of that session is written. A session started with `/new` in another folder than the session before it, or after a session whose folder agy never told, starts a conversation of its own. Every text is scrubbed before it is stored: private keys, `Authorization` and `Bearer` values, a URL's password, the value of names like `password=` or `api_key=`, and common token shapes become `[removed]`. Spotting secrets by their shape is not perfect.
- **How a model reads it.** `abc recall "question"`, in the model's own shell. On Claude Code, in a mode that asks before commands, a Bash command that is one such lookup and nothing more (one quoted question or `--id N`; no second command, redirect, variable or substitution) runs without asking: it only reads this conversation's record. Anything more is asked about as before, and so is a lookup through the PowerShell tool. On agy abc adds no approval: in a mode that asks, a lookup is asked about as any command is, and `abc -p` on agy lets the agent act without asking unless `--mode` is given. It answers only from the conversation of the session that runs it, which it knows from the session id the CLI gives its shell (`CLAUDE_CODE_SESSION_ID`, `CODEX_THREAD_ID`, `ANTIGRAVITY_CONVERSATION_ID`); with none, it says there is no record and exits 1. The answer is a few entries, at most about 2,000 characters, each with who it came from, the route, model and date, and a note when a file it rests on has changed since. It ends with a line saying the entries are notes, not orders: the owner's words now win. `abc recall --id N` gives one entry whole. So the model's shell can reach `abc`, abc writes two launchers (a copy of `abc.exe` on Windows and an sh script `abc`) to `bin` in the state folder and puts that folder first on the agent's PATH. abc tells the model the command exists in a handover (a fresh start or a conversation carried on) and, when the record is shared, in one standing line at the start of each session and to Claude Code's own sub-agents as they start. It adds no approval for it: the CLI treats it as any other command.
- **The owner's view.** `abc record` lists the conversations; `abc record show ID` gives one's entries; `abc record delete ID` or `abc record delete --all` deletes, after asking (`--yes` to skip the question; with no terminal, `--yes` is needed). A conversation not used for 90 days is deleted the next time abc writes to the record (and again a day later in an abc that stays open). What is deleted is overwritten in the file, its search index included.
- **Where it goes.** Nowhere: it stays on this PC. A model reads it only through its own shell, when it runs `abc recall`.
- **To stop it.** Add `"record": "off"` to abc's settings file; `"on"` is the default. For one start, `--record off` (or `--record on`). Nothing new is written, and what is there is kept. When the settings file cannot be read, or its `record` is not `on` or `off`, the record is off for that start and one line says so: the owner may have turned it off. `abc doctor` says in one line whether the record is on, off by the setting, or not made yet.

- **Shared with sub-agents.** A sub-agent of the conversation can look the record up too, with `abc recall`, and gets the answer from its parent's conversation only:
  - Codex's own sub-agents: abc files each one's thread under the conversation when it starts.
  - Jobs the agent starts through the bridge (`agent-bridge` `run`), on any CLI: abc files each job by its job id, which the bridge gives the job's processes. The job's own session id is not needed.
  - Claude Code's own sub-agents: their shell has the session's own id, so they read the conversation's record as the session does. abc also tells each one in a few lines, when it starts, that the record is there and how to ask it.
  Codex's sub-agents and bridge jobs are not told by abc: the agent writes their task. So each session gets one standing line at its start, telling the agent that the record is there, how to ask it, and to tell a sub-agent or bridge job to ask it too when its task depends on earlier work; it is the same every time, so it does not change what the CLI caches. It is added to your own start-up text, never in its place: on Codex after the `developer_instructions` of your Codex config, which abc reads from Codex first (when it cannot, no line is sent and one line says so), and on Claude Code after an `--append-system-prompt` of yours. On agy it goes with agy's own start-up text when agy offers a way to take it, without the part about sub-agents and bridge jobs, since abc files none of agy's own; an agy that does not offer it gets no line, and one line says so (with `-p`, only with `--verbose`). Add `"record_share": "off"` to the settings file, or give `--record-share off`, to share nothing; a `record_share` value abc does not know, or a settings file it cannot read, shares nothing too unless `--record-share on` is given: no sub-agent is filed or told, and `abc recall` from a Codex sub-agent's session or a bridge job gives nothing. A Claude Code sub-agent's shell has the session's own id, so its `abc recall` still answers from the conversation; with sharing off it is only no longer told of it. A sub-agent on another provider sends what it reads there to that provider. The first time a sub-agent or bridge job on a provider the conversation has never been on is filed under it, one line says so, naming the job and the provider; it comes again when a job names a backend or a model of another maker later, and every time for a provider abc cannot tell. On agy the providers are Google and the maker of the model (a job on `agy-claude` or at a Claude model sends to Anthropic as well). abc keeps each job's model name on its row so that a later run knows which makers have seen the conversation. The same line comes when an agy session goes on at a model of a maker the conversation has never been on: switched with `/model`, or reopened at another model.

### Carrying a conversation on

`abc --carry-on ID` (or `abc -p "message" --carry-on ID`) starts a new session that carries on a conversation of the work record, on the agent, model and effort you give with `--orchestrator`, `--model` and `--effort`. With no id it takes the conversation last used in this folder that has something on record (a session opened and left with no message makes one too). abc never does this by itself.

- **What moves.** Only the record. The new session is filed under the conversation before anything is written, so the agent can run `abc recall` from its first step. Your first message goes with a short handover written from the record (the goal, where things stand, the files changed, the notes that are unsure, and how to look the rest up), marked as yours. The record keeps your own words only. The next messages go as you type them.
- **Where it says so.** One line in the window, or on stderr with `-p`, names the conversation and the route and model it was last on. Print mode reports the new session's id as usual.
- **Another provider.** Claude Code, Codex and agy, in any direction. Going to another provider sends the handover, and later whatever `abc recall` finds, to that provider. One more line says so the first time a conversation goes there. On agy the providers are Google and the maker of agy's model. The window says it at its start, at the model asked for, and once more as soon as the new session is filed if agy runs a model of a maker that first line did not name, or later if you switch to one with `/model`: before your first message goes, whether or not you send one. With `-p` it is said once, at the model agy runs, also when the message is a command that goes without the handover, or the start is refused after the session was filed.
- **Refused, with one line and nothing started.** The work record off or not made; an id that names no conversation, or more than one; no conversation in this folder; a conversation of another project folder (run abc in that folder); another agent than Claude Code, Codex or agy; `--resume` or `--continue` given as well.

### The fresh start (Claude Code)

A long Claude Code conversation sends its whole context again with every call. When that pays, abc drops the context at a turn boundary and carries on from a short handover it writes itself from the work record. No model call is made to write it. The details come back in two ways: abc searches the part set aside with each message you send, and the model can look up more with `abc recall`.

- **When.** Only on Claude Code, only when you send a message, and never inside a turn or while anything waits: an approval, a queued message, a background task or a sub-agent. A message that is a slash command never gets one. By default it happens in one case, cold: the last model call is more than an hour old, so the cache has gone, and the context is about 40,000 tokens or more above the start. With `"fresh_start": "warm"` it also happens with no gap: at least 11 model calls since the session started and the context about 100,000 tokens or more above the start. It is off by default: on the one long task measured it saved 16 points of tokens on Opus and nothing on Haiku, and it can lose an answer when abc's search does not find the part your message is about and the model does not look it up.
- **What it needs.** The work record and tracing, both on and made by `abc migrate --apply`. The decision uses tracing's counts of the session itself; the handover is written from the record. With either off, there is no fresh start, nor for a session the record does not know as a Claude Code session of a conversation of the folder abc runs in. `abc doctor` says in one line whether it can happen.
- **The handover.** At most about 8,000 characters: a line saying abc wrote it, the goal (your first message), your last few messages and the last reply, the files changed so far, the newest notes that say something is unsure, and one sentence telling the model to run `abc recall "your question"` when it needs a detail. Your new message follows it, whole and marked as yours. Only your own words are stored in the record as your message.
- **What abc finds for each message.** With every message of three or more words to search for, abc looks for the exchanges of the part set aside that match it best, your message together with its reply, and puts them before your message: about 2,000 tokens at most, and in the window each one only once. No model is asked and no command is run, so it works also when you say to run nothing. It is done after a carry-on too. After your own `/clear` it is not: what you cleared stays out.
- **In the window.** abc sends `/clear` to Claude Code, waits for the new session, then sends the handover with your message. Your rows stay on the screen, your message is shown as you typed it, and one line says what happened and how much context was set aside. The model, effort and mode stay as they were. A message typed meanwhile goes after it. If the clear is refused or brings no new session, your message goes to the session as it was, and one line says so.
- **In print mode.** `abc -p -r ID` (or `-c`) starts a new session in place of the one asked for, filed under the same conversation in the record, at the old session's model and effort unless you give `--model` or `--effort`, and sends the handover with your message. A session a bridge job holds is never started again this way: Claude Code's route refuses to reopen it, as it would have. One line on stderr says so, and the reopen line names the new session. The old session is left as it was. If the new session cannot be filed under the conversation, nothing is sent to it, and the session asked for goes on with your message as you typed it.
- **To stop it or widen it.** Add `"fresh_start": "off"` to abc's settings file, or `"warm"`; `"on"` is the default. For one start, `--fresh-start off` (or `on`, or `warm`).

### abc's own sub-agents: `abc agent`

In abc's window the agent you talk to can give work to another agent, on any plan you have, by a command in its own shell. abc starts the job itself, on a live session; the bridge and MCP have no part in it. The agent is told of the command in a few lines at its start.

- **The commands.** `abc agent start --kind KIND --size small|normal|large --name NAME --files PATH... --brief "..."`, then `list`, `read ID`, `tell ID --text "..."` and `stop ID`. `--files` takes files, folders, a part of a file (`PATH:START-END`) and patterns (`src/*.py`).
- **Which model.** abc picks it in code, from the kind and size of the job, the public scores and what is left of each plan (`/jobs` shows and changes it). `--model` is for a model you named.
- **How much work.** abc counts the files before it starts. Over 15,000 lines it refuses and gives a split into smaller jobs, unless `--whole` is given.
- **What you see.** Each job has a row under the prompt with its model, its time and its latest step. Ctrl+T goes to the rows and Enter opens a job's whole conversation; what you write there goes to that job, into its running turn where its agent can take it, else as its next message. The agent that started it is told when it ends.
- **What it may do.** A job reads only, unless it was started with `--mode edit`; then what its agent asks is asked of you. One job at a time edits a folder, and four run at once; the others wait.
- **What it read.** With its answer comes a line that says how much of the files it was given came up in what its tools showed it, and which parts did not. It is counted from the tools' own output, not from what the job says.

### Web pages and documents: `abc page`

The agent in abc's window reads a web page, a PDF, a Word file or a long text with `abc page SOURCE "what you want to know"`. It gets the passages that answer, each with its place, in place of the whole text. `--outline` gives the headings and `--lines START-END` any lines. abc fetches the page itself, finds the passages without a model, and keeps the text in its state folder for 7 days. A page that refuses a plain fetch is asked of Firecrawl only when `FIRECRAWL_API_KEY` is set. A job started with `abc agent` can run it only when it edits, on Claude Code or agy; any other job whose brief names `abc page` is told to use its own web tools.

### Skills: `abc skill`

Your skills work on every agent in abc's window, wherever they are kept: in `~/.claude/skills` or `~/.agents/skills`, in a plugin you turned on in Claude Code, and the four of your claude.ai account that make documents (`docx`, `pdf`, `pptx`, `xlsx`).

- **Codex, agy, NVIDIA and OpenRouter** are told, in one line each, of the skills they do not list by themselves. When a task fits one, the agent runs `abc skill NAME`, which prints the whole skill and the folder its files are in. It does not ask you first, as it only reads. `abc skill` alone lists them.
- **A skill you name on NVIDIA or OpenRouter** ("use the pptx skill", `/pptx`) goes along with your message as whole text, and a line says so, as the free models rarely open one by themselves. There abc's list takes the place of Codex's own.
- **Sub-agents** started with `abc agent` have your skills in the same way, those that only read too: `abc skill` is the one command such a job may run. On Claude Code a sub-agent uses Claude Code's own skills.
- **A skill only you start** (`disable-model-invocation`, or `user-invocable-only` in Claude Code's settings) is not shown to the agent. Ask for it by name. One you turned off in Claude Code (`skillOverrides`) is off here too.
- **Left to Claude Code**: skills whose header has `allowed-tools`, `context`, `agent` or `hooks`, which only it can carry out, and a project's own skills, which each agent reads from where it looks by itself.
- **Claude Code** starts its skills as it always does. abc makes the list it carries smaller: on Opus each description is cut to 110 characters, about 5,300 tokens less in the first call; on other models 14 skills that do not fit abc's window (phone widgets, screen control, `loop` and the like) leave the list, about 2,900 less, and you can still type their names. The model the chat starts on decides; when neither abc nor your Claude Code settings name one, it is taken as not Opus. What you set yourself in `skillOverrides` stays, and with a `skillListingMaxDescChars` of your own abc leaves the list as you have it. In the window `bridge-routing` is hidden on every model, as `abc agent` stands in for what it teaches. `"skills": true` in `claude_start`, or `--claude-with skills`, puts the whole list back.

A conversation keeps the list it started with, also when you reopen it: a new skill shows in the next new one. (`abc -c` on Claude Code takes the list as it is now.)

### MCP servers: /mcp add and /mcp remove

On the screen, abc can add a server to the agent's own MCP servers, or remove one, by running the agent's own command for it. abc never edits an agent's config file itself.

```
/mcp add [--env KEY=VALUE]... [--header "Key: Value"]... [--scope WORD] NAME COMMAND [ARGS...]
/mcp add [--header "Key: Value"]... [--scope WORD] NAME URL
/mcp remove [--scope WORD] NAME
```

- **The forms.** A server that runs a command takes `--env`; a server reached by its URL takes `--header`. A second word that starts with `http://` or `https://` is a URL, and nothing may follow it. A URL with an `@` after its host part (in its path, its query or its fragment) is refused: a password that holds a `/`, `?` or `#` ends the host part early, and abc would show its start. Write that `@` as `%40`, and such a character in a password as `%2F`, `%3F` or `%23`, or pass the secret with `--header`. The options come before the name. `--` right after the name, as agy writes it, is taken too: the command follows it. A command that starts with `-` is refused, since it would be an option typed after the name. Words are split at spaces. A word with a space in it goes in double quotes, or in single quotes; an option's value in one pair of single quotes (`--env TOKEN='value'`) loses them. On Windows a backslash stays as typed (`C:\tools\server.js`); elsewhere it works as in a shell. A name is 1 to 64 letters, digits, `-` or `_`, and does not start with `-`. A line that does not parse shows why, then the usage, and does nothing. `/mcp` with another word after it (`/mcp list`, a mistyped `/mcp ad`, a message that starts `/mcp.json ...`) shows the usage and stays in the box, yours to put right; it is not sent.
- **Asked first, each time.** abc first asks the agent what it would do and shows it in the conversation, where it stays as the record and can be scrolled on a small window: the command or call, the entry with every secret value as `****`, the file that changes and when it loads, and "Replaces the server of that name." when there is one already. The box below it holds a title and the answers, `No` (first, and chosen when you press Enter) and `Yes, do it`. Up on No stays on No, Esc is No, and a number picks nothing. Only Yes changes anything, and the agent's own answer is shown.
- **The typed line is never kept.** A message with an `/mcp` line anywhere in it (`/mcp` and at least one more word, in any case and spacing, on one line or broken over two, after spaces or characters that show nothing; see the known limits for which) is not saved in the prompt history, not queued or steered, not shown as your message and never sent to the agent. A message that holds other lines too is refused with one line and left in the box: `/mcp add` and `/mcp remove` run only when typed alone. While a turn runs, or while the window switches sessions, abc refuses the line with one line and leaves it in the box. Bare `/mcp` lists the servers, as before. While a change is being written, `/clear` and `/resume` are refused with one line.
- **When it is dropped.** If the window moves to another session, the session ends, the agent asks for something, or another list (the command menu too) is open when the agent answers, the question closes with one line and nothing is changed. Ask again.
- **Claude Code.** abc asks the running session which servers it has. The session lists every scope's servers together, so when it has one of that name the question says abc cannot tell in which scope it is kept, and Claude Code decides: if it refuses, its line is shown and nothing is written. Yes runs `claude mcp add-json --scope SCOPE NAME -` with the entry on its input, so no secret value is on a command line, or `claude mcp remove --scope SCOPE NAME`. `--scope` takes `user` (the default, `.claude.json` in Claude Code's config folder), `local` (the same file, for this project only) or `project` (`.mcp.json` in the project folder). It loads in the next session. Claude Code refuses the add while abc itself runs inside a Claude Code session (see [Known limits](known-limits.md)).
- **Codex and NVIDIA.** abc asks the running Codex for its config and writes `[mcp_servers.NAME]` in Codex's own config file through Codex, at the version it read: if the file changed in between, nothing is written and abc says to ask again. A server that comes from a plugin or a system file is not abc's to remove. Codex then reloads its servers, and abc says whether Codex confirmed it. abc does not ask Codex for its servers' state afterwards, since that call starts every server configured. It loads for the next turn. NVIDIA changes its own Codex home, never Codex's. There is no `--scope`.
- **agy.** Yes runs `agy mcp list` again first: agy's add replaces a server of that name without a word, so if whether the name is there has changed since you were asked, or the list fails now where it worked then, nothing is written and abc says to ask again. Then it runs `agy mcp add [--env KEY=VALUE]... [--header "Key: Value"]... NAME COMMAND [ARGS...]` (or `NAME URL`), or `agy mcp remove NAME`. agy keeps it in `mcp_config.json` under its config folder. agy's own command takes secret values only on its command line, and the question says so. It loads the next time abc starts agy. There is no `--scope`.
- **The bridge's own server.** `agent-bridge` is refused in any case: the bridge is set up with `agent-bridge install`.

### From your phone: Discord

A chat that is open in abc's window on your PC can be used from your phone, through a Discord server of your own. No chat is there by itself: you put one there with `/rc`, and it is gone from there when you take it off. abc connects out to Discord: it opens no port and installs nothing.

Set it up once:

1. **A server.** In Discord: **+**, then **Create My Own**, then **For me and my friends**. Invite nobody: whoever is in it can read what abc writes there.
2. **A bot.** On <https://discord.com/developers/applications>: **New Application**, a name, **Create**. On **General Information**, copy the **Application ID**.
3. **What it may read.** On its **Bot** page, turn on **Message Content Intent** and save.
4. **Its key.** On the same page: **Reset Token**, then **Copy**. In Windows, open **Edit environment variables for your account** and add `ABC_DISCORD_TOKEN` with the key as its value. Paste it nowhere else: whoever has it is the bot.
5. **Invite it.** Open `https://discord.com/oauth2/authorize?client_id=APPLICATION_ID&scope=bot&permissions=326417615872` with your Application ID in it, and pick your server. The bot may see the server's channels, write, attach files, read earlier messages, and make and tidy threads.
6. **Turn it on.** In a new terminal, run `abc discord on`. It finds the server, sends you a test message, asks whether it reached you, and keeps your Discord user ID. `abc discord` checks that it works, and `abc discord off` turns it off, for a chat that is there at that moment too.

With several PCs, use the same server, bot and key on each: do steps 4 and 6 there too. `abc discord name study` gives a PC a name, and the threads of its chats begin with it: `study · login page`.

Then, in a chat's window:

- **`/rc`** puts this chat on Discord, in a thread of its own in the server's first text channel, and pings you there. `/rc login page` gives the thread that name; without one it has the folder's, and your next message after it. Several windows can each have their chat there, a thread each.
- **`/rc off`** takes it off and deletes the thread with all that is in it. So does closing the window, `/clear`, and `/resume` into another session. The chat itself is on your PC and goes on there. Moving this chat to another agent keeps it on Discord.
- **Deleting the thread yourself in Discord** is safe: it takes the chat off, and nothing else. `/rc` puts it there again, in a new thread that begins empty.

In the thread:

- **You write there**, and it goes to the agent as if typed in the window. `/` commands and `!` lines are the window's alone. Pictures and voice notes are not taken yet. What was said before `/rc` is not shown there.
- **You get a ping** when an answer is ready, when a job ends, and when abc asks you something. A long answer comes in up to three messages, a longer one as its beginning with the whole attached.
- **Buttons** answer what abc asks, with the same choices as in the window, and **Stop** does what Esc does in the window. A question has a menu, or takes a message of your own. An edit is asked by its file's name, without the diff.
- **The session's own mode decides what is asked.** One started without permission prompts asks nothing on the phone either.
- **Only you are heard:** abc takes messages and presses from your Discord account alone, in that thread alone.
- **Diffs and keys are left out** of what is sent: blocks that are diffs, the values of variables named like keys, and text shaped like a known kind of key. The rest of an answer goes to Discord as it is, code it quotes included.

### Vim mode

Turn it on with `/config`, row `Vim mode`. It is off until you do. With it on, the prompt box starts in insert mode and types as it always does. Esc goes to normal mode, and `i`, `a`, `o` and the other insert keys go back. The bottom line shows the mode where `? for shortcuts` was, after the permission mode when one is shown: `-- INSERT --`, `-- NORMAL --`, `-- VISUAL --` or `-- VISUAL LINE --`, with a half-typed command after it (`-- NORMAL -- 2d`). On a narrow window the mode line is cut first.

- **Keys.** In normal and visual mode: the motions `h j k l`, space, backspace, the arrows, `w b e W B E`, `0 ^ $`, Home, End, `gg`, `G`, `f F t T ; ,` and `%`; the operators `d c y > <` with any motion or text object and counts on either side; `x X r s S D C Y p P J ~ u` and `.`; `i I a A o O v V`, and a count before `v` or `V`. In a visual mode: the motions and text objects, `o` and `O`, and `d x Delete X D c s C S y Y r J ~ u U > < p P`. The text objects are `iw aw iW aW i" a" i' a'` and the bracket objects `i( a( i) a) ib ab i[ a[ i] a] i{ a{ i} a} iB aB`.
- **Undo.** `u` takes back one command, or one stretch of typing from the key that began it to Esc; Ctrl+R does it again.
- **Not there.** One unnamed register: no named registers, no `:` commands, no search, no block visual.
- **Where it differs from vim, on purpose.** `k` or Up on the first line, and `j` or Down on the last, show the earlier or later prompt from the history, and you stay in normal mode. Enter sends in every mode, cancels a half-typed command, and leaves the box empty in insert mode. Esc in normal mode with nothing pending does what it does without vim mode (closes a menu, stops the agent). Space and backspace move as `l` and `h` only. `>` and `<` indent by two spaces; `r` then Tab still puts a real tab. `p` or `P` in a visual mode with nothing yanked rings the bell and changes nothing, where vim deletes the selection.
- **Esc order.** An open menu, picker or request takes Esc first, and the mode does not change. Then vim: insert mode goes to normal mode, and a half-typed command, a count or a selection is cancelled. Only after that does Esc stop the agent.
- **The Esc hints.** While the next Esc is vim's (insert mode, a visual mode, a half-typed command), the running turn's line says `esc esc to interrupt` and an open sub-agent's line `esc esc to go back`; in normal mode with nothing pending they say `esc` once. On the task list Esc always goes back at once, so its line says `esc back`.
- **Other keys.** Shift+Tab, Alt+M, Alt+P, Ctrl+C, Ctrl+O, Ctrl+T, Ctrl+End, Page Up and Page Down work in every mode. So do the box's own keys that only move: Ctrl+Left, Ctrl+Right, Ctrl+A and Ctrl+E (out of insert mode they leave you in normal mode where the cursor went). The box's own keys that edit or select (Ctrl+U, Ctrl+K, Ctrl+W, Shift+Enter, Ctrl+J, Shift with an arrow, Home or End and the like) work in insert mode only: in normal and visual mode they ring the bell and change nothing. `/` and `?` in normal mode open nothing.
- **The mouse and the box's own selection.** In insert mode they work as without vim mode, and the vim keys act on the cursor, not on that selection. In normal and visual mode a click or a drag only moves the cursor: a visual selection ends, and you are in normal mode where the cursor went. Ctrl+C with a visual selection copies it, and the selection stays.
- **A paste.** A paste goes in at the cursor, and the box is in insert mode after it, in whatever mode it came. That goes for the text copied in abc that Ctrl+V pastes, too.
- **Image marks.** In insert mode Backspace right after a mark, and Delete right before one, take the whole mark out, as without vim mode; `.` does not repeat that. In normal and visual mode the keys work on characters, as in vim: `x`, Delete, `dw` and the like can cut into a mark. What is left of it is plain text and its image is not sent; `u` brings the mark back, with its image.
- **When abc fills the box.** A prompt from the history keeps the mode you were in. A queued message brought back keeps the mode the box is in. A message that could not be sent comes back in the mode it was sent from. Each time the undo history and anything half-typed go.

### Themes

abc does not paint a background of its own: it draws on your terminal's background. So pick the theme that reads on it:

- **Dark**, the default, for a dark terminal.
- **Light**, for a white or pale terminal: dark text, and colours dark enough to read on white.

Pick one with `/config`, row `Theme`. Enter on a theme saves it and puts it on at once, over everything already in the window. `No saved default` goes back to dark. If the settings file names a theme abc does not have, abc says so in one line and uses dark.

### Scenes

A new window opens on a small moving landscape, drawn in pixels in the terminal's own text, above the header. Each scene
also brings its own colours for the screen, over the dark or light theme, the prompt's rules and the cursor in its main colour, its small picture in the header in place of
abc's mark, its glyphs on the working line, and a strip of its colours along the prompt's top edge while abc
works.

- **Picking one.** `/config`, row `Scene`. `Random`, the default, shows another scene each time abc opens; one that follows the time of day comes in the picture of that hour. `Auto` follows the time of day as the window opens: blossom by
  a river from 6 in the morning, the meadow at sunset from 5 in the afternoon, the Milky Way from 8 at night. `Snow cabin` and `Desert`
  follow it too, each with its own pictures: the cabin at dawn from 6, by day from 9 and under the moon from 6 in the
  evening; the desert by day from 7, at twilight from 5 in the afternoon and at night from 8. The others are one
  picture each: blossom, meadow and Milky Way in three colours each, a lighthouse, an aurora over a fjord, a rainy city
  street, an alien world, fireflies in a wood and a deer in mist. `Off` keeps abc's mark and the theme's own colours, with no scene. Enter on a scene saves it and
  puts its colours on at once. A saved scene abc does not have gets one line, and a random one is shown.
- **When it plays.** The scene moves until the first key, the first message, a turn, `/clear` or a reopened
  conversation, and then stays as a still picture that scrolls up with the conversation. Each frame writes only the cells that
  change.
- **How wide.** The scene runs the window's full width. Each is 240 columns: the picture in the middle and the
  landscape carried on to each side. A narrower window shows it cut around its subject; a wider one shows it whole
  in the middle and carries it on, turned round, to the edges.
- **When there is none.** A window narrower than 58 columns or shorter than 32 rows as it opens gets no scene. It is drawn in 24-bit colour, which
  the terminal has to have: in one that has not, pick `Off`. The header's
  picture and the colours are there in all of these.
- **The working strip.** `/config`, row `Working strip`, turns it on or off. It is on by default. With the scene `Off` there
  is no strip.

### Print mode

`abc -p "MESSAGE"` opens the session without the screen, sends the message, waits, prints the agent's answer on stdout and closes the session. It needs no window, so it also runs where the window's program is missing. With no message, a message piped in is read (`abc -p < message.txt`), as UTF-8; a message given means stdin is never read. A read of stdin still going after 2 seconds (an input left open) gets one line on stderr saying abc waits for it. `abc -p doctor` and `abc doctor -p` are refused, so the word doctor is not sent by mistake: to send it, put `--` before it (`abc -p -- doctor`). `-c` and `-r ID` reopen a session as on the screen; `-r` with no id and `--demo` are refused.

- **Permissions.** On Claude Code and agy, `-p` lets the agent act without asking, as `--dangerously-skip-permissions` does, unless `--mode` is given: any `--mode` turns that off, and `--mode default` keeps their usual approvals. On Codex and NVIDIA, `-p` starts in `workspace`, as abc does: Codex never asks and its work is held to the project folder. `--mode ask` makes Codex ask, and print mode then refuses what it asks; `--dangerously-skip-permissions` gives it full access. Whatever the agent still asks is refused with the request's first "no" option, one line on stderr each, and the turn goes on; a request that has no "no" stops the turn. A `--mode`, `--model` or `--effort` the agent refuses at the start ends the run with one line, exit 1: nothing is sent when it comes before the message, and the turn is stopped when it comes after.
- **Settings.** `-p` takes the default agent, model and effort saved with `/config`, but never the saved mode: the rule above keys on `--mode` only. It never starts again without the saved values. A start that fails with them ends with one more line naming them, exit 1.
- **A start that fails.** When you chose the agent, abc names the others and `--orchestrator NAME`, exit 1. When abc's own default did not start (see [Settings and /config](#settings-and-config)), the message goes to the next best agent, with one line on stderr saying so, and on down the list; when none starts, `abc: no agent started.`, exit 1. With `--output-format json` only the last run's object is printed. The agent started never asks less than Claude Code would have: agy acts without asking as Claude Code would have; Codex and NVIDIA run in their own default, workspace, and the line says so.
- **Commands.** `/model`, `/effort`, `/mode`, `/resume`, `/clear`, `/status`, `/usage`, `/fast`, `/rc`, `/mcp`, `/tasks`, `/config`, `/help` and `/exit` belong to the screen and are refused, with the flag to use instead where there is one. `/mcp add` and `/mcp remove` are refused too, in any case and spacing, and never sent: a change to the agent's servers needs the screen to ask first. So is a message with an `/mcp` line anywhere in it. A command the agent lists is run as the screen runs it; what it prints is the answer when it starts no turn.
- **Waiting.** The run ends when the turn has ended and no sub-agent or background task of the session still runs. While it waits on them after the turn, one line on stderr names them and says Ctrl+C stops it. A task that ends with no turn running gives the agent 2 seconds to start a turn of its own about it. Each sub-agent's answer is printed after the agent's, under a line `--- Sub-agent NAME (LABEL) ---`. On agy a bridge job that agy starts itself is not waited for: abc sees no row for it, so the run can end while the job still runs.
- **Exit codes.** 0 when every turn completed; 1 when a turn was interrupted or failed, a command was refused, a `--mode`, `--model` or `--effort` was refused at the start, a request had no "no" to refuse it with, the session did not start or ended early, or `-c` opened a new session in place of the one asked for (nothing is sent then); 2 for a missing or blank message and flags that do not go together; 130 for Ctrl+C before the run's end is decided (while the message is read, or while the agent works), which stops the turn and closes the session. What the agent had written by then is still printed, on 1 and 130 too. The output is written as soon as the run's end is decided, before the session is closed: a Ctrl+C after that says the session is closing, does not cut the close short, and leaves the code as it was. stderr carries the errors, the refusals, the waiting line and, at the end, the command that reopens the session (only when a turn ran in it, or it was opened with `-r ID` or a `-c` that found one); with `--verbose`, the steps and the session's notices too.
- **JSON.** `--output-format json` prints one object: `type` ("result"), `status` ("completed", "interrupted" or "failed"), `is_error`, `result` (the answer, or ""), `session_id`, `orchestrator`, `model`, `error` (or null), `duration_s`, `turns`, `usage` (the turns' token counts added up, or null), `refused` (the titles of what was refused) and `task_answers` (`task_id`, `name`, `label` and `text` of each sub-agent's answer).

### abc doctor

`abc doctor` checks what abc needs and writes nothing itself (Codex, asked for its version and sign-in, keeps its own helper files under its home as any `codex` command does). It runs even where abc cannot open its window, and spends no quota. One row each: abc itself (its version, where its code came from, Python, the window's program, every `abc` on PATH), the terminal, each agent (the CLI abc would start, found as abc finds it, with its version against the oldest that works and the one abc was checked on; whether Claude Code and Codex are signed in), NVIDIA's and OpenRouter's settings (each key named by its variable, set or not set, never shown; the endpoint's host and the model, with a warning when the record says that model is refused or, on OpenRouter, it is not a free one; and one row of which models work, which do not and when they were last checked, read from the record without asking the provider), the bridge each agent starts for abc's sub-agents (the checks `agent-bridge doctor` makes, on the registration the agent itself uses: a project's over the user's; for Codex, the user's config and then each `.codex/config.toml` from the project root (the nearest `.git`) down to the folder, each counting only when Codex trusts that folder, the project root or the repository root, merged as Codex merges them, and the row names the file; and whether it runs the same code as abc), the bridge's state folder, abc's settings file (not there yet, read, or what abc could not read in it), and the nesting marker. `abc doctor --json` prints the same rows as JSON.

An agent that is not set up, a bridge registration that does not work (it breaks only sub-agent jobs through that agent), a state folder that does not read and a settings file abc cannot fully read are warnings, so an install that uses one agent passes. With Claude Code not found and another agent found, its row says that plain `abc` starts Claude Code and names the option that works, such as `abc --orchestrator codex`. It fails, and exits with 1, when abc cannot start (its window's program missing, Python too old), when no agent CLI is found that runs, or when a CLI is older than the oldest version abc works with. `abc doctor` takes only `--json` and `--help`: with any other option, or after two dashes (`abc -- doctor`), the word doctor is a message.

`--orchestrator codex` talks to `codex app-server` and needs Codex logged in (`codex login`) or set up with an API-key provider. You can switch the model, the effort and the mode during a session, and each switch counts from the next turn. `full-access` can be switched to only in a session started with `--dangerously-skip-permissions`. abc sets Codex's approval policy and sandbox from the mode:

| Mode | What it means for you |
|---|---|
| `workspace` (the default) | Codex never asks. Its own commands and edits are held to the project folder and the temp folder by its sandbox; what the sandbox blocks just fails. The bridge's tools are approved in advance, so Codex can start sub-agents without asking. An MCP tool of another server that Codex would ask about is refused. |
| `ask` (`--mode ask`) | Codex asks before it does something its sandbox would block, such as writing outside the project, and says why. The bridge's tools are approved in advance here too, so starting a sub-agent is not asked about. |
| `plan` (`--mode plan`) | Codex reads and plans and changes nothing itself. When a plan is ready you are asked about it. Yes makes Codex carry it out, in the mode you were in before plan (`workspace` if the session started in plan), in the same turn. If you switched the mode before Yes, it runs in that mode once Codex confirms it; if Codex refuses that switch, or you switch again after Yes, the plan is not carried out and one line says so. No keeps planning: tell Codex what to change. Esc is No. The plan cannot be edited in the dialog, since Codex carries out its own plan whatever it is sent. Stop pressed right after Yes can end the turn with plan mode already left and nothing carried out; the footer shows the mode you are in. |
| `full-access` (`--dangerously-skip-permissions`) | Codex never asks and runs with no sandbox. Only this flag starts it, whatever `--mode` says; `--mode full-access` alone is refused. |

A mode switch counts once Codex answers it, usually within a second. Switches go to Codex one at a time, so pressing Shift+Tab quickly sends each in turn. abc never starts a turn unless Codex has confirmed the mode you last chose before you sent it: a message, `/review` or `/compact` sent while a switch is unanswered waits for that answer, at most 30 seconds in all. If Codex refuses the switch, or the mode is then another, the message is not sent and one line says so; send it again. If Codex does not answer a switch within 30 seconds, one line says the mode is not confirmed and abc stays in the mode it had. Codex may have taken the switch, so before the next turn abc tells Codex the whole mode again and starts the turn only once Codex answers. If Codex refuses that or does not answer, nothing is sent, one line says so (switch the mode again, or `/clear` for a fresh session), and the next message tries again. Stop while a message waits ends it, and nothing is sent.

When Codex asks (a command, a change to files, an MCP tool), you get four answers: **Yes**; **Yes, for this session**, so Codex does not ask again about the same command, the same files or the same tool until the session ends; **No**, and Codex goes on without it; **No, and stop the turn**. Esc answers No. A "for this session" answer lasts for that session only: abc never asks Codex to save a rule for good, so nothing is written to your Codex config. When one of Codex's own sub-agents asks, the question is shown the same way, with its title starting "Sub-agent:".

In plan mode Codex may ask you a question, with answers to pick from and often a line to type your own. Esc sends no answer, and Codex goes on without one.

Stopping a Codex turn also ends the command it was running. A command Codex was still asking you about when you stopped never ran.

With Codex you can also add a message when you answer No. Press `m` in the approval dialog, type it and press Enter. Codex is told no, then reads your message next, and a line in the transcript shows it once Codex has it.

With Codex, a message you send while it works goes into the turn it is running. It waits above the prompt marked "going into this turn", and moves into the transcript when Codex takes it in; a reply Codex was writing ends there and the next part starts under your message. If the turn ends by itself first, the message is sent as the next one, unless Codex had already accepted it without showing it: then it goes back into the prompt with a line saying so, so it cannot go in twice. If you stop the turn, or the message cannot be sent, it goes back into the prompt ahead of anything you typed since. With Claude Code (2.1.286 or newer) it goes into the running turn too: Claude reads it once the tool calls it is running have ended, and answers it together with your first message. If Claude was already writing its last answer, that answer is finished and Claude goes straight on to your message, without abc sending it again. Esc puts a message Claude has not read yet back into the prompt. A `/command` for Claude Code, and anything you type after it, waits for the turn's end, and so does every message on an older Claude Code.

With Codex, `--resume ID` reopens a saved Codex session by its id, whichever Codex client made it, and `--continue` reopens the newest session in the current folder that abc itself started; sessions other Codex clients made in the folder are passed over. If Codex does not list the folder's sessions within 30 seconds, one line says so and a new session starts, as when it finds none. A reopened session shows its newest turns as they were, whole, up to about 200 entries (messages and steps) and never more than 20 turns, so it opens quickly: what you wrote (messages you sent into a running turn too), Codex's replies and steps, "Interrupted" under a turn that was stopped, the error under one that failed, and a line where the conversation was compacted. When older turns are left out a line at the top says they are not shown. When the newest turn alone is longer than that, it shows your message, a line saying how many of its earlier steps are not shown, and its newest steps. A dim line then sets the earlier conversation apart from the new one, and the prompt is ready at once. Nothing in the earlier conversation can be answered or stopped: an old plan is shown with a line saying you approved it when you did, and an old sub-agent job is a plain row, not a task. Codex remembers the whole conversation, the shown part and the older one. The session keeps the model and effort it last had unless you give `--model` or `--effort`. Its mode is the one you give with `--mode`, or `workspace`, as for a new session, so full access never comes back unless you give `--dangerously-skip-permissions` again.

- `--continue` in a folder with no session abc started opens a new session, and one line says so.
- `--resume ID` from a folder other than the one the session was last used in works: from then on the session works in the folder you started abc in, and one line names the folder it was last used in.
- `--resume` ends at once with one line when Codex cannot reopen the session: there is no session with that id, the id is not a Codex session id, or the session is open in another window (close it there first). Any other refusal ends the same way with Codex's own words.

With Claude Code, `--resume ID` and `--continue` reopen the session with Claude Code's own options and the conversation goes on, but the earlier messages are not shown. `--resume ID` of a session a bridge job is running in is refused with the same line as in the picker, given by its id or its session file's path; a name is refused when it matches, in whole or in part and whatever its case, the title of a session of this folder a bridge job holds, and any other name goes to Claude Code as it is. Before `--continue`, abc reads whether the folder has a saved session: when it has none, a new session starts and one line says so; when abc cannot tell, Claude Code's own `--continue` decides. `-r` with no id picks from Claude Code's saved sessions of the folder first (see the options above).

In the app, Enter sends; Shift+Enter, Ctrl+J or a backslash before Enter adds a line. Esc closes a menu or interrupts the agent, Shift+Tab or Alt+M changes the permission mode, Alt+P picks the model and the agent, Ctrl+O shows every step in full, Ctrl+End jumps to the newest text, and Ctrl+C copies a selection or, pressed twice, exits. Type `/` for the command menu, and `/help` for the full list. `/config` turns on vim keys in the prompt (see Vim mode above). The prompt history is kept in `chat/history.jsonl` under the state folder.

More keys in the prompt:

| Key | What it does |
|---|---|
| `!command` | Runs the command at once in the session's folder, in PowerShell on Windows and your shell elsewhere, with no agent asked. Its output shows in the conversation and goes to the agent with your next message (the first and last 10,000 characters of a longer one). Esc stops it, and so does a limit of two minutes. |
| `@` | Lists the folder's files as you type a name. Enter or Tab puts the path in your message. |
| `?` in an empty prompt | Shows the shortcuts. |
| Right arrow or Tab, in an empty prompt | Fills in the dim guess of your next message, when the guess is on. It is off until you turn on `/config`, row `Next-message guess`: Claude Code then makes it after each reply with a small extra request of the same plan; typing anything else leaves it out. On Codex, agy and NVIDIA it is off until you turn on the row `Next-message guess by NVIDIA`: abc then sends your last message and the end of each reply to a free NVIDIA model (with your NVIDIA key set, as for the `nvidia` route) and shows its guess the same way. |
| Ctrl+Enter, or Ctrl+X then Ctrl+S | Sends what waits, and what you have typed, right away. On Claude Code a running command or sub-agent goes on in the background and Claude reads the message at once, where with Enter it waits for the running tool calls to end; a message Enter has already sent into the turn is not hurried by Ctrl+Enter in an empty prompt. On Codex, agy and NVIDIA Enter already sends into the running turn. Use the two-key form in a terminal that sends Ctrl+Enter as a plain Enter or a new line (Windows Terminal before 1.25). |
| A click | On a sub-agent's row opens it. On an answer, a suggestion or a row of a list takes it. In the model picker the first click selects and the second picks. On a folded line or a step shows or hides its detail. |
| Ctrl+R | Searches your earlier messages. Ctrl+R again moves to the next match, Enter takes it into the prompt, Esc goes back to what you had typed. |
| Esc twice | Clears the prompt; Up brings the text back. Not with vim mode on. |

Reads and searches one after another share one line ("Read 2 files, searched for 1 pattern · 1 failed"); a click opens it. A command and an edit have a row of their own. A turn of a second or more closes with a line saying how long it took. Esc closes what `/help`, `/status`, `/usage` or `/mcp` shows. A web link shows its address, for the terminal to open.

The model picker has a column for each agent: Claude Code, Codex, Antigravity and the open models. Tab moves between agents, Up and Down between models, Left and Right change the effort, and typing searches. An agent's models show once abc has opened it on this machine (`chat/models.json` under the state folder). Picking another agent's model ends this session and opens one there, carried on as `--carry-on` does; what you had typed stays in the prompt. If abc was asking before the agent acted, the new session starts in a mode that asks too. It is refused, with one line, while a turn, a sub-agent or a bridge job is running.

abc keeps those lists current by itself: a few seconds after a window opens, and every four hours, it asks each agent on the PC what your plan offers now. No message is sent, so no plan is used. A line says when a model is new or gone, and the bridge tells the lead agent the same names the next time a session starts. Once a day it also looks whether Claude Code or Codex has a newer version.

Images. Alt+V pastes the image in the clipboard into the prompt. Ctrl+V does the same where the terminal passes the key on (and pastes the text copied in abc itself when the clipboard holds no image or cannot be read); Windows Terminal keeps Ctrl+V for its own paste, so use Alt+V there. Pasting the path of an image file (`.png`, `.jpg`, `.jpeg`, `.gif` or `.webp`), or dragging the file into the terminal, attaches that file, sent as the kind of picture its first bytes say it is (a file whose bytes are no PNG, JPEG, GIF or WebP picture is refused with one line, whatever its name); with Windows' file manager, a copied image file is attached by Alt+V too. The image shows in the prompt as a mark, `[Image #1]`, `[Image #2]` and so on, where the cursor was. The mark goes with the text: the agent gets the text with its marks and the images in the order the marks stand, so you can write "compare [Image #1] with [Image #2]". Backspace right after a mark, or Delete right before one, removes the whole mark. A message of images alone is sent too. A message that waits (in the queue, going into a running turn, put back in the prompt) keeps its images, and so does one you recall with Up while the window is open, as long as the window still holds its image (see the limit of 20 below); the history on disk keeps only the text, so in a later window a mark is plain text (a window numbers its images after the marks in the history it loaded). One image can be at most 5 MiB and a message's images 20 MiB together; a larger one is refused with one line saying its size and the limit, and nothing is resized. The window holds at most 20 images (60 MiB) at once for messages not yet sent. Claude Code, Codex and agy (when the agy you run offers images) take images; on NVIDIA, or an agy without the offer, the key says the agent takes no images and a pasted path stays text. A reopened Codex session shows `[Image]` where an earlier message had a picture, or the message's own marks.

Commands that work with every agent:

| Command | What it does |
|---|---|
| `/status` | One block about the session: the agent and its version, the session id, the session's name when it has one, the folder, the model, effort and mode, the context used and left, the usage limits the agent has reported, and how many MCP servers it has. It asks the agent nothing, so it shows what the footer already knows. |
| `/usage` | One block about what the session has used, with the limits read from the agent now: the context used and left, each limit window with a bar, how much of it is used, when it resets (in your local time, with the date when it is not today) and its status when the agent gives one, the last turn's tokens, and the session's cost so far when the agent reports one. A limit with a long name has its name on one line and its figures under it. The bar is empty only at nothing used and full only at nothing left. Under it, the other plans: what is left of each, whichever agent you are using. It shows at once and fills in as the answers come. Once the session has ended it shows what abc knew of its own agent and reads only the plans. See below for what each agent reports. |
| `/mcp` | The session's MCP servers and the state of each, or one line when there are none. |
| `/fast` | The agent's own faster tier, on or off for this session, where the agent offers one (see below). |
| `/rc [name]` | Puts this chat on your phone, through Discord; `/rc off` takes it off and deletes its thread there ([From your phone](#from-your-phone-discord)). |
| `/update` or `/install` | Installs the newer Claude Code or Codex abc found, once this window has closed. `/update always` does it unasked from then on, `/update ask` goes back to saying so first, `/update off` stops looking. Antigravity updates itself. |
| `/jobs` | Which model each kind of sub-agent job goes to. `/jobs edit terra` gives a kind a model of your choice (`/jobs edit terra medium` with a level), `/jobs edit auto` gives it back to abc. |
| `/model`, `/effort`, `/mode` | A picker, or the value given after the command. |
| `/tasks` | Puts the keyboard on the sub-agent rows (see below). |
| `/clear`, `/help`, `/exit` | Clears the screen (with Claude Code, its conversation too; with Codex, starts a fresh session, see below), lists the shortcuts and commands, leaves abc. |

With Claude Code, its own commands (`/compact`, `/context` and the others its menu lists) are sent to Claude Code, as before; `/status`, `/mcp` and `/usage` are abc's.

What `/usage` reads from each agent:

- **Claude Code.** abc asks Claude Code for its usage. The limits are the 5-hour session, the week for all models, and a week for one model when the plan has one ("Week, Opus"). Claude Code also sends a window by itself during a turn, and abc keeps it.
- **Codex.** abc asks Codex for its rate limits: the 5-hour window and the week, each labelled by the length Codex reports for it, and any further limit Codex lists under another name. With an API key Codex reports none, and `/usage` says none are reported.
- **NVIDIA.** NVIDIA reports no limits, and `/usage` says so. The context is shown as before.
- **OpenRouter.** abc reads the key and shows today's free requests as one limit that ends at 00:00 UTC: the share used, then the counts, for example "44 of 1000 used, 956 left". When the key cannot be read, or its credit limit is not 0, one line says so.
- **agy.** agy reports its limits only through its own command, so abc runs `agy usage --json` in the background, with the same agy and environment as the session. It takes some seconds. Each limit agy names is one line, under agy's names for its group and for the limit (`Gemini Models: Weekly Limit`). The read is of the account agy itself is signed in to: `agy usage` takes no folder to read from, and a session started with `--gemini-dir` gets one line saying whose limits these are. If agy does not answer within 30 seconds, abc ends it and says the limits were not read.

**The other plans** are read by the bridge's own reader, the one the picks of a model for a job go by, and only when you type `/usage`. Each shows the figure kept from the last read, with its age, until its new one is in; agy takes the longest. A plan whose agent is not installed or not signed in has one line that says so, and one that could not be read now keeps its last figure and says why. Claude Code does not say which of the two it is when it has no figure: "not signed in, or a plan that reports none". A plan with no 5-hour limit, as Claude's largest has none, shows its week alone.

The limits belong to the account, not the session: `/clear` and `/resume` keep them, and a read still on its way goes on. The last turn's tokens and the cost belong to the session and are cleared by a switch. A second `/usage` while the limits are still being read says so, and both fill in when the answer comes. On Codex and NVIDIA the last turn's tokens are the whole turn's, every model request in it counted; a command that ran no model leaves them as they were.

#### When a limit stops the conversation

- **The 5-hour limit.** abc asks the plan when it resets, shows "Resuming at 14:30 · esc to cancel" above the prompt, and then sends "continue" itself, once, into the conversation as it is, however long the wait was. When the limit stops it again and you have written nothing in between, abc asks you. The wait is lost when you close the window or the PC is shut down; a PC that slept goes on soon after it wakes.
- **The week's limit.** abc asks: carry on when it resets, or stay stopped.
- **Meanwhile** abc sends nothing by itself. A message you queued, and the news of a job that ended, go after "continue". A message you send ends the wait: what you had queued goes first, then it. Ctrl+Enter on an empty prompt sends what is queued. A move to another agent ends the wait too and takes the queue along, and another model of the same agent is judged by its own plan. Esc, or no to the question, puts what was queued back in the prompt.
- **When the plan does not say** which limit it was, or when it resets, abc says so and does not carry on.
- **Only the conversation is carried on.** A job started with `abc agent` that its plan refused ends there, and for the next hour abc picks a model of another plan for the jobs that name none, as the bridge does. When no other plan can take the job, the one that refused is tried again.

#### The faster tier: /fast

Some agents offer a faster service tier that uses more of your quota. `/fast` turns it on or off for the session: `/fast` alone switches it, `/fast on` and `/fast off` set it. abc offers it only where the session says it exists, and in the agent's own words: one line says it is on, with the agent's own description of what it costs ("Fast is on: 2x speed, increased usage."), or that it is off. While it is on, the bottom line shows its name, dim, beside the model, and `/status` has a row for it. It counts from the agent's next step or turn, as the agent applies it, and works while a turn runs. In a session that offers none, `/fast` says "This session has no faster tier." and does nothing.

It is never saved. `/config` has no row for it, and every session starts with the tier the agent gives it, which is off unless the agent has it on itself. This is on purpose: it costs more quota, so you ask for it each session. `/clear` and `/resume` take what the new session reports; nothing is carried over.

- **Codex.** Each model lists its own tiers. abc offers the first one the model in force lists, under Codex's name for it ("Fast") and with Codex's description, which differs by model ("2x speed, increased usage", "1.5x speed"). Switching to a model that lists another description, or none, updates the offer. If Codex runs the session on another service tier than that one (`service_tier = "flex"` in Codex's config), abc does not show it as fast: one line names the tier, `/fast on` replaces it, and `/fast off` leaves it alone. Under a model that lists no tier, a tier counts as fast only when another model offers it (one left on from before a model switch, which `/fast off` turns off); any other tier of Codex's is not shown as fast there, one line names it, and `/fast` says the model offers none. If Codex changes the tier by itself, abc shows it.
- **Claude Code.** Not offered. Claude Code's fast mode runs on usage credits bought apart, and Claude Code gives abc no way to read or set it. With Claude Code, `/fast` is abc's command, so Claude Code's own `/fast` cannot be sent from abc's screen.
- **NVIDIA**, **OpenRouter** and **agy.** None has a faster tier, and `/fast` says so.

With Codex, abc adds three commands of its own, since Codex runs none for an outside client:

- `/compact` makes Codex compact the conversation to free context. It runs as a turn: the screen goes busy, a line says the conversation is being compacted and another that it was, and the context meter updates. Esc stops it as it stops any turn: a compaction stopped as it began left the conversation as it was, and one stopped later has not been tried. Codex still remembers what was said before. While a turn runs, `/compact` does nothing and one line says to wait for the turn to end, because Codex would stop the running turn to compact. A message you send while the compaction runs waits and goes out as the next message.
- `/rename NAME` gives the session a name, which `/status` shows and a reopened session keeps. It works while Codex is in a turn too. `/rename` alone says the name, or that there is none. A name of spaces only is refused by Codex, with one line saying so.
- `/review` has Codex review your uncommitted changes (staged, unstaged and untracked files), and `/review NAME` the changes against the branch NAME. Anything typed after `/review` is read as a branch name; a review of a commit or with instructions of your own is not offered. A review runs only when you type the command: abc never starts one by itself. It runs as a turn: a line says what is being reviewed, Codex's commands show as steps, and the review comes as its reply. Esc stops it as it stops any turn, a command the reviewer was running is ended by Codex, and Codex then says the review was interrupted. While it runs, a message you send waits and goes out as the next message. Codex itself checks nothing (asked to review against a branch that does not exist, it ran a whole review to say so), so abc checks first with `git` in the session's folder and sends nothing to Codex when the folder is not in a Git repository, when `/review` finds nothing staged, unstaged or untracked, when NAME is no branch or commit Git knows or starts with `-`, or when `git` is not installed or does not answer within five seconds: one line says which (with `abc -p`, that line is a refusal and the exit code is 1). A folder so large that Git cannot list its changes in that time does not hold a review back: the review starts. A review runs in the mode you had chosen when you typed it, and if you switch to another session while `git` checks, nothing is reviewed and one line says to run `/review` again. While a turn runs, `/review` does nothing and one line says to wait for the turn to end. In a reopened session a review shows as one past turn: a line saying you ran `/review` and of what, its steps and the review.

With Codex you can also change sessions without leaving the window:

- `/clear` starts a fresh Codex session in the same window, with the folder, model, effort and permission mode you are in. The session you leave stays saved and can be opened again.
- `/resume` lists the Codex sessions of this folder, newest first, whichever app made them: each row shows the session's name (or the start of its first message when it has none), how long ago it was used and the app that made it, and the session you are in is marked. Up and Down move, Enter or a number opens one, Esc closes the list and changes nothing. A "More sessions" row loads the next 25. A session open in another window is listed too, but opening it is refused with one line, and you stay where you were.
- `/resume ID` opens that session directly.

Opening a session clears the screen and shows its earlier conversation as `--resume` does, with the same limits, and the session goes on with the model and effort it last had. The permission mode stays the one the window is in: a session's own mode is not taken back, and full access never comes back by itself. While a turn runs, or while sub-agents of the conversation are still running (bridge jobs and Codex's own sub-agents alike), `/clear` and `/resume` do nothing and one line says how many are running and that you can stop them (Ctrl+T, then x) or wait for them; nothing is stopped by itself. They are also refused, with one line, while abc is still switching the permission mode (a switch still unanswered or waiting its turn), while it is ending the commands a stopped sub-agent left running, or while a sub-agent has been given work it has not started yet. Each of these holds for at most 30 seconds (a mode switch waiting behind another gets its own 30 seconds once it is sent); after that one line says what was not confirmed (for a stopped sub-agent, that its commands may still be running), and the switch is allowed. In plan mode, a fresh or opened session is set to plan before you are moved to it; if Codex does not answer that within 30 seconds, one line says so and you stay where you were. A session that a running Codex job still writes to (a bridge job, or another window) is refused, as Codex reports it in use. A refused switch leaves the screen as it was, and a message you queued meanwhile is sent once the refusal is shown. `/status` and the line printed on exit name the session the window is in. With Claude Code, `/clear` works as before and `/resume` is sent to Claude Code.

When you leave abc after a session that had at least one turn, or one you reopened, it prints one line with the command that reopens it, such as `abc --orchestrator codex --resume <id>` (with Claude Code, `abc --resume <id>`). Run it in the folder you ran abc in; with Codex a session reopened from another folder works there from then on, as described above. Nothing is printed when the session never started or had no turn, since no recording showed such a session could be reopened.

Sub-agents and other background tasks are listed under the footer while they run, each with the name it was given, its backend, how long it has run and what it is doing. An ended task leaves the list after half a minute.

- An ended task shows `✓ done` (or how it failed) and its row leaves after 5 seconds.
- Ctrl+T, or `/tasks`, puts the keyboard on the list and shows the ended tasks again. Up and Down move, Esc goes back to the prompt.
- Enter opens the sub-agent: its transcript takes the place of the conversation and grows while the job runs. The prompt, an approval and the footer stay where they are. Esc goes back to the conversation and does not interrupt the agent. Sending a message goes back too.
- `x` stops the task. For a bridge job this cancels the job.

A bridge job's transcript is read from the job's stream log under the state folder, so the app and the bridge it talks to must use the same `AGENT_BRIDGE_STATE_DIR`. A log that already holds more than 500 events opens on its newest part; `agent-bridge watch JOB_ID` prints all of it.

With `--orchestrator codex`, each sub-agent Codex starts through the bridge gets a row too. When Codex waits for the job, the row finds the job's log within a second or so, and can be opened and stopped from then on. If the app and the bridge use different state folders, the row only learns the job when Codex's call returns, so until then it shows no activity and `x` asks you to stop the turn instead. Stopping the turn also stops the jobs that turn started and that are still running, whether Codex was waiting for them or not; jobs started by earlier turns go on. Closing the app cancels the sub-agents still running whose job it knows, waiting up to five seconds for the bridge to confirm, so they are not left marked as running. A job whose row never learned its id (the state folders differ and Codex was still waiting for it) is not cancelled.

Codex also starts sub-agents of its own, without the bridge. Each one gets a row too, marked "Codex sub-agent", with its task label (such as `alpha`), its model and what it is doing now: the command it runs or the first line of what it writes. Its name (Codex gives each one, such as Einstein) is on the row from the start, as soon as Codex answers abc's question for it. Its work never shows in the conversation; Enter opens its transcript, from what abc kept of it since it started, and it grows while the sub-agent works. When it finishes, its answer is printed in the conversation under a line saying whose it is, even when it outlives the turn that started it. Codex may give a sub-agent more work later; its row then runs again.

- Stopping the turn also stops each of Codex's sub-agents that turn started and that still run, and the commands they started. Sub-agents of earlier turns go on.
- `x` on one stops it and its command, and then abc tells Codex in one line, shown in the conversation, that you stopped it and that it must not be started again. When no turn is running, or the turn you pressed x in has ended by the time the sub-agent stops, nothing is told and one line says so.
- An approval a Codex sub-agent asks for is shown in the turn with its title starting "Sub-agent:". One that comes with no turn running is refused at once.
- Closing the app ends them: Codex stops their work when it closes.
- A reopened session shows one line for each sub-agent a turn started, with its label and model; their transcripts are not loaded.

`--orchestrator nvidia` talks to NVIDIA's hosted model through Codex's app-server. It uses the bridge's own NVIDIA settings: the base URL, the model, the variable that holds the key, and the Codex home in `AGENT_BRIDGE_NVIDIA_CODEX_HOME` (`~/.codex-nvidia` by default), kept apart from your usual Codex home. It needs Codex installed and the key set, in the variable the bridge's settings name (`NVIDIA_API_KEY` by default), in the terminal that starts abc. With no key, abc says so in one line and starts nothing. The README's [Set up the key](../README.md#set-up-the-key) and [Settings](../README.md#settings) say how to get the key and what each setting does. This route is the Codex route with another provider, but not everything the Codex route does has been tried on it: what follows is what was recorded or tested here. Sending a message into a running turn, Stop while Codex runs a command of its own, `/rename` and switching the mode during a session were tried in the live check and work as on the Codex route.

- The model picker shows the configured NVIDIA model first, with the efforts low, medium, high and xhigh. Once the session is ready abc asks the endpoint which models your key can use (`GET <base URL>/models`, with the same key, a few seconds at most, nothing waiting for it) and adds those that can chat, marked untested: the list does not say which of them work as a coding agent, which needs tool calls over the Responses API. Embedding, rerank, reward, guard, speech, image and video models are left out by their names. If the endpoint does not answer with a list, the picker keeps the configured model alone. Once the bridge's record of which models answer knows some of them (see the README's [Which models work](../README.md#which-models-work)), the picker lists those known to work first and marks the rest with what was found and when. abc checks them once a day while a window is open, beside its reading of the lists, and nothing waits for it. A session that opens on a model the record says is down, or not on the API Codex uses, says so in one line and names a model known to work, to pick with `/model`; the model is not changed. `/model NAME` takes any name and sends it as asked. A new session starts with the bridge's NVIDIA effort (`AGENT_BRIDGE_NVIDIA_EFFORT`) unless you give `--effort`, and a reopened one comes back with the model and effort it had.
- abc hands the bridge to Codex itself, with its tools approved, in every mode, so Codex never asks before it calls one. The bridge it starts reads the same settings and state folder abc does. In a session you start later in the same window (`/clear`, `/resume`), Codex starts the bridge only when the model first calls one of its tools, so its status appears then. A bridge that cannot start is one line with Codex's reason, once per session, and the session goes on without its tools.
- Sessions are kept in the NVIDIA home. `/resume` lists abc's own sessions of this folder there and the bridge's own NVIDIA jobs run in this folder, each row marked with the app that made it (`codex_exec` for a job). A job that ran in a worktree is not listed, since its folder is the worktree. A job's session opens like any other, in the window or with `--resume ID`, and keeps its own model and effort. A job still running cannot be opened: the line says the session may be in use by a bridge job and to try again when it is done. `--continue` opens only abc's own sessions. The line printed on exit is `abc --orchestrator nvidia --resume <id>`.
- When abc opens a folder on this route, Codex marks the folder trusted in the NVIDIA home's `config.toml` (`[projects.'<folder>']` with `trust_level = "trusted"`), unless that file already says otherwise. abc leaves Codex's line as it is. The bridge's NVIDIA jobs in a trusted folder then load its `.codex/config.toml` too, and start the MCP servers it names. To keep a folder untrusted, write `trust_level = "untrusted"` for it in that file first; Codex keeps it.
- Codex's own sub-agents work as on the Codex route: their rows, their answers in the conversation, Stop and `x`. Each row's label is the first line of its task, and the name Codex gives the sub-agent comes once its first turn has started. With the bridge's tools at hand the model often starts its helpers with the bridge's `run` instead: those are bridge job rows.
- What is not there. No images: the paste-image key says the agent takes none. No usage limits show, only the context: NVIDIA reports no plan or quota for an API key. Its free tier does refuse requests that come too close together, which ends a turn with "429 Too Many Requests"; a lighter model passed where the default model was refused, see [Known limits](known-limits.md). The context size is Codex's fallback for a model it has no data for (258,400 tokens), since NVIDIA's models are unknown to it. Codex's warning that it has no data for the model is shown once per session. `/status` names the route `nvidia` with Codex's own version.
- In a session started later in the same window, until the model first calls a bridge tool, `/mcp` shows the bridge as "not reported yet", since Codex has not started it yet for this one.

`--orchestrator openrouter` is the same route on OpenRouter's free models, with the bridge's OpenRouter settings: the model in `AGENT_BRIDGE_OPENROUTER_MODEL` (`z-ai/glm-5.3:free` by default), the key in `OPENROUTER_API_KEY_FREE`, and the Codex home in `AGENT_BRIDGE_OPENROUTER_CODEX_HOME` (`~/.codex-openrouter` by default). Set up the key as the README's [Set up OpenRouter's free models](../README.md#set-up-openrouters-free-models) says, in the terminal that starts abc. What differs from the NVIDIA route:

- The locks. Before Codex starts, abc reads the key and checks that its credit limit is exactly 0, and that the model's id ends in `:free` and OpenRouter's price list, read at most 5 minutes before, says 0 for every price of it. If not, nothing starts and one line says why. A check that passed counts for those 5 minutes; after that the next message, command or `/model` switch is checked again first, so a key whose limit was raised, or a model that now has a price, is refused then. Each other model you switch to with `/model` is checked the same way first, and a paid one is refused. A reopened session whose model abc does not know sends nothing until you pick a free model with `/model`.
- The picker offers only free models the price list prices at 0, those known to work first. The OpenRouter column in the picker of a window on another agent shows today's free requests.
- Codex's own sub-agents are off on this route, since a sub-agent could name a model of its own that no lock would check.
- No images: which free models take one is not checked.

With `--orchestrator agy`, a message can carry images when the agy you run offers them, as agy 1.5.27 does; with an agy without that offer the paste-image key says the agent takes no images. A reopened agy session shows its earlier messages as text only: agy does not give back their images, and a message that was only images is not shown (see [Known limits](known-limits.md)).

The tests of the app need the extra too: run `uv sync --extra chat` before `uv run pytest`.

### Chat with NVIDIA only

To chat with NVIDIA's hosted model in abc, with no host set up:

1. Install Codex, so the `codex` command runs, and get a key at [build.nvidia.com](https://build.nvidia.com/).
2. Install abc: with the [one-line install](#install-abc-with-one-line), or in a clone with `uv sync --extra chat`.
3. Set the key in the terminal you will start abc from. In PowerShell: `$env:NVIDIA_API_KEY = "<your-api-key>"`. In Bash or Zsh: `export NVIDIA_API_KEY='<your-api-key>'`. `setx`, and the steps in the README's [Set up the key](../README.md#set-up-the-key), reach only terminals opened after them, not the one already open.
4. Run `abc --orchestrator nvidia` (in a clone, `uv run abc --orchestrator nvidia`).

The key is Codex's: abc starts Codex with it, and Codex sends it to NVIDIA. abc hands Codex the bridge itself, with its tools approved, so you do not need `agent-bridge install` or any host for this. The sessions are kept in `~/.codex-nvidia` by default, apart from your usual Codex home. The rest of what this route does is above.

## Update and uninstall

### Update an existing install

These steps are written so that you can hand them to an agent on the machine: "pull and update agent-bridge as its docs say". Installed with the one-line install? Close abc and every agent window, run the one-liner again (see [Install abc with one line](#install-abc-with-one-line)), and skip step 1; in the steps after it, run `agent-bridge` in place of `uv run agent-bridge`.

1. In the cloned folder:

   ```
   git pull
   uv sync
   uv run pytest
   ```

   Every test should pass. They spend no quota.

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

# agent-bridge

Use more than one AI coding assistant without switching windows.

agent-bridge lets the coding CLI you're working in hand a task to another one on your machine and brings the answer back into the same chat. That task might be a review, a second opinion, some research or a contained edit.

It runs locally and uses the subscriptions you already have. You don't need API keys, a web app or a background service. The bridge starts when your CLI opens and stops when it closes.

## How it works

The bridge is a small MCP server that your CLI calls like any other tool. It starts the other CLI, hands over the task and passes the reply back.

```
you → your CLI → agent-bridge → another CLI → reply → your CLI → you
```

Most supported CLIs can sit on either side, so the one you type into today can do the work tomorrow.

## What you can do

- Get a review or a second opinion from a different model before you commit.
- Run several tasks in parallel across different models (up to 8 at once per window by default).
- Let another agent make changes in its own Git worktree, so your checkout stays untouched (on CLIs that support it).
- Pick up a conversation with an agent you started earlier.
- See how much of each subscription is left before you spend it, where the CLI reports it.
- Look back at everything the bridge has run, broken down by model and period.

## Supported CLIs

Throughout these docs, the CLI you type into is the **host** and the one doing the work is the **backend**. Support for each CLI is kept separate from the rest of the bridge, so the list can grow.

| CLI | Host | Backend |
|---|---|---|
| Claude Code (`claude`) 2.1.259 or newer | Yes | Yes |
| Codex (`codex`) | Yes | Yes |
| Antigravity (`agy`) 1.5.7 or newer | Yes (not yet tested as a host) | Yes, with models from several providers |
| Claude desktop app, in chats and Projects | Yes, set up by hand (not yet tested) | No |
| Any other stdio MCP client | Yes (set up from its docs, not yet tested) | No |

You need a host and at least one backend. They can even be the same CLI, if you want a fresh session of it to take a task. A CLI you haven't installed just shows up as unavailable, and everything else keeps working.

Developed and tested on Windows 11. macOS and Linux are supported in the code but haven't been run on real machines yet. See [known limits](docs/known-limits.md).

### Other hosts, not yet tested

The installer also has setup entries for these hosts. None has been tested end to end with the bridge. Some need a config snippet pasted by hand, and some have limits of their own, such as a reported 60-second tool-call limit in Cursor's CLI. See [other hosts](docs/install.md#other-hosts) for each one's details.

- OpenCode, Cursor, GitHub Copilot CLI, VS Code (GitHub Copilot)
- Gemini CLI, Qwen Code, Grok Build
- Kiro, Zed, Roo Code, Cline

Tried one? [Open an issue](https://github.com/Ashwin-RN/agent-bridge/issues/new) with the host and its version, your OS, and what happened when you called `run` and `jobs`.

## Setup

You do this once on each machine. None of it needs an API key.

1. **Install `uv`.** It installs and runs the bridge, and fetches Python 3.12 if the machine doesn't have it. Get it from the [uv install page](https://docs.astral.sh/uv/getting-started/installation/). You also need `git`.

2. **Install the CLIs you want and sign in to each once.** Open each one in a terminal and follow its sign-in prompt. A job sent to a CLI that isn't signed in fails with an authentication error. Then check that each one is on your `PATH`:

   ```
   uv --version
   git --version
   claude --version
   codex --version
   agy --version
   ```

   Skip any line for a CLI you don't use.

3. **Get the bridge and run its installer.**

   ```
   git clone https://github.com/Ashwin-RN/agent-bridge.git
   cd agent-bridge
   uv sync
   uv run agent-bridge install
   ```

   Leave this folder in place, because your CLIs run the bridge from its `.venv`.

   The installer finds the CLIs on your machine and shows a diff for every file it would change. It asks before each write and backs up anything it touches. It registers the bridge, raises tool-call time limits and sets tool approvals where a CLI needs them, and offers a status line where a CLI has one, plus two skills (`bridge-usage` and `bridge-routing`). To see all of that without writing anything, run `uv run agent-bridge install --print`.

4. **Add the suggested lines to your global instructions.** At the end, the installer prints the lines from [`skills/host-instructions.md`](skills/host-instructions.md). Paste them into each host's global instructions file. They tell your CLI to check quota and load `bridge-routing` before it hands work off. The installer never edits that file itself.

5. **Restart every open CLI window**, or reconnect `agent-bridge` in each one.

6. **Check the setup** with `uv run agent-bridge doctor`. It changes nothing, and suggests a fix for anything it flags.

Registering by hand, exactly what the installer writes and other MCP clients are covered in [docs/install.md](docs/install.md).

### Using it from the Claude desktop app

You can use the bridge from chats and Projects in the Claude desktop app, on the same machine. Chats in a browser or on mobile can't start it, because it's a program running on your computer. The installer doesn't cover the app yet. It takes a few lines in the app's config file, and the steps are in [Claude desktop app](docs/install.md#claude-desktop-app-chats-and-projects).

### Updating

```
git pull
uv sync
uv run agent-bridge install
```

Then restart all your CLI windows together, because a window left open keeps running the old code. The bridge updates its own database in `~/.agent-bridge`. More in [Update an existing install](docs/install.md#update-an-existing-install).

### Another machine

Follow Setup on the new machine. Here's what's shared and what stays local:

| | Shared or per machine |
|---|---|
| Subscription quota | Shared. It belongs to your accounts, so every machine draws from the same allowance |
| Job history, replies and quota readings | Per machine, in `~/.agent-bridge` |
| Registrations, skills and instruction lines | Per machine. The installer sets them up again |
| CLI sign-ins | Per machine |

## Check that it works

Open a fresh CLI window and ask:

> Ask agent-bridge which backends are ready to use.

A backend that's ready shows as both healthy and available, with its version. One that's installed but too old, or whose model list can't be read, shows as healthy but not available, with an error saying why. Where a backend offers a changing set of models, the reply lists today's.

## Using it

Talk to your CLI in plain words and it picks the right call. Mentioning agent-bridge and the CLI or model you want helps.

| You say | What happens |
|---|---|
| "Ask another model through agent-bridge whether this function has a race." | One job runs and the answer comes back |
| "Start a background agent to map how auth works in this repo, and carry on." | The job runs while you keep working, and your CLI picks up the reply when it's done |
| "Get my uncommitted changes reviewed by two different models." | Two reviews run in parallel |
| "Make this refactor in an isolated worktree." | The agent edits in its own worktree and you review the result before bringing it over |
| "How much quota is left?" | Remaining quota for each subscription, live where the CLI reports it, otherwise from its last job |

## Seeing what's running

- **In your CLI.** Where your CLI supports MCP background tasks, each job appears as its own task row and the reply is delivered when it finishes. Elsewhere, your CLI collects the reply itself.
- **Status line.** `uv run agent-bridge status --line` prints one line for your CLI's status bar while a job runs, and nothing when idle. `--lines` prints one line per running job:

  ```
  bridge: <backend> · <model> · <effort> · running 2m10s · reading jobs.py
  ```

- **Live view.** `uv run agent-bridge status --watch` shows running and recent jobs from every window until you press Ctrl+C. Run `uv run agent-bridge status` for a one-off snapshot, or add `--json` to get it as JSON.

## What to know about safety

- The bridge doesn't sandbox anything itself. Each CLI follows its own permission rules.
- Read-only mode is enforced by the CLI where it has a mode for it. Where it doesn't, read-only is only an instruction in the prompt, so check `git status` after a run that matters.
- By default, environment variables whose names look like credentials are stripped before a job starts. The filter checks names, not values, and some backends handle this their own way: see [docs/safety.md](docs/safety.md).
- The bridge itself never commits, pushes or merges. An agent in edit mode can commit, and not every backend blocks a push, so check its work before you bring it over.
- A task and the files it reads go to that CLI's provider, under your account there.
- Replies are stored as plain text in `~/.agent-bridge`.

Modes, worktrees, environment filtering and nesting limits are covered in [docs/safety.md](docs/safety.md).

## Documentation

| Page | What's in it |
|---|---|
| [Install](docs/install.md) | The installer, registering by hand, other MCP clients, skills, updating and uninstalling |
| [Backends and models](docs/backends-and-models.md) | Backend names, model shortcuts, defaults and plan rules |
| [Tools](docs/tools.md) | The five MCP tools: arguments, replies, paging, failures and retries |
| [Safety](docs/safety.md) | What a job can touch, environment filtering, worktree edits and nesting |
| [Quota and usage](docs/quota-and-usage.md) | Quota pools, reading quota and usage history |
| [Troubleshooting](docs/troubleshooting.md) | Common problems, timeouts and resuming a session |
| [Known limits](docs/known-limits.md) | What's untested or not yet handled |
| [Internals](docs/internals.md) | How it works inside, state on disk, environment variables and development |
| [Verification log](docs/verification-log.md) | Dated test runs behind the rules |
| [Hosts and backends](docs/hosts-and-backends.md) | Research notes on other CLIs and MCP clients |

## Contributing

Reports from hosts marked untested are the most useful thing right now (see [other hosts](#other-hosts-not-yet-tested)). Pull requests for new backends are welcome: [adding a backend](docs/hosts-and-backends.md#what-a-new-backend-costs-in-this-codebase) shows what one takes.

## License

MIT. See [LICENSE](LICENSE).

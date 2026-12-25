# abc, the Agent Base Console

One terminal window for your AI coding agents. `abc` talks to Claude Code, Codex, Antigravity (`agy`) or a hosted model, using the subscriptions you already have, and shows each sub-agent the agent starts as a row you can open, write to and stop. It runs on your PC; there is no web app and no background service.

## Install

On Windows, in PowerShell:

```
irm https://raw.githubusercontent.com/Ashwin-RN/agent-bridge/main/install.ps1 | iex
```

It needs Git on your PATH. If Git is missing, run `winget install Git.Git` first and open a new terminal. In Git Bash on Windows the line is `curl -LsSf https://raw.githubusercontent.com/Ashwin-RN/agent-bridge/main/install.sh | sh`. The same line is meant for macOS and Linux, but nothing has been run on a real machine there yet, and abc's window does not come with that install: only `abc -p` (one message, no window) and the bridge do. See [known limits](docs/known-limits.md).

The script installs `uv` if it is missing, installs abc with no admin rights, asks whether to connect the bridge to your agent CLIs and whether to turn on abc's work record and usage counts, and ends with `abc doctor`, which checks your setup and writes nothing. Its options are in [Install abc with one line](docs/install.md#install-abc-with-one-line).

## Sign in to your agents

abc drives the agent CLIs you have, so each one you want has to be installed and signed in: open `claude`, `codex` or `agy` once in a terminal and follow its sign-in. `abc doctor` says which are not ready and what to do about each. A CLI you don't have shows as unavailable, and the rest keep working.

## Start

Open a new terminal, so that it has the new PATH, then:

```
abc
```

To let the agent act without asking before each step:

```
abc --dangerously-skip-permissions
```

`abc --orchestrator codex` (or `agy`, `claude`, `nvidia`, `openrouter`) picks the agent, `abc -c` reopens the last session, `abc -p "message"` runs one message with no window, and `abc --demo` shows the window on a scripted session that spends no quota. Everything else is in [Chat app](docs/abc.md).

## Update

Close abc and every agent window that runs the bridge (Claude Code, Codex, agy), then run the install line again. abc and the bridge your agents run are an installed copy of their own, so a pull or a push of this repository does not change them: only the install line does. If an update fails because a window was still open, close them all and follow [the note on updating](docs/install.md#install-abc-with-one-line).

## What abc adds

abc tries to spend less of your plan than the agent's own CLI does on the same work. What it adds, all of it on your PC and, unless the line says otherwise, each with its own switch:

- **A smaller start on Claude Code**: the account connectors and three rarely used tool groups are left out until you put them back.
- **Your skills on every agent**: Codex, agy, NVIDIA and OpenRouter can open most of the skills you have for Claude Code, and so can sub-agents (no switch). Claude Code carries a shorter list of them, which `--claude-with skills` makes whole again. See [Skills](docs/abc.md#skills-abc-skill).
- **Your MCP servers on every agent**: one list (`abc mcp`), signed in to once, for every agent you talk to in the window. abc asks you before each call: once, for this chat, or always. Sub-agents get the tools you tick for them (Windows for servers that need a key or a sign-in).
- **Big command results kept outside the conversation** on Claude Code and Codex: the model gets the start and the end, and the whole text stays in a file.
- **A work record of each conversation** (`record.db`), which a later session, a sub-agent or another model looks up with `abc recall "question"` instead of working it out again. Claude Code, Codex and agy sessions are recorded, and each can look it up.
- **Carrying a conversation on** in a new session, on Claude Code, Codex or agy, from that record (`abc --carry-on`).
- **A fresh start** for a long Claude Code conversation after an hour's gap, from a short handover abc writes itself.
- **Counts of what each session used** (`/usage`, `abc doctor`): numbers only, never content.

The work record, carrying on, the fresh start and the counts are off until you turn them on: answer yes when the install script asks, or run `abc migrate --apply` later.

How far this goes today, measured with one run a task on 13 and 14 December 2026: abc sent 25% fewer tokens than Claude Code by itself, and 3% fewer than Codex by itself, which is 22% and 17% less at list prices. It was level with agy by itself. On 15 tasks of the public Terminal-Bench, three times each on 25 December 2026, abc solved 41 of 45 and Claude Code by itself 39, and abc sent 10% fewer tokens at the same cost; the two sides turned out not to be set up alike, so abc's will be run again. The dated runs are in the [verification log](docs/verification-log.md), and what is missing in [known limits](docs/known-limits.md).

## agent-bridge, abc's lite version

The same thing used from inside another CLI: agent-bridge lets the coding CLI you're working in hand a task to another one on your machine and brings the answer back into the same chat. That task might be a review, a second opinion, some research or a contained edit. The one-line install above includes it; the rest of this page is about using it without abc's window.

It runs locally and uses the subscriptions you already have. You can also use a [hosted model API](#hosted-model-apis) with a key. The bridge starts when your CLI opens and stops when it closes.

### How it works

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
| Codex (`codex`) | Yes | Yes. [API-key jobs](#hosted-model-apis) use this CLI and a key without a subscription or CLI sign-in |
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

You do this once on each machine. Follow [Hosted model APIs](#hosted-model-apis) to set up key-based jobs.

The [one-line install](#install) at the top already does this. The steps below set up the bridge alone, from a clone.

1. **Install `uv`.** It installs and runs the bridge, and fetches Python 3.12 if the machine doesn't have it. Get it from the [uv install page](https://docs.astral.sh/uv/getting-started/installation/). You also need `git`.

2. **Install the CLIs you want.** For each subscription backend you plan to use, open its CLI in a terminal and follow its sign-in prompt. A subscription job sent to a CLI that isn't signed in fails with an authentication error. Then check that each one is on your `PATH`:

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

### Updating a clone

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
| Hosted API key and settings | Set them on each machine where you run key-based jobs |

## Hosted model APIs

| Backend | Aliases | CLI | Default endpoint | Default model |
|---|---|---|---|---|
| `nvidia` | `nemotron`, `nim` | `codex` | NVIDIA hosted API | Nemotron 3.5 Super |
| `openrouter` | none | `codex` | OpenRouter, free models only | GLM 5.3 (free) |

Each backend uses a key to run the CLI against an API compatible with the OpenAI
Responses API. Pass a model ID the endpoint serves as `model` to override the default,
or a short name such as `super` or `qwen`: the bridge finds the model it names among
those it knows (see [Which models work](docs/backends-and-models.md#which-models-work)).
To chat with one in abc, see `abc --orchestrator nvidia` and `abc --orchestrator openrouter` in [abc's manual](docs/abc.md#nvidia);
to chat with NVIDIA with no host set up, follow [Chat with NVIDIA only](docs/abc.md#chat-with-nvidia-only).

The key, OpenRouter's three locks against a paid call, the settings, which models work and other endpoints are in [API-key backends](docs/backends-and-models.md#api-key-backends).

## Check that it works

Open a fresh CLI window and ask:

> Ask agent-bridge which backends are ready to use.

A backend that's ready shows as both healthy and available, with its version. One that's installed but too old, or whose model list can't be read, shows as healthy but not available, with an error saying why. Where a backend offers a changing set of models, the reply lists today's. For key-based jobs, also check [key presence](docs/backends-and-models.md#set-up-the-key).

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
- **Status line.** `agent-bridge status --line` (in a clone, `uv run agent-bridge status --line`; the same goes for the commands below) prints one line for your CLI's status bar while a job runs, and nothing when idle. `--lines` prints one line per running job:

  ```
  bridge: <backend> · <model> · <effort> · running 2m10s · reading jobs.py
  ```

- **Live view.** `agent-bridge status --watch` shows running and recent jobs from every window until you press Ctrl+C. Run `agent-bridge status` for a one-off snapshot, or add `--json` to get it as JSON.

## What to know about safety

- The bridge doesn't sandbox anything itself. Each CLI follows its own permission rules.
- Read-only mode is enforced by the CLI where it has a mode for it. Where it doesn't, read-only is only an instruction in the prompt, so check `git status` after a run that matters.
- By default, environment variables whose names look like credentials are stripped before a job starts. The filter checks names, not values, and some backends handle this their own way. The bridge server passes each hosted API key only to its own backend's job CLI, even with `AGENT_BRIDGE_CHILD_ENV=inherit` or a keep-list entry. See [docs/safety.md](docs/safety.md).
- The bridge itself never commits, pushes or merges. An agent in edit mode can commit, and not every backend blocks a push, so check its work before you bring it over.
- A task and the files it reads go to the job's model provider. For key-based jobs, that's the operator of the configured endpoint.
- Replies are stored as plain text in `~/.agent-bridge`. So are abc's work record (`record.db`) and the big command results it keeps (`results/`): they stay on your PC, and a model reads the record only when it runs `abc recall`. See [abc's work record](docs/safety.md#abcs-work-record).

Modes, worktrees, environment filtering and nesting limits are covered in [docs/safety.md](docs/safety.md).

## Documentation

| Page | What's in it |
|---|---|
| [abc's manual](docs/abc.md) | Using abc: options, keys, commands, settings, skills, sub-agents, your phone, themes, the parts that save tokens, the work record, what differs by agent, print mode and `abc doctor` |
| [Install](docs/install.md) | The one-line install; the bridge alone, from a clone or by hand; other MCP clients; updating and uninstalling |
| [Backends and models](docs/backends-and-models.md) | Backend names, model shortcuts, defaults and plan rules; NVIDIA's and OpenRouter's hosted models, their keys and settings |
| [Tools](docs/tools.md) | The five MCP tools: arguments, replies, paging, failures and retries |
| [Safety](docs/safety.md) | What a job can touch, environment filtering, worktree edits and nesting; what abc stores and what reaches a provider |
| [Quota and usage](docs/quota-and-usage.md) | The quota pools, reading quota and usage history |
| [Troubleshooting](docs/troubleshooting.md) | Common problems, timeouts and resuming a session |
| [Known limits](docs/known-limits.md) | What's untested or not yet handled |
| [Internals](docs/internals.md) | How it works inside, state on disk, environment variables and development |
| [Verification log](docs/verification-log.md) | Dated test runs behind the rules |
| [Hosts and backends](docs/hosts-and-backends.md) | Research notes on other CLIs and MCP clients |

## Contributing

Reports from hosts marked untested are the most useful thing right now (see [other hosts](#other-hosts-not-yet-tested)). Pull requests for new backends are welcome: [adding a backend](docs/hosts-and-backends.md#what-a-new-backend-costs-in-this-codebase) shows what one takes.

A Hugging Face backend with its own name, quota pool and dashboard label would
let its models run alongside the existing API-key backends. Each of those is one
entry in [keyed.py](src/agent_bridge/backends/keyed.py), and
[the OpenRouter tests](tests/test_openrouter_backend.py) show the pattern. [Internals](docs/internals.md) explains how the adapters fit together.

## License

MIT. See [LICENSE](LICENSE).

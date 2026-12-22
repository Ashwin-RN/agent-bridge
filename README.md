# abc, the Agent Base Console

One terminal window for your AI coding agents. `abc` talks to Claude Code, Codex, Antigravity (`agy`) or a hosted model, using the subscriptions you already have, and shows each sub-agent the agent starts as a row you can open, write to and stop. It runs on your PC; there is no web app and no background service.

## Install

On Windows, in PowerShell:

```
irm https://raw.githubusercontent.com/Ashwin-RN/agent-bridge/main/install.ps1 | iex
```

It needs Git on your PATH. If Git is missing, run `winget install Git.Git` first and open a new terminal. On macOS, Linux or Git Bash the line is `curl -LsSf https://raw.githubusercontent.com/Ashwin-RN/agent-bridge/main/install.sh | sh` (written, but not yet run on a real machine: see [known limits](docs/known-limits.md)).

The script installs `uv` if it is missing, installs abc with no admin rights, asks once whether to connect the bridge to your agent CLIs, and ends with `abc doctor`, which checks your setup and writes nothing. Its options are in [Install abc with one line](docs/install.md#install-abc-with-one-line).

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

`abc --orchestrator codex` (or `agy`, `claude`, `nvidia`, `openrouter`) picks the agent, `abc -c` reopens the last session, `abc -p "message"` runs one message with no window, and `abc --demo` shows the window on a scripted session that spends no quota. Everything else is in [Chat app](docs/install.md#chat-app).

## Update

Close abc and every agent window that runs the bridge (Claude Code, Codex, agy), then run the install line again. abc and the bridge your agents run are an installed copy of their own, so a pull or a push of this repository does not change them: only the install line does. If an update fails because a window was still open, close them all and follow [the note on updating](docs/install.md#install-abc-with-one-line).

## What abc adds

abc tries to spend less of your plan than the agent's own CLI does on the same work. What it adds, all of it on your PC and each with its own switch:

- **A smaller start on Claude Code**: the account connectors and three rarely used tool groups are left out until you put them back.
- **Big command results kept outside the conversation** on Claude Code and Codex: the model gets the start and the end, and the whole text stays in a file.
- **A work record of each conversation** (`record.db`), which a later session, a sub-agent or another model looks up with `abc recall "question"` instead of working it out again. Claude Code, Codex and agy sessions are recorded, and each can look it up.
- **Carrying a conversation on** in a new session, on Claude Code, Codex or agy, from that record (`abc --carry-on`).
- **A fresh start** for a long Claude Code conversation after an hour's gap, from a short handover abc writes itself.
- **Counts of what each session used** (`/usage`, `abc doctor`): numbers only, never content.

How far this goes today: on the tasks it is measured on, abc sent about a fifth fewer tokens than Claude Code by itself and 3% fewer than Codex by itself, at 17% to 18% less list price on both, and is level with agy by itself. The dated runs are in the [verification log](docs/verification-log.md), and what is missing in [known limits](docs/known-limits.md).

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
| Hosted API key and settings | Set them on each machine where you run key-based jobs |

## Hosted model APIs

| Backend | Aliases | CLI | Default endpoint | Default model |
|---|---|---|---|---|
| `nvidia` | `nemotron`, `nim` | `codex` | NVIDIA hosted API | Nemotron 3.5 Super |
| `openrouter` | none | `codex` | OpenRouter, free models only | GLM 5.3 (free) |

Each backend uses a key to run the CLI against an API compatible with the OpenAI
Responses API. Pass a model ID the endpoint serves as `model` to override the default,
or a short name such as `super` or `qwen`: the bridge finds the model it names among
those it knows (see [Which models work](#which-models-work)).
To chat with one in abc, see `abc --orchestrator nvidia` and `abc --orchestrator openrouter` under [Chat app](docs/install.md#chat-app);
to chat with NVIDIA with no host set up, follow [Chat with NVIDIA only](docs/install.md#chat-with-nvidia-only).

### Set up the key

1. Get a key from your endpoint operator. For the default endpoint, get one at [build.nvidia.com](https://build.nvidia.com/).
2. Save the key in a user environment variable. Replace the placeholder with your key.

   | OS | Set `NVIDIA_API_KEY` |
   |---|---|
   | Windows | In PowerShell, run `[Environment]::SetEnvironmentVariable("NVIDIA_API_KEY", "<your-api-key>", "User")` |
   | macOS | Add `export NVIDIA_API_KEY='<your-api-key>'` to your shell profile (for example, `~/.zprofile` with Zsh) |
   | Linux | Add `export NVIDIA_API_KEY='<your-api-key>'` to the profile your shell loads (for example, `~/.bashrc` for interactive Bash) |

3. If you chose a different variable name, set `AGENT_BRIDGE_NVIDIA_KEY_ENV` to
   that name using the same method. The default is `NVIDIA_API_KEY`.
4. Fully restart every host window from an environment that has the new variables.
   A host started earlier keeps its old environment. The host starts the bridge
   over stdio and must pass the variables to it. If a desktop launcher skips
   your shell profile, start the app from a terminal that has the variables or
   set them in the app's launch environment.

   | Host | Where the variables must be visible |
   |---|---|
   | Claude Code | In the environment that starts the host and its stdio server. The server entry is in `~/.claude.json` or the project's `.mcp.json` |
   | Codex | In the host's environment. If agent-bridge runs on this computer, also add the names to `env_vars` under `[mcp_servers.agent-bridge]` in your user-level `config.toml`, keeping any names already there. For example: `env_vars = ["NVIDIA_API_KEY", "OPENROUTER_API_KEY_FREE"]`. If you chose your own key name, list that name and `AGENT_BRIDGE_NVIDIA_KEY_ENV` instead. Add any other `AGENT_BRIDGE_NVIDIA_*` settings you use. A list in a project's config replaces this one, and this one replaces a list in Codex's system config, so keep the names you need from it. Put names here, never the key itself |
   | Antigravity | In the environment that starts the CLI, app or IDE and its stdio server. The server entry is in `~/.gemini/config/mcp_config.json` or the project's `.agents/mcp_config.json` |
   | Claude desktop app | In the app's launch environment. Quit the app fully before reopening. See [desktop setup](docs/install.md#claude-desktop-app-chats-and-projects) |
   | Other stdio MCP client | In the environment passed to the server command. If the client filters variables, use its MCP environment settings to forward them |

5. In each restarted host, call `backends` and look for `key_present: true` on
   `nvidia`. This checks that the bridge sees a non-empty key. To check that the
   endpoint accepts it, and which models answer, call `backends(refresh_models=True)`
   (see [Which models work](#which-models-work)).

### Set up OpenRouter's free models

The `openrouter` backend runs OpenRouter's free models only. It needs a key made
for that alone.

1. At [openrouter.ai](https://openrouter.ai/), make a new API key and set its
   credit limit to 0. A key with any other limit, or none, is refused, and no
   job starts on it.
2. Save it in the user environment variable `OPENROUTER_API_KEY_FREE`, the same
   way as in step 2 above. The name is fixed. `OPENROUTER_API_KEY`, the usual
   name for a key with credits, is never read and never reaches a job.
3. Restart every host window, as in step 4 above. For a Codex host, add
   `OPENROUTER_API_KEY_FREE` to `env_vars`.
4. Call `backends(refresh_models=True)` and look for `key_present: true` on
   `openrouter`, today's free requests (`free_requests_today`) and the models
   that work.

Three locks stand between a job and a paid call. Each one stops it by itself:

- The key's credit limit at OpenRouter is 0, so OpenRouter itself refuses to bill it.
- Before every job the bridge reads the key (`GET /key`). Its limit must read exactly 0,
  or the job does not start.
- The model's id must end in `:free`, and OpenRouter's price list, read at most
  5 minutes before, must say 0 for every price of it. A paid model is refused
  before anything is sent.

Paid OpenRouter models are not supported: `"paid": ["openrouter"]` in abc's
settings file changes nothing. `usage(quota=True)`, `backends(refresh_models=True)`
and abc's `/usage` show how many free requests are used and left today.

### Which models work

A provider lists more models than it serves. NVIDIA lists some it has switched
off, and some that answer only on its chat API, which jobs cannot use. The
bridge keeps a small record of which models answered and when
(`chat/model_health.json` in the state folder), so it does not rely on a fixed
list.

- **The check.** One tiny free request to each listed chat model. It runs on
  `backends(refresh_models=True)`, when a job's default model is refused and no
  working model is known, and once a day while an abc window is open. It never
  runs before each job.
- **Jobs teach it.** A completed job marks its model as working. One the provider
  refuses marks it as down.
- **A job that names no model** runs on the default. If the provider refuses the
  default, the job runs once more on the next model known to work, and
  `model_notice` says so. A 429 on the default counts as a refusal too, unless
  OpenRouter's count of today's free requests says none are left; NVIDIA gives
  no such count, so there the job always moves once. A 429 never marks a model
  as down. A model you named is never swapped.
- **A refused model** comes back as `model_unavailable`, with a line that names
  the models known to work.
- **Short names.** `super`, `qwen`, `lightning` or `nemotron super` find the
  matching model, a working one first. This works in `run`, `abc agent --model`
  and `/jobs`.
- **Where to see it.** `backends` lists `models_work`, `models_not_working` and
  `models_checked_at` for each of the two backends. `abc doctor` shows the same in
  one row each. abc's model picker shows working models first and marks the rest
  with the reason.

### Settings

| Environment variable | Default | What it sets |
|---|---|---|
| `AGENT_BRIDGE_NVIDIA_MODEL` | `nvidia/nemotron-3.5-super-vl-120b-a12b` | Model used when the job omits `model` |
| `AGENT_BRIDGE_NVIDIA_EFFORT` | `high` | Default reasoning effort |
| `AGENT_BRIDGE_NVIDIA_KEY_ENV` | `NVIDIA_API_KEY` | Name of the variable holding the key. An invalid name stops the whole bridge from starting. Use letters, digits and underscores, starting with a letter or underscore |
| `AGENT_BRIDGE_NVIDIA_BASE_URL` | `https://integrate.api.nvidia.com/v1` | Base URL for the Responses API |
| `AGENT_BRIDGE_NVIDIA_CODEX_HOME` | `~/.codex-nvidia` | Separate home folder for this backend's CLI config, profiles and sessions. Keep it separate from your usual `CODEX_HOME` |
| `AGENT_BRIDGE_OPENROUTER_MODEL` | `z-ai/glm-5.3:free` | OpenRouter model used when the job omits `model`. It must be a free one, ending in `:free` |
| `AGENT_BRIDGE_OPENROUTER_EFFORT` | unset | Default reasoning effort on `openrouter`. Unset, none is sent |
| `AGENT_BRIDGE_OPENROUTER_CODEX_HOME` | `~/.codex-openrouter` | Separate home folder for the `openrouter` backend's CLI config and sessions |
| `AGENT_BRIDGE_HOST_LIMIT_SECONDS` | unset | The host's tool-call limit in seconds, used instead of the one read from the host's config. A value that is not a positive number is ignored. `abc --orchestrator nvidia` sets it to 600 for the bridge it starts, since that bridge cannot see the NVIDIA home's config |

OpenRouter's address and key variable are fixed: `https://openrouter.ai/api/v1` and
`OPENROUTER_API_KEY_FREE`. They are not settings, so the key goes nowhere else.

The bridge server sends the key only to `nvidia` job CLI processes, and
OpenRouter's free key only to `openrouter` ones. It leaves
each out of other jobs and health probes. The CLI leaves it out of the
environment of the model's shell commands, but a command may still be able to
read it from where you saved it. On Windows, commands in both sandboxes below
could read a saved user variable in testing. Use a key you can revoke. You can
resume only sessions started by the same backend. The `nvidia` quota pool has no
quota read-out; the `openrouter` pool shows today's free requests. `fast` is
unavailable on both.

On Windows, `nvidia` and `openrouter` jobs ask for Codex's MXC sandbox when it is available and
allowed, and the `unelevated` sandbox when it isn't. A managed Codex policy can
choose a different one. MXC and `unelevated` don't use the Windows accounts that
Codex's `elevated` sandbox sets up. Both blocked file writes in testing. MXC also
blocked a direct internet connection, but `unelevated` let one out. MXC stops
any background process a command leaves running when the command ends. Both were
tested with read-only `nvidia` jobs on one Windows 11 PC with Codex 0.172.0. The
`unelevated` test ran with MXC turned off.

Prompts and every file a job reads go to the endpoint operator, and on
`openrouter` also to the model's own provider. Keep private material and secrets
off hosted endpoints. Both free tiers have rate limits: OpenRouter's allows 20
requests a minute and a daily count, and one job makes several requests. Use them
for reviews, scoping and second opinions. Use another backend for long builds.

### Other endpoints

Use the same setup with the key variable below. Set
`AGENT_BRIDGE_NVIDIA_BASE_URL` to the matching URL. Set `AGENT_BRIDGE_NVIDIA_MODEL`
to a model the endpoint serves, or pass the ID as `model` on each job. Restart
the hosts and check `backends` again. Use `backend="nvidia"` in `run`.

| Endpoint | `AGENT_BRIDGE_NVIDIA_BASE_URL` | Key variable | Model example | Tested |
|---|---|---|---|---|
| NVIDIA hosted (default) | `https://integrate.api.nvidia.com/v1` | Your choice, such as `NVIDIA_API_KEY` | `nvidia/nemotron-3.5-super-vl-120b-a12b` | Yes, read-only on Windows 11 with Codex 0.172.0, and on this model on 2026-12-20 |
| [Hugging Face Inference Providers](https://huggingface.co/docs/inference-providers/integrations/codex) | `https://router.huggingface.co/v1` | `HF_TOKEN`, an access token with Inference Providers permission | `<org>/<repo>`, optionally with a suffix such as `:cheapest`, for example `deepseek-ai/DeepSeek-V4.1-Flash:cheapest` | Not yet run |
| [Local `transformers serve`](https://huggingface.co/docs/transformers/main/serve-cli/serving.md) | `http://localhost:8000/v1` | Any variable with a non-empty value, such as `LOCAL_MODEL_KEY` set to `local`. The bridge requires one | The model the local server loads | Not yet run |

- Each bridge process uses 1 set of settings and 1 endpoint at a time. Jobs
  and quota still say `nvidia`, the dashboard still says "NVIDIA free tier",
  and the backend's error guidance still says NVIDIA.
- An endpoint that bills by use is refused unless you allow it (see
  [Safety](docs/safety.md)), and its models are not checked: only NVIDIA's own
  endpoint, this PC and a private network are.
- The endpoint and model must support streamed Responses API requests with
  function tools. Codex has dropped Chat Completions support for custom
  providers. The bridge turns off Codex's web search tool for this backend.
- The Hugging Face router bills Responses API calls against Inference Providers
  credits. Buy credits or use credits included in a paid plan. Free accounts have
  no free monthly credits for this API. [Responses API guide](https://huggingface.co/docs/inference-providers/guides/responses-api)
- To run a model locally, run `pip install "transformers[serving]"`, then start
  `transformers serve`. Your machine needs enough memory to hold the model.
  [Serve CLI guide](https://huggingface.co/docs/transformers/main/serve-cli/serving.md)

## Check that it works

Open a fresh CLI window and ask:

> Ask agent-bridge which backends are ready to use.

A backend that's ready shows as both healthy and available, with its version. One that's installed but too old, or whose model list can't be read, shows as healthy but not available, with an error saying why. Where a backend offers a changing set of models, the reply lists today's. For key-based jobs, also check [key presence](#set-up-the-key).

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
- By default, environment variables whose names look like credentials are stripped before a job starts. The filter checks names, not values, and some backends handle this their own way. The bridge server passes each hosted API key only to its own backend's job CLI, even with `AGENT_BRIDGE_CHILD_ENV=inherit` or a keep-list entry. See [docs/safety.md](docs/safety.md).
- The bridge itself never commits, pushes or merges. An agent in edit mode can commit, and not every backend blocks a push, so check its work before you bring it over.
- A task and the files it reads go to the job's model provider. For key-based jobs, that's the operator of the configured endpoint.
- Replies are stored as plain text in `~/.agent-bridge`. So are abc's work record (`record.db`) and the big command results it keeps (`results/`): they stay on your PC, and a model reads the record only when it runs `abc recall`. See [abc's work record](docs/safety.md#abcs-work-record).

Modes, worktrees, environment filtering and nesting limits are covered in [docs/safety.md](docs/safety.md).

## Documentation

| Page | What's in it |
|---|---|
| [Install](docs/install.md) | The installer, registering by hand, other MCP clients, skills, updating and uninstalling |
| [Chat app](docs/install.md#chat-app) | abc, the Agent Base Console: the terminal chat app, its one-line install, options, commands, settings, vim mode, themes and `abc doctor`; the small start, big results, the work record and `abc recall`, carrying a conversation on and the fresh start |
| [Backends and models](docs/backends-and-models.md) | Backend names, model shortcuts, defaults, plan rules and API-key jobs |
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

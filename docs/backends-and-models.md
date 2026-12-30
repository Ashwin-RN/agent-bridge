# Backends, models and effort

## Backend names

| `backend` | Runs | Model when you name none | Quota pool |
|---|---|---|---|
| `codex` (also `gpt`, `openai`) | `codex` | `gpt-6.3-astra` at `high` effort | `codex` |
| `neon` (also `agy`, `gemini`, `antigravity`) | `agy` | `neon-high` | `agy_gemini` |
| `agy-claude` (also `agy-sonnet`) | `agy` | `claude-sonnet-high` | `agy_claude_gpt` |
| `agy-opus` | `agy` | `claude-opus-high` | `agy_claude_gpt` |
| `agy-gpt` | `agy` | `gpt-oss` | `agy_claude_gpt` |
| `claude` (also `claude-code`, `anthropic`) | `claude` | `sonnet` at `high` effort | `claude` |
| `nvidia` (also `nemotron`, `nim`) | `codex` with an API key | `nvidia/nemotron-3.5-super-vl-120b-a12b` at `high` effort | `nvidia` |
| `openrouter` | `codex` with OpenRouter's free key | `z-ai/glm-5.3:free`, no effort sent | `openrouter` |

The 3 `agy-` names are shortcuts for `neon` with a model already chosen. A `model` you pass takes precedence. Results use the canonical name: `neon`, `codex`, `claude`, `nvidia` or `openrouter`.

`agy-claude` and `claude` are different things. `agy-claude` is Claude served by Antigravity, on Antigravity's quota. `claude` is the Claude Code CLI itself, on your Claude plan.

## Model shortcuts on agy

Shortcuts carry no version number. The bridge reads the live list from `agy models` and picks the newest model that fits.

| `model` | Picks |
|---|---|
| `neon`, `neon-low`, `neon-medium`, `neon-high`, `neon-xhigh` | Gemini Neon at that effort. For builds, design and reviews |
| `hydrogen`, `hydrogen-medium`, `hydrogen-high` | Gemini Hydrogen. For reading and exploring a codebase |
| `flash`, `flash-low` | Gemini Flash. For quick, light checks |
| `carbon`, `argon` | Those Gemini families |
| `claude`, `claude-sonnet`, `claude-sonnet-medium`, `claude-sonnet-high` | Claude Sonnet |
| `claude-opus`, `claude-opus-medium`, `claude-opus-high` | Claude Opus |
| `gpt-oss` | GPT-OSS, at `medium` |
| A full id from `backends` | That exact model |

Rules worth knowing:

- A family with no effort means `high`, except `gpt-oss`.
- A bare effort such as `model="medium"` means Neon at that effort.
- `claude` alone means Sonnet.
- The pool follows the model: a name with claude, opus, sonnet, haiku, gpt or oss in it counts against `agy_claude_gpt`; everything else on `agy` counts against `agy_gemini`.
- If the effort you asked for does not exist for that family, or a full id has been retired, the bridge picks the nearest newest model and says so in `model_notice`.
- The bridge never moves a job from the Claude and GPT pool to the Gemini pool by itself. If no model in the pool you asked for is available, the job fails. Pass `allow_cross_pool_fallback=True` to allow the move.
- The model list is cached for 15 minutes in the state folder. If `agy models` cannot be reached and there is no cache, only a full model id runs.

## Codex model and effort

- The default is `gpt-6.3-astra` at `high` (it needs Codex CLI 0.177 or newer; an older Codex that does not have it falls back to its own default, and the reply says so in `model_notice`), whatever `~/.codex/config.toml` says about effort. This keeps a global `xhigh` there from applying to every delegated job.
- If your Codex config names a newer model of the same family, that one is used.
- `model="latest"`, `"default"` or `"auto"` lets Codex choose its own model.
- If Codex rejects the model, the job runs once more with Codex's own default, and `model_notice` says so.
- `effort` on a call overrides the default for that call.
- Codex does not report which model ran, so job replies and status lines show `model_source: "requested"` (or `"default"`).
- A job starts without the MCP servers set up in Codex and without your ChatGPT account's tools (see [Safety](safety.md)).

## Effort on agy

For `agy` the effort is part of the model name (`neon-medium`, `claude-opus-high`). You can name that model, or pass the family with `effort`: `backend="agy-opus"` with `effort="medium"` runs Opus at medium. An `effort` you pass wins over the one in the model name.

## Claude as a backend

`backend="claude"` runs `claude -p`, Claude Code's own headless mode, in the job's folder.

- **Models.** `sonnet`, `opus`, `haiku` or `fable` pick the newest model of that family; the CLI resolves the name, and the result's `model` shows what ran. A full model id is passed as it is. `model="default"` leaves the choice to the CLI's own setting.
- **Effort.** `low`, `medium`, `high`, `xhigh`, passed as `effort`. Names in the `agy` style also work: `opus-high` or `claude-sonnet-medium` are read as that model at that effort. An `effort` you pass wins.
- **Default.** `sonnet` at `high`, whatever your own Claude Code default is. Change it with `AGENT_BRIDGE_CLAUDE_MODEL` and `AGENT_BRIDGE_CLAUDE_EFFORT`.
- **Your plan.** A Claude job draws on the same 5 hour and weekly limits as your own Claude Code and claude.ai use. Anthropic's help page says so: signed in with a plan, "the Claude Agent SDK and `claude -p` still draw from your subscription limits".
- **Sign-in.** The bridge starts the unmodified `claude` binary, signed in the way you signed it in. It never reads, copies or forwards the login token, and it never passes `--bare`. Each person who installs the bridge signs in to Claude Code themselves, under their own agreement with Anthropic. Anthropic's rules for Claude Code say they do not "prevent an end user from signing in to the unmodified Claude Code binary with their own Claude subscription", and they forbid tools that "collect, store, or intermediate" those credentials for others. No page names a local tool that starts the binary for you, so read [their page](https://code.claude.com/docs/en/legal-and-compliance) before building anything on this for other people.
- **API keys.** With `ANTHROPIC_API_KEY` or `ANTHROPIC_AUTH_TOKEN` in the host's environment, Claude Code would bill that API account instead of your plan, without saying so. The bridge leaves both out of a Claude job's environment. Set `AGENT_BRIDGE_CLAUDE_AUTH=inherit` to pass them on. A run billed to a key says so in `model_notice`. The variable selected by `AGENT_BRIDGE_NVIDIA_KEY_ENV` is still reserved for `nvidia` jobs, and `OPENROUTER_API_KEY_FREE` for `openrouter` jobs.
- **What it loads.** Your `CLAUDE.md` files and settings, so repository rules apply. No MCP servers at all (`--strict-mcp-config`): a Claude subagent cannot reach your connectors, or the bridge.
- **No model fallback.** If the CLI rejects the model, the job fails with the CLI's message. Only a network or server error on a new `read_only` job is retried, once.

## API-key backends

The `nvidia` and `openrouter` backends use the same CLI as `codex`, each with a separate CLI home and a Responses API endpoint. `nvidia` defaults to the NVIDIA hosted endpoint; `openrouter` always uses OpenRouter's and runs its free models only. The key, the locks on OpenRouter, which models work, the settings and other endpoints each have a part below.

- Pass a model ID as `model`, or a short name (`super`, `qwen`, `lightning`, `nemotron super`): the bridge finds the matching model among those its record and the provider's list know, a working one first. A full ID with a `/` is sent as it is. `default`, `auto`, `latest`, `inherit` and `cli` all select the backend's default model. Set `AGENT_BRIDGE_NVIDIA_MODEL` or `AGENT_BRIDGE_OPENROUTER_MODEL` to change the default.
- The bridge keeps a record of which models answer ([Which models work](#which-models-work)). A model the record says is down, or not on the API jobs use, is refused before the job starts, with `model_unavailable` and the names of the models known to work. The record trusts a refusal for 6 hours, then tries the model again.
- A job that names no model runs once more on a model known to work when the provider refuses the default, and `model_notice` says so. A 429 on the default counts as a refusal, since Codex reports a limit on one model and the account's alike, unless OpenRouter's count of today's free requests (`GET /key`) says none are left; NVIDIA gives no such count, so there the job always moves once. A model you named is never swapped.
- On `openrouter` only ids that end in `:free`, priced at 0 in OpenRouter's price list (read at most 5 minutes before), run. A paid model is refused before anything is sent.
- Pass `effort` to override the default. The bridge shows the requested model in job replies and status lines.
- Resume a job on these backends with its `job_id` or a session ID known to belong to that backend. The `nvidia` quota pool tracks jobs and tokens without a remaining quota reading. The `openrouter` pool shows today's free requests, used and left, read from the key.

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
   | Claude desktop app | In the app's launch environment. Quit the app fully before reopening. See [desktop setup](install.md#claude-desktop-app-chats-and-projects) |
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

### Settings of the API-key backends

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
  [Safety](safety.md)), and its models are not checked: only NVIDIA's own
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

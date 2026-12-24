# Troubleshooting

Run `agent-bridge doctor` first to check backend CLIs, host registrations, timeouts, headless approval rules, the `bridge-usage` and `bridge-routing` skills, the state database and `AGENT_BRIDGE_PARENT_JOB`.

For abc, the Agent Base Console, run `abc doctor` first: it checks abc itself, the terminal, each agent CLI and its sign-in, and the bridge each agent starts, and gives a fix for each row that needs one (see [abc doctor](abc.md#abc-doctor)). It writes nothing itself (Codex, asked for its version and sign-in, keeps its own helper files under its home, as any `codex` command does).

## Common problems

| What you see | Likely cause and fix |
|---|---|
| The host does not list the bridge's tools | It was registered after the host started. Restart it, or reconnect from `/mcp`. Check the path with `claude mcp get agent-bridge`, `codex mcp list` or `agy mcp list` |
| In `codex exec`: "MCP tool call requires approval, but approval policy is never" | Nobody can approve a tool call there. Set `default_tools_approval_mode = "approve"` for the server in `~/.codex/config.toml` |
| In Codex, a tool call ends after 60 seconds | Codex's default tool timeout. Set `tool_timeout_sec = 600` for the server (or run `agent-bridge install --host codex`) |
| In Antigravity, a tool call is denied or waits for approval | MCP tools are in Ask mode until allowed. Add `"mcp(agent-bridge/*)"` to `permissions.allow` |
| `nested_bridge` | The call came from a subagent that the bridge itself started. That is refused on purpose: see [A bridge inside a bridge](safety.md#a-bridge-inside-a-bridge). If it comes from your own chat, `AGENT_BRIDGE_PARENT_JOB` is set in that host's environment: unset it |
| `abc` says that its window is not in this install | On macOS and Linux abc's window does not come with the install yet: `abc -p` and the bridge work there. On Windows the program is missing: run abc's [one-line install](install.md#install-abc-with-one-line) again |
| Plain `abc` does not start, and `abc doctor` says Claude Code is not found | Plain `abc` starts Claude Code. Install it, or start abc with an agent you have, such as `abc --orchestrator codex` |
| Running the one-line install again fails with "Access is denied", and `abc` no longer starts | A running abc or bridge holds files in uv's tool folder (Windows). Close abc and every agent window, then run it again with `-Force` or `--force`, as [Install abc with one line](install.md#install-abc-with-one-line) shows |
| `abc recall` says there is no record | The work record is not made yet (`abc migrate --apply`), it is off (`"record": "off"` or `--record off`), or the command was not run from the shell of an agent abc started: it knows its conversation only from the session id that shell carries. On NVIDIA nothing is recorded or read back. `abc doctor` says whether the record is on |
| A Codex session in abc starts with a line saying abc's hook is not trusted | Codex runs a hook only once you trust it. Run the command the line gives, open `/hooks` in Codex, trust abc's `PostToolUse` hook and quit. It comes back when abc is installed in another folder. See [Big results outside the conversation](abc.md#big-results-outside-the-conversation-codex) |
| A long Claude Code conversation in abc never gets a fresh start | It needs the work record and tracing, both made by `abc migrate --apply` and both on, a gap of an hour or more since the last call, and a conversation abc itself has counts for. `abc doctor` says in one line whether it can happen |
| `abc --carry-on` is refused | The line says why: the record off or not made, an id that names no conversation or more than one, a conversation of another folder, or one held on NVIDIA or OpenRouter, which have no record. Run abc in the conversation's own folder; `abc record` lists the ids |
| A tool error that reads only "Error executing tool ..." | A crash inside the bridge, not a refusal. The bridge's log on stderr has the traceback |
| The `claude` backend shows `available: false` and "too old" | Claude Code is older than 2.1.259. Update it |
| "... is a shell shim, which the bridge will not start" | On Windows, `claude` resolved to a `.cmd` file with no script the bridge could run directly. Set `AGENT_BRIDGE_CLAUDE_BIN` to `claude.exe` |
| Every `claude` job fails at once on a managed machine | The bridge passes `--strict-mcp-config`. Claude Code's docs describe setups with a managed MCP file where that flag is not accepted; not tested here |
| A `claude` job fails with `auth_error` | Claude Code is not signed in for that user. Run `claude auth login`, or `claude` and `/login` |
| A `claude` job in `read_only` ends with "denied" in its reply | It tried to write or to run a changing command. That is the mode working. Use `mode="edit"` if you meant it to change things |
| `command_found: false` for a backend | That CLI is not on `PATH`. Install it, or set `AGENT_BRIDGE_AGY_BIN`, `AGENT_BRIDGE_CODEX_BIN` or `AGENT_BRIDGE_CLAUDE_BIN` |
| `auth_error` on `codex` or `neon` | Sign in to the CLI in a terminal. If using key-based CLI sign-in, add its variable name to `AGENT_BRIDGE_CHILD_ENV_KEEP`. The hosted API keys are reserved for `nvidia` and `openrouter` |
| `nvidia` shows `key_present: false` or returns `auth_error` | Check that the configured variable has a valid key for the selected endpoint and that the host passes it to the bridge. Restart the host, then call `backends` again. See [Set up the key](backends-and-models.md#set-up-the-key) |
| The bridge fails to start with `Invalid AGENT_BRIDGE_NVIDIA_KEY_ENV` | Set it to a variable name such as `NVIDIA_API_KEY`, then restart the host. Put the key itself in the named variable |
| `nvidia` returns `quota_exceeded` | The endpoint may be rate limiting requests or rejecting them for lack of credits. Check the provider's limits or credit balance, or switch backends. The bridge has no quota reading for `nvidia` |
| `model_unavailable` with "is down at NVIDIA (DEGRADED)" | NVIDIA lists the model but has switched it off. Pick a model the line names as known to work, or leave `model` out. The bridge tries the model again after 6 hours |
| `model_unavailable` with "is not on the API jobs use" | The model answers only on the provider's chat API, and jobs need its Responses API (Kimi and MiniMax on NVIDIA were like this). Pick another model |
| "No model is known to work yet" | The record of which models answer is empty. Call `backends(refresh_models=True)`, or open an abc window, which checks once a day |
| A job ran on another model than the default, and `model_notice` says the default was refused | The default is down at the provider, so the job ran once on a model known to work. Set `AGENT_BRIDGE_NVIDIA_MODEL` (or `AGENT_BRIDGE_OPENROUTER_MODEL`) to one that works, as `abc doctor` lists them |
| `openrouter` shows `key_present: false` | `OPENROUTER_API_KEY_FREE` is not set where the host starts the bridge. `OPENROUTER_API_KEY` is not read. Set the free key and restart the host |
| `openrouter` returns `auth_error`: the key "has no credit limit" or "has a credit limit of ..., not 0" | Lock 2 refused the key. Set its credit limit to 0 at OpenRouter, or make a new key with limit 0, then restart the host |
| `openrouter` returns `auth_error` or `transient_service`: "the key check (GET /key) failed" | The key was rejected, or OpenRouter did not answer. No job starts until the key reads limit 0. Retry; if it goes on, check the key |
| `openrouter` returns `model_unavailable`: "is not a free OpenRouter model" or "does not say 0 for every price" | Lock 3 refused a paid model, before anything was sent. Name a model whose id ends in `:free`, or leave `model` out |
| `openrouter` returns `quota_exceeded` | The free tier allows 20 requests a minute and a daily count, and one job makes several requests. Wait, or check what is left with `usage(quota=True)` |
| `cli_error`: output ended without its final event | The CLI exited 0 but stopped before its final event (`turn.completed` for `codex`, `nvidia` and `openrouter`, a result event with status for `agy`, or `result` for Claude). Any partial `response` is kept. Read `response` and `stderr_tail`, check `backends`, and inspect `git status`/`git diff` on edit tasks before retrying |
| An `agy` job comes back with one line such as "I'll start by reading the files", or with no reply | `agy` denied an action it could not ask about, most often a shell command, and ended the turn. With no reply the job fails with `permission_error`; with a line of text it still reads `completed`. Resume it and tell it to use its file tools |
| The reply points to a report file instead of holding the answer | `agy` wrote its answer to a file in its own data folder. Open that file, or ask for the answer in the reply itself |
| `timed_out` on a job that was doing fine | The 300 second default. Pass a larger `timeout_seconds` |
| `timed_out` after a few seconds, with `provider_timeout_still_running` and an `error` about quota | The pool is out of quota; `agy` sometimes reports it this way. The `error` text gives the reset time. Use another pool until then |
| `prior_turn_uncertain` on a resume | The last turn on that session may not have stopped. See [Resuming a session](#resuming-a-session) |
| A resume ran on a different model than before | A shortcut backend such as `agy-opus` was passed on the resume. Pass plain `neon` or leave `backend` out |
| `usage(quota=True)` is slow, or a pool shows `priority: "unknown"` | The live CLI probes take time. Check `unread` for the reason. The `nvidia` pool always shows `unknown` because it has no read-out; `openrouter` shows `unknown` with today's free requests in its note |
| "must be cancelled from that window" | The job belongs to another open host window. Cancel it there |
| `owner_exited` | The host window that ran the job closed. For an edit job, check what it left, then run it again |
| `interactive_fallback` | `agy` wanted an approval. Use `codex` or `claude` with `mode="edit"` and `worktree=True` |
| `agy` jobs fail with `permission_error` on ordinary shell commands | `agy` is older than 1.5.7, or its `settings.json` pins a mode with `agentMode`. Update `agy`, or remove `agentMode`, so a headless run uses its default mode |
| `/bridge-usage` or `$bridge-usage` says the bridge is out of date | The bridge that host runs has no `usage` tool yet. Update it as in [Update an existing install](install.md#update-an-existing-install), then reconnect it in that host |
| The skill does not show up in a host | It is not in a folder that host reads, or the host started before it was copied. See [Install the skills](install.md#install-the-skills), then open a new chat |
| A Codex worktree job says it could not commit (`index.lock`, access denied) | Codex's sandbox refused the write to Git's own folder. The edits are in the worktree: commit them yourself |

## Timeouts and waiting

- `timeout_seconds` is the job's deadline: 300 seconds unless you set it, clamped to 10 through 3600. The clock starts when the job is queued, so waiting for a slot or for a session uses it up. At the deadline the subprocesses are killed and the job ends `timed_out`.
- `wait_seconds` is only how long the tool call waits (default `0`, max `300`). `run` returns a receipt right away when `wait_seconds=0` or when the wait expires before the job ends; collect the job with the `jobs` call in `next`.
- 300 seconds is tight for real work, and time spent queued comes off the same clock. Give jobs that read large files or do substantial work a larger `timeout_seconds` (see [verification log](verification-log.md#timeouts-and-large-reads)).
- Waits on `run` and `jobs` are automatically capped 10 seconds under the detected host's tool-call limit (and at most 300 seconds). An unrecognised host gets a conservative 20 second cap (`30 - 10`). Claude Code has no practical cap on stdio (and receives `run` as an MCP task row without waiting). A shortened wait whose job has not finished carries `wait_note`. `backends` reports `host` and `wait_cap`. The limit is read once when the host window starts its bridge: after raising a host's tool-call limit, restart that window.
- `agent-bridge install` sets Codex's `tool_timeout_sec` and Antigravity's `timeoutSeconds` to 600 seconds (up from defaults of 60 s and 180 s).
- If the host cancels a waiting `run`, that job is cancelled too. Background jobs are not cancelled when a waiting `jobs` call is cancelled.
- Each window runs at most 8 jobs at a time (`AGENT_BRIDGE_MAX_CONCURRENT`). More are queued.

## Resuming a session

Pass `resume_from` with a `job_id` or a `session_id`. The new turn continues that conversation.

- Carried over: the backend, the folder or worktree, the model, the effort and `parent_run`.
- With a `job_id`, leave `backend` out to use that job's backend. With a raw `session_id`, pass its backend: `neon`, `codex`, `claude`, `nvidia` or `openrouter`. A shortcut such as `agy-opus` brings its own model default and replaces the session's model.
- Leave `cwd` out. A resumed session stays in its recorded folder or worktree; a different `cwd` is ignored unless you also pass `relocate_cwd=True`.
- You may change the model. If that moves the session to another quota pool, `model_notice` says so.
- Resume on the original backend. A raw session ID must belong to an existing `nvidia` or `openrouter` job to resume there. Omit `extra_dirs` on `codex`, `nvidia` and `openrouter` resumes.
- Two turns on one session never run at once. The second waits, in any window, and the wait counts against its timeout.

If the earlier turn ended with `provider_state` `possibly_running` or `unknown`, the bridge will not resume by itself: the old turn may still be writing. The job fails with `prior_turn_uncertain`. Check that the old turn is over (for an edit job, look at `git status` and `git diff`), then resume with `confirm_prior_job_id="<that job_id>"`.

# Internals, configuration and development

## Key ideas

| Word | Meaning |
|---|---|
| Host | The CLI you are talking to, which calls the bridge: Claude Code, Codex, Antigravity or another MCP client |
| Subagent | One run of `codex`, `agy` or `claude` that the bridge starts for you |
| Backend | Which adapter runs the job: `codex`, `neon`, `claude` or `nvidia`. The last uses the `codex` CLI with an API key and a separate home folder |
| Model | The model the CLI is asked to use. Shortcuts such as `neon-high` or `claude-opus` pick the newest version for you |
| Effort | How hard the model thinks: `low`, `medium`, `high`, `xhigh`. Higher is slower and uses more quota |
| Quota pool | A group the bridge tracks usage against. There are 4 subscription pools and 1 API pool (`nvidia`) with no quota read-out |
| Job | One task handed to the bridge. It has a `job_id` such as `codex-1a2b3c4d` |
| Session | The conversation a job belongs to, kept by the CLI. A resume adds a turn to it |
| Mode | `read_only` (the default) or `edit` |
| Worktree | A separate Git checkout on its own branch for an edit job on `codex`, `claude` or `nvidia` |
| `parent_run` | A free label you choose to group related jobs, for example `auth-review`. You can filter jobs and usage by it |
| Window | One running host. Each has its own bridge process; they share one database |

## How it works inside

- **One process per window.** Each host window starts its own bridge over stdio. All of them, whichever CLI started them, share `bridge.db`, opened in WAL mode, so any window can list every job.
- **Task rows and progress.** Hosts that declare the MCP tasks extension (`io.modelcontextprotocol/tasks`, such as Claude Code) receive each `run` as a task row polled via `tasks/get` and cancelled via `tasks/cancel`. Other hosts receive receipts and, while a `run` or `jobs` call waits, MCP progress notifications carrying the job status line.
- **Host wait capping.** The server identifies its host from MCP `clientInfo.name` or its ancestor process, reads that host's configured or default tool-call limit, and caps `wait_seconds` 10 seconds below it (or 20 seconds for an unrecognised host). A host whose client name a real run confirmed is never picked from its process name when the client sends a different name: the Claude desktop app and Claude Code both run as `claude`, and only Claude Code has no cap.
- **No second level.** A bridge started inside a bridge job refuses `run`. It is found by a marker variable or by a bridge process among its parents.
- **Sessions take turns.** A turn claims its session in the database before it starts. A second turn on the same session waits for the claim, in any window.
- **One deadline.** Queueing, model lookup, worktree setup, the run and any retry all share the job's single deadline.
- **Cleanup.** On Windows each subprocess is placed in a Job Object before it runs, so the whole process tree dies with the job or with the bridge. On macOS and Linux each subprocess gets its own process group, ended with SIGTERM and then SIGKILL. A job reports `stopped` only after the bridge has checked the tree is gone.
- **Closed windows.** If a window dies, its unfinished jobs are marked `failed` with `owner_exited` the next time another window looks, and the session is held until you confirm that turn is over.
- **Usage counting.** `agy` runs are read from its JSON event stream and counted per turn, so a resumed session is not counted twice. Codex and Claude Code report their own token counts for each run.
- **Models.** Shortcuts are resolved against the live `agy models` list each time, so a new model version is picked up without a change here.
- **CLI subcommands.** With no argument, or with `serve`, `agent-bridge` starts the stdio MCP server. `status`, `watch`, `install` and `doctor` never start the server or open the job manager; `status` opens `bridge.db` read-only (`mode=ro`) and never writes to it, and `watch` reads only the files in `streams/`.

## What is kept on disk

Bridge state lives under `~/.agent-bridge` (or `AGENT_BRIDGE_STATE_DIR`).

| Path | What is in it |
|---|---|
| `bridge.db` | A SQLite database shared by every window of every host: jobs, sessions, usage and the last quota reading |
| `agy_models_cache.json` | The last model list from `agy` |
| `replies/` | Full replies written as `<job_id>.md` when a call passes `response_file=True` |
| `streams/` | Each job's raw CLI stream as `<job_id>.jsonl`, written while it runs. See [Stream log](#stream-log) |
| `worktrees/` | Worktrees made for edit jobs on `codex`, `claude` and `nvidia`. They stay until you remove them |

What to know about the database:

- Each job's full reply is stored in plain text (up to 200,000 characters), with the first 120 characters of its prompt, any error text, the folder paths and the token counts. The full prompt is not stored.
- The newest 500 jobs are kept; older finished ones are deleted. Usage counts are kept for good.
- The CLI sends requests to its provider or configured endpoint. CLI histories live in their own folders. The `nvidia` backend uses `~/.codex-nvidia` by default.
- Do not share `bridge.db`, `replies/` or `streams/` if your prompts or replies hold anything private.

### Stream log

Every job writes what its CLI prints to `streams/<job_id>.jsonl` as it arrives, so another process can watch a running job. The path comes from the job id; nothing about it is stored in the database.

- The file is UTF-8 with one JSON object per line, flushed after each one.
- The first record is the header: `{"k":"header","v":1,"job_id","backend","cli","model","effort","mode","cwd","label","parent_run","session_id","started_at","prompt"}`. `cli` names the stream format: `codex` for `codex` and `nvidia`, `agy` for `neon` and the `agy-*` shortcuts, `claude` for `claude`. `session_id` is the resumed session, or null. `started_at` is ISO 8601 in UTC. `prompt` is the full prompt.
- Each stdout line becomes `{"k":"out","t","line"}` and each stderr line `{"k":"err","t","line"}`, where `t` is seconds since the header. A retried attempt within one job writes to the same file.
- At 50 MB (`stream_log.MAX_BYTES`) one `{"k":"truncated","t","limit_bytes"}` record is written and no more `out` or `err` records follow.
- The last record is `{"k":"end","t","status","exit_code"}`, written however the job ended. A job that ended before its CLI started gets a header and an end record and nothing between.
- The `nvidia` key is replaced with `[REDACTED]` in the prompt and in every line, as it is in replies. No environment variables or command line are written.
- An error while opening or writing the file turns the log off for that job and is otherwise ignored, so the log can never change how a job ends.
- When a finished job's row is pruned, its stream file is deleted too, along with any stream file whose row is already gone. A file another process holds open (Windows refuses to delete it) is left and tried again at a later prune.

## The chat contract and the Claude route

`src/agent_bridge/chat/contract.py` is the one interface between the chat screen and the agent behind it. An orchestrator takes calls (`start`, `send`, `interrupt`, `answer`, `set_model`, `set_effort`, `set_mode`, `refresh_usage`, `stop_task`, `close`) and gives one ordered stream of events from `events()`. The numbered rules in that file are the contract; `scripted.py` is a stand-in orchestrator the screen is built against.

`chat/claude.py` is the Claude Code orchestrator. It keeps one `claude -p` process running for the whole session, with stream-json on both sides, `--include-partial-messages` and `--permission-prompt-tool stdio`, and talks to it in JSON lines:

- Session start writes `initialize`. Its reply gives the models, the slash commands, the version and the mode, so `SessionReady` comes at once. Claude Code sends its `system/init` line only after the first message; that line sends `SessionReady` again with the same session id, now with the tools and MCP servers.
- Text and thinking arrive as `message_delta` and `thinking_delta` activity, read by the same `stream_events` parser as job logs. Each piece carries the `item_id` of the whole message that follows it. Claude Code usually streams thinking as empty pieces, which give nothing.
- A `can_use_tool` request becomes an approval. Bash and PowerShell are `command`, file writes are `edit`, `mcp__*` tools are `mcp`, and ExitPlanMode is `plan`, with the plan's Markdown in `detail`. "Allow always" is offered only when Claude Code sends permission suggestions, and the answer sends them back as `updatedPermissions`. A refusal always carries a message, because Claude Code requires one.
- `set_model`, `set_permission_mode`, `get_context_usage` and `stop_task` are control requests. Effort is set with `apply_flag_settings` (`effortLevel`), which takes low, medium, high and xhigh but not max. A model switch is reported by its alias (`haiku`), not by the full model id.
- Claude Code's ask-the-user tool (`AskUserQuestion`) is an approval of kind `question` carrying `questions`. `answer(answers=...)` writes them into the tool input as `answers`, keyed by each question's own text, several choices joined with a comma.
- A command and a plan name their own text in `edit_text`, so the user edits the command line or the plan and the answer carries a string. Any other tool's input is edited as a JSON object.
- If Claude Code never confirms an interrupt, the adapter ends the turn after a grace period. What that turn still sends afterwards is dropped until its `result`, or until the `init` line of the user's next turn, so it cannot open a turn of its own.
- A control request that Claude Code turns down (a model it will not switch to, a mode it will not enter) comes back as `CallFailed`, naming the orchestrator method, in or out of a turn. Nothing has changed unless a `StateChanged` says so.
- `send()` queues the turn's `TurnStarted` before it returns, so an interrupt straight after it always ends in `TurnEnded`.
- `interrupt()` refuses any open approval with `interrupt: true`, closes it as `cancelled` and sends `interrupt`. The `result` that follows ends the turn as `interrupted`.
- Background tasks come as `task_*` lines. A bridge job is recognised by its `agent-bridge` `run` call, and its job id is read from that call's result. When a task ends after the turn, Claude Code starts a turn by itself, which is reported with `origin="agent"`.
- A bridge job's task carries `name` and `model`, taken from the `label` and `model` of its `run` call, beside the label Claude Code gives every such task (`agent-bridge/run`). Claude Code starts the task before the call's result names the job, so the adapter sends one more `TaskUpdated` the moment the job id is known.
- `stop_task` on a bridge job's task makes Claude Code cancel the MCP task, and the bridge then cancels the job and stops its CLI. Checked on a real Codex job: the job ended as `cancelled` and no process was left.
- The child gets the host's environment without the variables that mark a nested Claude Code session or a bridge job. `CLAUDE_AUTO_BACKGROUND_TASKS=1` and `MCP_PROTOCOL_NEGOTIATION=auto` are added, then `SessionOptions.env`.
- A binary that cannot start ends the session with `failed_to_start`. A process that dies during a turn ends the turn as `failed` and the session as `crashed`. A line that cannot be read becomes a notice and reading goes on. `close()` ends the whole process tree and can be called twice.

### The Codex route

`chat/codex.py` is the Codex orchestrator. It keeps one `codex app-server --stdio` process running for the whole session and talks JSON-RPC to it through `chat/rpc.py`, one object per line, with no `jsonrpc` field. It was built against Codex 0.172.0.

- Start-up is exactly `initialize` (client `abc`, `experimentalApi`), then the `initialized` notification with `account/read` and `model/list` written together, then `thread/start` with the folder, the mode's `approvalPolicy` and `sandbox`, and, when one was asked for, the model. `ephemeral` is not sent. The thread id is the session id. `config_overrides` become `-c` arguments.
- The mode is set on `thread/start` and holds for the thread until `set_mode` switches it; `turn/start` repeats nothing. `workspace` (the default, `DEFAULT_MODE`) is `never` with `workspace-write`; `ask` is `on-request` with `workspace-write`; `plan` is `never` with `read-only` and Codex's collaboration mode `plan` (see the plan mode rules below); `full-access` is `never` with `danger-full-access`, chosen by `--dangerously-skip-permissions` whatever `--mode` says and listed in `Capabilities.modes` only then. An unknown mode, or `full-access` without the flag, ends the start with a line naming the modes, before any process starts.
- Under `never` Codex refuses an MCP tool it would ask about (`MCP tool call requires approval, but approval policy is never`). So `thread/start` also sends `config` approving each bridge tool, in every mode (`mcp_servers.agent-bridge.tools.<name>.approval_mode = "approve"`, the names in `BRIDGE_TOOLS`, which a test compares with what `agent_bridge.server` registers). A Codex with no `agent-bridge` server refuses that config with an error that names the setting (`failed to load configuration: invalid transport in mcp_servers.agent-bridge`). On that error alone `thread/start` is sent once more without `config`; any other error reply, or a second refusal, fails the start. The constructor's `bridge_env` adds to the environment of the bridge's server as Codex starts it, and travels in the same `config` (`mcp_servers.agent-bridge.env`) in every mode: Codex drops a `-c mcp_servers.agent-bridge...` launch override for a server that the thread's own config also names, so an environment given at launch would be lost exactly when the tools are approved.
- No account while `requiresOpenaiAuth` is true means Codex is not logged in: the session ends as `failed_to_start` with a line saying to run `codex login`. No account with `requiresOpenaiAuth` false is a provider with an API key, and starts normally. Any other failure before `SessionReady` is also one `failed_to_start`, and no process is left. Usage that arrives before `SessionReady` is held and sent after it.
- `mcpServer/startupStatus/updated` fills the MCP servers. `SessionReady` is sent again when that set has changed and no server is still starting.
- A turn is `turn/start` with the thread id, the images as `localImage` items (a pasted image is written to a temp file, removed when the session ends), then the text, and, in a session started with an effort, the effort last asked for (see the switching rules below). `turn/completed` ends it with Codex's status, its error, the last token counts and its duration.
- Only lines for the session's thread count. Codex runs its own sub-agents as child threads on the same connection; their lines are ignored, except their approval requests, the `serverRequest/resolved` that closes one, and a `fileChange` item's diff.
- Approvals. `item/commandExecution/requestApproval`, `item/fileChange/requestApproval` and an `mcpServer/elicitation/request` whose `_meta.codex_approval_kind` is `mcp_tool_call` each become an `ApprovalRequested` of kind `command`, `edit` or `mcp`, with the options Yes (`allow_once`), Yes, for this session (`allow_always`), No (`deny`, the one Esc picks) and No, and stop the turn (`other`). A command or a file change answers `accept`, `acceptForSession`, `decline` or `cancel` (which ends the turn as `interrupted`). An MCP tool answers `accept`, `accept` with `_meta.persist = "session"` (offered only when Codex lists `session` in `persist`) or `decline`; stop is `decline` followed by `turn/interrupt`, since a cancelled tool call does not stop the turn. `availableDecisions` is not used to filter the answers: Codex 0.172.0 did not list `decline` or `acceptForSession`, and both worked. abc never sends `acceptWithExecpolicyAmendment`, `applyNetworkPolicyAmendment` or `persist: "always"`, so a "for this session" answer is never saved in Codex's config.
- The title is Codex's own `reason` when it gives one, else a short question (for an MCP tool, Codex's message). `detail` is the command out of its shell wrapper, the file change's diff (taken from the `fileChange` item's `item/started`, which comes just before the request with the same item id, each file under its path when there are several), or the tool's parameters as JSON. The contract's `request_id` is the wire id as JSON text; the answer goes back with the id as Codex sent it.
- A request is open until `answer()` or until Codex resolves it itself (`serverRequest/resolved`, then `ApprovalClosed("cancelled")`). Whenever the turn ends (`turn/completed`, a refused `turn/start`, the process dying, `close()`), what is open is closed as `cancelled` before `TurnEnded`, and a resolved line after that is ignored. `interrupt()` closes what is open at once and sends only `turn/interrupt`; Codex sends `turn/completed` first and resolves the request just after it.
- A sub-agent's request is shown inside the turn like the others, its title starting "Sub-agent: ". One still unanswered when the turn ends is refused on the wire (`decline`) and closed; one that comes with no turn open is refused at once and not shown.
- Any other server request is answered at once and never shown, with a notice in the turn naming it: another `*/requestApproval` gets `{"decision": "decline"}`, anything else an error reply.
- Agent messages stream as `message_delta` and end with the whole `message`. Reasoning streams as `thinking_delta` and ends with the summary, or the raw text when there is no summary. A command is a `command` row and its `command_result`, with the command taken out of Codex's shell wrapper. MCP tool calls and web searches are tool calls. A file change is one `file_edit` per file; when one change touches several files each row gets its own id (`<item id>:<n>`), so no row is drawn over another.
- An `error` that Codex will retry is a notice. A final one is left to `TurnEnded.error`, which the screen draws once. A `warning` is a notice in a turn and is dropped between turns.
- `thread/tokenUsage/updated` gives the context meter and the turn's token counts. `account/rateLimits/updated` and `refresh_usage` (`account/rateLimits/read`) give the plan's windows, named `5h` and `weekly`. A provider with an API key has no windows, and its refused read sends only the context numbers.
- `interrupt()` sends `turn/interrupt` with Codex's own turn id, as soon as it is known.
- Stop also ends the command the turn was running. In Codex 0.172.0 a `turn/interrupt` while a command runs brings `turn/completed` with status `interrupted` and no `item/completed` for the command, which goes on as a background terminal of the thread; in one capture it was still alive after a whole further turn. A command whose approval was still unanswered was started as an item but never ran, and has no terminal.
- So when `turn/completed` ends a turn as `interrupted`, the adapter makes up no result for a command still open: the screen closes the rows a turn leaves open itself, as interrupted, and a result from the adapter would be drawn as a command that ran to its end. After `TurnEnded`, while `STOP_ENDS_COMMANDS` is true (the default, set in one place in `chat/codex.py`), the adapter sends `thread/backgroundTerminals/list` with the thread id. Its reply lists `{itemId, processId, command, cwd, ...}`; for each listed terminal whose `itemId` is one of the stopped turn's commands that may have run (none whose approval was left unanswered), it sends `thread/backgroundTerminals/terminate` with that `processId`, and Codex replies `{"terminated": true}` with the process tree gone. Nothing else the list names is touched, and when no open command may have run nothing is listed. Neither call is awaited, so the next turn can start while they are in flight. An error reply, a listed command with no process, or a `terminated` that is not true becomes one `CallFailed` naming `interrupt`, unless the command has ended by itself meanwhile, and the session goes on. `nextCursor` is not followed, since no capture had a second page. With the constant false nothing is listed or ended, and the late lines are still dropped.
- A terminated command's `item/completed` (status `failed`, exit code -1) comes right after the `terminate` reply; a command left alone ends with its own output and `item/completed`. Either carries the old turn's id and arrives with no turn open or in the middle of a later turn. Every `item/*` line of a command that outlived its turn, stopped or not, is dropped by its item id whichever turn is open, and the id is forgotten at its `item/completed`. Closing the session while such a command runs leaves no process behind.
- Switching. `set_model`, `set_effort` and `set_mode` each write one `thread/settings/update` with the thread id and what changes: `model`, `effort`, or `approvalPolicy` together with `sandboxPolicy`. The sandbox is spelled `{"type": "workspaceWrite"}`, `{"type": "readOnly"}` or `{"type": "dangerFullAccess"}` here, not `workspace-write` or `danger-full-access` as on `thread/start`; in the capture `{"type": "workspaceWrite"}` gave back exactly the policy a thread started with `workspace-write` has. Codex 0.172.0 replies `{}` and then sends `thread/settings/updated` holding the whole settings. It took the call between turns and in the middle of a running one, reply and notification both arriving mid-turn, and its schema says each field applies to the turns that follow. It was checked on the next turn: after `approvalPolicy: "on-request"` that turn asked before a write outside the project, after `"never"` the sandbox denied it with nothing asked, and a model set mid-turn was the model of the next turn. Whether a switch changes the turn already running was not captured, so take it as working from the next turn.
- No call waits for its reply, so several calls in a row are written in order at once, and a call during a turn is written straight away. Each reply is matched to its own call. A reply without an error changes the adapter's model, effort and mode and sends one `StateChanged` with only the fields that changed, or nothing when none did. An error reply is one `CallFailed` naming the method, with Codex's message, and changes nothing. No error reply was ever captured, so the test for it uses a made-up one. `SessionReady`, when sent again for the MCP servers, carries the state after the switches. `thread/settings/updated` is never turned into an event: Codex also sends it for a `turn/start` with an effort, and older fixtures hold such lines inside turns with settings their thread never had (one names a model that does not exist).
- Codex validates nothing: an effort no model offers (`enormous`) and a model that does not exist were both accepted with `{}`, and only a turn on that model then failed, with a clear message. So the adapter checks an effort against the efforts the model list gives the model in force, or the model a switch still unanswered asked for, and raises `Unsupported` before writing anything when it is not one of them. A model the list does not have takes any effort, since Codex gives no effort list for the session as a whole. The model itself is never checked: a provider with an API key may serve models the list does not name. `set_model` with an effort checks it against the new model; with none, when the effort in force is not one the new model offers, the new model's default effort goes along. The effort is sent only when it changes. `set_mode` refuses an unknown mode, and `full-access` in a session not started with `--dangerously-skip-permissions`, with the same line as a start; a session started with the flag may switch among all four. A call before `SessionReady` raises that the session is still starting, and one after the end that it is not running.
- A `turn/start` that carries an effort sets the thread's effort: in the capture one with `low` undid an effort set to `medium` just before. So in a session started with an effort, `turn/start` carries the effort last asked for: the start-up effort until a switch carries another, then that switch's effort from the moment the switch is written, so a `send()` straight after it cannot undo it, and the effort in force again if Codex refuses the switch. A turn started before a refused switch is answered still carries the refused effort; no capture has a refusal to check this against. A session started with no effort sends none on `turn/start`.
- A mode switch changes the approval policy and the sandbox only. The bridge's tools are approved in every mode, `ask` included, because Codex takes that approval on `thread/start` alone: `thread/settings/update` has no field for it, and a `thread/resume` of the loaded thread with the approving `config` changed nothing (the tool was still refused under `never`). A session started in `ask` without it and switched to `workspace` would have the bridge's tools refused for good. Checked on a real session: started in `ask`, the bridge's `usage` tool ran with nothing asked, and ran again after a switch to `workspace`.
- Plan mode is what Codex calls a collaboration mode. `thread/settings/update` with `collaborationMode: {"mode": "plan", "settings": {"model", "reasoning_effort", "developer_instructions": null}}` switches it on (reply `{}`) and `"mode": "default"` switches it off. Its `settings` set the thread's model and effort: in a capture, plan sent with effort `low` changed the thread's effort from `medium` to `low`. So the adapter fills them with the model and effort last asked for (a switch still unanswered included), and a switch into or out of plan changes neither; an effort that is not known (Codex named none and none was asked for) goes as null, which Codex's schema allows, and what Codex then uses was not captured. `set_mode` adds `collaborationMode` only to a switch that enters or leaves plan, beside `approvalPolicy` and `sandboxPolicy` (`never` and `{"type": "readOnly"}` for plan); in the capture Codex then reported approval `never`, sandbox `readOnly`, collaboration `plan`. A switch between two other modes writes exactly what it wrote before. `thread/start` has no such field, so a session started with `--mode plan` starts with the `read-only` sandbox and then sends one `thread/settings/update` with `collaborationMode` alone before `SessionReady`, nothing else being sent before its reply; a refusal ends the start like any refused start-up call.
- A plan-mode turn that plans ends with a `plan` item: `item/started` with empty text, `item/plan/delta` pieces, `item/completed` with `{"type": "plan", "text": <Markdown>}`, then `turn/completed`. A revised plan in a later turn is another `plan` item. A plan-mode turn that needs no plan ("What is 2+2?") has none and ends as any turn. The plan is shown in the transcript once, as a message with the item's id: the pieces as `message_delta`, the whole as `message`. Before this a plan item was a bare notice naming its type and the pieces were dropped, and a plan turn often has no other message, so the plan was not readable at all.
- The plan approval is one abc turn over two Codex turns. When a Codex turn completes that was started in plan, with plan still the mode in force and the one last asked for, no Stop pending, and a plan item (the last one, if several), the abc turn stays open and `ApprovalRequested(kind="plan")` shows the plan's Markdown with two options mirrored on the Claude route's: Approve the plan (`allow_once`) and Keep planning (`deny`, the one Esc picks). `can_edit_input` is false: `thread/prepareApprovedPlan` was sent a changed plan in a capture and Codex carried out its own plan all the same. `can_add_message` is false. Keep planning sends `ApprovalClosed`, then `TurnEnded(completed)` for the planning turn, and the session stays in plan.
- Approve is three calls, each written on the reply to the one before: `thread/prepareApprovedPlan {"threadId", "markdown": <plan>}`, which replies `{"prompt": "Implement the plan."}`; one `thread/settings/update` leaving plan (`collaborationMode` default with the mode's `approvalPolicy` and `sandboxPolicy`), whose reply sends its `StateChanged`; then `turn/start` with that prompt, which in the capture changed the file. That second Codex turn's events belong to the same abc turn, and one `TurnEnded` comes at its end. The mode left for is `mode_after_plan`: the mode in force when plan was entered, or `workspace` for a session started in plan; it is one small function so the rule is easy to change. A user who switched out of plan while the approval was open keeps that mode, and no leaving update is sent. A refused `prepareApprovedPlan` or leaving update ends the turn `failed` with Codex's message and the session in plan. A refused second `turn/start` ends the turn `failed` and sends one update back into plan, so a yes either carries the plan out or leaves the session in plan. No error reply to any of these was captured; the tests use made-up ones.
- While the approval is open, or yes is between its calls, no Codex turn runs. `send()` raises `Busy`. `interrupt()` closes the approval as cancelled and ends the turn `interrupted` at once, with no `turn/interrupt`, which Codex answers with an error when no turn runs; a reply still on its way then finds the turn ended and the chain stops there, except that a leaving update already written is applied, with its `StateChanged`, when Codex confirms it. Once the second `turn/start` is written, Stop is the ordinary one: `turn/interrupt` goes out with the second Codex turn's id as soon as it is known, and that turn's `turn/completed` ends the abc turn. `close()` and a dying process close the approval like any other, before `TurnEnded`.
- What is reset where. At the end of each Codex turn: the open requests (closed as cancelled, a sub-agent's refused on the wire), the commands kept for Stop, the interrupt flags and Codex's turn id. At the end of the abc turn only: its id, the plan approval's state, the token counts on `TurnEnded` (the last ones Codex reported during the abc turn) and the duration on `TurnEnded` (the Codex turns' `durationMs` added up; the time the approval was open is not counted).
- Asked to write a file in plan mode, the model refused without trying, so no blocked write was captured; the read-only sandbox is what Codex reports, and its documentation says writes are blocked.
- Questions. In plan mode the model can ask the user: the server request `item/tool/requestUserInput` with `{"threadId", "turnId", "itemId", "questions": [{"id", "header", "question", "isOther", "isSecret", "options": [{"label", "description"}]}], "isBlocking": true, "autoResolutionMs": null}`. The reply `{"answers": {<question id>: {"answers": [<label or typed text>]}}}` is followed by `serverRequest/resolved`. A typed answer that is none of the labels was taken and reached the model. Outside plan mode the tool is not there: the model asked in plain text and waited in an item of type `sleep`, which is shown like any item type the adapter does not know, as one notice naming the type when it completes.
- One from the session's own thread, inside a running Codex turn, with at least one question that has an id and a text, becomes `ApprovalRequested(kind="question")`: one `Question` per question with its options, `allow_text` from `isOther`, never multi-select, and the options Send the answers (`allow_once`) and Skip the question (`deny`). `answer(..., answers=...)` replies with the questions given, so an answer to only some sends those. Skip, Esc or no answers reply `{"answers": {}}`: in the capture the model said it received no answer and the turn went on. It closes like any approval: `serverRequest/resolved`, the turn's end, Stop, `close()`.
- A question that cannot be shown is sent `{"answers": {}}` at once, with a notice when a turn is open: one with no turn open, one from another thread (one of Codex's own sub-agents), one with no question in it. The empty reply is the one non-answer Codex was seen to take; an error reply to a question was never captured, so how Codex and the model would take one is not known.
- Not captured, so no rule is built for them: `isSecret` true (a typed answer is shown as typed), `autoResolutionMs` not null, a question from one of Codex's own sub-agents, an error reply to a question, a blocked write in plan mode, and `set_effort` or `set_model` while in plan (sent as in any mode, with no collaboration mode).
- Not built yet: `--resume` and `--continue` (each ends the start with a line saying so), slash commands, background tasks and the work of Codex's sub-agents on the screen. Stop handles command items only; no other item type was seen left open at a stopped turn's end.
- The child gets the host's environment without the two variables that mark a bridge job, then `SessionOptions.env`.

`tests/test_chat_codex.py` plays sanitised captures from `tests/fixtures/chat/codex/` through `tests/rpc_standin.py`, which logs every line the adapter writes. `scripts/live-checks/chat_codex_session.py` drives one real session by hand.

### Sub-agents on the screen

The screen needs nothing from the route but a `TaskUpdated` with a `job_id`. Everything else it reads from the job's stream log, so the Codex and agy routes will get the same view by reporting job ids.

- `chat/subagent.py` holds `JobLog`, which reads `streams/<job_id>.jsonl` a poll at a time through the same reader and parsers as `agent-bridge watch`, and gives back the prompt, the events and a line for the end. It only reads. A job id that could name another path is refused.
- `chat/activity.py` holds `ActivityPainter`, which turns stream events into rows on one transcript. The conversation has one painter and the open sub-agent has another, so the two share no row and no open step.
- The open sub-agent is a second transcript shown in place of the first. The conversation is hidden, not removed, and keeps its scroll position. The log is polled four times a second on a worker thread.
- Many new events in one read are joined (`collapse`) and their rows are mounted together, because laying out one row at a time costs far more than the rows themselves. Opening a log with more than `SUB_TAIL` events draws only the newest ones.
- Textual parses every Markdown row on a thread pool, and the URL tables under the parser are built on first use without a lock. Several text rows mounted together as the first Markdown of the process could crash the app, so `warm_markdown()` builds the tables once at start-up.

The tests play sanitised captures from `tests/fixtures/chat/` through `tests/chat_standin.py`, which also records every line the adapter writes. `scripts/live-checks/chat_claude_session.py` drives one real session by hand.

## Configuration

Settings are environment variables read when the bridge starts. Set them in the environment that launches the server, then restart the host. For key variables and forwarding, see [Set up the key](../README.md#set-up-the-key). You can also set non-secret values in the server registration.

```
# Claude Code
claude mcp remove agent-bridge
claude mcp add --scope user agent-bridge -e AGENT_BRIDGE_DEFAULT_TIMEOUT=900 -- /path/to/agent-bridge/.venv/bin/python -m agent_bridge

# Codex: in ~/.codex/config.toml
[mcp_servers.agent-bridge.env]
AGENT_BRIDGE_DEFAULT_TIMEOUT = "900"

# Antigravity: in mcp_config.json, inside the server's entry
"env": {"AGENT_BRIDGE_DEFAULT_TIMEOUT": "900"}
```

| Variable | Default | What it sets |
|---|---|---|
| `AGENT_BRIDGE_NEON_MODEL` | `neon-high` | The model for `backend="neon"` when none is named |
| `AGENT_BRIDGE_CODEX_MODEL` | `gpt-6.2-sol` | The Codex model. `auto`, `latest`, `default`, `inherit` or `cli` leaves the choice to Codex |
| `AGENT_BRIDGE_CODEX_EFFORT` | `high` | The Codex effort: `low`, `medium`, `high`, `xhigh`. `inherit`, `cli`, `default` or `auto` uses `~/.codex/config.toml`. An unknown value stops the bridge from starting |
| `AGENT_BRIDGE_CLAUDE_MODEL` | `sonnet` | The model for `backend="claude"` when none is named. `auto`, `latest`, `default`, `inherit` or `cli` leaves the choice to Claude Code |
| `AGENT_BRIDGE_CLAUDE_EFFORT` | `high` | The Claude effort: `low`, `medium`, `high`, `xhigh`. `inherit`, `cli`, `default` or `auto` leaves it to Claude Code. An unknown value stops the bridge from starting |
| `AGENT_BRIDGE_CLAUDE_AUTH` | `plan` | `plan` leaves `ANTHROPIC_API_KEY` and `ANTHROPIC_AUTH_TOKEN` out of a Claude job, so it runs on the plan `claude` is signed in to. `inherit` passes them on. An unknown value stops the bridge from starting |
| `AGENT_BRIDGE_NVIDIA_MODEL` | `nvidia/nemotron-3-ultra-550b-a55b` | Default model ID served by the configured Responses API endpoint |
| `AGENT_BRIDGE_NVIDIA_EFFORT` | `high` | Default effort: `low`, `medium`, `high` or `xhigh`. `inherit`, `cli`, `default`, `auto` or `latest` leaves it to the backend's separate Codex config |
| `AGENT_BRIDGE_NVIDIA_KEY_ENV` | `NVIDIA_API_KEY` | Name of the key variable. An invalid name stops the bridge from starting |
| `AGENT_BRIDGE_NVIDIA_BASE_URL` | `https://integrate.api.nvidia.com/v1` | Base URL of the Responses API endpoint |
| `AGENT_BRIDGE_NVIDIA_CODEX_HOME` | `~/.codex-nvidia` | Separate `CODEX_HOME` for `nvidia` jobs |
| `AGENT_BRIDGE_CHILD_ENV` | `trim` | `trim` drops credential-named variables from `codex`, `neon` and `nvidia` jobs. `inherit` skips that name filter. Both modes reserve the configured hosted API key for `nvidia` jobs. An unknown value stops the bridge from starting. See [Child environment](safety.md#child-environment) |
| `AGENT_BRIDGE_CHILD_ENV_KEEP` | unset | Comma-separated exact names to keep under `trim` (matched case-insensitively on Windows). The `nvidia` key variable stays reserved for its own backend |
| `AGENT_BRIDGE_DEFAULT_TIMEOUT` | `300` | The job deadline in seconds when a call gives none. Kept within 10 to 3600 |
| `AGENT_BRIDGE_MAX_CONCURRENT` | `8` | Jobs running at once in one window. At least 1 |
| `AGENT_BRIDGE_MAX_STORED_JOBS` | `500` | Jobs kept in the database. At least 20 |
| `AGENT_BRIDGE_MODELS_TTL_SECONDS` | `900` | How long the `agy` model list is cached. At least 30 |
| `AGENT_BRIDGE_QUOTA_TTL_SECONDS` | `120` | How long a quota reading is cached. At least 10 |
| `AGENT_BRIDGE_STATE_DIR` | `~/.agent-bridge` | Where the database, model cache, reply files and worktrees live |
| `AGENT_BRIDGE_AGY_BIN` | found on `PATH` | The full path to `agy` |
| `AGENT_BRIDGE_CODEX_BIN` | found on `PATH` | The full path to `codex`, shared by the `codex` and `nvidia` backends |
| `AGENT_BRIDGE_CLAUDE_BIN` | found on `PATH` | The full path to `claude` |
| `AGENT_BRIDGE_DEFAULT_CWD` | where the bridge starts | The folder used when a call gives no `cwd` |
| `AGENT_BRIDGE_PARENT_JOB`, `AGENT_BRIDGE_PARENT_OWNER` | unset | Set by the bridge for its subagents. Do not set them yourself: a bridge that sees the first one refuses to start jobs |
| `CODEX_HOME` | `~/.codex` | Where the bridge looks for the `codex` backend's `config.toml`. The `nvidia` backend sets its own home |

## Development

```
uv sync
uv run pytest
```

The test suite uses stand-ins for the CLIs, a throwaway state folder, and spends no quota. For checks against the real `codex`, `agy` and `claude` CLIs (spending a little quota in a temp state folder), see [scripts/live-checks/README.md](../scripts/live-checks/README.md). The checks an agent should run, and the actions it must ask about first, are in [AGENTS.md](../AGENTS.md). The code is in `src/agent_bridge/`:

| File | What it holds |
|---|---|
| `cli.py` | Command-line dispatcher (`serve`, `status`, `watch`, `install`, `doctor`) |
| `install_cmd.py` | `agent-bridge install` and `agent-bridge doctor` |
| `hosts.py` | Host CLI table, config formats, timeout/approval specs and provenance |
| `host_limits.py` | Host identification and tool-call wait capping |
| `mcp_tasks.py` | MCP tasks extension (`io.modelcontextprotocol/tasks`) and progress notifications |
| `status_cmd.py`, `status_text.py` | `agent-bridge status` read-only snapshots and one-line formatting |
| `stream_events.py` | Reads a job's stream log and turns the `codex`, `claude` and `agy` stream formats into one event shape |
| `watch_cmd.py` | `agent-bridge watch`: follows one job's stream log and prints a line per event |
| `chat/claude.py` | The chat orchestrator for Claude Code: one long-running `claude -p` session behind the chat contract |
| `chat/subagent.py`, `chat/activity.py` | A sub-agent's transcript read from its stream log, and the painter that draws stream events as rows |
| `server.py` | The five MCP tools |
| `dashboard.py` | The usage dashboard: its figures and its text view |
| `jobs.py` | Requests, queueing, sessions, waiting and cancelling |
| `backends/base.py`, `backends/registry.py` | What a backend adapter states (names, pools, defaults, capability flags, command line, output reduction, usage mapping, quota reading, health) and the registry core code asks |
| `backends/agy.py`, `backends/codex.py`, `backends/claude.py`, `backends/nvidia.py` | One adapter per backend. `codex` and `nvidia` share the Codex turn runner |
| `runners.py` | What every backend shares: the child environment, retries, failure classes, Git worktrees. Also re-exports the moved names |
| `claude_runner.py` | Re-exports only; the code is in `backends/claude.py` |
| `nesting.py` | Nesting detection, process identity, and child-environment filtering |
| `process_control.py` | Starting and stopping subprocess trees |
| `model_resolver.py` | Model shortcuts and the `agy` model list |
| `quota.py`, `usage.py` | Quota readings, unified quota view, advice and token counts |
| `storage.py` | The SQLite database |
| `stream_log.py` | The per-job stream log writer and the clean-up of pruned jobs' stream files |
| `config.py` | Environment variables and name aliases |

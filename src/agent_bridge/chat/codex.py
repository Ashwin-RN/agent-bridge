"""Codex as a chat orchestrator: one `codex app-server --stdio` process kept running for the whole session.

The route, as tested against Codex 0.172.0:

    codex app-server --stdio [-c key=value ...] [extra args]

JSON-RPC goes both ways, one object per line, without a `"jsonrpc"` field (`rpc.RpcPeer`).

Start-up is exactly this, and no other call:

1. request `initialize` with the client's name and version and `capabilities.experimentalApi`;
2. on its reply, notification `initialized`, then requests `account/read` and `model/list`, both written
   before either reply comes. A session started with abc's hook for big command results (`-c hooks.PostToolUse=...`,
   `SessionOptions.short_results`, `big_results.py`) first writes `hooks/list` for its folder; nothing waits for
   its reply, and when it says Codex does not trust the hook, one `Notice` says so once the session is ready;
3. with both replies in: no account while `requiresOpenaiAuth` is true means Codex is not logged in, and
   the session ends as `failed_to_start` with a line saying to run `codex login`. No account with
   `requiresOpenaiAuth` false is a provider with an API key, and goes on;
4. request `thread/start` with `cwd`, the mode's `approvalPolicy` and `sandbox`, and `model` when one was
   asked for. In every mode `config` also approves the bridge's own tools in advance
   (`mcp_servers.agent-bridge.tools.<name>.approval_mode = "approve"`): Codex refuses an MCP tool it would
   ask about when it may not ask, and the approval can be given at `thread/start` only, so a session that
   started without it could never switch to a mode that does not ask and keep the bridge. A Codex with no `agent-bridge` server refuses that config with an
   error that names `mcp_servers.agent-bridge`; on that error alone `thread/start` is sent once more
   without the bridge's entry. With `SessionOptions.bridge_server` off (abc's own jobs) the entry turns the
   owner's registered server off for the thread instead (`enabled = false`), retried without it the same way.
   `ephemeral` is not sent. A reopened session sends `thread/resume` here instead (see
   Reopening). With `codex` in `SessionOptions.tools_routes`, `config` also gives the thread abc's own tool server,
   `abc-tools` (`toolsvc/launch.py`), whole: its command, its environment (the session's folder, the window's
   results id, the two tools offered, the state folder) and `inspect` and `recall` approved in advance by name, the
   only two it offers. It is in every `thread/start` and `thread/resume` abc writes, the retry without the bridge's
   entry too, unless Codex's error names `abc-tools` (then that entry is dropped and the call goes again, so a
   session always starts). abc never adds it to Codex's own config, and gives none when the user's Codex config
   already names an `abc-tools` server (`tools_policy.codex_conflict`). The server reads the current results id from
   the launch's pointer file, which abc writes as soon as the thread id is known and again on every switch
   (`_point_results`); abc's big-results hook keeps each result under Codex's own session id, the same id, so a
   reopened thread recalls its earlier results. The hook is told the launch's folder
   (`tools_launch.LAUNCH_ENV`), and names `recall` only once Codex reports the server ready for the thread;
5. its reply gives the thread id (the session id), the model, the effort and the CLI version, and
   `SessionReady` follows (for a reopened session, once its history call has been answered). Usage and
   limits that arrive earlier are held and sent right after it.
   `mcpServer/startupStatus/updated` fills the MCP servers; `SessionReady` is sent again when that set
   has changed and no server is still starting.

Any failure on the way (an error reply, the process exiting) is the single event
`SessionEnded("failed_to_start")`, and no process is left.

Modes (`MODES`), chosen at start on `thread/start` and switched later with `set_mode` (see Switching); no
mode is repeated on `turn/start`:

- `workspace`, the default (`DEFAULT_MODE`): approval policy `never`, sandbox `workspace-write`. Codex
  never asks: what its sandbox blocks just fails.
- `ask` (`--mode ask`): `on-request` with `workspace-write`. Codex asks when it wants to do something the
  sandbox blocked, and says why.
- `plan` (`--mode plan`, `Capabilities.plan_mode_id`): `never` with `read-only`, and Codex's collaboration
  mode `plan`. Codex reads and plans and changes nothing itself; see Plan mode.
- `full-access`: `never` with `danger-full-access`, no sandbox. Only with `--dangerously-skip-permissions`,
  which picks it whatever `--mode` says; only then is it listed.
- `read-only`: `never` with `read-only`, collaboration `default`. For abc's read jobs (`agents/routes.py`); listed
  only while the session is in it.

Approvals. Three server requests become an `ApprovalRequested` inside the open turn:
`item/commandExecution/requestApproval`, `item/fileChange/requestApproval` (its diff comes from the
`fileChange` item's `item/started`, cached by item id until the item completes) and an
`mcpServer/elicitation/request` whose `_meta.codex_approval_kind` is `mcp_tool_call`. The answers are
"Yes", "Yes, for this session", "No" and "No, and stop the turn": `accept`, `acceptForSession`, `decline`
and `cancel` for a command or a file change; for an MCP tool `accept`, `accept` with `_meta.persist =
"session"` and `decline`, and the last one is `decline` followed by `turn/interrupt`, since a cancelled
tool call does not stop the turn. Nothing ever asks Codex to save a rule for good. Codex's own id goes
back as it came; the contract's `request_id` is that id as JSON text. "No" on one of these three requests of
the session's own thread can carry a message (`can_add_message`): the request is declined as without one,
then the message is written as a steer of the adapter's own (see Steering), and Codex reads it next. Codex
has no field for a message on the decline itself.

A request stays open until it is answered or Codex resolves it itself (`serverRequest/resolved`). When
the turn ends for any reason, what is still open is closed as `cancelled` before `TurnEnded`.
`interrupt()` closes open requests at once and sends only `turn/interrupt`: Codex resolves the request
itself after its `turn/completed`. A request of one of Codex's own sub-agents (a child thread) is shown
the same way with its title marked; one still unanswered when the turn ends is refused on the wire, and
one that comes with no turn open is refused at once and not shown. Any other server request is answered
at once as before, and a notice in the turn names it.

A turn is `turn/start` with the thread id, the input (images as `localImage` items, then the text) and,
in a session started with an effort, the effort last asked for (see Switching). Codex's own turn id comes in the reply and in `turn/started`, and
`turn/interrupt` uses it. Only lines whose `threadId` is the session's thread go into the conversation: Codex
runs its own sub-agents as child threads on the same connection, and their lines go to their tasks (see
Sub-agents). Items become the
same `StreamEvent` shapes `stream_events` gives `codex exec --json`: agent messages (streamed as
`message_delta`), reasoning (`thinking_delta`, then the whole `thinking`), commands, MCP tool calls, file
changes and web searches. `thread/tokenUsage/updated` and `account/rateLimits/updated` become
`UsageUpdated`; `turn/completed` ends the turn with its status, error, the last token counts and its
duration. An `error` that Codex will retry is a notice; a final one is left to `TurnEnded.error`. `read_limits()`
(contract rule 15, `/usage`) writes `account/rateLimits/read` too, and its reply alone is the call's outcome: each
window labelled by the length Codex reports for it (`LIMIT_LABELS`, `_length_label`), and the limits Codex lists
under another id named with that limit's name. In a turn `UsageUpdated.tokens` is the turn so far: the thread's
`total` now less what it was before the turn's first request (`last` is one model request, and a turn may make
several; `TurnEnded.usage` is still `last`, as it was); `refresh_usage()` writes the same call after a turn and is unchanged.

A command's output while it runs. Codex sends `item/commandExecution/outputDelta {"threadId", "turnId",
"itemId", "delta"}`, `itemId` being the command item's id and `delta` plain text (not base64). Each one of
the session's own thread inside an open turn becomes one `command_output` event with the delta as `text`
and the item's id, in order, between the command's `command` and `command_result`; an empty delta sends
nothing, and nothing is joined or held back here. The pieces do not follow lines (a command printing `0`
then `1` a second apart sent `"0"`, `"\\r\\n"`, `"1"`, `"\\r\\n"`, each at the time it was printed), escape
sequences and lone carriage returns come raw, and non-ASCII text came whole. Under load they are lossy: a
command printing 600 lines sent 582 pieces in under a second holding 28,841 characters, while the item's
`aggregatedOutput` held 42,577, whole stretches missing from the pieces and cut in the middle of lines. So
the pieces are a preview only and the `command_result`'s output is the real one. The pieces of a command
that outlived its turn are dropped with its other late lines (see Stop).

Tool progress: none arrived in one capture on 0.172.0 with a progress token given. A stand-in MCP tool was
given a progress token by Codex and reported progress three times, a second apart; Codex sent only the
item's `item/started` and `item/completed`, no `item/mcpToolCall/progress` line. So nothing is built for it.

Stop. A turn that `turn/completed` ends as `interrupted` gets no `item/completed` for a command that was
still open. One that was running goes on as a background terminal of the thread (one was seen alive a whole
turn later); one whose approval was still unanswered never ran and has no terminal. No result is made up
for such a command: the screen closes the rows a turn leaves open itself, as interrupted. After `TurnEnded`,
while `STOP_ENDS_COMMANDS` is on (the default), `thread/backgroundTerminals/list` is sent, and on its
reply `thread/backgroundTerminals/terminate` with the `processId` of each listed terminal whose `itemId` is
one of the stopped turn's commands that may have run, that is, whose approval was not left unanswered.
Nothing else the list names is touched, and when no open command may have run nothing is listed. Neither
call is awaited, so the next turn can start while they are in flight. An error reply, a listed command with
no process, or a `terminated` that is not true is one `CallFailed("interrupt")`, unless the command has
ended by itself meanwhile. `nextCursor` is not followed; no capture had a second page.
A terminated command's `item/completed` (failed, exit code -1) comes right after the `terminate` reply, and
a command left alone ends with its own; either carries the old turn's id and arrives between turns or in the
middle of a later turn. Every `item/*` line of a command that outlived its turn, stopped or not, is dropped
by its item id, whichever turn is open, and the id is forgotten at its `item/completed`. Stop also cancels the
bridge jobs the stopped turn started (see Bridge jobs).

Switching. `set_model`, `set_effort` and `set_mode` each write one `thread/settings/update` with the thread id
and what changes: `model`, `effort`, or `approvalPolicy` with `sandboxPolicy` (`{"type": "workspaceWrite"}`,
`{"type": "readOnly"}` or `{"type": "dangerFullAccess"}`, not the `thread/start` spelling), and for a switch into
or out of plan `collaborationMode` (see Plan mode). Codex 0.172.0 replies `{}` and then sends
`thread/settings/updated` with the whole settings; it takes the call between turns and in the middle of one,
and its schema says each field applies to the turns that follow. Whether a running turn picks it up was not
captured. No call waits for its reply. Mode switches go one at a time: one asked for while another is unanswered
waits, and is written once that one is answered or given up on, built from the mode Codex confirmed then (Codex
never has two to answer, so their replies cannot cross); a model or effort switch is written at once. A user's mode
switch ends in one outcome each, a `StateChanged` with the mode even when it is the mode in force (quick Shift+Tab
presses ask for the same mode, since the screen moves on `StateChanged` only), or a `CallFailed`. A reply without an
error changes the adapter's model, effort and mode
and sends one `StateChanged` with only what changed, or nothing when nothing did; an error reply is one
`CallFailed` and changes nothing. No error reply was ever captured. `thread/settings/updated` is not read:
Codex sends it for a `turn/start` with an effort too, and older captures hold such lines with settings their
thread never had. `SessionReady`, when sent again, carries the state after the switches.

Codex checks nothing: it accepted an effort no model has and a model that does not exist, and only the next
turn failed. So an effort is checked here, against the efforts the model list gives the model in force (or the
one a switch still unanswered asked for); a model the list does not have takes any effort. The model is not
checked, since a provider with an API key may serve models the list does not name. A model switch with no
effort brings the new model's default effort when the effort in force is not one it offers. `full-access`
can be switched to only in a session started with `skip_permissions`. The bridge's tools are approved in
every mode, so a switch changes nothing about them.

A `turn/start` with an effort sets the thread's effort, so one carrying the start-up effort after a switch
would undo it. In a session started with an effort, `turn/start` carries the effort last asked for: the
start-up effort until a switch carries another, then that switch's effort from the moment it is written
(a `send()` straight after a switch comes after it on the wire), and the effort in force again when Codex
refuses the switch. A session started with no effort sends none on `turn/start`, switched or not.

Plan mode. Codex calls it a collaboration mode. `thread/settings/update` with `collaborationMode: {"mode":
"plan" | "default", "settings": {"model", "reasoning_effort", "developer_instructions": null}}` enters and
leaves it; its settings set the thread's model and effort, so they carry the model and effort last asked for
(null for an effort that is not known) and a switch into or out of plan changes neither. A switch that
enters or leaves plan carries it, judged from the mode Codex confirmed when it is written (mode switches go one at
a time, see Switching), and so does every mode switch while the mode is not confirmed (see A reply that never
comes); a switch between two other modes writes what it wrote before plan existed.

A reply that never comes: each wait for Codex that holds the user back is bounded (`HOLD_SECONDS`, counted in
`codex_holds.py`). Past it a mode switch is given up on as if refused, with one `CallFailed` of its call
(`MODE_UNCONFIRMED`; an approved plan's leaving update ends that turn `failed` instead), and the mode is not
confirmed (`_unconfirmed`): Codex may have taken the switch. A reply that comes later is dropped. Until Codex has
taken a mode again, every mode switch carries the whole mode (policy, sandbox and collaboration mode), a queued
one written then included, and its `{}` confirms the mode.

The gate before a turn (`_gate`): abc never starts a Codex turn unless Codex has confirmed the mode it is to run
in. Every `turn/start` (a message, one held, an approved plan's second turn), `review/start` and
`thread/compact/start` goes through it, with the mode last asked for when it was sent (the user's latest mode
switch, answered or not, else the mode in force; the footer moves only on `StateChanged`, so it may still show the
mode before). With nothing unanswered and the mode confirmed it is written at once. While a mode
switch is unanswered or queued the turn waits, within one bound for the whole wait (`NOT_SENT_WAITING` past it).
Then, when the mode Codex confirmed is not the one the turn was sent in (the switch was refused or never answered),
nothing is written and the turn ends `failed` with one line (`NOT_SENT_MODE`). When the mode is not confirmed, one
`thread/settings/update` carrying the whole mode is written first and the call goes out on its `{}`; refused or
unanswered, nothing is written and the turn ends `failed` with a line that names the way out
(`NOT_SENT_UNCONFIRMED`), and the mode stays unconfirmed, so the next turn tries again. Meanwhile no Codex turn
runs: Stop ends the abc turn at once and writes nothing, and an update already written still counts when Codex
answers it. Nothing states the mode on `turn/start`.

`thread/start` has no collaboration mode: a session started in plan starts with the `read-only` sandbox and then
sends one `thread/settings/update` with `collaborationMode` alone before `SessionReady`, and nothing else is
sent before its reply; a refusal, or no reply within the bound (`START_PLAN_UNANSWERED`), is a failed start, and
a later reply is dropped.

A Codex turn in plan mode that plans ends with a `plan` item (Markdown, streamed by `item/plan/delta`). It is
shown in the transcript as a message, once: pieces as `message_delta`, then the whole as `message`, with the
item's id; a plan turn often has no other message. A plan item is shown so in any mode.

The plan approval: one abc turn over two Codex turns. When a Codex turn completes that was started in plan,
with plan still the mode in force and the one last asked for, no Stop pending and a plan item (the last, if
several), the abc turn does not end: `ApprovalRequested(kind="plan")` shows the plan with "Approve the plan"
(`allow_once`) and "Keep planning" (`deny`, so Esc picks it). Plan editing is not offered: Codex was seen to
carry out its own plan whatever text it was sent. No sends `ApprovalClosed`, then `TurnEnded(completed)`, and
the session stays in plan. Yes is three calls, each on the reply to the one before: `thread/prepareApprovedPlan`
with the plan, which answers with a prompt ("Implement the plan."); one `thread/settings/update` leaving plan
for `mode_after_plan` (the mode in force when plan was entered, or `DEFAULT_MODE` for a session that started
in plan), whose reply sends its `StateChanged`; then `turn/start` with that prompt. That second Codex turn
belongs to the same abc turn, and one `TurnEnded` comes at its end. The mode it is carried out in is taken at
yes: the mode the user last asked for then, a switch still unanswered included, or `mode_after_plan`, read once
the modes settle, when that is plan. Once the prompt has come and no switch is unanswered, the mode Codex
confirmed decides: a switch asked for after yes means the plan is not carried out (`PLAN_NOT_STARTED`); a user
who switched out of plan by yes gets no leaving update, and the plan is carried out in that mode once Codex
confirmed it, or not at all, with one line: `PLAN_NOT_SWITCHED` when Codex refused it, `PLAN_NOT_SETTLED` when
Codex never answered it, whichever of the switch's bound and the plan's passed first.
A refused `prepareApprovedPlan` or leaving update ends the turn `failed` with the session in plan; a refused
second `turn/start` ends it `failed` and sends one update back into plan, only while the leaving update is still
the latest mode switch (a mode chosen since stands). `thread/prepareApprovedPlan` is bounded: with no reply in
time the turn ends `failed` (`PREPARE_UNANSWERED`), the session in plan, and a later reply is dropped. The second
`turn/start` goes through the gate (see A reply that never comes) with the mode yes chose: it is written only when
no mode switch asked for since is pending and Codex has confirmed that mode, else the turn ends `failed` with one
line (`PLAN_NOT_STARTED`, `PLAN_UNCONFIRMED`) and nothing is written. While the approval is open, or yes is between its calls, no
Codex turn runs: `send()` raises `Busy`, and `interrupt()` closes the approval as cancelled and ends the turn
`interrupted` at once with no `turn/interrupt` (Codex answers one with an error when no turn runs); each reply
still on its way then finds the turn ended and goes no further, except that a leaving update already written is
applied when Codex confirms it, and its refusal is one `CallFailed`. A message sent while that update is
unanswered opens its turn at once and waits at the gate like any other: it was sent in plan, so it runs in plan
once Codex has confirmed plan, and a plan made then is asked about; it is not sent when Codex leaves plan. Once the
second `turn/start` is written Stop is the ordinary one:
`turn/interrupt` goes out with the second Codex turn's id as soon as it is known. `close()` or a dying process
closes the approval like any other.

What is reset where. At the end of each Codex turn: the open requests (closed, a sub-agent's refused), the
commands kept for Stop, the interrupt flags and Codex's turn id. At the end of the abc turn only: the abc turn
id, the token counts reported on `TurnEnded` (the last ones Codex reported in the abc turn) and its duration
(the Codex turns' `durationMs` summed, the time the approval was open not counted).

Questions. In plan mode the model can ask the user: the server request `item/tool/requestUserInput` with
`questions: [{"id", "header", "question", "isOther", "isSecret", "options": [{"label", "description"}]}]`.
One from the session's own thread, inside a running Codex turn, with at least one question that has an id
and a text, becomes `ApprovalRequested(kind="question")`, a `Question` per question (`allow_text` is
`isOther`, never multi-select), with "Send the answers" (`allow_once`) and "Skip the question" (`deny`).
The reply is `{"answers": {<id>: {"answers": [<labels or typed text>]}}}` for the questions answered; Skip,
Esc or no answers send `{"answers": {}}`, which the model reads as no answer while the turn goes on. It closes
like any approval. Any other question is sent `{"answers": {}}` at once and not shown, with a notice when a
turn is open: one with no turn open, one of Codex's own sub-agents, one with no question in it. That empty
reply is the one non-answer Codex was seen to take; an error reply to a question was never captured.
`isSecret` true and `autoResolutionMs` not null were never captured and have no rule of their own.

Bridge jobs (`bridge_tasks.py`). Each `agent-bridge` `run` call of the session's own thread is one task:
`TaskUpdated(task_id=<the call's item id>, kind="bridge", item_id=<the same>, label="agent-bridge/run",
name=<label argument>, backend=<backend argument>, model=<model argument>, ran_on=<the model the bridge says the
job runs on>)`, `started` at its `item/started`,
`progress` with the job id as soon as it is known and with `detail` when the job's activity changes (at most
once a second), then one end, `finished`, `failed` or `stopped`, after which the task never changes. Its
ordinary `tool_call` and `tool_result` rows are as before. What Codex 0.172.0 and the bridge were seen to do:

- A run with no `wait_seconds` completes at once with a receipt (`job_id`, `status` `queued` or `running`); the
  job runs on. One with `wait_seconds` stays in progress while the job runs and completes with the job's full
  detail (`status` `completed`, `failed`, `timed_out` or `cancelled`, `failure_reason`, `usage`). While it is in
  progress its job id is not on the wire.
- Codex passes on no progress of a tool call, so a job's activity comes only from its stream log
  (`<state_dir>/streams/<job_id>.jsonl`), read only when `bridge_state_dir` is given. The log appeared within a
  quarter second of the call's `item/started`, and its header held the call's `label`, `backend`, `model`,
  `effort`, `mode` and `prompt`: a waited run is matched to its log by what the bridge writes for the call's
  arguments (`expected_header`: a review's prompt and default label, a backend shortcut's model, trimming and
  defaults, nothing the call left out), each log given to one call; calls with the same arguments get theirs
  by when their jobs started. A job id from the wire replaces one found in the logs, and no two tasks hold the
  same id. With no state folder a task gets its job id and its end from the wire alone.
- Seen once and not explained: Codex ended the turn 2.2 s after a waited run started with the call still in
  progress, and the call's `item/completed` (with the old turn's id) came 6 s later in the middle of the next
  turn. It ends the task whether a turn is open or not; its tool result is shown only inside a turn, as before.
  With no state folder the task stays `started` until it comes.
- The task's end is the first of: the call's result with a job that has ended, a `jobs` or `cancel` result
  naming the job, the reply to this adapter's own cancel, the log's `end` record. A call that fails (`status`
  failed, an error, `isError`) or whose result cannot be read, with no job id known, ends the task `failed`.
- Stop while a waited run is in progress: `turn/completed` `interrupted` came at once with no `item/completed`
  for the call, and the bridge cancelled the job itself. Such a task ends from its log when one is followed,
  and else `stopped` at the turn's end (with a state folder, when the search for the log gives up or its log is
  lost). Codex's own Stop does not touch a job whose run had returned.
- Stop (`interrupt()`) cancels the bridge jobs the stopped abc turn started that have not ended, as the
  contract says ("and anything it left running"), when the turn ends `interrupted`: a Stop too late to stop
  the turn cancels nothing. A job whose log is still looked for is cancelled when it is found; a refusal is
  one `CallFailed("interrupt")`. Jobs of earlier turns are left alone.
- `stop_task` writes `mcpServer/tool/call {"threadId", "server": "agent-bridge", "tool": "cancel", "arguments":
  {"job_id"}}` and returns; the reply came in about 0.1 s, in a turn or not, with the job `cancelled`, and
  ends the task that holds that job id when it comes. An error reply or `isError` is one
  `CallFailed("stop_task")` while the task runs, and the task is left as it was. An unknown task, one that has
  ended, and one whose job id can come only with the call's result raise `OrchestratorError`; one whose log is
  still looked for is stopped the moment its job id is known.
- `close()` cancels every job of the session that is known and has not ended in the same way, waits up to
  `CLOSE_CANCEL_SECONDS` in all for the replies, then stops Codex. While it waits, the bridge's item lines are
  still read into the tasks (nothing else is handled), and a job learned then is cancelled too. A job not
  confirmed (no reply in time, or Codex gone first) is one `CallFailed("close")`. Killing Codex at once left the
  job's row in the bridge's database `running` for ever. A job whose id was never learned cannot be cancelled.
  When Codex dies by itself nothing can be cancelled, and the tasks are left as they were, as the Claude route
  leaves its own.

Steering (`codex_steer.py`, `Capabilities.steer`). `steer()` sends a message into the running turn with
`turn/steer {"threadId", "expectedTurnId": <Codex's turn id>, "input": <items as turn/start takes them>}`.
What Codex 0.172.0 was seen to do:

1. While a turn runs it answers `{"turnId"}` at once (in one capture, with three refused steers written just
   before, the four replies came together a few seconds later, in the order written).
2. It takes the message in at its next step: a reply it was writing is cut off and never completes (no
   `item/completed` for it), and a new message follows. Taking it in is a `userMessage` item (`item/started`
   and `item/completed`, both with the same id) in the same Codex turn, holding the input as sent.
3. The first `userMessage` item of every Codex turn is the turn's own input. Codex echoes no id of the
   client's, so a steer is matched to its item by order alone.
4. Two steers written one after the other were both taken, as two items in the order written, and the reply
   followed both.
5. A steer while a command runs was taken while it still ran: its item came before the command's result.
6. A steer after the turn's last message, before `turn/completed`, was taken: the turn went on and replied
   to it. A later turn's reply named it as the user's last message.
7. A steer followed at once by `turn/interrupt`: both answered (`{"turnId"}`, then `{}`), then `turn/completed`
   `interrupted` with no item for the steer. Codex drops it.
8. Refusals, all code -32600: `no active turn to steer` (before any turn, and right after one completed),
   ``expected active turn id `X` but found `Y` ``, `input must not be empty`, and `Invalid request: missing
   field \\`expectedTurnId\\``. The adapter sends neither of the last two.
9. A steer while a command's approval was open was taken; once the command was declined, the item came and
   the model followed the message. A decline followed at once by a steer (a command, and an MCP tool call
   declined with `action: decline`, whose item then failed with "user rejected MCP tool call") went the same
   way: the decline's `serverRequest/resolved`, the declined item, then the steer's item.
10. A steer into a plan-mode turn was taken before the plan item, and the plan followed it.
11. A steer with a `localImage` item before its text was taken whole, and the model read the picture.

Not recorded: a declined file change or a permissions request followed by a steer (the adapter treats a
file change like a command; permissions requests are not shown here at all), a steer into the turn that
carries out an approved plan, a steer while Codex retries, a steer into a sub-agent's thread, and whether a
steer Codex dropped stays in the thread's history.

What is built. Each steer has exactly one outcome: `SteerDelivered` when its `userMessage` item comes (the
first item of a Codex turn is its input; each later one is the next steer written into that turn that Codex
has not refused), or `SteerReturned`, always before the `TurnEnded` of its turn and before `SessionEnded`:

- `no_turn` when no turn runs at the call (nothing is written), when Codex refuses it with `no active turn`,
  and when its turn completes by itself before the steer was written or answered: the message goes out as
  the next one.
- `stopped` when its turn ends `interrupted`, Stop or `close()`.
- `failed` with a line when Codex refuses it otherwise ("Codex did not take the message: ..."; it is not
  sent again, since another Codex turn may be running by then), when its turn fails, when the process
  dies, and when its turn completes by itself after Codex accepted the steer and before its item came (not
  recorded: if Codex kept the message, sending it again would put it in twice, so the user decides).

A steer is held, not written, while no Codex turn can take it: before Codex names the turn (it is written
with that id once the `turn/start` reply or `turn/started` gives it), while the plan approval is open or
yes is between its calls (written into the Codex turn that carries out the plan; returned `no_turn` when
Keep planning ends the turn), and once Stop is on its way (Codex would take it and drop it; it comes back
`stopped`). One written into a planning Codex turn and not yet taken when that turn ends into the plan
approval is returned the same way as at a turn's own end: `no_turn`, or `failed` when Codex had accepted it. A `userMessage` item no waiting steer explains is not shown. Images go as
`send()` writes them.

The message of a refusal is a steer with no `message_id`: written right after the decline (with No, and stop
the turn, or with any other answer, a message is ignored; a sub-agent's request offers none). It is shown
once, as a notice ("Your note with the refusal: ..."), when its item comes; if it cannot reach Codex, that
is one `CallFailed("answer")` saying why, and never a `SteerReturned`.

Reopening (`SessionOptions.resume`, `continue_last`, `Capabilities.resume`). What Codex 0.172.0 was seen to do is
recorded in the Codex section of `docs/internals.md`; what is built on it:

- `resume` (any session, whichever client made it): after the handshake, `thread/read {"threadId",
  "includeTurns": false}`, only to learn the folder the session was last used in (an error reply is passed
  over: Codex answers one for a session that does not exist and for one that is not loaded alike), then
  `thread/resume {"threadId", "excludeTurns": true, "cwd", "approvalPolicy", "sandbox", "config"}` in place of
  `thread/start`, with `model` only when one was asked for: Codex gives back the model, effort, policy and
  sandbox the thread last had, and what the request carries wins. The mode is chosen as for a new session, so
  full access never comes back by itself. The config and its one retry are `thread/start`'s. An effort asked
  for goes on `turn/start`, as for a new session; `thread/resume` was never recorded with one. A thread that
  comes back in Codex's plan collaboration mode while the mode is another is taken out of it with one
  `thread/settings/update` before `SessionReady` (not recorded).
- Its reply is read as `thread/start`'s. Then `thread/turns/list {"threadId", "limit": HISTORY_TURNS,
  "itemsView": "full"}`, and only when it is answered `SessionReady` comes, with the history right after it
  (`codex_history.history_event`, oldest turn first, `older` from `nextCursor`), so `send()` raises "still
  starting" until both are queued and no turn can come before the history. An error reply or a page that
  cannot be read is one `Notice` instead, and the session goes on.
- From a folder other than the one the session was last used in (compared by `same_folder`), Codex moves the
  session to this one, and one `Notice` names the folder it came from, after the history.
- `continue_last`: `thread/list {"cwd", "sortKey": "updated_at", "limit": CONTINUE_PAGE, "cursor"}`, newest first,
  page after page (at most `CONTINUE_PAGES`), until an entry whose `originator` is `CLIENT_NAME`; that session is
  reopened as above with no `thread/read` (the list is of this folder). None: one `Notice` and a new session
  through `thread/start`.
- The refusals of `thread/resume` (`RESUME_REFUSALS`: no such session, not a session id, open in another
  process) and any other each end the start in one `SessionEnded("failed_to_start")` with a plain line, and no
  process is left. A `thread/tokenUsage/updated` that comes outside any turn after the reply is usage like any
  other; `thread/goal/cleared` is not read.

- The history shown is cut to the newest whole turns whose entries stay within `HISTORY_ENTRIES` (see
  `codex_history`); Codex still has the whole conversation.
- The reply's `thread.name` (null when never set) is the session's name in `SessionReady`.

Commands (contract rule 12, `Capabilities.run_command`). Codex 0.172.0 runs no slash command for an outside
client: a message that starts with "/" is plain text to the model. So `SessionReady.slash_commands` lists
abc's own (`COMMANDS`), and `run_command` builds each on a call of Codex's own. What Codex was seen to do is
recorded in the Codex section of `docs/internals.md`; what is built on it:

- `/compact`: with no abc turn open, an abc turn starts at once (`TurnStarted`, then a notice saying the
  conversation is being compacted) and `thread/compact/start {"threadId"}` is written. Codex replies `{}` and
  runs a turn of its own holding one `contextCompaction` item; that Codex turn is this abc turn's, read like any
  other (its id for Stop, its usage, its `turn/completed` ending it), and the item's completion is the line that
  it was compacted. An error reply ends the turn `failed`. A message sent with `steer()` while it runs is
  returned `no_turn` at once and nothing is written, so the screen sends it as the next message. With an abc
  turn open (the plan approval included) `Busy` is raised and nothing is written: Codex was seen to end a
  running turn `interrupted` to compact. Stop during the compaction is the stop of any turn: Codex was seen to end
  a compaction turn `interrupted`, with no item, when asked as it began.
- `/rename <name>`: `thread/name/set {"threadId", "name"}` with the argument trimmed, in a turn or not. Its
  reply `{}` keeps the name, sends `SessionReady` again with it, then one `Notice`; an error reply (an empty
  name or one of spaces is refused) is one `CallFailed("run_command")` with Codex's message. The
  `thread/name/updated` notification Codex may send is not read: the reply decides, as for a switch. With
  nothing typed after `/rename`, one `Notice` says the name, or that there is none, and how to set one.
- `/review` (`codex_review.py`) runs only when the user types it; nothing in abc starts one. `/review` alone reviews
  the uncommitted changes (`target {"type": "uncommittedChanges"}`), `/review NAME` the changes against the
  branch NAME (`{"type": "baseBranch", "branch": NAME}`, trimmed). With an abc turn open (the plan approval
  included) `Busy` is raised and nothing is written, as for `/compact`. Then, since Codex checks no target, abc
  checks with `git` in the session's folder, awaited inside `run_command` (local, bounded by `git_check_seconds`,
  in a child process): the folder is in a Git work tree; for `/review` alone something is staged, unstaged or
  untracked; for `/review NAME` the name does not start with "-" and names a commit. A check that fails, and a
  `git` that is missing or slow, turns the command down: one `CallFailed("run_command")` with its line, and nothing
  is written. The mode and the session
  are taken before `git` runs: a mode switch refused meanwhile means the gate writes nothing (see A reply that
  never comes), and a switch of session done meanwhile means nothing is written, with one `Notice`
  (`REVIEW_SESSION_CHANGED`). One that passes opens the
  abc turn before `run_command` returns (`TurnStarted`, then a notice saying what is reviewed), then writes
  `review/start {"threadId", "target"}`. The review runs on the session's thread in two Codex turns: its items
  and its `turn/completed` carry the id the reply gives (R), while its one `turn/started` names another (S), and
  only S is taken by `turn/interrupt` (Codex refuses R). So the reply's id is never used, and Stop is the stop of
  any turn: `turn/interrupt` with the id `turn/started` gave, held until it comes. Items are shown as in any
  turn: the reviewer's commands are steps; `enteredReviewMode` shows nothing (abc's line says it); the prompt
  Codex writes itself, a `userMessage`, is not shown and is not counted as a steer's item; the review's text
  comes twice (the `exitedReviewMode` item's `review`, then a completed `agentMessage`) and is shown once, as the
  message (`ReviewText`: when the message differs, as after a stop, the exit item's text is a notice before it).
  The empty `agentMessage` Codex starts and never completes shows nothing. `turn/completed` ends the turn with its
  status. An error reply to `review/start` ends it `failed` with Codex's message. A message sent with `steer()`
  during the review comes back `no_turn` at once and nothing is written, an approval in it offers no message with
  No (a message into a review was never recorded), and `send()` raises `Busy`. A stopped review's commands are
  not ended with `thread/backgroundTerminals/*`: Codex was seen to end the one running itself and to list no
  background terminal after; a late line of one would be dropped as any outlived command's.
  In a reopened session a review's two saved turns read as one (see `codex_history`).

Sessions in one window (contract rule 13, `Capabilities.sessions`). One Codex process holds several threads: a
second `thread/start` works and its thread knows nothing of the first, `thread/resume` reopens a saved session
while the process has a thread of its own, and `thread/unsubscribe` leaves a thread. What Codex 0.172.0 was seen to
do is recorded in the Codex section of `docs/internals.md`; what is built on it:

- Every call is refused with `Busy` and nothing written while a turn is open (the plan approval included), and
  while another switch is on its way; also while a bridge job of the session has not ended,
  with a line that says how many and that they can be stopped (Ctrl+T, then x) or waited for. Nothing is
  cancelled by itself: unsubscribing a thread with jobs running was never recorded. Also while a switch of the
  permission mode is unanswered or queued (`MODE_SWITCHING`): its reply could change the mode after the new thread was
  opened with it. Also while a stopped sub-agent's commands are still being ended (`CLEANUP_PENDING`), and while
  a sub-agent given work has not started its run (`WORK_PENDING`). Each of these waits on Codex ends at the bound
  (see Plan mode). The work checks are made again right before the switch is done (`_held_by_work`): work of the
  session being left that came while Codex opened the new one refuses the switch with the same line. The thread is
  opened, and `SessionReady` reports, the mode in force at the call, and for
  a fresh session the model its `thread/start` carried.
- `new_session()`: `thread/start` with the session's folder, the window's mode (its policy and sandbox) and model,
  and the bridge's config, through `_open_thread` as at start-up, its one retry included. Codex's `thread/start`
  was never recorded with an effort, so the window's effort goes on every `turn/start` of the new thread. The
  plan collaboration mode is set with `thread/settings/update` as at start-up.
- `open_session(id)`: the start-up's reopening, `thread/read` for the folder then `thread/resume` with the window's
  mode, the bridge's config and no model, so the session comes back with the model and effort it last had; one
  history page; and the `MOVED` notice when it was last used in another folder. Opening the session the window
  is in raises at once. The `RESUME_REFUSALS` lines refuse the switch instead of ending abc; the one for a
  session open in another window says to try again there (`HELD_IN_WINDOW`), since abc is running.
- In plan, or with an opened thread back in Codex's plan collaboration mode, the switch sets the collaboration
  mode with one `thread/settings/update` before it is done, as at start-up (on a second thread: not recorded);
  a refusal of it, or no reply within the bound (`SWITCH_PLAN_UNANSWERED`), leaves the new thread again and
  refuses the switch, and a later reply is dropped.
- Until the switch is done, nothing of the window's own state changes, `send()` and the other calls raise `Busy`,
  and the new thread's lines (its MCP servers starting, its usage after the resume reply) are held, the servers'
  states apart from the rest (the latest per thread and server), so no other line can crowd them out of the
  `HELD_LINES` kept; for a fresh thread, whose id is not known until Codex's reply, every other thread's lines
  are, and they are let go once the reply names it. A saved session's lines are held only once `thread/resume`
  is written: one before it is of an earlier subscription (a session the window left) and is dropped. A refusal
  drops them, leaves a thread already loaded for it with `thread/unsubscribe`, and is one `CallFailed`.
- Done: the per-session state is reset (name, model and effort, the context meter, the settings switches, the
  requests, the plan approval's state and the turn's leftover items, all already cleared at the turn's end, and
  the bridge tasks, which all ended; the old ones are still awaited at close), a counter
  makes a late reply to a `/rename` or a settings update of the old session be dropped, `SessionReady` goes out
  with the new id, then the history, its notices and the held lines, and then `thread/unsubscribe` of the old
  thread, whose reply is not read. Kept for the process: the turn numbering (ids stay unique), the steering
  bookkeeping (empty between turns), the models, the version, and the MCP servers by name only: each is
  `NOT_REPORTED` until the new thread reports it, never the old session's state.
- A thread left is in `_left`: Codex still sends `thread/status/changed` for it and would send a turn's
  notifications to anyone who started one, and none of its lines is read, not even the file-change and
  resolved-request tracking that counts for a sub-agent's thread. A request of a left thread is refused at once
  and shown nowhere. Opening it again takes it out (Codex notifies a resumed thread in full again).
- `list_sessions(cursor)`: `thread/list {"cwd", "sortKey": "updated_at", "limit": SESSIONS_PAGE, "cursor"}`, one
  `SessionList` per page with Codex's `nextCursor`. Each entry: `name` (null when never set), `preview`,
  `recencyAt` (else `updatedAt`) as when it was used, `originator` as the app that made it, and `current` when
  its id is the window's thread. A session open in another process is listed like any other; opening it is
  refused. A thread that never had a turn is not listed and cannot be opened.
- The session's own sub-agents are counted with its bridge jobs in the refusal of a switch, and at the switch
  every thread of them is added to `_left` (see Sub-agents).

Sub-agents (`codex_children.py`; contract rule 14). Codex starts sub-agents of its own as child threads of the
same connection. What Codex 0.172.0 was seen to do (`child`, `child_two`, `child_stop`, `child_stop_all`,
`child_stop_one`, `child_stop_told`, `child_outlives`; facts 1 to 12 in `docs/internals.md`): the main thread's
`subAgentActivity` items say when the main agent starts one (`started`, with its thread id, its `agentPath` and
its model), gives one more work (`interacted`) or sees one end (`completed`); the sub-agent's own thread has its
turns and items, and no `thread/started`; its nickname is only in `thread/read`, which gives it at once, before
the sub-agent's turn has started; `turn/interrupt` of the main turn
leaves it running, and of its own turn leaves its command running until `thread/backgroundTerminals/terminate`;
one not waited for outlives the turn and starts no main turn when it ends; told with a steer that the user stopped
one, the main agent did not start it again, and not told, it did. The older collaboration items are read too: on
the NVIDIA route (`nvidia.py`) Codex names its sub-agents with `collabAgentToolCall` items (`spawnAgent`, `sendInput`
and `wait`) and never with `subAgentActivity`, and `codex_children.py` says how each is read. What is built:
- Each sub-agent is one task, its thread id the task id, its rows and work as `codex_children.py` says: a
  `TaskUpdated` with `activity`, the label, the model and `kind` `agent`; its work as `TaskActivity`, never
  `Activity`; one `TaskAnswer` for a run that ends with a final answer; with or without a turn open. Its usage
  never reaches the context meter. The main turn shows one step line per sub-agent started, and nothing for a
  `wait` or the other two kinds. A `spawnAgent` that started one is one step line too (`SUB_AGENT_SPAWNED`, its
  task's first line and its model), one that failed is none (`spawn_threads`), and a `sendInput` or a `wait` is
  none. A thread named by both shapes is one step line, the first shown (`spawn_line_shown`, live and in a
  reopened session's history alike), and one task.
- An item about a sub-agent is read as the work of the abc turn that holds the Codex turn its `turnId` names
  (`_turn_owners`), not of the turn open when it comes: a `spawnAgent` completed after its turn ended still belongs
  to that turn, and is stopped at once when that turn was stopped.
- A reopened session, or one opened in the window, remembers the sub-agents its saved turns started
  (`saved_sub_agents`); one given work again in it gets its row then, with its saved label and model.
- Its nickname is asked for once, with `thread/read`, as soon as the main thread's item makes it known (for one a
  `spawnAgent` started, at its first `turn/started`); the reply puts the name on its row while it runs, and on
  the answers and stop lines that follow. A failed or missing reply leaves the label and is not asked again.
- Stop ends the abc turn as before, then each sub-agent the turn started or last gave work to that still runs:
  `turn/interrupt` of its turn, then at its end `thread/backgroundTerminals/list` and `terminate` of the commands
  its run left open. One given work whose run has not started yet is stopped as it starts, and so is one whose
  `spawnAgent` ends after the stopped turn: until it does, within the bound, a switch is refused with
  `WORK_PENDING`. Until the list and terminate calls of each stopped run are answered, within the bound, a switch
  of session is refused with its own line; past it one `CallFailed` says the commands may still be running, and a
  list that comes later still ends them.
  `stop_task` on one does the same and then tells the main agent in one line (`TELL_STOPPED`, or
  `TELL_STOPPED_THREAD` with its thread id for one a `spawnAgent` started), a steer of the adapter's own whose
  outcome is shown as a line in the turn (`TOLD`) or a `Notice`; with no turn open, or in a compaction or a
  review, nothing is sent and a `Notice` says so. Only the abc turn open when x was pressed is told, each stop
  its own: when it has ended by the time the sub-agent's run ends, nothing is sent and `NOT_TOLD_TURN_OVER` says
  so.
- Not recorded, so nothing is built on them: a sub-agent of a sub-agent, a sub-agent whose turn fails, other
  collaboration tools than `wait` on this route (`spawnAgent` and `sendInput` were recorded on the NVIDIA route
  only, and a `sendInput` naming a thread abc does not know was not recorded), a steer while the main agent is not
  waiting, a switch or `/review` with one running (refused), and reading a sub-agent's history in a reopened
  session (not done). A `sendInput` before a gap, a late `spawnAgent`, a sub-agent of a saved turn given work
  again and both item shapes for one thread are composed from the recordings in the tests, not seen from Codex.

MCP servers (contract rule 16). `/mcp add` and `/mcp remove` change the servers in Codex's own config file, through the
running app-server, never by writing the file here (`codex mcp add` is never run). `prepare_mcp_change` asks
`config/read {"includeLayers": true}` and takes the user layer's `file` and `version`; a server of that name in that
layer's `mcp_servers` is one an add replaces, and a remove of a name not there is refused (one from a plugin or a system
file is not abc's to remove). `apply_mcp_change` writes `config/value/write` with `keyPath` `mcp_servers.<name>`, the
entry (stdio `command`, `args` and `env`; HTTP `url` and `http_headers`; `null` to remove), `mergeStrategy` `replace`,
that file and `expectedVersion`: a file changed since gives `configVersionConflict`, and the change is refused with
nothing written. Then `config/mcpServer/reload`, and one line says whether Codex confirmed it; a reload that fails or is
not answered after the write is a change made that Codex did not confirm. Nothing reads the servers' status back:
`mcpServerStatus/list` starts every configured server. Codex loads the change for the next turn. The wire log is given
copies in which a `config/read` reply's `result`, a `config/value/write`'s `params.value` and its error's `message` are
a fixed placeholder (`_hiding_config`). Each reply is bounded as the route's other held replies are (`hold_seconds`).
NVIDIA runs the same calls against its own app-server, whose home is the NVIDIA one. The name `agent-bridge` is refused
(`mcp_edit.check`).

The faster tier (contract rule 17, `/fast`). What Codex 0.172.0 was seen to do: `model/list` gives each model
`serviceTiers` (none, one or more, each `{"id", "name", "description"}`, such as `priority`, "Fast", "2x speed,
increased usage", the description differing by model) and `defaultServiceTier` null; the `thread/start` reply has
`serviceTier` null; `thread/settings/update {"threadId", "serviceTier"}` is answered `{}` at once, between turns or in
one, then `thread/settings/updated` says the tier in force (`"default"` once it is off); a call that changes nothing
sends no notification; every other settings update's notification carries the tier in force too; and a tier the model
does not list is accepted with `{}`. What is built:
- `Capabilities.fast` is the first tier the model in force lists, in Codex's words, read from the kept model list; none
  listed is None. A model switch whose reply changes what is offered sends `SessionReady` again, after its
  `StateChanged`: capabilities travel only there.
- `set_fast(on)` writes one `thread/settings/update` with `serviceTier` alone: the listed id to turn it on, `"default"`
  to turn it off, never an id the model does not list, and nothing else, so it neither undoes nor is undone by a mode,
  model or effort switch written beside it. It is not one of those switches: it is not queued behind a mode switch and
  holds no turn back. Its reply is its one outcome, `StateChanged(fast=on)` or one `CallFailed("set_fast")` with
  Codex's message; with no reply within the hold bound it is given up on (`FAST_UNANSWERED`), and a reply that comes
  later is dropped. Two calls in a row are both written, each with its own outcome, in the order Codex answers. On
  while a model switch is unanswered is refused (`Busy`): the tier would be the one of the model being left. Off is
  written also when the model in force lists no tier and one is still on.
- `thread/settings/updated` of the session's own thread is read for its `serviceTier` alone (the rest of it is still
  not read, see Switching): null and `"default"` are no tier. The faster tier is on when the thread's tier is the
  one the model in force offers, or any tier when the model offers none (one left on from a model that did). A
  thread on another tier (`flex`, the slower one Codex's config can set; not seen on a wire, composed in the tests)
  is not shown as fast: one `Notice` names it, once per tier, `/fast on` replaces it and `/fast off` is refused
  (`Unsupported`) and leaves it, as it is not abc's to drop. One that differs from what abc last
  reported is one `StateChanged(fast=...)` (a tier Codex changed by itself, or one left on after a switch to a model
  that lists none); while a `set_fast` is unanswered it is only kept, since the reply is the outcome, and a call
  that then fails or is given up on is followed by one `StateChanged` when the tier kept is not the one shown. Before
  the session is ready it is only taken in.
- A session opened in the window (`/clear`, `/resume`) starts with the tier its `thread/start` or `thread/resume` reply
  gives, in its `SessionReady`; nothing is carried over. A `set_fast` unanswered when the switch is done ends in one
  `CallFailed` (`FAST_LEFT`) after that `SessionReady`, and one unanswered at the end in one `CallFailed`
  (`FAST_ENDED`) before `SessionEnded`. A notification before its call's reply was not recorded.

Not built yet: loading turns older than the newest `HISTORY_TURNS`, a `/review` of a commit or with instructions
of the user's own, and searching the saved sessions.
"""

from __future__ import annotations

import asyncio
import copy
import json
import math
import os
import sys
import tempfile
import uuid
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agent_bridge.chat import big_results, mcp_edit
from agent_bridge.chat.bridge_tasks import BridgeTasks
from agent_bridge.chat.codex_children import (
    Child,
    Children,
    Saved,
    label_of,
    spawn_line_shown,
    spawn_threads,
    task_label,
)
from agent_bridge.chat.codex_history import HISTORY_TURNS, history_event, saved_sub_agents
from agent_bridge.chat.codex_holds import MODE, PREPARE, SECONDS, SETTLE, SETUP, SWITCH, TURN, Holds
from agent_bridge.chat.codex_review import (
    CHECK_SECONDS,
    REVIEW,
    REVIEW_REFUSED,
    REVIEW_SESSION_CHANGED,
    REVIEW_WAIT,
    ReviewText,
)
from agent_bridge.chat.codex_review import check as review_check
from agent_bridge.chat.codex_review import target as review_target
from agent_bridge.chat.codex_steer import NOTE_LOST, STEER, Steer, Steers
from agent_bridge.chat.contract import (
    PLAN_HEADING,
    PLAN_NO,
    PLAN_QUESTION,
    Activity,
    ApprovalClosed,
    ApprovalOption,
    ApprovalRequested,
    Busy,
    CallFailed,
    Capabilities,
    ChatEvent,
    Choice,
    ImageAttachment,
    MAX_IMAGE_BYTES,
    McpChange,
    McpChanged,
    McpChangeReady,
    McpServer,
    ModelChoice,
    Notice,
    OrchestratorError,
    Question,
    QuestionOption,
    RateLimit,
    SessionEnded,
    SessionInfo,
    SessionList,
    SessionOptions,
    SessionReady,
    SlashCommand,
    StateChanged,
    SteerReturned,
    TurnEnded,
    TurnStarted,
    Unsupported,
    UsageUpdated,
    add_env,
)
from agent_bridge.chat.images import IMAGE_NO_BYTES, IMAGE_TOO_LARGE
from agent_bridge.chat.rpc import METHOD_NOT_FOUND, Reply, RequestId, RpcClosed, RpcError, RpcPeer, RpcStartError
from agent_bridge.nesting import ENV_PARENT_JOB, ENV_PARENT_OWNER
from agent_bridge.stream_events import StreamEvent, unwrap_shell_command
from agent_bridge.chat import tools_policy
from agent_bridge.toolsvc import launch as tools_launch

ROUTE_ARGS: tuple[str, ...] = ("app-server", "--stdio")
# Codex gives an app-server client one tool its own command line does not get, `request_plugin_install`, inside
# the `exec` tool's description. With it the start of every request differs from the one Codex's own CLI sends, and
# the first call of a session was then read from the provider's cache about half the time (5 of 10 one-word runs,
# against 10 of 10 with it off and 10 of 10 for `codex exec`; Codex 0.177.3, gpt-6.3-astra). abc has no screen for a
# plugin suggestion, so it is switched off. It goes before every other `-c`, so one given later wins.
NO_TOOL_SUGGEST = "features.tool_suggest=false"
# Codex's own sub-agents, off without `SessionOptions.own_agents`. Its `multi_agent` features do not take them away: a
# gpt-6 thread had `spawn_agent` with both off, and none with this (Codex 0.177.4), and about 1,400 fewer tokens a call.
NO_OWN_AGENTS = "agents.enabled=false"
CLIENT_NAME = "abc"
NOT_LOGGED_IN = "Codex is not logged in. Run `codex login` in a terminal, then start abc again."
DECLINED_NOTICE = "Codex asked for approval ({what}); it was declined, because abc does not handle {method} yet."
UNHANDLED_NOTICE = "Codex sent {method}; abc does not handle it yet, so it was refused."

# Reopening a session (see Reopening). The refusals of `thread/resume`, by the words of Codex's message, and the
# line each start ends with; any other refusal ends it with Codex's own message.
RESUME_REFUSALS: tuple[tuple[str, str], ...] = (
    ("no rollout found", "Codex has no session with the id {id}."),
    ("invalid session id", "{id} is not a Codex session id."),
    ("already has an active writer",
     "Codex session {id} is open in another window. Close it there first, then start abc again."),
)
# The same refusal for a switch inside an open window (`/resume`): abc is running, so nothing is started again.
HELD_ELSEWHERE = "already has an active writer"
HELD_IN_WINDOW = "Codex session {id} is open in another window. Close it there first, then try again."
RESUME_REFUSED = "Codex did not reopen session {id}: {message}"
MOVED = "This session was last used in {was}. It works in {now} now."
CONTINUE_NONE = "There is no earlier abc session in this folder, so this is a new session."
CONTINUE_TOO_FAR = ("abc found none of its own sessions among the newest {count} in this folder, so this is a new "
                    "session.")
HISTORY_FAILED = "The earlier conversation could not be loaded ({why}). The session goes on from where it was."

# abc's own commands on Codex (see Commands). Codex has none an outside client can run by a message: each is
# built here on a call of Codex's own.
COMPACT = "thread/compact/start"
RENAME = "thread/name/set"
COMMANDS: tuple[SlashCommand, ...] = (
    SlashCommand("compact", "Compact the conversation to free context", "", "codex"),
    SlashCommand("rename", "Give this session a name", "<name>", "codex"),
    SlashCommand("review", "Have Codex review the uncommitted changes, or the changes against a branch", "[branch]",
                 "codex"),
)
COMPACT_WAIT = "A turn is running. Wait for it to end, then run /compact again."
COMPACTING = "Compacting the conversation."
COMPACT_REFUSED = "Codex did not compact the conversation: {message}"
NAMED = "This session is now named “{name}”."
NAME_NOW = "This session is named “{name}”. /rename <name> gives it another."
NO_NAME = "This session has no name. /rename <name> gives it one."
RENAME_REFUSED = "Codex did not rename the session: {message}"
NO_COMMAND = "Codex has no command /{name} here."
# `--continue` reads the folder's sessions this many at a time, newest first, and stops after this many pages.
CONTINUE_PAGE = 25
CONTINUE_PAGES = 8

# Sessions in one window (see Sessions in one window). The list is read this many at a time, newest first.
SESSIONS_PAGE = 25
LIST = "thread/list"
UNSUBSCRIBE = "thread/unsubscribe"
SWITCH_TURN = "A turn is running. Wait for it to end, then try again."
SWITCHING = "abc is switching sessions. Wait for that to finish, then try again."
MODE_SWITCHING = "abc is still switching the permission mode. Wait for that to finish, then try again."
# A switch while a stopped sub-agent's commands are being ended, or while work given to one has not started: each
# waits for Codex, within the bound (`codex_holds.py`).
CLEANUP_PENDING = ("abc is still ending the commands a stopped sub-agent left running. Wait for that to finish, then "
                   "try again.")
WORK_PENDING = "A sub-agent was given work and has not started it yet. Wait for it to start, then try again."
SAME_SESSION = "This window is in session {id} already."
NO_SESSION_ID = "Give the id of the session to open."
NEW_SESSION_REFUSED = "Codex did not start a new session: {message}"
LIST_REFUSED = "Codex did not list the sessions: {message}"
HELD_LINES = 200  # at most this many lines of the session being switched to are held until the switch is done
MCP_STATUS = "mcpServer/startupStatus/updated"
# An MCP server's state in a session switched to, until its own thread reports one: Codex starts the servers per
# thread, and the bridge only at its first tool call on a later thread (see Sessions in one window).
NOT_REPORTED = "not reported yet"


DELTAS = frozenset({"item/agentMessage/delta", "item/reasoning/textDelta", "item/reasoning/summaryTextDelta",
                    "item/plan/delta", "item/commandExecution/outputDelta"})


def delta_event(method: str, params: dict[str, Any]) -> StreamEvent | None:
    """A piece of an item (one of `DELTAS`) as a stream event: the same for the session's own thread and for a
    sub-agent's, so a sub-agent's transcript is drawn as the conversation is."""
    item_id = _str(params.get("itemId"))
    if method == "item/agentMessage/delta":
        return StreamEvent("message_delta", text=_str(params.get("delta")) or "", item_id=item_id, raw_type=method)
    if method in {"item/reasoning/textDelta", "item/reasoning/summaryTextDelta"}:
        return StreamEvent("thinking_delta", text=_str(params.get("delta")) or "", item_id=item_id, raw_type=method)
    if method == "item/plan/delta":
        # The plan streams like a message, so its row is built as it is written (see `item_events`).
        return StreamEvent("message_delta", text=_str(params.get("delta")) or "", item_id=item_id, raw_type=method)
    if method == "item/commandExecution/outputDelta":
        # Passed on piece by piece, as it came: the pieces do not follow lines and are lossy under load, so the
        # screen joins them into a preview and the item's `aggregatedOutput` stays the real output.
        delta = _str(params.get("delta"))
        return StreamEvent("command_output", text=delta, item_id=item_id, raw_type=method) if delta else None
    return None


def jobs_running(count: int, agents: int = 0) -> str:
    """The line a switch is refused with while sub-agent jobs of the session (`count`) or Codex's own sub-agents
    (`agents`) still run: how many in all, and that they can be stopped or waited for. Nothing is cancelled by
    itself. With bridge jobs alone it is the line it was before Codex's own sub-agents were shown."""
    total = count + agents
    one = total == 1
    them = "it" if one else "them"
    what = f"sub-agent job{'' if one else 's'}" if not agents else f"sub-agent{'' if one else 's'}"
    return (f"{total} {what} of this conversation {'is' if one else 'are'} still running. "
            f"Stop {them} (Ctrl+T, then x) or wait for {them} to end, then try again.")

# The bridge's MCP server as Codex names it, and the tools it registers (`agent_bridge.server`).
BRIDGE_SERVER = "agent-bridge"
BRIDGE_TOOLS: tuple[str, ...] = ("run", "jobs", "cancel", "usage", "backends")
BRIDGE_CONFIG_KEY = f"mcp_servers.{BRIDGE_SERVER}"  # how a Codex config error names the bridge's settings
TOOLS_CONFIG_KEY = f"mcp_servers.{tools_launch.SERVER}"  # and abc's tool server's
TOOL_CALL = "mcpServer/tool/call"  # the client calling an MCP tool of the thread itself (a bridge `cancel`)

# At close, how long in all to wait for the bridge's replies to the cancels of the jobs still running.
CLOSE_CANCEL_SECONDS = 5.0

DEFAULT_MODE = "workspace"
FULL_ACCESS = "full-access"
PLAN = "plan"
READ_ONLY = "read-only"  # abc's read jobs (`agents/routes.py`): not in the mode menu
SUB_AGENT = "Sub-agent: "

# Codex's own sub-agents (see Sub-agents). The step line a `subAgentActivity` that started one is, live and in a
# reopened session's history alike, and the one a `spawnAgent` is; the line written into the running turn when the
# user stops one with x on its row (the words a recording showed Codex follow; with the thread id for one a
# `spawnAgent` started, as recorded on NVIDIA), and the lines that say what became of it.
SUB_AGENT_STARTED = "Started the sub-agent {label}"
SUB_AGENT_SPAWNED = "Started a sub-agent: {label}"
TELL_STOPPED = "The user stopped the sub-agent at {path}. Do not start it again or send it anything more."
TELL_STOPPED_THREAD = "The user stopped the sub-agent {thread}. Do not start it again or send it anything more."
TOLD = "abc told Codex: {text}"
NOT_TOLD_NO_TURN = "Stopped {title}. No turn was open, so nothing was sent to Codex."
NOT_TOLD_TURN_OVER = "Stopped {title}. The turn it was stopped in has ended, so nothing was sent to Codex."
NOT_TOLD_TAKES_NONE = "Stopped {title}. The running turn takes no message, so nothing was sent to Codex."
NOT_TOLD = "Stopped {title}, but Codex was not told: {why}"

# Stop also ends the commands the stopped turn left running. Codex keeps such a command alive as a background
# terminal of the thread after `turn/interrupt`; with this off it is left to end by itself.
STOP_ENDS_COMMANDS = True


@dataclass(frozen=True)
class Mode:
    choice: Choice
    approval_policy: str
    sandbox: str
    collaboration: str = "default"  # Codex's collaboration mode: "plan" only in plan mode


MODES: dict[str, Mode] = {
    "workspace": Mode(Choice("workspace", "Never ask, stay in the project",
                             "Codex asks nothing; its commands and edits are held to the project folder"),
                      "never", "workspace-write"),
    "ask": Mode(Choice("ask", "Ask before leaving the project",
                       "Codex asks before it does what its sandbox would block"),
                "on-request", "workspace-write"),
    PLAN: Mode(Choice(PLAN, "Plan, change nothing",
                      "Codex reads and plans; it changes nothing until you approve the plan"),
               "never", "read-only", collaboration="plan"),
    FULL_ACCESS: Mode(Choice(FULL_ACCESS, "Never ask, no sandbox", "Codex asks nothing and runs with no sandbox"),
                      "never", "danger-full-access"),
    READ_ONLY: Mode(Choice(READ_ONLY, "Read only", "Codex asks nothing and changes nothing"), "never", "read-only"),
}

# How `thread/settings/update` spells each mode's sandbox; `thread/start` takes the names in `Mode.sandbox`.
SANDBOX_POLICY = {"workspace-write": "workspaceWrite", "read-only": "readOnly", "danger-full-access": "dangerFullAccess"}
SETTINGS_UPDATE = "thread/settings/update"
PREPARE_PLAN = "thread/prepareApprovedPlan"
LEAVE_REFUSED = "Codex did not leave plan mode: {message}"
# How long abc waits for a reply that holds the user back (a mode switch's, a stopped sub-agent's command cleanup) or
# for a sub-agent given work to start it, before it goes on without it (`codex_holds.py` says why 30 s).
HOLD_SECONDS = SECONDS
# A mode switch with no reply within the bound: the mode is not confirmed, and the next turn confirms it first.
MODE_UNCONFIRMED = ("Codex did not answer the switch to {mode}, so the mode is not confirmed. abc stays in {now} and "
                    "tells Codex so with the next turn.")
NOT_ANSWERED = "it did not answer in time, so the mode is not confirmed."
# The gate before every Codex turn (`_gate`): what a turn that did not start ends with, one line each.
NOT_SENT_MODE = "Not sent: the mode is {mode}, not {asked} as when you sent it. Check the mode, then try again."
NOT_SENT_UNCONFIRMED = ("Not sent: Codex did not confirm the {mode} mode. Switch the mode again, or /clear for a fresh "
                        "session.")
NOT_SENT_WAITING = "Not sent: Codex has not answered the mode switch yet. Try again once the mode shows."
# A write to Codex that failed while its process still runs (its input closed): the call never reached it.
WRITE_LOST = "Codex stopped reading its input. Quit abc and reopen the session with --resume."
NOT_SENT_WRITE = f"Not sent: {WRITE_LOST}"
RENAME_UNCONFIRMED = ("Codex has not confirmed the new name “{name}” in time, so it is not shown. Should Codex confirm "
                      "it later, the session shows it.")
RENAME_LEFT = "Codex did not rename the session: the window moved to another session first."
RENAME_ENDED = "Codex did not rename the session: the session ended first."
# `--continue` asked Codex for the folder's sessions and had no answer within the bound: as when it finds none.
CONTINUE_UNANSWERED = "Codex did not list this folder's sessions in time, so this is a new session."
# With the work record shared, abc adds one line to the developer instructions; Codex's answer about the owner's own
# could not be read, so nothing was added and the owner's stand as they are.
INSTRUCTIONS_UNREAD = ("abc could not read your Codex developer instructions, so its line about the work record (abc "
                       "recall) was not added to them. Yours are unchanged.")
SERVERS_UNREAD = "Codex did not say which MCP servers it has, so abc could not turn them off for this job."
LIST_UNANSWERED = "Codex did not list the sessions in time. Try again."
LIST_ENDED = "Codex did not list the sessions: the session ended first."
# A user's switch of a setting still unanswered, or waiting its turn, when the session ends (contract rule 8).
SWITCH_ENDED = "Codex did not switch {asked}: the session ended first."
SESSION_SWITCH_ENDED = "The window did not switch sessions: the session ended first."
# Limits on request (contract rule 15): `account/rateLimits/read`, with a label for the windows `_limits` names.
LIMITS_READ = "account/rateLimits/read"
LIMIT_LABELS = {300: "5-hour window", 10080: "Week"}  # by the minutes Codex reports for the window
LIMITS_BUSY = "abc is reading the limits from Codex already: the answer comes in a moment."
LIMITS_REFUSED = "Codex did not report the limits: {message}"
LIMITS_UNANSWERED = "Codex did not report the limits within {seconds:g} seconds, so they were not read."
LIMITS_ENDED = "The session ended before Codex reported the limits."
LIMITS_UNREADABLE = "its answer was in a form abc cannot read"
LIMITS_STARTING = "The Codex session is still starting."  # the line the other calls give then
# The faster tier (contract rule 17, see The faster tier): `serviceTier` alone on a settings update, the listed id or
# "default", and the notification that says the tier in force.
SETTINGS_UPDATED = "thread/settings/updated"
TIER_OFF = "default"
FAST_NONE = "The model {model} offers no faster tier."
FAST_REFUSED = "Codex did not turn the faster tier {state}: {message}"
FAST_MODEL_SWITCHING = "abc is still switching the model. Wait for that to finish, then turn the faster tier on."
FAST_UNANSWERED = ("Codex did not answer the switch of the faster tier within {seconds:g} seconds, so it is not "
                   "confirmed.")
FAST_ENDED = "Codex did not turn the faster tier {state}: the session ended first."
FAST_OTHER_TIER = ("Codex is on its {tier} service tier, which is not the tier /fast switches here ({label}). "
                   "/fast on replaces it.")
FAST_OTHER_NONE = ("Codex is on its {tier} service tier. The model {model} offers no faster tier, so /fast leaves "
                   "it as it is.")
FAST_OTHER_OFF = "Fast is off. Codex is on its {tier} service tier, which /fast leaves as it is."
FAST_LEFT = "Codex did not turn the faster tier {state}: the window moved to another session first."
# A switch of a setting still unanswered when the window moved to another session that was not opened with it.
SWITCH_LEFT = "Codex did not switch {asked}: the window moved to another session first."
PLAN_NOT_STARTED = "The plan was not carried out: the mode was switched again before it started."
# Yes came while a switch out of plan was unanswered, and Codex refused it.
PLAN_NOT_SWITCHED = "The plan was not carried out: the switch to {mode} did not go through."
# Yes came while mode switches were unanswered or queued, and they had not all ended within the bound, or the one
# the plan was to be carried out in was given up on unanswered.
PLAN_NOT_SETTLED = "The plan was not carried out: Codex did not answer the mode switch in time."
PLAN_UNCONFIRMED = ("The plan was not carried out: Codex did not confirm the {mode} mode. Switch the mode again, or "
                    "/clear for a fresh session.")
# Bounded waits of plan mode's own calls (`codex_holds.py`): the update that sets plan on a thread being started or
# opened, and an approved plan's `thread/prepareApprovedPlan`.
START_PLAN_UNANSWERED = "Codex did not answer in time when abc set up plan mode, so the session did not start."
SWITCH_PLAN_UNANSWERED = ("Codex did not answer in time when abc set up plan mode there, so the window stays in this "
                          "session. Try again, or leave plan mode first.")
PREPARE_UNANSWERED = "Codex did not answer in time, so the plan was not carried out. The session stays in plan mode."
# A switch of session (`/clear`, `/resume`) one of whose calls Codex did not answer within the bound.
SWITCH_UNANSWERED = "Codex did not answer in time, so the window stays in this session. Try again."

# The agent's own MCP servers (see MCP servers): Codex's calls, and every line the two calls send.
CONFIG_READ = "config/read"
CONFIG_WRITE = "config/value/write"
MCP_RELOAD = "config/mcpServer/reload"
VERSION_CONFLICT = "configVersionConflict"
MCP_NO_SCOPE = "Codex keeps its MCP servers in one place, its own config file: leave out --scope."
MCP_WRITES = "Codex writes [mcp_servers.{name}] in {file}:"
MCP_REMOVES = "Codex removes [mcp_servers.{name}] from {file}."
MCP_NEXT_TURN = "Codex loads it for the next turn."
MCP_GONE_NEXT_TURN = "Codex stops using it from the next turn."
MCP_NOT_IN_FILE = ("There is no server {name} in Codex's own config file; one that comes from a plugin or a system "
                   "file is not abc's to remove.")
MCP_NO_FILE = "Codex did not name its own config file and its version, so abc asked it to write nothing."
MCP_READ_REFUSED = "Codex did not read its config: {message}. Nothing was written."
MCP_READ_UNANSWERED = "Codex did not read its config in time. Nothing was written."
MCP_READ_ENDED = "The session ended before Codex read its config. Nothing was written."
MCP_READ_LOST = f"Nothing was written: {WRITE_LOST}"
MCP_CONFLICT = ("Codex's config changed since abc asked, so nothing was written. Ask again to see the change as it is "
                "now.")
MCP_WRITE_REFUSED = "Codex refused the change: {message}"
MCP_WRITE_UNANSWERED = "Codex did not answer in time, so the change is not confirmed: it may or may not be written."
MCP_WRITE_ENDED = "The session ended before Codex answered, so the change is not confirmed."
MCP_WRITE_LOST = f"The change did not reach Codex: {WRITE_LOST}"
MCP_WRITTEN = "Codex wrote [mcp_servers.{name}] in {file}."
MCP_REMOVED = "Codex removed [mcp_servers.{name}] from {file}."
MCP_ANSWERED = "Codex answered: {status}."
MCP_RELOADED = "Codex reloaded its MCP servers."
MCP_LOAD_UNCONFIRMED = "Codex did not confirm reloading its MCP servers: {why}"
WIRE_HIDDEN = "(not logged by abc: it may hold secret values)"
MCP_NO_ANSWER = "it did not answer in time."
MCP_ENDED_AFTER_WRITE = "the session ended first."

_COMMAND_APPROVAL = "item/commandExecution/requestApproval"
_FILE_APPROVAL = "item/fileChange/requestApproval"
_ELICITATION = "mcpServer/elicitation/request"
_QUESTION = "item/tool/requestUserInput"
_NO_ANSWER: dict[str, Any] = {"answers": {}}  # read by the model as "no answer", and the turn goes on
_DECISION = {"allow": "accept", "allow_session": "acceptForSession", "deny": "decline", "stop": "cancel"}
_NOTE_KINDS = frozenset({"command", "edit", "mcp"})  # the approvals whose No may carry a note (see Steering)
_SESSION_ONLY = "Lasts until this session ends; nothing is saved."

_IMAGE_SUFFIX = {"image/png": ".png", "image/jpeg": ".jpg", "image/jpg": ".jpg", "image/gif": ".gif",
                 "image/webp": ".webp"}
# An image held in memory that is empty or larger than `MAX_IMAGE_BYTES` is refused before a turn opens and before
# any temp file is written, in the words the agy route uses.
_TURN_STATUS = {"completed": "completed", "interrupted": "interrupted", "failed": "failed"}


def own_agents_off(options: SessionOptions) -> tuple[str, ...]:
    """The `-c` value that turns Codex's own sub-agents off, for a session without `own_agents`."""
    return () if options.own_agents else (NO_OWN_AGENTS,)


def mode_problem(mode: str) -> str:
    """The line a start with an unknown mode, or with `full-access` but no flag, ends with."""
    others = ", ".join(m for m in MODES if m not in (FULL_ACCESS, READ_ONLY))
    if mode == FULL_ACCESS:
        return (f"The {FULL_ACCESS} mode needs --dangerously-skip-permissions. "
                f"Codex's other modes are {others} (the default is {DEFAULT_MODE}).")
    return (f"Codex has no mode {mode!r}. Its modes are {others} (the default is {DEFAULT_MODE}), "
            f"and {FULL_ACCESS} with --dangerously-skip-permissions.")


def mode_after_plan(before: str | None) -> str:
    """The mode an approved plan is carried out in: the mode in force when plan was entered, or the default
    mode for a session that started in plan. Kept on its own so the rule is easy to change."""
    return before if before in MODES and before != PLAN else DEFAULT_MODE


def bridge_config(*, env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """The `thread/start` config for the bridge's MCP server: every bridge tool approved in advance, and the
    environment the server is to get.

    The tools are approved in every mode. Codex takes this config on `thread/start` only: a mode switch
    cannot add it later (`thread/settings/update` has no such field, and resuming the thread with it changed
    nothing), so a session started in `ask` without it and switched to a mode that never asks would have the
    bridge's tools refused for good.

    The environment has to travel here. Codex drops a launch override (`-c mcp_servers.agent-bridge.env...`)
    for a server that a thread's own config also names, so one given at launch would be lost.
    """
    server: dict[str, Any] = {"tools": {name: {"approval_mode": "approve"} for name in BRIDGE_TOOLS}}
    if env:
        server["env"] = dict(env)
    return {"mcp_servers": {BRIDGE_SERVER: server}}


@dataclass
class _Request:
    """An approval shown to the user: a server request this adapter answers later, or the plan approval,
    which is no server request and is answered with calls of its own."""

    request_id: str  # the contract's id: the wire id as JSON text, or `plan:<turn>` for the plan approval
    wire_id: RequestId | None  # the id as Codex sent it, sent back unchanged; None for the plan approval
    method: str
    kind: str  # "command", "edit", "mcp", "question" or "plan"
    child: bool  # from one of Codex's own sub-agents (another thread)
    options: tuple[ApprovalOption, ...]
    shown: bool = True  # open on the screen: no ApprovalClosed yet
    item_id: str | None = None  # the command item a command approval is about
    plan: str | None = None  # the plan approval's Markdown


@dataclass(frozen=True)
class _ThreadFacts:
    """What a `thread/start` or `thread/resume` reply says about the thread."""

    thread_id: str
    model: str | None
    effort: str | None
    version: str | None
    name: str | None
    plan: bool  # it came back in Codex's plan collaboration mode
    tier: str | None = None  # the service tier it runs on (`serviceTier`), null when the default (contract rule 17)


def _thread_facts(result: Any) -> _ThreadFacts | None:
    """The facts of a `thread/start` or `thread/resume` reply; None when it names no thread."""
    result = result if isinstance(result, dict) else {}
    thread = result.get("thread") if isinstance(result.get("thread"), dict) else {}
    thread_id = _str(thread.get("id"))
    if not thread_id:
        return None
    collaboration = result.get("collaborationMode") if isinstance(result.get("collaborationMode"), dict) else {}
    return _ThreadFacts(
        thread_id=thread_id,
        model=_str(result.get("model")) or _str(thread.get("model")),
        effort=_str(result.get("reasoningEffort")) or _str(thread.get("reasoningEffort")),
        version=_str(thread.get("cliVersion")),
        name=_str(thread.get("name")) or None,  # null when never set
        plan=collaboration.get("mode") == "plan",
        tier=_str(result.get("serviceTier")),
    )


@dataclass
class _SessionSwitch:
    """A switch to another session on its way (see Sessions in one window): from the call until its
    `SessionReady` is queued or it is refused. Nothing of the window's own state changes until then."""

    call: str  # "new_session" or "open_session"
    old: str | None  # the thread the window is in, left once the switch is done
    target: str | None  # the thread switched to; for a fresh session, None until Codex names it
    mode: str  # the window's mode at the call, confirmed: the thread is opened with it and SessionReady says it
    model: str | None = None  # for a fresh session, the model its `thread/start` carried: SessionReady says it
    listening: bool = True  # the target's lines are held; for a saved session only once `thread/resume` is written
    loaded: bool = False  # Codex has the target loaded: a switch refused from now on leaves it again
    lines: list[tuple[str, dict[str, Any]]] = field(default_factory=list)  # held lines of other threads
    # The MCP servers' states, held apart from `lines` so no other line can crowd them out: the latest per thread
    # and server, in the order each server was first named.
    statuses: dict[tuple[str, str], dict[str, Any]] = field(default_factory=dict)
    after: list[ChatEvent] = field(default_factory=list)  # sent right after its SessionReady: history, lines
    setting_plan: bool = False  # its update that sets plan mode is written: a bound that passes says so

    def hold(self, method: str, params: dict[str, Any]) -> None:
        """Holds a line of another thread until the switch is done or refused."""
        name = params.get("name")
        if method == MCP_STATUS and isinstance(name, str) and name:
            self.statuses[(str(params.get("threadId")), name)] = params
        elif len(self.lines) < HELD_LINES:
            self.lines.append((method, params))

    def keep_only(self, thread: str) -> list[tuple[str, dict[str, Any]]]:
        """The target is known: the lines held of every other thread are let go, and returned so they are read as
        they would have been (a sub-agent of the session being left can start its run meanwhile)."""
        others = [(method, params) for method, params in self.lines if params.get("threadId") != thread]
        self.lines = [(method, params) for method, params in self.lines if params.get("threadId") == thread]
        self.statuses = {key: params for key, params in self.statuses.items() if key[0] == thread}
        return others


@dataclass
class _Queued:
    """A mode switch asked for while another is unanswered: written once that one is answered or given up on."""

    call: str
    changes: dict[str, str]
    then: Callable[[str | None], None] | None
    number: int


@dataclass
class _Gate:
    """A Codex turn held before it starts until Codex has confirmed the mode it is to run in (see `_gate`)."""

    turn: str  # the abc turn
    mode: str  # the mode it runs in: the one asked for when it was sent, or the one an approved plan chose
    start: Callable[[], None]  # writes the call that starts the Codex turn
    plan: bool  # an approved plan's turn: it does not wait for a newer switch, it is not started
    confirming: bool = False  # the update that confirms the mode is written and unanswered
    deadline: float | None = None  # when the wait for unanswered switches ends (`TURN` in `_holds`), once it waits


def child_env(base: Mapping[str, str] | None = None,
              extra: Mapping[str, str | None] | None = None, *, own_key: str | None = None) -> dict[str, str]:
    """The child's environment: `base` (this process's own by default) without the two bridge-job markers,
    then `extra` (`contract.add_env`), and last without the keys no session is handed (`keyed.session_withheld`:
    OpenRouter's, but `own_key`, the key of a route reached with one). Nothing else is dropped or added."""
    from agent_bridge.backends.keyed import session_withheld, strip_env_var

    env = dict(os.environ if base is None else base)
    drop = {ENV_PARENT_JOB, ENV_PARENT_OWNER}
    for key in list(env):
        if key.upper() in drop:
            env.pop(key)
    env = add_env(env, extra)
    for name in session_withheld(own_key):
        strip_env_var(env, name)
    return env


def item_events(method: str, item: dict[str, Any]) -> list[StreamEvent]:
    """The stream events of one `item/started` or `item/completed` line, in the shapes `stream_events` gives
    `codex exec --json` for the same things."""
    completed = method == "item/completed"
    itype = _str(item.get("type"))  # a list or an object here is an unknown kind, never a crash
    item_id = _str(item.get("id"))
    status = _str(item.get("status"))
    raw = f"{method}:{itype}"
    if itype in {"userMessage", "enteredReviewMode", "exitedReviewMode"}:
        # A review's two marks: abc says what it reviews itself, and the exit item's text is the message that
        # follows it, read by the review turn (see Commands).
        return []
    if itype == "agentMessage":
        if not completed:
            return []
        return [StreamEvent("message", text=_str(item.get("text")) or "", item_id=item_id, raw_type=raw)]
    if itype == "reasoning":
        if not completed:
            return []
        text = _joined(item.get("summary")) or _joined(item.get("content"))
        return [StreamEvent("thinking", text=text, item_id=item_id, raw_type=raw)] if text else []
    if itype == "plan":
        # Plan mode's plan, in Markdown: streamed by `item/plan/delta`, whole here. It is shown as a message,
        # once; a plan turn often ends with no other message, so this is the only place it is read.
        if not completed:
            return []
        text = _str(item.get("text")) or ""
        return [StreamEvent("message", text=text, item_id=item_id, raw_type=raw)] if text.strip() else []
    if itype == "commandExecution":
        full = _str(item.get("command")) or ""
        common: dict[str, Any] = dict(text=unwrap_shell_command(full), input=full, item_id=item_id, status=status,
                                      raw_type=raw)
        if not completed:
            return [StreamEvent("command", **common)]
        return [StreamEvent("command_result", output=_str(item.get("aggregatedOutput")),
                            exit_code=_int(item.get("exitCode")), **common)]
    if itype == "mcpToolCall":
        server, tool = item.get("server"), item.get("tool")
        name = f"{server}.{tool}" if server else _str(tool)
        args = item.get("arguments")
        args = args if isinstance(args, (dict, str)) else None
        if not completed:
            return [StreamEvent("tool_call", tool=name, input=args, item_id=item_id, status=status, raw_type=raw)]
        return [StreamEvent("tool_result", tool=name, input=args, output=_mcp_output(item), item_id=item_id,
                            status=status, raw_type=raw)]
    if itype == "fileChange":
        if not completed:
            return []
        changes = [c for c in item.get("changes") or () if isinstance(c, dict) and c.get("path")]
        # One row per file: two edits with one item id would draw into the same row, the second over the first.
        return [
            StreamEvent("file_edit", path=str(change["path"]), text=_str(change.get("diff")),
                        item_id=item_id if len(changes) == 1 or item_id is None else f"{item_id}:{n}",
                        status=status, raw_type=raw)
            for n, change in enumerate(changes, start=1)
        ]
    if itype == "webSearch":
        query = _str(item.get("query")) or ""
        kind = "tool_result" if completed else "tool_call"
        return [StreamEvent(kind, tool="web_search", input=query, item_id=item_id, status=status, raw_type=raw)]
    if itype == "subAgentActivity":
        # One step line for each sub-agent started, with its label and model; its work is its task's (see
        # Sub-agents). `interacted` and `completed` say nothing here: the task's row does.
        if not completed or item.get("kind") != "started":
            return []
        model = _str(item.get("model"))
        text = SUB_AGENT_STARTED.format(label=label_of(item.get("agentPath"))) + (f" ({model})" if model else "")
        return [StreamEvent("notice", text=text, item_id=item_id, raw_type=raw)]
    if itype == "collabAgentToolCall" and item.get("tool") in ("wait", "sendInput"):
        return []  # the main agent waiting for its sub-agents, or giving one more work: their rows show it
    if itype == "collabAgentToolCall" and item.get("tool") == "spawnAgent":
        # One step line for each sub-agent started, once its thread is named; its work is its task's. A failed
        # one started none (`spawn_threads`, which the rows and a reopened session's saved sub-agents read too).
        named = spawn_threads(item)
        if not completed or not (named and named[1]):
            return []
        model = _str(item.get("model")) or None
        text = SUB_AGENT_SPAWNED.format(label=task_label(item.get("prompt"))) + (f" ({model})" if model else "")
        return [StreamEvent("notice", text=text, item_id=item_id, raw_type=raw)]
    if not completed:
        return []
    if itype == "contextCompaction":
        return [StreamEvent("notice", text="Codex compacted the conversation.", item_id=item_id, raw_type=raw)]
    return [StreamEvent("notice", text=f"codex item {itype}", item_id=item_id, raw_type=raw)]


class CodexOrchestrator:
    """`Orchestrator` for Codex over `codex app-server --stdio`. See the module docstring.

    `command` is the argv that starts Codex (a test passes a stand-in script); the route's arguments are
    added after it. By default Codex is found the way the bridge finds it: `codex_bin`, else
    `AGENT_BRIDGE_CODEX_BIN` (from `base_env` when given, else this process's environment), else `PATH`. `base_env`
    replaces this process's environment as the base of the child's. Each of `config_overrides` is passed
    as `-c <value>`. `bridge_env` is added to the environment of the bridge's MCP server as Codex starts it
    (a live check points `AGENT_BRIDGE_STATE_DIR` at a temp folder with it); it goes in `thread/start`'s
    config, in every mode. `wire_log` is called with `("in"|"out", object)` for every JSON line read or written.

    `bridge_state_dir` is the bridge's state folder, whose stream logs give a bridge job's id while Codex waits
    on it and its activity (see Bridge jobs). Only when it is given is anything read on disk, and nothing there
    is ever written. `close_cancel_seconds` bounds the wait for the cancels sent at close. `git_command` is the argv
    that runs `git` for `/review`'s check (found on PATH by default; a test passes a stand-in), and
    `git_check_seconds` bounds that check.
    """

    name = "codex"
    # A `thread/start` or `thread/resume` refused for the bridge's config is sent once more without it (see
    # `_open_thread`). A route that hands the bridge's server over whole turns this off: without the config its
    # session would have no bridge, silently.
    _retry_without_config = True
    # The faster tier Codex's model list offers (contract rule 17). A route built on this one whose endpoint has none
    # turns it off: `Capabilities.fast` and the `fast` of its events then stay None.
    _offers_fast = True

    def __init__(
        self,
        *,
        command: Sequence[str] | None = None,
        codex_bin: str | None = None,
        base_env: Mapping[str, str] | None = None,
        config_overrides: Sequence[str] = (),
        bridge_env: Mapping[str, str] | None = None,
        wire_log: Callable[[str, Any], None] | None = None,
        close_grace_seconds: float = 3.0,
        bridge_state_dir: Path | None = None,
        close_cancel_seconds: float = CLOSE_CANCEL_SECONDS,
        git_command: Sequence[str] | None = None,
        git_check_seconds: float = CHECK_SECONDS,
        hold_seconds: float | None = None,
    ) -> None:
        self._command = list(command) if command else None
        self._codex_bin = codex_bin
        self._base_env = base_env
        self._config_overrides = tuple(config_overrides)
        self._bridge_env = dict(bridge_env) if bridge_env else None
        self._wire_log = wire_log
        self._close_grace = close_grace_seconds
        self._bridge_state_dir = Path(bridge_state_dir) if bridge_state_dir is not None else None
        self._close_cancel = close_cancel_seconds
        self._git_command = list(git_command) if git_command else None
        self._git_seconds = git_check_seconds
        # what holds a switch of session back, each wait bounded (`codex_holds.py`); the sub-agents count their own
        self._hold_seconds = HOLD_SECONDS if hold_seconds is None else hold_seconds
        self._holds = Holds(self._hold_seconds)
        self._bridge = BridgeTasks(self._emit, lambda call, message: self._emit(CallFailed(call, message)),
                                   self._cancel_job, self._bridge_state_dir)
        self._steers = Steers(self._emit, lambda text: self._notice(text, STEER), self._write_steer)
        self._children = self._new_children()
        self._changes = mcp_edit.Changes(self._emit, self._hold_seconds)  # `/mcp add` and `/mcp remove` (rule 16)

        self._queue: asyncio.Queue[ChatEvent] = asyncio.Queue()
        self._peer: RpcPeer | None = None
        self._options: SessionOptions | None = None
        self._started = False
        self._closing = False
        self._ended = False
        self._shutdown_task: asyncio.Task[None] | None = None

        # start-up
        self._account: dict[str, Any] | None = None
        self._model_list: dict[str, Any] | None = None
        # the owner's own `developer_instructions` ("" for none), read when abc adds its standing line; None: unread
        self._own_instructions: str | None = None
        self._instructions_read = False
        self._own_names: tuple[str, ...] = ()  # the MCP servers Codex has, for a session that is not to have them
        self._ready = False
        self._held: list[ChatEvent] = []
        self._thread_id: str | None = None
        self._model: str | None = None
        self._effort: str | None = None
        self._effort_asked: str | None = None
        self._version: str | None = None
        self._models: tuple[ModelChoice, ...] = ()
        self._mcp: dict[str, str] = {}
        self._mcp_sent: tuple[McpServer, ...] = ()
        self._resumed = False  # the thread was reopened with `thread/resume`, not started
        self._after_ready: list[ChatEvent] = []  # the history and the lines sent right after the first SessionReady
        self._fresh_instead = False  # `--continue` found no session to reopen: the first SessionReady says so
        self._name: str | None = None  # the thread's name, from the start-up reply or the last /rename
        # abc's hook for big command results (`big_results.py`): its command and `-c` value when this session was
        # started with it, and the line saying Codex does not trust it, until it is sent after the first SessionReady
        self._results_hook: tuple[str, str] | None = None
        self._hook_line: Notice | None = None
        # abc's tool server (see the module's docstring): the window's results id and the `mcp_servers` entry every
        # thread is opened with, when this session was started with it; None otherwise
        # abc's tool server (see step 4): its `thread/start` config entry while given, the launch's files, the
        # threads Codex reported it ready for, and the current results id (the thread id, once known).
        self.results_session: str | None = None
        self._tools_entry: dict[str, Any] | None = None
        self._launch_files: tools_launch.LaunchFiles | None = None
        self._tools_ready: dict[str, bool] = {}
        self.launch_id = str(uuid.uuid4())  # this window's launch: its files' folder, and the id its count lines carry
        # `turn/start` carries the effort last asked for: in a session started with one, and in a fresh session
        # started in the window, whose effort can go nowhere else (see Sessions in one window)
        self._effort_on_turns = False

        # sessions in one window
        self._session_switch: _SessionSwitch | None = None
        self._left: set[str] = set()  # threads this window has left: nothing more of them is read
        self._left_children: dict[str, set[str]] = {}  # each session left: its sub-agents' threads, read again with it
        self._generation = 0  # counts the switches done, so a reply to a call of a session left is not applied
        self._old_bridges: list[BridgeTasks] = []  # the bridge tasks of sessions left, shut, awaited at close

        # the turn
        self._turn_id: str | None = None
        self._turn_count = 0
        self._codex_turn: str | None = None
        # Each Codex turn of the session's own thread to the abc turn it ran in, kept past both ends: an item names
        # its Codex turn, and one about a sub-agent can come after that turn has ended (see Sub-agents).
        self._turn_owners: dict[str, str] = {}
        self._spawn_lines: dict[str, str] = {}  # the sub-agents whose step line was shown, and the item shape it came from
        self._interrupt_wanted = False
        self._stopped_turn: str | None = None  # the last turn to end, when it ended stopped
        self._interrupt_sent = False
        self._turn_tokens: dict[str, int] | None = None
        self._turn_base: dict[str, int] | None = None  # the thread's counts before the turn's first request
        self._compacting = False  # the abc turn is a compaction /compact started: it takes no message
        self._review: ReviewText | None = None  # the abc turn is a review /review started: it takes no message
        self._context_used: int | None = None
        self._context_size: int | None = None
        self._temp_files: list[Path] = []

        # plan mode: one abc turn may span two Codex turns, the one that planned and the one that carries it out
        self._mode_before_plan: str | None = None  # the mode in force when plan was last entered
        self._codex_turn_planning = False  # the running Codex turn was started in plan mode
        self._plan_text: str | None = None  # the running Codex turn's last plan
        self._plan_item: str | None = None
        # "asking", "preparing", "settling" or "leaving" (the plan approval), or "held" (a turn whose `turn/start`
        # waits for the leaving update, see `send`): the abc turn is open and no Codex turn of it runs
        self._plan_stage: str | None = None
        self._turn_ms: float | None = None  # the abc turn's Codex turns' durations, summed

        # modes and approvals
        self._mode = DEFAULT_MODE
        self._requests: dict[str, _Request] = {}  # answered later: open on the screen, or owed on the wire
        self._file_changes: dict[str, list[dict[str, Any]]] = {}  # `fileChange` items by id, for their diffs
        self._owed: list[tuple[RequestId, Any]] = []  # refusals to write once the handler can await

        # commands, for Stop
        self._commands: dict[str, dict[str, Any]] = {}  # the turn's started, not completed command items, in order
        self._unanswered: set[str] = set()  # the turn's command items whose approval the user has not answered
        self._outlived: set[str] = set()  # command items that outlived their turn: their late lines are dropped

        # switching: `_model`, `_effort` and `_mode` change only on a switch's reply; `_wanted` already holds what
        # the latest switch written asked for, so a `turn/start` or a check made before that reply follows it
        self._wanted: dict[str, str | None] = {}
        self._switches = 0
        self._last_switch: dict[str, int] = {}  # per field, the number of the latest switch that carried it
        # The switch carrying a mode that is unanswered is held (`MODE` in `_holds`, by number). One is written at a
        # time: a mode switch asked for meanwhile waits here, and is written once that one is answered or given up on.
        self._mode_queue: list[_Queued] = []
        # A mode switch went unanswered past the bound (`_mode_expired`): Codex may have taken it, so the mode the
        # window shows is not confirmed. Until a mode switch is answered `{}`, each one written carries the whole
        # mode, and a turn confirms it first (`_gate`). Cleared by such a reply, or a switch of session done.
        self._unconfirmed = False
        self._mode_given_up: int | None = None  # the latest mode switch given up on unanswered: its number
        self._asked: tuple[int, str] | None = None  # the user's latest `set_mode`: its number and mode
        self._gated: _Gate | None = None  # the turn held before it starts (`_gate`)
        # run once no switch carrying a mode is unanswered, each with the abc turn it waits for: its turn's end drops it
        self._when_settled: list[tuple[str | None, Callable[[], None]]] = []
        # An approved plan's bound that passed while a mode switch it waits for was due by then too: it runs once that
        # switch has ended (`_after_mode_switch`), so the switch's own line comes first.
        self._settle_overdue: Callable[[], None] | None = None
        # The latest call that starts a Codex turn (`turn/start`, `review/start`, compact): its number, and whether
        # Codex took it (its reply, or the main thread's `turn/started`). A write of it that fails late ends its abc
        # turn only while it is the latest and not taken (`_start_call`); one Codex never answers has no bound (a known limit).
        self._start_attempt = 0
        self._start_heard = False
        # The pages of the session list asked for and not yet given (`list_sessions`), each owed one outcome.
        self._lists: dict[object, bool] = {}
        # `/rename` calls written and not yet answered, each owed one outcome (`_rename`).
        self._renames: dict[object, bool] = {}
        # `/rename` calls given up on at their bound: a late success still shows the name (`_rename`).
        self._late_renames: dict[object, int] = {}
        # Codex took a call of the open abc turn (`TurnEnded.taken`).
        self._turn_taken = False
        # The user's switches of a setting (`set_model`, `set_effort`, `set_mode`) written or queued whose outcome has
        # not been sent, by number: each still owed one when the session ends gets its `CallFailed` then (rule 8).
        self._owed_switches: dict[int, tuple[str, dict[str, str]]] = {}
        # The `read_limits` call on its way (contract rule 15) and its bound. Kept apart from `_holds`: it holds
        # nothing back, and a switch of session neither cancels it nor drops its reply.
        self._limits_read: object | None = None
        # abc's own counts (`trace.py`): given each thread's token counts when set; None, and nothing is counted
        self.trace: Any = None
        self._quiet_waiters: list[Callable[[Reply], Any]] | None = None  # abc's own read of the limits on its way
        self._limits_timer: asyncio.TimerHandle | None = None
        # The faster tier (contract rule 17): on or off as last reported (None on a route that offers none), each
        # `set_fast` written and not yet answered with what it asked for and its bound, and the tier the last
        # `SessionReady` offered, so a model switch that changes it sends one again.
        self._fast: bool | None = None
        self._fast_calls: dict[object, tuple[bool, asyncio.TimerHandle, str | None]] = {}  # asked, bound, tier
        # The tier Codex notified while a `set_fast` was unanswered, in a tuple (None in it is no tier).
        self._fast_seen: tuple[str | None] | None = None
        self._tier: str | None = None  # the tier the thread is on, as Codex last said; None for its default
        self._tier_told: str | None = None  # the tier other than the offered one the user was last told of
        self._fast_offered: Choice | None = None

    # --- the Orchestrator methods -------------------------------------------------------------

    async def start(self, options: SessionOptions) -> None:
        if self._started:
            raise OrchestratorError("This session was already started.")
        self._started = True
        self._options = options
        self._effort_asked = options.effort
        self._effort_on_turns = bool(options.effort)
        mode = FULL_ACCESS if options.skip_permissions else (options.mode or DEFAULT_MODE)
        if mode not in MODES or (mode == FULL_ACCESS and not options.skip_permissions):
            self._end("failed_to_start", None, mode_problem(mode))
            return
        self._mode = mode
        problem = await self._before_launch(options)
        if self._ended:
            return  # closed while that was under way: nothing is started
        if problem is not None:
            self._end("failed_to_start", None, problem)
            return
        configured = None if self._command else self._configured_codex_bin()
        argv: list[str] = list(self._command or [configured or "codex"])
        try:
            if self._command:
                base = list(self._command)
            else:
                from agent_bridge.backends import codex as codex_backend

                base = codex_backend.resolve_codex_command(configured)
            argv, env = self._launch(base, options)
        except Exception as exc:  # no codex on PATH, a configured binary that does not exist
            self._end("failed_to_start", None, f"could not start {argv[0]}: {type(exc).__name__}: {exc}")
            return
        self._peer = RpcPeer(
            name="Codex",
            on_notification=self._on_notification,
            on_request=self._on_request,
            on_unreadable=self._on_unreadable,
            on_exit=self._on_exit,
            wire_log=_hiding_config(self._wire_log) if self._wire_log is not None else None,
            close_grace_seconds=self._close_grace,
        )
        try:
            await self._peer.start(argv, cwd=options.cwd, env=env)
        except RpcStartError as exc:
            self._end("failed_to_start", None, str(exc))
            return
        from agent_bridge import __version__

        self._call("initialize", {
            "clientInfo": {"name": CLIENT_NAME, "title": CLIENT_NAME, "version": __version__},
            "capabilities": {"experimentalApi": True},
        }, self._on_initialized)

    async def _before_launch(self, options: SessionOptions) -> str | None:
        """What a route built on this one does once the mode is checked and before Codex is looked for or started
        (`nvidia.py` reads its settings, checks its key and makes its home): the line the start ends with, or None to
        go on. What blocks runs off the event loop."""
        return None

    def _launch(self, base: list[str], options: SessionOptions) -> tuple[list[str], dict[str, str]]:
        """The argv and the environment Codex is started with: `base`, the route's arguments, `NO_TOOL_SUGGEST`
        and each of `config_overrides` as `-c <value>`, then the session's extra arguments; and `child_env`. A route built on
        this one (`nvidia.py`) gives its own."""
        overrides = [part for value in (NO_TOOL_SUGGEST, *self._config_overrides, *own_agents_off(options))
                     for part in ("-c", value)]
        env = tools_launch.clean_env(tools_launch.absolute_state(child_env(self._base_env, options.env)))
        if self.name in options.tools_routes:
            # the constructor's own `-c` values reach Codex too, so they are checked with the user's
            conflict = tools_policy.codex_conflict(options.cwd, env, [*overrides, *options.extra_args])
            if conflict is None:
                try:
                    files = tools_launch.LaunchFiles(tools_launch.state_dir_of(env), self.launch_id)
                    files.write_deny([])  # Codex has no per-path read rules to carry over (`tools_policy`)
                except OSError as exc:
                    conflict = tools_policy.launch_refused(exc)
                else:
                    self._launch_files = files
                    self._tools_entry = tools_launch.codex_config(options.cwd, files, counts=options.tracing)
                    env[tools_launch.LAUNCH_ENV] = str(files.folder)
            if conflict is not None:
                self._after_ready.append(Notice(tools_policy.NO_SERVER.format(why=conflict), always=True))
        if self.name in options.tools_routes or options.short_results:
            env[tools_launch.RUN_ENV] = self.launch_id
        if not options.tracing:  # the results hook writes no counts line (`big_results.main`)
            env[tools_launch.COUNTS_ENV] = tools_launch.COUNTS_OFF
        if options.short_results:
            command = big_results.hook_command()
            if command is None:  # no safe form for this path: the hook is left off, and one line says why
                self._hook_line = Notice(big_results.NO_SAFE_HOOK.format(path=sys.executable), always=True)
            else:
                self._results_hook = (command, big_results.hook_override(command))
                overrides += ["-c", self._results_hook[1]]
        return [*base, *ROUTE_ARGS, *overrides, *options.extra_args], env

    async def events(self) -> AsyncIterator[ChatEvent]:
        while True:
            event = await self._queue.get()
            yield event
            if isinstance(event, SessionEnded):
                return

    async def send(self, text: str, attachments: Sequence[ImageAttachment] = ()) -> None:
        self._can_send()
        items = await self._input(text, attachments)
        peer = self._can_send()  # again: the images were written off the event loop
        asked = self._mode_asked()
        turn = self._open_turn()
        try:
            self._gate(turn, asked, lambda: self._start_codex_turn(peer, turn, items))
        except RpcClosed as exc:
            raise OrchestratorError(f"Codex is not running: {exc}") from exc  # on_exit ends the turn

    def _can_send(self) -> Any:
        peer = self._require_running()
        if not self._ready or self._thread_id is None:
            raise OrchestratorError("The Codex session is still starting.")
        if self._session_switch is not None:
            raise Busy(SWITCHING)  # a turn would go to the thread the window is leaving
        if self._turn_id is not None:
            raise Busy("A turn is still running.")  # the plan approval's dialog too: its turn is still open
        return peer

    def _mode_asked(self) -> str:
        """The mode a turn asked for now is to run in: the one the user's latest `set_mode` asked for while it is
        unanswered or waits its turn, else the mode Codex confirmed. An approved plan's leaving update and the update
        that confirms the mode are abc's own, not the user's choice."""
        if self._asked is not None:
            number, mode = self._asked
            if self._holds.held(MODE, number) or any(queued.number == number for queued in self._mode_queue):
                return mode
        return self._mode

    def _gate(self, turn: str, mode: str, start: Callable[[], None], *, plan: bool = False) -> None:
        """The one gate before every Codex turn starts (a message, `/compact`, `/review`, an approved plan's turn):
        `start` writes the call only once Codex has confirmed that the session is in `mode`. With nothing unanswered
        and the mode confirmed, at once.

        While a mode switch is unanswered or queued, the turn waits, within one bound for the whole wait (`TURN` in
        `_holds`); an approved plan's turn (`plan`) does not wait, since a switch asked for after yes is a newer
        choice. Then, when the mode is not `mode` (the switch it waited for was refused or never answered, or
        another was asked for since), nothing is written and the turn ends with one line. When the mode is not
        confirmed (`_unconfirmed`), one `thread/settings/update` carrying the whole mode is written first, and the
        turn starts on its `{}`; refused or unanswered, nothing is written and the turn ends with one line naming
        the way out, and the mode stays unconfirmed, so the next turn tries again. Meanwhile no Codex turn runs:
        Stop ends the turn at once and writes nothing (`interrupt`), and a steer is held as before any turn."""
        if not (self._mode_pending() or self._unconfirmed) and self._mode == mode:
            try:
                start()  # nothing to wait for: the common case
            except RpcClosed as exc:
                if not self._write_failed(turn, exc):
                    raise  # the process is gone: the caller says so, and `on_exit` ends the turn
            return
        gate = _Gate(turn, mode, start, plan)
        self._gated = gate
        self._plan_stage = "held"
        self._gate_check(gate)

    def _gate_check(self, gate: _Gate) -> None:
        """Takes the held turn one step on: called when it is held, and again each time a mode switch ends."""
        if self._gated is not gate or gate.confirming:
            return
        if self._mode_pending():
            if gate.plan:
                self._gate_failed(gate, PLAN_NOT_STARTED)
            elif gate.deadline is None:  # it waits for the switch, within one bound for the whole wait
                self._holds.hold(TURN, gate.turn, lambda: self._gate_timed_out(gate))
                gate.deadline = self._holds.due(TURN, gate.turn)
            elif not self._holds.held(TURN, gate.turn):
                self._gate_failed(gate, NOT_SENT_WAITING)  # the bound has passed, and a switch is still pending
            return
        self._holds.release(TURN, gate.turn)
        if self._mode != gate.mode:
            self._gate_failed(gate, PLAN_NOT_STARTED if gate.plan else
                              NOT_SENT_MODE.format(mode=self._mode, asked=gate.mode))
            return
        if self._unconfirmed:
            gate.confirming = True
            try:
                self._switch("set_mode", {"mode": gate.mode}, then=lambda error: self._gate_confirmed(gate, error))
            except OrchestratorError as exc:
                gate.confirming = False
                if self._peer is not None and self._peer.running:
                    # Codex's input is closed while it runs: no reply will come, so the turn ends here.
                    self._gate_failed(gate, NOT_SENT_WRITE)
                # else the process is gone: `on_exit` ends the turn
            return
        self._gated = None
        self._plan_stage = None
        try:
            gate.start()
        except RpcClosed as exc:
            self._write_failed(gate.turn, exc)  # with the process gone, `on_exit` ends the turn

    def _write_failed(self, turn: str, exc: object, line: str = NOT_SENT_WRITE) -> bool:
        """The call that starts the Codex turn of the abc turn `turn` could not be written while Codex's process still
        runs (its input is closed): nothing reached Codex and no reply or `turn/started` will come, so the turn ends
        `failed` with one line, as a turn the gate does not start does. False when the process is gone: `on_exit`
        ends the turn then, as before."""
        if self._peer is None or not self._peer.running or self._ended or self._closing:
            return False
        if self._turn_id == turn and self._codex_turn is None:
            if self._gated is not None and self._gated.turn == turn:
                self._gated = None
                self._holds.release(TURN, turn)
            self._close_turn("failed", error=line, usage=self._turn_tokens, duration_s=self._duration())
        return True

    def _watch_write(self, future: asyncio.Future[Any], lost: Callable[[str], None]) -> asyncio.Future[Any]:
        """Calls `lost` when the request behind `future` could not be written to Codex while its process still runs:
        the write is taken by the pipe later (`RpcPeer.request` drains it), and a pipe Codex no longer reads fails the
        future with `RpcClosed` and no reply ever comes. A process that exits fails it too; `on_exit` deals with that,
        and so does `close()` with its own."""
        def done(f: asyncio.Future[Any]) -> None:
            if f.cancelled() or not isinstance(f.exception(), RpcClosed):
                return
            if self._peer is None or not self._peer.running or self._ended or self._closing:
                return
            lost(str(f.exception()))

        future.add_done_callback(done)
        return future

    def _start_call(self, peer: RpcPeer, method: str, params: dict[str, Any], turn: str,
                    on_reply: Callable[[Reply], Any]) -> asyncio.Future[Any]:
        """Writes a call that starts a Codex turn for the abc turn `turn` (`on_reply` reads its reply), watched: a
        write that fails late ends `turn` only while this is the latest such call and Codex has not taken it: neither
        its own reply nor the main thread's `turn/started` has come since it was written (any other line proves
        nothing of this call: an MCP server's state, a setting confirmed). Codex that took it started the turn: it is
        left to end as Codex ends it. A start Codex neither answers nor fails to take has no bound: the turn waits,
        as any turn waits for Codex. Raises `RpcClosed` as `request` does."""
        self._start_attempt += 1
        attempt, self._start_heard = self._start_attempt, False

        def replied(reply: Reply) -> Any:
            if attempt == self._start_attempt:
                self._took_start(reply.error is None)  # this call's own reply: an older call's says nothing of this
            return on_reply(reply)

        future = peer.request(method, params, on_reply=replied)

        def lost(why: str) -> None:
            if attempt == self._start_attempt and not self._start_heard:
                self._write_failed(turn, why)

        return self._watch_write(future, lost)

    def _took_start(self, started: bool = True) -> None:
        """Codex answered the latest call that starts a turn: its reply (`started` when not an error), or the main
        thread's `turn/started`."""
        self._start_heard = True
        if started and self._turn_id is not None:
            self._turn_taken = True

    def _gate_timed_out(self, gate: _Gate) -> None:
        """The held turn's bound passed while a mode switch was unanswered or queued. A switch written before the turn
        was held is due by then too: its own end takes the turn on (`_gate_check`), so the two bounds cannot race."""
        if self._gated is not gate:
            return
        for number in self._holds.keys(MODE):
            due = self._holds.due(MODE, number)
            if due is not None and gate.deadline is not None and due <= gate.deadline:
                return
        self._gate_failed(gate, NOT_SENT_WAITING)

    def _gate_confirmed(self, gate: _Gate, error: str | None) -> None:
        """The reply to the update that confirms the mode before a held turn, or its bound passed (`error`). Taken on,
        the turn goes on once the switch has ended (`_after_mode_switch`)."""
        gate.confirming = False
        if error is not None:
            self._gate_failed(gate, (PLAN_UNCONFIRMED if gate.plan else NOT_SENT_UNCONFIRMED).format(mode=gate.mode))

    def _gate_failed(self, gate: _Gate, line: str) -> None:
        """The held turn does not start: it ends `failed` with `line`, and nothing is written for it."""
        if self._gated is not gate:
            return
        self._gated = None
        self._holds.release(TURN, gate.turn)
        if self._turn_id == gate.turn and not (self._ended or self._closing):
            self._close_turn("failed", error=line, usage=self._turn_tokens, duration_s=self._duration())

    def _mode_pending(self) -> bool:
        """A mode switch is unanswered, or waits for its turn to be written."""
        return bool(self._holds.count(MODE) or self._mode_queue)

    def _when_modes_settle(self, then: Callable[[], None], turn: str | None = None) -> None:
        """Calls `then` now when no switch carrying a mode is unanswered or queued, else once the last such reply is
        applied or given up on (`_mode_expired`). Waiting for the abc turn `turn`, it is dropped when that turn ends
        (`_close_turn`)."""
        if self._mode_pending():
            self._when_settled.append((turn, then))
        else:
            then()

    def _modes_settled(self) -> None:
        waiting, self._when_settled = self._when_settled, []
        for _, then in waiting:
            then()

    def _open_turn(self) -> str:
        """Starts an abc turn the user asked for, by a message or a command, and queues its `TurnStarted`."""
        self._turn_count += 1
        turn = f"t{self._turn_count}"
        self._turn_id = turn
        self._codex_turn = None
        self._interrupt_wanted = self._interrupt_sent = False
        self._turn_tokens = None
        self._turn_base = None
        self._turn_ms = None
        self._plan_stage = None
        self._turn_taken = False
        self._emit(TurnStarted(turn, "user"))
        return turn

    async def _input(self, text: str, attachments: Sequence[ImageAttachment]) -> list[dict[str, Any]]:
        """Codex's input items for a message: the images as `localImage` items, then the text. `turn/start` and
        `turn/steer` take the same. Every image is checked before any is written, and those held in memory are
        written to files off the event loop."""
        for attachment in attachments:
            data = attachment.data
            if data is not None and not data:
                raise OrchestratorError(IMAGE_NO_BYTES.format(name="given"))
            if data is not None and len(data) > MAX_IMAGE_BYTES:
                raise OrchestratorError(IMAGE_TOO_LARGE.format(name="given", size=len(data), limit=MAX_IMAGE_BYTES))
        paths = ([await asyncio.to_thread(self._image_path, a) for a in attachments]
                 if any(not a.path for a in attachments) else [a.path for a in attachments])
        items: list[dict[str, Any]] = [{"type": "localImage", "path": path} for path in paths]
        items.append({"type": "text", "text": text})
        return items

    async def steer(self, message_id: str, text: str, attachments: Sequence[ImageAttachment] = ()) -> None:
        """Sends a message into the running turn and returns at once (see Steering). Its outcome comes back as
        `SteerDelivered` when Codex's `userMessage` item for it comes, or as `SteerReturned`. With no turn running
        it comes back at once with the `no_turn` reason. Raises `OrchestratorError` when the session is not
        running or still starting, and when an image cannot be written; nothing is kept then."""
        self._require_running()
        if not self._ready or self._thread_id is None:
            raise OrchestratorError("The Codex session is still starting.")
        if self._turn_id is None or self._compacting or self._review is not None:
            # A compaction or review turn takes no message: it waits, and goes out as the next one (see Commands).
            self._emit(SteerReturned(message_id, "no_turn"))
            return
        turn = self._turn_id
        items = await self._input(text, attachments)
        if self._turn_id != turn:  # it ended while images were written; one that was stopped takes its message back
            self._emit(SteerReturned(message_id, "stopped" if self._stopped_turn == turn else "no_turn"))
            return
        if self._compacting or self._review is not None:
            self._emit(SteerReturned(message_id, "no_turn"))
            return
        self._add_steer(Steer(message_id, text, items, self._turn_id))

    def _add_steer(self, steer: Steer) -> None:
        """Writes a steer into the running Codex turn, or holds it while none can take it: no Codex turn id yet
        (just after `send()`, between the two Codex turns of an approved plan, the plan approval open) or a Stop
        on its way, since Codex would accept it and then drop it."""
        can_write = self._codex_turn is not None and not self._interrupt_wanted  # no Codex turn id while a plan waits
        try:
            self._steers.add(steer, self._codex_turn if can_write else None)
        except RpcClosed as exc:
            raise OrchestratorError(f"Codex is not running: {exc}") from exc  # on_exit ends the turn

    def _write_steer(self, steer: Steer, on_reply: Callable[[Reply], None]) -> None:
        if self._peer is None:
            raise RpcClosed("Codex is not running.")
        self._peer.request(STEER, {"threadId": self._thread_id, "expectedTurnId": steer.codex_turn,
                                   "input": steer.items}, on_reply=on_reply)

    def _start_codex_turn(self, peer: RpcPeer, turn: str, items: list[dict[str, Any]], *,
                          implementing: bool = False, leave: int | None = None) -> None:
        """Writes `turn/start` for the abc turn `turn`: the user's message, or the prompt that carries out an
        approved plan (`implementing`; `leave` is the number of the switch that took the session out of plan for
        it, when the approval wrote one)."""
        params: dict[str, Any] = {"threadId": self._thread_id, "input": items}
        if self._effort_on_turns and self._wanted.get("effort"):
            params["effort"] = self._wanted["effort"]  # never the start-up effort over a switch: it would undo it
        self._codex_turn_planning = self._wanted.get("mode") == PLAN
        self._plan_text = self._plan_item = None
        self._start_call(peer, "turn/start", params, turn,
                         lambda reply: self._on_turn_started(turn, reply, implementing=implementing, leave=leave))

    async def interrupt(self) -> None:
        if self._turn_id is None or self._ended or self._closing:
            return
        if self._plan_stage is not None:
            # No Codex turn runs (the plan approval is open, or yes is between its calls), so there is nothing to
            # send `turn/interrupt` for: Codex answers it with an error then. The turn ends here, and the calls
            # still in flight find it ended and go no further.
            turn = self._turn_id
            self._close_turn("interrupted", usage=self._turn_tokens, duration_s=self._duration())
            await self._settle()  # a sub-agent's refusals owed by the turn's end: no line from Codex may come
            self._bridge.stop_turn(turn)  # the bridge jobs the turn started (see Bridge jobs)
            self._children.stop_turn(turn)  # and Codex's own sub-agents it started (see Sub-agents)
            return
        self._interrupt()

    def _interrupt(self) -> None:
        """Closes what is open on the screen, then asks Codex to stop the turn. Codex resolves an open request
        itself after its `turn/completed`, so none is answered here; a sub-agent's is refused at the turn's end."""
        self._interrupt_wanted = True
        self._close_requests()
        self._send_interrupt()

    async def answer(
        self,
        request_id: str,
        option_id: str,
        *,
        edited_input: dict[str, Any] | str | None = None,
        message: str | None = None,
        answers: Mapping[str, Sequence[str]] | None = None,
    ) -> None:
        """Answers an open approval. Codex takes no edited input (`can_edit_input` is False); like the other
        routes, any given is not sent.

        A `message` goes with No (`deny`) on a command, file change or MCP tool approval of the session's own
        thread (`can_add_message` True there): the request is declined as without one, then the message is
        written as a steer into the running turn, so the model reads it next (see Steering). It is shown once,
        as a notice, when Codex has it; if it cannot reach Codex, that is one `CallFailed("answer")`. A message
        with any other option, with No, and stop the turn (the turn is stopped, so nothing would read it), or
        on any other request, is ignored and nothing is written for it.

        A question is answered with `answers`, keyed by the question ids, each the labels chosen or the text
        typed; only the questions given are sent. Its deny option, or no `answers`, sends no answer at all. The
        plan approval is answered with calls of its own (see `_approve_plan`)."""
        request = self._requests.get(request_id)
        if request is None or not request.shown:
            raise OrchestratorError(f"No open approval {request_id}.")
        if not any(option.id == option_id for option in request.options):
            raise OrchestratorError(f"Approval {request_id} has no option {option_id!r}.")
        peer = self._peer
        self._requests.pop(request_id, None)
        request.shown = False
        if request.kind == "plan":
            self._emit(ApprovalClosed(request_id, "answered"))
            if option_id == "deny":
                # No: the planning turn ends here, and the session stays in plan mode.
                self._close_turn("completed", usage=self._turn_tokens, duration_s=self._duration())
                await self._settle()  # a sub-agent's refusals owed by the turn's end: no line from Codex may come
            else:
                self._approve_plan(request.plan or "")
            return
        if request.item_id is not None:
            self._unanswered.discard(request.item_id)  # answered: the command may run, so Stop may have to end it
        if request.kind == "question":
            result = _question_answer(option_id, answers)
        else:
            result = _answer(request.kind, option_id)
        try:
            if peer is None:
                raise RpcClosed("Codex is not running.")
            await peer.respond(request.wire_id, result)
        except RpcClosed as exc:
            self._emit(ApprovalClosed(request_id, "cancelled"))
            raise OrchestratorError(f"Codex is not running: {exc}") from exc
        self._emit(ApprovalClosed(request_id, "answered"))
        if option_id == "stop" and request.kind == "mcp" and self._turn_id is not None:
            self._interrupt()  # a refused MCP tool call does not stop the turn by itself
        note = message.strip() if isinstance(message, str) else ""
        if note and option_id == "deny" and request.kind in _NOTE_KINDS and not request.child and self._review is None:
            self._send_note(note)  # never into a review: a message sent into one was not recorded

    def _send_note(self, note: str) -> None:
        """The note of a refusal, written after the refusal as a steer of the adapter's own (no `message_id`):
        delivered, it is one notice; not, one `CallFailed("answer")`."""
        if self._turn_id is None:
            self._emit(CallFailed("answer", NOTE_LOST.format(why="the turn had ended.")))
            return
        try:
            self._add_steer(Steer(None, note, [{"type": "text", "text": note}], self._turn_id))
        except OrchestratorError as exc:
            self._emit(CallFailed("answer", NOTE_LOST.format(why=exc)))

    async def set_model(self, model: str, effort: str | None = None) -> None:
        """Switches the model for the turns that follow. The model itself is not checked: Codex accepts any, a
        turn on one that does not exist fails with a clear message, and a provider with an API key may serve
        models the list does not have. An `effort` given is checked against the new model's efforts. With none
        given, when the effort in force is one the new model does not offer, its default effort goes along.
        The effort is sent only when it changes."""
        self._require_switchable()
        if effort is not None:
            self._check_effort(effort, model)
        else:
            offered, current = self._efforts_of(model), self._wanted.get("effort")
            if offered and current is not None and current not in offered:
                effort = self._default_effort(model)
        changes: dict[str, str] = {"model": model}
        if effort is not None and effort != self._wanted.get("effort"):
            changes["effort"] = effort
        self._switch("set_model", changes)

    async def set_effort(self, effort: str) -> None:
        """Switches the effort for the turns that follow, checked against the efforts of the model in force
        (or the one a switch still unanswered asked for).

        `turn/start` carries an effort only in a session started with one, and then it is the effort last asked
        for: the start-up effort until a switch carries another, that switch's effort from the moment it is
        written, and the effort in force again when Codex refuses it. A `turn/start` with an effort sets the
        thread's own, so sending the start-up effort after a switch would undo it."""
        self._require_switchable()
        self._check_effort(effort, self._wanted.get("model"))
        self._switch("set_effort", {"effort": effort})

    async def set_mode(self, mode: str) -> None:
        """Switches the approval policy and the sandbox together, for the turns that follow. `full-access` only
        in a session started with `skip_permissions`; such a session may switch among all four. The bridge's
        tools are approved in every mode, so a switch changes nothing about them.

        A switch into or out of `plan` also carries Codex's collaboration mode (`plan` or `default`), whose
        settings set the thread's model and effort: they carry the model and effort last asked for, so the
        switch changes neither (see `_collaboration`).

        One mode switch is written at a time: one asked for while another is unanswered waits, and is written once
        that one is answered or given up on, built from the mode Codex confirmed then (see `_switch`). Each call ends
        in one `StateChanged` with the mode, also when it was in force already (a second Shift+Tab before the first
        is answered asks for the same mode), or one `CallFailed`."""
        self._require_switchable()
        if mode not in MODES or (mode == FULL_ACCESS and not (self._options and self._options.skip_permissions)):
            raise Unsupported(mode_problem(mode))
        self._asked = (self._switch("set_mode", {"mode": mode}), mode)

    async def refresh_usage(self) -> None:
        peer = self._require_running()
        try:
            peer.request("account/rateLimits/read", {}, on_reply=self._on_rate_limits_read)
        except RpcClosed as exc:
            raise OrchestratorError(f"Codex is not running: {exc}") from exc

    async def read_limits(self) -> None:
        """`account/rateLimits/read` for `/usage`, one at a time, and returns at once (contract rule 15). Its reply
        is the call's one outcome: the windows (labelled), none for a provider with an API key, or a `CallFailed` for
        an error reply. A reply not come within the hold bound, or the session's end first, is a `CallFailed` too.
        The reply is taken whichever session the window is in by then: the limits are the account's."""
        peer = self._require_running()
        if not self._ready:
            raise OrchestratorError(LIMITS_STARTING)
        if self._limits_read is not None:
            raise Busy(LIMITS_BUSY)
        read = object()
        if self._quiet_waiters is not None:  # abc's own read is on its way: its one reply answers this read too
            self._quiet_waiters.append(lambda reply: self._on_limits_read(read, reply))
        else:
            try:
                peer.request(LIMITS_READ, {}, on_reply=lambda reply: self._on_limits_read(read, reply))
            except RpcClosed as exc:
                raise OrchestratorError(f"Codex is not running: {exc}") from exc
        self._limits_read = read
        self._limits_timer = asyncio.get_running_loop().call_later(
            self._hold_seconds, lambda: self._limits_outcome(read, CallFailed(
                "read_limits", LIMITS_UNANSWERED.format(seconds=self._hold_seconds))))

    async def read_limits_quietly(self, timeout: float = 5.0) -> tuple[RateLimit, ...] | None:
        """The limits for abc's own record (`trace.py`): `account/rateLimits/read`, its windows returned here and no
        event sent, so the screen shows nothing of it and a `/usage` is never Busy because of it. None when the session
        is not running, or Codex refuses or does not answer within `timeout`. One read at a time (contract rule 15):
        None at once, nothing asked, while a read is on its way; a `/usage` read that comes meanwhile is answered by
        this one's reply (`read_limits`), so it is never Busy or late because of it."""
        peer = self._peer
        if peer is None or self._ended or self._closing or not peer.running:
            return None
        if self._limits_read is not None or self._quiet_waiters is not None:
            return None
        answer: asyncio.Future[Reply] = asyncio.get_running_loop().create_future()
        waiters: list[Callable[[Reply], Any]] = [lambda reply: answer.done() or answer.set_result(reply)]

        def replied(reply: Reply) -> None:
            if self._quiet_waiters is waiters:
                self._quiet_waiters = None
            for waiter in list(waiters):
                waiter(reply)

        self._quiet_waiters = waiters
        try:
            peer.request(LIMITS_READ, {}, on_reply=replied)
            reply = await asyncio.wait_for(asyncio.shield(answer), timeout)
            return _labelled_limits(reply.result) if reply.error is None else None
        except (Exception, asyncio.TimeoutError):  # noqa: BLE001 - the record goes without this reading
            return None
        finally:
            if self._quiet_waiters is waiters:  # no reply in time: a later read asks again; one that joined is still answered
                self._quiet_waiters = None

    def _on_limits_read(self, read: object, reply: Reply) -> None:
        if self._ended or self._closing:
            return  # the end gives it its outcome
        if reply.error is not None:
            message = reply.error.message or "no reason given"
            self._limits_outcome(read, CallFailed("read_limits", LIMITS_REFUSED.format(message=message)))
            return
        try:
            limits = _labelled_limits(reply.result)
        except Exception:  # noqa: BLE001 - whatever the reply holds, the call has its one outcome
            self._limits_outcome(read, CallFailed("read_limits", LIMITS_REFUSED.format(message=LIMITS_UNREADABLE)))
            return
        self._limits_outcome(read, UsageUpdated(limits=limits, answers="read_limits"))

    def _limits_outcome(self, read: object, event: ChatEvent) -> None:
        """The one outcome of the read `read`; nothing when it has had one (a reply after the bound, say)."""
        if self._limits_read is not read:
            return
        self._limits_read = None
        if self._limits_timer is not None:
            self._limits_timer.cancel()
            self._limits_timer = None
        self._emit(event)

    async def stop_task(self, task_id: str) -> None:
        """Stops a bridge job Codex started (writes the bridge's `cancel`, see Bridge jobs), or one of Codex's own
        sub-agents (its turn, then its commands, then a line to the main agent, see Sub-agents), and returns at
        once. An unknown task, one that has ended, and a job whose id cannot be known yet raise
        `OrchestratorError`."""
        self._require_switchable()
        if task_id in self._children.children:
            self._children.stop(task_id, self._turn_id)  # the main agent is told in this turn only (_tell_stopped)
            return
        self._bridge.stop(task_id)

    def _new_children(self) -> Children:
        return Children(self._emit, lambda call, message: self._emit(CallFailed(call, message)), self._write_child,
                        self._tell_stopped, self._hold_seconds)

    def _configured_codex_bin(self) -> str | None:
        """The Codex binary to start when no command was given: `codex_bin`, else `AGENT_BRIDGE_CODEX_BIN` as the
        bridge's own Codex jobs read it (from `base_env` when given, else this process's environment), else None
        (found on PATH)."""
        if self._codex_bin:
            return self._codex_bin
        env = os.environ if self._base_env is None else self._base_env
        return (env.get("AGENT_BRIDGE_CODEX_BIN") or "").strip() or None

    def _write_child(self, method: str, params: dict[str, Any], on_reply: Callable[[Reply], None]) -> None:
        if self._peer is None or self._ended or self._closing:
            raise RpcClosed("Codex is not running.")
        self._peer.request(method, params, on_reply=on_reply)

    def _tell_stopped(self, child: Child, tell_turn: str | None) -> None:
        """x stopped a sub-agent and its commands: the main agent is told in one line, written as a steer of the
        adapter's own into the running turn, and the line is shown once Codex has it. With no turn open, or one
        that takes no message (a compaction, a review), nothing is sent, and one line says so."""
        if self._ended or self._closing:
            return
        title = child.title
        if self._turn_id is None or tell_turn is None:
            self._emit(Notice(NOT_TOLD_NO_TURN.format(title=title)))
            return
        if tell_turn != self._turn_id:
            # The turn x was pressed in has ended: the line would reach a turn the user started later.
            self._emit(Notice(NOT_TOLD_TURN_OVER.format(title=title)))
            return
        if self._compacting or self._review is not None:
            self._emit(Notice(NOT_TOLD_TAKES_NONE.format(title=title)))
            return
        text = TELL_STOPPED_THREAD.format(thread=child.thread_id) if child.collab else \
            TELL_STOPPED.format(path=child.path or child.label)

        def lost(why: str) -> None:
            self._emit(Notice(NOT_TOLD.format(title=title, why=why)))

        steer = Steer(None, text, [{"type": "text", "text": text}], self._turn_id,
                      delivered=lambda: self._notice(TOLD.format(text=text), "abc:sub-agent"), lost=lost)
        try:
            self._add_steer(steer)
        except OrchestratorError as exc:
            lost(str(exc))

    async def run_command(self, name: str, argument: str = "") -> None:
        """Runs one of abc's own Codex commands (`COMMANDS`) and returns at once (see Commands). `/compact` with
        no turn running starts a turn; while one runs it raises `Busy` and writes nothing. `/rename` with an
        argument names the session, and with none says its name. `/review` first checks with `git`, awaited here
        and bounded (see `_review_command`)."""
        self._require_switchable()
        if name == "compact":
            self._compact()
        elif name == "rename":
            self._rename(argument, name)
        elif name == "review":
            await self._review_command(argument, name)
        else:
            raise Unsupported(NO_COMMAND.format(name=name))

    async def _review_command(self, argument: str, command: str) -> None:
        """`/review` (see Commands): with a turn open, `Busy` and nothing written. Then the check with `git` in the
        session's folder (`codex_review.check`), awaited here: it is local, bounded by `git_check_seconds`, and
        runs in a child process, so the event loop goes on. A check that fails turns the command down: one
        `CallFailed("run_command")` with its line, and nothing is written. A check that passes opens the abc turn before this returns (contract rules 2 and 12), then
        `review/start` is written. The screen calls this from a worker, so a turn may have started while git ran:
        that is checked again after it.

        The mode the review is to run in is the one asked for when `/review` was given, taken before git runs: a
        switch refused or given up on meanwhile leaves the gate (`_gate`) a mode that is not it, and nothing is
        written. So is the session: when the window switched sessions while git ran, nothing is written, no turn
        opens and one `Notice` says so (`REVIEW_SESSION_CHANGED`), whatever the check found. Each `Notice` that is the
        command's outcome names it (`command`, contract rule 12)."""
        if self._turn_id is not None:
            raise Busy(REVIEW_WAIT)
        assert self._options is not None
        asked, generation = self._mode_asked(), self._generation
        problem = await review_check(self._options.cwd, argument, git=self._git_command, seconds=self._git_seconds)
        self._require_switchable()  # the session may have ended while git ran
        if self._turn_id is not None:
            raise Busy(REVIEW_WAIT)
        if generation != self._generation:
            self._emit(Notice(REVIEW_SESSION_CHANGED, command=command))
            return
        if problem is not None:
            self._emit(CallFailed("run_command", problem))
            return
        target = review_target(argument)
        peer = self._peer
        assert peer is not None
        turn = self._open_turn()
        self._review = ReviewText()
        self._codex_turn_planning = False  # a review never opens the plan approval
        self._plan_text = self._plan_item = None
        self._notice(target.line, "abc:review")

        def replied(reply: Reply) -> None:
            # The reply's turn id is never used: `turn/interrupt` with it is refused. `turn/started` names the
            # Codex turn Stop must name (see Commands).
            if reply.error is not None and self._turn_id == turn and not (self._ended or self._closing):
                message = reply.error.message or "no reason given"
                self._close_turn("failed", error=REVIEW_REFUSED.format(message=message))

        def start() -> None:
            self._start_call(peer, REVIEW, {"threadId": self._thread_id, "target": target.wire}, turn, replied)

        try:
            self._gate(turn, asked, start)  # the reviewer's commands run in the mode the window shows
        except RpcClosed as exc:
            raise OrchestratorError(f"Codex is not running: {exc}") from exc  # on_exit ends the turn

    def _compact(self) -> None:
        """`thread/compact/start`, only with no turn running: Codex ends a running turn to compact (it was seen
        to), so the call is never written into one. The compaction Codex then runs is an abc turn from here."""
        if self._turn_id is not None:
            raise Busy(COMPACT_WAIT)
        peer = self._peer
        assert peer is not None
        asked = self._mode_asked()
        turn = self._open_turn()
        self._compacting = True
        self._codex_turn_planning = False
        self._plan_text = self._plan_item = None
        self._notice(COMPACTING, "abc:compact")

        def replied(reply: Reply) -> None:
            if reply.error is not None and self._turn_id == turn and not (self._ended or self._closing):
                message = reply.error.message or "no reason given"
                self._close_turn("failed", error=COMPACT_REFUSED.format(message=message))

        try:
            self._gate(turn, asked, lambda: self._start_call(peer, COMPACT, {"threadId": self._thread_id}, turn, replied))
        except RpcClosed as exc:
            raise OrchestratorError(f"Codex is not running: {exc}") from exc  # on_exit ends the turn

    def _rename(self, argument: str, command: str) -> None:
        """`thread/name/set` with the argument, trimmed; the reply decides. Nothing typed: one line with the name.
        A name of spaces only is sent as an empty one, which Codex refuses."""
        if argument == "":
            self._emit(Notice(NAME_NOW.format(name=self._name) if self._name else NO_NAME, command=command))
            return
        name = argument.strip()
        assert self._peer is not None
        key = object()

        def replied(reply: Reply) -> None:
            if self._ended or self._closing:
                return  # closing: `_end` says it
            if self._late_renames.pop(key, None) is not None:
                # Answered after its bound, which said it was not confirmed: a name Codex took is shown now, with no
                # second outcome (the window still in that session: `_switch_done` forgets those of one left).
                if reply.error is None:
                    self._name = name
                    self._send_ready()
                return
            if self._renames.pop(key, None) is None or not self._holds.release(SETUP, key):
                return  # the window left that session (`_switch_done`): its one outcome was said
            if reply.error is not None:
                self._emit(CallFailed("run_command", RENAME_REFUSED.format(message=reply.error.message or
                                                                          "no reason given")))
                return
            self._name = name
            self._send_ready()
            self._emit(Notice(NAMED.format(name=name), command=command))

        def unanswered() -> None:
            if not (self._ended or self._closing) and self._renames.pop(key, None) is not None:
                self._late_renames[key] = self._generation
                self._emit(CallFailed("run_command", RENAME_UNCONFIRMED.format(name=name)))

        def lost(why: str) -> None:
            if self._renames.pop(key, None) is not None:
                self._holds.release(SETUP, key)
                self._emit(CallFailed("run_command", f"Codex did not rename the session: {WRITE_LOST}"))

        try:
            future = self._peer.request(RENAME, {"threadId": self._thread_id, "name": name}, on_reply=replied)
        except RpcClosed as exc:
            raise OrchestratorError(f"Codex is not running: {exc}") from exc
        # One outcome whatever happens: bounded (`SETUP` in `_holds`), a write Codex does not take, the window moving
        # to another session (`_switch_done`) and the session's end (`_end`) each end it in one `CallFailed`.
        self._renames[key] = True
        self._holds.hold(SETUP, key, unanswered)
        self._watch_write(future, lost)

    def _cancel_job(self, job_id: str, on_reply: Callable[[Reply], None]) -> asyncio.Future[Any]:
        """Writes the bridge's `cancel` for `job_id` as a tool call of the thread, Codex's own way to call one."""
        peer = self._peer
        if peer is None or self._thread_id is None or not peer.running:
            raise OrchestratorError("The Codex session is not running.")
        try:
            return peer.request(TOOL_CALL, {"threadId": self._thread_id, "server": BRIDGE_SERVER, "tool": "cancel",
                                            "arguments": {"job_id": job_id}}, on_reply=on_reply)
        except RpcClosed as exc:
            raise OrchestratorError(f"Codex is not running: {exc}") from exc

    # --- the agent's own MCP servers (see MCP servers) -----------------------------------------

    def _require_mcp(self) -> RpcPeer:
        """The checks of both MCP calls (contract rule 16): a running, ready session, no switch of session on its way,
        no turn open (the plan approval included) and no other MCP call unanswered."""
        peer = self._require_switchable()
        if self._turn_id is not None:
            raise Busy(mcp_edit.MCP_TURN)
        self._changes.check_free()
        return peer

    async def prepare_mcp_change(self, change: McpChange) -> None:
        """`config/read` with its layers: the user layer's file and version, and whether the name is there. Answered
        by one `McpChangeReady`, or one `CallFailed`. Writes nothing."""
        peer = self._require_mcp()
        mcp_edit.check(change)
        if change.scope is not None:
            raise OrchestratorError(MCP_NO_SCOPE)
        changes = self._changes
        change_id = changes.begin_prepare(change, MCP_READ_ENDED)

        def fail(line: str) -> None:
            changes.finish(change_id, CallFailed(mcp_edit.PREPARE, line))

        def replied(reply: Reply) -> None:
            if not changes.live(change_id) or self._ended or self._closing:
                return  # given up on, or closing: its one outcome was said
            if reply.error is not None:
                fail(MCP_READ_REFUSED.format(message=mcp_edit.agent_text(reply.error.message or "no reason given",
                                                                         change)))
                return
            try:
                file, version, names = _user_layer(reply.result)
            except Exception as exc:  # the peer would swallow it and leave the call with no outcome
                fail(MCP_READ_REFUSED.format(message=mcp_edit.agent_text(f"{type(exc).__name__}: {exc}", change)))
                return
            if not file or not version:
                fail(MCP_NO_FILE)
                return
            replaces = change.name in names
            where = file  # the config file's path, as Codex gives it: not masked, a short value would blank it
            if change.action == "remove":
                if not replaces:
                    fail(MCP_NOT_IN_FILE.format(name=change.name))
                    return
                lines: tuple[str, ...] = (MCP_REMOVES.format(name=change.name, file=where), MCP_GONE_NEXT_TURN)
            else:
                shown = json.dumps(codex_entry(mcp_edit.masked(change)), ensure_ascii=False)
                lines = (MCP_WRITES.format(name=change.name, file=where), f"  {shown}", MCP_NEXT_TURN)
            changes.ready(change_id, McpChangeReady(change_id, lines, replaces, "next_turn"), (file, version))

        try:
            future = peer.request(CONFIG_READ, {"includeLayers": True}, on_reply=replied)
        except RpcClosed as exc:
            changes.abandon(change_id)
            raise OrchestratorError(f"Codex is not running: {exc}") from exc
        changes.bound(change_id, MCP_READ_UNANSWERED)
        self._watch_write(future, lambda why: fail(MCP_READ_LOST))

    async def apply_mcp_change(self, change_id: str) -> None:
        """`config/value/write` of the prepared entry (or `null` to remove it) to the file and version
        `prepare_mcp_change` read, then `config/mcpServer/reload` (see MCP servers). Answered by one `McpChanged`, or
        one `CallFailed` when nothing is known to be written."""
        peer = self._require_mcp()
        changes = self._changes
        change, kept = changes.begin_apply(change_id, MCP_WRITE_ENDED)
        file, version = kept

        def fail(line: str) -> None:
            changes.finish(change_id, CallFailed(mcp_edit.APPLY, line))

        def written(reply: Reply) -> None:
            if not changes.live(change_id) or self._ended or self._closing:
                return
            error = reply.error
            if error is not None:
                data = error.data if isinstance(error.data, dict) else {}
                if data.get("config_write_error_code") == VERSION_CONFLICT:
                    fail(MCP_CONFLICT)
                else:
                    fail(MCP_WRITE_REFUSED.format(message=mcp_edit.agent_text(error.message or "no reason given",
                                                                              change)))
                return
            result = reply.result if isinstance(reply.result, dict) else {}
            path = _str(result.get("filePath")) or file  # a path, not masked (see the question's)
            head = [(MCP_WRITTEN if change.action == "add" else MCP_REMOVED).format(name=change.name, file=path)]
            status = _str(result.get("status"))
            if status and status != "ok":
                head.append(MCP_ANSWERED.format(status=mcp_edit.agent_text(status, change)))  # written, as Codex says
            ended = MCP_LOAD_UNCONFIRMED.format(why=MCP_ENDED_AFTER_WRITE)
            changes.on_end(change_id, McpChanged(change_id, (*head, ended)))
            self._mcp_reload(peer, change_id, change, head)

        value = codex_entry(change) if change.action == "add" else None
        params = {"keyPath": f"mcp_servers.{change.name}", "value": value, "mergeStrategy": "replace",
                  "filePath": file, "expectedVersion": version}
        try:
            future = peer.request(CONFIG_WRITE, params, on_reply=written)
        except RpcClosed as exc:
            changes.abandon(change_id)
            raise OrchestratorError(f"Codex is not running: {exc}") from exc
        changes.bound(change_id, MCP_WRITE_UNANSWERED)
        self._watch_write(future, lambda why: fail(MCP_WRITE_LOST))

    def _mcp_reload(self, peer: RpcPeer, change_id: str, change: McpChange, head: list[str]) -> None:
        """After a write Codex confirmed: `config/mcpServer/reload`. Whatever fails from here, the change was
        written: the outcome is `McpChanged`, saying Codex did not confirm the reload. Nothing reads the servers'
        status back: `mcpServerStatus/list` starts every configured server to list its tools."""
        changes = self._changes

        def unconfirmed(why: str) -> None:
            line = MCP_LOAD_UNCONFIRMED.format(why=why)
            changes.finish(change_id, McpChanged(change_id, (*head, line)))

        def reloaded(reply: Reply) -> None:
            if not changes.live(change_id) or self._ended or self._closing:
                return
            if reply.error is not None:
                unconfirmed(mcp_edit.agent_text(reply.error.message or "no reason given", change))
                return
            changes.finish(change_id, McpChanged(change_id, (*head, MCP_RELOADED)))

        try:
            future = peer.request(MCP_RELOAD, on_reply=reloaded)
        except RpcClosed as exc:
            unconfirmed(mcp_edit.agent_text(str(exc), change))
            return
        changes.bound(change_id, "", then=lambda: unconfirmed(MCP_NO_ANSWER))
        self._watch_write(future, lambda why: unconfirmed(WRITE_LOST))

    # --- sessions in one window ---------------------------------------------------------------

    def _require_sessions(self, *, switch: bool) -> RpcPeer:
        """The checks every call of rule 13 makes before it writes anything: a running, ready session, no switch on
        its way, no turn open (the plan approval included), and with `switch` no mode switch unanswered (its reply
        could change the mode after the new thread was opened with it) and no bridge job of the session still
        running (nothing is cancelled by itself). All three calls pass `switch`: the list is how `/resume`
        starts."""
        peer = self._require_switchable()
        if self._turn_id is not None:
            raise Busy(SWITCH_TURN)
        if switch and self._mode_pending():
            raise Busy(MODE_SWITCHING)
        if switch:
            held = self._held_by_work()
            if held is not None:
                raise Busy(held)
        return peer

    def _held_by_work(self) -> str | None:
        """The line a switch of session is refused with while work of the session it would leave is not settled: a
        bridge job or one of Codex's own sub-agents that runs, a stopped sub-agent's commands being ended, or work
        given to a sub-agent that has not started (see `codex_children.py`). None when nothing holds it. Asked when
        the switch is asked for, and again right before it is done (`_switch_done`): such work can come meanwhile, as
        a stopped turn's items can come after its end."""
        running, agents = self._bridge.running(), self._children.running()
        if running or agents:
            return jobs_running(running, agents)
        if self._children.cleaning():
            return CLEANUP_PENDING
        if self._children.waiting():
            return WORK_PENDING
        return None

    async def new_session(self) -> None:
        """Leaves the session for a fresh one in the same window, and returns at once (see Sessions in one window):
        `thread/start` with the session's folder, the window's mode and model and the bridge's config. Once Codex
        has started it, `SessionReady` with its id, then `thread/unsubscribe` of the old thread. A refusal is one
        `CallFailed("new_session")` and the window stays where it was."""
        self._require_sessions(switch=True)
        self._changes.check_no_apply()  # a change being written: the window stays (contract rule 16)
        model = self._wanted.get("model")
        switch = _SessionSwitch("new_session", self._thread_id, None, self._mode, model=model)
        self._session_switch = switch
        self._bound_switch(switch)
        self._open_thread("thread/start", {}, base=self._thread_params(mode=switch.mode, model=model),
                          on_started=lambda reply: self._fresh_started(switch, reply),
                          fail=lambda message: self._switch_refused(switch, message),
                          alive=lambda: self._session_switch is switch, late=self._leave_abandoned)

    async def open_session(self, session_id: str) -> None:
        """Leaves the session for the saved session `session_id` in the same window, and returns at once (see
        Sessions in one window): the start-up's reopening (`thread/read` for the folder it was last used in,
        `thread/resume` with the window's mode and the bridge's config, one history page), then `SessionReady`
        with its id and its history, then `thread/unsubscribe` of the old thread. A refusal (`RESUME_REFUSALS`'
        lines) is one `CallFailed("open_session")` and the window stays where it was."""
        self._require_sessions(switch=True)
        self._changes.check_no_apply()  # a change being written: the window stays (contract rule 16)
        wanted = session_id.strip()
        if not wanted:
            raise OrchestratorError(NO_SESSION_ID)
        if wanted == self._thread_id:
            raise OrchestratorError(SAME_SESSION.format(id=wanted))
        # The target's lines are held only once `thread/resume` is written: any before it are of an earlier
        # subscription (a session this window left), not of the opening.
        switch = _SessionSwitch("open_session", self._thread_id, wanted, self._mode, listening=False)
        self._session_switch = switch
        self._bound_switch(switch)
        # Only to learn the folder the session was last used in, as at start-up: an error reply is passed over.
        self._call("thread/read", {"threadId": wanted, "includeTurns": False},
                   lambda reply: self._resume_in_window(switch, _thread_cwd(reply.result)),
                   on_error=lambda reply: self._resume_in_window(switch, None),
                   fail=lambda message: self._switch_refused(switch, message),
                   alive=lambda: self._session_switch is switch)

    async def list_sessions(self, cursor: str | None = None) -> None:
        """One page of the folder's saved sessions, newest first, whichever app made them: `thread/list` with
        `SESSIONS_PAGE` and the cursor, answered by one `SessionList` (or `CallFailed("list_sessions")`). Returns
        at once. Refused as the switches are, bridge jobs still running included: the list is how `/resume`
        starts, and `/resume` is refused while jobs of the conversation run."""
        peer = self._require_sessions(switch=True)
        key = object()

        def unanswered() -> None:
            if self._ended or self._closing:
                return  # closing: `_end` says it
            if self._lists.pop(key, None) is not None:
                self._emit(CallFailed("list_sessions", LIST_UNANSWERED))

        def listed(reply: Reply) -> None:
            if self._ended or self._closing:
                return  # closing: `_end` says it
            if self._lists.pop(key, None) is None or not self._holds.release(SETUP, key):
                return  # given up on: its one outcome was said
            if reply.error is not None:
                self._emit(CallFailed("list_sessions", LIST_REFUSED.format(message=reply.error.message or
                                                                            "no reason given")))
                return
            try:
                result = reply.result if isinstance(reply.result, dict) else {}
                data = result.get("data") if isinstance(result.get("data"), list) else []
                # the session the window is in when the page comes, a switch done meanwhile included
                sessions = tuple(info for info in (_session_info(entry, self._thread_id) for entry in data)
                                 if info is not None)
                page = SessionList(sessions, cursor, _str(result.get("nextCursor")) or None)
            except Exception as exc:  # the peer would swallow it and leave the call with no outcome
                page = CallFailed("list_sessions", LIST_REFUSED.format(message=f"{type(exc).__name__}: {exc}"))
            self._emit(page)

        try:
            peer.request(LIST, self._picker_params(cursor), on_reply=listed)
        except RpcClosed as exc:
            raise OrchestratorError(f"Codex is not running: {exc}") from exc
        # Bounded (`SETUP` in `_holds`): a page Codex never gives is one `CallFailed`; so is one the session's end
        # leaves unanswered (`_end`), before `SessionEnded`. A page that comes later is dropped.
        self._lists[key] = True
        self._holds.hold(SETUP, key, unanswered)

    def _bound_switch(self, switch: _SessionSwitch) -> None:
        """One bound for the whole switch of session (`SWITCH` in `_holds`): a `thread/start`, `thread/resume`, history
        or plan update Codex never answers would else leave the switch on its way for good, and every call `Busy`.
        Past it the switch is refused with one `CallFailed` (`SWITCH_UNANSWERED`), a thread it had loaded is left
        again, and a reply that comes later is dropped (the calls' `alive`)."""
        self._holds.hold(SWITCH, id(switch), lambda: self._switch_refused(
            switch, SWITCH_PLAN_UNANSWERED if switch.setting_plan else SWITCH_UNANSWERED))

    def _picker_params(self, cursor: str | None) -> dict[str, Any]:
        """`thread/list` for one page of the picker (`list_sessions`), not for `--continue`. A route built on this
        one may list more kinds of session."""
        return self._list_params(cursor, SESSIONS_PAGE)

    def _resume_in_window(self, switch: _SessionSwitch, was_in: str | None) -> None:
        """`thread/resume` of the session to open, as at start-up but with the window's mode and no model: the
        session comes back with the model and effort it last had."""
        assert self._options is not None and switch.target is not None
        if was_in and not same_folder(was_in, self._options.cwd):
            switch.after.append(Notice(MOVED.format(was=was_in, now=self._options.cwd)))
        switch.listening = True
        self._open_thread("thread/resume", {"threadId": switch.target, "excludeTurns": True}, switch.target,
                          base=self._thread_params(mode=switch.mode),
                          on_started=lambda reply: self._resumed_in_window(switch, reply),
                          fail=lambda message: self._switch_refused(switch, message),
                          alive=lambda: self._session_switch is switch, late=self._leave_abandoned)

    def _fresh_started(self, switch: _SessionSwitch, reply: Reply) -> None:
        facts = _thread_facts(reply.result)
        if facts is None:
            self._switch_refused(switch, NEW_SESSION_REFUSED.format(message="its thread/start reply has no thread id"))
            return
        switch.target, switch.loaded = facts.thread_id, True
        self._read_held(switch.keep_only(facts.thread_id))  # the lines of every other thread held until now
        # The window's model and effort carry on. The model is the one `thread/start` carried, whatever a model
        # switch's reply did meanwhile. Codex's `thread/start` takes no effort (none was recorded), so the effort
        # goes on every `turn/start`, as a session started with one does.
        model = switch.model or facts.model
        effort = self._wanted.get("effort") or facts.effort
        self._set_up(switch, facts, model, effort, effort_on_turns=effort is not None)

    def _resumed_in_window(self, switch: _SessionSwitch, reply: Reply) -> None:
        facts = _thread_facts(reply.result)
        if facts is None:
            self._switch_refused(switch, RESUME_REFUSED.format(id=switch.target,
                                                               message="its thread/resume reply has no thread id"))
            return
        switch.loaded = True
        # The session's own model and effort, as it last had them; nothing asked for at start-up overrides them.
        self._set_up(switch, facts, facts.model, facts.effort, effort_on_turns=False)

    def _set_up(self, switch: _SessionSwitch, facts: _ThreadFacts, model: str | None, effort: str | None, *,
                effort_on_turns: bool) -> None:
        """The thread is started or reopened. In plan, or come back in Codex's plan collaboration mode while the
        window is in another, one `thread/settings/update` sets the collaboration mode first, as at start-up. Then
        an opened session reads its history, and the switch is done. The mode is the one captured at the call."""
        mode = switch.mode
        alive = lambda: self._session_switch is switch  # noqa: E731

        def ready(_: Reply | None = None) -> None:
            if switch.call == "open_session":
                self._fetch_history(facts.thread_id, lambda first, saved: self._switch_done(
                    switch, facts, model, effort, mode, effort_on_turns, first, saved), alive)
            else:
                self._switch_done(switch, facts, model, effort, mode, effort_on_turns, None)

        if mode == PLAN or facts.plan:
            # As at start-up (`_on_thread_started`); on a second thread of the process this was not recorded. Bounded:
            # with no reply the switch is refused, the thread it loaded left again, and a late reply is dropped.
            collaboration = _collaboration_mode(mode, model, effort)
            switch.setting_plan = True  # the switch's own bound says so too (`_bound_switch`)
            self._call(SETTINGS_UPDATE, {"threadId": facts.thread_id, "collaborationMode": collaboration}, ready,
                       fail=lambda message: self._switch_refused(switch, message), alive=alive,
                       bound=SWITCH_PLAN_UNANSWERED)
            return
        ready()

    def _switch_done(self, switch: _SessionSwitch, facts: _ThreadFacts, model: str | None, effort: str | None,
                     mode: str, effort_on_turns: bool, history: ChatEvent | None,
                     saved: dict[str, Saved] | None = None) -> None:
        """The switch is confirmed: what belongs to a session is the new one's from here (see Sessions in one
        window), `SessionReady` goes out with its id, then its history and lines, then the held lines of the new
        thread (its usage), and the old thread is left. Unless work of the old session came while the new one was
        opened (`_held_by_work`): then the switch is refused with that line, and the thread it loaded is left."""
        if self._session_switch is not switch or self._ended or self._closing:
            return
        self._holds.release(SWITCH, id(switch))
        held = self._held_by_work()
        if held is not None:
            # Work of the session it would leave came while Codex opened the new one (a stopped turn's item can come
            # after its end): leaving now would drop it, so the switch is refused as one asked for now would be.
            self._switch_refused(switch, held)
            return
        old = self._thread_id
        self._session_switch = None
        self._generation += 1
        self._changes.drop()  # a change prepared in the session left is confirmed again (contract rule 16)
        renames, self._renames = self._renames, {}
        for key in renames:
            self._holds.release(SETUP, key)
            self._emit(CallFailed("run_command", RENAME_LEFT))  # its reply would name the session left
        self._late_renames.clear()
        self._thread_id = facts.thread_id
        # abc's tool server is ready for a thread only once that thread says so, in this opening: what an earlier
        # opening of it, or another thread, said is not carried over; the target's own report held meanwhile counts.
        held_tools = switch.statuses.get((facts.thread_id, tools_launch.SERVER))
        self._tools_ready = {facts.thread_id: bool(held_tools) and held_tools.get("status") == "ready"}
        self._point_results()
        self._left.discard(facts.thread_id)  # a session left earlier and opened again is read again (fact 3)
        if old is not None:
            self._left.add(old)
        self._name = facts.name
        self._model, self._effort, self._mode = model, effort, mode
        self._wanted = {"model": model, "effort": effort, "mode": mode}
        # A switch of the model or effort unanswered from the old session: its reply will be dropped, so it ends here,
        # done when the new session runs with what it asked for, else not (rule 8).
        owed, self._owed_switches = self._owed_switches, {}
        now = {"model": model, "effort": effort, "mode": mode}
        for number in sorted(owed):
            call, changes = owed[number]
            if all(now.get(name) == value for name, value in changes.items()):
                switch.after.append(StateChanged(**changes))
            else:
                asked = " and ".join(f"the {name} to {value}" for name, value in changes.items())
                switch.after.append(CallFailed(call, SWITCH_LEFT.format(asked=asked)))
        self._last_switch.clear()
        self._unconfirmed = False  # the thread was opened with the mode in force
        self._mode_given_up = None
        self._asked = None
        self._mode_queue.clear()  # empty: a switch is refused while a mode switch is unanswered or queued
        self._effort_on_turns = effort_on_turns
        self._context_used = self._context_size = None
        # What a turn leaves is cleared when it ends, and a switch waits for that; cleared here all the same, so
        # nothing of the old session can reach the new one.
        self._close_requests(turn_over=True)
        self._outlived.clear()
        self._file_changes.clear()
        self._commands.clear()
        self._unanswered.clear()
        self._plan_stage = self._plan_text = self._plan_item = None
        self._codex_turn_planning = False
        self._turn_ms = None
        self._bridge.shut()  # every task of it has ended: a switch is refused while one runs
        self._old_bridges.append(self._bridge)
        self._bridge = BridgeTasks(self._emit, lambda call, message: self._emit(CallFailed(call, message)),
                                   self._cancel_job, self._bridge_state_dir)
        # Its sub-agents have all ended too (a switch is refused while one runs): their threads are left with it,
        # so nothing more of them is read and a request of theirs is refused quietly. A session opened again gets
        # back the sub-agents it had in the window: one given work again is read from the first line of its run,
        # which can come before the item that gives the work (its lines are held until an item names it).
        gone = self._left_children.setdefault(old, set()) if old is not None else set()
        gone.update(self._children.threads())
        self._left.update(gone)
        self._left.difference_update(self._left_children.get(facts.thread_id, set()))
        self._children.shut()
        self._children = self._new_children()
        self._children.remember(saved or {})  # the opened session's sub-agents, should one be given work again
        self._spawn_lines.clear()
        held = [(method, params) for method, params in switch.lines if params.get("threadId") == facts.thread_id]
        statuses = [params for (thread, _), params in switch.statuses.items() if thread == facts.thread_id]
        # MCP servers start per thread (switch.jsonl: each thread reports its own; on NVIDIA a later thread starts
        # the bridge only at its first tool call). The window's servers carry over by name only, each not reported
        # yet, and the new thread's own states replace that as they come; never the old session's states.
        self._mcp = {name: NOT_REPORTED for name in self._mcp}
        for params in statuses:
            self._mcp[str(params["name"])] = _str(params.get("status")) or ""
        self._fast_switched(switch, facts)  # the new thread's tier; a call of the old one ends after its SessionReady
        self._send_ready(history_follows=history is not None)
        self._history_behind_ready(history)
        for event in switch.after:
            self._emit(event)
        self._held_server_lines(statuses)
        for method, params in held:
            try:
                self._handle_line(method, params)
            except Exception as exc:  # one line this adapter cannot handle never stops the session
                self._notice(f"could not read a Codex {method} line: {type(exc).__name__}: {exc}", "adapter")
        if old is not None:
            self._unsubscribe(old)

    def _held_server_lines(self, lines: list[dict[str, Any]]) -> None:
        """Called once per switch done, right after its `SessionReady`, its history and its notices: a session is
        opened from here. `lines` are the `mcpServer/startupStatus/updated` lines of the session switched to that
        came while the switch was on its way, the latest per server, already folded into the server list. A route
        built on this one may say more of them."""

    def _switch_refused(self, switch: _SessionSwitch, message: str) -> None:
        """The switch did not happen: one `CallFailed` with the line, and the window stays in its session. A thread
        Codex had already loaded for it is left again (a fresh one that never had a turn leaves nothing saved)."""
        if self._session_switch is not switch or self._ended or self._closing:
            return
        self._holds.release(SWITCH, id(switch))
        self._session_switch = None
        if switch.loaded and switch.target is not None and switch.target != self._thread_id:
            self._unsubscribe(switch.target)
        self._emit(CallFailed(switch.call, message))
        # While a fresh thread's id was not known, every other thread's lines were held, a sub-agent's of this session
        # too (its `turn/started`): they are read now as they would have been. The target's own lines are dropped.
        self._read_held([(method, params) for method, params in switch.lines
                         if switch.target is None or params.get("threadId") != switch.target])

    def _read_held(self, lines: list[tuple[str, dict[str, Any]]]) -> None:
        """Reads lines held during a switch of session that are not of the thread switched to: those of a thread the
        window has left are dropped, as on arrival; any other (a sub-agent of the session) is read as it would have
        been."""
        for method, params in lines:
            thread = params.get("threadId")
            if thread in self._left or thread == self._thread_id:
                continue
            try:
                self._handle_line(method, params)
            except Exception as exc:  # one line this adapter cannot handle never stops the session
                self._notice(f"could not read a Codex {method} line: {type(exc).__name__}: {exc}", "adapter")

    def _leave_abandoned(self, reply: Reply) -> None:
        """A `thread/start` or `thread/resume` Codex took after its switch was given up on (refused, past its bound):
        the thread it loaded is left again, unless the window is in it or a newer switch is opening it."""
        facts = _thread_facts(reply.result)
        if facts is None or facts.thread_id == self._thread_id:
            return
        switch = self._session_switch
        if switch is not None and switch.target == facts.thread_id:
            return
        self._unsubscribe(facts.thread_id)

    def _unsubscribe(self, thread_id: str) -> None:
        """Leaves a thread: `thread/unsubscribe`, whose reply is not read. Codex keeps the thread loaded and still
        sends `thread/status/changed` for it; nothing of it is read from here on (`_left`)."""
        self._left.add(thread_id)
        if self._peer is None:
            return
        try:
            self._peer.request(UNSUBSCRIBE, {"threadId": thread_id}, on_reply=lambda reply: None)
        except RpcClosed:
            pass  # the process is gone; `on_exit` ends the session

    async def close(self) -> None:
        if self._shutdown_task is None:
            self._shutdown_task = asyncio.ensure_future(self._shutdown("closed", None))
        await asyncio.shield(self._shutdown_task)

    # --- start-up -----------------------------------------------------------------------------

    def _call(self, method: str, params: Any, on_reply: Callable[[Reply], Any],
              on_error: Callable[[Reply], Any] | None = None, *, fail: Callable[[str], None] | None = None,
              alive: Callable[[], bool] | None = None, bound: str | None = None,
              late: Callable[[Reply], None] | None = None) -> None:
        """A start-up request, or one of a switch to another session. A failure of any kind (an error reply, a
        dead process) ends the start, or is given to `fail` when one is given (a switch: the window stays in its
        session), unless `on_error` is given: an error reply then goes to it instead. A reply that comes once
        `alive` says no is dropped (a switch refused meanwhile). With `bound`, a reply that has not come within the
        bound (`SETUP` in `_holds`) is a failure with that line, and one that comes later is dropped."""
        assert self._peer is not None
        failed = fail or self._fail_start
        key = object()
        if bound is not None:
            def expired() -> None:
                if not (self._ended or self._closing) and (alive is None or alive()):
                    failed(bound)

            self._holds.hold(SETUP, key, expired)

        async def handle(reply: Reply) -> None:
            if bound is not None and not self._holds.release(SETUP, key):
                return  # given up on: what it was for has failed already
            if self._ended or self._closing:
                return
            if alive is not None and not alive():
                if late is not None and reply.error is None:
                    late(reply)  # taken by Codex after the switch was given up on
                return
            if reply.error is not None and on_error is not None:
                on_error(reply)
                return
            if reply.error is not None:
                failed(f"Codex refused {method}: {reply.error.message}")
                return
            try:
                await _maybe(on_reply(reply))
            except Exception as exc:  # the peer would swallow it and leave the start hanging
                failed(f"Codex start-up failed at {method}: {type(exc).__name__}: {exc}" if fail is None
                       else f"Codex's reply to {method} could not be read: {type(exc).__name__}: {exc}")

        try:
            self._peer.request(method, params, on_reply=handle)
        except RpcClosed:
            pass  # the process is gone; `on_exit` reports it as a failed start

    async def _on_initialized(self, reply: Reply) -> None:
        assert self._peer is not None
        try:
            await self._peer.notify("initialized")
        except RpcClosed:
            return  # `on_exit` reports it
        self._ask_hooks()
        self._call("account/read", {}, self._on_account)
        self._ask_models()
        self._ask_instructions()

    def _ask_hooks(self) -> None:
        """With abc's hook given at launch, `hooks/list` for the session's folder: when the hook is there and Codex
        does not trust it, one `Notice` says so once the session is ready, behind what is sent right after the first
        `SessionReady` (the history, or the line in its place, comes first: contract rule 11). Nothing holds the
        start for it: an error reply, one that cannot be read or none at all says nothing."""
        if self._results_hook is None or self._peer is None or self._options is None:
            return
        command, override = self._results_hook

        def listed(reply: Reply) -> None:
            line = big_results.not_trusted_line(reply.result, command, override) if reply.error is None else None
            if line is None or self._ended or self._closing:
                return
            if self._ready:
                self._emit(Notice(line, always=True))
            else:
                self._hook_line = Notice(line, always=True)

        try:
            self._peer.request("hooks/list", {"cwds": [self._options.cwd]}, on_reply=listed)
        except RpcClosed:
            pass  # the process is gone; `on_exit` reports it

    def _ask_models(self) -> None:
        """`model/list`, written right after `account/read`; the start goes on once both are answered. A route that
        offers none of the list's models (`nvidia.py`) may write it and not wait for it."""
        self._call("model/list", {}, self._on_model_list)

    def _on_account(self, reply: Reply) -> None:
        self._account = reply.result if isinstance(reply.result, dict) else {}
        self._after_account_and_models()

    def _on_model_list(self, reply: Reply) -> None:
        self._model_list = reply.result if isinstance(reply.result, dict) else {}
        self._after_account_and_models()

    def _ask_instructions(self) -> None:
        """With a standing line to send (`_standing`), `config/read` for the session's folder, written beside
        `account/read` and `model/list`. Codex replaces the owner's own `developer_instructions` with any
        `developerInstructions` a thread is opened with, so abc sends theirs with its line after it
        (`_developer_instructions`). The start waits for the answer within the bound (`SETUP` in `_holds`): an error,
        an answer that cannot be read or none in time sends no line (nothing of theirs is replaced), and one line
        says so once the session is ready. Read once: a change to the file in the window's life is not seen.

        The same answer names the MCP servers Codex has, which a session without `own_servers` turns off (`_no_bridge`);
        such a session does not start when they cannot be read."""
        if not (self._standing() or self._servers_off()):
            return
        key = object()

        def known(text: str | None, names: tuple[str, ...] | None = None) -> None:
            if self._instructions_read or self._ended or self._closing:
                return
            if names is None and self._servers_off():
                self._fail_start(SERVERS_UNREAD)
                return
            self._own_names = names or ()
            self._instructions_read = True
            self._own_instructions = text
            if text is None:
                self._after_ready.append(Notice(INSTRUCTIONS_UNREAD))
            self._after_account_and_models()

        def replied(reply: Reply) -> None:
            if self._holds.release(SETUP, key):
                known(*((_own_instructions(reply.result), _own_names(reply.result)) if reply.error is None else (None,)))

        self._holds.hold(SETUP, key, lambda: known(None))
        self._call(CONFIG_READ, {"includeLayers": False, "cwd": self._options.cwd}, replied, on_error=replied,
                   fail=lambda line: known(None))

    def _after_account_and_models(self) -> None:
        if self._account is None or self._model_list is None:
            return
        if (self._standing() or self._servers_off()) and not self._instructions_read:
            return  # the owner's own settings are not known yet (`_ask_instructions`)
        if self._account.get("account") is None and self._account.get("requiresOpenaiAuth") is True:
            self._fail_start(NOT_LOGGED_IN)
            return
        self._models = self._offered_models(self._model_list)
        assert self._options is not None
        if self._options.resume:
            # Only to learn the folder the session was last used in; whatever the answer, it is reopened next.
            # `thread/read` cannot tell a session that does not exist from one that is not loaded: the
            # refusal of `thread/resume` can.
            thread_id = self._options.resume
            self._call("thread/read", {"threadId": thread_id, "includeTurns": False},
                       lambda reply: self._resume(thread_id, _thread_cwd(reply.result)),
                       on_error=lambda reply: self._resume(thread_id, None))
        elif self._options.continue_last:
            self._list_threads(None, 1)
        else:
            self._open_thread("thread/start", {})

    def _offered_models(self, model_list: dict[str, Any]) -> tuple[ModelChoice, ...]:
        """The models `SessionReady` offers: those of the `model/list` reply that are not hidden. A route built on
        this one may offer others."""
        return offered_models(model_list)

    def _bridge_config(self) -> dict[str, Any]:
        """The `config` every `thread/start` and `thread/resume` carries (see `_open_thread`). A route built on this
        one may hand over the bridge's server whole. Whether the work record is shared with sub-agents, as abc gave it
        to the session (`record_cli.SHARE_ENV`), goes to the bridge's server too, so its jobs read it as given."""
        from agent_bridge.chat.record_cli import SHARE_ENV

        env = dict(self._bridge_env or {})
        share = ((self._options.env or {}) if self._options is not None else {}).get(SHARE_ENV)
        if share:
            env[SHARE_ENV] = share
        return bridge_config(env=env)

    def _thread_params(self, *, mode: str | None = None, model: str | None = None) -> dict[str, Any]:
        """What `thread/start` and `thread/resume` both carry: the session's folder, the mode's approval policy and
        sandbox (`mode`, or the mode in force), and `model` when one is given."""
        assert self._options is not None
        chosen = MODES[mode or self._mode]
        params: dict[str, Any] = {"cwd": self._options.cwd, "approvalPolicy": chosen.approval_policy,
                                  "sandbox": chosen.sandbox}
        if model:
            params["model"] = model
        return params

    def _standing(self, thread_id: str | None = None) -> list[str]:
        """abc's standing lines for the model: the work record's (`record_cli.STANDING_LINE`) when it is on and shared,
        how a lead starts sub-agents (`SessionOptions.agents_note`), and the skills and MCP servers Codex has not got itself, as
        thread `thread_id` was told of them (`skills.Shown`; None: a new one)."""
        from agent_bridge.chat.record_cli import STANDING_LINE

        options = self._options
        if options is None:
            return []
        told = [text for shown in (options.skills, options.tools) if shown is not None and (text := shown.of(thread_id))]
        return [*((STANDING_LINE,) if options.share_note else ()),
                *((options.agents_note,) if options.agents_note else ()), *told]

    def _developer_instructions(self, thread_id: str | None = None) -> str | None:
        """What a thread is opened with as `developerInstructions`, which Codex puts in place of the owner's own
        `developer_instructions`: theirs, then abc's standing lines (`_standing`), or the lines alone when they have
        none. None, and nothing is sent, without a line to send or when theirs could not be read."""
        standing = self._standing(thread_id)
        if not standing or self._own_instructions is None:
            return None
        own = self._own_instructions.rstrip()
        return "\n\n".join(([own] if own.strip() else []) + standing)

    def _open_thread(self, method: str, extra: dict[str, Any], thread_id: str | None = None, *,
                     base: dict[str, Any] | None = None, on_started: Callable[[Reply], Any] | None = None,
                     fail: Callable[[str], None] | None = None, alive: Callable[[], bool] | None = None,
                     late: Callable[[Reply], None] | None = None) -> None:
        """Writes `thread/start`, or `thread/resume` for `thread_id`, with the bridge's config. Every `thread/start`
        and `thread/resume` this adapter writes goes through here, at start-up and for a switch in the window
        alike, so each carries the same config: a thread opened without it would let the bridge server Codex
        starts for it use the bridge's real state folder.

        A Codex with no `agent-bridge` server refuses that config, and its error names the setting ("failed to
        load configuration: invalid transport in `mcp_servers.agent-bridge`"). Only that error is answered by
        sending the same call again without the config: the bridge's tools are then treated like any other MCP
        tool (asked about in `ask`, refused where Codex may not ask). Any other error ends the start and is shown,
        or, for a switch (`fail` given), refuses the switch with the same line.

        `base` is what goes with `extra` (the start-up's `_thread_params` by default); `on_started` reads the
        reply (`_on_thread_started` by default); `fail` and `alive` are `_call`'s."""
        assert self._options is not None
        plain = {**extra, **(base if base is not None else self._thread_params(model=self._options.model))}
        instructions = self._developer_instructions(thread_id)  # at every start and resume
        if instructions is not None:
            plain["developerInstructions"] = instructions

        def with_config(bridge: bool, tools: bool) -> dict[str, Any]:
            """The call's params with the bridge's config and abc's tool server (its entry whole), as asked."""
            config = {}
            if bridge:
                config = copy.deepcopy(self._bridge_config() if self._options.bridge_server else self._no_bridge())
            if tools and self._tools_entry is not None:
                config.setdefault("mcp_servers", {}).update(copy.deepcopy(self._tools_entry))
            return {**plain, "config": config} if config else dict(plain)

        params = with_config(True, True)
        started = on_started or self._on_thread_started
        failed = fail or self._fail_start
        in_window = fail is not None

        def refusal(reply: Reply) -> None:
            failed(self._open_refusal_line(method, thread_id, reply.error.message if reply.error is not None else "",
                                           in_window=in_window))

        def retry(bridge: bool, tools: bool) -> Callable[[Reply], None]:
            """The answer to a refusal of the call sent with `bridge` and `tools`: an error naming a server sent
            drops that server and the call goes again (each time one fewer, so at most twice), else the refusal."""
            def refused(reply: Reply) -> None:
                message = reply.error.message if reply.error is not None else ""
                drop_tools = tools and self._tools_entry is not None and TOOLS_CONFIG_KEY in message
                # Not with a state folder handed over (`bridge_env`): without the config the bridge Codex starts would
                # open the usual folder, so the refusal is shown instead.
                drop_bridge = (bridge and not self._servers_off() and BRIDGE_CONFIG_KEY in message and (not self._options.bridge_server or (
                    self._retry_without_config and not self._bridge_env)))
                if not (drop_tools or drop_bridge):
                    refusal(reply)
                    return
                if drop_tools:
                    self._drop_tools(message)
                again = (bridge and not drop_bridge, tools and not drop_tools)
                self._call(method, with_config(*again), started, on_error=retry(*again), fail=fail, alive=alive,
                           late=late)
            return refused

        self._call(method, params, started, on_error=retry(True, True), fail=fail, alive=alive, late=late)

    def _servers_off(self) -> bool:
        return self._options is not None and not self._options.own_servers

    def _no_bridge(self) -> dict[str, Any]:
        """The config of a thread that is not to have the bridge's server (`SessionOptions.bridge_server` off): the
        server the owner registered with Codex turned off for it. A Codex with none registered refuses the entry, and
        the call goes again without it (`_open_thread`). Without `own_servers`, all the servers Codex named are turned off
        (`_ask_instructions`), and the connectors of the owner's ChatGPT account, which Codex calls apps."""
        if self._servers_off():
            return {"features": {"apps": False}, "mcp_servers": {name: {"enabled": False} for name in self._own_names}}
        return {"mcp_servers": {BRIDGE_SERVER: {"enabled": False}}}

    def _drop_tools(self, message: str) -> None:
        """Codex refused abc's tool server's entry: no later call sends it, its notes name files, and one line says
        so."""
        self._tools_entry = None
        if self._launch_files is not None:
            self._launch_files.mark_recall(False)
        line = Notice(tools_policy.NO_SERVER.format(why=f"Codex refused its entry ({message.strip()[:200]})"),
                      always=True)
        if self._ready:
            self._emit(line)
        else:
            self._after_ready.append(line)

    def _open_refusal_line(self, method: str, thread_id: str | None, message: str, *, in_window: bool) -> str:
        """The line a refused `thread/start` or `thread/resume` is shown with (`_open_refusal`). A route built on
        this one may say more of a refusal."""
        return _open_refusal(method, thread_id, message, in_window=in_window)

    def _resume(self, thread_id: str, was_in: str | None) -> None:
        """Reopens a saved session with `thread/resume`. `was_in` is the folder it was last used in, when known:
        a session reopened from another folder works in this one from now on (Codex moves it), and one line
        says where it came from."""
        assert self._options is not None
        self._resumed = True
        if was_in and not same_folder(was_in, self._options.cwd):
            self._after_ready.append(Notice(MOVED.format(was=was_in, now=self._options.cwd)))
        self._open_thread("thread/resume", {"threadId": thread_id, "excludeTurns": True}, thread_id)

    def _list_threads(self, cursor: str | None, page: int) -> None:
        """`--continue`: the folder's sessions, newest first, a page at a time, until one abc started is found.
        None found (or none in the first `CONTINUE_PAGES` pages): a new session, and one line saying so. A page Codex
        does not give within the bound (`SETUP` in `_holds`) is taken as none found: a new session, its own line
        (`CONTINUE_UNANSWERED`), and the page, should it come later, is dropped."""
        params = self._list_params(cursor, CONTINUE_PAGE)
        key = object()

        def fresh(line: str) -> None:
            self._after_ready.append(Notice(line))
            self._fresh_instead = True
            self._open_thread("thread/start", {})

        def unanswered() -> None:
            if not (self._ended or self._closing):
                fresh(CONTINUE_UNANSWERED)

        self._holds.hold(SETUP, key, unanswered)

        def listed(reply: Reply) -> None:
            if not self._holds.release(SETUP, key):
                return  # given up on: a new session was started in its place
            result = reply.result if isinstance(reply.result, dict) else {}
            data = result.get("data") if isinstance(result.get("data"), list) else []
            for entry in data:
                if isinstance(entry, dict) and entry.get("originator") == CLIENT_NAME and _str(entry.get("id")):
                    self._resume(str(entry["id"]), None)  # listed under this folder: it has not moved
                    return
            more = _str(result.get("nextCursor"))
            if more and page < CONTINUE_PAGES:
                self._list_threads(more, page + 1)
                return
            fresh(CONTINUE_TOO_FAR.format(count=page * CONTINUE_PAGE) if more else CONTINUE_NONE)

        self._call(LIST, params, listed)

    def _list_params(self, cursor: str | None, limit: int) -> dict[str, Any]:
        """`thread/list` for the session's folder, newest first."""
        assert self._options is not None
        params: dict[str, Any] = {"cwd": self._options.cwd, "sortKey": "updated_at", "limit": limit}
        if cursor:
            params["cursor"] = cursor
        return params

    def _on_thread_started(self, reply: Reply) -> None:
        facts = _thread_facts(reply.result)
        if facts is None:
            self._fail_start("Codex reopened no thread: its thread/resume reply has no thread id." if self._resumed
                             else "Codex started no thread: its thread/start reply has no thread id.")
            return
        thread_id = facts.thread_id
        self._thread_id = thread_id
        self._point_results()
        self._model = facts.model or (self._options and self._options.model)
        self._effort = self._effort_asked or facts.effort
        self._version = facts.version
        self._name = facts.name  # a reopened session's own name
        self._fast = self._take_tier(facts.tier)  # as the reply says (contract rule 17)
        self._wanted = {"model": self._model, "effort": self._effort, "mode": self._mode}
        if self._mode == PLAN or (self._resumed and facts.plan):
            # `thread/start` has no collaboration mode: plan is entered with one update before anything else is
            # sent, and a refusal ends the start like any other refused start-up call. A reopened thread that
            # comes back in Codex's plan collaboration mode while abc's mode is another one is taken out of it
            # the same way (not recorded: every reopened thread captured came back in `default`). With no reply
            # within the bound, the start fails as for a refusal.
            self._call(SETTINGS_UPDATE, {"threadId": thread_id, "collaborationMode": self._collaboration(self._mode)},
                       lambda reply: self._thread_ready(), bound=START_PLAN_UNANSWERED)
            return
        self._thread_ready()

    def _thread_ready(self) -> None:
        """The thread is set up. A new session is ready; a reopened one first reads its earlier conversation."""
        if self._resumed:
            self._load_history()
        else:
            self._now_ready()

    def _load_history(self) -> None:
        """`thread/turns/list` for the newest `HISTORY_TURNS` turns, whole. `SessionReady` waits for its answer, so
        the history comes right after it and no turn can start before it (contract rule 11). An error reply, or
        a reply that cannot be read, is one line instead, and the session goes on."""
        assert self._thread_id is not None

        def done(first: ChatEvent | None, saved: dict[str, Saved]) -> None:
            self._children.remember(saved)
            self._now_ready(first)

        self._fetch_history(self._thread_id, done, lambda: not self._ready)

    def _fetch_history(self, thread_id: str, done: Callable[[ChatEvent | None, dict[str, Saved]], None],
                       alive: Callable[[], bool]) -> None:
        """`thread/turns/list` for the newest `HISTORY_TURNS` turns of `thread_id`, whole, at start-up and for a
        session opened in the window alike. `done` gets the `SessionHistory` (None when there is nothing to show),
        or for an error reply or a reply that cannot be read one `Notice` saying so, and the session goes on; and
        the sub-agents the page's saved turns started (see Sub-agents), none when it could not be read. A
        reply that comes once `alive` says no is dropped."""
        assert self._peer is not None

        def got(reply: Reply) -> None:
            if self._ended or self._closing or not alive():
                return
            event: ChatEvent | None
            saved: dict[str, Saved] = {}
            try:
                if reply.error is not None:
                    raise OrchestratorError(reply.error.message or "no reason given")
                event = history_event(reply.result)
                saved = saved_sub_agents(reply.result)
            except Exception as exc:  # the peer would swallow it and leave the start hanging
                why = str(exc) if isinstance(exc, OrchestratorError) else f"{type(exc).__name__}: {exc}"
                event = Notice(HISTORY_FAILED.format(why=why))
            done(event, saved)

        try:
            self._peer.request("thread/turns/list", {"threadId": thread_id, "limit": HISTORY_TURNS,
                                                     "itemsView": "full"}, on_reply=got)
        except RpcClosed:
            pass  # the process is gone; `on_exit` reports it

    def _now_ready(self, history: ChatEvent | None = None) -> None:
        """`SessionReady`, then `history` (a reopened session's `SessionHistory`, or the `Notice` in its place) right
        behind it, then what waited for the session to be ready."""
        self._ready = True
        self._send_ready(history_follows=history is not None, fresh_instead=self._fresh_instead)
        self._fresh_instead = False
        self._history_behind_ready(history)
        after, self._after_ready = self._after_ready, []
        held, self._held = self._held, []
        line, self._hook_line = self._hook_line, None
        for event in [*after, *held, *([line] if line else [])]:
            self._emit(event)

    def _history_behind_ready(self, history: ChatEvent | None) -> None:
        """A reopened session's history (or the line in its place) right behind its `SessionReady`, with nothing
        between the two (contract rule 11); then the line about another tier, which `_send_ready` held back."""
        if history is not None:
            self._emit(history)
            self._tell_other_tier()

    def _fail_start(self, message: str) -> None:
        if self._shutdown_task is None and not self._ended:
            self._closing = True  # nothing more is handled; the task closes the process, then ends the session
            self._shutdown_task = asyncio.ensure_future(self._shutdown("failed_to_start", message))

    def _send_ready(self, *, history_follows: bool = False, fresh_instead: bool = False) -> None:
        """`SessionReady` as things stand. `history_follows` only on the one that opens a session whose history, or
        the `Notice` in its place, is emitted right after it, and `fresh_instead` only on the first, when it is a
        new session in place of the one `--continue` asked for (contract rule 11)."""
        assert self._options is not None
        self._mcp_sent = self._mcp_servers()
        capabilities = self._capabilities()
        self._fast_offered = capabilities.fast
        self._fast = self._fast_now()  # against the tier the model in force offers now
        self._emit(SessionReady(
            session_id=self._thread_id,
            model=self._model,
            effort=self._effort,
            mode=self._mode,
            cwd=self._options.cwd,
            capabilities=capabilities,
            slash_commands=COMMANDS,
            mcp_servers=self._mcp_sent,
            orchestrator=self.name,
            version=self._version,
            name=self._name,
            history_follows=history_follows,
            fresh_instead=fresh_instead,
            fast=self._fast,
        ))
        if not history_follows:  # else behind the history: `_history_behind_ready`
            self._tell_other_tier()

    def _capabilities(self) -> Capabilities:
        """What `SessionReady` says the route can do. A route built on this one may take something away."""
        return Capabilities(models=self._models, modes=self._modes(), plan_mode_id=PLAN, switch_model=True,
                            switch_effort=True, switch_mode=True, images=True, interrupt=True,
                            resume=True, context_meter=True, background_tasks=True, stop_task=True,
                            steer=True, run_command=True, sessions=True,
                            # `workspace` and `plan` ask nothing too, but the sandbox or the plan's approval holds them
                            unattended_modes=(FULL_ACCESS,),
                            mcp_edit=True, fast=self._fast_choice())

    def _mcp_servers(self) -> tuple[McpServer, ...]:
        return tuple(McpServer(name, status) for name, status in self._mcp.items())

    def _modes(self) -> tuple[Choice, ...]:
        """The modes, `full-access` only when the session was started with the flag that allows it, `read-only` only
        while the session is in it."""
        allowed = self._options is not None and self._options.skip_permissions
        return tuple(m.choice for name, m in MODES.items()
                     if (name != FULL_ACCESS or allowed) and (name != READ_ONLY or self._mode == READ_ONLY))

    # --- switching ----------------------------------------------------------------------------

    def _require_switchable(self) -> RpcPeer:
        peer = self._require_running()
        if not self._ready or self._thread_id is None:
            raise OrchestratorError("The Codex session is still starting.")
        if self._session_switch is not None:
            raise Busy(SWITCHING)  # it would reach the thread the window is leaving
        return peer

    def _efforts_of(self, model: str | None) -> tuple[str, ...]:
        """The efforts `model` offers by the model list. Empty when the list does not have it or names none:
        Codex gives no effort list for the session as a whole, so any effort is then sent as asked."""
        choice = next((m for m in self._models if m.id == model), None)
        return choice.efforts if choice is not None else ()

    def _default_effort(self, model: str) -> str | None:
        choice = next((m for m in self._models if m.id == model), None)
        return choice.default_effort if choice is not None else None

    def _check_effort(self, effort: str, model: str | None) -> None:
        # Codex itself takes any effort, even one no model has, so a wrong one is caught here or not at all.
        offered = self._efforts_of(model)
        if offered and effort not in offered:
            raise Unsupported(f"Effort {effort!r} is not offered by {model}; choose one of {', '.join(offered)}.")

    def _collaboration(self, mode: str) -> dict[str, Any]:
        """Codex's collaboration mode for `mode`. Its settings set the thread's model and effort, so they carry
        the ones last asked for (a switch still unanswered included) and entering or leaving plan changes
        neither. A session whose effort is not known (Codex named none and none was asked for) sends null,
        which Codex's schema allows; what Codex then uses was not captured."""
        return _collaboration_mode(mode, self._wanted.get("model"), self._wanted.get("effort"))

    def _switch(self, call: str, changes: dict[str, str], *,
                then: Callable[[str | None], None] | None = None) -> int:
        """Writes one `thread/settings/update` for `changes` (`model`, `effort`, `mode`) and returns at once
        (contract rule 8) with the switch's number. Its own reply decides: `{}` changes the state and sends one
        `StateChanged` with what actually changed, an error is one `CallFailed` and changes nothing. Codex accepts
        it in the middle of a turn too; its `thread/settings/updated` notification is not read. `then`, when given,
        is called after the reply with None or the error's message, and takes the place of the `CallFailed`.

        Mode switches go one at a time: one asked for while another is unanswered or queued waits in `_mode_queue`
        and is written once that one is answered or given up on (`_after_mode_switch`), so Codex never has two to
        answer and their replies cannot cross. It counts as asked for from the call: `_wanted` and `_last_switch`
        name it at once. A model or effort switch is written at once."""
        self._switches += 1
        number = self._switches
        if "mode" in changes and self._mode_pending():
            self._mode_queue.append(_Queued(call, changes, then, number))
            self._wanted["mode"] = changes["mode"]
            self._last_switch["mode"] = number
        else:
            self._write_switch(call, changes, then, number)
        if then is None:
            self._owed_switches[number] = (call, changes)  # the user's call: one outcome is owed (rule 8)
        return number

    def _write_switch(self, call: str, changes: dict[str, str], then: Callable[[str | None], None] | None,
                      number: int) -> None:
        """Writes the switch `number`, built from the mode Codex confirmed now. A mode switch into or out of `plan`
        carries `collaborationMode` too, and with it the model and effort last asked for, which are then tracked as
        part of the switch. While the mode is not confirmed (`_unconfirmed`) every mode switch carries the whole mode,
        the collaboration mode included, so its `{}` confirms it: one written after another was given up on is the
        recovery. A switch carrying a mode is held (`_holds`) until its reply is applied, or until the bound
        (`_mode_expired`)."""
        params: dict[str, Any] = {"threadId": self._thread_id}
        tracked = dict(changes)
        if "model" in changes:
            params["model"] = changes["model"]
        if "effort" in changes:
            params["effort"] = changes["effort"]
        if "mode" in changes:
            mode = MODES[changes["mode"]]
            params["approvalPolicy"] = mode.approval_policy
            params["sandboxPolicy"] = {"type": SANDBOX_POLICY[mode.sandbox]}
            # No other mode switch is unanswered now, so the mode Codex confirmed is the one it reads this in.
            if (self._mode == PLAN) != (changes["mode"] == PLAN) or self._unconfirmed:
                params["collaborationMode"] = self._collaboration(changes["mode"])
                tracked.update(model=self._wanted.get("model"), effort=self._wanted.get("effort"))  # type: ignore[arg-type]
        generation = self._generation
        assert self._peer is not None
        carries_mode = "mode" in tracked

        def replied(reply: Reply) -> None:
            if carries_mode and not self._holds.release(MODE, number):
                return  # given up on (`_mode_expired`): the mode was confirmed again since, so it changes nothing
            # A switch of a session the window has left is not applied: the new one was set up with what was asked.
            if generation == self._generation and not (self._ended or self._closing):
                self._owed_switches.pop(number, None)
                if carries_mode and reply.error is None:
                    self._unconfirmed = False  # Codex has a mode abc knows
                self._on_switched(call, number, changes, tracked, reply, then)
            elif generation != self._generation:
                self._owed_switches.pop(number, None)
            if carries_mode:
                self._after_mode_switch()

        try:
            future = self._peer.request(SETTINGS_UPDATE, params, on_reply=replied)
        except RpcClosed as exc:
            raise OrchestratorError(f"Codex is not running: {exc}") from exc
        # Written but not taken by Codex, whose input is closed while it runs: no reply will come, so it is refused.
        self._watch_write(future, lambda why: replied(Reply(error=RpcError(-32000, WRITE_LOST))))
        if carries_mode:
            self._holds.hold(MODE, number, lambda: self._mode_expired(call, number, generation, changes, tracked,
                                                                      then))
        for name, value in tracked.items():
            if number >= self._last_switch.get(name, 0):  # a switch asked for later already names its own
                self._wanted[name] = value
                self._last_switch[name] = number

    def _mode_expired(self, call: str, number: int, generation: int, changes: dict[str, str],
                      tracked: dict[str, str | None], then: Callable[[str | None], None] | None) -> None:
        """A switch carrying a mode had no reply within the bound: it no longer holds a switch of session or a turn.
        What it asked for is undone as for a refusal, the mode is not confirmed (Codex may have taken it, so the next
        mode switch carries the whole mode and the next turn confirms it first, see `_gate`), and one line says so:
        `then`'s, or one `CallFailed` of the call, so the call still ends in one outcome (rule 8). A reply that comes
        later is dropped (`_write_switch`)."""
        if self._ended or self._closing:
            return
        self._owed_switches.pop(number, None)
        if generation == self._generation:
            held = {"model": self._model, "effort": self._effort, "mode": self._mode}
            for name in tracked:
                if self._last_switch.get(name) == number:
                    self._wanted[name] = held[name]
            self._unconfirmed = True
            self._mode_given_up = number
            if then is not None:
                then(NOT_ANSWERED)
            else:
                self._emit(CallFailed(call, MODE_UNCONFIRMED.format(mode=changes["mode"], now=self._mode)))
        self._after_mode_switch()

    def _after_mode_switch(self) -> None:
        """A mode switch has ended (answered, or given up on): the next one queued is written, built from the mode
        Codex confirmed now; a held turn takes its next step (`_gate_check`); and once no mode switch is unanswered
        or queued, what waits for the mode Codex confirmed runs (`_when_modes_settle`)."""
        if self._ended or self._closing:
            return
        while self._mode_queue and not self._holds.count(MODE):
            queued = self._mode_queue.pop(0)
            try:
                self._write_switch(queued.call, queued.changes, queued.then, queued.number)
            except OrchestratorError as exc:
                if self._peer is None or not self._peer.running:
                    break  # the process is gone: `on_exit` ends the session, and each call owed its outcome
                # Codex's input is closed while it runs: the switch never reached it, so it ends as refused.
                self._owed_switches.pop(queued.number, None)
                self._on_switched(queued.call, queued.number, queued.changes, dict(queued.changes),
                                  Reply(error=RpcError(-32000, WRITE_LOST)), queued.then)
        if self._gated is not None:
            self._gate_check(self._gated)
        overdue, self._settle_overdue = self._settle_overdue, None
        if overdue is not None and self._mode_pending():
            overdue()  # the plan's bound had passed: the switch that was due with it has ended, and others remain
        if not self._mode_pending():
            self._modes_settled()

    def _on_switched(self, call: str, number: int, changes: dict[str, str], tracked: dict[str, str | None],
                     reply: Reply, then: Callable[[str | None], None] | None = None) -> None:
        if self._ended or self._closing:
            return
        held = {"model": self._model, "effort": self._effort, "mode": self._mode}
        if reply.error is not None:
            for name in tracked:
                if self._last_switch.get(name) == number:  # no later switch of this field is waiting for its reply
                    self._wanted[name] = held[name]
            message = reply.error.message or "no reason given"
            if then is not None:
                then(message)
                return
            asked = " and ".join(f"the {name} to {value}" for name, value in changes.items())
            self._emit(CallFailed(call, f"Codex did not switch {asked}: {message}"))
            return
        changed = {name: value for name, value in tracked.items() if value is not None and value != held[name]}
        if then is None:
            changed.update(changes)  # the user's switch ends in one outcome, also to the value in force (rule 8)
        if tracked.get("mode") == PLAN and held["mode"] != PLAN:
            self._mode_before_plan = held["mode"]
        self._model = tracked.get("model", self._model)
        self._effort = tracked.get("effort", self._effort)
        self._mode = tracked.get("mode", self._mode) or self._mode
        if changed:
            self._emit(StateChanged(**changed))
        self._fast_follows_model()  # a model that offers another tier, or none: SessionReady again (contract rule 17)
        if then is not None:
            then(None)

    # --- the faster tier (contract rule 17, see The faster tier) -------------------------------

    async def set_fast(self, on: bool) -> None:
        """Turns the faster tier the model in force lists on, or off, for the session's thread and returns at once:
        one `thread/settings/update` with `serviceTier` alone. Its reply is its one outcome. Raises `Unsupported` when
        the model lists no tier, unless the call turns off a tier still on from a model that listed one; and `Busy`
        for on while a model switch is unanswered, as the tier would be the one of the model being left."""
        peer = self._require_switchable()
        if on and self._wanted.get("model") not in (None, self._model):
            raise Busy(FAST_MODEL_SWITCHING)
        choice = self._fast_choice()
        if choice is None and (on or not self._fast):
            raise Unsupported(FAST_NONE.format(model=self._model or "in use"))
        if not on and not self._fast and self._tier is not None:
            raise Unsupported(FAST_OTHER_OFF.format(tier=self._tier))  # another tier of Codex's: not abc's to drop
        key = object()
        # Off is always Codex's own word for no tier, so a tier still on under a model that lists none can be left.
        tier = choice.id if on and choice is not None else None
        params = {"threadId": self._thread_id, "serviceTier": tier or TIER_OFF}
        try:
            future = peer.request(SETTINGS_UPDATE, params, on_reply=lambda reply: self._fast_replied(key, reply))
        except RpcClosed as exc:
            raise OrchestratorError(f"Codex is not running: {exc}") from exc
        timer = asyncio.get_running_loop().call_later(self._hold_seconds, lambda: self._fast_outcome(key, CallFailed(
            "set_fast", FAST_UNANSWERED.format(seconds=self._hold_seconds))))
        self._fast_calls[key] = (on, timer, tier)
        # Written but not taken by Codex, whose input is closed while it runs: no reply will come, so it is refused.
        self._watch_write(future, lambda why: self._fast_replied(key, Reply(error=RpcError(-32000, WRITE_LOST))))

    def _fast_replied(self, key: object, reply: Reply) -> None:
        if self._ended or self._closing or key not in self._fast_calls:
            return  # the end gives it its outcome; or it has had one (its bound, a switch of session)
        on = self._fast_calls[key][0]
        if reply.error is not None:
            message = reply.error.message or "no reason given"
            self._fast_outcome(key, CallFailed("set_fast", FAST_REFUSED.format(state=_on_off(on), message=message)))
            return
        # The thread is on the tier that was written. Whether that is the faster tier is asked of the model in
        # force now: a model switch answered before this reply may offer another one, and then it is named.
        self._tier = self._fast_calls[key][2]
        self._fast = bool(self._fast_now())
        self._fast_seen = None  # the reply is the newer word
        self._fast_outcome(key, StateChanged(fast=self._fast))

    def _fast_outcome(self, key: object, event: ChatEvent) -> None:
        """The one outcome of the call `key`; nothing when it has had one. A call that failed or was given up on
        leaves the tier as Codex last reported it: one it notified while the call was unanswered, and that is not
        what abc shows, is one `StateChanged` after the `CallFailed`."""
        entry = self._fast_calls.pop(key, None)
        if entry is None or self._ended:
            return
        entry[1].cancel()
        self._emit(event)
        if self._fast_calls:
            return
        seen, self._fast_seen = self._fast_seen, None
        if isinstance(event, CallFailed) and seen is not None:
            self._tier = seen[0]
            if self._fast_now() != self._fast:
                self._fast = self._fast_now()
                self._emit(StateChanged(fast=self._fast))
        self._tell_other_tier()  # after the last call's outcome, however it ended: once per tier

    def _fast_choice(self) -> Choice | None:
        """The first tier the model list gives the model in force, in Codex's words; None when it lists none, the list
        does not have the model, or the route offers no tier."""
        if not self._offers_fast or not isinstance(self._model_list, dict):
            return None
        data = self._model_list.get("data")
        entry = next((m for m in data if isinstance(m, dict) and m.get("id") == self._model), None) if isinstance(
            data, list) else None
        tiers = entry.get("serviceTiers") if entry is not None else None
        first = next((t for t in tiers if isinstance(t, dict) and _str(t.get("id"))), None) if isinstance(
            tiers, list) else None
        if first is None:
            return None
        tier = str(first["id"])
        return Choice(tier, _str(first.get("name")) or tier, _str(first.get("description")) or "")

    def _take_tier(self, tier: Any) -> bool | None:
        """Takes in a `serviceTier` Codex reports (null and "default" are no tier) and says whether the faster tier
        is on with it (`_fast_now`)."""
        self._tier = tier if isinstance(tier, str) and tier not in ("", TIER_OFF) else None
        return self._fast_now()

    def _fast_now(self) -> bool | None:
        """Whether the faster tier is on: the thread is on the tier the model in force offers, or, when the model
        offers none, on the tier another model of the list offers (one left on from a model that did, which can
        still be turned off). Another tier of Codex's (a slower one set in its config) is not the faster tier: where
        a tier is offered it is named once (`_tell_other_tier`), and `/fast` never writes over it. None on a route
        that offers no tier."""
        if not self._offers_fast:
            return None
        choice = self._fast_choice()
        if choice is not None:
            return self._tier == choice.id
        return self._tier is not None and self._tier in self._fast_tiers()

    def _fast_tiers(self) -> set[str]:
        """The first tier of each model in the list: every tier `/fast` can have turned on."""
        data = self._model_list.get("data") if isinstance(self._model_list, dict) else None
        found: set[str] = set()
        for entry in data if isinstance(data, list) else ():
            tiers = entry.get("serviceTiers") if isinstance(entry, dict) else None
            first = next((t for t in tiers if isinstance(t, dict) and _str(t.get("id"))), None) if isinstance(
                tiers, list) else None
            if first is not None:
                found.add(str(first["id"]))
        return found

    def _tell_other_tier(self) -> None:
        """One line, once per tier, when the thread is on a tier that is not the one `/fast` switches here, or on
        one no model offers while the model in force offers none: it is not shown as fast, and the user would not
        otherwise know it is on."""
        if not (self._ready and self._offers_fast):
            return  # nothing can be said yet: `SessionReady` says it, and a tier reported before it is not told
        choice = self._fast_choice()
        if choice is not None:
            other = self._tier if self._tier != choice.id else None
        else:
            other = self._tier if self._tier is not None and self._tier not in self._fast_tiers() else None
        if other is not None and other != self._tier_told:
            self._emit(Notice(FAST_OTHER_TIER.format(tier=other, label=choice.label) if choice is not None
                              else FAST_OTHER_NONE.format(tier=other, model=self._model or "in use")))
        self._tier_told = other

    def _fast_follows_model(self) -> None:
        """A model switch was applied: when the tier the model in force offers is not the one the last `SessionReady`
        said, `SessionReady` goes again with it, and with whether the thread's tier is that one."""
        if self._ready and self._offers_fast and self._fast_choice() != self._fast_offered:
            self._send_ready()

    def _on_settings_updated(self, params: dict[str, Any]) -> None:
        """`thread/settings/updated` of the session's own thread, read for the tier in force alone: one that differs
        from what abc last reported is one `StateChanged`. While a `set_fast` is unanswered its reply is the outcome,
        so it is only kept (`_fast_seen`), for a call that ends with no reply; before `SessionReady` it is only
        taken in."""
        settings = params.get("threadSettings")
        if not self._offers_fast or not isinstance(settings, dict) or "serviceTier" not in settings:
            return
        tier = settings.get("serviceTier")
        if self._fast_calls:
            self._fast_seen = (tier if isinstance(tier, str) and tier not in ("", TIER_OFF) else None,)
            return
        on = self._take_tier(tier)
        if on != self._fast:
            self._fast = on
            if self._ready:
                self._emit(StateChanged(fast=on))
        self._tell_other_tier()

    def _fast_switched(self, switch: _SessionSwitch, facts: _ThreadFacts) -> None:
        """A switch of session is done: the tier is the new thread's, and each call of the old one still unanswered
        ends in one `CallFailed`, sent right after the new `SessionReady`; its reply is dropped."""
        self._fast = self._take_tier(facts.tier)
        self._fast_seen = self._tier_told = None
        calls, self._fast_calls = self._fast_calls, {}
        for on, timer, _ in calls.values():
            timer.cancel()
            switch.after.append(CallFailed("set_fast", FAST_LEFT.format(state=_on_off(on))))

    def _fast_ended(self) -> None:
        calls, self._fast_calls = self._fast_calls, {}
        for on, timer, _ in calls.values():
            timer.cancel()
            self._emit(CallFailed("set_fast", FAST_ENDED.format(state=_on_off(on))))

    # --- what Codex sends ---------------------------------------------------------------------

    async def _on_notification(self, method: str, params: Any) -> None:
        if self._ended:
            return
        if self._closing:
            self._bridge_line_while_closing(method, params)
            return
        params = params if isinstance(params, dict) else {}
        thread = params.get("threadId")
        if thread is not None and self._thread_id is not None and thread != self._thread_id:
            switch = self._session_switch
            if switch is not None and thread == switch.target and not switch.listening:
                return  # the session being opened, before its `thread/resume`: a line of an earlier subscription
            known = thread in self._children.children and thread != (switch.target if switch is not None else None)
            if switch is not None and not known and (switch.target is None or thread == switch.target):
                # Lines of the thread being switched to (its servers starting, its usage) come before the switch is
                # done; they are read once it is, and dropped if it is refused. A fresh thread's id is not known
                # until Codex's reply names it, so every other thread's lines are held meanwhile, and let go once it
                # does. The servers' states are held apart from the other lines (`_SessionSwitch.hold`).
                switch.hold(method, params)
                return
            if thread in self._left:
                return  # a thread the window has left: Codex still sends some of its lines, and none is read
        try:
            self._handle_line(method, params)
        except Exception as exc:  # one line this adapter cannot handle never stops the session
            self._notice(f"could not read a Codex {method} line: {type(exc).__name__}: {exc}", "adapter")
        await self._settle()

    def _handle_line(self, method: str, params: dict[str, Any]) -> None:
        # These two count from any thread: a sub-agent's request is shown, and so is its diff.
        if method == "serverRequest/resolved":
            self._on_resolved(params)
        elif method in {"item/started", "item/completed"}:
            self._track_file_change(method, params.get("item"))
        thread = params.get("threadId")
        if method == "turn/started" and self.trace is not None:
            self.trace.codex_turn(params)
        if method == "thread/tokenUsage/updated" and self.trace is not None:
            self.trace.codex_usage(params, main=thread is None or self._thread_id is None or thread == self._thread_id)
        if thread is None or self._thread_id is None or thread == self._thread_id:
            if method == "turn/started" and thread is not None:
                self._took_start()  # the turn a start written before this asked for
            self._dispatch(method, params)
        else:
            # A child thread: one of Codex's own sub-agents, whose work is its task's and never the conversation's
            # (see Sub-agents). Its usage never reaches the context meter.
            self._children.on_line(method, params)

    def _bridge_line_while_closing(self, method: str, params: Any) -> None:
        """While `close()` waits for the bridge to confirm its cancels, a bridge tool call's item line of the
        session's own thread still reaches the bridge tasks, so a job learned then (a run's receipt) is
        cancelled too. Nothing else is handled while closing."""
        if not self._bridge.closing or method not in {"item/started", "item/completed"} or not isinstance(params, dict):
            return
        thread = params.get("threadId")
        item = params.get("item")
        if thread is not None and self._thread_id is not None and thread != self._thread_id:
            return
        if isinstance(item, dict) and item.get("type") == "mcpToolCall" and item.get("server") == BRIDGE_SERVER:
            try:
                self._bridge.on_item(method, item, _str(params.get("turnId")))
            except Exception:  # noqa: BLE001 - nothing more is shown: the session is closing
                pass

    def _dispatch(self, method: str, params: dict[str, Any]) -> None:
        if method.startswith("item/") and self._outlived_line(method, params):
            return
        if method in DELTAS:
            event = delta_event(method, params)
            if event is not None:
                self._activity(event)
        elif method in {"item/started", "item/completed"}:
            item = params.get("item")
            if isinstance(item, dict):
                if item.get("type") == "userMessage" and self._review is None:
                    # The turn's own input, or a steered message reaching Codex (see Steering). In a review it is
                    # the prompt Codex wrote itself: no steer can be waiting, and it is not counted.
                    self._steers.user_message(_str(params.get("turnId")) or self._codex_turn, _str(item.get("id")))
                if self._review is not None and self._turn_id is not None and method == "item/completed":
                    self._review_item(item)
                self._track_command(method, item)
                self._track_plan(method, item)
                events = item_events(method, item)
                if item.get("type") in ("subAgentActivity", "collabAgentToolCall"):
                    # With or without a turn open: a sub-agent can outlive the turn that started it, and an item
                    # about one can come after its own turn has ended. Its owner is the abc turn its Codex turn ran in.
                    owner = self._turn_owners.get(_str(params.get("turnId")) or "", self._turn_id)
                    if item.get("type") == "subAgentActivity":
                        agent = self._children.on_main_item(method, item, owner)
                        named = [agent] if agent else []
                    else:
                        named = self._children.on_tool_call(method, item, owner)
                    # one of a session left and opened again, given work again: its lines are read from here
                    self._left.difference_update(named)
                    if events and not spawn_line_shown(self._spawn_lines, item):
                        events = []  # its step line came from the other shape of item already
                for event in events:
                    self._activity(event)
                if item.get("type") == "mcpToolCall" and item.get("server") == BRIDGE_SERVER:
                    # With or without a turn open: a waited run can complete after its turn has ended.
                    self._bridge.on_item(method, item, _str(params.get("turnId")), self._turn_id)
        elif method == "turn/started":
            turn = params.get("turn") if isinstance(params.get("turn"), dict) else {}
            self._learn_codex_turn(_str(turn.get("id")))
        elif method == "turn/completed":
            self._on_turn_completed(params)
        elif method == "error":
            error = params.get("error") if isinstance(params.get("error"), dict) else {}
            if params.get("willRetry") is True:
                self._notice(_str(error.get("message")) or "Codex hit an error and is retrying.", method)
            # A final error is said again by the `turn/completed` that follows, and drawn from TurnEnded.error.
        elif method == "warning":
            message = _str(params.get("message"))
            if message:
                self._notice(message, method)
        elif method == "thread/tokenUsage/updated":
            self._on_token_usage(params)
        elif method == "account/rateLimits/updated":
            limits = _limits(params)
            if limits:
                self._emit_usage(UsageUpdated(limits=limits))
        elif method == "mcpServer/startupStatus/updated":
            self._on_mcp_status(params)
        elif method == SETTINGS_UPDATED:
            self._on_settings_updated(params)

    async def _on_request(self, request_id: RequestId, method: str, params: Any) -> None:
        assert self._peer is not None
        params = params if isinstance(params, dict) else {}
        thread = params.get("threadId")
        if (thread is not None and thread != self._thread_id
                and (thread in self._left or self._session_switch is not None)):
            # A request of a thread the window has left, or of one while it switches (no turn runs on either): it
            # is refused at once and shown nowhere. Shown, it would pass for one of the session's sub-agents.
            await self._refuse_quietly(request_id, method, params)
            return
        if method == _QUESTION:
            await self._on_question(request_id, params)
            return
        kind = _approval_kind(method, params)
        if kind is not None:
            await self._on_approval(request_id, method, kind, params)
            return
        approval = method.endswith("/requestApproval")
        try:
            if approval:
                await self._peer.respond(request_id, {"decision": "decline"})
            else:
                await self._peer.respond_error(request_id, METHOD_NOT_FOUND, f"abc does not handle {method} yet.")
        except RpcClosed:
            return
        try:
            mine = params.get("threadId") == self._thread_id and self._thread_id is not None
            if mine and not (self._ended or self._closing):
                if approval:
                    what = _str(params.get("command")) or method.removesuffix("/requestApproval").rsplit("/", 1)[-1]
                    self._notice(DECLINED_NOTICE.format(what=unwrap_shell_command(what), method=method), method)
                else:
                    self._notice(UNHANDLED_NOTICE.format(method=method), method)
        except Exception:
            pass  # answered already: raising here would make the peer answer a second time

    async def _refuse_quietly(self, wire_id: RequestId, method: str, params: dict[str, Any]) -> None:
        """Answers a request with the refusal it would get with no turn open, and shows nothing."""
        assert self._peer is not None
        kind = "question" if method == _QUESTION else _approval_kind(method, params)
        try:
            if kind is not None:
                await self._peer.respond(wire_id, _refusal(kind))
            elif method.endswith("/requestApproval"):
                await self._peer.respond(wire_id, {"decision": "decline"})
            else:
                await self._peer.respond_error(wire_id, METHOD_NOT_FOUND, f"abc does not handle {method} yet.")
        except RpcClosed:
            pass

    async def _on_approval(self, wire_id: RequestId, method: str, kind: str, params: dict[str, Any]) -> None:
        """One of the three approvals: shown inside the open turn, or refused at once when no turn is open."""
        assert self._peer is not None
        thread = params.get("threadId")
        child = thread is not None and thread != self._thread_id
        if self._turn_id is None or self._thread_id is None or self._ended or self._closing:
            try:
                await self._peer.respond(wire_id, _refusal(kind))
            except RpcClosed:
                pass
            return
        request_id = json.dumps(wire_id)
        try:
            event = self._approval_event(request_id, kind, params, child)
        except Exception as exc:  # a request this adapter cannot read is refused, never left waiting
            try:
                await self._peer.respond(wire_id, _refusal(kind))
            except RpcClosed:
                return
            self._notice(f"could not read a Codex {method} request, so it was refused: {type(exc).__name__}: {exc}",
                         "adapter")
            return
        item_id = _str(params.get("itemId")) if kind == "command" and not child else None
        self._requests[request_id] = _Request(request_id, wire_id, method, kind, child, event.options, item_id=item_id)
        if item_id is not None:
            self._unanswered.add(item_id)
        self._emit(event)

    async def _on_question(self, wire_id: RequestId, params: dict[str, Any]) -> None:
        """Codex asks the user something (plan mode's `request_user_input` tool). Shown inside the open turn
        when it comes from the session's own thread with at least one question it can read. Any other is sent
        no answer at once (`{"answers": {}}`, the one reply other than a real answer that Codex was seen to take:
        the model reads it as no answer and the turn goes on) and is not shown: one with no turn open, one of
        Codex's own sub-agents (never captured, so no way of showing it is built), one with no question in it."""
        assert self._peer is not None
        thread = params.get("threadId")
        mine = thread is None or (self._thread_id is not None and thread == self._thread_id)
        questions = _questions(params.get("questions"))
        running = (self._turn_id is not None and self._plan_stage is None and self._thread_id is not None
                   and not (self._ended or self._closing))
        if not (mine and running and questions):
            try:
                await self._peer.respond(wire_id, _NO_ANSWER)
            except RpcClosed:
                return
            if running:
                who = "Codex" if mine else "One of Codex's sub-agents"
                why = "with nothing to answer" if mine else "that abc does not show"
                self._notice(f"{who} asked a question {why}; it was sent no answer.", _QUESTION)
            return
        request_id = json.dumps(wire_id)
        options = (ApprovalOption("allow", "Send the answers", "allow_once"),
                   ApprovalOption("deny", "Skip the question", "deny", "Codex is told there is no answer and goes on."))
        self._requests[request_id] = _Request(request_id, wire_id, _QUESTION, "question", False, options)
        self._emit(ApprovalRequested(
            request_id=request_id,
            kind="question",
            title="Codex has a question",
            options=options,
            questions=questions,
            can_edit_input=False,
            can_add_message=False,
            item_id=_str(params.get("itemId")),
        ))

    def _approval_event(self, request_id: str, kind: str, params: dict[str, Any], child: bool) -> ApprovalRequested:
        reason = _str(params.get("reason"))
        tool: str | None = None
        session_offered = True
        if kind == "command":
            command = _str(params.get("command")) or ""
            title = reason or "Run this command?"
            detail: str | None = unwrap_shell_command(command)
            tool_input: dict[str, Any] = {"command": command, "cwd": _str(params.get("cwd"))}
            session_text = "Do not ask again about this command."
        elif kind == "edit":
            changes = self._file_changes.get(_str(params.get("itemId")) or "", [])
            paths = [str(c["path"]) for c in changes]
            grant_root = _str(params.get("grantRoot"))
            title = reason or (f"Change {paths[0]}?" if len(paths) == 1 else f"Change {len(paths)} files?" if paths
                               else f"Allow writing under {grant_root}?" if grant_root else "Change files?")
            if len(changes) == 1:
                detail = _str(changes[0].get("diff"))
            else:
                detail = "\n\n".join(f"{c['path']}\n{_str(c.get('diff')) or ''}".rstrip() for c in changes) or None
            tool_input = {"changes": changes}
            if grant_root:
                tool_input["grantRoot"] = grant_root
            session_text = "Do not ask again about changes to these files."
        else:
            meta = params.get("_meta") if isinstance(params.get("_meta"), dict) else {}
            server = _str(params.get("serverName")) or ""
            name = _str(meta.get("tool_name")) or ""
            tool = f"{server}.{name}" if server else name
            tool_params = meta.get("tool_params")
            tool_input = tool_params if isinstance(tool_params, dict) else {}
            title = reason or _str(params.get("message")) or f"Allow the {server} MCP server to run tool {name!r}?"
            detail = json.dumps(tool_input, indent=2, ensure_ascii=False)
            persist = meta.get("persist")
            session_offered = "session" in persist if isinstance(persist, (list, str)) else False
            session_text = "Do not ask again about this tool."
        options = [ApprovalOption("allow", "Yes", "allow_once")]
        if session_offered:
            options.append(ApprovalOption("allow_session", "Yes, for this session", "allow_always",
                                          f"{session_text} {_SESSION_ONLY}",
                                          wording=f"Yes, and don't {session_text.removeprefix('Do not ').removesuffix('.')} in this session"))
        options.append(ApprovalOption("deny", "No", "deny"))
        options.append(ApprovalOption("stop", "No, and stop the turn", "other"))
        return ApprovalRequested(
            request_id=request_id,
            kind=kind,  # type: ignore[arg-type]
            title=(SUB_AGENT if child else "") + title,
            options=tuple(options),
            tool=tool,
            input=tool_input,
            detail=detail,
            can_edit_input=False,
            # No may carry a note, written as a steer into the session's own turn; a sub-agent's note would reach
            # the main model, not the sub-agent that asked, so a child's request takes none. Nor does one in a
            # review: a message written into a review turn was never recorded (see Commands).
            can_add_message=not child and self._review is None,
            item_id=_str(params.get("itemId")),
        )

    def _on_resolved(self, params: dict[str, Any]) -> None:
        """Codex closed a request itself. One still open on the screen is closed as cancelled; one already
        answered, or closed when its turn ended, is no longer known and the line is ignored."""
        wire_id = params.get("requestId")
        if wire_id is None:
            return
        request = self._requests.pop(json.dumps(wire_id), None)
        if request is not None and request.shown:
            request.shown = False
            self._emit(ApprovalClosed(request.request_id, "cancelled"))

    def _track_file_change(self, method: str, item: Any) -> None:
        if not isinstance(item, dict) or item.get("type") != "fileChange" or not item.get("id"):
            return
        item_id = str(item["id"])
        if method == "item/completed":
            self._file_changes.pop(item_id, None)
            return
        changes = [c for c in item.get("changes") or () if isinstance(c, dict) and c.get("path")]
        self._file_changes[item_id] = changes

    def _track_command(self, method: str, item: dict[str, Any]) -> None:
        """Keeps the open turn's commands from their start to their completion, for Stop."""
        if item.get("type") != "commandExecution" or not item.get("id"):
            return
        item_id = str(item["id"])
        if method == "item/completed":
            self._commands.pop(item_id, None)
            self._unanswered.discard(item_id)
        elif self._turn_id is not None:
            self._commands[item_id] = item

    def _review_item(self, item: dict[str, Any]) -> None:
        """A completed item of a review turn: the exit item's text is held, and shown before a message that is
        not the same text (see `ReviewText`); the message itself is shown as any message is."""
        assert self._review is not None
        itype = _str(item.get("type"))  # a list or an object here is an unknown kind, never a crash
        if itype == "exitedReviewMode":
            self._review.exited(_str(item.get("review")) or "", _str(item.get("id")))
        elif itype == "agentMessage":
            held = self._review.before_message(_str(item.get("text")) or "")
            if held is not None:
                self._activity(StreamEvent("notice", text=held[0], item_id=held[1],
                                           raw_type="item/completed:exitedReviewMode"))

    def _track_plan(self, method: str, item: dict[str, Any]) -> None:
        """Keeps the running Codex turn's last plan, for the plan approval at its end."""
        if method != "item/completed" or item.get("type") != "plan" or self._turn_id is None or self._plan_stage:
            return
        text = _str(item.get("text")) or ""
        if text.strip():
            self._plan_text, self._plan_item = text, _str(item.get("id"))

    def _outlived_line(self, method: str, params: dict[str, Any]) -> bool:
        """Whether an `item/*` line belongs to a command that outlived its turn. Codex sends such a command's
        output and `item/completed` with the old turn's id, between turns or in the middle of a later turn; it
        is never shown, since the screen closed its row when its turn ended. The id is forgotten at `item/completed`,
        the item's last line."""
        if not self._outlived:
            return False
        item = params.get("item")
        item_id = _str(item.get("id")) if isinstance(item, dict) else _str(params.get("itemId"))
        if item_id is None or item_id not in self._outlived:
            return False
        if method == "item/completed":
            self._outlived.discard(item_id)
        return True

    def _close_requests(self, *, turn_over: bool = False) -> None:
        """Closes on the screen every request still open, as cancelled. At the turn's end the requests are also
        forgotten, and a sub-agent's that nobody answered is refused on the wire: its thread may still wait."""
        for request in list(self._requests.values()):
            if request.shown:
                request.shown = False
                self._emit(ApprovalClosed(request.request_id, "cancelled"))
        if not turn_over:
            return
        for request in self._requests.values():
            if request.child:
                self._owed.append((request.wire_id, _refusal(request.kind)))
        self._requests.clear()
        self._file_changes.clear()

    async def _settle(self) -> None:
        """Writes the refusals owed since the last line, now that a handler can await."""
        owed, self._owed = self._owed, []
        for wire_id, result in owed:
            if self._peer is None or self._ended or self._closing:
                return
            try:
                await self._peer.respond(wire_id, result)
            except RpcClosed:
                return

    def _on_unreadable(self, text: str, why: str) -> None:
        if not (self._ended or self._closing):
            self._notice(f"unreadable line from Codex ({why}): {text[:300]}", "adapter")

    async def _on_exit(self, code: int | None, stderr_tail: str) -> None:
        if self._ended or self._closing:
            return
        error = f"Codex exited with code {code}" + (f": {stderr_tail}" if stderr_tail else "")
        if not self._ready:
            self._end("failed_to_start", code, error)
        elif self._turn_id is not None or code != 0:
            self._end("crashed", code, error)
        else:
            self._end("exited", code, None)

    # --- turns --------------------------------------------------------------------------------

    async def _on_turn_started(self, turn: str, reply: Reply, *, implementing: bool = False,
                               leave: int | None = None) -> None:
        if self._turn_id != turn or self._plan_stage is not None:
            return
        if reply.error is not None:
            message = reply.error.message or "Codex refused the turn."
            if not implementing:
                self._close_turn("failed", error=message)
            else:
                # The plan was not carried out, so a session that left plan for it goes back to plan, as when an
                # earlier call of the approval is refused. Its own StateChanged (or CallFailed) follows the turn's
                # end. Only while the approval's own leaving update is still the latest mode switch: a user who
                # switched out of plan while the approval was open, or chose a mode since, keeps that mode.
                self._close_turn("failed", error=f"Codex did not start carrying out the plan: {message}",
                                 usage=self._turn_tokens, duration_s=self._duration())
                if leave is not None and self._last_switch.get("mode") == leave:
                    try:
                        self._switch("set_mode", {"mode": PLAN})
                    except OrchestratorError:
                        pass  # the process is gone; `on_exit` ends the session
            await self._settle()
            return
        result = reply.result if isinstance(reply.result, dict) else {}
        codex_turn = result.get("turn") if isinstance(result.get("turn"), dict) else {}
        self._learn_codex_turn(_str(codex_turn.get("id")))

    def _learn_codex_turn(self, codex_turn: str | None) -> None:
        if self._turn_id is None or not codex_turn or self._codex_turn is not None or self._plan_stage is not None:
            return
        self._turn_taken = True
        self._codex_turn = codex_turn
        self._turn_owners[codex_turn] = self._turn_id
        self._send_interrupt()
        if not self._interrupt_wanted:
            self._steers.write_held(self._turn_id, codex_turn)  # sent while no Codex turn could take them

    def _send_interrupt(self) -> None:
        """Sends `turn/interrupt` once, as soon as it is wanted and Codex's turn id is known."""
        if not self._interrupt_wanted or self._interrupt_sent or self._codex_turn is None or self._peer is None:
            return
        self._interrupt_sent = True
        try:
            self._peer.request("turn/interrupt", {"threadId": self._thread_id, "turnId": self._codex_turn},
                               on_reply=lambda reply: None)
        except RpcClosed:
            pass  # `on_exit` ends the turn

    def _on_turn_completed(self, params: dict[str, Any]) -> None:
        turn = params.get("turn") if isinstance(params.get("turn"), dict) else {}
        self._bridge.turn_ended(_str(turn.get("id")), turn.get("status") == "interrupted")
        if self._turn_id is None or self._plan_stage is not None:
            return  # between the two Codex turns of an approved plan no Codex turn of this abc turn runs
        error = turn.get("error") if isinstance(turn.get("error"), dict) else {}
        message = _str(error.get("message"))
        status = _TURN_STATUS.get(str(turn.get("status")), "failed" if message else "completed")
        duration = turn.get("durationMs")
        if isinstance(duration, (int, float)):
            self._turn_ms = (self._turn_ms or 0) + duration
        if status == "completed" and self._plan_to_approve():
            # What was written into the planning turn and not taken cannot be taken now; a steer still held
            # waits for the Codex turn that carries the plan out.
            self._steers.codex_turn_over(self._turn_id, status)
            self._end_codex_turn()
            self._ask_plan()
            return
        # A stopped turn's commands get no `item/completed` before `turn/completed`: one that ran goes on as a
        # background terminal, one still waiting for its approval never runs. No result is made up for them:
        # the screen closes the rows a turn leaves open itself, as interrupted.
        left_running: dict[str, str] = {}
        reviewing = self._review is not None
        if status == "interrupted" and not reviewing:
            # Not for a review: Codex was seen to end a stopped review's running command itself and to list no
            # background terminal after, so nothing is sent for them (see Commands).
            left_running = {item_id: unwrap_shell_command(_str(item.get("command")) or "")
                            for item_id, item in self._commands.items() if item_id not in self._unanswered}
        if reviewing:
            assert self._review is not None
            held = self._review.at_end()
            if held is not None:
                # No message followed the exit item: its text is the review's reply when the review completed.
                self._activity(StreamEvent("message" if status == "completed" else "notice", text=held[0],
                                           item_id=held[1], raw_type="item/completed:exitedReviewMode"))
        abc_turn = self._turn_id
        self._close_turn(
            status,
            error=message if status == "failed" else None,
            usage=self._turn_tokens,
            duration_s=self._duration(),
            limited=status == "failed" and _refused_for_limit(error),
        )
        if status == "interrupted":
            # Stop cancels the bridge jobs the turn started; one Stop came too late for (the turn completed by
            # itself) cancels nothing, as it ends no command (see Bridge jobs). The same for Codex's own sub-agents the
            # turn started: each is stopped after the turn, in the order recorded (see Sub-agents).
            self._bridge.stop_turn(abc_turn)
            self._children.stop_turn(abc_turn)
        if left_running and STOP_ENDS_COMMANDS:
            self._end_commands(left_running)

    def _duration(self) -> float | None:
        return round(self._turn_ms / 1000, 3) if self._turn_ms is not None else None

    # --- plan approval ------------------------------------------------------------------------

    def _plan_to_approve(self) -> bool:
        """Whether the Codex turn that just completed asks for the plan approval: it was started in plan mode,
        plan is still the mode in force and the one last asked for, it produced a plan, and no Stop is pending."""
        return (self._codex_turn_planning and self._plan_text is not None and self._mode == PLAN
                and self._wanted.get("mode") == PLAN and not self._interrupt_wanted)

    def _ask_plan(self) -> None:
        """Opens the plan approval. The abc turn stays open; no Codex turn runs until it is answered."""
        assert self._turn_id is not None
        text, self._plan_text = self._plan_text or "", None
        request_id = f"plan:{self._turn_id}"  # never the JSON text of a wire id
        self._plan_stage = "asking"
        back = mode_after_plan(self._mode_before_plan)
        options = (
            ApprovalOption("allow", "Approve the plan", "allow_once",
                           f"Codex leaves plan mode for {back} and carries out the plan.",
                           wording=f"Yes, and carry the plan out in {back} mode"),
            ApprovalOption("deny", "Keep planning", "deny", "Codex stays in plan mode; say what to change.",
                           wording=PLAN_NO),
        )
        self._requests[request_id] = _Request(request_id, None, PREPARE_PLAN, "plan", False, options, plan=text)
        self._emit(ApprovalRequested(
            request_id=request_id,
            kind="plan",
            title="Approve the plan",
            options=options,
            input={"plan": text},
            detail=text,
            can_edit_input=False,  # Codex carries out its own plan whatever text `prepareApprovedPlan` is sent
            can_add_message=False,
            item_id=self._plan_item,
            heading=PLAN_HEADING,
            question=PLAN_QUESTION,
        ))

    def _approve_plan(self, text: str) -> None:
        """Yes, in three calls, each written on the reply to the one before: `thread/prepareApprovedPlan` with the
        plan, which answers with the prompt to carry it out (`_plan_prompt`); one `thread/settings/update` leaving
        plan for `mode_after_plan`; `turn/start` with that prompt. The second Codex turn belongs to the same abc
        turn.

        The mode the plan is carried out in is taken when yes is pressed, before any call is written (NVIDIA's route
        answers the first at once): the mode the user last asked for then (`_mode_asked`), a switch still unanswered
        included, or, when that is plan, the approval's own choice, `mode_after_plan`, read once the modes settle
        (a switch into plan still unanswered at yes moves the mode it leaves for). Nothing the user did not ask for
        when they approved replaces it. Once the prompt has come and no mode switch is unanswered or queued
        ("settling"), the mode Codex confirmed decides: a mode switch asked for after yes is a newer choice, and the
        plan is not carried out (`PLAN_NOT_STARTED`); with the user's mode taken at yes, Codex must have confirmed
        it, and no leaving update is written: refused (`PLAN_NOT_SWITCHED`) or never answered (`PLAN_NOT_SETTLED`,
        the line the plan's own bound gives), the plan is not carried out and the session stays in plan; with the
        approval's choice, still in plan, one leaving update is written for it. Its `turn/start` goes through the
        gate (`_gate`): it is written only when no newer mode switch is unanswered or queued and Codex confirmed that
        mode, after one update confirming it when the mode is not confirmed; otherwise the turn ends `failed` with
        one line and nothing is written.

        A refused call ends the turn `failed` with the session in plan, and so does a `prepareApprovedPlan` with no
        reply within the bound (`PREPARE` in `_holds`; a late reply is dropped). A Stop before `turn/start` is written
        ends the turn at once (see `interrupt`); each reply then finds the turn ended and goes no further, except
        that a leaving update already written is still applied when Codex confirms it, and its refusal is then one
        `CallFailed`. A message sent while that update is unanswered waits for it at the gate (see `send`)."""
        turn, peer = self._turn_id, self._peer
        assert turn is not None
        self._plan_stage = "preparing"
        leave: list[int] = []  # the leaving update's switch number, once written
        # The user's choice at yes, when it is not plan; else the approval's own, read once the modes settle.
        intended, latest_ask = self._mode_asked(), self._asked
        users = intended != PLAN
        # The user's switch still unanswered or queued at yes, by its number: the one the plan waits for. None when
        # there is none, or it has ended already (given up on before yes included).
        awaited: int | None = None
        if latest_ask is not None:
            number = latest_ask[0]
            if self._holds.held(MODE, number) or any(queued.number == number for queued in self._mode_queue):
                awaited = number

        def fail(message: str) -> None:
            self._close_turn("failed", error=message, usage=self._turn_tokens, duration_s=self._duration())

        def current(stage: str) -> bool:
            return not (self._ended or self._closing) and self._turn_id == turn and self._plan_stage == stage

        def unanswered() -> None:
            if current("preparing"):
                fail(PREPARE_UNANSWERED)

        def prepared(reply: Reply) -> None:
            if not self._holds.release(PREPARE, turn):
                return  # given up on: the turn has ended
            if not current("preparing"):
                return
            try:
                if reply.error is not None:
                    fail(f"Codex did not take the plan: {reply.error.message or 'no reason given'}")
                    return
                prompt = reply.result.get("prompt") if isinstance(reply.result, dict) else None
                if not isinstance(prompt, str) or not prompt.strip():
                    fail("Codex gave no prompt to carry out the plan.")
                    return
                self._plan_stage = "settling"
                if self._mode_pending():
                    # One bound for the whole wait, however many switches are queued (`SETTLE` in `_holds`).
                    self._holds.hold(SETTLE, turn, lambda: settle_expired(deadline))
                    deadline.append(self._holds.due(SETTLE, turn))
                self._when_modes_settle(lambda: settled(prompt), turn)
            except Exception as exc:  # the peer would swallow it and leave the turn open
                fail(f"Carrying out the plan failed: {type(exc).__name__}: {exc}")

        def not_settled() -> None:
            if current("settling"):
                fail(PLAN_NOT_SETTLED)

        def settle_expired(deadline: list[float | None]) -> None:
            if not current("settling"):
                return
            due = deadline[0] if deadline else None
            # A switch it waits for that is due by then too ends first, as on a coarse clock both can come due in one
            # tick and run in either order: its line comes before the plan's, which follows it (`_after_mode_switch`).
            if due is not None and any(at is not None and at <= due
                                       for at in (self._holds.due(MODE, number) for number in self._holds.keys(MODE))):
                self._settle_overdue = not_settled
                return
            not_settled()

        deadline: list[float | None] = []  # when the plan's bound passes (`SETTLE`), once it is held

        def settled(prompt: str) -> None:
            self._holds.release(SETTLE, turn)
            self._settle_overdue = None
            if not current("settling"):
                return
            if deadline and deadline[0] is not None and asyncio.get_running_loop().time() >= deadline[0]:
                # The bound had passed (a loop that wakes late can read a reply before it runs the timer): the plan
                # is not carried out, as when the timer runs first.
                fail(PLAN_NOT_SETTLED)
                return
            try:
                if self._asked != latest_ask:
                    fail(PLAN_NOT_STARTED)  # a switch asked for after yes: a newer choice than the one approved
                    return
                # The switch the plan was to be carried out in was never answered: given up on at its own bound,
                # which can come a moment before the plan's or after it, so the line is the plan's bound's either way.
                unanswered = awaited is not None and awaited == self._mode_given_up
                if self._mode != PLAN:
                    if unanswered:
                        fail(PLAN_NOT_SETTLED)  # an earlier switch left plan, and the one asked for last never came
                        return
                    if not users or self._mode != intended:
                        fail(PLAN_NOT_STARTED)  # yes was in plan, and the session is no longer in it
                        return
                    implement(prompt, intended)  # the user left plan for it, and Codex confirmed it
                    return
                if users:
                    # The user's switch out of plan did not go through: refused, the line names the switch.
                    fail(PLAN_NOT_SETTLED if unanswered else PLAN_NOT_SWITCHED.format(mode=intended))
                    return
                self._plan_stage = "leaving"
                chosen = mode_after_plan(self._mode_before_plan)  # the plan entered last, as Codex confirmed it
                leave.append(self._switch("set_mode", {"mode": chosen}, then=lambda error: left(prompt, chosen, error)))
            except Exception as exc:
                fail(f"Carrying out the plan failed: {type(exc).__name__}: {exc}")

        def left(prompt: str, chosen: str, error: str | None) -> None:
            if not current("leaving"):
                if error is not None and not (self._ended or self._closing):
                    # Stopped while leaving: the turn has ended, so the refusal is said on its own.
                    self._emit(CallFailed("set_mode", LEAVE_REFUSED.format(message=error)))
                return
            if error is not None:
                fail(LEAVE_REFUSED.format(message=error))
                return
            try:
                implement(prompt, chosen, leave=leave[0])
            except Exception as exc:
                fail(f"Carrying out the plan failed: {type(exc).__name__}: {exc}")

        def implement(prompt: str, chosen: str, *, leave: int | None = None) -> None:
            def start() -> None:
                assert self._peer is not None
                self._start_codex_turn(self._peer, turn, [{"type": "text", "text": prompt}], implementing=True,
                                       leave=leave)

            self._plan_stage = None
            self._gate(turn, chosen, start, plan=True)

        # Held before the call: a route built on this one may answer it at once (`_plan_prompt`).
        self._holds.hold(PREPARE, turn, unanswered)
        try:
            if peer is None:
                raise RpcClosed("Codex is not running.")
            self._plan_prompt(peer, text, prepared)
        except RpcClosed:
            pass  # `on_exit` ends the turn and the session

    def _plan_prompt(self, peer: RpcPeer, plan: str, on_reply: Callable[[Reply], None]) -> None:
        """Gets the prompt that carries out an approved plan: `thread/prepareApprovedPlan` with the plan's
        Markdown, whose reply goes to `on_reply` (a result holding `prompt`, or an error). A route built on this
        one may call `on_reply` at once instead; it checks the approval's stage either way."""
        peer.request(PREPARE_PLAN, {"threadId": self._thread_id, "markdown": plan}, on_reply=on_reply)

    def _end_commands(self, commands: dict[str, str]) -> None:
        """Asks Codex for the thread's background terminals and ends those of `commands` (item id: command
        line), the stopped turn's commands that may have run. Nothing else the list names is touched. Neither
        call is awaited, so a turn can start while they are in flight; a failure is one `CallFailed`."""
        thread, peer = self._thread_id, self._peer
        if thread is None or peer is None:
            return

        def listed(reply: Reply) -> None:
            if self._ended or self._closing:
                return
            data = reply.result.get("data") if isinstance(reply.result, dict) else None
            if reply.error is not None or not isinstance(data, list):
                why = reply.error.message if reply.error is not None else "its reply had no list"
                self._stop_failed(f"Codex could not list the commands the stopped turn left running, so they may "
                                  f"still be running: {why}")
                return
            for terminal in data:
                if not isinstance(terminal, dict):
                    continue
                item_id = _str(terminal.get("itemId"))
                text = commands.pop(item_id, None) if item_id is not None else None
                if text is None:
                    continue  # not one of the stopped turn's commands
                if item_id not in self._outlived:
                    continue  # it has ended by itself since the turn was stopped
                process = terminal.get("processId")
                if process is None:
                    self._stop_failed(f"Codex listed the command the stopped turn left running with no process to "
                                      f"stop, so it may still be running: {text}")
                    continue
                self._terminate(thread, item_id, process, text)

        try:
            peer.request("thread/backgroundTerminals/list", {"threadId": thread}, on_reply=listed)
        except RpcClosed:
            pass  # the process is gone, and its commands with it

    def _terminate(self, thread: str, item_id: str, process: Any, text: str) -> None:
        def done(reply: Reply) -> None:
            if self._ended or self._closing:
                return
            if reply.error is None and isinstance(reply.result, dict) and reply.result.get("terminated") is True:
                return
            if item_id not in self._outlived:
                return  # it ended by itself in the meantime, which is what Stop wanted
            why = reply.error.message if reply.error is not None else "Codex said it was not stopped"
            self._stop_failed(f"Codex could not stop a command the stopped turn left running ({text}): {why}")

        assert self._peer is not None
        try:
            self._peer.request("thread/backgroundTerminals/terminate", {"threadId": thread, "processId": process},
                               on_reply=done)
        except RpcClosed:
            pass

    def _stop_failed(self, message: str) -> None:
        self._emit(CallFailed("interrupt", message))

    def _close_turn(self, status: str, *, error: str | None = None, usage: dict[str, int] | None = None,
                    duration_s: float | None = None, limited: bool = False) -> None:
        if self._turn_id is None:
            return
        self._stopped_turn = self._turn_id if status == "interrupted" else None
        if self._gated is not None and self._gated.turn == self._turn_id:
            self._holds.release(TURN, self._gated.turn)  # held at the gate: nothing is written for it now
            self._gated = None
        # An approved plan waiting for the modes to settle: its wait ends with its turn (Stop, close, the bound).
        self._holds.release(SETTLE, self._turn_id)
        self._settle_overdue = None
        self._when_settled = [(turn, then) for turn, then in self._when_settled if turn != self._turn_id]
        self._end_codex_turn()  # contract rule 6: ApprovalClosed before TurnEnded, the plan approval's too
        self._steers.turn_over(self._turn_id, status)  # contract rule 10: what was sent into it, before TurnEnded
        turn, self._turn_id = self._turn_id, None
        self._compacting = False
        self._review = None
        self._plan_stage = None
        self._plan_text = self._plan_item = None
        self._codex_turn_planning = False
        self._turn_ms = None
        self._emit(TurnEnded(turn, status, error, usage, duration_s,  # type: ignore[arg-type]
                             taken=self._turn_taken, limited=limited))

    def _end_codex_turn(self) -> None:
        """What belongs to one Codex turn, reset at its end, whether or not the abc turn ends with it: its open
        requests (closed, a sub-agent's refused), Codex's turn id, the interrupt flags, and the commands kept for
        Stop. The abc turn's own state (its id, token counts, summed duration, the plan approval's stage) is
        reset by `_close_turn` alone."""
        self._close_requests(turn_over=True)
        self._codex_turn = None
        self._interrupt_wanted = self._interrupt_sent = False
        self._outlived.update(self._commands)  # whatever they still send belongs to no turn
        self._commands.clear()
        self._unanswered.clear()

    def _image_path(self, attachment: ImageAttachment) -> str:
        if attachment.path:
            return attachment.path
        if attachment.data is None:
            raise OrchestratorError("An image attachment needs a path or data.")
        suffix = _IMAGE_SUFFIX.get(attachment.media_type.lower(), ".png")
        fd, name = tempfile.mkstemp(prefix="abc-image-", suffix=suffix)
        path = Path(name)
        self._temp_files.append(path)
        with os.fdopen(fd, "wb") as handle:
            handle.write(attachment.data)
        return str(path)

    # --- usage and servers --------------------------------------------------------------------

    def _on_token_usage(self, params: dict[str, Any]) -> None:
        usage = params.get("tokenUsage") if isinstance(params.get("tokenUsage"), dict) else {}
        last = _counts(usage.get("last"))
        if last is None:
            return
        self._context_used = last.get("totalTokens", self._context_used)
        self._context_size = _int(usage.get("modelContextWindow")) or self._context_size
        tokens = last
        if self._turn_id is not None:
            # Codex counts each model request (`last`) and the thread so far (`total`). A turn of several requests
            # is the thread's count now less what it was before the turn's first request.
            total = _counts(usage.get("total"))
            if total is not None:
                if self._turn_base is None:
                    self._turn_base = {key: value - last.get(key, 0) for key, value in total.items()}
                tokens = {key: max(0, value - self._turn_base.get(key, 0)) for key, value in total.items()}
            self._turn_tokens = last  # `TurnEnded.usage` stays what it was: the counts of the turn's last request
        self._emit_usage(UsageUpdated(context_used=self._context_used, context_size=self._context_size,
                                      tokens=tokens))

    def _on_rate_limits_read(self, reply: Reply) -> None:
        if self._ended or self._closing:
            return
        limits = _limits(reply.result) if reply.error is None else ()
        if not limits and self._context_used is None and self._context_size is None:
            return
        self._emit_usage(UsageUpdated(context_used=self._context_used, context_size=self._context_size, limits=limits))

    def _point_results(self) -> None:
        """The thread the window shows changed: the server's pointer follows its id, and the hook's note names
        `recall` once Codex reports the server ready for it."""
        if self._launch_files is None:
            return
        self.results_session = self._thread_id if tools_launch.is_results_id(self._thread_id) else None
        try:
            self._launch_files.mark_recall(False)  # first, on its own: the notes name the file until all is done
        except OSError:
            pass
        try:
            self._launch_files.point(self.results_session)
        except OSError as exc:
            # The server then reads no session, or, when even emptying the old pointer failed, maybe the earlier one;
            # the notes keep naming the file (the flag stays off), and one line says which.
            stale = isinstance(exc, tools_launch.PointerStale)
            line = Notice(tools_policy.POINTER_NOT_WRITTEN.format(
                why=type(exc).__name__, then=tools_policy.POINTER_STALE if stale else tools_policy.POINTER_BLANKED),
                always=True)
            if self._ready:
                self._emit(line)
            else:
                self._after_ready.append(line)
            return
        try:
            self._launch_files.mark_recall(self._tools_entry is not None
                                           and self._tools_ready.get(self._thread_id or "", False))
        except OSError:
            pass

    def _on_mcp_status(self, params: dict[str, Any]) -> None:
        name = _str(params.get("name"))
        if not name:
            return
        if name == tools_launch.SERVER and self._launch_files is not None:
            thread = _str(params.get("threadId")) or self._thread_id or ""
            self._tools_ready[thread] = params.get("status") == "ready"
            if thread == self._thread_id:
                self._point_results()
        self._mcp[name] = _str(params.get("status")) or ""
        if not self._ready:
            return  # the first SessionReady carries what is known by then
        servers = self._mcp_servers()
        if servers != self._mcp_sent and not any(s.status == "starting" for s in servers):
            self._send_ready()

    # --- the end ------------------------------------------------------------------------------

    async def _shutdown(self, reason: str, error: str | None) -> None:
        if self._launch_files is not None:
            files, self._launch_files = self._launch_files, None
            files.remove()
        if self._ended:
            await self._wait_bridges()
            if self._peer is not None:
                await self._peer.close()
            return
        self._closing = True
        if reason == "closed":
            self._close_turn("interrupted")
            if self._ready and self._peer is not None and self._peer.running:
                # Killing Codex would leave a running job's row in the bridge's database `running` for ever: the
                # bridge cancels it first. The replies are the bridge's, so they are read while `_closing` is set.
                await self._bridge.cancel_all(self._close_cancel)
        self._bridge.shut()
        await self._wait_bridges()
        if self._peer is not None:
            await self._peer.close()
        code = self._peer.returncode if self._peer is not None and reason == "closed" else None
        self._end(reason, code, error)

    async def _wait_bridges(self) -> None:
        """Awaits the bridge tasks' watchers: the session's, and those of the sessions the window left."""
        for bridge in [*self._old_bridges, self._bridge]:
            await bridge.wait_shut()

    def _end(self, reason: str, code: int | None, error: str | None) -> None:
        if self._ended:
            return
        if self._turn_id is not None:
            self._close_turn("interrupted" if reason == "closed" else "failed", error=error)
        self._steers.session_over()  # nothing waits past SessionEnded (none should be left by now)
        self._holds.clear()
        # Each switch of a setting the user asked for that is unanswered, or waits its turn, ends in one `CallFailed`
        # before `SessionEnded` (contract rule 8); abc's own updates (the gate's, an approved plan's) end with the turn.
        switch, self._session_switch = self._session_switch, None
        if switch is not None:
            self._emit(CallFailed(switch.call, SESSION_SWITCH_ENDED))  # accepted, and not done: one outcome (rule 8)
        lists, self._lists = self._lists, {}
        for _ in lists:
            self._emit(CallFailed("list_sessions", LIST_ENDED))
        renames, self._renames = self._renames, {}
        for _ in renames:
            self._emit(CallFailed("run_command", RENAME_ENDED))
        if self._limits_read is not None:
            self._limits_outcome(self._limits_read, CallFailed("read_limits", LIMITS_ENDED))  # contract rule 15
        self._fast_ended()  # each `set_fast` unanswered: its CallFailed (contract rule 17)
        self._late_renames.clear()
        self._changes.end()  # an MCP call on its way: its CallFailed (contract rule 16)
        owed, self._owed_switches = self._owed_switches, {}
        for number in sorted(owed):
            call, changes = owed[number]
            asked = " and ".join(f"the {name} to {value}" for name, value in changes.items())
            self._emit(CallFailed(call, SWITCH_ENDED.format(asked=asked)))
        self._mode_queue.clear()  # the switches not yet written end with the session
        self._close_requests(turn_over=True)
        # A task still running is left as it is, as the Claude route leaves its tasks when its process dies; its
        # log is no longer followed. So is a sub-agent's row: closing Codex ends its work (see Sub-agents).
        self._bridge.shut()
        self._children.shut()
        self._owed.clear()  # the process is gone or going: nothing more is written
        self._held.clear()
        self._after_ready.clear()
        self._session_switch = None  # a switch on its way ends with the session (contract rule 13)
        self._queue.put_nowait(SessionEnded(reason, code, error))
        self._ended = True
        for path in self._temp_files:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        self._temp_files.clear()

    # --- events -------------------------------------------------------------------------------

    def _require_running(self) -> RpcPeer:
        if self._peer is None or self._ended or self._closing or not self._peer.running:
            raise OrchestratorError("The Codex session is not running.")
        return self._peer

    def _emit(self, event: ChatEvent) -> None:
        if not self._ended:
            self._queue.put_nowait(event)

    def _emit_usage(self, event: UsageUpdated) -> None:
        """Usage may come at any time, but never before `SessionReady`: until then it is held."""
        if self._ready:
            self._emit(event)
        else:
            self._held.append(event)

    def _activity(self, event: StreamEvent) -> None:
        if self._turn_id is not None:
            self._emit(Activity(event))

    def _notice(self, text: str, raw_type: str) -> None:
        self._activity(StreamEvent("notice", text=text, raw_type=raw_type))


# --- helpers ------------------------------------------------------------------------------------


def _hiding_config(log: Callable[[str, Any], None]) -> Callable[[str, Any], None]:
    """The wire log, given copies without the values a change may hold: a `config/read` reply's `result` (every
    server's entry, the owner's developer instructions), a thread opened with `developerInstructions` (the owner's,
    with abc's line) and a `config/value/write`'s `params.value` become `WIRE_HIDDEN`, and an error reply to either,
    or to the reload that follows a change, keeps its code only. The message itself is never changed. Request ids are matched to their method as they are
    written."""
    asked: dict[Any, str] = {}

    def logged(direction: str, msg: Any) -> None:
        if isinstance(msg, dict):
            method = msg.get("method")
            params = msg.get("params")
            if (direction == "out" and method in ("thread/start", "thread/resume") and isinstance(params, dict)
                    and "developerInstructions" in params):
                msg = {**msg, "params": {**params, "developerInstructions": WIRE_HIDDEN}}
            if direction == "out" and method in (CONFIG_READ, CONFIG_WRITE, MCP_RELOAD) and "id" in msg:
                asked[msg["id"]] = method
                if method == CONFIG_WRITE and isinstance(msg.get("params"), dict):
                    msg = {**msg, "params": {**msg["params"], "value": WIRE_HIDDEN}}
            elif direction == "in" and method is None and msg.get("id") in asked:
                if asked.pop(msg["id"]) == CONFIG_READ and "result" in msg:
                    msg = {**msg, "result": WIRE_HIDDEN}
                elif isinstance(msg.get("error"), dict):  # its code only: the message and the data may echo values
                    msg = {**msg, "error": {"code": msg["error"].get("code"), "message": WIRE_HIDDEN}}
        log(direction, msg)

    return logged


def codex_entry(change: McpChange) -> dict[str, Any]:
    """The `mcp_servers.<name>` entry Codex writes for an added server: a stdio server's `command`, `args` and `env`
    (left out when empty), or an HTTP server's `url` and `http_headers` (left out when empty)."""
    if change.url:
        entry: dict[str, Any] = {"url": change.url}
        if change.headers:
            entry["http_headers"] = dict(change.headers)
        return entry
    entry = {"command": change.command, "args": list(change.args)}
    if change.env:
        entry["env"] = dict(change.env)
    return entry


def _own_instructions(result: Any) -> str | None:
    """The owner's own `developer_instructions` from a `config/read` reply's effective `config`: "" when none is set,
    None when the reply cannot be read."""
    config = result.get("config") if isinstance(result, dict) else None
    if not isinstance(config, dict):
        return None
    text = config.get("developer_instructions")
    if text is None:
        return ""
    return text if isinstance(text, str) else None


def _own_names(result: Any) -> tuple[str, ...] | None:
    """The MCP servers of a `config/read` reply's effective `config`; None when the reply cannot be read."""
    config = result.get("config") if isinstance(result, dict) else None
    servers = config.get("mcp_servers") if isinstance(config, dict) else None
    if not isinstance(config, dict) or servers is not None and not isinstance(servers, dict):
        return None
    return tuple(servers or ())


def _user_layer(result: Any) -> tuple[str | None, str | None, set[str]]:
    """From a `config/read` reply with its layers: the user layer's file, its version and the names of its
    `mcp_servers`. (None, None, empty) when Codex names no user layer."""
    layers = result.get("layers") if isinstance(result, dict) else None
    for layer in layers if isinstance(layers, list) else []:
        name = layer.get("name") if isinstance(layer, dict) else None
        if isinstance(name, dict) and name.get("type") == "user":
            config = layer.get("config") if isinstance(layer.get("config"), dict) else {}
            servers = config.get("mcp_servers") if isinstance(config.get("mcp_servers"), dict) else {}
            return _str(name.get("file")), _str(layer.get("version")), {str(key) for key in servers}
    return None, None, set()


def _approval_kind(method: str, params: dict[str, Any]) -> str | None:
    """The kind of one of the three approvals that are shown (`command`, `edit`, `mcp`); None for any other."""
    if method == _COMMAND_APPROVAL:
        return "command"
    if method == _FILE_APPROVAL:
        return "edit"
    if method == _ELICITATION:
        meta = params.get("_meta")
        if isinstance(meta, dict) and meta.get("codex_approval_kind") == "mcp_tool_call":
            return "mcp"
    return None


def _answer(kind: str, option_id: str) -> dict[str, Any]:
    """What one option sends. Never a rule Codex would save for good: no exec-policy or network amendment,
    no `persist: "always"`."""
    if kind != "mcp":
        return {"decision": _DECISION[option_id]}
    if option_id == "allow":
        return {"action": "accept", "content": {}}
    if option_id == "allow_session":
        return {"action": "accept", "content": {}, "_meta": {"persist": "session"}}
    return {"action": "decline"}  # "deny", and "stop" before the turn is interrupted


def _refusal(kind: str) -> dict[str, Any]:
    return _NO_ANSWER if kind == "question" else _answer(kind, "deny")


def same_folder(a: str, b: str) -> bool:
    """Whether two folder paths name the same folder, compared the way the system compares paths: on Windows
    without regard to case and with either slash (Codex lists a folder written either way under one name)."""
    return os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(b))


def _collaboration_mode(mode: str, model: str | None, effort: str | None) -> dict[str, Any]:
    """`thread/settings/update`'s `collaborationMode` for `mode`, carrying `model` and `effort` (see
    `CodexOrchestrator._collaboration`)."""
    return {"mode": MODES[mode].collaboration,
            "settings": {"model": model, "reasoning_effort": effort, "developer_instructions": None}}


def _session_info(entry: Any, current: str | None) -> SessionInfo | None:
    """One `thread/list` entry as the screen's picker shows it. When it was last used is `recencyAt` (seconds; the
    list's `updatedAt` also moves when a session is only renamed), else `updatedAt`. `originator` names the client
    that made the session: `abc` for abc's own."""
    if not isinstance(entry, dict) or not _str(entry.get("id")):
        return None
    used = next((value for value in (entry.get("recencyAt"), entry.get("updatedAt"))
                 if isinstance(value, (int, float)) and not isinstance(value, bool)), None)
    session_id = str(entry["id"])
    return SessionInfo(session_id=session_id, name=_str(entry.get("name")) or None,
                       preview=_str(entry.get("preview")) or "", used_at=float(used) if used is not None else None,
                       made_by=_str(entry.get("originator")) or None, current=session_id == current)


def _thread_cwd(result: Any) -> str | None:
    """The folder a `thread/read` reply says the thread was last used in."""
    thread = result.get("thread") if isinstance(result, dict) else None
    return _str(thread.get("cwd")) or None if isinstance(thread, dict) else None


def _open_refusal(method: str, thread_id: str | None, message: str, *, in_window: bool = False) -> str:
    """The line a refused `thread/start` or `thread/resume` ends the start with, or, `in_window`, the line a switch
    in an open window is refused with: the same `RESUME_REFUSALS` lines, except that the other-window one says
    to try again and not to start abc again (`HELD_IN_WINDOW`), and for a refused fresh session a line that
    says so."""
    if method != "thread/resume":
        if in_window:
            return NEW_SESSION_REFUSED.format(message=message or "no reason given")
        return f"Codex refused {method}: {message}"
    for words, line in RESUME_REFUSALS:
        if words in message:
            return (HELD_IN_WINDOW if in_window and words == HELD_ELSEWHERE else line).format(id=thread_id)
    return RESUME_REFUSED.format(id=thread_id, message=message or "no reason given")


def _question_answer(option_id: str, answers: Mapping[str, Sequence[str]] | None) -> dict[str, Any]:
    """The reply to a question: the answers given, each a list of labels or typed text, keyed by question id;
    no answer at all for the deny option or when none were given."""
    if option_id == "deny" or not answers:
        return {"answers": {}}
    return {"answers": {str(qid): {"answers": [str(value) for value in values]} for qid, values in answers.items()}}


def _questions(raw: Any) -> tuple[Question, ...]:
    """The questions of an `item/tool/requestUserInput` request that can be shown: each needs an id and a text.
    A question takes typed text of the user's own only when Codex says so (`isOther`)."""
    found: list[Question] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict) or not _str(item.get("id")) or not _str(item.get("question")):
            continue
        options = tuple(
            QuestionOption(str(o["label"]), _str(o.get("description")) or "")
            for o in (item.get("options") if isinstance(item.get("options"), list) else [])
            if isinstance(o, dict) and o.get("label")
        )
        found.append(Question(id=str(item["id"]), text=str(item["question"]), header=_str(item.get("header")) or "",
                              options=options, multi_select=False, allow_text=item.get("isOther") is True))
    return tuple(found)


async def _maybe(value: Any) -> None:
    if asyncio.iscoroutine(value) or isinstance(value, asyncio.Future):
        await value


def _on_off(on: bool) -> str:
    return "on" if on else "off"


def _str(value: Any) -> str | None:
    if value is None:
        return None
    return value if isinstance(value, str) else str(value)


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _counts(raw: Any) -> dict[str, int] | None:
    if not isinstance(raw, dict):
        return None
    out = {str(k): v for k, v in raw.items() if isinstance(v, int) and not isinstance(v, bool)}
    return out or None


def _joined(parts: Any) -> str:
    """The text of a reasoning item's `summary` or `content`: its pieces, separated by blank lines."""
    if isinstance(parts, str):
        return parts.strip()
    texts = []
    for part in parts if isinstance(parts, list) else []:
        text = part if isinstance(part, str) else part.get("text") if isinstance(part, dict) else None
        if isinstance(text, str) and text.strip():
            texts.append(text.strip())
    return "\n\n".join(texts)


def _mcp_output(item: dict[str, Any]) -> str | None:
    error = item.get("error")
    if isinstance(error, dict) and error.get("message"):
        return str(error["message"])
    if isinstance(error, str) and error:
        return error
    result = item.get("result")
    content = result.get("content") if isinstance(result, dict) else None
    if isinstance(content, list):
        texts = [c["text"] for c in content if isinstance(c, dict) and isinstance(c.get("text"), str)]
        if texts:
            return "\n".join(texts)
    return None


def offered_models(model_list: Any) -> tuple[ModelChoice, ...]:
    """The models of a `model/list` reply that are not hidden."""
    data = model_list.get("data") if isinstance(model_list, dict) else None
    return tuple(_model_choice(m) for m in data if isinstance(m, dict) and m.get("id") and not m.get(
        "hidden")) if isinstance(data, list) else ()


def _model_choice(raw: dict[str, Any]) -> ModelChoice:
    efforts = tuple(
        str(e["reasoningEffort"]) for e in raw.get("supportedReasoningEfforts") or ()
        if isinstance(e, dict) and e.get("reasoningEffort")
    )
    return ModelChoice(
        id=str(raw["id"]),
        label=str(raw.get("displayName") or raw["id"]),
        description=str(raw.get("description") or ""),
        efforts=efforts,
        default_effort=_str(raw.get("defaultReasoningEffort")),
    )


def _refused_for_limit(error: dict[str, Any]) -> bool:
    """Whether a turn's error is the plan's usage limit: Codex names it so, and a provider reached with a key (NVIDIA,
    OpenRouter) says 429 or "rate-limited" in the text."""
    from agent_bridge.backends.keyed import RATE_LIMITED
    from agent_bridge.runners import is_quota_error

    said = _str(error.get("message")) or ""
    return error.get("codexErrorInfo") == "usageLimitExceeded" or is_quota_error(said) or bool(RATE_LIMITED.search(said))


def _labelled_limits(result: Any) -> tuple[RateLimit, ...]:
    """The windows of an `account/rateLimits/read` reply for `/usage`, each labelled by the length Codex reports for
    it (`windowDurationMins`: "5-hour window", "Week", else that length in its own unit), never by the nearest
    window abc knows. The reply's other limits (`rateLimitsByLimitId`, any id but the main one's) follow, named and
    labelled with the limit's own name."""
    if not isinstance(result, dict):
        return ()
    main = result.get("rateLimits") if isinstance(result.get("rateLimits"), dict) else {}
    parts: list[tuple[str | None, dict[str, Any]]] = [(None, main)]
    others = result.get("rateLimitsByLimitId")
    for key, bucket in others.items() if isinstance(others, dict) else ():
        if isinstance(bucket, dict) and bucket != main and (_str(bucket.get("limitId")) or key) != main.get("limitId"):
            parts.append((_str(bucket.get("limitName")) or _str(bucket.get("limitId")) or str(key), bucket))
    from agent_bridge.backends.codex import parse_codex_rate_limits

    out: list[RateLimit] = []
    for owner, bucket in parts:
        reading = parse_codex_rate_limits({"rateLimits": bucket})
        for window in reading.get("windows") or () if reading.get("status") == "ok" else ():
            slot = bucket.get(window.get("slot"))
            label = _length_label(slot.get("windowDurationMins") if isinstance(slot, dict) else None)
            name = str(window.get("window"))
            if owner is not None:
                name, label = f"{owner}:{name}", f"{owner}: {label}" if label else owner
            out.append(RateLimit(name=name, used_percent=window.get("used_percent"),
                                 resets_at=_str(window.get("reset_time")), label=label))
    return tuple(out)


def _length_label(mins: Any) -> str | None:
    """A window's label from its length in minutes as Codex reports it; None when it reports none."""
    if isinstance(mins, bool) or not isinstance(mins, (int, float)) or not math.isfinite(mins) or mins <= 0:
        return None
    whole = int(mins)
    if whole in LIMIT_LABELS:
        return LIMIT_LABELS[whole]
    for unit, word in ((1440, "day"), (60, "hour")):
        if whole % unit == 0:
            return f"{whole // unit}-{word} window"
    return f"{whole}-minute window"


def _limits(result: Any) -> tuple[RateLimit, ...]:
    """The rate-limit windows of an `account/rateLimits/*` payload; none for a provider with an API key."""
    if not isinstance(result, dict):
        return ()
    from agent_bridge.backends.codex import parse_codex_rate_limits

    reading = parse_codex_rate_limits(result)
    windows = reading.get("windows") if reading.get("status") == "ok" else None
    return tuple(
        RateLimit(name=str(w.get("window")), used_percent=w.get("used_percent"), resets_at=_str(w.get("reset_time")))
        for w in windows or () if isinstance(w, dict)
    )

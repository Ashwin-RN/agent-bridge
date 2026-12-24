"""agy as a chat orchestrator: one `agy acp` process kept running for the whole session, over the Agent Client
Protocol (ACP).

    abc --orchestrator agy

The route, as recorded against agy 1.5.26 (the sanitised recordings are in `tests/fixtures/chat/agy/`):

    agy acp --disable-telemetry [--dangerously-skip-permissions] [agy_args ...] [extra args]

Both flags are agy's own. JSON-RPC 2.0 goes both ways, one object per line, with `"jsonrpc": "2.0"` on every line
(`rpc.RpcPeer` with `jsonrpc_field`).

Start-up. agy is started and its session asked for at once; nothing else is looked up or awaited first, but the
bridge's jobs: `--resume` reads them before agy is started and again right before the load, and `--continue` once
its list is answered (see Sessions):

1. request `initialize` with `protocolVersion` 1, `clientCapabilities` with `fs.readTextFile`, `fs.writeTextFile`
   and `terminal` all false (so agy runs its own tools and asks abc for no file or terminal), and `clientInfo`
   naming abc. The reply carries `protocolVersion` 1, `agentCapabilities` and `agentInfo.version`, which is
   `SessionReady.version`. `loadSession` true is `Capabilities.resume`, and `sessionCapabilities` with both `load`
   and `list` is `Capabilities.sessions` (every recording has both), and `promptCapabilities.image` true is
   `Capabilities.images` (every recording offers it; agy 1.5.27 offered `audio` and `embeddedContext` too, which abc
   does not send). A reply with another protocol version ends the start with one line;
2. on its reply, request `session/new` with `cwd` and `mcpServers` empty (`--resume` and `--continue` reopen a
   session here instead: see Sessions): agy's own config starts its MCP servers,
   the bridge's included. The first one took about 4 s (agy warming up); every other call at start was instant.
   Its reply has `sessionId`, `models` (`availableModels`, twenty flat ids such as `gemini-4-hydrogen-low` with a
   `name`, and `currentModelId`), `modes` (`currentModeId`, and `availableModes` default, accept-edits, auto and
   plan, each with `id`, `name` and `description`) and `configOptions`: `model` (eight base values such as
   `gemini-4-hydrogen`, each with a `name`), `thought_level` (low, medium, high and xhigh, named Low, Medium, High
   and Extra) and `mode`, each with its `currentValue`. An error reply ends the start;
3. then the start options, each written once the call before it is answered: the model asked for as
   `session/set_config_option {"sessionId", "configId": "model", "value": <base>}` (a flat id is its base value
   and a level), the effort as `configId` `thought_level`, the mode as `session/set_mode {"sessionId", "modeId"}`.
   A value abc can tell agy does not offer is not written, and one agy refuses is left as agy has it; either way
   the start goes on, and one `CallFailed` per problem follows `SessionReady`. A value already in force is not
   written again. A mode agy refuses, or one it does not list, holds every message (its turn opens and waits, with
   one line saying so; steers wait behind it, and Stop ends it with nothing written) until agy confirms a mode the
   user picks with `/mode`, whichever it is, so that nothing runs in agy's own mode (perhaps auto) unasked. A
   session switch keeps the hold, asking the new session for the mode held for. A switch whose new session refuses
   or does not list the mode asked of it, with no hold, is refused instead (see Sessions). A refused model or level
   holds nothing;
4. `SessionReady`. `available_commands_update` and `usage_update` notifications may come before it, and before or
   after the later replies: they are applied to abc's state, and the last context reading goes out as one
   `UsageUpdated` right after `SessionReady`. With `--dangerously-skip-permissions` agy asks nothing and still
   reports mode `default`, so a `Notice` right after `SessionReady` says it runs every tool without asking.

agy missing, exiting before the session is ready, or refusing a step is the single event
`SessionEnded("failed_to_start")`, and no process is left.

What the route offers. One model per value of the `model` option, in agy's order but with agy's Orchestrators (a
planner and an executor model in one) last, each with one line on what it is (`_model_choices`). Its levels are
read from the flat ids: for base `B`, each flat id `B-<level>` that is not itself a base value
(`gemini-pro-orchestrator-neon` starts with `gemini-pro-orchestrator-` and is a base value of its own), in the order
the `thought_level` option lists them, any others after in agy's order. Gemini 4 Neon and Hydrogen offered low to
xhigh, Gemini 4 Carbon and Claude Opus and Sonnet low to high, the three Orchestrators none. The modes are agy's,
and plan is plan mode.

Switches. `set_model` and `set_effort` write `session/set_config_option` (`model`, `thought_level`) and
`set_mode` writes `session/set_mode`; agy took each during a turn too, answered at once, and the turn went on. A
value abc can tell is not offered (a model agy does not list, a level the model does not offer, any level on an
Orchestrator, a mode agy does not list) raises at once and nothing is written. The switches go one at a time, in
the order asked: each is written once the one before it is answered. Each call ends in one outcome (contract
rule 8): a value already in force is confirmed with `StateChanged` all the same, and each call still in line or
on the wire when the session ends (and a session switch on its way) is one `CallFailed` (`ENDED_UNCONFIRMED`)
before `SessionEnded`; a `set_model` whose model reply already made its `StateChanged` has had its outcome, and one
whose model reply changed nothing, with its level still on the wire, says the level is not confirmed. Open: a
`set_model(model, effort)` answered in full still gives one `StateChanged` for the model's reply and one for the
level's. `set_model(model, effort)` writes the model,
then on its reply, before any switch asked after it, the effort when one was given and the reply did not already
set it. A level is checked again when it is written, against the model agy's last reply confirmed (a model switch
before it may have been refused): one it does not offer is one `CallFailed` and is not written. A
`set_config_option` reply carries the whole `configOptions`, and it is the truth: after a model switch agy picks
the level itself (Claude came back at high, Hydrogen once at medium and once at high), and on an Orchestrator the
`thought_level` option is absent, so the effort is none. `session/set_mode` is answered with `{}`, and the mode
asked for is then the mode. agy also pushes `config_option_update` (the whole `configOptions`) and
`current_mode_update` after each switch, but late and out of order: a push saying `low` came after the reply that
set `xhigh` (it was the echo of the switch before), and a push between a `thought_level` write and its reply still
said the old level. agy never changed a setting by itself in any recording. So pushes change nothing: the state is
what the replies said, and what changed goes out once, on the reply, as `StateChanged`. The screen cannot clear an
effort with `StateChanged`, so a switch that leaves the session with no effort sends `SessionReady` again with the
current facts instead. An error reply (`-32602 Unknown model ID: ...`, `Thinking level "low" is not offered for
model "Orchestrator (Carbon)"`) is one `CallFailed` with agy's message, and nothing changes.

A turn. `send()` opens it (its `TurnStarted` queued before it returns) and writes `session/prompt {"sessionId",
"prompt": [{"type": "text", "text"}]}`. Each image of the message is one more block after the text, in the order
given: `{"type": "image", "mimeType": <its media_type>, "data": <the base64 of its bytes, or of the file at its
path>}`; a message of images alone has no text block, and one with neither is the text block as it is. agy 1.5.27
answered about the image either way (`images`), and nothing echoed the message. A file is read at the call, on the
event loop as the Claude route reads one, so what is read is bounded first: an image larger than the contract's
`MAX_IMAGE_BYTES` (a file by its size, before it is read), a message whose images are larger together than
`MAX_MESSAGE_IMAGE_BYTES`, an image with no bytes, a file that cannot be read (a path no file can have too), and an
attachment with neither path nor data each raise `OrchestratorError` with one line naming it, before the turn is
opened and before anything is written. A screen reads its images off the loop and gives their bytes, so the path is
for a caller that can wait for a local file. An image on an agy that does not offer them raises `Unsupported`
(`NO_IMAGES`). The prompt's reply ends it:
`{"stopReason", "usage"}` with `stopReason` `end_turn` (completed), `cancelled` (interrupted) or another
(completed, with one notice naming it), or an error (failed, with agy's message: `-32002 Session not found` was
recorded). `TurnEnded.usage` is the integer counts of `usage` (`inputTokens`, `outputTokens`, `cachedReadTokens`,
`cachedWriteTokens`, `thoughtTokens`, `totalTokens`), summed over every prompt reply of the turn (see Steering).

Updates are `session/update {"sessionId", "update": {"sessionUpdate": <kind>, ...}}`:

- `agent_message_chunk {"content": {"type": "text", "text"}}` is the next piece of the agent's text, and
  `agent_thought_chunk` the next piece of its thinking. agy gives no message id, so abc gives each text an item id
  of its own and sends each piece as `message_delta` (or `thinking_delta`) with it, then the whole text as
  `message` (or `thinking`) with the same id when the text ends: at the next tool step shown, a piece of the other
  kind, a `SteerDelivered`, a notice, or the end of the turn. A `usage_update` between pieces does not end it (agy
  sent several in the middle of a long reply). Thinking is not always sent: at medium agy counted thought tokens
  and sent no pieces; in plan mode it did.
- `usage_update {"used", "size"}` is `UsageUpdated(context_used, context_size)`, at any time.
- `session_info_update {"title"}` names the session: `SessionReady` goes out again with the name when it changes.
- `tool_call` and `tool_call_update` are tool steps (below).
- Nothing is shown for `available_commands_update` (kept for a later part), `current_mode_update` and
  `config_option_update` (see Switches), `user_message_chunk` (agy sent one 80 ms after a Stop, echoing the text
  of a steer the Stop cancelled; the screen had already given that message back), or any other kind.
- Updates that come with no turn open change the usage, the name and the state as above and show nothing else.

Tool steps. A call is named by `toolCallId`; its fields are ACP's `kind` (execute, read, edit, ...), `title`,
`status` (pending, in_progress, completed, failed), `rawInput`, `rawOutput`, `content` and `locations`, and agy
adds `name` (its own tool: `run_command`, `read_file`, `edit_file`, `write_file`, `call_mcp_tool`, ...) and `args`
(the same as `rawInput`). A call first comes as `tool_call` (in_progress, or pending), then `tool_call_update`s that
repeat the fields; `pending` means it waits for the user's approval. The first sight of a call is its start event,
its first `completed` or `failed` is its result, and the updates in between show nothing. The step's `item_id` is
the `toolCallId` and its `status` the ACP status. By `name` first, then `kind`:

- `run_command` (`rawInput.CommandLine`): `command`, then `command_result` with `exit_code` from
  `rawOutput.exit_code`. `rawOutput.output` reads `[Duration: 12s\\n]Command exited with code 0.\\n\\nCommand
  output:\\n<the output>`, or `Command was terminated by signal or canceled.\\n\\nCommand output:\\n<what there
  was>` after a Stop: the output is the part after `Command output:`, else the whole text. A refused command has
  `rawOutput` as a string (agy's denial) and status failed: that string is the output.
- `call_mcp_tool` (`rawInput` `{"ServerName", "ToolName", "Arguments"}`, the bridge's tools among them):
  `tool_call` and `tool_result` with `tool` `<ServerName>.<ToolName>` and `input` the arguments.
- kind `edit` (`edit_file` changes a file, `write_file` writes a whole one): `tool_call`, then one `file_edit`
  per `content` entry of type `diff` (`path`, `oldText`, `newText`) with a unified diff of the two; a new file has
  no `oldText` and its diff is against nothing. One diff keeps the call's item id, so it is the call's result;
  several get `<id>:1`, `<id>:2`. Each also carries in `paths` every file the call names (`_call_paths`), for the
  work record. A failed edit, or one with no diff, is a `tool_result` with its text.
- anything else (reads and agy's other tools): `tool_call` and `tool_result` with `tool` the `name` (else the
  `kind`), `path` the call's file as it stands then (its first `locations` entry, else a `Path`-like input) and
  `paths` every file it names then (each `locations` entry, then the `Path`-like inputs).
  The result is made from the call with every update merged, so a path or an input that agy gives only in a later
  update reaches the result even though the start event went out without it (never seen on agy 1.5.30: every call
  recorded named its input in its first update).

A result's output is the text of its `content`, else `rawOutput` (a string as it is, else as JSON). Paths came both
as `C:\\...` and as `/C:/...`; a path abc shows drops the slash before a drive letter.

Approvals. agy asks with the server request `session/request_permission {"sessionId", "toolCall": <the whole call,
status pending>, "options": [{"optionId": "allow", "name": "Allow", "kind": "allow_once"}, {"optionId": "deny",
"name": "Deny", "kind": "reject_once"}]}`. Commands and MCP tools asked; reads did not, and edits never did in the
recordings, even outside the work folder (the user's own agy settings decide), so an edit approval is built from
the call it carries with nothing assumed of its shape. It becomes `ApprovalRequested` with abc's own request id,
the call's id as `item_id`, a note allowed with No, and no edited input. agy's options keep their ids: allow_once
is "Yes", allow_always "Yes, always", reject_once and reject_always "No", any other its own name; abc adds "No, and
stop the turn" (`stop`). An option is answered with `{"outcome": {"outcome": "selected", "optionId"}}`; `stop`
closes the approval as answered and stops the turn as Stop does. A request that comes with no turn open, once Stop
is on its way, during a switch, or for another session than the window's (one it left: its close is not waited
for) is answered `{"outcome": {"outcome": "cancelled"}}` at once, not shown and not waited on.

Stop. `interrupt()` closes every open approval as cancelled, then writes the notification `session/cancel
{"sessionId"}` and the answer `cancelled` to every open permission request (ACP's order), all at once with no wait
between them, so that neither a pipe agy does not empty nor a `close()` can come between them; then it waits for
agy to take them, `close_grace_seconds` at most. agy then fails the running call (`Command was terminated by signal
or canceled.`; the command's process was gone 4 s later) and replies `cancelled` to every prompt of the turn at
once, also when an approval was still open: the last reply ends the turn, interrupted. When every prompt written
in the turn has already replied (a steer agy refused waits to be written again), no reply is on its way, so Stop
ends the turn itself, interrupted, once what it owed agy is written. `close()` with a turn open
does the same first (or waits on the Stop already on its way, the same bounded wait), then ends the turn and the
session (contract rule 9) and ends the process tree (`RpcPeer.close`: stdin first, the tree after the grace), also
when agy does not read its input. agy exiting by itself ends an open turn
failed, then the session, `exited` for code 0 and `crashed` otherwise, with the code and the end of its stderr.

Steering. agy takes a second `session/prompt` written while a turn runs as a steer: the running prompt replies
`end_turn` at once, the agent goes on from where it was with the new message in hand (the text it was streaming
goes on, a command it was running keeps running), and the new prompt's reply ends the work. A steer with an image
went the same way on agy 1.5.27 (`images`: the running prompt replied `end_turn` with no usage, and the steer's reply
answered about the image). So one abc turn is a chain of prompts, and it ends once every prompt written in it has
replied. A steer's images are read when `steer()` takes it into a running turn (one that cannot be read raises, and
nothing is kept; one that comes back at once, with no turn open or during a Stop, is not read) and are kept with it: a
steer written now, held and written later, or written again after a refusal carries its blocks after its text, once in
each write, as the message that opens the turn does. The note with No is text only. What is
built on that:

- `steer()` with no turn open is `SteerReturned(no_turn)` at once, and during a Stop `SteerReturned(stopped)`.
  Otherwise the message is written now, or held (below).
- Delivered: on evidence of its own. When a prompt of the chain replies with anything but `cancelled` or an error,
  the prompt written next after it is likely agy's, but a refusal of it may still come; it is delivered once agy
  acts on it after that reply (a piece of text, or a tool step or a permission request of a call agy had not shown
  by then: the text streaming is closed first, then `SteerDelivered`), or at its own reply. An update or a request
  of a call already shown may be the earlier prompt's, and delivers nothing. A prompt written again after every
  other prompt of the turn replied is delivered the same way. So `SteerDelivered` always comes before `TurnEnded`.
- After Stop every prompt replies `cancelled` (a steer's reply has no usage): each steer not delivered is
  `SteerReturned(stopped)` before `TurnEnded`. Steers still held come back at the Stop. A steer agy refuses after
  the cancel, as waiting for a permission, is `SteerReturned(stopped)` too, and when no prompt replied after the
  Stop the turn ends interrupted, not as the reply that came before the Stop said.
- Held: agy refuses a prompt while a permission request waits for its answer, with -32603 "Can't add this prompt
  to session <id>: the running prompt is waiting for a permission or question answer; answer it or send
  session/cancel, then send this prompt again". It refused one written right after the answer too; one written
  once the answered call's next update had come (in_progress, or failed after a deny) was taken. So every steer
  is held while any call of the turn waits, from a `pending` status or a permission request until that call's
  next update with another status, and held steers are written in order once none waits. A steer written while
  agy's pending update was on its way is refused so (-32603 with "waiting for a permission" in the message, both
  checked): it is held again and written once nothing waits, up to three refusals, after which it comes back
  `SteerReturned(failed)` with agy's message. A refusal that comes while no call is known to wait (agy's pending
  update or request still on its way) holds every held prompt until agy says a call waits, then until that call
  moves on; with no word in `RETRY_WAIT` seconds they are written again. agy's refusal says its turn goes on, so
  the abc turn does not end while a refused steer waits to be written again, even once every prompt written has
  replied. When then only a call whose approval is answered holds it, and agy says nothing of that call in
  `RETRY_WAIT` seconds, it is written anyway: agy takes it or refuses it again (counted), so the turn does not stay
  open with nothing on its way. Any other error to a steer not yet delivered is `SteerReturned(failed)` too.
  When the last prompt replies with steers still held that agy never refused, each is `SteerReturned(no_turn)`
  before `TurnEnded`.
- The last prompt written says how the turn ended. A message agy took into the turn and then refused with an error
  (a model that takes no images, say), when a later prompt of the turn ended it, is one notice before `TurnEnded`,
  "agy refused an earlier message of this turn: ...": the turn's own ending would not say it.
- The note with No: `answer(request_id, <a No option>, message=note)` answers No, then sends the note as a steer
  of abc's own by the same path (held until the refused call's next update). Delivered, it is one notice, "Your
  note with the refusal: ..."; when it cannot go, one notice saying why. It sends no `SteerDelivered` or
  `SteerReturned`, since the screen gave it no id.

Plan mode. `set_mode("plan")`, then agy plans: it reads, writes `implementation_plan.md` into its own home
(`antigravity-cli/brain/<conversation id>/`) with a file tool, and asks in its text for a reply to approve. There
is no plan approval request: a plain reply ("Approved. Go ahead.") carried the plan out in the same mode, and agy
stayed in plan and wrote `walkthrough.md` beside the plan. So abc shows plan as a mode and does nothing of its own,
but for one thing: agy's text links the plan (`[implementation_plan.md](file:///C:/.../brain/<id>/...)`) and asks
for `/artifact`, and the screen shows a link's words and not where it leads, while agy's commands do not run in abc.
So in the whole text of a message (live, and in a reopened session's history) a link into agy's `brain` folder is
its path, in backticks; other links stay as agy wrote them, and so does one that cannot be read as a URL. The plan
itself is shown as the file edit that wrote it.

Sessions (contract rules 11 and 13), as agy 1.5.27 was recorded (`resume_history`, `resume_moved`,
`continue_found`, `continue_none`, `load_unknown`, `new_session`, `open_session`):

- `session/list {"cwd"}` answers `{"sessions": [{"sessionId", "cwd", "title", "updatedAt"}]}`, newest first, with
  every session of agy's home in one reply: agy ignores the `cwd` it is given, and a `cursor` too, and gave no
  `nextCursor`. A session with no prompt yet is not listed. `cwd` is written `/C:/work/project`, `updatedAt` is ISO
  8601 UTC, and `title` is the start of the first prompt or a title agy made. The list is not cheap: 152 sessions
  took 1.5 s, and 4.3 s as the process's first call.
- `session/load {"sessionId", "cwd", "mcpServers": []}` first replays the session's conversation as
  `session/update`s for its id, then replies as `session/new` does. A fresh process replies at agy's default model
  and level, not the ones the session last had. `session_info_update`, `available_commands_update` and
  `usage_update` of the session come after the reply, sometimes much later, so they are live updates applied to
  whichever session is the window's when they come, and nothing waits for them. An unknown id is -32002 "Session
  not found" with nothing replayed. agy ignores the `cwd` of the load too: a session always works in the folder it
  was made in, and the list keeps giving that folder.
- `session/new` in a process that has a session starts a second one at agy's default. `session/close
  {"sessionId"}` answers `{}`. agy starts one bridge server for the whole process, so closing a session ends none
  of the bridge's jobs.

What is built on that:

- Folders. A folder of agy's and one of abc's are the same when they are equal once the slash before a drive letter
  is dropped, normalised and compared as the system compares paths. This folder is the window's.
- `--resume ID` (the id without the spaces around it): the bridge's jobs are read (see Bridge jobs) before agy is
  started, then on the `initialize` reply read again, and then `session/load` of ID with this folder. A session a
  running bridge job holds, one the bridge would not resume, or one abc cannot tell about because the database
  cannot be read, ends the start with nothing loaded (at the first read with agy never started). The replay is
  kept, not shown; on the reply the start options are written where they
  differ, then `SessionReady`, its `SessionHistory`, and what a new session sends after it. The history is built on
  the load's reply, so a replay abc cannot read fails the start without one. -32002 is "agy has no session ID.";
  another error names agy's message.
- The folder of a reopened session. agy keeps each session in the folder it was made in, so when agy offers
  `session/list`, a list is written only to learn it (agy lists every folder's sessions whatever `cwd` it is given):
  beside the load when the start writes no option, else once the options are answered (the recorded order). A
  list answered before `SessionReady` gives it the folder at once; else, when the folder is not this one,
  `SessionReady` goes again with it as `cwd`, with the list's title as its name when the session has none yet, and
  one `Notice` (`MOVED`) follows. Until the list is answered a message sent opens its turn and waits, with one line
  (`HELD_FOR_FOLDER`), and steers wait behind it; Stop ends such a turn at once with nothing written. A list that
  fails, does not name the session or does not come within `folder_wait_seconds` is one line every time, and
  changes nothing else: `FOLDER_UNCONFIRMED` in the turn when a message waited and now goes, else `FOLDER_UNKNOWN`
  (in the turn when one is open, else a `Notice`; after `SessionReady` when the list written with the load ended
  before it). A list that comes once the window left the session changes nothing. `known_folder(session_id)` says
  the folder the window's session works in once it is known: at once for a new session and one `--continue` found
  in this folder, and for any other reopened session only once a list has named its folder (this one or another).
  It answers None before that, for good when no list names it, and for any session but the window's. It sends no
  event; the work record asks it, and files an agy session only under its real folder (`record.py`).
- `--continue`: `session/list`, then the bridge's jobs read once the list is answered, right before the load, then
  the newest session of this folder (agy's order breaks a tie) that no bridge job made, reopened as `--resume`
  does, named by the list, with no list after. With none, a list error, or jobs that cannot be known (`--continue`
  cannot tell which session is free), a new session and one `Notice` saying why. A list that does not come within
  `reply_wait_seconds` (`REPLY_WAIT`, 30 s) is a list error (`NO_REPLY`), and its late reply is dropped.
- `list_sessions(cursor)`: the first page writes `session/list`, keeps this folder's sessions newest first (one whose
  time cannot be read goes last) and the bridge's marks, and sends `SESSIONS_PAGE` of them. abc's own cursor is the
  offset as text and is served from what was kept, with no call; one abc did not give is a `CallFailed`. Each row is
  agy's title, or a bridge job's own name, `made_by` `BRIDGE_JOB` for a job's session, and `current`. The folder and
  title of every session any list named, whatever its folder, are kept for the window's life. The page is made in
  a task of its own once the bridge's jobs are read, so agy's other lines are read meanwhile; a list asked for in a
  session the window has left by then is not kept, and one `CallFailed` (`LIST_STALE`) says so. A list that does not
  come within `reply_wait_seconds` is one `CallFailed` (`LIST_UNANSWERED`, which says to try again) and a later
  reply is not shown; one still on its
  way when the session ends is one `CallFailed` (`LIST_ENDED`) before `SessionEnded`.
- `new_session()` and `open_session(id)`: refused (`Busy`) while a turn runs or a switch is on its way; while one is
  on its way, `send`, the `set_*` calls and the session calls raise `Busy(SWITCHING)`. `open_session` first reads
  the bridge's jobs, right before the load. `session/new` (or the load, its replay kept) with this folder (a
  `session/new` not answered within `reply_wait_seconds` refuses the switch, `NO_REPLY`, and the session agy makes
  for a later reply is closed; the load and the set-up calls have no limit), then the
  window's model, effort and mode written where the reply differs, checked against what the new session offers (a
  model, level or mode still in line, or one on its way, counts as the window's, and so does the mode a hold waits
  for; after a model asked for with no level, agy picks the level), then `session/close` of the
  session left (not waited for), then everything of it reset (its name,
  context reading, the kept page list, the text and call state), and `SessionReady` with the new id: for an opened
  session its name and folder from what a list said, then its `SessionHistory`. Problems with the options follow as
  `CallFailed`, then the new session's updates that came on the way (also those before agy named a new session),
  then `MOVED` for a session a list placed in another folder. An opened session no list named is listed for its
  folder as at `--resume`. A session a running bridge job holds (or one abc cannot tell about), a refused
  `session/new` and a refused load are one `CallFailed`, and the window stays in its session; a session agy opened
  for a switch that is then refused is closed. The history is built on the load's reply, before anything changes.
  Updates of any session but the window's, and updates that name no session, show nothing. A `set_*` reply, and
  the level `set_model` writes after it, belong to the session they were written for: once the window has left it
  they change nothing and are not shown, and while a switch is on its way the level is not written to the session
  being left, nor any `set_*` still in line: the session switched to is given the values last asked for, and a
  switch that is refused lets them go to the window's session after all (the level a `set_model` reply on the way
  left unwritten waits in line right after it for that). Every `/mode` still in line when the new session is set
  up, written to the session being left with its reply not come or not written yet, is the switch's: the last one
  is asked of the new session, and a reply of the session left then changes nothing, whether it comes during the
  switch, after it or never. Each ends in one outcome once the switch is confirmed: a `StateChanged` after the new
  `SessionReady` (and its problems) when the new session is in its mode, also one it was in already; for one before
  the last, one `CallFailed` (`MODE_REPLACED`). A switch that is refused keeps the window's session, and the reply,
  then the `/mode`s behind it, decide them there after all. The window keeps its mode (contract rule 13): a new
  session that refuses or does not list the mode asked of it, the window's or the last `/mode` in line, is closed
  and the switch refused (one `CallFailed`, `SWITCH_MODE_REFUSED` or `SWITCH_NO_MODE`), before anything of the
  window changes. Only a window whose messages are held for a mode (see Start-up) switches all the same, and holds
  them in the new session.

Reopening a session: its history. The replay holds each user message as one `user_message_chunk`, the agent's text
as pieces, and each tool call once in its final state; no thoughts, usage, stop reasons or turn marks were seen. A
message sent in plan mode replays as `/plan` and then ` <the message>`, and a stopped steer as a user message of its
own with no answer. No image is replayed (`images_load`, agy 1.5.27): a message of text and images comes back as its
text alone, and a message of images alone does not come back at all, its answer joined to the answer before it as
one text. abc puts them back from agy's own record of the conversation (`agy_past_images`, read before the load):
`[Image]` once per image after a message's text, and a message of images alone as a user message of its own that
opens a turn at its answer where the record tells it; a record that is missing, cannot be read or does not match
the replay leaves the replay as it is. So each user message opens a past turn (a one-word `/...` message is joined
with the next when that starts with a space, and is a message of its own when another user message, or any text or
tool call of the agent, comes first), the pieces that follow one another are one message (or thinking), and each
call is its start and result events at the place it first came in its own turn, as a live turn shows them. A turn
is `interrupted` when it ends on a command whose output starts `Command was terminated by signal or canceled.` with
no text after it, else `completed`. The newest whole turns are
kept as the Codex route keeps them (`codex_history._newest`: their entries add up to at most `HISTORY_ENTRIES`, at
most `HISTORY_TURNS` of them, and the newest is cut when it alone is over), chosen by counting each turn's entries
before any is built, so no diff is made for a turn left out, nor for the steps the cut leaves out of the newest.

Bridge jobs. `bridge_state_dir/bridge.db` is read once per picker list, `--continue` or `open_session`, and twice
for `--resume`, never during a turn, in a thread off the event loop (beside the picker's list; for `--continue` once
its list is answered; for `--resume` before agy is started and again right before the load). The file itself
is never opened: it is copied with its `-wal` into a temp folder, the sizes and times of both are compared before
and after, and a copy that changed is taken again, up to `COPY_TRIES` times; the copy is read with `sqlite3`, then
deleted. Every agy job is stored with backend `neon`; a session is a job's when its `session_id` or
`requested_session_id` names it, each session merged on its own, and held while such a job is queued or running and
its bridge process has not ended, as the bridge's store judges its owners row: ended with an exit time, or a pid
that is gone or names another process, and ended too when the job's owner has no row, since a bridge registers its
owner before any job. A job's session is named by its newest job with a label, else by its newest job's first prompt
line cut to 60 characters, else by agy's title (agy titles a read-only job's session with the bridge's read-only
guard). The bridge keeps its last 500 jobs, so an older job's session is not marked. No folder or no file is no job
at all. A database that cannot be read, or a copy that never settles, is unknown: the list marks nothing,
`--resume` or `open_session` of a session refuses with one line (`JOBS_UNKNOWN`), and `--continue` starts a new
session (`CONTINUE_UNCHECKED`). The bridge's own check of whether a session may be resumed
(`storage._reconcile_session_safety_cur`) is run on the same copy with `persist=False`, for each agy session its
`session_safety_state` table names (it outlives the jobs the bridge prunes) and each whose stopped job left
`provider_state` possibly_running or unknown: a session it blocks (the stopped job's turn may still run at agy) is
a bridge job's session in the list, and reopening it is refused with one line (`JOB_UNSETTLED`). So is a session
whose queued or running job's bridge process has ended, before the bridge recovers that job: once it does, it
marks the job failed with `provider_state` unknown and blocks the session, unless the job was queued and never
started (`storage._recover_job_row_cur`). Such a job was not stopped, so its line is its own (`JOB_ORPHANED`),
before and after the bridge recovers it. Nothing is ever
written to `bridge.db`, so a bridge job started between abc's last read and its load can still take the session.

Limits (contract rule 15). agy reports its quota only through its own command `agy usage --json`, which took about
8 s and printed one JSON object: the envelope `backends/agy.py` reads (`parse_neon_usage_envelope`), its
`command.data.groups[].buckets[]` each with `id`, `name`, `window`, `remaining_fraction` and `reset_time`.
`read_limits()` starts that command as a side process of its own (`USAGE_ARGS` after the program the session was
started with, in the same environment, with none of the session's arguments; `usage_command` replaces the program in
a test), reads its output off the event loop while the ACP lines are read as before, and returns at once. One
`RateLimit` per bucket: `name` its id, `label` its group's name and its own ("Gemini Models: Weekly Limit": agy
1.5.27 named the bucket "Weekly Limit Remaining" in both groups, so the group tells them apart and "Remaining" is
dropped beside a figure of what is used), `used_percent` the part used, `resets_at` its reset time in UTC. agy's answer with its groups and no bucket in them is an answer with no window. A non-zero exit, output that is not
that JSON, or one without the groups is one `CallFailed` with a plain line (of agy's own error output, its first
line only); no answer in `limits_seconds` ends the process and fails the call
(`LIMITS_UNANSWERED`). One read at a time: a second raises `Busy`. `close()` ends a read still running, and its
process, before `SessionEnded`, with its `CallFailed`, and once it has begun no read is started; agy exiting ends
it too. A session switch leaves it running.
Nothing else starts that process: `refresh_usage` (asked after each turn) still raises `Unsupported`.

MCP servers (contract rule 16). `/mcp add` and `/mcp remove` change agy's servers with its own commands, run as side
processes with the program and child environment `agy acp` runs with, in the session's folder, each bounded, and
never by writing agy's file here. `prepare_mcp_change` runs `agy mcp list` for whether the name is there (its table,
`NAME  TYPE  STATUS  COMMAND/URL`, columns two or more spaces apart; no table, no servers); a list that fails leaves
that unknown, with a line. `apply_mcp_change` runs `agy mcp list` again first, as agy's add replaces a server of that
name without a word: a name whose presence is not what the question said, or a list that fails where the first worked,
writes nothing. Then `agy mcp add [--env KEY=VALUE]... [--header "Key: Value"]... NAME
COMMAND [ARGS...]` (or `NAME URL`), with `--` before the command when it or an argument starts with `-`, or `agy mcp
remove NAME`, with none of the arguments abc starts agy with: agy 1.5.27 refuses `--gemini-dir` on its `mcp` commands,
so they change agy's default folder, and a session started in a folder of its own is told so (`MCP_OTHER_FOLDER`).
Success is exit 0 and a first line `Added MCP server ...` (`Removed MCP server ...`); any other line is the refusal.
agy's command takes secret values only on its command line, and the confirmation says so. A change loads the next
time abc starts agy. A batch file (`agy.cmd`) is refused: cmd.exe would read the server's settings. While an apply
is on its way a switch of session is refused, and a close ends a command still running and waits for it.

Bridge jobs as rows (`bridge_tasks.py`, as on the Codex route). Each `run` call of the bridge's tools is one task:
its job id, activity and end come from the call's result and from the job's stream log. agy gives a client no way to
call an MCP tool, and the bridge takes a cancel only from the process that runs the job, so x on a row and Stop leave
that process a request in the state folder (`stop_requests.py`). A bridge too old to look for one leaves the job
running, and abc says so after `STOP_ASKED_SECONDS`. Once the rows are gone (a switch of session, a close, agy's end)
a request is left `STOP_LEFT_SECONDS` more for the bridge to take, then taken back, and a close waits for that.

Not built yet: agy's own slash commands and agy's own sub-agents. `refresh_usage` (the screen takes
that quietly) and `run_command` raise `Unsupported`, and `stop_task` does for anything but a bridge job (see Bridge
jobs as rows). Not done at all: audio and embedded context, which
agy offers and abc has no attachment for.
"""

from __future__ import annotations

import asyncio
import base64
import difflib
import inspect
import json
import os
import re
import shutil
import sqlite3
import tempfile
import time
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from agent_bridge import stop_requests
from agent_bridge.backends.agy import AGY_AGENT_LIMIT, AGY_AGENT_TOOL, AGY_AGENTS_OVER
from agent_bridge.chat import agy_past_images, mcp_edit
from agent_bridge.chat.bridge_tasks import BridgeTasks
from agent_bridge.chat.codex import (
    BRIDGE_SERVER,
    NO_SESSION_ID,
    SAME_SESSION,
    SESSIONS_PAGE,
    SWITCH_TURN,
    SWITCHING,
    child_env,
    same_folder,
)
from agent_bridge.chat.codex_history import HISTORY_ENTRIES, _newest
from agent_bridge.chat.contract import (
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
    MAX_MESSAGE_IMAGE_BYTES,
    McpChange,
    McpChanged,
    McpChangeReady,
    ModelChoice,
    Notice,
    OrchestratorError,
    PastTurn,
    RateLimit,
    SessionEnded,
    SessionHistory,
    SessionInfo,
    SessionList,
    SessionOptions,
    SessionReady,
    StateChanged,
    SteerDelivered,
    SteerReturned,
    TurnEnded,
    TurnStarted,
    Unsupported,
    UsageUpdated,
    UserMessage,
)
from agent_bridge.chat.images import IMAGE_NO_BYTES, IMAGE_TOO_LARGE
from agent_bridge.chat.rpc import METHOD_NOT_FOUND, Reply, RequestId, RpcClosed, RpcError, RpcPeer, RpcStartError
from agent_bridge.chat.settings import AGY_ASKING_MODES
from agent_bridge.nesting import process_identity
from agent_bridge.process_control import is_pid_alive
from agent_bridge.storage import _is_owner_row_alive, _reconcile_session_safety_cur
from agent_bridge.stream_events import StreamEvent

ROUTE_ARGS: tuple[str, ...] = ("acp", "--disable-telemetry")
SKIP_PERMISSIONS = "--dangerously-skip-permissions"
AGY_BIN_ENV = "AGENT_BRIDGE_AGY_BIN"  # the bridge's setting for the agy program, read when no `agy_bin` is given
PROTOCOL_VERSION = 1
CLIENT_NAME = "abc"
PLAN = "plan"

INITIALIZE = "initialize"
NEW_SESSION = "session/new"
LOAD_SESSION = "session/load"
LIST_SESSIONS = "session/list"
CLOSE_SESSION = "session/close"
PROMPT = "session/prompt"
CANCEL = "session/cancel"
SET_OPTION = "session/set_config_option"
SET_MODE = "session/set_mode"
PERMISSION = "session/request_permission"
UPDATE = "session/update"
MODEL_OPTION = "model"
LEVEL_OPTION = "thought_level"
CANCELLED = {"outcome": {"outcome": "cancelled"}}
STOP = "stop"  # abc's own option: No, and stop the turn

SESSION_REFUSED = "agy could not start a session: {message}"
OTHER_PROTOCOL = "agy speaks version {version} of the Agent Client Protocol; abc speaks version 1."
SKIPPING = "agy runs every tool without asking (--dangerously-skip-permissions)."
STARTING = "The agy session is still starting."
NOT_RUNNING = "The agy session is not running."
NO_IMAGES = "This agy does not take images, so this message cannot carry one. Send it without the image."
IMAGE_UNREADABLE = "Could not read the image {path}: {error}"  # before anything is written or a turn is opened
IMAGE_EMPTY = "An image attachment needs a path or data."
IMAGES_TOO_LARGE = "The images of this message are larger together than abc sends ({size} bytes; the limit is {limit})."
EARLIER_REFUSED = "agy refused an earlier message of this turn: {message}"
NOT_YET = "abc cannot do that on agy yet."
NO_MODEL = "agy offers no model {model}."
NO_LEVEL = "{label} offers no thinking level {effort}."
NO_LEVELS = "{label} has no thinking levels."
NO_MODE = "agy has no mode {mode}."
SWITCH_REFUSED = "agy refused the {what}: {message}"
# a `/mode` in line when the session switched with a later one behind it: the new session was asked for the later one
# a model or level switch agy answered with another value in force
NOT_SWITCHED = "agy answered but did not switch the {what} to {value}: it has {now}."
# a call still on its way when the session ends: its one outcome (contract rule 8), before `SessionEnded`
ENDED_UNCONFIRMED = "The session ended before agy confirmed the {what}."

# The agent's own MCP servers (see MCP servers): every line the two calls send.
MCP_NO_SCOPE = "agy keeps its MCP servers in one place: leave out --scope."
MCP_RUNS = "agy runs: {command}"
MCP_FILE = "agy keeps it in its MCP config file (mcp_config.json under its config folder)."
MCP_ON_COMMAND_LINE = ("agy's own command takes secret values only on its command line: other programs you run can "
                       "see them while it runs.")
MCP_NEXT_START = "It loads the next time abc starts agy."
MCP_OTHER_FOLDER = ("This session uses an agy folder of its own, which agy's command cannot be pointed at: the change "
                    "is made in agy's default folder, and this session's agy does not see it.")
MCP_GONE_NEXT_START = "The running session keeps it until abc starts agy again."
MCP_UNKNOWN = "abc could not tell whether agy has a server of that name: {why}"
MCP_LIST_UNANSWERED = "agy mcp list did not end in time"
MCP_LIST_ENDED = "The session ended before agy listed its MCP servers. Nothing was written."
MCP_LIST_CODE = "agy mcp list ended with exit code {code}"
MCP_RUN_FAILED = "abc could not run agy's command: {message}. Nothing was written."
MCP_RUN_UNANSWERED = "agy's command did not end in time, so abc stopped it: the change is not confirmed."
MCP_RUN_ENDED = "The session ended before agy's command did, so the change is not confirmed."
MCP_NO_OUTPUT = "agy's command ended with exit code {code} and said nothing, so the change is not confirmed."
MCP_LIST_HEADER = ("NAME", "TYPE", "STATUS")
MCP_CHANGED_SINCE = "agy's servers changed since you were asked, so nothing was written. Ask again."
MCP_RELIST_FAILED = "abc could not list agy's servers again before writing, so nothing was written: {why}"
MCP_RELIST_UNANSWERED = "agy mcp list did not end in time before writing, so nothing was written."
# a model or level in line when the session switched that the session switched to does not have
OPTION_REPLACED = "abc did not switch to {value}: the session switched to has {now}."
MODE_REPLACED = "abc did not switch to {mode} mode: the session switched to was asked for {later}, asked after it."
STOP_REASON = "agy ended the turn: {reason}."
STEER_REFUSED = "agy did not take the message: {message}"
TURN_FAILED = "The turn failed before agy took the message."
NOTE_SHOWN = "Your note with the refusal: {text}"
NOTE_LOST = "The refusal was sent, but its note did not reach agy: {why}"
NOTE_TURN_ENDED = "the turn ended first."
NOTE_STOPPED = "the turn was stopped."
NOTE_FAILED = "the turn failed."

# Sessions (see Sessions).
NOT_FOUND = -32002  # agy's error for a session id it does not have
CANNOT_REOPEN = "This agy cannot reopen sessions."
CANNOT_SWITCH = "This agy cannot switch sessions."
JOB_HOLDS = "A bridge job is still running in agy session {id}. Wait for it to end, then try again."
NO_SUCH_SESSION = "agy has no session {id}."
# a session switched to that would not be in the window's mode: the switch is refused (contract rule 13)
SWITCH_MODE_REFUSED = "abc did not switch to {where}: agy refused {mode} mode there: {message}"
SWITCH_NO_MODE = "abc did not switch to {where}: it has no {mode} mode."
LOAD_REFUSED = "agy did not reopen session {id}: {message}"
NEW_REFUSED = "agy did not start a new session: {message}"
LIST_REFUSED = "agy did not list the sessions: {message}"
LIST_UNANSWERED = "agy did not list the sessions: {message}. Try again."  # the wait ran out: the next step too
LIST_ENDED = "the session ended first"  # a list still on its way at the end: its one outcome (contract rule 8)
NO_PAGE = "abc has no page {cursor} of the sessions: open the list again."
LIST_STALE = "The session changed while abc listed the sessions: open the list again."
MOVED = "This session works in {folder}, where it was made: agy keeps each session in its own folder."
CONTINUE_NONE = "There is no earlier agy session in this folder, so this is a new session."
CONTINUE_UNLISTED = "agy did not list its sessions ({message}), so this is a new session."
CONTINUE_UNCHECKED = "abc could not check the bridge's jobs, so this is a new session."
REPLY_WAIT = 30.0  # seconds a session list, and the `session/new` of `/clear`, are waited for (contract rule 13)
NO_REPLY = "no answer came within {seconds:g} seconds"
FOLDER_WAIT = 15.0  # seconds a prompt waits for the list that tells the session's folder (152 sessions took 4.3 s)
HELD_FOR_FOLDER = "Your message goes once agy says which folder this session works in."
# The work record on, but agy does not offer to take more instructions (`_standing`): the session is not told of it
NO_STANDING_LINE = ("This agy does not take abc's line about the work record, so the model is not told of abc recall: "
                    "ask it to run abc recall when earlier work matters.")
# The same, for a lead of abc's window, whose line says how to start sub-agents (`SessionOptions.agents_note`)
NO_LEAD_LINE = ("This agy does not take abc's standing lines, so the model is not told to start sub-agents with abc "
                "agent{recall}: ask it to when it matters.")
# A session started without the bridge's tools or the agent's own sub-agents (`SessionOptions.bridge_server` and
# `own_agents` off, as for a lead of abc's window and its jobs): no way to leave either out of one session was found
# (`agy acp --help` names none, nor does its `initialize` reply; `agy mcp disable` changes every session; whether
# `--agent` or `--settings`, which `agy acp` does not list, could do it is NOT CHECKED), so it is said.
KEEPS_ITS_OWN = ("agy cannot start a session without the MCP servers its settings name (the bridge's too, where it "
                 "is added) or without its own sub-agents, so this session has them. abc stops a turn that opens "
                 f"more than {AGY_AGENT_LIMIT} of agy's sub-agents.")
HELD_FOR_MODE = "agy did not switch to {mode} mode, so your message waits. Pick a mode with /mode."
FOLDER_UNCONFIRMED = "agy did not say which folder this session works in, so your message went without it."
FOLDER_UNKNOWN = "agy did not say which folder this session works in."  # the same, with no message waiting
BRIDGE_JOB = "bridge job"  # `SessionInfo.made_by` of a session a bridge job made
USAGE_ARGS = ("usage", "--json")  # agy's own command that prints its quota (see Limits)
LIMITS_WAIT = 30.0  # seconds `agy usage --json` is given before it is ended (it took about 8 s)
NO_USAGE_READ = "agy reports no usage after a turn: /usage reads its limits."
LIMITS_BUSY = "abc is reading agy's limits already: the answer comes in a moment."
LIMITS_NOT_RUN = "abc could not run agy usage: {error}"
LIMITS_EXIT = "agy usage ended with code {code}, so the limits were not read{why}."
LIMITS_UNREADABLE = "agy usage printed something abc cannot read, so the limits were not read."
LIMITS_DEFAULT_ACCOUNT = ("These are the limits of the account agy is signed in to by default: agy usage cannot read "
                          "the agy folder this session uses.")
LIMITS_NO_WINDOW = "agy usage reported no limit window."
NO_FAST = "agy offers no faster tier."  # the faster tier (contract rule 17)
LIMITS_UNANSWERED = "agy did not answer within {seconds:g} seconds, so the limits were not read."
LIMITS_ENDED = "The session ended before agy reported the limits."
STOPPED_OUTPUT = "Command was terminated by signal or canceled."  # how a stopped command's output starts
JOB_NAME_CHARS = 60
# The bridge's agy jobs (see Bridge jobs): every agy job is stored with backend `neon`, its model aside. Newest first,
# each with its owner's row (`identity` is `o.process_identity`, or NULL in a database from before that column) and
# whether agy was started for it (`invoked`: `j.provider_invoked`, or as the store reads a database from before it).
JOBS_QUERY = ("SELECT j.session_id, j.requested_session_id, j.status, j.label, j.prompt_preview, o.owner_id, o.pid, "
              "o.exited_at, {identity}, {invoked}, j.started_at, j.job_id "
              "FROM jobs j LEFT JOIN owners o ON o.owner_id = j.owner_id "
              "WHERE j.backend = ? AND (j.session_id IS NOT NULL OR j.requested_session_id IS NOT NULL) "
              "ORDER BY j.created_at DESC, j.rowid DESC")
COPY_TRIES = 4  # copies of bridge.db made before it counts as unknown, while a bridge keeps writing it
COPY_PAUSE = 0.05  # seconds between two copies
RECORD_WAIT = 3.0  # seconds agy's own record of a session being reopened is waited for (`agy_past_images`)
JOBS_UNKNOWN = "abc could not check whether a bridge job is running in agy session {id}, so it did not reopen it."
JOB_ORPHANED = ("The bridge that ran job {job} ended while the job was running, so its turn may still be running in "
                "agy session {id}, and abc did not reopen it. Once that turn has ended, resume the session with a "
                "bridge job given confirm_prior_job_id={job}; abc can open it after that.")
JOB_UNSETTLED = ("Bridge job {job} was stopped, but its turn may still be running in agy session {id}, so abc did not "
                 "reopen it.")
SAFETY_BACKEND = "neon"  # the backend name the bridge keys an agy session's safety state by, as its jobs

# agy's refusal of a prompt written while a permission request waits (see Steering): both are checked.
WAITING_CODE = -32603
WAITING_TEXT = "waiting for a permission"
REFUSALS = 3  # a steer refused so this many times comes back failed
STOP_ASKED_SECONDS = 10.0  # a stop request the job has not ended by this long after was not taken
STOP_LEFT_SECONDS = 2 * stop_requests.WATCH_SECONDS  # once the rows are gone: how long a request is left to be taken
STOP_NOT_TAKEN = ("the bridge that runs it did not take the request, so the job may still be running (a bridge older "
                  "than this abc takes none)")
STOP_NOT_ENDED = "the bridge took the request, and the job has not ended yet"
RUN_BEGUN_SECONDS = 1.0  # a bridge run that waits for its job, with no ask in this long: agy has begun it
RETRY_WAIT = 1.0  # seconds a steer refused while no call was known to wait waits for agy's word on the permission

_OPTION_LABELS = {
    "allow_once": ("Yes", "allow_once"),
    "allow_always": ("Yes, always", "allow_always"),
    "reject_once": ("No", "deny"),
    "reject_always": ("No", "deny"),
}
_OUTPUT_RE = re.compile(r"(?:\A|\n)Command output:\n(.*)\Z", re.S)
_DRIVE_RE = re.compile(r"^/([A-Za-z]:)")
_FILE_LINK_RE = re.compile(r"\[[^\]\n]*\]\((file:[^)\s]+)\)")  # a Markdown link to a `file:` URL
AGY_OWN_FILES = "/antigravity-cli/brain/"  # the folder of agy's home where it keeps its plans and walkthroughs
_SLASH_RE = re.compile(r"/\S+")  # a user message that is one word starting with a slash (`/plan`)


@dataclass(eq=False)
class _Prompt:
    """One `session/prompt` of a turn: the message that opened it, a steer, or the note of a refusal."""

    text: str
    kind: str = "steer"  # "send", "steer" or "note"
    message_id: str | None = None  # the screen's id for a steer; None for the others
    order: int = 0  # when steer() or the note asked for it: held prompts are written in this order
    answered: bool = False  # its reply came
    answered_in_stop: bool = False  # its reply came after Stop was pressed
    likely: bool = False  # the prompt before it replied: agy's next act of its own, or its own reply, delivers it
    known: frozenset[str] = frozenset()  # the turn's calls when it became likely: their updates are not its acts
    delivered: bool = False  # agy has it (the message that opened the turn has it from the start)
    settled: bool = False  # its one outcome was given
    reason: str | None = None  # the `stopReason` of its reply
    error: str | None = None  # the error its reply carried, once it was delivered
    refusals: int = 0  # times agy refused it while a permission request waited
    images: tuple[dict[str, Any], ...] = ()  # its image blocks, written after its text each time it is written


@dataclass
class _Request:
    """A permission request shown to the user, until it is answered on the wire."""

    request_id: str  # abc's own id
    wire_id: RequestId  # agy's id, sent back unchanged
    item_id: str | None
    options: tuple[ApprovalOption, ...]
    shown: bool = True  # open on the screen: no ApprovalClosed yet


@dataclass(eq=False)
class _Setting:
    """One switch of the window's session, in line behind the ones asked for before it (see Switches)."""

    call: str  # "set_model", "set_effort" or "set_mode"
    value: str  # the model's base value, the level or the mode
    effort: str | None = None  # the level `set_model` was given: written on the model's reply, before the next switch
    written: bool = False  # on the wire: the next switch waits for its reply
    follows: bool = False  # the level a `set_model` was given, put in line on its own: that call's, not a call
    told: bool = False  # an outcome of the call went out (a `StateChanged` its reply made, or a `CallFailed`)
    answered: bool = False  # the model's reply is in: only the level `set_model` was given is still on its way


@dataclass
class _Text:
    """The text being streamed: its kind ("message" or "thinking"), abc's item id for it, its pieces."""

    kind: str
    item_id: str
    pieces: list[str] = field(default_factory=list)


@dataclass
class _Switch:
    """A session on its way: the one the start opens, or one `new_session` or `open_session` switches to, from the
    call until it is the window's (or refused). The window's own state does not change until then; what agy's replies
    say of the session is kept here."""

    call: str  # "start", "new_session" or "open_session"
    target: str | None  # the session's id; for a new one, None until agy names it
    loading: bool = False  # a `session/load` whose reply has not come: its replayed updates are kept in `replay`
    opened: bool = False  # agy has the session open (its `session/new` or `session/load` was answered)
    replay: list[dict[str, Any]] = field(default_factory=list)
    record: agy_past_images.Record | None = None  # agy's own record of it, read before the load: its past images
    history: SessionHistory | None = None  # built from `replay` (and `record`) as soon as the load is answered
    held: list[dict[str, Any]] = field(default_factory=list)  # its updates after the reply, applied once it is ready
    early: list[tuple[str, dict[str, Any]]] = field(default_factory=list)  # updates before agy named a new session
    folder: str | None = None  # the folder agy keeps it in, when a list already said (as agy writes it)
    lookup: _Lookup | None = None  # the list that tells its folder, written with the load
    fresh_instead: bool = False  # a new session at start in place of the one `--continue` asked for
    model: str | None = None
    effort: str | None = None
    mode: str | None = None
    models: tuple[ModelChoice, ...] = ()
    flat: dict[str, tuple[str, str]] = field(default_factory=dict)
    modes: tuple[Choice, ...] = ()
    name: str | None = None  # its name when abc knows it before agy says (the kept list)
    find_folder: bool = False  # its folder is not known: `session/list` follows once it is ready
    # False for a reopened session whose folder no list can tell (agy offers none): its folder is never known
    folder_findable: bool = True
    problems: list[ChatEvent] = field(default_factory=list)  # a value agy refused or does not offer
    after: list[ChatEvent] = field(default_factory=list)  # notices sent right after its SessionReady
    refused_mode: str | None = None  # the start's mode, when agy refused it
    carried: _Setting | None = None  # a `/mode` written to the session left, unanswered, decided by this one instead
    late: Callable[[], None] | None = None  # that `/mode`'s reply, kept while the switch is on its way
    asked_modes: list[_Setting] = field(default_factory=list)  # the `/mode`s in line it takes: one outcome each


@dataclass(eq=False)
class _Lookup:
    """A `session/list` written to learn the folder of the session the window opens (see Sessions): while it is on
    its way the window's prompts are held."""

    session_id: str
    generation: int
    done: bool = False  # answered, failed, or given up on
    folder: str | None = None  # what it said, when it came before the session was ready
    title: str | None = None
    timer: asyncio.TimerHandle | None = None


@dataclass(frozen=True)
class _JobSession:
    """An agy session a bridge job made or reopened (see Bridge jobs)."""

    running: bool  # a job of it is queued or running
    name: str | None  # the job's own name: its label, else the first line of its prompt
    unsettled: str | None = None  # the stopped job whose turn may still run at agy, as the bridge's check says
    ended: bool = False  # that job did not stop: its bridge process ended while it ran (`JOB_ORPHANED`)


@dataclass(frozen=True)
class _Row:
    """One session of agy's list in this folder, as the picker shows it (`current` is set when a page is sent)."""

    session_id: str
    name: str | None
    used_at: float | None
    job: bool


class AgyOrchestrator:
    """`Orchestrator` for agy over `agy acp`. See the module docstring.

    `command` is the argv that starts agy (a test passes a stand-in script); the route's arguments are added after
    it. Without it agy is found the way the bridge finds it, at start: `agy_bin`, else the program the bridge's
    `AGENT_BRIDGE_AGY_BIN` names, else `agy` on PATH. `base_env` replaces this process's
    environment as the base of the child's. `agy_args` are more agy flags, written after the route's own and before
    the session's `extra_args` (a live check passes `--gemini-dir <temp>`). `wire_log` is called with
    `("in"|"out", object)` for every JSON line read or written. `bridge_state_dir` is the bridge's state folder,
    whose `bridge.db` is read (only read) for the bridge's own agy jobs (see Bridge jobs); with None no job is
    known. `folder_wait_seconds` is how long prompts wait for the list that tells a reopened session's folder,
    `reply_wait_seconds` how long a session list and the `session/new` of `/clear` are waited for.
    `usage_command` is the argv `USAGE_ARGS` go after to read the limits (a test passes a stand-in; by default the
    program the session was started with), and `limits_seconds` how long that read is given (see Limits).
    Nothing is read or started at construction.
    """

    name = "agy"

    def __init__(
        self,
        *,
        command: Sequence[str] | None = None,
        agy_bin: str | None = None,
        base_env: Mapping[str, str] | None = None,
        agy_args: Sequence[str] = (),
        wire_log: Callable[[str, Any], None] | None = None,
        close_grace_seconds: float = 3.0,
        bridge_state_dir: Path | None = None,
        folder_wait_seconds: float = FOLDER_WAIT,
        reply_wait_seconds: float = REPLY_WAIT,
        usage_command: Sequence[str] | None = None,
        limits_seconds: float = LIMITS_WAIT,
        mcp_seconds: float = mcp_edit.SECONDS,
    ) -> None:
        self._command = list(command) if command else None
        self._usage_command = list(usage_command) if usage_command else None
        self._limits_wait = limits_seconds
        self._program: list[str] = []  # the argv agy was started with, before the route's arguments
        self._child_env: dict[str, str] = {}  # the environment it was started in
        self._standing_told = False  # the line saying agy takes no standing line was shown (`_standing`)
        self._kept_told = False  # `KEEPS_ITS_OWN` was shown
        self._limits: asyncio.Task[None] | None = None  # the read of the limits running (see Limits)
        self._shutting = False  # `close()` has begun, before `_closing`: it waits for a Stop and for a read's end
        self._limits_ending: asyncio.Task[None] | None = None  # one agy's exit cancelled, until its process is gone
        self._agy_bin = agy_bin
        self._base_env = base_env
        self._agy_args = tuple(agy_args)
        self._wire_log = wire_log
        self._close_grace = close_grace_seconds
        self._bridge_state_dir = Path(bridge_state_dir) if bridge_state_dir is not None else None
        self._folder_wait = folder_wait_seconds
        self._reply_wait = reply_wait_seconds
        self._bridge = self._new_bridge()  # the bridge jobs agy starts, as task rows (see Bridge jobs as rows)
        self._old_bridges: list[BridgeTasks] = []  # those of the sessions this window left: awaited at the close
        self._runs: dict[str, asyncio.TimerHandle] = {}  # waited `run` calls just begun: shown unless agy asks first

        self._queue: asyncio.Queue[ChatEvent] = asyncio.Queue()
        self._peer: RpcPeer | None = None
        self._options: SessionOptions | None = None
        self._started = False
        self._closing = False
        self._ended = False
        self._shutdown_task: asyncio.Task[None] | None = None

        # the session
        self._ready = False
        self._session_id: str | None = None
        self._version: str | None = None
        self._agent_capabilities: dict[str, Any] = {}
        self._switch: _Switch | None = None  # the session on its way (see Sessions)
        self._generation = 0  # one more at each switch: a late reply that belongs to the session left is dropped
        self._cwd: str | None = None  # the session's folder, when agy keeps it in another than the window's
        self._listed: list[_Row] | None = None  # the last list of this folder's sessions, for its later pages
        self._known: dict[str, tuple[str | None, str | None]] = {}  # every listed session's folder and title
        self._lookup: _Lookup | None = None  # the list that tells the session's folder: prompts wait for it
        # whether the session's folder is known: false for a reopened session until a list has said where it works
        # (`known_folder`)
        self._cwd_known = True
        self._folders: dict[str, str] = {}  # each session of this window whose folder became known -> that folder
        self._models: tuple[ModelChoice, ...] = ()
        self._flat: dict[str, tuple[str, str]] = {}  # a flat model id -> its base value and level
        self._modes: tuple[Choice, ...] = ()
        self._model: str | None = None
        self._effort: str | None = None
        self._mode: str | None = None
        self._name: str | None = None
        self._wanted_model: str | None = None  # the model last asked for, while its reply is on its way
        self._wanted_effort: str | None = None  # the level last asked for, until it is answered or not written
        self._settings: list[_Setting] = []  # the switches asked for, in order; only the first is on the wire
        self._mode_hold: str | None = None  # a mode the session did not take: prompts wait until agy confirms one
        self._context: tuple[int, int] | None = None  # the last context reading: used, size
        self._tasks: set[asyncio.Task[Any]] = set()  # the adapter's own tasks (a read of the bridge's jobs)
        self._stops: set[asyncio.Task[None]] = set()  # stop requests still waited on (`_ask_stop`): a close awaits them

        # the turn
        self._turn_id: str | None = None
        self._turn_count = 0
        self._stopping = False
        self._stop_drain: asyncio.Future[None] | None = None  # the wait for agy to take the Stop's lines
        self._chain: list[_Prompt] = []  # the prompts written in the turn, in the order written
        self._held: list[_Prompt] = []  # steers and notes not written yet, in the order asked
        self._orders = 0
        self._tokens: dict[str, int] | None = None
        self._over_agents: str | None = None  # why abc stops the turn: too many sub-agents of agy's own
        self._text: _Text | None = None
        self._texts = 0
        self._calls: dict[str, dict[str, Any]] = {}  # the turn's tool calls by id, their fields merged
        self._shown: set[str] = set()  # calls whose start event went out
        self._done: set[str] = set()  # calls whose result went out
        self._waiting: set[str] = set()  # calls that wait for the user's approval: steers are held meanwhile
        self._parked: asyncio.TimerHandle | None = None  # held prompts wait for agy's word on a permission (`_park`)
        self._stall: asyncio.TimerHandle | None = None  # a refused steer waits on an answered call (`_check_stall`)
        self._waits: set[asyncio.TimerHandle] = set()  # the deadlines of calls waited for at most `_reply_wait`
        self._lists: set[object] = set()  # each `list_sessions` call whose outcome has not gone out
        self._requests: dict[str, _Request] = {}
        self._request_count = 0
        self._changes = mcp_edit.Changes(self._emit, mcp_seconds)  # `/mcp add` and `/mcp remove` (rule 16)
        self._base: list[str] | None = None  # the program `agy acp` was started with: its MCP commands use it

    # --- the Orchestrator methods -------------------------------------------------------------

    async def start(self, options: SessionOptions) -> None:
        if self._started:
            raise OrchestratorError("This session was already started.")
        self._started = True
        self._options = options
        wanted = (options.resume or "").strip()
        if wanted:  # a session a running bridge job holds is refused before agy is started at all
            problem = _job_problem(await self._jobs(), wanted)  # read off the event loop
            if self._ended or self._closing:
                return  # closed meanwhile: nothing is started
            if problem is not None:
                self._end("failed_to_start", None, problem)
                return
        configured = self._agy_bin or os.environ.get(AGY_BIN_ENV, "").strip() or None  # as the bridge reads it
        name = configured or "agy"
        try:
            if self._command:
                base = list(self._command)
            else:
                from agent_bridge.backends.agy import resolve_agy_command

                base = resolve_agy_command(configured)
        except Exception as exc:  # no agy on PATH, a configured binary that does not exist
            self._end("failed_to_start", None, f"could not start {name}: {type(exc).__name__}: {exc}")
            return
        skip = [SKIP_PERMISSIONS] if options.skip_permissions else []
        self._base = list(base)
        argv = [*base, *ROUTE_ARGS, *skip, *self._agy_args, *options.extra_args]
        self._program, self._child_env = list(base), child_env(self._base_env, options.env)
        self._peer = RpcPeer(
            name="agy",
            jsonrpc_field=True,
            on_notification=self._on_notification,
            on_request=self._on_request,
            on_unreadable=self._on_unreadable,
            on_exit=self._on_exit,
            wire_log=self._wire_log,
            close_grace_seconds=self._close_grace,
        )
        try:
            await self._peer.start(argv, cwd=options.cwd, env=self._child_env)
        except RpcStartError as exc:
            self._end("failed_to_start", None, str(exc))
            return
        from agent_bridge import __version__

        self._call(INITIALIZE, {
            "protocolVersion": PROTOCOL_VERSION,
            "clientCapabilities": {"fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False},
            "clientInfo": {"name": CLIENT_NAME, "title": CLIENT_NAME, "version": __version__},
        }, self._on_initialized)

    async def events(self) -> AsyncIterator[ChatEvent]:
        while True:
            event = await self._queue.get()
            yield event
            if isinstance(event, SessionEnded):
                return

    async def send(self, text: str, attachments: Sequence[ImageAttachment] = ()) -> None:
        """Opens a turn and writes its prompt: the text, then one image block per attachment (see A turn). An image
        that cannot be read raises before the turn is opened, and nothing is written."""
        self._require_settled()
        if self._turn_id is not None:
            raise Busy("A turn is still running.")
        images = self._image_blocks(attachments)
        self._turn_count += 1
        turn = f"t{self._turn_count}"
        self._turn_id = turn
        self._stopping = False
        self._tokens = None
        self._emit(TurnStarted(turn, "user"))
        prompt = _Prompt(text, kind="send", delivered=True, settled=True, images=images)
        if self._mode_hold is not None:  # agy refused the start's mode: the message waits for a mode agy confirms
            self._add_prompt(prompt)
            self._notice(HELD_FOR_MODE.format(mode=self._mode_hold), "adapter")
            return
        if self._lookup is not None:  # the session's folder is not known yet: the message waits for it
            self._add_prompt(prompt)
            self._notice(HELD_FOR_FOLDER, "adapter")
            return
        try:
            self._write_prompt(prompt)
        except RpcClosed as exc:
            raise OrchestratorError(f"agy is not running: {exc}") from exc  # on_exit ends the turn

    async def steer(self, message_id: str, text: str, attachments: Sequence[ImageAttachment] = ()) -> None:
        """Sends a message into the running turn and returns at once (see Steering): written now, or held while
        a call of the turn waits for the user's approval. Its images go with it wherever it goes; an image that
        cannot be read raises, and nothing is kept."""
        self._require_ready()
        if attachments and not self._capabilities().images:
            raise Unsupported(NO_IMAGES)
        if self._turn_id is None:
            self._emit(SteerReturned(message_id, "no_turn"))
            return
        if self._stopping:
            self._emit(SteerReturned(message_id, "stopped"))
            return
        self._add_prompt(_Prompt(text, message_id=message_id, images=self._image_blocks(attachments)))

    async def interrupt(self) -> None:
        if self._turn_id is None or self._stopping or self._ended or self._closing:
            return
        await self._stop()

    async def answer(
        self,
        request_id: str,
        option_id: str,
        *,
        edited_input: dict[str, Any] | str | None = None,
        message: str | None = None,
        answers: Mapping[str, Sequence[str]] | None = None,
    ) -> None:
        """Answers an open approval with one of agy's options, or `stop` (No, and stop the turn). agy takes no
        edited input and asks no questions, so `edited_input` and `answers` are not sent. A `message` with a No
        option is the note of the refusal (see Steering); with any other option it is not sent."""
        request = self._requests.get(request_id)
        if request is None or not request.shown:
            raise OrchestratorError(f"No open approval {request_id}.")
        option = next((o for o in request.options if o.id == option_id), None)
        if option is None:
            raise OrchestratorError(f"Approval {request_id} has no option {option_id!r}.")
        request.shown = False
        self._emit(ApprovalClosed(request_id, "answered"))  # before any await: the turn may end meanwhile
        if option_id == STOP:
            if self._turn_id is not None and not self._stopping:
                await self._stop()  # it answers this request `cancelled` with the others
            return
        self._requests.pop(request_id, None)
        peer = self._peer
        try:
            if peer is None:
                raise RpcClosed("agy is not running.")
            await peer.respond(request.wire_id, {"outcome": {"outcome": "selected", "optionId": option_id}})
        except RpcClosed as exc:
            raise OrchestratorError(f"agy is not running: {exc}") from exc
        note = message.strip() if isinstance(message, str) else ""
        if note and option.kind == "deny":
            self._send_note(note)
        self._check_stall()

    async def set_model(self, model: str, effort: str | None = None) -> None:
        """Switches the model; with an `effort`, that level on the reply. A flat id (`gemini-4-hydrogen-low`) is
        its base model and its level, unless `effort` names another. Raises for a model agy does not list or a
        level the model does not offer, and writes nothing. Written once the switches before it are answered."""
        self._require_settled()
        base, level = self._split_model(model)
        if base is None:
            raise OrchestratorError(NO_MODEL.format(model=model))
        effort = effort or level
        if effort is not None:
            self._check_effort(effort, base)
        self._wanted_model, self._wanted_effort = base, effort
        self._queue_setting(_Setting("set_model", base, effort))

    async def set_effort(self, effort: str) -> None:
        """Switches the thinking level, checked against the levels of the model last asked for, and again when it is
        written, against the model agy then has."""
        self._require_settled()
        self._check_effort(effort, self._wanted_model or self._model)
        self._wanted_effort = effort
        self._queue_setting(_Setting("set_effort", effort))

    async def set_mode(self, mode: str) -> None:
        self._require_settled()
        if not any(choice.id == mode for choice in self._modes):
            raise OrchestratorError(NO_MODE.format(mode=mode))
        self._queue_setting(_Setting("set_mode", mode))

    async def refresh_usage(self) -> None:
        raise Unsupported(NO_USAGE_READ)

    async def set_fast(self, on: bool) -> None:
        """agy offers no faster tier (`Capabilities.fast` is None, contract rule 17)."""
        raise Unsupported(NO_FAST)

    async def read_limits(self) -> None:
        """Starts `agy usage --json` and returns at once (see Limits): one `UsageUpdated` or `CallFailed` follows."""
        self._require_running()
        if self._shutting:  # `close()` has begun: it has ended the read that ran, and starts no other
            raise OrchestratorError(NOT_RUNNING)
        if self._limits is not None:
            raise Busy(LIMITS_BUSY)
        self._limits = asyncio.ensure_future(self._read_limits())

    async def _read_limits(self) -> None:
        try:
            outcome = await self._run_usage()
        except asyncio.CancelledError:
            raise  # ended by `close()` or agy's exit, which give it its outcome
        except Exception as exc:  # noqa: BLE001 - the program could not be started
            plain = exc.strerror if isinstance(exc, OSError) and exc.strerror else str(exc) or type(exc).__name__
            outcome = CallFailed("read_limits", LIMITS_NOT_RUN.format(error=plain))
        if self._limits is asyncio.current_task():
            self._limits = None
            if isinstance(outcome, UsageUpdated) and self._own_folder():
                self._emit(Notice(LIMITS_DEFAULT_ACCOUNT))  # before the figures: they are not this folder's
            self._emit(outcome)

    def _own_folder(self) -> bool:
        """Whether the session was started in an agy folder of its own (`--gemini-dir`), which `agy usage` cannot
        be pointed at."""
        words = (*self._agy_args, *self._options.extra_args)
        return any(word == "--gemini-dir" or word.startswith("--gemini-dir=") for word in words)

    async def _run_usage(self) -> ChatEvent:
        """The side process, read to its end within `limits_seconds`; ended, with its tree, however this ends."""
        from agent_bridge.process_control import close_transport, communicate_managed, spawn_managed_process

        assert self._options is not None
        proc, managed = await spawn_managed_process(
            *(self._usage_command or self._program), *USAGE_ARGS, cwd=self._options.cwd,
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            env=self._child_env)
        try:
            out, err, _ = await communicate_managed(proc, managed, timeout=self._limits_wait)
        except (TimeoutError, asyncio.TimeoutError):  # communicate_managed ended the process
            return CallFailed("read_limits", LIMITS_UNANSWERED.format(seconds=self._limits_wait))
        finally:
            close_transport(proc)
        if proc.returncode != 0:
            first = next((line.strip() for line in err.decode("utf-8", "replace").splitlines() if line.strip()), "")
            why = f": {first[:200]}" if first else ""
            return CallFailed("read_limits", LIMITS_EXIT.format(code=proc.returncode, why=why))
        return agy_limits(out.decode("utf-8", "replace"))

    async def _stop_limits(self) -> None:
        """A read still running at the end: its process is ended, then its one outcome goes out (contract rule 15)."""
        task, self._limits = self._limits, None
        ending, self._limits_ending = self._limits_ending, None  # one agy's exit ended: its process is gone first
        if task is not None:  # its outcome first: agy may exit while the process is ended, and end the session
            self._emit(CallFailed("read_limits", LIMITS_ENDED))
        for running in (task, ending):
            if running is None:
                continue
            running.cancel()
            try:
                await running
            except (asyncio.CancelledError, Exception):  # noqa: BLE001 - ended, which is what was wanted
                pass

    async def stop_task(self, task_id: str) -> None:
        """Stops a bridge job agy started (see Bridge jobs as rows). Nothing else agy runs can be stopped alone."""
        if task_id not in self._bridge.tasks:
            raise Unsupported(NOT_YET)
        self._bridge.stop(task_id)

    async def run_command(self, name: str, argument: str = "") -> None:
        raise Unsupported(NOT_YET)

    async def new_session(self) -> None:
        """Leaves the session for a fresh one in the same window and returns at once (see Sessions): `session/new`,
        then the window's model, effort and mode where agy's reply differs, then `session/close` of the session
        left and `SessionReady` with the new id. A refusal is one `CallFailed("new_session")`."""
        self._require_sessions()
        self._changes.check_no_apply()  # a change being written: the window stays (contract rule 16)
        switch = _Switch("new_session", None)
        self._switch = switch
        self._call(NEW_SESSION, {"cwd": self._window_cwd(), "mcpServers": [], **self._standing(switch)},
                   lambda reply: self._switch_started(switch, reply),
                   on_error=lambda error: self._switch_refused(switch, NEW_REFUSED.format(
                       message=error.message or "no reason given")),
                   fail=self._fail_of(switch),
                   on_timeout=lambda message: self._switch_refused(switch, NEW_REFUSED.format(message=message)),
                   on_late=self._close_late_session)

    async def open_session(self, session_id: str) -> None:
        """Leaves the session for the saved session `session_id` in the same window and returns at once (see
        Sessions): `session/load`, its replay kept, then as `new_session` does, then its `SessionHistory`. A session
        a running bridge job holds is refused with nothing written; a refusal is one `CallFailed("open_session")`."""
        self._require_sessions()
        self._changes.check_no_apply()  # a change being written: the window stays (contract rule 16)
        wanted = session_id.strip()
        if not wanted:
            raise OrchestratorError(NO_SESSION_ID)
        if wanted == self._session_id:
            raise OrchestratorError(SAME_SESSION.format(id=wanted))
        listed = next((row for row in self._listed or () if row.session_id == wanted), None)
        folder, title = self._known.get(wanted, (None, None))  # any folder's session a list named
        switch = _Switch("open_session", wanted, name=listed.name if listed is not None else title,
                         folder=folder, find_folder=wanted not in self._known,
                         folder_findable=folder is not None or wanted not in self._known)
        self._switch = switch  # on its way from here: the other calls are Busy while the bridge's jobs are read
        self._spawn(self._check_then_load(switch))

    async def _check_then_load(self, switch: _Switch, *, list_too: bool = False) -> None:
        """The bridge's jobs, read off the event loop right before the load, for `open_session` and `--resume`
        (whose jobs were read before agy was started too): a session one of them holds, one the bridge would not
        resume, or one abc cannot tell about, is refused with nothing written (the start fails). With `list_too`
        the list that tells the session's folder is written beside the load. agy's own record of the session (its
        past images) is read first, so that the jobs stay the last thing read before the load."""
        assert switch.target is not None
        record = await self._past_images(switch.target)
        if self._ended or self._closing or (switch.call != "start" and self._switch is not switch):
            return
        switch.record = record
        jobs = await self._jobs()
        if self._ended or self._closing or (switch.call != "start" and self._switch is not switch):
            return
        problem = _job_problem(jobs, switch.target)
        if problem is not None:
            if switch.call == "start":
                self._fail_start(problem)
            else:
                self._switch_refused(switch, problem)
            return
        self._load(switch)
        if list_too:
            switch.lookup = self._find_folder(switch.target)

    def known_folder(self, session_id: str | None) -> str | None:
        """The folder the session `session_id` works in, once abc knows it (see Sessions); None while a reopened
        session's list is on its way, and for good when no list named its folder. A session the window has left keeps
        the folder it was known to have. Reads only and sends nothing: the work record asks it (`record.SessionRecord`),
        maybe only once the window has moved on."""
        if session_id and session_id == self._session_id and self._ready and self._cwd_known:
            return self._cwd or self._window_cwd()
        # a session the window has left since its folder became known (`/new` right after a list that confirmed it)
        return self._folders.get(session_id or "")

    def _folder_now_known(self, known: bool) -> None:
        """Whether the window's session's folder is known (`known_folder`), kept for that session when it is."""
        self._cwd_known = known
        if known and self._session_id:
            self._folders[self._session_id] = self._cwd or self._window_cwd()

    async def list_sessions(self, cursor: str | None = None) -> None:
        """One page of this folder's saved sessions, newest first, `SESSIONS_PAGE` at a time, and returns at once:
        one `SessionList`, or one `CallFailed("list_sessions")`. The first page writes `session/list`; agy gives every
        session at once, so the later pages are served from it with no call (see Sessions)."""
        self._require_sessions()
        if cursor is not None:
            offset = int(cursor) if cursor.isdigit() else 0
            if self._listed is None or not 0 < offset < len(self._listed) or offset % SESSIONS_PAGE:
                self._emit(CallFailed("list_sessions", NO_PAGE.format(cursor=cursor)))
                return
            self._emit(self._page(cursor, offset))
            return

        generation = self._generation
        call = object()
        self._lists.add(call)

        def refused(message: str, line: str = LIST_REFUSED) -> None:
            if call in self._lists:  # one outcome: a reply after the wait, or after the end, is dropped
                self._lists.discard(call)
                self._emit(CallFailed("list_sessions", line.format(message=message)))

        def listed(reply: Reply) -> None:
            self._remember(reply.result)
            self._spawn(self._finish_list(reply.result, jobs, generation, refused, call))  # the reader goes on

        self._call(LIST_SESSIONS, {"cwd": self._window_cwd()}, listed,
                   on_error=lambda error: refused(error.message or "no reason given"), fail=refused,
                   on_timeout=lambda message: refused(message, LIST_UNANSWERED))
        jobs = self._spawn(self._jobs())  # read while agy lists

    async def _finish_list(self, listed: Any, jobs: asyncio.Task[dict[str, _JobSession] | None], generation: int,
                           refused: Callable[[str], None], call: object) -> None:
        """The first page of the picker, once the bridge's jobs are read: in a task of its own, so that agy's other
        lines are read meanwhile. A list asked for in a session the window has left by then is not kept: one line
        says so, as the screen waits for one outcome."""
        known = await jobs
        if self._ended or self._closing or call not in self._lists:
            return  # the end gives it its outcome
        if generation != self._generation:
            self._lists.discard(call)
            self._emit(CallFailed("list_sessions", LIST_STALE))
            return
        try:
            self._listed = _rows(listed, self._window_cwd(), known or {})
        except Exception as exc:  # the peer is not here to swallow it: say so
            refused(f"abc could not read agy's reply to {LIST_SESSIONS}: {type(exc).__name__}: {exc}")
            return
        self._lists.discard(call)
        self._emit(self._page(None, 0))

    def _page(self, cursor: str | None, offset: int) -> SessionList:
        """One page of the kept list, `current` marking the window's session as it is now."""
        rows = self._listed or []
        end = offset + SESSIONS_PAGE
        sessions = tuple(SessionInfo(row.session_id, name=row.name, used_at=row.used_at,
                                     made_by=BRIDGE_JOB if row.job else None,
                                     current=row.session_id == self._session_id)
                         for row in rows[offset:end])
        return SessionList(sessions, cursor, str(end) if end < len(rows) else None)

    # --- the agent's own MCP servers (see MCP servers) ------------------------------------------

    def _require_mcp(self) -> list[str]:
        self._require_settled()
        if self._turn_id is not None:
            raise Busy(mcp_edit.MCP_TURN)
        self._changes.check_free()
        assert self._base is not None
        if mcp_edit.batch_launcher(self._base[0]):
            raise OrchestratorError(mcp_edit.BATCH.format(program=self._base[0]))
        return self._base

    def _mcp_argv(self, base: list[str], change: McpChange) -> list[str]:
        """agy's own command for the change: its options before the name, and `--` before a command that, or an
        argument of which, starts with `-`. None of the arguments abc starts agy with: agy 1.5.27 refuses
        `--gemini-dir` after `mcp add`, `mcp remove` and `mcp list`."""
        if change.action == "remove":
            return [*base, "mcp", "remove", change.name]
        flags: list[str] = []
        for key, value in change.env:
            flags += ["--env", f"{key}={value}"]
        for key, value in change.headers:
            flags += ["--header", f"{key}: {value}"]
        if change.url:
            return [*base, "mcp", "add", *flags, change.name, change.url]
        target = [change.command or "", *change.args]
        dash = ["--"] if any(word.startswith("-") for word in target) else []
        return [*base, "mcp", "add", *flags, change.name, *dash, *target]

    async def prepare_mcp_change(self, change: McpChange) -> None:
        """`agy mcp list` for whether the name is there, then what would be run. Writes nothing."""
        base = self._require_mcp()
        mcp_edit.check(change)
        if change.scope is not None:
            raise OrchestratorError(MCP_NO_SCOPE)
        assert self._options is not None
        change_id = self._changes.begin_prepare(change, MCP_LIST_ENDED)
        argv = [*base, "mcp", "list"]
        env = child_env(self._base_env, self._options.env)
        task = asyncio.create_task(self._mcp_list(change_id, change, base, argv, env, self._options.cwd))
        self._changes.attach(change_id, task)
        self._changes.bound(change_id, "", then=lambda: self._mcp_prepared(change_id, change, base, None,
                                                                           MCP_LIST_UNANSWERED))

    async def _mcp_list(self, change_id: str, change: McpChange, base: list[str], argv: list[str],
                        env: dict[str, str], cwd: str) -> None:
        listed, why = await _list_mcp(argv, env, cwd, change)
        self._mcp_prepared(change_id, change, base, listed, why)

    def _mcp_prepared(self, change_id: str, change: McpChange, base: list[str], replaces: bool | None,
                      why: str | None) -> None:
        if not self._changes.live(change_id):
            return
        shown = self._mcp_argv(base, mcp_edit.masked(change))  # built from the masked change: no value to miss
        lines = [MCP_RUNS.format(command=mcp_edit.shown_words(["agy", *shown[len(base):]])), MCP_FILE]
        if change.env or change.headers:
            lines.append(MCP_ON_COMMAND_LINE)
        if self._own_folder():
            lines.append(MCP_OTHER_FOLDER)  # the change is real, and this session's agy never sees it
        else:
            lines.append(MCP_NEXT_START if change.action == "add" else MCP_GONE_NEXT_START)
        if why is not None:
            lines.append(MCP_UNKNOWN.format(why=why))  # `why` is agy's text, masked and cut where it was read
        self._changes.ready(change_id, McpChangeReady(change_id, tuple(lines), replaces, "next_session"), replaces)

    async def apply_mcp_change(self, change_id: str) -> None:
        """`agy mcp list` again, then agy's own `mcp add` or `mcp remove`, each bounded; the outcome comes as one
        `McpChanged` or one `CallFailed`. agy's add replaces a server of that name without a word, so the list is read
        again first: when whether the name is there is no longer what the question said, or the list that worked
        then fails now, nothing is written. A question that said abc could not tell goes on."""
        base = self._require_mcp()
        assert self._options is not None
        change, asked = self._changes.begin_apply(change_id, MCP_LIST_ENDED)
        env = child_env(self._base_env, self._options.env)
        task = asyncio.create_task(self._run_mcp(change_id, change, asked, base, env, self._options.cwd))
        self._changes.attach(change_id, task)
        self._changes.bound(change_id, MCP_RELIST_UNANSWERED)

    async def _run_mcp(self, change_id: str, change: McpChange, asked: bool | None, base: list[str],
                       env: dict[str, str], cwd: str) -> None:
        changes = self._changes

        def failed(line: str) -> None:
            changes.finish(change_id, CallFailed(mcp_edit.APPLY, line))

        listed, why = await _list_mcp([*base, "mcp", "list"], env, cwd, change)
        if asked is not None and why is not None:
            failed(MCP_RELIST_FAILED.format(why=why))
            return
        if asked is not None and listed != asked:
            failed(MCP_CHANGED_SINCE)
            return
        changes.on_end(change_id, MCP_RUN_ENDED)
        changes.bound(change_id, MCP_RUN_UNANSWERED)
        try:
            result = await mcp_edit.run_side(self._mcp_argv(base, change), cwd=cwd, env=env)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # the command could not be started: nothing was run
            failed(MCP_RUN_FAILED.format(message=mcp_edit.agent_text(f"{type(exc).__name__}: {exc}", change)))
            return
        first = mcp_edit.first_line(result.out)
        expected = "Added MCP server " if change.action == "add" else "Removed MCP server "
        if result.code == 0 and first.startswith(expected):
            said = (mcp_edit.agent_text(first, change), MCP_NEXT_START if change.action == "add" else
                    MCP_GONE_NEXT_START)
            changes.finish(change_id, McpChanged(change_id, said))
            return
        agent = first or mcp_edit.first_line(result.err)
        failed(mcp_edit.agent_text(agent, change) if agent else MCP_NO_OUTPUT.format(code=result.code))

    async def close(self) -> None:
        if self._shutdown_task is None:
            self._shutdown_task = asyncio.ensure_future(self._shutdown("closed", None))
        await asyncio.shield(self._shutdown_task)

    # --- start-up -----------------------------------------------------------------------------

    def _call(self, method: str, params: Any, on_reply: Callable[[Reply], Any],
              on_error: Callable[[RpcError], Any] | None = None, *,
              fail: Callable[[str], None] | None = None, on_timeout: Callable[[str], None] | None = None,
              on_late: Callable[[Reply], None] | None = None) -> None:
        """A request of the start or of a switch. An error reply goes to `on_error`, or ends the start; a reply that
        cannot be read ends the start too, or with `fail` the switch, since the peer would swallow the exception and
        leave either hanging. With `on_timeout` the reply is waited for `reply_wait_seconds` at most: then
        `on_timeout` gets the line, and a reply that comes later goes only to `on_late`, if given."""
        assert self._peer is not None
        timer: asyncio.TimerHandle | None = None
        over = False

        def timed_out() -> None:
            nonlocal over
            self._waits.discard(timer)  # type: ignore[arg-type]
            if self._ended or self._closing or on_timeout is None:
                return
            over = True
            on_timeout(NO_REPLY.format(seconds=self._reply_wait))

        async def handle(reply: Reply) -> None:
            if timer is not None:
                timer.cancel()
                self._waits.discard(timer)
            if self._ended or self._closing:
                return
            if over:
                if on_late is not None:
                    on_late(reply)
                return
            try:
                if reply.error is not None:
                    if on_error is None:
                        self._fail_start(f"agy refused {method}: {reply.error.message}")
                        return
                    await _maybe(on_error(reply.error))
                    return
                await _maybe(on_reply(reply))
            except Exception as exc:
                what = f"{type(exc).__name__}: {exc}"
                if fail is None:
                    self._fail_start(f"agy start-up failed at {method}: {what}")
                else:
                    fail(f"abc could not read agy's reply to {method}: {what}")

        try:
            self._peer.request(method, params, on_reply=handle)
        except RpcClosed:
            return  # the process is gone; `on_exit` reports it
        if on_timeout is not None:
            timer = asyncio.get_running_loop().call_later(self._reply_wait, timed_out)
            self._waits.add(timer)

    def _close_late_session(self, reply: Reply) -> None:
        """A `session/new` answered after abc stopped waiting: the session it made is no one's, so it is closed."""
        result = reply.result if isinstance(reply.result, dict) else {}
        session_id = _str(result.get("sessionId"))
        if session_id and reply.error is None:
            self._close_session(session_id)

    async def _on_initialized(self, reply: Reply) -> None:
        result = reply.result if isinstance(reply.result, dict) else {}
        version = result.get("protocolVersion")
        if version != PROTOCOL_VERSION:
            self._fail_start(OTHER_PROTOCOL.format(version=version))
            return
        capabilities = result.get("agentCapabilities")
        self._agent_capabilities = capabilities if isinstance(capabilities, dict) else {}
        info = result.get("agentInfo") if isinstance(result.get("agentInfo"), dict) else {}
        self._version = _str(info.get("version"))
        assert self._options is not None
        options, offered = self._options, self._capabilities()
        if options.resume:
            if not offered.resume:
                self._fail_start(CANNOT_REOPEN)
                return
            wanted = options.resume.strip()
            if not wanted:
                self._fail_start(NO_SESSION_ID)
                return
            switch = _Switch("start", wanted, find_folder=offered.sessions, folder_findable=offered.sessions)
            # read at start(), and again right before the load; with no option to write first, listed while agy loads
            self._spawn(self._check_then_load(switch, list_too=switch.find_folder and not (
                options.model or options.effort or options.mode)))
        elif options.continue_last:
            if not (offered.resume and offered.sessions):
                self._fail_start(CANNOT_REOPEN)
                return
            self._continue()
        else:
            self._start_new()

    def _start_new(self, after: Sequence[ChatEvent] = ()) -> None:
        """`session/new` at start; `after` is sent right after its `SessionReady`: the notice of a `--continue` that
        opens a new session in place of the one it looked for, which that `SessionReady` marks `fresh_instead`."""
        switch = _Switch("start", None, after=list(after), fresh_instead=bool(after))
        self._switch = switch
        self._call(NEW_SESSION, {"cwd": self._window_cwd(), "mcpServers": [], **self._standing(switch)},
                   lambda reply: self._switch_started(switch, reply),
                   on_error=lambda error: self._fail_start(SESSION_REFUSED.format(message=error.message)))

    def _continue(self) -> None:
        """`--continue`: the newest session of this folder that no bridge job made, else a new session with a notice
        saying why. The bridge's jobs are read once the list is answered, right before the load, off the reader."""

        def listed(reply: Reply) -> None:
            self._remember(reply.result)
            self._spawn(self._continue_with(reply.result))

        def unlisted(message: str) -> None:
            self._start_new([Notice(CONTINUE_UNLISTED.format(message=message))])

        self._call(LIST_SESSIONS, {"cwd": self._window_cwd()}, listed,
                   on_error=lambda error: unlisted(error.message or "no reason given"), on_timeout=unlisted)

    async def _continue_with(self, listed: Any) -> None:
        """The rest of `--continue`, in a task of its own so that the reader goes on while the jobs are read. Jobs
        abc cannot read leave it no way to tell a bridge job's session from the user's: a new session, and one
        notice saying so."""
        jobs = await self._jobs()
        if self._ended or self._closing:
            return
        try:
            if jobs is None:
                self._start_new([Notice(CONTINUE_UNCHECKED)])
                return
            rows = [row for row in _rows(listed, self._window_cwd(), jobs) if not row.job]
            if not rows:
                self._start_new([Notice(CONTINUE_NONE)])
                return
            record = await self._past_images(rows[0].session_id)
            if self._ended or self._closing:
                return
            # in this folder: no list after
            self._load(_Switch("start", rows[0].session_id, name=rows[0].name, record=record))
        except Exception as exc:  # nothing else would end the start
            self._fail_start(f"agy start-up failed at {LIST_SESSIONS}: {type(exc).__name__}: {exc}")

    def _load(self, switch: _Switch) -> None:
        """`session/load` of `switch.target`: agy replays the session's conversation first, kept in `switch.replay`,
        then replies as `session/new` does."""
        target = switch.target
        switch.loading = True
        self._switch = switch

        def loaded(reply: Reply) -> None:
            switch.loading, switch.opened = False, True
            # first: a replay that cannot be read refuses the switch
            switch.history = _history(_with_images(switch.replay, switch.record))
            self._switch_started(switch, reply)

        def refused(error: RpcError) -> None:
            if error.code == NOT_FOUND:
                message = NO_SUCH_SESSION.format(id=target)
            else:
                message = LOAD_REFUSED.format(id=target, message=error.message or "no reason given")
            if switch.call == "start":
                self._fail_start(message)
            else:
                self._switch_refused(switch, message)

        self._call(LOAD_SESSION, {"sessionId": target, "cwd": self._window_cwd(), "mcpServers": [],
                                  **self._standing(switch)}, loaded, refused, fail=self._fail_of(switch))

    def _standing(self, switch: _Switch) -> dict[str, Any]:
        """What `session/new` and `session/load` carry for abc's standing lines: the work record's
        (`record_cli.AGY_STANDING_LINE`) when it is on and shared (`share_note`), and how a lead starts sub-agents
        (`SessionOptions.agents_note`), and the skills and MCP servers agy has not got itself, as this session was told of them
        (`skills.Shown`): `_meta.antigravity.systemPrompt.append`, which agy appends to
        the session's own instructions (seen on agy 1.5.30, on both calls; on `initialize` and `session/prompt` it was
        not taken). Only when agy's `initialize` reply offers it (`agentCapabilities._meta.antigravity.systemPrompt.
        append`); when it does not, nothing is sent and one notice after the session's `SessionReady` says so, once
        in the window's life."""
        from agent_bridge.chat.record_cli import AGY_STANDING_LINE

        options = self._options
        told = [text for shown in ((options.skills, options.tools) if options is not None else ())
                if shown is not None and (text := shown.of(switch.target))]
        standing = [] if options is None else [*((AGY_STANDING_LINE,) if options.share_note else ()),
                                                *((options.agents_note,) if options.agents_note else ()), *told]
        if not standing:
            return {}
        meta = self._agent_capabilities.get("_meta")
        ours = meta.get("antigravity") if isinstance(meta, dict) else None
        prompt = ours.get("systemPrompt") if isinstance(ours, dict) else None
        if not (isinstance(prompt, dict) and prompt.get("append") is True):
            if not self._standing_told:
                self._standing_told = True
                switch.after.append(Notice(NO_STANDING_LINE if not options.agents_note else NO_LEAD_LINE.format(
                    recall=" nor of abc recall" if options.share_note else "")))
            return {}
        return {"_meta": {"antigravity": {"systemPrompt": {"append": "\n\n".join(standing)}}}}

    def _switch_started(self, switch: _Switch, reply: Reply) -> None:
        """The reply of `session/new` or `session/load`: what it says of the session is kept in `switch`, then the
        options are written where they differ. At start they are the options asked for, in a switch the window's."""
        result = reply.result if isinstance(reply.result, dict) else {}
        session_id = switch.target or _str(result.get("sessionId"))
        if not session_id:
            refused = (SESSION_REFUSED if switch.call == "start" else NEW_REFUSED).format(
                message="its reply named no session.")
            self._fail_of(switch, start=True)(refused)
            return
        switch.target, switch.opened = session_id, True
        early, switch.early = switch.early, []
        switch.held[:0] = [update for owner, update in early if owner == session_id]  # agy's order kept
        config = _list(result.get("configOptions"))
        models = result.get("models") if isinstance(result.get("models"), dict) else {}
        switch.models, switch.flat = _model_choices(config, _list(models.get("availableModels")))
        modes = result.get("modes") if isinstance(result.get("modes"), dict) else {}
        switch.modes = tuple(
            Choice(str(m["id"]), _str(m.get("name")) or str(m["id"]), _str(m.get("description")) or "")
            for m in _list(modes.get("availableModes")) if m.get("id"))
        switch.mode = _str(modes.get("currentModeId")) or _current(config, "mode")
        switch.model, switch.effort = _current(config, MODEL_OPTION), _current(config, LEVEL_OPTION)
        if switch.call == "start":
            assert self._options is not None
            self._session_id = session_id  # its updates are applied from here on, and shown once it is ready
            self._models, self._flat, self._modes = switch.models, switch.flat, switch.modes
            held, switch.held = switch.held, []
            self._apply_updates(held)
            self._set_up(switch, self._options.model, self._options.effort, self._options.mode,
                         lambda: self._now_ready(switch))
        else:
            model, effort = self._asked()
            self._set_up(switch, model, effort, self._asked_mode(switch), lambda: self._switch_done(switch))

    def _asked(self) -> tuple[str | None, str | None]:
        """The window's model and effort as last asked for, for the session switched to: a model or level whose
        reply is still on its way counts, and after a model asked for with no level agy picks the level."""
        model = self._wanted_model or self._model
        if self._wanted_effort is not None:
            return model, self._wanted_effort
        if model != self._model:
            return model, None
        return model, self._effort

    def _asked_mode(self, switch: _Switch) -> str | None:
        """The window's mode as last asked for, for the session switched to: the last `/mode` in line, also one
        already written whose reply has not come, else the mode a hold waits for, else the window's mode. Every
        `/mode` in line is the switch's (`switch.asked_modes`): once it is confirmed each ends in one outcome there,
        the last one as the new session took it, any before it replaced by it; one already written is
        `switch.carried`, so the reply of the session left changes nothing there. They stay in line until the
        switch is confirmed: a refused switch leaves them to the window's session."""
        in_line = [s for s in self._settings if s.call == "set_mode"]
        if not in_line:
            return self._mode_hold or self._mode
        switch.asked_modes = in_line
        switch.carried = next((s for s in in_line if s.written), None)
        return in_line[-1].value

    def _set_up(self, switch: _Switch, model: str | None, effort: str | None, mode: str | None,
                done: Callable[[], None]) -> None:
        """The model, then the effort, then the mode for the session `switch` names, each written once the one
        before is answered and only when it differs from what agy's replies say. A value abc can tell agy does not
        offer is not written, and one agy refuses is left as agy has it: either way one `CallFailed` is kept for
        after its `SessionReady`, and the set-up goes on."""
        if not model:
            self._set_up_effort(switch, effort, mode, done)
            return
        base, level = _split_model(model, switch.models, switch.flat)  # what this session offers
        effort = effort or level
        if base is None:
            switch.problems.append(CallFailed("set_model", NO_MODEL.format(model=model)))
            self._set_up_effort(switch, effort, mode, done)
            return
        if base == switch.model:
            self._set_up_effort(switch, effort, mode, done)
            return

        def refused(error: RpcError) -> None:
            switch.problems.append(CallFailed("set_model", SWITCH_REFUSED.format(what="model",
                                                                                 message=error.message)))
            self._set_up_effort(switch, effort, mode, done)

        def answered(reply: Reply) -> None:
            _apply_to(switch, reply)
            self._set_up_effort(switch, effort, mode, done)

        self._call(SET_OPTION, self._option_params(MODEL_OPTION, base, switch.target), answered, refused,
                   fail=self._fail_of(switch))

    def _set_up_effort(self, switch: _Switch, effort: str | None, mode: str | None, done: Callable[[], None]) -> None:
        if not effort or effort == switch.effort:
            self._set_up_mode(switch, mode, done)
            return
        problem = _effort_problem(effort, switch.model, switch.models)
        if problem is not None:
            switch.problems.append(CallFailed("set_effort", problem))
            self._set_up_mode(switch, mode, done)
            return

        def refused(error: RpcError) -> None:
            switch.problems.append(CallFailed("set_effort", SWITCH_REFUSED.format(what="thinking level",
                                                                                  message=error.message)))
            self._set_up_mode(switch, mode, done)

        def answered(reply: Reply) -> None:
            _apply_to(switch, reply)
            self._set_up_mode(switch, mode, done)

        self._call(SET_OPTION, self._option_params(LEVEL_OPTION, effort, switch.target), answered, refused,
                   fail=self._fail_of(switch))

    def _set_up_mode(self, switch: _Switch, mode: str | None, done: Callable[[], None]) -> None:
        """The mode, last. At start, one the session does not list, or that agy refuses, leaves the session in agy's
        own mode (perhaps auto): messages then wait until agy confirms a mode the user picks (see Start-up), and so
        does a switch made while they wait. Any other switch is refused then: the window keeps its session and its
        mode (contract rule 13), and the session it opened is closed."""
        if not mode or mode == switch.mode:
            done()
            return
        keep = switch.call != "start" and self._mode_hold is None
        where = "the new session" if switch.call == "new_session" else f"session {switch.target}"
        if not any(choice.id == mode for choice in switch.modes):
            if keep:
                self._switch_refused(switch, SWITCH_NO_MODE.format(where=where, mode=mode))
                return
            switch.problems.append(CallFailed("set_mode", NO_MODE.format(mode=mode)))
            switch.refused_mode = mode
            done()
            return

        def refused(error: RpcError) -> None:
            if keep:
                self._switch_refused(switch, SWITCH_MODE_REFUSED.format(where=where, mode=mode,
                                                                        message=error.message or "no reason given"))
                return
            switch.problems.append(CallFailed("set_mode", SWITCH_REFUSED.format(what="mode", message=error.message)))
            switch.refused_mode = mode
            done()

        def answered(reply: Reply) -> None:
            switch.mode = mode
            done()

        self._call(SET_MODE, {"sessionId": switch.target, "modeId": mode}, answered, refused,
                   fail=self._fail_of(switch))

    def _now_ready(self, switch: _Switch) -> None:
        """The start is done: `SessionReady`, a reopened session's history, the notices of `--continue`, the last
        context reading, the start's problems and the skip notice. For `--resume` the list that tells the session's
        folder was written with the load, or is written now, after the options; until it is answered prompts wait,
        and one written with the load that already failed is one line here.
        The history was built on the load's reply: a replay that cannot be read failed the start there."""
        assert self._options is not None
        history = switch.history
        lookup = switch.lookup
        if switch.find_folder and lookup is None:
            lookup = self._find_folder(switch.target)
        self._switch = None
        self._model, self._effort, self._mode = switch.model, switch.effort, switch.mode
        self._mode_hold = switch.refused_mode
        self._name = self._name or switch.name
        moved = self._take_folder(lookup.folder, lookup.title) if lookup is not None and lookup.done else False
        self._ready = True
        self._folder_now_known(_folder_known(switch, lookup))
        self._send_ready(history_follows=history is not None, fresh_instead=switch.fresh_instead)
        if history is not None:
            self._emit(history)
        for event in switch.after:
            self._emit(event)
        if self._context is not None:
            self._emit(UsageUpdated(context_used=self._context[0], context_size=self._context[1]))
        for event in switch.problems:
            self._emit(event)
        if self._options.skip_permissions:
            self._emit(Notice(SKIPPING))
        if not (self._options.bridge_server and self._options.own_agents) and not self._kept_told:
            self._kept_told = True
            self._emit(Notice(KEEPS_ITS_OWN))
        if moved:
            self._emit(Notice(MOVED.format(folder=self._cwd)))
        elif lookup is not None and lookup.done and lookup.folder is None:
            self._emit(Notice(FOLDER_UNKNOWN))  # the list written with the load failed, or named no folder in time
        if lookup is not None and not lookup.done:
            self._lookup = lookup

    def _fail_start(self, message: str) -> None:
        if self._shutdown_task is None and not self._ended:
            self._closing = True  # nothing more is handled; the task closes the process, then ends the session
            self._shutdown_task = asyncio.ensure_future(self._shutdown("failed_to_start", message))

    def _fail_of(self, switch: _Switch, *, start: bool = False) -> Callable[[str], None] | None:
        """How a reply of `switch` that cannot be read ends it: the start fails (None, or `_fail_start` with
        `start`), a switch is refused."""
        if switch.call == "start":
            return self._fail_start if start else None
        return lambda message: self._switch_refused(switch, message)

    def _send_ready(self, *, history_follows: bool = False, fresh_instead: bool = False) -> None:
        """`SessionReady` as things stand. `history_follows` only on the one that opens a session whose
        `SessionHistory` is emitted right after it, `fresh_instead` only on a new one in place of the one
        `--continue` looked for (contract rule 11)."""
        assert self._options is not None
        self._emit(SessionReady(
            session_id=self._session_id,
            model=self._model,
            effort=self._effort,
            mode=self._mode,
            cwd=self._cwd or self._options.cwd,
            capabilities=self._capabilities(),
            orchestrator=self.name,
            version=self._version,
            name=self._name,
            history_follows=history_follows,
            fresh_instead=fresh_instead,
        ))

    def _capabilities(self) -> Capabilities:
        # `efforts` stays empty: it is for models that list none, and the Orchestrators offer no level at all.
        offered = self._agent_capabilities
        sessions = offered.get("sessionCapabilities")
        sessions = sessions if isinstance(sessions, dict) else {}
        prompts = offered.get("promptCapabilities")
        prompts = prompts if isinstance(prompts, dict) else {}
        return Capabilities(
            models=self._models, modes=self._modes,
            plan_mode_id=PLAN if any(m.id == PLAN for m in self._modes) else None,
            switch_model=True, switch_effort=True, switch_mode=True, images=prompts.get("image") is True,
            interrupt=True,
            resume=offered.get("loadSession") is True, context_meter=True, slash_passthrough=False,
            background_tasks=True, stop_task=True, steer=True, run_command=False,
            sessions=sessions.get("load") is not None and sessions.get("list") is not None,
            # Each mode agy is known to list asks or plans (its skip is a start flag, reported as mode `default`).
            # One it lists that abc does not know is not offered for saving: abc cannot tell what it asks.
            unattended_modes=tuple(m.id for m in self._modes if m.id not in AGY_ASKING_MODES),
            mcp_edit=True,
        )

    # --- sessions in one window ---------------------------------------------------------------

    def _switch_done(self, switch: _Switch) -> None:
        """The switch is confirmed: the session left is closed (its reply is not read), everything of it is reset,
        and `SessionReady` goes out with the new id (and the folder a list already gave), then an opened session's
        history, the problems of the set-up and the session's own updates that came on the way; then, for a session
        no list named, the list that tells its folder. The history was built on the load's reply: a replay that
        cannot be read refused the switch there, with the window still in its session."""
        history = switch.history
        old = self._session_id
        self._switch = None
        self._generation += 1
        self._close_session(old)
        self._text = None
        self._calls.clear()
        self._shown.clear()
        self._done.clear()
        self._waiting.clear()
        self._requests.clear()
        self._end_lookup()
        self._changes.drop()  # a change prepared in the session left is confirmed again (contract rule 16)
        self._name, self._context, self._listed, self._cwd = switch.name, None, None, None
        self._wanted_model = self._wanted_effort = None  # a reply of the session left is not applied
        # the model and level calls in line with no outcome yet: the session switched to decides them (below)
        options = [s for s in self._settings if s.call != "set_mode" and not s.follows and not s.told]
        self._settings.clear()  # what was in line went to the new session's set-up (`_asked`, `_asked_mode`)
        self._session_id = switch.target
        self._bridge.shut()  # the rows were the session's that is left
        self._old_bridges.append(self._bridge)
        self._bridge = self._new_bridge()
        self._model, self._effort, self._mode = switch.model, switch.effort, switch.mode
        self._mode_hold = switch.refused_mode  # the set-up asked for the mode a hold waited for, if there was one
        self._models, self._flat, self._modes = switch.models, switch.flat, switch.modes
        moved = self._take_folder(switch.folder, None)
        self._folder_now_known(_folder_known(switch, None))
        self._send_ready(history_follows=history is not None)
        if history is not None:
            self._emit(history)
        # each `/mode` the switch took ends in one outcome (contract rule 8), in the order asked: one the new session
        # is in is confirmed; one before the last that it is not in was replaced by the last; the last one the new
        # session refused or does not list is its CallFailed among the problems
        taken = [s for s in switch.asked_modes if switch.refused_mode is None and switch.mode == s.value]
        last = switch.asked_modes[-1] if switch.asked_modes else None
        for setting in switch.asked_modes:
            if setting is not last and setting not in taken:
                assert last is not None
                self._emit(CallFailed("set_mode", MODE_REPLACED.format(mode=setting.value, later=last.value)))
        for event in switch.problems:
            self._emit(event)
        for setting in taken:
            self._emit(StateChanged(mode=setting.value))
        # then each model and level call it took, the same way (contract rule 8): one the new session has is
        # confirmed; the last one it refused or does not offer is its CallFailed among the problems; any other ends
        # in one CallFailed saying what the new session has
        for call, now in (("set_model", switch.model), ("set_effort", switch.effort)):
            of_call = [s for s in options if s.call == call]
            failed = any(isinstance(e, CallFailed) and e.call == call for e in switch.problems)
            for setting in of_call:
                if setting.value == now:
                    self._emit(StateChanged(model=now) if call == "set_model" else StateChanged(effort=now))
                elif setting is not of_call[-1] or not failed:
                    self._emit(CallFailed(call, OPTION_REPLACED.format(value=setting.value, now=now or "none")))
        self._apply_updates(switch.held)
        if moved:
            self._emit(Notice(MOVED.format(folder=self._cwd)))
        if switch.find_folder:
            self._lookup = self._find_folder(self._session_id)

    def _switch_refused(self, switch: _Switch, message: str) -> None:
        """The switch did not happen: one `CallFailed` with the line, and the window stays in its session. A session
        agy already opened for it is closed."""
        self._switch = None
        if switch.opened and switch.call != "start" and switch.target is not None:
            self._close_session(switch.target)
        self._emit(CallFailed(switch.call, message))
        if switch.late is not None:  # the window stays: the reply of its `/mode` decides it after all
            switch.late()
        self._next_setting()  # a switch that waited in line goes to the window's session after all

    def _close_session(self, session_id: str | None) -> None:
        """`session/close` of the session left, not waited for: an error to it is passed over. agy's one bridge
        server is the process's, so closing a session ends none of the bridge's jobs."""
        self._call(CLOSE_SESSION, {"sessionId": session_id}, _ignore, _ignore, fail=_ignore)

    def _find_folder(self, session_id: str | None) -> _Lookup:
        """`session/list`, only to learn the folder of a reopened session: agy keeps each session in the folder it
        was made in, whatever folder it is opened from. When that is not this folder, `SessionReady` again with it
        (and the list's title when the session has no name yet) and one notice. Prompts wait for it: a list that
        fails, does not name the session or does not come in `folder_wait_seconds` lets them go with one line. A
        list that comes once the window has left the session changes nothing."""
        lookup = _Lookup(session_id or "", self._generation)
        lookup.timer = asyncio.get_running_loop().call_later(self._folder_wait, self._lookup_over, lookup)

        def listed(reply: Reply) -> None:
            self._remember(reply.result)
            if lookup.generation != self._generation or self._ended or self._closing:
                return
            folder, title = self._known.get(lookup.session_id, (None, None))
            if not folder:
                self._lookup_over(lookup)
                return
            lookup.folder, lookup.title = folder, title
            if not lookup.done:
                lookup.done = True
                if lookup.timer is not None:
                    lookup.timer.cancel()
            if not self._ready:
                return  # the start is not over: its SessionReady takes the folder
            try:
                before = (self._cwd, self._name)
                moved = self._take_folder(folder, title)
                self._folder_now_known(True)  # also when it is this one (`known_folder`)
                if (self._cwd, self._name) != before:
                    self._send_ready()
                if moved:
                    self._emit(Notice(MOVED.format(folder=self._cwd)))
            finally:  # whatever happened, what waited for the list goes
                if self._lookup is lookup:
                    self._lookup = None
                    self._flush()

        self._call(LIST_SESSIONS, {"cwd": self._window_cwd()}, listed, lambda _: self._lookup_over(lookup),
                   fail=lambda _: self._lookup_over(lookup))
        return lookup

    def _lookup_over(self, lookup: _Lookup) -> None:
        """The list that tells the folder failed, did not name the session, or did not come in time: one line says
        so every time, and prompts held for it go."""
        if lookup.done:
            return
        lookup.done = True
        if lookup.timer is not None:
            lookup.timer.cancel()
        if self._lookup is not lookup or self._ended or self._closing:
            return  # the start's list, before SessionReady: `_now_ready` says it
        self._lookup = None
        goes = self._turn_id is not None and bool(self._held) and self._mode_hold is None
        text = FOLDER_UNCONFIRMED if goes else FOLDER_UNKNOWN
        if self._turn_id is not None:  # one line in all: in the turn when one is open, else on its own
            self._notice(text, "adapter")
        else:
            self._emit(Notice(text))
        self._flush()

    def _end_lookup(self) -> None:
        """The window leaves the session: the list on its way for it no longer holds anything."""
        lookup, self._lookup = self._lookup, None
        if lookup is not None:
            lookup.done = True
            if lookup.timer is not None:
                lookup.timer.cancel()

    def _take_folder(self, folder: str | None, title: str | None) -> bool:
        """What a list said of the window's session: its title names it when nothing else has, and its folder is
        the session's when it is not this one. True when the folder is new to the screen."""
        if title and self._name is None:
            self._name = title
        if not folder or same_folder(_path(folder), self._window_cwd()):
            return False
        cwd = os.path.normpath(_path(folder))
        if cwd == self._cwd:
            return False
        self._cwd = cwd
        return True

    def _remember(self, result: Any) -> None:
        """Every session a `session/list` reply names, whatever its folder: its folder and title, so that opening
        one needs no list of its own."""
        result = result if isinstance(result, dict) else {}
        for entry in _list(result.get("sessions")):
            session_id = _str(entry.get("sessionId"))
            if session_id:
                self._known[session_id] = (_str(entry.get("cwd")), _str(entry.get("title")))

    def _window_cwd(self) -> str:
        """This folder: the window's, which abc gives agy on every call that takes one."""
        assert self._options is not None
        return self._options.cwd

    async def _past_images(self, session_id: str) -> agy_past_images.Record | None:
        """agy's own record of the session `session_id`, for the images its replay drops (`agy_past_images`): read in
        a thread, for at most `RECORD_WAIT` seconds. None, with no thread started, when there is no such file, and
        None when it cannot be used: the history is then the replay's alone."""
        try:
            assert self._options is not None
            folder = agy_past_images.agy_folder((*self._agy_args, *self._options.extra_args), self._options.cwd,
                                                self._child_env)
            database = agy_past_images.record_file(folder, session_id)
            if database is None or not database.is_file():
                return None
            return await asyncio.wait_for(asyncio.to_thread(
                agy_past_images.read_record, folder, session_id, _copy_settled, COPY_TRIES, COPY_PAUSE), RECORD_WAIT)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - whatever went wrong, the replay is shown as it is
            return None

    async def _jobs(self) -> dict[str, _JobSession] | None:
        """The bridge's agy jobs (see Bridge jobs), read in a thread so that the event loop never waits on the
        file; None when they cannot be known."""
        if self._bridge_state_dir is None:
            return {}
        try:
            return await asyncio.to_thread(_read_jobs, self._bridge_state_dir)
        except Exception:  # noqa: BLE001 - whatever went wrong, the jobs are not known
            return None

    def _spawn(self, coro: Any) -> asyncio.Task[Any]:
        """A task of the adapter's own, kept until it ends."""
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    # --- switching ----------------------------------------------------------------------------

    def _split_model(self, model: str) -> tuple[str | None, str | None]:
        return _split_model(model, self._models, self._flat)

    def _effort_problem(self, effort: str, model: str | None) -> str | None:
        return _effort_problem(effort, model, self._models)

    def _check_effort(self, effort: str, model: str | None) -> None:
        problem = self._effort_problem(effort, model)
        if problem is not None:
            raise OrchestratorError(problem)

    def _option_params(self, config_id: str, value: str, session_id: str | None = None) -> dict[str, Any]:
        return {"sessionId": session_id or self._session_id, "configId": config_id, "value": value}

    def _queue_setting(self, setting: _Setting) -> None:
        """A switch of the window's session, in line: written now when none is on the wire, else once the ones
        before it are answered. When agy is not running the first one raises and nothing stays in line."""
        self._settings.append(setting)
        if len(self._settings) > 1:
            return
        try:
            if self._write_setting(setting):
                return
        except OrchestratorError:
            self._settings.remove(setting)
            self._settings_over()
            raise
        self._setting_done(setting)

    def _setting_done(self, setting: _Setting) -> None:
        """`setting` is answered, or will not be written: the next in line goes."""
        if not self._settings or self._settings[0] is not setting:
            return  # one of a session the window left: the line was emptied then
        self._settings.pop(0)
        self._next_setting()

    def _next_setting(self) -> None:
        """Writes the first switch in line, unless one is on the wire or a session switch is on its way: that one
        gives the session switched to the values asked for (`_asked`), and nothing more is written to the session
        being left. Once the line is empty the values asked for are no longer on their way."""
        while self._settings and not self._settings[0].written and self._switch is None:
            setting = self._settings[0]
            try:
                if self._write_setting(setting):
                    return
            except OrchestratorError:
                return  # agy is gone: `on_exit` ends the session, and each call in line with one CallFailed
            self._settings.pop(0)
        self._settings_over()

    def _settings_over(self) -> None:
        if not self._settings and self._switch is None:
            self._wanted_model = self._wanted_effort = None

    def _write_setting(self, setting: _Setting) -> bool:
        """Writes one switch; False when it is not written (a level the model agy has does not offer: one
        `CallFailed`). Raises `OrchestratorError` when agy is not running."""
        if setting.call == "set_mode":
            self._write_mode(setting)
        elif setting.call == "set_model":
            self._write_option(setting, MODEL_OPTION, setting.value)
        else:
            problem = self._effort_problem(setting.value, self._model)  # the model agy confirmed
            if problem is not None:
                self._emit(CallFailed("set_effort", problem))
                return False
            self._write_option(setting, LEVEL_OPTION, setting.value)
        setting.written = True
        return True

    def _write_option(self, setting: _Setting, config_id: str, value: str) -> None:
        """A `set_config_option` of the window's session. Its reply, and what follows it, belong to the session it
        was written for: one that comes once the window has left that session changes nothing and is not shown."""
        peer = self._require_settled()
        call, what = ("set_model", "model") if config_id == MODEL_OPTION else ("set_effort", "thinking level")
        generation = self._generation

        def on_reply(reply: Reply) -> None:
            if self._ended or self._closing or generation != self._generation:
                return
            if reply.error is not None:
                self._emit(CallFailed(call, SWITCH_REFUSED.format(what=what, message=reply.error.message)))
                setting.told = True
            else:
                setting.told = self._apply(reply) or setting.told
                setting.answered = setting.answered or config_id == MODEL_OPTION
                if config_id == MODEL_OPTION and setting.effort is not None and self._write_level(setting):
                    return  # the level asked with the model goes before the next switch
                if not setting.told and not setting.follows:  # nothing changed: the call's one outcome all the same
                    now = self._effort if setting.call == "set_effort" else self._model
                    if now != setting.value:  # answered, but agy has another value: not switched
                        self._emit(CallFailed(call, NOT_SWITCHED.format(what=what, value=setting.value, now=now)))
                    elif setting.call == "set_effort":
                        self._emit(StateChanged(effort=now))  # a value already in force
                    else:  # the level asked with it too, when agy has it
                        self._emit(StateChanged(model=now, effort=self._effort if setting.effort is not None
                                                and setting.effort == self._effort else None))
                    setting.told = True
            self._setting_done(setting)

        try:
            peer.request(SET_OPTION, self._option_params(config_id, value), on_reply=on_reply)
        except RpcClosed as exc:
            raise OrchestratorError(f"agy is not running: {exc}") from exc

    def _write_level(self, setting: _Setting) -> bool:
        """The level `set_model` was given, written on the model's reply unless that reply already set it, and
        checked against the model the reply confirmed (one `CallFailed` when it does not offer it). Not while a
        session switch is on its way: the session switched to is given the level asked for instead, and the level
        waits in line right after the model, so a switch that is refused lets it go to the window's session after
        all (checked when it is written, as `set_effort` is). True when it was written."""
        effort = setting.effort
        if effort is None or effort == self._effort:
            return False
        if self._switch is not None:
            if self._settings and self._settings[0] is setting:
                # behind the model, before what came after
                self._settings.insert(1, _Setting("set_effort", effort, follows=True))
            return False
        problem = self._effort_problem(effort, self._model)
        if problem is not None:
            self._emit(CallFailed("set_effort", problem))
            setting.told = True
            return False
        try:
            self._write_option(setting, LEVEL_OPTION, effort)
        except OrchestratorError:
            return False  # agy is gone: `on_exit` reports it
        return True

    def _write_mode(self, setting: _Setting) -> None:
        peer = self._require_settled()
        generation = self._generation
        mode = setting.value

        def on_reply(reply: Reply) -> None:
            if self._ended or self._closing or generation != self._generation:
                return
            switch = self._switch
            if switch is not None and switch.carried is setting:
                # the session switched to decides it: kept until the switch is confirmed (dropped) or refused (applied)
                switch.late = lambda: on_reply(reply)
                return
            if reply.error is not None:
                self._emit(CallFailed("set_mode", SWITCH_REFUSED.format(what="mode", message=reply.error.message)))
            else:
                self._mode = mode
                self._emit(StateChanged(mode=mode))  # also a mode already in force: the call's one outcome
                if self._mode_hold is not None:  # agy is in a mode the user picked: what waited goes
                    self._mode_hold = None
                    self._flush()
            self._setting_done(setting)

        try:
            peer.request(SET_MODE, {"sessionId": self._session_id, "modeId": mode}, on_reply=on_reply)
        except RpcClosed as exc:
            raise OrchestratorError(f"agy is not running: {exc}") from exc

    def _apply(self, reply: Reply) -> bool:
        """A `set_config_option` reply: its `configOptions` are the truth. What changed goes out once, as
        `StateChanged`, or as `SessionReady` again when the session is left with no effort. True when it went out."""
        result = reply.result if isinstance(reply.result, dict) else {}
        config = _list(result.get("configOptions"))
        if not config:
            return False
        model = _current(config, MODEL_OPTION) or self._model
        effort = _current(config, LEVEL_OPTION)
        model_changed, effort_changed = model != self._model, effort != self._effort
        self._model, self._effort = model, effort
        if not self._ready or not (model_changed or effort_changed):
            return False
        if effort is None:
            self._send_ready()
        else:
            self._emit(StateChanged(model=model if model_changed else None, effort=effort if effort_changed else None))
        return True

    # --- updates ------------------------------------------------------------------------------

    async def _on_notification(self, method: str, params: Any) -> None:
        if self._ended or self._closing or method != UPDATE or not isinstance(params, dict):
            return
        session_id = params.get("sessionId")
        update = params.get("update")
        if not isinstance(update, dict) or not isinstance(session_id, str) or not session_id:
            return  # an update that names no session: whose it is cannot be told
        switch = self._switch
        if switch is not None:
            if switch.target is None:
                if session_id != self._session_id:
                    switch.early.append((session_id, update))  # perhaps the new session's, before agy names it
                    return
            elif session_id == switch.target:
                if switch.loading:
                    switch.replay.append(update)  # the replay of a session being reopened: its history, not shown
                    return
                if switch.call != "start":
                    switch.held.append(update)  # the session switched to is not the window's yet
                    return
        if session_id != self._session_id:
            return  # a session the window left, or one it is not in
        self._apply_updates([update])

    def _apply_updates(self, updates: Sequence[dict[str, Any]]) -> None:
        """The window's session's updates, in order; one that cannot be read is said so and the rest go on."""
        for update in updates:
            try:
                self._on_update(update)
            except Exception as exc:  # the peer would swallow it: say so, so nothing goes missing unseen
                self._notice(f"abc could not read a line from agy: {type(exc).__name__}: {exc}", "adapter")

    def _on_update(self, update: dict[str, Any]) -> None:
        kind = update.get("sessionUpdate")
        if kind == "agent_message_chunk":
            self._piece("message", update)
        elif kind == "agent_thought_chunk":
            self._piece("thinking", update)
        elif kind == "usage_update":
            used, size = _int(update.get("used")), _int(update.get("size"))
            if used is not None and size is not None:
                self._context = (used, size)
                if self._ready:
                    self._emit(UsageUpdated(context_used=used, context_size=size))
        elif kind == "session_info_update":
            title = _str(update.get("title"))
            if title and title != self._name:
                self._name = title
                if self._ready:
                    self._send_ready()
        elif kind in ("tool_call", "tool_call_update"):
            self._on_tool(update)

    def _piece(self, kind: str, update: dict[str, Any]) -> None:
        if self._turn_id is None:
            return
        content = update.get("content")
        text = content.get("text") if isinstance(content, dict) else None
        if not isinstance(text, str) or not text:
            return
        self._acted()
        if self._text is None or self._text.kind != kind:
            self._close_text()
            self._texts += 1
            self._text = _Text(kind, f"text:{self._texts}")
        self._text.pieces.append(text)
        self._activity(StreamEvent(f"{kind}_delta", text=text, item_id=self._text.item_id,
                                   raw_type=f"{UPDATE}:{update.get('sessionUpdate')}"))

    def _close_text(self) -> None:
        """Ends the text being streamed: its whole text, with the id its pieces had."""
        text, self._text = self._text, None
        if text is not None and self._turn_id is not None:
            whole = "".join(text.pieces)
            self._emit(Activity(StreamEvent(text.kind, text=_shown(whole) if text.kind == "message" else whole,
                                            item_id=text.item_id, raw_type=f"{UPDATE}:agent_{text.kind}_chunk")))

    def _on_tool(self, update: dict[str, Any]) -> None:
        call_id = _str(update.get("toolCallId"))
        if not call_id or self._turn_id is None:
            return
        self._acted(call_id, tool=True)
        fields = self._calls.setdefault(call_id, {})
        fields.update({k: v for k, v in update.items() if k != "sessionUpdate"})
        status = _str(update.get("status"))
        released = False
        if status == "pending":
            self._waiting.add(call_id)
            self._unpark()  # agy's word on the permission came: held prompts wait for the call to move on
            self._check_stall()  # unless every prompt replied and no request follows
        elif status is not None and call_id in self._waiting:
            self._waiting.discard(call_id)
            released = True
        events = self._step_events(call_id, fields, f"{UPDATE}:{update.get('sessionUpdate')}")
        if events:
            self._close_text()
            for event in events:
                self._activity(event)
        self._bridge_call(call_id, fields, released)
        if released:
            self._flush()
        self._count_agents()

    def _count_agents(self) -> None:
        """Stops a turn that opened more sub-agents of agy's own than `AGY_AGENT_LIMIT`: agy has no switch
        for them (`SessionOptions.own_agents` cannot be kept here). The turn's end says why."""
        opened = sum(call.get("name") == AGY_AGENT_TOOL for call in self._calls.values())
        if opened > AGY_AGENT_LIMIT and not self._stopping:
            self._over_agents = AGY_AGENTS_OVER.format(count=opened, limit=AGY_AGENT_LIMIT)
            self._begin_stop()

    def _new_bridge(self) -> BridgeTasks:
        return BridgeTasks(self._emit, lambda call, message: self._emit(CallFailed(call, message)),
                           self._cancel_job, self._bridge_state_dir)

    def _cancel_job(self, job_id: str, on_reply: Callable[[Any], None]) -> asyncio.Future[Any]:
        """Asks the bridge process agy started to stop the job (`stop_requests.py`): agy gives a client no way to call
        the bridge's own `cancel`. The job's log tells its end; a request nothing took is an error reply."""
        if self._bridge_state_dir is None:
            raise OrchestratorError("abc does not know the bridge's state folder.")
        future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        task = asyncio.create_task(self._ask_stop(self._bridge, self._bridge_state_dir, job_id, on_reply, future))
        self._stops.add(task)
        task.add_done_callback(self._stops.discard)
        return future

    async def _ask_stop(self, bridge: BridgeTasks, state_dir: Path, job_id: str, on_reply: Callable[[Any], None],
                        future: asyncio.Future[Any]) -> None:
        """Leaves the request and waits for the job's row to end, for at most `STOP_ASKED_SECONDS`. Once the rows are
        gone (`bridge.is_shut`: a switch of session, a close, agy's end) no row ends any more: the request is left
        `STOP_LEFT_SECONDS` for the bridge to take. A request nothing took is taken back."""
        error: RpcError | None = None
        try:
            await asyncio.to_thread(stop_requests.ask, state_dir, job_id)
            deadline = time.monotonic() + STOP_ASKED_SECONDS
            while any(t.job_id == job_id and not t.ended for t in bridge.tasks.values()):
                if bridge.is_shut:
                    left = time.monotonic() + STOP_LEFT_SECONDS
                    while time.monotonic() < left and await asyncio.to_thread(stop_requests.waiting, state_dir, job_id):
                        await asyncio.sleep(0.1)
                    break
                if time.monotonic() > deadline:
                    waiting = await asyncio.to_thread(stop_requests.take, state_dir, [job_id])
                    error = RpcError(0, STOP_NOT_TAKEN if waiting else STOP_NOT_ENDED)
                    break
                await asyncio.sleep(0.1)
        except (OSError, ValueError) as exc:
            error = RpcError(0, str(exc))
        finally:
            stop_requests.take(state_dir, [job_id])  # not left for later
            if not future.done():
                future.set_result(None)
        on_reply(Reply(error=error) if error is not None else Reply(result={"structuredContent": {
            "job_id": job_id, "status": "cancelled"}}))

    def _bridge_call(self, call_id: str, call: dict[str, Any], allowed: bool) -> None:
        """One update of a call of the bridge's own tools, for its task row. agy says `in_progress` before it asks for
        permission and again once it has it, so a `run` is a task once it was allowed (`allowed`: it was waiting
        for that and moved on) or has completed. One agy never asks about shows no such step: a run that waits for
        its job is taken as begun when `RUN_BEGUN_SECONDS` pass with no ask."""
        if call.get("name") != "call_mcp_tool":
            return
        server, tool, args = _mcp_parts(call.get("rawInput"))
        if server != BRIDGE_SERVER:
            return
        item = {"id": call_id, "tool": tool, "arguments": args}
        status = call.get("status")
        timer = self._runs.pop(call_id, None)
        if timer is not None:
            timer.cancel()
        if status in ("completed", "failed"):
            if status == "failed" and call_id not in self._bridge.tasks:
                return  # refused, or it never began: no job, so no row
            text = _output(call)
            result = {"content": [{"type": "text", "text": text}]} if text else None
            self._bridge.on_item("item/completed", {**item, "status": status, "result": result}, self._turn_id,
                                 self._turn_id)
        elif status == "in_progress" and tool == "run":
            if allowed:
                self._bridge.on_item("item/started", item, self._turn_id, self._turn_id)
            elif call_id not in self._bridge.tasks and isinstance(args, dict) and args.get("wait_seconds"):
                self._runs[call_id] = asyncio.get_running_loop().call_later(
                    RUN_BEGUN_SECONDS, self._bridge_call, call_id, call, True)

    def _step_events(self, call_id: str, call: dict[str, Any], raw: str) -> list[StreamEvent]:
        """The start event of a call seen for the first time, and the result of one that just ended."""
        events: list[StreamEvent] = []
        if call_id not in self._shown:
            self._shown.add(call_id)
            events.append(_start_event(call_id, call, raw))
        if call.get("status") in ("completed", "failed") and call_id not in self._done:
            self._done.add(call_id)
            events += _result_events(call_id, call, raw)
        return events

    # --- approvals ----------------------------------------------------------------------------

    async def _on_request(self, request_id: RequestId, method: str, params: Any) -> None:
        peer = self._peer
        if peer is None or self._ended or self._closing:
            return
        if method != PERMISSION or not isinstance(params, dict):
            await peer.respond_error(request_id, METHOD_NOT_FOUND, f"abc does not handle {method}.")
            return
        call = params.get("toolCall") if isinstance(params.get("toolCall"), dict) else {}
        if self._turn_id is None or self._stopping or self._switch is not None \
                or params.get("sessionId") != self._session_id:
            # nothing to show it in, or a session the window left (its close is not waited for): never waited on,
            # nor the pipe either, since the reader, which reads every reply, waits on this
            try:
                peer.respond_now(request_id, CANCELLED)
            except RpcClosed:
                pass  # agy is gone: `on_exit` reports it
            return
        call_id = _str(call.get("toolCallId"))
        self._acted(call_id, tool=True)
        if call_id:
            self._waiting.add(call_id)
            self._unpark()
            fields = self._calls.setdefault(call_id, {})
            fields.update({k: v for k, v in call.items() if k != "sessionUpdate"})
            call = fields
            events = self._step_events(call_id, fields, PERMISSION)
            if events:
                self._close_text()
                for event in events:
                    self._activity(event)
        self._request_count += 1
        ours = f"agy:{self._request_count}"
        options = _options(params.get("options"))
        self._requests[ours] = _Request(ours, request_id, call_id, options)
        self._close_text()
        self._emit(_approval_event(ours, call, call_id, options))

    async def _stop(self) -> None:
        """Stop (see `_begin_stop`), then the wait for agy to take its lines, which `close()` shares."""
        drain = self._begin_stop()
        if drain is not None:
            await asyncio.shield(drain)

    def _begin_stop(self) -> asyncio.Future[None] | None:
        """Stop as one operation with no await in it: everything the screen is told, then `session/cancel` and the
        answer `cancelled` to every open permission request, all written at once in that order (ACP's), so that
        neither a full pipe nor a `close()` can come between them. What it gives back waits for agy to take them, at
        most `close_grace_seconds`: a Stop and a close wait on the same one."""
        self._stopping = True
        owed = [request.wire_id for request in self._requests.values()]
        for request in self._requests.values():
            if request.shown:
                request.shown = False
                self._emit(ApprovalClosed(request.request_id, "cancelled"))
        self._requests.clear()
        held, self._held = self._held, []
        for prompt in held:
            self._return(prompt, "stopped")
        if not self._chain:  # nothing was written yet (the message waited for the folder): agy has no turn to stop
            self._close_turn("interrupted")
            return None
        peer = self._peer
        if peer is None:
            return None
        try:
            peer.notify_now(CANCEL, {"sessionId": self._session_id})
            for wire_id in owed:
                peer.respond_now(wire_id, CANCELLED)
        except RpcClosed:
            return None  # agy is gone: `on_exit` ends the turn
        drain = self._stop_drain = asyncio.ensure_future(self._taken(peer))
        if all(prompt.answered for prompt in self._chain):
            # every prompt written has replied (a refused steer waited to be written again): no reply is on its way
            # to end the turn, so it ends here, once what it owed agy is written
            self._close_turn("interrupted")
        return drain

    async def _taken(self, peer: RpcPeer) -> None:
        """Waits for agy to take what was written, at most `close_grace_seconds`: an agy that does not read its
        input is ended by `close()` all the same."""
        try:
            await asyncio.wait_for(peer.drain(), self._close_grace)
        except (TimeoutError, asyncio.TimeoutError, RpcClosed):
            pass

    # --- prompts and steering -----------------------------------------------------------------

    def _image_blocks(self, attachments: Sequence[ImageAttachment]) -> tuple[dict[str, Any], ...]:
        """The image blocks of a message, in the order given. Raises `Unsupported` when agy did not offer images, and
        `OrchestratorError` for an attachment that cannot be read, before anything is written."""
        if not attachments:
            return ()
        if not self._capabilities().images:
            raise Unsupported(NO_IMAGES)
        blocks, total = [], 0
        for attachment in attachments:
            data = _image_bytes(attachment)
            total += len(data)
            if total > MAX_MESSAGE_IMAGE_BYTES:
                raise OrchestratorError(IMAGES_TOO_LARGE.format(size=total, limit=MAX_MESSAGE_IMAGE_BYTES))
            blocks.append({"type": "image", "mimeType": attachment.media_type,
                           "data": base64.b64encode(data).decode("ascii")})
        return tuple(blocks)

    def _write_prompt(self, prompt: _Prompt) -> None:
        """Writes the prompt: its text, then its images. A message of images alone has no text block. Each write is
        built afresh from the prompt, so a prompt written again carries its images once."""
        if self._peer is None:
            raise RpcClosed("agy is not running.")
        turn = self._turn_id
        prompt.answered = False
        blocks: list[dict[str, Any]] = [{"type": "text", "text": prompt.text}] if prompt.text or not prompt.images \
            else []
        blocks += prompt.images
        self._peer.request(PROMPT, {"sessionId": self._session_id, "prompt": blocks},
                           on_reply=lambda reply: self._on_prompt_reply(turn, prompt, reply))
        # written again after every other prompt of the turn replied (a refused steer): no other prompt is open
        prompt.likely = False
        if self._chain and all(p.answered for p in self._chain):
            self._become_likely(prompt)
        self._chain.append(prompt)

    def _become_likely(self, prompt: _Prompt) -> None:
        """The prompt before `prompt` replied, or none is open: agy's next act of its own delivers it (`_acted`)."""
        prompt.likely = True
        prompt.known = frozenset(self._calls)

    def _add_prompt(self, prompt: _Prompt) -> None:
        self._orders += 1
        prompt.order = self._orders
        self._held.append(prompt)
        self._flush()

    def _flush(self) -> None:
        """Writes the held prompts in order, once no call of the turn waits for an approval, the session's
        folder is known and no refused start mode holds them."""
        if self._turn_id is None or self._stopping or self._waiting or self._lookup is not None \
                or self._mode_hold is not None or self._parked is not None:
            return
        while self._held:
            prompt = self._held[0]
            try:
                self._write_prompt(prompt)
            except RpcClosed:
                return  # agy is gone: `on_exit` returns what is held
            self._held.pop(0)

    def _send_note(self, note: str) -> None:
        """The note of a refusal, sent as a steer of abc's own once the refused call has moved on."""
        if self._turn_id is None or self._stopping:
            why = NOTE_STOPPED if self._stopping else NOTE_TURN_ENDED
            self._emit(Notice(NOTE_LOST.format(why=why)))
            return
        self._add_prompt(_Prompt(note, kind="note"))

    def _on_prompt_reply(self, turn: str | None, prompt: _Prompt, reply: Reply) -> None:
        if self._ended or self._closing or turn is None or self._turn_id != turn:
            return
        prompt.answered = True
        prompt.answered_in_stop = self._stopping
        if reply.error is not None:
            self._on_prompt_error(prompt, reply.error)
        else:
            result = reply.result if isinstance(reply.result, dict) else {}
            counts = _counts(result.get("usage"))
            if counts:
                self._tokens = self._tokens or {}
                for key, value in counts.items():
                    self._tokens[key] = self._tokens.get(key, 0) + value
            prompt.reason = _str(result.get("stopReason")) or "end_turn"
            if prompt.reason != "cancelled":
                self._deliver(prompt)
                later = self._chain.index(prompt) + 1
                if later < len(self._chain):
                    self._become_likely(self._chain[later])  # delivered once agy acts on it, or at its own reply
                if prompt.reason != "end_turn":
                    self._close_text()
                    self._notice(STOP_REASON.format(reason=prompt.reason), PROMPT)
        if self._turn_id == turn and all(p.answered for p in self._chain) \
                and not any(p.refusals for p in self._held):
            self._end_turn()
        else:
            self._check_stall()

    def _on_prompt_error(self, prompt: _Prompt, error: RpcError) -> None:
        if prompt.delivered:
            prompt.error = error.message or "agy refused the message."
            return
        # A steer or a note agy did not take: it leaves the chain.
        self._chain.remove(prompt)
        prompt.likely = False
        prompt.refusals += 1
        waiting = error.code == WAITING_CODE and WAITING_TEXT in (error.message or "")
        if waiting and self._stopping:  # refused after the cancel, as it was before it: Stop returns it
            self._return(prompt, "stopped")
            return
        if waiting and prompt.refusals < REFUSALS and not self._stopping:
            self._held.append(prompt)
            self._held.sort(key=lambda p: p.order)
            if not self._waiting:  # agy's word on the permission is still on its way: wait for it, a while at most
                self._park()
            self._flush()
            return
        message = error.message or "no reason given"
        self._return(prompt, "failed", error=STEER_REFUSED.format(message=message), why=message)

    def _park(self) -> None:
        """Holds the prompts after a refusal that came while no call was known to wait, until agy says a call waits
        (then they wait for it to move on) or `RETRY_WAIT` passes with no word, then they go again."""
        if self._parked is None:
            self._parked = asyncio.get_running_loop().call_later(RETRY_WAIT, self._unpark)

    def _unpark(self) -> None:
        parked, self._parked = self._parked, None
        if parked is not None:
            parked.cancel()
            self._flush()

    def _stalled(self) -> bool:
        """Every prompt written has replied, a steer agy refused waits to be written again, and only a call whose
        approval is answered (or not yet asked) holds it: agy has not said the call moved on."""
        return (self._turn_id is not None and not self._stopping and not self._requests and bool(self._waiting)
                and all(p.answered for p in self._chain) and any(p.refusals for p in self._held))

    def _check_stall(self) -> None:
        """With the turn `_stalled`, the held prompts go after `RETRY_WAIT` with no word of the call, so a turn
        with nothing on its way does not stay open. agy then takes them or refuses them again, each refusal counted."""
        if self._stall is None and self._stalled():
            self._stall = asyncio.get_running_loop().call_later(RETRY_WAIT, self._stall_over)

    def _stall_over(self) -> None:
        self._stall = None
        if self._stalled():
            self._waiting.clear()  # agy said nothing more of them: they no longer hold what is held
            self._flush()

    def _acted(self, call_id: str | None = None, *, tool: bool = False) -> None:
        """agy acts: a prompt whose predecessor already replied is one agy has, since no other prompt of the turn is
        open, when the act is its own. A piece of text is; a tool step or a permission request is only for a call
        agy had not shown when the prompt became likely (`known`): an update of a call already known may be the
        earlier prompt's (agy sent one after that prompt had replied), and agy can still refuse the prompt after
        it."""
        for prompt in list(self._chain):
            if prompt.likely and not prompt.delivered and not (tool and (call_id is None or call_id in prompt.known)):
                self._deliver(prompt)

    def _deliver(self, prompt: _Prompt) -> None:
        if prompt.delivered:
            return
        prompt.likely = False
        prompt.delivered = prompt.settled = True
        self._close_text()  # what agy wrote after it is a new text
        if prompt.kind == "note":
            self._notice(NOTE_SHOWN.format(text=prompt.text), PROMPT)
        elif prompt.message_id is not None:
            self._emit(SteerDelivered(prompt.message_id))

    def _return(self, prompt: _Prompt, reason: str, *, error: str | None = None, why: str | None = None) -> None:
        """A steer's or a note's one outcome when agy did not take it: for a steer `SteerReturned` (with `error`
        when it failed), for a note one notice saying why."""
        if prompt.settled:
            return
        prompt.settled = True
        if prompt.kind == "note":
            text = NOTE_LOST.format(why=why or (NOTE_STOPPED if reason == "stopped" else NOTE_TURN_ENDED))
            if self._turn_id is not None:
                self._notice(text, PROMPT)
            else:
                self._emit(Notice(text))
        elif prompt.message_id is not None:
            error = error if reason == "failed" else None
            self._emit(SteerReturned(prompt.message_id, reason, error))  # type: ignore[arg-type]

    def _end_turn(self) -> None:
        """Every prompt written in the turn has replied: the last one written says how it ended. After Stop, when
        none of them replied since (a steer agy refused after the cancel left the turn), the turn was stopped: the
        reply that came before the Stop does not say how it ended."""
        if self._stopping and not any(p.answered_in_stop for p in self._chain):
            self._close_turn("interrupted")
            return
        status, error, last = "completed", None, None
        for prompt in reversed(self._chain):
            if prompt.error is not None:
                status, error, last = "failed", prompt.error, prompt
                break
            if prompt.reason is not None:
                status, last = "interrupted" if prompt.reason == "cancelled" else "completed", prompt
                break
        # An earlier message of the turn that agy refused (a model that takes no images, say) is said too: the
        # turn's ending is the last prompt's, and would hide it.
        for prompt in self._chain:
            if prompt.error is not None and prompt is not last:
                self._notice(EARLIER_REFUSED.format(message=prompt.error), PROMPT)
        self._close_turn(status, error=error)

    def _close_turn(self, status: str, *, error: str | None = None) -> None:
        if self._turn_id is None:
            return
        self._close_text()
        # contract rule 10: each steer and note not taken comes back before TurnEnded
        for prompt in sorted([*self._chain, *self._held], key=lambda p: p.order):
            if prompt.settled:
                continue
            if status == "interrupted" or prompt.reason == "cancelled":
                self._return(prompt, "stopped")
            elif status == "failed":
                self._return(prompt, "failed", error=TURN_FAILED, why=NOTE_FAILED)
            else:
                self._return(prompt, "no_turn")
        # contract rule 6: ApprovalClosed for what is still open, before TurnEnded
        for request in self._requests.values():
            if request.shown:
                request.shown = False
                self._emit(ApprovalClosed(request.request_id, "cancelled"))
        turn, self._turn_id = self._turn_id, None
        self._requests.clear()
        self._chain.clear()
        self._held.clear()
        self._calls.clear()
        self._shown.clear()
        self._done.clear()
        self._waiting.clear()
        runs, self._runs = self._runs, {}
        for timer in runs.values():
            timer.cancel()
        self._bridge.turn_ended(turn, status == "interrupted")
        if status == "interrupted" and not self._closing:  # at a close the bridge ends with agy, and its jobs with it
            self._bridge.stop_turn(turn)
        if self._parked is not None:
            self._parked.cancel()
            self._parked = None
        if self._stall is not None:
            self._stall.cancel()
            self._stall = None
        self._stopping = False
        self._stop_drain = None
        tokens, self._tokens = self._tokens, None
        over, self._over_agents = self._over_agents, None
        if over is not None:
            status, error = "failed", over
        self._emit(TurnEnded(turn, status, error, tokens,  # type: ignore[arg-type]
                             limited=status == "failed" and over is None and _refused_for_limit(error)))

    # --- the end ------------------------------------------------------------------------------

    def _on_unreadable(self, text: str, why: str) -> None:
        if not (self._ended or self._closing):
            self._notice(f"unreadable line from agy ({why}): {text[:300]}", "adapter")

    async def _on_exit(self, code: int | None, stderr_tail: str) -> None:
        if self._ended or self._closing:
            return
        error = f"agy exited with code {code}" + (f": {stderr_tail}" if stderr_tail else "")
        if not self._ready:
            self._end("failed_to_start", code, error)
        else:
            self._end("exited" if code == 0 else "crashed", code, error)

    async def _shutdown(self, reason: str, error: str | None) -> None:
        self._shutting = True  # from here no read of the limits is started (see Limits)
        await self._stop_limits()  # its process ended first, its outcome before `SessionEnded` (see Limits)
        self._changes.end()  # an MCP call on its way: its outcome, and its command ended and waited for (rule 16)
        await self._changes.settle()
        if self._ended:  # agy ended first: what its bridges still run is awaited all the same
            if self._peer is not None:
                await self._peer.close()
            await self._settle_bridges()
            return
        if reason == "closed" and self._turn_id is not None and self._peer is not None and self._peer.running:
            # agy is told, as Stop tells it, before it is ended (a Stop that ends the turn itself gives back its wait)
            drain = self._begin_stop() if not self._stopping else self._stop_drain
            if drain is not None:
                await asyncio.shield(drain)  # bounded; a Stop on its way has written all its lines already
        self._closing = True
        if reason == "closed":
            self._close_turn("interrupted")
        if self._peer is not None:
            await self._peer.close()
        code = self._peer.returncode if self._peer is not None and reason == "closed" else None
        self._end(reason, code, error)
        await self._settle_bridges()

    async def _settle_bridges(self) -> None:
        """Each bridge's search and followers stopped and awaited, and each stop request still waited on (`_ask_stop`,
        which lets a request go within `STOP_LEFT_SECONDS` once the rows are gone)."""
        for bridge in (*self._old_bridges, self._bridge):
            bridge.shut()
            await bridge.wait_shut()
        if self._stops:
            await asyncio.wait(set(self._stops))

    def _end(self, reason: str, code: int | None, error: str | None) -> None:
        if self._ended:
            return
        if self._turn_id is not None:
            self._close_turn("interrupted" if reason == "closed" else "failed", error=error)
        waits, self._waits = self._waits, set()
        for timer in waits:
            timer.cancel()
        lists, self._lists = self._lists, set()
        for _ in lists:  # a list still on its way: its one outcome before `SessionEnded` (contract rule 8)
            self._emit(CallFailed("list_sessions", LIST_REFUSED.format(message=LIST_ENDED)))
        limits, self._limits = self._limits, None
        if limits is not None:  # agy exited with a read running: ended as its task is cancelled (see Limits)
            limits.cancel()
            self._limits_ending = limits  # `close()` waits for its process to be gone
            self._emit(CallFailed("read_limits", LIMITS_ENDED))
        self._bridge.shut()
        self._fail_unresolved()
        self._changes.end()  # an MCP call on its way: its CallFailed, its command stopped (contract rule 16)
        self._queue.put_nowait(SessionEnded(reason, code, error))
        self._ended = True

    def _fail_unresolved(self) -> None:
        """Every call still on its way when the session ends gets its one `CallFailed` before `SessionEnded`
        (contract rule 8): each switch in line, written or not (the level a `set_model` was given is that call's),
        and a session switch on its way. A `set_model` whose reply already made its `StateChanged` has had its
        outcome; one whose reply changed nothing and whose level is on its way says the level is not confirmed."""
        settings, self._settings = self._settings, []
        whats = {"set_model": "model", "set_effort": "thinking level", "set_mode": "mode"}
        for setting in settings:
            if not setting.follows and not setting.told:
                what = "thinking level" if setting.answered else whats[setting.call]
                self._emit(CallFailed(setting.call, ENDED_UNCONFIRMED.format(what=what)))
        switch, self._switch = self._switch, None
        if switch is not None and switch.call != "start":
            what = "new session" if switch.call == "new_session" else f"session {switch.target}"
            self._emit(CallFailed(switch.call, ENDED_UNCONFIRMED.format(what=what)))

    # --- events -------------------------------------------------------------------------------

    def _require_running(self) -> RpcPeer:
        if self._peer is None or self._ended or self._closing or not self._peer.running:
            raise OrchestratorError(NOT_RUNNING)
        return self._peer

    def _require_ready(self) -> RpcPeer:
        peer = self._require_running()
        if not self._ready:
            raise OrchestratorError(STARTING)
        return peer

    def _require_settled(self) -> RpcPeer:
        """Ready, and no switch on its way: what is written now would reach the session the window is leaving."""
        peer = self._require_ready()
        if self._switch is not None:
            raise Busy(SWITCHING)
        return peer

    def _require_sessions(self) -> RpcPeer:
        """The checks of the three session calls (contract rule 13) before anything is written."""
        peer = self._require_settled()
        if not self._capabilities().sessions:
            raise Unsupported(CANNOT_SWITCH)
        if self._turn_id is not None:
            raise Busy(SWITCH_TURN)
        return peer

    def _emit(self, event: ChatEvent) -> None:
        if not self._ended:
            self._queue.put_nowait(event)

    def _activity(self, event: StreamEvent) -> None:
        if self._turn_id is not None:
            self._emit(Activity(event))

    def _notice(self, text: str, raw_type: str) -> None:
        self._close_text()
        self._activity(StreamEvent("notice", text=text, raw_type=raw_type))


# --- helpers ------------------------------------------------------------------------------------


def _refused_for_limit(error: str | None) -> bool:
    """Whether agy refused the turn for its quota, in its own words ("5-hour third-party usage limit reached",
    "RESOURCE_EXHAUSTED (code 429)")."""
    from agent_bridge.runners import is_quota_error

    return "RESOURCE_EXHAUSTED" in (error or "") or is_quota_error(error)


def agy_limits(stdout: str) -> UsageUpdated | CallFailed:
    """The outcome of a read of the limits from what `agy usage --json` printed (see Limits), read by the bridge's own
    parser: one `RateLimit` per bucket it keeps, labelled with the bucket's name; a `CallFailed` for output that is
    not its JSON, or with no bucket."""
    from agent_bridge.backends.agy import parse_agy_json_output, parse_neon_usage_envelope
    from agent_bridge.quota import _parse_iso_utc

    envelope = parse_agy_json_output(stdout)
    if envelope is None:
        return CallFailed("read_limits", LIMITS_UNREADABLE)
    reading = parse_neon_usage_envelope(envelope)
    if reading.get("status") != "ok":
        # agy's own answer with its groups and no bucket in them is an answer: it reports no window now (contract
        # rule 15). Anything else that holds no window is not the answer abc knows.
        command = envelope.get("command") if isinstance(envelope.get("command"), dict) else {}
        data = command.get("data") if isinstance(command.get("data"), dict) else {}
        groups = data.get("groups")
        if command.get("name") == "usage" and isinstance(groups, list) and all(
                isinstance(group, dict) and group.get("buckets") == [] for group in groups):
            return UsageUpdated(limits=(), answers="read_limits")
        return CallFailed("read_limits", LIMITS_NO_WINDOW)
    names: dict[str, str] = {}  # each bucket's label by its id: the parser keeps the id and the window, not the names
    data = envelope.get("command", {}).get("data") if isinstance(envelope.get("command"), dict) else None
    for group in data.get("groups") or () if isinstance(data, dict) else ():
        for bucket in group.get("buckets") or () if isinstance(group, dict) else ():
            if isinstance(bucket, dict) and _str(bucket.get("id")) and _str(bucket.get("name")):
                names[str(bucket["id"])] = _limit_label(_str(group.get("name")), str(bucket["name"]))
    limits: list[RateLimit] = []
    taken: set[str] = set()
    for group in reading.get("groups") or ():
        for window in group.get("windows") or ():
            name, label = _str(window.get("id")), None
            if name is not None:
                label = names.get(name)
            elif _str(window.get("window")) is not None:
                # A bucket with no id is known by its group and its own words: alone they are the same in each
                # group, and the screen keeps one window per name.
                label = _limit_label(_str(group.get("name")), str(window["window"]))
                name = label
            if name is None or name in taken:
                continue
            taken.add(name)
            resets = _parse_iso_utc(_str(window.get("reset_time")))
            used = window.get("used_percent")
            limits.append(RateLimit(name=name, used_percent=round(float(used), 1) if used is not None else None,
                                    resets_at=resets.isoformat(timespec="seconds") if resets else None,
                                    label=label))
    if not limits:
        return CallFailed("read_limits", LIMITS_NO_WINDOW)
    return UsageUpdated(limits=tuple(limits), answers="read_limits")


def _limit_label(group: str | None, bucket: str) -> str:
    """A limit window's label in agy's own words: its group's name, then the bucket's. agy 1.5.27 names both buckets
    of each group alike ("Weekly Limit Remaining" under "Gemini Models" and under "Claude and GPT models"), so the
    group tells them apart, and its "Remaining" is dropped: the figure shown beside the label is the part used."""
    words = bucket.split()
    if len(words) > 1 and words[-1].lower() == "remaining":
        bucket = " ".join(words[:-1])
    return f"{group}: {bucket}" if group else bucket


def _split_model(model: str, models: Sequence[ModelChoice],
                 flat: Mapping[str, tuple[str, str]]) -> tuple[str | None, str | None]:
    """A model asked for as a base value, or as a flat id (its base value and level); (None, None) when the session
    offers neither."""
    if any(choice.id == model for choice in models):
        return model, None
    if model in flat:
        return flat[model]
    return None, None


def _effort_problem(effort: str, model: str | None, models: Sequence[ModelChoice]) -> str | None:
    """Why `model` cannot take the level `effort` among the session's `models`; None when it can."""
    choice = next((m for m in models if m.id == model), None)
    offered = choice.efforts if choice is not None else ()
    if effort in offered:
        return None
    label = choice.label if choice is not None else model or "This model"
    return NO_LEVEL.format(label=label, effort=effort) if offered else NO_LEVELS.format(label=label)


# agy's Orchestrators (`gemini-pro-orchestrator`, `-neon`, `-argon`) are two models in one: by agy's docs a larger
# planner model plans and reviews the work, and a faster executor model does the searches, edits, builds and tests.
# The planner is the one their label names; the executor is set in agy, not here.
ORCHESTRATOR_WORD = "orchestrator"
ORCHESTRATOR_DESCRIPTION = "agy's own pair: {planner} plans and reviews, a faster model does the edits and commands"


def _is_orchestrator(value: str) -> bool:
    return ORCHESTRATOR_WORD in value.lower().split("-")


def _orchestrator_description(label: str) -> str:
    """The line for an Orchestrator: the planner is the name in its label's brackets, "Orchestrator (Neon)"."""
    inner = label[label.find("(") + 1: label.rfind(")")].strip() if "(" in label and label.endswith(")") else ""
    return ORCHESTRATOR_DESCRIPTION.format(planner=inner or "a larger model")


def _model_choices(config: list[dict[str, Any]], available: list[dict[str, Any]],
                   ) -> tuple[tuple[ModelChoice, ...], dict[str, tuple[str, str]]]:
    """The models agy offers, from the `model` option's values, each with the levels its flat ids give; and every
    flat id that is a base value and a level, by that id. Its Orchestrators get a line on what they are: every model
    picked in abc already leads the conversation, so their name says nothing there (the picker puts them last)."""
    bases = [(str(o["value"]), _str(o.get("name")) or str(o["value"]))
             for o in _option_values(config, MODEL_OPTION) if o.get("value")]
    values = {value for value, _ in bases}
    order = [str(o["value"]) for o in _option_values(config, LEVEL_OPTION) if o.get("value")]
    flat: dict[str, tuple[str, str]] = {}
    for entry in available:
        model_id = _str(entry.get("modelId"))
        if not model_id or model_id in values:
            continue
        owners = [value for value in values if model_id.startswith(value + "-")]
        if owners:
            owner = max(owners, key=len)  # a base value that is a longer name of another owns its own ids
            flat[model_id] = (owner, model_id[len(owner) + 1:])
    choices = []
    for value, label in bases:
        levels = [level for owner, level in flat.values() if owner == value]
        ordered = [level for level in order if level in levels] + [level for level in levels if level not in order]
        if _is_orchestrator(value):
            choices.append(ModelChoice(value, label, _orchestrator_description(label), efforts=tuple(ordered)))
        else:
            choices.append(ModelChoice(value, label, efforts=tuple(ordered)))
    return tuple(choices), flat


_LEVEL_LABEL = re.compile(r"^(.*\S) \((Minimal|Low|Medium|High|XHigh|Max)\)$")


def listed_models(entries: Sequence[dict[str, str]]) -> tuple[ModelChoice, ...]:
    """The models of `agy models`, which lists one line a level, as the session lists them: one a model, with its
    levels."""
    found: dict[str, tuple[str, list[str]]] = {}
    for entry in entries:
        value, label = entry["id"], entry["label"]
        match = _LEVEL_LABEL.match(label)
        if match and value.endswith("-" + match[2].lower()):
            value, label = value[: -len(match[2]) - 1], match[1]
            found.setdefault(value, (label, []))[1].append(match[2].lower())
        else:
            found.setdefault(value, (label, []))
    order = ("minimal", "low", "medium", "high", "xhigh", "max")
    return tuple(ModelChoice(value, label, _orchestrator_description(label) if _is_orchestrator(value) else "",
                             efforts=tuple(sorted(levels, key=order.index)))
                 for value, (label, levels) in found.items())


def _option_values(config: list[dict[str, Any]], option_id: str) -> list[dict[str, Any]]:
    option = next((o for o in config if o.get("id") == option_id), None)
    return _list(option.get("options")) if option is not None else []


def _current(config: list[dict[str, Any]], option_id: str) -> str | None:
    """The `currentValue` of one config option; None when the option is absent (no `thought_level` on an
    Orchestrator)."""
    option = next((o for o in config if o.get("id") == option_id), None)
    return _str(option.get("currentValue")) if option is not None else None


def _options(raw: Any) -> tuple[ApprovalOption, ...]:
    """agy's options as the screen shows them, each keeping agy's id, then abc's own No, and stop the turn."""
    options = []
    for entry in _list(raw):
        option_id = _str(entry.get("optionId"))
        if not option_id:
            continue
        label, kind = _OPTION_LABELS.get(str(entry.get("kind")), (_str(entry.get("name")) or option_id, "other"))
        options.append(ApprovalOption(option_id, label, kind))  # type: ignore[arg-type]
    options.append(ApprovalOption(STOP, "No, and stop the turn", "other"))
    return tuple(options)


def _approval_event(request_id: str, call: dict[str, Any], call_id: str | None,
                    options: tuple[ApprovalOption, ...]) -> ApprovalRequested:
    name, kind = _str(call.get("name")), _str(call.get("kind"))
    raw_input = call.get("rawInput")
    raw_input = raw_input if isinstance(raw_input, (dict, str)) else None
    common: dict[str, Any] = dict(options=options, can_add_message=True, can_edit_input=False, item_id=call_id)
    if name == "run_command":
        line = _str(raw_input.get("CommandLine")) if isinstance(raw_input, dict) else None
        return ApprovalRequested(request_id, "command", "Run this command?", tool="run_command", input=raw_input,
                                 detail=line or _str(call.get("title")), **common)
    if name == "call_mcp_tool":
        server, tool, args = _mcp_parts(raw_input)
        return ApprovalRequested(request_id, "mcp", f"Allow the {server} MCP server to run tool '{tool}'?",
                                 tool=f"{server}.{tool}", input=args, detail=_as_json(args), **common)
    if kind == "edit":
        diffs = _diffs(call)
        path = diffs[0][0] if diffs else _call_path(call)
        detail = "\n".join(text for _, text in diffs) or None
        return ApprovalRequested(request_id, "edit", f"Change {path or 'a file'}?", tool=name or kind, input=raw_input,
                                 detail=detail, **common)
    title = _str(call.get("title")) or name or kind or "this tool call"
    return ApprovalRequested(request_id, "tool", f"Allow {title}?", tool=name or kind, input=raw_input,
                             detail=_as_json(raw_input) if raw_input is not None else None, **common)


def _folder_known(switch: _Switch, lookup: _Lookup | None) -> bool:
    """Whether the folder of the session `switch` opens is known when its `SessionReady` goes: a new session's is the
    window's, a session `--continue` found was listed in this folder, and any other reopened session's is known once
    a list has said where it works."""
    if not switch.folder_findable:
        return False
    if switch.folder is not None or not switch.find_folder:
        return True
    return lookup is not None and lookup.done and lookup.folder is not None


def _start_event(call_id: str, call: dict[str, Any], raw: str) -> StreamEvent:
    name, kind, status = _str(call.get("name")), _str(call.get("kind")), _str(call.get("status"))
    raw_input = call.get("rawInput")
    raw_input = raw_input if isinstance(raw_input, (dict, str)) else None
    if name == "run_command":
        line = _str(raw_input.get("CommandLine")) if isinstance(raw_input, dict) else None
        return StreamEvent("command", text=line or _str(call.get("title")), tool="run_command", input=raw_input,
                           item_id=call_id, status=status, raw_type=raw)
    if name == "call_mcp_tool":
        server, tool, args = _mcp_parts(raw_input)
        return StreamEvent("tool_call", tool=f"{server}.{tool}", input=args, item_id=call_id, status=status,
                           raw_type=raw)
    return StreamEvent("tool_call", tool=name or kind, input=raw_input, path=_call_path(call),
                       paths=_call_paths(call), item_id=call_id, status=status, raw_type=raw)


def _result_events(call_id: str, call: dict[str, Any], raw: str) -> list[StreamEvent]:
    name, kind, status = _str(call.get("name")), _str(call.get("kind")), _str(call.get("status"))
    raw_input = call.get("rawInput")
    raw_input = raw_input if isinstance(raw_input, (dict, str)) else None
    if name == "run_command":
        line = _str(raw_input.get("CommandLine")) if isinstance(raw_input, dict) else None
        output, exit_code = _command_output(call)
        return [StreamEvent("command_result", text=line or _str(call.get("title")), tool="run_command",
                            input=raw_input, output=output, exit_code=exit_code, item_id=call_id, status=status,
                            raw_type=raw)]
    if name == "call_mcp_tool":
        server, tool, args = _mcp_parts(raw_input)
        return [StreamEvent("tool_result", tool=f"{server}.{tool}", input=args, output=_output(call),
                            item_id=call_id, status=status, raw_type=raw)]
    if kind == "edit" and status == "completed":
        diffs = _diffs(call)
        if diffs:
            return [StreamEvent("file_edit", path=path, text=text, tool=name or kind, paths=_call_paths(call),
                                item_id=call_id if len(diffs) == 1 else f"{call_id}:{n}", status=status,
                                raw_type=raw)
                    for n, (path, text) in enumerate(diffs, start=1)]
    return [StreamEvent("tool_result", tool=name or kind, input=raw_input, output=_output(call), path=_call_path(call),
                        paths=_call_paths(call), item_id=call_id, status=status, raw_type=raw)]


def _command_output(call: dict[str, Any]) -> tuple[str | None, int | None]:
    """A command's output and exit code. agy's `rawOutput.output` holds a line or two about how it ended, then
    `Command output:` and the output; a refused command's `rawOutput` is agy's denial as a string."""
    raw = call.get("rawOutput")
    if isinstance(raw, str):
        return raw, None
    if isinstance(raw, dict):
        text = raw.get("output")
        exit_code = _int(raw.get("exit_code"))
        if isinstance(text, str):
            found = _OUTPUT_RE.search(text)
            return (found.group(1) if found else text), exit_code
        return _content_text(call), exit_code
    return _content_text(call), None


def _output(call: dict[str, Any]) -> str | None:
    """A tool's output: the text of its `content`, else its `rawOutput` (a string as it is, else as JSON)."""
    text = _content_text(call)
    if text is not None:
        return text
    raw = call.get("rawOutput")
    if raw is None or raw == {}:
        return None
    return raw if isinstance(raw, str) else _as_json(raw)


def _content_text(call: dict[str, Any]) -> str | None:
    texts = []
    for entry in _list(call.get("content")):
        inner = entry.get("content")
        if entry.get("type") == "content" and isinstance(inner, dict) and isinstance(inner.get("text"), str):
            texts.append(inner["text"])
    return "\n".join(texts) if texts else None


def _diff_entries(call: dict[str, Any]) -> list[dict[str, Any]]:
    return [e for e in _list(call.get("content")) if e.get("type") == "diff" and isinstance(e.get("newText"), str)]


def _diffs(call: dict[str, Any]) -> list[tuple[str, str]]:
    """Each `diff` entry of a call's `content`: its path as shown, and a unified diff of its old and new text (a new
    file has no old text, and its diff is against nothing)."""
    out = []
    for entry in _diff_entries(call):
        path = _path(_str(entry.get("path")) or _call_path(call) or "")
        old = entry.get("oldText") if isinstance(entry.get("oldText"), str) else None
        lines = difflib.unified_diff((old or "").splitlines(), entry["newText"].splitlines(),
                                     fromfile=path if old is not None else "/dev/null", tofile=path, lineterm="")
        out.append((path, "\n".join(lines)))
    return out


def _call_paths(call: dict[str, Any]) -> tuple[str, ...]:
    """Every path a call's locations name, in order, then its input's: a call can name more than one file."""
    found = [_path(entry["path"]) for entry in _list(call.get("locations")) if isinstance(entry.get("path"), str)]
    raw_input = call.get("rawInput")
    if isinstance(raw_input, dict):
        found += [_path(raw_input[key]) for key in ("Path", "TargetFile", "AbsolutePath", "path")
                  if isinstance(raw_input.get(key), str)]
    return tuple(dict.fromkeys(found))


def _call_path(call: dict[str, Any]) -> str | None:
    for entry in _list(call.get("locations")):
        if isinstance(entry.get("path"), str):
            return _path(entry["path"])
    raw_input = call.get("rawInput")
    if isinstance(raw_input, dict):
        for key in ("Path", "TargetFile", "AbsolutePath", "path"):
            if isinstance(raw_input.get(key), str):
                return _path(raw_input[key])
    return None


def _path(path: str) -> str:
    """A path as abc shows it: agy wrote some as `/C:/...`, and the slash before a drive letter is dropped."""
    return _DRIVE_RE.sub(r"\1", path)


def _shown(text: str) -> str:
    """agy's whole message as abc shows it. A Markdown link to a file of agy's own folder (its plan, its
    walkthrough) shows the file's path in its place: the screen shows a link's words and not where it leads, and
    agy's `/artifact`, which opens such a file, does not run in abc. Every other link stays as agy wrote it, and so
    does one abc cannot read as a URL (`file://[x` is no URL to `urlsplit`)."""

    def one(found: re.Match[str]) -> str:
        try:
            url = urlsplit(found.group(1))
        except ValueError:
            return found.group(0)
        if url.netloc not in ("", "localhost"):
            return found.group(0)
        path = _path(unquote(url.path))
        if AGY_OWN_FILES not in path.replace("\\", "/").lower() or "`" in path:
            return found.group(0)
        return f"`{path}`"

    return _FILE_LINK_RE.sub(one, text)


def _mcp_parts(raw_input: Any) -> tuple[str, str, dict[str, Any] | str | None]:
    raw_input = raw_input if isinstance(raw_input, dict) else {}
    args = raw_input.get("Arguments")
    return (_str(raw_input.get("ServerName")) or "?", _str(raw_input.get("ToolName")) or "?",
            args if isinstance(args, (dict, str)) else None)


def _as_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2)


def _list(value: Any) -> list[dict[str, Any]]:
    return [entry for entry in value if isinstance(entry, dict)] if isinstance(value, list) else []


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


def _image_bytes(attachment: ImageAttachment) -> bytes:
    """One attachment's bytes: those held in memory, else the file at its path, read now (as the Claude route reads
    one). An image that is empty or larger than `MAX_IMAGE_BYTES` is refused, a file before it is read."""
    name = attachment.path or "given"
    if attachment.data is not None:
        data = attachment.data
        size = len(data)
    elif attachment.path:
        try:
            size = Path(attachment.path).stat().st_size
        except (OSError, ValueError) as exc:  # ValueError: a path no file can have (a NUL in it)
            raise OrchestratorError(IMAGE_UNREADABLE.format(path=attachment.path,
                                                            error=getattr(exc, "strerror", None) or exc)) from exc
        data = b""
    else:
        raise OrchestratorError(IMAGE_EMPTY)
    if size > MAX_IMAGE_BYTES:
        raise OrchestratorError(IMAGE_TOO_LARGE.format(name=name, size=size, limit=MAX_IMAGE_BYTES))
    if attachment.data is None:
        try:
            data = Path(attachment.path).read_bytes()  # type: ignore[arg-type]
        except (OSError, ValueError) as exc:
            raise OrchestratorError(IMAGE_UNREADABLE.format(path=attachment.path,
                                                            error=getattr(exc, "strerror", None) or exc)) from exc
        if len(data) > MAX_IMAGE_BYTES:  # it grew between the two looks
            raise OrchestratorError(IMAGE_TOO_LARGE.format(name=name, size=len(data), limit=MAX_IMAGE_BYTES))
    if not data:
        raise OrchestratorError(IMAGE_NO_BYTES.format(name=name))
    return data


def _apply_to(switch: _Switch, reply: Reply) -> None:
    """A `set_config_option` reply on the way to a session: its `configOptions` are the truth, kept in `switch`."""
    result = reply.result if isinstance(reply.result, dict) else {}
    config = _list(result.get("configOptions"))
    if config:
        switch.model = _current(config, MODEL_OPTION) or switch.model
        switch.effort = _current(config, LEVEL_OPTION)


# --- sessions -----------------------------------------------------------------------------------


def _rows(result: Any, cwd: str, jobs: Mapping[str, _JobSession]) -> list[_Row]:
    """The sessions of a `session/list` reply that are in the folder `cwd`, newest first by `updatedAt` (agy's own
    order breaks a tie, and one whose time cannot be read goes last). A bridge job's is marked, and named by the job
    when it has a name of its own."""
    result = result if isinstance(result, dict) else {}
    rows = []
    for entry in _list(result.get("sessions")):
        session_id, folder = _str(entry.get("sessionId")), _str(entry.get("cwd"))
        if not session_id or not folder or not same_folder(_path(folder), cwd):
            continue
        job = jobs.get(session_id)
        name = (job.name if job is not None else None) or _str(entry.get("title")) or None
        rows.append(_Row(session_id, name, _when(entry.get("updatedAt")), job is not None))
    rows.sort(key=lambda row: row.used_at if row.used_at is not None else float("-inf"), reverse=True)  # stable
    return rows


def _when(value: Any) -> float | None:
    """agy's `updatedAt` (ISO 8601, UTC) in seconds since the epoch; None when it cannot be read."""
    try:
        return datetime.fromisoformat(value).timestamp()
    except (TypeError, ValueError):
        return None


def read_bridge_jobs(state_dir: Path | None, backend: str = SAFETY_BACKEND) -> dict[str, _JobSession]:
    """The agy sessions of the bridge's own agy jobs, by session id (see Bridge jobs). No folder or no file is no job
    at all, and so is a database that cannot be read: use `_read_jobs` to tell that case apart. `backend` reads
    another backend's jobs the same way (`claude` for the Claude Code route's saved sessions)."""
    return _read_jobs(state_dir, backend) or {}


def _read_jobs(state_dir: Path | None, backend: str = SAFETY_BACKEND) -> dict[str, _JobSession] | None:
    """The agy sessions of the bridge's own agy jobs (or `backend`'s), by session id, or None when they cannot be
    known (see Bridge jobs). `bridge.db` itself is never opened: it is copied with its `-wal` into a temp folder until a copy settles,
    the copy is read, then deleted. Blocking: run it off the event loop."""
    if state_dir is None:
        return {}
    database = state_dir / "bridge.db"
    try:
        if _stat(database) is None:
            return {}  # no database: the bridge never ran here
        folder = Path(tempfile.mkdtemp(prefix="abc-agy-jobs-"))
    except OSError:
        return None
    try:
        for attempt in range(COPY_TRIES):
            if attempt:
                time.sleep(COPY_PAUSE)
            try:
                if not _copy_settled(database, folder):
                    continue
                return _jobs_of(*_query_jobs(folder / database.name, backend))
            except FileNotFoundError:
                if _stat(database) is None:
                    return {}
            except (OSError, sqlite3.Error):
                pass  # a copy torn by a write, or a file that is no database: tried again, then unknown
        return None
    except OSError:
        return None
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def _stat(path: Path) -> tuple[int, int] | None:
    """A file's size and modification time, or None when there is no such file."""
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    return info.st_size, info.st_mtime_ns


def _copy_settled(database: Path, folder: Path) -> bool:
    """Copies `database` and its `-wal` (when there is one) into `folder` under the same names. True when neither
    file changed, appeared or went away while it was copied."""
    wal = database.with_name(database.name + "-wal")
    before = (_stat(database), _stat(wal))
    shutil.copyfile(database, folder / database.name)
    copied_wal = folder / wal.name
    if before[1] is not None:
        shutil.copyfile(wal, copied_wal)
    else:
        copied_wal.unlink(missing_ok=True)
    return (_stat(database), _stat(wal)) == before


def _query_jobs(copy: Path, backend: str = SAFETY_BACKEND) -> tuple[list[tuple[Any, ...]], dict[str, str]]:
    """The agy jobs' rows of a copy of `bridge.db`, newest first, each with its owner's row when there is one; and
    the agy sessions the bridge would not resume (`_unsettled`), read on the same connection."""
    connection = sqlite3.connect(str(copy), timeout=0, isolation_level=None)
    try:
        columns = {str(row[1]) for row in connection.execute("PRAGMA table_info(owners)")}
        identity = "o.process_identity" if "process_identity" in columns else "NULL"  # added by a later migration
        job_columns = {str(row[1]) for row in connection.execute("PRAGMA table_info(jobs)")}
        invoked = "j.provider_invoked" if "provider_invoked" in job_columns else "j.started_at IS NOT NULL"  # as well
        rows = connection.execute(JOBS_QUERY.format(identity=identity, invoked=invoked), (backend,)).fetchall()
        return rows, _unsettled(connection, backend)
    finally:
        connection.close()


def _unsettled(connection: sqlite3.Connection, backend: str = SAFETY_BACKEND) -> dict[str, tuple[str, str]]:
    """The agy sessions whose last stopped job's turn may still run at agy, each with that job's id and its
    `provider_state` (unknown only for a job the bridge recovered after its bridge process ended), as the bridge
    judges them before it lets a job resume a session: its own check, `storage._reconcile_session_safety_cur`, run
    read-only (`persist=False`) on the copy for every agy session its safety table names (it outlives the jobs the
    bridge prunes) and every agy session whose stopped job left `provider_state` possibly_running or unknown."""
    connection.row_factory = sqlite3.Row
    cursor = connection.cursor()
    sessions = {str(row[0]) for row in cursor.execute(
        "SELECT session_id FROM session_safety_state WHERE backend = ?", (backend,))}
    sessions |= {str(row[0]) for row in cursor.execute(
        "SELECT DISTINCT session_id FROM jobs WHERE backend = ? AND session_id IS NOT NULL "
        "AND provider_state IN ('possibly_running', 'unknown')", (backend,))}
    unsettled = {}
    for session_id in sorted(sessions):
        block = _reconcile_session_safety_cur(cursor, backend, session_id, persist=False)
        if block is not None:
            unsettled[session_id] = (block[0], block[1])
    return unsettled


def _jobs_of(rows: list[tuple[Any, ...]],
             unsettled: Mapping[str, tuple[str, str]] | None = None) -> dict[str, _JobSession]:
    """Each session's jobs merged, every key on its own: held while any of its queued or running jobs has a live
    owner, and named by its newest job with a label, else by its newest job's first prompt line. A session the bridge
    would not resume (`unsettled`) carries the job that blocks it, and is a bridge job's session even when the bridge
    has pruned its jobs. So does a session whose queued or running job's owner has ended, unless the job was queued
    and never started: the bridge has not recovered that job yet, and once it does (`storage._recover_job_row_cur`,
    failed with `provider_state` unknown) it blocks the session the same way, since agy's turn may still run. Such a
    job, recovered or not, is marked `ended`: nobody stopped it."""
    held: dict[str, bool] = {}
    labels: dict[str, str] = {}
    lines: dict[str, str] = {}
    orphaned: dict[str, str] = {}
    for (session_id, requested, status, label, preview, owner, pid, exited_at, identity, invoked, started_at,
         job_id) in rows:  # newest first
        active = status in ("queued", "running")
        holds = active and _owner_alive(owner, pid, exited_at, identity)
        never_started = status == "queued" and not invoked and started_at is None
        if active and not holds and not never_started and session_id is not None:
            orphaned.setdefault(session_id, str(job_id))
        named = _job_name(label, None)
        line = _job_name(None, preview)
        for key in {session_id, requested} - {None}:
            held[key] = held.get(key, False) or holds
            if named is not None:
                labels.setdefault(key, named)
            if line is not None:
                lines.setdefault(key, line)
    # once recovered, the ended owner's job is the session's newest
    blocks = {**(unsettled or {}), **{key: (job, "unknown") for key, job in orphaned.items()}}
    return {key: _JobSession(held.get(key, False), labels.get(key) or lines.get(key),
                             blocks[key][0] if key in blocks else None,
                             key in blocks and blocks[key][1] == "unknown")
            for key in {*held, *blocks}}


def _owner_alive(owner: Any, pid: Any, exited_at: Any, identity: Any) -> bool:
    """Whether a job's bridge process is still running, as the bridge's store judges an owner. A job whose owner has
    no row is not: a bridge registers its owner before any job, and the store takes such a job as ended."""
    if owner is None:
        return False
    return _is_owner_row_alive(pid, exited_at, identity, is_pid_alive_fn=is_pid_alive,
                               process_identity_fn=process_identity)


def _job_problem(jobs: Mapping[str, _JobSession] | None, session_id: str) -> str | None:
    """Why the session cannot be reopened now: a running bridge job holds it, a stopped one's turn may still run at
    agy (the bridge would not resume it either), or the jobs cannot be known."""
    if jobs is None:
        return JOBS_UNKNOWN.format(id=session_id)
    job = jobs.get(session_id)
    if job is not None and job.running:
        return JOB_HOLDS.format(id=session_id)
    if job is not None and job.unsettled is not None:
        return (JOB_ORPHANED if job.ended else JOB_UNSETTLED).format(job=job.unsettled, id=session_id)
    return None


def _job_name(label: Any, preview: Any) -> str | None:
    """A job's own name: its label, else the first line of its prompt cut to `JOB_NAME_CHARS`."""
    if isinstance(label, str) and label.strip():
        return label.strip()
    lines = preview.strip().splitlines() if isinstance(preview, str) else []
    first = lines[0].strip() if lines else ""
    return first[:JOB_NAME_CHARS] or None


def _with_images(updates: list[dict[str, Any]], record: agy_past_images.Record | None) -> list[dict[str, Any]]:
    """A replay with the images of agy's own `record` of the session laid on it (`agy_past_images.restore`), for
    `_history`; the replay as it is with no record, or with one that does not fit."""
    if not record:
        return updates
    try:
        return agy_past_images.restore(updates, record, _SLASH_RE)
    except Exception:  # noqa: BLE001 - a record abc cannot lay on the replay: the replay alone
        return updates


def _history(updates: list[dict[str, Any]]) -> SessionHistory | None:
    """A reopened session's earlier conversation, from agy's replay of it (see Reopening a session): each user
    message opens a past turn, the text that follows it is one message (or thinking) per run of pieces, and each
    tool call of the turn is its start and result events at the place it first came. The newest whole turns are
    kept as the Codex route keeps them (`codex_history._newest`), chosen by how many entries each holds before any
    of them is built, so no diff is made for a turn left out. None when there is no turn."""
    turns: list[tuple[list[Any], dict[str, dict[str, Any]]]] = []  # each turn's entries and its own tool calls
    text: _Text | None = None
    texts = 0
    slash: str | None = None  # a one-word `/...` message, joined with the next when that starts with a space

    def turn() -> tuple[list[Any], dict[str, dict[str, Any]]]:
        if not turns:
            turns.append(([], {}))  # what came before the first user message
        return turns[-1]

    def open_turn(message: str) -> None:
        nonlocal text
        text = None
        turns.append(([UserMessage(message)], {}))

    def flush() -> None:
        nonlocal slash
        if slash is not None:
            open_turn(slash)
            slash = None

    for update in updates:
        kind = update.get("sessionUpdate")
        content = update.get("content")
        piece = content.get("text") if isinstance(content, dict) else None
        if kind == "user_message_chunk" and isinstance(piece, str):
            if slash is not None and piece.startswith(" "):
                piece, slash = slash + piece, None  # a message sent in plan mode: `/plan`, then ` <the message>`
            else:
                flush()
                if _SLASH_RE.fullmatch(piece):
                    slash = piece
                    continue
            open_turn(piece)
        elif kind in ("agent_message_chunk", "agent_thought_chunk"):
            flush()  # the agent answered: a `/...` word before it was a message of its own
            if not (isinstance(piece, str) and piece):
                continue
            shown = "message" if kind == "agent_message_chunk" else "thinking"
            if text is None or text.kind != shown:
                texts += 1
                text = _Text(shown, f"history:{texts}")
                turn()[0].append(text)
            text.pieces.append(piece)
        elif kind in ("tool_call", "tool_call_update"):
            flush()
            call_id = _str(update.get("toolCallId"))
            if not call_id:
                continue
            text = None  # the pieces after it are another text
            entries, calls = turn()
            if call_id not in calls:
                calls[call_id] = {}
                entries.append(("call", call_id))
            calls[call_id].update({k: v for k, v in update.items() if k != "sessionUpdate"})
    flush()
    if not turns:
        return None
    sizes = [PastTurn((None,) * _entry_count(*raw), "completed") for raw in turns]  # type: ignore[arg-type]
    chosen = turns[len(turns) - len(_newest(sizes)):]
    kept = _newest([*(_past_turn(*raw) for raw in chosen[:-1]), _past_turn(*chosen[-1], newest=True)])
    return SessionHistory(tuple(kept), older=len(kept) < len(turns))


def _entry_count(raw: list[Any], calls: dict[str, dict[str, Any]]) -> int:
    """How many entries `_past_turn` makes of a turn, without making them."""
    count = 0
    for entry in raw:
        count += 1
        if isinstance(entry, tuple):
            count += _result_count(calls[entry[1]])
    return count


def _result_count(call: dict[str, Any]) -> int:
    """How many events `_result_events` makes of a call, without making them."""
    status = call.get("status")
    if status not in ("completed", "failed"):  # as `_past_turn` asks
        return 0
    if _str(call.get("name")) not in ("run_command", "call_mcp_tool") and _str(call.get("kind")) == "edit" \
            and status == "completed":
        return len(_diff_entries(call)) or 1
    return 1


def _past_turn(raw: list[Any], calls: dict[str, dict[str, Any]], *, newest: bool = False) -> PastTurn:
    """One turn of the replay as the screen shows it: `interrupted` when it ends on a command Stop ended, with no
    text after it (agy keeps no stop reason), else `completed`. For the `newest` turn kept, which `_newest` cuts when
    it alone is over `HISTORY_ENTRIES`, the entries the cut leaves out are not built: each is a None that the cut
    counts and drops, so a long turn makes no diff it does not show."""
    head, first, skipped = 0, 0, 0  # `raw[:head]` is built, then `skipped` Nones, then `raw[first:]`
    if newest:
        total = _entry_count(raw, calls)
        if total > HISTORY_ENTRIES:
            head = 1 if raw and isinstance(raw[0], UserMessage) else 0  # what `_cut` keeps first
            shown, first = 0, len(raw)
            while first > head and shown < HISTORY_ENTRIES - head:  # the newest entries, as many as `_cut` keeps
                first -= 1
                shown += _entry_count([raw[first]], calls)
            skipped = total - head - shown
    built = [*raw[:head], *raw[first:]] if skipped else raw
    entries: list[StreamEvent | UserMessage | None] = []
    for n, entry in enumerate(built):
        if n == head and skipped:
            entries += [None] * skipped
        if isinstance(entry, _Text):
            whole = "".join(entry.pieces)
            entries.append(StreamEvent(entry.kind, text=_shown(whole) if entry.kind == "message" else whole,
                                       item_id=entry.item_id, raw_type=f"{LOAD_SESSION}:agent_{entry.kind}_chunk"))
        elif isinstance(entry, tuple):
            call_id = entry[1]
            call = calls[call_id]
            entries.append(_start_event(call_id, call, LOAD_SESSION))
            if call.get("status") in ("completed", "failed"):
                entries += _result_events(call_id, call, LOAD_SESSION)
        else:
            entries.append(entry)
    return PastTurn(tuple(entries), "interrupted" if _stopped(raw, calls) else "completed")  # type: ignore[arg-type]


def _stopped(raw: list[Any], calls: dict[str, dict[str, Any]]) -> bool:
    """Whether a turn ends on a command Stop ended, with no text after it. Only its newest entries tell."""
    for entry in reversed(raw):
        if isinstance(entry, _Text):
            return False  # the turn went on after the command
        if isinstance(entry, tuple):
            call = calls[entry[1]]
            if call.get("status") in ("completed", "failed"):
                output = call.get("rawOutput")
                return isinstance(output, dict) and str(output.get("output") or "").startswith(STOPPED_OUTPUT)
    return False


def _ignore(_: Any) -> None:
    """A reply, error or failure that is passed over."""


async def _maybe(value: Any) -> None:
    if inspect.isawaitable(value):
        await value


async def _list_mcp(argv: list[str], env: dict[str, str], cwd: str,
                    change: McpChange) -> tuple[bool | None, str | None]:
    """`agy mcp list`: whether the change's name is there, or None with why it is not known (agy's text, masked and
    cut). Never its table in a line: it shows the other servers' commands and URLs."""
    try:
        result = await mcp_edit.run_side(argv, cwd=cwd, env=env)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # the list could not be run
        return None, mcp_edit.agent_text(f"{type(exc).__name__}: {exc}", change)
    if result.code != 0:
        why = mcp_edit.first_line(result.err)
        return None, mcp_edit.agent_text(why, change) if why else MCP_LIST_CODE.format(code=result.code)
    return change.name in _listed_servers(result.out), None


def _listed_servers(out: str) -> set[str]:
    """The names in `agy mcp list`'s table: the first column of each row under its header, the columns two or more
    spaces apart. No header, no servers."""
    names: set[str] = set()
    header = False
    for line in out.splitlines():
        cells = re.split(r"\s{2,}", line.strip())
        if not header:
            header = tuple(cell.upper() for cell in cells[:3]) == MCP_LIST_HEADER
            continue
        if cells and cells[0]:
            names.add(cells[0])
    return names

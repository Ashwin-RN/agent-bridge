# Live checks

`uv run pytest` starts no real CLI. These scripts do: they run this checkout's bridge against the real `codex`, `agy` and `claude` CLIs, so they spend a little quota and need each CLI installed and signed in. Run them by hand before a release or after a change to a runner, the tool surface or the task rows.

Each one starts the bridge with `AGENT_BRIDGE_STATE_DIR` set to a new temp folder, so the real `~/.agent-bridge` is never read or written. Each prints `PASS` or `FAIL` and exits 1 on a failure.

Run from the checkout:

| Command | What it proves | Spends |
|---|---|---|
| `uv run python scripts/live-checks/smoke_backends.py` | One read-only job on each backend completes and its reply is the word in a note file. Name backends to run fewer: `smoke_backends.py codex neon`. | A tiny job on Codex (effort low), Gemini Flash and Claude Haiku |
| `uv run python scripts/live-checks/smoke_resume.py` | A second turn with `resume_from` on each backend keeps the session and recalls a word from the first turn. Name backends to run fewer. | Two tiny jobs on Codex (effort low), Gemini Flash and Claude Haiku |
| `uv run python scripts/live-checks/smoke_review.py` | Codex's own review of an uncommitted change, through `run` with `review`, completes and names the changed line. | A small Codex review at effort low |
| `uv run python scripts/live-checks/task_rows_claude_code.py` | Claude Code is given a bridge job as a background task: the bridge answers `run` with a task, Claude Code polls it with `tasks/get`, and the result reaches the model. Prints the client name seen on the wire. | A short Claude Haiku session and one tiny Codex job |
| `uv run python scripts/live-checks/chat_claude_session.py` | The chat orchestrator drives one real Claude Code session: two turns with an approval allowed always and one denied, a mode, model and effort switch, a context refresh, a background task stopped with `stop_task`, an interrupt with an approval open, and a reply after it. `--wire <file>` keeps every JSON line. Loads no MCP server. | A short Claude Haiku session at effort low |
| `uv run python scripts/live-checks/chat_codex_session.py` | The chat orchestrator drives one real `codex app-server` session: the start, one short turn, and a usage refresh. Each option adds steps: see [the options of the Codex check](#the-options-of-chat_codex_sessionpy) | One tiny Codex turn at effort low. Each option adds to that, as its entry says |
| `uv run python scripts/live-checks/stages.py` | A made-up folder with an `abc.md` runs from start to end: a command, an agent that sorts, and an agent that writes and is checked by a second one. The report is spoiled once behind its writer's back and has to be caught; a run is killed while an agent is at work and the next one goes on from there. Name agents to run fewer: `stages.py claude`. | About nine short jobs for each agent, on Claude Haiku, Codex (Astra) and Gemini Neon |

`tee.py` copies every line between a host and a stdio server to a log file; `task_rows_claude_code.py` uses it and prints where the log is.

What these do not cover: the task row as drawn in an interactive Claude Code window, hosts other than Claude Code, and Linux or macOS (they have only been run on Windows).

## The options of `chat_codex_session.py`

Without an option: the chat orchestrator drives one real `codex app-server` session: the handshake and `SessionReady` with the models, one short turn streamed as pieces and ending with its token counts, and a usage refresh after it, in the mode given by `--mode` (the adapter's default when not given), checking that no approval is asked in a mode that never asks. Prints events only, never the wire, the account reply or the environment. `--model` and `--effort` choose the start. The bridge server Codex starts gets a temp state folder, and when the session lists an `agent-bridge` server the check proves it by finding the bridge's database there; `--no-isolate-bridge` lets that server use the real state folder.

Each option below is off by default.

### `--switch`

It switches the effort to another one the model offers, the model to another listed model and back, and the mode to `ask` (or `workspace` from `ask`) and back: each must come back as a `StateChanged` with what was asked, with no `CallFailed`, Codex's own `thread/settings/updated` must then hold the same model, effort, approval policy and sandbox as the adapter, and a short turn after the switches must complete.

Spends: one more short turn.

### `--plan`

It writes a one-line `notes.txt` in the working folder, switches to `plan` (unless the session started there) and asks Codex to plan adding one line to it; when the plan approval comes it is answered yes, and the step checks that the plan cannot be edited, that exactly one `TurnEnded`, completed, comes for the whole thing, that the file then holds the line, that a `StateChanged` goes back to the mode the step started in (`workspace` for a session started in plan), and that no `CallFailed` came.

Spends: a planning turn and a turn that edits one file.

### `--job`

Refused with `--no-isolate-bridge`.

What it does, in order:

- Gives the adapter the temp bridge state folder and has Codex call the bridge's `run` three times with a long, harmless prompt for Claude's `haiku`: for the run that waits, the task row must start with its name, backend and model, get its job id from the job's log while the call is open, show an activity line, and end `stopped` when the row is stopped; the run that returns at once must give its job id and is left running; a third turn asks for a run that returns at once and then a long answer, and Stop, sent once the job id is known while the turn runs, must end the turn `interrupted` and the task `stopped`.
- And after close no `CallFailed` may have come and no job of the session may be left `queued` or `running` in the temp folder's `bridge.db`, read-only.

Spends: three short Codex turns and three small Claude jobs, all cancelled early.

### `--stop`

What it does, in order:

- Also runs a long, harmless command (a Python one-liner that prints `1` and then runs `time.sleep` with a number found nowhere else) and stops the turn once the command is running and its output has come: a `command_output` event for the command must arrive before the stop is sent, the turn must end `interrupted` with no result made up for the stopped command, no `CallFailed` may come, a following short turn must complete, and a few seconds later no process whose command line holds the number may be left.
- Needs the `py` launcher.

Spends: two more short turns.

### `--steer`

What it does, in order:

- Sends a message into a running turn once its reply streams: it must be delivered, the reply must end with the word the message asked for, and the turn must complete.
- Then a steer followed at once by Stop must come back with the reason `stopped` before the turn ends, and never be delivered; then, in mode `ask` (switched to and back when needed), a command that writes a file in a new folder under the home folder (outside the project and the temp folder; removed after) is answered No with a message: the reply must follow the message, the message must be shown once as a notice, the file must not be written, and no `CallFailed` may come.

Spends: three more turns, two of them cut short.

### `--reopen`

Refused with `--no-isolate-bridge`.

What it does, in order:

- Asks the first session to remember a word, closes it, and reopens it with `resume` and the same temp bridge state folder: `SessionReady` must carry the same session id, the history shown after it must hold that turn's message and reply, a turn must recall the word, and a turn that calls the bridge's `usage` tool must complete with no approval asked while a new bridge process registers itself in the temp folder's `bridge.db` (read-only).
- While it is open, a second orchestrator reopening the same session must end its start with the line saying it is open in another window.
- After it is closed, one started with `continue` must reopen the same session.

Spends: three more short turns.

### `--commands`

What it does, in order:

- Renames the session and must see the name in a repeated `SessionReady` before the line that says it.
- Asks Codex to remember a word, runs the compact command and must see `thread/compact/start` written once and one turn start and complete with the compacting lines and usage during it, then a new turn must recall the word.
- Then runs the compact command while a long reply streams, which must give the line saying to wait, write nothing, and leave the turn to complete by itself, not interrupted; no `CallFailed` may come.

Spends: three more short turns and one compaction.

### `--review`

Refused with `--cwd`.

What it does, in order:

- First makes the new temp working folder a Git folder with `git`, before the session starts: one file committed with a made-up identity given on the command line (no system or global Git config of the machine's is read), then changed and left uncommitted.
- It then runs the review command with nothing after it, which must write `review/start` once (counted from the wire log, never printed) and be exactly one turn, started and completed, opening with the line saying what is reviewed, with the review's text arriving once and not empty.
- Then the review command with a branch that does not exist, which must write nothing and give the plain line saying so; no `CallFailed` may come.

Spends: one review turn of a one-line change.

### `--sessions`

Refused with `--no-isolate-bridge`.

What it does, in order:

- Asks the session to remember a word, then starts a fresh session in the same window, which must come with a new id and not know the word.
- Lists the folder's sessions, which must hold the first with its first message and mark the fresh one as current.
- Opens the first again by id, which must bring its `SessionReady` and its history, and a turn there must recall the word.
- Checks that the temp bridge state folder's `bridge.db` exists and that every `thread/start` and `thread/resume` written carried the bridge's config with the temp state folder (counted from the wire log, never printed).
- Then opens an id that no session has, which must be refused with the line for no such session while the window stays where it was, as a turn after it shows; no other `CallFailed` may come.

Spends: four more short turns.

### `--sub-agents`

**This one can start real jobs.** It gives the small model the bridge, and only the state folder is a throwaway one: in one run the model started three Codex jobs and three agy jobs at the bridge's default models. Point the other CLIs' paths at files that do not exist first (`AGENT_BRIDGE_AGY_BIN`, `AGENT_BRIDGE_CLAUDE_BIN`).

What it does, in order:

- Asks Codex to start one sub-agent of its own that runs a short, harmless command (a Python one-liner) and replies with one word, and to wait for it: a task row with `activity` set must start for it with its kind, backend, label and model, its work must come as task events with its command among them, no plain activity of that command may reach the conversation, one answer holding the word must come for it, marked as the sub-agent's and carrying its nickname, its row must have had the sub-agent's nickname before it ended and must end `finished`, and the turn must complete.
- Then a turn asks for one sub-agent that runs a long, harmless command (a Python one-liner that sleeps a number of seconds found nowhere else) and, once that command has started and its process is seen, Stop is sent: the turn must end `interrupted`, the row `stopped`, and a few seconds later no process whose command line holds the number may be left (counted, never printed).
- Then a turn asks for two sub-agents at once and one is stopped with `stop_task` once its long command runs: its row must end `stopped`, its process must be gone, the turn must show the one line that told Codex, the stopped one must not be given work again, the other must finish and the main turn must complete by itself.
- Then a turn starts a sub-agent the main agent does not wait for: the turn must complete with it still running, a fresh session must be refused with the line that counts it, its answer and its row's end must come with no turn open, and the sessions must be listed once it has ended; no `CallFailed` may come.
- Last, without `--reopen`, the session is closed while a sub-agent's long command runs, and no process of it may be left.
- Needs the `py` launcher.

Spends: two more turns, each starting one sub-agent, the second cut short.

### `--nvidia`

Refused with `--no-isolate-bridge` and with `--job`.

What it does, in order:

- Runs the same session and steps on the NVIDIA route, with a new temp folder as its Codex home.
- Isolation comes first: the bridge abc hands over gets the temp state folder, that home, and paths that do not exist for the Codex, Claude and Antigravity programs, so a job the model starts fails at once; the adapter starts nothing unless its config carries all of them, and each `thread/start` and `thread/resume` is checked for them just before it is written (never printed): one that lacks one is not written, the start or the switch fails, and nothing more is sent.
- Before the session, a start whose key variable is not set must end with the line naming it and start no process.
- At start-up one model must be listed, the configured NVIDIA model, images must not be offered and a message with one must be refused before anything is written, and `agent-bridge` must reach `ready`; the first turn is checked as on the Codex route with Codex's warning about the model's missing metadata shown at most once, and a turn that calls the bridge's `usage` tool must get the tool's own reply from `agent-bridge.usage` (a failed call does not count) with no approval asked, with the bridge's database in the temp state folder and the bridge registered in it, and the warning not shown again.
- The steps handle what differs: `--switch` has one model, so the model is not switched; `--reopen`'s second window must be refused with the line that a bridge job may be using the session; `--sub-agents` asks for Codex's own `spawn_agent` tool by name and has each task end with a note to run its command exactly as written (the model was seen to shorten the long sleeps or refuse them), and the first sub-agent's row must carry the first line of its task as its label; `--review` then sends one short turn, which must complete, since Codex resends the saved history with every turn and NVIDIA refuses some items Codex saves (an approved plan's was one).
- NVIDIA's free tier refuses requests that come too fast, so on this route each new turn, and `/review` or `/compact`, waits until a minute after the last turn ended, and `--plan` waits a minute before it says yes, since yes starts a new turn at once; a message sent into a running turn goes at once.
- Last, every `thread/start` and `thread/resume` must have carried the isolation variables, the real `bridge.db` and its `-wal`, `-shm` and `-journal` files must have the same size and time (none is opened), no session file under the real Codex and NVIDIA homes' `sessions` folders may be new or written (names, sizes and times only), and the real NVIDIA home's folder and `config.toml` must be unchanged; each is read at its default place and where the environment or the bridge's settings put it, a home that cannot be read is a FAIL (before the session, nothing is started), and a run that ends early compares them too.

Spends: none of this: the same turns on NVIDIA's hosted model only, with no Codex plan and no Claude (`--job` is refused), a minute apart.

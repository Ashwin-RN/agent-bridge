# Verification log

Dated runs and test observations moved out of the main documentation. Each entry records what was checked, when (where a date was recorded), and what happened.

## Usage dashboard skill headless checks (2026-11-26 and 2026-11-27)

On 2026-11-26 the skill was run headless in each host, against a bridge started from a test folder: Claude Code 2.1.332 (`claude -p "/bridge-usage 7d"`), Codex 0.172.0 (`codex exec '$bridge-usage 7d'`) and `agy` 1.5.18 (`agy -p "/bridge-usage 7d"`). Each loaded the skill from the project folder in the install table, called `usage_dashboard` with `period="7d"`, and printed the view exactly as the tool returned it, with nothing added. `codex exec` called it with no approval setting, because the tool is marked read-only.

On 2026-11-27, after the view began to read live quota and the tool was marked open-world as `get_usage` is, it was run headless again, against a bridge started from a worktree with a test state folder. Codex 0.172.0 (`codex exec '$bridge-usage today'`, approval `never`, no approval setting for the server) called the tool and printed the view as returned, bars included. `agy` 1.5.18 (`agy -p`, with the tool allowed for that session through `--settings`) did the same, asked for the tool by name on a test server entry in `<project>/.agents/mcp_config.json`: an entry there named `agent-bridge` did not take the place of the one in `~/.gemini/config/mcp_config.json`, which answered instead. Claude Code was not run headless again.

The same tests found that the hosts hand a tool result to their model differently: Claude Code passes only the structured part, and Codex and Antigravity pass the text. That is why `usage_dashboard` returns one object, which the bridge sends as both.

## Codex headless approval

In a test of `codex exec` without `default_tools_approval_mode = "approve"`, tools not marked read-only failed with `"MCP tool call requires approval"`: `run_agent` failed, while `list_backends` went through.

## Codex worktree commit on Windows

In testing on Windows, Codex's sandbox refused to commit inside a worktree (`index.lock`, access denied) even though the bridge offered it the main repository's `.git` folder. Edits were left uncommitted in the worktree.

## Claude modes and git push

- **`claude`, `read_only`:** in tests, a write by tool and a write by shell were both refused, and the folder stayed clean.
- **`claude`, `edit`, `worktree=True`:** in a test, the file was made in the worktree, the main checkout stayed clean, and `git push origin HEAD` was denied.
- **Classifier and `git push`:** in testing, Claude Code's `auto` mode classifier allowed a `git push` that the prompt asked for; Claude edit jobs are therefore started with deny rules for the plain forms of `git push`.
- **Managed MCP file:** Claude Code's docs describe setups with a managed MCP file where `--strict-mcp-config` is not accepted; this was not tested here.

## agy headless mode

In testing with `--mode plan` or `--mode accept-edits`, every shell command needed an approval that a headless run could not give, so most jobs ended empty. The bridge therefore starts `agy` with no `--mode`.

## Nesting detection checks

All three nesting protections (environment variable on `agy`, process tree on Codex, and no MCP servers on Claude) were checked with real runs on Windows: a Codex job and an `agy` job, each with the bridge registered, were refused, and a Claude job reported no MCP tools.

On macOS and Linux the process-tree check reads `/proc` or `ps`; those paths have unit tests for their parsing, but were not run on a real machine here.

## Claude quota window reporting

In the runs made here, Claude Code reported only the weekly window, which was past 75% used. An unlisted window was simply not reported and is not known to be empty or full.

## Timeouts and large reads

A job that reads a few large files has taken about three and a half minutes. Because queue time shares the same clock, the 300 second default is tight for real work.

## Haiku wrapper agent token cost

In two short test jobs, each Haiku wrapper agent in Claude Code used about 76,000 Haiku tokens, nearly all of it the agent's own start-up text. The cost did not grow with the size of the job's reply. Each further 90 second `check_jobs` check added about 25,000 more tokens on the Claude plan.

## agy Claude Opus quota consumption

In one test, seven Opus reading jobs through `agy` took 45% of the `agy_claude_gpt` weekly quota.

## abc on NVIDIA live checks and the model used while setting up (2026-12-09)

`scripts/live-checks/chat_codex_session.py --nvidia --plan` was run against NVIDIA's hosted models on 2026-12-09, in a temp state folder, a temp NVIDIA home and a temp work folder, with the real `bridge.db` and Codex session files checked before and after (unchanged every time). On the default model, `nvidia/nemotron-3-ultra-550b-a55b`, the plan was approved and carried out, but the free tier refused a request inside the carry-out turn with "429 Too Many Requests", so that turn ended failed after its work was done (35 of 36 checks). On `nvidia/nemotron-3.5-lightning-30b-a3b` the same check passed whole, 36 of 36, with no 429. `--nvidia --review` on the lighter model then passed every review step: `/review` was one turn that opened with the line saying what is reviewed, its text came once, a branch that does not exist gave the plain line and wrote nothing, and the turn after the review completed, so NVIDIA's server takes the review's items in the history. Its guard on the real Codex sessions failed because five Codex review jobs were started through the real bridge during the run: the five new session files were those jobs (`codex_exec`, in the repository's folders). Its guard on the real `bridge.db` failed for the same reason, and since that guard compares only the file's time, the run shows nothing about that file either way; the plan run before it, with nothing else running, left both unchanged. The real NVIDIA home did not change. Run nothing through the real bridge while a guarded live check runs.

While abc is being set up and tested, the owner's machine has `AGENT_BRIDGE_NVIDIA_MODEL=nvidia/nemotron-3.5-lightning-30b-a3b` set as a user environment variable, so abc, its live checks and the bridge's NVIDIA jobs use the lighter model, which passed the checks the default model was refused in. The coded default is still `nvidia/nemotron-3-ultra-550b-a55b`. Once the setup is done, switch back: remove that user variable (or set it to the 550b model) and restart the hosts so their bridges read it again.

## abc on Codex and NVIDIA after the end reviews' fixes (2026-12-09)

After the end reviews' fixes, the full suite passed alone (1286). `scripts/live-checks/chat_codex_session.py --switch --plan --sessions --sub-agents` was run against Codex 0.172.0 in a temp state folder, on its default model at effort `low`, and passed 74 of 74 checks: switches, a plan approved and carried out, a fresh session, the folder's list, a session reopened by id and an id that has none, and Codex's own sub-agents (answers, Stop, one stopped of two, one that outlives its turn, close with a command running). `--nvidia` on `nvidia/nemotron-3.5-lightning-30b-a3b` passed 29 of 29: the real `bridge.db` and its side files did not change, no session file under the real Codex and NVIDIA homes was made or written, and the real NVIDIA home did not change. When a mode switch is not answered in time, the next `turn/start` states the approval policy, the sandbox and, when needed, the collaboration mode. That call was not recorded, but `codex app-server generate-json-schema --experimental` (0.172.0) has all three on `turn/start`, with the same definitions as on `thread/settings/update`; without `--experimental` the schema leaves `collaborationMode` out.

## abc on Codex and NVIDIA at the close of the reviews (2026-12-10)

The last parts of the review work make abc start no Codex turn in a mode Codex has not confirmed: mode switches go one at a time, and every turn start (a message, an approved plan, `/review`, `/compact`) waits for its switch and, when the mode is not confirmed, for a `thread/settings/update` carrying the whole mode. Nothing about the mode is stated on `turn/start` any more, so the last part of the entry above no longer applies. The full suite passed alone (1339). `scripts/live-checks/chat_codex_session.py --switch --plan --job --stop --steer --reopen --commands --review --sessions --sub-agents` passed 133 of 133 against Codex 0.172.0 before the last fix part, whose paths (a refused or unanswered switch around a plan approval, a `/review` or a sub-agent's input) no capture holds and the live check cannot reach; it was not run again after that part because Codex's quota was out. `--nvidia` on `nvidia/nemotron-3.5-lightning-30b-a3b` passed 29 of 29 after it, with the real `bridge.db`, Codex home and NVIDIA home unchanged. `--nvidia --switch --plan --review --sessions --sub-agents` after it passed 90 of 95: every check of abc's own handling passed (switches, a plan approved and carried out, `/review`, the sessions, the sub-agents' rows, Stop, x on one of two, a fresh session refused while one runs, no process left), and the five that failed were the model's: its main agent's wait timed out and it ended the turn before its sub-agent answered, and a sub-agent called the bridge's `run` tool instead of running its command.

## abc on agy, hand checks (2026-12-09)

The adapter was driven against the real agy, in a temp agy home with a bridge whose programs point at paths that do not exist, by two hand checks. The first part's (start, a command asked and allowed, a steer while a reply streams, Stop during a command, an effort switch during a turn, a switch to an Orchestrator and back, close) passed 18 of 18. The second part's (a turn, the folder's list, `/clear`, `/resume` of the first session with its history and a word recalled, `--continue`, `--resume`, and `--resume` of an id agy does not have) passed 15 of 15. Both left the real agy log, conversations and home folder unchanged and no agy process behind. They ran before the review fixes that were committed with the second part, and were not run again after them because agy's quota was out. The full suite passed alone after the fixes (1380).

## abc on agy, hand checks after the review fixes (2026-12-10)

Both hand checks above were run again against the real agy after the fixes of both reviews of the sessions part, with Claude Sonnet 5.5 at effort low through agy's Claude pool (agy's Gemini pool was out): 18 of 18 and 15 of 15, with the real agy home unchanged and no agy process behind. The adapter is driven the same way whatever the model. After the later part that carries an unanswered `/mode` to a new session, both were run once more, alone, on that code: 18 of 18 and 15 of 15 again, with the same guards. The full suite passed alone after it (1410).
## abc's start-up asks, phase D first part (2026-12-10)

Before the part, the full Codex live check with every option ran on chat at e23eb86: 133 of 133. After the part and the fixes from its two reviews, on gpt-6-luna and Claude Haiku at effort low, with the bridge's state in a temp folder: the Codex `--reopen` live check, 23 of 23; agy's second hand check (sessions) on Claude Sonnet 5.5 at low, 15 of 15 on each of the two commits, with the real agy home unchanged and no agy process left; and by hand through the screen (Textual run headless, the real adapters):

- Codex: `abc "message"` sent and answered; `abc -c "question"` reopened the session, the question below its earlier conversation, answered with the word from it (the opening `SessionReady` said its history follows, the repeat that came after did not); `abc -c "message"` in a folder with no earlier session opened a new one with the line saying so and left the message unsent in the prompt box; `abc -r -- "message"` opened the picker, which stayed open past the `SessionReady` Codex repeats once its servers are ready, a pick opened that session with its earlier conversation, and the message was still unsent in the prompt box; in a folder with no saved session the picker's line said so.
- Claude Code: `abc "message"` sent and answered; `abc -c "question"` reopened the same session and the answer recalled the word; `abc -c "message"` in an empty folder sent the message into the new session (a known limit then; the second part below changed it).

## abc on Claude Code: the picker before start and `-c`, phase D second part (2026-12-10)

Run by hand on Claude Code 2.1.341 with haiku at low effort, `--strict-mcp-config` and a temporary bridge state folder, after the review fixes:

- `abc -r`: the picker opened before Claude Code started and listed a session made a moment before by its first message; a pick started Claude Code in that session, which recalled the word given in it, and the exit line offered it; Esc started a new session; a session given to a made-up running bridge job in the temporary state folder was named by the job, marked, and refused with one line, the picker coming back; quitting with the picker open offered no session to reopen.
- `abc -c "message"` in an empty folder: a new session with one line saying so, the message unsent in the prompt box; once a session was there, `abc -c "question"` reopened it through Claude Code's own `--continue` with no line, and the answer recalled the word.

## abc doctor, phase D (2026-12-10)

Run by hand on this machine (Claude Code 2.1.341, Codex 0.172.0, agy 1.5.27) with a temporary bridge state folder, from inside a Claude Code session:

- From the worktree at 0a927dd: 38 rows, exit 0; Claude Code and Codex both read as signed in; the warnings were the expected ones (no `abc` on PATH and output piped in this run, the registered bridges running another checkout's interpreter, the two headless approval rules). Every file under `~/.claude`, `~/.claude.json`, `~/.codex`, `~/.gemini/config`, `~/.gemini/antigravity-cli` and `~/.codex-nvidia` newer than the run's start was listed: only the running Claude Code session's own file, and Codex's helper files under `~/.codex/tmp`, which every `codex` command writes; the temporary state folder was not made. No command's output, email or key appeared in the rows.
- A throwaway `uv tool install` from the branch's Git source with the chat extra, in temporary tool and bin folders: the installed `abc doctor` named the commit it came from and found `abc` on PATH. uv picked Python 3.14 for it unless asked for 3.12.
- The same install without the chat extra: `abc doctor` gave one `fail textual` row and exit 1, and plain `abc` its one-line hint and exit 1. Both installs were removed.

## abc -p, print mode, phase D (2026-12-10)

Run by hand on this machine (Claude Code 2.1.341, Codex 0.172.0) through `printmode.run_print` and `cli.main`, each bridge from this checkout with a temporary state folder (Claude Code with an MCP config of its own and `--strict-mcp-config`, Codex through `bridge_env`), on the smallest models at low effort. The real `~/.agent-bridge/bridge.db` was not changed by any of them.

- Claude Code (haiku), through `run_print` (the reopen line is `cli`'s, so not part of it): one answer, exit 0, the word on stdout and nothing on stderr; the same session reopened with `-r` and `--output-format json` gave one object with the same session id, status completed and the word recalled.
- Claude Code (haiku) starting a bridge job (Claude haiku) it does not wait for: the run waited through the job with one waiting line on stderr; Claude Code started a turn of its own the moment the task ended (0.00 and 0.01 s in two runs), which is why the wait for such a turn is 2 seconds; the answer printed was that turn's, with the job's word.
- Codex (gpt-6-luna) starting a sub-agent it does not wait for: "started" printed first, the run waited about 26 s with one waiting line naming the sub-agent, then its answer under `--- Sub-agent Harvey (delta) ---`; exit 0.
- Ctrl+C: `abc -p` through `cli.main` in a child process, SIGINT raised in it 10 s into a turn running a 60 s command: exit 130, the stopped line and the reopen line on stderr, and neither the Claude Code process nor the command it ran was left. The signal was raised inside the process, so a console's own Ctrl+C was not tried (abc starts each CLI in a process group of its own, so the console's Ctrl+C reaches only abc).
- After the review fixes: a bridge job that ends while the main turn still runs a 15 s command had its result given inside that turn and no turn of the agent's own came after it, so print mode does not wait after such a turn. Codex (gpt-6-luna) in `workspace`, the default `-p` now gives it, with a sub-agent that outlives its turn: as before, 5 of 5. Ctrl+C pressed twice, the second half a second after the first, while Claude Code closed: exit 130, one line saying the session is closing, the close run to its end, the reopen line, no traceback, and no process left; before the fix the second press cut the close short with an "Event loop is closed" traceback and no reopen line. Once again: one Ctrl+C, and the bridge job with the agent's own turn (0.02 s after the task ended).
- Asks refused by real CLIs: Claude Code (haiku) in `--mode default` asked to run a command; print mode refused it with one stderr line, Claude answered that it could not run it, exit 0, and the JSON listed the refusal. In `--mode plan`, Claude Code and Codex (gpt-6-luna) each asked to approve a plan with a "no" option; it was refused and the run ended, exit 0, with nothing written, and on both the plan's text reached stdout (Claude restated it in its answer after the refusal, Codex's answer is the plan).
- agy (claude-sonnet-5-5, a temp agy home with a locked bridge): a plain message answered, exit 0; a start mode agy does not have ended the run in 3.7 s, exit 1, one line saying nothing was sent, no agy process left and nothing in the real agy home. NVIDIA (the configured model, a temp state and Codex home): a plain message answered, exit 0, in `workspace`.
- That NVIDIA run first left three "Exception ignored ... Event loop is closed" warnings on stderr after the run: Codex's app-server had exited, but a child of it held the inherited pipes a moment longer, so the process's transport was still open when `asyncio.run` closed its loop. The close of the Codex, NVIDIA and agy routes (`RpcPeer.close`) and of the Claude Code route now closes the transport itself; the NVIDIA run then left none.
- A real console Ctrl+C (`GenerateConsoleCtrlEvent` in a console of the run's own, Ctrl+C handling on, as in a terminal), once and twice, on Claude Code (haiku) running a 60 s command: exit 130, the stopped line, after a second press the closing line, the reopen line, no traceback, and neither Claude Code nor its command left running, as Claude Code, in a process group of its own, does not get the press.
- Not run: `-p` on agy with a sub-agent or an ask, NVIDIA with anything but a plain message, and a Ctrl+C outside Windows.
- After the second review, with Ctrl+C held by the command line for the whole of `-p` and the interrupt bounded: the four Ctrl+C runs again (raised in the process and as a real console event, once and twice, Claude Code haiku on a 60 s command): exit 130, the stopped line, the closing line after a second press, the reopen line, no traceback, nothing left running.

## Install scripts, phase D (2026-12-10)

- Real installs into temporary uv tool folders (UV_TOOL_DIR, UV_TOOL_BIN_DIR), from this checkout's committed branch d with `-Source`/`--source` and `-Ref d`/`--ref d`, `-NoConnect`/`--no-connect`, the tool folder on PATH for the run: `install.ps1` under Windows PowerShell 5.1 and `install.sh` under Git Bash's sh each ended with exit 0 on Python 3.12.4, installed every package at exactly the version constraints.txt gives (37, and agent-bridge itself), ran `abc doctor`, and left the user PATH in the registry as it was.
- With the tool folder on PATH written in another form than the script compares (`C:/...` where install.sh compares `/c/...`), install.sh took it for missing and ran `uv tool update-shell`, which added the folder to the user PATH, as it is meant to for a real install; the entry was taken out by hand.
- Not run: the download from GitHub (the files are not on `main` yet), uv's own installer, `agent-bridge install` from the scripts, PowerShell 7, and any sh outside Git Bash.
- After the two reviews' fixes (2026-12-11), from committed branch d at 6ada2ca into temporary tool folders, `-NoConnect`/`--no-connect`: `install.ps1 -NoModifyPath` under Windows PowerShell 5.1 and `install.sh --no-modify-path` under Git Bash's sh each read constraints.txt at `d` with git, installed 38 packages on Python 3.12.4 and ran `abc doctor`, exit 0. install.sh run again over its own install without `--no-modify-path`, with the tool folder on PATH in Git Bash's `/tmp` form, took it as on PATH and did not run `uv tool update-shell`. The user PATH in the registry was hashed before and after each run and did not change.
- Not run after the fixes: the download from GitHub, uv's own installer, `agent-bridge install` from the scripts, PowerShell 7, a real `/dev/tty` question, and any sh outside Git Bash.

## Phase D fix part, live and hand checks (2026-12-11)

- Codex 0.172.0, `scripts/live-checks/chat_codex_session.py --model gpt-6-luna --effort low --switch --plan --stop --steer --sessions --sub-agents` at 6ada2ca: 93 of 93, no process left behind, the bridge in a temp state folder.
- agy (claude-sonnet-5-5, a temp agy home with a locked bridge), the hand checks of the first part and of sessions: 18 of 18 and 15 of 15, as before the fix part; nothing written to the real agy home, no agy process left.
- Not run: NVIDIA and Claude Code live after the fix part (NVIDIA shares the Codex route's code; the Claude Code change is the refusal of a session whose bridge job's bridge ended, covered by tests).
- Update over a running install (install.ps1, temp tool folders, `-NoConnect -NoModifyPath`): with a process of that install holding its tool folder, running the script again failed in `uv tool install --force` with "Access is denied" and left `abc` unable to start; the next run stopped as for another tool's files until `-Force`, which repaired it. The scripts and docs now say to close abc and every agent window before an update. The registry PATH was unchanged. Not run with install.sh.
- A local source in a folder named `abc #1` installed with real uv from both scripts once the path was percent-encoded.
- After the final review's fixes (6f14494): the Codex live check (gpt-6-luna, low) 93 of 93, and `--review` 20 of 20 once its step for a branch that does not exist expected the refusal rule 12 now gives.

## Phase D close, live and hand checks (2026-12-11)

After the closing review rounds; the Codex turn-start bound tried in them was removed, so a turn/start Codex never answers has no bound (known limits). Full suite alone: 2155 passed, 38 skipped. On the final code: `chat_codex_session.py --switch --plan --stop --steer --sessions --sub-agents` (gpt-6-luna, low) 93/93 and `--review` 20/20; the agy hand checks (claude-sonnet-5-5) 18/18 and 15/15; `abc -p` on Codex 5/5 (a first run 4/5: the model started a bridge job, not a Codex sub-agent, which abc waited for and exited 0), Ctrl+C 5/5, NVIDIA 2/2; `abc doctor` exit 0. Claude Code: `chat_claude_session.py` (haiku, low) 17/17 and `abc -p` 6/6 and 7/7 one commit earlier, with its code unchanged since. Not run: what Stop, quit and `abc -p` do on a turn Codex never starts (read from the code), and the screen's changes in a real terminal (tests only).

## Phase E, live and hand checks (2026-12-11 and 2026-12-12)

- Full suite alone at the phase's last code commit (dc51145): 3713 passed, 38 skipped, 1 failed, in 21 minutes. The failure is `tests/test_chat_codex_review_fixes.py::test_a_switch_reply_read_after_the_plans_bound_passed_does_not_carry_the_plan_out`, a phase D test of a timing bound that phase E did not touch: run alone 25 times it failed 6 times on branch d's own code and 3 to 5 times on each of seven phase E commits. One commit earlier the suite was all green: 3701 passed, 38 skipped.
- `/usage`, read with no turn on the real CLIs: Claude Code 2.1.345 answered in 0.5 s with two weekly windows (no 5-hour row came; none had a percent), Codex 0.172.0 in 3 s with the 5-hour window and the week, agy 1.5.27 in 14 s with four buckets, and NVIDIA says it reports no limits. A second read asked at once was refused as busy on those three. `agy usage` takes no `--gemini-dir`, so the read is always of agy's default home.
- `/mcp add` and `/mcp remove`: the agents' own commands were run in temp homes only, with the real config files' hashes the same before and after. agy 1.5.27 with its home at a temp folder took the route's own arguments: a command, one with `--env`, a URL with `--header`, an add of a name already there (it replaces), a remove, and a remove of a missing name (exit 1). On Codex 0.172.0 the route's calls were written to a real `codex app-server` in a temp `CODEX_HOME`, since abc's session does not start signed out. `agy mcp list` refuses `--gemini-dir`, so abc passes none. Not run: an add or remove against any agent's real config.
- `/fast` on real Codex through abc's adapter, with no turn: the session offers the tier, on and off each come back as the state asked for, and `~/.codex/config.toml` is not written. Run again after each review round and at dc51145. Not run: a turn with the tier on, a session on another tier such as flex, and Codex answering two calls out of order.
- Images: on agy 1.5.27 (claude-sonnet-5-5, a temp agy home) a prompt with a PNG was answered with its colour. A text file sent as a PNG to Claude Code (haiku, low) and Codex (gpt-6-luna, low): the turn ends on both and the next plain turn works. The real clipboard was opened once, read only, with no picture in it. Not run: a paste of a real program's picture from the clipboard, the macOS and Linux clipboard readers, and a large image on agy.
- Vim keys: the key engine was run against vim 9.0.1403 on 44,052 key sequences in the second review, and differences the reviewers reported were checked in real vim before they were acted on. Not run: the prompt box in a real terminal.
- Themes were measured in tests' own screens only: every light text colour is at least 4.5 to 1, 28 scenes look the same switched as started in that theme, and a switch at the 400 limit took under 0.6 s. Not seen in a real terminal: either theme, the cursor's cell in light, and a mouse selection.
- Live checks: `chat_codex_session.py` (gpt-6-luna, low) 13 of 13 plain and `chat_claude_session.py` (haiku, low) 17 of 17 at a04b69a, with the agy hand checks 18 of 18 and 15 of 15; `--switch --plan --job --stop --steer --commands --reopen` together 85 of 86 there (the reopened session did not recall its word in a conversation that held two; `--reopen` alone 23 of 23). At dc51145: `--reopen` 23 of 23, `--reopen --sessions` 36 of 36, and `abc -p` on Codex 5 of 5. `abc -p` on Claude Code 6 of 6 and Ctrl+C 5 of 5 were run one commit earlier.
- At the phase's close (2026-12-12, b933da1) the four things left open were fixed, with two findings of a reader of dc51145. Full suite alone there: 3807 passed, 38 skipped, none failed, in 24 minutes. The phase D timing test above is not edited: its switch's own timer always decided, a clock step before the plan's bound or not, and the adapter now gives one line either way. Alone it passed 100 runs of 100.
- Seen in Windows Terminal at the close, by screenshots of the window: in light (One Half Light colours) the cursor's block before the fix, a pale grey that hardly shows, and after it, a solid dark block; in dark (Campbell) a focused task row with no band and its pointer. Also seen there: dark's cursor block is as faint as light's was (#121212 on near-black), which is left as it is. Not seen in a real terminal: the new red task colour, a table's header, a mouse selection, and the approval's text box.
- Live at the close: `chat_codex_session.py --switch --plan` (gpt-6-luna, low) all passed at b933da1. The picture check and the path guard were run on stand-ins and as text only: no real clipboard was read and no network path was opened.

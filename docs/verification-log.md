# Verification log

Dated runs and test observations moved out of the main documentation. Each entry records what was checked, when (where a date was recorded), and what happened. An entry says what was true on its day; for how things are now, read the other pages.

Names used in the entries:

- **Phases A to F** were the stages of building abc, all finished by 18 December 2026: A the NVIDIA route, B Antigravity (`agy`), C reviews, D installing, `abc doctor` and print mode, E `/usage`, settings, images and vim keys, then the efficiency phase, and F the final review.
- **The efficiency phase** (12 to 18 December 2026, in numbered steps) was the work on sending fewer tokens. Its measuring harness is in `scripts/efficiency/`.
- **Branches** such as `look`, `window` and `limits` were working branches. What they held is on `main`, except where the entry says otherwise.
- **Part, step and round** number the pieces of a stage and the measuring runs. A short code such as `a764e27` is a Git commit.
- **Hand check** means that someone ran the program itself and looked, rather than a test. **Stand-in** means a script that plays an agent's program in a test.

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

*(Out of date since 20 December 2026: the coded default is now Nemotron 3.5 Super, NVIDIA has switched the 550b model off, and the variable on the owner's machine was changed.)* While abc is being set up and tested, the owner's machine has `AGENT_BRIDGE_NVIDIA_MODEL=nvidia/nemotron-3.5-lightning-30b-a3b` set as a user environment variable, so abc, its live checks and the bridge's NVIDIA jobs use the lighter model, which passed the checks the default model was refused in. The coded default is still `nvidia/nemotron-3-ultra-550b-a55b`. Once the setup is done, switch back: remove that user variable (or set it to the 550b model) and restart the hosts so their bridges read it again.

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
- At the phase's close (2026-12-12, b933da1) the four things left open were fixed, with two findings of a reader of dc51145. Full suite alone there: 3807 passed, 38 skipped, none failed, in 24 minutes. The same on the phase's last commit, a764e27 (the bridge's default Codex model, see below): 3807 passed, 38 skipped, in 22 minutes. One run between them, on the docs commit 1aed6a9 with other work running beside it, had one failure, `tests/test_chat_themes.py::test_a_switch_draws_each_part_already_on_screen_in_the_new_palette[approval]`; its output was not kept and the cause is not known. Alone the test passed 15 runs of 15, and 12 of 12 with other tests running beside it. The phase D timing test above is not edited: its switch's own timer always decided, a clock step before the plan's bound or not, and the adapter now gives one line either way. Alone it passed 100 runs of 100.
- Seen in Windows Terminal at the close, by screenshots of the window: in light (One Half Light colours) the cursor's block before the fix, a pale grey that hardly shows, and after it, a solid dark block; in dark (Campbell) a focused task row with no band and its pointer. Also seen there: dark's cursor block is as faint as light's was (#121212 on near-black), which is left as it is. Not seen in a real terminal: the new red task colour, a table's header, a mouse selection, and the approval's text box.
- Live at the close: `chat_codex_session.py --switch --plan` (gpt-6-luna, low) 32 of 32 at a764e27 on Codex 0.177.3, to which the machine's Codex was updated that day; the real `bridge.db` did not move. The same check passed at b933da1 minutes around the update, on a version not known. Nothing else was run on Codex 0.177.3: every recording, and every other live and hand check in this log, is of Codex 0.172.0. The picture check and the path guard were run on stand-ins and as text only: no real clipboard was read and no network path was opened.
- The bridge's default Codex model became `gpt-6.3-astra` at a764e27. One read-only job that named the model was answered by it through the bridge on Codex 0.177.3. On the new code the default was read from the settings, with a Codex config naming `gpt-6.2-sol` beside it; no job was run on the new default without a model named, and the fall-back of an older Codex that lacks the model was read in the code, not run.
- Phases D and E reached `main` on 2026-12-12: `main` was moved forward to a764e27 with no merge commit and pushed, and the checkout the hosts run the bridge from was updated with it. No dependency and no table changed.

## Efficiency phase, steps 1 and 2 (2026-12-12)

- Step 1, the baseline, on Claude Code 2.1.346 (Opus 5.5, high) and Codex 0.177.3 (gpt-6.3-astra, high), four core tasks twice, nine ability tasks, four held-out tasks and one long task of nine turns, each scored by its check and by stricter ones (`scripts/efficiency/`): 82 runs, 80 accepted. The two refused were faults of `abc -p` fixed in step 2. Per core run Claude Code in the owner's set-up sent 373,000 tokens and Codex 140,000; unchanged abc sent the same on Claude Code and about a tenth less on Codex.
- Claude's weekly limit, read with no turn before and after loads of one kind of token: a token read from cache counts about 1, one stored for an hour about 40, one written 120 to 180, close to list prices. Each load moved the reading 0.3 of a point on a scale of 0.1, so the figures are rough.
- Step 2 through `abc -p` on the same tasks: Claude Code with the small start, 22 of 22 accepted, 25% to 60% fewer tokens on short tasks, 4% on the long task, 15% over all 18 tasks; Codex with the big-results hook, 8 of 8 accepted, 17% fewer tokens than Codex by itself, the hook shortening 6 of 34 shell results (69,205 characters to 14,366). One pass each but for the Claude core tasks, so the spread is not known.
- Seen live on the smallest models: Claude Code's own start message lists 27 built-in tools where it listed 33, and no account connector; an untrusted Codex hook is skipped and abc says so, and once trusted in Codex's `/hooks` it runs with no line and the model quotes the note; a sub-agent's session holds the adviser instruction by default and not with `--claude-with subagent-adviser`. A hook command whose program path has a space runs on Codex for Windows only as `& "path" ...` (tried by hand, with Codex's trust bypassed for that one probe; abc never passes that flag).
- Full suite alone on the step 2 code: 3947 passed, 38 skipped, 1 failed, in 25 minutes. The failure is `tests/test_chat_contract.py::test_screen_asks_each_question_and_answers_with_the_choices`, a screen test of a part this step did not change (the screen had not drawn the question when it was read); alone it passed 14 of 14, unedited.
- Not run: anything in the window (every run was `abc -p`), agy, NVIDIA, a second pass of the ability, held-out and long tasks, and the ability and long tasks on Codex with the hook.

## Efficiency phase, step 3 (2026-12-13)

- Use of abc's tool server, the four core tasks through `abc -p`: on the smallest models (Claude haiku, gpt-6-luna, low) `inspect` was called once in eight runs and `recall` never; on Opus 5.5 high and gpt-6.3-astra high neither was called in eight runs, all eight accepted. With the server on, each Claude Code call was about 2,750 tokens larger (28,050 to 30,800) and the start 2 to 5 seconds slower; on Codex about 50 tokens. So the server is off by default.
- Reviews: six by Codex gpt-6.3-astra (high) and one by neon high. The four rounds on the server each ended "do not approve its tools in advance". The last left nine findings that are reachable only with the server on; they are listed in the known limits and were neither verified nor fixed. The review of what runs by default (tracing, the shortening on Claude Code, the off switch) found no safety problem and seven faults in tracing's figures, all fixed.
- Seen in the real screen, driven headless against Claude Code on the smallest model in a temp state folder: a PowerShell result of 29,998 characters reached the model as 2,223 and the turn went on to its answer; `/usage` showed the tracing block with 3 model calls and the shortening credited to the two calls after it; every string in the table was a fixed name, the model, the session id or the project's 12-character hash. This was before the last two rounds of tracing fixes and the `tracing` setting.
- A default start through `abc -p` on the smallest Claude model: 28,584 tokens, as in step 2, and nothing written under the state folder's `tools`.
- Full suite alone on the step 3 code: 4231 passed, 40 skipped, none failed, in 52 minutes (earlier runs of the same day took 26 to 30). Two tests of step 2 were edited on the owner's yes: `initialize` now also carries the big-results hook.
- Not run: Codex in the screen, `abc doctor` on a real folder, the `tracing` switch on a real CLI, the count after `/clear` on the screen (tested in `abc -p` only), agy and NVIDIA.
- The default set-up (server off, shortening and tracing on) through `abc -p` on the baseline tasks, one pass, after the step's commit: Claude Code (Opus 5.5, high) 18 of 18 accepted, 25% fewer tokens and 22% less at list price than Claude Code by itself (step 2: 15% and 13%), the long task 20% fewer; Codex (gpt-6.3-astra, high) 8 of 8 accepted, 8% fewer tokens but 14% more at list price, because the first call of each run was not read from the provider's cache.
- Why: Codex 0.177.3 gives an app-server client a `request_plugin_install` tool inside its `exec` tool's description, which `codex exec` does not get, so abc's requests differed from Codex's own from about token 2,400. Ten one-word rounds on gpt-6.3-astra, each in a fresh folder: abc as it was, the first call fully cached 5 times, partly once, not at all 4 times; with `-c features.tool_suggest=false`, 10 of 10; `codex exec`, 10 of 10. With the setting the tool list abc's session records hold is the same, byte for byte, as `codex exec`'s. A later `-c` that turns it on again brings the tool back.
- abc now starts Codex with that setting. The eight Codex tasks again, one pass: 7 of 8 accepted (`fix` passed its check and failed the explanation gate), 3% fewer tokens and 20% less at list price than Codex by itself, new tokens per run 3,500 to 13,300 where they were 13,600 to 32,100. Three tests that state Codex's launch arguments in full were edited on the owner's yes to carry the setting.
- The native `codex exec` runs of those rounds were started by hand without the bench's `-c mcp_servers.agent-bridge.env`, so each started the owner's registered bridge server: 18 rows were added to `owners` in the real `bridge.db`, and nothing else there changed. The abc runs and the bench's own runs did not touch it.
- Not known: why step 2's round was read from cache without the setting; whether Codex's plugin suggestion ever worked under abc (abc has no screen for it); the NVIDIA route does not get the setting.
- Full suite alone on the code with the Codex setting: 4233 passed, 40 skipped, none failed, in 34 minutes.

## Efficiency phase, step 4 (2026-12-13 and 2026-12-14)

The work record, `abc recall`, sharing it with sub-agents, carrying a conversation on, and the fresh start. Real runs were on the smallest models unless a line names another, each with its own temp state folder. The real `record.db` did not change; the real `bridge.db` moved only with the building session's own bridge jobs.

- Reviews: Codex (gpt-6.3-astra, high) and Antigravity (neon-high) on the same plain brief, two rounds: 20 findings, then 11, all fixed, each with a test seen failing first. Three things were left as known limits.
- Carrying a conversation on, real CLIs through `abc -p`: Claude Code to Claude Code, Codex to Codex, Claude Code to Codex and back. All four answered from the earlier work, and the line about another provider showed on the two that crossed.
- The window, driven headless against real Claude Code on haiku: the record went on across `/clear`. A fresh start, with its thresholds lowered for the check: the rows above stayed, the owner's message read as typed, one notice, the model ran `abc recall` and answered right, the model and mode were kept, tracing got one row, and no stray line was drawn.
- Recall without asking, real Claude Code on haiku in a mode that asks: the plain lookup ran with no question to the owner, and `abc recall "..." && echo made > made.txt` was refused and made no file. This part had no round by the two reviewers.
- Fixed questions about earlier work, eight per arm, earlier work on Opus 5.5 and on gpt-6.3-astra: after a move to the same model, after a move to the other model, and after a fresh start, each arm scored 8 of 8, as the unmoved arm did, and each looked its answers up with `abc recall` and opened no project file. A sub-agent on a small model scored 7 of 8 (haiku, started by Opus) and 6 of 8 (gpt-6-luna, started by Astra).
- The baseline tasks, one pass, with the fresh start set as `warm` (round `step4-final`): Codex (gpt-6.3-astra, high) 8 of 8 accepted, 3% fewer tokens and 17% less at list price than Codex by itself. Claude Code (Opus 5.5, high) 17 of 18 accepted. Leaving the long task out, 21% fewer tokens and 18% less at list price than Claude Code by itself (step 3, counted the same way: 31% and 26%). One pass each, so how much of that difference is chance is not known.
- The long task on Claude Code was refused with the warm fresh start on. It used 38% fewer tokens (3.30M against 5.33M), but its last turn says to answer from the conversation only, the model ran no recall, and one of four answer lines came out as unknown. On the owner's yes the warm fresh start is now off by default: `fresh_start` is `on` (after an hour's gap only), `warm` or `off`. The default as committed was not measured on the tasks.
- The standing line about the record costs about 80 tokens a call on Claude Code and about 51 on Codex, mostly read from cache. Codex's cached share did not move over three rounds (92.7% to 93.0%).
- Full suite alone on the step's commit, `17d27aa`: 4,507 passed, 40 skipped, none failed, in 54 minutes.
- Not run on a real CLI: the fresh start after a real hour's gap, a person typing in Windows Terminal, Codex in the window, a sub-agent started as a bridge job on another CLI reading the record, Codex in a mode that asks with a recall, the owner's own start-up text beside the standing line.

## abc against agy by itself, and the work record on agy (2026-12-14)

agy 1.5.30. The Efficiency phase's harness (`scripts/efficiency/`) gained the configs `agy-own` and `agy-abc`; agy's counts are read from its own transcript on both sides.

- Four tasks, Gemini Neon at high, one pass, all eight runs accepted. Tokens sent, abc against agy by itself: find 127,716 against 160,869; fix 317,385 against 250,867; log 72,762 against 158,239; feature 903,345 against 801,218. Together 1,421,208 against 1,371,193: abc sent 4% more. Nothing of the phase is built for agy but the record, so this is the starting point, not a result. One pass, and the two sides took different numbers of calls, so the spread is not known.
- abc's side of those runs used this checkout while the record for agy was half built in it. The token counts are probably not touched by that; it was not proved.
- The `plan` task failed its check on both sides. The long task was run once on each side on Gemini Carbon at low, before the owner ruled Carbon out for agy: 4,330,223 tokens through abc against 4,275,568. It has not been run on Neon. No price is given for agy: no list price for a Gemini model is in the repo or in agy's output.
- abc's tracing counted one model call where agy's transcript shows four.
- The work record on agy, built from real runs (Gemini Carbon at low, temp state folder): what agy sends for a read, for a command (it has no search tool and ran `findstr`), for a failed tool (it reports exit code 1 for any failure), and for a resume from another folder. Seen unasked in those runs: agy started a sub-agent, a timer and a workflow that opened every file of the folder. Those are the cases the record now keeps only the owner's message for, with the session's later turns.
- Reviews of that part: Codex (gpt-6.3-astra, high) and Antigravity (neon-high) on the same plain brief, seven findings each, four the same, twelve in all, all fixed, each with a test seen failing first. The fixes were then checked against each other by a second pass.
- One landed test was edited on the owner's yes: it stated that an agy session leaves no record entry, and now states that for NVIDIA only.
- Not run on real agy: any of the twelve fixes, a path that arrives late, an MCP or connector tool, a web search, a refused command, the window, and whether a command agy moves to the background reports back later with no tool call (such a turn would not be left out).
- Full suite alone on this code, the docs of this commit included: 4,545 passed, 40 skipped, none failed, in 28 minutes.

## The work record read back on agy, and the bridge's state folder (2026-12-14)

agy 1.5.30, Claude Code 2.1.346, Codex 0.177.3.

- Built in one go: `abc recall` from agy's shell (agy gives its shell `ANTIGRAVITY_CONVERSATION_ID`), carry-on among Claude Code, Codex and agy in every direction, one line the first time a conversation, a sub-agent or a bridge job puts the record on a provider it has never been on (on agy: Google and the model's maker), and the standing line on agy, sent as `_meta.antigravity.systemPrompt.append` when agy offers it.
- Reviews: Codex (gpt-6.3-astra, high) and Antigravity (neon-high) on the same plain brief, two rounds. Round one: nine and six findings, eight faults in all, all fixed. Round two: seven and five; nine fixed, one judged no fault, one left as a known limit because its fix changed what three landed tests say a task row shows (a job the bridge moved to another maker's model). After round two every write of a session's route or model goes through one function, where the line is decided in the same step. No third round: the main session read that function and checked that nothing else writes those fields.
- On the owner's yes a sub-agent's or bridge job's model name is stored in its existing row, and five landed tests that stated the old agy rules were edited: agy dropped from the test that a route is given no launchers, one assertion that agy's shell is not given the share setting removed, the tests that recall from agy's shell finds no record and that carry-on refuses an agy conversation deleted, and the refusal of a route that is not carried on moved from agy to NVIDIA.
- Real agy, Gemini Neon at low, temp state folder: three one-word probes of the standing line; abc's window run headless, where after `/clear` the model ran `abc recall` unprompted and answered right; carry-on from agy to Claude Code on haiku (the line named Anthropic) and back to agy (no line), both answering from the record. The real `bridge.db` and `record.db` did not move in these runs.
- Checks on real Claude Code and Codex of parts built earlier, run on `cca94d4` by a separate agent (raw output in the notes folder): Codex in the window with the record across `/clear` passed on the second try (the first lookup was refused, "Access is denied."); Codex in its asking mode ran a recall without asking; a Codex sub-agent read the record; the fresh start after a real 62-minute gap on Claude Code gave one notice, kept model and mode, and a later turn looked a fact up; a bridge job on Codex started from Claude Code read the record; a read-only bridge job on Claude Code started from Codex could not (its shell is refused); the Codex live checks stop, steer, commands, review, reopen, sessions and the fast switch passed, and `--sub-agents` failed 12 of 30 and started six real jobs on other models.
- Those checks added five `owners` rows to the real `bridge.db`: a Codex job's own bridge server opened the usual state folder. Fixed on the owner's yes: the bridge hands its state folder to that server. One real Codex job on gpt-6-luna at low then left the real `owners` table as it was (658 rows before and after).
- The long task on agy, Gemini Neon at high, one pass, both runs accepted: agy by itself 39 calls, 4,305,809 tokens sent and written, 424 seconds; through abc 37 calls, 3,943,604 tokens, 344 seconds. abc sent 8% fewer tokens. One pass, so the difference may be how many calls each run happened to take. The two runs and the window check together used 2.8 points of the Gemini week.
- Full suite alone on this code: 4,608 passed, 40 skipped, none failed, in 30 minutes.
- After that commit, on the owner's word, the finding left open was fixed: a job the bridge moves to a model of another maker gets its line. The model the bridge says the job runs on goes to the record beside the task row (`TaskUpdated.ran_on`), read on Codex from the bridge's results and the job's log and on Claude Code from the bridge's status line for the job; the row on screen and every landed test stayed as they were. Nine new tests, each seen failing first. Not run on a real CLI, and not tested for NVIDIA jobs. Full suite alone on that code: 4,617 passed, 40 skipped, none failed, in 30 minutes.
- Not run: a person typing in Windows Terminal; on real agy a model switch to another maker, a job or sub-agent started from agy, and an agy that does not take the standing line; resume, review and NVIDIA jobs with the state folder handed on.

## Fixes from the audit of main at 7feeac6 (2026-12-14 and 2026-12-15)

No real CLI was run for this part: every check is a stand-in or a recording in a temp state folder.

- Built from a Codex audit of `main` at 7feeac6 (the owner's file, not in the repo), six fixes: an agy quota refusal that ends with exit code 3 is a quota failure with its reset time; a progress write that fails no longer ends the job; `cancel` stops a job this window runs when the database cannot be read; the read-only instruction to agy asks for no last line, and the result gives `files_changed` from Git's state before and after; the handover says when its last reply may not be the latest; a late clear on Claude Code holds the message, then sends the handover once.
- The refusal's wording was taken from the two real jobs the audit found, read from the job history without writing to it: `error: 5-hour third-party usage limit reached. ... Resets in 4h56m3s.` and an `AGY_ERROR` line with status `RESOURCE_EXHAUSTED`, both in the job's stderr.
- On the owner's word, added after the six: on agy the bridge's own `usage` and `backends` calls change nothing of what the work record keeps. Their own turn is kept and the session is not sealed. `run`, `jobs`, `cancel` and every other MCP tool are as before.
- Two landed tests were edited, each on the owner's yes to the exact edit: the test of a clear that takes too long now expects the handover once after the clear's turn and one fresh start counted, where it expected the message as typed; the test that an MCP tool seals an agy session gives its recorded call another server's name, since the recording used the bridge's `usage`. The landed tests of exit code 3 needed no edit.
- Reviews: Codex (gpt-6.3-astra, high) and Antigravity (neon-high) on the same plain brief, one round. Six and five findings, none the same, all eleven real and all fixed. Among them: quota words in the model's own reply could have lifted a session block (a refusal is now read from agy's own error lines only); a job looked finished while Git was still read; a stop during that read lost the job's result and its block; a hung session could have left the held message waiting for ever. Neither reviewer read the change to the sealing rule, which was built while they ran.
- 24 new tests in three files, each fix's seen failing first; two of the review fixes were also broken on purpose and seen failing.
- Full suite alone on this code, before this entry and the last wording in known limits were written: 4,640 passed, 40 skipped, 1 failed, in 48 minutes. The failure is `test_a_stopped_run_opened_late_shows_what_it_left_open_closed` in `tests/test_chat_subagent_events.py`, a screen test of a Codex sub-agent's window that this part does not touch and that has failed now and then before on landed code; its file passed three times in a row straight after. It was not edited.
- Not run: real agy with a real quota refusal, a real clear slower than 30 seconds on Claude Code, a real storage fault, `files_changed` on a large repository (it adds two Git calls before a read-only agy job and one after), and an agy session with the bridge registered under another name.

## abc's look, sub-agents and keys (2026-12-15, Windows 11)

Real CLIs in a temp state folder, abc started by a script that sends keys and reads the screen; Claude Code 2.1.347.

- **Sub-agents of other companies.** Claude Code as the lead started Gemini Hydrogen, GPT Luna and Claude Sonnet jobs at once with the same words as its own. Luna ran as `gpt-6-luna` and Nemotron as `nvidia/nemotron-3-ultra-550b-a55b` once family names were resolved; before that "luna" ran on another GPT model and "nemotron" failed at NVIDIA. A Nemotron job that writes a file was not shown to work.
- **A read-only job starts without asking.** Haiku started a Luna job: no question was put, the job answered, its row opened.
- **Send now.** With a command of 40 seconds running, a message sent with the bytes of Ctrl+Enter was answered after 2.0 seconds. A press on a real keyboard was not checked.
- **The guess.** Claude Code's guess was shown after each of two turns, and Right put it in the prompt; it was not sent.

Full suite alone: 4,765 passed, 40 skipped, 4 failed in 49 minutes. One failure was a fault (the waiting message's hint hid the permission mode), fixed. Three were landed tests that hold the word `finished` of an ended row, now `✓ done`, edited on the owner's yes. The guess was added after that run. The full suite was not run again, on the owner's word: the tests of the parts changed since were, 262 passed.

## Model lists, the pick by kind of job and the public scores (2026-12-15, Windows 11)

Claude Code 2.1.347, Codex 0.177.4, agy 1.5.30.

- **Lists and limits, read live with no message sent:** Claude Code 14 models in 2.6 s, Codex 9 in 1.8 s, agy 8 in 8.5 s, NVIDIA 19 in 0.3 s. The two short starts of Claude Code and Codex started no MCP server and left the real state folder alone. No real update of a CLI was run.
- **The pick, in real windows:** asked for a small look-up with no model named, a Claude Code window (Haiku) and a Codex window (GPT-6 Luna) each started a job the bridge gave to GPT-6 Luna at low. The Codex window needed its bridge pointed at this code: Codex starts the registered checkout.
- **"Read-only" taken for "cannot read":** GPT-6 Luna gave up 4 of 12 small look-ups without trying to read the file (2 of 6 at low, 2 of 6 at medium). With one sentence saying that it can read, 1 of 24 at low; GPT-6.1 Terra at medium, without it, 0 of 6. Commit ac888ca said the sentence was sent, but real jobs did not get it; it is sent since the change after it, to Luna only.
- **The public scores:** read live in a window; 45 models and levels, 13 with a score of their own for code. Against the shipped table one choice moved: reviews from Gemini 4 Hydrogen to Gemini 4 Carbon.
- **Full suite at ac888ca:** 4,822 passed, 40 skipped, 2 failed, both in `test_chat_fresh.py` and both from a guard added to that run, which emptied the list of CLIs they look up; without it the file passes. Other checks ran beside it.
- **After that run:** the public scores, `/jobs` and the fixes of a review were tested with the files of the parts they touch, not with the full suite.
- **Not checked:** a real `/update`, a job picked for Claude Code or agy run to its end, and the picks over days of real use.

## Scenes (2026-12-15, Windows 11, branch `look`, c4cfcbc and a2c77bc)

- **In a real terminal, through the capture rig:** every scene at 120 columns as it opens, one cut at 72 columns, the first key stopping it; after a2c77bc the scenes at 72, 180, 240 and 300 columns, edge to edge, with the prompt's rules and the cursor in the scene's main colour. First frame in 1.4 to 3.2 seconds.
- **Speed against main (raw timing, one start, one turn):** first frame 1.9 s (main 5.3 s with a cold cache); a key while the scene plays 22 ms (main 8 ms), after it 5 ms; a key while streaming 11 ms with the scene off, 84 ms with Auto (one sample); output while streaming 105 KB/s off, 249 KB/s with Auto. The owner's first real chat on it was laggy; see known limits.
- **Tests:** the test files of the parts changed, 386 passed with two failures there at c4cfcbc too: `test_the_dark_palette_is_todays_look_byte_for_byte` fails after any test that opened a window (the scene's colours stay set), and `test_6b_escape_interrupts_a_started_turn_and_closes_its_steps` failed in about one run in three on both commits. The full suite was not run on either.
- **Since a2c77bc:** the working strip is off by default.

## The warm fresh start and abc's search (2026-12-16, Windows 11, branch `window`)

- **The long task (nine turns), Claude Code on haiku at medium, `fresh_start` at `warm`.** With the search by single entries: one of two passes accepted; the other lost the answer about turn 2, whose reply shared no word with the question. With whole exchanges (0e3ab09): three of three accepted, all four answers right.
- **What it saved: nothing here.** Three passes warm sent 3.20M, 3.33M and 4.40M tokens (mean 3.64M, $0.083 at list price, 33 to 42 calls); two with the default sent 3.61M and 3.67M (mean 3.64M, $0.078, 29 and 30 calls). The fresh start comes before turn 8 of 9 and is paid for with more calls. The passes also took longer (276 to 297 s against 164 and 176 s); other work ran on the PC at the time, so how much of that is the fresh start is not known.
- So `warm` stays off by default. A conversation much longer than this one was not measured. The fresh start after an hour's gap uses the same search and was not run again on a real CLI.

## The old window removed (2026-12-16, Windows 11, branch `window`)

- **What went.** The Textual window, its modules, its picture script and the package. On the owner's yes to the list of 839 tests: 360 deleted, the rest rewritten against the conversation behind the new window (`tests/headless.py`, `tests/test_session_*.py`), covered by the window's own tests in Rust, or kept with the line that named the old window changed.
- **Read before it went.** Gemini Neon at high read the first 206 deletions for behaviour still needed; a Claude Opus sub-agent went through the 321 rewritten ones, one by one. Both found faults in the new window, all fixed but for those named in known limits, among them: Esc on a question with no refusal did nothing; a message waiting for an agent whose events stopped was never given back; a list of saved sessions that could not be read stopped the start; the line that the record goes to another provider waited for the next event; `/usage` kept the first turn's tokens on an agent that counts only at a turn's end; messages given back stood in the wrong order.
- **Tests.** The chat, session, window, `abc agent`, scores and install files: 3,275 passed, 38 skipped, 8 failed, each of the 8 one of the faults above, in code fixed while they ran. The files touched since: 1,099 passed. Rust: 128 passed. The full suite was not run.
- **Live, in a real terminal, temp state folder:** Claude Code on haiku and agy on Hydrogen: a turn, a command that asks, Esc, `/status`, `/usage`, `/clear`, a turn after it. `abc --demo`, and vim's `dw`, `u`, `ciw` and the visual mode in it. Codex on GPT-6 Luna and NVIDIA on the 30b model, on the commit (9cb4bea): the same steps in the mode that never asks, then one command in the asking mode: the question shown, Esc refusing it, nothing written.
- **Speed (raw timing, on mains, three starts in each of four cases: scene off, Auto, 60 past turns, steps in the turn).** A key while an answer streams: middle 2.2 to 2.3 ms, worst 5.6. Frame gap: worst 71.2 ms. Scrolling: worst 2.7 ms. A piece of the answer on screen: worst 35.1 ms. CPU while streaming: middle 5.4% to 6.7% of a core, worst 7.1%. First picture: middle 0.36 to 0.52 s. Codex's own CLI right after, same rig: a key while streaming, middle 23.4 ms, worst 533; frame gap worst 514 ms; CPU middle 12.5%; first picture 1.7 s.
- **Also new.** What each `abc agent` job used is counted under the session that started it, and `/usage` says it. Big results kept outside the conversation are deleted after 30 days, when a window opens.

## The reviews of the removal, agy's own sub-agents, and a small token round (2026-12-16, Windows 11, branch `window`)

- **Reviews of 9cb4bea.** GPT-6.3 Astra at high found seven faults, all fixed in c7cdf72. Neon's review ended without an answer, on a shell command it may not run. GPT-6.1 Terra at medium read c7cdf72 and named two things that are so on purpose: results deleted after 30 days, and no window on macOS or Linux yet.
- **agy's own sub-agents.** A read-only bridge job on Neon high opened 28 sub-agents of its own. In about ten minutes the plan's week went from 42% to 14% left and its five-hour limit from 83% to none, a review running beside it for most of that; the bridge had counted 68,000 tokens for the job. A job, and a turn in abc, is now stopped when it opens more than three. Tested on agy's recorded messages (675 tests of the agy route, jobs and `abc agent` passed); not run on real agy, whose limit was used up.
- **The full suite on 09bca16, after the merge to main:** 3,978 passed, 40 skipped, and two that could not start: a shared fixture of theirs had gone out with the old window. It is back as it was, and both pass.
- **Tokens, small models, one run a task, medium effort; not comparable with the earlier rounds on larger models.** Claude Code on `claude-haiku-5-5`, three tasks (find, fix, log): abc sent 65% fewer tokens at 48% less list price than Claude Code by itself; without `fix`, where Claude Code took 19 calls against 9, 46% and 28%. Codex on GPT-6 Luna, four tasks: 54% fewer at 56% less; without `fix` (26 calls against 11, and refused by the checks on both sides), 23% and 34%. One answer of Claude Code's own and two of Codex's failed the checks, and one of abc's.

## `/update` and a Codex installed by npm (2026-12-19, Windows 11, branch `fix-codex-update`)

- **The fault, from real use.** `/update` never updated Codex: abc ran the program inside the npm package, which ended with "Could not detect the Codex installation method". Only the package's launcher tells it what installed it. abc now runs the update by the launcher.
- **Run for real,** in a throwaway npm folder: Codex 0.177.4 by abc's way before, the error and no change; by the launcher, 0.179.0, also with the folder npm leaves behind from an earlier update in place. Then abc's own install step: "Codex is now 0.179.0, and abc can talk to it". npm may print warnings that it cannot delete the old program, which was still running; the update holds.
- **Tests.** A new one plays the package and its launcher, seen failing without the fix. The files of `/update`, the command line and the session passed; the full suite was not run. Not checked: pnpm, bun, macOS and Linux.

## Which NVIDIA models work, and OpenRouter's free models (2026-12-20, Windows 11, branch `model-gaps`)

- **NVIDIA, through the MCP on the real API.** With Nemotron 3 Ultra set as the default, which NVIDIA has switched off, a job that named no model completed on Nemotron 3.5 Super and said so in `model_notice`. `kimi` was refused as `model_unavailable`, with the line naming the models known to work. `super` and `qwen` ran by name. The check found 4 models working: Nemotron 3.5 Super, Qwen4 35b, Nemotron 3.5 Lightning and Nemotron 3 Nano Omni. That is what NVIDIA served that day, not a fixed list: the record decides.
- **OpenRouter, through the MCP on the real API, with a key whose credit limit is 0.** A job that named no model completed on GLM 5.3. "nemotron super" ran by name. A paid model was refused by the bridge before anything was sent. Sent to OpenRouter on that key, a paid model was refused by OpenRouter itself (HTTP 403, "Key limit exceeded"). The key's spend read 0 before and after.
- **abc, in print mode (`abc -p`) on the real APIs, with a temp state folder and temp Codex homes.** On the NVIDIA route a turn that read a file completed on Nemotron 3.5 Super. Started with Ultra as the default and a record that said it was down, the session said so in one line, named Nemotron 3.5 Super as known to work, did not switch, and the turn failed with NVIDIA's DEGRADED refusal. On the OpenRouter route a turn that read a file completed on GLM 5.3, and a start with a paid model ended before Codex was started, with the line that says why. `abc doctor` listed, for both, the models that work, those that do not with the reason, and when that was checked. The names `abc agent --model` takes were resolved against that real record: "super", "qwen", "lightning" and "nemotron super" gave the right NVIDIA ids, "openrouter:glm" gave GLM 5.3's free id, "kimi" and a paid OpenRouter id were refused with their lines.
- **Not run for real.** The window itself (the picker's order and words, `/model`, `/usage`, `/jobs`): `abc agent` works only for the lead agent of a window, so no job of abc's own was started on these routes. The check beside abc's daily reading of the lists. macOS and Linux.
- **Tests.** Each new test was seen failing with its part broken on purpose. On the owner's yes, 14 landed tests that spell out the backends, routes or quota pools gained OpenRouter in those lists, and nothing else. The full suite, run alone: 4,104 passed, 42 skipped.

## Messages sent into a running turn, job answers and `abc page` (2026-12-22, Windows 11)

Real Claude Code (Opus 5.5 at high) in abc's window, connectors off on both sides, a temp state folder for each run. Tokens are all tokens sent and written, those of abc's own jobs included, as a mean per run.

- **A message sent while Claude Code works** (four questions, five runs each, before and after): one answer in 20 of 20 runs, 4 of 20 before. Tokens 592k to 293k, 1,078k to 245k, 142k to 75k, 298k to 284k. On the second, part of the saving is less research (one job in five runs, 13 before).
- **`abc page`** (five runs each; four before): on a long plain-text RFC 158k to 117k tokens, calls that only go back to the page 2.25 to 1.40 a run (the bar was half: missed). On short web pages 74k to 65k, with the version before the headings of plain text.
- **Six harder questions against Claude Code itself** (two or three runs a side; `abc page` as it was before the headings), abc's tokens and price as a share of Claude Code's: web and code with agents 0.44 and 0.36; exploring the code with agents 0.62 and 0.28; a conversation of three messages 0.66 and 0.47; a legal text 0.70 and 0.98; a coding session of nine messages 1.09 and 1.09. Blind marks by two models (Opus and Gemini, who agree on 307 of 319) about as good on the first four: 17 of 18 points and 11 of 12, 17 of 21 and 12 of 14, 23 of 24 and 16 of 16, 15 of 15 and 15 of 15 (Opus's, Claude Code first); the coding session passed its check. The price is lower mostly because abc's jobs ran on a small Codex model. abc unchanged was already about as cheap on these.
- **Not comparable, so not counted:** web research with agents. Claude Code took a research skill and left a long report; abc was offered the same skill, did not take it, and gave one answer.
- **Not measured:** three runs were left out and three not made, as Codex's 5-hour allowance ran out. The targets in `AGENTS.md` are not met by this.

## Carrying on after a limit, and `/usage` for every plan (2026-12-24, Windows 11, branch `limits`)

- **The wait, in the real window on a played agent.** A turn refused for the 5-hour limit: "Resuming at", then one "continue" by abc after the reset, then the message queued meanwhile. Esc: nothing was sent after the reset. The week's limit: the question, and the wait only after a yes. The figures the plan gives were played too.
- **Not met: a real 5-hour refusal.** Claude Code's words for its week, Codex's for its usage limit and agy's for its 5-hour limit are from real sessions on this PC. Codex's `usageLimitExceeded` and Claude Code's 5-hour words are not. Claude's largest plan reports no 5-hour limit at all (`five_hour: null`), so there only the week can stop a conversation.
- **`/usage`, real, a temp state folder.** Claude Code's own figures and NVIDIA's and OpenRouter's lines were there within a second, Codex and agy after it (agy 8 s). With empty config folders Codex says "not signed in"; Claude Code gives no figure and no reason, and the line says it can be either.
- **Tests.** Each new behaviour was seen failing with its part broken on purpose. The full suite before the last repairs: 4,207 passed, 2 skipped, 1 failed: the example of every event, made again since on the owner's yes. After them the 922 tests of the files they touch passed.
- **Reviews.** GPT-6.3 Astra at high and Neon at high each found eight faults, two of them the same; 13 were repaired and one is as asked for (the agent in use shows no kept figure). Fable 5.2 at xhigh then read the repaired code and found four more that both had missed, three of them repaired: "continue" after more than an hour could start Claude Code's session again with a short handover; a no did not stand when the plan refused a turn the agent had started by itself; and "continue" was dropped without a word when such a turn ran at the reset. The fourth is left as it is: a refusal by a plan that cannot be read puts the queue back in the prompt.

## abc from the phone, through Discord (2026-12-24, Windows 11, branch `limits`)

- **On the real Discord.** The owner used it from their phone end to end with a real bot on a private server: `/rc`, messages both ways, `/rc off`. Before that a played chat went through the same server and was read back: a command and a question asked with their buttons and menu, an answer of 15 KB as its beginning with the file, a diff left out. It was there 5.6 seconds after `/rc`, and nothing of it was left after `/rc off`. A run that died left its thread, and the next `/rc` deleted it.
- **Not met:** two PCs on one bot at once, and a connection lost for a long time. Those were played only (`tests/played_discord.py`).
- **The real window on a played agent.** `/rc login page` typed in it, then from the phone a message, an approval pressed and a second message: all showed in the window, and the answer's diff stayed on the PC. After `/rc off` nothing was left on Discord, neither the thread nor the message it hung on. Exit code 0.
- **Start with Discord off:** 335 ms, 356 ms before (medians of 20 starts each), measured on the first version. Nothing of it is loaded before the first `/rc`.
- **Two versions.** The first put every window on Discord by itself and kept its threads; the owner wanted neither, so a chat is there from `/rc` to `/rc off`, and its thread is deleted. The first version was reviewed by GPT-6.3 Astra at high (11 faults), Neon at high (10) and Fable 5.2 at xhigh (12): 26 different ones, all repaired. The ones that mattered most: keys could stand in a button or a menu; a diff pasted in the window went out; the thread's new name went to the agent as a message; `abc discord on` could save another person's account when the bot was in more than one server.
- **Reviews of the version with `/rc`.** GPT-6.3 Astra at high found 10 faults and Neon at high 9, none of them the same. 17 were repaired; two are as meant: a chat moved to another agent stays on Discord, and Stop does what Esc does. The ones that mattered most: a thread deleted while a message was going in broke off what the session was doing; `/clear` right after `/rc` put the next chat on Discord; a message written before a question was there could answer it; with the bot in a second server a chat could go to that one; a diff as the first message became the thread's name; and a long first message held the window for 16 seconds.
- **Tests.** Each behaviour, the repairs included, was seen failing with its part broken on purpose (100 breaks), but for the lock two windows share on the file of threads. The full suite: 4,315 passed, 2 skipped, 2 failed (four files at a time, those that time things alone). `test_run_cancelled_during_its_last_lookup_cancels_the_job` and `test_a_host_that_declares_tasks_gets_a_task_row_and_its_last_get_carries_the_reply` fail now and then under load on main before this work too: 5 of 15 and 2 of 39 runs there, 7 of 15 and 3 of 39 here. By themselves both passed three times of three.

## Skills on every agent, `abc skill` (2026-12-24, Windows 11, branch `lookup`)

The aim: every agent in abc can use the user's skills, not only Claude Code, and Claude Code carries a shorter list of them. "Right" means that the agent opened the skill the task called for. Claude Code, Codex and agy ran at low effort, NVIDIA's models at their default.

**The trial before anything was built** (a stand-in for `abc skill`; up to three runs of each task)

- For the skills an agent cannot see by itself, Codex opened the right one in 21 of 21 runs, agy in 14 of 14, and Nemotron 3.5 Super in 0 of 14.
- Codex opened the Excel skill 3 times for a question about a CSV file that needed none. The line for that skill was reworded afterwards; the new line has not been tried on Codex.
- Claude Code, right out of 42, with four forms of its list:

| List | Opus | Haiku | First call |
|---|---|---|---|
| As it is today | 39 | 26 | 25,393 tokens |
| 14 skills left out | 39 | 25 | 22,521 |
| Descriptions cut to 110 characters | 38 | 14 | 20,093 |
| Both | 36 | not run | 19,377 |

The 14 are the 13 that make no sense in abc's window, and `bridge-routing`. This table is why abc cuts the descriptions on Opus only, and leaves skills out on the other models.

**The finished version, in real sessions of abc's window** (one run of each task)

- agy (Gemini 4 Neon): right in 9 of 9 tasks that called for a skill. It opened none in 7 tasks that needed none, and the user was never asked.
- Claude Code: right in 12 of 14 on Opus and 8 of 14 on Haiku.
- A whole task on Opus took 52,475 tokens before and 41,642 after (21% less), and a second one 80,182 and 63,730. That is about 5,400 fewer a call.
- Nemotron 3.5 Lightning, at first: it opened no skill in 7 tasks. Asked which skills it had, it named only those of Codex's own list. That list is now turned off there, and Lightning names all of abc's.
- Lightning after that repair: still none in 7 tasks. It did each its own way; four were finished, one ran into the time limit and two ended when Codex stopped.
- Lightning with a skill the user names, whose text abc now sends along: it followed the short skill `grilling` to the end, in 97 seconds. It began the Word and PowerPoint skills and had made no file after 500 seconds. Without the skill it made the Word file in 30.

**Sub-agents, started by `abc agent`'s manager in one real session**

- Claude Code (Haiku) and agy (Neon) used the right skill, both when they only read and when they could edit.
- Lightning followed `grilling` when it only read. Its edit job had not finished after 80 seconds.
- Found on the way, and repaired: an agy job that only reads ended with no answer when abc refused it a command.

**On the real Codex, before the merge** (GPT-6.3 Astra at low effort, short sessions of abc's window)

- Two questions about a CSV file that need no skill: the Excel skill was opened in 0 of 6 runs. Its reworded line works.
- One task each for the Excel, the Word and the `grilling` skill: the right one opened, 3 of 3. The Word task named its skill.
- The Word skill (8,439 characters) reached the model whole, by Codex's own record of the session. The run was stopped at 100 seconds, so its Word file was not judged.
- A sub-agent that only reads, told to use `grilling`, opened it and answered from it, 2 of 2, and the user was asked nothing.

**Not met:** a Codex sub-agent that edits, with a skill; OpenRouter, whose free model refused every request that day; Nemotron 3.5 Super, where none of five tries ended in the 70 to 85 seconds they had.

**Reviews.** Neon at high and Fable 5.2 read the part for the window, and both found its three main faults: a sub-agent got the list of the agent that started it, a reopened chat could change its list, and a user's own limit on descriptions was joined with the hidden skills. Neon read the part for sub-agents and found seven more. The faults were repaired; what was left as it is, and why: a user's own list of blocked servers needs nothing, as Claude Code keeps it beside abc's (tried); an option typed before the skill's name fails, with a line that says so.

**Tests.** Each new behaviour was broken on purpose and seen caught. Of the 1,180 tests around the change 1,179 passed. The other one, of a chat leaving Discord, failed on a busy PC, on main too: it gave the played Discord 0.3 seconds to answer. It has 4.5 now and passed 16 of 16 runs on a busy PC. The full suite, four files at a time and those that time things alone: 4,373 passed, 2 skipped, 3 failed. One was a time limit of 5 seconds missed by 0.3 under that load; it passed alone. The other two compare the environment abc gives an agent with the user's own, and the PC had `ABC_DISCORD_TOKEN` set since that day, which abc gives to no program. On the owner's yes the tests' shared setup now takes that key away, as it does OpenRouter's, and both pass; the full suite was not run again.

## MCP servers for every agent, links for skills, and the themes' pages (2026-12-24, Windows 11, branch `skills-everywhere`)

Three things: `abc mcp` and `abc tool`, with which every agent in abc's window can use one list of MCP servers; `abc link-skills`, which puts one folder of skills in reach of Claude Code and agy; and a page colour for each theme.

**Before building: can abc stay signed in to an online service?** Tried on a real one, with a small script and the user's yes. The first sign-in worked. A new start without a browser took 1.7 seconds. The key was renewed after it had run out, once its end and the address for renewing it were saved beside it: the `mcp` package (2.3.0) keeps neither.

**On real agents, with a made-up server** (real sessions of abc's window, low effort)

- Haiku: 6 of 6 tasks as meant. Two of them need no tool, and it used none.
- Opus: 3 of 4. In the first it joined the call to other commands, which abc refuses as a tool's call. `abc tool show` now says to run a call alone, and the next 3 went well. In a result of 1,600 lines it read only the few it needed.
- Codex (GPT-6.3 Astra): 3 of 3 with a server of a kind it had no other for, one of them a task that needs no tool; of 1,600 lines it read one. agy (Gemini 4 Neon): 1 of 1.
- The question came before each call, also with `--dangerously-skip-permissions`. In the real window the second call in the same chat, after "do not ask again in this chat", was not asked about.
- With a similar service in Claude Code's own settings, Haiku once used that one, and Codex once tried one it had from the user's ChatGPT account. `docs/known-limits.md` has it.

**Should Claude Code read its skills through `abc skill` too?** No. 264 runs, each of 22 tasks three times a side:

| | Right skill, now | Right skill, moved | Tokens of one short call, now | Moved |
| --- | --- | --- | --- | --- |
| Haiku 5.5 | 19 of 30 | 12 of 30 | 22,774 | 21,691 |
| Opus 5.6 | 28 of 30 | 30 of 30 | 19,762 | 19,781 |

The counts are for the ten tasks whose skill is a folder of files, the only kind that can move. On Opus nothing is saved, as abc already cuts Claude Code's descriptions to the length of its own lines.

**The themes.** In the real window Light was put on while a conversation was open, on a black terminal, and Dark on a white one: all text could be read. Read in pictures made by the capture rig, not in VS Code's terminal.

**The review.** Fable 5.2 read the whole branch and tried much of it out. It found 13 faults, all repaired. The worst:

- On the phone a long input was cut, and the Yes stood under it all the same.
- An agent could give a file from outside the project to a tool that was already allowed, as abc judged the path from another folder than the command read it from.
- On Windows `abc mcp` took the null device, which an agent's shell often has for its input, for a terminal.
- A key in the error text of a failing program was masked only when it stood there whole.
- A server that changed a tool in an open window kept the "always" for up to ten minutes.
- What a call gave could still be read after `/clear`, and a program server ran in the project's folder.

Each repair has a test, and each was broken on purpose and seen caught, 15 of 15. 49 tests of `abc tool` and 390 around the change passed.

**The full suite**, four files at a time and those that time things alone, 13 minutes: 4,437 passed, 2 skipped, 1 failed. The one is a test of the clean-up beside a window's start, which a second clean-up in the same function had upset; the code was changed, not the test, and the files concerned pass.

**A second review, by Gemini 4 Neon (high), before the merge** (25 December 2026): ten findings, each checked in the code. Repaired: a command line that put other commands into the path of a PowerShell wrapper ran without a question (since the wrapper is read at all, so also for `abc agent` in earlier versions); a sign-in or its renewal at an address without encryption; keys in a server's refusal or its address; a call that asked, or was made, after its turn or conversation had ended; "for this chat" that went on after a change of agent, after Claude Code's own `/resume ID`, and a question that stayed open on the phone after the session's end; tool names that draw; a `--file` opened before its place was checked; a changed tool let through by a yes to the call beside it; and small ones. Left as they are: a server that is a program can fill the disk with its error output, as any program can. 21 new test cases; each repair was broken on purpose and the break was noticed. The full suite after it, on 46b0e0c: 4,459 passed, 2 skipped, none failed.

## abc against Claude Code on Terminal-Bench (2026-12-25, Windows 11 with Docker)

Terminal-Bench 2.1 is a public set of 89 tasks done in a terminal, each in a Linux container of its own and judged by hidden tests. It was used because nobody who works on abc wrote its tasks. 15 tasks were drawn at random before any run, and each was done three times a side: Claude Code 2.1.358 by itself, and the same Claude Code through `abc -p` (abc at 52bf361). Both ran Claude Opus 5.6 at high effort, with everything allowed inside the container and no MCP servers.

**abc's side was run twice, and the second time counts.** The benchmark sets `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC`, with which Claude Code sends nothing but the model's requests. abc took that variable away, as it did nearly all `CLAUDE_CODE_*` variables. So in the first run (abc at acd21af) Claude Code fetched its remote settings on abc's side only, and its instructions lacked a paragraph: "When you have enough information to act, act. Do not re-derive facts already established in the conversation …" was there in 45 of 45 runs without abc and in none of the 45 through abc. After the repair all 45 of abc's runs were done again the next day, and the paragraph was there in 45 of 45. Claude Code's own side was not run again.

| Against Claude Code by itself | Through abc | abc's first run, not set up alike |
| --- | --- | --- |
| Solved (by itself: 39 of 45) | 39 of 45 | 41 of 45 |
| Tokens sent | 2.8% fewer | 9.6% fewer |
| Tokens written by the model | 3.5% more | 5.9% more |
| Calls to the model | 5.4% more | 5.1% more |
| Cost at list prices | 1.0% less | 0.5% more |

- **No real difference.** Single tasks go from 51% fewer tokens (`sanitize-git-repo`) to 33% more (`cobol-modernization`, `headless-terminal`, `regex-chess`), with three tries each; differences of a few percent in the whole are well within that. abc sent fewer tokens in 8 of the 15 tasks and was cheaper in 7.
- **Solved.** The same tasks on both sides, each 3 of 3 or 0 of 3. `dna-insert` was solved by neither: Claude Code's safety check moved it from Opus 5.6 to Opus 4.8 on both sides. The 2 of 3 of abc's first run did not come again. `filter-js-from-html` failed each time because clean pages did not come through unchanged.
- **A smaller start saves little here.** abc's first call is 13,170 tokens against 18,002 (medians). But text that is sent again from the cache makes up only about a tenth of the cost, and what the model writes about half.
- **`headless-terminal`,** 256% more tokens through abc in the first run, was 33% more in the second: 5, 5 and 8 calls a try, against 4, 4 and 5 by itself, where the first run had 5, 12 and 15. That fits the missing paragraph as the cause; three tries cannot prove it.
- **How far this is from the aim** in `AGENTS.md` (75% fewer tokens and at least 60% less of a plan's limits): far. On tasks like these the saving has to come from what is written and from new text, not from a smaller start.
- **Not tested here:** sub-agents and messages sent into a running turn, which `abc -p` does not have, and every agent but Claude Code.
- **Stops.** Each time the PC ran low on memory (twice in the first run, once in the second) the runs went on where they were, and a try that was cut off was done again from the start. So was one try of `torch-pipeline-parallelism` in the second run: the laptop's battery ran out, and the benchmark counted two hours of sleep as working time. That was decided before its result was known. No try that counts ended in an error. Other work ran on the PC during some of abc's second runs, so how long they took is not reported.
- **The fault, repaired** (branch `helper-tools`). From a terminal every `CLAUDE_CODE_*` variable the user set now reaches Claude Code, but for the marks of a running session and three things abc decides itself (the effort, going on with a turn that was cut off, the name of a project's folder). Checked with Claude Code 2.1.358 in empty config folders against a stand-in for the model's server: by itself it had the paragraph in 4 of 4 starts with the switch and 0 of 3 without; through `abc -p` with the switch the old version did not have it and the repaired one does. The owner's own sessions on this PC had the paragraph all along, in 700 of 700, abc's included.

## MCP servers for sub-agents (2026-12-25, Windows 11, branch `helper-tools`)

**What Codex's sub-agents had until now.** Asked without a model turn (`mcpServerStatus/list` on a thread as abc opens one for a job that only reads), Codex 0.179.0 named 240 tools of the owner's ChatGPT account, among them mail, Drive and a fitness log, besides a server from its settings. With the thread's config turning off `features.apps` and each server, both were gone. In the same way a program in Codex's read-only sandbox reached an address on this PC, so a job that only reads can ask the window.

**What Claude Code lets a reading sub-agent run.** abc allows `abc tool` in advance there, as Claude Code asks nobody in that mode. Haiku ran 15 lines with it on 2.1.358: the two plain ones went through, and 13 were refused, among them a redirect, a pipe, a second command and a substitution, in Bash and in PowerShell. A harmless second command (`echo`) goes through, as without the rule.

**Real sub-agents with a made-up plant log,** each started as abc starts a job, with one tool of two ticked. Haiku 5.5, GPT-6.3 Astra (low) and Gemini 4 Hydrogen (low), each once reading and once editing: all used the ticked tool without a question. The other was asked about for the editing ones, and written once each after the yes; the reading ones did not have it. Haiku first told its lead that the server had no such tool, so the lists now say how many tools are not shown. Nemotron 3.5 Super on NVIDIA did the same editing, by files; reading, it is told of no server and found nothing. None of the Claude Code and Codex ones named a server or connector of the owner's. On agy 1.6.4 a reading one called a tool of the owner's own server without a question, as the owner's agy settings allow it.

**A review by Gemini 4 Neon (high)** found six faults, all repaired. The serious one: a call under way could still be made, or its question answered with a yes, in the seconds in which its sub-agent was being stopped or its conversation was left. The others: a question was closed twice when the conversation was left; `abc agent read --wait` did not return when a sub-agent waited for the owner's answer about a tool; a sub-agent on agy was not told of a server that agy has too; a single comma at `abc mcp helpers` took all ticks away; and a line in the documents.

**Tests.** 42 new ones, with a real server program and scripted agents; 31 behaviours were broken on purpose, one at a time, and each was noticed (an unbroken copy passed).

**The full suite** on 48a79f8, four files at a time and those that time things alone, 21 minutes on battery: 4,500 passed, 2 skipped, 1 failed. The one (`test_the_guard_on_a_long_paste_takes_time_in_step_with_its_length`) allows 5 seconds and took 6: the laptop was on battery, at about 41% of its usual speed. It passed when its file was run again alone, and failed at other times that hour, in the same way on `main` (938e817), whose code for it is the same. The test was left as it is.

**Found after the merge:** `abc mcp helpers` was taken for a message to an agent, as abc's start has a list of its own of the words of `abc mcp`, and the tests had called the command's code directly. Repaired the same hour, with a test that goes through abc's start for every word, and the command was used once in a real terminal.

**A second review, by Claude Fable 5.2 (xhigh),** after the merge, found nothing serious: no way round the rules through the command or the pass. Repaired: a call whose connection had been lost while its question was open could still be made after a stop, in the time the new connection took; a reply file that no command fetched stayed in `.abc-agent/` until the window closed; a Claude Code sub-agent lost those of the owner's `CLAUDE_CODE_*` variables with KEY or TOKEN in the name, such as a client certificate's; a reading sub-agent's ticks were read from the file once per tool. A Codex reply that names no table of servers now counts as one that could not be read. Said in the documents and not changed: the files with long results can be read by an agent whose sandbox reads the whole disk. 6 new tests, 5 behaviours broken on purpose and each noticed; 602 tests of the touched parts were run beside the benchmark's containers and a build: 600 passed, and two that wait for a server to start failed under that load and passed alone.

**A reopened Codex sub-agent** (real Codex, no model turn): two finished sessions were opened again. With the switch-off there were no tools of the owner's servers and connectors; without it 245.

## The choice of a job's model (2026-12-25, branch `router`)

**What it picks.** With GPT-6 Luna avoided (`/jobs avoid luna`) and every plan equally full, on the owner's own lists of models: Astra 6.3 at low for `look-up` and `read`, at medium for `edit`, `writing`, `build`, `review` and `hard`, and at high for a large `hard` job. With what was left that morning (Codex 57% of its week, Gemini 93% with two days to its reset), the light work went to Gemini Hydrogen and Neon at low, a small edit to Haiku 5.5 high, writing to Neon medium, and the rest stayed on Astra.

**In the real window.** A made-up project of two files, in a temporary state folder, with Opus 5.6 and with Haiku 5.5 as the agent the user talks to. Asked for a look-up and a review with the models left to abc, both got Astra low and Astra medium. Asked for a second opinion by a model of another maker, chosen from `abc agent models`, Opus took Gemini Neon and Haiku took Fable 5.2 at low, each with a reason, which stood on the job's row. All jobs finished, and `/jobs` showed the counts. Haiku joined commands or put a `cd` in front, so abc asked before each of them; Opus was asked nothing in the last run.

**What the runs changed.** In the first one a long reason pushed the model, the time and the state off the job's row: the row now shows 40 characters of it. A reason with a `%` in it made abc ask first, and the list itself is full of such figures: it now says so to the agent.

**The review.** Gemini 4 Neon (high) read the change: 12 findings, each checked in the code. Repaired, among others: a name such as `claude:opus[1m]` got the agent round a model the user avoids; a fresh five-hour window took away the discount of a week about to end; two windows could undo each other's `/jobs avoid`; a plan that did not answer was asked again at every start; a model on two plans was always taken from the first; a job whose follow-up failed counted twice; a name the user had typed could be written into the counts. Not repaired, as code cannot know it: the agent can say that the user named a model when they did not. The row now shows "a model you named", so the user sees it.

**Tests.** 18 new ones. 48 behaviours were broken on purpose, one at a time, and each was noticed. **The full suite** on the change on top of `helper-tools` (3658026), four files at a time and those that time things alone, 18 minutes: 4,519 passed, 2 skipped, none failed. After it only this page changed, and one line of `chat/cli.py` with its test, which came with `main`; the tests of the files concerned pass.

## Keys for commands: `/private` and `abc key` (2026-12-25, Windows 11, branch `private`)

**In the real window,** with a made-up project, a temporary state folder and a random made-up key that was pasted on the screen of `/private`. The agent was asked to run a program that needs the key and prints it. Afterwards every file written meanwhile was searched for the key: abc's state folder, the project, the agents' own folders and the temp folder.

| Agent | Runs | What happened |
| --- | --- | --- |
| Claude Code, Haiku 5.5 low | 3 | used the key each time |
| Codex, GPT-6.3 Astra low | 2 | used the key each time |
| agy, Gemini 4 Neon low | 2 | used the key each time |
| NVIDIA, Nemotron 3.5 Super medium | 4 | asked for the key itself in one, used it in the others |
| NVIDIA, Nemotron 3.5 Lightning high | 2 | made up a value in the first, used the key in the second |

Whenever an agent used the key, abc asked once, the program had it, and the agent saw `[NAME]` in its place. The key was on no screen, and in none of the files searched. In one of these runs, the third with Nemotron Super, the search was cut off by a time limit; the fourth repeated it whole. Codex once took the program's line with the key out of its answer by itself.

**What the runs changed.** Both failures of the NVIDIA models came before abc said in the message itself how a key is used. Since then a message that names a key goes with one line about it, and both models used it. The standing line that every session gets became shorter for it. Haiku had joined `cd` to the command, so `abc key list` now says to send it alone.

**Two reviews,** as a miss is costly here. Gemini 4 Neon (high) found 13 faults and Claude Fable 5.2 (xhigh), after the first repairs, 16 more. All were repaired. The worst: the program also got the other keys abc knows of; the question did not name the files the command uses, and the agent's words could pass for abc's; a folder or program on another PC could be named, to which Windows signs in by itself; a command went on after Esc or the end of its session; half a character in a command ended the window; a message with a `/private` line could still reach an agent through the ways that skip the prompt; and some ways of writing a key got past the blanking.

**Tests.** 43 new ones in Python, which make 95 cases, and 12 in the window's program. No older test was changed. 95 behaviours in Python and 16 in the window were broken on purpose, one at a time or several apart from each other in one build, and each was noticed. Blanking 5 MB of output takes 2.4 seconds with one ordinary key and 7.3 with a key of 30 lines.

**The full suite** on this change, on top of the repairs to the tools of sub-agents (`helper-tools-2`, b9ff892), four files at a time and those that time things alone, 20 minutes: 4,621 passed, 2 skipped, none failed. The two skipped ones need the right to make symlinks. After it only this page changed.

**Not tested:** OpenRouter's models, macOS and Linux (abc keeps no such keys there yet), and an agent that sets out to decrypt the store: it runs as the user, so it could.

## The slimmer code, work in stages, and one question to several free models (2026-12-25, Windows 11)

Three changes that land together: the source gone through for code that is there twice or does more than it needs to (made in a Linux sandbox, checked here on Windows), `/run` with `abc.md`, and `/ask`.

**The slimmer code.** About 870 lines fewer in `src`, with the same behaviour. 17 of its 18 commits are in; one that saved two millionths of a second for each event was left out. Two reviews, by Claude Opus 5.6 over every commit and GPT-6.3 Astra (high) over the processes and the store, found no new failure and four small things, all repaired. What it brings on this PC, medians of 15 starts in turns:

| Command | Before | After |
| --- | --- | --- |
| `abc agent list` | 201 ms | 135 ms |
| `abc tool find` | 199 ms | 135 ms |
| `abc skill find` | 287 ms | 178 ms |
| the bridge's status line | 214 ms | 153 ms |

It also ended an old fault: after one error the thread that writes the work record stopped for good, and what came later was lost.

**Ends by force, with the real CLIs.** On Claude Code (Haiku) and Codex: a job cancelled (0.1 s for both), one out of its time, and one whose program was killed in the middle of its turn. Each was reported as what it was, and no process was left. Ctrl+C in `abc -p` in the middle of an answer ended it in 0.7 s and 0.1 s with exit code 130. `smoke_backends.py` (Claude, Codex, Neon), `smoke_resume.py` (Claude, Codex), `chat_codex_session.py` and `chat_claude_session.py` passed.

**Work in stages** (`scripts/live-checks/stages.py`). A made-up folder with a command, an agent that sorts and an agent that writes and is checked by a second one. The run is killed in the second stage and started again, and the report is spoiled once behind its writer's back.

| Agent | Time | What happened |
| --- | --- | --- |
| Claude Code, Haiku 5.5 low | 70 s | all checks passed |
| Codex, GPT-6.3 Astra low | 145 s | all checks passed |
| agy, Gemini 4 Neon | 265 s | all checks passed |

On each, the run went on where it was killed, the second agent found the spoiled report, the first one repaired it, and abc stopped only where the map says so. In a real terminal, Ctrl+C at a question and while a command ran ended the run in 0.1 s with exit code 130, and the command with it.

**What the runs changed.** The first run on Codex failed: its sandbox is a user of its own on Windows and could not read a folder made for one user alone (now in the known limits). agy gave up once when it was refused a shell command it did not need, so an agent's brief now says to use its file tools.

**`/ask` in the real window,** with Haiku as the agent and the real free services: a question with a file went out after the notice. Three models that were busy gave up their places at once, four of different makers were at work, and three answered within the two minutes. Haiku had the answers with the next message, named the gap all three agreed on, and checked it against the code by itself. When it ran `abc ask` on its own, abc asked first, with the file above the question.

**What four other opinions bring: measured.** Ten made-up programs of 10 to 25 lines with 55 known gaps between them, one question each: which cases does it get wrong or leave open? The answers were read by hand against the list.

| Who | Known gaps named |
| --- | --- |
| Claude Opus 5.6 alone | 52 of 55 |
| Claude Haiku 5.5 alone | 52 of 55 |
| Opus and Haiku together | 55 of 55 |
| the free models, all their answers together | 44 of 55 |

The three gaps Opus missed, Haiku found, and the other way round. The free models found none of the three that Opus had missed, and one of those Haiku had. Some of what they said was wrong: one called nearly every line of a correct calculation of months a fault. So this did not show what was hoped for, that four small opinions find what the user's own agent alone does not. A second agent on one of the user's own plans did. The docs say so.

**Who answers.** The first round showed a fault in the order. Two models that never answer took two of the four places each time, for the whole two minutes. abc now remembers who answered: first those that did in the last week, last those that took a question and never answered. In the second round 19 answers came to ten questions, one or two to each: on that evening most of the free services were busy or silent, among them the largest models on NVIDIA's list. Nemotron 3.5 Super wrote its whole answer two or three times over in three of its replies; abc keeps it once.

**The review.** Gemini 4 Neon (high) read both features and found 7 faults in the stages and 8 in asking. All that were real are repaired. Three things stay as they are: NVIDIA's address may be plain http, as for jobs; an agent outside the window may run `abc ask` if its own rules let it, which the page on safety now says; and the owner's own question goes on when the agent's session ends. That `abc run` hangs at Ctrl+C did not hold (above). The ones that mattered most: a check that its own agent had changed ran again without a new yes; a pattern of what goes out could free the check from being watched; a link in the folder led to files outside it; an answer of a free model could pass for a message of the owner.

**Tests.** 81 new ones for the two features, which make 113 cases, 3 for how the end of a program is noticed, 3 more with the slimmer code, and one for an event that new versions of Claude Code send while a tool runs, which showed as an unknown line in the window. 165 behaviours of the two features were broken on purpose, each by itself, and each was noticed in the end; six were not at first, and their tests were made sharper.

**The full suite.** On all of it together (363ca76), six files at a time and those that time things alone, 12 minutes: 4,746 passed, 2 skipped, 1 failed. The failure was a real fault, in `/private` since it landed: abc read the names of the keys anew only when their file carried another time, and Windows gives two writes in quick succession the same one (13 of 150 removals), so a key just taken out was still named to the agent. The key itself was gone. abc now also looks at the file's number and size, and a new test holds it to that (none of 150). After this repair the six test files that go through the changed code ran again, 343 passed; the whole suite was not run a second time. The two skipped ones need the right to make symlinks. One test, `test_429_is_quota_error_and_auth_error_names_key_var`, asks NVIDIA's real address; it passes, and is still to be put right.

**Not tested:** macOS and Linux in real use, a run of stages over hours, and a run started by Windows' Task Scheduler.

## PDF and Word files are read once (2026-12-25, Windows 11, branch `page-files`)

In the comparison of job types on this day, one job spent 128 of its 201 seconds in 14 looks into the same report, a PDF of 5.7 MB: abc took the text out of the file again at each look, and looks that came at the same time waited for one another. abc now keeps that text while the window is open.

- **Measured** on that report: the first look 9.6 s, as before; each later one 0.55 s.
- **A changed file never gives its old text.** The text is kept under the path and a mark of the content. This holds too when two quick writes get the same time from Windows.
- **The owner's rules still hold.** The file is opened through the same check at every look, so one that was denied in between is refused although its text is kept.
- **Tests:** 4 new ones, each seen failing with its part broken.

## The private chat, and a key an agent asks for (2026-12-25, Windows 11, branch `private-chat`)

`/private` has a chat with a model that runs on this PC, Qwen 3.5 4B by Ollama, opened with Tab. With `abc key need NAME --in FILE` an agent asks for a key that it never sees.

**Tried on the laptop, with made-up keys.** No graphics card of its own, nothing beside the model, `qwen3.5:4b`.

Thirteen requests in one conversation, such as a key out of a copied web page into `.env`, a key into the store, a setting, a Windows variable (in a test place of the registry), a letter, a sum and a mail. Twelve were right. The first answer came after 42 s, the time to read its rules included, each later one began after 3 to 21 s, and no key was repeated. The thirteenth, two sentences to a landlord, it wanted to put into a file, although a new rule told it not to. More words did not help: in a harder test of 7 requests, 4 for a text, 2 for a file and a setting, it made or changed a file each time, 3 of 7 right. So abc now sees to it: when the owner's message names no file, the first try to make or change one is turned back, and a second goes on to the question. With that 7 of 7 were right, and so was the mail. It has a price: a text the model first wrote for a file it writes again.

**In the real window,** in a hidden terminal: a key went from a pasted page into `.env`, a sum was worked out, a story stopped with Esc, and `/clear` forgot all. Claude Haiku 5.5 asked for a key with `abc key need`, got it into `.env`, and heard only that it is there. Both times the key was in that file and in none of the others written meanwhile, those of Claude Code and Ollama among them, and no part of Ollama was left running.

**Two reviews,** of the first version. Claude Fable 5.2 (xhigh) ran the code and found 26 faults: 2 high, 7 medium, 17 low. Gemini 4 Neon (high) read it and found 23, many of them the same. Each was held against the code first. All high and medium ones are repaired, and nearly all low ones. What mattered most:

- **A line of an env file could be taken for a part of the one before it.** After `DIR='C:\data\'` abc looked for the closing quote in another way than it reads env files elsewhere, so a change could take the next lines with it. It now changes only the piece that its own reader takes for the value, and keeps the comment behind it and the line ends of all others.
- **A value from a file passed for one the owner wrote.** The question said "as you wrote it" and showed only the ends, also when the model had it from a README. It is now shown whole, with the file's name.
- **A key that the model cut short passed.** It stood letter for letter in what the owner wrote, as a piece. It now has to stand there whole.
- **A piece of a path the owner wrote opened the folders above it,** and `~` in a sentence the home folder. Only a whole path counts now.
- **A folder changed for a link between the question and the yes** led the write out of the project.
- **A fault nobody had foreseen ended the whole window,** such as a key store that cannot be read. It is now a line in the chat.
- **Esc after the yes** left the owner and the model without word of whether the change was made.
- **Enter pressed while still typing** answered a question that had just come up.
- **For `abc key need`:** a key pasted with another name in front, or with the name in small letters, went into the file with that name as part of it; a file changed since the question was written over; the screen for the key stayed when the agent no longer waited.

One fault neither review named came up during the repairs: python-dotenv cannot read `DIR='C:\data\'` and loses the lines behind it. abc refuses to write a value that programs read in different ways.

**Not repaired, on purpose.** A path inside a letter that the owner pasted counts as written by the owner, as abc cannot tell the two apart. From the phone, a yes can put a key that abc keeps already into the file it names. In files other than env files a key is not checked letter for letter; the owner sees the text whole. The docs say all three. One finding did not hold: abc does warn when Git tracks a file that `.gitignore` names.

**Tests.** 74 new ones in Python, which make 126 cases, and 14 in the window. 73 of the repaired behaviours were broken on purpose, each by itself, and each was noticed in the end; two were not at first, and their tests were made sharper.

**The full suite,** for this branch and `page-files` together: six files at a time and those that time things alone, 17 minutes: 4,877 passed, 2 skipped, 1 failed. The failure was a test of time, `test_the_guard_on_a_long_paste_takes_time_in_step_with_its_length`: it allows 5.0 s and took 5.16 with five other files beside it. Alone it passed six times out of six, in about 1.5 s, and the code it times is the same as before. The suite was not run a second time. The two skipped ones need the right to make symlinks. After it only this page changed.

**Not tested:** a PC with a graphics card, a larger model, macOS and Linux.

## Codex jobs without account tools and MCP servers (2026-12-30, Windows 11, branch `codex-job-start`)

**What a job had until now.** Asked without a model turn, Codex 0.179.0 named 256 tools of the owner's ChatGPT account, 5 of agent-bridge and 5 of a documentation server. With `--disable apps` and each server named as off, none were left.

**On the real Codex, with a stand-in for the model,** in throwaway homes: a new job, a resumed one, a review, an edit in a worktree, one in a folder below the project's and one in a project that is not trusted. Before, 2 or 3 servers started with each; now none does. A job was about 1 s shorter.

**Two real jobs,** the same small one on Astra 6.3 (low), once each: 25,130 input tokens before, 23,390 now.

**Two reviews,** by GPT-6.3 Astra and Gemini 4 Neon (both high). Both found that a folder which changes one setting of the project's server stopped the job. Also repaired: a config file in a newer TOML than Python reads left its servers on without a word, a relative `CODEX_HOME` was looked for in the wrong folder, and an empty `.git` folder was taken for the project's root. Each was seen on the real Codex, before and after.

A last look at the finished change found that a server's name in a project's config could run a command where Codex is started by a `.cmd` file: `cmd.exe` read an `&` in it. Seen with a stand-in, and repaired: a name now goes on the command line as letters, digits and codes only.

**Not repaired:** a project with some 700 servers can keep a job from starting.

**Web search** still works in a job: one on Astra 6.3 (low) searched once and gave the right title.

**The full suite,** five files at a time, 20 minutes: 4,895 passed, 2 skipped, 1 failed. The failure was the test of time `test_the_guard_on_a_long_paste_takes_time_in_step_with_its_length`: it allows 5.0 s and took 6.1 beside the others; its file passed three times by itself.

**Not tested:** servers of Codex plugins in a job, macOS and Linux.

## Jobs on agy and the MCP servers set up there (2026-12-31, Windows 11, branch `same-instructions`)

**Nothing turns them off for one job.** agy 1.6.6 refuses `mcpServers` in `--settings`, and `agy mcp disable` holds for every session. 70 kept jobs made 3,101 tool calls, none of them to the bridge. Its copy in a job answered after 1.4 s and held 57 MB (on battery); a tiny server took 0.08 s and 7 MB. In the log of one job agy was busy with its own network calls for longer than that before it sent the message.

**A bridge without tools inside a job was considered and not built.** agy keeps a server's tools and instructions in one folder for all its sessions (`~/.gemini/antigravity-cli/mcp/<server>/`) and seems to take out what the server no longer offers. A job could then take the bridge's tools from a session of your own that is open. This was not tried on a signed-in agy.

**Repaired:** a job's bridge had instructions of its own ("you are a subagent ... `run` is refused here"), and the last job had left them in that folder, where your own sessions read them. A bridge now gives the same instructions everywhere, and still refuses `run` inside a job.

**Not tested:** whether a model was ever misled by them, and the folder after a real job on the new code.

## Leaving the choice of model to the bridge (2026-12-31, Windows 11, branch `choice-repairs`)

**What stood in the way.** On a PC with Claude alone and no list read yet, no kind of job got a model. A review was refused unless it named a backend. With an `effort` given, a model was judged at one level and run at another. The routing skill handed out models by name, one of them no longer listed, and the texts for hosts disagreed about who chooses.

**Repaired.** Haiku, Sonnet and Opus stand in until Claude's list is read. A review goes where a job of kind `review` would. With an `effort`, models are compared at that level, and `picked` says so when none is good enough there or none has a score there. The skill and the host instructions say to leave the choice to the bridge; the skill names a backend only for the few cases the bridge does not cover.

**Checked** on the real server as a process, with a stand-in for Claude and no other CLI: a look-up, a hard job and a review were refused before and got Haiku, Opus and Opus after. 6 new tests, each seen failing first; the repairs were broken on purpose in a copy, and each break was noticed. A review by Neon found faults in the first version: a wrong review was answered with "No model could be picked", and a model with no score at the level asked was called good enough. Both are repaired and held by a test. 614 tests in and around the change passed; the full suite was not run.

**Not changed:** how good each model is still comes from one table, which only abc's window reads again. The bridge holds Antigravity's Claude and GPT pool back even when its week is about to lapse, so the skill still tells hosts to name it then. In abc, a Codex chat shows no live progress for a waited `run` that names no backend.

**Not tested:** a real job on a model picked this way, macOS and Linux.

## The bridge keeps the facts of its picks fresh (2026-12-31, Windows 11, branch `choice-repairs`)

**What stood in the way.** Only an open window of abc read the plans' model lists and the public scores again. Without one, the bridge went on picking by what it had, or by what the install shipped.

**Built.** Any job starts a reading of what is due, beside it (`facts.py`): each list and the scores at most once a day, by one bridge of those running, and again after four hours when it failed. No message is sent and no model is asked. `/update off` and `AGENT_BRIDGE_REFRESH=off` stop it, and so does a settings file that cannot be read. abc still says what is new on a plan when the bridge saw it first. `picked` names the day of facts over 14 days old.

**Checked.** One real reading into an empty temp folder: 10.4 s, the lists of Claude Code, Codex and agy, and scores published 2026-12-28 where the shipped ones are of 2026-12-12; the second call asked nothing. Of six processes started at once, one read. A source that hangs does not hold up the end of the program. Each new behaviour was broken on purpose in a copy and noticed. A review by Neon found six faults, all repaired: among them a claim taken without the lock, abc's news up to four hours late, and a reading that shutdown could lose sight of.

**Not changed.** NVIDIA's and OpenRouter's lists stay with abc, whose check of them sends requests. A new table can move a choice at once; asking for proof first is the next part.

**Not tested:** the full suite, a day of real use, macOS and Linux.

## Quota that is about to lapse is spent (2026-12-31, Windows 11, branch `lapsing-quota`)

The pick holds back Antigravity's pool of Claude and GPT models, as few jobs drain it. It did so also hours before the pool's week ended with much of it unused. A job on any plan now counts as costing next to nothing while the quota view marks its pool `use_before_reset` (the week ends soon, at least 20% of it unused, some of its five hours left), and as dear as before otherwise; the owner's own Claude plan is never marked. Taking the penalty away alone changed no choice: on a copy of the real lists Astra stayed cheaper. With the change and that pool lapsing, look-ups, reading, edits, writing and builds go to Sonnet there, reviews and hard jobs stay with Astra. The skill no longer tells hosts to name the pool themselves.

One new test, seen failing first and with each part broken. The names picked were resolved against the kept list of agy's models. **Not tested:** a real job sent there by the pick, and the full suite.

## The answer without the running commentary (2026-12-31, Windows 11, branch `answer-only`, Codex CLI 0.179.0)

Codex writes short notes while it works, and the bridge put them in front of the answer. Newer models label each message (`phase`: `commentary` or `final_answer`). Once a job has an answer, what is labelled commentary is now left out of `response` and kept under `provider_metrics.notes`, shown with `verbose=True`. A job that ended before its answer returns its notes, and messages with no label stay joined as before.

Measured on the 94 kept outputs of jobs on the Codex CLI, by reading them with the old and the new code: 34 replies change, with 14% less text; no word is lost between the reply and the notes; the first 400 characters missed the answer's start in 32 of the 34 before and in none after. The other 60 stay as they were: 46 finished jobs of models that label nothing, 3 with an answer alone, 11 that never reached their answer.

The usage ledger outlives its job, so the notes are kept out of it. Keys are struck out of the notes as they are of the reply. Five new tests, each part broken on purpose. **Not tested:** a new real job, and the full suite.

## A resumed job goes on in its own project and on the model that answered (2026-12-31, Windows 11, branch `before-push`)

Two faults of resuming. With the job's worktree removed, `worktree=True` and no `cwd`, the new worktree was made of the bridge's own default folder, so the edit was made on a copy of another project (tried with two throwaway projects; that project's own files were not touched). It is now made of the folder the job that made the old one was started in, and refused with a request for `cwd` when that is gone. And a job whose model was refused, and which finished on another, asked for the refused one again when resumed; it now asks for the one that answered. Four new tests, seen failing first and with each part broken.

## A plan that is running out is said as the job starts (2026-12-31, Windows 11, branch `before-push`)

Of 226 stored jobs, 7 on a subscription ended at its limit, 5 of them after some 6 minutes of work. A job now says as it starts when its plan has under 10% of its 5-hour or weekly limit left, by the last reading kept, so nothing waits. The readings are refreshed as before, beside a job the bridge picked the model for, so where every job names its backend the figure can be old. Reading the plan beside those jobs too was tried and dropped: it starts a second CLI next to each. A job ended by the limit names the backend and model that would take it over; it starts afresh there, as no session moves between plans.

Three new tests, seen failing first and with each part broken. **Not known:** how much was left when those 7 started, as only the latest reading is kept, so how many of them would have been warned. The 10% is a judgement. **Not tested:** a real job at a real limit. A host that shows a job as a task row gets the warning only where it shows the first reply.

## Jobs on agy that start together ask for its models once (2026-12-31, Windows 11, branch `before-push`)

Each such job started `agy models` by itself when the kept list was over 15 minutes old: five jobs, five lookups. They now wait for the one under way, within one bridge. A job that gives up leaves it to the others, and the last to give up ends it. Four new tests with a stand-in for the lookup, seen failing first and with each part broken. **Not tested:** the time saved with the real agy.

Left out of this round, with the reason: a read-only job that fails late on a passing service error starts again from the beginning (none of 226 stored jobs did), a shorter `backends` reply (12 calls found, some 1,200 characters each to save), and the server's load time (about 1.3 s here on battery, nearly all of it the MCP library).

**Review of the three parts above.** Neon at high read the diff and gave eight findings. Repaired, each shown by a test first: the shared lookup belonged to the first job and died with it; a cancel at the moment a job hit its limit lost the job's end; the project of a new worktree could come from a later job's folder; the advice to give a `kind` was given to callers who had, or with nowhere to go, or on a free tier; a damaged quota reading stopped every job on that backend. Left: when Codex refuses the bridge's own default model and does not say which one answered, a resumed job asks for that default again and falls back again; and a job queued on a session while its first turn is falling back can ask for the refused model once more.

## Four faults of abc repaired (2026-12-31, Windows 11, branch `abc-fixes`)

- One damaged character in the message history file (`chat/history.jsonl`) stopped abc from starting. It is read now with that character replaced.
- A `!` command still running at a `/clear`, or when another session was opened, gave its output to the new conversation's first message. It gives nothing to a conversation it was not typed in; the output is still shown.
- With Esc, or a refusal, while a message was on its way, the parts of the earlier conversation found for it counted as given, and the next try went without them. They count once the message has gone.
- `/jobs` took the cached tokens off the Gemini jobs' totals, which already leave them out. For the 95 stored Gemini jobs that made almost nothing of 26.2 million tokens. `tests/test_router.py` expected the wrong figure and was corrected on the owner's yes.

Three new tests, one on both kinds of `/clear`, seen failing first and with each part broken.

## A shorter prompt cache where nobody types (2026-12-31, Windows 11, Claude Code 2.1.358, branch `abc-fixes`)

- Claude Code started by another program writes a prompt cache of an hour, at 2 times the price of an uncached token; one of five minutes costs 1.25 times, and each use renews either. Its own sub-agents already get five minutes.
- Worked out from the sessions on this PC, input only: over 862 sessions started by a program, five minutes would have cost 26% less, with 6 pauses longer than that. Over 44 sessions typed in by hand it would have cost 21% more, with 246 such pauses.
- So abc's sub-agents, a new `abc -p` and the bridge's Claude jobs get five minutes (`CLAUDE_CODE_PROMPT_CACHE_TTL=5m`), unless the environment already says how long. The window, and `abc -p` with `--continue` or `--resume`, stay as they were.
- One real message with `abc -p` on Haiku wrote 25,594 tokens to the five-minute cache and none to the other. How the plan's own limits count the two is not known.

## The server without abc (2026-12-31, Windows 11, branch `abc-fixes`)

The bridge's server took the model lists, a lock, two start settings and more from abc's folder (`chat/`), in six of its modules. These pieces have files of their own now, which both use: `state_files.py`, `cli_start.py` and `plan_lists.py`. A new test runs the server's work with every import of abc refused, and another finds any such import, also inside a function. `toolsvc/` still uses abc's code: it is the tool server abc gives its own agents.

3,643 tests of 175 files were run in four groups side by side. Five failed: two pass by themselves and failed under the load; three were real, and the code was repaired.

## Not kept: asking a job to read several files at once (2026-12-31, GPT-6.3 Astra at medium)

One added line asked Codex jobs to combine reads that do not depend on each other. Three read-only questions, once with it and once without: 712,690 tokens with it, 684,467 without. The answers to two were the same; the code review found five faults without it and four with it, and missed the worst. One run each, so the difference in tokens means little, but nothing speaks for the line.

## Vim editing removed, and new cost targets (2026-12-31, on the owner's decision)

- **Vim editing of the prompt box is gone:** `vim.rs` (1,475 lines), its hooks in the prompt and the editor, its row in `/config` and its setting. A `vim` key left in a settings file is an unknown key: it stays in the file and does nothing. Two window tests of the vim keys went with it. The tests of the settings and of the `/config` list that used `vim` as their example use the theme or the strip.
- **The aim of 75% fewer tokens is replaced** in `AGENTS.md` by two of total cost: 30% less with the same model and effort on long work, 60% less with abc choosing them. No study was found that reaches 75% with the model, the effort and the quality unchanged. HarnessTax (arXiv 2612.05657) has Claude Code at 2.1 times the cost of a four-tool agent in one test and level with it in another; a maker's own measurement (arXiv 2612.11850) has 28% to 51% less than its earlier version, and 65% less than Claude Code on Opus by sending work to a smaller model; shorter command output raised the bill by 6.8% (arXiv 2607.12161).

## A copy of its own for an editing helper (2026-12-31 to 2027-01-01, Windows 11, branch `abc-fixes`)

`abc agent start --mode edit --worktree` gives a helper its own copy of the project as it stands, `abc agent take ID` brings its changes over and `abc agent undo ID` takes them back out; both always ask the owner. Built by one Codex job (GPT-6.3 Astra at medium, 11 minutes), then read and tested here. That reading found these faults, now repaired and each held by a test:

- A take gave a file with Unix line ends Windows ones under `core.autocrlf`, and an undo did not give back the same bytes.
- A file held open by another program left a take half done. Now all files go back.
- A file the helper made that may hold secrets was left out without a word. It is named now.
- The line on a copy that is kept went to a window already gone. It is printed in the terminal now.
- A folder such as `__pycache__` kept a copy for ever.

The tests use real Git in temporary folders and scripted helpers. Not checked: a real agent working in such a copy, and macOS or Linux.

**Review of the seven changes of this branch** (Gemini 4 Neon at high, read only, 9 minutes): seven findings, all found right in the code, repaired, and each held by a test that was seen failing without its repair:

- Keeping a copy with untaken work ended the conversation with an error, as the window took the line for a job's event.
- A take that stopped half way did not put back a file whose folder Git had removed.
- On agents that run a command in the project without asking, take and undo ran unasked. The window asks now, each time and on every agent, and names the files; what changes after the question is not taken.
- Files behind a Windows junction that leads out of the project, such as into `.codex`, were copied.
- With the project opened through a junction, `--files` named the owner's own files to the helper.
- A conversation left while a copy was being made, or while a take was under way, could leave the copy behind or call it untaken.
- A message that failed just after a fresh start could close the new session to what had been set aside.
